"""El asistente de WB315 en el Panel habitual: qué permite en cada momento y qué pasa si algo se corta.

Preparar y abrir son dobles, salvo en la prueba de punta a punta. El relevo entre ventanas sólo se acredita en Windows.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

import pytest

from sky_claw.app.gui.controllers import asistente_wb315 as ctl
from sky_claw.app.gui.controllers.cierre_controller import pedir_cierre
from sky_claw.app.gui.controllers.ritual_runner import (
    STORE_KEY_RITUAL_FEEDBACK,
    ritual_en_curso,
    soltar_single_flight_de_rituales,
    tomar_single_flight_de_rituales,
)
from sky_claw.app.gui.state import ReactiveStore
from sky_claw.local.mo2 import wb315_inicio as inicio
from sky_claw.local.mo2.wb315_apertura import NoAbreError
from sky_claw.local.mo2.wb315_asistente import Instaladas, Preparacion, Revisado
from sky_claw.local.mo2.wb315_compilacion import Requisito
from sky_claw.local.mo2.wb315_taller import PasoError
from tests.test_wb315_asistente import entorno as entorno
from tests.test_wb315_inicio import ingreso as ingreso

_RAIZ = Path("/wb/Copia")
_COPIA, _TRABAJO = str(_RAIZ), "/wb/Trabajo"


def _revisado(situacion="nueva", *requisitos):
    return Revisado(inicio.Revision(_RAIZ, "Mi perfil", situacion, 92, 110), requisitos=requisitos)


class _Paso:
    """Un paso largo: avisa cuando empezó y no termina hasta que lo dejen o lo cancelen."""

    def __init__(self, resultado=None):
        self.empezo, self.seguir, self.termino = threading.Event(), threading.Event(), threading.Event()
        self.resultado, self.llamadas = resultado, []
        self.ignora_la_cancelacion = False

    def __call__(self, *args):
        self.llamadas.append(args)
        avance = args[-1]
        self.empezo.set()
        try:
            for _ in range(2000):
                if self.seguir.is_set():
                    break
                if not self.ignora_la_cancelacion:
                    avance("Trabajando", 3, 21)
                self.seguir.wait(0.01)
            if isinstance(self.resultado, BaseException):
                raise self.resultado
            return self.resultado
        finally:
            self.termino.set()


@pytest.fixture
def caso(monkeypatch):
    d = SimpleNamespace(
        store=ReactiveStore(),
        revisado=_revisado(),
        revisiones=[],
        preparar=_Paso(Preparacion(None, ())),
        abrir=_Paso(object()),
        completar=_Paso(),
        terminados=[],
        externa=None,
        cierres=[],
        cierra=True,
    )

    def revisar(copia, trabajo, instaladas):
        d.revisiones.append((copia, trabajo, instaladas))
        return d.revisado

    monkeypatch.setattr(ctl.dominio, "recordado", lambda: ("", ""))
    monkeypatch.setattr(ctl.dominio, "revisar", revisar)
    monkeypatch.setattr(ctl.dominio, "preparar", lambda *a: d.preparar(*a))
    monkeypatch.setattr(ctl.apertura, "abrir_panel", lambda *a: d.abrir(*a))
    monkeypatch.setattr(ctl.apertura, "completar", lambda *a: d.completar(*a))
    monkeypatch.setattr(ctl.apertura, "terminar", d.terminados.append)

    def cerrar():
        """El cierre real, que toma el turno y se niega si alguien lo tiene."""
        d.cierres.append(ritual_en_curso(d.store))
        if not d.cierra:
            return False
        return pedir_cierre(store=d.store, apagar=lambda: None)

    d.a = ctl.Asistente(
        d.store, instaladas=lambda: Instaladas(mo2=Path("/mo2")), ocupado=lambda: d.externa, cerrar=cerrar
    )
    d.aviso = lambda: d.a.estado().aviso
    d.libre = lambda: ritual_en_curso(d.store) is None

    async def lista(situacion="nueva"):
        d.revisado = _revisado(situacion)
        await d.a.revisar(_COPIA, _TRABAJO)
        return d.a.estado().revisado

    d.lista = lista
    return d


async def _hasta(evento: threading.Event) -> None:
    assert await asyncio.to_thread(evento.wait, 10)


# ── Qué se puede hacer en cada momento ────────────────────────────────────────


async def test_la_revision_decide_el_paso_que_sigue(caso):
    d = caso
    falta = Requisito("Python", False, "Falta.")
    assert d.a.estado().siguiente == "revisar" and d.a.estado().revisado is None
    for revisado, siguiente in (
        (_revisado(), "preparar"),
        (_revisado("incompleta"), "preparar"),
        (_revisado("preparada"), "abrir"),
        (_revisado("nueva", falta), "revisar"),
        (Revisado(None, "Falta «LOOT»."), "revisar"),
    ):
        d.revisado = revisado
        await d.a.revisar(_COPIA, _TRABAJO)
        assert (d.a.estado().siguiente, d.a.estado().revisado) == (siguiente, revisado)
    assert d.revisiones[-1] == (_COPIA, _TRABAJO, Instaladas(mo2=Path("/mo2"))) and d.libre()


async def test_cambiar_una_carpeta_descarta_la_revision(caso):
    d = caso
    await d.lista()
    d.a.editar(_COPIA, _TRABAJO)
    assert d.a.estado().siguiente == "preparar", "Repetir el mismo texto no cambia nada"
    d.a.editar(_COPIA + " 2", _TRABAJO)
    assert d.a.estado().siguiente == "revisar" and d.a.estado().revisado is None


async def test_la_carpeta_de_trabajo_acompana_a_la_copia_hasta_que_la_eligen(caso, tmp_path):
    a = caso.a
    a.editar(str(tmp_path / "Copia"), "")
    assert a.trabajo == str(Path(tmp_path.anchor) / "SkyClaw-WB315")
    a.editar(str(tmp_path / "Copia"), "/otra")
    a.editar(str(tmp_path / "Copia 2"), "/otra")
    assert a.trabajo == "/otra"


async def test_preparar_exige_la_autorizacion_y_la_revision_que_la_persona_vio(caso):
    d = caso
    visto = await d.lista()
    await d.a.preparar(visto, autorizado=False)
    assert "autoriz" in d.aviso() and d.a.estado().tipo == "error"
    d.revisado = _revisado("incompleta")
    await d.a.revisar(_COPIA, _TRABAJO)
    await d.a.preparar(visto, autorizado=True)
    assert "Volvé a revisar" in d.aviso()
    await d.a.abrir(d.a.estado().revisado)
    await d.a.completar(d.a.estado().revisado)
    assert not (d.preparar.llamadas or d.abrir.llamadas or d.completar.llamadas) and d.libre()


async def test_revisar_de_nuevo_sin_cambios_no_invalida_lo_que_se_ve(caso):
    """La pantalla no se redibuja si nada cambió, así que conserva la revisión anterior."""
    d = caso
    visto = await d.lista()
    assert await d.lista() is not visto
    d.preparar.seguir.set()
    await d.a.preparar(visto, autorizado=True)
    assert len(d.preparar.llamadas) == 1


async def test_preparar_deja_lista_la_copia_para_abrirla(caso):
    d = caso
    visto = await d.lista()
    d.preparar.resultado = Preparacion(Path("/wb/Copia-apartado-1"), ("Se usa la lista anterior.",))
    tarea = asyncio.create_task(d.a.preparar(visto, autorizado=True))
    await _hasta(d.preparar.empezo)
    e = d.a.estado()
    assert (e.operacion, e.siguiente, e.se_detiene) == ("preparar", "", True)
    assert ritual_en_curso(d.store)["tool_key"] == "asistente_wb315"
    d.revisado = _revisado("preparada")
    d.preparar.seguir.set()
    await tarea
    e = d.a.estado()
    assert (e.operacion, e.siguiente, e.tipo) == ("", "abrir", "ok") and d.libre()
    assert "Copia-apartado-1" in e.aviso and "Se usa la lista anterior." in e.aviso
    assert d.preparar.llamadas[0][:2] == (visto.copia, _TRABAJO)
    assert d.store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "positive"


async def test_el_avance_se_lee_mientras_trabaja(caso):
    d = caso
    tarea = asyncio.create_task(d.a.preparar(await d.lista(), autorizado=True))
    assert d.a.estado().texto == "" and d.a.estado().operacion == ""
    await _hasta(d.preparar.empezo)
    while d.a.estado().hecho == 0:
        await asyncio.sleep(0.01)
    e = d.a.estado()
    assert (e.texto, e.hecho, e.total) == ("Trabajando", 3, 21)
    d.preparar.seguir.set()
    await tarea


# ── Un solo trabajo por vez ───────────────────────────────────────────────────


async def test_un_doble_clic_u_otra_pestana_no_empiezan_otro_trabajo(caso):
    d = caso
    visto = await d.lista()
    tarea = asyncio.create_task(d.a.preparar(visto, autorizado=True))
    await _hasta(d.preparar.empezo)
    revisiones = len(d.revisiones)
    await d.a.preparar(visto, autorizado=True)
    await d.a.revisar(_COPIA, _TRABAJO)
    d.a.editar("/wb/Otra", _TRABAJO)
    assert d.a.copia == _COPIA and len(d.revisiones) == revisiones
    d.preparar.seguir.set()
    await tarea
    assert len(d.preparar.llamadas) == 1 and d.libre()


async def test_no_empieza_mientras_corre_un_ritual_y_no_le_quita_el_turno(caso):
    d = caso
    visto = await d.lista()
    assert tomar_single_flight_de_rituales(d.store, "loot")
    await d.a.preparar(visto, autorizado=True)
    assert "en curso" in d.aviso() and not d.preparar.llamadas
    assert ritual_en_curso(d.store)["tool_key"] == "loot" and d.a.estado().siguiente == "preparar"
    soltar_single_flight_de_rituales(d.store)


def test_hay_un_solo_asistente_por_proceso(caso):
    crear = lambda: ctl.Asistente(caso.store, instaladas=Instaladas, ocupado=lambda: None, cerrar=lambda: True)  # noqa: E731
    assert ctl.obtener(caso.store, crear) is ctl.obtener(caso.store, crear)


# ── Si algo falla o se corta ──────────────────────────────────────────────────


async def test_una_falla_se_explica_se_revisa_como_quedo_y_se_puede_repetir(caso):
    d = caso
    visto = await d.lista()
    d.preparar.resultado = PasoError("Sin conexión. Volvé a intentar.")
    d.preparar.seguir.set()
    d.revisado = _revisado("incompleta")
    await d.a.preparar(visto, autorizado=True)
    e = d.a.estado()
    assert (e.aviso, e.tipo, e.siguiente) == ("Sin conexión. Volvé a intentar.", "error", "preparar")
    assert e.revisado.copia.situacion == "incompleta" and d.libre()
    assert d.store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "negative"
    d.preparar.resultado = Preparacion(None, ())
    d.revisado = _revisado("preparada")
    await d.a.preparar(e.revisado, autorizado=True)
    assert d.a.estado().siguiente == "abrir"


async def test_un_error_interno_no_se_muestra_crudo(caso):
    d = caso
    visto = await d.lista()
    d.preparar.resultado = RuntimeError("detalle interno")
    d.preparar.seguir.set()
    await d.a.preparar(visto, autorizado=True)
    assert "detalle interno" not in d.aviso() and "Falló un paso" in d.aviso()


async def test_detener_termina_el_paso_y_pide_revisar_de_nuevo(caso):
    d = caso
    tarea = asyncio.create_task(d.a.preparar(await d.lista(), autorizado=True))
    await _hasta(d.preparar.empezo)
    revisiones = len(d.revisiones)
    d.a.detener()
    assert d.a.estado().deteniendo
    await tarea
    e = d.a.estado()
    assert (e.operacion, e.siguiente, e.tipo, e.deteniendo) == ("", "revisar", "info", False)
    assert "Se detuvo" in e.aviso and d.libre() and len(d.revisiones) == revisiones
    d.a.detener()
    assert not d.a.estado().deteniendo, "Sin nada en curso no hay qué detener"


def test_cada_paso_declara_si_se_puede_detener(caso):
    """Completar una activación no se corta a la mitad. Un paso nuevo tiene que decidirlo acá."""

    def se_detiene(paso):
        caso.a._operacion = paso
        return caso.a.estado().se_detiene

    assert {paso: se_detiene(paso) for paso in get_args(ctl.Paso)} == {
        "": False,
        "revisar": False,
        "preparar": True,
        "abrir": True,
        "completar": False,
    }


async def test_si_se_cierra_sky_claw_el_trabajo_se_detiene_antes_de_salir(caso):
    d = caso
    tarea = asyncio.create_task(d.a.preparar(await d.lista(), autorizado=True))
    await _hasta(d.preparar.empezo)
    tarea.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tarea
    assert d.preparar.termino.is_set(), "Nada queda escribiendo en la copia"
    assert d.libre() and d.a.estado().siguiente == "revisar"


# ── Abrir ─────────────────────────────────────────────────────────────────────


async def test_abrir_entrega_la_posta_al_panel_de_la_copia_y_cierra_este(caso):
    d = caso
    visto = await d.lista("preparada")
    d.abrir.seguir.set()
    await d.a.abrir(visto)
    assert d.abrir.llamadas[0][:2] == (_COPIA, _TRABAJO)
    assert d.cierres == [None], "El cierre necesita el turno libre"
    assert ritual_en_curso(d.store)["tool_key"] == "cierre", "Mientras se cierra no puede empezar otra cosa"
    assert not d.terminados and d.a.estado().siguiente == ""


@pytest.mark.parametrize("caso_de_cierre", ["negado", "falla"])
async def test_si_este_sky_claw_no_se_cierra_no_quedan_dos_abiertos(caso, monkeypatch, caso_de_cierre):
    d = caso
    visto = await d.lista("preparada")
    d.abrir.seguir.set()
    d.cierra = False
    if caso_de_cierre == "falla":

        def romper():
            raise RuntimeError("detalle interno")

        monkeypatch.setattr(d.a, "_cerrar", romper)
    await d.a.abrir(visto)
    assert d.terminados == [d.abrir.resultado] and d.libre()
    assert d.a.estado().tipo == "error" and d.a.estado().siguiente == "abrir"


@pytest.mark.parametrize("como", ["detener", "cerrar la ventana"])
async def test_un_panel_que_alcanzo_a_abrir_se_termina_si_ya_no_se_lo_quiere(caso, como):
    d = caso
    d.abrir.ignora_la_cancelacion = True
    tarea = asyncio.create_task(d.a.abrir(await d.lista("preparada")))
    await _hasta(d.abrir.empezo)
    if como == "detener":
        d.a.detener()
    else:
        tarea.cancel()
        await asyncio.sleep(0)
    d.abrir.seguir.set()
    if como == "detener":
        await tarea
    else:
        with pytest.raises(asyncio.CancelledError):
            await tarea
    assert d.terminados == [d.abrir.resultado] and not d.cierres and d.libre()


async def test_no_abre_mientras_el_agente_trabaja(caso):
    d = caso
    visto = await d.lista("preparada")
    d.externa = "una herramienta corriendo dentro de MO2"
    await d.a.abrir(visto)
    assert d.externa in d.aviso() and not d.abrir.llamadas and d.libre()


async def test_una_activacion_a_medias_se_completa_y_despues_se_abre(caso):
    d = caso
    visto = await d.lista("preparada")
    d.abrir.seguir.set()
    d.completar.seguir.set()
    d.abrir.resultado = NoAbreError("Activación incompleta.", reconciliable=True)
    await d.a.abrir(visto)
    e = d.a.estado()
    assert (e.siguiente, e.aviso) == ("completar", "Activación incompleta.") and d.libre()
    await d.a.completar(e.revisado)
    assert d.completar.llamadas[0][:2] == (_COPIA, _TRABAJO)
    assert d.a.estado().siguiente == "abrir" and d.a.estado().tipo == "ok"


async def test_una_copia_que_no_abre_no_ofrece_completar_nada(caso):
    d = caso
    visto = await d.lista("preparada")
    d.abrir.seguir.set()
    d.abrir.resultado = NoAbreError("Cambió la configuración.")
    await d.a.abrir(visto)
    assert d.a.estado().siguiente == "abrir" and d.aviso() == "Cambió la configuración."


# ── De punta a punta con el dominio real ──────────────────────────────────────


async def test_desde_elegir_la_copia_hasta_entregar_la_posta(entorno, monkeypatch):
    e = entorno
    store = ReactiveStore()
    lanzados = []
    monkeypatch.setattr(ctl.apertura, "abrir_panel", lambda *a: lanzados.append(a[:2]) or object())
    a = ctl.Asistente(store, instaladas=Instaladas, ocupado=lambda: None, cerrar=lambda: True)
    assert (a.copia, a.trabajo) == ("", "")
    e.equipo.python = None
    await a.revisar(f'"{e.raiz}"', str(e.trabajo))
    assert a.estado().siguiente == "revisar"
    e.equipo.python = Path(__import__("sys")._base_executable)
    await a.revisar(f'"{e.raiz}"', str(e.trabajo))
    e.puente.codigo = 1
    await a.preparar(a.estado().revisado, autorizado=True)
    assert "puente" in a.estado().aviso and a.estado().revisado.copia.situacion == "incompleta"
    e.puente.codigo = 0
    await a.preparar(a.estado().revisado, autorizado=True)
    assert a.estado().siguiente == "abrir" and "apartado" in a.estado().aviso
    # Otra sesión de Sky-Claw recuerda las carpetas y va directo a abrir.
    otra = ctl.Asistente(ReactiveStore(), instaladas=Instaladas, ocupado=lambda: None, cerrar=lambda: True)
    assert (otra.copia, otra.trabajo) == (str(e.raiz), str(e.trabajo))
    await otra.revisar(otra.copia, otra.trabajo)
    await otra.abrir(otra.estado().revisado)
    assert lanzados == [(str(e.raiz), str(e.trabajo))]
