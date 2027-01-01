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

_CLASES = {"forja": set(), "hielo_fuego": {"sc-hielo"}, "enterprise": {"sc-enterprise", "sc-oscuro"}}
_CAMBIOS = [(origen, destino) for origen in _CLASES for destino in _CLASES if origen != destino]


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


async def test_eleccion_persiste_sin_clave_ni_cambio_de_aprobaciones(perfil, monkeypatch):
    perfil.write_text('llm_provider = "deepseek"\nuser_role = "Arquera"\nfirst_run = false\n', encoding="utf-8")
    assert apariencia.TEMAS == {"forja": "Forja", "hielo_fuego": "Hielo y fuego", "enterprise": "Enterprise"}
    store = _arranque(perfil, monkeypatch)
    for tema in ("hielo_fuego", "enterprise", "forja"):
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


@pytest.mark.parametrize("tema", ["", None, "hielo_fuego otro", "enterprise forja", ["forja"], True, 1])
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


@pytest.mark.parametrize("valor", [None, False, 1, "auto", "claro oscuro", ["claro"], {"color": "claro"}])
async def test_enterprise_arranca_oscuro_y_rechaza_un_modo_invalido(perfil, monkeypatch, valor):
    cfg = Config(perfil)
    cfg._data["tema_gui"] = "enterprise"
    if valor is not None:
        cfg._data["modo_enterprise"] = valor
    cfg.save()
    inicial = perfil.read_bytes()
    store = _arranque(perfil, monkeypatch)
    assert store.get("modo_enterprise") == "oscuro"
    assert await apariencia.guardar_modo_enterprise(perfil, valor, store)
    assert store.get("modo_enterprise") == "oscuro"
    assert perfil.read_bytes() == inicial


async def test_modo_de_enterprise_se_recuerda_sin_cambiar_de_tema_ni_guardar_otros_campos(perfil, monkeypatch):
    perfil.write_text('tema_gui = "enterprise"\nuser_role = "Arquera"\nllm_provider = "ollama"\n', encoding="utf-8")
    store = _arranque(perfil, monkeypatch)
    for elegido in ("claro", "oscuro"):
        antes = tomllib.loads(perfil.read_text(encoding="utf-8"))
        assert await apariencia.guardar_modo_enterprise(perfil, elegido, store) is None
        assert store.get("modo_enterprise") == elegido
        assert store.get("tema_gui") == "enterprise"
        assert tomllib.loads(perfil.read_text(encoding="utf-8")) == {**antes, "modo_enterprise": elegido}
        assert await apariencia.guardar_tema(perfil, "forja", store) is None
        assert gui.save_settings(perfil, {"llm_provider": "ollama"}) is None
        store = _arranque(perfil, monkeypatch)
        assert store.get("tema_gui") == "forja"
        assert store.get("modo_enterprise") == elegido
        assert await apariencia.guardar_tema(perfil, "enterprise", store) is None
        assert _arranque(perfil, monkeypatch).get("modo_enterprise") == elegido


@pytest.mark.parametrize("archivo", ["perfil.json", "config.toml"])
async def test_fallo_al_guardar_el_modo_no_altera_el_color(tmp_path, archivo):
    perfil = tmp_path / archivo
    perfil.write_text("valor = [", encoding="utf-8")
    store = ReactiveStore({"tema_gui": "enterprise", "modo_enterprise": "claro"})
    assert await apariencia.guardar_modo_enterprise(perfil, "oscuro", store)
    assert store.get("modo_enterprise") == "claro"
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

        cliente = SimpleNamespace(content=SimpleNamespace(classes=aplicar), layout=[], on_delete=cierres.append)
        gui_helpers.vincular_tema(cliente, store)
    assert clientes == [set(), set()]
    store.set("tema_gui", "hielo_fuego")
    assert clientes == [{"sc-hielo"}, {"sc-hielo"}]
    store.set("tema_gui", "enterprise")
    assert clientes == [_CLASES["enterprise"], _CLASES["enterprise"]]
    store.set("modo_enterprise", "claro")
    assert clientes == [{"sc-enterprise"}, {"sc-enterprise"}]
    cierres[0]()
    store.set("modo_enterprise", "oscuro")
    assert clientes == [{"sc-enterprise"}, _CLASES["enterprise"]]
    store.set("tema_gui", "forja")
    assert clientes == [{"sc-enterprise"}, set()]
    store.set("modo_enterprise", "claro")
    store.set("tema_gui", "enterprise")
    assert clientes == [{"sc-enterprise"}, {"sc-enterprise"}]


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


