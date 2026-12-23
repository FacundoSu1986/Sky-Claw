"""Captura de Synthesis dentro del Job previamente verificado del worker."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.local.mo2 import vfs_worker
from sky_claw.local.tools import _process
from sky_claw.local.tools._process import OutputLimitExceededError


def _stream(data: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return reader


@pytest.mark.parametrize("falla", (False, True))
async def test_synthesis_en_worker_usa_hijo_directo_y_tope_combinado(tmp_path, monkeypatch, falla):
    # Arrange
    proceso = MagicMock()
    proceso.stdout = _stream(b"abcd")
    proceso.stderr = _stream(b"ef")
    proceso.returncode = None if falla else 0
    proceso.wait = AsyncMock(return_value=0)
    iniciar = AsyncMock(return_value=proceso)
    recoger = AsyncMock()
    monkeypatch.setattr(vfs_worker.asyncio, "create_subprocess_exec", iniciar)
    monkeypatch.setattr(vfs_worker, "_reap_sin_cancelables", recoger)
    monkeypatch.setattr(_process, "assign_kill_on_close_job", MagicMock(side_effect=AssertionError("adopción por PID")))
    monkeypatch.setattr(_process, "kill_and_reap", AsyncMock(side_effect=AssertionError("reap por PID")))
    args = [str(tmp_path / "Synthesis.CLI.exe"), "run-pipeline"]
    env = {"USERNAME": "usuario-de-fixture"}
    kwargs = {
        "timeout": 1.0,
        "cwd": str(tmp_path),
        "env": env,
        "require_job": True,
        "max_output_bytes": 5 if falla else 6,
    }

    # Act / Assert
    if falla:
        with pytest.raises(OutputLimitExceededError):
            await vfs_worker._capturar_synthesis_en_job(args, **kwargs)
        recoger.assert_awaited_once_with(proceso)
    else:
        assert await vfs_worker._capturar_synthesis_en_job(args, **kwargs) == (b"abcd", b"ef", 0)
        recoger.assert_not_awaited()
    assert iniciar.await_args.args == tuple(args)
    assert iniciar.await_args.kwargs["env"] == env
