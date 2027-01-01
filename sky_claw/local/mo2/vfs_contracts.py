"""Contratos serializables del broker de ejecución bajo USVFS.

Bridge, daemon y worker comparten la frontera local del mismo usuario, pero
cualquier mensaje se valida de nuevo al cruzar IPC. El bridge nunca recibe un
executable arbitrario; solo identificadores de herramienta cerrados.
"""

from __future__ import annotations

import math
import pathlib
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TypeAlias

from sky_claw.app.security.path_validator import PathViolationError, assert_safe_component

VFS_PROTOCOL_VERSION = 1
VFS_MANIFEST_PROTOCOL_VERSION = 2
# Identificadores de herramienta cerrados. Añadir otro exige un handler
# específico, una familia de ejecutable y pruebas adversariales: el broker no
# es una puerta para ejecutar procesos arbitrarios.
ALLOWED_VFS_TOOL_IDS = frozenset(
    {
        "health",
        "loot_sort",
        "texgen",
        "dyndolod",
        "synthesis",
        "bodyslide",
        "pandora",
        "ngio",
        "wrye_bash",
        "xedit_grass",
    }
)
ALLOWED_VFS_SESSION_TOOL_IDS = frozenset({"texgen", "dyndolod", "ngio", "wrye_bash"})
#: Herramientas que sólo se admiten con contención por CREACIÓN dentro del Job (``job_list_v1``): Wrye Bash headless
#: (RC6, laboratorio). El resto admite también la asignación por handle de MO2 stock (``late_assign_v1``).
TOOL_IDS_QUE_EXIGEN_JOB_LIST = frozenset({"wrye_bash"})
#: Si el worker acredita, con un handle abierto dentro del Job, qué proceso es Skyrim y cómo terminó
#: (``vfs_proceso_del_job.py``). Es el ÚNICO interruptor del lanzamiento brokered de NGIO: broker, worker, servicio,
#: runner y aprobación lo consultan. En ``False`` vuelve el rechazo de #1246 en todos ellos a la vez, así que si una
#: prueba real de Skyrim lo desmiente alcanza con cambiar esta línea.
ATRIBUCION_DE_SKYRIM_VERIFICADA = True
NGIO_BROKERED_UNAVAILABLE = (
    "NGIO brokered no está disponible: no se puede acreditar para B4 la identidad ni la salida de Skyrim "
    "a través del loader SKSE bajo el Job."
)
VFS_TOOL_EXECUTABLE_NAMES = {
    "texgen": "texgenx64.exe",
    "dyndolod": "dyndolodx64.exe",
}
#: Ejecutable CLI admitido para ``tool_id="synthesis"`` (nunca ``Synthesis.exe`` WPF GUI).
SYNTHESIS_CLI_EXECUTABLE_NAMES: frozenset[str] = frozenset({"synthesis.bethesda.cli.exe"})
#: Ejecutables admitidos para ``tool_id="bodyslide"`` (PR 2c-2b), en minúscula: el instalador
#: de BodySlide and Outfit Studio trae ``BodySlide x64.exe`` y builds viejos ``BodySlide.exe``.
#: Outfit Studio no: su build headless no es el contrato.
BODYSLIDE_EXECUTABLE_NAMES: frozenset[str] = frozenset({"bodyslide x64.exe", "bodyslide.exe"})
#: Ejecutables admitidos para ``tool_id="pandora"`` (T-27), en minúscula: los mismos que Sky-Claw sabe encontrar
#: (``PANDORA_EXE_NAMES``; la igualdad la ancla ``tests/test_brokered_pandora.py``).
PANDORA_EXECUTABLE_NAMES: frozenset[str] = frozenset(
    {"pandora behaviour engine+.exe", "pandora engine.exe", "pandora.exe"}
)
#: Ejecutables admitidos para ``tool_id="xedit_grass"`` (PR-I Fase A solo lectura bajo USVFS).
XEDIT_GRASS_EXECUTABLE_NAMES: frozenset[str] = frozenset({"sseedit.exe", "sseedit64.exe", "xedit.exe", "xedit64.exe"})
#: Scripts Pascal solo lectura permitidos para ``tool_id="xedit_grass"`` (PR-I).
XEDIT_GRASS_ALLOWED_SCRIPTS: frozenset[str] = frozenset({"list_grass_worldspaces.pas", "list_zero_bound_grass.pas"})
ALLOWED_ROLLBACK_STATES = frozenset({"not_started", "not_required", "pending", "completed", "failed"})

