"""ChainPreviewService — dry-run of the full LOOT->xEdit->DynDOLOD chain.

This is the differentiator feature: it produces a typed :class:`PreviewManifest`
of everything the chain *would* change, **without mutating a single file**.  The
whole chain runs under the durable load-order reservation, so LOOT, Grass or a
rollback cannot rewrite the order half way through.

Hybrid technique (per the tool x dry-run matrix):
  * **LOOT** is NOT simulated (A3): el preview usa el orden actual. Correrlo
    "de verdad" desde acá era un LOOT a ciegas —sin broker USVFS, sin data root
    aislado ni testigo— contra el Data físico, desde una tool sin aprobación
    HITL. El sort real es ``execute_loot_sorting`` (``LootSortingService``), con
    aprobación, brokered y con veredicto verificado.
  * **xEdit** runs a read-only conflict scan; the mutating patch is plan-only.
  * **DynDOLOD** is plan-only — the most expensive stage is never launched.

El preview NO restaura ``plugins.txt`` al salir. Esa red cubría al LOOT que ya no
corre, y MO2 no participa de la reserva: si el usuario guardaba un orden nuevo
durante el escaneo de xEdit (minutos), la restauración lo pisaba con el viejo sin
avisar. Ahora ese cambio se conserva y el manifiesto avisa que quedó
desactualizado. Anclas en ``tests/test_chain_preview_service.py``:
``test_ancla_el_preview_no_puede_escribir_el_orden_de_carga`` y
``test_el_preview_no_tiene_runner_de_loot``.
"""

from __future__ import annotations

import asyncio
import logging
import pathlib
from typing import TYPE_CHECKING

from sky_claw.app.core.event_bus import CoreEventBus, Event
from sky_claw.app.db.load_order_coordination import LoadOrderCoordination
from sky_claw.app.db.locks import DistributedLockManager
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.app.orchestrator.preview.manifest import (
    LoadOrderDiff,
    PatchRecommendationView,
    PreviewManifest,
    StageChangeSet,
)
from sky_claw.local.tools.dyndolod_runner import ReadinessMode
from sky_claw.local.tools.dyndolod_service import DynDOLODPipelineService
from sky_claw.local.tools.dyndolod_workspace import Stage9Coordination, WorkspaceResuelto
from sky_claw.local.tools.xedit_service import XEditPipelineService
from sky_claw.local.xedit.patch_advisor import recommend

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sky_claw.app.core.path_resolver import PathResolutionService
    from sky_claw.app.db.journal import OperationJournal
    from sky_claw.app.security.path_validator import PathValidator
    from sky_claw.local.mo2.plugin_sources import PluginSources
    from sky_claw.local.xedit.conflict_analyzer import ConflictAnalyzer
    from sky_claw.local.xedit.patch_advisor import PatchRecommendation
    from sky_claw.local.xedit.runner import XEditRunner

logger = logging.getLogger("SkyClaw.ChainPreviewService")

#: Topic the Operations Hub WebSocket fan-out forwards to the browser.
PREVIEW_TOPIC = "ops.hitl.preview"

#: MO2 no toma la reserva de load-order: el usuario puede guardar mientras se escanea.
_AVISO_ORDEN_CAMBIADO = (
    "El orden de carga cambió mientras se armaba este preview (por ejemplo, porque lo guardaste en MO2). "
    "Tu cambio se conservó, pero el preview puede no reflejarlo: volvé a pedirlo antes de decidir."
)


def _summarize_approaches(recs: Sequence[PatchRecommendation]) -> str:
    """Resumen de los enfoques recomendados distintos, en el orden por severidad
    que devuelve ``recommend()``.

    Es la base para reconciliar ``proposed_resolution`` con las recomendaciones:
    las recomendaciones son la fuente de verdad de la estrategia, así que el
    resumen no puede contradecirlas (review Codex #272).
    """
    enfoques: list[str] = []
    for rec in recs:
        if rec.approach not in enfoques:
            enfoques.append(rec.approach)
    return ", ".join(enfoques)


