"""Binding experimental del servicio Stage6 a una instancia sintética seleccionada.

Reutiliza la receta de proceso y el bridge; no prepara clones ni importa GPL.
La coordinación/journal son los mismos que reciben los demás servicios.
"""

from __future__ import annotations

import pathlib
import socket
import sys
import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal, overload

from sky_claw.app.db.load_order_coordination import LoadOrderCoordination, LoadOrderTransaction
from sky_claw.app.db.locks import SnapshotTransactionLock
from sky_claw.app.orchestrator.preview.action_manifest import build_action_manifest
from sky_claw.app.orchestrator.preview.flight_report import build_flight_report
from sky_claw.config import SystemPaths
from sky_claw.local.mo2 import wb315_calculo_lectura as calculo
from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wb315_contrato_lectura as contrato
from sky_claw.local.mo2 import wb315_portable as port
from sky_claw.local.mo2 import wb315_stock as stock
from sky_claw.local.mo2 import wb315_transaction as transaction
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import portable, vista_stock
from sky_claw.local.mo2.vfs_broker import VfsInstanceQuarantinedError, vfs_instance_id
from sky_claw.local.mo2.vfs_contracts import VFS_PROTOCOL_VERSION
from sky_claw.local.mo2.wb315_calculo_lectura import SesionLectura as SesionLectura
from sky_claw.local.mo2.wrye_bash_contract import (
    MERGER_SHA256,
    SIDECAR_VERSION,
    _path,
    read_wrye_physical_result,
    same_json,
    stage6_coordination_databases,
    wrye_mutation_targets,
)
from sky_claw.local.tools.plugin_semantic_compare import comparar_plugins, leer_estructura
from sky_claw.local.tools.stage_readiness import StageReadinessState, evaluar_guard_etapa5

if TYPE_CHECKING:
    from sky_claw.app.db.locks import DistributedLockManager
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.app.orchestrator.rollback_factory import RollbackComponents

_AGENTE = "wb315-native-stage6"


def exigir_salida_del_job_elegido(report: dict[str, Any], run_id: str) -> None:
    """La salida nativa acreditada es la del Job que el broker eligió para ESTA corrida, y es un 0 entero.

    Ancla: ``native_job_object`` (capturado del broker en vivo, independiente de los eventos del bridge).
    Exige exactamente un ``launch_ack`` JobList y exactamente un ``worker_exit`` de esa corrida, los dos con ese Job,
    el ack antes de la salida, Job vacío con espera confirmada y ``exit_code``/``root_exit_code`` enteros iguales a 0.
    Un par repetido con otro nombre, un proveedor distinto o dos salidas en conflicto no se acreditan.
    """
    code = lab.salida_nativa(
        report.get("bridge_events"),
        run_id=run_id,
        job_object=report.get("native_job_object"),
        descartados=report.get("bridge_events_dropped"),
    )
    root_exit = report.get("root_exit_code")
    if report.get("run_id") != run_id or type(root_exit) is not int or code != 0 or code != root_exit:
        raise ValueError("la salida acreditada no corresponde al Job nativo elegido o no es un 0 entero")

    _exigir_health_previo(report, run_id)


def _exigir_health_previo(report: dict[str, Any], run_id: str) -> None:
    """El último health estable debe haber cerrado su propio Job antes del build."""
    comprobaciones = report.get("health_preflight")
    if not isinstance(comprobaciones, list) or not comprobaciones or not isinstance(comprobaciones[-1], dict):
        raise ValueError("falta el health previo al Job de construcción")
    health = comprobaciones[-1]
    previo = health.get("job_id")
    if (
        not isinstance(previo, str)
        or not previo
        or previo == run_id
        or health.get("success") is not True
        or type(health.get("exit_code")) is not int
        or health["exit_code"] != 0
    ):
        raise ValueError("el último health del Job no fue satisfactorio")
    # El validador de la salida de construcción ya exigió una lista de objetos
    # con un único acuse de run_id. El health no puede reutilizar ese Job.
    eventos = report["bridge_events"]
    corte = next(i for i, e in enumerate(eventos) if e.get("job_id") == run_id and e.get("type") == "launch_ack")
    nombre = next(
        (e.get("job_object") for e in eventos[:corte] if e.get("job_id") == previo and e.get("type") == "launch_ack"),
        None,
    )
    if (
        nombre == report["native_job_object"]
        or any(e.get("job_id") == previo for e in eventos[corte:])
        or lab.salida_nativa(
            eventos[:corte], run_id=previo, job_object=nombre, descartados=report.get("bridge_events_dropped")
        )
        != 0
    ):
        raise ValueError("el Job del health no terminó antes de comenzar la construcción")


