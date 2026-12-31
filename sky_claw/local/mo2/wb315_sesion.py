"""Inicio automático y aislado de la sesión correspondiente a una copia preparada de WB315.

El padre (sesión de preparación) lanza la copia verificada como proceso desacoplado
con ``--wait-pid <pid>`` y luego se cierra limpiamente. El hijo espera a que el padre
termine y a que los puertos 8080/8765 queden libres antes de enlazar NiceGUI y aiohttp.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import logging
import os
import re
import subprocess
import time
import tomllib
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from sky_claw.app.gui import ventana
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import portable, vista_stock
from sky_claw.local.mo2.wb315_candidate_lab import external_dll_search

logger = logging.getLogger(__name__)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0x00000000
_DETACHED_PROCESS = 0x00000008
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000
_VARS_SISTEMA = (
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "COMPUTERNAME",
    "OS",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    "PROCESSOR_IDENTIFIER",
    "SYSTEMDRIVE",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMW6432",
    "COMMONPROGRAMFILES",
    "COMMONPROGRAMFILES(X86)",
    "ALLUSERSPROFILE",
    "PROGRAMDATA",
    "PUBLIC",
    "LANG",
    "USERNAME",
    "USERDOMAIN",
)


@dataclass(frozen=True, slots=True)
class DatosCopiaLanzable:
    """Rutas verificadas necesarias para lanzar la GUI aislada de una copia preparada."""

    raiz: Path
    ident: str
    perfil: str
    exe: Path
    controller: Path
    mo2_root: Path
    skyrim_path: Path
    db_path: Path
    staging_dir: Path
    install_dir: Path
    loot_exe: Path


def _exigir_dir_regular(ruta: Path) -> Path:
    resuelta = portable.regular(ruta)
    if not resuelta.is_dir() or resuelta.resolve() != resuelta:
        raise ValueError(f"Directorio ausente o no regular: {ruta}")
    return resuelta


def _exigir_archivo_regular(ruta: Path) -> Path:
    resuelta = portable.regular(ruta)
    if not resuelta.is_file() or resuelta.resolve() != resuelta:
        raise ValueError(f"Archivo ausente o no regular: {ruta}")
    return resuelta


def verificar_copia_lanzable(raiz: Path) -> DatosCopiaLanzable:
    """Comprueba de forma fail-closed que ``raiz`` sea una copia preparada, sellada y lanzable."""
    if not isinstance(raiz, Path):
        raiz = Path(raiz)
    if not raiz.is_absolute() or not portable.regular(raiz).is_dir() or raiz.resolve() != raiz:
        raise ValueError("La raíz de la copia preparada debe ser un directorio físico absoluto.")
    if not vista_stock.es_de_calculo(raiz):
        raise ValueError("La copia no cuenta con una admisión sellada válida.")
    ident = raiz.name[6:]
    portable.exigir_uuid(ident)

    marca = _exigir_archivo_regular(raiz / "portable.json")
    datos_marca = json.loads(marca.read_bytes().decode("utf-8"))
    if (
        not isinstance(datos_marca, dict)
        or set(datos_marca) != {"edition", "run_id", "manifest_sha256"}
        or datos_marca.get("edition") != vista_stock.EDICION_CALCULO
        or datos_marca.get("run_id") != ident
    ):
        raise ValueError("Marca portable.json inválida para esta copia.")
    esperado = datos_marca.get("manifest_sha256")
    manifiesto = _exigir_archivo_regular(raiz / "candidate" / "manifest.json")
    if (
        not isinstance(esperado, str)
        or not _SHA256_RE.fullmatch(esperado)
        or hashlib.sha256(manifiesto.read_bytes()).hexdigest() != esperado
    ):
        raise ValueError("El manifiesto de la copia no coincide con su sello portable.json.")

    exe = _exigir_archivo_regular(raiz / "candidate" / "mit" / "SkyClawApp.exe")
    controller = _exigir_dir_regular(raiz / "controller")
    for sub in ("home", "roaming", "local", "temp"):
        _exigir_dir_regular(controller / sub)

    cfg_path = _exigir_archivo_regular(controller / "home" / ".sky_claw" / "config.toml")
    cfg = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    stage6 = cfg.get("stage6")
    if not isinstance(stage6, dict):
        raise ValueError("Falta la sección [stage6] en la configuración de la copia.")
    perfil = vista_stock.validar_nombre(stage6.get("profile"))

    mo2_root = _exigir_dir_regular(raiz / "instances" / ident / "mo2")
    skyrim_path = _exigir_dir_regular(raiz / "runs" / ident / "game")
    if vista_stock.validar(raiz, mo2_root, skyrim_path) != ident:
        raise ValueError("La instancia de MO2 y el juego no coinciden con la copia.")

    loot_raw = cfg.get("loot_exe")
    if not isinstance(loot_raw, str) or not loot_raw.strip():
        raise ValueError("Falta la ruta privada de LOOT en config.toml.")
    loot_exe = _exigir_archivo_regular(Path(loot_raw))
    if not loot_exe.is_relative_to(raiz):
        raise ValueError("LOOT configurado fuera de la copia aislada.")

    install_dir = _exigir_dir_regular(raiz / "stage6-app" / "tools")
    staging_dir = _exigir_dir_regular(raiz / "stage6-app" / "staging")
    db_path = portable.regular(raiz / "stage6-app" / "mod_registry.db")
    return DatosCopiaLanzable(
        raiz=raiz,
        ident=ident,
        perfil=perfil,
        exe=exe,
        controller=controller,
        mo2_root=mo2_root,
        skyrim_path=skyrim_path,
        db_path=db_path,
        staging_dir=staging_dir,
        install_dir=install_dir,
        loot_exe=loot_exe,
    )


def entorno_sesion_aislada(
    raiz: Path, *, datos: DatosCopiaLanzable | None = None, heredar_sin_navegador: bool = True
) -> dict[str, str]:
    """Arma un entorno limpio y aislado para la sesión hija sin filtrar perfil ni credenciales."""
    verificado = datos if datos is not None else verificar_copia_lanzable(raiz)
    env: dict[str, str] = {}
    for clave in _VARS_SISTEMA:
        valor = os.environ.get(clave)
        if valor:
            env[clave] = valor
    sys_root = env.get("SYSTEMROOT") or os.environ.get("SYSTEMROOT") or ""
    if sys_root:
        env["PATH"] = os.pathsep.join(
            (
                str(Path(sys_root) / "System32"),
                str(Path(sys_root) / "System32" / "WindowsPowerShell" / "v1.0"),
                sys_root,
            )
        )
    elif os.environ.get("PATH"):
        env["PATH"] = os.environ["PATH"]
    ctl = verificado.controller
    home = ctl / "home"
    temp = ctl / "temp"
    env.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "HOMEDRIVE": home.drive,
            "HOMEPATH": str(home)[len(home.drive) :],
            "APPDATA": str(ctl / "roaming"),
            "LOCALAPPDATA": str(ctl / "local"),
            "TEMP": str(temp),
            "TMP": str(temp),
            "TMPDIR": str(temp),
            "SKYCLAW_ISOLATED": "1",
            "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
            "MO2_PATH": str(verificado.mo2_root),
            "MO2_MODS_PATH": str(verificado.mo2_root / "mods"),
            "SKYRIM_PATH": str(verificado.skyrim_path),
            "LOOT_EXE": str(verificado.loot_exe),
        }
    )
    if heredar_sin_navegador and os.environ.get("SKY_CLAW_GUI_NO_BROWSER") == "1":
        env["SKY_CLAW_GUI_NO_BROWSER"] = "1"
    return env


def construir_comando_sesion(datos: DatosCopiaLanzable, *, wait_pid: int | None = None) -> list[str]:
    """Construye la línea de comandos explícita para lanzar la GUI de la copia verificada."""
    cmd = [
        str(datos.exe),
        "--mode",
        "gui",
        "--mo2-root",
        str(datos.mo2_root),
        "--profile",
        datos.perfil,
        "--skyrim-path",
        str(datos.skyrim_path),
        "--db-path",
        str(datos.db_path),
        "--staging-dir",
        str(datos.staging_dir),
        "--install-dir",
        str(datos.install_dir),
        "--loot-exe",
        str(datos.loot_exe),
    ]
    if wait_pid is not None:
        if type(wait_pid) is not int or wait_pid <= 0:
            raise ValueError("wait_pid debe ser un entero positivo.")
        cmd.extend(["--wait-pid", str(wait_pid)])
    return cmd


def lanzar_desacoplado(
    comando: Sequence[str], *, directorio: Path, entorno: Mapping[str, str], registro: Path
) -> subprocess.Popen[bytes]:
    """Lanza un programa que sigue abierto cuando termina éste. Sus bibliotecas no salen del runtime congelado."""
    flags = 0
    if os.name == "nt":
        flags = _DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW
    proceso: subprocess.Popen[bytes] | None = None
    try:
        with registro.open("xb") as salida, external_dll_search():
            proceso = subprocess.Popen(
                list(comando),
                cwd=directorio,
                env=dict(entorno),
                stdin=subprocess.DEVNULL,
                stdout=salida,
                stderr=subprocess.STDOUT,
                close_fds=True,
                creationflags=flags,
            )
    except OSError as exc:
        if proceso is None:
            raise
        # Ya está corriendo. Sólo quien lo pidió sabe si se lo puede cortar.
        logger.warning("No se restauró la búsqueda de bibliotecas de Sky-Claw (%s)", type(exc).__name__)
    return proceso


def lanzar_sesion_aislada(raiz: Path, *, wait_pid: int | None = None) -> int:
    """Lanza la GUI de la copia preparada en un proceso desacoplado y devuelve su PID."""
    datos = verificar_copia_lanzable(raiz)
    cmd = construir_comando_sesion(datos, wait_pid=wait_pid)
    env = entorno_sesion_aislada(datos.raiz, datos=datos)
    logs_dir = portable.regular(datos.controller / "logs")
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = portable.regular(logs_dir / f"handoff-{uuid.uuid4().hex}.log")
    return int(lanzar_desacoplado(cmd, directorio=datos.controller, entorno=env, registro=log_path).pid)


def _esperar_pid_windows(wait_pid: int, restante_ms: int) -> None:
    if restante_ms <= 0:
        raise RuntimeError(f"Se agotó el tiempo esperando al proceso padre ({wait_pid}).")
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(_SYNCHRONIZE, False, wait_pid)
    if not handle:
        return
    try:
        resultado = kernel32.WaitForSingleObject(handle, restante_ms)
        if resultado != _WAIT_OBJECT_0:
            raise RuntimeError(f"El proceso padre ({wait_pid}) no cerró dentro del plazo esperado.")
    finally:
        kernel32.CloseHandle(handle)


def esperar_salida_padre(
    wait_pid: int,
    *,
    puertos: tuple[int, ...] = (8080, 8765),
    timeout: float = 35.0,
) -> None:
    """Espera a que el proceso padre salga y los puertos locales queden libres (fail-closed)."""
    if type(wait_pid) is not int or wait_pid <= 0 or wait_pid == os.getpid():
        raise ValueError("wait_pid inválido para el traspaso de sesión.")
    limite = time.monotonic() + timeout
    if os.name == "nt":
        restante_ms = max(0, int((limite - time.monotonic()) * 1000))
        _esperar_pid_windows(wait_pid, restante_ms)
    while time.monotonic() < limite:
        if all(ventana.puerto_libre(p) for p in puertos):
            return
        time.sleep(0.15)
    ocupados = [p for p in puertos if not ventana.puerto_libre(p)]
    raise RuntimeError(f"Los puertos {ocupados} siguen ocupados tras esperar el cierre de la sesión anterior.")
