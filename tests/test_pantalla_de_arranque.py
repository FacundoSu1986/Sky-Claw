"""Pantalla de arranque: qué ve el usuario mientras Sky-Claw abre y, si no pudo, por qué.

Lo que se protege:

* **La ventana nunca queda muda.** Si el arranque falla, dice la causa, qué hacer y dónde está el detalle. Antes quedaba
  para siempre en «Inicializando contexto…»: NiceGUI registra la excepción del arranque y sigue sirviendo la página.
* **La causa sale del TIPO del error.** El texto crudo de la excepción no llega a la pantalla.
* **Las instrucciones sirven tal cual**: la línea que se le pide al usuario es TOML válido con rutas de Windows.
* **Cerrar funciona sin runtime**: con el arranque caído es lo único que el usuario necesita. Si el agente dejó una
  corrida en curso no la corta, y dice por qué.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import errno
import json
import pathlib
import re
import socket
import sqlite3
import sys
import tomllib
from collections.abc import Awaitable, Callable, Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import nicegui
import psutil
import pytest
from aiohttp import web
from nicegui import Client, core, ui

from sky_claw.app.core.cutover_admission import CutoverNoAdmisibleError
from sky_claw.app.core.path_resolver import PathResolutionService, descubrir_metadata_instancia_mo2
from sky_claw.app.gui import _bootloader, sky_claw_gui
from sky_claw.app.gui.controllers import arranque_controller as arranque
from sky_claw.app.gui.controllers.arranque_controller import (
    ETAPAS,
    STORE_KEY_ARRANQUE,
    EstadoDeArranque,
    EtapaDeArranque,
    FallaDeArranque,
    PuertoNoDisponibleError,
    describir_falla,
    estado_del_arranque,
    publicar_etapa,
    publicar_falla,
)
from sky_claw.app.gui.controllers.ritual_runner import STORE_KEY_RITUAL_FEEDBACK
from sky_claw.app.gui.state.reactive_store import ReactiveStore, get_store, reset_store_for_tests
from sky_claw.app.gui.views.sections import arranque as vista
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.app_context import AppContext, start_full
from sky_claw.local.frozen_runtime.effective_runtime import mo2_instance
from sky_claw.local.frozen_runtime.effective_runtime.models import Mo2RegistryObservation, Mo2RegistryState
from sky_claw.local.mo2.vfs_broker import VfsBrokerError, VfsExecutionBroker
from sky_claw.logging_config import default_log_dir

_CONFIG = pathlib.PureWindowsPath(r"C:\Users\Dovahkiin\.sky_claw\config.toml")
_REGISTROS = pathlib.PureWindowsPath(r"C:\Users\Dovahkiin\.sky_claw\logs")


def _describir(exc: BaseException) -> FallaDeArranque:
    return describir_falla(exc, config=_CONFIG, registros=_REGISTROS)


@pytest.fixture(autouse=True)
def _store_limpio() -> Iterator[None]:
    reset_store_for_tests()
    yield
    reset_store_for_tests()


# ── Las causas que se explican, producidas por el código real ─────────────────


async def _mo2_no_encontrado(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> BaseException:
    for variable in ("MO2_PATH", "MO2_MODS_PATH", "LOCALAPPDATA"):
        monkeypatch.delenv(variable, raising=False)
    resolver = PathResolutionService(
        path_validator=PathValidator(roots=[tmp_path]), profile_name="Default", mo2_install_dir=tmp_path / "no_esta"
    )
    with pytest.raises(RuntimeError) as falla:
        resolver.resolve_modlist_path("Default")
    return falla.value


async def _varias_instancias_de_mo2(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> BaseException:
    for nombre in ("SkyrimSE", "Fallout4"):
        instancia = tmp_path / "ModOrganizer" / nombre
        instancia.mkdir(parents=True)
        (instancia / "ModOrganizer.ini").write_text("[General]\n", encoding="utf-8")
    monkeypatch.delenv("MO2_PATH", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(
        mo2_instance, "leer_instancia_seleccionada", lambda: Mo2RegistryObservation(state=Mo2RegistryState.ABSENT)
    )
    with pytest.raises(RuntimeError) as falla:
        descubrir_metadata_instancia_mo2(None)
    return falla.value


async def _mo2_en_uso(tmp_path: pathlib.Path, _monkeypatch: pytest.MonkeyPatch) -> BaseException:
    # En una subcarpeta: desde py3.12, en Windows, ``tmp_path`` nace con un permiso explícito (OWNER RIGHTS) que el broker rechaza.
    estado = tmp_path / "estado"
    primero, segundo = (VfsExecutionBroker(instance_id="la-misma", state_dir=estado) for _ in range(2))
    await primero.start()
    try:
        with pytest.raises(VfsBrokerError) as falla:
            await segundo.start()
    finally:
        await primero.close()
    return falla.value


async def _base_ocupada(tmp_path: pathlib.Path, _monkeypatch: pytest.MonkeyPatch) -> BaseException:
    otro_programa = sqlite3.connect(tmp_path / "base.db", isolation_level=None)
    propia = sqlite3.connect(tmp_path / "base.db", timeout=0)
    try:
        otro_programa.execute("BEGIN EXCLUSIVE")
        with pytest.raises(sqlite3.OperationalError) as falla:
            propia.execute("CREATE TABLE t (x)")
    finally:
        propia.close()
        otro_programa.close()
    return falla.value


async def _puerto_ocupado(_tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> BaseException:
    runner = web.AppRunner(web.Application())
    await runner.setup()
    try:
        with socket.socket() as ajeno:
            ajeno.bind(("127.0.0.1", 0))
            ajeno.listen()
            monkeypatch.setattr(_bootloader, "_PUERTO_API", ajeno.getsockname()[1])
            with pytest.raises(PuertoNoDisponibleError) as falla:
                await _bootloader._abrir_api(runner)
    finally:
        await runner.cleanup()
    return falla.value


async def _sin_espacio(tmp_path: pathlib.Path, _monkeypatch: pytest.MonkeyPatch) -> BaseException:
    base = sqlite3.connect(tmp_path / "llena.db")
    try:
        base.execute("PRAGMA max_page_count = 1")
        with pytest.raises(sqlite3.OperationalError) as falla:
            base.execute("CREATE TABLE t (x)")
    finally:
        base.close()
    return falla.value


async def _sin_permiso(_tmp_path: pathlib.Path, _monkeypatch: pytest.MonkeyPatch) -> BaseException:
    return PermissionError(errno.EACCES, "acceso denegado", r"C:\Users\Dovahkiin\.sky_claw\state\journal.db")


async def _datos_sin_cerrar(_tmp_path: pathlib.Path, _monkeypatch: pytest.MonkeyPatch) -> BaseException:
    return CutoverNoAdmisibleError("ESTADO_LEGADO_NO_ADMISIBLE", ("journal.db: ILEGIBLE",))


Productor = Callable[[pathlib.Path, pytest.MonkeyPatch], Awaitable[BaseException]]

#: Causa que explica el controller → quién la produce de verdad y qué lee el usuario.
_CAUSAS_ESPERADAS: dict[str, tuple[Productor, str]] = {
    "_mo2_no_encontrado": (_mo2_no_encontrado, "No encuentro Mod Organizer 2."),
    "_varias_instancias_de_mo2": (
        _varias_instancias_de_mo2,
        "Hay más de una instancia de Mod Organizer 2 y no sé cuál usar.",
    ),
    "_mo2_en_uso": (_mo2_en_uso, "Otro Sky-Claw ya está usando tu Mod Organizer 2."),
    "_base_ocupada": (_base_ocupada, "Otro programa está usando la base de datos de Sky-Claw."),
    "_puerto_ocupado": (_puerto_ocupado, "Otro programa está usando un puerto que Sky-Claw necesita."),
    "_sin_espacio": (_sin_espacio, "No queda espacio en el disco."),
    "_sin_permiso": (
        _sin_permiso,
        r"El sistema no dejó abrir este archivo: C:\Users\Dovahkiin\.sky_claw\state\journal.db",
    ),
    "_datos_sin_cerrar": (
        _datos_sin_cerrar,
        "Quedaron datos de una versión anterior sin cerrar, y Sky-Claw no abre para no dañarlos.",
    ),
}


def test_toda_causa_que_se_explica_tiene_su_caso_real() -> None:
    """Ancla enumerante: una causa nueva entra con el error real que la dispara, no con un texto supuesto."""
    assert {causa.__name__ for causa in arranque._CAUSAS} == set(_CAUSAS_ESPERADAS)


@pytest.mark.parametrize("nombre", sorted(_CAUSAS_ESPERADAS))
async def test_cada_causa_se_reconoce_y_dice_que_hacer(
    nombre: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    producir, causa = _CAUSAS_ESPERADAS[nombre]
    error = await producir(tmp_path, monkeypatch)

    falla = _describir(error)

    assert falla.causa == causa
    assert falla.que_hacer.strip()
    assert falla.registros == str(_REGISTROS)
    # También cuando el código la envuelve con ``raise … from``.
    envuelta = RuntimeError("otra capa")
    envuelta.__cause__ = error
    assert _describir(envuelta) == falla


@pytest.mark.parametrize("nombre", ["_mo2_en_uso", "_puerto_ocupado"])
async def test_a_quien_recien_cerro_se_le_pide_esperar(
    nombre: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Al cerrar, la ventana se va antes que el proceso, que tarda un poco más en soltar MO2 y el puerto."""
    producir, _causa = _CAUSAS_ESPERADAS[nombre]

    assert "esperá unos segundos" in _describir(await producir(tmp_path, monkeypatch)).que_hacer


