"""«Abrir MO2 de esta copia» en el Panel privado de WB315. El organizador real sólo se acredita en Windows."""

from __future__ import annotations

import ast
import asyncio
import threading
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui import ui

from sky_claw.app.gui import sky_claw_gui
from sky_claw.app.gui.controllers import apariencia
from sky_claw.app.gui.controllers import mo2_wb315 as ctl
from sky_claw.app.gui.controllers.ritual_runner import (
    STORE_KEY_RITUAL_FEEDBACK,
    ritual_en_curso,
    tomar_single_flight_de_rituales,
)
from sky_claw.app.gui.models.app_state import AppState
from sky_claw.app.gui.state import ReactiveStore
from sky_claw.app.gui.state.reactive_store import get_store
from sky_claw.app.gui.views import forge_dashboard as fd
from sky_claw.local.mo2.vfs_broker import VfsBrokerError
from tests.test_gui_panel_de_la_forja import _dibujar
from tests.test_gui_panel_de_la_forja import _store_limpio as _store_limpio


class _Broker:
    conectado = False

    async def wait_until_ready(self, *, timeout):
        assert timeout < 1, "No puede dejar esperando a quien toca el botón"
        if not self.conectado:
            raise VfsBrokerError("MO2 cerrado")


@pytest.fixture
def panel(tmp_path, monkeypatch):
    copia = tmp_path / "Copia"
    (copia / "MO2").mkdir(parents=True)
    (copia / "WB315").mkdir()
    (copia / "WB315/sesion.json").write_text("{}")
    contexto = SimpleNamespace(
        mo2_install_dir=copia / "MO2",
        mo2_profile="Mi perfil",
        auxiliar_lectura_wb315=tmp_path / "auxiliar",
        vfs_broker=_Broker(),
    )
    pedidos = []
    monkeypatch.setattr(ctl.apertura, "abrir_mo2", lambda *a: pedidos.append(a))
    store = ReactiveStore()
    return SimpleNamespace(
        copia=copia,
        contexto=contexto,
        pedidos=pedidos,
        store=store,
        aviso=lambda: store.get(STORE_KEY_RITUAL_FEEDBACK),
        abrir=lambda: ctl.abrir_mo2(contexto, store),
    )


async def test_abre_el_de_la_copia_y_dice_que_esperar(panel):
    await panel.abrir()
    assert panel.pedidos == [(panel.copia, "Mi perfil", panel.contexto.auxiliar_lectura_wb315)]
    assert panel.aviso()["type"] == "positive" and "LOOT" in panel.aviso()["text"]
    assert "barra de tareas" in panel.aviso()["text"], "Windows lo abre detrás de la ventana donde está el Panel"
    assert ritual_en_curso(panel.store) is None


async def test_si_ya_esta_abierto_no_lo_abre_de_nuevo(panel):
    panel.contexto.vfs_broker.conectado = True
    await panel.abrir()
    assert not panel.pedidos and "ya está abierto" in panel.aviso()["text"]
    assert "barra de tareas" in panel.aviso()["text"]
    assert ritual_en_curso(panel.store) is None


@pytest.mark.parametrize(
    ("falla", "texto"),
    [(ValueError("La copia cambió."), "La copia cambió."), (RuntimeError("interno"), "Falló un paso")],
)
async def test_una_falla_se_explica_y_devuelve_los_rituales(panel, monkeypatch, falla, texto):
    def romper(*_a):
        raise falla

    monkeypatch.setattr(ctl.apertura, "abrir_mo2", romper)
    await panel.abrir()
    assert panel.aviso()["type"] == "negative" and texto in panel.aviso()["text"]
    assert "interno" not in panel.aviso()["text"] and ritual_en_curso(panel.store) is None


