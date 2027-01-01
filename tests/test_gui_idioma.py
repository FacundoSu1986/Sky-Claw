"""Idioma de presentación y reapertura de Sky-Claw."""

import asyncio
import tomllib
from string import Formatter

import pytest

from sky_claw.app.gui import idioma
from sky_claw.app.gui.controllers import apariencia
from sky_claw.app.gui.state import ReactiveStore


def test_catalogos_completos_y_parametros_equivalentes():
    def campos(texto):
        return sorted(nombre for _, nombre, _, _ in Formatter().parse(texto) if nombre is not None)

    assert idioma.ES.keys() == idioma.EN.keys()
    for clave, original in idioma.ES.items():
        assert original.strip() and idioma.EN[clave].strip()
        assert campos(original) == campos(idioma.EN[clave]), clave


def test_fallback_espanol_y_nombre_literal(monkeypatch):
    store = ReactiveStore({"idioma_activo": "en"})
    monkeypatch.setattr(idioma, "get_store", lambda: store)
    assert idioma.texto("nav.Settings") == "Settings"
    assert "{Ana}" in idioma.texto("bajada.Dashboard", nombre="{Ana}")
    monkeypatch.delitem(idioma.EN, "nav.Settings")
    assert idioma.texto("nav.Settings") == "Ajustes"


@pytest.mark.parametrize("valor", [None, False, [], "EN", "en-US", ""])
async def test_invalido_no_escribe_y_arranca_en_espanol(tmp_path, valor):
    ruta = tmp_path / "config.toml"
    store = ReactiveStore()
    assert idioma.iniciar(ruta, store) == "es"
    assert await apariencia.guardar_idioma(ruta, valor, store)
    assert not ruta.exists()
    ruta.write_text('idioma_gui = ["en"]')
    assert idioma.iniciar(ruta, store) == "es"


async def test_guardar_y_reabrir_sin_pisar_preferencias(tmp_path, monkeypatch):
    monkeypatch.setenv("SKYCLAW_ISOLATED", "1")
    ruta = tmp_path / "config.toml"
    ruta.write_text('user_role = "Arquera"\n')
    store = ReactiveStore()
    assert idioma.iniciar(ruta, store) == "es"
    assert (
        await asyncio.gather(
            apariencia.guardar_idioma(ruta, "en", store),
            apariencia.guardar_tema(ruta, "enterprise", store),
            apariencia.guardar_modo_enterprise(ruta, "claro", store),
        )
        == [None] * 3
    )
    assert store.get("idioma_activo") == "es" and store.get("idioma_gui") == "en"
    assert tomllib.loads(ruta.read_text()) == dict(
        user_role="Arquera", tema_gui="enterprise", modo_enterprise="claro", idioma_gui="en"
    )
    nuevo = ReactiveStore()
    assert idioma.iniciar(ruta, nuevo) == "en-US"
    assert nuevo.get("idioma_activo") == "en"
    ruta.write_text("valor = [")
    assert await apariencia.guardar_idioma(ruta, "es", nuevo)
    assert nuevo.get("idioma_gui") == "en"
    assert idioma.iniciar(ruta, ReactiveStore()) == "es"


