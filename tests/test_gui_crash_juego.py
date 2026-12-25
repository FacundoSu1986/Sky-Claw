"""«¿Por qué se cerró Skyrim?» en el Panel: qué se despacha, a qué pestaña le contesta y qué se lee."""

from __future__ import annotations

import asyncio
import contextlib
import pathlib
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from nicegui import Client, core, ui

from sky_claw.app.gui.controllers import ritual_runner as rr
from sky_claw.app.gui.state.reactive_store import ReactiveStore, get_store, reset_store_for_tests
from sky_claw.app.gui.views import forge_dashboard as fd
from sky_claw.app.gui.views.sections.crash_juego import crear_informe_de_crash
from sky_claw.app.orchestrator.tool_strategies.diagnosticar_crash import DiagnosticarCrashStrategy
from tests.test_crash_juego_diagnostico import _CUANDO, _Caso
from tests.test_crash_juego_superficies_invariant import _rutas, caso

__all__ = ["caso"]


@pytest.fixture(autouse=True)
def _store_limpio() -> Iterator[None]:
    reset_store_for_tests()
    yield
    reset_store_for_tests()


class _Supervisor:
    def __init__(self, contestar: Callable[[dict[str, Any]], Any]) -> None:
        self.pedidos: list[tuple[str, dict[str, Any]]] = []
        self.rearmes = 0
        self._contestar = contestar

    def reset_loop_guardrail(self) -> None:
        self.rearmes += 1

    async def dispatch_tool(self, nombre: str, payload: dict[str, Any]) -> Any:
        self.pedidos.append((nombre, payload))
        return await self._contestar(payload)


async def _bien(_payload: dict[str, Any]) -> dict[str, Any]:
    return {"success": True, "message": "", "resumen": "Listo."}


# --- El pedido -------------------------------------------------------------------------------------------------------


async def test_pide_el_ultimo_crash_y_despues_uno_anterior() -> None:
    store, supervisor = ReactiveStore(), _Supervisor(_bien)

    await rr.run_diagnostico_crash(supervisor=supervisor, store=store, tab_id="t1")
    await rr.run_diagnostico_crash("a" * 12, supervisor=supervisor, store=store, tab_id="t1")

    assert supervisor.pedidos == [("diagnosticar_crash", {}), ("diagnosticar_crash", {"crash_id": "a" * 12})]
    assert supervisor.rearmes == 2  # repetirlo a mano no es un bucle del agente


async def test_mientras_mira_lo_dice_y_un_segundo_clic_no_lee_dos_veces() -> None:
    store, seguir = ReactiveStore(), asyncio.Event()

    async def esperar(_payload: dict[str, Any]) -> dict[str, Any]:
        await seguir.wait()
        return await _bien({})

    supervisor = _Supervisor(esperar)
    tarea = asyncio.create_task(rr.run_diagnostico_crash(supervisor=supervisor, store=store, tab_id="t1"))
    await asyncio.sleep(0)
    assert rr.diagnostico_crash_de(store, "t1") == {"resultado": None}

    await asyncio.wait_for(rr.run_diagnostico_crash(supervisor=supervisor, store=store, tab_id="t1"), timeout=5)
    seguir.set()
    await tarea

    assert len(supervisor.pedidos) == 1
    assert rr.diagnostico_crash_de(store, "t1") == {"resultado": await _bien({})}


async def test_cada_pestana_ve_y_cierra_solo_lo_suyo() -> None:
    store, supervisor = ReactiveStore(), _Supervisor(_bien)
    for pestana in ("t1", "t2"):
        await rr.run_diagnostico_crash(supervisor=supervisor, store=store, tab_id=pestana)
    assert rr.diagnostico_crash_de(store, "t1") is not None

    rr.limpiar_diagnostico_crash(store, "t1")

    assert rr.diagnostico_crash_de(store, "t1") is None
    assert rr.diagnostico_crash_de(store, "t2") is not None
    assert rr.diagnostico_crash_de(store, None) is None


