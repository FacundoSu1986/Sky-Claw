"""Doble del gestor de candados que siempre concede, para los tests que prueban OTRA cosa de una tool.

Activar, instalar o quitar un mod exige el candado de ``mods/``
(``sky_claw/local/mo2/candado_de_mods.py``) y sin gestor falla cerrado: un test que no lo pase se queda
en el rechazo y no prueba lo que dice probar. La exclusión en sí la prueba ``tests/test_candado_de_mods.py``
con gestores reales.
"""

from __future__ import annotations

import math
from typing import Any

from sky_claw.app.db.locks import LockInfo


class GestorQueConcede:
    """Concede, renueva y libera cualquier candado."""

    async def acquire_lock(self, resource_id: str, agent_id: str, ttl: float | None = None) -> LockInfo:
        return LockInfo(resource_id=resource_id, agent_id=agent_id, acquired_at=1.0, expires_at=math.inf)

    async def renew_lock(self, *_args: Any, **_kwargs: Any) -> bool:
        return True

    async def release_lock(self, *_args: Any, **_kwargs: Any) -> bool:
        return True
