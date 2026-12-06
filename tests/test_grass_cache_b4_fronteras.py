"""Subcasos de integración en temporales. El código productivo se importa del SHA en revisión."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from sky_claw.app.db.load_order_coordination import LoadOrderCoordination
from sky_claw.app.db.locks import DistributedLockManager, SnapshotTransactionLock
from sky_claw.config import SystemPaths
from sky_claw.local.tools import grass_cache_fence as fence
from sky_claw.local.tools import grass_cache_service as gcs
from tests.test_grass_cache_service import _PAYLOAD, _journal_con_loot_completado, _servicio
from tests.test_load_order_coordination import _habilitar


@pytest.mark.parametrize("corte", ["escritura-inicial", "lease-antes-del-fence"])
async def test_grass_rechazo_antes_del_primer_marcador(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, corte: str
) -> None:
    raiz = tmp_path / "autoridad"
    _habilitar(raiz)
    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: raiz))
    estado_fence = raiz / "grass_cache"
    monkeypatch.setattr(gcs.GrassCacheService, "_raiz_de_estado", staticmethod(lambda: estado_fence))
    journal = _journal_con_loot_completado()
    servicio, col = _servicio(tmp_path, journal=journal)
    gestor = DistributedLockManager(tmp_path / "lease-legacy.db")
    await gestor.initialize()
    servicio._lock_manager = gestor
    servicio._lock_factory = SnapshotTransactionLock
    db = LoadOrderCoordination().db_path
    cortes = []

    if corte == "escritura-inicial":
        apertura = os.open

        def _open(ruta, flags, *args, **kwargs):
            if Path(ruta).parent == estado_fence / "fence" and flags & os.O_EXCL:
                cortes.append(Path(ruta))
                raise PermissionError("publicación exclusiva rechazada")
            return apertura(ruta, flags, *args, **kwargs)

        monkeypatch.setattr(fence.os, "open", _open)
        causa = "publicación exclusiva rechazada"
    else:
        consulta = gcs.bloqueo_por_fence_scope
        cantidad = 0

        def _consulta(*args, **kwargs):
            nonlocal cantidad
            cantidad += 1
            if cantidad == 2:
                with closing(sqlite3.connect(db)) as con, con:
                    cambio = con.execute("UPDATE resource_locks SET expires_at=0 WHERE resource_id='load-order'")
                    assert cambio.rowcount == 1
                cortes.append(cantidad)
            return consulta(*args, **kwargs)

        monkeypatch.setattr(gcs, "bloqueo_por_fence_scope", _consulta)
        causa = "load-order"

    try:
        resultado = await servicio.generate(_PAYLOAD)
    finally:
        await gestor.close()

    assert len(cortes) == 1
    assert not resultado["success"]
    assert causa in resultado["message"]
    assert resultado["reserva_load_order_pendiente"]
    assert not list((estado_fence / "fence").glob("*.json"))
    col["runner_factory"].assert_not_called()
    col["profile_manager"].create_clone_profile.assert_not_awaited()
    col["profile_manager"].teardown.assert_not_awaited()
    journal.begin_transaction.assert_not_awaited()
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT agent FROM load_order_reservation").fetchone() == (servicio.AGENT_ID,)
