"""Etapa 9 operable desde la superficie REMOTA — Telegram / ``/api/chat`` (#661).

Tres propiedades, cada una con su ancla:

* **Responde enseguida y avisa al terminar.** El round de tools del router corta
  a los 120 s; la etapa 9 dura horas. La tool lanza un trabajo en segundo plano y
  el resultado llega por la superficie de avisos del guard.
* **Un recurso, una autoridad.** El trabajo delega en el servicio que la GUI
  publica (el del composition root), nunca en uno propio.
* **Dos superficies, el mismo parámetro.** La estrategia del dispatcher (GUI) y la
  tool del agente (remota) exponen ``interaction_mode`` hacia el MISMO
  ``DynDOLODPipelineService.execute``.
* **Sin etapas previas no arranca sola** (SOP §5.2): si faltan los artefactos de
  las etapas 6–8, la decisión de seguir igual es del OPERADOR por el canal
  remoto, nunca un parámetro que el modelo pueda poner por su cuenta.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import logging
import pathlib
from unittest.mock import AsyncMock, MagicMock

import pydantic
import pytest

from sky_claw.app.agent.tools import AsyncToolRegistry, lod_tools
from sky_claw.app.agent.tools.lod_tools import (
    MOTIVO_SIN_SERVICIO,
    GestorDeTrabajosDeLods,
    generate_lods,
    lods_status,
)
from sky_claw.app.agent.tools.schemas import GenerateLodsParams
from sky_claw.app.orchestrator.dyndolod_desatendido_hitl import (
    AprobadorDesatendidoHITL,
    texto_de_configuracion,
    texto_de_modal,
)
from sky_claw.app.orchestrator.tool_strategies.generate_lods import _VALID_LOD_KEYS
from sky_claw.app.security.hitl import CATEGORIA_DYNDOLOD_DESATENDIDO, Decision, HITLGuard
from sky_claw.local.tools import dyndolod_guia as guia
from sky_claw.local.tools.dyndolod_runner import PreflightDeBackend
from sky_claw.local.tools.dyndolod_service import DynDOLODPipelineService
from sky_claw.local.tools.dyndolod_uia_contrato import modo_de_interaccion_desde
from sky_claw.local.tools.dyndolod_uia_driver import (
    ResumenDeHerramienta,
    SolicitudAprobacionDesatendida,
    SolicitudModalConocido,
)
from sky_claw.local.tools.dyndolod_uia_gate import ResultadoConfirmacion
from sky_claw.local.validators.etapas_previas_lods import EvidenciaDeEtapasPrevias

RAIZ = pathlib.Path(__file__).resolve().parents[1]


class ServicioFalso:
    def __init__(
        self,
        resultado: dict | None = None,
        *,
        bloquear: bool = False,
        lanzar: bool = False,
        faltantes: tuple[str, ...] = (),
        verificacion_lanza: bool = False,
    ) -> None:
        self.llamadas: list[dict] = []
        self.verificaciones = 0
        self._resultado = resultado if resultado is not None else {"success": True, "message": ""}
        self._liberar = asyncio.Event()
        self._bloquear = bloquear
        self._lanzar = lanzar
        self._faltantes = faltantes
        self._verificacion_lanza = verificacion_lanza

    def verificar_etapas_previas(self) -> EvidenciaDeEtapasPrevias:
        self.verificaciones += 1
        if self._verificacion_lanza:
            raise OSError("disco desconectado")
        return EvidenciaDeEtapasPrevias(faltantes=self._faltantes)

    async def verificar_backend_listo(self) -> PreflightDeBackend:
        # B-3: el backend está listo; los casos de backend no listo viven en test_dyndolod_preflight_del_backend.py
        return PreflightDeBackend.ok()

    async def execute(self, **kwargs):
        self.llamadas.append(kwargs)
        if self._bloquear:
            await self._liberar.wait()
        if self._lanzar:
            raise RuntimeError("explotó")
        return self._resultado

    def liberar(self) -> None:
        self._liberar.set()


class Avisos:
    def __init__(self) -> None:
        self.mensajes: list[str] = []

    async def __call__(self, mensaje: str) -> None:
        self.mensajes.append(mensaje)


async def _aprobado() -> None:
    """Aprobador de la corrida que dice que sí.

    Desde SEC-01 la etapa 9 **asistida** exige la aprobación del operador antes de lanzar. Los casos
    de este archivo que no son sobre esa compuerta la dan por aprobada para seguir midiendo lo suyo
    (la compuerta tiene su archivo: ``tests/test_etapa9_pide_aprobacion.py``).
    """
    return None


async def _esperar(gestor: GestorDeTrabajosDeLods) -> None:
    assert gestor.actual is not None and gestor.actual.tarea is not None
    await asyncio.wait_for(gestor.actual.tarea, timeout=5)


def _registro_remoto_antes_de_la_tx(caplog: pytest.LogCaptureFixture) -> logging.LogRecord:
    registros = [r for r in caplog.records if r.name == lod_tools.__name__ and r.levelno >= logging.WARNING]
    assert len(registros) == 1, [r.getMessage() for r in registros]
    (registro,) = registros
    assert registro.levelno == logging.WARNING
    assert getattr(registro, "pipeline_stage", None) == 9
    assert "tx_id" in vars(registro) and registro.tx_id is None
    return registro


# =============================================================================
# Gestor de trabajos
# =============================================================================


async def test_sin_servicio_publicado_la_tool_lo_dice_y_no_lanza_nada():
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: None)
    respuesta = await gestor.iniciar(
        preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido"
    )
    assert respuesta == {"success": False, "message": MOTIVO_SIN_SERVICIO}
    assert gestor.actual is None


async def test_el_trabajo_responde_enseguida_y_avisa_al_terminar():
    servicio = ServicioFalso(bloquear=True)
    avisos = Avisos()
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio, notificar=avisos)

    respuesta = await gestor.iniciar(
        preset="High", run_texgen=False, create_snapshot=True, interaction_mode="desatendido"
    )

    assert respuesta["success"] is True and respuesta["message"] == ""
    assert respuesta["estado"] == "iniciado"
    await asyncio.sleep(0)
    assert gestor.en_curso()
    assert avisos.mensajes == []
    servicio.liberar()
    await _esperar(gestor)
    assert servicio.llamadas == [
        {"preset": "High", "run_texgen": False, "create_snapshot": True, "interaction_mode": "desatendido"}
    ]
    assert gestor.actual.estado == "exitoso"
    assert len(avisos.mensajes) == 1 and avisos.mensajes[0].startswith("✅")


async def test_un_solo_trabajo_a_la_vez(caplog):
    servicio = ServicioFalso(bloquear=True)
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio)
    primero = await gestor.iniciar(
        preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido"
    )
    segundo = await gestor.iniciar(
        preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido"
    )
    assert segundo["success"] is False
    assert segundo["trabajo_id"] == primero["trabajo_id"]
    servicio.liberar()
    await _esperar(gestor)
    assert len(servicio.llamadas) == 1
    assert segundo["message"] in _registro_remoto_antes_de_la_tx(caplog).getMessage()


async def test_un_fallo_desatendido_llega_al_operador_con_su_codigo():
    servicio = ServicioFalso(
        {
            "success": False,
            "message": "TexGen execution failed: TexGen: KNOWN_MODAL_NOT_APPROVED: denegada",
            "interaction_mode": "desatendido",
            "unattended_error_codes": ["KNOWN_MODAL_NOT_APPROVED"],
        }
    )
    avisos = Avisos()
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio, notificar=avisos)
    await gestor.iniciar(preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido")
    await _esperar(gestor)
    assert gestor.actual.estado == "fallido"
    assert "[KNOWN_MODAL_NOT_APPROVED]" in avisos.mensajes[0]
    estado = gestor.estado()
    assert estado["resultado"]["unattended_error_codes"] == ["KNOWN_MODAL_NOT_APPROVED"]


async def test_un_servicio_que_lanza_no_deja_el_trabajo_colgado():
    avisos = Avisos()
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: ServicioFalso(lanzar=True), notificar=avisos)
    await gestor.iniciar(
        preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="asistido", aprobar=_aprobado
    )
    await _esperar(gestor)
    assert gestor.actual.estado == "fallido"
    assert avisos.mensajes and avisos.mensajes[0].startswith("❌")


async def test_cerrar_cancela_el_trabajo_vivo():
    servicio = ServicioFalso(bloquear=True)
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio)
    await gestor.iniciar(preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido")
    await asyncio.sleep(0)
    await gestor.cerrar()
    assert gestor.actual.estado == "cancelado"
    assert gestor.actual.tarea.done()


async def test_cerrar_con_un_trabajo_vivo_avisa_la_cancelacion_al_operador():
    """Quien lanzó la etapa 9 desde Telegram se entera si la app la cancela al cerrarse
    (review Qodo, PR #740): sin el aviso, espera un veredicto que nunca llega."""
    servicio = ServicioFalso(bloquear=True)
    avisos = Avisos()
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio, notificar=avisos)
    await gestor.iniciar(preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido")
    await asyncio.sleep(0)

    await gestor.cerrar()

    assert gestor.actual.estado == "cancelado"
    assert len(avisos.mensajes) == 1 and avisos.mensajes[0].startswith("⏹️")


async def test_cerrar_antes_de_que_el_trabajo_arranque_avisa_la_cancelacion():
    """Lanzado y cerrado en la misma vuelta del loop: la task se cancela antes de entrar
    a `_correr`, así que su handler nunca corre. `cerrar` cierra el trabajo igual, y el
    aviso sale UNA vez (review CodeRabbit, PR #740)."""
    servicio = ServicioFalso(bloquear=True)
    avisos = Avisos()
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio, notificar=avisos)
    await gestor.iniciar(preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido")

    await gestor.cerrar()  # sin ceder el loop: la task todavía no arrancó

    assert gestor.actual.estado == "cancelado"
    assert not gestor.en_curso()
    assert len(avisos.mensajes) == 1 and avisos.mensajes[0].startswith("⏹️")
    assert servicio.llamadas == []


async def test_cerrar_con_aviso_colgado_no_retiene_la_cancelacion():
    servicio = ServicioFalso(bloquear=True)

    async def _colgado(_mensaje: str) -> None:
        await asyncio.Event().wait()

    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio, notificar=_colgado)
    await gestor.iniciar(preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido")
    await asyncio.sleep(0)

    await asyncio.wait_for(gestor.cerrar(), timeout=lod_tools.PLAZO_DEL_AVISO_DE_CANCELACION_S + 2)

    assert gestor.actual.estado == "cancelado"
    assert gestor.actual.tarea.cancelled()


async def test_cerrar_cancelado_por_quien_cierra_propaga_la_cancelacion():
    """Si a ``cerrar()`` lo cancelan (``stop()`` con su plazo vencido), esa cancelación
    es de quien cierra y se propaga; sólo la del trabajo que ``cerrar`` pidió se absorbe."""

    class _LimpiezaLenta(ServicioFalso):
        def __init__(self) -> None:
            super().__init__(bloquear=True)
            self.limpiando = asyncio.Event()

        async def execute(self, **kwargs):
            try:
                return await super().execute(**kwargs)
            except asyncio.CancelledError:
                self.limpiando.set()
                await asyncio.sleep(10)  # matar el árbol de procesos, rollback…
                raise

    servicio = _LimpiezaLenta()
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio)
    await gestor.iniciar(preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido")
    await asyncio.sleep(0)
    cierre = asyncio.create_task(gestor.cerrar())
    await asyncio.wait_for(servicio.limpiando.wait(), timeout=5)
    cierre.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(cierre, timeout=5)


async def test_un_aviso_que_falla_no_cambia_el_veredicto():
    async def _roto(_mensaje: str) -> None:
        raise RuntimeError("Telegram caído")

    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: ServicioFalso(), notificar=_roto)
    await gestor.iniciar(preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido")
    await _esperar(gestor)
    assert gestor.actual.estado == "exitoso"


async def test_estado_sin_trabajos_y_handlers_sin_gestor():
    assert GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: None).estado()["estado"] == "sin_trabajos"
    assert json.loads(await lods_status(None))["success"] is False
    respuesta = json.loads(
        await generate_lods(
            None, preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido"
        )
    )
    assert respuesta == {"success": False, "message": MOTIVO_SIN_SERVICIO}


