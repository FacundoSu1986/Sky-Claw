"""Supervisión del objeto creador; ningún PID autoriza terminar o cerrar."""

from __future__ import annotations

import asyncio
import subprocess
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol


class OwnedProcess(Protocol):
    def wait(self, *, timeout: float) -> int: ...

    def terminate(self) -> None: ...


@contextmanager
def cleanup_step(record: dict[str, object], name: str) -> Iterator[None]:
    try:
        yield
    except Exception:
        # Frontera del arnés: un cierre fallido invalida el caso y se conserva,
        # pero no debe impedir los cierres independientes siguientes.
        record["cleanup_failure_" + name] = traceback.format_exc()


async def stop_owned_process(process: OwnedProcess) -> tuple[int | str, bool]:
    try:
        return await asyncio.to_thread(process.wait, timeout=20), False
    except subprocess.TimeoutExpired:
        try:
            process.terminate()
            await asyncio.to_thread(process.wait, timeout=10)
        except (subprocess.TimeoutExpired, OSError):
            return "SUPERVISOR_TIMEOUT", True
        return "SUPERVISOR_TIMEOUT", False
    except OSError:
        return "SUPERVISOR_WAIT_ERROR", True
