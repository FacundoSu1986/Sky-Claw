"""Preparación local de una copia. La autorización no ejecuta un ritual."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from sky_claw.app.gui.controllers.ritual_runner import (
    soltar_single_flight_de_rituales,
    tomar_single_flight_de_rituales,
)
from sky_claw.local.mo2.wb315_transaction import fenced_io

if TYPE_CHECKING:
    from pathlib import Path

    from sky_claw.app.gui.state import ReactiveStore
    from sky_claw.local.mo2.wb315_preparacion import Plan


class _Puerto(Protocol):
    @property
    def DESTINOS(self) -> tuple[str, ...]: ...  # noqa: N802 — constante de solo lectura del módulo
    def disponible(self) -> bool: ...
    def origenes(self) -> tuple[str, ...]: ...
    def perfiles(self, origen: str) -> tuple[str, ...]: ...
    def prever(self, origen: str, perfil: str, destino: str) -> Plan: ...
    def preparar(self, plan: Plan) -> Path: ...


def copia_wb_disponible() -> bool:
    from sky_claw.local.mo2.wb315_preparacion import disponible

    return disponible()


class Preparacion:
    """Una instancia por diálogo. El plan nunca llega del navegador ni del store compartido."""

    def __init__(self, tab_id: str | None, store: ReactiveStore, puerto: _Puerto | None = None) -> None:
        if puerto is None:
            from sky_claw.local.mo2 import wb315_preparacion

            puerto = wb315_preparacion
        self._puerto: _Puerto = puerto
        self._tab_id = tab_id
        self._store = store
        self._plan: Plan | None = None
        self._revision = 0

    @property
    def destinos(self) -> tuple[str, ...]:
        return self._puerto.DESTINOS

    def cancelar(self) -> None:
        self._plan = None
        self._revision += 1

    def _comprobar(self, tab_id: str | None) -> None:
        if not tab_id or not tab_id.strip() or tab_id != self._tab_id or not self._puerto.disponible():
            raise ValueError("Se requiere la pestaña de origen y un entorno de copias habilitado.")

    def _origenes(self, tab_id: str | None) -> tuple[str, ...]:
        self._comprobar(tab_id)
        return self._puerto.origenes()

    async def origenes(self, tab_id: str | None) -> tuple[str, ...]:
        self.cancelar()
        return await fenced_io(self._origenes, tab_id)

    def _perfiles(self, tab_id: str | None, origen: str) -> tuple[str, ...]:
        if origen not in self._origenes(tab_id):
            raise ValueError("El origen ya no está disponible.")
        return self._puerto.perfiles(origen)

    async def perfiles(self, tab_id: str | None, origen: str) -> tuple[str, ...]:
        self.cancelar()
        return await fenced_io(self._perfiles, tab_id, origen)

    async def revisar(self, tab_id: str | None, origen: str, perfil: str, destino: str) -> Plan:
        self.cancelar()
        revision = self._revision
        if destino not in self.destinos or perfil not in await fenced_io(self._perfiles, tab_id, origen):
            raise ValueError("Seleccioná un perfil y un destino admitidos.")
        plan = await fenced_io(self._puerto.prever, origen, perfil, destino)
        if self._revision != revision or (plan.origen, plan.perfil, plan.destino) != (origen, perfil, destino):
            raise ValueError("Cambió la selección. Revisá la copia nuevamente.")
        self._plan = plan
        return plan

    async def aprobar(self, tab_id: str | None, plan: Plan) -> Path:
        pendiente = self._plan
        self.cancelar()
        if pendiente is None or pendiente is not plan or not tab_id or tab_id != self._tab_id:
            raise ValueError("Esta vista previa ya no permite preparar la copia.")
        if not tomar_single_flight_de_rituales(self._store, "preparar_copia_wb"):
            raise ValueError("Hay un ritual en curso. Esperá a que termine y volvé a revisar la copia.")
        try:
            await fenced_io(self._comprobar, tab_id)
            raiz = await fenced_io(self._puerto.preparar, pendiente)
            if raiz != pendiente.raiz:
                raise ValueError("No se pudo verificar el destino aprobado.")
            return raiz
        finally:
            soltar_single_flight_de_rituales(self._store)
