"""Ownership RC5: exclusión real entre procesos al reclamar metadata huérfana."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time

import pytest

from sky_claw.local.mo2.vfs_broker import VfsBrokerError, VfsExecutionBroker


def test_reclamo_huerfano_no_permite_que_dos_brokers_posean_la_instancia(tmp_path):
    # Arrange: el primer reclamador está entre liveness y publicación del owner.
    state = tmp_path / "state"
    state.mkdir()
    (state / ".rc5.lock").write_text(json.dumps({"pid": 99999999, "session_id": "muerto", "create_time": 0}))
    program = """
import pathlib, sys, time
from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker
s=pathlib.Path(sys.argv[1])
b=VfsExecutionBroker(instance_id='rc5',state_dir=s,descriptor_hardener=lambda p:None)
original=b._instance_lock_owner_alive
def pause():
    alive=original()
    if not alive:
        (s/'checked').touch()
        deadline=time.monotonic()+15
        while not (s/'continue').exists():
            if time.monotonic()>deadline: raise RuntimeError('barrera expirada')
            time.sleep(.02)
    return alive
b._instance_lock_owner_alive=pause
try:
    b._acquire_instance_file_lock()
    (s/'acquired').touch()
finally:
    b._release_instance_file_lock()
"""
    child = subprocess.Popen([sys.executable, "-c", program, str(state)])
    second = VfsExecutionBroker(instance_id="rc5", state_dir=state, descriptor_hardener=lambda _p: None)
    try:
        deadline = time.monotonic() + 12
        while not (state / "checked").exists():
            assert child.poll() is None, "El reclamador terminó antes de la barrera"
            assert time.monotonic() < deadline, "No llegó a la ventana de reclamación"
            time.sleep(0.02)
        # Act + Assert: incluso antes de publicar el owner JSON ya hay exclusión SO.
        with pytest.raises(VfsBrokerError):
            second._acquire_instance_file_lock()
        assert not second._owns_instance_file_lock
    finally:
        (state / "continue").touch()
        second._release_instance_file_lock()
        try:
            child.wait(timeout=18)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)
    assert child.returncode == 0
    assert (state / "acquired").exists()


def test_cierre_conserva_metadata_de_un_owner_ajeno(tmp_path):
    # Arrange: sustitución externa de metadata mientras el broker está abierto.
    broker = VfsExecutionBroker(instance_id="rc5", state_dir=tmp_path, descriptor_hardener=lambda _p: None)
    broker._acquire_instance_file_lock()
    foreign = b'{"session_id":"tercero","pid":123}'
    broker._instance_lock_path.write_bytes(foreign)
    # Act.
    broker._release_instance_file_lock()
    # Assert: no se elimina ni reescribe el lock ajeno.
    assert broker._instance_lock_path.read_bytes() == foreign
    assert not broker._owns_instance_file_lock


def test_fallo_de_publicacion_no_deja_la_guardia_abierta(tmp_path):
    # Arrange: falla realista de ACL después de crear metadata del owner.
    def fail(_path):
        raise OSError("fallo de permisos inyectado")

    first = VfsExecutionBroker(instance_id="rc5", state_dir=tmp_path, descriptor_hardener=fail)
    # Act: el fallo debe propagar y cerrar todos los descriptores propios.
    with pytest.raises(OSError, match="inyectado"):
        first._acquire_instance_file_lock()
    second = VfsExecutionBroker(instance_id="rc5", state_dir=tmp_path, descriptor_hardener=lambda _p: None)
    try:
        second._acquire_instance_file_lock()
        # Assert: otro owner puede entrar después de un fallo anterior al servidor.
        assert second._owns_instance_file_lock
    finally:
        second._release_instance_file_lock()


async def test_cancelar_start_espera_al_adquirente_antes_de_cerrar_su_guardia(tmp_path, monkeypatch):
    # Arrange: la adquisición sigue ejecutándose en un hilo, antes de metadata.
    broker = VfsExecutionBroker(instance_id="rc5", state_dir=tmp_path, descriptor_hardener=lambda _p: None)
    entered = threading.Event()
    resume = threading.Event()
    original = broker._acquire_instance_lock_metadata

    def blocked():
        entered.set()
        assert resume.wait(10), "Barrera expirada"
        original()

    monkeypatch.setattr(broker, "_acquire_instance_lock_metadata", blocked)
    task = asyncio.create_task(broker.start())
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        # Act: la cancelación no debe abandonar la adquisición todavía viva.
        task.cancel()
        await asyncio.sleep(0.05)
        # Assert: start sigue siendo un fence hasta que el hilo termine.
        assert not task.done(), "start abandonó el hilo que todavía puede publicar ownership"
    finally:
        resume.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await broker.close()
    assert broker._ownership_guard_fd is None
    assert not broker._instance_lock_path.exists()


async def test_cerrar_transporte_retiene_exclusion_hasta_finalizar_recuperacion(tmp_path):
    # Arrange: la recuperación necesita sockets cerrados y ownership todavía vivo.
    first = VfsExecutionBroker(instance_id="rc5", state_dir=tmp_path, descriptor_hardener=lambda _p: None)
    second = VfsExecutionBroker(instance_id="rc5", state_dir=tmp_path, descriptor_hardener=lambda _p: None)
    try:
        async with first.hold_instance_ownership():
            await first.close()
            # Act + Assert: otro broker no entra durante el rollback posterior al cierre.
            first.assert_instance_owned()
            with pytest.raises(VfsBrokerError):
                await second.start()
        # El scope terminó: ambos transportes y el handle de exclusión están cerrados.
        assert not first._instance_lock_path.exists()
        await second.start()
    finally:
        await first.close()
        await second.close()


async def test_recuperacion_rechaza_metadata_de_tercero_y_no_la_borra(tmp_path):
    broker = VfsExecutionBroker(instance_id="rc5", state_dir=tmp_path, descriptor_hardener=lambda _p: None)
    foreign = b'{"session_id":"tercero","pid":123}'
    async with broker.hold_instance_ownership():
        await broker.close()
        broker._instance_lock_path.write_bytes(foreign)
        with pytest.raises(VfsBrokerError):
            broker.assert_instance_owned()
    assert broker._instance_lock_path.read_bytes() == foreign


async def test_cancelar_admision_del_scope_cierra_el_broker_que_abrio(tmp_path, monkeypatch):
    broker = VfsExecutionBroker(instance_id="rc5", state_dir=tmp_path, descriptor_hardener=lambda _p: None)
    entered, resume = threading.Event(), threading.Event()

    def blocked():
        entered.set()
        assert resume.wait(10)

    monkeypatch.setattr(broker, "assert_instance_owned", blocked)

    async def operation():
        async with broker.hold_instance_ownership():
            pytest.fail("La cancelación no puede entrar al cuerpo")

    task = asyncio.create_task(operation())
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert broker._ownership_guard_fd is None
        assert not broker._instance_lock_path.exists()
    finally:
        resume.set()
        await broker.close()
