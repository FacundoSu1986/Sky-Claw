"""T27: NGIO P1 y LOOT se excluyen por la reserva durable de load-order."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest

from sky_claw.app.db.journal import OperationJournal, OperationType, TransactionStatus
from sky_claw.app.db.journal_contracts import GRASS_VERDICT_KIND
from sky_claw.app.db.load_order_coordination import LOAD_ORDER_RESOURCE_ID
from sky_claw.app.db.locks import DistributedLockManager, SnapshotTransactionLock
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.config import SystemPaths
from sky_claw.local.loot.parser import LOOTResult
from sky_claw.local.tools import grass_cache_runner as gcr
from sky_claw.local.tools.grass_cache_fence import exigir_fence_propio
from sky_claw.local.tools.grass_cache_service import GrassCacheService, reconcile_orphan_precache_flag
from sky_claw.local.tools.loot_service import LootSortingService
from tests.test_grass_cache_runner import _MundoProcesos
from tests.test_grass_cache_service import _PAYLOAD, _servicio
from tests.test_loot_service import _make_service, _preparar_load_order, _runner_exitoso_atribuible

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

_LIMITE = 60
_PAYLOAD_T27 = {**_PAYLOAD, "worldspaces": ["Tamriel"]}


def _reserva(db: Path) -> tuple[str, str] | None:
    with closing(sqlite3.connect(db, timeout=2)) as conexion:
        return conexion.execute("SELECT token, agent FROM load_order_reservation WHERE slot=1").fetchone()


def _expirar(db: Path, agente: str) -> None:
    with closing(sqlite3.connect(db, timeout=2)) as conexion, conexion:
        cursor = conexion.execute(
            "UPDATE resource_locks SET expires_at=0 WHERE resource_id=? AND agent_id=? AND expires_at>?",
            (LOAD_ORDER_RESOURCE_ID, agente, time.time()),
        )
        assert cursor.rowcount == 1, "El lease debe existir y estar vigente al inyectar la expiración"


async def _esperar_archivo(ruta: Path) -> None:
    async with asyncio.timeout(_LIMITE):
        while not ruta.exists():
            await asyncio.sleep(0.02)


async def _loot_hijo(estado: Path, trabajo: Path, barrera: str) -> dict[str, Any]:
    """Servicio y snapshots reales. El límite sustituible es el ejecutable de LOOT."""
    resolver, plugins = _preparar_load_order(trabajo)
    snapshots = FileSnapshotManager(snapshot_dir=trabajo / "snapshots")
    await snapshots.initialize()
    crear_snapshot = AsyncMock(wraps=snapshots.create_snapshot)
    runner = _runner_exitoso_atribuible()
    ordenar = runner.sort.side_effect

    async def _ordenar(**kwargs: Any) -> LOOTResult:
        (trabajo / "loot-listo").touch()
        if barrera == "durante_sort":
            await _esperar_archivo(trabajo / "loot-liberar")
        return await ordenar(**kwargs)

    runner.sort.side_effect = _ordenar
    locks = DistributedLockManager(trabajo / "locks-locales.db")
    await locks.initialize()
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda _cls: estado))
            mp.setattr(snapshots, "create_snapshot", crear_snapshot)
            servicio = _make_service(locks, snapshots, runner, load_order_resolver=resolver)
            if barrera == "antes_de_admision":
                (trabajo / "hijo-listo").touch()
                await _esperar_archivo(trabajo / "iniciar-admision")
            resultado = await servicio.sort_load_order()
    finally:
        await locks.close()
    return {
        "pid": os.getpid(),
        "cwd": str(Path.cwd()),
        "resultado": {clave: resultado[clave] for clave in ("success", "message")},
        "snapshots": crear_snapshot.await_count,
        "ordenaciones": runner.sort.await_count,
        "plugins": plugins.read_text(encoding="utf-8"),
    }


def _invocar_loot(estado: Path, trabajo: Path, *, barrera: str = "") -> dict[str, Any]:
    trabajo.mkdir()
    proceso = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), str(estado), str(trabajo), barrera],
        cwd=trabajo,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            "PYTHONIOENCODING": "utf-8",
            "SKYCLAW_ISOLATED": "1",
        },
        capture_output=True,
        encoding="utf-8",
        timeout=_LIMITE + 10,
        check=False,
    )
    assert proceso.returncode == 0, proceso.stderr
    respuesta = json.loads(proceso.stdout)
    assert respuesta["pid"] != os.getpid()
    assert Path(respuesta["cwd"]) == trabajo != Path.cwd()
    return respuesta


def _comprobar_loot_bloqueado(respuesta: dict[str, Any], *, quedan_fences: bool) -> None:
    assert respuesta["resultado"]["success"] is False, respuesta
    mensaje = respuesta["resultado"]["message"].lower()
    assert "reserva" in mensaje or (quedan_fences and "fence" in mensaje), respuesta
    assert respuesta["snapshots"] == respuesta["ordenaciones"] == 0, respuesta
    assert respuesta["plugins"] == "Skyrim.esm\nOriginal.esp\n"


@dataclasses.dataclass
class _RigGrass:
    servicio: GrassCacheService
    perfil: AsyncMock
    mo2: AsyncMock
    bus: AsyncMock
    journal: OperationJournal
    locks: DistributedLockManager
    estado: Path
    configs: list[gcr.GrassCacheConfig]

    @property
    def db(self) -> Path:
        return self.estado / "load_order" / "locks.db"

    def fences(self) -> set[Path]:
        return set((self.estado / "grass_cache" / "fence").glob("fence_*.json"))


@pytest.fixture
async def grass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_RigGrass]:
    estado = SystemPaths.runtime_state_dir()
    journal = OperationJournal(tmp_path / "journal.db")
    locks = DistributedLockManager(tmp_path / "locks-grass-cache.db")
    snapshots = FileSnapshotManager(snapshot_dir=tmp_path / "snapshots-grass")
    await journal.open()
    try:
        await locks.initialize()
        await snapshots.initialize()
        loot_tx = await journal.begin_transaction("LOOT previo", agent_id=GrassCacheService.LOOT_AGENT_ID)
        loot_op = await journal.begin_operation(
            agent_id=GrassCacheService.LOOT_AGENT_ID,
            operation_type=OperationType.FILE_MODIFY,
            target_path=str(tmp_path / "mo2" / "profiles" / "Default" / "plugins.txt"),
            transaction_id=loot_tx,
            metadata={"kind": "flight_report", "transaction_status": "committed"},
        )
        await journal.complete_operation(loot_op)
        await journal.commit_transaction(loot_tx)
        servicio, colaboradores = _servicio(tmp_path, journal=journal)
        mundo = _MundoProcesos()
        mundo.game_dir = tmp_path / "game"
        monkeypatch.setattr(gcr, "psutil", mundo)
        configs: list[gcr.GrassCacheConfig] = []
        mo2 = AsyncMock()

        def _fabricar(cfg: gcr.GrassCacheConfig, controlador: Any, **kwargs: Any) -> gcr.GrassCacheRunner:
            configs.append(cfg)
            return gcr.GrassCacheRunner(
                dataclasses.replace(cfg, spawn_window_s=0.01, min_free_bytes=0), controlador, **kwargs
            )

        async def _lanzar(profile: str) -> dict[str, Any]:
            cfg = configs[-1]
            assert cfg.fence_scope is not None and cfg.fence_run_id is not None
            exigir_fence_propio(cfg.backup_root, cfg.fence_scope, cfg.fence_run_id)
            mundo.vivos.add(101)
            mundo.lanzadores.add(101)
            mundo.alta_juego(101, 1101)
            cfg.overwrite_grass_dir.mkdir(exist_ok=True)
            (cfg.overwrite_grass_dir / "Tamrielx0000y0000.cgid").write_bytes(b"cgid")
            (cfg.game_path / "PrecacheGrass.txt").unlink()
            return {"pid": 101, "profile": profile}

        async def _cerrar() -> None:
            mundo.cerrar_lanzadores()

        mo2.launch_game.side_effect = _lanzar
        mo2.close_game.side_effect = _cerrar
        servicio._mo2 = mo2
        servicio._runner_factory = _fabricar
        servicio._lock_manager = locks
        servicio._lock_factory = SnapshotTransactionLock
        servicio._snapshot_manager = snapshots
        yield _RigGrass(
            servicio, colaboradores["profile_manager"], mo2, colaboradores["event_bus"], journal, locks, estado, configs
        )
    finally:
        try:
            await locks.close()
        finally:
            await journal.close()


async def _comprobar_veredicto(grass: _RigGrass, resultado: dict[str, Any], *, exito: bool) -> None:
    assert resultado["success"] is exito, resultado
    assert resultado["certificado"] is exito, resultado
    assert resultado["reserva_load_order_pendiente"] is not exito, resultado
    assert resultado["evidencia"]["terminalidad_integral"] is True, resultado
    txs = await grass.journal.list_recent_transactions()
    (tx_grass,) = [tx for tx in txs if tx.description.startswith("Grass precache")]
    assert tx_grass.status == (TransactionStatus.COMMITTED if exito else TransactionStatus.PENDING)
    entradas = await grass.journal.get_operations_by_transaction(tx_grass.transaction_id)
    (veredicto,) = [e.metadata for e in entradas if e.metadata.get("kind") == GRASS_VERDICT_KIND]
    assert veredicto["certificado"] is exito
    assert veredicto["verdict"] == resultado["verdict"]
    (completado,) = [
        llamada.args[0].payload
        for llamada in grass.bus.publish.await_args_list
        if llamada.args[0].topic == "pipeline.grass_cache.completed"
    ]
    assert completado["success"] is completado["certificado"] is exito
    assert completado["verdict"] == resultado["verdict"]
    assert completado["reserva_load_order_pendiente"] is not exito


async def test_t27_cierre_normal_y_siguiente_admision(grass: _RigGrass, tmp_path: Path) -> None:
    lanzar = grass.mo2.launch_game.side_effect

    async def _lanzar_y_contender(profile: str) -> dict[str, Any]:
        respuesta = await asyncio.to_thread(_invocar_loot, grass.estado, tmp_path / "loot-durante-grass")
        _comprobar_loot_bloqueado(respuesta, quedan_fences=True)
        assert (reserva := _reserva(grass.db)) is not None and reserva[1] == GrassCacheService.AGENT_ID
        return await lanzar(profile)

    grass.mo2.launch_game.side_effect = _lanzar_y_contender
    resultado = await grass.servicio.generate(_PAYLOAD_T27)
    await _comprobar_veredicto(grass, resultado, exito=True)
    assert not grass.fences()
    assert _reserva(grass.db) is None
    siguiente = await asyncio.to_thread(_invocar_loot, grass.estado, tmp_path / "loot-tras-cierre")
    assert siguiente["resultado"]["success"] is True, siguiente
    assert siguiente["snapshots"] >= 1 and siguiente["ordenaciones"] == 1
    assert _reserva(grass.db) is None


@pytest.mark.parametrize("expira", [False, True], ids=["vigente", "expirado"])
async def test_t27_loot_en_otro_proceso_frena_grass_antes_de_clonar(
    grass: _RigGrass, tmp_path: Path, expira: bool
) -> None:
    trabajo = tmp_path / "loot-titular"
    loot = asyncio.create_task(asyncio.to_thread(_invocar_loot, grass.estado, trabajo, barrera="durante_sort"))
    try:
        await _esperar_archivo(trabajo / "loot-listo")
        assert (reserva := _reserva(grass.db)) is not None and reserva[1] == LootSortingService.AGENT_ID
        if expira:
            _expirar(grass.db, LootSortingService.AGENT_ID)
        resultado = await grass.servicio.generate(_PAYLOAD_T27)
        assert resultado["success"] is False and "reserva" in resultado["message"].lower(), resultado
        grass.perfil.create_clone_profile.assert_not_awaited()
        grass.mo2.launch_game.assert_not_awaited()
        assert not grass.configs and not grass.fences()
        assert _reserva(grass.db) == reserva
    finally:
        (trabajo / "loot-liberar").touch()
        respuesta = await loot
    assert respuesta["snapshots"] >= 1 and respuesta["ordenaciones"] == 1, respuesta
    assert respuesta["resultado"]["success"] is not expira, respuesta
    assert _reserva(grass.db) == (reserva if expira else None)


@pytest.mark.parametrize(
    "momento", ["neutralizacion", "teardown", "antes_del_unlink", "durante_unlink", "fallo_parcial"]
)
async def test_t27_cierre_con_fallas_preserva_reserva_y_bloquea_un_proceso_nuevo(
    grass: _RigGrass, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, momento: str
) -> None:
    unlink_real = Path.unlink
    neutralizar_real = gcr.neutralizar_flag
    teardown_real = grass.servicio._teardown_best_effort
    testigos: list[tuple[str, str]] = []
    fences_antes: set[Path] = set()
    unlinks: list[Path] = []

    def _contender(etapa: str, *, expirar: bool) -> None:
        reserva = _reserva(grass.db)
        assert reserva is not None and reserva[1] == GrassCacheService.AGENT_ID, f"Falta la reserva SQL en {etapa}"
        if expirar:
            _expirar(grass.db, GrassCacheService.AGENT_ID)
        respuesta = _invocar_loot(grass.estado, tmp_path / f"loot-{etapa}")
        _comprobar_loot_bloqueado(respuesta, quedan_fences=bool(grass.fences()))
        assert _reserva(grass.db) == reserva
        testigos.append(reserva)

    def _neutralizar(**kwargs: Any) -> Any:
        fences_antes.update(grass.fences())
        _contender("neutralizacion", expirar=True)
        return neutralizar_real(**kwargs)

    async def _teardown() -> list[Path]:
        fences_antes.update(grass.fences())
        await asyncio.to_thread(_contender, "teardown", expirar=True)
        return []

    async def _teardown_antes_del_unlink() -> list[str]:
        resultado = await teardown_real()
        fences_antes.update(grass.fences())
        await asyncio.to_thread(_contender, "antes-del-unlink", expirar=True)
        return resultado

    def _unlink(ruta: Path, *args: Any, **kwargs: Any) -> None:
        if ruta.parent == grass.estado / "grass_cache" / "fence" and ruta.suffix == ".json":
            unlinks.append(ruta)
            if len(unlinks) == 1:
                fences_antes.update(grass.fences())
                unlink_real(ruta, *args, **kwargs)
                if momento == "durante_unlink":
                    _contender("primer-unlink", expirar=True)
                return
            if momento == "fallo_parcial" and len(unlinks) == 2:
                _contender("fallo-parcial", expirar=False)
                raise PermissionError("inyección T27 tras el primer unlink")
            if momento == "durante_unlink" and len(unlinks) == len(fences_antes):
                unlink_real(ruta, *args, **kwargs)
                assert not grass.fences()
                _contender("ultimo-unlink", expirar=False)
                return
        unlink_real(ruta, *args, **kwargs)

    if momento == "neutralizacion":
        monkeypatch.setattr(gcr, "neutralizar_flag", _neutralizar)
    elif momento == "teardown":
        grass.perfil.teardown.side_effect = _teardown
    elif momento == "antes_del_unlink":
        monkeypatch.setattr(grass.servicio, "_teardown_best_effort", _teardown_antes_del_unlink)
    monkeypatch.setattr(Path, "unlink", _unlink)

    resultado = await grass.servicio.generate(_PAYLOAD_T27)

    assert len(testigos) == (2 if momento == "durante_unlink" else 1), resultado
    assert len(fences_antes) > 1
    await _comprobar_veredicto(grass, resultado, exito=False)
    assert _reserva(grass.db) == testigos[0]
    if momento == "durante_unlink":
        assert unlinks and not grass.fences()
    elif momento == "fallo_parcial":
        assert len(unlinks) > 1 and grass.fences() == {unlinks[1]}
    else:
        assert not unlinks and grass.fences() == fences_antes

    tras_reinicio = await asyncio.to_thread(_invocar_loot, grass.estado, tmp_path / "loot-tras-reinicio")
    _comprobar_loot_bloqueado(tras_reinicio, quedan_fences=bool(grass.fences()))
    assert _reserva(grass.db) == testigos[0]
    # Tras un unlink completo queda la reserva sin marcadores. El reconciliador no puede tratarla como huérfana.
    flag = tmp_path / "game" / "PrecacheGrass.txt"
    flag.write_bytes(b"cell_Tamriel_0_0\n")
    assert await reconcile_orphan_precache_flag(flag.parent, grass.locks) is False
    assert flag.read_bytes() == b"cell_Tamriel_0_0\n"


async def test_t27_cancelacion_drena_unlink_sin_admitir_a_loot(
    grass: _RigGrass, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unlink_real = Path.unlink
    listo = asyncio.Event()
    soltar = Event()
    loop = asyncio.get_running_loop()

    def _unlink(ruta: Path, *args: Any, **kwargs: Any) -> None:
        if ruta.parent == grass.estado / "grass_cache" / "fence" and grass.fences() == {ruta}:
            unlink_real(ruta, *args, **kwargs)
            loop.call_soon_threadsafe(listo.set)
            assert soltar.wait(_LIMITE), "La prueba debe dejar salir el unlink en vuelo"
            return
        unlink_real(ruta, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _unlink)
    trabajo = tmp_path / "loot-durante-cancelacion"
    loot = asyncio.create_task(asyncio.to_thread(_invocar_loot, grass.estado, trabajo, barrera="antes_de_admision"))
    try:
        await _esperar_archivo(trabajo / "hijo-listo")
        tarea = asyncio.create_task(grass.servicio.generate(_PAYLOAD_T27))
        try:
            await asyncio.wait_for(listo.wait(), timeout=_LIMITE)
            reserva = _reserva(grass.db)
            assert reserva is not None and reserva[1] == GrassCacheService.AGENT_ID
            tarea.cancel()
            _expirar(grass.db, GrassCacheService.AGENT_ID)
            (trabajo / "iniciar-admision").touch()
            _comprobar_loot_bloqueado(await loot, quedan_fences=False)
            assert not tarea.done() and _reserva(grass.db) == reserva
        finally:
            soltar.set()
            if tarea.cancelling():
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(tarea, timeout=_LIMITE)
            else:
                await asyncio.wait_for(tarea, timeout=_LIMITE)
    finally:
        if not loot.done():
            (trabajo / "iniciar-admision").touch()
            await loot

    assert _reserva(grass.db) == reserva
    (tx_grass,) = [
        tx for tx in await grass.journal.list_recent_transactions() if tx.description.startswith("Grass precache")
    ]
    assert tx_grass.status == TransactionStatus.PENDING
    (completado,) = [
        llamada.args[0].payload
        for llamada in grass.bus.publish.await_args_list
        if llamada.args[0].topic == "pipeline.grass_cache.completed"
    ]
    assert completado["success"] is False and completado["outcome"] == "cancelled"
    assert completado["reserva_load_order_pendiente"] is True


if __name__ == "__main__":
    print(json.dumps(asyncio.run(_loot_hijo(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]))))
