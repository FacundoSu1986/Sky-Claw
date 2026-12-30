"""Entrega de LOOT al MO2 original abierto de la sesión de lectura privada.

El cálculo de WB no refresca el organizador. Sólo la transacción de ordenamiento
puede hacerlo y únicamente si Qt aún ve la selección que leyó antes del sort.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wb315_externo as externo
from sky_claw.local.mo2 import wb315_transaction as tx
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_activa

if TYPE_CHECKING:
    from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Foto:
    rutas: tuple[str, ...]
    vista: str
    fijas: str
    disco: str


@dataclass(frozen=True, slots=True)
class OrdenAsentada:
    """La foto de llegada de LOOT. Sólo vale junto al commit y al informe del mismo sort."""

    tx_loot: int
    turno: int
    mo: Path
    juego: Path
    perfil: str
    foto: Foto
    job_id: str | None = None

    def coincide(self, tx_loot: int, turno: int, mo: Path, juego: Path, lectura: externo.Lectura) -> bool:
        return (
            (self.tx_loot, self.turno, self.mo, self.juego, self.perfil)
            == (tx_loot, turno, mo, juego, lectura.diagnostico.perfil)
            and self.foto.rutas == lectura.rutas
            and self.foto.vista == lectura.vista
            and self.foto.disco == lectura.disco
        )


def capturar(mo: Path, juego: Path, perfil: str) -> Foto:
    datos = externo.inventario_perfil(mo, juego, perfil)
    testigos = datos.huellas()
    # Sólo plugins.txt y loadorder.txt se reordenan. Conservar el resto,
    # incluidas las rutas de los ganadores y los conjuntos activos e inactivos.
    fijas = lab._pin_canonico(
        {
            **testigos,
            "seleccion": testigos["seleccion"]["skyrim.ccc"],
            "ganadores": datos.respuesta["archivos"],
            "activos": sorted(datos.orden.activos),
            "inactivos": sorted(datos.orden.inactivos),
        }
    )
    datos.comprobar_seleccion(juego)
    return Foto(
        tuple(e.ruta for _, e in sorted(datos.entradas.items())),
        vista_activa.huella(mo, juego, datos.respuesta),
        fijas,
        lab._pin_canonico(testigos),
    )


@dataclass(frozen=True, slots=True)
class Entrega:
    mo: Path
    juego: Path
    perfil: str
    turno: int
    inicial: Foto

    async def asentar(self, broker: VfsExecutionBroker, job_id: str, *, tx_loot: int | None = None) -> bool:
        async with broker.prestamo_etapa6(construir=False):
            broker.orden_lectura_wb315 = None
            broker.exigir_vista_vigente_wb315(self.turno)
            final = await tx.fenced_io(capturar, self.mo, self.juego, self.perfil)
            if final.fijas != self.inicial.fijas or final.rutas != self.inicial.rutas:
                raise ValueError("Cambiaron los archivos, el perfil o la activación durante LOOT.")
            rutas = list(final.rutas)
            turno, actual = await broker.consultar_vista_wb315(self.mo, self.perfil, rutas)
            if turno != self.turno or actual not in (self.inicial.vista, final.vista):
                raise ValueError("La sesión o la selección de MO2 cambió por fuera del ordenamiento.")
            recargar = actual != final.vista
            if recargar:
                logger.info("MO2 conserva el orden anterior a LOOT. Se solicita la recarga sin guardarlo.")
                await broker.asentar_orden_loot(self.mo, self.perfil, rutas, turno, job_id, actual, final.vista)
            broker.exigir_vista_vigente_wb315(turno)
            if await broker.consultar_vista_wb315(self.mo, self.perfil, rutas) != (turno, final.vista):
                raise ValueError("MO2 aún no muestra el orden de LOOT.")
            if await tx.fenced_io(capturar, self.mo, self.juego, self.perfil) != final:
                raise ValueError("El perfil cambió al incorporar el orden de LOOT.")
            broker.exigir_vista_vigente_wb315(turno)
            # Todavía no hay commit. La revisión comprobará el journal y el informe
            # independientemente antes de ofrecer o consumir una aprobación.
            if type(tx_loot) is int and tx_loot > 0:
                broker.orden_lectura_wb315 = OrdenAsentada(
                    tx_loot, turno, self.mo, self.juego, self.perfil, final, job_id
                )
            logger.info("Orden de LOOT verificado en la misma sesión de MO2. Recarga solicitada=%s", recargar)
            return recargar


async def antes(broker: VfsExecutionBroker, mo: Path, juego: Path, perfil: str) -> Entrega:
    async with broker.prestamo_etapa6(construir=False):
        broker.orden_lectura_wb315 = None
        foto = await tx.fenced_io(capturar, mo, juego, perfil)
        turno, actual = await broker.consultar_vista_wb315(mo, perfil, list(foto.rutas))
        if actual != foto.vista:
            raise ValueError("MO2 y el perfil en disco ya diferían antes de ordenar.")
        broker.exigir_vista_vigente_wb315(turno)
        return Entrega(mo, juego, perfil, turno, foto)
