"""Contrato mínimo para cerrar procesos locales y delegar el cierre al backend.

Módulo sin dependencias del daemon. El worker también importa este contrato.
"""

from __future__ import annotations

from typing import Protocol, TypeGuard


class ProcesoParaCierre(Protocol):
    """Operaciones comunes a los hijos locales y a los adaptadores de procesos."""

    @property
    def pid(self) -> int: ...

    @property
    def returncode(self) -> int | None: ...

    def kill(self) -> None: ...

    async def wait(self) -> int: ...


class _CierreDelegado(Protocol):
    """Sólo el adaptador administrado ofrece cancelación asíncrona por este canal."""

    async def terminate(self) -> None: ...


def cierre_delegado(proc: object) -> TypeGuard[_CierreDelegado]:
    """La marca explícita del backend se consulta antes que cualquier estado local."""
    return getattr(proc, "backend_managed", False) is True