# =============================================================================
# Guard de etapas previas (SOP §5.2): la decisión de seguir sin ellas es humana
# =============================================================================

_FALTANTES = ("etapa 7 (Synthesis): 'Synthesis.esp' no está habilitado en el perfil",)


class AprobadorDeEtapas:
    def __init__(self, resultado: ResultadoConfirmacion, *, bloquear: bool = False) -> None:
        self.pedidos: list[tuple[str, ...]] = []
        self._resultado = resultado
        self._liberar = asyncio.Event()
        self._bloquear = bloquear

    async def __call__(self, faltantes: tuple[str, ...]) -> ResultadoConfirmacion:
        self.pedidos.append(faltantes)
        if self._bloquear:
            await self._liberar.wait()
        return self._resultado


async def test_con_etapas_completas_no_se_pregunta_nada():
    servicio = ServicioFalso()
    aprobador = AprobadorDeEtapas(ResultadoConfirmacion.APROBADA)
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio, aprobar_sin_etapas_previas=aprobador)
    respuesta = await gestor.iniciar(
        preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido"
    )
    await _esperar(gestor)
    assert respuesta["estado"] == "iniciado"
    assert servicio.verificaciones == 1
    assert aprobador.pedidos == []
    assert len(servicio.llamadas) == 1