def test_enterprise_ilustra_todos_los_indicadores_y_herramientas_sin_recursos_externos():
    from xml.etree import ElementTree

    from sky_claw.app.gui.views import enterprise, forge_dashboard

    claves = {k["emblema"] for k in forge_dashboard._KPIS} | {r["tool"] for r in forge_dashboard._RITUALS}
    claves.update({"sol", "luna"})
    dibujos = {enterprise.icono(clave) for clave in claves}
    assert len(dibujos) == len(claves)
    for dibujo in dibujos | {enterprise.MARCA, enterprise.PAISAJE}:
        raiz = ElementTree.fromstring(dibujo)
        assert raiz.tag == "svg" and raiz.attrib["aria-hidden"] == "true"
        for elemento in raiz.iter():
            assert elemento.tag in {"svg", "g", "path", "circle"}
            assert not {"id", "href", "style"} & elemento.attrib.keys()


@pytest.mark.parametrize(
    ("conflictos", "estado", "valor"),
    [(0, "ESTABLE", 100), (4, "VIGILANTE", 80), (5, "EN DISPUTA", 75), (9, "EN DISPUTA", 60)],
)
def test_enterprise_muestra_la_misma_estimacion_y_actividad_que_forja(conflictos, estado, valor):
    from sky_claw.app.gui.views.forge_dashboard import _integridad_html

    for empresa in (False, True):
        marcado = _integridad_html(conflictos, "LOOT <prueba>", empresa=empresa)
        assert estado in marcado and f"{valor}%" in marcado
        assert "LOOT &lt;prueba&gt;" in marcado and "<prueba>" not in marcado
        assert ("<meter" in marcado) is empresa


async def test_enterprise_sin_datos_no_promete_integridad_ni_ejecucion(monkeypatch):
    import asyncio

    from nicegui import Client, core, ui

    from sky_claw.app.gui.views import forge_dashboard as vista

    store = ReactiveStore({"tema_gui": "enterprise"})
    monkeypatch.setattr(vista, "get_store", lambda: store)
    monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
    avisos = []
    monkeypatch.setattr(ui, "notify", lambda texto, **_: avisos.append(texto))
    with Client(ui.page("/sin-datos"), request=None) as cliente:
        try:
            vista.render_forge_dashboard({}, [], [], False, {})
            html = "".join(str(getattr(e, "content", "")) for e in cliente.elements.values())
            assert "Sin mods activos" in html and "<meter" not in html
            botones = [e for e in cliente.elements.values() if "sc-ritual-btn" in e.classes]
            assert len(botones) == len(vista._RITUALS)
            for boton in botones:
                assert boton.props["aria-label"].startswith("Ver motivo")
                (evento,) = boton._event_listeners.values()
                evento.handler(None)
                assert "escaneo" in avisos.pop()
        finally:
            cliente.delete()


async def test_enterprise_conserva_las_acciones_y_los_estados_del_panel(monkeypatch):
    """Se comparte el despacho. Ni un instalador ni un dato sin verificar cambian de sentido con el tema."""
    import asyncio

    from nicegui import Client, core, ui

    from sky_claw.app.gui.views import forge_dashboard as vista

    store = ReactiveStore()
    monkeypatch.setattr(vista, "get_store", lambda: store)
    monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
    acciones = []
    callbacks = {
        "on_ritual_install": lambda herramienta: acciones.append(("instalar", herramienta)),
        "on_ritual_run": lambda herramienta: acciones.append(("ejecutar", herramienta)),
        "on_bodyslide_abrir": lambda: acciones.append(("elegir", "bodyslide")),
        "on_cta_primary": lambda: acciones.append(("ir", "Mods")),
        "on_mod_click": lambda nombre: acciones.append(("seleccionar", nombre)),
    }
    store.set("tema_gui", "enterprise")
    store.set(
        vista.STORE_KEY_ENV,
        SimpleNamespace(
            has_tool=lambda t: t in {"loot", "bodyslide", "skse"}, skse_present_but_unverified=lambda: True
        ),
    )
    with Client(ui.page("/panel-empresa"), request=None) as cliente:
        try:
            vista.render_forge_dashboard(
                {"active_mods": 18, "conflicts_count": 2}, [{"name": "Uno & Dos"}], [], False, callbacks
            )
            elementos = list(cliente.elements.values())
            html = "".join(str(getattr(e, "content", "")) for e in elementos)
            assert "Panel de control" in html and "VIGILANTE" in html
            assert "Presente, sin verificar" in html and "No instalado" in html
            assert "Gestionar mods" in html
            tarjetas = [e for e in elementos if "sc-ritual" in e.classes]
            assert len(tarjetas) == len(vista._RITUALS)
            detectadas = {"loot": "ejecutar", "bodyslide": "elegir", "skse": "instalar"}
            for tarjeta, ritual in zip(tarjetas, vista._RITUALS, strict=True):
                (boton,) = [b for b in tarjeta.descendants() if "sc-ritual-btn" in b.classes]
                (evento,) = boton._event_listeners.values()
                clave = ritual["tool"]
                if clave in detectadas or clave in vista.RITUAL_INSTALLER_MAP:
                    evento.handler(None)
                    assert acciones.pop() == (detectadas.get(clave, "instalar"), clave)
                else:
                    assert boton.props["aria-label"] == f"Ver motivo · {ritual['tech']}"
            (fila,) = [e for e in elementos if "sc-row" in e.classes]
            assert fila.props["role"] == "button" and str(fila.props["tabindex"]) == "0"
            for evento in fila._event_listeners.values():
                evento.handler(None)
            assert acciones == [("seleccionar", "Uno & Dos")] * 3  # clic, Enter y espacio
            acciones.clear()
            (cta,) = [e for e in elementos if "sc-cta-forja" in e.classes]
            (gestionar,) = [e for e in cta.descendants() if "sc-btn" in e.classes]
            (evento,) = gestionar._event_listeners.values()
            evento.handler(None)
            assert acciones == [("ir", "Mods")]
        finally:
            cliente.delete()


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


