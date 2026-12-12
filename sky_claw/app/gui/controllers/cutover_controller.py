"""«Habilitar orden de carga» desde la GUI (rig MVP 2026-12-07, P11).

Un usuario nuevo no tiene la autoridad durable de load-order y «Ordenar Mods» devuelve
``cutover_requerido``. La GUI no provisiona nada por su cuenta: llama a la MISMA primitiva que el modo
``--mode load-order-cutover --cutover-action provision`` (:func:`provisionar_cutover`), con la evidencia
que el operador escribió en el modal de confirmación. Ancla:
``tests/test_load_order_cutover.py::test_las_dos_superficies_provisionan_con_la_misma_primitiva``.

No importa NiceGUI para poder testearse en unidad.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from sky_claw.app.db.load_order_coordination import (
    CutoverIndeterminadoError,
    DiagnosticoCutover,
    EstadoCutover,
    EstadoReserva,
    ReservaNoRecuperableError,
    estado_reserva,
    provisionar_cutover,
    recuperar_reserva,
)
from sky_claw.app.gui.controllers.loot_resultado import clear_loot_result_owned
from sky_claw.app.gui.controllers.ritual_runner import (
    STORE_KEY_RITUAL_FEEDBACK,
    soltar_single_flight_de_rituales,
    tomar_single_flight_de_rituales,
)

if TYPE_CHECKING:
    import pathlib

    from sky_claw.app.gui.state.reactive_store import ReactiveStore

logger = logging.getLogger(__name__)

MENSAJE_HABILITADO = "Orden de carga habilitado. Ya podés usar «Ordenar Mods»."
MENSAJE_FALTA_EVIDENCIA = "Escribí qué verificaste antes de habilitar el orden de carga."
MENSAJE_EN_CURSO = "Ya se está habilitando el orden de carga; esperá el resultado."
MENSAJE_RITUAL_EN_CURSO = "Hay un ritual en curso; esperá a que termine para habilitar el orden de carga."
MENSAJE_SIN_RESERVA = "El orden de carga ya no está reservado. Podés volver a usar «Ordenar Mods»."
MENSAJE_RECUPERADO = "Orden de carga recuperado. Ya podés volver a usar «Ordenar Mods»."
MENSAJE_RECUPERAR_SIN_EVIDENCIA = "Escribí qué verificaste antes de recuperar el orden de carga."
MENSAJE_RECUPERAR_RITUAL_EN_CURSO = "Hay un ritual en curso; esperá a que termine para recuperar el orden de carga."

#: Clave con la que el aprovisionamiento toma el single-flight de los rituales (``ritual_en_curso`` la publica).
TOOL_KEY_CUTOVER = "load_order_cutover"

# Single-flight de proceso: un doble clic en «Habilitar» (o dos pestañas) no corre dos provisiones a la vez. Sin esto la
# segunda podía leer la autoridad a medio crear y mostrar un error después del éxito. La GUI corre en un único event
# loop, así que comprobar y marcar antes del primer ``await`` es atómico.
_EN_CURSO: set[str] = set()
_CLAVE_EN_CURSO = "cutover"


async def habilitar_orden_de_carga(
    evidencia: str,
    *,
    store: ReactiveStore,
    tab_id: str | None,
    state_root: pathlib.Path | None = None,
) -> DiagnosticoCutover | None:
    """Habilita la autoridad de load-order con la evidencia del operador y lo cuenta en el feedback.

    Devuelve el diagnóstico final si quedó habilitada, o ``None`` si no se habilitó (sin evidencia, estado
    previo a revisar o error). Con éxito limpia el resultado de LOOT de esta pestaña: el botón deja de tener
    sentido y el operador vuelve a «Ordenar Mods».
    """
    texto = (evidencia or "").strip()
    if not texto:
        store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_FALTA_EVIDENCIA, "type": "warning"})
        return None
    if _CLAVE_EN_CURSO in _EN_CURSO:
        store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_EN_CURSO, "type": "warning"})
        return None
    # Review #1133: el aprovisionamiento comparte el single-flight de los rituales. Mientras se habilita no arranca un
    # LOOT (que publicaría un resultado que el éxito de acá borraría) ni otro ritual (cuyo feedback se pisaría); y un
    # ritual en curso impide habilitar, porque los dos tocan la misma autoridad de load-order.
    if not tomar_single_flight_de_rituales(store, TOOL_KEY_CUTOVER):
        store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_RITUAL_EN_CURSO, "type": "warning"})
        return None
    _EN_CURSO.add(_CLAVE_EN_CURSO)
    try:
        return await _habilitar(texto, store=store, tab_id=tab_id, state_root=state_root)
    finally:
        _EN_CURSO.discard(_CLAVE_EN_CURSO)
        soltar_single_flight_de_rituales(store)


async def _habilitar(
    texto: str,
    *,
    store: ReactiveStore,
    tab_id: str | None,
    state_root: pathlib.Path | None,
) -> DiagnosticoCutover | None:
    try:
        diagnostico = await provisionar_cutover(texto, state_root=state_root)
    except CutoverIndeterminadoError as exc:
        store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": f"No se habilitó el orden de carga. {exc}", "type": "negative"})
        return None
    except Exception as exc:
        logger.exception("No se pudo habilitar el orden de carga desde la GUI")
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": f"No se pudo habilitar el orden de carga: {exc}", "type": "negative"},
        )
        return None
    if diagnostico.estado is not EstadoCutover.PROVISIONADO:
        # La primitiva sólo devuelve PROVISIONADO; si algún día cambia, la GUI no lo cuenta como éxito.
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": f"El orden de carga quedó en estado {diagnostico.estado.value}.", "type": "negative"},
        )
        return None
    clear_loot_result_owned(store, tab_id)
    store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_HABILITADO, "type": "positive"})
    return diagnostico


async def leer_reserva_pendiente(
    *,
    store: ReactiveStore,
    tab_id: str | None,
    state_root: pathlib.Path | None = None,
) -> str | None:
    """Token de la reserva pendiente al ABRIR el modal de recuperación (review #1152).

    El modal lo guarda y lo devuelve al confirmar: si la reserva cambió entretanto por otra, la primitiva la rechaza
    por token. Si ya no hay reserva, lo dice y limpia el resultado viejo de LOOT. ``None`` = no abrir el modal.
    """
    try:
        actual = await estado_reserva(state_root=state_root)
    except Exception as exc:
        logger.exception("No se pudo leer la reserva de load-order desde la GUI")
        store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": f"No se pudo leer el orden de carga: {exc}", "type": "negative"})
        return None
    if actual.token is None:
        clear_loot_result_owned(store, tab_id)
        store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_SIN_RESERVA, "type": "positive"})
        return None
    return actual.token


async def recuperar_orden_de_carga(
    evidencia: str,
    token: str,
    *,
    store: ReactiveStore,
    tab_id: str | None,
    state_root: pathlib.Path | None = None,
) -> EstadoReserva | None:
    """Recupera la reserva de load-order pendiente con la evidencia del operador (rig MVP 10/12, P24).

    Misma primitiva que ``--mode load-order-cutover --cutover-action reservation-release``
    (:func:`recuperar_reserva`). *token* es el que el operador vio al abrir el modal (:func:`leer_reserva_pendiente`);
    la primitiva lo vuelve a exigir dentro de su transacción, junto con la ausencia de lease y de operaciones en vuelo. Toma el single-flight de los rituales:
    con un LOOT en curso no se recupera nada. Devuelve la reserva recuperada o ``None`` si no se tocó.
    """
    texto = (evidencia or "").strip()
    if not texto:
        store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_RECUPERAR_SIN_EVIDENCIA, "type": "warning"})
        return None
    if not token:
        # Sin el token que el operador vio, no hay a quién reconocer: no se recupera nada.
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": "No se recuperó el orden de carga: falta la reserva revisada.", "type": "negative"},
        )
        return None
    if not tomar_single_flight_de_rituales(store, TOOL_KEY_CUTOVER):
        store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_RECUPERAR_RITUAL_EN_CURSO, "type": "warning"})
        return None
    try:
        previo = await recuperar_reserva(token, texto, state_root=state_root)
    except (ReservaNoRecuperableError, ValueError) as exc:
        store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": f"No se recuperó el orden de carga. {exc}", "type": "negative"})
        return None
    except Exception as exc:
        logger.exception("No se pudo recuperar el orden de carga desde la GUI")
        store.set(
            STORE_KEY_RITUAL_FEEDBACK, {"text": f"No se pudo recuperar el orden de carga: {exc}", "type": "negative"}
        )
        return None
    finally:
        soltar_single_flight_de_rituales(store)
    clear_loot_result_owned(store, tab_id)
    store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_RECUPERADO, "type": "positive"})
    return previo
