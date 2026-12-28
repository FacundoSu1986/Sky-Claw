"""Follow-up #3 — cerrar el vector ungated de BodySlide en la capa del agente.

Codex (#213) nombró el "mismo vector P1 de pandora/bodyslide": el tool del agente
corría el runner directo, sin el lock que serializa contra otros mutadores. Pandora
ya se cerró (#215); esto cierra BodySlide: ``run_bodyslide_batch`` serializa en el lock
``bodyslide-meshes`` cuando el lock está cableado, espejando ``run_loot_sort`` /
``run_pandora``. Si falta cualquiera de los gestores, la ejecución falla cerrada
y el runner no se invoca.

Desde la Activación (PR C) la GUI y el agente construyen con el mismo servicio, así que la carrera es
real: las dos superficies y la recuperación del arranque toman este mismo lock.
"""

from __future__ import annotations

import json
import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.agent.tools.system_tools import (
    BODYSLIDE_MESHES_RESOURCE_ID,
    run_bodyslide_batch,
)
from sky_claw.app.db.locks import DistributedLockManager
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from tests.test_bodyslide_servicio_publicacion import MALLA, Instancia, _resultado, _runner, cableado_de_prueba


@pytest.fixture
async def lock_manager(tmp_path: pathlib.Path) -> DistributedLockManager:
    mgr = DistributedLockManager(
        tmp_path / "test_locks.db",
        default_ttl=5.0,
        max_retries=2,
        backoff_base=0.05,
        backoff_max=0.2,
    )
    await mgr.initialize()
    yield mgr  # type: ignore[misc]
    await mgr.close()


@pytest.fixture
async def snapshot_manager(tmp_path: pathlib.Path) -> FileSnapshotManager:
    d = tmp_path / "snapshots"
    d.mkdir()
    return FileSnapshotManager(snapshot_dir=d)


@pytest.fixture
def instancia(tmp_path: pathlib.Path) -> Instancia:
    return Instancia(tmp_path)


async def _correr(
    runner: Any, lock_manager: Any, snapshot_manager: Any, instancia: Instancia, group: str = "CBBE"
) -> dict[str, Any]:
    """``run_bodyslide_batch`` cableada como en producción: destino de la instancia y preset elegido."""
    respuesta = await run_bodyslide_batch(
        runner,
        group=group,
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        **cableado_de_prueba(instancia, group),
    )
    return dict(json.loads(respuesta))


def _runner_result() -> MagicMock:
    return MagicMock(success=True, return_code=0, stdout="ok", stderr="", duration_seconds=1.0)


async def test_serializes_on_bodyslide_meshes_lock(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    instancia: Instancia,
) -> None:
    seen: dict[str, object] = {}
    runner = _runner(tmp_path)
    construir = runner.run_batch.side_effect

    async def on_run(group: str, output_path: str, **opciones: object) -> object:
        seen["info"] = await lock_manager.get_lock_info(BODYSLIDE_MESHES_RESOURCE_ID)
        return await construir(group, output_path, **opciones)

    runner.run_batch = AsyncMock(side_effect=on_run)

    out = await _correr(runner, lock_manager, snapshot_manager, instancia)

    assert out["success"] is True
    assert out["estado_contrato"] == "PUBLISHED"
    assert out["message"] == ""  # contrato success/message (AGENTS.md): vacío canónico en éxito
    assert seen["info"] is not None  # lock tomado durante la corrida
    assert await lock_manager.get_lock_info(BODYSLIDE_MESHES_RESOURCE_ID) is None  # liberado al salir


async def test_blocked_when_lock_already_held(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    instancia: Instancia,
) -> None:
    await lock_manager.acquire_lock(BODYSLIDE_MESHES_RESOURCE_ID, "other", ttl=30.0)
    runner = _runner(tmp_path)

    out = await _correr(runner, lock_manager, snapshot_manager, instancia)

    assert "error" in out
    assert out["success"] is False
    assert out["estado_contrato"] == "LOCK_UNAVAILABLE"
    assert out["message"]  # contrato success/message (AGENTS.md): no vacío en fallo
    runner.run_batch.assert_not_awaited()  # serializado: no corrió


