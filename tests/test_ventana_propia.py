"""Sky-Claw abre su propia ventana: Edge o Chrome en modo aplicación, con respaldo en el navegador.

Lo que se protege, en orden de importancia para quien usa el ``.exe``:

* **Siempre se ve algo.** Sin Edge ni Chrome, si el lanzamiento falla o si la ventana no llega a
  conectarse, se abre el navegador por defecto. Un doble clic nunca termina en nada.
* **El Panel de una copia tampoco queda tapado.** Su sesión redirige las carpetas del usuario, así que el
  navegador que las hereda arranca vacío y muestra su bienvenida. Lo abre el Explorador, que no las hereda.
* **Un segundo doble clic no levanta otra sesión.** Si el puerto ya lo atiende Sky-Claw, se abre una
  ventana sobre esa sesión; si es de otro programa, se avisa y se sale.
* **El modo web y ``SKY_CLAW_GUI_NO_BROWSER=1`` no abren nada**, como antes.
* **Las extensiones del usuario no llegan a la pantalla de las claves**: perfil aparte.
* **La ventana se va con Sky-Claw.** Si se apagó en orden se cierra sola; si se cayó, queda con el aviso.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import http.server
import itertools
import pathlib
import runpy
import socket
import sys
import threading
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import aiohttp
import nicegui
import pytest
import uvicorn

from sky_claw import config
from sky_claw.aislamiento import ENV_PERFIL_AISLADO
from sky_claw.app.gui import _bootloader, gui_helpers, sky_claw_gui, ventana
from sky_claw.app.gui.icons import _ICON_EMBLEMA_SRC
from sky_claw.local import auto_detect

RAIZ = pathlib.Path(__file__).resolve().parent.parent
PUERTO = 8080
_NUMERICA = f"http://127.0.0.1:{PUERTO}/"
_HKLM, _HKCU = 1, 2


# ── Dónde están Edge y Chrome ─────────────────────────────────────────────────


@pytest.fixture
def registro(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[int, str], str]:
    """Registro de Windows simulado: ``(rama, ejecutable)`` → valor por defecto de su «App Paths»."""
    valores: dict[tuple[int, str], str] = {}

    def _leer(hive: int, subkey: str, value_name: str) -> str | None:
        assert value_name == "", "«App Paths» guarda la ruta en el valor por defecto de la clave"
        carpeta, _, ejecutable = subkey.rpartition("\\")
        assert carpeta == r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
        return valores.get((hive, ejecutable))

    monkeypatch.delenv(ENV_PERFIL_AISLADO, raising=False)
    monkeypatch.setattr(auto_detect, "_HAS_WINREG", True)
    monkeypatch.setattr(
        auto_detect, "winreg", SimpleNamespace(HKEY_LOCAL_MACHINE=_HKLM, HKEY_CURRENT_USER=_HKCU), raising=False
    )
    monkeypatch.setattr(auto_detect, "_read_registry_value", _leer)
    return valores


def _instalar(carpeta: pathlib.Path, ejecutable: str) -> pathlib.Path:
    carpeta.mkdir(parents=True, exist_ok=True)
    programa = carpeta / ejecutable
    programa.touch()
    return programa


def test_programa_registrado_prefiere_la_instalacion_para_todos_los_usuarios(
    registro: dict[tuple[int, str], str], tmp_path: pathlib.Path
) -> None:
    de_todos = _instalar(tmp_path / "todos", "chrome.exe")
    del_usuario = _instalar(tmp_path / "usuario", "chrome.exe")
    registro[_HKCU, "chrome.exe"] = str(del_usuario)
    assert auto_detect.programa_registrado("chrome.exe") == del_usuario

    registro[_HKLM, "chrome.exe"] = f'"{de_todos}"'  # el valor puede venir entre comillas
    assert auto_detect.programa_registrado("chrome.exe") == de_todos


def test_programa_registrado_expande_las_variables(
    registro: dict[tuple[int, str], str], tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    programa = _instalar(tmp_path / "Edge", "msedge.exe")
    monkeypatch.setenv("CARPETA_DE_PRUEBA", str(programa.parent))
    variable = "%CARPETA_DE_PRUEBA%" if sys.platform == "win32" else "${CARPETA_DE_PRUEBA}"
    registro[_HKLM, "msedge.exe"] = f"{variable}/msedge.exe"

    assert auto_detect.programa_registrado("msedge.exe") == programa


def test_programa_registrado_descarta_lo_que_no_es_ese_programa(
    registro: dict[tuple[int, str], str], tmp_path: pathlib.Path
) -> None:
    """Una clave que apunta a otro ejecutable o a un archivo que ya no está no se lanza."""
    registro[_HKLM, "msedge.exe"] = str(_instalar(tmp_path / "otro", "cualquiera.exe"))
    registro[_HKCU, "msedge.exe"] = str(tmp_path / "desinstalado" / "msedge.exe")

    assert auto_detect.programa_registrado("msedge.exe") is None


def test_con_el_perfil_aislado_no_se_busca_ningun_programa(
    registro: dict[tuple[int, str], str], tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registro[_HKLM, "msedge.exe"] = str(_instalar(tmp_path / "Edge", "msedge.exe"))
    monkeypatch.setenv(ENV_PERFIL_AISLADO, "1")

    assert auto_detect.programa_registrado("msedge.exe") is None


def test_fuera_de_windows_no_se_busca_ningun_programa(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_PERFIL_AISLADO, raising=False)
    monkeypatch.setattr(auto_detect, "_HAS_WINREG", False)

    assert auto_detect.programa_registrado("msedge.exe") is None


# ── Cómo se abre la ventana ───────────────────────────────────────────────────


@pytest.fixture
def lanzados(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> list[tuple[list[str], dict[str, Any]]]:
    """Reemplaza ``Popen`` por un anotador, manda el perfil a ``tmp_path`` y deja ``::1`` sin nadie."""
    llamadas: list[tuple[list[str], dict[str, Any]]] = []

    def _popen(argv: list[str], **kwargs: Any) -> object:
        llamadas.append((argv, kwargs))
        return object()

    def _nadie(_destino: tuple[str, int], *, timeout: float) -> None:
        raise ConnectionRefusedError

    monkeypatch.setattr(ventana.subprocess, "Popen", _popen)
    monkeypatch.setattr(ventana.socket, "create_connection", _nadie)
    monkeypatch.setattr(ventana, "_CARPETA_DE_PERFILES", tmp_path / "perfiles")
    monkeypatch.setattr(ventana, "_VENTANAS", [])
    return llamadas


def _hay(monkeypatch: pytest.MonkeyPatch, *ejecutables: str) -> None:
    """Simula qué navegadores están instalados."""
    monkeypatch.setattr(
        ventana,
        "programa_registrado",
        lambda nombre: pathlib.Path("C:/Programas") / nombre if nombre in ejecutables else None,
    )


@pytest.mark.parametrize(
    ("instalados", "elegido"),
    [
        (("msedge.exe", "chrome.exe"), "msedge.exe"),
        (("msedge.exe",), "msedge.exe"),
        (("chrome.exe",), "chrome.exe"),
    ],
)
def test_edge_va_antes_que_chrome(
    instalados: tuple[str, ...], elegido: str, lanzados: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _hay(monkeypatch, *instalados)

    assert ventana.abrir_ventana(PUERTO) is True

    assert [pathlib.PurePath(argv[0]).name for argv, _ in lanzados] == [elegido]


#: Lo que recibe cada navegador además de los argumentos comunes.
PROPIOS = {"msedge.exe": "--disable-features=msForceBrowserSignIn", "chrome.exe": "--no-default-browser-check"}


@pytest.mark.parametrize(("ejecutable", "propio"), PROPIOS.items())
def test_la_ventana_va_sin_pestanas_y_con_perfil_aparte(
    ejecutable: str, propio: str, lanzados: list[Any], monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    """Igualdad literal: Chromium ignora en silencio lo que no conoce, así que un argumento inventado no se nota.

    De dónde sale cada uno está en ``PROCEDENCIA_DE_FLAGS`` (``test_contrato_argumentos_cli.py``).
    """
    assert ventana.NAVEGADORES.keys() == PROPIOS.keys(), "a un navegador nuevo hay que revisarle los argumentos"
    _hay(monkeypatch, ejecutable)
    monkeypatch.setattr(ventana, "_area_de_trabajo", lambda: None)

    ventana.abrir_ventana(PUERTO)

    ((argv, kwargs),) = lanzados
    perfil = tmp_path / "perfiles" / pathlib.PurePath(ejecutable).stem
    assert argv[1:] == [
        # Con «127.0.0.1» Chromium guarda tamaño y posición, pero no los vuelve a encontrar.
        f"--app=http://localhost:{PUERTO}/",
        f"--user-data-dir={perfil}",
        "--no-first-run",
        # Las extensiones ven la pantalla donde se cargan las claves.
        "--disable-extensions",
        "--disable-sync",
        "--disable-background-networking",
        "--disable-component-update",
        propio,
    ]
    assert kwargs["cwd"] == perfil
    assert perfil.is_dir()


def test_si_otro_programa_atiende_localhost_se_usa_la_direccion_numerica(
    lanzados: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """El navegador prueba ``::1`` antes que ``127.0.0.1``: la ventana mostraría la página de ese otro programa."""
    consultados: list[tuple[str, int]] = []

    def _alguien(destino: tuple[str, int], *, timeout: float) -> contextlib.AbstractContextManager[None]:
        consultados.append(destino)
        return contextlib.nullcontext()

    monkeypatch.setattr(ventana.socket, "create_connection", _alguien)
    _hay(monkeypatch, "msedge.exe")

    ventana.abrir_ventana(PUERTO)

    assert f"--app={_NUMERICA}" in lanzados[0][0]
    assert consultados == [("::1", PUERTO)]


def test_cada_navegador_tiene_su_perfil(
    lanzados: list[Any], monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    """Un perfil escrito por Edge no se le da a Chrome: son versiones distintas del mismo formato."""
    for ejecutable in ventana.NAVEGADORES:
        _hay(monkeypatch, ejecutable)
        ventana.abrir_ventana(PUERTO)

    perfiles = [arg for argv, _ in lanzados for arg in argv if arg.startswith("--user-data-dir=")]
    assert len(perfiles) == len(set(perfiles)) == len(ventana.NAVEGADORES)


def test_el_tamano_se_fija_solo_la_primera_vez(lanzados: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """``--window-size`` pisa el tamaño que Chromium recuerda: pasarlo siempre deshace lo que eligió el usuario."""
    _hay(monkeypatch, "msedge.exe")
    monkeypatch.setattr(ventana, "_area_de_trabajo", lambda: (0, 0, 2560, 1400))

    ventana.abrir_ventana(PUERTO)
    ventana.abrir_ventana(PUERTO)

    con_tamano = [any(arg.startswith("--window-") for arg in argv) for argv, _ in lanzados]
    assert con_tamano == [True, False]


@pytest.mark.parametrize(
    ("area", "esperado"),
    [
        # Pantalla grande: 1440×960 centrada.
        ((0, 0, 2560, 1400), ["--window-size=1440,960", "--window-position=560,220"]),
        # 1080p al 125 %: el alto útil no llega a 960 y la ventana no puede quedar tapada por la barra.
        ((0, 0, 1536, 824), ["--window-size=1440,824", "--window-position=48,0"]),
        # Barra de tareas a la izquierda.
        ((60, 0, 1366, 768), ["--window-size=1306,768", "--window-position=60,0"]),
        # Sin dato: decide el navegador.
        (None, []),
    ],
)
def test_la_ventana_entra_en_la_pantalla(
    area: tuple[int, int, int, int] | None, esperado: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ventana, "_area_de_trabajo", lambda: area)

    assert ventana._geometria_inicial() == esperado


def test_si_edge_no_arranca_se_prueba_con_chrome(lanzados: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    _hay(monkeypatch, "msedge.exe", "chrome.exe")
    anotar = ventana.subprocess.Popen

    def _edge_bloqueado(argv: list[str], **kwargs: Any) -> object:
        if "msedge" in argv[0]:
            raise PermissionError(5, "Acceso denegado")
        return anotar(argv, **kwargs)

    monkeypatch.setattr(ventana.subprocess, "Popen", _edge_bloqueado)

    assert ventana.abrir_ventana(PUERTO) is True
    assert "chrome" in lanzados[0][0][0]


def test_sin_poder_abrir_la_ventana_se_abre_el_navegador(lanzados: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    abiertas: list[str] = []
    monkeypatch.setattr(ventana.webbrowser, "open", abiertas.append)
    monkeypatch.delenv(ENV_PERFIL_AISLADO, raising=False)

    _hay(monkeypatch)
    assert ventana.abrir(PUERTO) is False
    assert (lanzados, abiertas) == ([], [_NUMERICA])

    _hay(monkeypatch, "msedge.exe")
    assert ventana.abrir(PUERTO) is True
    assert (len(lanzados), abiertas) == (1, [_NUMERICA])


# ── La sesión aislada de una copia ────────────────────────────────────────────


@pytest.fixture
def abiertas(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Lo que abrió directamente esta sesión, con las carpetas que tiene."""
    direcciones: list[str] = []
    monkeypatch.setattr(ventana.webbrowser, "open", direcciones.append)
    return direcciones


