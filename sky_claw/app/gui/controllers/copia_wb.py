"""Preparación local de una copia. La autorización no ejecuta un ritual."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Protocol

from sky_claw.app.gui.controllers.ritual_runner import (
    soltar_single_flight_de_rituales,
    tomar_single_flight_de_rituales,
)
from sky_claw.local.mo2.wb315_transaction import fenced_io

if TYPE_CHECKING:
    from collections.abc import Callable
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


def _lanzador_por_defecto(raiz: Path, wait_pid: int) -> int:
    from sky_claw.local.mo2.wb315_sesion import lanzar_sesion_aislada

    return lanzar_sesion_aislada(raiz, wait_pid=wait_pid)


class Preparacion:
    """Una instancia por diálogo. El plan nunca llega del navegador ni del store compartido."""

    def __init__(
        self,
        tab_id: str | None,
        store: ReactiveStore,
        puerto: _Puerto | None = None,
        *,
        cerrar: Callable[[], bool | None] | None = None,
        lanzador: Callable[[Path, int], int] | None = None,
        puede_cerrar: Callable[[], str | None] | None = None,
    ) -> None:
        if puerto is None:
            from sky_claw.local.mo2 import wb315_preparacion

            puerto = wb315_preparacion
        self._puerto: _Puerto = puerto
        self._tab_id = tab_id
        self._store = store
        self._cerrar = cerrar
        self._puede_cerrar = puede_cerrar
        self._lanzador = lanzador if lanzador is not None else _lanzador_por_defecto
        self._plan: Plan | None = None
        self._copia_preparada: Path | None = None
        self._revision = 0

    @property
    def destinos(self) -> tuple[str, ...]:
        fn = getattr(self._puerto, "destinos", None)
        if callable(fn):
            return tuple(fn())
        return self._puerto.DESTINOS

    def cancelar(self) -> None:
        self._plan = None
        self._revision += 1

    def _comprobar(self, tab_id: str | None) -> None:
        if not tab_id or not tab_id.strip() or tab_id != self._tab_id or not self._puerto.disponible():
            raise ValueError("Se requiere la ventana de origen y un entorno de copias habilitado.")

    def _origenes(self, tab_id: str | None) -> tuple[str, ...]:
        self._comprobar(tab_id)
        return self._puerto.origenes()

    async def origenes(self, tab_id: str | None) -> tuple[str, ...]:
        self.cancelar()
        return await fenced_io(self._origenes, tab_id)

    def _destinos(self, tab_id: str | None) -> tuple[str, ...]:
        self._comprobar(tab_id)
        return self.destinos

    async def destinos_disponibles(self, tab_id: str | None) -> tuple[str, ...]:
        self.cancelar()
        return await fenced_io(self._destinos, tab_id)

    def _perfiles(self, tab_id: str | None, origen: str) -> tuple[str, ...]:
        if origen not in self._origenes(tab_id):
            raise ValueError("El origen ya no está disponible.")
        return self._puerto.perfiles(origen)

    async def perfiles(self, tab_id: str | None, origen: str) -> tuple[str, ...]:
        self.cancelar()
        return await fenced_io(self._perfiles, tab_id, origen)

    def _registrar_biblioteca(self, tab_id: str | None, nombre: str, ruta: str) -> str:
        self._comprobar(tab_id)
        fn = getattr(self._puerto, "registrar_biblioteca", None)
        if not callable(fn):
            raise ValueError("Este entorno no permite registrar bibliotecas.")
        return str(fn(nombre, ruta))

    async def registrar_biblioteca(self, tab_id: str | None, nombre: str, ruta: str) -> str:
        self.cancelar()
        return await fenced_io(self._registrar_biblioteca, tab_id, nombre, ruta)

    def _registrar_destino(self, tab_id: str | None, nombre: str, ruta: str) -> str:
        self._comprobar(tab_id)
        fn = getattr(self._puerto, "registrar_destino", None)
        if not callable(fn):
            raise ValueError("Este entorno no permite registrar destinos.")
        return str(fn(nombre, ruta))

    async def registrar_destino(self, tab_id: str | None, nombre: str, ruta: str) -> str:
        self.cancelar()
        return await fenced_io(self._registrar_destino, tab_id, nombre, ruta)

    async def revisar(self, tab_id: str | None, origen: str, perfil: str, destino: str) -> Plan:
        self.cancelar()
        self._copia_preparada = None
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
            self._copia_preparada = raiz
            return raiz
        finally:
            soltar_single_flight_de_rituales(self._store)

    async def abrir_sesion(self, tab_id: str | None, raiz: Path) -> int:
        self._comprobar(tab_id)
        if self._copia_preparada is None or raiz != self._copia_preparada:
            raise ValueError("Solo podés abrir la sesión de la copia recién preparada.")
        if self._cerrar is None:
            raise ValueError("No está disponible el cierre limpio de esta sesión.")
        if not tomar_single_flight_de_rituales(self._store, "traspaso_copia_wb"):
            raise ValueError("Hay un ritual en curso. Esperá a que termine antes de abrir la sesión de la copia.")
        try:
            motivo = self._puede_cerrar() if self._puede_cerrar is not None else None
            if motivo:
                raise ValueError(f"No se puede abrir la sesión de la copia mientras hay {motivo} en curso.")
            self._comprobar(tab_id)
            pid = await fenced_io(self._lanzador, raiz, os.getpid())
        finally:
            soltar_single_flight_de_rituales(self._store)
        admitido = self._cerrar()
        if admitido is False:
            raise ValueError("No se pudo cerrar la sesión actual porque hay otra operación en curso.")
        return pid