async def test_mientras_comprueba_no_arranca_otra_operacion_ni_un_segundo_pedido(panel, monkeypatch):
    seguir, empezo = threading.Event(), threading.Event()

    def lento(*a):
        panel.pedidos.append(a)
        empezo.set()
        assert seguir.wait(10)

    monkeypatch.setattr(ctl.apertura, "abrir_mo2", lento)
    primero = asyncio.create_task(panel.abrir())
    await asyncio.to_thread(empezo.wait, 10)
    assert "Comprobando" in panel.aviso()["text"]
    assert not tomar_single_flight_de_rituales(panel.store, "loot")
    await panel.abrir()
    assert "en curso" in panel.aviso()["text"]
    seguir.set()
    await primero
    assert len(panel.pedidos) == 1 and ritual_en_curso(panel.store) is None


@pytest.mark.parametrize("falta", ["comprobante", "auxiliar", "organizador", "carpeta"])
def test_solo_lo_ofrece_el_panel_de_una_copia_preparada(panel, falta):
    assert ctl.copia_de_este_panel(panel.contexto) == panel.copia
    if falta == "comprobante":
        (panel.copia / "WB315/sesion.json").unlink()
    elif falta == "auxiliar":
        panel.contexto.auxiliar_lectura_wb315 = None
    elif falta == "organizador":
        panel.contexto.mo2_install_dir = None
    else:
        panel.contexto.mo2_install_dir = Path(panel.copia / "otro")
    assert ctl.copia_de_este_panel(panel.contexto) is None


# ── En el Panel ───────────────────────────────────────────────────────────────

_TEXTOS = ["Abrir MO2 de esta copia", "Comprobar parche y entrada a Synthesis"]


def _botones(cliente):
    """Los de la copia, en el orden en que se leen. ``None`` si no responde al clic."""
    encontrados = {}
    for boton in cliente.elements.values():
        textos = [getattr(hijo, "text", None) for hijo in boton.default_slot.children] if boton.tag == "button" else []
        if len(textos) == 1 and textos[0] in _TEXTOS:
            oyentes = list(boton._event_listeners.values())
            encontrados[textos[0]] = oyentes[0].handler if oyentes and "disabled" not in boton.props else None
    return encontrados


async def test_la_copia_ofrece_primero_abrir_su_mo2(monkeypatch):
    tocados = []
    acciones = {clave: lambda c=clave: tocados.append(c) for clave, _ in fd._ACCIONES_DE_LA_COPIA_WB315}
    get_store().set(fd.STORE_KEY_LECTOR_WB315, True)
    with _dibujar(monkeypatch, lambda: fd._rituales(acciones)) as cliente:
        botones = _botones(cliente)
        assert list(botones) == _TEXTOS
        for tocar in botones.values():
            tocar()
    assert tocados == ["on_abrir_mo2_wb315", "on_comprobar_wb315"]
    tomar_single_flight_de_rituales(get_store(), "loot")
    with _dibujar(monkeypatch, lambda: fd._rituales(acciones)) as cliente:
        assert _botones(cliente) == dict.fromkeys(_TEXTOS)


@pytest.mark.parametrize(("lector", "claves"), [(None, 2), (False, 2), (True, 0), (True, 1)])
async def test_el_panel_habitual_no_muestra_acciones_de_la_copia(monkeypatch, lector, claves):
    acciones = {clave: lambda: None for clave, _ in fd._ACCIONES_DE_LA_COPIA_WB315[:claves]}
    get_store().set(fd.STORE_KEY_LECTOR_WB315, lector)
    with _dibujar(monkeypatch, lambda: fd._rituales(acciones)) as cliente:
        assert list(_botones(cliente)) == (_TEXTOS[:claves] if lector else [])


@pytest.mark.parametrize("de_una_copia", [True, False])
async def test_ajustes_dice_cuanto_duran_los_cambios_en_el_panel_de_una_copia(monkeypatch, de_una_copia):
    acciones = {"on_abrir_mo2_wb315": lambda: None} if de_una_copia else {}
    with _dibujar(monkeypatch, lambda: fd._settings_screen({}, acciones)) as cliente:
        textos = [str(getattr(e, "text", "")) for e in cliente.elements.values()]
    assert any("hasta que cierres" in t and "claves" in t for t in textos) is de_una_copia