@pytest.mark.asyncio
async def test_fails_closed_without_lock() -> None:
    runner = MagicMock()
    runner.run_batch = AsyncMock(return_value=_runner_result())

    out = json.loads(await run_bodyslide_batch(runner, group="3BA", output_path="meshes"))

    assert "error" in out
    assert "lock_manager" in out["error"]
    assert "snapshot_manager" in out["error"]
    runner.run_batch.assert_not_awaited()


async def test_unexpected_error_returns_success_false_with_message(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    instancia: Instancia,
) -> None:
    """CodeRabbit (PR #430): el catch-all no puede volver a la forma legacy
    ``{"error": ...}`` sin ``success``/``message`` — es el mismo contrato que
    ``pandora_service._dict_de_resultado`` ya respeta para su propio catch-all."""
    runner = _runner(tmp_path)
    runner.run_batch = AsyncMock(side_effect=RuntimeError("boom inesperado"))

    out = await _correr(runner, lock_manager, snapshot_manager, instancia)

    assert out["success"] is False
    assert out["message"] == "boom inesperado"


async def test_fails_closed_when_one_protection_manager_is_missing(
    lock_manager: DistributedLockManager, snapshot_manager: FileSnapshotManager
) -> None:
    runner = MagicMock()
    runner.run_batch = AsyncMock(return_value=_runner_result())

    for managers in (
        {"lock_manager": None, "snapshot_manager": snapshot_manager},
        {"lock_manager": lock_manager, "snapshot_manager": None},
    ):
        out = json.loads(await run_bodyslide_batch(runner, **managers))

        assert "error" in out
        runner.run_batch.assert_not_awaited()


@pytest.mark.asyncio
async def test_none_runner_is_structured_error() -> None:
    out = json.loads(await run_bodyslide_batch(None))
    assert "error" in out


# ---------------------------------------------------------------------------
# U-04: la salida previa sobrevive a un build fallido, y los grupos no se pisan
# ---------------------------------------------------------------------------


async def test_failed_run_keeps_previous_output(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    instancia: Instancia,
) -> None:
    """U-04: un batch fallido no puede dejar mallas parciales pisando las que ya
    había — mismo defecto de directorio-completo que Pandora cerró en #399. Acá
    el build cae en el staging de la corrida y el mod de salida no se toca."""
    instancia.sembrar_grupo("CBBE", {"meshes/cbbe/vieja.nif": b"estado previo"})
    antes = instancia.foto_del_mod()
    runner = _runner(
        tmp_path,
        {"meshes/cbbe/parcial.nif": b"a medio escribir"},
        success=False,
        return_code=1,
        stderr="boom",
        estado="FAILURE",
    )

    out = await _correr(runner, lock_manager, snapshot_manager, instancia)

    runner.run_batch.assert_awaited_once()
    assert out["success"] is False
    assert out["message"] == "boom"  # contrato success/message: el detalle de fallo, no vacío
    assert instancia.foto_del_mod() == antes
    assert instancia.corridas_en_staging() == []


async def test_distintos_grupos_no_se_pisan(
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    tmp_path: pathlib.Path,
    instancia: Instancia,
) -> None:
    """Dos grupos comparten el mod de salida: construir ``3BA`` no descarta lo que ya había de ``CBBE``."""
    de_3ba = "meshes/3ba/cuerpo.nif"
    instancia.declarar_grupo("3BA", [de_3ba])

    async def on_run(group: str, output_path: str, **_opciones: object) -> object:
        malla = pathlib.Path(output_path) / (MALLA if group == "CBBE" else de_3ba)
        malla.parent.mkdir(parents=True, exist_ok=True)
        malla.write_bytes(group.encode())
        return _resultado()

    runner = _runner(tmp_path)
    runner.run_batch = AsyncMock(side_effect=on_run)

    for grupo in ("CBBE", "3BA"):
        out = await _correr(runner, lock_manager, snapshot_manager, instancia, group=grupo)
        assert out["estado_contrato"] == "PUBLISHED", out

    foto = instancia.foto_del_mod()
    assert foto[MALLA] == b"CBBE"
    assert foto[de_3ba] == b"3BA"
