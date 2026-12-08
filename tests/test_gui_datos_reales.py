"""Rig MVP 2026-12-07: la GUI no inventa datos ni rompe al avisar (P13, P15a).

P13: el EventBus despacha los callbacks con ``call_soon_threadsafe``, fuera de cualquier slot de NiceGUI. Los handlers de
``ReactiveState`` que llamaban a ``ui.notify`` lanzaban ``RuntimeError`` en cada evento. El ancla enumera TODAS las
suscripciones reales (no una lista escrita a mano) y ejecuta cada handler sin slot: un handler nuevo que avise mal rompe
el test.

P15a: con la DB vacía la GUI sembraba mods de ejemplo en la DB y mostraba una maqueta como si fueran reales.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from sky_claw.app.gui import sky_claw_gui
from sky_claw.app.gui.gui_event_adapter import EventType, SkyClawEvent
from sky_claw.app.gui.sky_claw_gui import ReactiveState

RAIZ = Path(__file__).resolve().parents[1]
GUI = RAIZ / "sky_claw" / "app" / "gui" / "sky_claw_gui.py"


class _BusQueAnota:
    def __init__(self) -> None:
        self.suscripciones: list[tuple[EventType, Any]] = []

    def subscribe(self, tipo: EventType, callback: Any) -> None:
        self.suscripciones.append((tipo, callback))


class _StoreEnMemoria:
    def __init__(self) -> None:
        self._datos: dict[str, Any] = {}

    def get(self, clave: str, default: Any = None) -> Any:
        return self._datos.get(clave, default)

    def set(self, clave: str, valor: Any) -> None:
        self._datos[clave] = valor


def _estado() -> tuple[ReactiveState, _BusQueAnota]:
    bus = _BusQueAnota()
    estado = ReactiveState(app_state=MagicMock(), event_bus_instance=bus, store=_StoreEnMemoria())  # type: ignore[arg-type]
    return estado, bus


_DATOS = {"name": "Mod X", "description": "choque", "response": "hola", "is_thinking": True, "section": "Mods"}


def test_las_suscripciones_de_reactive_state_estan_congeladas() -> None:
    """Igualdad literal: un handler nuevo obliga a pasar por el test de ejecución sin slot."""
    _, bus = _estado()
    assert {(tipo, cb.__name__) for tipo, cb in bus.suscripciones} == {
        (EventType.MOD_ADDED, "handle_mod_added"),
        (EventType.CONFLICT_DETECTED, "handle_conflict_detected"),
        (EventType.LLM_RESPONSE, "_handle_llm_notification"),
        (EventType.AGENT_STATUS_CHANGE, "_handle_agent_status"),
        (EventType.NAVIGATION_REQUESTED, "_handle_navigation_requested"),
        (EventType.MOD_SELECTED, "_handle_mod_selected"),
    }


def _notify_como_en_produccion(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """``ui.notify`` con la app ya arrancada: sin slot lanza RuntimeError (``nicegui.context.Context.slot``).

    En los tests la app no arrancó y NiceGUI fabrica un cliente de mentira (``script_mode``) en vez de lanzar; usar el
    ``ui.notify`` real acá no probaría nada y además dejaría ``script_mode`` activado para el resto de la suite.
    """
    entregados: list[tuple[str, str]] = []

    def _notify(mensaje: str, *, type: str = "info") -> None:
        raise RuntimeError("The current slot cannot be determined because the slot stack for this task is empty.")

    import nicegui

    monkeypatch.setattr(sky_claw_gui.ui, "notify", _notify)
    monkeypatch.setattr(nicegui.Client, "instances", {})
    return entregados


async def test_cada_handler_suscrito_corre_sin_slot_de_nicegui(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ningún handler suscrito deja escapar el RuntimeError de un aviso sin slot."""
    estado, bus = _estado()
    _notify_como_en_produccion(monkeypatch)

    async def _sin_db() -> None:
        return None

    monkeypatch.setattr(estado, "refresh_conflicts", _sin_db)
    assert bus.suscripciones
    for tipo, callback in bus.suscripciones:
        callback(SkyClawEvent(type=tipo, data=dict(_DATOS)))  # no debe lanzar


def test_sin_slot_el_aviso_va_a_cada_cliente_conectado(monkeypatch: pytest.MonkeyPatch) -> None:
    llamadas: list[tuple[str, str]] = []
    dentro: list[bool] = []

    def _notify(mensaje: str, *, type: str = "info") -> None:
        if not dentro:
            raise RuntimeError("The current slot cannot be determined")
        llamadas.append((mensaje, type))

    class _Cliente:
        def __init__(self, conectado: bool, roto: bool = False) -> None:
            self.has_socket_connection = conectado
            self._roto = roto

        def __enter__(self) -> None:
            if self._roto:
                raise RuntimeError("cliente caído")
            dentro.append(True)

        def __exit__(self, *exc: object) -> None:
            dentro.pop()

    import nicegui

    # Review #1140: reconnect solapado — tab_id ya es None (has_socket_connection False) pero hay un socket vivo.
    solapado = _Cliente(False)
    solapado._num_connections = {"socket-nuevo": 1}  # type: ignore[attr-defined]
    clientes = {"a": _Cliente(True, roto=True), "b": _Cliente(False), "c": _Cliente(True), "d": solapado}
    monkeypatch.setattr(sky_claw_gui.ui, "notify", _notify)
    monkeypatch.setattr(nicegui.Client, "instances", clientes)

    sky_claw_gui.avisar_a_los_clientes("Mod listo", type="positive")

    # El cliente roto no corta a los demás; el desconectado no recibe nada; el del reconnect solapado sí.
    assert llamadas == [("Mod listo", "positive"), ("Mod listo", "positive")]


def test_avisos_y_watchdog_comparten_la_definicion_de_socket_vivo() -> None:
    """Una sola definición de «socket vivo»: el watchdog de cierre y los avisos sin slot no pueden divergir."""
    from sky_claw.app.gui import _bootloader

    arbol = ast.parse(inspect.getsource(_bootloader.contar_clientes_con_socket_vivo))
    llamadas = {n.func.attr for n in ast.walk(arbol) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert "cliente_con_socket_vivo" in llamadas
    arbol = ast.parse(inspect.getsource(sky_claw_gui.avisar_a_los_clientes))
    nombres = {n.func.id for n in ast.walk(arbol) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert "cliente_con_socket_vivo" in nombres


def test_el_aviso_de_respuesta_del_llm_ya_no_es_un_toast(monkeypatch: pytest.MonkeyPatch) -> None:
    estado, _ = _estado()
    avisos: list[str] = []
    monkeypatch.setattr(sky_claw_gui, "avisar_a_los_clientes", lambda m, **_: avisos.append(m))
    estado._handle_llm_notification(SkyClawEvent(type=EventType.LLM_RESPONSE, data={"response": "hola"}))
    assert avisos == []


def test_la_gui_no_escribe_mods_de_ejemplo_en_la_db() -> None:
    """Ningún ``add_mod`` en el módulo de la GUI: la DB solo se llena con datos reales."""
    arbol = ast.parse(GUI.read_text(encoding="utf-8"))
    llamadas = [
        n.lineno
        for n in ast.walk(arbol)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "add_mod"
    ]
    assert llamadas == []


def test_sin_datos_la_lista_de_mods_queda_vacia_sin_maqueta() -> None:
    fuente = inspect.getsource(sky_claw_gui)
    for nombre_de_ejemplo in ("Skyrim 202X", "Immersive Armors", "Lux Via", "Ordinator"):
        assert nombre_de_ejemplo not in fuente
