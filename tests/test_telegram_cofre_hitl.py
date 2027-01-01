"""El cofre usa el carril y la identidad verificada del coordinador de Telegram."""

from __future__ import annotations

import asyncio
import pathlib
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.comms import golden_master_hitl as gm
from sky_claw.app.comms.telegram_sender import TelegramMessage
from sky_claw.local.frozen_runtime.approval import derivar_autoridad_aprobacion
from sky_claw.local.frozen_runtime.autorizacion_hitl_transicion import EstadoDurable, diagnosticar_estado_durable
from sky_claw.local.frozen_runtime.effective_runtime.mo2_ini import leer_game_path_de_mo2
from sky_claw.local.frozen_runtime.owner_consent import IdentidadPropietario
from tests._rig_p7_a5 import RigStockManual, aplicar_parche_identidad_pe
from tests.test_telegram_golden_master_hitl import (
    OPERADOR,
    SOLO_WINDOWS,
    _construir_entorno,
    _crear_sender_simulado,
    _update_callback,
    _update_texto,
)
from tests.test_telegram_golden_master_hitl import exclusion_de_test as exclusion_de_test


def _ultimo_boton_cofre(sender: MagicMock, accion: str = "approve") -> tuple[str, int]:
    botones = sender.send.await_args.kwargs["reply_markup"]["inline_keyboard"][0]
    callback = next(boton["callback_data"] for boton in botones if boton["callback_data"].startswith(f"gm:{accion}:"))
    return callback, sender._mensajes_enviados[-1].message_id


async def test_cada_paso_de_preparacion_requiere_su_mensaje_y_su_aprobacion() -> None:
    sender = _crear_sender_simulado()
    coordinador = gm.CoordinadorTelegramGoldenMaster(sender=sender, operador_autorizado=OPERADOR)
    pasos_ejecutados: list[str] = []
    anterior: tuple[str, int] | None = None
    try:
        for paso in ("A3", "A1", "A2", "A4a", "A4b"):
            propuesta = gm.PropuestaCofre(
                paso, f"Preparar {paso}", lambda identidad, cancelacion, paso=paso: pasos_ejecutados.append(paso)
            )
            antes = list(pasos_ejecutados)
            await coordinador.solicitar_desde_cofre("preparar", propuesta=propuesta)
            token, mensaje = _ultimo_boton_cofre(sender)
            assert coordinador.tiene_solicitud_abierta
            assert f"Preparar {paso}" in sender.send.await_args.args[1]
            if anterior is not None:
                await coordinador.procesar_actualizacion(_update_callback(1, anterior[0], message_id=anterior[1]))
            await coordinador.procesar_actualizacion(_update_callback(2, token, message_id=mensaje + 200))
            await coordinador.procesar_actualizacion(_update_callback(3, token, message_id=mensaje, user_id=1))
            assert pasos_ejecutados == antes

            actualizacion = _update_callback(4, token, message_id=mensaje)
            await asyncio.gather(*(coordinador.procesar_actualizacion(actualizacion) for _ in range(2)))
            assert pasos_ejecutados == [*antes, paso]
            anterior = (token, mensaje)
    finally:
        await coordinador.cerrar()


@pytest.mark.parametrize("accion", ["deny", "cancel"])
async def test_rechazar_o_cancelar_no_ejecuta_el_paso(accion: str) -> None:
    sender = _crear_sender_simulado()
    coordinador = gm.CoordinadorTelegramGoldenMaster(sender=sender, operador_autorizado=OPERADOR)
    ejecutar = MagicMock()
    try:
        await coordinador.solicitar_desde_cofre("preparar", propuesta=gm.PropuestaCofre("A1", "Referencia", ejecutar))
        callback, mensaje = _ultimo_boton_cofre(sender, accion)
        assert coordinador.desenlace_cofre == ""
        await coordinador.procesar_actualizacion(_update_callback(1, callback, message_id=mensaje))
        ejecutar.assert_not_called()
        assert not coordinador.tiene_solicitud_abierta
        assert "Cancelaste" in coordinador.desenlace_cofre
    finally:
        await coordinador.cerrar()