@pytest.mark.parametrize("tema", list(apariencia.TEMAS))
@pytest.mark.parametrize(
    ("codigo", "titulo", "guardar"), [("es", "Ajustes", "Guardar Ajustes"), ("en", "Settings", "Save settings")]
)
@pytest.mark.parametrize("copia_wb315", [False, True])
async def test_ajustes_de_la_pagina_sin_perder_borrador(
    tmp_path, monkeypatch, tema, codigo, titulo, guardar, copia_wb315
):
    from types import SimpleNamespace

    from nicegui import Client, core, ui

    from sky_claw.app.gui import sky_claw_gui as gui
    from sky_claw.app.gui.state import reactive_store
    from sky_claw.app.gui.views import forge_dashboard as vista

    ruta = tmp_path / "config.toml"
    ruta.write_text(f'first_run = false\ntema_gui = "{tema}"\nidioma_gui = "{codigo}"\n')
    monkeypatch.setenv("SKYCLAW_ISOLATED", "1")
    monkeypatch.setattr(reactive_store, "_store", None)
    monkeypatch.setattr(gui, "_state", None)
    monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
    contexto = SimpleNamespace(mo2_profile="Default")
    original = ruta.read_bytes()
    if copia_wb315:
        (tmp_path / "WB315").mkdir()
        (tmp_path / "WB315/sesion.json").write_text("{}")
        contexto.mo2_install_dir = tmp_path / "MO2"
        contexto.auxiliar_lectura_wb315 = object()
    gui.set_runtime_context(contexto, ruta)
    store = gui.get_store()
    idioma.iniciar(ruta, store)
    store.set("active_section", "Settings")
    with Client(ui.page("/idioma"), request=None) as cliente:
        try:
            gui.main_page()
            elementos = list(cliente.elements.values())
            html = "".join(str(getattr(e, "content", "")) for e in elementos)
            assert f"<h1>{titulo}</h1>" in html and guardar in html
            (engranaje,) = [e for e in elementos if "sc-ajustes" in e.classes]
            assert engranaje.props["title"] == engranaje.props["aria-label"] == titulo
            salir = "Cerrar Sky-Claw" if codigo == "es" else "Close Sky-Claw"
            assert salir in html and any(e.props.get("aria-label") == salir for e in elementos)
            legales = (
                ("Licencia GPL versión 3", "Componentes de terceros")
                if codigo == "es"
                else ("GPL version 3", "Third-party components")
            )
            assert set(legales) <= {e.text for e in elementos if isinstance(e, ui.button)}
            for item in vista._NAV:
                for prefijo in ("nav.", "titulo.", "bajada."):
                    assert prefijo + item["key"] in idioma.ES
                assert idioma.texto("nav." + item["key"]) in html
            controles = [e for e in elementos if isinstance(e, ui.toggle)]
            assert any(set(e.options) == set(apariencia.TEMAS) for e in controles)
            assert any(set(e.options) == set(apariencia.MODOS_ENTERPRISE) for e in controles)
            idiomas = [e for e in controles if e.options == idioma.IDIOMAS]
            if copia_wb315:
                assert not idiomas
                assert idioma.texto("idioma.aviso") not in html
                assert store.get("idioma_activo") == codigo
                assert ruta.read_bytes() == original
                return
            assert "reabrir" in html and "reopen" in html
            (selector,) = idiomas
            campo = next(e for e in elementos if isinstance(e, ui.input) and "sc-campo" in e.classes)
            campo.set_value("Borrador")
            otro = "en" if codigo == "es" else "es"
            selector.set_value(otro)
            async with asyncio.timeout(3):
                while store.get("idioma_gui") != otro:
                    await asyncio.sleep(0.01)
            assert store.get("idioma_activo") == codigo
            assert not campo.is_deleted and campo.value == "Borrador"
            assert "Borrador" not in ruta.read_text()
            reabierto = ReactiveStore()
            idioma.iniciar(ruta, reabierto)
            assert reabierto.get("idioma_activo") == otro
        finally:
            cliente.delete()


def test_claves_estaticas_y_familias_de_controles():
    import ast
    from pathlib import Path

    from sky_claw.app.gui.views import forge_dashboard as vista
    from sky_claw.avisos_legales import DOCUMENTOS_VISIBLES

    for ruta in Path(idioma.__file__).parent.rglob("*.py"):
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if (
                isinstance(nodo, ast.Call)
                and isinstance(nodo.func, ast.Name)
                and nodo.func.id in {"texto", "traducir"}
                and nodo.args
                and isinstance(nodo.args[0], ast.Constant)
            ):
                assert nodo.args[0].value in idioma.ES, ruta
    for prefijo, grupo in (
        ("tema.", apariencia.TEMAS),
        ("modo.", apariencia.MODOS_ENTERPRISE),
        ("modo.usar.", apariencia.MODOS_ENTERPRISE),
        ("legal.", DOCUMENTOS_VISIBLES),
    ):
        for valor in grupo:
            assert prefijo + valor in idioma.ES
    for _, etiqueta, ayuda in vista._SETTINGS_SECRET_FIELDS:
        assert {etiqueta, ayuda} <= idioma.ES.keys()


def test_estilo_del_engranaje_independiente_del_titulo():
    from sky_claw.app.gui.gui_helpers import CSS_PATH

    css = CSS_PATH.read_text(encoding="utf-8")
    assert ".sc-hielo .sc-shell header button.sc-ajustes" in css
    assert css.count(".sc-enterprise .sc-cuenta .sc-ajustes") == 5
    for titulo in ("Ajustes", "Settings"):
        assert f'[title="{titulo}"]' not in css