@pytest.mark.parametrize("respuesta", [RuntimeError("x"), "no es un dict", {"status": "error", "reason": "Algo"}])
async def test_si_falla_lo_cuenta_en_la_tarjeta(monkeypatch: pytest.MonkeyPatch, respuesta: Any) -> None:
    async def fallar(_payload: dict[str, Any]) -> Any:
        if isinstance(respuesta, Exception):
            raise respuesta
        return respuesta

    store = ReactiveStore()
    await rr.run_diagnostico_crash(supervisor=_Supervisor(fallar), store=store, tab_id="t1")

    textos = _textos(monkeypatch, rr.diagnostico_crash_de(store, "t1"))
    assert any(
        texto.startswith("No se pudo hacer el diagnóstico. ") and texto != "No se pudo hacer el diagnóstico. "
        for texto in textos
    )


async def test_si_se_cancela_la_tarjeta_no_queda_mirando() -> None:
    store = ReactiveStore()

    async def nunca(_payload: dict[str, Any]) -> None:
        await asyncio.Event().wait()

    tarea = asyncio.create_task(rr.run_diagnostico_crash(supervisor=_Supervisor(nunca), store=store, tab_id="t1"))
    await asyncio.sleep(0)
    tarea.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await tarea

    assert rr.diagnostico_crash_de(store, "t1") is None


@pytest.mark.parametrize(("supervisor", "tab_id"), [(None, "t1"), (_Supervisor(_bien), None)])
async def test_sin_daemon_o_sin_pestana_avisa(supervisor: Any, tab_id: str | None) -> None:
    store = ReactiveStore()

    await rr.run_diagnostico_crash(supervisor=supervisor, store=store, tab_id=tab_id)

    assert store.get(rr.STORE_KEY_RITUAL_FEEDBACK)["text"]
    assert not store.get(rr.STORE_KEY_DIAGNOSTICO_CRASH)


# --- Lo que se ve ----------------------------------------------------------------------------------------------------


@contextlib.contextmanager
def _pagina(monkeypatch: pytest.MonkeyPatch) -> Iterator[Client]:
    monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
    with Client(ui.page("/panel"), request=None) as cliente:
        yield cliente
    cliente.delete()


def _dibujado(cliente: Client) -> list[str]:
    return [e.text for e in cliente.elements.values() if isinstance(e, ui.label | ui.button)]


def _textos(monkeypatch: pytest.MonkeyPatch, entrada: dict[str, Any] | None) -> list[str]:
    with _pagina(monkeypatch) as cliente:
        crear_informe_de_crash(entrada, on_diagnosticar=lambda _id: None, on_cerrar=lambda: None)
        return _dibujado(cliente)


async def _informe(caso: _Caso, **payload: Any) -> dict[str, Any]:
    """El de verdad: del crash log en el disco hasta la entrada de la tarjeta."""
    estrategia = DiagnosticarCrashStrategy(rutas=_rutas(caso), default_profile_getter=lambda: "Default")
    store = ReactiveStore()
    await rr.run_diagnostico_crash(
        payload.get("crash_id"), supervisor=_Supervisor(estrategia.execute), store=store, tab_id="t1"
    )
    entrada = rr.diagnostico_crash_de(store, "t1")
    assert entrada is not None
    return entrada


async def test_antes_de_mirar_ofrece_averiguarlo(monkeypatch: pytest.MonkeyPatch) -> None:
    textos = _textos(monkeypatch, None)

    assert "¿POR QUÉ SE CERRÓ SKYRIM?" in textos
    assert "Averiguar" in textos
    assert "Cerrar informe" not in textos


async def test_dice_que_paso_que_tan_seguro_es_y_que_probar(caso: _Caso, monkeypatch: pytest.MonkeyPatch) -> None:
    caso.crash()
    entrada = await _informe(caso)

    textos = _textos(monkeypatch, entrada)

    assert f"Crash del {_CUANDO:%d/%m/%Y %H:%M}" in textos
    assert entrada["resultado"]["resumen"] in textos
    assert "Es lo más probable." in textos
    assert any(texto.startswith("1. Desactivá «Ejemplo HUD»") for texto in textos)
    detalle = textos.index("Ver detalle técnico")
    assert all(textos.index(t) > detalle for t in textos if t.startswith(("Archivo:", "Error:", "Falló en:")))


