"""Todos los consumidores distinguen pendiente, terminal confirmado e incierto."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import pathlib
from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, Mock

import pytest

from sky_claw.app.db.rollback_veto import exception_forbids_rollback, mark_unknown_terminality
from sky_claw.local.mo2.brokered_dyndolod import BrokeredDynDOLODProcess
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.protocol import JOB_LIST_V1
from sky_claw.local.mo2.vfs_broker import (
    VfsBridgeTerminationError,
    VfsExecutionBroker,
    VfsJobTimeoutError,
    VfsTeardownDeadlineError,
)
from sky_claw.local.mo2.vfs_contracts import VfsJob, VfsJobResult, VfsToolExitEvent, VfsToolStartedEvent
from sky_claw.local.mo2.vfs_job_identity import generar_nombre_de_job
from sky_claw.local.mo2.vfs_session import VfsProcessSession
from sky_claw.local.tools._dir_rollback import DirectoryRollback


@pytest.mark.parametrize("surface", ["session", "submit"])
async def test_envio_parcial_no_confirma_ausencia_del_worker(tmp_path, monkeypatch, surface):
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path / "state")
    result = asyncio.get_running_loop().create_future()
    terminal = asyncio.get_running_loop().create_future()
    error = OSError("drain falló después de write")
    fence = VfsBridgeTerminationError("no hay prueba del árbol")
    monkeypatch.setattr(broker, "_send_bridge", AsyncMock(side_effect=error))
    monkeypatch.setattr(broker, "_await_worker_exit", AsyncMock(side_effect=fence))
    monkeypatch.setattr(broker, "_limpiar_registro", AsyncMock())
    if surface == "session":
        sesion = VfsProcessSession(
            job_id="job",
            job_object=generar_nombre_de_job(),
            result_future=result,
            event_queue=asyncio.Queue(),
            cancelar=AsyncMock(),
        )
        await broker._instance_lock.acquire()
        call = broker._conducir_sesion(
            sesion,
            mensaje_launch={},
            result_future=result,
            exit_future=terminal,
            manifest_path=tmp_path / "m.json",
            timeout=1,
        )
    else:
        job = VfsJob.create(
            instance_id="instancia",
            profile="Prueba",
            tool_id="health",
            payload={},
            timeout_seconds=1,
            expected_fingerprint="a" * 64,
            mutation_targets=(),
        )
        monkeypatch.setattr(broker, "_precondiciones", Mock(return_value=broker._server))  # admisión real, no salteada
        monkeypatch.setattr(broker, "_bridge_launch_provider", JOB_LIST_V1)  # bridge que declaró JobList en su hello
        monkeypatch.setattr(broker, "wait_until_ready", AsyncMock())
        monkeypatch.setattr(broker, "_escribir_manifiesto", AsyncMock(return_value=tmp_path / "m.json"))
        monkeypatch.setattr(broker, "_registrar_job", Mock(return_value=(result, terminal)))
        monkeypatch.setattr(broker, "_mensaje_de_launch", Mock(return_value={}))
        call = broker.submit(job, challenge=None, virtual_data_dir=tmp_path, mo2_root=tmp_path)
    with pytest.raises(OSError) as caught:
        await call
    assert exception_forbids_rollback(caught.value)
    broker._await_worker_exit.assert_awaited_once()


def _sesion(
    cancelar: Callable[[], Awaitable[None]] | None = None,
) -> tuple[VfsProcessSession, asyncio.Future[VfsJobResult], asyncio.Task[VfsJobResult]]:
    loop = asyncio.get_running_loop()
    futuro: asyncio.Future[VfsJobResult] = loop.create_future()
    desenlace: asyncio.Future[VfsJobResult] = loop.create_future()

    async def cancelar_limpio() -> None:
        return None

    async def conducir() -> VfsJobResult:
        return await desenlace

    sesion = VfsProcessSession(
        job_id="job",
        job_object=generar_nombre_de_job(),
        result_future=futuro,
        event_queue=asyncio.Queue(),
        cancelar=cancelar or cancelar_limpio,
    )
    sesion._aplicar_evento(VfsToolStartedEvent(job_id="job", tool_pid=123))
    driver = asyncio.create_task(conducir())
    sesion._vincular_driver(driver)
    return sesion, desenlace, driver


def _error(modo: str) -> BaseException:
    if modo == "timeout":
        exc = VfsJobTimeoutError("timeout frozen-disconnect")
        mark_unknown_terminality(exc, teardown_error=VfsBridgeTerminationError("bridge desconectado"))
        return exc
    if modo == "bridge_loss":
        return VfsBridgeTerminationError("bridge desconectado")
    return VfsTeardownDeadlineError("deadline sin prueba terminal")


@pytest.mark.parametrize("modo", ["timeout", "bridge_loss", "deadline"])
@pytest.mark.parametrize("consumidor", ["result", "wait", "returncode", "cancel", "propiedades"])
async def test_driver_fallido_actualiza_terminalidad_para_todo_consumidor(modo, consumidor):
    """Reproduce false/false del reporte frozen-disconnect incluso sin consumir result()."""
    sesion, desenlace, driver = _sesion()
    exc = _error(modo)
    desenlace.set_exception(exc)
    await asyncio.gather(driver, return_exceptions=True)

    if consumidor in {"result", "wait", "cancel"}:
        with pytest.raises(type(exc)) as atrapada:
            await getattr(sesion, consumidor)()
        assert atrapada.value is exc
        assert exception_forbids_rollback(atrapada.value)
    elif consumidor == "returncode":
        assert sesion.returncode is None

    assert sesion.confirmed_terminal is False
    assert sesion.terminality_unknown is True
    assert sesion.terminal_state.value == "unknown"


@pytest.mark.parametrize("consumidor", ["wait", "terminate", "kill_wait", "captured_output", "propiedades"])
async def test_adaptador_preserva_terminalidad_y_veto(consumidor):
    sesion, desenlace, driver = _sesion()
    proceso = BrokeredDynDOLODProcess(sesion)
    exc = _error("timeout")
    desenlace.set_exception(exc)
    await asyncio.gather(driver, return_exceptions=True)

    if consumidor != "propiedades":
        with pytest.raises(type(exc)) as atrapada:
            if consumidor == "kill_wait":
                proceso.kill()
                await proceso.wait()
            else:
                await getattr(proceso, consumidor)()
        assert exception_forbids_rollback(atrapada.value)
    assert proceso.confirmed_terminal is False
    assert proceso.terminality_unknown is True
    assert proceso.terminal_state.value == "unknown"


def _resultado() -> VfsJobResult:
    return VfsJobResult.from_dict(
        {
            "protocol_version": 1,
            "job_id": "job",
            "success": True,
            "message": "",
            "exit_code": 0,
            "stdout": "",
            "stderr": "",
            "outputs": [],
            "rollback_state": "not_required",
            "attestation": None,
            "tool_result": {},
        }
    )


async def test_tool_exit_solo_conserva_estado_explicito_pending():
    sesion, desenlace, driver = _sesion()
    try:
        sesion._aplicar_evento(VfsToolExitEvent(job_id="job", exit_code=0))
        sesion._resultado_futuro.set_result(_resultado())
        assert sesion.terminal_state.value == "pending"
        assert sesion.confirmed_terminal is False
        assert sesion.terminality_unknown is False
        assert sesion.returncode is None
        assert driver.done() is False
    finally:
        desenlace.set_result(_resultado())
        await driver


@pytest.mark.parametrize("modo", ["exito", "timeout_confirmado", "worker_desconectado_confirmado"])
async def test_driver_terminado_con_fence_limpio_es_confirmed_antes_de_consumirlo(modo):
    sesion, desenlace, driver = _sesion()
    if modo == "exito":
        desenlace.set_result(_resultado())
    else:
        desenlace.set_exception(
            VfsJobTimeoutError("timeout confirmado") if modo == "timeout_confirmado" else RuntimeError("worker muerto")
        )
    await asyncio.gather(driver, return_exceptions=True)
    assert sesion.terminal_state.value == "confirmed"
    assert sesion.confirmed_terminal is True
    assert sesion.terminality_unknown is False


@pytest.mark.parametrize("consumidor", ["cancel", "terminate", "kill_wait"])
async def test_fallo_directo_de_teardown_marca_error_veta_rollback_y_no_se_borra_al_repetir(consumidor):
    error = OSError("fallo directo de cierre")
    llamadas = 0

    async def cancelar():
        nonlocal llamadas
        llamadas += 1
        desenlace.set_exception(error)
        raise error

    sesion, desenlace, driver = _sesion(cancelar)
    proceso = BrokeredDynDOLODProcess(sesion)
    for _ in range(2):
        with pytest.raises(OSError) as atrapada:
            if consumidor == "cancel":
                await sesion.cancel()
            elif consumidor == "terminate":
                await proceso.terminate()
            else:
                proceso.kill()
                await proceso.wait()
        assert atrapada.value is error
        assert exception_forbids_rollback(atrapada.value)
        assert sesion.terminal_state.value == "unknown"
        assert sesion.returncode is None
    await asyncio.gather(driver, return_exceptions=True)
    sesion._resultado_futuro.exception()
    assert llamadas == 1


async def test_error_de_protocolo_no_oculta_veto_del_driver():
    sesion, desenlace, driver = _sesion()
    sesion._cola_eventos.put_nowait(VfsToolStartedEvent(job_id="job", tool_pid=456))
    desenlace.set_exception(_error("timeout"))
    await asyncio.gather(driver, return_exceptions=True)
    with pytest.raises(Exception) as atrapada:
        await sesion.result()
    assert exception_forbids_rollback(atrapada.value)
    assert sesion.terminal_state.value == "unknown"
    if sesion._cancelacion is not None:
        await sesion._cancelacion
    with contextlib.suppress(BaseException):
        sesion._resultado_futuro.exception()


def test_censo_de_consumidores_de_sesion_vfs_no_deja_hermanos_sin_matriz():
    """Un adaptador o apertura nueva obliga a extender la matriz de comportamiento."""
    raiz = pathlib.Path(__file__).parents[1]
    encontrados = set()
    for arbol in (raiz / "sky_claw", raiz / "scripts"):
        for archivo in arbol.rglob("*.py"):
            contenido = archivo.read_text(encoding="utf-8-sig")
            if not any(
                nombre in contenido for nombre in ("open_session", "VfsProcessSession", "BrokeredDynDOLODProcess")
            ):
                continue
            for nodo in ast.walk(ast.parse(contenido)):
                if not isinstance(nodo, ast.Call):
                    continue
                nombre = (
                    nodo.func.attr
                    if isinstance(nodo.func, ast.Attribute)
                    else nodo.func.id
                    if isinstance(nodo.func, ast.Name)
                    else None
                )
                if nombre in {"open_session", "VfsProcessSession", "BrokeredDynDOLODProcess"}:
                    encontrados.add((archivo.relative_to(raiz).as_posix(), nombre))
    assert encontrados == {
        ("sky_claw/local/mo2/vfs_broker.py", "VfsProcessSession"),
        ("sky_claw/local/mo2/brokered_dyndolod.py", "open_session"),
        ("sky_claw/local/mo2/brokered_dyndolod.py", "BrokeredDynDOLODProcess"),
        # El controlador del candidato exige enum confirmado + evento nativo;
        # la matriz test_wb315_candidate_lab enumera sus vetos de restauración.
        ("sky_claw/local/mo2/wb315_candidate_lab.py", "open_session"),
        # NGIO sigue siendo consumidor aunque RC6 rechace su admisión: test_vfs_ngio_session
        # distingue no remitido, cierre probado y terminalidad desconocida con veto.
        ("sky_claw/local/tools/grass_cache_runner.py", "open_session"),
    }


@pytest.mark.parametrize("falla_teardown", [False, True])
@pytest.mark.parametrize("origen", ["cancelacion", "timeout", "resultado"])
async def test_driver_cancelado_conserva_prueba_del_broker_antes_de_perder_cancelled_error(
    tmp_path, monkeypatch, falla_teardown, origen
):
    """Task.cancelled() no conserva atributos: la prueba debe publicarse en el origen."""
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path / "estado")
    futuro = asyncio.get_running_loop().create_future()
    terminal = asyncio.get_running_loop().create_future()
    sesion = VfsProcessSession(
        job_id="job",
        job_object=generar_nombre_de_job(),
        result_future=futuro,
        event_queue=asyncio.Queue(),
        cancelar=AsyncMock(),
    )
    error = VfsTeardownDeadlineError("no se demostró salida")
    monkeypatch.setattr(broker, "_send_bridge", AsyncMock())
    error_inicial = {
        "cancelacion": asyncio.CancelledError(),
        "timeout": TimeoutError(),
        "resultado": RuntimeError("resultado inválido"),
    }[origen]
    monkeypatch.setattr(broker, "_await_job_completion", AsyncMock(side_effect=error_inicial))
    monkeypatch.setattr(broker, "_send_cancel", AsyncMock(side_effect=error if falla_teardown else None))
    monkeypatch.setattr(broker, "_await_worker_exit", AsyncMock(side_effect=error if falla_teardown else None))
    monkeypatch.setattr(broker, "_limpiar_registro", AsyncMock())
    await broker._instance_lock.acquire()
    driver = asyncio.create_task(
        broker._conducir_sesion(
            sesion,
            mensaje_launch={},
            result_future=futuro,
            exit_future=terminal,
            manifest_path=tmp_path / "job.json",
            timeout=1,
        )
    )
    sesion._vincular_driver(driver)
    await asyncio.gather(driver, return_exceptions=True)

    assert driver.cancelled() is (origen == "cancelacion")
    assert sesion.terminality_unknown is falla_teardown
    assert sesion.confirmed_terminal is not falla_teardown
    if falla_teardown:
        assert sesion._estado.teardown_error is not None
        assert getattr(sesion._estado.teardown_error, "teardown_error", None) is error
        with pytest.raises(BaseException) as atrapada:
            await sesion.cancel()
        assert exception_forbids_rollback(atrapada.value)


@pytest.mark.parametrize("origen", ["cancelacion", "timeout", "resultado"])
async def test_error_inesperado_de_teardown_del_driver_tambien_es_unknown(tmp_path, monkeypatch, origen):
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path / "estado")
    futuro = asyncio.get_running_loop().create_future()
    terminal = asyncio.get_running_loop().create_future()
    sesion = VfsProcessSession(
        job_id="job",
        job_object=generar_nombre_de_job(),
        result_future=futuro,
        event_queue=asyncio.Queue(),
        cancelar=AsyncMock(),
    )
    inicial = {
        "cancelacion": asyncio.CancelledError(),
        "timeout": TimeoutError(),
        "resultado": RuntimeError("resultado inválido"),
    }[origen]
    error = OSError("falló la espera o cierre de teardown")
    monkeypatch.setattr(broker, "_send_bridge", AsyncMock())
    monkeypatch.setattr(broker, "_await_job_completion", AsyncMock(side_effect=inicial))
    monkeypatch.setattr(broker, "_send_cancel", AsyncMock(side_effect=error))
    monkeypatch.setattr(broker, "_await_worker_exit", AsyncMock(side_effect=error))
    monkeypatch.setattr(broker, "_limpiar_registro", AsyncMock())
    await broker._instance_lock.acquire()
    driver = asyncio.create_task(
        broker._conducir_sesion(
            sesion,
            mensaje_launch={},
            result_future=futuro,
            exit_future=terminal,
            manifest_path=tmp_path / "job.json",
            timeout=1,
        )
    )
    sesion._vincular_driver(driver)
    await asyncio.gather(driver, return_exceptions=True)
    assert sesion.terminal_state.value == "unknown"
    with pytest.raises(BaseException) as atrapada:
        await sesion.result()
    assert exception_forbids_rollback(atrapada.value)
    assert getattr(atrapada.value, "teardown_error", None) is error
    if futuro.done() and not futuro.cancelled():
        futuro.exception()


@pytest.mark.parametrize("origen", ["cancelacion", "timeout", "resultado"])
async def test_submit_hermano_tambien_preserva_veto_ante_teardown_inesperado(tmp_path, monkeypatch, origen):
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path / "estado")
    futuro = asyncio.get_running_loop().create_future()
    terminal = asyncio.get_running_loop().create_future()
    job = VfsJob.create(
        instance_id="instancia",
        profile="Prueba",
        tool_id="health",
        payload={},
        timeout_seconds=1,
        expected_fingerprint="a" * 64,
        mutation_targets=(),
    )
    inicial = {
        "cancelacion": asyncio.CancelledError(),
        "timeout": TimeoutError(),
        "resultado": RuntimeError("resultado inválido"),
    }[origen]
    error = OSError("falló el teardown de submit")
    monkeypatch.setattr(broker, "_precondiciones", Mock(return_value=broker._server))  # admisión real, no salteada
    monkeypatch.setattr(broker, "_bridge_launch_provider", JOB_LIST_V1)  # bridge que declaró JobList en su hello
    monkeypatch.setattr(broker, "wait_until_ready", AsyncMock())
    monkeypatch.setattr(broker, "_escribir_manifiesto", AsyncMock(return_value=tmp_path / "job.json"))
    monkeypatch.setattr(broker, "_registrar_job", Mock(return_value=(futuro, terminal)))
    monkeypatch.setattr(broker, "_mensaje_de_launch", Mock(return_value={}))
    monkeypatch.setattr(broker, "_send_bridge", AsyncMock())
    monkeypatch.setattr(broker, "_await_job_completion", AsyncMock(side_effect=inicial))
    monkeypatch.setattr(broker, "_send_cancel", AsyncMock(side_effect=error))
    monkeypatch.setattr(broker, "_await_worker_exit", AsyncMock(side_effect=error))
    monkeypatch.setattr(broker, "_limpiar_registro", AsyncMock())
    with pytest.raises(BaseException) as atrapada:
        await broker.submit(job, challenge=None, virtual_data_dir=tmp_path, mo2_root=tmp_path)
    assert exception_forbids_rollback(atrapada.value)
    assert getattr(atrapada.value, "teardown_error", None) is error


@pytest.mark.parametrize("confirmado", [False, True])
async def test_rollback_del_consumidor_solo_restaura_tras_terminalidad_confirmada(tmp_path, confirmado):
    sesion, desenlace, driver = _sesion()
    error = VfsJobTimeoutError("se agotó el tiempo")
    if not confirmado:
        mark_unknown_terminality(error)
    desenlace.set_exception(error)
    await asyncio.gather(driver, return_exceptions=True)
    salida = tmp_path / "salida"
    salida.mkdir()
    (salida / "original.txt").write_text("original", encoding="utf-8")
    rollback = DirectoryRollback(salida)
    with pytest.raises(VfsJobTimeoutError):
        async with rollback:
            salida.mkdir()
            (salida / "nuevo.txt").write_text("mutado", encoding="utf-8")
            await sesion.result()
    assert rollback.rollback_completed is confirmado
    assert (salida / "original.txt").exists() is confirmado
    assert (salida / "nuevo.txt").exists() is not confirmado
    assert sesion.confirmed_terminal is confirmado
    assert sesion.terminality_unknown is not confirmado


@pytest.mark.parametrize("origen", ["timeout", "resultado"])
async def test_cleanup_del_driver_no_abre_ventana_de_falso_confirmed(tmp_path, monkeypatch, origen):
    """El tracking puede desaparecer antes de que termine el finally del driver."""
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path / "estado")
    futuro = asyncio.get_running_loop().create_future()
    terminal = asyncio.get_running_loop().create_future()
    sesion = VfsProcessSession(
        job_id="job",
        job_object=generar_nombre_de_job(),
        result_future=futuro,
        event_queue=asyncio.Queue(),
        cancelar=AsyncMock(),
    )
    limpieza_iniciada = asyncio.Event()
    liberar_limpieza = asyncio.Event()

    async def limpiar(*_args):
        limpieza_iniciada.set()
        await liberar_limpieza.wait()

    inicial = TimeoutError() if origen == "timeout" else RuntimeError("resultado inválido")
    error = VfsTeardownDeadlineError("sin prueba terminal")
    monkeypatch.setattr(broker, "_send_bridge", AsyncMock())
    monkeypatch.setattr(broker, "_await_job_completion", AsyncMock(side_effect=inicial))
    monkeypatch.setattr(broker, "_send_cancel", AsyncMock(side_effect=error))
    monkeypatch.setattr(broker, "_await_worker_exit", AsyncMock(side_effect=error))
    monkeypatch.setattr(broker, "_limpiar_registro", limpiar)
    await broker._instance_lock.acquire()
    driver = asyncio.create_task(
        broker._conducir_sesion(
            sesion,
            mensaje_launch={},
            result_future=futuro,
            exit_future=terminal,
            manifest_path=tmp_path / "job.json",
            timeout=1,
        )
    )
    sesion._vincular_driver(driver)
    try:
        await limpieza_iniciada.wait()
        assert not driver.done()
        assert sesion.terminal_state.value == "unknown"
        with pytest.raises(Exception) as atrapada:
            await sesion.cancel()
        assert exception_forbids_rollback(atrapada.value)
        assert sesion.confirmed_terminal is False
    finally:
        liberar_limpieza.set()
        await asyncio.gather(driver, return_exceptions=True)
