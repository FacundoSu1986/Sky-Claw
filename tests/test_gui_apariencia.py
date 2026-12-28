"""La apariencia del panel es una preferencia visual, independiente de las credenciales."""

from __future__ import annotations

import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from sky_claw.app.gui import gui_helpers
from sky_claw.app.gui import sky_claw_gui as gui
from sky_claw.app.gui.controllers import apariencia
from sky_claw.app.gui.state import ReactiveStore
from sky_claw.app.gui.views.forge_dashboard import PREFERENCIAS_DE_APROBACION
from sky_claw.config import Config


@pytest.fixture
def perfil(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SKYCLAW_ISOLATED", "1")
    monkeypatch.setattr(
        gui, "get_app_state_instance", lambda: SimpleNamespace(user_display_name="Ana", user_role="Rol")
    )
    return tmp_path / "config.toml"


def _arranque(ruta: Path, monkeypatch: pytest.MonkeyPatch) -> ReactiveStore:
    store = ReactiveStore()
    monkeypatch.setattr(gui, "get_store", lambda: store)
    gui._ensure_identity_loaded(ruta)
    return store


@pytest.mark.parametrize("valor", [None, "desconocido", False, 1, ["hielo_fuego"], {"color": "azul"}])
def test_perfil_anterior_o_tema_invalido_conserva_forja(perfil, monkeypatch, valor):
    if valor is not None:
        cfg = Config(perfil)
        cfg._data["tema_gui"] = valor
        cfg.save()
    assert _arranque(perfil, monkeypatch).get("tema_gui") == "forja"


async def test_eleccion_persiste_en_ambos_sentidos_sin_clave_ni_cambio_de_aprobaciones(perfil, monkeypatch):
    perfil.write_text('llm_provider = "deepseek"\nuser_role = "Arquera"\nfirst_run = false\n', encoding="utf-8")
    assert apariencia.TEMAS == {"forja": "Forja", "hielo_fuego": "Hielo y fuego"}
    store = _arranque(perfil, monkeypatch)
    for tema in ("hielo_fuego", "forja"):
        assert await apariencia.guardar_tema(perfil, tema, store) is None
        assert store.get("tema_gui") == tema
        datos = tomllib.loads(perfil.read_text(encoding="utf-8"))
        assert datos["tema_gui"] == tema
        assert datos["user_role"] == "Arquera"
        assert datos["llm_provider"] == ("deepseek" if tema == "hielo_fuego" else "ollama")
        assert datos["first_run"] is False
        for clave in PREFERENCIAS_DE_APROBACION:
            assert datos.get(clave, False) is False
        # Un guardado posterior desde el formulario general tampoco pisa el tema.
        assert gui.save_settings(perfil, {"llm_provider": "ollama"}) is None
        store = _arranque(perfil, monkeypatch)
        assert store.get("tema_gui") == tema
        assert Config(perfil)._data["tema_gui"] == tema


@pytest.mark.parametrize("tema", ["", None, "hielo_fuego otro", ["forja"], True, 1])
async def test_rechaza_tema_invalido_antes_de_escribir(perfil, tema):
    store = ReactiveStore({"tema_gui": "hielo_fuego"})
    assert await apariencia.guardar_tema(perfil, tema, store)
    assert store.get("tema_gui") == "hielo_fuego"
    assert not perfil.exists()


async def test_fallo_de_escritura_no_anuncia_ni_aplica_el_tema(perfil):
    perfil.write_text("valor = [", encoding="utf-8")
    store = ReactiveStore({"tema_gui": "forja"})
    cambios = []
    store.subscribe("tema_gui", lambda: cambios.append(store.get("tema_gui")))
    assert await apariencia.guardar_tema(perfil, "hielo_fuego", store)
    assert not cambios
    assert store.get("tema_gui") == "forja"
    assert perfil.read_text(encoding="utf-8") == "valor = ["


def test_el_tema_se_propaga_a_las_ventanas_abiertas_y_se_desvincula_al_cerrar():
    store = ReactiveStore()
    clientes = [set(), set()]
    cierres = []
    for clases in clientes:

        def aplicar(*, add=None, remove=None, destino=clases):
            destino.discard(remove)
            if add:
                destino.add(add)

        cliente = SimpleNamespace(content=SimpleNamespace(classes=aplicar), on_delete=cierres.append)
        gui_helpers.vincular_tema(cliente, store)
    assert clientes == [set(), set()]
    store.set("tema_gui", "hielo_fuego")
    assert clientes == [{"sc-hielo"}, {"sc-hielo"}]
    cierres[0]()
    store.set("tema_gui", "forja")
    assert clientes == [{"sc-hielo"}, set()]


def test_medallas_cubren_todas_las_tarjetas_sin_repetir_motivos():
    """Cada dibujo ocupa una celda propia de la lámina, incluso si crece el catálogo."""
    import re
    from xml.etree import ElementTree

    from sky_claw.app.gui import ornaments

    carpeta = Path(ornaments.__file__).parent
    css = (carpeta / "styles.css").read_text(encoding="utf-8")
    lamina = ElementTree.parse(carpeta / "assets" / "medallas.svg").getroot()
    dibujos = {n.attrib["id"]: n for n in lamina if "id" in n.attrib}
    assert len(dibujos) == sum("id" in n.attrib for n in lamina)
    assert set(dibujos) == set(ornaments.EMBLEMAS)
    assert lamina.attrib["viewBox"] == "0 0 320 192"
    celdas = set()
    for clave, dibujo in dibujos.items():
        assert f'data-motivo="{clave}"' in ornaments.emblema_html(clave, 47)
        x, y = map(int, re.findall(r"\d+", dibujo.attrib["transform"]))
        assert (x, y) not in celdas
        celdas.add((x, y))
        assert x in range(0, 320, 64) and y in range(0, 192, 64)
        patron = rf'\[data-motivo="{clave}"\]\s*\{{\s*background-position:\s*{x // 64 * 25}% {y // 64 * 50}%;'
        assert re.search(patron, css), clave


def test_los_recursos_del_tema_son_locales_y_autocontenidos():
    import re
    from xml.etree import ElementTree

    carpeta = Path(gui_helpers.ASSETS_PATH)
    estilos = gui_helpers.CSS_PATH.read_text(encoding="utf-8")
    recursos = set(re.findall(r'url\("/assets/([^"]+\.svg)"\)', estilos))
    assert {"medallas.svg", "dragon_hielo.svg", "esquina.svg"} <= recursos
    for ruta in recursos:
        raiz = ElementTree.parse(carpeta / ruta).getroot()
        for elem in raiz.iter():
            assert elem.tag.rsplit("}", 1)[-1] not in {"script", "foreignObject", "image", "animate"}
            for atributo, valor in elem.attrib.items():
                if atributo.endswith("href"):
                    assert valor.startswith("#")


async def test_selector_aplica_solo_el_tema_y_revierte_si_no_se_puede_guardar(perfil, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from nicegui import Client, core, ui

    from sky_claw.app.gui.views import forge_dashboard as vista

    store = _arranque(perfil, monkeypatch)
    monkeypatch.setattr(vista, "get_store", lambda: store)
    monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
    mensajes = []
    monkeypatch.setattr(ui, "notify", lambda texto, **kw: mensajes.append((texto, kw)))
    guardar = AsyncMock(return_value="Escritura fallida")
    general = AsyncMock()
    with Client(ui.page("/apariencia"), request=None) as cliente:
        try:
            vista._settings_screen({}, {"on_tema": guardar, "on_settings_save": general})
            (selector,) = [
                e for e in cliente.elements.values() if isinstance(e, ui.toggle) and e.options == apariencia.TEMAS
            ]
            assert selector.value == "forja"
            selector.set_value("hielo_fuego")
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert selector.value == "forja"
            assert selector.enabled
            assert mensajes == [("Escritura fallida", {"type": "negative"})]
            guardar.assert_awaited_once_with("hielo_fuego")
            general.assert_not_called()
        finally:
            cliente.delete()


@pytest.mark.parametrize("tema", list(apariencia.TEMAS))
async def test_la_pagina_real_aplica_el_tema_y_deja_elegir_el_otro(tmp_path, monkeypatch, tema):
    """Dos ventanas con la página de producción, sin dobles: cortar una conexión del tema tiene que romper acá."""
    import asyncio

    from nicegui import Client, core, ui

    from sky_claw.app.gui.state import reactive_store
    from sky_claw.app.gui.views import forge_dashboard as vista

    ruta = tmp_path / "config.toml"
    ruta.write_text(f'first_run = false\ntema_gui = "{tema}"\n', encoding="utf-8")
    monkeypatch.setattr(reactive_store, "_store", None)
    monkeypatch.setattr(gui, "_state", None)
    monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
    gui.set_runtime_context(SimpleNamespace(mo2_profile="Default"), ruta)
    es_hielo = tema == apariencia.HIELO
    (otro,) = set(apariencia.TEMAS) - {tema}

    def tiene_hielo(elemento):
        return "sc-hielo" in elemento.classes

    ventanas = []
    try:
        for seccion in ("Dashboard", "Settings"):
            gui.get_store().set("active_section", seccion)
            with Client(ui.page("/apariencia"), request=None) as cliente:
                ventanas.append(cliente)
                gui.main_page()
                modal = vista._dialogo_fuera_de_paneles("Aviso")
            assert tiene_hielo(cliente.content) is es_hielo
            assert tiene_hielo(modal) is es_hielo, "Quasar lleva el modal a <body>: necesita la clase propia"
            assert sum(e.props.get("aria-current") == "page" for e in cliente.elements.values()) == 1
        panel, ajustes = ventanas
        clases = [clase for e in panel.elements.values() for clase in e.classes]
        assert (clases.index("sc-rituales") < clases.index("sc-cofre")) is es_hielo

        (selector,) = [
            e for e in ajustes.elements.values() if isinstance(e, ui.toggle) and e.options == apariencia.TEMAS
        ]
        assert selector.value == tema
        selector.set_value(otro)
        async with asyncio.timeout(10):
            while tiene_hielo(panel.content) is es_hielo or not selector.enabled:
                await asyncio.sleep(0.01)
        assert tiene_hielo(ajustes.content) is not es_hielo
        assert tomllib.loads(ruta.read_text(encoding="utf-8"))["tema_gui"] == otro
    finally:
        for cliente in ventanas:
            cliente.delete()


def test_el_selector_se_repinta_en_las_otras_ventanas():
    """La suscripción vive en ``setup_app``, que un test no levanta: se ancla en el código."""
    import ast

    arbol = ast.parse(Path(gui.__file__).read_text(encoding="utf-8"))
    llamadas = {ast.unparse(n) for n in ast.walk(arbol) if isinstance(n, ast.Call)}
    assert "store.subscribe(CLAVE_TEMA, _selector_de_tema.refresh)" in llamadas


async def test_no_publica_un_exito_en_un_archivo_legacy(tmp_path):
    ruta = tmp_path / "perfil.json"
    ruta.write_text("{}", encoding="utf-8")
    store = ReactiveStore({"tema_gui": "forja"})
    assert await apariencia.guardar_tema(ruta, "hielo_fuego", store)
    assert ruta.read_text(encoding="utf-8") == "{}"
    assert store.get("tema_gui") == "forja"