async def test_sellar_usa_la_misma_solicitud_que_el_comando_del_propietario(monkeypatch: pytest.MonkeyPatch) -> None:
    sender = _crear_sender_simulado()
    coordinador = gm.CoordinadorTelegramGoldenMaster(
        sender=sender,
        operador_autorizado=OPERADOR,
        objetivo=MagicMock(spec=gm.ObjetivoTransicionGoldenMaster),
    )

    async def preparar(*, chat_id: int, identidad: IdentidadPropietario, lecturas: object) -> None:
        assert chat_id == OPERADOR
        assert identidad.sujeto == str(OPERADOR)
        coordinador._operacion_en_curso = False

    sesion_existente = AsyncMock(side_effect=preparar)
    monkeypatch.setattr(coordinador, "_correr_preparar", sesion_existente)
    try:
        await coordinador.solicitar_desde_cofre("sellar")
        enlace, mensaje = _ultimo_boton_cofre(sender, "open")
        await coordinador.procesar_actualizacion(_update_texto(1, "/gm_preparar"))
        await coordinador.procesar_actualizacion(_update_callback(2, enlace, message_id=mensaje + 200))
        sesion_existente.assert_not_awaited()

        await coordinador.procesar_actualizacion(_update_callback(3, enlace, message_id=mensaje))
        await coordinador.procesar_actualizacion(_update_callback(4, enlace, message_id=mensaje))
        sesion_existente.assert_awaited_once()
    finally:
        await coordinador.cerrar()


async def test_recarga_descarta_la_aprobacion_abierta_del_cofre() -> None:
    sender = _crear_sender_simulado()
    coordinador = gm.CoordinadorTelegramGoldenMaster(sender=sender, operador_autorizado=OPERADOR)
    ejecutar = MagicMock()
    try:
        await coordinador.solicitar_desde_cofre("preparar", propuesta=gm.PropuestaCofre("A1", "Referencia", ejecutar))
        token, mensaje = _ultimo_boton_cofre(sender)
        await coordinador.actualizar_transporte(sender=_crear_sender_simulado(), operador_autorizado=OPERADOR)
        await coordinador.procesar_actualizacion(_update_callback(1, token, message_id=mensaje))
        ejecutar.assert_not_called()
        assert not coordinador.tiene_solicitud_abierta
        sender.edit_message.assert_awaited_once()
    finally:
        await coordinador.cerrar()


async def test_entrega_sin_mensaje_verificado_no_deja_aprobacion() -> None:
    sender = _crear_sender_simulado()
    sender.send.side_effect = None
    sender.send.return_value = TelegramMessage(chat_id=OPERADOR + 1, message_id=101)
    coordinador = gm.CoordinadorTelegramGoldenMaster(sender=sender, operador_autorizado=OPERADOR)
    ejecutar = MagicMock()
    try:
        with pytest.raises(gm.EntregaPresentacionError):
            await coordinador.solicitar_desde_cofre(
                "preparar", propuesta=gm.PropuestaCofre("A1", "Referencia", ejecutar)
            )
        assert not coordinador.tiene_solicitud_abierta
        ejecutar.assert_not_called()
    finally:
        await coordinador.cerrar()


@pytest.mark.parametrize(
    ("accion", "estado", "campo"),
    [
        ("reanudar", EstadoDurable.REANUDABLE, "transicion_reanudable"),
        ("completar", EstadoDurable.PENDIENTE_RECUPERABLE, "transicion_en_curso"),
    ],
)
async def test_recuperar_conserva_la_transicion_que_vio_el_propietario(
    monkeypatch: pytest.MonkeyPatch, accion: str, estado: EstadoDurable, campo: str
) -> None:
    sender = _crear_sender_simulado()
    objetivo = MagicMock(spec=gm.ObjetivoTransicionGoldenMaster)
    coordinador = gm.CoordinadorTelegramGoldenMaster(sender=sender, operador_autorizado=OPERADOR, objetivo=objetivo)
    diagnostico = MagicMock(spec=gm.DiagnosticoDurable)
    diagnostico.estado = estado
    setattr(diagnostico, campo, "459cc31e-2754-4e02-9a52-4a8fef4b8efa")
    monkeypatch.setattr(gm, "diagnosticar_estado_durable", lambda _root: diagnostico)
    ejecutar = AsyncMock()
    metodo = "_correr_reanudar" if accion == "reanudar" else "_correr_completar_pendiente"
    monkeypatch.setattr(coordinador, metodo, ejecutar)
    try:
        await coordinador.solicitar_desde_cofre(accion)
        callback, mensaje = _ultimo_boton_cofre(sender)
        assert getattr(diagnostico, campo) in sender.send.await_args.args[1]
        setattr(diagnostico, campo, "07a23c29-552d-4477-93eb-257a833fb42d")
        await coordinador.procesar_actualizacion(_update_callback(1, callback, message_id=mensaje))
        ejecutar.assert_not_called()

        await coordinador.solicitar_desde_cofre(accion)
        callback, mensaje = _ultimo_boton_cofre(sender)
        await coordinador.procesar_actualizacion(_update_callback(2, callback, message_id=mensaje))
        ejecutar.assert_awaited_once_with(chat_id=OPERADOR, transition_id=getattr(diagnostico, campo))
    finally:
        await coordinador.cerrar()