async def test_sin_canal_para_preguntar_las_etapas_faltantes_cortan_antes_de_lanzar(caplog):
    servicio = ServicioFalso(faltantes=_FALTANTES)
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio)
    respuesta = await gestor.iniciar(
        preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido"
    )
    assert respuesta["success"] is False
    assert respuesta["etapas_faltantes"] == list(_FALTANTES)
    assert "Synthesis" in respuesta["message"]
    assert gestor.actual is None
    assert servicio.llamadas == []
    assert respuesta["message"] in _registro_remoto_antes_de_la_tx(caplog).getMessage()


async def test_el_operador_aprueba_seguir_sin_etapas_previas(caplog):
    servicio = ServicioFalso(faltantes=_FALTANTES)
    aprobador = AprobadorDeEtapas(ResultadoConfirmacion.APROBADA, bloquear=True)
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio, aprobar_sin_etapas_previas=aprobador)

    respuesta = await gestor.iniciar(
        preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido"
    )

    # Responde YA (la aprobación humana no entra en el round de 120 s del router).
    assert respuesta["success"] is True
    assert respuesta["estado"] == "esperando_aprobacion"
    assert respuesta["etapas_faltantes"] == list(_FALTANTES)
    await asyncio.sleep(0)
    assert gestor.actual.estado == "esperando_aprobacion"
    assert gestor.en_curso()
    assert servicio.llamadas == []
    aprobador._liberar.set()
    await _esperar(gestor)
    assert aprobador.pedidos == [_FALTANTES]
    assert len(servicio.llamadas) == 1
    assert gestor.actual.estado == "exitoso"
    assert "SKIPPED_EXPLICIT:" in _registro_remoto_antes_de_la_tx(caplog).getMessage()