@overload
async def _guard_orden_bajo_lease(
    journal: object, instancia: pathlib.Path, perfil: str, *, con_transaccion: Literal[False] = False
) -> str | None: ...


@overload
async def _guard_orden_bajo_lease(
    journal: object, instancia: pathlib.Path, perfil: str, *, con_transaccion: Literal[True]
) -> int: ...


async def _guard_orden_bajo_lease(
    journal: object, instancia: pathlib.Path, perfil: str, *, con_transaccion: bool = False
) -> str | int | None:
    """La lectura en origen necesita identificar el mismo sort incluso si dejó los mismos bytes."""
    carpeta = instancia / "profiles" / perfil
    veredicto = await evaluar_guard_etapa5(
        journal=journal,
        agent_id="loot-sorting-service",
        raiz=carpeta,
        perfil=carpeta,
    )
    if veredicto.estado is StageReadinessState.COMMITTED_FRESH:
        if not con_transaccion:
            return None
        if type(veredicto.tx_id) is not int or veredicto.tx_id <= 0:
            raise ValueError("No se pudo identificar la transacción del último ordenamiento de LOOT.")
        return veredicto.tx_id
    motivo = "El último sort de LOOT no acredita este perfil bajo el bloqueo de orden de carga."
    if con_transaccion:
        raise ValueError(motivo)
    return motivo


async def exigir_commit_calculo(
    journal: Any, tx_id: object, run: pathlib.Path, profile: str, *, data_root: pathlib.Path | None
) -> None:
    """La publicación del informe precede al commit. Un ESP y dos JSON no prueban ese commit."""
    from sky_claw.app.db.journal import OperationStatus, OperationType, TransactionStatus

    if type(tx_id) is not int or tx_id <= 0:
        raise ValueError("transacción de WB315 ausente o inválida")
    txn = await journal.get_transaction(tx_id)
    if (
        txn is None
        or txn.transaction_id != tx_id
        or txn.description != _AGENTE
        or txn.status is not TransactionStatus.COMMITTED
        or txn.committed_at is None
        or txn.rolled_back_at is not None
    ):
        raise ValueError("transacción WB315 sin confirmar")
    rows = await journal.get_operations_by_transaction(tx_id)
    expected = {
        "ritual_id": "wb315-" + run.name,
        "tool": "Wrye Bash",
        "tool_version": "315",
        "files_touched": [str(run.parent.parent)]
        if data_root is None
        else [str(p) for p in wrye_mutation_targets(run, data_root, profile)],
    }
    if (
        len(rows) != 2
        or rows[0].id >= rows[1].id
        or any(
            row.target_path != str(run.parent.parent if data_root is None else run)
            or row.agent_id != _AGENTE
            or row.status is not OperationStatus.COMPLETED
            or row.operation_type is not OperationType.FILE_MODIFY
            or not isinstance(row.metadata, dict)
            or any(row.metadata.get(k) != v for k, v in expected.items())
            for row in rows
        )
    ):
        raise ValueError("transacción WB315 sin manifiesto e informe del mismo run")
    action, flight = rows[0].metadata, rows[1].metadata
    validation = {"success": True, "terminal_state": "confirmed", "quarantine": False, "rollback_verified": False}
    if (
        "kind" in action
        or "transaction_status" in action
        or "post_run_validation" in action
        or flight.get("kind") != "flight_report"
        or flight.get("degraded") is not False
        or flight.get("transaction_status") != "committed"
        or not same_json(flight.get("post_run_validation"), validation)
        or any(not same_json(action.get(k), flight.get(k)) for k in ("summary", "load_order_diff", "rollback_plan"))
        or not same_json(action.get("records_forwarded"), flight.get("conflicts_resolved"))
        or await journal.get_transaction(tx_id) != txn
    ):
        raise ValueError("informe contradictorio en transacción WB315")


def _lease_orden(
    *,
    estado: pathlib.Path,
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    agente: str,
    metadata: dict[str, Any] | None = None,
) -> SnapshotTransactionLock:
    """D-01 comparte el mismo recurso y la misma autoridad con la GUI previa."""
    if _path(SystemPaths.runtime_state_dir()) != estado:
        raise ValueError("la autoridad de orden de carga no es la del controlador")
    return SnapshotTransactionLock(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        resource_id="load-order",
        agent_id=agente,
        target_files=[],
        metadata=metadata,
    )