@SOLO_WINDOWS
async def test_sellar_desde_el_cofre_finaliza_en_el_mismo_registro_de_telegram(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, exclusion_de_test: str
) -> None:
    aplicar_parche_identidad_pe(monkeypatch)
    rig = RigStockManual(tmp_path, steam_activo=True)
    coordinador, _, polling, sender, router = _construir_entorno(rig)
    try:
        await coordinador.solicitar_desde_cofre("sellar")
        enlace, mensaje = _ultimo_boton_cofre(sender, "open")
        await polling._process_raw_update(_update_callback(1, enlace, message_id=mensaje))
        await coordinador.esperar_idle()
        assert not derivar_autoridad_aprobacion(rig.storage).witnesses
        assert diagnosticar_estado_durable(rig.storage).estado is EstadoDurable.LIMPIO
        with pytest.raises(gm.EntregaPresentacionError, match="solicitud del cofre en curso"):
            await coordinador.solicitar_desde_cofre(
                "preparar", propuesta=gm.PropuestaCofre("A1", "Referencia", MagicMock())
            )

        boton, mensaje = _ultimo_boton_cofre(sender)
        await polling._process_raw_update(_update_callback(2, boton, message_id=mensaje))
        await coordinador.esperar_idle()

        autoridad = derivar_autoridad_aprobacion(rig.storage)
        assert len(autoridad.witnesses) == len(autoridad.tombstones) == 1
        assert diagnosticar_estado_durable(rig.storage).estado is EstadoDurable.LIMPIO
        ruta = leer_game_path_de_mo2(rig.mo2_active_global / "modorganizer.ini").path
        assert ruta is not None and pathlib.Path(ruta).resolve() == rig.clone_root.resolve()
        router.chat.assert_not_awaited()
        assert exclusion_de_test in {"real", "doble_posix"}
    finally:
        await coordinador.cerrar()


@pytest.mark.parametrize("anidada", [True, False], ids=["seccion", "campos-prefijados"])
def test_objetivo_del_cofre_acepta_configuracion_de_la_tarjeta(tmp_path: pathlib.Path, anidada: bool) -> None:
    opciones = {
        "storage_root": str(tmp_path / "cofre"),
        "mo2_instance_dir": str(tmp_path / "mo2"),
        "clone_id": "copia-01",
        "stock_reference_file": str(tmp_path / "referencia.json"),
        "clone_parent": str(tmp_path / "copias"),
    }
    config = {"golden_master": opciones} if anidada else {f"golden_master_{k}": v for k, v in opciones.items()}

    objetivo = gm.resolver_objetivo_golden_master_desde_config(config)

    assert objetivo is not None
    assert objetivo.storage_root == tmp_path / "cofre"
    assert objetivo.mo2_instance_dir == tmp_path / "mo2"
    assert objetivo.clone_id == "copia-01"
    assert objetivo.stock_reference_file == tmp_path / "referencia.json"
    assert objetivo.clone_parent == tmp_path / "copias"
    assert "stock_reference_file" not in objetivo.to_sesion_kwargs()
    assert "clone_parent" not in objetivo.to_sesion_kwargs()


async def test_una_entrega_tardia_no_reabre_el_cofre_despues_de_recargar() -> None:
    sender = _crear_sender_simulado()
    iniciado, desbloqueado = asyncio.Event(), asyncio.Event()
    enviar = sender.send.side_effect

    async def enviar_despues_de_recargar(
        chat_id: int, texto: str, *, reply_markup: dict[str, object]
    ) -> TelegramMessage:
        iniciado.set()
        await desbloqueado.wait()
        return await enviar(chat_id, texto, reply_markup=reply_markup)

    sender.send.side_effect = enviar_despues_de_recargar
    coordinador = gm.CoordinadorTelegramGoldenMaster(
        sender=sender,
        operador_autorizado=OPERADOR,
        objetivo=MagicMock(spec=gm.ObjetivoTransicionGoldenMaster),
        drain_timeout=0.01,
    )
    ejecutar = MagicMock()
    solicitud = asyncio.create_task(
        coordinador.solicitar_desde_cofre("preparar", propuesta=gm.PropuestaCofre("A1", "Referencia", ejecutar))
    )
    try:
        await asyncio.wait_for(iniciado.wait(), timeout=2)
        await asyncio.wait_for(
            coordinador.actualizar_transporte(
                sender=sender,
                operador_autorizado=OPERADOR,
                objetivo=MagicMock(spec=gm.ObjetivoTransicionGoldenMaster),
            ),
            timeout=2,
        )
        assert not solicitud.done()
        desbloqueado.set()
        with pytest.raises(gm.EntregaPresentacionError):
            await solicitud

        callback, mensaje = _ultimo_boton_cofre(sender)
        await coordinador.procesar_actualizacion(_update_callback(1, callback, message_id=mensaje))
        ejecutar.assert_not_called()
        assert not coordinador.tiene_solicitud_abierta
        await coordinador.esperar_idle()
        sender.edit_message.assert_awaited_once()
    finally:
        desbloqueado.set()
        await asyncio.gather(solicitud, return_exceptions=True)
        await coordinador.cerrar()