async def test_una_version_anterior_que_sigue_abierta_se_explica_igual(tmp_path: pathlib.Path) -> None:
    """Una versión sin guardia solo deja el ``.lock`` con su dueño: si ese proceso vive, también es otro Sky-Claw."""
    dueno = psutil.Process()
    (tmp_path / ".la-misma.lock").write_text(
        json.dumps({"pid": dueno.pid, "create_time": dueno.create_time(), "session_id": "otra"}), encoding="utf-8"
    )

    with pytest.raises(VfsBrokerError) as falla:
        await VfsExecutionBroker(instance_id="la-misma", state_dir=tmp_path).start()

    assert _describir(falla.value).causa == _CAUSAS_ESPERADAS["_mo2_en_uso"][1]


@pytest.mark.parametrize("contenido", ["", '{"pid": 12', "[]", '{"session_id": "otra"}', '{"pid": 0}'])
async def test_un_lock_danado_no_se_explica_como_otro_sky_claw(tmp_path: pathlib.Path, contenido: str) -> None:
    """Un corte de luz puede dejarlo a medio escribir: no hay otro que cerrar, y reiniciar no lo arregla."""
    (tmp_path / ".la-misma.lock").write_text(contenido, encoding="utf-8")

    with pytest.raises(VfsBrokerError) as falla:
        await VfsExecutionBroker(instance_id="la-misma", state_dir=tmp_path).start()

    assert _describir(falla.value).causa == "Algo falló mientras se abría (VfsBrokerError)."
    assert (tmp_path / ".la-misma.lock").read_text(encoding="utf-8") == contenido, "sin saber de quién es, no se toca"


