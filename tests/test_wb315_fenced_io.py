"""La cancelación no abandona un escritor de snapshots en un thread."""

import asyncio
import threading

import pytest

from sky_claw.local.mo2 import wb315_transaction as tx


@pytest.mark.parametrize("fail", [False, True])
async def test_cancelar_io_espera_al_thread_y_preserva_la_cancelacion(fail):
    entered, resume, finished = threading.Event(), threading.Event(), threading.Event()

    def writer():
        entered.set()
        assert resume.wait(5)
        finished.set()
        if fail:
            raise OSError("fallo de escritura")
        return 42

    task = asyncio.create_task(tx.fenced_io(writer))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        task.cancel()
        await asyncio.sleep(0.03)
        assert not task.done()
        assert not finished.is_set()
    finally:
        resume.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished.is_set()


async def test_io_deja_correr_el_loop_y_devuelve_el_resultado():
    assert await tx.fenced_io(lambda: 42) == 42
