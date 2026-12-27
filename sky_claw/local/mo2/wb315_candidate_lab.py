"""Receta cerrada del candidato integral, exclusivamente en la VM descartable.

No importa el motor GPL. El mismo EXE de aplicación posee broker y workers;
el sidecar GPL se invoca por su handler y pin específicos.
"""

from __future__ import annotations

import argparse
import asyncio
import configparser
import contextlib
import copy
import ctypes
import hashlib
import json
import math
import os
import pathlib
import shutil
import socket
import stat
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Coroutine, Iterator, Mapping
from typing import Any

from sky_claw.local.mo2 import wb315_heavy_fixture as heavy
from sky_claw.local.mo2 import wb315_lista_ampliada as ampliada
from sky_claw.local.mo2 import wb315_lista_representativa as representativa
from sky_claw.local.mo2 import wb315_portable as port
from sky_claw.local.mo2 import wb315_transaction as transaction
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import portable
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.protocol import JOB_LIST_V1, WB315_PIN_NAME
from sky_claw.local.mo2.wrye_bash_contract import _path, wrye_mutation_targets
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME as PATCH
from sky_claw.sin_consola import creationflags_sin_consola

EVIDENCE = pathlib.Path("C:/SkyClaw_Spike_Sandbox/spike-headless-wb/evidence")
# Con LocalSettings=true, MO2 2.5.2 abre un aviso modal si falta cualquiera de los INI del juego.
_PROFILE_INIS = {
    "Skyrim.ini": "[General]\nsLanguage=ENGLISH\n",
    "SkyrimPrefs.ini": "[General]\nsLanguage=ENGLISH\n",
    "SkyrimCustom.ini": "[General]\n",
}
SCENARIOS = ("merge", "delev", "delev-control", "relev", "relev-control")
# El escenario pesado es SOLO de laboratorio (variante instrumentada): deriva de `merge` y no figura en la matriz validada.
LAB_SCENARIOS = (*SCENARIOS, heavy.HEAVY_SCENARIO)
CASES = (
    "build",
    "cancel",
    "timeout",
    "timeout-active",
    "cancel-active",
    "drift",
    "disconnect",
    "unexpected-write",
    "profile-drift",
    "preflight",
)
# Una sola definición de las familias de casos: producto (Stage 6 en VM), con fase (sólo laboratorio
# instrumentado) y preflight. El binding de producto y el CLI se anclan a PRODUCT_AUDIT_CASES.
PRODUCT_AUDIT_CASES = ("build", "cancel", "timeout", "drift", "disconnect", "unexpected-write", "profile-drift")
PHASE_CASES = ("timeout-active", "cancel-active")
# Fases del motor, en orden. H3 (host, 12 corridas): ≈96 % de la vida del sidecar es arranque/imports antes de
# scan_start; scan→build_done ≈ 8 ms. `engine_boot` (primer módulo de WB que importa build()) abre la ventana larga.
PHASE_ORDER = {"engine_boot": 0, "scan_start": 1, "build_start": 2, "build_done": 3}
# Veredicto atestiguado por la última fase vigente; build_done nunca atestigua (el motor ya terminó el build).
ATTESTED_VERDICTS = {"engine_boot": "ATTESTED_BOOT", "scan_start": "ATTESTED_SCAN", "build_start": "ATTESTED_BUILD"}
# Archivos de Mopy que lleva la instrumentación (una fase se marca en exactamente uno de ellos).
INSTRUMENTED_FILES = ("bash/bass.py", "bash/patcher/patch_files.py")
# Margen de las cotas de fase: time.time() de Windows resuelve 15,6 ms y el append+fsync del marcador no es instantáneo.
PHASE_MARGIN_SECONDS = 0.05
CANCEL_ACTIVE_WAIT_SECONDS = 120.0
# cancel-active dispara en el arranque: scan_start→build_done dura milisegundos y casi siempre habría un build_done
# antes del kill (la gracia cooperativa del broker es de 0,5 s).
CANCEL_ACTIVE_TRIGGER = "engine_boot"
LAB_VARIANT = "WB315_LL_TIMEOUT_ACTIVE_LAB"
VARIANT_FILE = "lab-variant.json"
PHASE_MARKER = "# SKYCLAW-LAB-PHASE-V2"
MO2_AUDIT_SHA256 = "2338a2ac324975017cc852461bb61506a0d4d694d35a27525d95feda4d1e5d36"
USVFS_AUDIT_SHA256 = {
    "usvfs_x64.dll": "140acbabcd13bc7234cb03138ab987c7f468d3b0915301608ba70c6625c31132",
    "usvfs_x86.dll": "6d353baeb32b7056d7aaab7bab4822ab013db38eb617ab3e763b02639db4523e",
    "usvfs_proxy_x64.exe": "9ae95a81ef3d0b7a3cb6284695a220a4d319d7e8118c4ca2fa73b53e0715827d",
    "usvfs_proxy_x86.exe": "b8f99df60626083c602a0d78b895739a1b361aa45befc320e2febeecdce2012f",
}


