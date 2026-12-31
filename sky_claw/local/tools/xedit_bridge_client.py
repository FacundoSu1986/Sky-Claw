"""Cliente del xEdit Bridge (auditoría nativa de SSEEdit, ADR 0018).

El bridge es un proceso aparte, con su propio laboratorio y gate de integridad. Sky-Claw no lo
importa: habla con él como cualquier cliente MCP, por stdio, en **una sesión por llamada**
(``initialize`` → ``notifications/initialized`` → ``tools/call``, poll con ``xedit_job`` y cierre de stdin, el servidor
termina solo). La admisión de un plugin real NO es una herramienta MCP del bridge: es su comando
``run_admit.py``, que Sky-Claw ejecuta solo después de una aprobación humana.

Todo falla cerrado: un servidor que no es el bridge, una versión fuera de rango, una respuesta que
no es JSON-RPC, un error RPC, un exit code distinto de 0 o un timeout levantan :class:`BridgeError`,
que nunca es un veredicto sobre el plugin.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import Any

from sky_claw.local.tools._process import IncompleteOutputError, OutputLimitExceededError, run_capture

PROTOCOLO_MCP = "2025-06-18"
NOMBRE_SERVIDOR = "xedit-bridge"
#: La auditoría y la admisión originales no cambiaron de contrato desde 1.1.0. El catálogo completo exige
#: 2.0.0: desde ahí se publica una vista previa por sus huellas y no un plan. Tope: < 3.
VERSION_MINIMA = (1, 1, 0)
VERSION_CATALOGO = (2, 0, 0)
VERSION_TOPE = (3, 0, 0)
#: Margen sobre el timeout del motor: hashes de integridad, carga de masters y cierre del bridge.
MARGEN_TIMEOUT_S = 60.0
TIMEOUT_ADMISION_S = 900.0
TIMEOUT_MINIMO, TIMEOUT_MAXIMO = 5, 120
#: Tope combinado de stdout/stderr capturados desde el bridge (evita acumulación sin límite de memoria).
LIMITE_BYTES_SALIDA = 8 * 1024 * 1024
#: Lista blanca mínima del entorno OS/runtime necesaria para Python ``-I -S -B`` y SSEEdit sin filtrar secretos.
#: Incluye ``USERNAME`` por la misma razón que la de Synthesis (usvfs 0.5.6.1 la lee sin chequear NULL en
#: cada proceso enganchado): hoy este bridge no corre bajo USVFS, pero ninguna lista blanca puede quedar
#: incompatible con él (ancla: ``tests/test_entorno_curado_usvfs_username.py``).
VARIABLES_ENTORNO_PERMITIDAS: frozenset[str] = frozenset(
    {
        "ALLUSERSPROFILE",
        "APPDATA",
        "COMMONPROGRAMFILES",
        "COMMONPROGRAMFILES(X86)",
        "COMSPEC",
        "HOME",
        "HOMEDRIVE",
        "HOMEPATH",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LOCALAPPDATA",
        "NUMBER_OF_PROCESSORS",
        "OS",
        "PATH",
        "PATHEXT",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER",
        "PROCESSOR_LEVEL",
        "PROCESSOR_REVISION",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PYTHONIOENCODING",
        "PYTHONUTF8",
        "SYSTEMDRIVE",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "TMPDIR",
        "USERNAME",
        "USERPROFILE",
        "WINDIR",
    }
)
#: Nombre de plugin sin ruta. Única fuente: lo reusan los modelos de parámetros de las dos
#: superficies (``schemas.py`` y ``tool_strategies``); sintaxis válida para ``re`` y para Pydantic.
PATRON_PLUGIN = r"^[^\\/:*?\"<>|\x00-\x1f]+\.(?:[eE][sS][mMpPlL])$"
_PLUGIN = re.compile(PATRON_PLUGIN)
#: Largo máximo del nombre tal como lo ve el operador (con sus escapes): tiene que entrar ENTERO en
#: el pedido de aprobación de las dos superficies (el gate de la GUI acota su detalle a 800).
LARGO_MAXIMO_NOMBRE_VISIBLE = 400
_INTERPRETE_WINDOWS = re.compile(r"python(?:\d+(?:\.\d+)*)?w?\.exe", re.IGNORECASE)
_INTERPRETE_POSIX = re.compile(r"python(?:\d+(?:\.\d+)*)?")
#: ``Default_Ignorable_Code_Point`` de Unicode (DerivedCoreProperties.txt): no se muestran, aunque Python
#: da por imprimibles a varios (marcas Mn como el COMBINING GRAPHEME JOINER, letras de relleno Lo).
_IGNORABLES_POR_DEFECTO = (
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x061C, 0x061C),
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x206F),
    (0x3164, 0x3164),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0),
    (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)


def _es_ignorable(c: str) -> bool:
    punto = ord(c)
    return any(desde <= punto <= hasta for desde, hasta in _IGNORABLES_POR_DEFECTO)


class BridgeError(RuntimeError):
    """Falla del bridge o del protocolo. Nunca es un veredicto sobre el plugin auditado."""


class ReciboAdmisionIlegibleError(BridgeError):
    """El proceso de admisión ya terminó, pero su stdout no es UTF-8 válido."""


def _es_interprete_python(comando: PurePath, *, windows: bool) -> bool:
    """``comando`` es un intérprete Python absoluto: ``python*.exe`` en Windows, ``python*`` en POSIX."""
    patron = _INTERPRETE_WINDOWS if windows else _INTERPRETE_POSIX
    return comando.is_absolute() and patron.fullmatch(comando.name) is not None


def nombre_visible(plugin: str) -> str:
    """``plugin`` tal como tiene que verlo el operador al aprobar: completo y sin ambigüedad.

    ``PATRON_PLUGIN`` acepta caracteres que no se ven o engañan a la vista: formato Unicode (un
    override de dirección como U+202E reordena lo que se muestra), espacios de ancho cero, NBSP,
    controles C1 y los ignorables por defecto que Python da por imprimibles (U+034F). Todo carácter
    no imprimible o ignorable se muestra escapado (``\\u202e``); como el patrón
    prohíbe la barra invertida, un escape nunca se confunde con texto del nombre. El nombre que se
    ejecuta NO cambia. Uno que no entra entero en el pedido se rechaza: no se aprueba a ciegas.
    """
    visible = "".join(
        c
        if c.isprintable() and not _es_ignorable(c)
        else (f"\\u{ord(c):04x}" if ord(c) <= 0xFFFF else f"\\U{ord(c):08x}")
        for c in plugin
    )
    if len(visible) > LARGO_MAXIMO_NOMBRE_VISIBLE:
        raise ValueError(
            f"el nombre del plugin no se puede mostrar entero para aprobarlo ({len(visible)} caracteres visibles)"
        )
    return visible


@dataclass(frozen=True)
class InstalacionBridge:
    """Instalación del bridge: su intérprete, su carpeta ``BridgeTrabajo`` y el env que declara.

    ``entorno`` son las variables que el bridge pide para su proceso (sus ``TEMP``/``APPDATA``
    dentro del laboratorio); se SUMAN únicamente a la lista blanca OS/runtime permitida.
    """

    python: Path
    raiz: Path
    entorno: dict[str, str] = field(default_factory=dict)

    @property
    def config(self) -> Path:
        return self.raiz / "config.json"

    @classmethod
    def desde_raiz(cls, raiz: Path) -> InstalacionBridge:
        """Instalación a partir de su carpeta ``BridgeTrabajo``, lanzada como el propio bridge declara.

        El instalador del bridge escribe en ``codex-mcp.example.toml`` el arranque exacto: comando
        (Python 3.11 del sistema, fuera del sandbox de Sky-Claw), args, cwd y env. Leerlo de ahí evita
        una segunda variable de entorno —una segunda fuente de verdad— y que ese intérprete tenga que
        saltarse el ``PathValidator``. Se adopta COMPLETO: los args declarados tienen que ser
        EXACTAMENTE los que Sky-Claw ejecuta (:meth:`comando`) y el cwd, si se declara, la propia raíz.
        Tomar solo una parte lanzaría el bridge distinto de como se validó.
        """
        import tomllib

        toml = raiz / "codex-mcp.example.toml"
        try:
            servidor = tomllib.loads(toml.read_text(encoding="utf-8"))["mcp_servers"]["xedit_bridge_local"]
            comando, args = Path(servidor["command"]), servidor["args"]
            cwd, entorno = servidor.get("cwd"), servidor.get("env", {})
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise BridgeError(f"no se pudo leer el intérprete del xEdit Bridge desde {toml}: {exc}") from exc
        if not isinstance(entorno, dict) or not all(
            isinstance(clave, str) and isinstance(valor, str) for clave, valor in entorno.items()
        ):
            raise BridgeError(f"el env de {toml} no es un mapa de texto a texto")
        if not _es_interprete_python(comando, windows=os.name == "nt"):
            raise BridgeError(f"el comando del xEdit Bridge no es un intérprete Python absoluto: {comando}")
        instalacion = cls(python=comando, raiz=raiz, entorno=dict(entorno))
        esperados = [Path(a) for a in instalacion.comando("run_mcp.py")[1:]]
        if (
            not isinstance(args, list)
            or not all(isinstance(a, str) for a in args)
            or [Path(a) for a in args] != esperados
        ):
            raise BridgeError(
                f"{toml} describe otra instalación del bridge o un arranque distinto del que se ejecuta "
                f"(se esperaba {[str(a) for a in esperados]})"
            )
        if cwd is not None and (not isinstance(cwd, str) or Path(cwd) != raiz):
            raise BridgeError(f"el cwd de {toml} no es la raíz de esta instalación ({raiz}): {cwd!r}")
        instalacion.validar()
        return instalacion

    def validar(self) -> None:
        if not self.python.is_file():
            raise BridgeError(f"Python del xEdit Bridge no encontrado: {self.python}")
        for nombre in ("run_mcp.py", "run_admit.py", "config.json"):
            if not (self.raiz / nombre).is_file():
                raise BridgeError(f"Instalación del xEdit Bridge incompleta: falta {nombre} en {self.raiz}")

    def comando(self, script: str, *args: str) -> list[str]:
        # -I -S -B: el mismo arranque aislado y sin bytecode que documenta el bridge.
        # Incluso un run_admit antiguo que use print sin escapar Unicode debe emitir UTF-8 por el pipe.
        modo = ["-X", "utf8"] if script == "run_admit.py" else []
        return [str(self.python), "-I", "-S", "-B", *modo, str(self.raiz / script), str(self.config), *args]


@dataclass(frozen=True)
class RespuestaAuditoria:
    """Respuesta cruda del bridge a ``xedit_check`` y la versión que declaró el servidor."""

    payload: dict[str, Any]
    version: str


def validar_plugin(nombre: str) -> str:
    """Nombre de plugin sin ruta (``.esm``/``.esp``/``.esl``); cualquier otra cosa se rechaza."""
    if (
        not isinstance(nombre, str)
        or not _PLUGIN.fullmatch(nombre)
        or Path(nombre).name != nombre
        or nombre.strip() != nombre
    ):
        raise ValueError(f"nombre de plugin inválido: {nombre!r}")
    return nombre


def _validar_componente(tipo: str, valor: str) -> str:
    if not valor or valor in (".", "..") or any(c in valor for c in "\\/:") or valor.strip() != valor:
        raise ValueError(f"{tipo} de MO2 inválido: {valor!r}")
    return valor


def _version(texto: Any) -> tuple[int, int, int]:
    partes = str(texto).split(".")
    if len(partes) != 3 or not all(p.isdigit() for p in partes):
        raise BridgeError(f"versión del xEdit Bridge ilegible: {texto!r}")
    return int(partes[0]), int(partes[1]), int(partes[2])


def _decodificar(salida: bytes, *, utf8_estricto: bool = False) -> str:
    """MCP y admisión exigen UTF-8. Solo stderr y la consola de bridge.py admiten cp1252."""
    try:
        return salida.decode("utf-8")
    except UnicodeDecodeError as exc:
        if utf8_estricto:
            raise BridgeError("la salida del xEdit Bridge no es UTF-8 válido") from exc
        return salida.decode("cp1252", errors="replace")


def _construir_entorno(extra: Mapping[str, str]) -> dict[str, str]:
    """Arma el entorno mínimo permitido para el bridge sin heredar secretos de Sky-Claw."""
    entorno: dict[str, str] = {
        clave: valor for clave, valor in os.environ.items() if clave.upper() in VARIABLES_ENTORNO_PERMITIDAS
    }
    if os.name == "nt":
        # En Windows los nombres son case-insensitive: reemplazar por clave normalizada evita duplicados.
        por_nombre = {clave.upper(): clave for clave in entorno}
        for clave, valor in extra.items():
            previa = por_nombre.get(clave.upper())
            if previa is not None and previa != clave:
                entorno.pop(previa, None)
            entorno[clave] = valor
            por_nombre[clave.upper()] = clave
    else:
        entorno.update(extra)
    return entorno


async def _ejecutar(
    instalacion: InstalacionBridge,
    comando: list[str],
    *,
    timeout: float,
    entrada: bytes | None = None,
    responder: Callable[[bytes], bytes | None] | None = None,
) -> tuple[bytes, str, int]:
    entorno = _construir_entorno(instalacion.entorno)
    try:
        stdout, stderr, codigo = await run_capture(
            comando,
            timeout=timeout,
            cwd=str(instalacion.raiz),
            input_bytes=entrada,
            on_stdout_line=responder,
            env=entorno,
            require_job=True,
            max_output_bytes=LIMITE_BYTES_SALIDA,
        )
    except TimeoutError as exc:
        raise BridgeError(
            f"el xEdit Bridge superó el tiempo límite ({timeout:.0f} s); el proceso fue terminado"
        ) from exc
    except IncompleteOutputError as exc:
        raise BridgeError("respuesta MCP truncada al cerrar la salida de xEdit Bridge") from exc
    except OutputLimitExceededError as exc:
        raise BridgeError(f"respuesta de xEdit Bridge demasiado grande: {exc}") from exc
    except OSError as exc:  # ejecutable ausente, acceso denegado, estado indeterminado de run_capture
        raise BridgeError(f"no se pudo lanzar el xEdit Bridge: {exc}") from exc
    return stdout, _decodificar(stderr), codigo


async def auditar_plugin(
    instalacion: InstalacionBridge,
    plugin: str,
    *,
    timeout: int,
    margen_s: float = MARGEN_TIMEOUT_S,
) -> RespuestaAuditoria:
    """Ejecuta ``xedit_check(plugin, profile="admitted")`` en una sesión MCP propia."""
    plugin = validar_plugin(plugin)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not TIMEOUT_MINIMO <= timeout <= TIMEOUT_MAXIMO:
        raise ValueError(f"timeout fuera de rango ({TIMEOUT_MINIMO}-{TIMEOUT_MAXIMO} s): {timeout!r}")
    return await llamar_mcp(
        instalacion,
        "xedit_check",
        {"plugin": plugin, "profile": "admitted", "max_errors": 500, "timeout": timeout},
        plazo=timeout + margen_s,
        auditoria_legacy=True,
    )


def _linea(mensaje: dict[str, Any]) -> bytes:
    linea = json.dumps(mensaje, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if len(linea) >= 1024 * 1024:
        raise BridgeError("el pedido excede el límite de una línea MCP")
    return (linea + "\n").encode("utf-8")


async def llamar_mcp(
    instalacion: InstalacionBridge,
    nombre: str,
    argumentos: dict[str, Any],
    *,
    plazo: float,
    auditoria_legacy: bool = False,
) -> RespuestaAuditoria:
    """Una sesión por operación. Cada xedit_job usa el proceso que creó el trabajo."""

    instalacion.validar()
    inicio = _linea(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOLO_MCP,
                "capabilities": {},
                "clientInfo": {"name": "sky-claw", "version": "1"},
            },
        }
    )
    esperado = 1
    version = ""
    trabajo = None
    # El informe de una vista siempre viene en páginas, aunque no haya nada recortado.
    recorte = _Recorte(nombre, dict(argumentos)) if nombre == "xedit_patch_details" else None
    final: RespuestaAuditoria | None = None

    def pedir(tool: str, params: dict[str, Any]) -> bytes:
        nonlocal esperado
        esperado += 1
        return _linea(
            {"jsonrpc": "2.0", "id": esperado, "method": "tools/call", "params": {"name": tool, "arguments": params}}
        )

    def responder(linea: bytes) -> bytes | None:
        nonlocal version, final, trabajo, recorte
        try:
            respuesta = json.loads(_decodificar(linea, utf8_estricto=True))
        except (ValueError, RecursionError) as exc:
            raise BridgeError("línea MCP inválida") from exc
        if not isinstance(respuesta, dict) or respuesta.get("jsonrpc") != "2.0":
            raise BridgeError("respuesta JSON-RPC inválida")
        ident = respuesta.get("id")
        if type(ident) is not int or ident != esperado or final is not None:
            raise BridgeError("id JSON-RPC inesperado o repetido")
        if "error" in respuesta:
            raise BridgeError(f"error JSON-RPC del xEdit Bridge: {respuesta['error']}")
        resultado = respuesta.get("result")
        if ident == 1:
            info = _objeto(_objeto(resultado).get("serverInfo"))
            if info.get("name") != NOMBRE_SERVIDOR:
                raise BridgeError("el servidor no es el xEdit Bridge")
            version = str(info.get("version"))
            minima = VERSION_MINIMA if auditoria_legacy else VERSION_CATALOGO
            if not minima <= _version(version) < VERSION_TOPE:
                raise BridgeError(
                    f"versión del xEdit Bridge no soportada: {version}, se requiere >= {'.'.join(map(str, minima))} y <3"
                )
            params = argumentos
            if auditoria_legacy and _version(version) >= (1, 6, 0):
                # «admitted» puede seleccionar el último snapshot desde 1.6.
                params = {**argumentos, "profile": argumentos["plugin"]}
            return _linea({"jsonrpc": "2.0", "method": "notifications/initialized"}) + pedir(nombre, params)
        entrega = _resultado_mcp(resultado, version)
        payload = entrega.payload
        if recorte is not None:
            cursor = recorte.sumar(payload)
            if cursor is not None:
                return pedir(recorte.tool, {**recorte.clave, "cursor": cursor})
            final = RespuestaAuditoria(payload=recorte.completar(), version=version)
            return None
        if payload.get("status") == "running":
            job = payload.get("job_id")
            if (
                not payload["ok"]
                or payload.get("tool") != nombre
                or not isinstance(job, str)
                or not re.fullmatch(r"[a-f0-9]{12}", job)
                or (trabajo is not None and job != trabajo)
                or esperado > 256
            ):
                raise BridgeError("el bridge devolvió un trabajo inválido")
            trabajo = job
            return pedir("xedit_job", {"job_id": job})
        # Un informe nativo recortado no se rearma: no acredita la auditoría y hay que repetirla.
        recorte = None if nombre == "xedit_check" else _Recorte.de(payload)
        if recorte is not None:
            return pedir(recorte.tool, dict(recorte.clave))
        final = entrega
        return None

    stdout, stderr, codigo = await _ejecutar(
        instalacion,
        instalacion.comando("run_mcp.py"),
        timeout=plazo,
        entrada=inicio,
        responder=responder,
    )
    _decodificar(stdout, utf8_estricto=True)
    if codigo != 0:
        raise BridgeError(f"el xEdit Bridge terminó con código {codigo}: {stderr.strip()[-300:]}")
    if final is None:
        raise BridgeError("el xEdit Bridge no devolvió un resultado final")
    return final


@dataclass
class _Recorte:
    """Una respuesta que el bridge recortó y guardó entera, para pedirla por páginas en la misma sesión.

    Las vistas previas salen por ``xedit_patch_details``, que entrega ``review_token`` recién en la última
    página, y el resto por ``xedit_result``. Una página fuera de lugar o un total que no cierra es un error.
    """

    tool: str
    clave: dict[str, str]
    partes: list[str] = field(default_factory=list)
    leidos: int = 0
    total: int | None = None
    token: str | None = None

    @classmethod
    def de(cls, payload: dict[str, Any]) -> _Recorte | None:
        if payload.get("mcp_response_truncated") is not True:
            return None
        preview = _objeto(payload.get("untrusted_data")).get("preview_id")
        if isinstance(preview, str) and re.fullmatch(r"[a-f0-9]{16}", preview):
            return cls("xedit_patch_details", {"preview_id": preview})
        resultado = payload.get("result_id")
        if isinstance(resultado, str) and re.fullmatch(r"[a-f0-9]{32}", resultado):
            return cls("xedit_result", {"result_id": resultado})
        return None

    def sumar(self, payload: dict[str, Any]) -> str | None:
        """Agrega una página y devuelve el cursor de la siguiente, o ``None`` si era la última."""
        if payload["ok"] is not True and payload.get("errors"):
            raise BridgeError(f"el xEdit Bridge no entregó la respuesta completa: {payload['errors']}")
        datos = _objeto(payload.get("untrusted_data"))
        parte, total, cursor = datos.get("chunk"), datos.get("total_chars"), datos.get("next_cursor")
        if (
            payload["ok"] is not True
            or payload.get("mcp_response_truncated", False) is not False
            or not isinstance(parte, str)
            or not parte
            or type(total) is not int
            or self.total not in (None, total)
            or type(datos.get("offset")) is not int
            or datos["offset"] != self.leidos
            or not (cursor is None or isinstance(cursor, str))
            or any(datos.get(k) != v for k, v in self.clave.items())
        ):
            raise BridgeError("no se pudo recuperar la respuesta completa del xEdit Bridge")
        self.partes.append(parte)
        self.leidos += len(parte)
        self.total = total
        if (cursor is None) != (self.leidos == total):
            raise BridgeError("la respuesta recuperada del xEdit Bridge no coincide con su tamaño")
        self.token = datos.get("review_token")
        return cursor

    def completar(self) -> dict[str, Any]:
        try:
            entero = json.loads("".join(self.partes))
        except (ValueError, RecursionError) as exc:
            raise BridgeError("la respuesta recuperada del xEdit Bridge no es JSON") from exc
        if not isinstance(entero, dict):
            raise BridgeError("la respuesta recuperada del xEdit Bridge no es un objeto")
        if self.tool == "xedit_patch_details":
            return {"ok": True, "untrusted_data": {**entero, "review_complete": True, "review_token": self.token}}
        if not isinstance(entero.get("ok"), bool):
            raise BridgeError("la respuesta recuperada del xEdit Bridge no trae un ok booleano")
        return entero


def _resultado_mcp(resultado: Any, version: str) -> RespuestaAuditoria:
    if not isinstance(resultado, dict):
        raise BridgeError("respuesta del bridge con forma inesperada")
    contenido, es_error = resultado.get("content"), resultado.get("isError")
    if (
        not isinstance(es_error, bool)
        or not isinstance(contenido, list)
        or len(contenido) != 1
        or not isinstance(contenido[0], dict)
        or contenido[0].get("type") != "text"
        or not isinstance(contenido[0].get("text"), str)
    ):
        raise BridgeError("respuesta del bridge con forma inesperada")
    try:
        payload = json.loads(contenido[0]["text"])
    except (ValueError, RecursionError) as exc:
        raise BridgeError("el resultado del bridge no es JSON") from exc
    if not isinstance(payload, dict):
        raise BridgeError("el resultado del bridge no es un objeto")
    ok = payload.get("ok")
    if not isinstance(ok, bool):
        raise BridgeError("el resultado del bridge no trae un ok booleano: no hay veredicto")
    # Contrato del bridge (mcp_server._text_result): isError == not ok. Un veredicto negativo (chequeo
    # incompleto, plugin no admitido) viaja con isError=true y SE LEE; la incoherencia es un protocolo roto.
    if es_error is ok:
        raise BridgeError("respuesta del bridge incoherente: isError no coincide con ok")
    return RespuestaAuditoria(payload=payload, version=version)


def _objeto(valor: Any) -> dict[str, Any]:
    """Un objeto JSON del protocolo; cualquier otra forma cuenta como vacío (y falla en la validación)."""
    return valor if isinstance(valor, dict) else {}


async def admitir_plugin(
    instalacion: InstalacionBridge,
    mo2: Path,
    perfil: str,
    plugin: str,
    *,
    timeout_s: float = TIMEOUT_ADMISION_S,
) -> dict[str, Any]:
    """Ejecuta ``run_admit.py`` (copia el plugin y sus masters al laboratorio del bridge; MO2 no se toca).

    Devuelve el JSON del bridge tal cual: ``ok=False`` es un rechazo de dominio (p. ej. un master
    faltante), no una excepción. Solo debe llamarse después de una aprobación humana.
    """
    plugin = validar_plugin(plugin)
    return await _admitir(instalacion, mo2, perfil, ["--plugin", plugin], timeout_s)


async def admitir_snapshot(
    instalacion: InstalacionBridge, mo2: Path, perfil: str, idioma: str | None
) -> dict[str, Any]:
    """Copia el perfil completo al laboratorio tras la aprobación del operador."""
    opciones = ["--snapshot"]
    if idioma:
        opciones.extend(["--language", idioma])
    return await _admitir(instalacion, mo2, perfil, opciones, 1800)


async def _admitir(
    instalacion: InstalacionBridge, mo2: Path, perfil: str, opciones: list[str], timeout_s: float
) -> dict[str, Any]:
    perfil = _validar_componente("perfil", perfil)
    instalacion.validar()
    stdout, _, codigo = await _ejecutar(
        instalacion,
        instalacion.comando("run_admit.py", "--mo2", str(mo2), "--profile", perfil, *opciones),
        timeout=timeout_s,
    )
    try:
        texto = stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ReciboAdmisionIlegibleError("el recibo de admisión no es UTF-8 válido") from exc
    lineas = [linea for linea in texto.splitlines() if linea.strip()]
    try:
        datos = json.loads(lineas[-1]) if lineas else None
    except json.JSONDecodeError:
        datos = None
    if not isinstance(datos, dict) or not isinstance(datos.get("ok"), bool):
        raise BridgeError(f"run_admit.py no devolvió JSON (código {codigo}): {texto.strip()[-300:]}")
    if datos["ok"] and codigo != 0:
        raise BridgeError(f"run_admit.py informó ok con código {codigo}")
    return datos


async def ejecutar_consola(instalacion: InstalacionBridge, args: list[str]) -> int:
    """Solo para la terminal local. El parser de la instalación sigue siendo la autoridad."""
    if args[0] == "mcp":
        # El servidor es interactivo: el proceso de consola entrega sus descriptores al bridge.
        if len(args) != 1:
            raise BridgeError("mcp usa la instalación configurada, sin argumentos adicionales")
        os.chdir(instalacion.raiz)
        os.execve(instalacion.python, instalacion.comando("run_mcp.py"), _construir_entorno(instalacion.entorno))
    es_admision = args[0] == "admit"
    if es_admision:
        comando = instalacion.comando("run_admit.py", *args[1:])
    else:
        comando = [str(instalacion.python), "-I", "-S", "-B", str(instalacion.raiz / "bridge.py"), *args]
    # La ayuda de bridge.py puede venir en cp1252. run_admit.py arranca en modo UTF-8.
    stdout, errores, codigo = await _ejecutar(instalacion, comando, timeout=6000)
    if errores:
        print(errores.replace("\r\n", "\n"), file=sys.stderr, end="")
    try:
        salida = _decodificar(stdout, utf8_estricto=es_admision)
    except BridgeError as exc:
        print(exc, file=sys.stderr)
        return codigo or 1
    if salida:
        print(salida.replace("\r\n", "\n"), end="")
    return codigo


__all__ = [
    "ejecutar_consola",
    "LARGO_MAXIMO_NOMBRE_VISIBLE",
    "PATRON_PLUGIN",
    "BridgeError",
    "ReciboAdmisionIlegibleError",
    "InstalacionBridge",
    "RespuestaAuditoria",
    "admitir_plugin",
    "admitir_snapshot",
    "llamar_mcp",
    "auditar_plugin",
    "nombre_visible",
    "validar_plugin",
]