async def test_el_propietario_puede_cancelar_un_mensaje_borrado_sin_invalidar_otro_paso() -> None:
    sender = _crear_sender_simulado()
    objetivo = MagicMock(spec=gm.ObjetivoTransicionGoldenMaster)
    coordinador = gm.CoordinadorTelegramGoldenMaster(sender=sender, operador_autorizado=OPERADOR, objetivo=objetivo)
    anterior, siguiente = MagicMock(), MagicMock()
    editando, terminar_edicion = asyncio.Event(), asyncio.Event()
    cancelacion: asyncio.Task[None] | None = None

    async def editar_mensaje_borrado(*_args: object, **_kwargs: object) -> None:
        editando.set()
        await terminar_edicion.wait()
        raise RuntimeError("El mensaje original fue borrado")

    try:
        await coordinador.solicitar_desde_cofre("preparar", propuesta=gm.PropuestaCofre("A3", "Fuente", anterior))
        token_anterior, mensaje_anterior = _ultimo_boton_cofre(sender)

        await coordinador.procesar_actualizacion(_update_texto(1, "/gm_cancelar", user_id=1))
        assert coordinador.tiene_solicitud_abierta
        sender.edit_message.side_effect = editar_mensaje_borrado
        cancelacion = asyncio.create_task(coordinador.procesar_actualizacion(_update_texto(2, "/gm_cancelar")))
        await asyncio.wait_for(editando.wait(), timeout=2)
        assert not coordinador.tiene_solicitud_abierta

        await coordinador.solicitar_desde_cofre("preparar", propuesta=gm.PropuestaCofre("A3", "Fuente", siguiente))
        token_actual, mensaje_actual = _ultimo_boton_cofre(sender)
        terminar_edicion.set()
        await cancelacion
        assert "cancelada" in sender.send.await_args.args[1]
        sender.edit_message.assert_awaited_once()
        sender.edit_message.side_effect = None

        await coordinador.procesar_actualizacion(_update_callback(3, token_anterior, message_id=mensaje_anterior))
        assert coordinador.tiene_solicitud_abierta
        anterior.assert_not_called()
        await coordinador.procesar_actualizacion(_update_callback(4, token_actual, message_id=mensaje_actual))
        siguiente.assert_called_once()
    finally:
        terminar_edicion.set()
        if cancelacion is not None:
            await asyncio.gather(cancelacion, return_exceptions=True)
        await coordinador.cerrar()


async def test_cerrar_senala_cancelacion_al_inventario_del_paso_aprobado() -> None:
    sender = _crear_sender_simulado()
    coordinador = gm.CoordinadorTelegramGoldenMaster(sender=sender, operador_autorizado=OPERADOR)
    loop = asyncio.get_running_loop()
    leyendo = asyncio.Event()
    liberar = threading.Event()
    observado: list[threading.Event] = []
    escritura = MagicMock()

    def ejecutar(identidad: IdentidadPropietario, cancelacion: threading.Event) -> None:
        assert identidad.sujeto == str(OPERADOR)
        observado.append(cancelacion)
        loop.call_soon_threadsafe(leyendo.set)
        assert liberar.wait(timeout=5)
        if not cancelacion.is_set():
            escritura()

    cierre: asyncio.Task[None] | None = None
    try:
        await coordinador.solicitar_desde_cofre("preparar", propuesta=gm.PropuestaCofre("A3", "Fuente", ejecutar))
        boton, mensaje = _ultimo_boton_cofre(sender)
        decision = await coordinador.iniciar_callback(_update_callback(1, boton, message_id=mensaje))
        assert decision is not None
        await asyncio.wait_for(leyendo.wait(), timeout=2)
        cierre = asyncio.create_task(coordinador.cerrar())
        assert await asyncio.to_thread(observado[0].wait, 2)
        liberar.set()
        await asyncio.gather(cierre, decision)
        escritura.assert_not_called()
    finally:
        liberar.set()
        if cierre is None:
            await coordinador.cerrar()
        else:
            await asyncio.gather(cierre, return_exceptions=True)