def digest(path: pathlib.Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def validate_native_mo2(mo2: pathlib.Path) -> None:
    """Los cinco binarios forman una admisión; no aceptar hermanos obsoletos."""
    ruta_de_sesion(mo2)
    for name, expected in {"ModOrganizer.exe": MO2_AUDIT_SHA256, **USVFS_AUDIT_SHA256}.items():
        path = mo2 / name
        regular(path)
        if not path.is_file() or digest(path) != expected:
            raise ValueError(f"drift de MO2/USVFS: {name}")


def native_launch_config(root: pathlib.Path, mo2: pathlib.Path, game: pathlib.Path) -> dict[str, str]:
    for path in (root, mo2, game):
        ruta_de_sesion(path)
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("configuración nativa fuera del laboratorio")
    validate_native_mo2(mo2)
    extra: dict[str, str] = {}
    sesion = port.actual()
    if sesion is not None:
        if sesion.salida is None or sesion.raiz != root:
            raise ValueError("la preparación en frío no habilita el proveedor")
        if portable.verificar_instancia(root, mo2, game) != sesion.run_id:
            raise ValueError("instancia ajena a esta sesión física")
        extra["portable_launch"] = sesion.salida.lanzamiento
    return {
        **extra,
        "provider_path": str(mo2 / "usvfs_x64.dll"),
        "provider_sha256": USVFS_AUDIT_SHA256["usvfs_x64.dll"],
        "mo2_sha256": MO2_AUDIT_SHA256,
        "sandbox_root": str(root),
        "game_path": str(game),
    }


def install_native_bridge(root: pathlib.Path, mo2: pathlib.Path, run: pathlib.Path, broker: Any) -> None:
    from sky_claw.app.security.file_permissions import restrict_to_owner
    from sky_claw.local.mo2.bridge_installer import MO2BridgeInstaller
    from sky_claw.local.mo2.vfs_broker import vfs_instance_id

    config = native_launch_config(root, mo2, run / "game")
    bundle = MO2BridgeInstaller().install(
        mo2_root=mo2,
        worker_executable=pathlib.Path(sys.executable),
        worker_prefix=("--vfs-worker",),
        descriptor_path=broker.descriptor_path,
        instance_id=vfs_instance_id(mo2),
    )
    path = bundle / "bridge_config.json"
    effective = read(path)
    effective["native_launch"] = config
    write(path, effective)
    restrict_to_owner(path)


def regular(path: pathlib.Path) -> None:
    for p in (path, *path.parents):
        try:
            info = p.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("reparse no permitido")
        if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
            raise ValueError("hardlink no permitido")


def read(path: pathlib.Path) -> dict[str, Any]:
    regular(path)
    if path.stat().st_size >= 2 * 1024 * 1024:
        raise ValueError("metadata demasiado grande")

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("clave duplicada")
            result[key] = value
        return result

    document: object = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if not isinstance(document, dict):
        raise ValueError("el documento JSON no es un objeto")
    return document


def _scenario_recipes(matrix: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Devuelve sólo escenarios que son objetos: la matriz se valida, no se confía en ella."""
    scenarios = matrix.get("scenarios")
    if not isinstance(scenarios, list):
        raise ValueError("la matriz no declara una lista de escenarios")
    recipes: list[dict[str, Any]] = []
    for item in scenarios:
        if not isinstance(item, dict):
            raise ValueError("escenario de la matriz sin forma de objeto")
        recipes.append(item)
    return recipes


def scenario_recipe(matrix: Mapping[str, Any], scenario: str) -> dict[str, Any]:
    """Única derivación de la receta de un escenario; todo lector de recetas del laboratorio pasa por aquí.

    ``merge-heavy`` no existe en la matriz validada (``validate_catalog`` exige 5 escenarios y ``record_count == 3``): se
    deriva en memoria de ``merge`` cambiando solo el hash del plugin base. Mismo baseline y misma matriz semántica porque el
    relleno son registros nuevos sin conflicto (paridad verificada contra el motor real, ver wb315_heavy_fixture).
    """
    wanted = heavy.HEAVY_BASE_SCENARIO if scenario == heavy.HEAVY_SCENARIO else scenario
    recipe = next((item for item in _scenario_recipes(matrix) if item["scenario"] == wanted), None)
    if scenario not in LAB_SCENARIOS or recipe is None:
        raise ValueError("el escenario solicitado no está en la matriz")
    if scenario != heavy.HEAVY_SCENARIO:
        return recipe
    derived = copy.deepcopy(recipe)
    if heavy.HEAVY_BASE_PLUGIN not in derived.get("expected_inputs", {}):
        raise ValueError("la receta base no declara el plugin que se rellena")
    derived["scenario"] = scenario
    derived["expected_inputs"][heavy.HEAVY_BASE_PLUGIN] = heavy.HEAVY_BASE_SHA256
    return derived


def materialize_inputs(
    fixtures: pathlib.Path, scenario: str, recipe: Mapping[str, Any], destination: pathlib.Path
) -> None:
    """Copia los inputs de la receta verificando cada hash; el plugin base pesado se genera y se verifica contra su pin."""
    base_scenario = heavy.HEAVY_BASE_SCENARIO if scenario == heavy.HEAVY_SCENARIO else scenario
    for name, sha in recipe["expected_inputs"].items():
        source = fixtures / base_scenario / name
        if scenario == heavy.HEAVY_SCENARIO and name == heavy.HEAVY_BASE_PLUGIN:
            regular(source)
            body = heavy.build_heavy_base(source.read_bytes(), heavy.HEAVY_PER_SIGNATURE)
            if hashlib.sha256(body).hexdigest() != sha:
                raise ValueError("fixture alterado")
            (destination / name).write_bytes(body)
            continue
        if digest(source) != sha:
            raise ValueError("fixture alterado")
        shutil.copy2(source, destination / name)


def _phase_helper(time_module: str) -> str:
    """Función que agrega un evento al log (append + flush + fsync) si el entorno lo pide; sin entorno no hace nada."""
    return (
        "def _skyclaw_lab_phase(_skyclaw_name):\n"
        "    _skyclaw_path = _skyclaw_lab_os.environ.get('SKYCLAW_LAB_PHASE_FILE')\n"
        "    _skyclaw_tok = _skyclaw_lab_os.environ.get('SKYCLAW_LAB_PHASE_TOKEN', '')\n"
        "    if not _skyclaw_path:\n"
        "        return\n"
        "    with open(_skyclaw_path, 'a', encoding='utf-8') as _skyclaw_fh:\n"
        f"        _skyclaw_fh.write(_skyclaw_lab_json.dumps({{'phase': _skyclaw_name, 'ts': {time_module}.time(), "
        f"'mono_ns': {time_module}.perf_counter_ns(), 'token': _skyclaw_tok}}, sort_keys=True) + '\\n')\n"
        "        _skyclaw_fh.flush()\n"
        "        _skyclaw_lab_os.fsync(_skyclaw_fh.fileno())\n"
    )


def _instrument_patch_files(source: str) -> str:
    """Marca scan_start / build_start / build_done en PatchFile. Idempotente; texto inesperado => ValueError."""
    if PHASE_MARKER in source:
        if _instrumented_ok(source):
            return source
        raise ValueError("instrumentación preexistente desconocida")
    imports = "import re\nimport time\n"
    if source.count(imports) != 1:
        raise ValueError("cabecera del motor distinta de la admitida")
    source = source.replace(imports, "import json as _skyclaw_lab_json\nimport os as _skyclaw_lab_os\n" + imports, 1)
    anchor = "from typing import Self\n"
    if source.count(anchor) != 1:
        raise ValueError("bloque de imports del motor distinto del admitido")
    source = source.replace(anchor, anchor + PHASE_MARKER + "\n\n\n" + _phase_helper("time"), 1)
    for signature, phase in (
        ("    def scanLoadMods(self,progress):", "scan_start"),
        ("    def buildPatch(self,log,progress):", "build_start"),
        ("    def set_attributes(self, *, was_split=False, split_part=0):", "build_done"),
    ):
        if source.count(signature) != 1:
            raise ValueError(f"ancla del motor ausente o repetida: {phase}")
        source = source.replace(signature, signature + f"\n        _skyclaw_lab_phase({phase!r})", 1)
    return source


# bass.py es el primer módulo de WB que importa ll315.build.build(): su carga marca el comienzo del arranque.
_BOOT_ANCHOR = "import copy\nfrom typing import TYPE_CHECKING, NewType\n"


def _instrument_boot(source: str) -> str:
    """Marca engine_boot al importarse bass.py. Idempotente; texto inesperado => ValueError."""
    if PHASE_MARKER in source:
        if _boot_instrumented_ok(source):
            return source
        raise ValueError("instrumentación preexistente desconocida en bass.py")
    if source.count(_BOOT_ANCHOR) != 1:
        raise ValueError("cabecera de bass.py distinta de la admitida")
    block = (
        "import json as _skyclaw_lab_json\n"
        "import os as _skyclaw_lab_os\n"
        "import time as _skyclaw_lab_time\n"
        f"{PHASE_MARKER}\n\n\n"
        f"{_phase_helper('_skyclaw_lab_time')}\n\n"
        f"_skyclaw_lab_phase({'engine_boot'!r})\n"
    )
    return source.replace(_BOOT_ANCHOR, _BOOT_ANCHOR + block, 1)


def instrument_engine(mopy: pathlib.Path) -> None:
    """Instrumentación de laboratorio, determinista, idempotente y atómica.

    Sólo agrega marcadores de fase gateados por ``SKYCLAW_LAB_PHASE_FILE``; no toca
    ``mergers.py`` ni cambia ninguna decisión del motor. Aplicarla dos veces a la
    misma fuente admitida devuelve exactamente los mismos bytes. Valida los anclajes de
    TODOS los archivos antes de escribir cualquiera: un motor a medio instrumentar no
    lo entienden ni el pin del bundle ni el clasificador.
    """
    transforms = {
        "bash/patcher/patch_files.py": _instrument_patch_files,
        "bash/bass.py": _instrument_boot,
    }
    if set(transforms) != set(INSTRUMENTED_FILES):
        raise ValueError("archivos instrumentados y transformaciones desalineados")
    updated: dict[str, tuple[pathlib.Path, str, str]] = {}
    for rel, transform in transforms.items():
        path = mopy / rel
        regular(path)
        if not path.is_file():
            raise ValueError(f"archivo del motor ausente: {rel}")
        before = path.read_text(encoding="utf-8")
        updated[rel] = (path, before, transform(before))
    for path, before, after in updated.values():
        if after != before:
            path.write_text(after, encoding="utf-8")
    for rel, (path, _before, after) in updated.items():
        if path.read_text(encoding="utf-8") != after:
            raise ValueError(f"instrumentación no persistió: {rel}")


def _instrumented_ok(source: str) -> bool:
    """patch_files.py: definición + tres fases (scan_start, build_start, build_done)."""
    if source.count(PHASE_MARKER) != 1:
        return False
    if source.count("def _skyclaw_lab_phase(_skyclaw_name):") != 1:
        return False
    if source.count("import os as _skyclaw_lab_os") != 1:
        return False
    if source.count("import json as _skyclaw_lab_json") != 1:
        return False
    calls = source.count("_skyclaw_lab_phase(")
    if calls != 4:  # definición + tres fases
        return False
    for phase in ("scan_start", "build_start", "build_done"):
        if source.count(f"_skyclaw_lab_phase({phase!r})") != 1:
            return False
    return True


def _boot_instrumented_ok(source: str) -> bool:
    """bass.py: definición + engine_boot."""
    return (
        source.count(PHASE_MARKER) == 1
        and source.count("def _skyclaw_lab_phase(_skyclaw_name):") == 1
        and source.count("import os as _skyclaw_lab_os") == 1
        and source.count("import json as _skyclaw_lab_json") == 1
        and source.count("import time as _skyclaw_lab_time") == 1
        and source.count("_skyclaw_lab_phase(") == 2  # definición + engine_boot
        and source.count("_skyclaw_lab_phase('engine_boot')") == 1
    )


def make_lab_variant(root: pathlib.Path, *, frozen: bool, machine: str, executable: pathlib.Path) -> dict[str, Any]:
    """Crea la variante EXCLUSIVA de laboratorio instrumentando el bundle.

    Requiere un candidato congelado coherente; instrumenta únicamente el bundle
    GPL, actualiza manifiesto/admisión y deja un registro con ambos hashes.
    """
    admit(root, frozen=frozen, machine=machine, executable=executable)
    variant_path = root / VARIANT_FILE
    if variant_path.exists():
        raise ValueError("la variante ya existe; no se reutiliza ni se sobrescribe")
    bundle = root / "candidate/gpl/SkyClawWB315LL/sources/Mopy"
    originals: dict[str, str] = {}
    for rel in INSTRUMENTED_FILES:
        regular(bundle / rel)
        originals[rel] = digest(bundle / rel)
    instrument_engine(bundle)
    entries: dict[str, dict[str, str]] = {}
    for rel in INSTRUMENTED_FILES:
        instrumented = digest(bundle / rel)
        if instrumented == originals[rel]:
            raise ValueError(f"la instrumentación no produjo una identidad nueva: {rel}")
        entries["gpl/SkyClawWB315LL/sources/Mopy/" + rel] = {
            "original_sha256": originals[rel],
            "instrumented_sha256": instrumented,
            "marker": PHASE_MARKER,
        }
    files = hashes(root / "candidate")
    files.pop("manifest.json", None)
    write(root / "candidate/manifest.json", {"schema": 1, "files": files})
    admission = {"schema": 1, "candidate_manifest_sha256": digest(root / "candidate/manifest.json")}
    write(root / "admission.json", admission)
    value = {
        "schema": 1,
        "variant": LAB_VARIANT,
        "instrumented_files": entries,
        "merger_sha256": digest(bundle / "bash/patcher/patchers/mergers.py"),
        "candidate_manifest_sha256": admission["candidate_manifest_sha256"],
    }
    write(variant_path, value)
    return value


async def _watch_phases(path: pathlib.Path, stop: asyncio.Event, trace: list[dict[str, Any]], token: str) -> None:
    """Lee el log append-only y registra fases del job correcto, sin perder ráfagas."""
    seen: set[tuple[object, object]] = set()
    while not stop.is_set():
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, ValueError):
            lines = []
        for line in lines:
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if not isinstance(value, dict) or value.get("token") != token:
                continue
            key = (value.get("phase"), value.get("ts"))
            if key in seen:
                continue
            seen.add(key)
            trace.append({"phase": value.get("phase"), "ts": value.get("ts"), "mono": time.monotonic()})
        try:
            await asyncio.wait_for(stop.wait(), timeout=0.05)
        except TimeoutError:
            continue


async def _wait_for_phase(trace: list[dict[str, Any]], phase: str, timeout: float) -> None:
    """Espera (acotada) a que la traza viva registre una fase; falla si el motor no llega a ella."""
    limit = time.monotonic() + timeout
    while not any(item.get("phase") == phase for item in trace):
        if time.monotonic() >= limit:
            raise TimeoutError(f"el motor no emitió {phase} en {timeout:g}s")
        await asyncio.sleep(0.02)


def _phase_sequence_ok(trace: list[dict[str, Any]]) -> bool:
    previous = -1
    for item in trace:
        phase = item.get("phase")
        if not isinstance(phase, str):
            return False
        rank = PHASE_ORDER.get(phase)
        if rank is None or rank <= previous:
            return False
        previous = rank
    return previous >= PHASE_ORDER["build_start"]  # al menos build_start visto


def read_phase_log(path: pathlib.Path) -> tuple[list[dict[str, Any]], bool]:
    """Lectura final y estricta del marcador: con el Job vacío ya no quedan escritores.

    Devuelve los eventos en orden de archivo y si alguna línea no es un evento legible. Una línea
    truncada o ajena al formato significa que una escritura pudo quedar cortada por la terminación
    forzada: esa fase habría estado vigente y no quedó registrada, así que la atribución no es fiable.
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return [], False
    except OSError:
        return [], True
    events: list[dict[str, Any]] = []
    unreadable = False
    for line in raw.split(b"\n"):
        if not line.strip():
            continue
        try:
            value = json.loads(line.decode("utf-8"))
        except ValueError:  # JSONDecodeError y UnicodeDecodeError
            unreadable = True
            continue
        if not isinstance(value, dict):
            unreadable = True
            continue
        events.append(value)
    return events, unreadable


def _finite_number(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value)  # type: ignore[arg-type]  # bool queda fuera


def _inconclusive(reason: str) -> dict[str, Any]:
    return {"verdict": "INCONCLUSIVE", "phase": None, "reason": reason}


def classify_phase_at_deadline(
    events: list[dict[str, Any]],
    *,
    token: str,
    floor_wall: object,
    terminal_confirmed: bool,
    unreadable: bool = False,
    margin: float = PHASE_MARGIN_SECONDS,
    observed_phase: object = None,
) -> dict[str, Any]:
    """Fase del motor en el instante del vencimiento, con cotas de un solo lado.

    Propiedades en las que se apoya (no hace falta alinear relojes):
    * las fases son monótonas en el tiempo, y el kill ocurre en ``K >= D`` (``D`` = vencimiento/cancel),
      así que ``fase(D) <= fase(K)``;
    * con el Job vacío no quedan escritores: la lectura final del log es completa.

    ``floor_wall`` es una cota INFERIOR de ``D`` (reloj de pared tomado antes de ``open_session``, más el
    deadline; o el instante del cancel). ``observed_phase`` nombra la fase que el laboratorio LEYÓ del log
    antes de tomar ese piso (cancel-active: el cancel es la reacción a ver ``engine_boot``). Para esa fase el
    orden lo da la causalidad (escrita -> leída -> piso), no la comparación de relojes, así que no se le exige
    el margen: la latencia del sondeo (50 ms + 20 ms) no puede decidir el veredicto. Cualquier otra fase, y todo
    vencimiento por reloj (``timeout-active``), sigue necesitando el margen. Veredictos:

    * ``ATTESTED_BOOT``: ``engine_boot`` ya estaba escrito antes de ``D`` y no existe ``scan_start``
      (el sidecar estaba vivo en sus imports e inicialización: ≈96 % de su vida según H3).
    * ``ATTESTED_SCAN``: ``scan_start`` ya estaba escrito antes de ``D`` y no existe ``build_start``.
    * ``ATTESTED_BUILD``: ``build_start`` ya estaba escrito antes de ``D`` y no existe ``build_done``.
    * ``INCONCLUSIVE``: cualquier otra cosa, incluido un prefijo de fases incompleto. No es PASS ni FAIL:
      se repite la corrida.
    """
    if not terminal_confirmed:
        return _inconclusive("terminalidad no confirmada: pueden quedar escritores vivos")
    if unreadable:
        return _inconclusive("línea ilegible: una escritura pudo quedar truncada por la terminación")
    if not _finite_number(floor_wall):
        return _inconclusive("sin cota inferior del vencimiento")
    own = [item for item in events if isinstance(item, dict) and item.get("token") == token]
    if not own:
        return _inconclusive("sin eventos del motor")
    previous_rank = -1
    previous_ts: float | None = None
    stamps: dict[str, float] = {}
    for item in own:
        phase = item.get("phase")
        rank = PHASE_ORDER.get(phase) if isinstance(phase, str) else None
        if rank is None:
            return _inconclusive(f"fase desconocida: {phase!r}")
        if rank <= previous_rank:
            return _inconclusive("fases invertidas o repetidas")
        stamp = item.get("ts")
        if not _finite_number(stamp):
            return _inconclusive("marca de tiempo inválida")
        assert isinstance(stamp, (int, float))
        if previous_ts is not None and stamp < previous_ts - margin:
            return _inconclusive("la marca de tiempo retrocede")
        previous_rank, previous_ts = rank, float(stamp)
        stamps[str(phase)] = float(stamp)
    # Prefijo completo: una fase vigente sin las anteriores no es un motor que arrancó como se espera.
    present = [phase for phase in PHASE_ORDER if phase in stamps]
    expected_prefix = list(PHASE_ORDER)[: len(present)]
    if present != expected_prefix:
        missing = next(phase for phase in expected_prefix if phase not in stamps)
        return _inconclusive(f"falta {missing}: el prefijo de fases no está completo")
    if "build_done" in stamps:
        return _inconclusive("el motor ya había pasado buildPatch cuando terminó el Job")
    assert isinstance(floor_wall, (int, float))
    last = present[-1]
    # Solo la fase observada que además es la última vigente queda exenta del margen (piso causal). `last` nunca es
    # build_done aquí (devuelto arriba), así que coincidir con ella ya implica una fase atestiguable.
    if observed_phase == last:  # un valor que no sea texto nunca es igual a `last`
        if stamps[last] > floor_wall:
            return _inconclusive(f"{last} figura posterior al piso que la observó: relojes incoherentes")
    elif stamps[last] + margin > floor_wall:
        return _inconclusive(f"{last} empezó dentro del margen del vencimiento o después")
    return {
        "verdict": ATTESTED_VERDICTS[last],
        "phase": last,
        "reason": f"{last} vigente antes del vencimiento y no hubo fase posterior",
    }


def _terminal_confirmed(proof: Mapping[str, Any]) -> bool:
    return (
        proof.get("terminal_state") == "confirmed"
        and proof.get("confirmed_terminal") is True
        and proof.get("terminality_unknown") is False
        and proof.get("native_terminal_event") is True
        and proof.get("remaining_processes") == []
    )


def _window_ms(events: list[dict[str, Any]]) -> dict[str, float]:
    """Duración entre fases consecutivas con el reloj monotónico (sin el tick de 15,6 ms de time.time())."""
    windows: dict[str, float] = {}
    for first, second in zip(events, events[1:], strict=False):
        a, b = first.get("mono_ns"), second.get("mono_ns")
        if type(a) is int and type(b) is int:
            windows[f"{first.get('phase')}->{second.get('phase')}"] = round((b - a) / 1_000_000, 3)
    return windows


def finalize_phase_evidence(
    report: dict[str, Any], *, marker_path: pathlib.Path, token: str, evidence: pathlib.Path, run_id: str
) -> None:
    """Única fuente del veredicto de fase: lectura final con el Job vacío y evidencia persistida.

    La traza viva (sondeo de 50 ms) es diagnóstica; puede haber perdido el último evento.
    """
    events, unreadable = read_phase_log(marker_path)
    own = [item for item in events if item.get("token") == token]
    floor = report.get("phase_floor_wall")
    if floor is None:
        outcome = {"verdict": "NOT_APPLICABLE", "phase": None, "reason": "el caso no fija una cota de vencimiento"}
    else:
        outcome = classify_phase_at_deadline(
            events,
            token=token,
            floor_wall=floor,
            terminal_confirmed=_terminal_confirmed(report),
            unreadable=unreadable,
            observed_phase=report.get("phase_floor_observed"),
        )
    report["phase_verdict"] = outcome["verdict"]
    report["phase_verdict_phase"] = outcome["phase"]
    report["phase_verdict_reason"] = outcome["reason"]
    report["phase_events_unreadable"] = unreadable
    report["phase_sequence_ok"] = _phase_sequence_ok(own)
    if evidence.exists():
        raise ValueError("evidencia de fases preexistente; no se sobrescribe")
    write(
        evidence,
        {
            "schema": 2,
            "run_id": run_id,
            "variant": LAB_VARIANT,
            "token_sha256": report.get("phase_token_sha256"),
            "verdict": outcome["verdict"],
            "verdict_phase": outcome["phase"],
            "reason": outcome["reason"],
            "floor_kind": report.get("phase_floor_kind"),
            "floor_observed": report.get("phase_floor_observed"),
            "floor_wall": floor,
            "unreadable": unreadable,
            "sequence_ok": report["phase_sequence_ok"],
            "probe_wall": report.get("phase_probe_wall"),
            "window_ms": _window_ms(own),
            # El token es un anti-confusión por corrida; en la evidencia sólo queda su hash.
            "events": [{key: value for key, value in item.items() if key != "token"} for item in own],
        },
    )
    report["phase_evidence_path"] = str(evidence)


def hashes(root: pathlib.Path) -> dict[str, str]:
    regular(root)
    return transaction.inventory(root, include_directories=False)


def write(path: pathlib.Path, value: Any) -> None:
    ruta_de_sesion(path)
    path.write_text(json.dumps(value, indent=2), encoding="utf-8")


def close_launcher(process: subprocess.Popen[bytes] | None) -> None:
    """El HANDLE de Popen identifica sólo el MO2 creado por esta ejecución.

    Cerrar el lanzador no confirma la muerte del worker ni habilita rollback.
    También debe cerrarse cuando health rechaza antes de crear un worker.
    """
    if process is not None:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=10)


def restore_injected_drift(path: pathlib.Path, original: bytes, injected_sha256: str) -> None:
    """Sólo deshace la postimagen exacta del fallo inyectado por este controller."""
    regular(path)
    if digest(path) != injected_sha256:
        raise ValueError("postimagen de drift cambió; preservar candidato y reconciliar")
    path.write_bytes(original)
    if digest(path) != hashlib.sha256(original).hexdigest():
        raise ValueError("restauración de drift incompleta")


def mo2_environment(parent: Mapping[str, str], run: pathlib.Path) -> dict[str, str]:
    env = dict(parent)
    sesion = port.actual()
    # El lanzador puede conservar cachés abiertas durante todo el build. El motor
    # toma personal y local de su manifiesto y mantiene intacto el ámbito de captura.
    base = run if sesion is None else port.perfil_del_lanzador(sesion, run)
    if sesion is not None:
        home = base / "home"
        env.update(
            HOMEDRIVE=home.drive,
            HOMEPATH=str(home)[len(home.drive) :],
            TMPDIR=str(base / "temp"),
            XDG_CACHE_HOME=str(base / "cache"),
            XDG_CONFIG_HOME=str(home),
            XDG_DATA_HOME=str(home),
        )
    for key, folder in {
        "USERPROFILE": "home",
        "HOME": "home",
        "APPDATA": "roaming",
        "LOCALAPPDATA": "local",
        "TEMP": "temp",
        "TMP": "temp",
    }.items():
        env[key] = str(base / folder)
    # PyInstaller >=6.10: cada worker necesita su propio runtime, independiente
    # del controlador. El bootloader consume este flag; su nieto sí puede reutilizar
    # el runtime del worker vivo, sin reextraer la aplicación dentro del deadline.
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def _revalidar_candidato(root: pathlib.Path, run_id: str, *, variant: bool) -> None:
    frozen = getattr(sys, "frozen", False)
    executable = pathlib.Path(sys.executable)
    if port.actual() is not None:
        if variant:
            raise ValueError("una edición física no admite variantes")
        port.revalidar(root, run_id, frozen=frozen, executable=executable)
    else:
        admit(root, frozen=frozen, machine=socket.gethostname(), executable=executable, variant=variant)


@contextlib.contextmanager
def external_dll_search() -> Iterator[None]:
    """MO2 externo no debe heredar el directorio de DLLs del runtime congelado.

    Bloque síncrono: restaurar el runtime del controlador antes de cualquier
    await/import. El Popen debe asignarse dentro del bloque para conservar su
    dueño incluso si falla la restauración de la búsqueda de DLLs.
    """
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        yield
        return
    original = getattr(sys, "_MEIPASS", None)
    if not isinstance(original, str) or not original:
        raise ValueError("runtime congelado sin directorio de DLLs")
    setter = ctypes.WinDLL("kernel32", use_last_error=True).SetDllDirectoryW
    setter.argtypes = [ctypes.c_wchar_p]
    setter.restype = ctypes.c_int
    if not setter(None):
        raise OSError("SetDllDirectoryW reset falló")
    try:
        yield
    finally:
        if not setter(original):
            raise OSError("SetDllDirectoryW restore falló")


def scoped(path: pathlib.Path) -> pathlib.Path:
    regular(path)
    root = next((p for p in (path, *path.parents) if p.parent == EVIDENCE and p.name.startswith("wb315-rc-")), None)
    if root is None or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("destino fuera del laboratorio")
    return path


def ruta_de_sesion(path: pathlib.Path) -> pathlib.Path:
    """Común a la preparación y ejecución. Sin sesión física rige el ámbito de la VM."""
    sesion = port.actual()
    return sesion.exigir(path) if sesion is not None else scoped(path)


def salida_nativa(registros: object, *, run_id: str, job_object: object, descartados: object) -> int | None:
    """Código de salida sólo con una pareja ordenada del Job elegido por el broker.

    Un health anterior tiene otro identificador. Un descarte en la cola deja
    abierta la posibilidad de una segunda pareja contradictoria.
    """
    if (
        type(descartados) is not int
        or descartados != 0
        or not isinstance(job_object, str)
        or not job_object.strip()
        or not isinstance(run_id, str)
        or not run_id.strip()
        or not isinstance(registros, list)
    ):
        return None
    inicio = False
    codigo: int | None = None
    for evento in registros:
        if not isinstance(evento, dict):
            return None
        if evento.get("job_id") != run_id:
            continue
        if evento.get("type") == "launch_ack":
            if inicio or evento.get("containment") != JOB_LIST_V1 or evento.get("job_object") != job_object:
                return None
            if evento.get("event") is not None:
                return None
            inicio = True
        elif evento.get("event") == "worker_exit":
            valor = evento.get("exit_code")
            if (
                not inicio
                or codigo is not None
                or evento.get("type") != "event"
                or evento.get("job_object") != job_object
                or evento.get("job_empty") is not True
                or evento.get("wait_ok") is not True
                or type(valor) is not int
                or not 0 <= valor <= 0xFFFFFFFF
            ):
                return None
            codigo = valor
    return codigo


def _unico_health_cerrado(
    report: Mapping[str, Any], eventos: list[dict[str, Any]], previo: str | None, run_id: str
) -> bool:
    """Sólo permite pedir salida Qt si WB ni siquiera intentó abrir y terminó el trabajo previo."""
    pruebas = report.get("health_preflight")
    if (
        not previo
        or previo == run_id
        or "native_job_object" in report
        or "close_error" in report
        or report.get("rollback_forbidden") is not False
        or report.get("success") is not False
        or not isinstance(pruebas, list)
        or len(pruebas) != 1
        or not isinstance(pruebas[0], dict)
        or len(eventos) != 2
        or not all(isinstance(e, dict) for e in eventos)
    ):
        return False
    prueba = pruebas[0]
    return (
        prueba.get("job_id") == previo
        and prueba.get("success") is True
        and type(prueba.get("exit_code")) is int
        and prueba["exit_code"] == 0
        and eventos[-1].get("job_empty_without_termination") is True
        and salida_nativa(
            eventos,
            run_id=previo,
            job_object=eventos[0].get("job_object"),
            descartados=report.get("bridge_events_dropped"),
        )
        == 0
    )


def _sin_descartes(proof: Mapping[str, Any]) -> bool:
    return type(proof.get("bridge_events_dropped")) is int and proof["bridge_events_dropped"] == 0


def can_restore(proof: dict[str, Any]) -> bool:
    """Un evento tardío no sustituye el estado confirmado del consumidor."""
    return (
        proof.get("terminal_state") == "confirmed"
        and proof.get("confirmed_terminal") is True
        and proof.get("terminality_unknown") is False
        and proof.get("rollback_forbidden") is False
        and proof.get("native_terminal_event") is True
        and proof.get("quarantine_reason") is None
        and proof.get("remaining_processes") == []
        and proof.get("launcher_closed") is True
        and _sin_descartes(proof)
        and "close_error" not in proof
        and "relay_close_error" not in proof
    )


def _timeout_exit_confirmed(proof: dict[str, Any]) -> bool:
    code = proof.get("root_exit_code")
    if type(code) is not int:
        return False
    if code == 1:
        return True
    run_id = proof.get("run_id")
    events = proof.get("bridge_events")
    if not isinstance(events, list):
        return False
    launched = [
        event.get("job_object")
        for event in events
        if isinstance(event, dict) and event.get("type") == "launch_ack" and event.get("job_id") == run_id
    ]
    return (
        code == 2
        and isinstance(run_id, str)
        and bool(run_id)
        and proof.get("run_inputs_unchanged") is True
        and proof.get("profile_ini_inputs_unchanged") is True
        and bool(launched)
        and isinstance(launched[0], str)
        and bool(launched[0])
        and all(job_object == launched[0] for job_object in launched)
        and any(
            isinstance(event, dict)
            and event.get("event") == "worker_exit"
            and event.get("job_id") == run_id
            and event.get("job_object") == launched[0]
            and event.get("cooperative_cancel_confirmed") is True
            and event.get("job_empty_without_termination") is True
            and event.get("job_empty") is True
            and event.get("wait_ok") is True
            and type(event.get("exit_code")) is int
            and event.get("exit_code") == code
            for event in events
        )
    )


def expected_failure(case: str, proof: dict[str, Any]) -> bool:
    if not can_restore(proof) or proof.get("rollback_verified") is not True:
        return False
    typ = proof.get("error_type")
    if case == "cancel":
        return typ == "VfsJobCancelledError" and proof.get("cancel_requested") is True
    if case == "timeout":
        return typ == "VfsJobTimeoutError" and proof.get("requested_timeout") == 0.6 and _timeout_exit_confirmed(proof)
    if case in PHASE_CASES:
        # El veredicto sólo lo fija finalize_phase_evidence (lectura final con el Job vacío); un caso con fase
        # sin receta propia cae en False (fail-closed) en vez de heredar la de otro.
        if (
            proof.get("phase_verdict") not in set(ATTESTED_VERDICTS.values())
            or proof.get("phase_marker_precondition") != "absent"
        ):
            return False
        if case == "timeout-active":
            return (
                typ == "VfsJobTimeoutError"
                and proof.get("requested_timeout") == proof.get("deadline_requested")
                and _timeout_exit_confirmed(proof)
            )
        if case == "cancel-active":
            return typ == "VfsJobCancelledError" and proof.get("cancel_requested") is True
        return False
    if case == "drift":
        return (
            typ == "VfsSessionProtocolError"
            and proof.get("drift_applied") is True
            and "drift de bundle/inventory" in proof.get("error", "")
        )
    return False


def patch_not_activated(plugins: pathlib.Path, data: pathlib.Path) -> bool:
    from sky_claw.local.mo2.vfs_attestation import read_enabled_plugins

    return PATCH.casefold() not in {p.casefold() for p in read_enabled_plugins(plugins, game_data_dir=data)}


def image_is_residual(
    pid: int, exe: pathlib.Path, *, current: int, bootloader: int, application: pathlib.Path, sidecar: pathlib.Path
) -> bool:
    """Excluir sólo este controlador y su bootloader, nunca otros workers de la misma imagen."""
    return pid not in {current, bootloader} and exe in {application, sidecar}


class CandidateVariantMismatchError(ValueError):
    """La variante presente no coincide con el modo de admisión solicitado."""


def admit(
    root: pathlib.Path, *, frozen: bool, machine: str, executable: pathlib.Path, variant: bool = False
) -> pathlib.Path:
    if not frozen:
        raise ValueError("se exige candidato congelado integral")
    if machine.upper() != "MO2-AUDIT":
        raise ValueError("sólo VM MO2-AUDIT")
    regular(root)
    root = root.resolve()
    if root.parent != EVIDENCE.resolve() or not root.name.startswith("wb315-rc-"):
        raise ValueError("raíz fuera del laboratorio")
    for name in (
        "reports",
        "state",
        "runs",
        "instances",
        "last-result.json",
        "candidate-preflight.json",
        "game-assets",
        "mo2-template",
    ):
        scoped(root / name)
    if executable.resolve() != root / "candidate/mit/SkyClawApp.exe":
        raise ValueError("imagen fuera del candidato")
    admission = read(root / "admission.json")
    if (
        set(admission) != {"schema", "candidate_manifest_sha256"}
        or type(admission["schema"]) is not int
        or admission["schema"] != 1
    ):
        raise ValueError("admission inválida")
    variant_path = root / VARIANT_FILE
    if variant_path.exists() != variant:
        raise CandidateVariantMismatchError(
            "variante de laboratorio no admitida como release normal"
            if not variant
            else "variante solicitada sin lab-variant.json"
        )
    if variant:
        value = read(variant_path)
        if (
            set(value) != {"schema", "variant", "instrumented_files", "merger_sha256", "candidate_manifest_sha256"}
            or value.get("schema") != 1
            or value.get("variant") != LAB_VARIANT
            or value.get("candidate_manifest_sha256") != admission["candidate_manifest_sha256"]
        ):
            raise ValueError("registro de variante inválido o desincronizado")
    package = root / "candidate"
    if digest(package / "manifest.json") != admission["candidate_manifest_sha256"]:
        raise ValueError("drift del manifiesto")
    manifest = read(package / "manifest.json")
    if set(manifest) != {"schema", "files"} or type(manifest["schema"]) is not int or manifest["schema"] != 1:
        raise ValueError("manifiesto inválido")
    inventory = hashes(package)
    inventory.pop("manifest.json", None)
    if inventory != manifest["files"]:
        raise ValueError("drift del candidato")
    return root


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(allow_abbrev=False, description="WB315: candidato de laboratorio")
    parser.add_argument("--root", type=pathlib.Path, required=True)
    parser.add_argument("--scenario", choices=LAB_SCENARIOS, default="merge")
    parser.add_argument("--case", choices=CASES, default="build")
    parser.add_argument(
        "--deadline",
        type=float,
        default=None,
        help="Deadline del caso timeout-active; el motor debe estar en scan/build al vencer",
    )
    parser.add_argument(
        "--instrument",
        action="store_true",
        help="Instrumenta la copia de Mopy de la corrida con marcadores de fase de laboratorio",
    )
    parser.add_argument(
        "--make-lab-variant",
        action="store_true",
        help="Crea la variante de laboratorio instrumentando el bundle y actualizando manifiesto/admisión",
    )
    parser.add_argument(
        "--variant",
        action="store_true",
        help="Admite explícitamente una raíz que ya contiene lab-variant.json",
    )
    return parser.parse_args(argv)


def prepare(
    root: pathlib.Path, scenario: str, run: pathlib.Path, mo2: pathlib.Path, *, instrumented: bool = False
) -> dict[str, Any]:
    sesion = port.actual()
    if sesion is not None:
        if (
            sesion.raiz != root
            or sesion.salida is not None
            or scenario != "merge"
            or instrumented
            or run != root / "runs" / sesion.run_id
            or mo2 != root / "instances" / sesion.run_id / "mo2"
        ):
            raise ValueError("destinos de preparación física ajenos a la sesión")
        sesion.exigir(run)
        sesion.exigir(mo2)
    fixtures = root / "candidate/fixtures/wb315_ll"
    matrix = read(fixtures / "matrix.json")
    recipes = _scenario_recipes(matrix)
    if matrix.get("schema") != 1 or {recipe["scenario"] for recipe in recipes} != set(SCENARIOS):
        raise ValueError("matriz incompleta")
    recipe = scenario_recipe(matrix, scenario)
    seleccion = _seleccion(root)
    lista = _lista_sellada(root, seleccion)
    if seleccion is not None and _pin_canonico(recipe) != _MERGE_CANONICO:
        raise ValueError("selección de maestros o receta de merge no admitida")
    if lista is not None:
        if instrumented:
            raise ValueError("la lista ampliada requiere merge canónico sin instrumentación")
        _referencia_sellada(root, lista)
    assets = root / "game-assets"
    hashes(assets)
    hashes(root / "mo2-template")
    validate_native_mo2(root / "mo2-template")
    for path in (run, mo2):
        regular(path)
    if run.exists() or mo2.exists():
        raise ValueError("la corrida ya existe; no se reutiliza ni se sobrescribe")
    master = next(p for p in recipe["prerequisites"] if p["plugin"] == "Skyrim.esm")
    if digest(assets / "Skyrim.esm") != master["sha256"]:
        raise ValueError("master no coincide")
    shutil.copytree(root / "mo2-template", mo2)
    for name in (
        "game/Data",
        "personal/My Games/Skyrim Special Edition",
        "local/Skyrim Special Edition",
        "home",
        "roaming",
        "temp",
        "bash-data",
        "installers",
        "mods",
    ):
        (run / name).mkdir(parents=True, exist_ok=True)
    for name in ("SkyrimSE.exe", "SkyrimSELauncher.exe"):
        shutil.copy2(assets / name, run / "game" / name)
    shutil.copy2(assets / "Skyrim.esm", run / "game/Data/Skyrim.esm")
    bundle = root / "candidate/gpl/SkyClawWB315LL"
    shutil.copytree(bundle / "sources/Mopy", run / "Mopy")
    if instrumented:
        instrument_engine(run / "Mopy")
    shutil.copytree(bundle / "sources/ll315", run / "adapter/ll315")
    if lista is not None:
        _instalar_entradas_ampliadas(ruta_de_sesion(assets / lista.recurso), run, mo2, recipe, lista)
    else:
        mod = mo2 / "mods/SyntheticLists"
        mod.mkdir(parents=True)
        materialize_inputs(fixtures, scenario, recipe, mod)
    profile = mo2 / "profiles/WB315RC"
    profile.mkdir(parents=True)
    (mo2 / "overwrite").mkdir()
    (mo2 / "portable.txt").touch()
    proveedores = tuple(reversed(lista.mods)) if lista is not None else ("SyntheticLists",)
    profile.joinpath("modlist.txt").write_text("".join(f"+{nombre}\n" for nombre in proveedores))
    profile.joinpath("settings.ini").write_text(
        "[General]\nLocalSaves=false\nLocalSettings=true\nAutomaticArchiveInvalidation=false\n"
    )
    for name, content in _PROFILE_INIS.items():
        (profile / name).write_text(content, encoding="utf-8")
    (run / "personal/My Games/Skyrim Special Edition/Skyrim.ini").write_text("[General]\nsLanguage=ENGLISH\n")
    if lista is not None:
        for target in (profile, run / "local/Skyrim Special Edition"):
            (target / "plugins.txt").write_bytes(ampliada.lineas(lista.plugins(True)))
            (target / "loadorder.txt").write_bytes(ampliada.lineas(lista.orden))
        recipe = receta_del_perfil(root, mo2, recipe)
    else:
        for target in (profile, run / "local/Skyrim Special Edition"):
            (target / "plugins.txt").write_text("".join("*" + p + "\n" for p in recipe["order"]))
            (target / "loadorder.txt").write_text("\n".join(recipe["order"]) + "\n")
    (mo2 / "ModOrganizer.ini").write_text(
        "[General]\ngameName=Skyrim Special Edition\ngame_edition=Steam\n"
        + f"gamePath=@ByteArray({(run / 'game').as_posix()})\nselected_profile=@ByteArray(WB315RC)\nfirst_start=false\nversion=2.5.2\n"
        + "[Settings]\nlog_level=0\noffline_mode=true\ncheck_for_updates=false\n[PluginPersistance]\nPython%20Proxy\\tryInit=false\n"
    )
    (run / "Mopy/bash.ini").write_text(
        f"[General]\nsOblivionPath={run / 'game'}\nsOblivionMods={run / 'mods'}\nsBashModData={run / 'bash-data'}\nsInstallersData={run / 'installers'}\nsPersonalPath={run / 'personal'}\nsLocalAppDataPath={run / 'local'}\n[Settings]\nbEnsurePatchExists=False\nbPromptActivateBashedPatch=False\nbShowSplashScreen=False\n"
    )
    write(
        run / "manifest.json",
        {
            "schema": 1,
            "game_path": str(run / "game"),
            "personal_path": str(run / "personal"),
            "local_appdata_path": str(run / "local"),
            "patch_name": PATCH,
            "patchers": {"Leveled Lists": {"enabled": True, "sources": recipe["sources"]}},
        },
    )
    return recipe


# Variante cerrada de integración, sólo en la VM y con selección explícita dentro
# del manifiesto admitido. Los assets siguen siendo externos al paquete.
_MERGE_CANONICO = "fa62731e032f0ebe569f12ec84c1dba8151dc56ca1d9cc4c9dbf11e6faadd1f8"
_MAESTROS_OFICIALES = {
    "Update.esm": "c1795e0a1218da45dbfd523f064f1857b42805c49714c46091e75277e525aed9",
    "Dawnguard.esm": "1bda804009a21228acf6b30aa6aa7a692b247ff8a0313fe9aa69b3617ed4a6c4",
    "HearthFires.esm": "ad4ca9f32c81e7ddd3e39ec95e03b07841f20712989e598778442ea69b6e6a97",
    "Dragonborn.esm": "5f44f343552688c04f73bf83de58b90f70c7376b133fbbcb56b6fe33acf8778b",
}


# Pines independientes del candidato y de la salida del motor. La referencia
# proviene de la unión de entradas de los 21 tríos, anterior a la ejecución.
_G36_PROVEEDORES = "2ec3d32c6a1b3acc7d668389fce77d867de0622f14b56a2c5eac072d122a9094"
_G36_PRIMARIOS = "51d4057d1e561d9f7fd9e89ca7aa2423fd94a27cc17ad229aaac96cf3549aaa0"
_G36_REFERENCIA = "8d56b6d72b764a60d4c5186791b73df57fcd3e4ca49825a6e459cfc0e79a4ca2"


def _pin_canonico(datos: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(datos, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()


def _seleccion(root: pathlib.Path) -> dict[str, Any] | None:
    opcion = root / "candidate/fixtures/wb315-primary.json"
    regular(opcion)
    return read(opcion) if opcion.exists() else None


# SHA-256 del JSON canónico de entradas, orden, testigo, fuentes y referencia
# externa. No depende de una ruta del operador ni del resultado del candidato.
_CATALOGO_REPRESENTATIVO = "3253330480f8a2c22ff057481c5457e2f33dbd056ada6a6d298e960a3765a11d"


def _lista_sellada(root: pathlib.Path, seleccion: dict[str, Any] | None) -> representativa.ListaSellada | None:
    if seleccion == {"variant": ampliada.VARIANTE}:
        return representativa.ListaSellada(
            "g36",
            ampliada.ORDEN,
            ampliada.CONTROL,
            ampliada.MODS,
            ampliada.fuentes(),
            _G36_REFERENCIA,
            _G36_PROVEEDORES,
        )
    if seleccion is None or seleccion == {"variant": "merge-primary-v1"}:
        return None
    if seleccion != {"variant": representativa.VARIANTE}:
        raise ValueError("selección de maestros o receta de merge no admitida")
    datos = read(ruta_de_sesion(root / "candidate/fixtures/wb315_ll/representativa.json"))
    if _pin_canonico(datos) != _CATALOGO_REPRESENTATIVO:
        raise ValueError("catálogo representativo ausente o modificado")
    return representativa.desde_catalogo(datos)


def _referencia_sellada(root: pathlib.Path, lista: representativa.ListaSellada) -> dict[str, str]:
    nombre = lista.recurso + ".esp"
    archivo = ruta_de_sesion(root / "candidate/fixtures/wb315_ll" / nombre)
    if not archivo.is_file() or digest(archivo) != lista.referencia:
        raise ValueError("referencia de la lista ampliada ausente o modificada")
    return {"path": nombre, "sha256": lista.referencia}


def _instalar_entradas_ampliadas(
    material: pathlib.Path,
    run: pathlib.Path,
    mo2: pathlib.Path,
    recipe: dict[str, Any],
    lista: representativa.ListaSellada,
) -> None:
    """Copia el anexo ya admitido al mismo destino que controla la transacción WB."""
    _, _, destino, _, _ = wrye_mutation_targets(run, mo2, "WB315RC")
    proveedores = material / "mods"
    datos = material / "Data"
    _entradas_ampliadas(datos, proveedores, recipe, lista, instalado=False)
    for nombre in ampliada.PRIMARIOS[1:]:
        with (datos / nombre).open("rb") as src, (run / "game/Data" / nombre).open("xb") as dst:
            shutil.copyfileobj(src, dst)
    (run / "game/Skyrim.ccc").write_bytes(ampliada.lineas(ampliada.CONTENIDO))
    shutil.copytree(proveedores, destino)


def _entradas_ampliadas(
    data: pathlib.Path,
    mods: pathlib.Path,
    recipe: dict[str, Any],
    lista: representativa.ListaSellada,
    *,
    instalado: bool,
) -> dict[str, str]:
    """En el material, Skyrim.esm se suministra aparte. En la corrida se exige el Data completo."""
    primarios = transaction.inventory(ruta_de_sesion(data))
    if instalado:
        juego = next(p for p in recipe["prerequisites"] if p["plugin"] == "Skyrim.esm")
        if primarios.pop("Skyrim.esm", None) != juego["sha256"]:
            raise ValueError("maestro de juego ajeno a la lista ampliada")
    if set(primarios) != set(ampliada.PRIMARIOS[1:]) or _pin_canonico(primarios) != _G36_PRIMARIOS:
        raise ValueError("primarios físicos divergentes en la lista ampliada")
    arbol = transaction.inventory(ruta_de_sesion(mods))
    if lista.recurso == "representativa":
        if _pin_canonico(arbol) != lista.inventario:
            raise ValueError("inventario representativo divergente")
        return {**primarios, **lista.entradas_virtuales(arbol)}
    directorios = {nombre for nombre in arbol if nombre.endswith("/")}
    archivos = {nombre: valor for nombre, valor in arbol.items() if nombre not in directorios}
    if directorios != {mod + "/" for mod in ampliada.MODS} or _pin_canonico(archivos) != lista.inventario:
        raise ValueError("proveedores divergentes en la lista ampliada")
    virtuales = {pathlib.PurePosixPath(k).name: v for k, v in archivos.items()}
    if len(virtuales) != len(archivos) or set(virtuales) != set(ampliada.ORDEN) - set(ampliada.PRIMARIOS):
        raise ValueError("proveedores ambiguos en la lista ampliada")
    if any(virtuales.get(n) != pin for n, pin in recipe["expected_inputs"].items()):
        raise ValueError("trío original divergente en la lista ampliada")
    # El testigo inactivo también está fijado por el pin, pero no se entrega a WB.
    del virtuales[ampliada.CONTROL]
    return {**primarios, **virtuales}


def _exigir_copia_local(origen: pathlib.Path, lista: representativa.ListaSellada) -> None:
    """La copia inicial del motor conserva los primarios explícitos y el testigo inactivo."""
    local = origen / "local/Skyrim Special Edition"
    orden = ruta_de_sesion(local / "loadorder.txt")
    plugins = ruta_de_sesion(local / "plugins.txt")
    if (
        not orden.is_file()
        or not plugins.is_file()
        or ruta_de_sesion(local / "plugins.txt.bak").exists()
        or orden.read_bytes() != ampliada.lineas(lista.orden)
        or plugins.read_bytes() != ampliada.lineas(lista.plugins(True))
    ):
        raise ValueError("copia local inicial ajena a la lista seleccionada")


def _exigir_captura_local(root: pathlib.Path, recipe: dict[str, Any], copia: pathlib.Path) -> None:
    """Comprueba lo que quedó en el snapshot tras el arranque de MO2, antes de abrir WB."""
    lista = _lista_sellada(root, _seleccion(root))
    if lista is None:
        if recipe["baseline"]["path"] in {"g36.esp", "representativa.esp"}:
            raise ValueError("se perdió la selección al capturar la copia local")
        return
    if recipe["order"] != list(lista.activos) or recipe["baseline"] != _referencia_sellada(root, lista):
        raise ValueError("cambio de lista al capturar la copia local")
    _exigir_copia_local(copia, lista)


def _receta_ampliada(
    root: pathlib.Path,
    mo2: pathlib.Path,
    recipe: dict[str, Any],
    lista: representativa.ListaSellada,
    copia_inicial: pathlib.Path | None,
) -> dict[str, Any]:
    from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, parsear_modlist_bytes

    run_id = mo2.parent.name
    if str(uuid.UUID(run_id)) != run_id or mo2 != root / "instances" / run_id / "mo2":
        raise ValueError("instancia ajena a la lista ampliada")
    run = root / "runs" / run_id
    referencia = _referencia_sellada(root, lista)
    _exigir_copia_local(run if copia_inicial is None else copia_inicial, lista)
    cc = ruta_de_sesion(run / "game/Skyrim.ccc")
    if not cc.is_file() or cc.read_bytes() != ampliada.lineas(ampliada.CONTENIDO):
        raise ValueError("contenido oficial de la lista ampliada divergente")
    _, _, mods, perfil, _ = wrye_mutation_targets(run, mo2, "WB315RC")
    inputs = _entradas_ampliadas(run / "game/Data", mods, recipe, lista, instalado=True)

    def filas(datos: bytes) -> tuple[str, ...]:
        return tuple(f for f in datos.decode("utf-8-sig").splitlines() if f and not f.startswith("#"))

    # Prioridad, identidad MO2 y filas físicas deben corresponder a una única captura.
    try:
        modlist = ruta_de_sesion(perfil / "modlist.txt").read_bytes()
    except OSError as exc:
        raise VfsAttestationError(f"no se pudo leer el modlist del perfil: {exc}") from exc
    if parsear_modlist_bytes(modlist) != lista.mods or not ampliada.filas_de_mods_validas(
        filas(modlist), mods=lista.mods
    ):
        raise ValueError("prioridad divergente en la lista ampliada")
    orden = filas(ruta_de_sesion(perfil / "loadorder.txt").read_bytes())
    plugins = filas(ruta_de_sesion(perfil / "plugins.txt").read_bytes())
    if orden != lista.orden or plugins not in (lista.plugins(True), lista.plugins(False)):
        raise ValueError("orden, activación o testigo divergente en la lista ampliada")
    return {
        **recipe,
        "order": list(lista.activos),
        "expected_inputs": inputs,
        "sources": lista.fuentes,
        "baseline": referencia,
    }


def receta_del_perfil(
    root: pathlib.Path, mo2: pathlib.Path, recipe: dict[str, Any], *, copia_inicial: pathlib.Path | None = None
) -> dict[str, Any]:
    """Exige los mismos proveedores y entradas en preparación y al releer el recibo.

    LOOT necesita los primarios del juego. Deshabilitarlos al terminar invalidaría
    la captura de etapa 5. Las variantes derivan del merge canónico y
    conservan exactamente sus proveedores durante las dos etapas.
    Al releer el recibo se coteja el original verificado del run, porque WB
    puede haber reescrito su lista local con el parche inactivo.
    """
    seleccion = _seleccion(root)
    if seleccion is not None:
        if _pin_canonico(recipe) != _MERGE_CANONICO:
            raise ValueError("selección de maestros o receta de merge no admitida")
        lista = _lista_sellada(root, seleccion)
        if lista is not None:
            return _receta_ampliada(root, mo2, recipe, lista, copia_inicial)
        recipe = {
            **recipe,
            "order": ["Skyrim.esm", *_MAESTROS_OFICIALES, *recipe["order"][1:]],
            "expected_inputs": {**_MAESTROS_OFICIALES, **recipe["expected_inputs"]},
        }
    if hashes(mo2 / "mods/SyntheticLists") != recipe["expected_inputs"]:
        raise ValueError("proveedores virtuales fuera de la receta preparada")
    return recipe


def exigir_ini_preparado(mo2: pathlib.Path, run: pathlib.Path, profile: str, *, desde_perfil: bool = False) -> None:
    exigir_ini_instancia(mo2, run / "game", profile, desde_perfil=desde_perfil)


def exigir_ini_instancia(mo2: pathlib.Path, game: pathlib.Path, profile: str, *, desde_perfil: bool) -> pathlib.Path:
    """Coteja juego, raíces y perfil. Devuelve la carpeta de mods admitida para esa instancia portable."""
    from sky_claw.app.core.path_resolver import parsear_metadata_instancia_mo2

    ini_path = mo2 / "ModOrganizer.ini"
    regular(ini_path)
    ini = configparser.ConfigParser(interpolation=None, strict=True)
    ini.read_string(ini_path.read_text(encoding="utf-8-sig"))
    settings = dict(ini.items("Settings")) if ini.has_section("Settings") else {}
    metadata = parsear_metadata_instancia_mo2("[Settings]\n" + "\n".join(f"{k}={v}" for k, v in settings.items()), mo2)
    if metadata is None or _path(metadata.raiz_datos) != mo2 or _path(metadata.mods) != mo2 / "mods":
        raise ValueError("INI cambió las raíces físicas de la instancia preparada")
    if any(
        k.endswith("_directory") and k not in {"base_directory", "mod_directory"} and v for k, v in settings.items()
    ):
        raise ValueError("la receta preparada no admite redirects adicionales de directorios MO2")
    valor = ini.get("General", "selected_profile", fallback="")
    if desde_perfil:
        from sky_claw.local.mo2.wb315_perfil import nombre_en_ini

        if nombre_en_ini(valor) != profile:
            raise ValueError("MO2 seleccionó otro perfil")
    elif valor not in {profile, f"@ByteArray({profile})"}:
        raise ValueError("MO2 seleccionó otro perfil")
    from sky_claw.local.frozen_runtime.mo2_ini_escritura import codificar_qt_byte_array

    if ini.get("General", "gamePath", fallback="") not in {
        f"@ByteArray({game.as_posix()})",
        "@ByteArray(" + str(game).replace("\\", "\\\\") + ")",
        codificar_qt_byte_array(game.as_posix()),
        codificar_qt_byte_array(str(game)),
    }:
        raise ValueError("gamePath de MO2 no coincide con la corrida")
    return _path(metadata.mods)


def resolve_prepared(root: pathlib.Path, run_id: str, profile: str) -> dict[str, Any]:
    """Reconoce un fixture admitido sin cambiar el perfil ni crear una instancia."""
    from sky_claw.app.orchestrator.active_plugins import parse_active_plugins
    from sky_claw.local.mo2.ganadores import _coincidencias_de_mod
    from sky_claw.local.mo2.vfs_attestation import read_enabled_mods

    if profile != "WB315RC" or str(uuid.UUID(run_id)) != run_id:
        raise ValueError("perfil/UUID fuera del binding experimental")
    run, mo2 = root / "runs" / run_id, root / "instances" / run_id / "mo2"
    for path in (run, mo2):
        ruta_de_sesion(path)
    validate_native_mo2(mo2)
    exigir_ini_preparado(mo2, run, profile)
    game = run / "game"
    current = read(run / "manifest.json")
    candidates: list[dict[str, Any]] = []
    matrix = read(root / "candidate/fixtures/wb315_ll/matrix.json")
    lista = _lista_sellada(root, _seleccion(root))
    for recipe in _scenario_recipes(matrix):
        if lista is not None and _pin_canonico(recipe) != _MERGE_CANONICO:
            continue
        expected = {
            "schema": 1,
            "game_path": str(game),
            "personal_path": str(run / "personal"),
            "local_appdata_path": str(run / "local"),
            "patch_name": PATCH,
            "patchers": {
                "Leveled Lists": {"enabled": True, "sources": lista.fuentes if lista is not None else recipe["sources"]}
            },
        }
        # Cada lista sellada coteja todos sus proveedores al resolver la receta.
        if current == expected and (
            lista is not None
            or all(digest(mo2 / "mods/SyntheticLists" / n) == sha for n, sha in recipe["expected_inputs"].items())
        ):
            master = next(p for p in recipe["prerequisites"] if p["plugin"] == "Skyrim.esm")
            if digest(game / "Data/Skyrim.esm") == master["sha256"]:
                candidates.append(recipe)
    if len(candidates) != 1:
        raise ValueError("run preparado no coincide con un único fixture permitido")
    recipe = receta_del_perfil(root, mo2, candidates[0])
    if recipe["sources"] != current["patchers"]["Leveled Lists"]["sources"]:
        raise ValueError("cambio de receta durante la resolución del perfil")
    selected = mo2 / "profiles" / profile
    for name in _PROFILE_INIS:
        local_ini = ruta_de_sesion(selected / name)
        if not local_ini.is_file():
            raise ValueError(f"INI local ausente en el perfil preparado: {name}")
    if any((mo2 / "overwrite").iterdir()) or not patch_not_activated(selected / "plugins.txt", game / "Data"):
        raise ValueError("overwrite no está vacío o parche ya activo")
    if lista is not None:
        # La receta exige el orden completo y distingue al testigo sin asterisco.
        return recipe
    enabled = read_enabled_mods(selected / "modlist.txt")
    if len(enabled) != 1 or not _coincidencias_de_mod(enabled, "SyntheticLists"):
        raise ValueError("modlist ajeno al fixture")
    if parse_active_plugins((selected / "loadorder.txt").read_text(encoding="utf-8-sig")) != recipe["order"]:
        raise ValueError("load order no estabilizado según el fixture")
    active = parse_active_plugins((selected / "plugins.txt").read_text(encoding="utf-8-sig"), source="plugins_txt")
    # MO2 omite en plugins.txt los primarios implícitos de Skyrim SE. El
    # loadorder completo y el inventario físico se exigieron arriba.
    sin_primarios = [p for p in recipe["order"] if p not in {"Skyrim.esm", *_MAESTROS_OFICIALES}]
    if active not in (recipe["order"], sin_primarios):
        raise ValueError("plugins activos no coinciden con el fixture")
    return recipe


def _prepare_proof(proof: pathlib.Path) -> None:
    """Reserva una ejecución nativa sin pisar el recibo asistido ni otra evidencia."""
    ruta_de_sesion(proof).mkdir(parents=True, exist_ok=True)
    existing = {p.name for p in proof.iterdir()}
    if existing - {"operator-result.json"}:
        raise ValueError("evidencia nativa preexistente; no se reemplaza")
    previous = None
    if "operator-result.json" in existing:
        value = read(proof / "operator-result.json")
        if (
            not isinstance(value, dict)
            or type(value.get("success")) is not bool
            or not isinstance(value.get("message"), str)
        ):
            raise ValueError("recibo de operador inválido")
        previous = (proof / "operator-result.json").read_bytes()
    claim = _path(proof / "native-claim.json")
    with claim.open("xb") as stream:
        stream.write(json.dumps({"schema": 1, "run_id": proof.name}).encode("utf-8"))
        stream.flush()
        os.fsync(stream.fileno())
    if previous is not None:
        with _path(proof / "operator-before-native.json").open("xb") as stream:
            stream.write(previous)
            stream.flush()
            os.fsync(stream.fileno())


async def execute(
    root: pathlib.Path,
    scenario: str,
    case: str,
    *,
    prepared_run_id: str | None = None,
    broker: Any = None,
    owner_check: Callable[[], Coroutine[Any, Any, None]] | None = None,
    order_check: Callable[[], Coroutine[Any, Any, None]] | None = None,
    journal_transaction_id: int | None = None,
    deadline: float | None = None,
    instrumented: bool = False,
    variant: bool = False,
) -> int:
    from sky_claw.local.mo2.vfs_attestation import build_attestation_challenge
    from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker, VfsInstanceQuarantinedError, vfs_instance_id
    from sky_claw.local.mo2.vfs_contracts import VfsJob

    sesion = port.actual()
    if sesion is not None and (
        sesion.salida is None
        or sesion.raiz != root
        or sesion.run_id != prepared_run_id
        or scenario != "merge"
        or case != "build"
        or deadline is not None
        or instrumented
        or variant
        or owner_check is None
        or broker is None
        or journal_transaction_id is None
    ):
        raise ValueError("la edición física sólo ejecuta el build preparado bajo reserva y journal")
    if scenario == heavy.HEAVY_SCENARIO and (not instrumented or prepared_run_id is not None):
        # Fail-closed: el relleno solo existe para la variante instrumentada de laboratorio; nunca para una corrida
        # preparada (producto: resolve_prepared la rechazaría igual) ni sin marcador de fase.
        raise ValueError(
            f"el escenario {heavy.HEAVY_SCENARIO} exige la variante instrumentada y no admite corridas preparadas"
        )
    if prepared_run_id is not None and order_check is None:
        raise ValueError("el build preparado exige revalidar LOOT después del health")
    run_id = str(uuid.uuid4()) if prepared_run_id is None else prepared_run_id
    if str(uuid.UUID(run_id)) != run_id:
        raise ValueError("UUID preparado inválido")
    if case == "timeout-active" and deadline is None:
        raise ValueError("timeout-active exige un deadline explícito")
    if case in PHASE_CASES and not instrumented:
        # Sin marcador no hay fase que atestiguar: vía de producto (binding) y llamadas directas fallan cerrado.
        raise ValueError(f"{case} exige instrumentación de fase (variante de laboratorio)")
    mo2 = root / "instances" / run_id / "mo2"
    run = root / "runs" / run_id
    proof = root / "reports" / run_id
    ruta_de_sesion(proof)
    await transaction.fenced_io(_prepare_proof, proof)
    report: dict[str, Any] = {
        "rollback_forbidden": False,
        "success": False,
        "passed": False,
        "run_id": run_id,
        "scenario": scenario,
        "case": case,
        "variant": LAB_VARIANT if variant else None,
        "application_sha256": digest(pathlib.Path(sys.executable)),
    }
    if journal_transaction_id is not None:
        report["journal_transaction_id"] = journal_transaction_id
    if broker is None:
        broker = VfsExecutionBroker(
            instance_id=vfs_instance_id(mo2),
            state_dir=root / "state" / run_id,
            fence_grace_seconds=1,
            # Sólo diagnóstico (#1130): compara el descriptor del bridge instalado; nunca bloquea.
            mo2_root=mo2,
        )
    if broker._instance_id != vfs_instance_id(mo2):
        raise ValueError("broker de otra instancia")
    try:
        async with broker.hold_instance_ownership():
            if broker.quarantine_reason:
                raise VfsInstanceQuarantinedError("marcador durable activo; no se instala ni ejecuta MO2")
            try:
                options: dict[str, Any] = {}
                if deadline is not None:
                    options["deadline"] = deadline
                if instrumented:
                    options["instrumented"] = True
                if variant:
                    options["variant"] = True
                if prepared_run_id is None and owner_check is None:
                    await _execute_owned(root, scenario, case, run_id, broker, report, **options)
                else:
                    await _execute_owned(
                        root,
                        scenario,
                        case,
                        run_id,
                        broker,
                        report,
                        prepared=prepared_run_id is not None,
                        owner_check=owner_check,
                        order_check=order_check,
                        **options,
                    )
                incomplete = bool(
                    "close_error" in report
                    or "relay_close_error" in report
                    or report.get("launcher_closed") is not True
                    or report.get("remaining_processes") != []
                    or (
                        report.get("launcher_started") is True
                        and not report.get("success")
                        and report.get("rollback_verified") is not True
                    )
                    or (
                        report.get("snapshot_complete") is True
                        and not report.get("success")
                        and report.get("terminal_state") != "not_started"
                        and report.get("rollback_verified") is not True
                    )
                )
                if incomplete and not broker.quarantine_reason:
                    broker._quarantine_instance(run_id, "cleanup/recuperación RC5 incompleto; reconciliación requerida")
                    report.update(passed=False, success=False)
                report["quarantine_reason"] = broker.quarantine_reason
            except BaseException as exc:
                broker._quarantine_instance(run_id, "recuperación RC5 incompleta: " + str(exc))
                report.update(passed=False, success=False, recovery_error=str(exc))
                if not isinstance(exc, Exception):
                    raise
    except BaseException as exc:
        report.update(
            passed=False, success=False, rollback_forbidden=True, ownership_error=f"{type(exc).__name__}: {exc}"
        )
        raise
    finally:
        report["instance_lock_exists"] = broker._instance_lock_path.exists()
        report["quarantine_reason"] = broker.quarantine_reason
        if case == "disconnect" and broker.quarantine_reason:
            second = VfsExecutionBroker(instance_id=vfs_instance_id(mo2), state_dir=broker._state_dir, mo2_root=mo2)
            try:
                await second.start()
                job = VfsJob.from_dict(read(proof / "job.json"))
                challenge = build_attestation_challenge(
                    data_root=mo2, mods_dir=mo2 / "mods", profile="WB315RC", physical_data_dir=run / "game/Data"
                )
                await second.open_session(
                    job,
                    challenge=challenge,
                    install_root=mo2,
                    data_root=mo2,
                    mods_dir=mo2 / "mods",
                    virtual_data_dir=run / "game/Data",
                )
            except Exception as exc:
                report["restart_rejection"] = type(exc).__name__
                report["quarantine_survives_restart"] = bool(second.quarantine_reason)
                report["restart_probe_kind"] = "same-process-reinstantiation"
            finally:
                await second.close()
            report["expected_quarantine"] = bool(
                report.get("rollback_forbidden")
                and report.get("quarantine_survives_restart")
                and report.get("remaining_processes") == []
                and report.get("disconnect_triggered")
                and report.get("terminal_state") == "unknown"
                and report.get("terminality_unknown")
                and not report.get("confirmed_terminal")
                and report.get("restart_rejection") == "VfsInstanceQuarantinedError"
            )
            report["passed"] = bool(
                report["expected_quarantine"]
                and report.get("profile_ini_inputs_unchanged") is True
                and report.get("candidate_unchanged") is True
                and not report.get("recovery_error")
                and "close_error" not in report
                and "relay_close_error" not in report
                and _sin_descartes(report)
            )
        report["passed"] = bool(
            report["passed"] and not report["instance_lock_exists"] and "ownership_error" not in report
        )
        await transaction.fenced_io(transaction.write_receipt, ruta_de_sesion(proof / "report.json"), report)
        await transaction.fenced_io(
            transaction.write_receipt,
            ruta_de_sesion(root / "last-result.json"),
            {"run_id": run_id, "passed": report["passed"], "report": str(proof / "report.json")},
        )
    return 0 if report["passed"] else 2


async def _execute_owned(
    root: pathlib.Path,
    scenario: str,
    case: str,
    run_id: str,
    broker: Any,
    report: dict[str, Any],
    *,
    prepared: bool = False,
    owner_check: Callable[[], Coroutine[Any, Any, None]] | None = None,
    order_check: Callable[[], Coroutine[Any, Any, None]] | None = None,
    deadline: float | None = None,
    instrumented: bool = False,
    variant: bool = False,
) -> None:
    import psutil

    from sky_claw.app.db.rollback_veto import exception_forbids_rollback
    from sky_claw.local.mo2.candidate_tcp_relay import TcpRelay
    from sky_claw.local.mo2.vfs_attestation import build_attestation_challenge
    from sky_claw.local.mo2.vfs_broker import sesion_fallida_confirmada, vfs_instance_id
    from sky_claw.local.mo2.vfs_contracts import VfsJob
    from sky_claw.local.tools.plugin_semantic_compare import comparar_plugins, leer_estructura

    started = time.monotonic()
    run = root / "runs" / run_id
    mo2 = root / "instances" / run_id / "mo2"
    proof = root / "reports" / run_id
    ruta_de_sesion(proof)
    ruta_de_sesion(root / "state" / run_id)
    process = None
    relay = None
    cerrar = broker.cierre_para_recuperacion() if prepared else broker.close
    opened_session = None
    health_sin_build = None
    phase_task = None
    phase_stop = None
    marker_path: pathlib.Path | None = None
    token = ""
    before = None
    snapshot = None
    drift = None
    injected_sha256 = None
    targets = wrye_mutation_targets(run, mo2, "WB315RC")
    loop = asyncio.get_running_loop()

    def assert_owned() -> None:
        # Sólo desde fenced_io: la consulta DB corre en el loop, que sigue libre.
        broker.assert_instance_owned()
        if owner_check is not None:
            asyncio.run_coroutine_threadsafe(owner_check(), loop).result(timeout=15)

    try:
        await broker.start()
        if case == "disconnect":
            descriptor = read(broker.descriptor_path)
            relay = TcpRelay("127.0.0.1", descriptor["port"])
            await relay.start()
            broker._write_descriptor(relay.port)
        if owner_check is not None:
            await owner_check()
        recipe = (
            await transaction.fenced_io(resolve_prepared, root, run_id, "WB315RC")
            if prepared
            else await transaction.fenced_io(prepare, root, scenario, run, mo2, instrumented=instrumented)
        )
        if recipe["scenario"] != scenario:
            raise ValueError("el escenario solicitado no coincide con el run seleccionado")
        write(proof / "startup-before.json", {str(p): hashes(p) for p in targets[2:]})
        install_native_bridge(root, mo2, run, broker)
        bundle = root / "candidate/gpl/SkyClawWB315LL"
        baseline = root / "candidate/fixtures/wb315_ll" / recipe["baseline"]["path"]
        write(
            mo2 / "plugins/skyclaw_bridge" / WB315_PIN_NAME,
            {
                "schema": 1,
                "laboratory": True,
                "sidecar_version": "wb315-ll-usvfs/1",
                "lab_root": str(root),
                "bundle_root": str(bundle),
                "inventory": await transaction.fenced_io(hashes, bundle),
                "runs_root": str(root / "runs"),
                "profile": "WB315RC",
                "baseline_path": str(baseline),
                "baseline_sha256": recipe["baseline"]["sha256"],
            },
        )
        env = mo2_environment(os.environ, run)
        marker_path = run / "temp" / "engine-phase.log"
        token = uuid.uuid4().hex
        if instrumented:
            regular(run / "temp")
            if marker_path.exists():
                raise ValueError("marcador de fase preexistente; no se reutiliza ni se sobrescribe")
            env["SKYCLAW_LAB_PHASE_FILE"] = str(marker_path)
            env["SKYCLAW_LAB_PHASE_TOKEN"] = token
            report["phase_token_sha256"] = hashlib.sha256(token.encode("utf-8")).hexdigest()
            report["phase_log_path"] = str(marker_path)
            report["phase_marker_precondition"] = "absent"
        with (
            (proof / "mo2-stdout.log").open("wb") as out,
            (proof / "mo2-stderr.log").open("wb") as err,
            external_dll_search(),
        ):
            # MO2 es GUI: CREATE_NO_WINDOW sólo evita una consola nueva (regla del paquete, test_subprocesos_sin_consola).
            process = subprocess.Popen(
                [str(mo2 / "ModOrganizer.exe")],
                cwd=mo2,
                env=env,
                stdout=out,
                stderr=err,
                creationflags=creationflags_sin_consola(),
            )
        await broker.wait_until_ready(timeout=90)
        report["bridge_ready"] = True
        # MO2 puede serializar el perfil al primer launch. Preparar esa
        # normalización con health antes del preview/snapshot del build.
        report["health_preflight"] = []
        for _attempt in range(2):
            challenge = build_attestation_challenge(
                data_root=mo2, mods_dir=mo2 / "mods", profile="WB315RC", physical_data_dir=run / "game/Data"
            )
            health = VfsJob.create(
                instance_id=vfs_instance_id(mo2),
                profile="WB315RC",
                tool_id="health",
                payload={},
                timeout_seconds=90,
                expected_fingerprint=challenge.profile_fingerprint,
                mutation_targets=(),
            )
            health_result = await broker.submit(
                health,
                challenge=challenge,
                install_root=mo2,
                data_root=mo2,
                mods_dir=mo2 / "mods",
                virtual_data_dir=run / "game/Data",
            )
            report["health_preflight"].append(health_result.to_dict())
            if health_result.success:
                health_sin_build = health.job_id
                break
            if "fingerprint" not in health_result.message:
                raise ValueError("health del candidato rechazado: " + health_result.message)
        else:
            raise ValueError("perfil no estable después del health")
        challenge = build_attestation_challenge(
            data_root=mo2, mods_dir=mo2 / "mods", profile="WB315RC", physical_data_dir=run / "game/Data"
        )
        request = {
            "schema": 1,
            "run_id": run_id,
            "profile": "WB315RC",
            "profile_fingerprint": challenge.profile_fingerprint,
            "manifest_sha256": digest(run / "manifest.json"),
            "load_order": recipe["order"],
            "inputs_sha256": {**recipe["expected_inputs"], "Skyrim.esm": digest(run / "game/Data/Skyrim.esm")},
            "output_root": str(mo2 / "overwrite"),
        }
        write(run / "bridge-request.json", request)
        job = VfsJob.from_dict(
            {
                "protocol_version": 1,
                "job_id": run_id,
                "instance_id": vfs_instance_id(mo2),
                "profile": "WB315RC",
                "tool_id": "wrye_bash",
                "payload": {
                    "run_root": str(run),
                    "request_sha256": digest(run / "bridge-request.json"),
                    "expected_plugins": recipe["order"],
                },
                "timeout_seconds": (
                    deadline
                    if case == "timeout-active"
                    else 0.6
                    if case == "timeout"
                    else 60
                    if case == "disconnect"
                    else 240
                ),
                "expected_fingerprint": challenge.profile_fingerprint,
                "mutation_targets": [str(p) for p in targets],
            }
        )
        write(proof / "job.json", job.to_dict())
        report["requested_timeout"] = job.timeout_seconds
        report["deadline_requested"] = deadline
        snapshot = await transaction.fenced_io(
            transaction.capture, run=run, data=mo2, profile="WB315RC", proof=proof, assert_owned=assert_owned
        )
        before = {str(p): value for p, value in snapshot.before.items()}
        report["snapshot_complete"] = True
        write(proof / "before.json", before)
        await transaction.fenced_io(_exigir_captura_local, root, recipe, snapshot.copies[run])
        if prepared:
            # El nuevo desafío vincula al worker con el perfil tras el health.
            # Comprobar además que ese perfil respeta la receta y el sort aprobado.
            if order_check is None:
                raise ValueError("falta la verificación de LOOT para el perfil estabilizado")
            actual = await transaction.fenced_io(resolve_prepared, root, run_id, "WB315RC")
            if actual != recipe:
                raise ValueError("cambió la receta preparada durante el arranque de MO2")
            await order_check()
        if case == "drift":
            drift = (bundle / "SkyClawWB315LL.exe").read_bytes()
            changed = bytearray(drift)
            changed[-1] ^= 1
            (bundle / "SkyClawWB315LL.exe").write_bytes(changed)
            injected_sha256 = digest(bundle / "SkyClawWB315LL.exe")
            report["drift_applied"] = True
        if instrumented:
            # Cota INFERIOR del vencimiento: el reloj del broker arranca con el `launch`, dentro de open_session.
            report["phase_probe_wall"] = time.time()
            if case == "timeout-active" and deadline is not None:
                report["phase_floor_wall"] = report["phase_probe_wall"] + deadline
                report["phase_floor_kind"] = "deadline"
        session = None
        # A partir de aquí incluso una excepción al abrir puede corresponder a un lanzamiento.
        health_sin_build = None
        try:
            session = await broker.open_session(
                job,
                challenge=challenge,
                install_root=mo2,
                data_root=mo2,
                mods_dir=mo2 / "mods",
                virtual_data_dir=run / "game/Data",
            )
        except Exception as exc:
            session = sesion_fallida_confirmada(exc, job_id=job.job_id)
            raise
        finally:
            if session is not None:
                report["native_job_object"] = session.job_object
        # Sólo una apertura devuelta por el broker tiene proceso y participa en el cierre.
        opened_session = session
        report["tool_pid"] = session.pid
        report["job_open_mono"] = time.monotonic()
        report["job_open_wall"] = time.time()
        if instrumented:
            trace: list[dict[str, Any]] = []
            report["phase_trace"] = trace
            phase_stop = asyncio.Event()
            phase_task = asyncio.create_task(_watch_phases(marker_path, phase_stop, trace, token))
        if case == "unexpected-write":
            (mo2 / "overwrite/foreign-marker.txt").write_text("fault injection RC5", encoding="utf-8")
        elif case == "profile-drift":
            (mo2 / "profiles/WB315RC/foreign-marker.txt").write_text("cambio concurrente RC5", encoding="utf-8")
        if case == "cancel":
            report["cancel_requested"] = session.returncode is None
            await session.cancel()
        if case == "cancel-active":
            # Disparo por evento, no por reloj: espera a que el sidecar haya empezado a cargar el motor
            # (CANCEL_ACTIVE_TRIGGER) y cancela por el mismo teardown (`_send_cancel`) que usa el timeout.
            # La cota inferior del vencimiento es el instante del cancel, tomado DESPUÉS de leer la fase
            # disparadora: esa fase queda como «observada» y el clasificador no le exige margen de reloj.
            await _wait_for_phase(report["phase_trace"], CANCEL_ACTIVE_TRIGGER, CANCEL_ACTIVE_WAIT_SECONDS)
            report["phase_floor_wall"] = time.time()
            report["phase_floor_kind"] = "cancel"
            report["phase_floor_observed"] = CANCEL_ACTIVE_TRIGGER
            report["cancel_requested"] = session.returncode is None
            await session.cancel()
        if case == "disconnect":
            if relay is None or process.poll() is not None:
                raise RuntimeError("corte TCP sin relay o con MO2 ya cerrado")
            await relay.cut()
            report["disconnect_method"] = "tcp-cut"
            report["disconnect_triggered"] = True
            report["launcher_alive_at_disconnect"] = process.poll() is None
        result = await session.result()
        report["result"] = result.to_dict()
        if result.success:
            comparison = comparar_plugins(leer_estructura(baseline), leer_estructura(mo2 / "overwrite" / PATCH))
            report["semantic_equal"] = comparison.equivalentes
        oficiales: tuple[str, ...] = ("Skyrim.esm",)
        lista = _lista_sellada(root, _seleccion(root))
        if lista is not None and recipe["order"] == list(lista.activos):
            oficiales = ampliada.PRIMARIOS
        fisicos = {n: request["inputs_sha256"][n] for n in oficiales}
        report["inputs_unchanged"] = (
            transaction.inventory(mo2 / "mods") == before[str(mo2 / "mods")] and hashes(run / "game/Data") == fisicos
        )
        report["virtual_plugins_physical_absent"] = all(
            not (run / "game/Data" / name).exists() for name in recipe["expected_inputs"] if name not in fisicos
        )
        report["patch_not_activated"] = patch_not_activated(mo2 / "profiles/WB315RC/plugins.txt", run / "game/Data")
        report["success"] = bool(
            result.success
            and report.get("semantic_equal")
            and report["inputs_unchanged"]
            and report["virtual_plugins_physical_absent"]
            and report["patch_not_activated"]
        )
    except Exception as exc:
        report.update(error_type=type(exc).__name__, error=str(exc), rollback_forbidden=exception_forbids_rollback(exc))
    finally:

        async def cleanup() -> None:
            report["launcher_started"] = process is not None
            if phase_stop is not None:
                phase_stop.set()
            if phase_task is not None:
                try:
                    await phase_task
                except Exception as exc:
                    report.update(close_error="phase watcher: " + str(exc), success=False)
            # La traza viva (report["phase_trace"]) es sólo diagnóstica: el veredicto sale de la lectura final,
            # más abajo, cuando el Job ya está confirmado vacío.
            try:
                await cerrar()
            except Exception as exc:
                report.update(close_error=str(exc), success=False)
            if relay is not None:
                try:
                    await relay.close()
                except Exception as exc:
                    report.update(relay_close_error=str(exc), success=False)
            report["quarantine_reason"] = broker.quarantine_reason
            report["instance_lock_exists"] = broker._instance_lock_path.exists()
            report["terminal_state"] = (
                str(opened_session.terminal_state.value) if opened_session is not None else "pending"
            )
            report["confirmed_terminal"] = opened_session.confirmed_terminal if opened_session is not None else False
            report["terminality_unknown"] = (
                opened_session.terminality_unknown if opened_session is not None else bool(broker.quarantine_reason)
            )
            events = []
            try:
                sesion_fisica = port.actual()
                if sesion_fisica is None:
                    await transaction.fenced_io(close_launcher, process)
                else:
                    # Con el broker cerrado, conservar los acuses para la validación final.
                    # Cerrar sólo el lanzador en reposo no acredita WB ni autoriza restauración.
                    if health_sin_build is not None:
                        while not broker._events.empty():
                            events.append(broker._events.get_nowait())
                        report["bridge_events_dropped"] = broker.bridge_events_dropped
                    if (
                        report["terminality_unknown"]
                        or report["quarantine_reason"]
                        or broker.bridge_events_dropped
                        or not (
                            report["confirmed_terminal"]
                            or _unico_health_cerrado(report, events, health_sin_build, run_id)
                        )
                    ):
                        raise ValueError("no se puede solicitar la salida de MO2 sin terminalidad confirmada")
                    if sesion_fisica.salida is None:
                        raise ValueError("falta el contrato de cierre del lanzador")
                    await transaction.fenced_io(port.cerrar_lanzador, process, sesion_fisica.salida)
                    report["launcher_close_method"] = "qt_idle"
                report["launcher_closed"] = True
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                report.update(close_error="MO2 launcher: " + str(exc), success=False, launcher_closed=False)
            while not broker._events.empty():
                events.append(broker._events.get_nowait())
            report["bridge_events"] = events
            report["bridge_events_dropped"] = broker.bridge_events_dropped
            code = salida_nativa(
                events,
                run_id=run_id,
                job_object=report.get("native_job_object"),
                descartados=broker.bridge_events_dropped,
            )
            terminal = code is not None
            report["native_terminal_event"] = terminal
            report["root_exit_code"] = code
            if opened_session is None:
                report["terminal_state"] = (
                    "confirmed"
                    if terminal
                    else "unknown"
                    if broker.quarantine_reason or report.get("rollback_forbidden")
                    else "not_started"
                )
                report["confirmed_terminal"] = terminal
                report["terminality_unknown"] = report["terminal_state"] == "unknown"
            # Un acuse ausente o contradictorio no se convierte en «no iniciado»
            # si hubo una sesión, una prueba de lanzamiento o una pérdida de evidencia.
            if not terminal and (
                opened_session is not None
                or "native_job_object" in report
                or not _sin_descartes(report)
                or any(not isinstance(e, dict) or e.get("job_id") == run_id for e in events)
            ):
                report.update(
                    success=False,
                    terminal_state="unknown",
                    confirmed_terminal=False,
                    terminality_unknown=True,
                    rollback_forbidden=True,
                )
                if not broker.quarantine_reason:
                    broker._quarantine_instance(run_id, "terminalidad del Job de WB315 sin prueba íntegra")
                report["quarantine_reason"] = broker.quarantine_reason
            if report["success"] and (code != 0 or not report["confirmed_terminal"]):
                report.update(success=False, rollback_forbidden=True)
            # Enumeración exclusivamente diagnóstica: nunca adquiere autoridad de terminación.
            remaining = []
            application = pathlib.Path(sys.executable)
            bootloader = os.getppid()
            try:
                if pathlib.Path(psutil.Process(bootloader).exe()) != application:
                    bootloader = -1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                bootloader = -1
            for p in psutil.process_iter(["pid", "exe"]):
                if (
                    p.pid != os.getpid()
                    and p.info["exe"]
                    and (
                        pathlib.Path(p.info["exe"]).is_relative_to(mo2)
                        or image_is_residual(
                            p.pid,
                            pathlib.Path(p.info["exe"]),
                            current=os.getpid(),
                            bootloader=bootloader,
                            application=application,
                            sidecar=root / "candidate/gpl/SkyClawWB315LL/SkyClawWB315LL.exe",
                        )
                    )
                ):
                    remaining.append(p.info)
            report["remaining_processes"] = remaining
            if instrumented and marker_path is not None:
                # Lectura final con el Job confirmado vacío (no quedan escritores): única fuente del veredicto.
                await transaction.fenced_io(
                    finalize_phase_evidence,
                    report,
                    marker_path=marker_path,
                    token=token,
                    evidence=proof / "engine-phase.json",
                    run_id=run_id,
                )
            if snapshot is not None:
                after = await transaction.fenced_io(transaction.observe, snapshot)
                write(proof / "after.json", {str(p): value for p, value in after.items()})
                report["run_inputs_unchanged"] = await transaction.fenced_io(
                    transaction.run_inputs_unchanged,
                    snapshot.before[run],
                    after[run],
                    original=snapshot.copies[run],
                    worker_only=opened_session is None,
                    run_id=run_id,
                )
                if not report["run_inputs_unchanged"]:
                    broker._quarantine_instance(
                        run_id, "cambio de input dentro de run; preservar master/fuentes/configuración"
                    )
                    report.update(success=False, passed=False, quarantine_reason=broker.quarantine_reason)
                report["profile_ini_inputs_unchanged"] = all(after[p] == snapshot.before[p] for p in targets[2:])
                overwrite = mo2 / "overwrite"
                report["overwrite_writes_expected"] = not snapshot.before[
                    overwrite
                ] and transaction.cambios_de_overwrite_validos(
                    snapshot.before[overwrite], after[overwrite], tool_started=opened_session is not None
                )
                if not report["overwrite_writes_expected"]:
                    broker._quarantine_instance(
                        run_id, "escritura inesperada en overwrite; conservar postimagen y reconciliar"
                    )
                    report.update(success=False, passed=False, quarantine_reason=broker.quarantine_reason)
                if not report["profile_ini_inputs_unchanged"]:
                    broker._quarantine_instance(
                        run_id, "cambio no atribuible a inputs/perfil/INI después de estabilizar MO2"
                    )
                    report.update(success=False, passed=False, quarantine_reason=broker.quarantine_reason)
            if snapshot is not None and not report["success"] and can_restore(report):
                await transaction.fenced_io(assert_owned)
                report["ownership_retained_during_recovery"] = True
                if drift is not None and injected_sha256 is not None:
                    restore_injected_drift(
                        root / "candidate/gpl/SkyClawWB315LL/SkyClawWB315LL.exe", drift, injected_sha256
                    )
                await transaction.fenced_io(
                    transaction.restore,
                    snapshot,
                    expected_post=after,
                    assert_owned=assert_owned,
                    allow_restore=lambda: can_restore(report),
                    tool_started=opened_session is not None,
                )
                report["rollback_verified"] = (
                    await transaction.fenced_io(transaction.observe, snapshot) == snapshot.before
                )
                report["restored_targets"] = [str(p) for p in snapshot.mutable]
                report["invariance_verified_targets"] = [str(p) for p in targets[2:]]
                report["expected_rejection"] = expected_failure(case, report)
            report["elapsed_seconds"] = round(time.monotonic() - started, 3)
            report["passed"] = (
                bool(
                    (case == "build" and report["success"] and can_restore(report))
                    or report.get("expected_rejection")
                    or report.get("expected_quarantine")
                )
                and "close_error" not in report
                and "relay_close_error" not in report
                and _sin_descartes(report)
                and report.get("profile_ini_inputs_unchanged") is True
            )
            try:
                await transaction.fenced_io(_revalidar_candidato, root, run_id, variant=variant)
                report["candidate_unchanged"] = True
            except (OSError, ValueError) as exc:
                report.update(candidate_unchanged=False, passed=False, candidate_error=str(exc))

        await transaction.fenced_task(cleanup())


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.case == "timeout-active" and args.deadline is None:
        raise ValueError("timeout-active exige --deadline explícito")
    if args.deadline is not None and not 0 < args.deadline <= 600:
        raise ValueError("--deadline fuera de rango")
    instrumented = bool(args.instrument or args.case in PHASE_CASES)
    if args.scenario == heavy.HEAVY_SCENARIO and not instrumented:
        raise ValueError(f"el escenario {heavy.HEAVY_SCENARIO} exige --instrument o un caso con fase")
    if args.make_lab_variant:
        value = make_lab_variant(
            args.root,
            frozen=getattr(sys, "frozen", False),
            machine=socket.gethostname(),
            executable=pathlib.Path(sys.executable),
        )
        print(json.dumps(value))
        return 0
    variant = bool(args.variant or instrumented)
    root = admit(
        args.root,
        frozen=getattr(sys, "frozen", False),
        machine=socket.gethostname(),
        executable=pathlib.Path(sys.executable),
        variant=variant,
    )
    if args.case == "preflight":
        write(
            root / "candidate-preflight.json",
            {"success": True, "application_sha256": digest(pathlib.Path(sys.executable))},
        )
        return 0
    ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
    try:
        return asyncio.run(
            execute(
                root,
                args.scenario,
                args.case,
                deadline=args.deadline,
                instrumented=instrumented,
                variant=variant,
            )
        )
    finally:
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