async def test_si_la_guardia_falla_por_otra_cosa_no_se_culpa_a_otro_sky_claw(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _sin_bloqueos(*_args: object) -> None:
        raise OSError(errno.ENOLCK, "el disco no admite bloqueos")

    monkeypatch.setattr("msvcrt.locking" if sys.platform == "win32" else "fcntl.flock", _sin_bloqueos)

    with pytest.raises(VfsBrokerError) as falla:
        await VfsExecutionBroker(instance_id="la-misma", state_dir=tmp_path).start()

    assert _describir(falla.value).causa == "Algo falló mientras se abría (VfsBrokerError)."


async def test_un_error_que_no_conozco_no_inventa_la_causa(tmp_path: pathlib.Path) -> None:
    """Sin causa conocida: se dice qué tipo de error fue, sin su texto (puede traer rutas o claves)."""
    base = sqlite3.connect(tmp_path / "sana.db")
    try:
        with pytest.raises(sqlite3.OperationalError) as sin_tabla:
            base.execute("SELECT * FROM no_existe")
    finally:
        base.close()

    falla = _describir(ValueError("clave sk-ant-secreta en C:/interno"))
    assert falla.causa == "Algo falló mientras se abría (ValueError)."
    assert "sk-ant" not in repr(falla) and "interno" not in repr(falla)
    # Una base sana con otro problema no es «otro programa está usando la base».
    assert _describir(sin_tabla.value).causa == "Algo falló mientras se abría (OperationalError)."


async def test_un_puerto_reservado_por_windows_no_se_confunde_con_un_archivo(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hyper-V y WSL reservan rangos: el ``bind`` da «permiso denegado» (13), igual que un archivo bloqueado."""

    async def _reservado(_self: web.TCPSite) -> None:
        raise OSError(errno.EACCES, "error while attempting to bind on address ('127.0.0.1', 8765)")

    monkeypatch.setattr(web.TCPSite, "start", _reservado)
    runner = web.AppRunner(web.Application())
    await runner.setup()
    try:
        with pytest.raises(PuertoNoDisponibleError) as falla:
            await _bootloader._abrir_api(runner)
    finally:
        await runner.cleanup()

    assert _describir(falla.value).causa == "Otro programa está usando un puerto que Sky-Claw necesita."


def test_un_error_ya_atendido_no_se_toma_por_la_causa() -> None:
    """``__context__`` es lo que se estaba atendiendo, no el motivo: solo cuenta ``raise … from``."""
    try:
        try:
            raise PermissionError(errno.EACCES, "esperado", "candado")
        except PermissionError:
            raise ValueError("lo que falló") from None
    except ValueError as exc:
        falla = _describir(exc)

    assert falla.causa == "Algo falló mientras se abría (ValueError)."


async def test_la_linea_de_mo2_es_toml_valido_con_rutas_de_windows(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r"""Pegar ``D:\Juegos\MO2`` entre comillas dobles rompe el TOML, y ``C:\Users\O'Brien`` entre simples también.

    Sky-Claw ignora un archivo roto sin decir nada, así que el usuario volvería a la misma pantalla.
    """
    sin_mo2 = _describir(await _mo2_no_encontrado(tmp_path, monkeypatch))
    varias = _describir(await _varias_instancias_de_mo2(tmp_path / "O'Brien", monkeypatch))

    assert tomllib.loads(sin_mo2.linea) == {"mo2_root": r"D:\Juegos\MO2"}
    assert tomllib.loads(varias.linea) == {"mo2_root": str(tmp_path / "O'Brien" / "ModOrganizer" / "NOMBRE")}
    # Lo que el usuario escribe encima también puede traer un apóstrofo.
    propia = sin_mo2.linea.replace(r"D:\Juegos\MO2", r"C:\Users\O'Brien\MO2")
    assert tomllib.loads(propia) == {"mo2_root": r"C:\Users\O'Brien\MO2"}
    assert "Fallout4" in varias.que_hacer and "SkyrimSE" in varias.que_hacer, "tiene que poder elegir la suya"
    assert "todavía no puede correr herramientas dentro de MO2" in varias.que_hacer, "así abre, pero no queda completo"
    for falla in (sin_mo2, varias):
        # ``notepad`` abre el archivo exista o no, y las comillas cubren un usuario con espacios.
        assert [texto for *_rotulos, texto in falla.para_copiar] == [f'notepad "{_CONFIG}"', falla.linea]
        assert "mo2_root" in falla.que_hacer, "una segunda línea mo2_root también rompe el archivo"


@pytest.mark.parametrize("carpeta", [r"D:\Juegos\MO2", r"C:\Users\O'Brien\MO2", r"C:\Users\O'''Brien\MO2"])
def test_la_linea_de_mo2_admite_apostrofos_en_la_carpeta(carpeta: str) -> None:
    """Tres seguidos cierran las comillas triples: es un nombre de carpeta raro, pero Windows lo permite."""
    assert tomllib.loads(arranque._linea_mo2_root(carpeta)) == {"mo2_root": carpeta}


def test_sin_arreglo_en_la_configuracion_se_copia_la_carpeta_del_registro() -> None:
    falla = _describir(OSError(errno.ENOSPC, "lleno"))

    assert falla.causa == "No queda espacio en el disco."
    assert falla.linea == ""
    assert falla.para_copiar == (("Copiar la ruta", "Ruta copiada", str(_REGISTROS)),)


# ── El estado que se publica ──────────────────────────────────────────────────


def test_las_etapas_son_las_del_arranque_real_y_en_orden() -> None:
    assert ETAPAS == {
        EtapaDeArranque.DATOS: "Configuración y datos",
        EtapaDeArranque.HERRAMIENTAS: "Buscando Skyrim, MO2 y tus herramientas",
        EtapaDeArranque.ASISTENTE: "Asistente",
    }
    assert list(ETAPAS) == sorted(ETAPAS)


def test_la_falla_conserva_la_etapa_en_la_que_ocurrio() -> None:
    store = ReactiveStore()
    assert estado_del_arranque(store) == EstadoDeArranque(EtapaDeArranque.DATOS, None)

    publicar_etapa(store, EtapaDeArranque.HERRAMIENTAS)
    publicar_falla(store, ValueError("x"), config=_CONFIG, registros=_REGISTROS)

    estado = estado_del_arranque(store)
    assert estado.etapa is EtapaDeArranque.HERRAMIENTAS
    assert estado.falla == _describir(ValueError("x"))


async def test_el_arranque_avisa_cuando_termina_la_base() -> None:
    pasos: list[str] = []

    async def _fase(nombre: str) -> None:
        pasos.append(nombre)

    ctx = AppContext(MagicMock())
    ctx.start_minimal = lambda: _fase("base")  # type: ignore[method-assign]
    ctx.start_full = lambda: _fase("completo")  # type: ignore[method-assign]

    await ctx.start(al_completar_base=lambda: pasos.append("aviso"))

    assert pasos == ["base", "aviso", "completo"]


async def test_start_full_pasa_el_aviso_al_contexto(monkeypatch: pytest.MonkeyPatch) -> None:
    recibido: list[Any] = []

    async def _start(_self: AppContext, *, al_completar_base: Any = None) -> None:
        recibido.append(al_completar_base)

    monkeypatch.setattr(AppContext, "start", _start)

    def _aviso() -> None: ...

    await start_full(MagicMock(), al_completar_base=_aviso)

    assert recibido == [_aviso]


# ── Cableado en run_nicegui ───────────────────────────────────────────────────


@pytest.fixture
def arrancar(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> Callable[[], Awaitable[None]]:
    """El handler de arranque real de ``run_nicegui``, sin servidor."""
    handlers: dict[str, Callable[[], Awaitable[None]]] = {}
    app = SimpleNamespace(on_startup=lambda h: handlers.__setitem__(h.__name__, h), on_shutdown=lambda _h: None)
    monkeypatch.setattr(nicegui, "app", app)
    monkeypatch.setattr(nicegui, "ui", SimpleNamespace(run=lambda **_k: None))
    monkeypatch.setattr(_bootloader, "setup_app", lambda: None)
    monkeypatch.setattr(_bootloader, "install_loop_exception_handler", lambda: None)
    monkeypatch.setattr(_bootloader, "_resolve_config_path_static", lambda _args: tmp_path / "config.toml")
    _bootloader.run_nicegui(SimpleNamespace(), port=8080, title="Sky-Claw", show=False)
    return handlers["_arrancar"]


async def test_si_el_arranque_falla_la_pantalla_lo_dice_y_el_error_sigue_su_curso(
    arrancar: Callable[[], Awaitable[None]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _falla(_args: Any, **_k: Any) -> None:
        raise OSError(errno.ENOSPC, "lleno")

    monkeypatch.setattr(_bootloader, "start_full", _falla)

    with pytest.raises(OSError, match="lleno"):  # NiceGUI lo registra con su traza completa
        await arrancar()

    falla = estado_del_arranque(get_store()).falla
    assert falla is not None
    assert falla.causa == "No queda espacio en el disco."
    assert falla.registros == str(default_log_dir())


async def test_cancelar_el_arranque_no_es_una_falla(
    arrancar: Callable[[], Awaitable[None]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cerrar la ventana durante la carga cancela el arranque: no hay nada que explicar."""

    async def _cancelada(_args: Any, **_k: Any) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(_bootloader, "start_full", _cancelada)

    with pytest.raises(asyncio.CancelledError):
        await arrancar()

    assert estado_del_arranque(get_store()).falla is None


async def test_las_etapas_avanzan_con_el_arranque_real(
    arrancar: Callable[[], Awaitable[None]], monkeypatch: pytest.MonkeyPatch
) -> None:
    vistas = [estado_del_arranque(get_store()).etapa]

    async def _start_full(_args: Any, *, al_completar_base: Callable[[], None]) -> SimpleNamespace:
        al_completar_base()
        vistas.append(estado_del_arranque(get_store()).etapa)
        return SimpleNamespace()

    def _admision() -> None:
        vistas.append(estado_del_arranque(get_store()).etapa)
        raise CutoverNoAdmisibleError("m", ())

    monkeypatch.setattr(_bootloader, "start_full", _start_full)
    monkeypatch.setattr(_bootloader, "evaluar_admision", _admision)

    with pytest.raises(CutoverNoAdmisibleError):
        await arrancar()

    assert vistas == [EtapaDeArranque.DATOS, EtapaDeArranque.HERRAMIENTAS, EtapaDeArranque.ASISTENTE]


# ── Lo que se dibuja ──────────────────────────────────────────────────────────


def _etapas_dibujadas(html: str) -> list[tuple[str, str]]:
    """``(texto, estado que oye un lector de pantalla)`` de cada etapa."""
    filas = re.findall(r"<li\b.*?</li>", html, flags=re.DOTALL)
    textos = [re.sub(r"<[^>]+>", "", fila).strip() for fila in filas]
    return [(texto.rpartition(": ")[0], texto.rpartition(": ")[2]) for texto in textos]


@pytest.mark.parametrize(
    ("etapa", "estados"),
    [
        (EtapaDeArranque.DATOS, ["en curso", "pendiente", "pendiente"]),
        (EtapaDeArranque.HERRAMIENTAS, ["listo", "en curso", "pendiente"]),
        (EtapaDeArranque.ASISTENTE, ["listo", "listo", "en curso"]),
    ],
)
def test_la_carga_muestra_donde_va(etapa: EtapaDeArranque, estados: list[str]) -> None:
    dibujadas = _etapas_dibujadas(vista.html_de_la_carga(etapa))

    assert dibujadas == list(zip(ETAPAS.values(), estados, strict=True))


def test_la_falla_escapa_lo_que_viene_de_nombres_de_carpetas() -> None:
    falla = FallaDeArranque(
        causa="<img src=x>", que_hacer="<b>uno</b>", linea="<i>linea</i>", config="<u>config", registros="<s>logs"
    )

    html = vista.html_de_la_falla(falla)

    for crudo in ("<img src=x>", "<b>", "<i>", "<u>", "<s>"):
        assert crudo not in html
    for escapado in ("&lt;img", "&lt;b&gt;", "&lt;i&gt;", "&lt;u&gt;", "&lt;s&gt;"):
        assert escapado in html


@contextlib.contextmanager
def _pagina(monkeypatch: pytest.MonkeyPatch) -> Iterator[Client]:
    """``main_page`` dibujada en un cliente de NiceGUI de verdad, sin servidor ni navegador."""
    monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
    with Client(ui.page("/arranque"), request=None) as cliente:
        sky_claw_gui.main_page()
        yield cliente
    cliente.delete()


async def _hasta(condicion: Callable[[], bool]) -> None:
    """Un ``refresh`` de NiceGUI corre en una tarea aparte: cederle el loop hasta que se vea."""
    for _ in range(100):
        if condicion():
            return
        await asyncio.sleep(0)


def _contenido(cliente: Client) -> str:
    return "\n".join(str(getattr(elemento, "content", "")) for elemento in cliente.elements.values())


def _boton(cliente: Client, texto: str) -> ui.element:
    botones = [
        elemento
        for elemento in cliente.elements.values()
        if elemento.tag == "button"
        and any(getattr(hijo, "content", "") == texto for hijo in elemento.default_slot.children)
    ]
    assert len(botones) == 1, f"«{texto}» aparece {len(botones)} veces"
    return botones[0]


async def _clic(boton: ui.element) -> None:
    for escucha in list(boton._event_listeners.values()):
        if escucha.type == "click":
            resultado = escucha.handler(None)
            if asyncio.iscoroutine(resultado):
                await resultado


async def test_sin_runtime_la_pagina_muestra_la_carga(monkeypatch: pytest.MonkeyPatch) -> None:
    with _pagina(monkeypatch) as cliente:
        contenido = _contenido(cliente)

    assert "Buscando Skyrim, MO2 y tus herramientas" in contenido
    assert "Inicializando contexto" not in contenido
    assert "no pudo abrirse" not in contenido


async def test_cuando_falla_la_pagina_abierta_pasa_a_la_explicacion(monkeypatch: pytest.MonkeyPatch) -> None:
    """La ventana ya está abierta cuando ocurre: tiene que repintarse sola."""
    apagados: list[None] = []
    monkeypatch.setattr(sky_claw_gui.app, "shutdown", lambda: apagados.append(None))
    get_store().subscribe(STORE_KEY_ARRANQUE, vista.contenido_del_arranque.refresh)

    with _pagina(monkeypatch) as cliente:
        publicar_falla(get_store(), ValueError("x"), config=_CONFIG, registros=_REGISTROS)
        await _hasta(lambda: "no pudo abrirse" in _contenido(cliente))

        contenido = _contenido(cliente)
        assert "Sky-Claw no pudo abrirse" in contenido
        assert "Algo falló mientras se abría (ValueError)." in contenido
        assert str(_REGISTROS) in contenido
        assert "Buscando Skyrim" not in contenido
        # Sin runtime y sin tocar nada más: el botón apaga la app.
        await _clic(_boton(cliente, "Cerrar Sky-Claw"))

    assert apagados == [None]


async def test_cerrar_tras_la_falla_espera_a_la_corrida_del_agente(
    arrancar: Callable[[], Awaitable[None]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Telegram atiende desde antes de que haya menú: si después el arranque falla, su corrida sigue viva."""
    apagados: list[None] = []
    en_curso: list[str | None] = ["una corrida de BodySlide del agente"]

    async def _start_full(_args: Any, **_k: Any) -> SimpleNamespace:
        return SimpleNamespace(operacion_externa_en_curso=lambda: en_curso[0])

    def _admision() -> None:
        raise CutoverNoAdmisibleError("m", ())

    monkeypatch.setattr(sky_claw_gui.app, "shutdown", lambda: apagados.append(None))
    monkeypatch.setattr(_bootloader, "start_full", _start_full)
    monkeypatch.setattr(_bootloader, "evaluar_admision", _admision)
    get_store().subscribe(STORE_KEY_RITUAL_FEEDBACK, vista.aviso_del_cierre.refresh)
    with pytest.raises(CutoverNoAdmisibleError):
        await arrancar()

    with _pagina(monkeypatch) as cliente:
        await _clic(_boton(cliente, "Cerrar Sky-Claw"))
        assert apagados == [], "cortó la corrida del agente"
        await _hasta(lambda: "No se cerró Sky-Claw" in _contenido(cliente))
        assert "una corrida de BodySlide del agente en curso" in _contenido(cliente), "el motivo tiene que verse"

        en_curso[0] = None
        await _clic(_boton(cliente, "Cerrar Sky-Claw"))

    assert apagados == [None]


def test_la_pantalla_se_repinta_sola_con_cada_cambio_del_arranque() -> None:
    """Las suscripciones reales de ``setup_app``: sin ellas la ventana se queda en la primera etapa y «Cerrar» calla."""
    arbol = ast.parse(pathlib.Path(sky_claw_gui.__file__).read_text(encoding="utf-8"))
    suscripciones = {
        (ast.unparse(nodo.args[0]), ast.unparse(nodo.args[1]))
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call) and ast.unparse(nodo.func) == "store.subscribe" and len(nodo.args) == 2
    }
    assert {
        ("STORE_KEY_ARRANQUE", "contenido_del_arranque.refresh"),
        ("STORE_KEY_RITUAL_FEEDBACK", "aviso_del_cierre.refresh"),
    } <= suscripciones


@pytest.mark.parametrize(
    ("respuesta", "rotulo"),
    [(True, "Ruta copiada"), (False, "No se pudo copiar"), (TimeoutError(), "No se pudo copiar")],
)
async def test_copiar_la_ruta_dice_si_pudo(monkeypatch: pytest.MonkeyPatch, respuesta: Any, rotulo: str) -> None:
    pedidos: list[str] = []

    async def _javascript(codigo: str, **_k: Any) -> bool:
        pedidos.append(codigo)
        if isinstance(respuesta, Exception):
            raise respuesta
        return respuesta

    monkeypatch.setattr(vista.ui, "run_javascript", _javascript)
    publicar_falla(get_store(), ValueError("x"), config=_CONFIG, registros=_REGISTROS)

    with _pagina(monkeypatch) as cliente:
        await _clic(_boton(cliente, "Copiar la ruta"))
        _boton(cliente, rotulo)

    assert len(pedidos) == 1
    assert r"C:\\Users\\Dovahkiin\\.sky_claw\\logs" in pedidos[0], "la ruta va como literal de JavaScript"
