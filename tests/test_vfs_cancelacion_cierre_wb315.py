"""Contrato de cierre de WB315 con el broker real y pares IPC autenticados de prueba."""

from __future__ import annotations

import asyncio
import contextlib
import pathlib

import pytest

from sky_claw.local.mo2 import vfs_broker
from sky_claw.local.mo2.vfs_contracts import VFS_PROTOCOL_VERSION, VfsJob
from sky_claw.local.mo2.vfs_ipc import read_authenticated_message, write_authenticated_message
from tests.test_vfs_broker import _conectar_bridge, _entorno, _leer_descriptor


@contextlib.asynccontextmanager
async def _cancelando(
    tmp_path: pathlib.Path,
    *,
    herramienta="wrye_bash",
    proveedor="job_list_v1",
    plazo=12.0,
    supervisar=True,
    perdida=0.25,
    reservar=False,
):
    """El worker se conecta de verdad. Sólo se simulan el motor y el Job de Windows."""
    _, _, challenge, base = _entorno(tmp_path)
    job = VfsJob.create(
        instance_id=base.instance_id,
        profile=base.profile,
        tool_id=herramienta,
        payload={"run_root": str(tmp_path), "request_sha256": "a" * 64, "expected_plugins": ["Skyrim.esm"]}
        if herramienta == "wrye_bash"
        else {},
        timeout_seconds=10,
        expected_fingerprint=base.expected_fingerprint,
        mutation_targets=(),
    )
    broker = vfs_broker.VfsExecutionBroker(
        instance_id=job.instance_id,
        state_dir=tmp_path / "state",
        descriptor_hardener=lambda _: None,
        connected_worker_exit_deadline_seconds=plazo,
        fence_grace_seconds=perdida,
    )
    await broker.start()
    writers = []
    tareas = []
    resultado, salida = broker._registrar_job(job, challenge)
    identidad = {"job_id": job.job_id, "job_object": broker._job_objects[job.job_id]}
    trama = {"protocol_version": VFS_PROTOCOL_VERSION, **identidad}
    try:
        lector, bridge, secreto = await _conectar_bridge(broker, proveedor=proveedor)
        writers.append(bridge)
        descriptor = _leer_descriptor(broker)
        respuestas, worker = await asyncio.open_connection(descriptor["host"], descriptor["port"])
        writers.append(worker)
        await write_authenticated_message(
            worker,
            {
                **trama,
                "type": "hello",
                "role": "worker",
                "instance_id": job.instance_id,
                "supervision_fence": True,
                "session_id": descriptor["session_id"],
            },
            secreto,
        )
        assert (await read_authenticated_message(respuestas, secreto))["type"] == "hello_ack"
        async with broker._write_lock if reservar else contextlib.nullcontext():
            if supervisar:
                await write_authenticated_message(
                    bridge, {**trama, "type": "launch_ack", "containment": proveedor}, secreto
                )
                if reservar:
                    while job.job_id not in broker._supervised_sent:
                        await asyncio.sleep(0)
                else:
                    assert (await read_authenticated_message(respuestas, secreto))["type"] == "supervised"
                assert (await broker.next_event())["type"] == "launch_ack"
            peticion = asyncio.create_task(broker._send_cancel(job.job_id))
            tareas.append(peticion)
            if reservar:
                while job.job_id not in broker._termination_tasks:
                    await asyncio.sleep(0)
        orden = await read_authenticated_message(respuestas, secreto)
        assert orden["type"] == "cancel" and orden["job_id"] == job.job_id
        fuerza = asyncio.create_task(read_authenticated_message(lector, secreto))
        tareas.append(fuerza)

        async def confirmar(**cambio):
            await write_authenticated_message(
                worker,
                {
                    **orden,
                    "type": "cancel_completed",
                    **cambio,
                },
                secreto,
            )
            if cambio:
                assert await respuestas.read(1) == b""
            else:
                assert (await read_authenticated_message(respuestas, secreto)) == {
                    "protocol_version": VFS_PROTOCOL_VERSION,
                    "type": "cancel_completed_ack",
                    "job_id": job.job_id,
                }

        async def terminar(**cambio):
            await write_authenticated_message(
                bridge,
                {
                    **trama,
                    "type": "event",
                    "event": "worker_exit",
                    "job_empty": True,
                    "wait_ok": True,
                    "exit_code": 2,
                    "job_empty_without_termination": True,
                    **cambio,
                },
                secreto,
            )

        yield confirmar, terminar, fuerza, peticion, salida, broker, bridge, identidad
    finally:
        for escritor in writers:
            escritor.close()
            await escritor.wait_closed()
        await asyncio.gather(*tareas, return_exceptions=True)
        await broker._limpiar_registro(job.job_id, tmp_path / "sin-manifiesto", resultado)
        await broker.close()


