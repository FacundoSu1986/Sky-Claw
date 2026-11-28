"""El vencimiento de la observación no equivale a terminar la mutación."""

from __future__ import annotations

import asyncio
from threading import Event
from typing import TYPE_CHECKING

import pytest

from sky_claw.app.db.load_order_coordination import (
    DrenajeLoadOrderIndeterminadoError,
    LoadOrderCoordination,
)
from sky_claw.app.db.locks import LockAcquisitionError, LockReleaseError
from sky_claw.app.db.snapshot_manager import FileSnapshotManager

if TYPE_CHECKING:
    from pathlib import Path


async def test_io_pendiente_inmoviliza_la_reserva_hasta_recuperacion(tmp_path: Path) -> None:
    snapshots = FileSnapshotManager(tmp_path / "snaps")
    entro, continuar, termino = Event(), Event(), Event()
    archivo = tmp_path / "en-vuelo"

    def _escritura() -> None:
        entro.set()
        if continuar.wait(20):
            archivo.write_bytes(b"tarde")
        termino.set()

    async def _contender() -> None:
        async with LoadOrderCoordination() as otro:
            with pytest.raises(LockAcquisitionError, match="reserva durable"):
                async with otro.transaccion(agent_id="loot", snapshot_manager=snapshots):
                    pytest.fail("Se admitió un mutador mientras el cierre podía seguir escribiendo")

    try:
        async with LoadOrderCoordination() as coord:
            with pytest.raises(LockReleaseError, match="sin acreditar"):
                async with coord.transaccion(agent_id="grass", snapshot_manager=snapshots) as tx:
                    tx.acreditar_cierre()
                    with pytest.raises(DrenajeLoadOrderIndeterminadoError):
                        await tx.drenar_mutacion(asyncio.to_thread(_escritura), plazo=0.25)
                    assert entro.is_set() and not termino.is_set()
                    assert tx.io_indeterminada
                    assert not archivo.exists()
                    with pytest.raises(DrenajeLoadOrderIndeterminadoError):
                        tx.acreditar_cierre()
                    await _contender()
        await _contender()
    finally:
        continuar.set()
        assert await asyncio.to_thread(termino.wait, 5)

    assert archivo.read_bytes() == b"tarde"
    await _contender()
