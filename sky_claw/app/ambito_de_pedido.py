"""Identidad interna de un pedido, heredada por las tareas de segundo plano.

No se acepta un identificador del modelo ni se agrega a los argumentos de una
herramienta. Un trabajo iniciado desde chat hereda el turno completo. Para la
API directa del gestor, el pedido comienza al admitir un trabajo nuevo.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar

_pedido: ContextVar[str | None] = ContextVar("pedido_de_herramientas", default=None)


def pedido_actual() -> str | None:
    return _pedido.get()


@asynccontextmanager
async def ambito_de_pedido() -> AsyncIterator[None]:
    """Conserva la identidad del pedido exterior incluso si un trabajo termina antes del siguiente."""
    if pedido_actual() is not None:
        yield
        return
    token = _pedido.set(uuid.uuid4().hex)
    try:
        yield
    finally:
        _pedido.reset(token)