async def test_wb315_acuse_no_es_salida_y_no_justifica_interrumpir_la_limpieza(tmp_path: pathlib.Path) -> None:
    async with asyncio.timeout(10), _cancelando(tmp_path) as caso:
        confirmar, terminar, fuerza, peticion, salida, broker, _, _ = caso
        await confirmar()
        await terminar(job_object="otro-intento")
        # Un cierre de onefile puede exceder los 0,5 s de recepción del acuse.
        await asyncio.wait({fuerza, peticion, salida}, timeout=1.0)
        assert not peticion.done() and not salida.done()
        assert not fuerza.done(), "el broker ordenó terminar el Job durante el cierre cooperativo"
        await terminar()
        await peticion
        assert salida.result() == 2
        assert (await broker.next_event())["cooperative_cancel_confirmed"] is True
        assert broker.quarantine_reason is None
        assert not fuerza.done()


@pytest.mark.parametrize("modo", ["silencio", "token", "otro_job", "previo", "otro_consumidor", "stock"])
async def test_sin_acuse_vigente_de_wb315_supervisado_se_mantiene_el_limite_original(
    tmp_path: pathlib.Path, modo: str
) -> None:
    async with (
        asyncio.timeout(10),
        _cancelando(
            tmp_path,
            herramienta="health" if modo in ("otro_consumidor", "stock") else "wrye_bash",
            proveedor="late_assign_v1" if modo == "stock" else "job_list_v1",
            supervisar=modo != "previo",
        ) as caso,
    ):
        confirmar, terminar, fuerza, peticion, salida, broker, _, identidad = caso
        if modo == "token":
            await confirmar(cancel_token="inválido")
        elif modo == "otro_job":
            await confirmar(job_id="ajeno")
        elif modo != "silencio":
            await confirmar()
        assert await asyncio.wait_for(fuerza, timeout=2) == {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "type": "cancel",
            **identidad,
        }
        assert not peticion.done() and not salida.done()
        await terminar(job_empty_without_termination=False)
        await peticion
        assert "cooperative_cancel_confirmed" not in await broker.next_event()


async def test_wb315_plazo_absoluto_reserva_tiempo_para_el_bridge_y_exige_salida(tmp_path: pathlib.Path) -> None:
    async with asyncio.timeout(5), _cancelando(tmp_path, plazo=2.4) as caso:
        confirmar, _, fuerza, peticion, salida, broker, _, identidad = caso
        await confirmar()
        assert (await asyncio.wait_for(fuerza, timeout=2))["job_object"] == identidad["job_object"]
        assert not peticion.done() and not salida.done()
        with pytest.raises(vfs_broker.VfsTeardownDeadlineError):
            await peticion
        assert broker.quarantine_reason


async def test_wb315_perder_el_bridge_con_acuse_nunca_habilita_rollback(tmp_path: pathlib.Path) -> None:
    async with asyncio.timeout(5), _cancelando(tmp_path) as caso:
        confirmar, _, _, peticion, _, broker, bridge, _ = caso
        await confirmar()
        bridge.close()
        await bridge.wait_closed()
        with pytest.raises(vfs_broker.VfsBridgeLostTeardownError):
            await peticion
        assert broker.quarantine_reason