@pytest.mark.parametrize(
    "decision",
    [ResultadoConfirmacion.DENEGADA, ResultadoConfirmacion.TIMEOUT, ResultadoConfirmacion.CANAL_NO_DISPONIBLE],
)
async def test_sin_aprobacion_del_operador_la_etapa_9_no_arranca(decision, caplog):
    servicio = ServicioFalso(faltantes=_FALTANTES)
    avisos = Avisos()
    gestor = GestorDeTrabajosDeLods(
        proveedor_de_servicio=lambda: servicio,
        notificar=avisos,
        aprobar_sin_etapas_previas=AprobadorDeEtapas(decision),
    )
    await gestor.iniciar(preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido")
    await _esperar(gestor)
    assert servicio.llamadas == []
    assert gestor.actual.estado == "fallido"
    assert gestor.actual.resultado["success"] is False
    assert "Synthesis" in avisos.mensajes[0]
    assert decision.value in gestor.actual.resultado["message"]

    assert gestor.actual.resultado["message"] in _registro_remoto_antes_de_la_tx(caplog).getMessage()


@pytest.mark.parametrize("motivo", ["corrida_del_servicio", "checklist"])
async def test_el_corte_temprano_del_servicio_queda_registrado(motivo, caplog):
    servicio = MagicMock(spec=DynDOLODPipelineService)
    servicio.execute = AsyncMock()
    servicio.rechazo_si_hay_corrida_en_curso.return_value = None
    servicio.verificar_checklist = AsyncMock(return_value=None)
    if motivo == "corrida_del_servicio":
        servicio.rechazo_si_hay_corrida_en_curso.return_value = {
            "success": False,
            "message": "ya hay una corrida de etapa 9 desde la GUI",
            "reason": guia.RAZON_ETAPA_EN_CURSO,
        }
    else:
        bloqueante = guia.resultado(guia.IdPrecondicion.HERRAMIENTAS_FUERA_DEL_JUEGO, guia.Estado.FALLA)
        servicio.verificar_checklist.return_value = guia.ChecklistDeEtapa9(resultados=(bloqueante,))
    aprobador = AsyncMock(return_value=ResultadoConfirmacion.APROBADA)
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio, aprobar_sin_etapas_previas=aprobador)

    respuesta = await gestor.iniciar(
        preset="Medium", run_texgen=True, create_snapshot=False, interaction_mode="asistido"
    )

    assert respuesta["success"] is False
    assert respuesta["message"] in _registro_remoto_antes_de_la_tx(caplog).getMessage()
    assert gestor.actual is None
    aprobador.assert_not_called()
    servicio.verificar_etapas_previas.assert_not_called()
    servicio.execute.assert_not_called()


@pytest.mark.parametrize("superficie", ["gestor_sin_servicio", "handler_sin_gestor"])
async def test_el_corte_sin_servicio_queda_registrado(superficie, caplog):
    """Sin servicio (o sin gestor) la etapa 9 remota corta antes del guard: el corte también deja su registro."""
    if superficie == "gestor_sin_servicio":
        gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: None)
        respuesta = await gestor.iniciar(
            preset="Medium", run_texgen=True, create_snapshot=False, interaction_mode="asistido"
        )
        assert gestor.actual is None
    else:
        respuesta = json.loads(
            await generate_lods(
                None, preset="Medium", run_texgen=True, create_snapshot=False, interaction_mode="asistido"
            )
        )

    assert respuesta == {"success": False, "message": MOTIVO_SIN_SERVICIO}
    assert MOTIVO_SIN_SERVICIO in _registro_remoto_antes_de_la_tx(caplog).getMessage()


async def test_el_backend_no_listo_corta_sin_preguntar_y_deja_un_registro(monkeypatch, caplog):
    """H-6/B-3: no se pregunta por una corrida que el backend no puede servir, y el corte deja su registro.

    Desde SEC-01 el preflight corre en la compuerta del lanzamiento, así que el corte llega ANTES de crear
    el trabajo: no hay pregunta del operador (ni la de la corrida ni la del override) ni, por supuesto,
    ``spawn``. El trabajo tampoco existe, así que ``lods_status`` no inventa una corrida que nunca empezó.
    """
    servicio = ServicioFalso(faltantes=_FALTANTES)
    monkeypatch.setattr(
        servicio, "verificar_backend_listo", AsyncMock(return_value=PreflightDeBackend.bloqueado("bridge caído"))
    )
    aprobador = AsyncMock(return_value=ResultadoConfirmacion.APROBADA)
    aprobador_de_la_corrida = AsyncMock()
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio, aprobar_sin_etapas_previas=aprobador)

    respuesta = await gestor.iniciar(
        preset="Medium",
        run_texgen=True,
        create_snapshot=False,
        interaction_mode="asistido",
        aprobar=aprobador_de_la_corrida,
    )

    assert gestor.actual is None
    assert respuesta["success"] is False
    assert "bridge caído" in respuesta["message"]
    assert respuesta["backend_no_listo"] == "bridge caído"
    assert respuesta["message"] in _registro_remoto_antes_de_la_tx(caplog).getMessage()
    aprobador.assert_not_called()
    aprobador_de_la_corrida.assert_not_called()
    assert servicio.llamadas == []


