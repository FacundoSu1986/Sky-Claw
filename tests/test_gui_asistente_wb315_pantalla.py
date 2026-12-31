"""La pantalla del asistente de WB315, dibujada de verdad y sin navegador. El aspecto se comprueba aparte.

Lo que se mira es lo que la persona tiene delante: textos visibles, campos y botones. El trabajo es el de ``caso``.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui import ui

from sky_claw.app.gui import sky_claw_gui
from sky_claw.app.gui.controllers import asistente_wb315 as ctl
from sky_claw.app.gui.controllers.ritual_runner import soltar_single_flight_de_rituales, tomar_single_flight_de_rituales
from sky_claw.app.gui.state.reactive_store import get_store
from sky_claw.app.gui.views import forge_dashboard as fd
from sky_claw.app.gui.views.sections import asistente_wb315 as vista
from sky_claw.local.mo2 import wb315_inicio as inicio
from sky_claw.local.mo2.wb315_asistente import Instaladas, Preparacion, Revisado
from sky_claw.local.mo2.wb315_compilacion import Requisito
from sky_claw.local.mo2.wb315_taller import PasoError
from tests.test_gui_asistente_wb315 import _COPIA, _RAIZ, _TRABAJO, _hasta, _revisado
from tests.test_gui_asistente_wb315 import caso as caso
from tests.test_gui_panel_de_la_forja import _dibujar
from tests.test_gui_panel_de_la_forja import _store_limpio as _store_limpio

_RAIZ_REPO = Path(__file__).resolve().parents[1]
_ENTRADA = "Preparar parche automático"


class _Pantalla:
    def __init__(self, cliente, pulsos):
        self.cliente, self._pulsos = cliente, pulsos

    def visibles(self, *tipos):
        return [
            e
            for e in self.cliente.elements.values()
            if isinstance(e, tipos) and all(a.visible for a in e.ancestors(include_self=True))
        ]

    def texto(self):
        return "\n".join(e.text for e in self.visibles(ui.label, ui.button, ui.link, ui.checkbox))

    def boton(self, texto):
        return next((b for b in self.visibles(ui.button) if b.text == texto), None)

    def campo(self, etiqueta):
        return next(c for c in self.visibles(ui.input) if c.props["label"] == etiqueta)

    @property
    def casilla(self):
        return next(iter(self.visibles(ui.checkbox)), None)

    @property
    def principal(self):
        """El único botón dorado visible: la próxima acción."""
        dorados = [b for b in self.visibles(ui.button) if "sc-btn--gold" in b.classes]
        assert len(dorados) <= 1, "Hay una sola próxima acción"
        return dorados[0] if dorados else None

    def pulso(self):
        for f in self._pulsos:
            f()

    async def tocar(self, boton):
        boton = self.boton(boton) if isinstance(boton, str) else boton
        assert boton is not None and boton.enabled
        for escucha in list(boton._event_listeners.values()):
            if escucha.type == "click":
                escucha.handler(None)
        for _ in range(5):
            await asyncio.sleep(0)

    async def hasta(self, condicion):
        for _ in range(500):
            self.pulso()
            if condicion():
                return
            await asyncio.sleep(0.01)
        raise AssertionError(self.texto())


@pytest.fixture
def abrir(caso, monkeypatch):
    """Dibuja la entrada en una pestaña y toca el botón."""

    @contextlib.asynccontextmanager
    async def en_una_pestana():
        pulsos = []
        monkeypatch.setattr(ui, "timer", lambda _segundos, f, **_: pulsos.append(f))

        def pintar():
            vista.entrada_asistente_wb315(lambda: caso.a, fd._dialogo_fuera_de_paneles, trabajando=False)

        with _dibujar(monkeypatch, pintar) as cliente:
            p = _Pantalla(cliente, pulsos)
            await p.tocar(_ENTRADA)
            p.pulso()
            yield p

    return en_una_pestana


async def test_la_primera_vez_pide_la_copia(caso, abrir):
    async with abrir() as p:
        assert p.campo("Carpeta de la copia").value == "" and p.campo("Carpeta de trabajo").value == ""
        assert p.principal.text == "Revisar la copia" and p.casilla is None and p.boton("Detener") is None
        assert "Tu instalación de siempre no cambia" in p.texto()
        assert "en inglés" in p.texto(), "Se dice antes de copiar el juego entero"
        assert not caso.revisiones, "Sin una copia elegida no hay nada que revisar"


async def test_una_copia_recordada_se_revisa_sola_una_vez(caso, abrir):
    caso.a.copia, caso.a.trabajo = _COPIA, _TRABAJO
    async with abrir() as p:
        await p.hasta(lambda: p.principal is not None)
        assert p.principal.text == "Preparar la copia"
        assert "Mi perfil" in p.texto() and "92 mods" in p.texto()
        p.pulso()
        assert len(caso.revisiones) == 1


async def test_muestra_todo_lo_que_falta_y_de_donde_bajarlo(caso, abrir):
    enlace = "https://www.python.org/ftp/python/x.exe"
    caso.revisado = Revisado(
        None,
        "En la copia falta «LOOT».",
        (Requisito("Python", False, "No está instalado.", enlace), Requisito("Bibliotecas", True, "", "https://otro")),
    )
    async with abrir() as p:
        p.campo("Carpeta de la copia").set_value(_COPIA)
        await p.tocar("Revisar la copia")
        await p.hasta(lambda: p.principal is not None)
        texto = p.texto()
        assert "En la copia falta «LOOT»." in texto and "No está instalado." in texto and "Bibliotecas" in texto
        assert "Corregir la copia" in texto and texto.count("■ Falta") == 2 and texto.count("✓ Listo") == 1
        enlaces = [e.props["href"] for e in p.visibles(ui.link)]
        assert enlace in enlaces and "https://otro" not in enlaces, "Lo que ya está no manda a bajar nada"
        assert "" not in [e.text for e in p.visibles(ui.label)], "Un renglón sin detalle no deja un hueco"
        assert p.principal.text == "Volver a revisar" and p.casilla is None


async def test_preparar_necesita_la_casilla_y_muestra_el_avance(caso, abrir):
    d = caso
    await d.lista()
    async with abrir() as p:
        assert "GPL" in p.texto() and "No activa ningún parche" in p.texto()
        assert not p.principal.enabled, "Sin la autorización no se puede tocar"
        p.casilla.set_value(True)
        await p.tocar("Preparar la copia")
        await _hasta(d.preparar.empezo)
        await p.hasta(lambda: "3 de 21" in p.texto())
        assert "Trabajando" in p.texto() and p.principal is None and p.casilla is None
        assert not p.campo("Carpeta de la copia").enabled and not p.boton("Examinar…").enabled
        [barra] = p.visibles(ui.linear_progress)
        assert barra.value == pytest.approx(3 / 21)
        d.revisado = _revisado("preparada")
        d.preparar.seguir.set()
        await p.hasta(lambda: p.principal is not None)
        assert p.principal.text == "Abrir el Panel de la copia" and p.principal.enabled
        assert "La copia quedó lista" in p.texto()
        assert "se cierra" in p.texto() and "en tu navegador" in p.texto(), "Avisa dónde aparece el otro Panel"
        assert not p.visibles(ui.linear_progress) and p.campo("Carpeta de la copia").enabled


async def test_ocultar_no_detiene_y_recargar_recupera_el_avance(caso, abrir):
    d = caso
    await d.lista()
    async with abrir() as p:
        p.casilla.set_value(True)
        await p.tocar("Preparar la copia")
        await _hasta(d.preparar.empezo)
        p.pulso()
        assert p.boton("Cerrar") is None
        await p.tocar("Ocultar")
    async with abrir() as p:
        assert "Trabajando" in p.texto() and p.boton("Detener") is not None
        await p.tocar("Detener")
        assert not p.boton("Deteniendo…").enabled
        await p.hasta(lambda: p.principal is not None)
        assert "Se detuvo" in p.texto() and p.principal.text == "Revisar la copia"
        assert p.boton("Detener") is None and p.boton("Cerrar") is not None


async def test_cada_pestana_autoriza_lo_que_ve(caso, abrir):
    d = caso
    await d.lista()
    async with abrir() as una, abrir() as otra:
        una.casilla.set_value(True)
        assert una.principal.enabled and not otra.casilla.value and not otra.principal.enabled
        # Una revisión nueva, aunque la pida otra pestaña, borra la autorización que se había dado.
        d.revisado = _revisado("incompleta")
        await d.a.revisar(_COPIA, _TRABAJO)
        una.pulso()
        assert una.casilla.value is False and not una.principal.enabled and "a medias" in una.texto()


async def test_cambiar_la_carpeta_descarta_la_revision_y_sugiere_donde_trabajar(caso, abrir, tmp_path):
    await caso.lista()
    async with abrir() as p:
        p.campo("Carpeta de trabajo").set_value("")
        p.campo("Carpeta de la copia").set_value(str(tmp_path / "Copia"))
        p.pulso()
        assert p.campo("Carpeta de trabajo").value == str(Path(tmp_path.anchor) / "SkyClaw-WB315")
        assert p.principal.text == "Revisar la copia" and p.principal.enabled and "Mi perfil" not in p.texto()
        p.campo("Carpeta de trabajo").set_value("/mi carpeta")
        p.campo("Carpeta de la copia").set_value(str(tmp_path / "Copia 2"))
        assert p.campo("Carpeta de trabajo").value == "/mi carpeta" == caso.a.trabajo


async def test_dos_pestanas_muestran_las_mismas_carpetas(caso, abrir, tmp_path):
    async with abrir() as una, abrir() as otra:
        una.campo("Carpeta de la copia").set_value(str(tmp_path / "Copia"))
        otra.pulso()
        una.pulso()
        for p in (una, otra):
            assert p.campo("Carpeta de la copia").value == str(tmp_path / "Copia") == caso.a.copia
            assert p.campo("Carpeta de trabajo").value == caso.a.trabajo != ""


async def test_el_selector_recorre_las_carpetas_y_elige_la_copia(caso, abrir, tmp_path):
    copia = tmp_path / "Mis copias" / "Copia de prueba"
    for nombre in ("MO2", "Skyrim SE", "LOOT"):
        (copia / nombre).mkdir(parents=True)
    (tmp_path / "Juegos & mods").mkdir()
    async with abrir() as p:
        p.campo("Carpeta de la copia").set_value(str(tmp_path))
        await p.tocar("Examinar…")
        await p.hasta(lambda: p.boton("▸ Mis copias") is not None)
        assert p.boton("▸ Juegos & mods") is not None and p.boton("Elegir") is None
        await p.tocar("▸ Mis copias")
        await p.hasta(lambda: p.boton("▸ Copia de prueba") is not None)
        await p.tocar("Subir un nivel")
        await p.hasta(lambda: p.boton("▸ Mis copias") is not None)
        await p.tocar("▸ Mis copias")
        await p.hasta(lambda: p.boton("Elegir") is not None)
        await p.tocar("Elegir")
        assert p.campo("Carpeta de la copia").value == str(copia) == caso.a.copia
        assert p.boton("Subir un nivel") is None, "Al elegir se cierra el selector"


async def test_el_selector_empieza_por_las_unidades_y_explica_una_carpeta_cerrada(caso, abrir, monkeypatch, tmp_path):
    async with abrir() as p:
        p.campo("Carpeta de la copia").set_value("cualquier cosa")
        await p.tocar("Examinar…")
        await p.hasta(lambda: "Esta PC" in p.texto())
        assert p.boton("Subir un nivel") is None and p.boton("Usar esta carpeta") is None

        def cerrada(ruta):
            raise PasoError(f"«{ruta}» no se puede abrir. Elegí otra carpeta.")

        monkeypatch.setattr(ctl, "listar", cerrada)
        unidad = next(b for b in p.visibles(ui.button) if b.text.startswith("▸"))
        await p.tocar(unidad)
        await p.hasta(lambda: "no se puede abrir" in p.texto())
        assert unidad.text in p.texto(), "Conserva la lista para elegir otra"


async def test_el_selector_muestra_la_ultima_carpeta_pedida_aunque_otra_tarde_mas(caso, abrir, monkeypatch, tmp_path):
    lenta = tmp_path / "Medio" / "Lenta"
    lenta.mkdir(parents=True)
    listar, seguir, termino = ctl.listar, threading.Event(), threading.Event()

    def con_demora(ruta):
        if Path(ruta) != lenta:
            return listar(ruta)
        seguir.wait(10)
        termino.set()
        raise PasoError("No se puede abrir.")

    monkeypatch.setattr(ctl, "listar", con_demora)
    async with abrir() as p:
        p.campo("Carpeta de la copia").set_value(str(lenta.parent))
        await p.tocar("Examinar…")
        await p.hasta(lambda: p.boton("▸ Lenta") is not None)
        await p.tocar("▸ Lenta")
        await p.tocar("Subir un nivel")
        await p.hasta(lambda: p.boton("▸ Medio") is not None)
        seguir.set()
        await _hasta(termino)
        for _ in range(20):
            await asyncio.sleep(0.01)
        assert p.boton("▸ Medio") is not None and "No se puede abrir" not in p.texto()
        await p.tocar("Usar esta carpeta")
        assert caso.a.copia == str(tmp_path)


async def test_usar_la_carpeta_que_se_esta_mirando(caso, abrir, tmp_path):
    async with abrir() as p:
        p.campo("Carpeta de la copia").set_value(str(tmp_path))
        await p.tocar("Examinar…")
        await p.hasta(lambda: p.boton("Usar esta carpeta") is not None)
        await p.tocar("Usar esta carpeta")
        assert caso.a.copia == str(tmp_path)


async def test_una_activacion_a_medias_ofrece_completarla(caso, abrir):
    d = caso
    await d.lista("preparada")
    d.abrir.resultado = ctl.apertura.NoAbreError("Activación incompleta.", reconciliable=True)
    d.abrir.seguir.set()
    async with abrir() as p:
        await p.tocar("Abrir el Panel de la copia")
        await p.hasta(lambda: p.boton("Completar la activación") is not None)
        assert "Activación incompleta." in p.texto()


async def test_despues_de_entregar_la_posta_no_ofrece_nada_mas(caso, abrir):
    d = caso
    await d.lista("preparada")
    d.abrir.seguir.set()
    async with abrir() as p:
        await p.tocar("Abrir el Panel de la copia")
        await p.hasta(lambda: "se abre en tu navegador" in p.texto())
        assert p.principal is None and not p.campo("Carpeta de la copia").enabled


async def test_un_error_de_preparacion_se_lee_junto_a_lo_que_se_puede_hacer(caso, abrir):
    d = caso
    await d.lista()
    d.preparar.resultado = PasoError("No se pudo compilar el auxiliar. El detalle quedó en D:\\registro.txt")
    d.preparar.seguir.set()
    d.revisado = _revisado("incompleta")
    async with abrir() as p:
        p.casilla.set_value(True)
        await p.tocar("Preparar la copia")
        await p.hasta(lambda: "No se pudo compilar" in p.texto() and p.principal is not None)
        assert p.principal.text == "Preparar la copia" and p.casilla.value is False


async def test_cuenta_que_quedo_apartado(caso, abrir):
    d = caso
    await d.lista("incompleta")
    d.preparar.resultado = Preparacion(Path("/wb/Copia-apartado-1"), ())
    d.preparar.seguir.set()
    d.revisado = _revisado("preparada")
    async with abrir() as p:
        p.casilla.set_value(True)
        await p.tocar("Preparar la copia")
        await p.hasta(lambda: "Copia-apartado-1" in p.texto())


def test_la_ayuda_dice_donde_esta_lo_que_hay_que_copiar():
    """Los mods salen de la instancia, que no siempre está donde se instaló MO2."""
    portable = Instaladas(Path("/juegos/MO2"), Path("/juegos/Skyrim"), Path("/juegos/MO2"), Path("/juegos/MO2/mods"))
    pasos = vista._pasos(portable)
    assert any(p.endswith(f"Está en {portable.skyrim}.") for p in pasos)
    assert any(p.endswith(f"Están en {portable.mods} y en {portable.datos / 'profiles'}.") for p in pasos)
    aparte = portable._replace(datos=Path("/local/Skyrim"), mods=Path("/disco/mods"))
    [paso] = [p for p in vista._pasos(aparte) if "profiles" in p]
    assert str(aparte.mods) in paso and str(aparte.datos / "profiles") in paso and "/juegos/MO2" not in paso
    assert not any("None" in p or "Está" in p for p in vista._pasos(Instaladas()))


def test_la_ayuda_aisla_el_mo2_de_la_copia_antes_de_abrirlo():
    """Sin ``portable.txt`` ese MO2 puede abrir la instancia de siempre. Ya pasó en un equipo de pruebas."""
    pasos = vista._pasos(Instaladas())
    [crear] = [i for i, p in enumerate(pasos) if "portable.txt" in p]
    primera_vez = min(i for i, p in enumerate(pasos) if "Abrí" in p)
    assert crear < primera_vez
    assert "«nxm»" in pasos[primera_vez], "Con «Yes» Windows asocia los enlaces de Nexus con esta copia"


def test_la_instalacion_habitual_sale_de_lo_que_resolvio_el_arranque():
    mo2 = SimpleNamespace(data_root=Path("/local/Skyrim"), mods_dir=Path("/disco/mods"))
    contexto = SimpleNamespace(mo2_install_dir=Path("/juegos/MO2"), skyrim_install_dir=Path("/juegos/Skyrim"), mo2=mo2)
    assert ctl.habitual(contexto) == Instaladas(
        mo2=Path("/juegos/MO2"), skyrim=Path("/juegos/Skyrim"), datos=mo2.data_root, mods=mo2.mods_dir
    )
    assert ctl.habitual(SimpleNamespace(mo2=None)) == ctl.habitual(None) == Instaladas()


# ── En el Panel ───────────────────────────────────────────────────────────────


async def test_el_panel_lo_ofrece_y_deja_ver_el_avance_mientras_trabaja(monkeypatch):
    def textos(callbacks):
        with _dibujar(monkeypatch, lambda: fd._rituales(callbacks)) as cliente:
            return {b.text: b.enabled for b in _Pantalla(cliente, []).visibles(ui.button)}

    assert _ENTRADA not in textos({})
    con_asistente = {"on_asistente_wb315": lambda: None}
    assert textos(con_asistente)[_ENTRADA] is True
    assert tomar_single_flight_de_rituales(get_store(), "loot")
    assert textos(con_asistente)[_ENTRADA] is True, "Se puede mirar aunque corra un ritual"
    soltar_single_flight_de_rituales(get_store())
    assert tomar_single_flight_de_rituales(get_store(), ctl.CLAVE)
    assert textos(con_asistente) == {"Ver el avance": True}


@pytest.mark.parametrize(
    ("plataforma", "congelado", "aislado", "esperado"),
    [
        ("win32", True, False, True),
        ("linux", True, False, False),
        ("win32", False, False, False),
        ("win32", True, True, False),
    ],
)
def test_solo_se_ofrece_en_el_ejecutable_de_windows_y_nunca_en_el_panel_de_una_copia(
    monkeypatch, plataforma, congelado, aislado, esperado
):
    monkeypatch.setattr(ctl, "sys", SimpleNamespace(platform=plataforma, frozen=congelado))
    monkeypatch.setattr(ctl, "perfil_aislado", lambda: aislado)
    assert ctl.disponible() is esperado


def test_cableado_en_el_panel():
    """Se ofrece sólo si está disponible, con el cierre y la consulta de ocupado que usa el resto de la app."""
    arbol = ast.parse(Path(sky_claw_gui.__file__).read_text(encoding="utf8"))
    [condicional] = [
        n
        for n in ast.walk(arbol)
        if isinstance(n, ast.If)
        and any(isinstance(c, ast.Constant) and c.value == "on_asistente_wb315" for c in ast.walk(n))
        and "asistente_wb315.disponible()" in ast.unparse(n.test)
    ]
    cuerpo = ast.unparse(condicional)
    for esperado in (
        "cerrar=_cerrar_sky_claw",
        "ocupado=_operacion_externa_en_curso",
        "asistente_wb315.obtener(",
        "asistente_wb315.habitual(runtime.app_context)",
    ):
        assert esperado in cuerpo


def test_el_asistente_no_construye_ni_activa_nada():
    """Construir y activar conservan su propia aprobación, en el Panel de la copia."""
    prohibidos = {"ActivacionWB315", "activacion_wb315", "wb315_activacion", "dispatch_tool", "run_ritual", "aplicar"}
    for archivo in (
        "app/gui/controllers/asistente_wb315.py",
        "app/gui/views/sections/asistente_wb315.py",
        "local/mo2/wb315_asistente.py",
        "local/mo2/wb315_apertura.py",
        "local/mo2/wb315_compilacion.py",
        "local/mo2/wb315_receta.py",
    ):
        arbol = ast.parse((_RAIZ_REPO / "sky_claw" / archivo).read_text(encoding="utf8"))
        nombres = {n.id for n in ast.walk(arbol) if isinstance(n, ast.Name)}
        nombres |= {n.attr for n in ast.walk(arbol) if isinstance(n, ast.Attribute)}
        nombres |= {
            a.name.rpartition(".")[2]
            for n in ast.walk(arbol)
            if isinstance(n, ast.Import | ast.ImportFrom)
            for a in n.names
        }
        assert not nombres & prohibidos, archivo


def test_la_pantalla_usa_los_glifos_del_tema():
    from tests.test_gui_theme_contracts import _glifo_permitido

    fuente = Path(vista.__file__).read_text(encoding="utf8")
    assert not {c for c in fuente if not _glifo_permitido(ord(c))}
    assert sys.modules[vista.__name__] is vista and inicio.Revision(_RAIZ, "p", "nueva").mods == 0
