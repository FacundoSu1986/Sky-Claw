"""Cierre limpio de Sky-Claw desde la GUI (rig MVP 11/12, P21).

Con ``SKY_CLAW_GUI_NO_BROWSER=1`` (o con el navegador cerrado a mano) no había forma de cerrar el ``.exe`` sin
matarlo, y matarlo dejaba la cuarentena del broker huérfana. El botón «Cerrar Sky-Claw» pide el MISMO apagado que el
``ExitWatchdog`` (``app.shutdown``), que corre ``app.on_shutdown``: drena tareas, libera 8080/8765 y cierra DB/locks.

Un ritual en curso NO se corta: el drenado del apagado es acotado y cancela lo que sobra, y cortar un ritual a mitad
es justo lo que deja una reserva o una cuarentena pendientes. Mientras haya uno, el cierre se niega con un motivo.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from sky_claw.app.gui.controllers.ritual_runner import (
    STORE_KEY_RITUAL_FEEDBACK,
    ritual_en_curso,
    soltar_single_flight_de_rituales,
    tomar_single_flight_de_rituales,
)

if TYPE_CHECKING:
    from sky_claw.app.gui.state.reactive_store import ReactiveStore

logger = logging.getLogger(__name__)

MENSAJE_CIERRE_CON_RITUAL = (
    "No se cerró Sky-Claw: hay un ritual en curso{detalle}. Esperá a que termine y volvé a tocar «Cerrar Sky-Claw»."
)
MENSAJE_CIERRE_YA_EN_CURSO = "Sky-Claw ya se está cerrando. Esperá unos segundos."
MENSAJE_CERRANDO = "Cerrando Sky-Claw… Podés cerrar esta pestaña."


MENSAJE_CIERRE_CON_OPERACION = (
    "No se cerró Sky-Claw: hay {que} en curso (pedida desde la GUI o desde el agente). Esperá a que termine y volvé a "
    "tocar «Cerrar Sky-Claw»."
)


def pedir_cierre(
    *,
    store: ReactiveStore,
    apagar: Callable[[], None],
    operacion_en_curso: Callable[[], str | None] = lambda: None,
) -> bool:
    """Pide el apagado limpio, salvo con un ritual de la GUI u otra operación en curso. Devuelve si lo pidió.

    ``operacion_en_curso`` es la superficie hermana (agente LLM: Telegram, ``/api/chat``): sus corridas no toman el
    single-flight de la GUI, pero sí el lock del broker VFS o una mutación de load-order (``AppContext``).
    """
    # Sin ``await`` entre comprobar y apagar: en el único loop de la GUI es atómico. Además el cierre TOMA el
    # single-flight y no lo suelta: ningún ritual de la GUI puede arrancar mientras el apagado drena (review #1158).
    en_curso = ritual_en_curso(store)
    if en_curso is not None and en_curso.get("tool_key") == "cierre":
        store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_CIERRE_YA_EN_CURSO, "type": "warning"})
        return False
    if en_curso is not None or not tomar_single_flight_de_rituales(store, "cierre"):
        nombre = (en_curso or {}).get("tool_key") or ""
        detalle = f" («{nombre}»)" if nombre else ""
        store.set(
            STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_CIERRE_CON_RITUAL.format(detalle=detalle), "type": "warning"}
        )
        return False
    otra = operacion_en_curso()
    if otra:
        soltar_single_flight_de_rituales(store)
        store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_CIERRE_CON_OPERACION.format(que=otra), "type": "warning"})
        return False
    store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_CERRANDO, "type": "positive"})
    logger.info("Cierre pedido por el operador desde la GUI", extra={"event": "gui_cierre_operador"})
    try:
        apagar()
    except BaseException:
        # Si el pedido de apagado falla, la app sigue viva: devolverle los rituales.
        soltar_single_flight_de_rituales(store)
        raise
    return True