def _sesion(monkeypatch: pytest.MonkeyPatch, *, aislada: bool, sistema: str) -> None:
    monkeypatch.setenv(ENV_PERFIL_AISLADO, "1" if aislada else "0")
    monkeypatch.setattr(sys, "platform", sistema)
    monkeypatch.setenv("SYSTEMROOT", "C:/Windows")


def test_la_sesion_aislada_usa_el_navegador_de_siempre(
    lanzados: list[Any], abiertas: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Medido en Windows el 2026-12-30: heredando sus carpetas, Chrome ni pide la página hasta contestar su bienvenida."""
    _sesion(monkeypatch, aislada=True, sistema="win32")

    assert ventana.abrir(PUERTO) is True, "Falta comprobar que llegue, como con la ventana propia"

    ((argv, _opciones),) = lanzados
    assert [pathlib.PurePath(argv[0]).as_posix(), *argv[1:]] == ["C:/Windows/explorer.exe", _NUMERICA]
    assert abiertas == []


@pytest.mark.parametrize(("aislada", "sistema"), [(False, "win32"), (True, "linux"), (False, "linux")])
def test_el_explorador_solo_interviene_en_una_sesion_aislada_de_windows(
    aislada: bool, sistema: str, lanzados: list[Any], abiertas: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _hay(monkeypatch)
    _sesion(monkeypatch, aislada=aislada, sistema=sistema)

    assert ventana.abrir(PUERTO) is False
    assert (lanzados, abiertas) == ([], [_NUMERICA])


@pytest.mark.parametrize("falta", ["explorador", "carpeta de Windows"])
def test_si_el_explorador_no_arranca_se_abre_el_navegador(
    falta: str, lanzados: list[Any], abiertas: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _sesion(monkeypatch, aislada=True, sistema="win32")
    if falta == "explorador":
        monkeypatch.setattr(ventana.subprocess, "Popen", _no_arranca)
    else:
        monkeypatch.delenv("SYSTEMROOT")

    assert ventana.abrir(PUERTO) is False
    assert (lanzados, abiertas) == ([], [_NUMERICA])


def _no_arranca(*_args: Any, **_kwargs: Any) -> None:
    raise PermissionError(5, "Acceso denegado")


def test_el_navegador_no_ofrece_traducir_la_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """Traducida, la página deja de actualizarse: quedaría «Ejecutando» un ritual que ya terminó.

    ``--disable-features=Translate`` no alcanza: Chromium 159 muestra igual el cartel (probado 2026-12-22).
    """
    cabecera: list[str] = []
    ui_falsa = SimpleNamespace(
        add_head_html=cabecera.append,
        add_body_html=lambda _html: None,
        add_css=lambda _css: None,
        colors=lambda **_colores: None,
    )
    monkeypatch.setattr(gui_helpers, "ui", ui_falsa)

    gui_helpers._load_css()

    assert '<meta name="google" content="notranslate">' in "".join(cabecera)


# ── El .exe no le presta su carpeta temporal al navegador ─────────────────────


@pytest.mark.parametrize("abrir", ["abrir_ventana", "abrir_desde_el_explorador", "abrir_navegador"])
def test_el_exe_restablece_la_ruta_de_dll_mientras_lanza(
    abrir: str, lanzados: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """PyInstaller fija ``_MEI…`` como ruta de DLL y los hijos la heredan: un navegador abierto la dejaría en uso.

    Los tres lanzamientos participan: la ventana propia, el Explorador y el navegador de respaldo.
    """
    pasos: list[object] = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "_MEIPASS", "C:/Temp/_MEI1", raising=False)
    monkeypatch.setattr(
        ventana.ctypes,
        "windll",
        SimpleNamespace(kernel32=SimpleNamespace(SetDllDirectoryW=pasos.append)),
        raising=False,
    )
    monkeypatch.setattr(ventana, "_area_de_trabajo", lambda: None)
    monkeypatch.setattr(ventana.subprocess, "Popen", lambda *_a, **_k: pasos.append("lanzamiento"))
    monkeypatch.setattr(ventana.webbrowser, "open", lambda _url: pasos.append("lanzamiento"))
    _hay(monkeypatch, "msedge.exe")
    monkeypatch.setenv(ENV_PERFIL_AISLADO, "1")
    monkeypatch.setenv("SYSTEMROOT", "C:/Windows")

    getattr(ventana, abrir)(PUERTO)

    assert pasos == [None, "lanzamiento", "C:/Temp/_MEI1"]


def test_la_ruta_de_dll_vuelve_aunque_el_lanzamiento_falle(monkeypatch: pytest.MonkeyPatch) -> None:
    pasos: list[object] = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "_MEIPASS", "C:/Temp/_MEI1", raising=False)
    monkeypatch.setattr(
        ventana.ctypes,
        "windll",
        SimpleNamespace(kernel32=SimpleNamespace(SetDllDirectoryW=pasos.append)),
        raising=False,
    )

    with pytest.raises(OSError, match="no arranca"), ventana._sin_dlls_del_exe():
        raise OSError("no arranca")

    assert pasos == [None, "C:/Temp/_MEI1"]


# ── Cuándo se abre: con el servidor arriba y con respaldo si nadie llega ──────


@pytest.fixture
def aperturas(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Anota qué se abrió: ``ventana`` o ``navegador``."""
    hechas: list[str] = []

    def _abrir(_puerto: int) -> bool:
        hechas.append("ventana")
        return True

    monkeypatch.setattr(ventana, "abrir", _abrir)
    monkeypatch.setattr(ventana, "abrir_navegador", lambda _puerto: hechas.append("navegador"))
    monkeypatch.setattr(ventana, "_PASO_SEGUNDOS", 0.001)
    return hechas


async def test_la_ventana_espera_a_que_el_servidor_atienda(aperturas: list[str]) -> None:
    """Abrirla antes mostraría «no se puede acceder a este sitio»."""
    vueltas = itertools.count()

    def _listo() -> bool:
        assert aperturas == []
        return next(vueltas) >= 3

    await ventana.abrir_al_arrancar(PUERTO, servidor_listo=_listo, alguien_llego=lambda: True, espera=1.0)

    assert aperturas == ["ventana"]


async def test_si_la_ventana_no_llega_se_abre_el_navegador(aperturas: list[str]) -> None:
    await ventana.abrir_al_arrancar(PUERTO, servidor_listo=lambda: True, alguien_llego=lambda: False, espera=0.01)

    assert aperturas == ["ventana", "navegador"]


async def test_la_espera_cuenta_vueltas_y_no_reloj(aperturas: list[str]) -> None:
    """El arranque puede bloquear el loop varios segundos: ese tiempo no es demora de la ventana.

    Con reloj de pared, un bloqueo más largo que la espera abriría el navegador aunque la ventana ya
    estuviera pidiendo la página.
    """
    vueltas = itertools.count()

    await ventana.abrir_al_arrancar(
        PUERTO, servidor_listo=lambda: True, alguien_llego=lambda: next(vueltas) >= 9, espera=0.01
    )

    assert aperturas == ["ventana"]


async def test_si_ya_se_uso_el_navegador_no_se_abre_dos_veces(monkeypatch: pytest.MonkeyPatch) -> None:
    abiertas: list[int] = []
    monkeypatch.setattr(ventana, "abrir", lambda _puerto: False)
    monkeypatch.setattr(ventana, "abrir_navegador", abiertas.append)

    await ventana.abrir_al_arrancar(PUERTO, servidor_listo=lambda: True, alguien_llego=lambda: False, espera=0.001)

    assert abiertas == []


# ── El puerto ya está ocupado: segundo doble clic u otro programa ─────────────


class _Servidor(http.server.BaseHTTPRequestHandler):
    respuestas: dict[str, bytes] = {}

    def do_GET(self) -> None:
        cuerpo = self.respuestas.get(self.path, b"<!doctype html><title>Otro programa</title>")
        self.send_response(200)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def log_message(self, *_args: object) -> None:
        """Sin ruido en la salida de los tests."""


@pytest.fixture
def servidor(monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    """Servidor HTTP local que contesta 200 a cualquier ruta, como hacen muchos programas."""
    monkeypatch.setattr(_Servidor, "respuestas", {})
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Servidor) as servidor_http:
        hilo = threading.Thread(target=servidor_http.serve_forever, kwargs={"poll_interval": 0.01})
        hilo.start()
        try:
            yield servidor_http.server_port
        finally:
            servidor_http.shutdown()
            hilo.join()


def test_el_puerto_en_uso_no_esta_libre(servidor: int) -> None:
    assert ventana.puerto_libre(servidor) is False


def test_un_puerto_sin_nadie_esta_libre() -> None:
    with socket.socket() as sonda:
        sonda.bind(("127.0.0.1", 0))
        puerto = sonda.getsockname()[1]

    assert ventana.puerto_libre(puerto) is True


def test_segundo_doble_clic_abre_la_sesion_que_ya_esta(servidor: int, monkeypatch: pytest.MonkeyPatch) -> None:
    emblema = pathlib.Path(ventana.__file__).parent / _ICON_EMBLEMA_SRC.lstrip("/")
    _Servidor.respuestas[_ICON_EMBLEMA_SRC] = emblema.read_bytes()
    abiertas: list[int] = []
    monkeypatch.setattr(ventana, "abrir", abiertas.append)

    ventana.atender_puerto_ocupado(servidor)

    assert abiertas == [servidor]


def test_otro_programa_en_el_puerto_se_avisa_y_no_se_abre(servidor: int, monkeypatch: pytest.MonkeyPatch) -> None:
    avisos: list[str] = []
    monkeypatch.setattr(ventana, "_avisar", avisos.append)
    monkeypatch.setattr(ventana, "abrir", lambda _puerto: pytest.fail("abrió la página de otro programa"))

    with pytest.raises(SystemExit) as salida:
        ventana.atender_puerto_ocupado(servidor)

    assert salida.value.code == 1
    assert len(avisos) == 1
    assert str(servidor) in avisos[0]


def test_un_programa_que_no_contesta_no_cuelga_el_arranque(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ventana, "_CONSULTA_SEGUNDOS", 0.05)
    with socket.socket() as mudo:
        mudo.bind(("127.0.0.1", 0))
        mudo.listen()

        assert ventana._atiende_sky_claw(mudo.getsockname()[1]) is False


# ── Cableado en run_nicegui ───────────────────────────────────────────────────


@pytest.fixture
def nicegui_falso(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> SimpleNamespace:
    """NiceGUI sin servidor: anota los handlers registrados y con qué se llamó ``ui.run``."""
    anotado = SimpleNamespace(arranque={}, al_conectar=[], run=None, preparada=False)
    app = SimpleNamespace(
        on_startup=lambda handler: anotado.arranque.__setitem__(handler.__name__, handler),
        on_shutdown=lambda _handler: None,
        on_connect=anotado.al_conectar.append,
        on_disconnect=lambda _handler: None,
        shutdown=lambda: None,
    )

    def _run(**kwargs: Any) -> None:
        anotado.run = kwargs

    monkeypatch.setattr(nicegui, "app", app)
    monkeypatch.setattr(nicegui, "ui", SimpleNamespace(run=_run))
    monkeypatch.setattr(_bootloader, "setup_app", lambda: setattr(anotado, "preparada", True))
    anotado.perfil = tmp_path / "config.toml"
    monkeypatch.setattr(_bootloader, "_resolve_config_path_static", lambda _args: anotado.perfil)
    monkeypatch.setattr(_bootloader, "get_store", _bootloader.ReactiveStore)
    monkeypatch.setattr(ventana, "puerto_libre", lambda _puerto: True)
    return anotado


def _arrancar(**opciones: Any) -> None:
    _bootloader.run_nicegui(SimpleNamespace(), port=PUERTO, title="Sky-Claw", **opciones)


@pytest.mark.parametrize("mostrar", [True, False])
@pytest.mark.parametrize("idioma", ["es", "en-US"])
def test_idioma_al_arrancar_nicegui(nicegui_falso: SimpleNamespace, mostrar: bool, idioma: str) -> None:
    if idioma == "en-US":
        nicegui_falso.perfil.write_text('idioma_gui = "en"', encoding="utf-8")
    _arrancar(show=mostrar)
    assert nicegui_falso.run["language"] == idioma


async def test_la_gui_abre_su_ventana_y_nicegui_no_abre_otra(
    nicegui_falso: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    pedidos: list[tuple[int, float]] = []

    async def _abrir(puerto: int, *, servidor_listo: Any, alguien_llego: Any, espera: float) -> None:
        pedidos.append((puerto, espera))

    monkeypatch.setattr(ventana, "abrir_al_arrancar", _abrir)

    _arrancar(show=True)

    assert nicegui_falso.run["show"] is False
    assert nicegui_falso.run["favicon"] == sky_claw_gui.RUTA_ICONO  # título de la ventana y barra de tareas
    await nicegui_falso.arranque["_abrir_ventana"]()
    assert pedidos == [(PUERTO, _bootloader._VENTANA_CONEXION_SECONDS)]


def test_sin_show_no_se_abre_nada_ni_se_mira_el_puerto(
    nicegui_falso: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Modo web y ``SKY_CLAW_GUI_NO_BROWSER=1`` llegan acá con ``show=False``: el proceso es de quien lo lanzó."""
    monkeypatch.setattr(ventana, "puerto_libre", lambda _puerto: pytest.fail("miró el puerto sin tener que abrir nada"))

    _arrancar(show=False)

    assert nicegui_falso.run["show"] is False
    assert "_abrir_ventana" not in nicegui_falso.arranque


def test_con_el_puerto_ocupado_no_se_arma_otra_sesion(
    nicegui_falso: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un segundo backend competiría por la base y por ``ws_auth_token`` antes de morir por el puerto."""
    atendidos: list[int] = []
    monkeypatch.setattr(ventana, "puerto_libre", lambda _puerto: False)
    monkeypatch.setattr(ventana, "atender_puerto_ocupado", atendidos.append)

    _arrancar(show=True)

    assert atendidos == [PUERTO]
    assert (nicegui_falso.preparada, nicegui_falso.arranque, nicegui_falso.run) == (False, {}, None)


def test_la_espera_de_la_ventana_sale_de_config() -> None:
    assert config.GUI_WINDOW_CONNECT_SECONDS > 0
    assert _bootloader._VENTANA_CONEXION_SECONDS == config.GUI_WINDOW_CONNECT_SECONDS
    assert config.GUI_WINDOW_CONNECT_SECONDS < config.GUI_EXIT_WATCHDOG_FIRST_CONNECT_SECONDS


@pytest.mark.parametrize(
    ("variable", "valor"),
    [("SKY_CLAW_GUI_EXIT_FIRST_CONNECT_SECONDS", "20"), ("SKY_CLAW_GUI_WINDOW_CONNECT_SECONDS", "300")],
)
def test_el_navegador_de_respaldo_llega_antes_que_el_cierre(
    monkeypatch: pytest.MonkeyPatch, variable: str, valor: str
) -> None:
    """Con los plazos cruzados por entorno, el watchdog cerraría la app sin que el usuario viera nada."""
    monkeypatch.setenv(variable, valor)

    plazos = runpy.run_path(str(config.__file__))

    assert plazos["GUI_WINDOW_CONNECT_SECONDS"] <= plazos["GUI_EXIT_WATCHDOG_FIRST_CONNECT_SECONDS"] / 2


# ── Sky-Claw se apaga y su ventana se va con él ───────────────────────────────


async def test_un_apagado_en_orden_llega_con_el_codigo_que_cierra_la_ventana() -> None:
    """Contra un uvicorn de verdad: si cambiara el código, la ventana quedaría abierta sin nadie del otro lado."""

    async def _aplicacion(_scope: Any, receive: Any, send: Any) -> None:
        await receive()
        await send({"type": "websocket.accept"})
        await receive()

    servidor = uvicorn.Server(uvicorn.Config(_aplicacion, port=0, ws="wsproto", lifespan="off", log_config=None))
    corrida = asyncio.create_task(servidor.serve())
    while not servidor.started:
        await asyncio.sleep(0.01)
    puerto = servidor.servers[0].sockets[0].getsockname()[1]
    async with aiohttp.ClientSession() as sesion, sesion.ws_connect(f"http://127.0.0.1:{puerto}/") as conexion:
        servidor.should_exit = True
        mensaje = await conexion.receive(timeout=5)
    await corrida

    assert (mensaje.type, mensaje.data) == (aiohttp.WSMsgType.CLOSE, ventana.CODIGO_DE_APAGADO)


def test_solo_se_cierra_sola_la_ventana_que_abrio_sky_claw(nicegui_falso: SimpleNamespace) -> None:
    """En modo web la página está en el navegador de quien lanzó el servidor: reiniciarlo no se la cierra."""
    enviado: list[str] = []

    _arrancar(show=False)
    assert nicegui_falso.al_conectar == []

    _arrancar(show=True)
    for handler in nicegui_falso.al_conectar:
        handler(SimpleNamespace(run_javascript=enviado.append))
    assert enviado == [ventana.JS_CERRARSE_CON_SKY_CLAW]


def _textos(ruta: pathlib.Path) -> Iterator[str]:
    """Literales de un módulo, sin docstrings."""
    arbol = ast.parse(ruta.read_text(encoding="utf-8"))
    docstrings = {id(nodo.value) for nodo in ast.walk(arbol) if isinstance(nodo, ast.Expr)}
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Constant) and isinstance(nodo.value, str) and id(nodo) not in docstrings:
            yield nodo.value


def test_ningun_mensaje_dice_que_sky_claw_es_una_pestana() -> None:
    """Recorre todo el paquete: la única pestaña que se le nombra al usuario es la de Wrye Bash."""
    con_pestana = {
        ruta.relative_to(RAIZ).as_posix()
        for ruta in (RAIZ / "sky_claw").rglob("*.py")
        if any("pestaña" in texto.lower() for texto in _textos(ruta))
    }

    assert con_pestana == {"sky_claw/local/tools/wrye_bash_asistida.py"}
    assert "pestana" not in (RAIZ / "SkyClawApp.bat").read_text(encoding="utf-8")
    assert "pestaña" not in (RAIZ / "docs" / "user" / "gui.md").read_text(encoding="utf-8")
