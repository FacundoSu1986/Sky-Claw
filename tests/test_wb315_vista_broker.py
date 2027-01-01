"""Contrato de lectura de la sesión de MO2. Broker real con un par local de prueba."""

from __future__ import annotations

import asyncio
import base64
import contextlib

import pytest

from sky_claw.local.mo2.bridge_bundle import digest_del_bundle_del_producto
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import runtime
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_activa as viva
from sky_claw.local.mo2.vfs_broker import VfsBrokerError, VfsExecutionBroker, vfs_instance_id
from sky_claw.local.mo2.vfs_ipc import read_authenticated_message, write_authenticated_message
from tests.test_vfs_broker import _leer_descriptor
from tests.test_wb315_vista_activa import PERFIL, RUTAS, consultar_en_qt, escenario


@contextlib.asynccontextmanager
async def conexion(broker, proveedor="late_assign_v1"):
    descriptor = _leer_descriptor(broker)
    clave = base64.urlsafe_b64decode(descriptor["token"])
    entrada, salida = await asyncio.open_connection(descriptor["host"], descriptor["port"])

    async def leer(*, escucha_continua=False):
        # El doble residente espera también mientras no hay ninguna solicitud en curso.
        # Cada petición sigue limitada por el broker. El dueño cancela la escucha al salir.
        if escucha_continua:
            return await read_authenticated_message(entrada, clave)
        return await asyncio.wait_for(read_authenticated_message(entrada, clave), timeout=4)

    async def enviar(evento):
        await write_authenticated_message(salida, evento, clave)

    try:
        await enviar(
            runtime.bridge_hello(
                instance_id=descriptor["instance_id"],
                session_id=descriptor["session_id"],
                bundle_digest=digest_del_bundle_del_producto(),
                launch_provider=proveedor,
            )
        )
        assert (await leer())["type"] == "hello_ack"
        await broker.wait_until_ready(timeout=2)
        yield leer, enviar, salida
    finally:
        salida.close()
        await salida.wait_closed()


@contextlib.asynccontextmanager
async def instancia(raiz, mo, proveedor="late_assign_v1"):
    broker = VfsExecutionBroker(
        instance_id=vfs_instance_id(mo), mo2_root=mo, state_dir=raiz / "estado", descriptor_hardener=lambda _p: None
    )
    await broker.start()
    try:
        async with conexion(broker, proveedor) as canal:
            yield broker, canal
    finally:
        await broker.close()


async def test_lectura_autenticada_de_la_misma_sesion_no_lanza_nada(tmp_path):
    mo, juego, org, vista = escenario(tmp_path)
    async with instancia(tmp_path, mo) as (b, (leer, enviar, _)):

        async def responder():
            peticion = await leer()
            assert peticion["type"] == "health" and peticion["wb315"]["rutas"] == RUTAS
            await enviar(consultar_en_qt(mo, org, peticion))

        async with b.prestamo_etapa6(construir=False):
            respuesta = asyncio.create_task(responder())
            turno, huella = await b.consultar_vista_wb315(mo, PERFIL, RUTAS, timeout=3)
            await respuesta
            assert turno == 1 and huella == viva.huella(mo, juego, vista)
        assert b.quarantine_reason is None and not b.trabajo_en_curso
        assert not b._pending and not b._worker_exit and b._events.empty()
        assert not list((tmp_path / "estado/jobs").rglob("*.json"))


@pytest.mark.parametrize("caso", ["sin_reserva", "otra_instancia", "otro_proveedor", "cuarentena", "tiempo", "perfil"])
async def test_no_emite_consultas_sin_titular_o_sesion_original_valida(tmp_path, caso):
    mo, _, _, _ = escenario(tmp_path)
    proveedor = "job_list_v1" if caso == "otro_proveedor" else "late_assign_v1"
    async with instancia(tmp_path, mo, proveedor) as (b, _):
        if caso == "cuarentena":
            b._quarantine_reason = "simulada"
        if caso == "otra_instancia":
            mo = tmp_path / "otra"
        perfil = "?" if caso == "perfil" else PERFIL

        async def no_enviar(*a, **k):
            pytest.fail("La consulta no estaba admitida")

        b._send_bridge = no_enviar
        if caso == "sin_reserva":
            with pytest.raises(VfsBrokerError):
                await b.consultar_vista_wb315(mo, perfil, RUTAS)
        else:
            async with b.prestamo_etapa6(construir=False):
                with pytest.raises((VfsBrokerError, ValueError)):
                    await b.consultar_vista_wb315(mo, perfil, RUTAS, timeout=float("nan") if caso == "tiempo" else 2)


@pytest.mark.parametrize(
    "caso", ["rechazo", "incompleta", "desconexion", "ajena", "tardia", "viejo", "malformada", "extra", "cancelada"]
)
async def test_perdida_y_errores_no_autorizan_ni_contaminan_la_consulta_siguiente(tmp_path, caso):
    mo, juego, org, vista = escenario(tmp_path)
    async with instancia(tmp_path, mo) as (b, (leer, enviar, salida)):
        recibida = asyncio.Event()
        anterior = None

        async def simular():
            nonlocal anterior
            solicitud = await leer()
            anterior = consultar_en_qt(mo, org, solicitud)
            recibida.set()
            evento = {**anterior, "wb315": anterior["wb315"].copy()}
            if caso == "rechazo":
                evento["wb315"]["huella"] = None
            if caso == "incompleta":
                evento["wb315"].pop("huella")
            if caso == "malformada":
                evento["wb315"]["huella"] = "?"
            if caso == "extra":
                evento["wb315"]["intento"] = "dato ajeno"
            if caso == "ajena":
                evento["wb315"]["id"] = "0" * 32
            if caso == "viejo":
                evento.pop("wb315")
            if caso == "desconexion":
                salida.close()
                return
            if caso in ("tardia", "cancelada"):
                return
            await enviar(evento)

        async def ronda():
            async with b.prestamo_etapa6(construir=False):
                return await b.consultar_vista_wb315(mo, PERFIL, RUTAS, timeout=3 if caso == "cancelada" else 0.3)

        prueba = asyncio.create_task(simular())
        pendiente = asyncio.create_task(ronda())
        if caso == "cancelada":
            await asyncio.wait_for(recibida.wait(), 2)
            pendiente.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pendiente
        else:
            with pytest.raises(VfsBrokerError) as rechazo:
                await pendiente
            if caso == "desconexion":
                assert "se desconectó durante la consulta" in str(rechazo.value)
            if caso in ("rechazo", "incompleta", "malformada", "extra"):
                assert "no confirmó la vista solicitada" in str(rechazo.value)
        await prueba
        assert not b.trabajo_en_curso and b.quarantine_reason is None and b._consulta_wb315 is None
        if caso != "desconexion":

            async def responder():
                nueva = await leer()
                assert nueva["wb315"]["id"] != anterior["wb315"]["id"]
                await enviar({**anterior, "wb315": {**anterior["wb315"], "huella": "0" * 64}})
                await enviar(consultar_en_qt(mo, org, nueva))

            async with b.prestamo_etapa6(construir=False):
                correcta = asyncio.create_task(responder())
                assert await b.consultar_vista_wb315(mo, PERFIL, RUTAS, timeout=3) == (1, viva.huella(mo, juego, vista))
                await correcta