JsonScalar: TypeAlias = str | int | float | bool | None
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]


class VfsProtocolError(ValueError):
    """Un mensaje IPC no cumple el contrato versionado del broker."""


def _safe_component(value: object, *, field: str) -> str:
    try:
        return assert_safe_component(value if isinstance(value, str) else None, field=field)
    except PathViolationError as exc:
        raise VfsProtocolError(str(exc)) from exc


def _require_string(value: object, *, field: str, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        suffix = "string" if allow_empty else "string no vacío"
        raise VfsProtocolError(f"{field} debe ser {suffix}")
    return value


def _require_protocol_version(value: object) -> int:
    if type(value) is not int or value != VFS_PROTOCOL_VERSION:
        raise VfsProtocolError(f"versión de protocolo incompatible: {value!r}; esperada {VFS_PROTOCOL_VERSION}")
    return value


def _require_fingerprint(value: object) -> str:
    fingerprint = _require_string(value, field="expected_fingerprint").lower()
    if len(fingerprint) != 64 or any(ch not in "0123456789abcdef" for ch in fingerprint):
        raise VfsProtocolError("expected_fingerprint debe ser un SHA-256 hexadecimal")
    return fingerprint


def _json_value(value: object, *, field: str) -> JsonValue:
    if value is None or isinstance(value, (str, bool)):
        return value
    if type(value) is int:
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise VfsProtocolError(f"{field} no admite NaN ni infinito")
        return value
    if isinstance(value, list):
        return [_json_value(item, field=f"{field}[]") for item in value]
    if isinstance(value, Mapping):
        result: dict[str, JsonValue] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise VfsProtocolError(f"{field} solo admite claves string")
            result[key] = _json_value(item, field=f"{field}.{key}")
        return result
    raise VfsProtocolError(f"{field} contiene un valor no serializable: {type(value).__name__}")


def _mapping(value: object, *, field: str) -> dict[str, JsonValue]:
    parsed = _json_value(value, field=field)
    if not isinstance(parsed, dict):
        raise VfsProtocolError(f"{field} debe ser un objeto JSON")
    return parsed


def _validate_expected_plugins(expected_plugins: object) -> None:
    if expected_plugins is None:
        return
    if not isinstance(expected_plugins, list):
        raise VfsProtocolError("payload.expected_plugins debe ser una lista de nombres de plugin")
    seen_plugins: set[str] = set()
    for raw_plugin in expected_plugins:
        plugin = _safe_component(raw_plugin, field="expected_plugins[]")
        if not plugin.lower().endswith((".esp", ".esm", ".esl")):
            raise VfsProtocolError(f"payload.expected_plugins contiene un nombre no-plugin: {plugin!r}")
        key = plugin.lower()
        if key in seen_plugins:
            raise VfsProtocolError(f"payload.expected_plugins repite el plugin {plugin!r}")
        seen_plugins.add(key)


def _validate_xedit_grass_payload(payload: dict[str, JsonValue]) -> None:
    """Valida el contrato cerrado de ``tool_id="xedit_grass"`` (PR-I Fase A solo lectura)."""
    required = {"xedit_exe", "script_name", "plugins", "expected_plugins"}
    if set(payload) != required:
        faltan = sorted(required - set(payload))
        sobran = sorted(set(payload) - required)
        raise VfsProtocolError(f"payload de xedit_grass fuera de contrato (faltan={faltan}, sobran={sobran})")
    xedit_exe = payload["xedit_exe"]
    if not isinstance(xedit_exe, str) or not xedit_exe:
        raise VfsProtocolError("payload.xedit_exe debe ser un string no vacío")
    exe_path = pathlib.Path(xedit_exe)
    if not exe_path.is_absolute():
        raise VfsProtocolError("payload.xedit_exe debe ser una ruta absoluta")
    if exe_path.name.casefold() not in XEDIT_GRASS_EXECUTABLE_NAMES:
        raise VfsProtocolError(
            f"payload.xedit_exe no corresponde a xedit_grass: {exe_path.name!r} "
            f"(permitidos: {sorted(XEDIT_GRASS_EXECUTABLE_NAMES)})"
        )
    script_name = payload["script_name"]
    if not isinstance(script_name, str) or script_name not in XEDIT_GRASS_ALLOWED_SCRIPTS:
        raise VfsProtocolError(
            f"payload.script_name no permitido para xedit_grass: {script_name!r} "
            f"(permitidos: {sorted(XEDIT_GRASS_ALLOWED_SCRIPTS)})"
        )
    plugins = payload["plugins"]
    if not isinstance(plugins, list) or not plugins:
        raise VfsProtocolError("payload.plugins debe ser una lista no vacía de nombres de plugin")
    _validate_expected_plugins(plugins)
    if payload["expected_plugins"] is None:
        raise VfsProtocolError("payload.expected_plugins es obligatorio para xedit_grass")
    _validate_expected_plugins(payload["expected_plugins"])


def _validate_session_tool_payload(tool_id: str, payload: dict[str, JsonValue]) -> None:
    """Valida la forma común, cerrada y sin shell de un tool GUI brokered.

    La comprobación de existencia, symlink y pertenencia a las raíces se repite
    dentro del worker, después de leer el manifiesto firmado. Esta primera capa
    evita que un payload mal formado cruce el IPC y, sobre todo, congela que los
    handlers de sesión exigen ``executable``, ``argv`` y ``cwd`` y sólo admiten ``expected_plugins`` como evidencia opcional de load order.
    """
    if tool_id == "ngio":
        if not payload:
            return
        required_ngio = {"run_id", "mode", "flag_sha256"}
        allowed_ngio = required_ngio | {"expected_plugins"}
        run_id = payload.get("run_id")
        if (
            not required_ngio.issubset(payload)
            or set(payload) - allowed_ngio
            or not isinstance(run_id, str)
            or len(run_id) != 32
            or any(c not in "0123456789abcdef" for c in run_id)
            or payload.get("mode") not in ("new", "resume", "rebuild")
        ):
            raise VfsProtocolError("payload de ngio debe identificar un precache autorizado")
        _require_fingerprint(payload.get("flag_sha256"))
        _validate_expected_plugins(payload.get("expected_plugins"))
        return
    if tool_id not in ALLOWED_VFS_SESSION_TOOL_IDS:
        return
    if tool_id == "wrye_bash":
        from sky_claw.local.mo2.wrye_bash_contract import validate_wrye_payload

        try:
            validate_wrye_payload(payload)
        except ValueError as exc:
            raise VfsProtocolError(str(exc)) from exc
        return
    expected_name = VFS_TOOL_EXECUTABLE_NAMES[tool_id]
    required = {"executable", "argv", "cwd"}
    allowed = required | {"expected_plugins"}
    if not required.issubset(payload) or set(payload) - allowed:
        raise VfsProtocolError(
            f"payload de {tool_id} debe contener {sorted(required)} y sólo admite opcionalmente expected_plugins"
        )
    executable = payload["executable"]
    if not isinstance(executable, str) or not executable:
        raise VfsProtocolError(f"payload.{tool_id}.executable debe ser string")
    executable_path = pathlib.Path(executable)
    if not executable_path.is_absolute():
        raise VfsProtocolError("payload.executable debe ser una ruta absoluta")
    if executable_path.name.casefold() != expected_name:
        raise VfsProtocolError(f"payload.executable no corresponde a {tool_id}: se esperaba {expected_name}")
    argv = payload["argv"]
    if not isinstance(argv, list) or any(type(item) is not str for item in argv):
        raise VfsProtocolError("payload.argv debe ser una lista de strings")
    cwd = payload["cwd"]
    if not isinstance(cwd, str) or not cwd:
        raise VfsProtocolError("payload.cwd debe ser un string no vacío")
    if not pathlib.Path(cwd).is_absolute():
        raise VfsProtocolError("payload.cwd debe ser una ruta absoluta")
    _validate_expected_plugins(payload.get("expected_plugins"))


def _absolute_paths(value: object, *, field: str) -> tuple[pathlib.Path, ...]:
    if not isinstance(value, (list, tuple)):
        raise VfsProtocolError(f"{field} debe ser una lista de rutas")
    result: list[pathlib.Path] = []
    for raw in value:
        path_text = _require_string(raw if isinstance(raw, str) else str(raw), field=field)
        path = pathlib.Path(path_text)
        if not path.is_absolute():
            raise VfsProtocolError(f"{field} solo admite rutas absolutas")
        result.append(path.resolve())
    return tuple(result)


@dataclass(frozen=True, slots=True)
class VfsJob:
    """Trabajo validado que Sky-Claw permite ejecutar dentro de USVFS."""

    protocol_version: int
    job_id: str
    instance_id: str
    profile: str
    tool_id: str
    payload: dict[str, JsonValue]
    timeout_seconds: float
    expected_fingerprint: str
    mutation_targets: tuple[pathlib.Path, ...]

    @classmethod
    def create(
        cls,
        *,
        instance_id: str,
        profile: str,
        tool_id: str,
        payload: Mapping[str, object],
        timeout_seconds: float,
        expected_fingerprint: str,
        mutation_targets: tuple[pathlib.Path, ...],
    ) -> VfsJob:
        return cls._validated(
            protocol_version=VFS_PROTOCOL_VERSION,
            job_id=str(uuid.uuid4()),
            instance_id=instance_id,
            profile=profile,
            tool_id=tool_id,
            payload=payload,
            timeout_seconds=timeout_seconds,
            expected_fingerprint=expected_fingerprint,
            mutation_targets=mutation_targets,
        )

    @classmethod
    def from_dict(cls, raw: Mapping[str, object]) -> VfsJob:
        return cls._validated(
            protocol_version=raw.get("protocol_version"),
            job_id=raw.get("job_id"),
            instance_id=raw.get("instance_id"),
            profile=raw.get("profile"),
            tool_id=raw.get("tool_id"),
            payload=raw.get("payload"),
            timeout_seconds=raw.get("timeout_seconds"),
            expected_fingerprint=raw.get("expected_fingerprint"),
            mutation_targets=raw.get("mutation_targets"),
        )

    @classmethod
    def _validated(
        cls,
        *,
        protocol_version: object,
        job_id: object,
        instance_id: object,
        profile: object,
        tool_id: object,
        payload: object,
        timeout_seconds: object,
        expected_fingerprint: object,
        mutation_targets: object,
    ) -> VfsJob:
        version = _require_protocol_version(protocol_version)
        job = _safe_component(job_id, field="job_id")
        instance = _safe_component(instance_id, field="instance_id")
        profile_name = _safe_component(profile, field="profile")
        tool = _require_string(tool_id, field="tool_id")
        if tool not in ALLOWED_VFS_TOOL_IDS:
            raise VfsProtocolError(f"tool_id no permitido: {tool!r}")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
            raise VfsProtocolError("timeout_seconds debe ser numérico")
        timeout = float(timeout_seconds)
        if not math.isfinite(timeout) or timeout <= 0 or timeout > 86_400:
            raise VfsProtocolError("timeout_seconds debe estar entre 0 y 86400")
        parsed_payload = _mapping(payload, field="payload")
        if tool == "xedit_grass":
            _validate_xedit_grass_payload(parsed_payload)
        else:
            _validate_session_tool_payload(tool, parsed_payload)
        targets = _absolute_paths(mutation_targets, field="mutation_targets")
        if tool == "ngio" and targets:
            raise VfsProtocolError("la sesión de arranque NGIO no admite mutation_targets")
        if tool == "xedit_grass" and targets:
            raise VfsProtocolError("el análisis xEdit Fase A es solo lectura y no admite mutation_targets")
        return cls(
            protocol_version=version,
            job_id=job,
            instance_id=instance,
            profile=profile_name,
            tool_id=tool,
            payload=parsed_payload,
            timeout_seconds=timeout,
            expected_fingerprint=_require_fingerprint(expected_fingerprint),
            mutation_targets=targets,
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "protocol_version": self.protocol_version,
            "job_id": self.job_id,
            "instance_id": self.instance_id,
            "profile": self.profile,
            "tool_id": self.tool_id,
            "payload": self.payload,
            "timeout_seconds": self.timeout_seconds,
            "expected_fingerprint": self.expected_fingerprint,
            "mutation_targets": [str(path) for path in self.mutation_targets],
        }


@dataclass(frozen=True, slots=True)
class VfsJobResult:
    """Resultado canónico del worker, incluidos evidencia y rollback."""

    protocol_version: int
    job_id: str
    success: bool
    message: str
    exit_code: int | None
    stdout: str
    stderr: str
    outputs: tuple[pathlib.Path, ...]
    rollback_state: str
    attestation: dict[str, JsonValue] | None
    tool_result: dict[str, JsonValue]

    @classmethod
    def from_dict(cls, raw: Mapping[str, object]) -> VfsJobResult:
        version = _require_protocol_version(raw.get("protocol_version"))
        job_id = _safe_component(raw.get("job_id"), field="job_id")
        success = raw.get("success")
        if type(success) is not bool:
            raise VfsProtocolError("success debe ser bool")
        message = _require_string(raw.get("message"), field="message", allow_empty=True)
        exit_code = raw.get("exit_code")
        if exit_code is not None and type(exit_code) is not int:
            raise VfsProtocolError("exit_code debe ser int o null")
        stdout = _require_string(raw.get("stdout"), field="stdout", allow_empty=True)
        stderr = _require_string(raw.get("stderr"), field="stderr", allow_empty=True)
        rollback = _require_string(raw.get("rollback_state"), field="rollback_state")
        if rollback not in ALLOWED_ROLLBACK_STATES:
            raise VfsProtocolError(f"rollback_state no permitido: {rollback!r}")
        raw_attestation = raw.get("attestation")
        attestation = None if raw_attestation is None else _mapping(raw_attestation, field="attestation")
        tool_result = _mapping(raw.get("tool_result", {}), field="tool_result")
        return cls(
            protocol_version=version,
            job_id=job_id,
            success=success,
            message=message,
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            outputs=_absolute_paths(raw.get("outputs"), field="outputs"),
            rollback_state=rollback,
            attestation=attestation,
            tool_result=tool_result,
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "protocol_version": self.protocol_version,
            "job_id": self.job_id,
            "success": self.success,
            "message": self.message,
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "outputs": [str(path) for path in self.outputs],
            "rollback_state": self.rollback_state,
            "attestation": self.attestation,
            "tool_result": self.tool_result,
        }


# ---------------------------------------------------------------------------
# Eventos mid-job de sesión (PR-586A)
# ---------------------------------------------------------------------------
#
# Un job de sesión NO es request→result terminal: el daemon necesita el PID del
# tool mientras sigue vivo (gate UIA + HITL de #590) y su código de salida antes
# de que el worker cierre su canal. Estos dos eventos viajan por el canal
# autenticado del worker (``type == "event"``) y son un contrato CERRADO: el
# conjunto permitido se congela por test y cualquier campo de más, de menos o de
# tipo distinto falla cerrado. El worker es el único emisor legítimo; el broker
# valida el detalle exacto antes de enrutar por ``job_id``.

VFS_SESSION_TOOL_STARTED = "tool_started"
VFS_SESSION_TOOL_EXIT = "tool_exit"

#: Eventos mid-job admitidos. Ampliarlo exige actualizar el ancla de enumeración
#: (``tests/test_vfs_execution_contracts.py``) y decidir el emisor/receptor.
ALLOWED_VFS_SESSION_EVENTS = frozenset({VFS_SESSION_TOOL_STARTED, VFS_SESSION_TOOL_EXIT})

#: Rango de un PID de Windows (DWORD). El piso excluye 0 y negativos.
_MAX_TOOL_PID = 0xFFFFFFFF

#: Windows entrega el exit code como DWORD sin signo; POSIX como ``-señal``.
_MIN_EXIT_CODE = -(2**31)
_MAX_EXIT_CODE = 2**32 - 1

_MENSAJE_PID = "tool_pid debe ser un entero positivo dentro del rango de un PID de Windows"
_MENSAJE_EXIT_CODE = "exit_code debe ser un entero dentro del rango de un código de salida (DWORD / señal POSIX)"


class VfsSessionEventError(VfsProtocolError):
    """Un evento mid-job no cumple el contrato cerrado de sesión."""


def _require_job_id(value: object) -> str:
    try:
        return _safe_component(value, field="job_id")
    except VfsProtocolError as exc:
        raise VfsSessionEventError(str(exc)) from exc


def _require_tool_pid(value: object) -> int:
    if type(value) is not int or not 0 < value <= _MAX_TOOL_PID:
        raise VfsSessionEventError(_MENSAJE_PID)
    return value


def _require_exit_code(value: object) -> int:
    if type(value) is not int or not _MIN_EXIT_CODE <= value <= _MAX_EXIT_CODE:
        raise VfsSessionEventError(_MENSAJE_EXIT_CODE)
    return value


@dataclass(frozen=True, slots=True)
class VfsToolStartedEvent:
    """El worker spawneó el tool: su PID ya existe y es estable para la sesión."""

    job_id: str
    tool_pid: int
    create_time: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "job_id", _require_job_id(self.job_id))
        object.__setattr__(self, "tool_pid", _require_tool_pid(self.tool_pid))
        if self.create_time is not None and (
            type(self.create_time) not in (float, int) or not math.isfinite(self.create_time) or self.create_time <= 0
        ):
            raise VfsProtocolError("create_time del tool inválido")

    def to_dict(self) -> dict[str, JsonValue]:
        datos: dict[str, JsonValue] = {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "type": "event",
            "event": VFS_SESSION_TOOL_STARTED,
            "job_id": self.job_id,
            "tool_pid": self.tool_pid,
        }
        if self.create_time is not None:
            datos["create_time"] = self.create_time
        return datos