async def test_los_crashes_anteriores_se_pueden_abrir(caso: _Caso, monkeypatch: pytest.MonkeyPatch) -> None:
    caso.crash()
    entrada = await _informe(caso)
    entrada["resultado"]["otros_crashes"] = [{"id": "b" * 12, "fecha": "2026-02-26T09:05:00", "donde": None}]
    pedidos: list[str | None] = []

    with _pagina(monkeypatch) as cliente:
        crear_informe_de_crash(entrada, on_diagnosticar=pedidos.append, on_cerrar=lambda: None)
        [boton] = [e for e in cliente.elements.values() if isinstance(e, ui.button) and e.text == "26/02/2026 09:05"]
        for oyente in boton._event_listeners.values():
            oyente.handler(None)

    assert pedidos == ["b" * 12]


async def test_cada_estado_del_diagnostico_se_puede_dibujar(caso: _Caso, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sin crash logs, sin instalación y con el log dañado no hay ``crash``, ``causa`` o ``sospechosos``."""
    sin_logs = await _informe(caso)
    caso.guardar(caso.skse / "crash-2026-02-27-12-07-45.log", "", _CUANDO)
    vacio = await _informe(caso)

    for entrada in (sin_logs, vacio, await _informe(caso, crash_id="../x")):
        assert "Volver a mirar" in _textos(monkeypatch, entrada)


async def test_un_mod_con_html_en_el_nombre_se_lee_como_texto(caso: _Caso, monkeypatch: pytest.MonkeyPatch) -> None:
    caso.crash()
    entrada = await _informe(caso)
    entrada["resultado"]["resumen"] = "<img src=x onerror=alert(1)>"

    with _pagina(monkeypatch) as cliente:
        crear_informe_de_crash(entrada, on_diagnosticar=lambda _id: None, on_cerrar=lambda: None)
        assert not [e for e in cliente.elements.values() if isinstance(e, ui.html | ui.markdown)]
        assert "<img src=x onerror=alert(1)>" in _dibujado(cliente)


async def test_la_tarjeta_del_panel_muestra_la_entrada_de_su_pestana(monkeypatch: pytest.MonkeyPatch) -> None:
    pedidos: list[str | None] = []
    monkeypatch.setattr(fd, "current_tab_id", lambda: "t1")
    await rr.run_diagnostico_crash(supervisor=_Supervisor(_bien), store=get_store(), tab_id="t1")

    with _pagina(monkeypatch) as cliente:
        fd._informe_de_crash({"on_crash_diagnosticar": pedidos.append})
        assert "Listo." in _dibujado(cliente)
        [cerrar] = [e for e in cliente.elements.values() if isinstance(e, ui.button) and e.text == "Cerrar informe"]
        for oyente in cerrar._event_listeners.values():
            oyente.handler(None)

    assert rr.diagnostico_crash_de(get_store(), "t1") is None


async def test_despues_de_recargar_la_pagina_el_informe_vuelve_solo(monkeypatch: pytest.MonkeyPatch) -> None:
    """El primer dibujo no sabe qué pestaña es: recién lo sabe cuando el navegador se conecta."""
    supervisor = _Supervisor(_bien)
    await rr.run_diagnostico_crash(supervisor=supervisor, store=get_store(), tab_id="t1")
    monkeypatch.setattr(fd, "current_tab_id", lambda: None)

    with _pagina(monkeypatch) as cliente:
        fd._informe_de_crash({})
        assert "Listo." not in _dibujado(cliente)
        monkeypatch.setattr(fd, "current_tab_id", lambda: "t1")
        fd._refrescar_al_conectar()
        await asyncio.sleep(0.05)  # NiceGUI redibuja en segundo plano
        assert "Listo." in _dibujado(cliente)

    assert len(supervisor.pedidos) == 1


def test_el_panel_la_dibuja_y_se_entera_de_los_cambios() -> None:
    gui = pathlib.Path(fd.__file__).resolve().parent.parent
    assert "_informe_de_crash(callbacks)" in (gui / "views" / "forge_dashboard.py").read_text(encoding="utf-8")
    pagina = (gui / "sky_claw_gui.py").read_text(encoding="utf-8")
    assert "store.subscribe(STORE_KEY_DIAGNOSTICO_CRASH, _informe_de_crash.refresh)" in pagina
    assert 'callbacks["on_crash_diagnosticar"]' in pagina