async def test_wb315_si_falla_el_envio_del_acuse_no_hay_gracia_de_limpieza(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fallar_acuse(writer, message, secret):
        if message["type"] == "cancel_completed_ack":
            raise ConnectionError("el worker perdió la conexión")
        await write_authenticated_message(writer, message, secret)

    monkeypatch.setattr(vfs_broker, "write_authenticated_message", fallar_acuse)
    async with asyncio.timeout(10), _cancelando(tmp_path) as caso:
        confirmar, terminar, fuerza, peticion, salida, broker, _, identidad = caso
        with pytest.raises(vfs_broker.VfsFrameError):
            await confirmar()
        assert (await asyncio.wait_for(fuerza, timeout=2))["job_object"] == identidad["job_object"]
        assert not peticion.done() and not salida.done()
        await terminar(job_empty_without_termination=False, exit_code=1)
        await peticion
        assert "cooperative_cancel_confirmed" not in await broker.next_event()


async def _salida_reconectada(bridge, secreto, identidad, *, cooperativa=False):
    await write_authenticated_message(
        bridge,
        {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "type": "event",
            "event": "worker_exit",
            "job_empty": True,
            "wait_ok": True,
            "exit_code": 2,
            "job_empty_without_termination": cooperativa,
            **identidad,
        },
        secreto,
    )


async def test_wb315_reconexion_durante_el_envio_diferido_conserva_una_orden(tmp_path: pathlib.Path) -> None:
    # El bridge cae mientras onefile todavía puede salir. La desconexión atraviesa
    # el límite de limpieza de 5 segundos. No hubo transporte al cual escribir.
    async with asyncio.timeout(18), _cancelando(tmp_path, perdida=10) as caso:
        confirmar, _, fuerza, peticion, salida, broker, bridge, identidad = caso
        reloj = asyncio.get_running_loop()
        await confirmar()
        inicio = reloj.time()
        await asyncio.wait({fuerza, peticion}, timeout=1)
        assert not fuerza.done() and not peticion.done()
        bridge.close()
        await bridge.wait_closed()
        await asyncio.wait_for(broker._bridge_lost.wait(), timeout=1)
        assert reloj.time() - inicio < 4
        # La única ventana de gracia es la de la solicitud original.
        await asyncio.wait({peticion, salida}, timeout=max(0, inicio + 5.25 - reloj.time()))
        assert not peticion.done() and not salida.done()
        lector, nuevo, secreto = await _conectar_bridge(broker)
        try:
            orden = asyncio.create_task(read_authenticated_message(lector, secreto))
            try:
                await asyncio.wait({orden}, timeout=1)
                recibida = orden.result() if orden.done() else None
                assert not peticion.done() and not salida.done()
                await _salida_reconectada(nuevo, secreto, identidad, cooperativa=recibida is None)
                await peticion
                assert recibida == {"protocol_version": VFS_PROTOCOL_VERSION, "type": "cancel", **identidad}
                assert salida.result() == 2
                assert "cooperative_cancel_confirmed" not in await broker.next_event()
                assert broker.quarantine_reason is None
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(lector.read(1), timeout=0.1)
            finally:
                orden.cancel()
                await asyncio.gather(orden, return_exceptions=True)
        finally:
            nuevo.close()
            await nuevo.wait_closed()


@contextlib.asynccontextmanager
async def _arrancando(tmp_path, *, herramienta="wrye_bash", confirmar=True, plazo=6.0):
    """La extracción onefile puede seguir en curso al vencer el plazo del trabajo."""
    _, _, challenge, base = _entorno(tmp_path)
    job = VfsJob.create(
        instance_id=base.instance_id,
        profile=base.profile,
        tool_id=herramienta,
        payload={"run_root": str(tmp_path), "request_sha256": "a" * 64, "expected_plugins": ["Skyrim.esm"]}
        if herramienta == "wrye_bash"
        else {},
        timeout_seconds=0.6,
        expected_fingerprint=base.expected_fingerprint,
        mutation_targets=(),
    )
    broker = vfs_broker.VfsExecutionBroker(
        instance_id=job.instance_id,
        state_dir=tmp_path / "state",
        descriptor_hardener=lambda _: None,
        connected_worker_exit_deadline_seconds=plazo,
    )
    await broker.start()
    resultado, salida = broker._registrar_job(job, challenge)
    identidad = {"job_id": job.job_id, "job_object": broker._job_objects[job.job_id]}
    trama = {"protocol_version": VFS_PROTOCOL_VERSION, **identidad}
    tareas = []
    canales = []
    try:
        lector, bridge, secreto = await _conectar_bridge(broker)
        canales.append(bridge)
        if confirmar:
            await write_authenticated_message(
                bridge, {**trama, "type": "launch_ack", "containment": "job_list_v1"}, secreto
            )
            assert (await broker.next_event())["type"] == "launch_ack"
            assert job.job_id in broker._launch_acked
        fuerza = asyncio.create_task(read_authenticated_message(lector, secreto))
        peticion = asyncio.create_task(broker._send_cancel(job.job_id))
        tareas.extend([fuerza, peticion])
        while job.job_id not in broker._termination_tasks:
            await asyncio.sleep(0)

        async def conectar(*, objeto=None):
            descriptor = _leer_descriptor(broker)
            respuestas, worker = await asyncio.open_connection(descriptor["host"], descriptor["port"])
            canales.append(worker)
            await write_authenticated_message(
                worker,
                {
                    **trama,
                    "job_object": objeto or identidad["job_object"],
                    "type": "hello",
                    "role": "worker",
                    "instance_id": job.instance_id,
                    "supervision_fence": True,
                    "session_id": descriptor["session_id"],
                },
                secreto,
            )
            return respuestas, worker

        yield conectar, fuerza, peticion, salida, broker, bridge, secreto, identidad
    finally:
        # Acotar la desconexión del doble cuando una aserción aborta el ensayo.
        if not salida.done():
            salida.set_exception(ConnectionError("fin de la prueba con par sintético"))
            salida.exception()
        for canal in canales:
            canal.close()
            await canal.wait_closed()
        for tarea in tareas:
            if not tarea.done():
                tarea.cancel()
        await asyncio.gather(*tareas, return_exceptions=True)
        await broker._limpiar_registro(job.job_id, tmp_path / "sin-manifiesto", resultado)
        await broker.close()


@pytest.mark.parametrize("token_valido", [True, False])
async def test_wb315_vencido_antes_de_hello_solo_permite_cancelar(tmp_path: pathlib.Path, token_valido: bool) -> None:
    async with asyncio.timeout(10), _arrancando(tmp_path) as caso:
        conectar, fuerza, peticion, salida, broker, bridge, secreto, identidad = caso
        # Primero se presenta un worker de otro intento. No debe tomar el canal reservado.
        ajeno, _ = await conectar(objeto="otro-intento")
        assert await ajeno.read(1) == b""
        await asyncio.wait({fuerza}, timeout=0.7)
        assert not fuerza.done(), "se terminó el Job durante la extracción, antes del hello"
        assert not peticion.done() and not salida.done()
        respuestas, worker = await conectar()
        assert (await read_authenticated_message(respuestas, secreto))["type"] == "hello_ack"
        orden = await read_authenticated_message(respuestas, secreto)
        assert orden["type"] == "cancel" and orden["job_id"] == identidad["job_id"]
        assert identidad["job_id"] not in broker._supervised_sent
        token = orden["cancel_token"] if token_valido else "incorrecto"
        await write_authenticated_message(worker, {**orden, "type": "cancel_completed", "cancel_token": token}, secreto)
        if token_valido:
            assert (await read_authenticated_message(respuestas, secreto))["type"] == "cancel_completed_ack"
            await asyncio.wait({fuerza}, timeout=0.75)
            assert not fuerza.done()
        else:
            assert await respuestas.read(1) == b""
            assert (await asyncio.wait_for(fuerza, timeout=1))["job_object"] == identidad["job_object"]
        assert not peticion.done() and not salida.done()
        await _salida_reconectada(bridge, secreto, identidad, cooperativa=token_valido)
        await peticion
        event = await broker.next_event()
        assert event.get("cooperative_cancel_confirmed", False) is token_valido
        assert broker.quarantine_reason is None


@pytest.mark.parametrize("herramienta,confirmar", [("health", True), ("wrye_bash", False)])
async def test_la_espera_de_arranque_exige_wb315_y_launch_ack(
    tmp_path: pathlib.Path, herramienta: str, confirmar: bool
) -> None:
    async with asyncio.timeout(9), _arrancando(tmp_path, herramienta=herramienta, confirmar=confirmar) as caso:
        _, fuerza, peticion, salida, _, bridge, secreto, identidad = caso
        assert await asyncio.wait_for(fuerza, timeout=1) == {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "type": "cancel",
            **identidad,
        }
        assert not salida.done()
        await _salida_reconectada(bridge, secreto, identidad)
        await peticion


async def test_wb315_sin_hello_conserva_tiempo_para_el_bridge_y_exige_salida(tmp_path: pathlib.Path) -> None:
    async with asyncio.timeout(6), _arrancando(tmp_path, plazo=2.4) as caso:
        _, fuerza, peticion, salida, broker, _, _, identidad = caso
        assert (await asyncio.wait_for(fuerza, timeout=1.8))["job_object"] == identidad["job_object"]
        assert not salida.done()
        with pytest.raises(vfs_broker.VfsTeardownDeadlineError):
            await peticion
        assert broker.quarantine_reason


async def test_wb315_el_plazo_de_limpieza_cuenta_desde_la_solicitud(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Medir el límite que recibe la espera, sin alterar el reloj de asyncio.
    despacho = vfs_broker.VfsExecutionBroker._dispatch_cancel
    esperar = asyncio.wait
    reloj = asyncio.get_running_loop()
    limites = {}

    async def demorar(broker, job_id, mensaje, salida, deadline, *args, **kwargs):
        limites["mitad"] = deadline - 2
        await asyncio.sleep(0.4)
        return await despacho(broker, job_id, mensaje, salida, deadline, *args, **kwargs)

    async def observar(tareas, **kwargs):
        tarea = asyncio.current_task()
        if tarea is not None and tarea.get_name().startswith("vfs-cancel-send-") and kwargs.get("timeout") is not None:
            limites.setdefault("orden", reloj.time() + kwargs["timeout"])
        return await esperar(tareas, **kwargs)

    monkeypatch.setattr(vfs_broker.VfsExecutionBroker, "_dispatch_cancel", demorar)
    monkeypatch.setattr(asyncio, "wait", observar)
    async with asyncio.timeout(7), _cancelando(tmp_path, plazo=4.0) as caso:
        confirmar, terminar, fuerza, peticion, _, _, _, _ = caso
        await confirmar()
        await esperar({fuerza}, timeout=0.8)
        assert not fuerza.done()
        await terminar()
        await peticion
        assert limites["orden"] == pytest.approx(limites["mitad"], abs=0.07)


async def test_wb315_no_repite_cancel_si_el_drain_del_bridge_es_incierto(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ordenes = []

    async def error_tras_escribir(writer, mensaje, secreto):
        await write_authenticated_message(writer, mensaje, secreto)
        if mensaje["type"] == "cancel" and "job_object" in mensaje:
            ordenes.append(mensaje)
            raise ConnectionError("resultado de envío incierto")

    monkeypatch.setattr(vfs_broker, "write_authenticated_message", error_tras_escribir)
    async with asyncio.timeout(8), _cancelando(tmp_path, plazo=4, perdida=5) as caso:
        confirmar, _, fuerza, peticion, salida, broker, bridge, identidad = caso
        await confirmar()
        primera = await asyncio.wait_for(fuerza, timeout=3)
        assert primera["job_object"] == identidad["job_object"]
        bridge.close()
        await bridge.wait_closed()
        await asyncio.wait_for(broker._bridge_lost.wait(), timeout=1)
        lector, nuevo, secreto = await _conectar_bridge(broker)
        try:
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(lector.read(1), timeout=0.25)
            assert not salida.done() and not peticion.done()
            await _salida_reconectada(nuevo, secreto, identidad)
            await peticion
            assert ordenes == [primera]
        finally:
            nuevo.close()
            await nuevo.wait_closed()


async def test_wb315_cancel_durante_la_reserva_de_supervision_deja_limpiar(tmp_path: pathlib.Path) -> None:
    async with asyncio.timeout(8), _cancelando(tmp_path, reservar=True, plazo=6) as caso:
        confirmar, terminar, fuerza, peticion, salida, broker, _, _ = caso
        # El primer mensaje ya fue cancel. Ni siquiera la carrera por el lock debe autorizar el motor.
        await confirmar()
        await asyncio.wait({fuerza, peticion, salida}, timeout=1)
        prematura = fuerza.done()
        await terminar(job_empty_without_termination=not prematura)
        await peticion
        assert not prematura, "la reserva de supervised impidió limpiar tras cancelar"
        assert (await broker.next_event())["cooperative_cancel_confirmed"] is True
        assert salida.result() == 2 and broker.quarantine_reason is None


@pytest.mark.parametrize("fase", ["durante_acuse", "reconexion_efimera"])
async def test_wb315_conserva_orden_no_escrita_hasta_el_regreso_estable(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, fase: str
) -> None:
    async with asyncio.timeout(11), _cancelando(tmp_path, plazo=7, perdida=6) as caso:
        confirmar, _, fuerza, peticion, salida, broker, bridge, identidad = caso
        espera = broker._bridge_ready.wait
        emisor_esperando = asyncio.Event()
        efimero_listo = asyncio.Event()
        efimero_cerrado = asyncio.Event()
        reanudado = asyncio.Event()

        async def sincronizar():
            actual = asyncio.current_task()
            if actual is None or not actual.get_name().startswith("vfs-cancel-send-") or efimero_listo.is_set():
                return await espera()
            emisor_esperando.set()
            recibido = await espera()
            efimero_listo.set()
            await efimero_cerrado.wait()
            reanudado.set()
            return recibido

        if fase == "reconexion_efimera":
            monkeypatch.setattr(broker._bridge_ready, "wait", sincronizar)
            await confirmar()
            await asyncio.wait({fuerza}, timeout=0.8)
            assert not fuerza.done()
        bridge.close()
        await bridge.wait_closed()
        await asyncio.wait_for(broker._bridge_lost.wait(), timeout=1)
        if fase == "durante_acuse":
            await confirmar()
            await asyncio.wait({salida, peticion}, timeout=0.8)
        else:
            # B completa el saludo, despierta al emisor y cae antes de que éste se reanude.
            await asyncio.wait_for(emisor_esperando.wait(), timeout=4)
            _, efimero, _ = await _conectar_bridge(broker)
            try:
                await asyncio.wait_for(efimero_listo.wait(), timeout=1)
            finally:
                efimero.close()
                await efimero.wait_closed()
            await asyncio.wait_for(broker._bridge_lost.wait(), timeout=1)
            efimero_cerrado.set()
            await asyncio.wait_for(reanudado.wait(), timeout=1)
        assert not salida.done() and not peticion.done()
        lector, estable, secreto = await _conectar_bridge(broker)
        try:
            orden = asyncio.create_task(read_authenticated_message(lector, secreto))
            try:
                await asyncio.wait({orden}, timeout=1)
                recibida = orden.result() if orden.done() else None
                await _salida_reconectada(estable, secreto, identidad, cooperativa=recibida is None)
                await peticion
                assert recibida == {"protocol_version": VFS_PROTOCOL_VERSION, "type": "cancel", **identidad}
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(lector.read(1), timeout=0.1)
                assert salida.result() == 2 and broker.quarantine_reason is None
            finally:
                orden.cancel()
                await asyncio.gather(orden, return_exceptions=True)
        finally:
            estable.close()
            await estable.wait_closed()


async def test_wb315_timeout_real_en_apertura_con_worker_tardio_sin_ejecutar(tmp_path: pathlib.Path) -> None:
    """Usar el reloj, apertura, manifiesto y worker reales. Se simulan MO2 y la prueba del Job."""
    from dataclasses import replace

    from sky_claw.local.mo2.vfs_worker import run_worker_session
    from tests.test_vfs_fence_de_supervision import _hasta, _manifiesto, _prueba_de_job

    manifiesto = _manifiesto(tmp_path, tool_id="wrye_bash")
    job = replace(manifiesto.job, timeout_seconds=0.6)
    broker = vfs_broker.VfsExecutionBroker(
        instance_id=job.instance_id,
        state_dir=tmp_path / "state",
        descriptor_hardener=lambda _: None,
        connected_worker_exit_deadline_seconds=8.0,
    )
    invocaciones = []

    async def prohibido(*args, **kwargs):
        invocaciones.append("motor o proceso de comprobación")
        raise AssertionError("no se puede iniciar la herramienta después de vencer")

    async with asyncio.timeout(14):
        await broker.start()
        lector, bridge, secreto = await _conectar_bridge(broker)
        sesion = asyncio.create_task(
            broker.open_session(
                job,
                challenge=manifiesto.challenge,
                mo2_root=manifiesto.mo2_root,
                virtual_data_dir=manifiesto.virtual_data_dir,
            )
        )
        try:
            lanzamiento = await read_authenticated_message(lector, secreto)
            assert lanzamiento["type"] == "launch_worker" and lanzamiento["job_id"] == job.job_id
            identidad = {"job_id": job.job_id, "job_object": lanzamiento["job_object"]}
            await write_authenticated_message(
                bridge,
                {
                    "protocol_version": VFS_PROTOCOL_VERSION,
                    "type": "launch_ack",
                    "containment": "job_list_v1",
                    **identidad,
                },
                secreto,
            )
            assert (await broker.next_event())["type"] == "launch_ack"
            await _hasta(lambda: job.job_id in broker._termination_tasks)
            assert not sesion.done()
            resultado = await run_worker_session(
                manifest_path=broker._jobs_dir / f"{job.job_id}.json",
                descriptor_path=broker.descriptor_path,
                expected_job_id=job.job_id,
                session_handlers={"wrye_bash": prohibido},
                grandchild_probe=prohibido,
                job_identity=_prueba_de_job(identidad["job_object"]),
            )
            assert resultado is None and not invocaciones and job.job_id not in broker._supervised_sent
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(lector.read(1), timeout=0.7)
            assert not sesion.done()
            await _salida_reconectada(bridge, secreto, identidad, cooperativa=True)
            with pytest.raises(vfs_broker.VfsJobTimeoutError) as error:
                await sesion
            assert error.value.fase == "arranque" and set(error.value.hitos) == {"launch_ack"}
            prueba = vfs_broker.sesion_fallida_confirmada(error.value, job_id=job.job_id)
            assert prueba is not None and prueba.job_object == identidad["job_object"]
            assert (await broker.next_event())["cooperative_cancel_confirmed"] is True
            assert broker.quarantine_reason is None and job.job_id not in broker._cierres_wb
        finally:
            bridge.close()
            await bridge.wait_closed()
            sesion.cancel()
            await asyncio.gather(sesion, return_exceptions=True)
            await broker.close()
