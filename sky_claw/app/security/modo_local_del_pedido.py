"""«Modo local» del turno de chat en curso: el operador escribió desde la GUI de su PC con el toggle prendido.

**La propiedad.** Solo el turno de chat que llega por ``/ws/ui`` (el chat de la GUI: socket autenticado y
atado a ``127.0.0.1``) con ``modo_local`` en ``True`` lo ve armado. Telegram, ``/api/chat`` y la CLI corren
en otras tasks y ven el default ``False``, aunque la ventana de la GUI tenga «Modo local» prendido. Por eso
es un ContextVar y no un flag del store: un flag global auto-aprobaría el pedido concurrente de Telegram
(el mismo defecto que M-9 corrigió para los Rituales).

Quien lo consume hoy es la aprobación de LOOT, Pandora y BodySlide del agente
(``sky_claw.app.agent.tools.aprobacion_corridas``). Vive en ``security`` para que ``/ws/ui`` lo arme sin
importar la capa del agente.
"""

from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Iterator

_pedido_local_con_modo_local: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "pedido_local_con_modo_local", default=False
)


@contextlib.contextmanager
def modo_local_del_pedido(activo: object) -> Iterator[None]:
    """Arma «Modo local» para el turno de chat en curso y lo desarma al salir.

    Solo el booleano ``True`` lo arma: cualquier otro valor (ausente, string, número) deja el pedido
    preguntando (fail-closed). Las tasks que el turno crea adentro heredan el valor (``create_task``
    copia el contexto), así que el trabajo de BodySlide que lanza ese turno también lo ve.
    """
    token = _pedido_local_con_modo_local.set(activo is True)
    try:
        yield
    finally:
        _pedido_local_con_modo_local.reset(token)


def pedido_local_con_modo_local() -> bool:
    """True si el turno actual es un pedido del chat de la GUI con «Modo local» prendido."""
    return _pedido_local_con_modo_local.get()


__all__ = ["modo_local_del_pedido", "pedido_local_con_modo_local"]
