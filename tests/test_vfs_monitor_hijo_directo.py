"""El único uso del identificador del hijo en el monitor es seleccionar sus ventanas."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from sky_claw.local.mo2 import vfs_worker


@pytest.mark.parametrize("fallo", [None, "monitor", "cancelar", "timeout"])
async def test_monitor_observa_el_hijo_directo_sin_tomar_la_autoridad_del_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fallo: str | None
) -> None:
    secuencia: list[str] = []
    hijo = SimpleNamespace(pid=42420, returncode=None, _transport=Mock())
    lanzar = AsyncMock(return_value=hijo)

    def iniciar(identificador: int) -> None:
        lanzar.assert_awaited_once()
        assert identificador == hijo.pid
        secuencia.append("monitor")
        if fallo == "monitor":
            raise OSError("monitor indisponible")

    async def capturar(proceso: object, *, input_bytes: bytes | None, max_output_bytes: int) -> tuple[bytes, bytes]:
        assert proceso is hijo and input_bytes is None and max_output_bytes == 16 * 1024 * 1024
        secuencia.append("captura")
        if fallo == "cancelar":
            raise asyncio.CancelledError
        if fallo == "timeout":
            raise TimeoutError
        hijo.returncode = 0
        return b"ok", b""

    recoger = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", lanzar)
    monkeypatch.setattr(vfs_worker, "_capturar_acotado", capturar)
    monkeypatch.setattr(vfs_worker, "_reap_sin_cancelables", recoger)
    trabajo = vfs_worker._capturar_en_el_job_del_worker(
        [str(tmp_path / "xEdit.exe")],
        herramienta="xEdit",
        timeout=1.0,
        cwd=str(tmp_path),
        env={},
        require_job=True,
        max_output_bytes=16 * 1024 * 1024,
        on_process_started=iniciar,
    )
    if fallo is not None:
        with pytest.raises({"monitor": OSError, "cancelar": asyncio.CancelledError, "timeout": TimeoutError}[fallo]):
            await trabajo
        recoger.assert_awaited_once_with(hijo)
    else:
        assert await trabajo == (b"ok", b"", 0)
        recoger.assert_not_awaited()
    assert secuencia == (["monitor"] if fallo == "monitor" else ["monitor", "captura"])
    hijo._transport.close.assert_called_once_with()