class ChainPreviewService:
    """Produce a :class:`PreviewManifest` for the LOOT->xEdit->DynDOLOD chain.

    All collaborators are injected (DI via Protocols / concrete types).  The
    xEdit and DynDOLOD pipeline services are built internally from the shared
    dependencies; the xEdit runner and the conflict analyzer are injected so
    they can be mocked in tests and wired from the supervisor in production.
    No recibe runner de LOOT a propósito (A3, ver docstring del módulo).
    """

    AGENT_ID = "chain-preview-service"

    def __init__(
        self,
        *,
        lock_manager: DistributedLockManager,
        snapshot_manager: FileSnapshotManager,
        journal: OperationJournal,
        path_resolver: PathResolutionService,
        path_validator: PathValidator,
        event_bus: CoreEventBus,
        xedit_runner: XEditRunner,
        conflict_analyzer: ConflictAnalyzer,
        stage9_coordination: Stage9Coordination | None = None,
        workspace: WorkspaceResuelto | None = None,
    ) -> None:
        self._snapshot_manager = snapshot_manager
        self._path_validator = path_validator
        self._event_bus = event_bus
        self._xedit_runner = xedit_runner
        self._conflict_analyzer = conflict_analyzer
        # T-18: para resolver los dirs de plugins y contar límites con flags
        # reales del header (no por extensión).
        self._path_resolver = path_resolver

        # Reuse the per-stage dry_run paths added in the pipeline services so
        # the chain never duplicates the plan-only logic.
        self._xedit_service = XEditPipelineService(
            lock_manager=lock_manager,
            snapshot_manager=snapshot_manager,
            journal=journal,
            path_resolver=path_resolver,
            event_bus=event_bus,
        )
        # El preview sólo invoca este servicio con ``dry_run=True`` (plan-only,
        # la etapa más cara nunca se lanza), así que hoy ni la coordinación ni el
        # workspace llegan a usarse: `execute` retorna antes de tocar el lock o
        # mutar. Se cablean igual — cuestan cero y dejan el camino coordinado si
        # alguna vez muta, en vez de dejar acá el hermano sin cablear que este
        # repo comete una y otra vez. El censo de constructores lo exige por
        # igualdad literal.
        # T5-v2.1: el preview declara el opt-out EXPLÍCITO — su único uso es
        # ``dry_run=True`` (plan-only), donde no hay spawn ni gate que correr. El
        # modo directo dejó de ser un ``None`` silencioso: el runner exige elegir
        # entre la capacidad y esta constante, y el censo de wiring exige que
        # todo constructor de servicio en ``sky_claw/**`` pase ``readiness=``.
        self._dyndolod_service = DynDOLODPipelineService(
            lock_manager=lock_manager,
            snapshot_manager=snapshot_manager,
            journal=journal,
            path_resolver=path_resolver,
            event_bus=event_bus,
            stage9_coordination=stage9_coordination,
            workspace=workspace,
            readiness=ReadinessMode.DISABLED_FOR_TEST,
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def preview_chain(
        self,
        *,
        workflow_id: str,
        load_order_file: pathlib.Path,
        plugins_for_scan: list[str] | None = None,
        target_plugin: pathlib.Path | None = None,
        dyndolod_preset: str = "Medium",
        run_texgen: bool = True,
    ) -> PreviewManifest:
        """Run the chain under the load-order reservation and return the manifest.

        Args:
            workflow_id: Correlation id for this preview.
            load_order_file: The load-order file to preview (e.g. ``plugins.txt``).
                Read only: it is never written, not even to restore it.
            plugins_for_scan: Plugin names to scan for conflicts; defaults to the
                LOOT-sorted order so xEdit reads exactly what LOOT produced.
            target_plugin: The would-be patch target (preview only; never written).
            dyndolod_preset: LOD quality preset for the DynDOLOD estimate.
            run_texgen: Whether the (estimated) DynDOLOD run would include TexGen.

        Returns:
            A :class:`PreviewManifest`.  If ``load_order_file`` changed meanwhile
            (MO2 saved it), that change is kept and ``warnings`` says so.
        """
        # Zero-trust: every path must resolve inside the sandbox before use.
        safe_load_order = self._path_validator.validate(load_order_file)
        if not safe_load_order.is_file():
            raise FileNotFoundError(f"Load-order file does not exist: {safe_load_order}. There is nothing to preview.")
        target = target_plugin or pathlib.Path("SkyClaw_Patch.esp")

        manifest_warnings: list[str] = []
        loot_stage: StageChangeSet | None = None
        xedit_stage: StageChangeSet | None = None
        dyndolod_stage: StageChangeSet | None = None

        # Reserva sobre toda la cadena, sin archivos que restaurar: ninguna etapa
        # escribe, así que restaurar sólo podría pisar un cambio ajeno.
        async with (
            LoadOrderCoordination() as coordinacion,
            coordinacion.transaccion(
                snapshot_manager=self._snapshot_manager,
                agent_id=self.AGENT_ID,
                metadata={"workflow_id": workflow_id, "preview": True},
            ) as tx,
        ):
            tx.acreditar_cierre()
            al_empezar = await asyncio.to_thread(self._contenido, safe_load_order)
            loot_stage = await self._preview_loot(safe_load_order)
            sorted_order = loot_stage.load_order_diff.after if loot_stage.load_order_diff else []

            # Read-only 255-plugin guard against the LOOT-sorted order.
            manifest_warnings.extend(
                await self._plugin_limit_warnings(sorted_order, modlist_file=safe_load_order.parent / "modlist.txt")
            )

            # xEdit reads the freshly LOOT-sorted order (the chain dependency).
            scan_plugins = plugins_for_scan if plugins_for_scan is not None else sorted_order
            xedit_stage = await self._preview_xedit(scan_plugins, target)

            dyndolod_stage = await self._preview_dyndolod(preset=dyndolod_preset, run_texgen=run_texgen)

            if await asyncio.to_thread(self._contenido, safe_load_order) != al_empezar:
                manifest_warnings.append(_AVISO_ORDEN_CAMBIADO)

        # Reservation released.  Assemble + publish the manifest.
        manifest = PreviewManifest(
            workflow_id=workflow_id,
            stages=[loot_stage, xedit_stage, dyndolod_stage],
            load_order_diff=loot_stage.load_order_diff,
            warnings=manifest_warnings,
            summary=(
                "Dry-run preview of LOOT->xEdit->DynDOLOD. No files were modified; approve to run the chain for real."
            ),
        )
        await self._publish_preview(manifest)
        logger.info("Chain preview ready (workflow=%s): %s", workflow_id, manifest.stage_names())
        return manifest

    # ------------------------------------------------------------------
    # Per-stage previews
    # ------------------------------------------------------------------

    async def _preview_loot(self, load_order_file: pathlib.Path) -> StageChangeSet:
        """Etapa LOOT del preview: NO se ejecuta LOOT (A3); se usa el orden actual.

        Las etapas siguientes (guard de 255 y scan de xEdit) leen el orden vigente
        del perfil. El orden que produciría LOOT sólo existe tras el sort real,
        que tiene su propia aprobación y su veredicto verificado.
        """
        current = await self._read_plugin_order(load_order_file)
        aviso = (
            "LOOT no se simula en el preview: el sort real corre bajo USVFS con aprobación "
            "(execute_loot_sorting). Las etapas siguientes usan el orden actual del perfil."
        )
        return StageChangeSet(
            stage="loot",
            executed_for_real=False,
            files_touched=[],
            load_order_diff=LoadOrderDiff.from_orders(current, current),
            warnings=[aviso],
            summary=aviso,
        )

    async def _preview_xedit(self, plugins: list[str], target_plugin: pathlib.Path) -> StageChangeSet:
        """Run the read-only conflict scan, then plan (not run) the patch.

        T-20·2: adjunta al preview las recomendaciones del asistente de parcheo
        (``recommend()``) para que la capa advisory — qué enfoque conviene por
        grupo de conflictos y por qué — viaje al operador en el manifiesto en
        vez de quedar huérfana. Aplanar ``plugin_pairs`` repite un record una vez
        por loser; ``recommend()`` deduplica por (firma, FormID).
        """
        report = await self._conflict_analyzer.analyze(plugins, self._xedit_runner)
        result = await self._xedit_service.execute_patch(report, target_plugin, dry_run=True)
        change_set = StageChangeSet.model_validate(result["change_set"])
        if change_set.conflicts is not None:
            conflicts = [c for pair in report.plugin_pairs for c in pair.conflicts]
            recs = recommend(conflicts)
            change_set.conflicts.recommendations = [
                PatchRecommendationView.model_validate(rec.to_dict()) for rec in recs
            ]
            if recs:
                # Reconciliar proposed_resolution con las recomendaciones (review
                # Codex #272): el preview de xEdit por defecto propone
                # create_merged_patch para listas niveladas no-críticas, lo que
                # contradice la recomendación bashed_patch (ADR 0001). Las
                # recomendaciones son la fuente de verdad; derivamos un resumen de
                # los enfoques distintos (en orden de severidad) para que ambos
                # campos coincidan y ningún consumidor muestre consejos
                # mutuamente excluyentes.
                change_set.conflicts.proposed_resolution = _summarize_approaches(recs)
        return change_set

    async def _preview_dyndolod(self, *, preset: str, run_texgen: bool) -> StageChangeSet:
        """Estimate the LODs DynDOLOD would generate (plan-only, never launched)."""
        result = await self._dyndolod_service.execute(preset=preset, run_texgen=run_texgen, dry_run=True)
        return StageChangeSet.model_validate(result["change_set"])

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _plugin_limit_warnings(self, plugins: list[str], *, modlist_file: pathlib.Path | None) -> list[str]:
        """Read-only 254/4096 plugin-pool check; returns warnings, never raises.

        T-18: con dirs resolubles el conteo usa los flags reales del header (un
        ESPFE cuenta como light); sin dirs, el validador degrada a la heurística
        por extensión con warning. El escaneo (enumera mods + lee cada header)
        va a un thread para no bloquear el event loop del preview (review Codex
        #267).
        """
        fuentes = await asyncio.to_thread(self._fuentes_de_plugins, modlist_file)
        try:
            await asyncio.to_thread(
                self._conflict_analyzer.validate_load_order_limit,
                fuentes.con_oficiales_implicitos(plugins),
                plugin_dirs=fuentes.dirs_para_flags or None,
            )
        except RuntimeError as exc:
            return [str(exc)]
        return []

    def _fuentes_de_plugins(self, modlist_file: pathlib.Path | None = None) -> PluginSources:
        """Carpetas de plugins y oficiales presentes, por la misma vía que el gate M-04."""
        from sky_claw.local.mo2.plugin_sources import fuentes_de_plugins_del_entorno

        return fuentes_de_plugins_del_entorno(
            self._path_resolver, validar=self._path_validator.validate, modlist_file=modlist_file
        )

    @staticmethod
    def _contenido(path: pathlib.Path) -> bytes | None:
        """Los bytes del archivo; ``None`` si no se puede leer (que cuenta como cambio)."""
        try:
            return path.read_bytes()
        except OSError:
            return None

    @staticmethod
    async def _read_plugin_order(path: pathlib.Path) -> list[str]:
        """Parse a plugins.txt-style file into plugin names (off the event loop)."""
        if not path.exists():
            return []
        text = await asyncio.to_thread(path.read_text, encoding="utf-8", errors="replace")
        order: list[str] = []
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            # A leading '*' marks an enabled plugin in plugins.txt.
            order.append(line.lstrip("*").strip())
        return order

    async def _publish_preview(self, manifest: PreviewManifest) -> None:
        """Fan the manifest out to the Operations Hub via the event bus."""
        # The Operations Hub router only enqueues ops.hitl.* events whose payload
        # carries an `id` (or `conflict_id`); include the workflow id so the
        # preview manifest actually reaches the HITL queue in the UI.
        payload = {"id": manifest.workflow_id, **manifest.model_dump(mode="json")}
        await self._event_bus.publish(
            Event(
                topic=PREVIEW_TOPIC,
                payload=payload,
                source=self.AGENT_ID,
            )
        )
