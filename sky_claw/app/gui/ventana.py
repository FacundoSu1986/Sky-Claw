"""Ventana propia: la GUI en Edge o Chrome, sin pestañas ni barra de direcciones.

NiceGUI dibuja la interfaz en un navegador. Como una pestaña más se pierde entre las otras y convive
con las extensiones del usuario, que ven la pantalla donde se cargan las claves. En modo aplicación
(``--app=``) el mismo motor abre una ventana sola, con perfil aparte. No suma dependencias: usa el
Edge que trae Windows o el Chrome ya instalado, y sin ellos abre el navegador por defecto. La sesión
aislada de una copia no busca programas: le pide la página al Explorador.

Anclas: ``tests/test_ventana_propia.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import http.client
import logging
import math
import os
import pathlib
import socket
import subprocess
import sys
import webbrowser
from collections.abc import Callable, Iterator

from sky_claw.aislamiento import perfil_aislado
from sky_claw.app.gui.icons import _ICON_EMBLEMA_SRC
from sky_claw.config import Config
from sky_claw.local.auto_detect import programa_registrado, run_off_loop
from sky_claw.sin_consola import creationflags_sin_consola

logger = logging.getLogger(__name__)

#: En orden de preferencia (Edge viene con Windows 10 y 11), con los argumentos que sólo conoce cada uno.
NAVEGADORES: dict[str, tuple[str, ...]] = {
    "msedge.exe": ("--disable-features=msForceBrowserSignIn",),
    "chrome.exe": ("--no-default-browser-check",),
}

_CARPETA_DE_PERFILES: pathlib.Path = Config.DEFAULT_CONFIG_DIR / "ventana"
#: Con menos de unos 930 de alto, contando la barra de título, el menú lateral no entra entero.
_ANCHO_INICIAL, _ALTO_INICIAL = 1440, 960
_PASO_SEGUNDOS = 0.1
_CONSULTA_SEGUNDOS = 5.0
_IPV6_SEGUNDOS = 0.25

#: Procesos lanzados. Sin la referencia, ``Popen`` avisa ``ResourceWarning`` al recolectarse.
_VENTANAS: list[subprocess.Popen[bytes]] = []

#: Con este código uvicorn corta las conexiones cuando se apaga en orden; si el proceso muere, llega 1006.
CODIGO_DE_APAGADO = 1012

#: Lo recibe cada ventana al conectarse. ``once``: cada reconexión vuelve a pedirlo y no se acumulan.
JS_CERRARSE_CON_SKY_CLAW = f"""
window.socket.once("disconnect", (_motivo, detalle) => {{
  if (detalle?.context?.code === {CODIGO_DE_APAGADO}) window.close();
}});
"""


# ── Abrir ─────────────────────────────────────────────────────────────────────


def abrir(puerto: int) -> bool:
    """Abre la GUI en la ventana propia o, si no se puede, en el navegador. Dice si falta ver que llegue."""
    if abrir_ventana(puerto) or abrir_desde_el_explorador(puerto):
        return True
    logger.info("Sin ventana propia: se abre el navegador por defecto")
    abrir_navegador(puerto)
    return False


def abrir_ventana(puerto: int) -> bool:
    """Abre la GUI en Edge o Chrome sin pestañas; ``False`` si no hay ninguno o no arrancan."""
    for ejecutable, propios in NAVEGADORES.items():
        programa = programa_registrado(ejecutable)
        if programa is None:
            continue
        try:
            _lanzar(programa, _url_de_la_ventana(puerto), propios)
        except OSError:
            logger.warning("No se pudo abrir la ventana con %s", ejecutable, exc_info=True)
            continue
        return True
    return False


def abrir_desde_el_explorador(puerto: int) -> bool:
    """Abre la GUI de una sesión aislada en el navegador de siempre. ``False`` si no lo es o si no se pudo.

    Esa sesión redirige las carpetas del usuario y el navegador que las hereda arranca vacío: Edge y Firefox tapan
    la página con su bienvenida y Chrome ni la pide hasta que se la contesta. El Explorador no las hereda.
    """
    if sys.platform != "win32" or not perfil_aislado():
        return False
    try:
        _ejecutar([os.path.join(os.environ["SYSTEMROOT"], "explorer.exe"), _url_numerica(puerto)])
    except (KeyError, OSError):
        logger.warning("No se pudo abrir la página desde el Explorador", exc_info=True)
        return False
    return True


def abrir_navegador(puerto: int) -> None:
    """Abre la GUI en el navegador por defecto del usuario."""
    with _sin_dlls_del_exe():
        webbrowser.open(_url_numerica(puerto))


async def abrir_al_arrancar(
    puerto: int, *, servidor_listo: Callable[[], bool], alguien_llego: Callable[[], bool], espera: float
) -> None:
    """Abre la ventana cuando el servidor atiende y, si en ``espera`` segundos nadie llegó, el navegador."""
    while not servidor_listo():
        await asyncio.sleep(_PASO_SEGUNDOS)
    if not await run_off_loop(lambda: abrir(puerto)):
        return
    # Se cuentan vueltas y no reloj: el arranque puede bloquear el loop varios segundos, y ese tiempo
    # no es demora de la ventana.
    for _ in range(math.ceil(espera / _PASO_SEGUNDOS)):
        if alguien_llego():
            return
        await asyncio.sleep(_PASO_SEGUNDOS)
    logger.warning("Nadie pidió la página en %.0f s: se abre el navegador por defecto", espera)
    await run_off_loop(lambda: abrir_navegador(puerto))


def _url_numerica(puerto: int) -> str:
    return f"http://127.0.0.1:{puerto}/"


def _url_de_la_ventana(puerto: int) -> str:
    """``localhost``, porque con ``127.0.0.1`` Chromium no vuelve a encontrar el tamaño y la posición que guardó.

    Con ese nombre el navegador prueba antes ``::1``, donde Sky-Claw no escucha: si ahí atiende otro
    programa, la ventana mostraría su página y se usa la dirección numérica.
    """
    try:
        with socket.create_connection(("::1", puerto), timeout=_IPV6_SEGUNDOS):
            return _url_numerica(puerto)
    except OSError:
        return f"http://localhost:{puerto}/"


def _lanzar(programa: pathlib.Path, url: str, propios: tuple[str, ...]) -> None:
    perfil = _CARPETA_DE_PERFILES / programa.stem.lower()
    # Chromium recuerda en el perfil cómo quedó la ventana y estos argumentos lo pisan: sólo la primera vez.
    geometria = [] if perfil.exists() else _geometria_inicial()
    perfil.mkdir(parents=True, exist_ok=True)
    argumentos = [
        str(programa),
        f"--app={url}",
        f"--user-data-dir={perfil}",
        "--no-first-run",
        "--disable-extensions",
        "--disable-sync",
        # La ventana sólo muestra esta PC: no necesita red propia ni ofrecer una cuenta.
        "--disable-background-networking",
        "--disable-component-update",
        *propios,
        *geometria,
    ]
    _ejecutar(argumentos, perfil)


def _ejecutar(argumentos: list[str], carpeta: pathlib.Path | None = None) -> None:
    with _sin_dlls_del_exe():
        _VENTANAS.append(
            subprocess.Popen(
                argumentos,
                cwd=carpeta,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags_sin_consola(),
            )
        )


@contextlib.contextmanager
def _sin_dlls_del_exe() -> Iterator[None]:
    """Evita que el programa lanzado herede la carpeta temporal del ``.exe`` como ruta de DLL.

    PyInstaller la fija con ``SetDllDirectoryW`` y los hijos la heredan (su documentación: «Launching
    External Programs from the Frozen Application»). Un navegador que sigue abierto podría dejarla en
    uso y Windows no la borraría al cerrar Sky-Claw.
    """
    carpeta = getattr(sys, "_MEIPASS", None)
    if sys.platform != "win32" or carpeta is None:
        yield
        return
    kernel32 = ctypes.windll.kernel32
    kernel32.SetDllDirectoryW(None)
    try:
        yield
    finally:
        kernel32.SetDllDirectoryW(carpeta)


# ── Tamaño inicial ────────────────────────────────────────────────────────────


def _geometria_inicial() -> list[str]:
    """Tamaño y posición de la primera apertura: centrada y sin pasarse de la pantalla."""
    area = _area_de_trabajo()
    if area is None:
        return []
    izquierda, arriba, derecha, abajo = area
    ancho = min(_ANCHO_INICIAL, derecha - izquierda)
    alto = min(_ALTO_INICIAL, abajo - arriba)
    x = izquierda + (derecha - izquierda - ancho) // 2
    y = arriba + (abajo - arriba - alto) // 2
    return [f"--window-size={ancho},{alto}", f"--window-position={x},{y}"]


def _area_de_trabajo() -> tuple[int, int, int, int] | None:
    """Bordes del escritorio sin la barra de tareas (izquierda, arriba, derecha, abajo), en píxeles lógicos."""
    if sys.platform != "win32":
        return None
    user32 = ctypes.windll.user32
    bordes = (ctypes.c_long * 4)()
    try:
        if not user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(bordes), 0):  # SPI_GETWORKAREA
            return None
        escala = user32.GetDpiForSystem() / 96
    except (AttributeError, OSError):
        return None
    izquierda, arriba, derecha, abajo = (round(borde / escala) for borde in bordes)
    return izquierda, arriba, derecha, abajo


# ── Puerto ocupado ────────────────────────────────────────────────────────────


def puerto_libre(puerto: int) -> bool:
    """Prueba el mismo ``bind`` que va a hacer el servidor: también falla si Windows reservó el puerto."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sonda:
        if os.name == "posix":
            sonda.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sonda.bind(("127.0.0.1", puerto))
        except OSError:
            return False
    return True


