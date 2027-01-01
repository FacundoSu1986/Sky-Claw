"""Un único trabajo de pasto para la GUI y el agente, siempre a través del dispatcher."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from sky_claw.app.agent.router import MAX_TOOL_RESULT_CHARS
from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.agent.tools.grass_tools import ENTRADAS_GRASS, GestorDeTrabajosDeGrass
from sky_claw.app.core.event_bus import Event
from sky_claw.app_context import AppContext
from tests.test_grass_despacho import _armar

GENERAR = "generate_grass_cache"
ANALIZAR = "analyze_grass_prerequisites"
ESTADO = "grass_status"
TRABAJOS = {GENERAR, ANALIZAR, "activate_grass_cache", "deactivate_grass_cache"}
OK = {"success": True, "message": ""}
GENERADA = {
    **OK,
    "outcome": "completed",
    "verdict": "completed_verified",
    "certificado": True,
    "mode": "new",
    "alcance_certificado": "corrida_completa",
    "certificado_de_publicacion": "privado.json",
    "cgid_count": 307,
}


def _registro(gestor=None):
    return AsyncToolRegistry(registry=MagicMock(), mo2=MagicMock(), sync_engine=MagicMock(), grass_jobs=gestor)


def _conectar(entrada, **kwargs):
    gestor = GestorDeTrabajosDeGrass(proveedor_de_entrada=lambda: entrada, **kwargs)
    return gestor, _registro(gestor)


async def _terminar(gestor):
    await asyncio.wait_for(asyncio.shield(gestor.actual.tarea), timeout=5)
    assert gestor.en_curso() is None


def test_el_agente_y_el_dispatcher_comparten_todas_las_entradas_de_grass():
    dispatcher, _, _ = _armar()
    assert {t for t in _registro().tools if "grass" in t} == {ESTADO, *TRABAJOS} == ENTRADAS_GRASS
    assert {t for t in dispatcher.registered_tools() if "grass" in t} == ENTRADAS_GRASS


@pytest.mark.parametrize("nombre", sorted({ESTADO, *TRABAJOS}))
async def test_agente_sin_supervisor_falla_cerrado_incluso_en_modo_telegram(nombre):
    for gestor in (None, GestorDeTrabajosDeGrass(proveedor_de_entrada=lambda: None)):
        respuesta = json.loads(await _registro(gestor).execute(nombre, {}))
        assert respuesta["success"] is False and "supervisor" in respuesta["message"].lower()


@pytest.mark.parametrize("nombre", sorted(TRABAJOS))
async def test_agente_devuelve_id_y_pasa_solo_el_pedido_validado_al_dispatcher(nombre):
    entrada = AsyncMock(return_value={**GENERADA, "mode": "rebuild"} if nombre == GENERAR else OK)
    gestor, registro = _conectar(entrada)
    pedido = {"mode": "rebuild", "rebuild_approval": "REBUILD"} if nombre == GENERAR else {}
    aceptado = json.loads(await registro.execute(nombre, pedido))
    assert aceptado["success"] is True and aceptado["message"] == "" and aceptado["estado"] == "en_curso"
    assert aceptado["trabajo_id"] == gestor.actual.id
    await _terminar(gestor)
    entrada.assert_awaited_once_with(nombre, {"plugins": ["Skyrim.esm"]} if nombre == ANALIZAR else pedido)
    entrada.return_value = {**OK, "estado": "sin_cache", "activa": False}
    estado = json.loads(await registro.execute(ESTADO, {}))
    entrada.assert_awaited_with(ESTADO, {})
    assert estado["estado"] == "sin_cache"
    assert estado["trabajo"]["id"] == aceptado["trabajo_id"]
    assert estado["trabajo"]["estado"] == "exitoso"
    assert estado["trabajo"]["nombre"] == nombre


@pytest.mark.parametrize("nombre", sorted({ESTADO, *TRABAJOS}))
async def test_el_agente_no_puede_inyectar_rutas_ni_saltear_controles(nombre):
    entrada = AsyncMock()
    gestor, registro = _conectar(entrada)
    for clave in (
        "profile",
        "worldspaces",
        "conflicting_mods",
        "plugins",
        "force_stage_guard",
        "ack_usvfs_no_verificado",
    ):
        with pytest.raises(ValidationError):
            await registro.execute(nombre, {clave: True})
    if nombre == GENERAR:
        for pedido in ({"mode": "rebuild"}, {"mode": "otro"}, {"mode": "new", "rebuild_approval": "REBUILD"}):
            with pytest.raises(ValidationError):
                await registro.execute(nombre, pedido)
    assert gestor.actual is None
    entrada.assert_not_awaited()


async def test_progreso_sin_redespacho_intercambio_de_superficies_y_cierre():
    inicio = asyncio.Event()
    terminado = asyncio.Event()

    async def corrida(nombre, datos):
        assert (nombre, datos) == (GENERAR, {"mode": "new"})
        inicio.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            terminado.set()

    entrada = AsyncMock(side_effect=corrida)
    gestor, registro = _conectar(entrada)
    pedido = json.loads(await registro.execute(GENERAR, {}))
    await asyncio.wait_for(inicio.wait(), timeout=5)
    await gestor.recibir_progreso(
        Event("pipeline.grass_cache.progress", {"cgid_count": 1}, timestamp_ms=1, source="grass-cache-service")
    )
    assert gestor.resumen()["progreso"] == {}
    evento = Event(
        "pipeline.grass_cache.progress",
        {"cgid_count": 27, "phase": "running", "interno": 7},
        source="grass-cache-service",
    )
    await gestor.recibir_progreso(evento)
    for nombre in sorted(TRABAJOS):
        rechazo = gestor.iniciar(nombre, {}, entrada_gui=AsyncMock())
        assert not rechazo["success"] and rechazo["trabajo_id"] == pedido["trabajo_id"]
    estado = json.loads(await registro.execute(ESTADO, {}))
    assert estado["trabajo"]["progreso"] == {"cgid_count": 27, "phase": "running"}
    entrada.assert_awaited_once()
    await gestor.cerrar()
    assert terminado.is_set() and gestor.resumen()["estado"] == "cancelado"
    assert not gestor.iniciar(GENERAR, {})["success"]
    assert not json.loads(await registro.execute(ESTADO, {}))["success"]


async def test_cierre_antes_del_primer_turno_no_deja_un_trabajo_fantasma():
    entrada = AsyncMock()
    gestor, _ = _conectar(entrada)
    gestor.iniciar(GENERAR, {})
    await gestor.cerrar()
    assert gestor.en_curso() is None
    assert gestor.resumen()["estado"] == "cancelado"
    entrada.assert_not_awaited()


@pytest.mark.parametrize(
    "salida",
    [
        None,
        RuntimeError("detalle privado"),
        OK,
        {**GENERADA, "certificado": False},
        {**GENERADA, "cgid_count": 0},
        {**GENERADA, "cgid_count": True},
        {**GENERADA, "alcance_certificado": "ninguno"},
        {**GENERADA, "mode": "resume"},
        {**GENERADA, "mode": "desconocido"},
        {**GENERADA, "flag_residual": True},
        {**GENERADA, "flag_alternativo_residual": True},
        {**GENERADA, "progreso_perdido": True},
        {**GENERADA, "reserva_load_order_pendiente": True},
        {**GENERADA, "io_load_order_indeterminada": True},
        {**GENERADA, "incidente_seguridad_usvfs": {"detalle": "mod excluido alterado"}},
        {**GENERADA, "verdict": "completed_unverified"},
        {**GENERADA, "certificado_de_publicacion": None},
        {**GENERADA, "teardown_failures": ["quedó el clon"]},
        {"success": False, "message": "se rechazó la operación"},
    ],
)
async def test_el_trabajo_no_anuncia_cache_lista_sin_veredicto_y_certificado_publicable(salida):
    entrada = AsyncMock(return_value=salida)
    if isinstance(salida, Exception):
        entrada.side_effect = salida
    aviso = AsyncMock()
    gestor, registro = _conectar(entrada, notificar=aviso)
    await registro.execute(GENERAR, {})
    await _terminar(gestor)
    resumen = gestor.resumen()
    assert resumen["estado"] == "fallido"
    assert resumen["resultado"]["success"] is False and resumen["resultado"]["message"]
    assert "detalle privado" not in json.dumps(resumen)
    aviso.assert_awaited_once()


@pytest.mark.parametrize("nombre", sorted(TRABAJOS))
async def test_la_orden_local_de_liberar_la_reserva_solo_se_muestra_en_la_forja(nombre, monkeypatch):
    """Incluso un fallo que incorpora el diagnóstico de la reserva puede llegar por estado o por aviso."""
    from types import SimpleNamespace

    from sky_claw.local.tools import grass_activacion

    reserva = SimpleNamespace(token="solo-para-la-forja", agente="LOOT", lease_vigente=False)
    monkeypatch.setattr(grass_activacion, "estado_reserva", AsyncMock(return_value=reserva))
    (diagnostico,) = await grass_activacion._diagnostico_de_reserva(None)
    detalle = f"{diagnostico.estado.value}: {diagnostico.detalle}"
    entrada = AsyncMock(return_value={"success": False, "message": "No se pudo continuar. " + detalle})
    aviso = AsyncMock()
    gestor, registro = _conectar(entrada, notificar=aviso)
    await registro.execute(nombre, {})
    await _terminar(gestor)
    entrada.return_value = {**OK, "estado": "bloqueada_por_reserva", "detalles": [detalle, "otro diagnóstico"]}
    local = await gestor.consultar(entrada_gui=entrada)
    assert reserva.token in local["detalles"][0] and "--reservation-token" in local["detalles"][0]
    remoto = await registro.execute(ESTADO, {})
    assert "otro diagnóstico" in remoto and "bloqueada_por_reserva" in remoto
    for texto in (remoto, aviso.await_args.args[0]):
        assert reserva.token not in texto and "--reservation-token" not in texto
        assert "Forja" in texto
    assert json.loads(remoto)["trabajo"]["estado"] == "fallido"


async def test_el_estado_conserva_veredicto_y_aviso_en_el_presupuesto_del_router():
    entrada = AsyncMock(
        return_value={
            **GENERADA,
            "evidencia": {"rutas": ["privado"] * 5000},
            "aviso_historial": "Sin historial",
            "avisos": ["y" * 500] * 500,
        }
    )
    aviso = AsyncMock(side_effect=RuntimeError("sin canal"))
    gestor, registro = _conectar(entrada, notificar=aviso)
    await registro.execute(GENERAR, {})
    await _terminar(gestor)
    entrada.return_value = {**OK, "estado": "fresca", "detalles": ["x" * 3000] * 1000}
    crudo = await registro.execute(ESTADO, {})
    assert len(crudo) <= MAX_TOOL_RESULT_CHARS and "privado" not in crudo
    respuesta = json.loads(crudo)
    assert respuesta["estado"] == "fresca"
    resultado = respuesta["trabajo"]["resultado"]
    assert resultado["verdict"] == "completed_verified" and resultado["aviso_historial"] == "Sin historial"
    assert resultado["publicable"] is True and "Sin historial" in aviso.await_args.args[0]


async def test_el_estado_extremo_cabe_en_el_router_sin_perder_el_trabajo_ni_los_avisos():
    largo = "\x01" * 1000
    entrada = AsyncMock(
        return_value={
            **GENERADA,
            "aviso": "GCH sigue presente" + largo,
            "aviso_historial": "Sin historial" + largo,
            "avisos": [largo] * 12,
            "verdict_razones": [largo] * 12,
        }
    )
    gestor, registro = _conectar(entrada)
    await registro.execute(GENERAR, {})
    await _terminar(gestor)
    original = gestor.resumen()
    entrada.return_value = {
        **OK,
        "perfil": "P" * 250,
        "estado": "fresca",
        "explicacion": largo,
        "generar": {"disponible": False, "motivo": largo},
    }
    crudo = await registro.execute(ESTADO, {})
    assert len(crudo) <= MAX_TOOL_RESULT_CHARS
    estado = json.loads(crudo)
    assert estado["success"] and estado["message"] == "" and estado["estado"] == "fresca"
    assert estado["resumido"] and estado["trabajo"]["id"] == original["id"]
    assert estado["trabajo"]["estado"] == "exitoso"
    salida = estado["trabajo"]["resultado"]
    assert salida["success"] and salida["publicable"] and salida["verdict"] == "completed_verified"
    assert salida["aviso"].startswith("GCH sigue presente") and salida["aviso_historial"].startswith("Sin historial")
    assert gestor.resumen() == original


async def test_reanudar_solo_certifica_el_trabajo_de_esa_corrida_y_lo_avisa():
    entrada = AsyncMock(return_value={**GENERADA, "mode": "resume", "alcance_certificado": "trabajo_de_la_corrida"})
    avisar = AsyncMock()
    gestor, registro = _conectar(entrada, notificar=avisar)
    await registro.execute(GENERAR, {"mode": "resume"})
    await _terminar(gestor)
    assert gestor.resumen()["resultado"]["publicable"]
    assert "esta corrida" in avisar.await_args.args[0]


async def test_entrada_publicada_solo_acepta_grass_y_suscribe_el_progreso_del_supervisor():
    contexto = AppContext.__new__(AppContext)
    contexto.entrada_de_grass = None
    contexto.grass_jobs = GestorDeTrabajosDeGrass(proveedor_de_entrada=lambda: contexto.entrada_de_grass)
    supervisor = MagicMock()
    supervisor.dispatch_tool = AsyncMock(return_value=OK)
    contexto.publicar_entrada_de_grass(supervisor)
    supervisor.event_bus.subscribe.assert_called_once_with(
        "pipeline.grass_cache.progress", contexto.grass_jobs.recibir_progreso
    )
    for nombre in sorted(ENTRADAS_GRASS):
        assert await contexto.entrada_de_grass(nombre, {}) == OK
        supervisor.dispatch_tool.assert_awaited_with(nombre, {})
    supervisor.dispatch_tool.reset_mock()
    with pytest.raises(ValueError):
        await contexto.entrada_de_grass("execute_loot_sorting", {})
    assert not contexto.grass_jobs.iniciar("execute_loot_sorting", {})["success"]
    supervisor.dispatch_tool.assert_not_awaited()


async def test_el_agente_usa_los_gates_del_dispatcher_antes_de_cualquier_mutacion():
    from sky_claw.app.security.hitl import Decision

    dispatcher, servicio, guard = _armar()
    guard.request_approval.return_value = Decision.DENIED
    gestor, registro = _conectar(dispatcher.dispatch)
    for nombre in (GENERAR, "activate_grass_cache", "deactivate_grass_cache"):
        assert json.loads(await registro.execute(nombre, {}))["success"]
        await _terminar(gestor)
        assert gestor.resumen()["estado"] == "fallido"
    assert guard.request_approval.await_count == 3
    servicio.generate.assert_not_awaited()
    servicio.activar.assert_not_awaited()
    servicio.desactivar.assert_not_awaited()


async def test_desactivar_conserva_el_aviso_del_servicio_en_el_estado_y_la_notificacion():
    aviso = "Revisá los ajustes de pasto del perfil antes de jugar."
    entrada = AsyncMock(return_value={**OK, "aviso": aviso})
    notificar = AsyncMock()
    gestor, registro = _conectar(entrada, notificar=notificar)
    await registro.execute("deactivate_grass_cache", {})
    await _terminar(gestor)
    assert gestor.resumen()["resultado"]["aviso"] == aviso
    assert aviso in notificar.await_args.args[0]