@pytest.mark.parametrize("accion", ["copia", "sellado", "reanudar", "completar", "abortar"])
async def test_boton_cerrar_avisa_solo_mientras_el_cofre_trabaja(monkeypatch, accion, tmp_path):
    from sky_claw.app.gui import sky_claw_gui as gui
    from sky_claw.app.gui.controllers.ritual_runner import STORE_KEY_RITUAL_FEEDBACK
    from sky_claw.app.gui.state.reactive_store import ReactiveStore
    from sky_claw.app_context import AppContext

    sender = _crear_sender_simulado()
    objetivo = gm.ObjetivoTransicionGoldenMaster(tmp_path, tmp_path, "prueba")
    coordinador = gm.CoordinadorTelegramGoldenMaster(sender=sender, operador_autorizado=OPERADOR, objetivo=objetivo)
    contexto = AppContext.__new__(AppContext)
    contexto.golden_master_coordinator = coordinador
    for nombre in (
        "lod_jobs",
        "synthesis_jobs",
        "grass_jobs",
        "bodyslide_jobs",
        "admisiones_nativas",
        "servicio_de_etapa9",
        "vfs_broker",
    ):
        setattr(contexto, nombre, None)
    store = ReactiveStore()
    store.set(gui._APP_CONTEXT_KEY, contexto)
    monkeypatch.setattr(gui, "get_store", lambda: store)
    apagar = MagicMock()
    monkeypatch.setattr(gui.app, "shutdown", apagar)
    loop = asyncio.get_running_loop()
    inicio = asyncio.Event()
    liberar = threading.Event()

    def demorar(*args, **kwargs):
        loop.call_soon_threadsafe(inicio.set)
        assert liberar.wait(5)
        raise gm.FrozenRuntimeError("fallo simulado")

    monkeypatch.setattr(gm, "_soltar_lock_huerfano", lambda *_: None)
    sesion = MagicMock()
    sesion.ejecutar.side_effect = sesion.reanudar.side_effect = sesion.completar_pendiente.side_effect = demorar
    monkeypatch.setattr(gm, "SesionTransicionGoldenMaster", lambda **_: sesion)
    if accion == "copia":
        await coordinador.solicitar_desde_cofre("preparar", propuesta=gm.PropuestaCofre("A4a", "Guardar", demorar))
        assert contexto.operacion_externa_en_curso() is None
        boton, mensaje = _ultimo_boton_cofre(sender)
        trabajo = coordinador.procesar_actualizacion(_update_callback(1, boton, message_id=mensaje))
    elif accion == "sellado":
        activa = gm._SesionActiva(sesion, MagicMock(), MagicMock(), "token", OPERADOR, 1)
        trabajo = coordinador._correr_decision_y_ejecucion(
            sesion_activa=activa, decision=gm.DecisionConsentimiento.APROBAR, identidad=MagicMock()
        )
    elif accion == "abortar":
        sesion.abortar_pendiente.side_effect = demorar
        comando = "/gm_abortar_pendiente 459cc31e-2754-4e02-9a52-4a8fef4b8efa ninguna prueba"
        trabajo = coordinador.procesar_actualizacion(_update_texto(1, comando))
    else:
        recuperar = coordinador._correr_reanudar if accion == "reanudar" else coordinador._correr_completar_pendiente
        trabajo = recuperar(chat_id=OPERADOR, transition_id="prueba")
    tarea = asyncio.create_task(trabajo)
    try:
        await asyncio.wait_for(inicio.wait(), 2)
        assert gui._cerrar_sky_claw() is False
        aviso = store.get(STORE_KEY_RITUAL_FEEDBACK)
        assert aviso["type"] == "warning"
        esperado = {"copia": "copia", "abortar": "reversión del sellado"}.get(accion, "sellado")
        assert esperado in aviso["text"]
        apagar.assert_not_called()
        liberar.set()
        await tarea
        assert coordinador.aviso_cierre_cofre is None
        assert gui._cerrar_sky_claw() is True
        apagar.assert_called_once()
    finally:
        liberar.set()
        await coordinador.cerrar()