def atender_puerto_ocupado(puerto: int) -> None:
    """Segundo doble clic: muestra la sesión que ya está abierta. Si el puerto es de otro programa, avisa y sale."""
    if _atiende_sky_claw(puerto):
        logger.info("Sky-Claw ya está abierto: se abre otra ventana sobre esa sesión")
        abrir(puerto)
        return
    mensaje = (
        f"Sky-Claw no pudo abrirse: otro programa está usando el puerto {puerto} de esta PC.\n\n"
        "Cerrá ese programa y volvé a abrir Sky-Claw. Si Sky-Claw ya estaba abierto y no responde, "
        "cerralo desde el Administrador de tareas."
    )
    logger.error(mensaje)
    _avisar(mensaje)
    raise SystemExit(1)


def _atiende_sky_claw(puerto: int) -> bool:
    """¿Quien ocupa ``puerto`` sirve el emblema de Sky-Claw? Se mira el contenido: muchos contestan 200 a todo."""
    conexion = http.client.HTTPConnection("127.0.0.1", puerto, timeout=_CONSULTA_SEGUNDOS)
    try:
        conexion.request("GET", _ICON_EMBLEMA_SRC)
        cabecera = conexion.getresponse().read(12)
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conexion.close()
    return cabecera[:4] == b"RIFF" and cabecera[8:] == b"WEBP"


def _avisar(mensaje: str) -> None:
    """Aviso del sistema para cuando todavía no hay página donde mostrarlo."""
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(None, mensaje, "Sky-Claw", 0x10)  # MB_ICONERROR
