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


async def test_rollback_vencido_no_autoriza_la_siguiente_restauracion_ni_se_declara_completo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un restore que excede el drenaje deja el rollback SIN completar y frena el resto.

    Drenar el bucle entero dejaba al bucle base seguir en segundo plano: restauraba
    el siguiente archivo sin lease viva y ``rollback_completed`` daba True con la
    primera restauración todavía en vuelo (falso verde para LOOT y el journal).
    """
    import sky_claw.app.db.load_order_coordination as modulo

    plugins = tmp_path / "plugins.txt"
    loadorder = tmp_path / "loadorder.txt"
    plugins.write_bytes(b"plugins-original")
    loadorder.write_bytes(b"loadorder-original")
    snapshots = FileSnapshotManager(tmp_path / "snaps")
    restore_real = snapshots.restore_snapshot
    entro, continuar, termino = Event(), Event(), Event()
    intentados: list[str] = []

    async def _restore(snapshot_path, destino, **kwargs):
        intentados.append(destino.name)
        if len(intentados) == 1:

            def _bloquear() -> None:
                entro.set()
                continuar.wait(20)
                termino.set()

            await asyncio.to_thread(_bloquear)
        return await restore_real(snapshot_path, destino, **kwargs)

    monkeypatch.setattr(snapshots, "restore_snapshot", _restore)
    monkeypatch.setattr(modulo, "_PLAZO_MUTACION_S", 0.25)
    try:
        async with LoadOrderCoordination() as coord:
            with pytest.raises(RuntimeError, match="fallo del sort"):
                async with coord.transaccion(
                    agent_id="loot", snapshot_manager=snapshots, target_files=[plugins, loadorder]
                ) as tx:
                    plugins.write_bytes(b"plugins-mutado")
                    loadorder.write_bytes(b"loadorder-mutado")
                    tx.acreditar_cierre()
                    raise RuntimeError("fallo del sort")
            assert entro.is_set() and not termino.is_set()
            assert tx.rollback_attempted
            assert tx.io_indeterminada
            assert not tx.rollback_completed
            assert sorted(tx.rollback_failures) == sorted([str(plugins), str(loadorder)])
            assert len(intentados) == 1
    finally:
        continuar.set()
        assert await asyncio.to_thread(termino.wait, 5)
    # El restore en vuelo termina tarde; ninguno nuevo se autorizó después del vencimiento.
    for _ in range(50):
        if not modulo._EN_VUELO:
            break
        await asyncio.sleep(0.05)
    assert len(intentados) == 1


@pytest.mark.parametrize("llamada_colgada", [1, 2], ids=["comprobacion_previa", "por_restauracion"])
async def test_titularidad_colgada_no_cuelga_el_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, llamada_colgada: int
) -> None:
    """Toda comprobación de titularidad del rollback está acotada: la previa y la de cada restauración."""
    import sky_claw.app.db.load_order_coordination as modulo

    plugins = tmp_path / "plugins.txt"
    plugins.write_bytes(b"original")
    snapshots = FileSnapshotManager(tmp_path / "snaps")
    liberar = asyncio.Event()
    restaurados: list[str] = []
    restore_real = snapshots.restore_snapshot

    async def _restore(snapshot_path, destino, **kwargs):
        restaurados.append(destino.name)
        return await restore_real(snapshot_path, destino, **kwargs)

    monkeypatch.setattr(snapshots, "restore_snapshot", _restore)
    monkeypatch.setattr(modulo, "_PLAZO_MUTACION_S", 0.25)
    try:
        async with LoadOrderCoordination() as coord:
            with pytest.raises(RuntimeError, match="fallo del sort"):
                async with coord.transaccion(agent_id="loot", snapshot_manager=snapshots, target_files=[plugins]) as tx:
                    plugins.write_bytes(b"mutado")
                    tx.acreditar_cierre()
                    titularidad_real = tx.assert_owned

                    llamadas_del_rollback: list[int] = []

                    async def _colgada(*args: object, **kwargs: object) -> None:
                        # Sólo una comprobación del rollback queda retenida (lock de la DB ocupado).
                        if tx.rollback_attempted:
                            llamadas_del_rollback.append(1)
                            if len(llamadas_del_rollback) == llamada_colgada:
                                # La comprobación retenida termina BIEN al liberarse
                                # (el lock de la DB cedió antes de soltar la lease):
                                # es la carrera en la que podía restaurar tarde.
                                await liberar.wait()
                                return
                        await titularidad_real(*args, **kwargs)

                    monkeypatch.setattr(tx, "assert_owned", _colgada)
                    raise RuntimeError("fallo del sort")
            assert not tx.rollback_completed
            assert len(tx.rollback_failures) == 1
            if llamada_colgada == 2:
                assert tx.rollback_failures == [str(plugins)]
            assert restaurados == []
    finally:
        liberar.set()
    # Al liberarse la comprobación retenida, la tarea protegida que quedó viva
    # tampoco puede restaurar tarde.
    for _ in range(50):
        if not modulo._EN_VUELO:
            break
        await asyncio.sleep(0.05)
    assert not modulo._EN_VUELO
    assert restaurados == []
    assert plugins.read_bytes() == b"mutado"