async def test_el_error_del_aprobador_conserva_el_traceback_en_un_solo_registro(caplog):
    servicio = ServicioFalso(faltantes=_FALTANTES)
    error = OSError("el canal falló")
    aprobador = AsyncMock(side_effect=error)
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio, aprobar_sin_etapas_previas=aprobador)

    await gestor.iniciar(
        preset="Medium", run_texgen=True, create_snapshot=False, interaction_mode="asistido", aprobar=_aprobado
    )
    await _esperar(gestor)

    assert gestor.actual.estado == "fallido"
    registro = _registro_remoto_antes_de_la_tx(caplog)
    assert registro.exc_info is not None and registro.exc_info[1] is error
    assert ResultadoConfirmacion.CANAL_NO_DISPONIBLE.value in gestor.actual.resultado["message"]
    aprobador.assert_awaited_once_with(_FALTANTES)
    assert servicio.llamadas == []


@pytest.mark.parametrize("modo", [None, "unattended", "ASISTIDO", "", 1, True], ids=repr)
async def test_modo_remoto_invalido_con_faltantes_se_rechaza_antes_de_admitir_el_trabajo(modo, caplog):
    servicio = ServicioFalso(resultado={"success": False, "message": "modo rechazado"}, faltantes=_FALTANTES)
    aprobador = AsyncMock(return_value=ResultadoConfirmacion.APROBADA)
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio, aprobar_sin_etapas_previas=aprobador)

    respuesta = await gestor.iniciar(preset="Medium", run_texgen=True, create_snapshot=False, interaction_mode=modo)
    if gestor.actual is not None:
        await _esperar(gestor)

    with pytest.raises(ValueError) as error:
        modo_de_interaccion_desde(modo)
    assert respuesta["success"] is False
    assert respuesta["message"] == str(error.value)
    assert gestor.actual is None
    assert gestor.estado()["estado"] == "sin_trabajos"
    assert servicio.verificaciones == 0
    assert servicio.llamadas == []
    aprobador.assert_not_called()
    registro = _registro_remoto_antes_de_la_tx(caplog)
    assert respuesta["message"] in registro.getMessage()
    assert "SKIPPED_EXPLICIT" not in registro.getMessage()


async def test_una_verificacion_que_lanza_es_una_etapa_faltante():
    servicio = ServicioFalso(verificacion_lanza=True)
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio)
    respuesta = await gestor.iniciar(
        preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido"
    )
    assert respuesta["success"] is False
    assert "disco desconectado" in respuesta["etapas_faltantes"][0]
    assert servicio.llamadas == []


async def test_cerrar_durante_la_aprobacion_cancela_sin_lanzar(caplog):
    servicio = ServicioFalso(faltantes=_FALTANTES)
    aprobador = AprobadorDeEtapas(ResultadoConfirmacion.APROBADA, bloquear=True)
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio, aprobar_sin_etapas_previas=aprobador)
    await gestor.iniciar(preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido")
    await asyncio.sleep(0)
    await gestor.cerrar()
    assert aprobador.pedidos == [_FALTANTES]
    assert gestor.actual.estado == "cancelado"
    assert servicio.llamadas == []
    assert not [r for r in caplog.records if r.name == lod_tools.__name__ and r.levelno >= logging.WARNING]


async def test_dos_lanzamientos_concurrentes_no_pasan_los_dos_el_guard():
    """La verificación corre en un hilo: el chequeo de "ya hay uno" no puede
    quedar del otro lado de ese ``await``."""
    servicio = ServicioFalso(bloquear=True)
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio)
    primero, segundo = await asyncio.gather(
        gestor.iniciar(preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido"),
        gestor.iniciar(preset="Medium", run_texgen=True, create_snapshot=True, interaction_mode="desatendido"),
    )
    assert sorted([primero["success"], segundo["success"]]) == [False, True]
    servicio.liberar()
    await _esperar(gestor)
    assert len(servicio.llamadas) == 1


def test_el_modelo_no_tiene_un_parametro_para_saltear_el_guard():
    """El override del guard es la aprobación remota del operador, no un campo de la tool."""
    assert set(GenerateLodsParams.model_fields) == {"interaction_mode", "preset", "run_texgen", "create_snapshot"}


# =============================================================================
# Tools del agente
# =============================================================================


def _registry(gestor: GestorDeTrabajosDeLods | None) -> AsyncToolRegistry:
    return AsyncToolRegistry(registry=MagicMock(), mo2=MagicMock(), sync_engine=MagicMock(), lod_jobs=gestor)


async def test_la_tool_remota_lanza_el_trabajo_por_el_registro():
    servicio = ServicioFalso()
    registro = _registry(GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio))
    respuesta = json.loads(await registro.execute("generate_lods", {"interaction_mode": "desatendido"}))
    assert respuesta["success"] is True
    await asyncio.sleep(0.05)
    assert servicio.llamadas == [
        {"preset": "Medium", "run_texgen": True, "create_snapshot": True, "interaction_mode": "desatendido"}
    ]
    estado = json.loads(await registro.execute("lods_status", {}))
    assert estado["trabajo_id"] == respuesta["trabajo_id"]


