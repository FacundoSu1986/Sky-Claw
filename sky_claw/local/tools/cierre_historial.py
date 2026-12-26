"""Commit del journal de una corrida que ya terminó bien (H-3).

El journal es el historial de Sky-Claw. Cuando la herramienta terminó y sus cambios están en disco, un commit que
falla no deshace nada: la transacción queda ``PENDING`` y ``sweep_stale_pending`` la marca más adelante como
``ROLLED_BACK``, así que el historial termina diciendo que se deshizo algo que sigue aplicado. Tampoco puede volverse
un fallo: el operador repetiría una corrida que salió bien.

**Propiedad:** *una corrida exitosa nunca calla que el historial no la registró*. Se reintenta una vez (una base
ocupada se libera sola) y, si vuelve a fallar, el servicio sigue devolviendo ``success=True`` con ``message=""`` y
agrega el texto de :data:`AVISO_HISTORIAL` bajo ``aviso_historial``.

Quién lo usa y qué commits quedan afuera, con su motivo, lo congela ``tests/test_commit_de_historial.py``.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from sky_claw.app.db.journal import TransactionStatus

if TYPE_CHECKING:
    from sky_claw.app.db.journal import OperationJournal

logger = logging.getLogger(__name__)

#: Lo que lee el operador: qué pasó, qué puede ver después y qué hacer.
AVISO_HISTORIAL = (
    "Terminó bien, pero Sky-Claw no pudo anotarlo en su historial: más adelante puede figurar como deshecho "
    "aunque siga aplicado. Si se repite, revisá que haya espacio libre en el disco."
)

#: Una base ocupada suele liberarse enseguida; más espera sólo demora el resultado.
PAUSA_ANTES_DE_REINTENTAR_S = 0.5


async def commitear_o_avisar(
    journal: OperationJournal,
    tx_id: int,
    *,
    herramienta: str,
    commit: Callable[[], Awaitable[object]] | None = None,
) -> str | None:
    """Confirma ``tx_id`` con un reintento. ``None`` si quedó confirmada; si no, el aviso para el resultado.

    Se llama con la corrida ya terminada y sus cambios confirmados en disco. No lanza por un fallo del journal; una
    cancelación sí propaga y la resuelve el caller, igual que antes.

    Args:
        journal: el journal REAL, donde se confirma y se consulta el estado.
        tx_id: transacción a confirmar.
        herramienta: nombre para el log.
        commit: cómo confirmar cuando no es ``journal.commit_transaction(tx_id)``: el commit diferido del sandbox o el
            cierre de un handoff de DynDOLOD. Se llama hasta dos veces.
    """
    confirmar: Callable[[], Awaitable[object]] = (
        commit if commit is not None else functools.partial(journal.commit_transaction, tx_id)
    )
    try:
        await confirmar()
        return None
    except Exception:  # noqa: BLE001 — la corrida ya terminó: un fallo del journal no puede volverla un error
        logger.warning(
            "%s: falló el commit de la transacción %d del journal; se reintenta una vez",
            herramienta,
            tx_id,
            exc_info=True,
            extra={"tx_id": tx_id},
        )
    await asyncio.sleep(PAUSA_ANTES_DE_REINTENTAR_S)
    try:
        await confirmar()
        return None
    except Exception:  # noqa: BLE001 — ídem
        # El primer intento pudo haber entrado antes de fallar: ahí el segundo dice «not pending».
        if await _ya_confirmada(journal, tx_id):
            return None
        logger.error(
            "%s: la transacción %d del journal no se pudo confirmar en dos intentos; la corrida terminó bien y sus "
            "cambios siguen aplicados, pero la transacción queda PENDING",
            herramienta,
            tx_id,
            exc_info=True,
            extra={"tx_id": tx_id},
        )
    return AVISO_HISTORIAL


async def _ya_confirmada(journal: OperationJournal, tx_id: int) -> bool:
    try:
        tx = await journal.get_transaction(tx_id)
    except Exception:  # noqa: BLE001 — sin poder leer el estado no se afirma que quedó registrada
        logger.warning("No se pudo leer el estado de la transacción %d del journal", tx_id, exc_info=True)
        return False
    return tx is not None and tx.status is TransactionStatus.COMMITTED