@pytest.mark.parametrize(("tema", "otro"), _CAMBIOS)
async def test_la_pagina_real_aplica_cada_transicion_sin_perder_ediciones(tmp_path, monkeypatch, tema, otro):
    """Conserva vistas ya dibujadas, como al navegar antes de que termine la escritura del tema."""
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
    clases_de_temas = set().union(*_CLASES.values())

    def clases_activas(elemento):
        return clases_de_temas.intersection(elemento.classes)

    def comprobar_panel(cliente, esperado):
        # Una clase en la raíz no alcanza. La estructura, el orden de teclado y la acción
        # del héroe también tienen que corresponder al tema recién guardado.
        elementos = list(cliente.content.descendants())
        clases = [clase for e in elementos for clase in e.classes]
        assert (clases.index("sc-rituales") < clases.index("sc-cofre")) is (esperado != "forja")
        assert clases.count("sc-mesa") == int(esperado == "enterprise")
        assert clases.count("sc-ritual") == len(vista._RITUALS)
        assert clases.count("sc-cofre") == clases.count("sc-chat-input") == 1
        html = "".join(str(getattr(e, "content", "")) for e in elementos)
        assert ("Gestionar mods" in html) is (esperado == "enterprise")
        assert ("PREPARAR JUEGO" in html) is (esperado != "enterprise")
        assert ("Asistente Arcano" in html) is (esperado != "enterprise")
        assert ("¿Qué querés revisar" in html) is (esperado == "enterprise")
        entrada = next(e for e in elementos if "sc-chat-input" in e.classes)
        assert ("Escribí" in entrada.props["placeholder"]) is (esperado == "enterprise")

    ventanas = []
    modales = []
    try:
        for seccion in ("Dashboard", "Conflicts", "Downloads", "Settings"):
            gui.get_store().set("active_section", seccion)
            with Client(ui.page("/apariencia"), request=None) as cliente:
                ventanas.append(cliente)
                gui.main_page()
                modal = vista._dialogo_fuera_de_paneles("Aviso")
                modales.append(modal)
            assert clases_activas(cliente.content) == _CLASES[tema]
            assert clases_activas(modal) == _CLASES[tema], "Quasar lleva el modal a <body>: necesita la clase propia"
            assert sum(e.props.get("aria-current") == "page" for e in cliente.elements.values()) == 1
        panel, conflictos, descargas, ajustes = ventanas
        comprobar_panel(panel, tema)
        mensaje = next(e for e in panel.elements.values() if "sc-chat-input" in e.classes)
        mensaje.set_value("Mensaje sin enviar")
        cofre = next(e for e in panel.elements.values() if "sc-cofre" in e.classes)
        carpeta = next(e for e in cofre.descendants() if isinstance(e, ui.input))
        carpeta.set_value("Carpeta sin guardar")
        numero = next(e for e in descargas.elements.values() if isinstance(e, ui.input) and "sc-campo" in e.classes)
        numero.set_value("1452")

        (selector,) = [
            e for e in ajustes.elements.values() if isinstance(e, ui.toggle) and e.options == apariencia.TEMAS
        ]
        assert selector.value == tema
        campo = next(e for e in ajustes.elements.values() if isinstance(e, ui.input) and "sc-campo" in e.classes)
        campo.set_value("Edición sin guardar")
        selector.set_value(otro)
        async with asyncio.timeout(10):
            while not selector.enabled or gui.get_store().get("tema_gui") != otro:
                await asyncio.sleep(0.01)
        for elemento in [*(v.content for v in ventanas), *modales]:
            assert clases_activas(elemento) == _CLASES[otro]
        comprobar_panel(panel, otro)
        if otro == "enterprise":
            # Tanto Ajustes como el acceso rápido cambian sólo el color en todas las
            # ventanas y en los diálogos que Quasar saca del árbol de la página.
            (color,) = [
                e
                for e in ajustes.elements.values()
                if isinstance(e, ui.toggle) and e.options == apariencia.MODOS_ENTERPRISE
            ]
            (atajo,) = [e for e in panel.elements.values() if "sc-cambiar-modo" in e.classes]
            accion = next(e for e in panel.elements.values() if "sc-ritual-btn" in e.classes)
            assert color.value == "oscuro" and atajo.props["aria-label"] == "Usar modo claro"
            color.set_value("claro")
            async with asyncio.timeout(10):
                while gui.get_store().get("modo_enterprise") != "claro":
                    await asyncio.sleep(0.01)
            for elemento in [*(v.content for v in ventanas), *modales]:
                assert clases_activas(elemento) == {"sc-enterprise"}
            assert atajo.props["aria-label"] == "Usar modo oscuro"
            (evento,) = atajo._event_listeners.values()
            await evento.handler()
            assert color.value == "oscuro" and atajo.props["aria-label"] == "Usar modo claro"
            assert not accion.is_deleted
            for elemento in [*(v.content for v in ventanas), *modales]:
                assert clases_activas(elemento) == _CLASES[otro]
            assert tomllib.loads(ruta.read_text(encoding="utf-8"))["modo_enterprise"] == "oscuro"
        for vista_abierta, etiquetas in (
            (conflictos, ("Detectar conflictos", "No hay conflictos pendientes.")),
            (descargas, ("Historial de actividad", "No hay descargas pendientes de aprobación.")),
        ):
            html = "".join(str(getattr(e, "content", "")) for e in vista_abierta.elements.values())
            for etiqueta in etiquetas:
                assert f'<span class="sc-rotulo-empresa">{etiqueta}</span>' in html
        assert not numero.is_deleted and numero.value == "1452"
        assert not mensaje.is_deleted and mensaje.value == "Mensaje sin enviar"
        assert not carpeta.is_deleted and carpeta.value == "Carpeta sin guardar"
        assert not campo.is_deleted and campo.value == "Edición sin guardar"
        assert tomllib.loads(ruta.read_text(encoding="utf-8"))["tema_gui"] == otro
    finally:
        for cliente in ventanas:
            cliente.delete()
    assert not gui.get_store()._subscribers.get(apariencia.CLAVE_TEMA)
    assert not gui.get_store()._subscribers.get("modo_enterprise")