async def test_el_modo_es_obligatorio_y_cerrado_en_el_schema():
    registro = _registry(GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: ServicioFalso()))
    with pytest.raises(pydantic.ValidationError):
        await registro.execute("generate_lods", {})
    with pytest.raises(pydantic.ValidationError):
        await registro.execute("generate_lods", {"interaction_mode": "unattended"})
    with pytest.raises(pydantic.ValidationError):
        await registro.execute("generate_lods", {"interaction_mode": "desatendido", "preset": "Ultra"})


def test_el_schema_de_la_tool_es_el_que_ve_el_llm():
    esquema = GenerateLodsParams.model_json_schema()
    assert esquema["required"] == ["interaction_mode"]
    assert set(esquema["properties"]) == {"interaction_mode", "preset", "run_texgen", "create_snapshot"}


def test_las_dos_superficies_piden_el_mismo_parametro_al_mismo_servicio():
    """Paridad enumerada: GUI (dispatcher) y remota (agente) → ``execute`` del servicio."""
    del_servicio = set(inspect.signature(DynDOLODPipelineService.execute).parameters) - {"self"}
    de_la_tool = set(GenerateLodsParams.model_fields)
    assert de_la_tool <= del_servicio
    assert de_la_tool <= _VALID_LOD_KEYS
    assert "interaction_mode" in _VALID_LOD_KEYS & de_la_tool


# =============================================================================
# Cableado: AppContext / bootloader
# =============================================================================


def _arbol(relativa: str) -> ast.Module:
    return ast.parse((RAIZ / relativa).read_text(encoding="utf-8"))


def test_el_app_context_le_da_el_gestor_al_registro_del_agente():
    arbol = _arbol("sky_claw/app_context.py")
    registros = [
        n
        for n in ast.walk(arbol)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "AsyncToolRegistry"
    ]
    assert registros, "el detector tiene que ver la construcción del registro"
    for llamada in registros:
        assert "lod_jobs" in {kw.arg for kw in llamada.keywords}


def test_el_bootloader_publica_el_servicio_del_supervisor():
    arbol = _arbol("sky_claw/app/gui/_bootloader.py")
    publicaciones = [
        n
        for n in ast.walk(arbol)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "publicar_servicio_de_etapa9"
    ]
    assert len(publicaciones) == 1
    argumento = publicaciones[0].args[0]
    assert isinstance(argumento, ast.Attribute) and argumento.attr == "dyndolod_service"
    # Y la publicación espera a que el supervisor haya inicializado locks, journal y
    # bus (review Codex, PR #740): antes, un `generate_lods` que llegara por Telegram
    # durante el arranque encontraba `LockManager not initialized`.
    contenedoras = [
        f
        for f in ast.walk(arbol)
        if isinstance(f, ast.AsyncFunctionDef) and any(n is publicaciones[0] for n in ast.walk(f))
    ]
    publicador = max(contenedoras, key=lambda f: f.lineno)  # la más interna
    esperas = [
        n.lineno
        for n in ast.walk(publicador)
        if isinstance(n, ast.Await)
        and isinstance(n.value, ast.Call)
        and isinstance(n.value.func, ast.Attribute)
        and n.value.func.attr == "esperar_listo"
    ]
    assert esperas and min(esperas) < publicaciones[0].lineno


async def test_start_con_los_recursos_inicializados_recien_se_declara_listo():
    from unittest.mock import AsyncMock, MagicMock

    from sky_claw.app.orchestrator.supervisor import SupervisorAgent

    sup = SupervisorAgent.__new__(SupervisorAgent)
    sup._listo = asyncio.Event()
    orden: list[str] = []
    listo = asyncio.create_task(sup.esperar_listo())

    def _paso(nombre: str):
        async def _registrar(*_a, **_k):
            await asyncio.sleep(0)
            assert not listo.done(), f"el supervisor se declaró listo antes de {nombre}"
            orden.append(nombre)

        return AsyncMock(side_effect=_registrar)

    sup.db = MagicMock(init_db=_paso("db"), close=AsyncMock())
    sup.journal = MagicMock(open=_paso("journal"), close=AsyncMock())
    sup.snapshot_manager = MagicMock(initialize=_paso("snapshots"))
    sup._lock_manager = MagicMock(initialize=_paso("locks"), close=AsyncMock())
    sup._event_bus = MagicMock(start=_paso("bus"), stop=AsyncMock(), subscribe=MagicMock())
    sup.interface = MagicMock()
    sup._tool_dispatcher = MagicMock(drain=AsyncMock())
    sup._cerrar_coordinacion_propia = AsyncMock()

    async def _demonios() -> None:
        await asyncio.sleep(0)
        assert listo.done()
        orden.append("demonios")

    sup._run_daemons_and_interface = _demonios

    await sup.start()

    assert orden == ["db", "journal", "snapshots", "locks", "bus", "demonios"]


