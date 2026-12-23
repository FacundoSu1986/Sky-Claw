"""La doble cancelación no saltea el cierre del MO2 creado por el caller."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker


async def test_doble_cancelacion_drena_cleanup_completo_con_close_real(tmp_path, monkeypatch):
    run_id = "12345678-1234-4234-8234-123456789abc"
    (tmp_path / "reports" / run_id).mkdir(parents=True)
    entered, closing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Broker(VfsExecutionBroker):
        async def start(self):
            pass

        async def wait_until_ready(self, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        async def _close_unlocked(self):
            closing.set()
            await release.wait()
            await super()._close_unlocked()

    broker = Broker(instance_id="review", state_dir=tmp_path / "state", descriptor_hardener=lambda _p: None)
    launcher = SimpleNamespace(pid=42)
    close = Mock()
    recipe = {"scenario": "merge", "baseline": {"path": "baseline", "sha256": "hash"}}
    for name, value in {
        "scoped": lambda p: p,
        "resolve_prepared": lambda *a: recipe,
        "hashes": lambda p: {},
        "write": lambda *a: None,
        "close_launcher": close,
        "admit": lambda *a, **k: None,
        "install_native_bridge": lambda *a: None,
    }.items():
        monkeypatch.setattr(lab, name, value)
    monkeypatch.setattr(lab.subprocess, "Popen", lambda *a, **k: launcher)
    report = {"success": False, "passed": False, "rollback_forbidden": False}

    async def construir():
        async with broker.prestamo_etapa6(construir=True), broker.hold_instance_ownership():
            await lab._execute_owned(tmp_path, "merge", "build", run_id, broker, report, prepared=True)

    task = asyncio.create_task(construir())
    try:
        await asyncio.wait_for(entered.wait(), 3)
        task.cancel()
        await asyncio.wait_for(closing.wait(), 3)
        task.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        close.assert_called_once_with(launcher)
        assert not broker.descriptor_path.exists() and not broker._instance_lock_path.exists()
        assert broker._ownership_guard_fd is None and broker._titular_etapa6 is None
    finally:
        release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
