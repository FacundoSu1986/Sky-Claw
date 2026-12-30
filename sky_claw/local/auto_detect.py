"""Zero-config auto-detection of MO2, Skyrim SE, LOOT and SSEEdit.

Searches common Windows paths, the Windows registry, and Steam
library folders to locate the tools Sky-Claw needs.  Every search
has a hard timeout so the startup experience stays fast.

Antes de buscar Skyrim en la máquina, ``juego_declarado_por_la_instancia_mo2`` lee el
``gamePath`` de la instancia MO2 configurada: el juego que MO2 lanza manda.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import logging
import os
import pathlib
import threading
from collections.abc import Callable
from typing import Any, TypeVar

from sky_claw.aislamiento import perfil_aislado
from sky_claw.app.core.path_resolver import descubrir_metadata_instancia_mo2
from sky_claw.config import (
    LOOT_SEARCH_PATHS,
    MO2_COMMON_PATHS,
    SEARCH_TIMEOUT_SECONDS,
    SKYRIM_COMMON_PATHS,
    STEAM_DEFAULT_PATHS,
    XEDIT_SEARCH_PATHS,
)
from sky_claw.local.frozen_runtime.effective_runtime.mo2_ini import leer_game_path_de_mo2
from sky_claw.local.frozen_runtime.effective_runtime.models import ObservationState
from sky_claw.local.frozen_runtime.storage import clones_state_dir, default_storage_root

logger = logging.getLogger(__name__)

_T = TypeVar("_T")


async def run_off_loop(fn: Callable[[], _T]) -> _T:
    """Ejecuta ``fn()`` en un hilo *daemon* puenteado al event loop.

    A diferencia de ``asyncio.to_thread`` —que despacha al default executor,
    cuyos hilos son NON-daemon y ``asyncio.run`` joinea sin timeout al cerrar—
    un hilo daemon no retiene el shutdown del loop ni del proceso: si una
    syscall de filesystem o de registro se cuelga, el worker se abandona al
    salir el intérprete en vez de colgarlo. El ``wait_for`` de cada detector
    puede así vencer y liberar el arranque aunque el probe siga bloqueado.
    """
    loop = asyncio.get_running_loop()
    future: asyncio.Future[_T] = loop.create_future()
    ctx = contextvars.copy_context()

    def _resolver(valor: Any, es_error: bool) -> None:
        # Corre en el hilo del loop: si el wait_for ya venció, el future está
        # cancelado y no hay nada que resolver (set_* lanzaría InvalidStateError).
        if future.cancelled():
            return
        if es_error:
            future.set_exception(valor)
        else:
            future.set_result(valor)

    def _worker() -> None:
        try:
            resultado = ctx.run(fn)
        except BaseException as exc:  # noqa: BLE001 — se re-propaga vía el future
            # Si el loop ya cerró (p. ej. tras el timeout), call_soon_threadsafe
            # lanza RuntimeError; el worker daemon muere en silencio.
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(_resolver, exc, True)
        else:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(_resolver, resultado, False)

    threading.Thread(target=_worker, name="autodetect", daemon=True).start()
    return await future


# Module-level aliases — used directly by AutoDetector methods so that
# tests can patch them via patch("sky_claw.local.auto_detect._MO2_COMMON", ...).
_MO2_COMMON: tuple[str, ...] = MO2_COMMON_PATHS
_STEAM_DEFAULT_PATHS: tuple[str, ...] = STEAM_DEFAULT_PATHS
_SKYRIM_COMMON: tuple[str, ...] = SKYRIM_COMMON_PATHS
_LOOT_COMMON: tuple[str, ...] = LOOT_SEARCH_PATHS
_XEDIT_COMMON: tuple[str, ...] = XEDIT_SEARCH_PATHS
_SEARCH_TIMEOUT: float = SEARCH_TIMEOUT_SECONDS


# ---------------------------------------------------------------------------
# Local AppData helper (patchable by tests)
# ---------------------------------------------------------------------------


def _local_appdata() -> pathlib.Path | None:
    r"""Return the user's local application data directory.

    On Windows this is typically ``C:\Users\<user>\AppData\Local``.
    Returns *None* when the home directory cannot be determined.
    """
    try:
        return pathlib.Path.home() / "AppData" / "Local"
    except RuntimeError:
        return None


# ---------------------------------------------------------------------------
# Windows registry helper (stdlib winreg, Windows-only)
# ---------------------------------------------------------------------------

try:
    import winreg  # type: ignore[import-not-found]

    _HAS_WINREG = True
except ImportError:
    _HAS_WINREG = False


def _read_registry_value(hive: int, subkey: str, value_name: str) -> str | None:
    """Read a string value from the Windows registry, or *None*."""
    if not _HAS_WINREG:
        return None
    try:
        with winreg.OpenKey(hive, subkey) as key:
            data, _ = winreg.QueryValueEx(key, value_name)
            return str(data)
    except OSError:
        return None


#: Donde Windows anota la ruta de los programas que se pueden abrir por nombre.
_APP_PATHS = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"


def programa_registrado(ejecutable: str) -> pathlib.Path | None:
    """Ruta de ``ejecutable`` según «App Paths» de Windows, o ``None`` si no está instalado.

    Mira primero la instalación para todos los usuarios y después la del usuario. No devuelve lo que no
    pueda lanzarse: la clave puede sobrevivir a una desinstalación. Con el perfil aislado no busca nada.
    """
    if perfil_aislado() or not _HAS_WINREG:
        return None
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        valor = _read_registry_value(hive, rf"{_APP_PATHS}\{ejecutable}", "")
        if not valor:
            continue
        ruta = pathlib.Path(os.path.expandvars(valor.strip().strip('"')))
        if ruta.name.casefold() == ejecutable.casefold() and ruta.is_file():
            return ruta
    return None


def pythons_registrados(version: str) -> list[pathlib.Path]:
    """Intérpretes de python.org de esa versión («3.11»), primero el del usuario y después el de todos (PEP 514).

    ``PythonCore`` es el nombre reservado para python.org. Conda, uv y otros se registran con el suyo. Con el perfil
    aislado no busca nada.
    """
    if perfil_aislado() or not _HAS_WINREG:
        return []
    clave = rf"SOFTWARE\Python\PythonCore\{version}\InstallPath"
    rutas = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        programa = _read_registry_value(hive, clave, "ExecutablePath")
        if not programa:
            carpeta = _read_registry_value(hive, clave, "")
            programa = os.path.join(carpeta, "python.exe") if carpeta else ""
        if programa and pathlib.Path(programa).is_file():
            rutas.append(pathlib.Path(programa))
    return rutas


# ---------------------------------------------------------------------------
# Steam library folders parser
# ---------------------------------------------------------------------------


def _parse_steam_library_folders(vdf_path: pathlib.Path) -> list[pathlib.Path]:
    """Return library root paths from ``libraryfolders.vdf``."""
    folders: list[pathlib.Path] = []
    if not vdf_path.exists():
        return folders
    try:
        text = vdf_path.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            line = line.strip().strip('"')
            if line.startswith("path"):
                _, _, val = line.partition('"')
                val = val.strip().strip('"').replace("\\\\", "\\")
                if val:
                    folders.append(pathlib.Path(val))
    except OSError:
        pass
    return folders


def _find_skyrim_in_steam_libraries(
    libraries: list[pathlib.Path],
) -> pathlib.Path | None:
    """Check each Steam library for a Skyrim install (SE/AE first, then LE)."""
    for lib in libraries:
        candidate = lib / "steamapps" / "common" / "Skyrim Special Edition"
        if (candidate / "SkyrimSE.exe").exists():
            return candidate
        # LE se instala en `common/Skyrim` con `Skyrim.exe`. Ver `_find_skyrim_inner`
        # para por qué esta rama tiene que existir también acá.
        candidate_le = lib / "steamapps" / "common" / "Skyrim"
        if (candidate_le / "Skyrim.exe").exists():
            return candidate_le
    return None


# ---------------------------------------------------------------------------
# Common search paths
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# AutoDetector
# ---------------------------------------------------------------------------


class AutoDetector:
    """Searches the local system for MO2, Skyrim SE, LOOT and SSEEdit."""

    @staticmethod
    async def find_mo2() -> pathlib.Path | None:
        """Locate Mod Organizer 2 (portable install with profiles)."""
        if perfil_aislado():
            logger.info("Perfil aislado: se omite la autodetección de MO2 en la máquina real.")
            return None
        return await asyncio.wait_for(
            run_off_loop(AutoDetector._find_mo2_inner),
            timeout=_SEARCH_TIMEOUT,
        )

    @staticmethod
    def _find_mo2_inner() -> pathlib.Path | None:
        # 1. Common portable paths.
        for raw in _MO2_COMMON:
            p = pathlib.Path(raw)
            if (p / "ModOrganizer.exe").exists():
                logger.info("Auto-detected MO2 at %s", p)
                return p

        # 2. AppData: %LOCALAPPDATA%\ModOrganizer\*
        local_appdata = _local_appdata()
        if local_appdata is not None:
            mo_dir = local_appdata / "ModOrganizer"
            if mo_dir.is_dir():
                for child in mo_dir.iterdir():
                    if child.is_dir() and (child / "ModOrganizer.exe").exists():
                        logger.info("Auto-detected MO2 at %s", child)
                        return child

        # 3. Program Files
        for pf in (r"C:\Program Files", r"C:\Program Files (x86)"):
            candidate = pathlib.Path(pf) / "Mod Organizer 2"
            if (candidate / "ModOrganizer.exe").exists():
                logger.info("Auto-detected MO2 at %s", candidate)
                return candidate

        return None

    @staticmethod
    async def find_skyrim() -> pathlib.Path | None:
        """Ubica Skyrim (SE/AE/LE) vía registro, librerías de Steam y rutas comunes."""
        if perfil_aislado():
            logger.info("Perfil aislado: se omite la autodetección de Skyrim en la máquina real.")
            return None
        return await asyncio.wait_for(
            run_off_loop(AutoDetector._find_skyrim_inner),
            timeout=_SEARCH_TIMEOUT,
        )

    @staticmethod
    def _find_skyrim_inner() -> pathlib.Path | None:
        """Raíz del juego para el zero-config de ``local_cfg.skyrim_path``.

        Tiene que reconocer **al menos** las mismas instalaciones que
        ``EnvironmentScanner._find_skyrim``, y no por prolijidad: de este detector sale
        la raíz que ``AppContext.start_full`` mete en el sandbox del ``PathValidator``,
        mientras que la carpeta que la GUI le pasa a ``ensure_skse`` sale del snapshot
        del scanner. Una fuente que el scanner reconozca y este no deja el sandbox sin
        la raíz del juego, y el "Instalar SKSE" muere con ``PathViolationError`` en la
        primera línea del instalador, con la aprobación del operador ya consumida.
        Faltaban cuatro: la vista WOW6432Node de SSE, el registro de LE, el de GOG y la
        librería de Steam de LE. ``tests/test_paridad_deteccion_skyrim.py`` enumera las
        fuentes y congela la paridad.
        """
        hive = winreg.HKEY_LOCAL_MACHINE if _HAS_WINREG else 0

        # 1. Registro — Steam (SE/AE en ambas vistas del registro, y LE)
        for subkey in (
            r"SOFTWARE\Bethesda Softworks\Skyrim Special Edition",
            r"SOFTWARE\WOW6432Node\Bethesda Softworks\Skyrim Special Edition",
            r"SOFTWARE\Bethesda Softworks\Skyrim",
        ):
            reg_path = _read_registry_value(hive, subkey, "Installed Path")
            if reg_path:
                p = pathlib.Path(reg_path)
                if (p / "SkyrimSE.exe").exists() or (p / "Skyrim.exe").exists():
                    logger.info("Auto-detected Skyrim (registry) at %s", p)
                    return p

        # 2. Registro — GOG
        gog_path = _read_registry_value(hive, r"SOFTWARE\WOW6432Node\GOG.com\Games\1711230643", "path")
        if gog_path:
            p = pathlib.Path(gog_path)
            if (p / "SkyrimSE.exe").exists():
                logger.info("Auto-detected Skyrim (GOG) at %s", p)
                return p

        # 3. Steam libraryfolders.vdf
        for steam_root in _STEAM_DEFAULT_PATHS:
            vdf = pathlib.Path(steam_root) / "steamapps" / "libraryfolders.vdf"
            libs = _parse_steam_library_folders(vdf)
            if libs:
                found = _find_skyrim_in_steam_libraries(libs)
                if found:
                    logger.info("Auto-detected Skyrim (Steam) at %s", found)
                    return found

        # 4. Common direct paths
        for raw in _SKYRIM_COMMON:
            p = pathlib.Path(raw)
            if (p / "SkyrimSE.exe").exists() or (p / "Skyrim.exe").exists():
                logger.info("Auto-detected Skyrim at %s", p)
                return p

        return None

    @staticmethod
    async def find_loot() -> pathlib.Path | None:
        """Locate the LOOT executable."""
        if perfil_aislado():
            logger.info("Perfil aislado: se omite la autodetección de LOOT en la máquina real.")
            return None
        return await asyncio.wait_for(
            run_off_loop(AutoDetector._find_loot_inner),
            timeout=_SEARCH_TIMEOUT,
        )

    @staticmethod
    def _find_loot_inner() -> pathlib.Path | None:
        for raw in _LOOT_COMMON:
            p = pathlib.Path(raw)
            exe = p / "LOOT.exe"
            if exe.exists():
                logger.info("Auto-detected LOOT at %s", exe)
                return exe

        # Check PATH
        import shutil

        loot_in_path = shutil.which("LOOT")
        if loot_in_path:
            logger.info("Auto-detected LOOT in PATH: %s", loot_in_path)
            return pathlib.Path(loot_in_path)

        return None

    @staticmethod
    async def find_xedit() -> pathlib.Path | None:
        """Locate the SSEEdit executable."""
        if perfil_aislado():
            logger.info("Perfil aislado: se omite la autodetección de xEdit en la máquina real.")
            return None
        return await asyncio.wait_for(
            run_off_loop(AutoDetector._find_xedit_inner),
            timeout=_SEARCH_TIMEOUT,
        )

    @staticmethod
    def _find_xedit_inner() -> pathlib.Path | None:
        for raw in _XEDIT_COMMON:
            p = pathlib.Path(raw)
            exe = p / "SSEEdit.exe"
            if exe.exists():
                logger.info("Auto-detected SSEEdit at %s", exe)
                return exe

        import shutil

        xedit_in_path = shutil.which("SSEEdit")
        if xedit_in_path:
            logger.info("Auto-detected SSEEdit in PATH: %s", xedit_in_path)
            return pathlib.Path(xedit_in_path)

        return None

    @staticmethod
    async def detect_all() -> dict[str, str | None]:
        """Run all detectors concurrently and return a summary dict."""
        mo2, skyrim, loot, xedit = await asyncio.gather(
            AutoDetector.find_mo2(),
            AutoDetector.find_skyrim(),
            AutoDetector.find_loot(),
            AutoDetector.find_xedit(),
            return_exceptions=True,
        )

        def _to_str(val: Any) -> str | None:
            if isinstance(val, pathlib.Path):
                return str(val)
            if isinstance(val, BaseException):
                logger.warning("Auto-detect error: %s", val)
                return None
            return None

        return {
            "mo2_root": _to_str(mo2),
            "skyrim_path": _to_str(skyrim),
            "loot_exe": _to_str(loot),
            "xedit_exe": _to_str(xedit),
        }


def juego_declarado_por_la_instancia_mo2(
    mo2_root: pathlib.Path,
    *,
    storage_root: pathlib.Path | None = None,
) -> pathlib.Path | None:
    """``gamePath`` de la instancia MO2 configurada, si es un Skyrim utilizable; si no, ``None``.

    MO2 lanza el juego desde ese ``gamePath``. Si el zero-config eligiera otro (el de Steam, por registro), LOOT, el
    sandbox y MO2 operarían sobre instalaciones distintas: rig MVP 2026-12-07, P4. Leer la config de la instancia NO es
    descubrir la máquina, así que vale bajo perfil aislado, con una excepción: la instancia GLOBAL de
    ``%LOCALAPPDATA%`` sí es la máquina real, y bajo aislamiento solo se lee el INI portable de ``mo2_root``.

    Todo el que elige el juego con ``find_skyrim``/``detect_all`` la consulta antes (el arranque y ``first_run.py``):
    el ancla de ``tests/test_rutas_desde_instancia_mo2.py`` enumera a esos llamadores y rompe con uno nuevo.

    ``None`` (el caller sigue con ``AutoDetector``) cuando:

    - no hay INI de instancia o su metadata es inconsistente;
    - ``gamePath`` no está ``OBSERVED`` (ausente o ilegible: nunca se adivina el valor);
    - la carpeta no contiene ``SkyrimSE.exe`` ni ``Skyrim.exe``;
    - el Frozen Runtime tiene Clones registrados (o no se puede saber): el ``gamePath`` podría ser un Clone, y la
      superficie 1 del game path la gobierna el binder de P5 con su oráculo (ADR 0012 §29.4), no el zero-config.
    """
    if perfil_aislado():
        ini_portable = mo2_root / "ModOrganizer.ini"
        ini: pathlib.Path | None = ini_portable if ini_portable.is_file() else None
    else:
        try:
            metadata = descubrir_metadata_instancia_mo2(mo2_root)
        except RuntimeError as exc:
            logger.info("Zero-config: metadata de la instancia MO2 inconsistente; no se lee gamePath (%s).", exc)
            return None
        ini = metadata.ini if metadata is not None else None
    if ini is None:
        return None

    evidencia = leer_game_path_de_mo2(ini)
    if evidencia.state is not ObservationState.OBSERVED or not evidencia.path:
        logger.info("Zero-config: la instancia MO2 no declara un gamePath legible (%s).", evidencia.detail)
        return None
    juego = pathlib.Path(evidencia.path)
    if not ((juego / "SkyrimSE.exe").is_file() or (juego / "Skyrim.exe").is_file()):
        logger.warning("Zero-config: el gamePath de la instancia MO2 (%s) no contiene el ejecutable de Skyrim.", juego)
        return None

    clones = clones_state_dir(storage_root if storage_root is not None else default_storage_root())
    try:
        hay_clones = clones.is_dir() and any(clones.glob("*.json"))
    except OSError:
        hay_clones = True
    if hay_clones:
        logger.warning(
            "Zero-config: hay Clones del Frozen Runtime registrados; el gamePath de MO2 (%s) no se adopta sin el "
            "oráculo de P5.",
            juego,
        )
        return None
    return juego


async def juego_declarado_por_la_instancia_mo2_async(
    mo2_root: pathlib.Path,
    *,
    storage_root: pathlib.Path | None = None,
) -> pathlib.Path | None:
    """:func:`juego_declarado_por_la_instancia_mo2` fuera del event loop y con espera acotada.

    Lee el INI de MO2, el ``gamePath`` y el estado de Clones: E/S que se puede colgar en una
    unidad o VFS lenta. Corre en el hilo *daemon* de :func:`run_off_loop` (nunca
    ``asyncio.to_thread``, cuyos hilos non-daemon ``asyncio.run`` joinea sin timeout) con el
    mismo techo que los detectores; si vence, o si el disco responde con un ``OSError``
    (``Path.is_file`` propaga ``PermissionError``), devuelve ``None`` y el llamador sigue con el
    respaldo de autodetección: la instancia es una preferencia, no un requisito del arranque.
    Única entrada para los llamadores fuera de este módulo.
    """
    try:
        return await asyncio.wait_for(
            run_off_loop(functools.partial(juego_declarado_por_la_instancia_mo2, mo2_root, storage_root=storage_root)),
            timeout=_SEARCH_TIMEOUT,
        )
    except TimeoutError:
        logger.warning(
            "Zero-config: leer la instancia MO2 (%s) superó %ss; se sigue con la autodetección.",
            mo2_root,
            _SEARCH_TIMEOUT,
        )
        return None
    except OSError as exc:
        logger.warning(
            "Zero-config: no se pudo leer la instancia MO2 (%s): %s; se sigue con la autodetección.",
            mo2_root,
            exc,
        )
        return None