def test_ningun_modulo_del_agente_construye_un_servicio_de_etapa9():
    culpables = []
    for archivo in sorted((RAIZ / "sky_claw" / "app" / "agent").rglob("*.py")):
        for nodo in ast.walk(ast.parse(archivo.read_text(encoding="utf-8"))):
            if (
                isinstance(nodo, ast.Call)
                and isinstance(nodo.func, ast.Name)
                and nodo.func.id in {"DynDOLODPipelineService", "DynDOLODRunner"}
            ):
                culpables.append(str(archivo.relative_to(RAIZ)))
    assert culpables == []


# =============================================================================
# Adaptador HITL remoto
# =============================================================================


def _solicitud_configuracion() -> SolicitudAprobacionDesatendida:
    return SolicitudAprobacionDesatendida(
        herramientas=(
            ResumenDeHerramienta(
                tool="DynDOLOD",
                version="3.0.0.209",
                exe_sha256="b67625eb" + "0" * 56,
                preset=r"C:\Modding\DynDOLOD\Edit Scripts\DynDOLOD\Presets\DynDOLOD_SSE_Default.ini",
                preset_huella="abcdef0123456789" * 4,
                preset_de_calidad="Medium",
                output_esperado=r"E:\Work\DynDOLOD\DynDOLOD",
            ),
        ),
        preset_pedido="Medium",
        run_texgen=False,
        timeout_seconds=900.0,
    )


@pytest.mark.parametrize(
    ("decision", "esperado"),
    [
        (Decision.APPROVED, ResultadoConfirmacion.APROBADA),
        (Decision.DENIED, ResultadoConfirmacion.DENEGADA),
        (Decision.TIMEOUT, ResultadoConfirmacion.TIMEOUT),
    ],
)
async def test_el_aprobador_remoto_traduce_la_decision_del_guard(decision, esperado):
    guard = HITLGuard(timeout=5)
    vistos: list[object] = []

    async def _notificar(req):
        vistos.append(req)
        await guard.respond(req.request_id, decision is Decision.APPROVED) if decision is not Decision.TIMEOUT else None

    guard._notify = _notificar  # noqa: SLF001 -- el seam de notificación del guard
    aprobador = AprobadorDesatendidoHITL(hitl_guard=guard)
    solicitud = _solicitud_configuracion()
    if decision is Decision.TIMEOUT:
        solicitud = SolicitudAprobacionDesatendida(
            herramientas=solicitud.herramientas, preset_pedido="Medium", run_texgen=False, timeout_seconds=0.05
        )
    assert await aprobador.aprobar_configuracion(solicitud) is esperado
    assert vistos[0].category == CATEGORIA_DYNDOLOD_DESATENDIDO
    assert vistos[0].request_id.startswith("dyndolod-desatendido-")


async def test_sin_guard_el_aprobador_es_canal_no_disponible():
    aprobador = AprobadorDesatendidoHITL(hitl_guard=None)
    assert (
        await aprobador.aprobar_configuracion(_solicitud_configuracion()) is ResultadoConfirmacion.CANAL_NO_DISPONIBLE
    )
    modal = SolicitudModalConocido(
        tool="TexGen", pid=1, modal_id="m", instruccion="x", descripcion="y", timeout_seconds=1.0
    )
    assert await aprobador.aprobar_modal(modal) is ResultadoConfirmacion.CANAL_NO_DISPONIBLE


@pytest.mark.parametrize(
    ("decision", "esperado"),
    [
        (Decision.APPROVED, ResultadoConfirmacion.APROBADA),
        (Decision.DENIED, ResultadoConfirmacion.DENEGADA),
    ],
)
async def test_el_aprobador_remoto_pregunta_por_las_etapas_faltantes(decision, esperado):
    guard = HITLGuard(timeout=5)
    vistos: list[object] = []

    async def _notificar(req):
        vistos.append(req)
        await guard.respond(req.request_id, decision is Decision.APPROVED)

    guard._notify = _notificar  # noqa: SLF001 -- el seam de notificación del guard
    resultado = await AprobadorDesatendidoHITL(hitl_guard=guard).aprobar_sin_etapas_previas(_FALTANTES)
    assert resultado is esperado
    assert vistos[0].category == CATEGORIA_DYNDOLOD_DESATENDIDO
    assert vistos[0].request_id.startswith("dyndolod-etapas-previas-")
    assert "Synthesis.esp" in vistos[0].detail


async def test_sin_guard_no_hay_aprobacion_para_saltear_etapas():
    resultado = await AprobadorDesatendidoHITL(hitl_guard=None).aprobar_sin_etapas_previas(_FALTANTES)
    assert resultado is ResultadoConfirmacion.CANAL_NO_DISPONIBLE


def test_el_app_context_cablea_el_aprobador_de_etapas_previas_del_guard():
    arbol = _arbol("sky_claw/app_context.py")
    gestores = [
        n
        for n in ast.walk(arbol)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "GestorDeTrabajosDeLods"
    ]
    assert len(gestores) == 1
    aprobador = {kw.arg: kw.value for kw in gestores[0].keywords}["aprobar_sin_etapas_previas"]
    assert isinstance(aprobador, ast.Attribute) and aprobador.attr == "aprobar_sin_etapas_previas"