@dataclass(frozen=True, slots=True)
class VfsToolExitEvent:
    """El tool terminó; ``exit_code`` es el del proceso, no el del worker."""

    job_id: str
    exit_code: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "job_id", _require_job_id(self.job_id))
        object.__setattr__(self, "exit_code", _require_exit_code(self.exit_code))

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "type": "event",
            "event": VFS_SESSION_TOOL_EXIT,
            "job_id": self.job_id,
            "exit_code": self.exit_code,
        }


VfsSessionEvent: TypeAlias = VfsToolStartedEvent | VfsToolExitEvent

#: Claves EXACTAS por evento. Cualquier clave de más es un schema desconocido.
_SESSION_EVENT_KEYS: dict[str, frozenset[str]] = {
    VFS_SESSION_TOOL_STARTED: frozenset({"protocol_version", "type", "event", "job_id", "tool_pid"}),
    VFS_SESSION_TOOL_EXIT: frozenset({"protocol_version", "type", "event", "job_id", "exit_code"}),
}


def parse_worker_event(raw: object) -> VfsSessionEvent:
    """Valida estrictamente un frame ``event`` del worker y lo tipa.

    Cada violación —versión, tipo de mensaje, nombre de evento, campos de más o
    de menos, tipos de campo— se convierte en :class:`VfsSessionEventError`, que
    el broker trata como violación de protocolo y falla cerrado.
    """
    try:
        if not isinstance(raw, Mapping):
            raise VfsProtocolError("el evento debe ser un objeto JSON")
        _require_protocol_version(raw.get("protocol_version"))
        if raw.get("type") != "event":
            raise VfsProtocolError(f"tipo de mensaje no permitido para un evento: {raw.get('type')!r}")
        nombre = raw.get("event")
        if not isinstance(nombre, str) or nombre not in ALLOWED_VFS_SESSION_EVENTS:
            raise VfsProtocolError(f"evento de sesión no permitido: {nombre!r}")
        claves = _SESSION_EVENT_KEYS[nombre]
        if nombre == VFS_SESSION_TOOL_STARTED and "create_time" in raw:
            if raw["create_time"] is None:
                raise VfsProtocolError("create_time del tool inválido")
            claves = claves | {"create_time"}
        if set(raw) != claves:
            inesperadas = sorted(set(raw) - claves)
            faltantes = sorted(claves - set(raw))
            raise VfsProtocolError(f"campos inválidos en {nombre}: inesperados={inesperadas} faltantes={faltantes}")
        if nombre == VFS_SESSION_TOOL_STARTED:
            return VfsToolStartedEvent(
                job_id=raw["job_id"], tool_pid=raw["tool_pid"], create_time=raw.get("create_time")
            )
        return VfsToolExitEvent(job_id=raw["job_id"], exit_code=raw["exit_code"])
    except VfsSessionEventError:
        raise
    except VfsProtocolError as exc:
        raise VfsSessionEventError(str(exc)) from exc
