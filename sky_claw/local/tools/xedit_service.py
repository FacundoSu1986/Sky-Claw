"""XEditPipelineService — servicio dedicado para parcheo transaccional xEdit.

Extraído de ``supervisor.py`` como parte del Sprint 2 Fase 4 (Strangler Fig).
Reemplaza el manejo manual de snapshots/rollback con
:class:`SnapshotTransactionLock` para atomicidad y seguridad concurrente.

Regla T11: toda excepción dentro del context manager activa rollback automático
vía ``__aexit__``. El bloque ``except Exception`` exterior marca el journal y
retorna un dict de error serializable — nunca propaga hacia el Supervisor.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import pathlib
import re
import time
from typing import TYPE_CHECKING, Any

from sky_claw.app.core.event_bus import CoreEventBus, Event
from sky_claw.app.core.event_payloads import (
    XEditPatchCompletedPayload,
    XEditPatchStartedPayload,
)
from sky_claw.app.db.locks import (
    DistributedLockManager,
    LockAcquisitionError,
    SnapshotTransactionLock,
)
from sky_claw.local.ai.patch_advisor_llm import LLMCallable, PatchAdvisorLLM
from sky_claw.local.tools.cierre_historial import commitear_o_avisar
from sky_claw.local.xedit.conflict_analyzer import ConflictReport, RecordConflict
from sky_claw.local.xedit.patch_orchestrator import (
    PatchingError,
    PatchOrchestrator,
    PatchPlan,
    PatchResult,
    PatchStrategyType,
)
from sky_claw.local.xedit.record_dump_parser import RecordDump, normalize_form_id, parse_dump_output
from sky_claw.local.xedit.runner import ScriptExecutionResult, XEditError, XEditRunner, XEditWriteError

if TYPE_CHECKING:
    from sky_claw.app.core.path_resolver import PathResolutionService
    from sky_claw.app.db.journal import OperationJournal
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.local.ai.recommendation import PatchRecommendation
    from sky_claw.local.validators.preflight import PreflightReport, PreflightService

logger = logging.getLogger(__name__)


def _coincide_con_conflicto(dump: RecordDump, conflicto: RecordConflict) -> bool:
    """El índice del FormID sólo identifica un plugin dentro de la misma carga de xEdit."""
    if dump.record_type != conflicto.record_type or dump.editor_id != conflicto.editor_id or not conflicto.losers:
        return False
    # list_all_conflicts escribe el master al final de los perdedores. dump_record_detail
    # lo escribe primero, seguido de los overrides en orden de carga y un único ganador.
    *intermedios, origen = conflicto.losers
    esperadas = [(p.casefold(), False) for p in (origen, *intermedios)]
    esperadas.append((conflicto.winner.casefold(), True))
    return [(v.plugin.casefold(), v.is_winner) for v in dump.versions] == esperadas


def _attach_preflight(result: dict[str, Any], report: PreflightReport | None) -> dict[str, Any]:
    """Adjunta el reporte de preflight al ``result`` cuando no está verde.

    Mismo criterio que ``loot_service`` (T-16b): un semáforo verde no ensucia el
    dict; amarillo/rojo viajan como ``result["preflight"]`` para que el panel vivo
    (``_ritual_preflight_panel``) los renderice.
    """
    if report is not None and report.status.value != "green":
        result["preflight"] = report.to_dict()
    return result


def _mensaje_rollback_incompleto(base: str, failures: list[str]) -> str:
    """Enriquece ``base`` nombrando los masters que quedaron sin restaurar.

    ``message`` es la única clave que el GUI muestra en el toast (vía
    ``normalize_tool_result``); sin los paths, el operador no sabría qué
    master(s) oficial(es) recuperar a mano tras un rollback incompleto.
    """
    if not failures:
        return base
    return f"{base} Rollback incompleto: recuperación manual requerida para {', '.join(failures)}."


_BACKUP_STAGING_DIR = ".skyclaw_backups/"

#: Lock resource id para la limpieza QuickAutoClean (serializa contra otras corridas).
XEDIT_CLEAN_RESOURCE_ID = "xedit-quickclean"

#: DLC oficiales sucios de Skyrim SE/AE que QuickAutoClean limpia (ITM/deleted refs).
#: Skyrim.esm NO se limpia. Viven en el directorio Data del juego (no son mods MO2).
_OFFICIAL_DIRTY_MASTERS: tuple[str, ...] = (
    "Update.esm",
    "Dawnguard.esm",
    "HearthFires.esm",
    "Dragonborn.esm",
)

#: SOP (local/AGENTS.md directiva #6, regla 8, §2.1): Dawnguard.esm exige DOS
#: pasadas automáticas de QAC. Una sola pasada es un defecto. La limpieza
#: manual de CELL 00016BCF / 0001FA4C / 0006C3B6 queda como paso de operador
#: (no es automatizable con ``-quickautoclean`` headless).
_DAWNGUARD_MASTER = "Dawnguard.esm"
PASADAS_QAC_DAWNGUARD = 2


def pasadas_qac_para(master: str) -> int:
    """Cuántas invocaciones de QuickAutoClean corren para *master*."""
    if master.casefold() == _DAWNGUARD_MASTER.casefold():
        return PASADAS_QAC_DAWNGUARD
    return 1


#: Celdas que el SOP exige limpiar A MANO después de las dos pasadas de QAC
#: (``local/AGENTS.md`` §2.1, anomalía Dawnguard + tabla de troubleshooting):
#: ``-quickautoclean -autoexit`` no las resuelve, así que son deuda operativa
#: que el resultado de ``quick_auto_clean`` debe declarar (campo
#: ``manual_pending``) en vez de reportar el master como limpio. El ancla
#: ``test_las_celdas_manuales_de_dawnguard_coinciden_con_el_sop`` compara este
#: tuple contra el SOP: editar uno sin el otro rompe el test.
CELDAS_MANUALES_DAWNGUARD: tuple[str, ...] = ("00016BCF", "0001FA4C", "0006C3B6")


class _ActionManifestError(Exception):
    """Interno (T-26): la emisión del manifiesto de vuelo falló. Se lanza DENTRO
    del lock (antes de mutar) para que el Ritual NO proceda sin manifiesto — la
    caja negra no es opcional cuando el journal está cableado (espejo de
    ``loot_service._ActionManifestError``)."""


class XEditPipelineService:
    """Servicio dedicado para la ejecución de parches xEdit transaccionales.

    Coordina ``PatchOrchestrator``, ``XEditRunner``,
    ``SnapshotTransactionLock`` y ``CoreEventBus`` para ejecutar
    parches con protección transaccional y observabilidad.
    """

    AGENT_ID: str = "xedit-service"

    def __init__(
        self,
        *,
        lock_manager: DistributedLockManager,
        snapshot_manager: FileSnapshotManager,
        journal: OperationJournal,
        path_resolver: PathResolutionService,
        event_bus: CoreEventBus,
        preflight: PreflightService | None = None,
        # Fase 1 AI-assisted: callable (system, user) -> respuesta, opcional.
        # None = advisor no disponible — los conflictos críticos sin script
        # fallan closed con mensaje accionable (nunca un parche placebo).
        llm: LLMCallable | None = None,
    ) -> None:
        self._lock_manager = lock_manager
        self._snapshot_manager = snapshot_manager
        self._journal = journal
        self._path_resolver = path_resolver
        self._event_bus = event_bus

        # Lazy init — paths may not be available at construction time
        self._xedit_runner: XEditRunner | None = None
        self._patch_orchestrator: PatchOrchestrator | None = None
        # Preflight inyectable (tests) o construido perezosamente en el primer uso.
        self._preflight = preflight
        self._patch_advisor: PatchAdvisorLLM | None = PatchAdvisorLLM(llm=llm) if llm is not None else None

    # ------------------------------------------------------------------
    # Lazy initialization (migrado de SupervisorAgent._ensure_patch_orchestrator)
    # ------------------------------------------------------------------

    def ensure_xedit_runner(self) -> XEditRunner:
        """Accessor público del :class:`XEditRunner` (lazy, valida el entorno).

        Otros servicios (p.ej. ``GrassCacheService`` para su Fase A) necesitan
        un provider del runner; que dependan de este método público en vez del
        ``_ensure_xedit_runner`` privado evita acoplarse a un interno (análisis
        hostil §3.3.1).
        """
        return self._ensure_xedit_runner()

    def _ensure_xedit_runner(self) -> XEditRunner:
        """Inicializa lazily el :class:`XEditRunner` validando paths del entorno.

        CRIT-003: Valida XEDIT_PATH y SKYRIM_PATH antes de usar. Compartido por
        el parcheo (``_ensure_patch_orchestrator``) y la limpieza
        (``quick_auto_clean``).

        Raises:
            PatchingError: Si las variables de entorno son inválidas.
        """
        if self._xedit_runner is not None:
            return self._xedit_runner

        xedit_path = self._path_resolver.get_xedit_path()
        game_path = self._path_resolver.get_skyrim_path()

        if not xedit_path or not game_path:
            raise PatchingError(
                "Cannot initialize XEditRunner: XEDIT_PATH and SKYRIM_PATH environment variables must be valid paths"
            )

        if not xedit_path.exists():
            raise PatchingError(f"xEdit executable not found: {xedit_path}")

        self._xedit_runner = XEditRunner(
            xedit_path=xedit_path,
            game_path=game_path,
            output_dir=pathlib.Path(_BACKUP_STAGING_DIR) / "patches",
        )
        return self._xedit_runner

    def _ensure_patch_orchestrator(self) -> PatchOrchestrator:
        """Inicializa lazily el PatchOrchestrator validando paths del entorno.

        CRIT-003: Valida XEDIT_PATH y SKYRIM_PATH antes de usar.

        Returns:
            PatchOrchestrator inicializado.

        Raises:
            PatchingError: Si las variables de entorno son inválidas.
        """
        if self._patch_orchestrator is not None:
            return self._patch_orchestrator

        self._ensure_xedit_runner()

        from sky_claw.app.db.rollback_manager import RollbackManager

        self._patch_orchestrator = PatchOrchestrator(
            xedit_runner=self._xedit_runner,
            snapshot_manager=self._snapshot_manager,
            rollback_manager=RollbackManager(
                journal=self._journal,
                snapshot_manager=self._snapshot_manager,
            ),
        )

        logger.info("PatchOrchestrator inicializado: runner=%s", self._xedit_runner)
        return self._patch_orchestrator

    # ------------------------------------------------------------------
    # Patch execution (migrado de SupervisorAgent.resolve_conflict_with_patch)
    # ------------------------------------------------------------------

    async def execute_patch(
        self,
        report: ConflictReport,
        target_plugin: pathlib.Path,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Ejecuta un parche xEdit con protección transaccional completa.

        Usa ``SnapshotTransactionLock`` para garantizar atomicidad:
        si la ejecución falla, el snapshot se restaura automáticamente
        via ``__aexit__``.

        Args:
            report: ConflictReport con los conflictos detectados.
            target_plugin: Path al plugin objetivo del parcheo.
            dry_run: Si True, NO ejecuta xEdit; devuelve un preview plan-only
                (``status="dry_run_preview"`` + ``change_set``) sin tocar disco.

        Returns:
            Diccionario serializable con los campos de ``PatchResult``, o el
            preview plan-only cuando ``dry_run=True``.
        """
        if dry_run:
            return await self._preview_patch(report, target_plugin)

        t0 = time.monotonic()

        # --- Early init ---
        try:
            orchestrator = self._ensure_patch_orchestrator()
        except PatchingError as exc:
            logger.error("Error inicializando PatchOrchestrator: %s", exc)
            return self._error_dict(str(exc))

        # --- Publish started event ---
        started_payload = XEditPatchStartedPayload(
            target_plugin=str(target_plugin),
            total_conflicts=report.total_conflicts,
        )
        await self._event_bus.publish(
            Event(
                topic="xedit.patch.started",
                payload=started_payload.to_log_dict(),
                source=self.AGENT_ID,
            )
        )

        # --- Transactional execution ---
        result: PatchResult | None = None
        rolled_back = False
        tx_id: int | None = None
        aviso_historial: str | None = None
        # M-7: bindear el lock para reportar el resultado REAL del rollback
        # (tx_lock.rollback_completed) en vez de hardcodear rolled_back=True.
        tx_lock: SnapshotTransactionLock | None = None

        try:
            async with SnapshotTransactionLock(
                lock_manager=self._lock_manager,
                snapshot_manager=self._snapshot_manager,
                resource_id=target_plugin.name,
                agent_id=self.AGENT_ID,
                target_files=[target_plugin],
                metadata={
                    "source": "xedit_patch",
                    "plugin": str(target_plugin),
                    "total_conflicts": report.total_conflicts,
                },
            ) as tx_lock:
                tx_id = await self._journal.begin_transaction(
                    description="xedit_patch",
                    agent_id=self.AGENT_ID,
                )

                # T-26 (ADR 0002): emitir el ActionManifest ANTES de mutar. Los
                # snapshots ya los capturó el lock al entrar; si la emisión falla
                # se aborta sin ejecutar xEdit (fail-closed, _ActionManifestError).
                await self._emit_action_manifest(
                    tx_id=tx_id,
                    ritual_id=f"xedit-patch-{tx_id}",
                    tool="xEdit",
                    target_files=[target_plugin],
                    snapshots=tx_lock.snapshots,
                    records_forwarded=self._records_forwarded(report),
                    summary=f"Resolver {report.total_conflicts} conflicto(s) con xEdit sobre {target_plugin.name}.",
                )

                # Resolver conflictos (genera plan)
                result = await orchestrator.resolve(report)

                # Ejecutar script si el orquestador lo requiere. El enrutado usa
                # el strategy_type del plan SELECCIONADO (T-04): el código previo
                # adivinaba mirando strategies[0], que no es la estrategia elegida.
                # Fallback EXECUTE_XEDIT_SCRIPT para PatchResult sin strategy_type.
                strategy_type = result.strategy_type or PatchStrategyType.EXECUTE_XEDIT_SCRIPT
                delegated_to_wrye_bash = strategy_type is PatchStrategyType.DELEGATE_BASHED_PATCH
                ai_assisted = strategy_type is PatchStrategyType.AI_ASSISTED
                if delegated_to_wrye_bash:
                    # ADR 0001: leveled lists van al Bashed Patch; acá no se
                    # ejecuta xEdit. El caller encadena generate_bashed_patch.
                    logger.info(
                        "Plan delegado al Bashed Patch (Wrye Bash); no se ejecuta xEdit: %s",
                        result.output_path,
                    )
                elif ai_assisted:
                    # Fase 1 AI-assisted: no se ejecuta script mutante. El
                    # PatchAdvisorLLM produce recomendaciones advisory; el
                    # operador decide si las sigue manualmente en xEdit.
                    result = await self._run_ai_advisor(report, result)
                elif result.success and result.output_path and self._xedit_runner is not None:
                    # Usar el plan REAL del orquestador (script_path y form_ids
                    # incluidos). La reconstrucción manual anterior los
                    # descartaba: el runner nunca veía el script seleccionado y
                    # caía al template placebo reportando éxito sin parchear.
                    # El fallback reconstruido queda solo para PatchResult
                    # construidos fuera de resolve() (estrategias custom) — el
                    # runner falla closed si el plan no trae script real.
                    plan = result.plan or PatchPlan(
                        strategy_type=strategy_type,
                        target_plugins=([p.plugin_a for p in report.plugin_pairs[:1]] if report.plugin_pairs else []),
                        output_plugin=str(result.output_path),
                        form_ids=[],
                        estimated_records=result.records_patched,
                        requires_hitl=False,
                    )

                    # ``execute_patch()`` levanta ``XEditWriteError`` SIEMPRE que
                    # ``not script_result.success`` — nunca retorna un resultado
                    # fallido (ver su docstring). Así que si esta línea vuelve sin
                    # excepción, ``script_result.success`` ya es ``True`` por
                    # construcción; el ``PatchResult`` de abajo no puede salir con
                    # ``success=False`` por esta rama. El desenlace de fallo real
                    # —incluido "exit 0 con errores parseados"— se maneja en el
                    # ``except XEditWriteError`` de más abajo, que recibe el
                    # ``ScriptExecutionResult`` adjunto a la excepción (review
                    # CodeRabbit, PR #439: la versión anterior de este bloque
                    # recomputaba ``success`` acá creyendo que era alcanzable con
                    # ``False``, y nunca lo era en producción).
                    script_result: ScriptExecutionResult = await self._xedit_runner.execute_patch(plan)
                    result = PatchResult(
                        success=True,
                        output_path=result.output_path,
                        records_patched=script_result.records_processed,
                        conflicts_resolved=len(report.plugin_pairs),
                        xedit_exit_code=script_result.exit_code,
                        warnings=tuple(script_result.warnings),
                        error=None,
                        strategy_type=strategy_type,
                    )

                # Lanzar DENTRO del context manager para activar rollback automático
                if result is not None and not result.success:
                    # Sólo alcanzable por el advisor AI-assisted: la rama de xEdit
                    # real ya no puede llegar acá con ``success=False`` (ver el
                    # comentario del ``elif`` de arriba); su fallo se maneja en
                    # ``except XEditWriteError``.
                    raise PatchingError(result.error or "El advisor de IA no pudo producir recomendaciones.")

            # Normal exit — lock context exited without error. El patch ya mutó:
            # un fallo puntual de IO/SQLite en el commit del journal no debe
            # convertir un Ritual exitoso en error (misma disciplina que
            # loot_service, review Copilot #303); se reintenta y, si no entra, el
            # resultado lo avisa (H-3). El informe se emite igual y reflejará el
            # estado REAL de la TX (pending si el commit falló) — no se pierde el
            # cierre de la caja negra.
            if tx_id is not None:
                aviso_historial = await commitear_o_avisar(self._journal, tx_id, herramienta="Parche de xEdit")
                await self._emit_flight_report(tx_id)

        except _ActionManifestError as exc:
            # La caja negra no se pudo emitir: xEdit no corrió. No dejar la TX
            # recién abierta en PENDING (espejo de loot_service, review Codex #243).
            await self._mark_journal_rolled_back(tx_id)
            logger.error("No se pudo emitir el ActionManifest; parcheo abortado: %s", exc)
            result = PatchResult(
                success=False,
                output_path=None,
                records_patched=0,
                conflicts_resolved=0,
                xedit_exit_code=-1,
                warnings=(),
                error=f"Manifiesto de vuelo requerido no emitido: {exc}",
            )

        except XEditWriteError as exc:
            # ``execute_patch()`` levanta acá SIEMPRE que el script falla —incluido
            # exit 0 con errores parseados, el caso que ``PatchResult.success``
            # nunca puede reflejar dentro del ``elif`` de arriba (ver su
            # comentario). Este es el ÚNICO punto donde se distingue "xEdit salió
            # con código real distinto de 0" de "xEdit salió 0 pero el script
            # reportó fallas" — sin nombrar cuál de las dos, "xEdit falló con
            # código 0" se lee como un bug del repo en vez de un desenlace real.
            rolled_back = bool(tx_lock and tx_lock.rollback_completed)
            if tx_id is not None and rolled_back:
                # Best-effort: un fallo del journal ACÁ no puede reemplazar el
                # fallo real de xEdit ni romper el contrato de dict serializable
                # (T11) — mismo defecto que el hermano ``except PatchingError``
                # de abajo, ambos corregidos juntos (review CodeRabbit, PR #439).
                await self._mark_journal_rolled_back(tx_id)
            elif tx_id is not None:
                logger.critical(
                    "Rollback xEdit incompleto para TX %d; se mantiene pendiente para recuperación manual.",
                    tx_id,
                )
            script_result = exc.result
            xedit_exit_code = script_result.exit_code if script_result is not None else -1
            if script_result is not None and xedit_exit_code == 0:
                # Los errores parseados van PRIMERO: con exit 0 el ``stderr`` puede
                # venir vacío, y sin ellos el mensaje caería a "error desconocido"
                # (``tool_result.py``).
                detalle = "; ".join(script_result.errors) or script_result.stderr or script_result.stdout
                mensaje = (
                    f"xEdit salió con código 0 pero reportó errores en su salida; el parche no es confiable: {detalle}"
                )
            elif script_result is not None:
                # Mismo orden de prioridad que la rama de arriba: con un exit
                # code real pero SIN errores parseados, ``str(exc)`` es sólo
                # "Patch execution failed: []" — sin stderr/stdout el caller se
                # queda sin el diagnóstico real (review CodeRabbit, PR #439).
                detalle = "; ".join(script_result.errors) or script_result.stderr or script_result.stdout or str(exc)
                mensaje = f"xEdit falló con código {xedit_exit_code}: {detalle}"
            else:
                mensaje = str(exc)
            logger.error("Parcheo xEdit falló: %s", mensaje)
            result = PatchResult(
                success=False,
                output_path=None,
                records_patched=0,
                conflicts_resolved=0,
                xedit_exit_code=xedit_exit_code,
                warnings=tuple(script_result.warnings) if script_result is not None else (),
                error=mensaje,
            )

        except PatchingError as exc:
            # __aexit__ ya intentó restaurar el snapshot. M-7: reportar el
            # resultado REAL — rollback_completed es False si el restore falló
            # silenciosamente, dejando los masters en estado parcial.
            rolled_back = bool(tx_lock and tx_lock.rollback_completed)
            if tx_id is not None and rolled_back:
                # Best-effort (review CodeRabbit, PR #439): sin el helper, un
                # fallo del journal ACÁ escapa el ``except`` entero — ninguno de
                # los handlers hermanos lo captura, así que ``execute_patch()``
                # termina con una excepción sin manejar en vez del dict que
                # T11 exige, y el caller nunca ve el fallo REAL de xEdit.
                await self._mark_journal_rolled_back(tx_id)
            elif tx_id is not None:
                logger.critical(
                    "Rollback xEdit incompleto para TX %d; se mantiene pendiente para recuperación manual.",
                    tx_id,
                )
            logger.error("Parcheo xEdit falló: %s", exc)
            result = PatchResult(
                success=False,
                output_path=None,
                records_patched=0,
                conflicts_resolved=0,
                xedit_exit_code=-1,
                warnings=(),
                error=str(exc),
            )

        except LockAcquisitionError as exc:
            logger.warning("Lock contention para %s: %s", target_plugin.name, exc)
            result = PatchResult(
                success=False,
                output_path=None,
                records_patched=0,
                conflicts_resolved=0,
                xedit_exit_code=-1,
                warnings=(),
                error=f"Lock contention: {exc}",
            )

        except Exception as exc:
            rolled_back = bool(tx_lock and tx_lock.rollback_completed)
            if tx_id is not None and rolled_back:
                try:
                    await self._journal.mark_transaction_rolled_back(tx_id)
                except Exception as rollback_exc:
                    logger.critical(
                        "Failed to mark journal TX %d rolled back after unexpected error: %s",
                        tx_id,
                        rollback_exc,
                        exc_info=True,
                    )
            elif tx_id is not None:
                logger.critical(
                    "Rollback xEdit incompleto para TX %d; se mantiene pendiente para recuperación manual.",
                    tx_id,
                )
            logger.error("Unexpected exception in xedit patch pipeline: %s", exc, exc_info=True)
            result = PatchResult(
                success=False,
                output_path=None,
                records_patched=0,
                conflicts_resolved=0,
                xedit_exit_code=-1,
                warnings=(),
                error=f"Unexpected error: {exc}",
            )

        duration = time.monotonic() - t0

        # --- Publish completed event ---
        assert result is not None
        completed_payload = XEditPatchCompletedPayload(
            target_plugin=str(target_plugin),
            total_conflicts=report.total_conflicts,
            success=result.success,
            records_patched=result.records_patched,
            conflicts_resolved=result.conflicts_resolved,
            duration_seconds=round(duration, 3),
            rolled_back=rolled_back,
        )
        await self._event_bus.publish(
            Event(
                topic="xedit.patch.completed",
                payload=completed_payload.to_log_dict(),
                source=self.AGENT_ID,
            )
        )

        if result.success:
            logger.info(
                "Parcheo xEdit exitoso: %s (%d records, %d conflictos, %.1fs)",
                target_plugin.name,
                result.records_patched,
                result.conflicts_resolved,
                duration,
            )

        salida = self._result_to_dict(result)
        if aviso_historial is not None:
            salida["aviso_historial"] = aviso_historial
        return salida

    # ------------------------------------------------------------------
    # AI advisor (Fase 1) — recomendaciones advisory para conflictos críticos
    # ------------------------------------------------------------------

    async def _run_ai_advisor(
        self,
        report: ConflictReport,
        plan_result: PatchResult,
    ) -> PatchResult:
        """Ejecuta el LLM advisor para los conflictos críticos (Fase 1).

        No muta ningún plugin: devuelve un ``PatchResult`` con ``success=True``,
        ``output_path=None`` y las recomendaciones serializadas en ``warnings``
        (Fase 2 añade un campo dedicado). El caller (dispatcher/GUI/Telegram)
        las surfacea al operador, que decide y ejecuta manualmente en xEdit.

        Sin LLM configurado (``self._patch_advisor is None``) falla closed con
        un mensaje accionable — nunca un parche placebo ni un éxito vacío.
        """
        if self._patch_advisor is None:
            logger.warning(
                "AIAssistedPatch seleccionada pero no hay LLM configurado — fail-closed con mensaje accionable."
            )
            return PatchResult(
                success=False,
                output_path=None,
                records_patched=0,
                conflicts_resolved=0,
                xedit_exit_code=-1,
                warnings=(),
                error=(
                    "Conflicto crítico sin script .pas específico y sin LLM configurado. "
                    "Configurá un proveedor LLM (OpenAI/Anthropic/DeepSeek/Ollama) para "
                    "habilitar el advisor de IA, o resolvé el conflicto manualmente en xEdit."
                ),
                strategy_type=PatchStrategyType.AI_ASSISTED,
            )

        # 1. Dump de los records conflictivos (best-effort: sin dump el advisor
        #    recomienda con menos contexto y lo declara en el prompt).
        dump_stdout = await self._dump_conflicting_records(report)
        dumps = parse_dump_output(dump_stdout) if dump_stdout else []
        dumps_by_form: dict[str, RecordDump | None] = {}
        for registro in dumps:
            # Dos bloques para la misma clave hacen ambigua la identidad, incluso si el último coincide.
            dumps_by_form[registro.form_id] = None if registro.form_id in dumps_by_form else registro

        # 2. Una recomendación por conflicto crítico. advise() es fail-closed
        #    (manual_only ante cualquier fallo), así que el loop no aborta.
        recommendations: list[PatchRecommendation] = []
        for pair in report.plugin_pairs:
            for conflict in pair.conflicts:
                if conflict.severity != "critical":
                    continue
                dump = dumps_by_form.get(normalize_form_id(conflict.form_id))
                if dump is not None and not _coincide_con_conflicto(dump, conflict):
                    dump = None
                recommendations.append(await self._patch_advisor.advise(conflict, dump))

        # 3. Resultado advisory: las recomendaciones viajan en warnings para
        #    que el contrato dict actual las surfacee sin romper callers.
        warnings = tuple(
            f"AI Advice [{r.record_type} {r.form_id}] ({r.severity}, conf={r.confidence:.2f}): {r.summary}"
            for r in recommendations
        )
        logger.info(
            "AI advisor completado: %d recomendaciones para conflictos críticos (dump=%s).",
            len(recommendations),
            "sí" if dumps else "no",
        )
        return PatchResult(
            success=True,  # el advisor produjo recomendaciones — no un .esp
            output_path=None,
            records_patched=0,
            conflicts_resolved=len(recommendations),
            xedit_exit_code=0,
            warnings=warnings,
            error=None,
            strategy_type=PatchStrategyType.AI_ASSISTED,
            plan=plan_result.plan,
        )

    async def _dump_conflicting_records(self, report: ConflictReport) -> str:
        """Corre ``dump_record_detail.pas`` sobre los plugins del report.

        Best-effort: el dump enriquece el prompt pero no es prerequisito — si
        xEdit no está disponible o el script falla, devuelve ``""`` y el
        advisor trabaja con el contexto del ConflictReport solamente.
        """
        if self._xedit_runner is None:
            return ""
        plugins: set[str] = set()
        for pair in report.plugin_pairs:
            plugins.add(pair.plugin_a)
            plugins.add(pair.plugin_b)
        if not plugins:
            return ""
        try:
            # Staging idempotente: run_script resuelve -script:<nombre> contra
            # la carpeta Edit Scripts de xEdit, no contra el bundle del repo.
            await self._xedit_runner.ensure_scripts_staged(["dump_record_detail.pas"])
            result = await self._xedit_runner.run_script("dump_record_detail.pas", sorted(plugins))
            return result.raw_stdout
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — best-effort: el advisor sigue sin dump
            logger.warning("dump_record_detail.pas falló (el advisor sigue sin dump): %s", exc)
            return ""

    # ------------------------------------------------------------------
    # QuickAutoClean (Follow-up B) — limpieza de los DLC oficiales sucios
    # ------------------------------------------------------------------

    def _ensure_preflight(self) -> PreflightService | None:
        """Construye perezosamente el preflight de xEdit (T-16c·1).

        Tailored a ``quick_auto_clean``, que reescribe los DLC oficiales en el
        directorio ``Data`` del juego: los sensores relevantes son **permisos de
        escritura sobre ``Data``** (si no es escribible, la limpieza muere a mitad)
        y **symlinks/junctions** en las rutas crudas del juego/MO2. NO cablea la
        versión de LOOT ni masters/límites/overwrite — irrelevantes para limpiar
        masters base. Reusa las primitivas compartidas (``VfsHealthChecker``,
        ``WritePermissionsChecker``); no toca ``loot_service``. Devuelve ``None``
        si no hay ruta de juego (sin gate, mismo criterio que loot).
        """
        if self._preflight is not None:
            return self._preflight

        game = self._path_resolver.get_skyrim_path()
        if not isinstance(game, pathlib.Path):
            return None

        # Import perezoso (anti-ciclo: validators.preflight llega a tools._process).
        from sky_claw.local.validators.preflight import PreflightService
        from sky_claw.local.validators.preflight_sensors import build_vfs_sensor
        from sky_claw.local.validators.write_permissions import WritePermissionsChecker

        # Rutas CRUDAS para el sensor de symlinks (las resueltas ya los siguieron) —
        # builder compartido (T-16d): coacciona no-Path y guarda "al menos una raíz".
        # scan_mods_dir solo con MO2 VALIDADA: enumerar mods/ sobre una raíz sin
        # contraparte validada listaría directorios arbitrarios (review Codex
        # #240). Acá el guard de arriba solo exige ``game``, así que se deriva.
        #
        # U-01: xEdit NO lleva el sensor de visibilidad de mods a propósito. Este
        # preflight gatea solo ``quick_auto_clean``, que limpia los DLC oficiales
        # del ``Data`` del juego — presentes con o sin VFS —, así que un ROJO por
        # modlist invisible bloquearía una limpieza que funciona perfecto en
        # standalone. Ver ``tests/test_vfs_visibility_wiring`` (la exclusión está
        # enumerada ahí, no librada a la memoria de quien lea esto).
        vfs_checker = build_vfs_sensor(
            raw_game=self._path_resolver.get_skyrim_path_raw(),
            raw_mo2=self._path_resolver.get_mo2_path_raw(),
            scan_mods_dir=self._path_resolver.get_mo2_path() is not None,
        )

        data_dir = game / "Data"

        def _permissions():
            # Re-probe por llamada (freshness): un cambio de permisos entre corridas se ve.
            # Prueba el dir Data Y cada master oficial presente: un master read-only en
            # un Data escribible haría fallar la reescritura, y el probe de dir no lo ve
            # (review Codex #288). Re-escanea los masters en cada corrida.
            masters = [data_dir / m for m in _OFFICIAL_DIRTY_MASTERS if (data_dir / m).is_file()]
            return WritePermissionsChecker(targets=[data_dir, *masters]).check()

        # omit_unconfigured: xEdit solo cablea vfs + permisos; sin esto el panel
        # mostraría "no configurado" para LOOT/masters/límites/overwrite (ruido).
        self._preflight = PreflightService(
            vfs_checker=vfs_checker,
            permissions_check=_permissions,
            omit_unconfigured=True,
        )
        return self._preflight

    async def quick_auto_clean(self) -> dict[str, Any]:
        """Limpia los DLC oficiales sucios con SSEEdit QuickAutoClean.

        Corre ``-quickclean`` sobre los masters oficiales presentes en el directorio
        ``Data`` del juego (Update/Dawnguard/HearthFires/Dragonborn) en secuencia,
        bajo un único :class:`SnapshotTransactionLock`: snapshotea los masters para
        rollback automático y serializa contra otras corridas. Dawnguard.esm corre
        **dos** pasadas (SOP directiva #6); el resto, una. Si una limpieza
        falla, intenta restaurar todos los masters y reporta el resultado real.

        Nunca propaga: los modos de fallo conocidos (paths faltantes, contención de
        lock, fallo de xEdit) se devuelven como un ``dict`` serializable para que el
        dispatcher lo reenvíe verbatim. La aprobación HITL la dueña el gate del
        dispatcher (``quick_auto_clean`` ∈ ``DESTRUCTIVE_TOOL_PATTERNS``).
        """
        game_path = self._path_resolver.get_skyrim_path()
        if game_path is None:
            detail = "SKYRIM_PATH no está configurado."
            return {"status": "error", "success": False, "message": detail, "logs": detail}

        # Preflight brutal ANTES de tocar nada (T-16c·1): un semáforo ROJO (p. ej.
        # Data sin permisos de escritura) cancela la limpieza sin tomar el lock ni
        # invocar xEdit. Amarillo/verde no bloquean; el reporte se surface al panel.
        preflight = self._ensure_preflight()
        preflight_report = None
        if preflight is not None:
            preflight_report = await preflight.run()
            if preflight_report.blocks_mutations:
                red = "; ".join(c.summary for c in preflight_report.checks if c.status.value == "red")
                # Regla 5 del SOP (local/AGENTS.md): loguear el índice de stage al fallar.
                # QuickAutoClean es STAGE 1 del pipeline (§1).
                logger.warning("QuickAutoClean (stage 1) bloqueado por preflight en rojo: %s", red)
                return {
                    "status": "error",
                    "success": False,
                    "reason": "PreflightBlocked",
                    "message": f"Preflight en rojo, limpieza cancelada: {red}",
                    "logs": red,
                    "preflight": preflight_report.to_dict(),
                }

        try:
            runner = self._ensure_xedit_runner()
        except PatchingError as exc:
            logger.error("XEditRunner (stage 1) no disponible para QuickAutoClean: %s", exc)
            return _attach_preflight(
                {"status": "error", "success": False, "message": str(exc), "logs": str(exc)},
                preflight_report,
            )

        data_dir = game_path / "Data"
        targets = [data_dir / master for master in _OFFICIAL_DIRTY_MASTERS if (data_dir / master).is_file()]
        if not targets:
            logger.info("QuickAutoClean: no se encontraron DLC oficiales en %s", data_dir)
            # Contrato: message vacío en éxito; el detalle informativo va en logs.
            return _attach_preflight(
                {
                    "status": "success",
                    "success": True,
                    "message": "",
                    "cleaned": [],
                    "logs": "No se encontraron DLC oficiales para limpiar.",
                },
                preflight_report,
            )

        cleaned: list[str] = []
        mallas_pendientes: dict[str, int] = {}
        referencias_pendientes: dict[str, int] = {}
        tx_id: int | None = None
        aviso_historial: str | None = None
        tx_lock: SnapshotTransactionLock | None = None
        try:
            async with SnapshotTransactionLock(
                lock_manager=self._lock_manager,
                snapshot_manager=self._snapshot_manager,
                resource_id=XEDIT_CLEAN_RESOURCE_ID,
                agent_id=self.AGENT_ID,
                target_files=targets,
                metadata={"source": "xedit_quickclean", "masters": [p.name for p in targets]},
            ) as tx_lock:
                tx_id = await self._journal.begin_transaction(
                    description="xedit_quickclean",
                    agent_id=self.AGENT_ID,
                )
                # T-26: la caja negra ANTES de tocar los masters (fail-closed).
                await self._emit_action_manifest(
                    tx_id=tx_id,
                    ritual_id=f"xedit-quickclean-{tx_id}",
                    tool="SSEEdit",
                    target_files=targets,
                    snapshots=tx_lock.snapshots,
                    summary=f"Limpiar {len(targets)} master(s) oficial(es) sucio(s) con SSEEdit QuickAutoClean.",
                )
                for path in targets:
                    total_pasadas = pasadas_qac_para(path.name)
                    for n_pasada in range(total_pasadas):
                        result = await runner.quick_auto_clean(path.name)
                        if not result.success:
                            # Lanzar DENTRO del context activa el rollback automático.
                            detalle = f" {result.errors[0]}" if result.errors else ""
                            raise PatchingError(
                                f"QuickAutoClean falló para {path.name} "
                                f"(pasada {n_pasada + 1}/{total_pasadas}, exit {result.exit_code}).{detalle}"
                            )
                    if result.navmeshes_pendientes:
                        mallas_pendientes[path.name] = result.navmeshes_pendientes
                    # SSEEdit repite el aviso por filtro. Solo interesa el total de la última pasada.
                    for aviso in result.warnings:
                        hallazgo = re.fullmatch(
                            r"Plugin contains ([0-9]{1,10}) deleted references which can not be undeleted>?", aviso
                        )
                        if hallazgo and int(hallazgo[1]):
                            referencias_pendientes[path.name] = int(hallazgo[1])
                    cleaned.append(path.name)
            # Éxito: cerrar la caja negra (la limpieza ya ocurrió). El commit y el
            # informe van SEPARADOS: si el commit falla dos veces, el resultado lo
            # avisa (H-3) y el FlightReport se emite igual con el estado REAL de la
            # TX (pending) — no se pierde el cierre por un fallo puntual del commit
            # (misma disciplina que loot_service, review Copilot #303).
            aviso_historial = await commitear_o_avisar(self._journal, tx_id, herramienta="QuickAutoClean")
            await self._emit_flight_report(tx_id)
        except _ActionManifestError as exc:
            # La caja negra no se pudo emitir: no se limpió nada. El journal sólo
            # puede cerrarse si __aexit__ restauró realmente todos los snapshots.
            rolled_back = bool(tx_lock and tx_lock.rollback_completed)
            failures = list(tx_lock.rollback_failures) if tx_lock is not None else []
            detail = f"Manifiesto de vuelo requerido no emitido: {exc}"
            if rolled_back:
                await self._mark_journal_rolled_back(tx_id)
                logger.error(
                    "QuickAutoClean (stage 1): no se pudo emitir el ActionManifest; rollback aplicado: %s",
                    exc,
                )
                message = detail
            else:
                logger.critical(
                    "QuickAutoClean (stage 1): ActionManifest falló y el rollback "
                    "quedó incompleto para TX %s; fallos=%s. Se requiere "
                    "recuperación manual: %s",
                    tx_id,
                    failures,
                    exc,
                )
                message = _mensaje_rollback_incompleto(detail, failures)
            error: dict[str, Any] = {
                "status": "error",
                "success": False,
                "reason": "ActionManifestFailed",
                "message": message,
                "rolled_back": rolled_back,
                "logs": detail,
            }
            if failures:
                error["rollback_failures"] = failures
            return _attach_preflight(error, preflight_report)
        except LockAcquisitionError as exc:
            logger.warning("Lock contention on '%s' (stage 1): %s", XEDIT_CLEAN_RESOURCE_ID, exc)
            detail = f"No se pudo adquirir el lock '{XEDIT_CLEAN_RESOURCE_ID}': {exc}"
            return _attach_preflight(
                {"status": "error", "success": False, "message": detail, "logs": detail},
                preflight_report,
            )
        except (PatchingError, XEditError) as exc:
            rolled_back = bool(tx_lock and tx_lock.rollback_completed)
            failures = list(tx_lock.rollback_failures) if tx_lock is not None else []
            if rolled_back:
                await self._mark_journal_rolled_back(tx_id)
                logger.error("QuickAutoClean (stage 1) falló; rollback aplicado: %s", exc)
                message = str(exc)
            else:
                logger.critical(
                    "QuickAutoClean (stage 1) falló y el rollback quedó incompleto "
                    "para TX %s; fallos=%s. Se requiere recuperación manual: %s",
                    tx_id,
                    failures,
                    exc,
                )
                # `message` es la única clave que llega al toast del GUI vía
                # normalize_tool_result: sin nombrar los masters, el operador no
                # sabría cuáles recuperar a mano.
                message = _mensaje_rollback_incompleto(str(exc), failures)
            error: dict[str, Any] = {
                "status": "error",
                "success": False,
                "message": message,
                "cleaned": [],
                "rolled_back": rolled_back,
                "logs": str(exc),
            }
            if failures:
                error["rollback_failures"] = failures
            return _attach_preflight(error, preflight_report)

        logger.info("QuickAutoClean exitoso: %s", cleaned)
        exito: dict[str, Any] = {
            "status": "success",
            "success": True,
            "message": "",
            "cleaned": cleaned,
        }
        if aviso_historial is not None:
            exito["aviso_historial"] = aviso_historial
        if any(nombre.casefold() == _DAWNGUARD_MASTER.casefold() for nombre in cleaned):
            # SOP §2.1 (anomalía Dawnguard): las dos pasadas automáticas NO cierran
            # el master — falta la limpieza MANUAL de tres celdas. Sin este campo
            # el operador veía success=True + cleaned=['Dawnguard.esm'] y daba el
            # master por limpio: la deuda quedaba invisible. ``message`` debe ir
            # vacío en éxito (contrato), así que la deuda va como campo
            # estructurado y además en ``logs``.
            exito["manual_pending"] = [
                {
                    "master": _DAWNGUARD_MASTER,
                    "accion": "Limpieza manual de celdas (SOP local/AGENTS.md §2.1)",
                    "cells": list(CELDAS_MANUALES_DAWNGUARD),
                }
            ]
            exito["logs"] = (
                f"{_DAWNGUARD_MASTER}: {PASADAS_QAC_DAWNGUARD} pasadas automáticas completadas. "
                "Queda PENDIENTE la limpieza MANUAL de las celdas "
                f"{', '.join(CELDAS_MANUALES_DAWNGUARD)} (SOP local/AGENTS.md §2.1)."
            )
        if mallas_pendientes:
            exito["navmeshes_pendientes"] = mallas_pendientes
            avisos = [
                f"{nombre} requiere revisar {total} NavMeshes eliminadas."
                for nombre, total in mallas_pendientes.items()
            ]
            exito["logs"] = "\n".join(filter(None, [exito.get("logs"), *avisos]))
        if referencias_pendientes:
            exito["referencias_eliminadas_pendientes"] = referencias_pendientes
            avisos = [
                f"{nombre} requiere revisar {total} referencias eliminadas que SSEEdit no pudo restaurar."
                for nombre, total in referencias_pendientes.items()
            ]
            exito["logs"] = "\n".join(filter(None, [exito.get("logs"), *avisos]))
        return _attach_preflight(exito, preflight_report)

    # ------------------------------------------------------------------
    # Dry-run / preview (plan-only)
    # ------------------------------------------------------------------

    async def _preview_patch(
        self,
        report: ConflictReport,
        target_plugin: pathlib.Path,
    ) -> dict[str, Any]:
        """Plan-only dry-run: describe the patch that WOULD be generated.

        The mutating xEdit script is never executed (matrix: xEdit patch is
        plan-only), so nothing is touched on disk and no journal transaction is
        opened.  The preview is built purely from the already-computed,
        read-only ``ConflictReport`` and therefore does NOT require the xEdit
        binary — a real patch would fail when the executable is missing, a
        preview must not.
        """
        # Local import to avoid an import-time cycle (local.tools -> orchestrator).
        from sky_claw.app.orchestrator.preview.manifest import (
            ConflictPair,
            ConflictPreview,
            StageChangeSet,
        )

        critical_pairs = [
            ConflictPair(
                winner=conflict.winner,
                losers=list(conflict.losers),
                record_type=conflict.record_type,
                form_id=conflict.form_id,
            )
            for pair in report.plugin_pairs
            for conflict in pair.conflicts
            if conflict.severity == "critical"
        ]
        has_critical = report.critical_conflicts > 0
        proposed = "execute_xedit_script" if has_critical else "create_merged_patch"
        would_output = "SkyClaw_CriticalPatch.esp" if has_critical else "SkyClaw_MergedPatch.esp"

        conflicts = ConflictPreview(
            target_plugin=target_plugin.name,
            total_conflicts=report.total_conflicts,
            critical=report.critical_conflicts,
            minor=max(0, report.total_conflicts - report.critical_conflicts),
            pairs=critical_pairs,
            proposed_resolution=proposed,
        )
        change_set = StageChangeSet(
            stage="xedit",
            executed_for_real=False,
            files_touched=[would_output],
            conflicts=conflicts,
            summary=(
                f"Would generate {would_output} resolving {report.total_conflicts} "
                f"conflict(s) ({report.critical_conflicts} critical) — xEdit not run."
            ),
        )
        logger.info("xEdit dry-run preview: %s", change_set.summary)
        return {
            "status": "dry_run_preview",
            "message": change_set.summary,
            "change_set": change_set.model_dump(mode="json"),
        }

    # ------------------------------------------------------------------
    # Caja negra de vuelo (T-26/T-28, ADR 0002) — espejo de loot_service
    # ------------------------------------------------------------------

    @staticmethod
    def _records_forwarded(report: ConflictReport) -> list[Any]:
        """Pares de conflicto críticos para el ActionManifest (T-26): qué records
        forwardeó el parche. Best-effort — un report sin pares no aporta ninguno
        (mismo criterio de criticidad que ``_preview_patch``)."""
        from sky_claw.app.orchestrator.preview.manifest import ConflictPair

        pares: list[Any] = []
        for pair in report.plugin_pairs:
            for conflict in pair.conflicts:
                if getattr(conflict, "severity", None) == "critical":
                    pares.append(
                        ConflictPair(
                            winner=conflict.winner,
                            losers=list(conflict.losers),
                            record_type=conflict.record_type,
                            form_id=conflict.form_id,
                        )
                    )
        return pares

    async def _emit_action_manifest(
        self,
        *,
        tx_id: int,
        ritual_id: str,
        tool: str,
        target_files: list[pathlib.Path],
        snapshots: Any,
        summary: str,
        records_forwarded: list[Any] | None = None,
    ) -> None:
        """Construye y persiste el ActionManifest ANTES de mutar (T-26).

        Fail-closed: cualquier fallo del builder o del journal se convierte en
        :class:`_ActionManifestError` para que el caller aborte el Ritual sin
        mutar (la caja negra no es opcional cuando el journal está cableado).
        """
        from sky_claw.app.orchestrator.preview.action_manifest import build_action_manifest

        try:
            manifest = build_action_manifest(
                ritual_id=ritual_id,
                tool=tool,
                tool_version=None,  # xEdit no expone versión hoy (follow-up).
                target_files=[str(f) for f in target_files],
                snapshots=snapshots,
                records_forwarded=records_forwarded,
                summary=summary,
            )
            await self._journal.persist_action_manifest(
                manifest,
                agent_id=self.AGENT_ID,
                transaction_id=tx_id,
            )
        except Exception as exc:  # noqa: BLE001 — boundary: cualquier fallo del journal/builder
            raise _ActionManifestError(str(exc)) from exc

    async def _emit_flight_report(self, tx_id: int) -> None:
        """Compone y persiste el FlightReport del Ritual terminado (T-28).

        Post-vuelo y best-effort: lee la caja negra desde el journal (el
        manifiesto persistido + el estado REAL de la TX) y la persiste. Un fallo
        se loguea y NO rompe un Ritual ya exitoso (misma disciplina que LOOT).
        """
        from sky_claw.app.orchestrator.preview.flight_report import (
            compose_flight_report_from_journal,
        )

        try:
            report = await compose_flight_report_from_journal(self._journal, transaction_id=tx_id)
            await self._journal.persist_flight_report(
                report,
                agent_id=self.AGENT_ID,
                transaction_id=tx_id,
            )
        except Exception:  # noqa: BLE001 — boundary best-effort del journal
            logger.error("Fallo al persistir el informe de vuelo de la TX %d", tx_id, exc_info=True)

    async def _mark_journal_rolled_back(self, tx_id: int | None) -> None:
        """Marca la TX del journal como rolled-back (best-effort).

        Se llama en los caminos de excepción; un fallo del journal acá no debe
        enmascarar el error original ni romper el contrato de dict serializable.
        """
        if tx_id is None:
            return
        try:
            await self._journal.mark_transaction_rolled_back(tx_id)
        except Exception:  # noqa: BLE001 — boundary best-effort del journal
            logger.error("Fallo al marcar la TX %d del journal como rolled-back", tx_id, exc_info=True)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _result_to_dict(result: PatchResult) -> dict[str, Any]:
        """Convierte PatchResult a dict serializable.

        Añade el ``message`` canónico del contrato compartido (deuda #5): vacío
        en éxito, y el detalle de ``error`` en fallo.
        """
        raw = dataclasses.asdict(result)
        # El plan interno no viaja en el contrato dict (contiene Path/Enum no
        # serializables); es un detalle de enrutado service→runner.
        raw.pop("plan", None)
        if raw.get("output_path") is not None:
            raw["output_path"] = str(raw["output_path"])
        if raw.get("strategy_type") is not None:
            raw["strategy_type"] = result.strategy_type.value  # type: ignore[union-attr]
        raw["message"] = "" if raw.get("success") else str(raw.get("error") or "")
        return raw

    @staticmethod
    def _error_dict(message: str) -> dict[str, Any]:
        """Construye un dict de error para retornos tempranos."""
        return {
            "success": False,
            "message": message,
            "output_path": None,
            "records_patched": 0,
            "conflicts_resolved": 0,
            "xedit_exit_code": -1,
            "warnings": [],
            "error": message,
        }