def test_el_prompt_de_configuracion_muestra_lo_que_se_aprueba():
    reason, detail = texto_de_configuracion(_solicitud_configuracion())
    assert "DESATENDIDA" in reason and "sin intervención en la PC" in reason
    assert "Preset=Medium" in detail
    assert "huella abcdef012345" in detail
    assert r"E:\Work\DynDOLOD\DynDOLOD" in detail


def test_texto_de_configuracion_declara_irreversibilidad_sin_snapshot():
    base = _solicitud_configuracion()
    sin_snapshot = SolicitudAprobacionDesatendida(
        herramientas=base.herramientas,
        preset_pedido=base.preset_pedido,
        run_texgen=base.run_texgen,
        timeout_seconds=base.timeout_seconds,
        create_snapshot=False,
    )
    _, detail_sin = texto_de_configuracion(sin_snapshot)
    assert "SIN snapshot" in detail_sin
    assert "no se puede revertir" in detail_sin

    _, detail_con = texto_de_configuracion(base)
    assert "snapshot: sí" in detail_con
    assert "poder revertir" in detail_con


def test_el_servicio_propaga_create_snapshot_a_la_aprobacion_desatendida():
    """Ancla AST: ``DynDOLODPipelineService.execute`` reenvía ``create_snapshot`` al pedido remoto."""
    arbol = _arbol("sky_claw/local/tools/dyndolod_service.py")
    llamadas = [
        n
        for n in ast.walk(arbol)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "preparar_interaccion_desatendida"
    ]
    assert len(llamadas) == 1
    keywords = {kw.arg: kw.value for kw in llamadas[0].keywords}
    assert "create_snapshot" in keywords
    assert ast.unparse(keywords["create_snapshot"]) == "create_snapshot"


def test_el_runner_propaga_create_snapshot_a_la_solicitud_desatendida():
    """Ancla AST: ``preparar_interaccion_desatendida`` pasa ``create_snapshot`` a la solicitud."""
    arbol = _arbol("sky_claw/local/tools/dyndolod_runner.py")
    solicitudes = [
        n
        for n in ast.walk(arbol)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "SolicitudAprobacionDesatendida"
    ]
    assert len(solicitudes) == 1
    keywords = {kw.arg: kw.value for kw in solicitudes[0].keywords}
    assert "create_snapshot" in keywords
    assert ast.unparse(keywords["create_snapshot"]) == "create_snapshot"


def test_el_prompt_del_modal_cita_la_instruccion_exacta():
    reason, detail = texto_de_modal(
        SolicitudModalConocido(
            tool="TexGen",
            pid=7,
            modal_id="texgen_stitched_lod_previo",
            instruccion="Found stitched object LOD textures from earlier TexGen generation installed in game folder.",
            descripcion="explicación",
            timeout_seconds=900.0,
        )
    )
    assert "'Ignore'" in reason
    assert "Found stitched object LOD textures" in detail


def test_la_gui_no_intercepta_la_categoria_desatendida():
    """La categoría cae al canal remoto: la GUI sólo estaciona sus cuatro categorías propias."""
    fuente = (RAIZ / "sky_claw" / "app" / "gui" / "controllers" / "ritual_runner.py").read_text(encoding="utf-8")
    assert "CATEGORIA_DYNDOLOD_DESATENDIDO" not in fuente
    assert "dyndolod_desatendido" not in fuente


# --------------------------------------------------------------------------------------------------------------------
# H-4: el estado de la cuarentena del broker VFS es visible desde ``lods_status`` (superficie del agente)
# --------------------------------------------------------------------------------------------------------------------

_CUARENTENA_ACTIVA = {"activa": True, "razon": "terminalidad desconocida", "como_liberar": "cerrá Sky-Claw y liberala"}


def test_estado_incluye_la_cuarentena_del_vfs_cuando_esta_activa():
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: None, consultar_cuarentena=lambda: _CUARENTENA_ACTIVA)

    estado = gestor.estado()

    assert estado["estado"] == "sin_trabajos"
    assert estado["cuarentena_vfs"] == _CUARENTENA_ACTIVA


@pytest.mark.parametrize("consulta", [None, lambda: None])
def test_estado_no_agrega_la_clave_sin_cuarentena(consulta):
    """Aditivo: sin cuarentena el contrato de ``lods_status`` no cambia (la paridad GUI/agente se compara por claves)."""
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: None, consultar_cuarentena=consulta)

    assert "cuarentena_vfs" not in gestor.estado()


def test_si_la_consulta_de_cuarentena_falla_estado_responde_igual(caplog):
    def consulta_rota():
        raise RuntimeError("el broker no responde")

    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: None, consultar_cuarentena=consulta_rota)

    estado = gestor.estado()

    assert estado["success"] is True and "cuarentena_vfs" not in estado


async def test_lods_status_del_agente_devuelve_la_cuarentena():
    gestor = GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: None, consultar_cuarentena=lambda: _CUARENTENA_ACTIVA)

    respuesta = json.loads(await lods_status(gestor))

    assert respuesta["cuarentena_vfs"]["activa"] is True
