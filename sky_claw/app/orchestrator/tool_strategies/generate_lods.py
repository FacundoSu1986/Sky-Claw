"""Strategy for the `generate_lods` tool."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from sky_claw.local.tools.dyndolod_guia import (
    ChecklistDeEtapa9,
    checklist_temprano,
    rechazo_temprano_por_corrida_en_curso,
    texto_de_corte_temprano,
)
from sky_claw.local.tools.dyndolod_runner import DynDOLODExecutionError
from sky_claw.local.tools.dyndolod_uia_contrato import CodigoDesatendido, ModoDeInteraccion, modo_de_interaccion_desde
from sky_claw.local.tools.dyndolod_uia_gate import ResultadoConfirmacion
from sky_claw.local.tools.stage_readiness import StageReadinessState
from sky_claw.local.validators.etapas_previas_lods import (
    EvidenciaDeEtapasPrevias,
    estados_para_publicar,
    evidencia_de_etapas_previas,
)

if TYPE_CHECKING:
    from sky_claw.local.tools.dyndolod_service import DynDOLODPipelineService

logger = logging.getLogger(__name__)

#: El canal humano al que se le pide seguir SIN las etapas previas: recibe cada etapa faltante y responde
#: con la decisión del operador. Misma forma que el del camino remoto (``lod_tools.AprobadorDeEtapasPrevias``).
AprobadorDeEtapasPrevias = Callable[[tuple[str, ...]], Awaitable[ResultadoConfirmacion]]

#: ``interaction_mode`` (#661) viaja igual que las demás claves: la superficie GUI
#: (dispatcher) y la remota (tool del agente) piden el MISMO parámetro del
#: servicio — ancla de paridad en ``tests/test_dyndolod_desatendido_remoto.py``.
_VALID_LOD_KEYS = {"preset", "run_texgen", "create_snapshot", "texgen_args", "dyndolod_args", "interaction_mode"}


#: Cada registro de esta strategy es de la etapa 9 y ocurre ANTES de que el servicio abra una transacción, así que su
#: ``tx_id`` es ``None`` (valor honesto para «sin TX», no ausencia de la clave: SOP §5 regla 5; ancla en
#: ``tests/test_etapas_previas_lods.py::test_todo_registro_con_etapa_de_la_strategy_lleva_tx_id``).
_EXTRA_DE_LA_ETAPA = {"pipeline_stage": 9, "tx_id": None}


#: «El payload no trae ``interaction_mode``»: distinto de un ``None`` explícito, que NO es un modo del contrato y lo
#: rechaza el servicio (review CodeRabbit, #906). Sin el centinela, ``None`` valía «ausente» y la guard le preguntaba
#: al operador —hasta el plazo— por una petición que ninguna aprobación puede volver ejecutable.
_SIN_MODO: Any = object()

_SKIPPED_EXPLICIT = StageReadinessState.SKIPPED_EXPLICIT.value


class GenerateLodsStrategy:
    name = "generate_lods"

    def __init__(
        self,
        service: DynDOLODPipelineService,
        aprobar_sin_etapas_previas: AprobadorDeEtapasPrevias | None = None,
    ) -> None:
        self.service = service
        # D-3: el canal por el que el operador de la GUI confirma seguir en modo ASISTIDO sin las etapas previas.
        # ``None`` significa que no hay a quién preguntarle, y entonces la corrida asistida con etapas faltantes
        # se corta (fail-closed): el guard nunca se salta en silencio.
        self._aprobar_sin_etapas_previas = aprobar_sin_etapas_previas

    def describe_for_approval(self, payload_dict: dict[str, Any]) -> str:
        # warn=False: execute() filters (and warns) again for the same payload —
        # warning here too would duplicate the log line per invocation.
        filtered = self._filter_payload(payload_dict, warn=False)
        if not filtered:
            return "payload: <empty>"
        parts = [f"{key}={value!r}" for key, value in sorted(filtered.items())]
        return "payload: " + ", ".join(parts)

    async def prepare_for_approval(self, payload_dict: dict[str, Any]) -> None:
        """Prueba el backend ANTES de que ``HitlGateMiddleware`` abra la espera humana de ``tool_execution`` (B-3).

        Es la cuarta pregunta previa al spawn de esta tool y la primera que el operador ve en el camino del
        dispatcher: aprobar ``generate_lods`` para que el backend refute la corrida es aprobar nada. La compuerta
        la llama como ``ApprovalPreparer`` y convierte la excepción en el error dict de la tool (el wrapping está
        FUERA del gate): el operador lee el motivo sin haber recibido ninguna pregunta. Vale para los dos modos de
        interacción: el backend le hace falta a cualquier corrida.

        #997: antes del backend, el checklist del operador. Con un ❌ la corrida va a cortar igual en el servicio, así
        que no se le pide aprobarla: el motivo llega en criollo al cartel (la guía del Panel muestra la lista completa).
        """
        filtrado = self._filter_payload(payload_dict, warn=False)
        # Una etapa 9 a la vez (GUI y agente): con otra corriendo, no se pide aprobar algo que se va a rechazar.
        en_curso = rechazo_temprano_por_corrida_en_curso(
            self.service, interaction_mode=filtrado.get("interaction_mode", ModoDeInteraccion.ASISTIDO)
        )
        if en_curso is not None:
            raise DynDOLODExecutionError(f"{en_curso['guia']['titulo']} {en_curso['guia']['arreglo']}")
        checklist = await checklist_temprano(self.service, run_texgen=_run_texgen_de(filtrado))
        if checklist is not None and not checklist.listo:
            raise DynDOLODExecutionError(texto_de_corte_temprano(checklist))
        backend = await self.service.verificar_backend_listo()
        if not backend.listo:
            raise DynDOLODExecutionError(
                f"{CodigoDesatendido.BACKEND_NOT_READY.value}: la etapa 9 no se lanza y no se te pide aprobarla "
                f"porque el backend no está listo: {backend.motivo}"
            )

    async def execute(self, payload_dict: dict[str, Any]) -> dict[str, Any]:
        filtered = self._filter_payload(payload_dict)
        modo = filtered.get("interaction_mode", _SIN_MODO)
        # Una etapa 9 a la vez, ANTES del checklist y de preguntar por las etapas previas: con otra corriendo, la
        # respuesta es el MISMO rechazo que daría el servicio (que igual lo hace cumplir en ``execute``).
        en_curso = rechazo_temprano_por_corrida_en_curso(
            self.service, interaction_mode=filtered.get("interaction_mode", ModoDeInteraccion.ASISTIDO)
        )
        if en_curso is not None:
            # SOP §5 regla 5: el desenlace se decide acá (el servicio no llega a correr), así que el registro va acá.
            logger.warning("la etapa 9 no se lanza: %s", en_curso["message"], extra=_EXTRA_DE_LA_ETAPA)
            return en_curso
        if _pide_modo_asistido(modo) or _pide_modo_desatendido(modo):
            # #997: el checklist ANTES de preguntarle nada al operador (etapas previas incluidas): con un ❌ la
            # corrida va a cortar igual en el servicio. Un modo inválido no pasa por acá: lo rechaza el servicio.
            checklist = await checklist_temprano(self.service, run_texgen=_run_texgen_de(filtered))
            if checklist is not None and not checklist.listo:
                return self._corte_por_checklist(checklist, asistido=_pide_modo_asistido(modo))
        if _pide_modo_asistido(modo):
            # D-3 (decisión del owner, 2026-11-11, que revirtió la exclusión anterior de SOP §5.2): la corrida
            # ASISTIDA de la GUI también verifica las etapas 6–8 y, si faltan, necesita la confirmación del
            # operador por su canal. Un modo inválido NO pasa por acá: lo rechaza el servicio.
            bloqueo = await self._guard_de_etapas_previas_del_asistido(run_texgen=_run_texgen_de(filtered))
            if bloqueo is not None:
                return bloqueo
        elif _pide_modo_desatendido(modo):
            # SOP §5.2 (#661, review Codex P1 en #740): el modo desatendido es un
            # camino NUEVO de LODs también por el dispatcher, así que nace con el
            # guard de etapas previas. Acá no hay canal remoto para el override del
            # operador (eso es del camino remoto): sin las etapas 6–8, corta.
            evidencia = await evidencia_de_etapas_previas(self.service.verificar_etapas_previas)
            if not evidencia.completas():
                faltantes = evidencia.faltantes
                mensaje = (
                    "la etapa 9 desatendida no se lanza: faltan etapas previas (SOP §5.2): "
                    + "; ".join(faltantes)
                    + ". Completalas, o corré la etapa 9 en modo asistido."
                )
                logger.warning("%s", mensaje, extra=_EXTRA_DE_LA_ETAPA)
                return {
                    "success": False,
                    "message": mensaje,
                    "errors": [mensaje],
                    "etapas_faltantes": list(faltantes),
                    # P0-C / P1-C: estados tipados por dependencia, derivados de los motivos (nunca del
                    # texto). En DESATENDIDO jamás hay override: los bloqueantes siguen MISSING/STALE.
                    "estados_etapas_previas": estados_para_publicar(
                        evidencia,
                        run_texgen=_run_texgen_de(filtered),
                        interaction_mode=ModoDeInteraccion.DESATENDIDO.value,
                    ),
                    "assisted": False,
                    "interaction_mode": ModoDeInteraccion.DESATENDIDO.value,
                }
        return await self.service.execute(**filtered)

    async def _guard_de_etapas_previas_del_asistido(self, *, run_texgen: bool = True) -> dict[str, Any] | None:
        """``None`` si la corrida asistida puede arrancar; si no, el resultado de error ya armado.

        Puede arrancar cuando las etapas 6–8 están completas, o cuando faltan y el operador confirma seguir igual.
        Cualquier otra respuesta (denegó, venció el plazo, no hay canal, el canal falló) corta antes del servicio.
        """
        evidencia = await evidencia_de_etapas_previas(self.service.verificar_etapas_previas)
        if evidencia.completas():
            return None
        faltantes = evidencia.faltantes
        # B-3 (H-6): antes de pedirle al operador que apruebe seguir sin las etapas previas, el backend tiene
        # que poder servir la corrida: aprobar una que va a morir en el spawn es aprobar nada. Con las etapas
        # completas no hay pregunta que proteger (arriba): el spawn mismo refuta un backend caído.
        backend = await self.service.verificar_backend_listo()
        if not backend.listo:
            return self._corte_por_backend_no_listo(backend.motivo, evidencia, run_texgen=run_texgen)
        decision, falla_del_canal = await self._pedir_confirmacion_sin_etapas_previas(faltantes)
        if decision is ResultadoConfirmacion.APROBADA:
            # P0-C: el override APROBADO en ASISTIDO declara SKIPPED_EXPLICIT en
            # el mapa tipado (jamás en desatendido). Se deja constancia en el
            # MISMO registro de la etapa, sin sumar uno nuevo.
            estados = estados_para_publicar(
                evidencia,
                run_texgen=run_texgen,
                override_hitl=True,
                interaction_mode=ModoDeInteraccion.ASISTIDO.value,
            )
            logger.warning(
                "etapa 9 asistida lanzada por override del operador con etapas previas faltantes "
                "(SOP §5.2) [SKIPPED_EXPLICIT: %s]: %s",
                ", ".join(sorted(dep for dep, estado in estados.items() if estado == _SKIPPED_EXPLICIT)),
                "; ".join(faltantes),
                extra=_EXTRA_DE_LA_ETAPA,
            )
            return None
        mensaje = (
            "la etapa 9 asistida no se lanza: faltan etapas previas (SOP §5.2): "
            + "; ".join(faltantes)
            + ". Completalas, o confirmá en la ventana de aprobación que querés seguir igual."
        )
        # SOP §5 regla 5: UN registro por intento bloqueado, acá donde se decide el desenlace. Si el canal falló,
        # su traceback viaja en este mismo registro (``exc_info``) en vez de en uno propio de la etapa.
        logger.warning(
            "%s (confirmación: %s)",
            mensaje,
            decision.value,
            exc_info=falla_del_canal,
            extra=_EXTRA_DE_LA_ETAPA,
        )
        return {
            "success": False,
            "message": mensaje,
            "errors": [mensaje],
            "etapas_faltantes": list(faltantes),
            "estados_etapas_previas": estados_para_publicar(
                evidencia, run_texgen=run_texgen, interaction_mode=ModoDeInteraccion.ASISTIDO.value
            ),
            "confirmacion": decision.value,
            "assisted": True,
            "interaction_mode": ModoDeInteraccion.ASISTIDO.value,
        }

    @staticmethod
    def _corte_por_checklist(checklist: ChecklistDeEtapa9, *, asistido: bool) -> dict[str, Any]:
        """Resultado de error cuando el checklist del operador tiene un ❌ (#997). El criollo va en ``guia``."""
        mensaje = checklist.mensaje_tecnico()
        logger.warning("la etapa 9 no se lanza: %s", mensaje, extra=_EXTRA_DE_LA_ETAPA)
        modo = ModoDeInteraccion.ASISTIDO if asistido else ModoDeInteraccion.DESATENDIDO
        return {
            "success": False,
            "message": mensaje,
            "errors": [mensaje],
            "reason": "ChecklistBloqueado",
            "checklist": checklist.to_dict(),
            "guia": checklist.guia(),
            "assisted": asistido,
            "interaction_mode": modo.value,
        }

    @staticmethod
    def _corte_por_backend_no_listo(
        motivo: str, evidencia: EvidenciaDeEtapasPrevias, *, run_texgen: bool
    ) -> dict[str, Any]:
        """Resultado de error del guard asistido cuando el backend no puede servir la corrida (sin pregunta previa)."""
        mensaje = (
            f"{CodigoDesatendido.BACKEND_NOT_READY.value}: la etapa 9 asistida no se lanza y no se te pide "
            f"confirmar las etapas previas faltantes porque el backend no está listo: {motivo}"
        )
        logger.warning("%s", mensaje, extra=_EXTRA_DE_LA_ETAPA)
        return {
            "success": False,
            "message": mensaje,
            "errors": [mensaje],
            "etapas_faltantes": list(evidencia.faltantes),
            # P1-C: el mismo mapa tipado que el resto de los cortes; sin pregunta no hay override.
            "estados_etapas_previas": estados_para_publicar(
                evidencia, run_texgen=run_texgen, interaction_mode=ModoDeInteraccion.ASISTIDO.value
            ),
            "backend_no_listo": motivo,
            "assisted": True,
            "interaction_mode": ModoDeInteraccion.ASISTIDO.value,
        }

    async def _pedir_confirmacion_sin_etapas_previas(
        self, faltantes: tuple[str, ...]
    ) -> tuple[ResultadoConfirmacion, Exception | None]:
        """Le pregunta al operador. Fail-closed: sin canal, o con un canal que explota, es «no disponible».

        No loguea: devuelve la falla del canal (si la hubo) para que el guard la registre junto con el desenlace,
        en un único registro de la etapa (SOP §5 regla 5, «log once»).
        """
        aprobar = self._aprobar_sin_etapas_previas
        if aprobar is None:
            return ResultadoConfirmacion.CANAL_NO_DISPONIBLE, None
        try:
            return await aprobar(faltantes), None
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- canal humano: cualquier falla es «no disponible», nunca «sí»
            return ResultadoConfirmacion.CANAL_NO_DISPONIBLE, exc

    def _filter_payload(self, payload_dict: dict[str, Any], *, warn: bool = True) -> dict[str, Any]:
        filtered = {key: value for key, value in payload_dict.items() if key in _VALID_LOD_KEYS}
        unexpected = payload_dict.keys() - _VALID_LOD_KEYS
        if unexpected and warn:
            logger.warning("Dropping unexpected payload keys in %s: %s", self.name, unexpected)
        return filtered


def _run_texgen_de(payload: dict[str, Any]) -> bool:
    """El ``run_texgen`` que el servicio va a usar (default ``True``, como su firma)."""
    return bool(payload.get("run_texgen", True))


def _pide_modo_asistido(valor: object) -> bool:
    """``True`` para un modo ASISTIDO válido o con la clave ausente (el default); un valor inválido —``None`` explícito
    incluido— lo rechaza el servicio."""
    if valor is _SIN_MODO:
        return True
    try:
        return modo_de_interaccion_desde(valor) is ModoDeInteraccion.ASISTIDO
    except ValueError:
        return False


def _pide_modo_desatendido(valor: object) -> bool:
    """``True`` sólo para un modo DESATENDIDO válido; un valor inválido (o la clave ausente) no lo es."""
    if valor is _SIN_MODO:
        return False
    try:
        return modo_de_interaccion_desde(valor) is ModoDeInteraccion.DESATENDIDO
    except ValueError:
        return False