@pytest.mark.parametrize("de_una_copia", [True, False])
async def test_los_ajustes_de_una_copia_no_tocan_lo_que_acredita_su_comprobante(panel, monkeypatch, de_una_copia):
    """Activar exige ``config.toml`` byte a byte. Recorre la página y los dos guardados de producción."""
    config = panel.copia / "WB315/control/home/.sky_claw/config.toml"
    config.parent.mkdir(parents=True)
    config.write_bytes(b'first_run = false\nllm_provider = "ollama"\ntema_gui = "forja"\n')
    original = config.read_bytes()
    monkeypatch.setenv("SKYCLAW_ISOLATED", "1")
    estado = AppState(config, user_display_name="Ana")
    monkeypatch.setattr(sky_claw_gui, "get_app_state_instance", lambda: estado)
    monkeypatch.setattr(sky_claw_gui, "_state", None)
    if not de_una_copia:
        panel.contexto.auxiliar_lectura_wb315 = None

    def guardados():
        return tomllib.loads(sky_claw_gui.get_runtime_context().config_path.read_text(encoding="utf8"))

    sky_claw_gui.set_runtime_context(panel.contexto, config)
    get_store().set("active_section", "Settings")
    with _dibujar(monkeypatch, sky_claw_gui.main_page) as cliente:
        piezas = list(cliente.elements.values())
        [tema] = [e for e in piezas if isinstance(e, ui.toggle) and e.options == apariencia.TEMAS]
        tema.set_value("hielo_fuego")
        async with asyncio.timeout(10):
            while get_store().get("tema_gui") != "hielo_fuego":
                await asyncio.sleep(0.01)
        [nombre] = [e for e in piezas if isinstance(e, ui.input) and e.value == "Ana"]
        nombre.set_value("Lydia")
        [guardar] = [
            e for e in piezas if [getattr(h, "content", "") for h in e.default_slot.children] == ["Guardar Ajustes"]
        ]
        for oyente in guardar._event_listeners.values():
            oyente.handler(None)
    assert estado.user_display_name == "Lydia"
    assert (guardados()["tema_gui"], guardados()["user_display_name"]) == ("hielo_fuego", "Lydia")
    assert (config.read_bytes() == original) is de_una_copia
    # La próxima vez que se abre, la copia empieza como la acredita el comprobante.
    sky_claw_gui.set_runtime_context(panel.contexto, config)
    assert (guardados() == tomllib.loads(original.decode())) is de_una_copia


def test_todos_los_ajustes_usan_la_ruta_que_publica_el_contexto():
    """Uno que escriba en otra ruta volvería a cambiar lo que acredita el comprobante de una copia."""
    rutas, publican = set(), set()
    for archivo in Path(sky_claw_gui.__file__).parent.rglob("*.py"):
        arbol = ast.parse(archivo.read_text(encoding="utf8"))
        if archivo.name == Path(sky_claw_gui.__file__).name:
            rutas = {
                ast.unparse(n) for n in ast.walk(arbol) if isinstance(n, ast.Attribute) and n.attr == "config_path"
            }
        for funcion in (n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)):
            if any(isinstance(n, ast.Call) and ast.unparse(n.func) == "RuntimeContext" for n in ast.walk(funcion)):
                publican.add(funcion.name)
    assert rutas == {"runtime.config_path"} and publican == {"set_runtime_context"}


def test_cada_accion_de_la_copia_esta_cableada():
    arbol = ast.parse(Path(sky_claw_gui.__file__).read_text(encoding="utf8"))
    cableadas = {
        n.slice.value
        for n in ast.walk(arbol)
        if isinstance(n, ast.Subscript)
        and isinstance(n.ctx, ast.Store)
        and isinstance(n.slice, ast.Constant)
        and ast.unparse(n.value) == "callbacks"
    }
    assert {clave for clave, _ in fd._ACCIONES_DE_LA_COPIA_WB315} <= cableadas