async def test_los_dos_controles_de_color_se_recuperan_si_falla_el_guardado(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from nicegui import Client, core, ui

    from sky_claw.app.gui.views import forge_dashboard as vista

    store = ReactiveStore({"tema_gui": "enterprise", "modo_enterprise": "oscuro"})
    monkeypatch.setattr(vista, "get_store", lambda: store)
    monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
    mensajes = []
    monkeypatch.setattr(ui, "notify", lambda texto, **_: mensajes.append(texto))
    guardar = AsyncMock(return_value="No se pudo guardar")
    with Client(ui.page("/color"), request=None) as cliente:
        try:
            vista.render_forge_dashboard(
                {}, [], [], False, {"on_tema": AsyncMock(), "on_modo_enterprise": guardar}, active_section="Settings"
            )
            (color,) = [
                e
                for e in cliente.elements.values()
                if isinstance(e, ui.toggle) and e.options == apariencia.MODOS_ENTERPRISE
            ]
            (atajo,) = [e for e in cliente.elements.values() if "sc-cambiar-modo" in e.classes]
            color.set_value("claro")
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert color.enabled and color.value == "oscuro"
            (evento,) = atajo._event_listeners.values()
            await evento.handler()
            assert not atajo.props.get("disabled")
            assert atajo.props["aria-label"] == "Usar modo claro"
            assert guardar.await_count == 2
            assert mensajes == ["No se pudo guardar"] * 2
        finally:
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


async def test_refrescar_rituales_conserva_confirmacion_grass(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from nicegui import Client, core, ui

    from sky_claw.app.gui.views import forge_dashboard as vista

    store = ReactiveStore({"tema_gui": "enterprise"})
    monkeypatch.setattr(vista, "get_store", lambda: store)
    monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
    pedir = AsyncMock()
    with Client(ui.page("/grass-empresa"), request=None) as cliente:
        try:
            callbacks = {"on_grass": pedir, "leer_grass": lambda: None}
            vista.render_forge_dashboard({}, [], [], False, callbacks)
            (campo,) = [e for e in cliente.elements.values() if "REBUILD" in str(e.props.get("label", ""))]
            campo.set_value("REB")
            tarjeta = next(e for e in cliente.elements.values() if "sc-ritual" in e.classes)
            await vista._rituales.refresh()
            assert tarjeta.is_deleted
            assert not campo.is_deleted and campo.value == "REB"
            pedir.assert_not_called()
        finally:
            cliente.delete()