@asynccontextmanager
async def _reservar_lectura(
    estado: pathlib.Path, grupo: RollbackComponents
) -> AsyncIterator[tuple[SnapshotTransactionLock, LoadOrderTransaction]]:
    """Sólo para el cotejo, sin mutación del perfil ni emisión de un manifiesto."""
    agente = "wb315-lectura"
    lease = _lease_orden(
        estado=estado,
        lock_manager=grupo.lock_manager,
        snapshot_manager=grupo.snapshot_manager,
        agente=agente,
    )
    async with (
        lease,
        LoadOrderCoordination(state_root=estado) as coord,
        coord.transaccion(agent_id=agente, snapshot_manager=grupo.snapshot_manager) as orden,
    ):
        orden.acreditar_cierre()
        yield lease, orden


class _ReservaRetenidaError(Exception):
    """Salir por excepción mantiene B4 cuando aún falta confirmar el cierre."""

    def __init__(self, resultado: dict[str, Any]) -> None:
        super().__init__("el orden de carga sigue reservado")
        self.resultado = resultado


@dataclass(frozen=True)
class PreparedWryeBackend:
    install_root: pathlib.Path
    data_root: pathlib.Path
    mods_dir: pathlib.Path
    game_path: pathlib.Path
    selected_profile: str
    broker: Any
    lock_manager: Any
    snapshot_manager: Any
    journal: Any
    audit_case: str = "build"
    seleccion: stock.SeleccionAprobable | None = None
    lectura: SesionLectura | None = None
    pregunta: calculo.Pregunta | None = None

    def _autoridades(self) -> contrato.AutoridadesLectura:
        return contrato.AutoridadesLectura(self.lock_manager, self.snapshot_manager, self.journal)

    async def para_aprobacion(self, profile: str) -> PreparedWryeBackend:
        """Una copia inmutable por pregunta. Nunca compartir la aprobación entre solicitudes."""
        if self.lectura is not None:
            if profile != self.selected_profile or self.audit_case != "build" or self.pregunta is not None:
                raise ValueError("Se requiere el perfil seleccionado y una pregunta nueva.")
            pregunta = await self.lectura.proponer(
                self.data_root, self.game_path, profile, self.broker, self._autoridades()
            )
            preparado = replace(self, pregunta=pregunta)
            await preparado._destino(profile)
            return preparado
        if not vista_stock.es_de_perfiles(self.data_root.parent.parent.parent):
            return self
        root, run_id, sesion = await self._destino(profile)
        with port.vincular(sesion):
            previa = await transaction.fenced_io(stock.seleccionar, root, run_id, profile)
        return replace(self, seleccion=previa)

    async def scope(self, profile: str) -> tuple[pathlib.Path, str]:
        root, run_id, _ = await self._destino(profile)
        return root, run_id

    async def _destino(self, profile: str) -> tuple[pathlib.Path, str, port.Sesion | None]:
        data = _path(self.data_root)
        mods_portables = data / "mods"
        if self.lectura is not None:
            ultimo = self.lectura.ultimo
            if self.pregunta is not None:
                trabajo = self.pregunta.trabajo
            elif ultimo is not None:
                trabajo = ultimo.trabajo
            else:
                raise ValueError("Falta una aprobación o un cálculo verificado en esta sesión.")
            r = trabajo.revision
            if (
                self.audit_case != "build"
                or self.seleccion is not None
                or profile != self.selected_profile
                or profile != r.perfil
                or _path(self.install_root) != data
                or _path(self.mods_dir) != mods_portables
                or r.mo != data
                or r.juego != _path(self.game_path)
                or r.auxiliar != self.lectura.auxiliar
                or r.raiz.parent != self.lectura.destino
                or r.broker is not self.broker
                or r.grupo.journal is not self.journal
                or r.grupo.lock_manager is not self.lock_manager
                or r.grupo.snapshot_manager is not self.snapshot_manager
                or self.broker.quarantine_reason
            ):
                raise ValueError("La instancia o el destino no coinciden con la solicitud de WB315.")
            if await r.contexto(existente=self.pregunta is None) != trabajo.estado:
                raise ValueError("Cambió la autoridad del controlador.")
            return r.raiz, r.ident, None
        run_id = data.parent.name
        if str(uuid.UUID(run_id)) != run_id or data.name != "mo2" or data.parent.parent.name != "instances":
            raise ValueError("instancia fuera de la copia preparada")
        root = data.parent.parent.parent
        controller = root / "controller"
        lock_db, journal_db = stage6_coordination_databases(controller)
        if (
            _path(self.lock_manager._db_path) != lock_db
            or _path(self.journal._db_path) != journal_db
            or _path(self.broker._state_dir) != controller / "home/.sky_claw/vfs_bridge" / vfs_instance_id(data)
        ):
            raise ValueError("coordinación fuera de la base canónica del candidato")
        if (
            profile != self.selected_profile
            or (profile != "WB315RC" and not vista_stock.es_de_perfiles(root))
            or _path(self.install_root) != data
            or _path(self.mods_dir) != mods_portables
            or _path(self.game_path) != root / "runs" / run_id / "game"
            or self.broker._instance_id != vfs_instance_id(data)
        ):
            raise ValueError("perfil/rutas/broker no coinciden con la sesión seleccionada")
        sesion = None
        if stock.es_copia(root):
            sesion = await transaction.fenced_io(stock.admitir, root, run_id, profile, self.audit_case)
        elif root.parent == portable.PADRE:
            port.exigir_operacion(root, run_id, self.audit_case, profile)
            sesion = await transaction.fenced_io(
                port.admitir,
                root,
                run_id,
                frozen=getattr(sys, "frozen", False),
                executable=pathlib.Path(sys.executable),
            )
        else:
            await transaction.fenced_io(
                lab.admit,
                root,
                frozen=getattr(sys, "frozen", False),
                machine=socket.gethostname(),
                executable=pathlib.Path(sys.executable),
            )
        if self.broker.quarantine_reason:
            raise VfsInstanceQuarantinedError("la instancia requiere reconciliación explícita")
        return root, run_id, sesion

    async def __call__(self, *, profile: str, fase: str) -> dict[str, Any]:
        # Sólo los casos de producto: los de fase (timeout-active, cancel-active) exigen la variante instrumentada
        # del laboratorio y antes de este rechazo ya habrían abierto transacción y persistido manifiesto.
        if fase not in {"preparar", "verificar"} or self.audit_case not in lab.PRODUCT_AUDIT_CASES:
            raise ValueError("operación experimental desconocida")
        trabajo = None
        if self.lectura is not None:
            if fase == "preparar" and self.pregunta is not None:
                trabajo = self.pregunta.consumir()
            elif fase == "verificar" and self.pregunta is None and self.lectura.ultimo is not None:
                trabajo = self.lectura.ultimo.trabajo
                esperado = calculo.verificacion_solicitada.get()
                if esperado is not None and esperado != trabajo.revision.ident:
                    return {
                        "success": False,
                        "reason": "Stage6ConstruccionSustituida",
                        "message": "Hay un cálculo posterior. Verificá el parche desde la ventana que lo creó.",
                        "terminal_state": "not_started",
                        "confirmed_terminal": False,
                        "terminality_unknown": False,
                        "rollback_forbidden": False,
                    }
            else:
                raise ValueError("La fase no corresponde a la solicitud de lectura.")
        root, run_id, sesion = await self._destino(profile)
        with port.vincular(sesion):
            state = trabajo.estado if trabajo else root / "controller/home/.sky_claw/state"
            lease = _lease_orden(
                estado=state,
                lock_manager=self.lock_manager,
                snapshot_manager=self.snapshot_manager,
                agente=_AGENTE,
                metadata={"stage6_mode": "headless_experimental", "run_id": run_id},
            )
            # D-01 mantiene la exclusión con la GUI previa. LOOT y Grass ya
            # coordinan en B4. Sin cutover o con reserva pendiente no se arranca.
            try:
                async with (
                    lease,
                    LoadOrderCoordination(state_root=state) as coord,
                    coord.transaccion(
                        agent_id=_AGENTE,
                        snapshot_manager=self.snapshot_manager,
                        metadata={"stage6_mode": "headless_experimental", "run_id": run_id},
                    ) as orden,
                ):
                    orden.acreditar_cierre()  # Hasta iniciar_mutacion sólo leemos.
                    # En lectura el puente sigue conectado para consultas de MO2. El motor
                    # privado tiene su propio Job y no se despacha por el proveedor VFS.
                    async with self.broker.prestamo_etapa6(construir=trabajo is None and fase == "preparar"):
                        custodia = AsyncExitStack()
                        try:
                            if trabajo is not None:
                                self.broker.exigir_vista_vigente_wb315(trabajo.seleccion.turno)
                                await custodia.enter_async_context(self.broker.hold_instance_ownership())
                            return await self._bajo_reserva(root, run_id, profile, fase, lease, orden)
                        finally:
                            await custodia.aclose()
            except _ReservaRetenidaError as pendiente:
                return pendiente.resultado

    async def _bajo_reserva(
        self,
        root: pathlib.Path,
        run_id: str,
        profile: str,
        fase: str,
        lease: SnapshotTransactionLock,
        orden: LoadOrderTransaction,
    ) -> dict[str, Any]:
        async def assert_owned() -> None:
            await lease.assert_owned()
            await orden.assert_owned()

        async def previo() -> dict[str, Any] | None:
            # El último sort puede haber cambiado entre el enrutador y la reserva.
            rechazo = await _guard_orden_bajo_lease(self.journal, self.data_root, profile)
            await assert_owned()
            if rechazo is None:
                return None
            return {
                "success": False,
                "reason": "EtapaPreviaFaltante",
                "message": rechazo,
                "terminal_state": "not_started",
                "confirmed_terminal": False,
                "terminality_unknown": False,
                "rollback_forbidden": True,
            }

        async def exigir_orden() -> None:
            # MO2 puede reescribir el perfil durante el health o al cerrar.
            # No acreditar el cierre si LOOT ya no reconoce esas entradas.
            if (fallo := await previo()) is not None:
                raise ValueError(fallo["message"])

        await assert_owned()
        run = root / "runs" / run_id
        lectura = self.lectura
        trabajo = None
        muestra = None
        if lectura is not None:
            if fase == "verificar":
                ultimo = lectura.ultimo
                if ultimo is None or ultimo.trabajo.revision.raiz != root:
                    raise ValueError("No hay una construcción vigente en esta sesión.")
                lectura.verificado_por = None
                verificado = await calculo.verificar(ultimo, assert_owned)
                await self._exigir_commit(ultimo.transaccion, run, profile)
                await assert_owned()
                ultimo.trabajo.exigir_sesion()
                if calculo.verificacion_solicitada.get() == run_id:
                    lectura.verificado_por = calculo.cliente_verificador.get()
                return verificado
            if self.pregunta is None or self.pregunta.trabajo.revision.raiz != root:
                raise ValueError("Falta la selección de lectura.")
            trabajo = self.pregunta.trabajo
            muestra = await trabajo.contrastar(existente=False)
            await assert_owned()
            trabajo.exigir_sesion()
        elif fase == "verificar":
            async with self.broker.hold_instance_ownership():
                if self.broker.quarantine_reason:
                    raise VfsInstanceQuarantinedError("marcador durable activo tras adquirir ownership")
                if (fallo := await previo()) is not None:
                    return fallo
                verified = await transaction.fenced_io(self.verify_saved, root, run_id, profile)
                await self._exigir_commit(verified.pop("journal_transaction_id", None), run, profile)
                await assert_owned()
                self.broker.assert_instance_owned()
                return verified
        recipe = None
        if lectura is not None:
            destinos = [str(root)]
            resumen = "Etapa 6. Sólo salida privada de listas niveladas. Sin activación ni restauración del perfil."
        else:
            destinos = [str(p) for p in wrye_mutation_targets(run, self.data_root, profile)]
            resumen = (
                "Etapa 6 experimental. Recuperación específica desde reports/"
                + run_id
                + "/snapshot.json; requiere terminalidad y ownership."
            )
        if lectura is None and vista_stock.es_de_perfiles(root):
            if self.seleccion is None or self.seleccion != await transaction.fenced_io(
                stock.seleccionar, root, run_id, profile
            ):
                raise ValueError("la autorización no corresponde a esta versión del perfil")
        elif lectura is None and stock.es_copia(root):
            await transaction.fenced_io(stock.receta, root, run_id, profile)
        elif lectura is None:
            recipe = await transaction.fenced_io(lab.resolve_prepared, root, run_id, profile)
        if (fallo := await previo()) is not None:
            return fallo
        orden.iniciar_mutacion()
        tx_id = await self.journal.begin_transaction(description=_AGENTE, agent_id=_AGENTE)
        if type(tx_id) is not int or tx_id <= 0:
            raise ValueError("identidad de transacción WB315 inválida")
        manifest = build_action_manifest(
            ritual_id="wb315-" + run_id,
            tool="Wrye Bash",
            tool_version="315",
            target_files=destinos,
            snapshots=[],
            summary=resumen,
        )
        # Abrir la transacción cedió el control. Si se perdió D-01 o B4, la
        # transacción y la reserva deben quedar pendientes, sin otra emisión.
        await assert_owned()
        await self.journal.persist_action_manifest(manifest, agent_id=_AGENTE, transaction_id=tx_id)

        async def finish(report: dict[str, Any], state: str) -> None:
            await assert_owned()
            flight = build_flight_report(
                manifest=manifest,
                transaction_status=state,
                post_run_validation={
                    "success": report.get("success") is True,
                    "terminal_state": report.get("terminal_state"),
                    "quarantine": bool(report.get("quarantine_reason")),
                    "rollback_verified": report.get("rollback_verified") is True,
                },
            )
            await self.journal.persist_flight_report(flight, agent_id=_AGENTE, transaction_id=tx_id)
            await assert_owned()
            if state == "committed":
                await self.journal.commit_transaction(tx_id)
            elif state == "rolled_back":
                await self.journal.mark_transaction_rolled_back(tx_id)

        await assert_owned()
        if lectura is not None:
            if trabajo is None or muestra is None or self.pregunta is None:
                raise ValueError("Falta la captura de la selección aprobada.")
            lectura.ultimo = None
            lectura.verificado_por = None
            trabajo.exigir_sesion()
            calculado = await calculo.calcular(trabajo, muestra, tx_id, assert_owned)
            if isinstance(calculado, calculo.FalloPreparacion):
                rechazo = {
                    "success": False,
                    "reason": "Stage6PreparacionFallida",
                    "message": "Falló la preparación privada de WB315. El auxiliar no se inició.",
                    "terminal_state": "not_started",
                    "confirmed_terminal": False,
                    "terminality_unknown": False,
                    "rollback_forbidden": True,
                }
                await calculo.verificar_sin_despacho(trabajo)
                await finish(rechazo, "rolled_back")
                await assert_owned()
                trabajo.exigir_sesion()
                orden.acreditar_cierre()
                self.pregunta.fallo_preparacion = (tx_id, calculado.causa)
                return rechazo
            await finish(calculado.resultado(), "committed")
            await self._exigir_commit(tx_id, run, profile)
            await assert_owned()
            trabajo.exigir_sesion()
            orden.acreditar_cierre()
            lectura.ultimo = calculado
            return calculado.resultado()
        if recipe is None:
            async with self.broker.hold_instance_ownership():
                report = await stock.ejecutar(
                    root, run_id, self.broker, tx_id, assert_owned, exigir_orden, seleccion=self.seleccion
                )
                verified = await transaction.fenced_io(self.verify_saved, root, run_id, profile)
                ident = verified.pop("journal_transaction_id", None)
                if type(ident) is not int or ident != tx_id:
                    raise ValueError("transacción stock distinta de la ejecución")
                await exigir_orden()
                self.broker.assert_instance_owned()
                await finish(report, "committed")
                await assert_owned()
                orden.acreditar_cierre()
                return verified
        await lab.execute(
            root,
            recipe["scenario"],
            self.audit_case,
            prepared_run_id=run_id,
            broker=self.broker,
            owner_check=assert_owned,
            order_check=exigir_orden,
            journal_transaction_id=tx_id,
        )
        report = await transaction.fenced_io(lab.read, root / "reports" / run_id / "report.json")
        if (
            report.get("run_id") != run_id
            or type(report.get("journal_transaction_id")) is not int
            or report["journal_transaction_id"] != tx_id
        ):
            raise ValueError("recibo final ajeno a la transacción")
        can_restore = report.get("instance_lock_exists") is False and lab.can_restore(report)
        if not (report.get("passed") is True and report.get("success") is True and can_restore):
            # El recibo se volvió a leer de disco. Un flag del escritor
            # no acredita por sí solo una recuperación en el journal.
            salida = lab.salida_nativa(
                report.get("bridge_events"),
                run_id=run_id,
                job_object=report.get("native_job_object"),
                descartados=report.get("bridge_events_dropped"),
            )
            if type(report.get("root_exit_code")) is not int or report.get("root_exit_code") != salida:
                salida = None
            can_restore = (
                can_restore
                and salida is not None
                and all(
                    report.get(key) is True
                    for key in (
                        "snapshot_complete",
                        "run_inputs_unchanged",
                        "profile_ini_inputs_unchanged",
                        "overwrite_writes_expected",
                        "candidate_unchanged",
                    )
                )
            )
            journal_state = "rolled_back" if can_restore and report.get("rollback_verified") is True else "pending"
            await finish(report, journal_state)
            state = report.get("terminal_state", "unknown")
            pairs = {"confirmed": (True, False), "not_started": (False, False), "unknown": (False, True)}
            if not isinstance(state, str) or state not in pairs:
                state = "unknown"
            actual = (report.get("confirmed_terminal"), report.get("terminality_unknown"))
            if (
                actual != pairs[state]
                or any(type(v) is not bool for v in actual)
                or (state == "confirmed" and (report.get("native_terminal_event") is not True or salida is None))
            ):
                state = "unknown"
            confirmed, unknown = pairs[state]
            resultado: dict[str, Any] = {
                "success": False,
                "message": "La construcción no quedó acreditada; consultar evidencia de la sesión.",
                "reason": "Stage6BuildFailed",
                "run_id": run_id,
                "terminal_state": state,
                "confirmed_terminal": confirmed,
                "terminality_unknown": unknown,
                "rollback_forbidden": journal_state != "rolled_back",
            }
            if journal_state != "rolled_back":
                raise _ReservaRetenidaError(resultado)
            await assert_owned()
            orden.acreditar_cierre()
            return resultado
        async with self.broker.hold_instance_ownership():
            if self.broker.quarantine_reason:
                raise VfsInstanceQuarantinedError("marcador durable activo tras adquirir ownership")
            await assert_owned()
            verified = await transaction.fenced_io(self.verify_saved, root, run_id, profile)
            ident = verified.pop("journal_transaction_id", None)
            if type(ident) is not int or ident != tx_id:
                raise ValueError("identidad del recibo físico distinta de la transacción")
            await exigir_orden()
        await finish(report, "committed")
        await assert_owned()
        orden.acreditar_cierre()
        return verified

    async def _exigir_commit(self, tx_id: object, run: pathlib.Path, profile: str) -> None:
        await exigir_commit_calculo(
            self.journal, tx_id, run, profile, data_root=None if self.lectura is not None else self.data_root
        )

    def verify_saved(self, root: pathlib.Path, run_id: str, profile: str) -> dict[str, Any]:
        """Verifica bytes físicos y contexto del recibo; no reconstruye ni activa."""
        from sky_claw.local.mo2.vfs_attestation import build_attestation_challenge

        self.broker.assert_instance_owned()
        if stock.es_copia(root):
            verified = stock.verificar(root, run_id, profile)
            self.broker.assert_instance_owned()
            return verified
        proof, run = root / "reports" / run_id, root / "runs" / run_id
        report, job = lab.read(proof / "report.json"), lab.read(proof / "job.json")
        if (
            not all(
                report.get(k) is True
                for k in (
                    "passed",
                    "success",
                    "confirmed_terminal",
                    "native_terminal_event",
                    "candidate_unchanged",
                    "launcher_closed",
                    "profile_ini_inputs_unchanged",
                    "snapshot_complete",
                    "run_inputs_unchanged",
                    "inputs_unchanged",
                    "semantic_equal",
                    "overwrite_writes_expected",
                    "virtual_plugins_physical_absent",
                    "patch_not_activated",
                )
            )
            or report.get("terminal_state") != "confirmed"
            or report.get("terminality_unknown") is not False
            or report.get("rollback_forbidden") is not False
            or "close_error" in report
            or "relay_close_error" in report
            or report.get("case") != "build"
            or report.get("variant", False) is not None
            or report.get("quarantine_reason", False) is not None
            or "recovery_error" in report
            or "ownership_error" in report
            or report.get("rollback_verified", False) is not False
            or bool(report.get("restored_targets"))
            or report.get("remaining_processes") != []
            or report.get("instance_lock_exists") is not False
            or report.get("application_sha256") != lab.digest(pathlib.Path(sys.executable))
        ):
            raise ValueError("recibo nativo incompleto o terminalidad incierta")
        result = report["result"]
        exigir_salida_del_job_elegido(report, run_id)
        challenge = build_attestation_challenge(
            data_root=self.data_root, mods_dir=self.mods_dir, profile=profile, physical_data_dir=run / "game/Data"
        )
        expected_attestation = {
            "profile": profile,
            "source_mod": challenge.source_mod,
            "relative_path": challenge.relative_path.as_posix(),
            "visible_sha256": challenge.sha256,
            "grandchild_sha256": challenge.sha256,
            "profile_fingerprint": challenge.profile_fingerprint,
        }
        targets = [str(p) for p in wrye_mutation_targets(run, self.data_root, profile)]
        if (
            result.get("attestation") != expected_attestation
            or job["expected_fingerprint"] != challenge.profile_fingerprint
        ):
            raise ValueError("atestación persistida no coincide con el perfil actual")
        if result.get("outputs") != targets or not transaction.expected_overwrite(
            transaction.inventory(self.data_root / "overwrite")
        ):
            raise ValueError("destinos/resultados no corresponden a la receta")
        tool = result.get("tool_result")
        sidecar, artifact = read_wrye_physical_result(run, self.data_root / "overwrite")
        if (
            not isinstance(tool, dict)
            or tool.get("success") is not True
            or tool.get("message") != ""
            or tool.get("semantic_comparison") != "PASS"
            or not same_json(tool.get("sidecar"), sidecar)
        ):
            raise ValueError("el resultado persistido discrepa del motor o de su auditoría")
        request = lab.read(run / "bridge-request.json")
        if (
            result.get("success") is not True
            or type(result.get("exit_code")) is not int
            or result.get("exit_code") != 0
            or result.get("job_id") != run_id
            or job["tool_id"] != "wrye_bash"
            or job["job_id"] != run_id
            or job["profile"] != profile
            or job["instance_id"] != vfs_instance_id(self.data_root)
            or job.get("mutation_targets") != targets
            or type(job.get("protocol_version")) is not int
            or job["protocol_version"] != VFS_PROTOCOL_VERSION
            or job.get("timeout_seconds") != 240
            or sidecar.get("success") is not True
            or sidecar.get("engine") != "v315"
            or sidecar.get("sidecar_version") != SIDECAR_VERSION
            or sidecar.get("merger_sha256") != MERGER_SHA256
            or sidecar.get("patchers") != ["LeveledListsPatcher"]
            or sidecar.get("run_id") != run_id
            or sidecar.get("profile") != profile
            or sidecar.get("profile_fingerprint") != job["expected_fingerprint"]
            or sidecar.get("request_sha256") != lab.digest(run / "bridge-request.json")
            or request["manifest_sha256"] != lab.digest(run / "manifest.json")
        ):
            raise ValueError("recibo no corresponde al motor/configuración/sesión esperados")
        snapshot = lab.read(proof / "snapshot.json")
        post = lab.read(proof / "after.json")
        if set(snapshot) != set(targets) or set(post) != set(targets) or snapshot[targets[1]]["before"] != {}:
            raise ValueError("no se acreditan todos los destinos ni un overwrite inicialmente vacío")
        for i, name in enumerate(targets):
            row = snapshot[name]
            copy = proof / "snapshot" / str(i)
            if (
                row.get("mutable") is not (i < 2)
                or row.get("copy") != str(copy)
                or transaction.inventory(copy) != row.get("before")
            ):
                raise ValueError("snapshot físico perdido o incoherente")
            now = transaction.inventory(pathlib.Path(name))
            if i == 0:
                if (
                    not transaction.run_inputs_unchanged(row["before"], now, original=copy, run_id=run_id)
                    or not transaction.run_inputs_unchanged(row["before"], post[name], original=copy, run_id=run_id)
                    or now != post[name]
                ):
                    raise ValueError("inputs o recibos del run cambiaron después del build")
            elif now != post[name] or (i > 1 and now != row["before"]):
                raise ValueError("postimagen de overwrite, mods, perfil o INI divergente")
        recipe = next(
            s
            for s in lab.read(root / "candidate/fixtures/wb315_ll/matrix.json")["scenarios"]
            if s["scenario"] == report["scenario"]
        )
        # El primer destino es el run. Su copia física ya se cotejó con el inventario inicial.
        recipe = lab.receta_del_perfil(root, self.data_root, recipe, copia_inicial=proof / "snapshot" / "0")
        inputs = {**recipe["expected_inputs"], "Skyrim.esm": lab.digest(run / "game/Data/Skyrim.esm")}
        if any(
            record.get("load_order") != recipe["order"] or record.get("inputs_sha256") != inputs
            for record in (request, sidecar)
        ):
            raise ValueError("el recibo o la solicitud no corresponden a los inputs de la receta")
        expected_request = {
            "schema": 1,
            "run_id": run_id,
            "profile": profile,
            "profile_fingerprint": challenge.profile_fingerprint,
            "output_root": str(self.data_root / "overwrite"),
            "manifest_sha256": lab.digest(run / "manifest.json"),
            "load_order": recipe["order"],
            "inputs_sha256": inputs,
        }
        payload = {
            "run_root": str(run),
            "request_sha256": lab.digest(run / "bridge-request.json"),
            "expected_plugins": recipe["order"],
        }
        config = {
            "ListsMerger": {
                "sources": {f["plugin"]: sorted(f["tags"]) for f in recipe["sources"]},
                "remove_empty_sublists": False,
            }
        }
        if (
            not same_json(request, expected_request)
            or not same_json(job.get("payload"), payload)
            or not same_json(sidecar.get("config"), config)
        ):
            raise ValueError("solicitud, payload o configuración efectiva distintos de la receta")
        baseline = root / "candidate/fixtures/wb315_ll" / recipe["baseline"]["path"]
        if (
            lab.digest(baseline) != recipe["baseline"]["sha256"]
            or not comparar_plugins(leer_estructura(baseline), leer_estructura(artifact)).equivalentes
        ):
            raise ValueError("paridad semántica no acreditada")
        if not lab.patch_not_activated(self.data_root / "profiles" / profile / "plugins.txt", run / "game/Data"):
            raise ValueError("el parche no permanece inactivo")
        self.broker.assert_instance_owned()
        return {
            "success": True,
            "message": "",
            "artifact_verified": True,
            "journal_transaction_id": report.get("journal_transaction_id"),
            "patch_inactive": True,
            "artefacto": str(artifact),
            "run_id": run_id,
            "terminal_state": "confirmed",
            "confirmed_terminal": True,
            "terminality_unknown": False,
            "rollback_forbidden": False,
        }
