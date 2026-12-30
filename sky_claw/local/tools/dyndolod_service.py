"""DynDOLODPipelineService — servicio transaccional para generación de LODs.

Extrae la lógica de ``execute_dyndolod_pipeline`` desde ``supervisor.py``
hacia un servicio con inyección de dependencias, locking multi-recurso
y eventos de ciclo de vida.

Sprint 2, Fase 3: Strangler Fig — desacoplamiento de ``supervisor.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import functools
import inspect
import logging
import pathlib
import tempfile
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, TypeVar, cast

from sky_claw.app.core.event_bus import CoreEventBus, Event
from sky_claw.app.core.event_payloads import (
    DynDOLODPipelineCompletedPayload,
    DynDOLODPipelineProgressPayload,
    DynDOLODPipelineStartedPayload,
)
from sky_claw.app.core.path_resolver import PathResolutionService
from sky_claw.app.db.handoffs import (
    DeploymentHandoff,
    HandoffState,
    OrphanEvidenceUnresolved,
    clave_de_artifact,
    reconciliar_orphan_de_artifact,
)
from sky_claw.app.db.journal import JournalTransactionError, OperationJournal
from sky_claw.app.db.locks import (
    DistributedLockManager,
    LockAcquisitionError,
    LockLeaseLostError,
    SnapshotTransactionLock,
)
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.app.security.links import exigir_contencion_fisica, link_kind_or_raise
from sky_claw.app.security.path_validator import PathViolationError, assert_safe_component
from sky_claw.local.tools._dir_rollback import DirectoryRollback, _commit_directory_rollbacks, mutar_hasta_terminal
from sky_claw.local.tools.artifact_digest import TreeDigest, digest_arbol
from sky_claw.local.tools.cierre_historial import commitear_o_avisar
from sky_claw.local.tools.dyndolod_guia import (
    RAZON_ETAPA_EN_CURSO,
    CambioDeFase,
    ChecklistDeEtapa9,
    Corte,
    Estado,
    FaseAsistida,
    FaseEnCurso,
    IdPrecondicion,
    LecturaDeOutputDePreset,
    ResultadoDePrecondicion,
    carpetas_donde_buscar_el_dll_ng,
    chequear_carpeta_permitida,
    chequear_dll_ng,
    chequear_ejecutable,
    chequear_etapas_previas,
    chequear_fuera_del_juego,
    chequear_output_de_presets,
    chequear_salida_vieja,
    explicar_fallo,
    leer_output_de_preset,
    outputs_administrados,
    resultado,
)
from sky_claw.local.tools.dyndolod_runner import (
    INSTRUCCIONES_POR_MODO,
    DataVisibilityDomain,
    DynDOLODConfig,
    DynDOLODExecutionError,
    DynDOLODPipelineResult,
    DynDOLODRunner,
    DynDOLODSpawnStrategy,
    DynDOLODTimeoutError,
    InteraccionDeCorrida,
    PreflightDeBackend,
    ProgresoDeHerramienta,
    ReadinessMode,
    mods_recreados_vacios_en_la_corrida,
    normalize_dyndolod_spawn_strategy,
    preflight_del_backend,
    resolve_data_visibility_domain,
)
from sky_claw.local.tools.dyndolod_uia_contrato import CodigoDesatendido, ModoDeInteraccion, modo_de_interaccion_desde
from sky_claw.local.tools.dyndolod_uia_driver import CapacidadDesatendidaUIA
from sky_claw.local.tools.dyndolod_uia_gate import CapacidadDeReadinessUIA
from sky_claw.local.tools.dyndolod_workspace import (
    OwnershipDeWorkspaceVivo,
    Stage9Coordination,
    WorkspaceResuelto,
)
from sky_claw.local.tools.output_targets import carpetas_de_salida_de_synthesis, derivar_layout_de_dyndolod
from sky_claw.local.tools.synthesis_configuracion import PerfilDeSynthesis, perfil_para_verificar
from sky_claw.local.tools.texgen_handoff import HandoffPendingAction
from sky_claw.logging_config import correlacion_de_transaccion

if TYPE_CHECKING:
    from sky_claw.local.validators.etapas_previas_lods import EvidenciaDeEtapasPrevias
    from sky_claw.local.validators.preflight import PreflightReport, PreflightService

logger = logging.getLogger("SkyClaw.DynDOLODPipelineService")

#: Índice de etapa de DynDOLOD en el DAG de ``sky_claw/local/AGENTS.md`` §1. La
#: mayoría de los registros de fallo de este módulo la emiten como
#: ``pipeline_stage`` (§5 regla 5); los que no —porque semánticamente no son un
#: fallo de la etapa 9— están enumerados como exención en
#: ``_REGISTROS_EXENTOS_DE_ETAPA`` (``tests/test_dyndolod_service.py``), no
#: dejados afuera en silencio. Se define UNA vez a propósito: duplicar el número
#: en cada registro garantiza que un reordenamiento del DAG deje algunos
#: desactualizados. No se pone un conteo fijo acá —"aparece en N registros"— a
#: propósito: quedó desactualizado dos veces en este mismo PR (16→13→14 según
#: fixes posteriores agregaban o quitaban registros); el conteo real lo miden
#: en vivo los anclas de `tests/test_dyndolod_service.py`, no este comentario.
#:
#: No se deriva de nada porque no hay de dónde: el orden del pipeline vive como
#: tabla en prosa en §1 —que la propia sección aclara que todavía no se hace
#: cumplir en tiempo de ejecución— y no existe un registro de etapas en código.
#: Si alguna vez se construye, este es el único sitio a cambiar en este servicio.
_ETAPA_DYNDOLOD = 9

#: Firma de continuidad de un log: ``(tamaño, digest)`` — el MISMO formato que
#: produce ``DynDOLODRunner._firma_del_log``. Se compara por igualdad y nunca por
#: verdad, porque sus dos valores "vacíos" significan cosas distintas: la tupla
#: vacía es "no había log" y ``None`` es "no se pudo sondear".
_FirmaDeLog = tuple[int | str, ...] | None


class _EstadoDePublicacionTerminal:
    """Publicación terminal de UN ciclo de ``execute``: un solo intento, observable.

    ``CoreEventBus.publish`` crea una Task interna para ``queue.put`` y espera
    ``asyncio.wait({publisher_task, dispatch_task})``. Una cancelación del caller
    puede aterrizar cuando el evento YA entró a la cola —admitido— pero la
    confirmación todavía no volvió, y desde afuera los dos desenlaces son
    indistinguibles. Reintentar en ese punto DUPLICA el evento terminal: el
    consumidor que ya vio el cierre recibe un segundo, con otro ``rolled_back`` y
    otra duración, y no hay forma de saber cuál vale. No reintentar puede perderlo.
    La política acá es **un único intento por ciclo**:

    - ``intentado`` se marca ANTES de llamar al bus, así que nunca existe un
      segundo intento: ni duplicado ni reintento sobre un resultado ambiguo.
    - ``confirmada`` queda en ``True`` sólo si el ``publish`` volvió sin excepción:
      es ADMISIÓN EN COLA confirmada, que no es entrega al consumidor (el dispatch
      es fire-and-forget) ni sobrevive a un bus caído.
    - Un intento cancelado deja el desenlace INDETERMINADO y se registra con
      ``operation_type``/``tx_id``. La cancelación externa sigue propagándose
      intacta, con su instancia y su motivo.

    No promete exactly-once: distingue *intento único*, *admisión* y *entrega*, y
    sólo se compromete con el primero. Sin este estado, una cancelación durante el
    ``publish`` del camino de éxito hacía que el handler de cancelación publicara
    OTRO ``completed`` para el mismo ciclo.
    """

    __slots__ = ("confirmada", "intentado")

    def __init__(self) -> None:
        self.intentado = False
        self.confirmada = False


def _rolled_back_del_evento(*, tx_id: int | None, confirmado: bool) -> bool:
    """``rolled_back`` del evento: hubo una TRANSACCIÓN y su rollback se confirmó.

    ``_cerrar_tx_tras_rollback`` devuelve ``True`` también en el caso VACUO —sin
    transacción abierta, sin mutación, nada que revertir—, y eso no es un rollback
    ejecutado. El evento lo reportaba igual y el operador leía "se revirtió" sobre
    una corrida que nunca abrió TX (cancelación durante la adquisición del lock,
    fallo de un gate previo al lock). Acá se exige que la transacción haya
    existido:

    - **sin transacción** (``tx_id is None``) ⇒ ``False``: no hubo nada que revertir.
    - **transacción con rollback confirmado** ⇒ ``True``.
    - **rollback incompleto / TX pendiente** ⇒ ``False``: el helper no confirma.
    - **commit durable** ⇒ ``False``: el helper corta en ``journal_committed``.
    - **mutación preservada a propósito** ⇒ ``False`` (``#592.1``: la TX queda
      PENDING y el helper devuelve ``False`` literal).

    No cambia la semántica del helper transaccional: sólo la LECTURA que el evento
    hace de su resultado.
    """
    return tx_id is not None and confirmado


def _modo_de_interaccion_o_none(valor: object) -> ModoDeInteraccion | None:
    """El modo del contrato, o ``None`` si el valor no es uno (fail-closed, sin adivinar)."""
    try:
        return modo_de_interaccion_desde(valor)
    except ValueError:
        return None


_R = TypeVar("_R")


def _es_una_corrida(*, dry_run: object, interaction_mode: object) -> bool:
    """``True`` si una llamada a ``execute`` con estos argumentos CORRE el pipeline.

    Es lo que hace dueña a una llamada de la muestra de progreso. Las dos salidas tempranas de ``execute`` que no
    corren nada —un modo desconocido, que se rechaza sin tocar nada, y el ``dry_run``, que es de solo lectura— no
    pueden descartar la muestra de OTRA corrida que está en curso: no son suyas. Misma noción de «corrida» que las
    dos salidas tempranas del cuerpo de ``execute``; lo anclan los tests de ``test_dyndolod_progreso_servicio.py``.
    """
    return not dry_run and _modo_de_interaccion_o_none(interaction_mode) is not None


def _descarta_el_progreso_al_salir(metodo: Callable[..., Awaitable[_R]]) -> Callable[..., Awaitable[_R]]:
    """Descarta la muestra de progreso en TODA salida de una corrida de ``execute`` (H-11; CodeRabbit en #937).

    La muestra es de UNA corrida: se descartaba al iniciar y en ``_publish_completed``, que es lo único que alcanzan
    las salidas «normales». Una salida que no llega ahí —una excepción, una cancelación dentro de un handler de
    fallo (``await _cerrar_tx_tras_rollback`` antes de ``_publicar_evento_terminal``), un retorno temprano— dejaba la
    última muestra de una corrida que ya había terminado, y ``lods_status`` y la GUI la seguían mostrando.

    El mecanismo vive en el LÍMITE de ``execute`` y no en cada handler: ``finally`` corre en toda salida, también ante
    ``CancelledError``, y la asignación es síncrona (sin ``await``), así que ni una segunda cancelación puede
    interrumpirla. Por eso es un decorador y no un ``try`` dentro de ``execute``: no re-indenta ~1500 líneas ni toca
    la familia de handlers congelada (``test_la_familia_de_handlers_de_execute_esta_congelada``). El resto de las
    salidas de la corrida conservan su camino: este descarte es la red de seguridad, no su reemplazo.

    **#997 — el mismo mecanismo, para todo el estado vivo de la corrida.** La fase del asistido (``fase_actual``) y el
    corte registrado tienen el MISMO ciclo de vida que el progreso, así que se descartan en el mismo ``finally``. Y
    como acá se ve TODO retorno de una corrida, es también el único lugar que le arma la ``guia`` en criollo a un
    resultado fallido —con la fase en la que cortó, antes de descartarla—: ningún handler de ``execute`` tiene que
    acordarse de hacerlo (``test_dyndolod_guia_fases.py``).
    """
    firma = inspect.signature(metodo)

    @functools.wraps(metodo)
    async def envuelto(self: Any, *args: Any, **kwargs: Any) -> _R:
        argumentos = firma.bind(self, *args, **kwargs)
        argumentos.apply_defaults()
        if not _es_una_corrida(
            dry_run=argumentos.arguments["dry_run"], interaction_mode=argumentos.arguments["interaction_mode"]
        ):
            return await metodo(self, *args, **kwargs)
        # Una etapa 9 a la vez, para TODAS las superficies (seguimiento de #1007): el estado vivo de la corrida solo
        # lo escribe y lo descarta su dueña. Mirar y tomar el turno no tiene ningún ``await`` en medio, así que en el
        # loop es atómico; quien llega con el turno tomado se rechaza SIN tocar el paso, el corte ni el progreso.
        rechazo = self.rechazo_si_hay_corrida_en_curso(interaction_mode=argumentos.arguments["interaction_mode"])
        if rechazo is not None:
            logger.warning("%s", rechazo["message"], extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": None})
            return cast(_R, rechazo)
        self._corrida_en_curso = True
        try:
            resultado_de_la_corrida = await metodo(self, *args, **kwargs)
            if (
                isinstance(resultado_de_la_corrida, dict)
                and not resultado_de_la_corrida.get("success", False)
                and "guia" not in resultado_de_la_corrida
            ):
                resultado_de_la_corrida["guia"] = self._guia_del_fallo(resultado_de_la_corrida)
            return resultado_de_la_corrida
        finally:
            self._progreso_actual = None
            self._fase_actual = None
            self._corte_de_la_corrida = None
            self._corrida_en_curso = False

    return envuelto


@dataclasses.dataclass(frozen=True, slots=True)
class _CorteDeLaCorrida:
    """El corte que el runner avisó (#997): en qué herramienta, en qué fase estaba y con qué código tipado."""

    herramienta: str
    fase_previa: FaseAsistida | None
    corte: Corte | None


def _codigos_desatendidos_mencionados(texto: str) -> list[str]:
    """Códigos de ``CodigoDesatendido`` presentes en un mensaje, en orden de enum.

    El vocabulario es cerrado y sólo los cortes desatendidos lo emiten
    (``DynDOLODDesatendidoError`` encabeza su mensaje con el código), así que la
    extracción es una enumeración, no una heurística.
    """
    return [codigo.value for codigo in CodigoDesatendido if codigo.value in texto]


def _attach_preflight(
    result: dict[str, Any],
    report: PreflightReport | None,
    modo: ModoDeInteraccion,
) -> dict[str, Any]:
    """Adjunta el reporte de preflight al ``result`` cuando no está verde.

    Mismo criterio que ``loot_service``/``xedit_service``/``synthesis_service``
    (T-16b/T-16c): un semáforo verde no ensucia el dict; amarillo/rojo viajan
    como ``result["preflight"]`` para que el panel vivo lo renderice.

    También fija ``assisted`` / ``interaction_mode`` UNA sola vez y en TODOS los
    retornos (éxito, error de dominio, fallos tempranos): el consumidor no tiene
    que interpretar la ausencia de la clave. ``modo`` es OBLIGATORIO —sin
    default— y el ancla
    ``test_todo_retorno_del_servicio_declara_el_modo_de_interaccion`` exige que
    cada llamada lo pase: un retorno nuevo no puede volver a afirmar "asistida"
    sobre una corrida desatendida. En desatendido, un fallo además lleva
    ``unattended_error_codes`` (machine-readable, para el operador remoto).
    """
    result.setdefault("assisted", modo is ModoDeInteraccion.ASISTIDO)
    result.setdefault("interaction_mode", modo.value)
    if modo is ModoDeInteraccion.DESATENDIDO and not result.get("success", False):
        result.setdefault("unattended_error_codes", _codigos_desatendidos_mencionados(str(result.get("message", ""))))
    if report is not None and report.status.value != "green":
        result["preflight"] = report.to_dict()
    return result


class _ActionManifestError(Exception):
    """Interno (T-26): la emisión del manifiesto de vuelo falló. Se lanza DENTRO
    del lock (antes de mutar) para que el Ritual NO proceda sin manifiesto — la
    caja negra no es opcional cuando el journal está cableado (espejo de
    ``loot_service``/``xedit_service``/``synthesis_service._ActionManifestError``)."""


class _CertificacionPreservadaError(Exception):
    """Sentinela interna (POST_RELEASE_ARTIFACT_PROVENANCE_RACE, PR #503).

    Dos únicos orígenes legítimos:

    - ``handoff_id`` != None: la certificación needs_deployment YA ocurrió BAJO
      el lease —digest + crear_handoff + sellado— o el handflow conservó un
      owner previo ya durable (run_texgen=False con AWAITING activo). El
      handler externo sólo construye respuesta (exactly-once).
    - ``handoff_id`` is None: EXCLUSIVAMENTE el camino legacy pre-#493
      (run_texgen=False sin handoff previo), donde needs_deployment es el
      reporte factual heredado y NO existe certificación nueva que mentiría.

    PROHIBIDO usarla para fallos de certificación de una generación nueva:
    esos viajan por DynDOLODExecutionError como fallo recuperable sin clave
    needs_deployment (F-02, round-2 review)."""

    def __init__(
        self,
        mensaje: str,
        handoff_id: int | None,
        handoff_action: HandoffPendingAction | None = None,
    ) -> None:
        super().__init__(mensaje)
        self.handoff_id = handoff_id
        #: Acción humana que completa el handoff (PR-586D): "materializar en el
        #: Data físico" vs "habilitar el mod en el perfil MO2". El handler
        #: externo la publica en el payload para que la GUI no lea ``needs_deployment``
        #: como sinónimo de una sola acción.
        self.handoff_action = handoff_action


def _accion_humana_pendiente(handoff_action: HandoffPendingAction | None) -> str:
    """Frase humana de la acción pendiente del handoff (misma semántica que la GUI).

    El log NO puede decir siempre "materializar en el Data": con
    ``profile_enablement`` lo que falta es habilitar el mod en MO2. Misma
    taxonomía que ``ritual_runner.resume_action_from_result`` y el payload.
    """
    if handoff_action == "profile_enablement":
        return "habilitar el mod en MO2 (perfil activo)"
    return "materializar el árbol en el Data físico"


@dataclasses.dataclass(frozen=True, slots=True)
class _ResumeBloqueado:
    """Resume rechazado por el estado durable del handoff (D2).

    ``reason`` es el código estable que el payload expone; ``detail`` la
    explicación humana. El contrato: DynDOLOD NO se lanza y el motivo nunca se
    disfraza de fallo de herramienta.
    """

    reason: str
    detail: str


def _preparar_root_vacio(root: pathlib.Path, *, workspace_root: pathlib.Path | None = None) -> None:
    """Crea ``root`` si no existe y exige que quede VACÍO por construcción.

    P2.2 — precondición del spawn (spec §10): después del move-aside del root
    completo de la herramienta, el root se recrea vacío y se verifica antes de
    lanzar. "Vacío" no se supone ni se mide por freshness: se comprueba en disco
    que el directorio existe y no tiene ninguna entrada.

    Corre en un worker thread (I/O de disco). Un root enlazado (symlink/junction)
    se rechaza fail-closed: `link_kind_or_raise` lanza en vez de tragarse un
    bloqueo transitorio, y el move-aside de `DirectoryRollback` ya lo habría
    rechazado en su propio `__aenter__` — esto cierra la ventana en la que el
    enlace aparece DESPUÉS del move-aside.

    **Contención física DENTRO de la mutación (P2.2, review P1).** Con
    ``workspace_root``, la cadena física completa se revalida acá —no sólo el
    ``link_kind`` del leaf—: un ancestro reemplazado por un junction después del
    boot haría que el ``mkdir`` cree el root FUERA del workspace. El guard corre
    en el mismo worker thread que el ``mkdir``, sin ceder el event loop entre
    verificación y mutación.
    """
    if workspace_root is not None:
        exigir_contencion_fisica(workspace_root, root)
    tipo_de_enlace = link_kind_or_raise(root)
    if tipo_de_enlace is not None:
        raise DynDOLODExecutionError(
            f"El root de staging '{root}' es un enlace ({tipo_de_enlace}) y no un directorio real: "
            "no puede recibir la salida exclusiva de esta corrida."
        )
    if not root.exists():
        root.mkdir(parents=True, exist_ok=True)
    elif not root.is_dir():
        raise DynDOLODExecutionError(f"El root de staging '{root}' existe pero no es un directorio.")
    if any(root.iterdir()):
        entradas = sorted(hijo.name for hijo in root.iterdir())
        raise DynDOLODExecutionError(
            f"El root de staging '{root}' no está vacío tras el move-aside ({entradas[:5]}): "
            "la herramienta escribiría sobre residuo de otra corrida. No se lanza."
        )


def _recrear_mod_de_salida_vacio(mod_dir: pathlib.Path) -> None:
    """Recrea como carpeta propia VACÍA un mod de salida que el move-aside acaba de apartar.

    Propiedad del mecanismo: *durante la corrida, todo mod de salida apartado
    existe vacío*. El perfil de MO2 lo sigue habilitando, y todo lector que
    recorre los mods habilitados (la atestación VFS del spawn brokered, el gate de
    efectividad del handoff TexGen → DynDOLOD, el propio MO2 al armar el overlay)
    exige que la carpeta de cada mod habilitado exista. Una capa vacía aporta lo
    mismo que una ausente —ningún archivo—, así que esto no cambia lo que la
    herramienta ve. Lo que cambia es que el perfil queda coherente para TODOS sus
    lectores, sin una exención por lector que alguno se olvidaría de aplicar.

    Fail-closed: el ``mkdir`` no acepta que el path ya exista (tras el rename no
    debería haber nada; si hay algo, apareció en la ventana y no es de esta
    corrida) y un enlace se rechaza antes de crear. El rollback de
    ``DirectoryRollback`` no se entera: en la excepción borra "el parcial nuevo"
    —esta carpeta— y restaura el backup; en el éxito el empaquetado la reemplaza.
    """
    tipo_de_enlace = link_kind_or_raise(mod_dir)
    if tipo_de_enlace is not None:
        raise DynDOLODExecutionError(
            f"El mod de salida '{mod_dir}' es un enlace ({tipo_de_enlace}) tras el move-aside: no se recrea."
        )
    try:
        mod_dir.mkdir()
    except FileExistsError as exc:
        raise DynDOLODExecutionError(
            f"El mod de salida '{mod_dir}' reapareció tras el move-aside: no es de esta corrida. No se lanza."
        ) from exc


class DynDOLODPipelineService:
    """Servicio transaccional para el pipeline DynDOLOD (TexGen + DynDOLOD).

    Encapsula la lógica de ejecución con:
    - Locking multi-recurso vía :class:`SnapshotTransactionLock`
    - Snapshots automáticos para rollback
    - Registro de operaciones en :class:`OperationJournal`
    - Eventos de ciclo de vida en :class:`CoreEventBus`

    Args:
        lock_manager: Gestor de locks distribuidos.
        snapshot_manager: Gestor de snapshots de archivos.
        journal: Journal de operaciones para trazabilidad.
        path_resolver: Servicio de resolución de rutas validadas.
        event_bus: Bus de eventos para publicación de ciclo de vida.
        stage9_coordination: Coordinación cross-process de etapa 9 (P0 de
            ADR 0011). Se adquiere ANTES del lock transaccional y se suelta
            DESPUÉS de que rollback y recovery terminaron de mutar.
        workspace: `WorkspaceResuelto` del arranque (P0/P2.0 de ADR 0011) del que
            sale el `external_work_root` productivo y su lease de ownership vivo
            (fence P2.2). ``None`` = runner directo / doble de test — el pipeline
            administrado de producción siempre lo recibe por el composition root,
            y el censo de constructores
            (`tests/test_dyndolod_workspace.py::test_censo_de_constructores_del_servicio_dyndolod`)
            lo exige. El path productivo sale de ``workspace.root``: no hay
            segunda fuente ni fallback al root legacy.
    """

    #: Default a nivel de CLASE para dobles construidos con ``__new__`` (tests de
    #: contrato): el atributo existe aunque `__init__` no haya corrido. Mismo
    #: idioma que el `getattr(self, "_mo2_profile", None)` del gate de perfil.
    #: ``"physical"`` es además el default HISTÓRICO y fail-closed para el gate
    #: U-01: un doble sin configuración conserva el sensor físico activo.
    _workspace: WorkspaceResuelto | None = None
    _readiness: CapacidadDeReadinessUIA | ReadinessMode | None = None
    _desatendido: CapacidadDesatendidaUIA | None = None
    _spawn_strategy: DynDOLODSpawnStrategy | None = None
    _data_visibility_domain: DataVisibilityDomain = "physical"
    #: #997: fase vigente del asistido y corte avisado por el runner, de UNA corrida (mismo ciclo que el progreso).
    _fase_actual: FaseEnCurso | None = None
    _corte_de_la_corrida: _CorteDeLaCorrida | None = None
    #: Una etapa 9 a la vez (seguimiento de #1007): ``True`` mientras una corrida de ``execute`` es la dueña del
    #: estado vivo. Lo toma y lo suelta SOLO ``_descarta_el_progreso_al_salir``.
    _corrida_en_curso: bool = False

    def __init__(
        self,
        *,
        lock_manager: DistributedLockManager,
        snapshot_manager: FileSnapshotManager,
        journal: OperationJournal,
        path_resolver: PathResolutionService,
        event_bus: CoreEventBus,
        preflight: PreflightService | None = None,
        mo2_profile: str | None = None,
        stage9_coordination: Stage9Coordination | None = None,
        workspace: WorkspaceResuelto | None = None,
        readiness: CapacidadDeReadinessUIA | ReadinessMode | None = None,
        spawn_strategy: DynDOLODSpawnStrategy | None = None,
        desatendido: CapacidadDesatendidaUIA | None = None,
    ) -> None:
        self._lock_manager = lock_manager
        self._snapshot_manager = snapshot_manager
        self._journal = journal
        self._path_resolver = path_resolver
        self._event_bus = event_bus
        # Preflight inyectable (tests) o construido perezosamente en el primer uso.
        self._preflight = preflight
        # D2 (PR #493): identidad esperada del DUEÑO del handoff durable. None
        # significa "no resoluble" y falla cerrado antes de mutar (nunca se crea
        # un handoff resumible sin dueño).
        self._mo2_profile = mo2_profile
        self._publicacion_synthesis: PerfilDeSynthesis | None = None

        # P2.2 (ADR 0011): ÚNICA fuente de verdad del root productivo y del
        # derecho a mutarlo. El `external_work_root` de `DynDOLODConfig` se deriva
        # de `workspace.root` en `_ensure_runner`, y el fence de ownership viaja
        # con el snapshot (P2.0). No se guarda un `external_work_root` paralelo:
        # dos fuentes divergirían en el próximo refactor.
        self._workspace = workspace

        # P0.2 (ADR 0011): coordinación cross-process de etapa 9 sobre estado
        # durable por usuario. `None` conserva EXACTAMENTE el comportamiento
        # previo — es lo que usan los dobles de test que construyen el servicio
        # con mocks—, y el censo de constructores
        # (`tests/test_dyndolod_workspace.py::test_censo_de_constructores_del_servicio_dyndolod`)
        # exige que TODO sitio de construcción de producción la pase: un default
        # permisivo sin censo sería la forma más silenciosa del defecto hermano.
        self._stage9_coordination = stage9_coordination

        # T5-v2: capacidad del protocolo de readiness (gate UIA read-only +
        # confirmación humana mid-run). Es pass-through puro hacia el runner: el
        # servicio NO ejecuta gates ni conoce HITL — el boundary correcto sigue
        # siendo el runner, después del spawn y con los drains vivos. `None` es el
        # modo de los dobles de test; el censo
        # (`tests/test_dyndolod_t5v21_wiring.py::test_censo_de_constructores_del_runner`)
        # exige que TODO constructor productivo del runner la cablee.
        self._readiness = readiness
        # #661: capacidad del modo DESATENDIDO, pass-through puro al runner (igual
        # que `readiness`). `None` = este servicio no puede correr desatendido: una
        # corrida que lo pide falla cerrada, sin caer al modo asistido.
        self._desatendido = desatendido
        # Seam explícito del backend: None conserva standalone histórico; una
        # strategy inyectada no tiene fallback si su apertura brokered falla.
        # P2 Codex: normalizar por identidad, nunca por truthiness. El mismo
        # objeto efectivo viaja al runner y alimenta la capability de dominio.
        self._spawn_strategy = normalize_dyndolod_spawn_strategy(spawn_strategy)
        # PR-586F: el dominio de visibilidad de Data se resuelve UNA vez acá — la
        # capability del strategy es CONFIGURACIÓN, no estado mutable. `None` →
        # "physical" (default histórico: U-01 sigue activo); una strategy que no
        # declara un dominio conocido lanza `DataVisibilityDomainError` (fail-
        # closed: lo indeterminado no se asume brokered ni apaga el gate). Que
        # ambos atributos se fijen SOLO en el constructor es la premisa del cache
        # de `_ensure_preflight`: la policy del sensor no puede quedar congelada
        # para un dominio y usarse con otro. Ancla:
        # `tests/test_vfs_visibility_wiring.py::test_el_dominio_y_la_estrategia_se_fijan_en_el_constructor`.
        self._data_visibility_domain = resolve_data_visibility_domain(self._spawn_strategy)

        # Lazy init — runner requiere env vars que pueden no existir aún.
        self._runner: DynDOLODRunner | None = None
        # H-11: última muestra de progreso de la corrida en curso (ver `progreso_actual`).
        self._progreso_actual: DynDOLODPipelineProgressPayload | None = None
        # #997: qué espera Sky-Claw ahora en el asistido (ver `fase_actual`) y el último corte avisado.
        self._fase_actual = None
        self._corte_de_la_corrida = None

    # ------------------------------------------------------------------
    # Lazy initialization
    # ------------------------------------------------------------------

    def _ensure_runner(self) -> DynDOLODRunner:
        """Inicializa el :class:`DynDOLODRunner` bajo demanda.

        Variables de entorno requeridas:
        - ``DYNDLOD_EXE``: Ruta a DynDOLODx64.exe
        - ``TEXGEN_EXE``: Ruta a TexGenx64.exe (opcional)
        - ``SKYRIM_PATH``: Ruta al directorio de Skyrim SE/AE
        - ``MO2_PATH``: Ruta al directorio de MO2
        - ``MO2_MODS_PATH``: Ruta a la carpeta mods de MO2
        - ``DYNDLOD_INI_DIR``: Carpeta de INIs del juego para ``-m:`` (opcional,
          declaración explícita; ver ``get_dyndolod_ini_dir``)

        Las fuentes de ``-m:``/``-p:`` se resuelven en esta única frontera (#593):
        ``-p:`` del perfil MO2 activo (misma autoridad que el preflight) y
        ``-m:`` de la declaración explícita del operador. Perfil inseguro,
        metadata de instancia corrupta o INI declarada inválida fallan cerrado
        ANTES de que exista runner — y por lo tanto antes de cualquier spawn.

        Returns:
            DynDOLODRunner inicializado.

        Raises:
            DynDOLODExecutionError: Si faltan variables de entorno requeridas o
                la identidad del perfil / la fuente de INIs no es utilizable.
        """
        if self._runner is not None:
            return self._runner

        game_path = self._path_resolver.get_skyrim_path()
        mo2_path = self._path_resolver.get_mo2_path()
        mo2_mods_path = self._path_resolver.get_mo2_mods_path()
        dyndolod_exe = self._path_resolver.get_dyndolod_exe()
        texgen_exe = self._path_resolver.get_texgen_exe()

        if not game_path or not mo2_path or not mo2_mods_path or not dyndolod_exe:
            raise DynDOLODExecutionError(
                "Cannot initialize DynDOLODRunner: "
                "SKYRIM_PATH, MO2_PATH, MO2_MODS_PATH, and DYNDLOD_EXE "
                "environment variables must be valid paths"
            )

        if not dyndolod_exe.exists():
            raise DynDOLODExecutionError(f"DynDOLOD executable not found: {dyndolod_exe}")

        # #593 (prerrequisitos CLI): el runner sabía emitir -m:/-p: desde
        # siempre, pero esta construcción no pasaba `ini_dir`/`plugins_file`, así
        # que el argv productivo los omitía aunque las fuentes existieran. Se
        # resuelven ACÁ —la única frontera que construye la config productiva—
        # para que la decisión no pueda quedar librada a la omisión:
        #   * `-p:` sale del PERFIL MO2 ACTIVO (`get_mo2_instance_data_root_estricto`
        #     + `get_active_profile()`, la misma autoridad que el preflight de
        #     #595), con el nombre validado como componente seguro (C2 de #593);
        #   * `-m:` sale de la declaración EXPLÍCITA del operador
        #     (`DYNDLOD_INI_DIR`). No se deriva: el doc oficial de DynDOLOD
        #     prohíbe perfiles de MO2 y `Documents\My Games` sería una heurística
        #     de nombre (ver `PathResolutionService.get_dyndolod_ini_dir`).
        plugins_file = self._plugins_txt_del_perfil_activo()
        ini_dir = self._ini_dir_declarado()

        config = DynDOLODConfig(
            game_path=game_path,
            mo2_path=mo2_path,
            mo2_mods_path=mo2_mods_path,
            dyndolod_exe=dyndolod_exe,
            texgen_exe=texgen_exe,
            # P2.2: el root productivo sale del `WorkspaceResuelto` inyectado —
            # única fuente. Sin workspace, el runner queda NO CONFIGURADO y falla
            # cerrado antes de spawnear (no hay fallback legacy).
            external_work_root=self._workspace.root if self._workspace is not None else None,
            # P2.2: fence de ownership vivo antes de cada spawn/packaging. Con
            # workspace (`None` sólo en runner directo de test/rig), el runner no
            # puede mutar fuera del contrato de P2.0.
            fence_ownership=self._fence_del_workspace if self._workspace is not None else None,
            ini_dir=ini_dir,
            plugins_file=plugins_file,
        )

        # T5-v2.1: la ausencia de capacidad ya no es un default silencioso del
        # runner (el constructor no acepta None). Acá se traduce `None` —el modo
        # de los dobles de test y del preview dry-run, que NO ejecutan gates— al
        # opt-out EXPLÍCITO. Contrato del opt-out:
        #   * `DISABLED_FOR_TEST` NO puede usarse en una ruta productiva que
        #     spawnee TexGen/DynDOLOD;
        #   * el preview plan-only (`dry_run=True`) lo declara explícitamente y
        #     retorna antes de cualquier spawn/gate;
        #   * la producción real recibe una `CapacidadDeReadinessUIA` desde el
        #     composition root;
        #   * el censo de wiring (`tests/test_dyndolod_t5v21_wiring.py`) protege
        #     esos caminos productivos —el composition root no puede pasar el
        #     opt-out— para que ningún spawn productivo quede sin gate.
        self._runner = DynDOLODRunner(
            config,
            readiness=self._readiness if self._readiness is not None else ReadinessMode.DISABLED_FOR_TEST,
            spawn_strategy=self._spawn_strategy,
            desatendido=self._desatendido,
            on_progress=self._al_progresar,
            on_fase=self._al_cambiar_de_fase,
        )
        logger.info(
            "DynDOLODRunner inicializado: game=%s, dyndolod=%s",
            game_path,
            dyndolod_exe,
        )
        return self._runner

    async def verificar_backend_listo(self) -> PreflightDeBackend:
        """¿Puede el backend de ESTA corrida servirla ahora? (B-3 / H-6)

        Lo consultan los guards de etapas previas (GUI asistida y agente remoto) ANTES de pedirle al operador
        que apruebe seguir sin ellas: lo mismo que hace el runner antes de la aprobación remota de la
        configuración. Delega en el fail-closed único; el servicio no interpreta la strategy.
        """
        return await preflight_del_backend(self._spawn_strategy)

    def registrar_publicacion_synthesis(self, perfil: PerfilDeSynthesis) -> None:
        """Recordar el origen de los ajustes, nunca el veredicto de la etapa 7."""
        self._publicacion_synthesis = perfil

    def verificar_etapas_previas(self, *, run_texgen: bool = True) -> EvidenciaDeEtapasPrevias:
        """SOP §5.2: artefactos de las etapas 6, 7 y 8 en el perfil activo (#661).

        Lo consulta el camino REMOTO (tool del agente) antes de lanzar la etapa 9,
        porque el SOP exige que todo camino nuevo de LODs agregue este guard. Lee
        el MISMO perfil que alimenta el ``-p:`` (``_plugins_txt_del_perfil_activo``)
        y la misma raíz de datos que usa el ritual de grass para ``overwrite/``.
        Nunca lanza: una metadata ilegible es una etapa faltante (fail-closed).
        """
        from sky_claw.local.validators.etapas_previas_lods import (
            descubrir_plugins_de_synthesis,
            marcar_corrida_parcial,
            verificar_etapas_previas_de_lods,
        )

        try:
            plugins_txt = self._plugins_txt_del_perfil_activo()
        except DynDOLODExecutionError:
            plugins_txt = None
        try:
            data_root = self._path_resolver.get_mo2_instance_data_root_estricto()
        except (RuntimeError, OSError, ValueError):
            data_root = None
        try:
            mods_dir: pathlib.Path | None = self._path_resolver.get_mo2_mods_path()
        except (RuntimeError, OSError, ValueError):
            mods_dir = None
        # P0-C: con el perfil y las dos raíces la etapa 6 se delega en
        # ``evaluar_etapa6`` (recibo CAS + huella + SHA-256 del ganador). P1-C L5:
        # el perfil viaja SIEMPRE que se resolvió; una raíz que falte viaja como
        # ``None`` y el validador la declara STALE (sin degradar al legado).
        game = self._leer_del_resolver("get_skyrim_path")
        perfil = plugins_txt.parent if isinstance(plugins_txt, pathlib.Path) else None
        mo2 = data_root if isinstance(data_root, pathlib.Path) else None
        game_path = game if isinstance(game, pathlib.Path) else None

        # Fuente única de los destinos de Synthesis (incluida la raíz administrada de PR-2b):
        # una lista escrita acá a mano dejaba sin exigir los splits de un destino nuevo.
        carpetas_salida = carpetas_de_salida_de_synthesis(
            data_root=data_root if isinstance(data_root, pathlib.Path) else None,
            mods_dir=mods_dir if isinstance(mods_dir, pathlib.Path) else None,
        )

        try:
            profile_name = self._mo2_profile or (
                self._path_resolver.get_active_profile() if self._path_resolver else None
            )
        except (RuntimeError, OSError, ValueError):
            profile_name = None

        nombre = profile_name.strip() if isinstance(profile_name, str) and profile_name.strip() else None
        configuracion = perfil_para_verificar(nombre, self._publicacion_synthesis) if nombre else None

        plugins_synthesis = descubrir_plugins_de_synthesis(
            configuracion=configuracion,
            profile_identifier=nombre,
            carpetas_de_salida=carpetas_salida,
            usar_cwd=False,  # P0-C: el descubrimiento no depende de Path.cwd().
        )

        evidencia = verificar_etapas_previas_de_lods(
            plugins_txt=plugins_txt,
            modlist_txt=plugins_txt.parent / "modlist.txt" if plugins_txt is not None else None,
            mods_dir=mods_dir if isinstance(mods_dir, pathlib.Path) else None,
            overwrite_dir=data_root / "overwrite" if isinstance(data_root, pathlib.Path) else None,
            plugins_de_synthesis=plugins_synthesis,
            configuracion_synthesis=configuracion,
            perfil=perfil,
            game=game_path,
            mo2=mo2,
        )
        return marcar_corrida_parcial(evidencia, run_texgen=run_texgen)

    async def verificar_checklist(self, *, run_texgen: bool = True) -> ChecklistDeEtapa9:
        """#997: el checklist del operador para ESTA corrida, de solo lectura y fuera del event loop.

        Es la única fuente que consultan la GUI (``GenerateLodsStrategy``) y el agente (``GestorDeTrabajosDeLods``)
        antes de preguntar o lanzar, y la que :meth:`execute` hace cumplir antes de tocar nada. Nunca lanza: un chequeo
        que explota queda «no verificable» (con su registro) y no bloquea, porque cada ❌ refleja un corte fail-closed
        que sigue existiendo aguas abajo.
        """
        return await asyncio.to_thread(self._checklist_sincrono, run_texgen)

    def _checklist_sincrono(self, run_texgen: bool) -> ChecklistDeEtapa9:
        if getattr(self, "_path_resolver", None) is None:
            # Doble construido con ``__new__`` (contrato de errores de tools): sin resolver de rutas no hay nada
            # que verificar. «No verificable» no bloquea; la autoridad aguas abajo (``_ensure_runner``) corta igual.
            return ChecklistDeEtapa9(
                resultados=tuple(
                    resultado(ficha_id, Estado.NO_VERIFICABLE, detalle="sin resolver de rutas")
                    for ficha_id in IdPrecondicion
                    if run_texgen or ficha_id is not IdPrecondicion.TEXGEN_ENCONTRADO
                )
            )
        try:
            plugins_txt: pathlib.Path | None = self._plugins_txt_del_perfil_activo()
        except DynDOLODExecutionError:
            plugins_txt = None
        dyndolod_crudo = self._leer_del_resolver("get_dyndolod_exe_raw")
        dyndolod_valido = self._leer_del_resolver("get_dyndolod_exe")
        texgen_crudo = self._leer_del_resolver("get_texgen_exe_raw") if run_texgen else None
        texgen_valido = self._leer_del_resolver("get_texgen_exe") if run_texgen else None
        juego = self._leer_del_resolver("get_skyrim_path")
        ejecutables_crudos: list[tuple[str, object, object]] = [("DYNDLOD_EXE", dyndolod_crudo, dyndolod_valido)]
        # Solo COMPARACIÓN de texto (¿está adentro del juego?): la cruda sirve aunque el sandbox la rechace.
        ejecutables: list[tuple[str, object]] = [("DynDOLOD", dyndolod_valido or dyndolod_crudo)]
        # Para LEER archivos (hash del exe, preset al lado) solo valen las rutas que el sandbox admitió (review
        # PR-Agent en #1007): una ruta rechazada nunca se abre.
        ejecutables_admitidos: list[tuple[str, object]] = [("DynDOLOD", dyndolod_valido)]
        if run_texgen:
            ejecutables_crudos.append(("TEXGEN_EXE", texgen_crudo, texgen_valido))
            ejecutables.append(("TexGen", texgen_valido or texgen_crudo))
            ejecutables_admitidos.append(("TexGen", texgen_valido))

        chequeos: list[tuple[IdPrecondicion, Callable[[], ResultadoDePrecondicion]]] = [
            (
                IdPrecondicion.DYNDOLOD_ENCONTRADO,
                lambda: chequear_ejecutable(
                    IdPrecondicion.DYNDOLOD_ENCONTRADO,
                    nombre="DYNDLOD_EXE",
                    crudo=dyndolod_crudo,
                    validado=dyndolod_valido,
                ),
            ),
        ]
        if run_texgen:
            chequeos.append(
                (
                    IdPrecondicion.TEXGEN_ENCONTRADO,
                    lambda: chequear_ejecutable(
                        IdPrecondicion.TEXGEN_ENCONTRADO,
                        nombre="TEXGEN_EXE",
                        crudo=texgen_crudo,
                        validado=texgen_valido,
                    ),
                )
            )
        chequeos.extend(
            [
                (
                    IdPrecondicion.HERRAMIENTAS_EN_CARPETA_PERMITIDA,
                    lambda: chequear_carpeta_permitida(
                        ejecutables=ejecutables_crudos,
                        raices=tuple(
                            raiz
                            for raiz in (self._leer_del_resolver("raices_del_sandbox") or ())
                            if isinstance(raiz, pathlib.PurePath)
                        ),
                    ),
                ),
                (
                    IdPrecondicion.HERRAMIENTAS_FUERA_DEL_JUEGO,
                    lambda: chequear_fuera_del_juego(ejecutables=ejecutables, juego=juego),
                ),
                (
                    IdPrecondicion.SALIDA_VIEJA_DESACTIVADA,
                    lambda: chequear_salida_vieja(
                        plugins_txt=plugins_txt, brokered=self._data_visibility_domain != "physical"
                    ),
                ),
                (
                    IdPrecondicion.ETAPAS_PREVIAS,
                    lambda: self._chequear_etapas_previas(run_texgen),
                ),
                (
                    IdPrecondicion.OUTPUT_DEL_PRESET,
                    lambda: chequear_output_de_presets(self._lecturas_de_presets(ejecutables_admitidos)),
                ),
                (
                    IdPrecondicion.DLL_NG_Y_MASTERS,
                    lambda: chequear_dll_ng(carpetas=self._capas_de_data(juego, plugins_txt)),
                ),
            ]
        )
        return ChecklistDeEtapa9(resultados=tuple(self._chequeo_aislado(ficha_id, fn) for ficha_id, fn in chequeos))

    def _chequear_etapas_previas(self, run_texgen: bool) -> ResultadoDePrecondicion:
        """La ficha de etapas previas sale SOLO de ``faltantes``, la autoridad del bloqueo.

        ``run_texgen`` llega al verificador para que una corrida parcial no exija TexGen.
        El mapa tipado (``EvidenciaDeEtapasPrevias.estados``) no se copia a ``datos``:
        ``ResultadoDePrecondicion.to_dict()`` no lo serializa y el usuario ya lee en la
        tarjeta qué etapa falta y cómo arreglarla.
        """
        return chequear_etapas_previas(self.verificar_etapas_previas(run_texgen=run_texgen).faltantes)

    def _leer_del_resolver(self, metodo: str) -> object:
        """Lectura best-effort del resolver para el checklist: un accessor que falla o no existe es ``None``."""
        accessor = getattr(self._path_resolver, metodo, None)
        if not callable(accessor):
            return None
        try:
            return accessor()
        except (RuntimeError, OSError, ValueError, PathViolationError):
            return None

    @staticmethod
    def _chequeo_aislado(
        ficha_id: IdPrecondicion, chequeo: Callable[[], ResultadoDePrecondicion]
    ) -> ResultadoDePrecondicion:
        """Un chequeo roto no tumba el checklist: queda «no verificable», registrado una vez."""
        try:
            return chequeo()
        except DynDOLODExecutionError as exc:
            return resultado(ficha_id, Estado.NO_VERIFICABLE, detalle=str(exc))
        except Exception as exc:  # noqa: BLE001 -- un sensor de solo lectura nunca decide la corrida por explotar
            logger.warning(
                "el chequeo %s del checklist de la etapa 9 falló",
                ficha_id.value,
                exc_info=True,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": None},
            )
            return resultado(ficha_id, Estado.NO_VERIFICABLE, detalle=f"{type(exc).__name__}: {exc}")

    def _lecturas_de_presets(self, ejecutables: list[tuple[str, object]]) -> list[LecturaDeOutputDePreset]:
        """#5: el ``OutputPath`` guardado de cada herramienta contra el ``-o:`` que Sky-Claw le va a pasar.

        El ``-o:`` sale del layout del ``WorkspaceResuelto`` (la misma derivación que usa el runner); sin workspace no
        hay ``-o:`` que comparar y el chequeo queda «no verificable».
        """
        if self._workspace is None:
            return []
        esperados = outputs_administrados(self._workspace.root)
        lecturas: list[LecturaDeOutputDePreset] = []
        for tool, exe in ejecutables:
            if not isinstance(exe, pathlib.Path) or not exe.is_file() or tool not in esperados:
                continue
            lectura = leer_output_de_preset(tool, exe, esperado=esperados[tool])
            if lectura is not None:
                lecturas.append(lectura)
        return lecturas

    def _capas_de_data(self, juego: object, plugins_txt: pathlib.Path | None) -> tuple[pathlib.Path, ...] | None:
        """#10: dónde puede estar el DLL de DynDOLOD DLL NG que la corrida va a ver."""
        data_root = self._leer_del_resolver("get_mo2_instance_data_root_estricto")
        mods_dir = self._leer_del_resolver("get_mo2_mods_path")
        return carpetas_donde_buscar_el_dll_ng(
            data_del_juego=juego / "Data" if isinstance(juego, pathlib.Path) else None,
            overwrite=data_root / "overwrite" if isinstance(data_root, pathlib.Path) else None,
            mods_dir=mods_dir if isinstance(mods_dir, pathlib.Path) else None,
            modlist_txt=plugins_txt.parent / "modlist.txt" if isinstance(plugins_txt, pathlib.Path) else None,
        )

    def _plugins_txt_del_perfil_activo(self) -> pathlib.Path | None:
        """``plugins.txt`` del perfil MO2 activo, o ``None`` en modo standalone.

        Separación EXPLÍCITA de significados (C3 de #593), sin colapsarlos en
        ``None``:

        * **Instancia MO2 resoluble** → la fuente es
          ``<raíz de datos>/profiles/<perfil activo>/plugins.txt``. Si el
          archivo no existe, la corrida NO cae al registro/default global: el
          path queda declarado en la config y ``_primera_ruta_de_config_faltante``
          corta antes del lock y del spawn. El pipeline afirma operar sobre un
          perfil MO2 determinado; spawnear con otro load order lo convertiría en
          una mentira.
        * **Sin instancia** (rig directo/standalone) → ``None``: no hay perfil
          que afirmar y no se inventa un ``-p:``.

        El perfil sale de ``get_active_profile()`` —la MISMA autoridad que
        resuelve el perfil para LOOT, el preflight de #595 y el handoff
        durable— y se valida como componente único de ruta
        (``assert_safe_component``, patrón del repo): un ``..\\otro`` no puede
        convertir ``-p:`` en una lectura fuera del perfil admitido.

        Usa el accessor **estricto** del resolver: una metadata de instancia
        corrupta lanza en vez de degradar a "sin raíz de datos". El best-effort
        es correcto para un sensor de preflight que sólo omite un scan, no para
        la identidad con la que el binario va a leer el load order.

        Raises:
            DynDOLODExecutionError: si la metadata de la instancia es inválida o
                el perfil activo no es un componente de ruta seguro.
        """
        try:
            raiz_datos = self._path_resolver.get_mo2_instance_data_root_estricto()
        except RuntimeError as exc:
            raise DynDOLODExecutionError(
                f"No se puede afirmar la identidad del perfil MO2 activo para construir -p:: {exc}"
            ) from exc
        if not isinstance(raiz_datos, pathlib.Path):
            logger.info("DynDOLOD en modo standalone/direct (sin instancia MO2 resoluble): no se emite -p:.")
            return None
        try:
            perfil = assert_safe_component(self._path_resolver.get_active_profile(), field="profile")
        except PathViolationError as exc:
            raise DynDOLODExecutionError(
                f"El perfil MO2 activo no es un componente de ruta seguro para -p:: {exc}"
            ) from exc
        candidato = raiz_datos / "profiles" / perfil / "plugins.txt"
        # El nombre seguro evita traversal textual, pero el directorio del perfil
        # o el propio plugins.txt todavía pueden ser symlink/junction. Como este
        # PR convierte la ruta en input administrado ``-p:``, no puede escapar de
        # la raíz de datos MO2 que el resolver ya validó.
        try:
            raiz_resuelta = raiz_datos.resolve(strict=True)
            candidato_resuelto = candidato.resolve(strict=False)
        except (OSError, RuntimeError) as exc:
            raise DynDOLODExecutionError(
                f"No se pudo validar físicamente el plugins.txt del perfil MO2 activo para -p:: {candidato}"
            ) from exc
        try:
            candidato_resuelto.relative_to(raiz_resuelta)
        except ValueError as exc:
            raise DynDOLODExecutionError(
                "El plugins.txt del perfil MO2 activo escapa la raíz de datos de la instancia "
                f"({raiz_resuelta}): {candidato} -> {candidato_resuelto}"
            ) from exc
        logger.info("DynDOLOD -p: plugins.txt del perfil activo '%s': %s", perfil, candidato_resuelto)
        return candidato_resuelto

    def _ini_dir_declarado(self) -> pathlib.Path | None:
        """Carpeta de INIs declarada EXPLÍCITAMENTE para ``-m:``, o ``None``.

        No hay derivación: el doc oficial de DynDOLOD prohíbe apuntar a carpetas
        de perfiles de MO2 (*"Do not link to files or folders in mod manager
        profiles"*) y ``Documents\\My Games\\…`` sería una heurística de nombre
        (edición Steam/GOG/VR + Documentos redirigido). La autoridad es
        ``DYNDLOD_INI_DIR``, resuelta y validada por el resolver.

        Un valor declarado pero inválido lanza en el resolver; acá se re-lanza
        como error de dominio para que ``execute`` lo reporte ANTES de tocar
        nada, en vez de que un ``RuntimeError`` sin manejar escape del pipeline.
        """
        try:
            ini_dir = self._path_resolver.get_dyndolod_ini_dir()
        except RuntimeError as exc:
            raise DynDOLODExecutionError(f"No se puede iniciar DynDOLODRunner: {exc}") from exc
        # Defensa contra dobles sin el método (MagicMock devuelve un mock, no un
        # Path): se trata como "no declarado", igual que los accessors de paths.
        return ini_dir if isinstance(ini_dir, pathlib.Path) else None

    async def _fence_del_workspace(self) -> None:
        """Fence P2.2: ownership vivo + contención FÍSICA antes de mutar o spawnear.

        Se cablea al runner (`DynDOLODConfig.fence_ownership`) y se invoca en el
        propio `execute` antes de cada frontera de mutación del root exclusivo:
        move-aside, creación del root vacío, spawn y packaging. Es fail-closed:
        si la lease se perdió durante una corrida larga, `assert_owned()` levanta
        `LockLeaseLostError` y NO se ejecuta la mutación siguiente.

        **Dos propiedades distintas, en orden.** Primero el ownership lógico
        (P2.0); después la contención física de los roots de herramienta bajo
        `workspace.root`, que detecta un symlink o junction introducido en
        un ANCESTRO después del boot — el caso que la lease lógica no puede ver
        porque el registro sigue apuntando a un path que ahora redirige afuera.
        Ambas fallan cerrado y ninguna sustituye a la otra.

        No crea ownership ni locks: reutiliza el `OwnershipDeWorkspaceVivo` de
        P2.0 que viaja en el `WorkspaceResuelto`.
        """
        if self._workspace is None:
            return
        await self._workspace.assert_owned()
        layout = derivar_layout_de_dyndolod(external_work_root=self._workspace.root)
        for herramienta_root in (layout.texgen_root, layout.dyndolod_root):
            await asyncio.to_thread(exigir_contencion_fisica, self._workspace.root, herramienta_root)

    async def _fence_de_roots_de_la_corrida(self, roots: list[pathlib.Path]) -> None:
        """Fence de ownership + contención física de los roots que se van a mutar.

        Hermano de `_fence_del_workspace` para el `execute`, que conoce los roots
        exactos de ESTA corrida (con `run_texgen=False` el de TexGen no participa
        y no se valida: el guard del callback sí valida ambos porque no conoce el
        flag). El orden —ownership y después cadena física— es el mismo.
        """
        if self._workspace is None:
            return
        await self._workspace.assert_owned()
        for root in roots:
            await asyncio.to_thread(exigir_contencion_fisica, self._workspace.root, root)

    def _layout_del_runner_coincide(self, runner: DynDOLODRunner) -> bool:
        """¿El layout del runner es EXACTAMENTE el derivado del workspace?

        Enunciado como propiedad del mecanismo: *con workspace inyectado, el root
        productivo sale sólo de `workspace.root`*. Un runner con layout ausente o
        distinto (construido por un side channel con otra raíz) escribiría el
        `-o:` fuera del root con ownership y el fence protegería un directorio
        que no es el que se muta. Fail-closed.

        Sin workspace (runner directo de test/rig) no hay nada que contrastar:
        el llamador ya decidió correr fuera del boundary administrado.
        """
        if self._workspace is None:
            return True
        layout = runner._config.output_layout
        if layout is None:
            return False
        return layout == derivar_layout_de_dyndolod(external_work_root=self._workspace.root)

    def _ensure_preflight(self) -> PreflightService | None:
        """Construye perezosamente el preflight de DynDOLOD (T-16c·3).

        DynDOLOD regenera GBs de LODs bajo ``mods/`` en un run de 30+ min, así que
        los sensores relevantes son: **permisos de escritura** sobre los dirs de
        salida (``mods/`` y los ``*/Output`` existentes — el clásico "output
        read-only mata el run a mitad"), **símbolos/junctions** en las rutas
        crudas, **masters faltantes** y **límites full/light** del perfil MO2
        activo (DynDOLOD lee todo el load order), y **overwrite sucio**. NO cablea
        la versión de LOOT (irrelevante). Reusa las primitivas compartidas
        (T-16d/T-16c·3); no toca los otros servicios. Sensores no resolubles →
        ``None`` (omitidos con ``omit_unconfigured``). Sin game/MO2 → ``None``
        (sin gate, mismo criterio que loot/Synthesis).

        **El sensor de visibilidad (U-01) es mode-aware (PR-586F).** Mide el
        ``Data`` FÍSICO, y esa medición sólo significa algo cuando el backend que
        ejecutará esta corrida lee ese ``Data`` — el dominio que declara la
        capability ``data_visibility_domain`` del strategy (resuelto en el
        constructor; ``None``/standalone → ``"physical"``):

        * dominio físico → el sensor se cablea, como siempre (U-01 protegido);
        * dominio virtual MO2/USVFS → el sensor NO APLICA: medir el ``Data``
          físico ahí es un ROJO FALSO (los mods del perfil jamás se materializan
          a disco; fue el bloqueo ``PreflightBlocked`` del incidente PR-586E).
          La visibilidad la demuestra el contrato VFS del backend brokered (gate
          de handoff, efectividad full-tree, canary runtime, revalidación en el
          spawn) — que sigue siendo autoridad y bloquea igual. Con
          ``omit_unconfigured`` el checkpoint queda honestamente OMITIDO (no se
          midió, no se afirma un verde).

        El camino legacy "DynDOLOD solo" (``run_texgen=False`` SIN ``TexGen
        Output`` preservado, o sea ``handoff=None``) NO queda sin prueba de
        visibilidad bajo brokered (H-13, B-4): ``spawn`` arma el job con
        ``expected_plugins`` —el conjunto completo de plugins activos— en TODAS
        sus rutas, y el worker rechaza el dispatch si alguno no es visible en el
        Data virtual (anclado por ``test_dyndolod_solo_brokered_visibilidad.py``).
        Lo que NINGUNA ruta brokered prueba hoy es la visibilidad de los archivos
        que no son plugins (meshes, texturas) de cada mod: es la hipótesis H-2
        (el overlay podría mostrar un árbol viejo o parcial y el canary acertar
        igual), a medir en rig (S-2) antes de diseñar un muestreo.

        El cache de ``self._preflight`` es seguro bajo la premisa —anclada en
        tests— de que ``_spawn_strategy``/``_data_visibility_domain`` se fijan
        SOLO en el constructor: la policy del dominio no puede congelarse para un
        backend y consumirse con otro.
        """
        if self._preflight is not None:
            return self._preflight

        game = self._path_resolver.get_skyrim_path()
        # Raíz de DATOS (no instalación): overwrite, perfil y fuentes cuelgan
        # de la instancia. El raw usa el mismo árbol (no existe representación
        # cruda sin resolver de la metadata; ver get_mo2_instance_data_root).
        mo2 = self._path_resolver.get_mo2_instance_data_root()
        if not isinstance(game, pathlib.Path) or not isinstance(mo2, pathlib.Path):
            return None

        # Imports perezosos (anti-ciclo: validators.preflight llega a tools._process).
        from sky_claw.local.validators.dyndolod_disk_budget import (
            DYNDOLOD_MIN_FREE_BYTES_POR_ROL,
            DiskBudgetChecker,
            DiskVolume,
        )
        from sky_claw.local.validators.preflight import PreflightService
        from sky_claw.local.validators.preflight_sensors import (
            build_master_order_sensor,
            build_mo2_profile_sources_resolver,
            build_modlist_sensors,
            build_overwrite_sensor,
            build_vfs_sensor,
            build_vfs_visibility_sensor,
        )
        from sky_claw.local.validators.write_permissions import WritePermissionsChecker

        # vfs sobre el árbol de DATOS (el que los sensores leen).
        # scan_mods_dir: la raíz MO2 de acá ya está VALIDADA (el guard de arriba
        # exige un Path de datos), así que enumerar mods/ es seguro
        # — el False hardcodeado dejaba ciego el scan de symlinks (U-01).
        # mods_dir: el MODS_DIR DECLARADO (``mod_directory`` puede vivir fuera
        # de <datos>/mods; reconstruirlo a mano sería un scan ciego).
        mods_dir = self._path_resolver.get_mo2_mods_path_best_effort()
        vfs_checker = build_vfs_sensor(
            raw_game=self._path_resolver.get_skyrim_path_raw(),
            raw_mo2=mo2,
            scan_mods_dir=True,
            mods_dir=mods_dir,
        )

        # Permisos: los targets se recalculan POR CORRIDA dentro del closure
        # (freshness, review Codex #311) — un dir de salida creado read-only
        # después de construir el preflight cacheado debe verse igual.
        def _permissions() -> Any:
            return WritePermissionsChecker(targets=self._permission_targets()).check()

        overwrite_check = build_overwrite_sensor(mo2 / "overwrite")

        resolver = build_mo2_profile_sources_resolver(
            game=game,
            mo2=mo2,
            profile=self._path_resolver.get_active_profile(),
            mods_dir=mods_dir,
        )
        masters_check, limits_check = build_modlist_sensors(resolver) if resolver is not None else (None, None)
        # DynDOLOD (stage 9) lee todo el load order ya estabilizado: un master
        # invertido invalida 30+ min de generación de LODs.
        order_check = build_master_order_sensor(resolver) if resolver is not None else None

        # U-01 (mode-aware, PR-586F): DynDOLOD lee TODO el load order; en el
        # dominio FÍSICO, si la USVFS no se heredó, generaría LODs del juego base
        # durante 30+ min y reportaría éxito — el sensor mide exactamente eso.
        # En el dominio virtual MO2/USVFS el sensor NO APLICA: medir el Data
        # físico ahí es un rojo falso (incidente PR-586E). La seguridad de
        # visibilidad brokered vive en su contrato VFS (handoff/effectivity/
        # canary/revalidación), no en esta medición. `self._data_visibility_domain`
        # se resolvió en el constructor desde la capability del strategy — este
        # método jamás pregunta la clase del backend.
        visibility_check = (
            build_vfs_visibility_sensor(game=game, sources_resolver=resolver)
            if self._data_visibility_domain == "physical"
            else None
        )

        # P-1: presupuesto de disco ANTES de generar (antes sólo se medía al
        # empaquetar, tras 30+ min). Tres roles —work root, temporales (`-t:`
        # cae a %TEMP%) y mods/— que el sensor suma si comparten volumen.
        # Sin ruta resoluble el rol se omite: no se mide lo que no se sabe.
        disk_volumes: list[DiskVolume] = []
        if self._workspace is not None:
            disk_volumes.append(
                DiskVolume("work_root", self._workspace.root, DYNDOLOD_MIN_FREE_BYTES_POR_ROL["work_root"])
            )
        # `-t:` lo decide `DynDOLODConfig`: este servicio NO le pasa `temp_dir` (cae a
        # `tempfile.gettempdir()`) y `extra_args` no puede redefinirlo
        # (`_extra_args_admisibles`), así que éste ES el volumen de temporales de la
        # corrida. Si algún día el servicio cablea `temp_dir`, este rol tiene que
        # seguirlo: lo ancla `test_el_volumen_de_temporales_es_el_que_usa_la_config`.
        disk_volumes.append(
            DiskVolume("temp", pathlib.Path(tempfile.gettempdir()), DYNDOLOD_MIN_FREE_BYTES_POR_ROL["temp"])
        )
        if isinstance(mods_dir, pathlib.Path):
            disk_volumes.append(DiskVolume("mods", mods_dir, DYNDOLOD_MIN_FREE_BYTES_POR_ROL["mods"]))
        disk_check = DiskBudgetChecker(volumes=disk_volumes).check

        self._preflight = PreflightService(
            vfs_checker=vfs_checker,
            permissions_check=_permissions,
            disk_check=disk_check,
            overwrite_check=overwrite_check,
            masters_check=masters_check,
            limits_check=limits_check,
            order_check=order_check,
            visibility_check=visibility_check,
            omit_unconfigured=True,
        )
        return self._preflight

    def _permission_targets(self) -> list[pathlib.Path]:
        """Rutas que DynDOLOD reescribe, resueltas EN CADA corrida (review #311).

        - ``mods/`` (padre donde empaqueta los mods) + los mod dirs empaquetados
          (``DynDOLOD Output``/``TexGen Output``).
        - El **staging crudo** bajo los subroots exclusivos derivados del
          ``external_work_root`` admitido (P2.1 de ADR 0011): la raíz admitida
          —para probar que los subroots se pueden CREAR en el primer run—, la
          familia, cada subroot de herramienta y el artefacto físico
          (``texgen_root/textures``, ``dyndolod_root/DynDOLOD_Output``). El cwd,
          la raíz MO2 y el root legacy del juego ya NO son raíces de staging: el
          ``-o:`` sale del layout admitido.
        - El **directorio del ejecutable**: no es staging de salida, pero SÍ es
          superficie de escritura de la herramienta, y una que este servicio
          depende de leer. ``DynDOLODRunner._leer_log`` busca el veredicto de la
          corrida en ``exe.parent/Logs/{Tool}_{modo}_log.txt``, y los binarios
          persisten su INI junto al exe. Con el tool en un árbol de solo lectura
        (Program Files), omitirlo dejaba el preflight en verde y el post-check
        sin log: degradaba a artefacto-solo, el camino del falso verde que hoy
        contienen el gate de artefacto y la completitud del log. Se sondea el dir del exe
          y su ``Logs/`` — el segundo puede no existir todavía en el primer run.

        ``WritePermissionsChecker`` sondea solo los dirs existentes, así que
        incluir rutas aún inexistentes es seguro (se saltan) y las que aparezcan
        en runs futuros se sondean sin reconstruir el preflight cacheado. Por eso
        el ancestro de la raíz se resuelve al primero que EXISTE: con la raíz
        anidada bajo ``Sky-Claw/``, ``root.parent`` tampoco existe en el primer
        run y el sondeo quedaba mudo justo en el caso que vino a cubrir.
        """
        candidates: list[pathlib.Path] = []
        mods = self._path_resolver.get_mo2_mods_path()
        if isinstance(mods, pathlib.Path):
            candidates += [mods, mods / DynDOLODRunner.DYNDOLLOD_MOD_NAME, mods / DynDOLODRunner.TEXGEN_MOD_NAME]

        # P2.2: el staging crudo cuelga de los subroots EXCLUSIVOS derivados del
        # `WorkspaceResuelto` inyectado (`workspace.root`), no del root legacy del
        # juego. Sin workspace no hay staging que sondear (NO CONFIGURADO /
        # runner directo); la raíz admitida sí se sondea —existe— para probar que
        # los subroots se pueden CREAR en el primer run.
        external_work_root = self._workspace.root if self._workspace is not None else None
        layout = (
            derivar_layout_de_dyndolod(external_work_root=external_work_root)
            if external_work_root is not None
            else None
        )
        if layout is not None and external_work_root is not None:
            candidates += [
                external_work_root,
                layout.family_root,
                layout.texgen_root,
                layout.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME,
                layout.dyndolod_root,
                layout.dyndolod_root / DynDOLODRunner.DYNDOLLOD_OUTPUT_NAME,
            ]

        # Dir del exe: donde la herramienta escribe su log y su INI.
        for exe in (self._path_resolver.get_dyndolod_exe(), self._path_resolver.get_texgen_exe()):
            if isinstance(exe, pathlib.Path):
                candidates += [exe.parent, exe.parent / "Logs"]

        seen: set[pathlib.Path] = set()
        return [p for p in candidates if not (p in seen or seen.add(p))]

    def _primera_ruta_de_config_faltante(self, runner: DynDOLODRunner) -> pathlib.Path | None:
        """Primera ruta declarada por la config del runner que no existe (o ``None``).

        ``data_dir`` tiene default derivado (siempre se chequea); ``ini_dir``/
        ``plugins_file`` solo cuando el operador los configuró. Las no declaradas
        las resuelve la herramienta por registro — el chequeo no puede opinar
        sobre lo que no se le dijo.

        #601: con ``-m:`` declarado, la propiedad no es "la carpeta existe" sino
        "contiene la INI que el binario abre para el game mode" (el archivo sale
        de la MISMA autoridad que valida ``__post_init__``:
        ``DynDOLODConfig.ini_primaria_requerida``). Hace falta revalidarla acá
        —antes del lock y de cualquier spawn— porque el runner se CACHEA: si la
        INI desaparece entre dos corridas de la misma sesión, la config ya
        construida seguiría afirmando un ``-m:`` que la herramienta no puede
        abrir. La carpeta se chequea primero para que el mensaje, cuando lo que
        falta es el directorio entero, nombre el directorio.
        """
        config = runner._config
        for ruta in (config.data_dir, config.ini_dir, config.plugins_file):
            if ruta is not None and not ruta.exists():
                return ruta
        ini_requerida = config.ini_primaria_requerida
        if ini_requerida is not None and not ini_requerida.is_file():
            return ini_requerida
        return None

    # ------------------------------------------------------------------
    # Handoff durable de deployment (D2, PR #493)
    # ------------------------------------------------------------------

    @staticmethod
    def _keys_de_identidad(runner: DynDOLODRunner) -> tuple[str, str, str]:
        """Identidades canónicas (game, mods-root, Data) para el handoff.

        ``data_dir`` tiene default derivado en ``DynDOLODConfig.__post_init__``,
        así que en producción nunca es ``None``; la rama negativa sólo la toman
        dobles de test con ``_config`` mockeado.
        """
        config = runner._config
        return (
            clave_de_artifact(config.game_path),
            clave_de_artifact(config.mo2_mods_path),
            clave_de_artifact(config.data_dir) if config.data_dir is not None else "desconocido",
        )

    async def _consultar_resume(
        self,
        runner: DynDOLODRunner,
    ) -> DeploymentHandoff | _ResumeBloqueado | None:
        """Decisión de resume por ESTADO DURABLE, nunca por ``Path.exists``.

        Devuelve el handoff ``AWAITING_DEPLOYMENT`` verificado (perfil + digest)
        cuando el resume es legítimo, ``None`` cuando no hay handoff activo NI
        evidencia durable de una corrida incompleta (legacy verbatim), o un
        :class:`_ResumeBloqueado` fail-closed. En particular, evidencia durable
        con alcance UNKNOWN (``OrphanEvidenceUnresolved`` de la primitive)
        bloquea con la razón estable ``OrphanEvidenceUnresolved`` — jamás se
        colapsa en legacy. El gate de Data vive en el
        runner (byte a byte bajo el lock): acá se verifican identidad de dueño
        e identidad del artifact, que son las mitades que el runner no puede
        probar.

        F-002: ``consultar_handoff_activo() == None`` NO alcanza para declarar
        legacy. Antes del fallback se consulta la MISMA primitive que el
        reconciler de arranque: si hay evidencia VIGENTE y DURABLE —una TX
        PENDING que nombra el artifact, o un receipt UNRESOLVED de stale sweep
        (F-001, patch 0006), que sobrevive crash, reconciler omitido y
        reconciler con excepción— y el mod sigue vivo, se materializa un
        INDETERMINATE conservador y el resume falla cerrado. Un ROLLED_BACK
        —por más reciente— NO es evidencia por sí solo (R-002A): las ventanas
        de cancelación dejan la TX PENDING cuando la mutación preservada no se
        puede resolver.
        """
        mods_path = runner._config.mo2_mods_path
        mod_texgen = mods_path / DynDOLODRunner.TEXGEN_MOD_NAME
        game_key, mods_root_key, data_key = self._keys_de_identidad(runner)
        activo = await reconciliar_orphan_de_artifact(
            journal=self._journal,
            mod_texgen=mod_texgen,
            game_key=game_key,
            mods_root_key=mods_root_key,
            data_key=data_key,
            expected_profile=self._mo2_profile or "desconocido",
            digest_arbol=digest_arbol,
        )
        if activo is None:
            return None  # legacy verbatim: sin handoff activo y sin evidencia durable
        if isinstance(activo, OrphanEvidenceUnresolved):
            # F-01b (patch 0008): evidencia durable + alcance UNKNOWN — el
            # None de arriba ya NO carga con este significado. Fail-closed:
            # DynDOLOD no se lanza sobre un artifact inverificable cuya corrida
            # quedó interrumpida; el receipt sigue UNRESOLVED y el próximo
            # resume reintenta la reconciliación.
            return _ResumeBloqueado(
                "OrphanEvidenceUnresolved",
                "Existe evidencia durable de una corrida TexGen interrumpida, pero el artifact "
                "no puede verificarse actualmente (alcance UNKNOWN: root inaccesible, permisos, "
                "dispositivo offline u otra ambigüedad de filesystem). DynDOLOD no se lanza. "
                "Reintentá cuando el root de MO2 sea alcanzable o regenerá TexGen.",
            )
        if activo.state is HandoffState.INDETERMINATE:
            return _ResumeBloqueado(
                "HandoffIndeterminate",
                "Hay un handoff INDETERMINATE para este artifact: no se puede probar que el árbol "
                "pertenezca a la corrida que lo generó. Regenerá TexGen (run_texgen=True) para "
                "restaurar una identidad autorizada; el resume nunca lo promueve solo.",
            )
        if activo.state is HandoffState.SUPERSEDING:
            return _ResumeBloqueado(
                "HandoffSuperseding",
                "El handoff está en SUPERSEDING: una regeneración quedó a medias y su identidad "
                "aún no se resolvió. Reintentá cuando la corrida dueña termine o sea reconciliada.",
            )
        # AWAITING_DEPLOYMENT
        if self._mo2_profile is None:
            return _ResumeBloqueado(
                "HandoffProfileUnknown",
                "No hay un perfil MO2 resoluble para validar el dueño del handoff: falla cerrado.",
            )
        if activo.expected_profile != self._mo2_profile:
            return _ResumeBloqueado(
                "HandoffProfileMismatch",
                f"El handoff fue creado por el perfil '{activo.expected_profile}' y el caller es "
                f"'{self._mo2_profile}': el MISMO artifact físico no se retoma desde otro perfil "
                "sin regenerar.",
            )
        textures = mods_path / DynDOLODRunner.TEXGEN_MOD_NAME / DynDOLODRunner.TEXGEN_OUTPUT_NAME
        if not textures.is_dir():
            return _ResumeBloqueado(
                "ArtifactMissing",
                f"El handoff espera '{textures}' pero el artifact no está: no se lanza DynDOLOD "
                "sobre una identidad que desapareció (materializalo o regenerá TexGen).",
            )
        try:
            actual = await asyncio.to_thread(digest_arbol, textures)
        except OSError as e:
            return _ResumeBloqueado(
                "ArtifactUnreadable",
                f"No se pudo identificar el artifact '{textures}': {e}. DynDOLOD no se lanza.",
            )
        if (actual.digest, actual.files, actual.bytes) != (
            activo.expected_digest,
            activo.expected_files,
            activo.expected_bytes,
        ):
            return _ResumeBloqueado(
                "DigestMismatch",
                f"El artifact en '{textures}' no coincide con la identidad autorizada por la "
                "corrida que lo generó: no se lanza DynDOLOD sobre bytes que no se pueden atribuir.",
            )
        return activo

    async def _resolver_fallo_de_supersede(
        self,
        *,
        runner: DynDOLODRunner,
        handoff_previo: DeploymentHandoff,
        packaging_intentado: bool,
        create_snapshot: bool,
        tx_id: int | None,
    ) -> None:
        """Matriz de fallos del supersede (D2 §L): clases A, B y C.

        - **A**: el artifact empaquetado nunca se tocó (TexGen/veredicto falló
          antes del empaquetado) → el handoff vuelve a su estado previo.
        - **B**: el empaquetado se intentó, ``create_snapshot=True`` y el
          DirectoryRollback restauró el artifact byte-exacto → se VERIFICA el
          digest contra la identidad esperada y se vuelve al estado previo.
        - **C**: el empaquetado se intentó y no hay restauración exacta
          demostrable (``create_snapshot=False``, o digest post-restore
          distinto) → INDETERMINATE sin identidad autorizada; el resume fallará
          cerrado.
        """
        estado_previo = handoff_previo.state  # AWAITING o INDETERMINATE (siempre activo acá)
        mods_path = runner._config.mo2_mods_path
        textures = mods_path / DynDOLODRunner.TEXGEN_MOD_NAME / DynDOLODRunner.TEXGEN_OUTPUT_NAME
        observado: TreeDigest | None = None
        try:
            observado = await asyncio.to_thread(digest_arbol, textures)
        except OSError:
            observado = None

        if not packaging_intentado:
            logger.warning(
                "Supersede del handoff %d: fallo CLASE A (el artifact no se tocó) — vuelve a '%s'",
                handoff_previo.handoff_id,
                estado_previo.value,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
            )
            await self._journal.transicionar_handoff(
                handoff_previo.handoff_id,
                desde=HandoffState.SUPERSEDING,
                hacia=estado_previo,
            )
            return

        restauracion_exacta = (
            create_snapshot
            and observado is not None
            and (
                (observado.digest, observado.files, observado.bytes)
                == (handoff_previo.expected_digest, handoff_previo.expected_files, handoff_previo.expected_bytes)
            )
        )
        if restauracion_exacta:
            logger.warning(
                "Supersede del handoff %d: fallo CLASE B (restore byte-exacto verificado) — vuelve a '%s'",
                handoff_previo.handoff_id,
                estado_previo.value,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
            )
            await self._journal.transicionar_handoff(
                handoff_previo.handoff_id,
                desde=HandoffState.SUPERSEDING,
                hacia=estado_previo,
            )
            return

        logger.error(
            "Supersede del handoff %d: fallo CLASE C (sin restauración exacta demostrable) "
            "— cae a INDETERMINATE; el resume fallará cerrado",
            handoff_previo.handoff_id,
            extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
        )
        await self._journal.transicionar_handoff(
            handoff_previo.handoff_id,
            desde=HandoffState.SUPERSEDING,
            hacia=HandoffState.INDETERMINATE,
            expected_digest=None,
            expected_files=None,
            expected_bytes=None,
            observed_digest=observado.digest if observado is not None else None,
            observed_files=observado.files if observado is not None else None,
            observed_bytes=observado.bytes if observado is not None else None,
        )

    # ------------------------------------------------------------------
    # Caja negra de vuelo (T-26/T-28, ADR 0002) — espejo de xedit_service
    # ------------------------------------------------------------------

    async def _emit_action_manifest(
        self,
        *,
        tx_id: int,
        target_files: list[pathlib.Path],
        summary: str,
    ) -> None:
        """Construye y persiste el ActionManifest ANTES de mutar (T-26).

        Fail-closed: cualquier fallo del builder o del journal se convierte en
        :class:`_ActionManifestError` para que el caller aborte el pipeline sin
        mutar (la caja negra no es opcional cuando el journal está cableado).

        NOTA: el rollback de DynDOLOD es el move-aside de ``DirectoryRollback``
        (los ``Output/`` pesan GBs; snapshot copy-based sería carísimo), NO el
        snapshot manager — por eso el lock usa ``target_files=[]`` y el
        ``rollback_plan`` del manifiesto queda vacío por diseño (``snapshots=[]``).
        Un plan de rollback consciente del move-aside es follow-up.
        """
        from sky_claw.app.orchestrator.preview.action_manifest import build_action_manifest

        try:
            manifest = build_action_manifest(
                ritual_id=f"dyndolod-pipeline-{tx_id}",
                tool="DynDOLOD",
                tool_version=None,  # DynDOLOD no expone versión hoy (follow-up).
                target_files=[str(f) for f in target_files],
                snapshots=[],  # rollback = DirectoryRollback move-aside, no snapshots.
                summary=summary,
            )
            await self._journal.persist_action_manifest(
                manifest,
                agent_id="dyndolod-pipeline-service",
                transaction_id=tx_id,
            )
        except Exception as exc:  # noqa: BLE001 — boundary: cualquier fallo del journal/builder
            raise _ActionManifestError(str(exc)) from exc

    async def _emit_flight_report(self, tx_id: int) -> None:
        """Compone y persiste el FlightReport del Ritual terminado (T-28).

        Post-vuelo y best-effort: lee la caja negra desde el journal (el
        manifiesto persistido + el estado REAL de la TX) y la persiste. Un fallo
        se loguea y NO rompe un pipeline ya exitoso (misma disciplina que LOOT/xEdit).
        """
        from sky_claw.app.orchestrator.preview.flight_report import (
            compose_flight_report_from_journal,
        )

        try:
            report = await compose_flight_report_from_journal(self._journal, transaction_id=tx_id)
            await self._journal.persist_flight_report(
                report,
                agent_id="dyndolod-pipeline-service",
                transaction_id=tx_id,
            )
        except Exception:  # noqa: BLE001 — boundary best-effort del journal
            # Sin pipeline_stage a propósito (review Qodo, PR #464, "Sobreconteo de
            # señal"): este método SOLO se alcanza tras un pipeline YA exitoso (ver
            # el único call site, en `execute`, después del commit). Etiquetarlo con
            # la etapa 9 haría que un fallo de infraestructura de journaling —que no
            # implica que DynDOLOD haya fallado— se contara como un fallo real de la
            # etapa 9 en cualquier alerta que agrupe por ese campo, inflando la tasa
            # de fallos exactamente como "Duplicación de señal" ya advertía para
            # registros duplicados. `operation_type` propio en su lugar, para que
            # sea identificable sin mentir sobre su origen. `tx_id` sí aplica: sigue
            # siendo correlacionable con la TX y su rollback si lo hubiera.
            logger.error(
                "DynDOLOD: fallo al persistir el informe de vuelo de la TX %d (pipeline ya exitoso)",
                tx_id,
                exc_info=True,
                extra={"operation_type": "dyndolod_flight_report_persist_failed", "tx_id": tx_id},
            )

    async def _preservar_mod_de_texgen(
        self,
        dir_rollbacks: list[DirectoryRollback],
        objetivo: pathlib.Path,
        *,
        tx_id: int | None,
        handoff_action: HandoffPendingAction | None = None,
    ) -> pathlib.Path | None:
        """Confirma el move-aside de ``objetivo`` para que sobreviva al fallo (F1).

        ``commit()`` sella ESE protector: descarta su backup y deja su ``__aexit__``
        en no-op, así que el desenrollado del ``AsyncExitStack`` restaura todo lo
        demás y deja este directorio como quedó. Es deliberadamente quirúrgico —un
        solo destino, nunca el lote— porque el staging crudo tiene que seguir
        revirtiendo.

        Devuelve el path preservado, o ``None`` si el protector no estaba en el
        lote. ``None`` NO significa que el mod no exista: con
        ``create_snapshot=False`` nunca se apartó y sobrevive sin intervención. Lo
        que el path expresa es "esta corrida confirmó una mutación", que es lo que
        el journal necesita saber para no afirmar un rollback total.
        """
        for rollback in dir_rollbacks:
            if rollback.target == objetivo:
                # El log va ANTES del `commit()` cancelable (mismo criterio que los
                # handlers de `execute`): `commit()` sella el protector de forma
                # síncrona, así que en cuanto se invoca sobre un protector del lote
                # la preservación ya es un hecho. Loguear antes hace que la señal
                # sobreviva una CancelledError DURANTE el discard best-effort.
                logger.warning(
                    "DynDOLOD (stage 9): se PRESERVA '%s' pese al fallo — es la salida de TexGen "
                    "de esta corrida; pendiente: %s para poder continuar.",
                    objetivo,
                    _accion_humana_pendiente(handoff_action),
                    extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
                )
                await rollback.commit()
                return objetivo
        return None

    async def _cerrar_tx_tras_rollback(
        self,
        tx_id: int | None,
        dir_rollbacks: list[DirectoryRollback],
        *,
        journal_committed: bool,
        mutation_started: bool,
        mutation_coverage_complete: bool,
        contexto: str,
        preservado_para_deployment: pathlib.Path | None = None,
    ) -> bool:
        """Marca ROLLED_BACK sólo cuando todos los move-aside quedaron resueltos.

        Un ``DirectoryRollback`` registrado antes de completar ``__aenter__``
        también participa: ``rollback_completed=True`` cubre preflight sin mutación
        o undo confirmado; False conserva la TX PENDING y el backup visible para
        recovery manual. Una vez iniciado el runner, además se exige cobertura de
        TODAS las superficies mutables esperadas; una sola salida/staging sin
        protección fuerza PENDING. Una TX ya commiteada es un punto de no-retorno y
        nunca se re-marca por una cancelación post-run.
        """
        if journal_committed:
            return False
        # F1: un protector CONFIRMADO a propósito no es un rollback que falló, así
        # que no entra en la pregunta "¿se resolvió todo?" — su `rollback_completed`
        # quedó en False justamente porque NO revirtió, que es lo que se quería. Se
        # excluye del universo medido y se reporta aparte; mezclarlos convertía una
        # decisión deliberada en una alarma de inconsistencia.
        pendientes = [dr for dr in dir_rollbacks if dr.target != preservado_para_deployment]
        # No usar ``all([])`` como prueba: lista vacía sólo es honesta antes de
        # que el runner pueda mutar. Después de empezarlo, ausencia de protectores
        # observados es falta de cobertura, no rollback exitoso.
        rollbacks_resueltos = all(dr.rollback_completed for dr in pendientes) if pendientes else not mutation_started
        rolled_back = rollbacks_resueltos and (not mutation_started or mutation_coverage_complete)
        if tx_id is None:
            return rolled_back
        if preservado_para_deployment is not None:
            # #592.1: la TX queda PENDIENTE y `rolled_back` en False, que es la
            # verdad: hay una mutación viva en disco confirmada a propósito. El
            # retorno es un `False` LITERAL, no `rolled_back`: aunque el resto de
            # protectores haya cerrado bien y la cobertura esté completa
            # (`rolled_back=True`), una preservación deliberada y viva NO autoriza
            # marcar la TX como ROLLED_BACK — hacerlo dejaría journal y filesystem
            # contando historias distintas y disolvería el handoff que espera al
            # operador. Por eso tampoco cae en `mark_transaction_rolled_back`. El
            # registro la NOMBRA para que la TX pendiente se lea como handoff
            # esperando deployment y no como un rollback a medio hacer.
            logger.warning(
                "DynDOLOD (stage 9): TX %d queda PENDIENTE con una mutación PRESERVADA a propósito "
                "tras %s: '%s' contiene la salida de TexGen de esta corrida y espera que el operador "
                "la materialice en el Data. NO es un rollback incompleto.",
                tx_id,
                contexto,
                preservado_para_deployment,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
            )
            return False
        if not rolled_back:
            if mutation_started and not mutation_coverage_complete and rollbacks_resueltos:
                logger.warning(
                    "DynDOLOD (stage 9): cobertura de staging no demostrada tras %s (TX %d): "
                    "la TX queda PENDIENTE hasta aislar los targets crudos.",
                    contexto,
                    tx_id,
                    extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
                )
            else:
                logger.critical(
                    "DynDOLOD (stage 9): rollback INCOMPLETO tras %s (TX %d): la TX queda PENDIENTE; "
                    "revisar backups move-aside y targets no cubiertos manualmente.",
                    contexto,
                    tx_id,
                    extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
                )
            return False
        try:
            await self._journal.mark_transaction_rolled_back(tx_id)
        except Exception as journal_exc:  # noqa: BLE001 — boundary best-effort del journal
            logger.error(
                "DynDOLOD (stage 9): no se pudo marcar la TX %d como rolled back tras %s: %s",
                tx_id,
                contexto,
                journal_exc,
                exc_info=True,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
            )
        return True

    # ------------------------------------------------------------------
    # Pipeline principal
    # ------------------------------------------------------------------

    @_descarta_el_progreso_al_salir
    async def execute(
        self,
        preset: str = "Medium",
        run_texgen: bool = True,
        create_snapshot: bool = True,
        texgen_args: list[str] | None = None,
        dyndolod_args: list[str] | None = None,
        dry_run: bool = False,
        interaction_mode: str | ModoDeInteraccion = ModoDeInteraccion.ASISTIDO,
    ) -> dict[str, Any]:
        """Ejecuta el pipeline completo de generación de LODs.

        Flujo transaccional:
        1. Publicar evento ``pipeline.dyndolod.started``
        2. Adquirir lock + snapshot vía :class:`SnapshotTransactionLock`
        3. Comenzar transacción en journal
        4. Ejecutar TexGen (si ``run_texgen=True``) → DynDOLOD
        5. Validar salida de DynDOLOD
        6. Commit en journal y publicar evento ``pipeline.dyndolod.completed``

        Args:
            preset: Nivel de calidad (Low, Medium, High).
            run_texgen: Si True, ejecuta TexGen antes de DynDOLOD.
            create_snapshot: Si True, crea snapshot para rollback.
            texgen_args: Argumentos adicionales para TexGen.
            dyndolod_args: Argumentos adicionales para DynDOLOD.
            dry_run: Si True, NO ejecuta TexGen/DynDOLOD; devuelve una estimación
                plan-only (``status="dry_run_preview"`` + ``change_set``) sin
                lock, journal ni eventos. DynDOLOD es la etapa más cara (GBs,
                30+ min), por eso el preview nunca la ejecuta.
            interaction_mode: ``"asistido"`` (default histórico: el operador
                configura la GUI en la PC) o ``"desatendido"`` (#661: Sky-Claw
                opera la GUI por UIA tras una aprobación REMOTA de la
                configuración). Cualquier otro valor se rechaza sin tocar nada;
                no hay fallback entre modos.

        Returns:
            Diccionario con resultado del pipeline, o el preview plan-only
            cuando ``dry_run=True``.
        """
        # Validación de frontera ANTES de cualquier efecto: un modo que no está en
        # el contrato no se adivina (sería mutar una GUI sin pedirlo). El parseo
        # vive en un helper para no sumar un `except` a la familia congelada de
        # `execute` (`test_la_familia_de_handlers_de_execute_esta_congelada`).
        modo_de_interaccion = _modo_de_interaccion_o_none(interaction_mode)
        if modo_de_interaccion is None:
            detalle = (
                f"modo de interacción desconocido: {interaction_mode!r}; "
                f"valores admitidos: {[modo.value for modo in ModoDeInteraccion]}"
            )
            # Sin modo válido no hubo corrida: nadie tiene que operar una ventana.
            return {
                "success": False,
                "message": detalle,
                "errors": [detalle],
                "assisted": False,
                "interaction_mode": None,
            }

        if dry_run:
            return await self._preview(preset=preset, run_texgen=run_texgen)

        # Declarado ANTES del preflight (review Qodo, PR #464, "tx_id ausente"):
        # sin esto, `tx_id` ni siquiera existe todavía cuando el preflight bloquea
        # en rojo, así que ese registro no podía llevarlo. Con la variable ya en
        # scope (en `None`, honesto — no hay TX abierta antes del lock), TODO
        # registro de fallo del método puede incluir `tx_id` sin excepción: la
        # regla deja de tener un caso especial que documentar y verificar aparte.
        tx_id: int | None = None

        # P2.2: `workspace` y su lease viven en scope de TODO `execute` porque el
        # veto de los DirectoryRollback y los fences los consultan desde closures
        # definidos más abajo. Se toman del atributo UNA vez: el snapshot del
        # arranque es inmutable y no debe releerse a mitad de corrida (§28).
        workspace = self._workspace
        lease_de_workspace: OwnershipDeWorkspaceVivo | None = workspace.ownership if workspace is not None else None

        # H-11: el progreso es de UNA corrida, y ``lods_status`` se lo atribuye al trabajo ``en_curso``. El gestor marca
        # ``en_curso`` y llama a ``execute`` sin ningún ``await`` en medio, pero ``_publish_started`` (que también lo
        # descarta) llega recién DESPUÉS del preflight, que sí es un ``await``: si una corrida anterior no llegó a limpiar
        # su rastro, ahí se vería como progreso de esta. Se descarta ya, de forma síncrona. Va DESPUÉS del preview: un
        # ``dry_run`` es de solo lectura y no puede dejar sin muestra a una corrida que está en curso.
        self._progreso_actual = None
        # #997: la fase y el corte también son de UNA corrida (mismo razonamiento que el progreso, arriba).
        self._fase_actual = None
        self._corte_de_la_corrida = None

        # #997: el checklist del operador, ANTES de cualquier efecto (preflight, evento de inicio, runner, lock).
        # Es la AUTORIDAD: la GUI y el agente lo consultan antes de preguntar, pero cualquier camino que llegue acá
        # sin haberlo hecho también corta. Un ❌ es una falla segura o de seguridad y no tiene override (decisión del
        # propietario); los ⚠️ no frenan. El ``message`` sigue siendo técnico y la ``guia`` lleva el criollo.
        checklist = await self.verificar_checklist(run_texgen=run_texgen)
        if not checklist.listo:
            mensaje_del_checklist = checklist.mensaje_tecnico()
            logger.warning(
                "DynDOLOD (stage 9) no arranca, el checklist tiene bloqueantes: %s",
                mensaje_del_checklist,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
            )
            return _attach_preflight(
                {
                    "status": "error",
                    "success": False,
                    "reason": "ChecklistBloqueado",
                    "message": mensaje_del_checklist,
                    "errors": [mensaje_del_checklist],
                    "checklist": checklist.to_dict(),
                    "guia": checklist.guia(),
                },
                None,
                modo_de_interaccion,
            )

        # Preflight brutal ANTES de tocar nada (T-16c·3): un semáforo ROJO (p. ej.
        # el dir de salida sin permisos) cancela el run de 30+ min / GBs sin adquirir
        # el lock, abrir transacción, ni publicar el evento de inicio. Amarillo/verde
        # no bloquean; el reporte se surface al panel en todos los retornos.
        preflight = self._ensure_preflight()
        preflight_report: PreflightReport | None = None
        if preflight is not None:
            preflight_report = await preflight.run()
            if preflight_report.blocks_mutations:
                red = "; ".join(c.summary for c in preflight_report.checks if c.status.value == "red")
                logger.warning(
                    "DynDOLOD (stage 9) bloqueado por preflight en rojo: %s",
                    red,
                    extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
                )
                return _attach_preflight(
                    {
                        "status": "error",
                        "success": False,
                        "reason": "PreflightBlocked",
                        "message": f"Preflight en rojo, DynDOLOD cancelado: {red}",
                        "errors": [red],
                    },
                    preflight_report,
                    modo_de_interaccion,
                )

        start_time = time.monotonic()
        # Declarado acá —igual que `needs_deployment`— porque el handler de
        # cancelación lo lee y no puede depender de que la asignación dentro del
        # `try` haya llegado a existir. Con `journal_committed=True` siempre está
        # asignado; antes de eso puede ser None.
        result: DynDOLODPipelineResult | None = None
        # Firma de continuidad de cada log, tomada ANTES de cederle el control al
        # runner (justo antes de `run_full_pipeline`). Es lo que vuelve
        # DEMOSTRABLE la procedencia de `log_paths`: sin ella el evento sólo
        # podría afirmar "el archivo se tocó" —`mtime`—, no "estos bytes los
        # escribió esta corrida". Vacío = no se pudo firmar, y entonces NINGUNA
        # ruta se adjunta: omitir antes que atribuir evidencia ajena.
        firmas_de_log_previas: dict[str, _FirmaDeLog] = {}
        # Publicación terminal del ciclo: un único intento, con desenlace
        # observable. Ver `_EstadoDePublicacionTerminal`.
        estado_de_publicacion = _EstadoDePublicacionTerminal()
        # Rutas de log ATRIBUIDAS a esta corrida, capturadas BAJO LEASE en el
        # unwind del `AsyncExitStack` (ver `_capturar_rutas_de_log_bajo_lease`).
        # Los handlers leen esta evidencia; sondear desde ahí ya sería sin
        # autoridad exclusiva sobre el archivo.
        rutas_de_log_de_esta_corrida: tuple[str, ...] = ()
        # Un éxito no necesita atribuir logs —el contrato los reserva para un
        # fallo de herramienta—, así que el cierre no paga el digest de los
        # archivos. Se enciende justo antes del retorno exitoso.
        corrida_exitosa = False
        rolled_back = False
        journal_committed = False
        #: Los cierres con handoff confirman la salida ANTES de tocar el journal: desde ahí las herramientas terminaron,
        #: aunque la TX siga pendiente. Sólo lo lee el evento terminal de una cancelación.
        salida_firme = False
        mutation_started = False
        mutation_coverage_complete = False
        # M-7: rastrear los DirectoryRollback para reportar el resultado REAL del
        # rollback (dr.rollback_completed) en vez de hardcodear rolled_back=True.
        # El AsyncExitStack ejecuta los __aexit__ (restore) ANTES de que corran los
        # except handlers, así que el flag ya está seteado cuando se leen.
        dir_rollbacks: list[DirectoryRollback] = []
        # F1: se leen desde el `except` de error de dominio, que es por donde sale
        # el corte por visibilidad. Viven acá afuera por la misma razón que
        # `mutation_started`: el handler no puede depender de que una variable
        # asignada dentro del `try` haya llegado a existir.
        needs_deployment = False
        # #592.1: autoridad del path preservado — es el RETORNO real de
        # `_preservar_mod_de_texgen`, nunca una heurística de filesystem ("si existe
        # la carpeta ⇒ fue preservada"). Vive acá afuera por el mismo motivo que
        # `needs_deployment`: los handlers de dominio, cancelación y Exception lo
        # leen y no pueden depender de que una asignación dentro del `try` haya
        # llegado a existir. Una mutación preservada y viva mantiene la TX PENDIENTE
        # (`rolled_back=False`), no ROLLED_BACK.
        preservado_para_deployment: pathlib.Path | None = None
        # D2 (PR #493): estado durable del handoff leído por las ramas de éxito y
        # de fallo; asignado dentro del `try`, declarado acá por el mismo motivo
        # que `needs_deployment`.
        handoff_resume: DeploymentHandoff | None = None
        # #661: la interacción DESATENDIDA se aprueba ANTES del lock (ver el
        # bloque del gate de resume); ``None`` en modo asistido.
        interaccion_desatendida: InteraccionDeCorrida | None = None
        handoff_en_supersede: DeploymentHandoff | None = None
        # R-002B: un handoff INDETERMINATE previo NO transiciona antes a
        # SUPERSEDING (el CHECK del esquema lo rechaza: expected_* NULL). El old
        # permanece INDETERMINATE durante la regeneración y sólo el boundary de
        # reemplazo —éxito o needs_deployment— lo cierra a SUPERSEDED.
        handoff_previo_indeterminado: DeploymentHandoff | None = None
        texgen_packaging_intentado = False

        logger.info(
            "Iniciando pipeline DynDOLOD: preset=%s, texgen=%s, snapshot=%s",
            preset,
            run_texgen,
            create_snapshot,
        )

        # 1. Publicar evento de inicio
        await self._publish_started(preset=preset, run_texgen=run_texgen, modo=modo_de_interaccion)

        # 2. Inicializar runner
        try:
            runner = self._ensure_runner()
        except DynDOLODExecutionError as exc:
            logger.error(
                "DynDOLOD (stage 9): error inicializando el runner: %s",
                exc,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
            )
            duration = time.monotonic() - start_time
            await self._publicar_evento_terminal(
                estado=estado_de_publicacion,
                tx_id=tx_id,
                preset=preset,
                run_texgen=run_texgen,
                success=False,
                texgen_success=False,
                dyndolod_success=False,
                errors=(str(exc),),
                duration_seconds=duration,
                rolled_back=False,
            )
            return _attach_preflight(
                {
                    "success": False,
                    "message": str(exc),
                    "errors": [str(exc)],
                    "duration_seconds": duration,
                },
                preflight_report,
                modo_de_interaccion,
            )

        # P2.2 — coherencia workspace ↔ runner. Con un `WorkspaceResuelto`
        # inyectado, el ÚNICO layout admisible es el derivado de `workspace.root`:
        # un runner construido con otra raíz escribiría su `-o:` fuera del root
        # con ownership. El check cierra el side channel de `svc._runner = ...`
        # (test/rig) sin workspace o con layout divergente.
        if workspace is not None and not self._layout_del_runner_coincide(runner):
            msg = (
                f"El layout de salida del runner no coincide con el workspace inyectado "
                f"({workspace.root}): el root productivo sólo puede salir de workspace.root."
            )
            duration = time.monotonic() - start_time
            logger.error("DynDOLOD (stage 9): %s", msg, extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id})
            await self._publicar_evento_terminal(
                estado=estado_de_publicacion,
                tx_id=tx_id,
                preset=preset,
                run_texgen=run_texgen,
                success=False,
                texgen_success=False,
                dyndolod_success=False,
                errors=(msg,),
                duration_seconds=duration,
                rolled_back=False,
            )
            return _attach_preflight(
                {
                    "success": False,
                    "reason": "WorkspaceDivergente",
                    "message": msg,
                    "errors": [msg],
                    "duration_seconds": duration,
                },
                preflight_report,
                modo_de_interaccion,
            )

        # Rutas de config: fallar rápido ANTES del lock. Un fallo acá cuesta
        # segundos; el mismo fallo adentro cuesta un diálogo modal de la
        # herramienta y horas de timeout. Se chequea SOLO lo declarado: una ruta
        # no declarada la resuelve la herramienta por registro (frágil en el rig
        # con Documentos redirigida a OneDrive — por eso se declara).
        ruta_faltante = self._primera_ruta_de_config_faltante(runner)
        if ruta_faltante is not None:
            msg = f"Ruta declarada por la configuración de DynDOLOD no existe: {ruta_faltante}"
            duration = time.monotonic() - start_time
            logger.error("DynDOLOD (stage 9): %s", msg, extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id})
            await self._publicar_evento_terminal(
                estado=estado_de_publicacion,
                tx_id=tx_id,
                preset=preset,
                run_texgen=run_texgen,
                success=False,
                texgen_success=False,
                dyndolod_success=False,
                errors=(msg,),
                duration_seconds=duration,
                rolled_back=False,
            )
            return _attach_preflight(
                {
                    "success": False,
                    "message": msg,
                    "errors": [msg],
                    "duration_seconds": duration,
                },
                preflight_report,
                modo_de_interaccion,
            )

        # D2 (PR #493): el gate de perfil corre ANTES de cualquier mutación
        # (lock, manifiesto, move-aside) pero DESPUÉS de la inicialización del
        # runner: sin identidad de dueño no existe handoff resumible posible, y
        # el veredicto needs_deployment EXIGE uno — fallar acá (segundos) es la
        # única forma de sostener esa invariante sin terminar en el peor caso
        # de todas las ramas (artifact preservado sin registro durable).
        # ``getattr``: un objeto construido con ``__new__`` (tests de contrato)
        # sin el atributo es "perfil desconocido", que es la semántica del gate.
        if run_texgen and getattr(self, "_mo2_profile", None) is None:
            msg = (
                "No hay un perfil MO2 resoluble para crear el handoff durable de deployment. "
                "Sky-Claw no muta nada sin poder registrar la identidad del dueño del artifact."
            )
            logger.error(
                "DynDOLOD (stage 9): %s",
                msg,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
            )
            await self._publicar_evento_terminal(
                estado=estado_de_publicacion,
                tx_id=tx_id,
                preset=preset,
                run_texgen=run_texgen,
                success=False,
                texgen_success=False,
                dyndolod_success=False,
                errors=(msg,),
                duration_seconds=time.monotonic() - start_time,
                rolled_back=False,
            )
            return _attach_preflight(
                {
                    "success": False,
                    "reason": "PerfilDesconocido",
                    "message": msg,
                    "errors": [msg],
                },
                preflight_report,
                modo_de_interaccion,
            )

        # D2 (PR #493): la decisión de resume consulta el estado DURABLE del
        # handoff — nunca ``Path.exists`` del mod. Corre ANTES del lock para no
        # sostenerlo durante el digest del árbol (GBs).
        #
        # `started` YA se publicó y este bloque contiene el ÚNICO punto de
        # suspensión entre el evento de inicio y el `try` protegido de abajo: sin
        # este cinturón, una cancelación durante la consulta —shutdown, cancel del
        # operador— salía por el camino de la excepción SIN evento terminal, y el
        # consumidor del bus quedaba viendo "corriendo" para siempre. El
        # `except Exception` cierra el hermano simétrico: un fallo de la consulta
        # tampoco puede dejar el ciclo abierto. Los dos RE-LANZAN — la
        # observabilidad publica el cierre pero no cambia el veredicto de
        # `execute`, que sigue propagando exactamente lo mismo que antes.
        try:
            # #661 (review CodeRabbit, PR #740): la aprobación remota de la corrida
            # desatendida puede tardar hasta `aprobacion_timeout_segundos`. Va acá,
            # ANTES del lock y del move-aside: esa espera no puede retener el lock
            # de etapa 9 (la GUI quedaría bloqueada) ni dejar el juego sin los mods
            # de LOD previos, y un "no" no puede dejar una TX PENDING por una
            # corrida que nunca lanzó nada. Sólo lee; el snapshot del preset y el
            # re-hash siguen justo antes de cada spawn. Comparte el cinturón de
            # este `try`: una cancelación durante la espera cierra el ciclo de
            # eventos igual que una durante la consulta de resume.
            if modo_de_interaccion is ModoDeInteraccion.DESATENDIDO:
                preparada = await runner.preparar_interaccion_desatendida(
                    run_texgen=run_texgen, preset=preset, create_snapshot=create_snapshot
                )
                if isinstance(preparada, DynDOLODPipelineResult):
                    msg = "; ".join(preparada.errors) or "corte desatendido antes del lock"
                    duration = time.monotonic() - start_time
                    await self._publicar_evento_terminal(
                        estado=estado_de_publicacion,
                        tx_id=tx_id,
                        preset=preset,
                        run_texgen=run_texgen,
                        success=False,
                        texgen_success=False,
                        dyndolod_success=False,
                        errors=tuple(preparada.errors) or (msg,),
                        duration_seconds=duration,
                        rolled_back=False,
                    )
                    return _attach_preflight(
                        {
                            "success": False,
                            "message": msg,
                            "errors": list(preparada.errors) or [msg],
                            "duration_seconds": duration,
                        },
                        preflight_report,
                        modo_de_interaccion,
                    )
                interaccion_desatendida = preparada
            if not run_texgen:
                consulta = await self._consultar_resume(runner)
                if isinstance(consulta, _ResumeBloqueado):
                    logger.error(
                        "DynDOLOD (stage 9): resume bloqueado (%s): %s",
                        consulta.reason,
                        consulta.detail,
                        extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
                    )
                    duration = time.monotonic() - start_time
                    await self._publicar_evento_terminal(
                        estado=estado_de_publicacion,
                        tx_id=tx_id,
                        preset=preset,
                        run_texgen=run_texgen,
                        success=False,
                        texgen_success=False,
                        dyndolod_success=False,
                        errors=(consulta.detail,),
                        duration_seconds=duration,
                        rolled_back=False,
                    )
                    return _attach_preflight(
                        {
                            "success": False,
                            "reason": consulta.reason,
                            "message": consulta.detail,
                            "errors": [consulta.detail],
                            "duration_seconds": duration,
                        },
                        preflight_report,
                        modo_de_interaccion,
                    )
                handoff_resume = consulta
        except asyncio.CancelledError:
            await self._publicar_evento_terminal(
                estado=estado_de_publicacion,
                tx_id=tx_id,
                preset=preset,
                run_texgen=run_texgen,
                success=False,
                texgen_success=False,
                dyndolod_success=False,
                errors=("Pipeline cancelado antes de completarse.",),
                duration_seconds=time.monotonic() - start_time,
                rolled_back=False,
            )
            raise
        except Exception as exc:  # noqa: BLE001 — boundary: el gate de resume no puede dejar el ciclo abierto
            await self._publicar_evento_terminal(
                estado=estado_de_publicacion,
                tx_id=tx_id,
                preset=preset,
                run_texgen=run_texgen,
                success=False,
                texgen_success=False,
                dyndolod_success=False,
                errors=(str(exc),),
                duration_seconds=time.monotonic() - start_time,
                rolled_back=False,
            )
            raise

        # DD-1: Directorios regenerados a proteger con rollback move-aside.
        # El backend de snapshots es copy-based/solo-archivos y ``Output/`` puede
        # pesar varios GB; renombrar el dir aparte es O(1) y da rollback real
        # byte-a-byte (evita que un fallo deje texturas/meshes parciales). El
        # move-aside del dir subsume el ``.esp``, así que el lock transaccional ya
        # no snapshotea archivos (``target_files=[]``).
        mods_path = runner._config.mo2_mods_path
        rollback_dirs: list[pathlib.Path] = []
        if create_snapshot:
            rollback_dirs.append(mods_path / runner.DYNDOLLOD_MOD_NAME)
            if run_texgen:
                rollback_dirs.append(mods_path / runner.TEXGEN_MOD_NAME)
        #: Los mods de salida que esta corrida aparta. Tras el move-aside se recrean
        #: VACÍOS (ver ``_recrear_mod_de_salida_vacio``): el perfil los sigue
        #: habilitando y un mod habilitado sin carpeta rompe a todo lector del perfil.
        mods_de_salida: frozenset[pathlib.Path] = frozenset(rollback_dirs)

        # B (review de #493): el staging CRUDO de cada herramienta también entra
        # al move-aside, y esta línea es lo que hace que el árbol pertenezca a ESTA
        # corrida en vez de sólo haber cambiado durante ella.
        #
        # El ANTIGUO gate de frescura del runner era un predicado ∃ —"algo se
        # escribió"— y nunca pudo ser ∀: con un ``old.dds`` de la corrida anterior
        # y un ``new.dds`` de ésta, la firma agregada del árbol cambiaba igual, el
        # gate pasaba, y el empaquetado copiaba los DOS al mod. PR-2 sustituyó esa
        # atribución con el born-empty del root completo —apartar el staging antes
        # de lanzar lo vuelve vacío por construcción— y PR-3 retiró la comparación
        # pre/post, ya redundante: "lo que hay adentro" y "lo que esta corrida
        # generó" son el mismo conjunto.
        #
        # **P2.2: se aparta el root COMPLETO de la herramienta, no su
        # subdirectorio de artefacto.** Con `-o:` exclusivo por herramienta, TODO
        # lo que hay bajo ese root pertenece a la corrida anterior de esa
        # herramienta; el move-aside del root entero es lo que hace born-empty al
        # ACTIVE TARGET (spec §10) y subsume el `root/textures` del modelo viejo.
        # El DynDOLOD root entra SIEMPRE (born-empty antes de su spawn, también
        # con `run_texgen=False`); el TexGen root sólo cuando la etapa corre, para
        # que `run_texgen=False` lo deje byte-exacto. La familia nunca se mueve.
        #
        # **No cuelga de ``create_snapshot``, y la asimetría es deliberada.** Los
        # otros destinos son comodidad de rollback: el operador puede renunciar a
        # ellos. Éste no protege nada — establece la precondición de que el
        # staging sea de la corrida, que es una propiedad del resultado y no una
        # preferencia. Un `create_snapshot=False` que reintrodujera el árbol
        # heredado devolvería el mismo mod contaminado por otra puerta.
        #
        # El backup de move-aside queda de HERMANO del root, colgando de la
        # familia (namespace ya declarado no empaquetable), así que su residuo es
        # inerte para el packaging. Su barrido tras una muerte dura lo declara
        # ``rollback_reconciler.construir_productores_de_move_aside`` (P2.3
        # extiende el recovery de arranque a los roots externos; mergeado en
        # #580, squash `1801a1ba`).
        layout = runner._config.output_layout
        roots_de_herramienta: list[pathlib.Path] = []
        if layout is not None:
            if run_texgen:
                roots_de_herramienta.append(layout.texgen_root)
            roots_de_herramienta.append(layout.dyndolod_root)
            rollback_dirs.extend(roots_de_herramienta)

        # T-26: los paths que el ritual reescribe (independiente del snapshot) —
        # el files_touched del ActionManifest. Incluye los mods de salida
        # empaquetados Y el staging crudo (DynDOLOD_Output/textures) que la
        # herramienta escribe antes de empaquetar, bajo la raíz MO2 y el dir del
        # exe (review Codex #312): son mutaciones persistentes que el operador
        # puede necesitar auditar/limpiar tras un run fallido.
        manifest_targets: list[pathlib.Path] = [mods_path / DynDOLODRunner.DYNDOLLOD_MOD_NAME]
        if run_texgen:
            manifest_targets.append(mods_path / DynDOLODRunner.TEXGEN_MOD_NAME)
        # Staging crudo bajo los subroots exclusivos del layout (-o:): cada
        # herramienta escribe sólo en el suyo. Ya no se enumeran raíces ajenas
        # (mo2/exe/cwd) ni la raíz compartida legacy.
        if layout is not None:
            manifest_targets += [
                layout.dyndolod_root,
                layout.dyndolod_root / DynDOLODRunner.DYNDOLLOD_OUTPUT_NAME,
            ]
            if run_texgen:
                manifest_targets += [
                    layout.texgen_root,
                    layout.texgen_root / DynDOLODRunner.TEXGEN_OUTPUT_NAME,
                ]

        # Cobertura honesta: DynDOLOD/TexGen también escriben staging crudo. Esas
        # ubicaciones pueden ser compartidas y todavía no están bajo move-aside;
        # no se amplía el rollback sin evidencia de propiedad exclusiva. Por tanto,
        # una vez que el runner empieza, no hay rollback TOTAL demostrable aunque
        # los outputs administrados sí vuelvan byte-a-byte.
        mutation_coverage_complete = False

        # 3. Ejecutar bajo lock transaccional + rollback de directorios.
        # AsyncExitStack: el lock se adquiere primero y se libera último; los
        # DirectoryRollback se restauran ANTES de soltar el lock.
        #
        # P0.2 (ADR 0011): ANTES de todo eso va la coordinación cross-process de
        # etapa 9, cuando está cableada. Es el primer eslabón del orden fijo
        # (`dyndolod_workspace.ORDEN_DE_ADQUISICION`) y se suelta último, así que
        # ningún move-aside puede empezar mientras otro proceso tiene el ritual.
        # El `tx_lock` de abajo NO la sustituye: vive en el `locks.db` de
        # `.skyclaw_backups/`, que es relativo al cwd — dos instancias lanzadas
        # desde directorios distintos abren dos bases y no se excluyen.
        try:
            async with contextlib.AsyncExitStack() as tx_stack:
                # Ligado a variable —igual que `tx_lock`— porque el lock que se
                # tira es un lock que no defiende nada: sostiene una lease REAL,
                # con heartbeat y `lease_lost`, y es la ÚNICA que excluye a otra
                # instancia lanzada desde otro `cwd`. Si esa lease se pierde, el
                # veto de rollback y los fences de abajo tienen que verlo: son
                # los mismos hazards que `tx_lock` ya cubre, sobre la lease que
                # cubre MÁS. Descartarla dejaba media exclusión — el defecto
                # hermano de este repo, con las dos mitades en la misma función.
                ritual_de_etapa9: SnapshotTransactionLock | None = None
                if self._stage9_coordination is not None:
                    ritual_de_etapa9 = await tx_stack.enter_async_context(
                        self._stage9_coordination.sostener_ritual(
                            agent_id="dyndolod-pipeline-service",
                            metadata={"preset": preset, "run_texgen": run_texgen},
                        )
                    )
                # Ligado a variable para consultar su ``lease_lost`` desde el veto de
                # los DirectoryRollback de más abajo (review Codex #399).
                tx_lock = SnapshotTransactionLock(
                    lock_manager=self._lock_manager,
                    snapshot_manager=self._snapshot_manager,
                    resource_id="dyndolod-pipeline",
                    agent_id="dyndolod-pipeline-service",
                    target_files=[],
                    metadata={"preset": preset, "run_texgen": run_texgen},
                )
                await tx_stack.enter_async_context(tx_lock)

                async def _capturar_rutas_de_log_bajo_lease() -> None:
                    """Atribuye los logs de ESTA corrida MIENTRAS la lease sigue viva.

                    Corre en el unwind del ``AsyncExitStack``: después de que los
                    ``DirectoryRollback`` restauraron sus targets y ANTES de que se
                    suelten ``tx_lock`` y el ritual de etapa 9 — o sea con autoridad
                    exclusiva todavía en mano. Ésa es la diferencia con sondear desde
                    el handler: ahí el unwind ya soltó las leases, otra corrida puede
                    haber adquirido el ritual y apendado al MISMO archivo, y la firma
                    de continuidad seguiría coincidiendo (el prefijo viejo intacto,
                    el archivo más grande) ⇒ esta corrida publicaría una ruta AJENA
                    como propia. La firma demuestra el append, no quién lo hizo.

                    Best-effort por contrato: ``_rutas_de_log_de_esta_corrida``
                    devuelve ``()`` ante cualquier fallo de filesystem. Un
                    ``CancelledError`` sí sube —cancelar no es un fallo de sondeo—,
                    y en el unwind gana la cancelación, que es el desenlace correcto
                    de una task cancelada. El hilo de hashing que quede vivo tras
                    cancelar es de SOLO LECTURA: no toca leases, ownership ni
                    lifecycle.
                    """
                    nonlocal rutas_de_log_de_esta_corrida
                    if corrida_exitosa:
                        return
                    rutas_de_log_de_esta_corrida = await self._rutas_de_log_de_esta_corrida(
                        runner, run_texgen=run_texgen, firmas_previas=firmas_de_log_previas
                    )

                tx_stack.push_async_callback(_capturar_rutas_de_log_bajo_lease)

                def _conserva_las_leases() -> bool:
                    """¿Siguen vivas TODAS las leases que sostienen esta corrida?

                    Enunciado sobre el conjunto y no sobre `tx_lock`: cualquier
                    lease perdida significa que otro dueño puede estar mutando
                    los mismos outputs, y restaurar el move-aside encima borraría
                    su salida. Un lock nuevo que se sume a la corrida se suma acá
                    o no protege nada. La lease de ownership vivo (P2.0) es la
                    que excluye cross-process del root EXCLUSIVO: si se pierde,
                    este proceso tampoco tiene derecho a restaurarlo.
                    """
                    return (
                        not tx_lock.lease_lost
                        and (ritual_de_etapa9 is None or not ritual_de_etapa9.lease_lost)
                        and (lease_de_workspace is None or not lease_de_workspace.lease_lost)
                    )

                async def _fencear_ownership() -> None:
                    """Reconfirma contra la DB la propiedad de TODAS las leases.

                    Mismo argumento que el veto: fencear sólo `tx_lock` deja
                    firmando provenance a un proceso que ya perdió la exclusión
                    cross-process, que es la que impide que otra instancia esté
                    regenerando el mismo artifact mientras se lo lee. La lease del
                    workspace se fencea por `WorkspaceResuelto.assert_owned()`
                    (falla si el snapshot no conserva ownership, no sólo si la
                    lease expiró), que es la misma puerta que usan spawn y
                    packaging.
                    """
                    await tx_lock.assert_owned()
                    if ritual_de_etapa9 is not None:
                        await ritual_de_etapa9.assert_owned()
                    if workspace is not None:
                        await workspace.assert_owned()

                # Comenzar transacción en journal DENTRO del lock.
                tx_id = await self._journal.begin_transaction(
                    description=f"DynDOLOD pipeline (preset={preset}, texgen={run_texgen})",
                    agent_id="dyndolod-pipeline-service",
                )

                # T-26 (ADR 0002): la caja negra ANTES de la primera mutación de
                # FS — se persiste el manifiesto ANTES del move-aside de los
                # DirectoryRollback (review Codex #312): si el proceso muere en el
                # gap, el journal ya tiene el manifiesto de la mutación. Fail-closed:
                # si no se puede emitir, se lanza y el pipeline NO corre (ningún
                # move-aside ocurrió todavía; espejo de xedit_service).
                await self._emit_action_manifest(
                    tx_id=tx_id,
                    target_files=manifest_targets,
                    summary=f"Generar LODs (preset={preset}, texgen={run_texgen}) → {len(manifest_targets)} mod(s).",
                )

                # D2 (PR #493): una regeneración con handoff activo lo marca
                # SUPERSEDING ANTES de la primera mutación de FS. Si la
                # transición no se puede hacer (estado concurrente), se aborta
                # sin mutar — nunca dos generaciones sobre el mismo owner.
                #
                # R-002B: la EXCEPCIÓN es INDETERMINATE — su expected_* NULL
                # viola el CHECK del esquema fuera de 'indeterminate', así que
                # la transición previa levantaba JournalTransactionError y
                # dejaba el estado activo sin salida. El old PERMANECE
                # INDETERMINATE durante la corrida; si ésta produce y empaqueta
                # un artifact autorizado, el boundary de reemplazo lo supersede
                # (INDETERMINATE → SUPERSEDED + INSERT del nuevo). La identidad
                # nueva sale EXCLUSIVAMENTE del artifact generado, nunca de
                # ``observed_*`` del old.
                if run_texgen:
                    clave_artifact = clave_de_artifact(mods_path / DynDOLODRunner.TEXGEN_MOD_NAME)
                    activo = await self._journal.consultar_handoff_activo(clave_artifact)
                    if activo is not None and activo.state is HandoffState.INDETERMINATE:
                        handoff_previo_indeterminado = activo
                    elif activo is not None:
                        ok = await self._journal.transicionar_handoff(
                            activo.handoff_id,
                            desde=activo.state,
                            hacia=HandoffState.SUPERSEDING,
                        )
                        if not ok:
                            raise DynDOLODExecutionError(
                                f"El handoff activo {activo.handoff_id} cambió de estado y no se pudo "
                                "marcar SUPERSEDING: no se muta nada sin ownership resuelto."
                            )
                        handoff_en_supersede = activo

                # #655/H2: resolución durable per-artifact de la restauración del
                # ``TexGen Output``. Se registra en el stack (orden LIFO) DESPUÉS
                # del lock y ANTES de los DirectoryRollback, así que corre en el
                # unwind DESPUÉS de cada ``__aexit__`` de los protectores
                # (``rollback_completed`` ya refleja el restore REAL) y ANTES de
                # soltar ``tx_lock``/ritual/workspace (las leases siguen VIGENTES):
                # no existe la ventana en la que otro actor con la misma lease
                # pueda re-mutar el artifact entre "restore probado" y
                # "resolución persistida". La TX global NO se toca (permanece
                # PENDING mientras ``mutation_coverage_complete`` no se demuestre:
                # Logs/INI/temp del ejecutable no están inventariados); sólo se
                # resuelve la pareja ``(tx_id, TexGen Output)``, y únicamente con
                # la prueba de que EL protector de ese artifact confirmó
                # restauración byte-exact bajo lease intacta y sin preservación
                # deliberada. Fail-closed: cualquier anomalía (sin move-aside —
                # ``create_snapshot=False``/``run_texgen=False``—, restore no
                # confirmado, lease perdida, journal roto) deja la evidencia
                # VIVA, que es la dirección segura: en el peor caso el resume
                # bloquea igual que antes, jamás al revés.
                async def _sellar_restauracion_de_texgen() -> None:
                    if tx_id is None or journal_committed or not mutation_started:
                        # Sin TX, pipeline ya exitoso, o mutación nunca
                        # iniciada: nada que afirmar.
                        return
                    if preservado_para_deployment is not None:
                        # Preservación deliberada es evidencia VIVA: el artifact
                        # no se restauró (se confirmó a propósito); jamás se
                        # marca RESTORED.
                        return
                    try:
                        if not _conserva_las_leases():
                            # La lease murió entre el restore y la persistencia:
                            # otro dueño pudo re-mutar; no se afirma nada.
                            return
                    except Exception:  # noqa: BLE001 — veto fallido = restore fallido
                        # (mismo criterio fail-closed de ``_veto_permite_restaurar``).
                        return
                    objetivo_texgen = mods_path / DynDOLODRunner.TEXGEN_MOD_NAME
                    protector = next(
                        (dr for dr in dir_rollbacks if dr.target == objetivo_texgen),
                        None,
                    )
                    if protector is None or not protector.rollback_completed:
                        # Sin move-aside de este artifact (el operador renunció al
                        # snapshot del mod) o sin restore CONFIRMADO: no se
                        # fabrica resolución.
                        return
                    try:
                        await self._journal.registrar_resolucion_de_restauracion_de_artifact(
                            transaction_id=tx_id,
                            artifact_path=str(protector.target),
                        )
                    except Exception as journal_exc:  # noqa: BLE001 — boundary del journal
                        logger.critical(
                            "DynDOLOD (stage 9): no se pudo registrar la resolución durable de la "
                            "restauración de '%s' (TX %d): %s — la evidencia queda VIVA (fail-closed).",
                            objetivo_texgen,
                            tx_id,
                            journal_exc,
                            extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
                        )
                    else:
                        logger.info(
                            "DynDOLOD (stage 9): '%s' restaurado byte-exact bajo lease intacta: "
                            "evidencia (TX %d, artifact) resuelta como restored_byte_exact. La TX global "
                            "sigue PENDING (Logs/INI/temp no inventariados por el rollback).",
                            objetivo_texgen.name,
                            tx_id,
                            extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
                        )

                tx_stack.push_async_callback(_sellar_restauracion_de_texgen)

                # Move-aside de los outputs regenerados (primera mutación de FS).
                # El veto de lease alinea este context con el lock que lo envuelve:
                # el lock saltea su rollback tras perder la lease para no pisar a un
                # dueño concurrente, pero los DirectoryRollback salen ANTES que él y
                # sin el veto restaurarían igual, borrando la salida del nuevo dueño
                # (review Codex #399 sobre el hermano Pandora — mismo agujero acá).
                #
                # P2.2 — FENCE de ownership + contención física ANTES del
                # move-aside: la primera mutación del root exclusivo no puede
                # empezar con la lease del workspace perdida (el registro pudo
                # transicionar a otro root) ni con un ancestro reemplazado por un
                # junction después del boot (el rename aterrizaría afuera).
                await self._fence_de_roots_de_la_corrida(roots_de_herramienta)
                mods_recreados_vacios: list[pathlib.Path] = []
                for output_dir in rollback_dirs:
                    dr = DirectoryRollback(output_dir, should_rollback=_conserva_las_leases)
                    dir_rollbacks.append(dr)
                    await tx_stack.enter_async_context(dr)
                    # R0 brokered 1 (rig real, 2026-11-22): el move-aside dejaba el mod
                    # AUSENTE mientras el perfil lo seguía habilitando, y la atestación
                    # del spawn brokered falló cerrada antes de lanzar TexGen («el mod
                    # habilitado 'TexGen Output' no existe»). Se recrea vacío acá, en
                    # el mismo paso que lo apartó, para que ningún lector del perfil
                    # —atestación, efectividad del handoff, el propio MO2— vea un
                    # perfil incoherente. Sólo si hubo move-aside: en la primera
                    # corrida no hay mod previo y el comportamiento no cambia.
                    if output_dir in mods_de_salida and dr.backup is not None:
                        # Hasta terminal: una cancelación no puede soltar las leases
                        # con el `mkdir` en vuelo (review Codex P1, PR #993).
                        await mutar_hasta_terminal(_recrear_mod_de_salida_vacio, output_dir)
                        mods_recreados_vacios.append(output_dir)

                # P2.2 — BORN-EMPTY por herramienta: tras el move-aside, cada
                # root de herramienta se recrea y se verifica VACÍO antes del
                # spawn de su binario. Si cualquiera falla (enlace, no-dir,
                # residuo inesperado) NO se lanza: el unwind del tx_stack
                # restaura los backups y la TX queda PENDING. El guard físico se
                # revalida acá porque el move-aside acaba de cambiar el árbol.
                if roots_de_herramienta:
                    await self._fence_de_roots_de_la_corrida(roots_de_herramienta)
                    workspace_root = self._workspace.root if self._workspace is not None else None
                    for herramienta_root in roots_de_herramienta:
                        await asyncio.to_thread(
                            _preparar_root_vacio,
                            herramienta_root,
                            workspace_root=workspace_root,
                        )

                # Ejecutar pipeline.
                #
                # `correlacion_de_transaccion` liga los registros de fallo del
                # RUNNER a esta transacción (SOP §5 regla 5). El runner no conoce
                # el journal —`tx_id` es un concepto de esta capa— pero sí ve el
                # exit code y la causa técnica que los handlers de abajo nunca
                # reconstruyen, así que emite `pipeline_stage` él mismo. Con las
                # dos capas etiquetando, `COUNT(*)` cuenta filas y no incidentes:
                # la métrica pasa a ser `COUNT(DISTINCT tx_id) WHERE
                # pipeline_stage=9`, y sin este `with` ese DISTINCT no existiría.
                #
                # Envuelve TODA la interacción con el runner (pipeline +
                # validación de salida), no solo el pipeline: los registros de
                # `validate_dyndolod_output` están exentos de la etapa pero
                # llevan `tx_id` igual, que es lo que permite unirlos al incidente
                # cuando la corrida termina fallando por otra razón.
                mutation_started = True
                with correlacion_de_transaccion(tx_id):
                    # El gate de handoff (PR-586D) recibe la autoridad durable
                    # cuando la hay: el perfil dueño (identity del owner) y la
                    # identidad (digest/files/bytes) del handoff resumido. El
                    # runner la re-verifica cerca del spawn —la consulta de
                    # `_consultar_resume` corre ANTES del lock y no sostiene el
                    # lease durante el digest— cerrando la ventana TOCTOU entre
                    # aprobación y uso. ``None`` = primera corrida / legacy: la
                    # identidad se apoya en el staging born-empty de esta corrida.
                    authorized_identity = (
                        TreeDigest(
                            handoff_resume.expected_digest,
                            handoff_resume.expected_files,
                            handoff_resume.expected_bytes,
                        )
                        if handoff_resume is not None
                        and handoff_resume.expected_digest is not None
                        and handoff_resume.expected_files is not None
                        and handoff_resume.expected_bytes is not None
                        else None
                    )
                    # Frontera causal de esta corrida: se firman los logs ANTES de
                    # cederle el control al runner. El runner vuelve a firmar antes
                    # de cada spawn, pero para SU post-check; ésta es la firma del
                    # servicio, la que después decide qué rutas son de esta corrida.
                    firmas_de_log_previas = await self._firmar_logs_previos(runner, run_texgen=run_texgen)
                    with mods_recreados_vacios_en_la_corrida(mods_recreados_vacios):
                        result = await runner.run_full_pipeline(
                            run_texgen=run_texgen,
                            preset=preset,
                            texgen_args=texgen_args,
                            dyndolod_args=dyndolod_args,
                            expected_profile=self._mo2_profile,
                            authorized_identity=authorized_identity,
                            # #592 finding 2: la sustitución del mod previo dentro del
                            # packaging es un `DirectoryRollback` MÁS, así que aplica
                            # el mismo veto que los de acá arriba. Cablearlo es la
                            # mitad que evita el defecto hermano: sin esto, el rollback
                            # interno restauraría su backup sobre la salida de un dueño
                            # concurrente cuando la lease ya se perdió — el hallazgo de
                            # Codex #399, reintroducido en una superficie nueva.
                            veto_de_rollback=_conserva_las_leases,
                            modo_de_interaccion=modo_de_interaccion,
                            interaccion=interaccion_desatendida,
                        )

                    # Validar salida de DynDOLOD si fue exitoso
                    if result.success:
                        if result.dyndolod_result is None:
                            # U-06 (review Qodo): la otra mitad del guard encadenado. Hoy
                            # ``run_full_pipeline`` computa ``success`` exigiendo
                            # ``dyndolod_result is not None``, así que este estado NO es
                            # alcanzable — pero el tipo lo permite y el criterio del repo
                            # (U-11) es no reportar éxito sobre un estado indeterminado
                            # solo porque "no debería pasar".
                            # No se loguea acá: el `raise` lo hace `except (DynDOLODExecutionError,
                            # DynDOLODTimeoutError)` más abajo, que preserva `msg` vía `str(exc)`
                            # y agrega `pipeline_stage`/`tx_id`. Loguear también acá duplicaba el
                            # mismo incidente 2-3 veces sin id de correlación (review Qodo, PR #464,
                            # "Duplicación de señal") — una alerta contando por `pipeline_stage=9`
                            # sobrecontaba la tasa de fallos real.
                            msg = "DynDOLOD reportó éxito sin resultado de ejecución"
                            raise DynDOLODExecutionError(msg)

                        output_path = result.dyndolod_result.output_path
                        if output_path is None:
                            # U-06: ``_find_dyndolod_output`` devuelve None cuando no
                            # encuentra el output en ninguna ubicación candidata. Este
                            # guard estaba encadenado al ``if``, así que un exit 0 sin
                            # path SALTEABA la validación y commiteaba el journal como
                            # éxito: falso verde por exit-code sobre un estado donde no
                            # se sabe si DynDOLOD escribió algo.
                            msg = "DynDOLOD no dejó un directorio de salida localizable"
                            raise DynDOLODExecutionError(msg)  # el handler loguea, ver guard anterior

                        is_valid = await runner.validate_dyndolod_output(output_path)
                        if not is_valid:
                            msg = "DynDOLOD output validation failed"
                            raise DynDOLODExecutionError(msg)  # el handler loguea, ver guard anterior

                if not result.success:
                    texgen_packaging_intentado = result.texgen_packaging_attempted
                    # F1 (review de #493): el corte por visibilidad deja un mod de
                    # TexGen empaquetado y VALIDADO que es exactamente lo que el
                    # operador tiene que materializar para poder seguir. Revertirlo
                    # junto con el resto borraba ese artefacto, y como el mensaje de
                    # error le pide precisamente desplegarlo, el reintento
                    # regeneraba lo mismo para volver a fallar: un callejón sin
                    # salida en el default de la GUI (`create_snapshot=True`).
                    #
                    # Se confirma UN move-aside, no el lote: el staging crudo
                    # (`output_root/textures`) sigue revirtiendo, porque su
                    # move-aside no es comodidad de rollback sino la precondición
                    # de B — que el árbol nazca vacío y su contenido sea el de la
                    # corrida. Preservarlo reintroduciría el mod contaminado.
                    #
                    # Con `create_snapshot=False` el mod nunca entró al lote y
                    # sobrevive solo; el bucle no encuentra nada y no hay caso
                    # especial que escribir.
                    if result.needs_deployment:
                        # #592.1: conservar el path que confirma la mutación viva.
                        # El retorno es la ÚNICA autoridad de que esta corrida
                        # preservó algo (None con `create_snapshot=False`, donde el
                        # mod nunca entró al lote). Los cierres transaccionales
                        # posteriores lo leen para no contar el move-aside
                        # deliberado como rollback no resuelto.
                        objetivo_preservacion = mods_path / runner.TEXGEN_MOD_NAME
                        try:
                            preservado_para_deployment = await self._preservar_mod_de_texgen(
                                dir_rollbacks,
                                objetivo_preservacion,
                                tx_id=tx_id,
                                handoff_action=result.handoff_action,
                            )
                        except asyncio.CancelledError:
                            # #592.1 (ventana de cancelación): `commit()` SELLA el
                            # protector de forma síncrona —antes de su primer await
                            # en `_commit_directory_rollbacks`—, así que el move-aside
                            # ya quedó preservado. `_preservar_mod_de_texgen` tiene un
                            # ÚNICO await (ese `commit()`, alcanzado sólo tras matchear
                            # el protector en el lote), de modo que una CancelledError
                            # propagada desde el método implica preservación consumada;
                            # su `return` se perdió por la cancelación. Registrar el
                            # path para que el cierre transaccional lo clasifique como
                            # PRESERVADA/PENDIENTE y no como "rollback INCOMPLETO"; la
                            # cancelación sigue propagándose intacta al handler.
                            preservado_para_deployment = objetivo_preservacion
                            raise
                        needs_deployment = True
                    if result.needs_deployment and run_texgen:
                        # POST_RELEASE_ARTIFACT_PROVENANCE_RACE (PR #503): la
                        # certificación durable —digest del artifact, handoff y
                        # sellado de evidencia— ocurre AQUÍ, todavía DENTRO del
                        # lease. El mod ya fue confirmado arriba (commit() ⇒
                        # inmune al unwind), así que los bytes que certifica
                        # son exactamente los de ESTA corrida aunque una
                        # generación posterior adquiera el lease después del
                        # release. El handler externo sólo responde.
                        mod_texgen_cert = mods_path / runner.TEXGEN_MOD_NAME
                        mod_textures_cert = mod_texgen_cert / runner.TEXGEN_OUTPUT_NAME
                        handoff_preservacion: int | None = None
                        cert_error: Exception | None = None
                        try:
                            # FENCING #1 (pre-read): ownership REAL contra la
                            # fila de locks, no el espejo en memoria —
                            # _RENEW_SQL matchea resource_id+agent_id+expiración
                            # SIN token de adquisición y el agent_id del servicio
                            # es constante, así que un proceso zombie con TTL
                            # vencido puede RENOVAR CON ÉXITO la fila
                            # re-adquirida por un hermano sin que el flag
                            # lease_lost flippee jamás (hazard documentado en
                            # locks.py). assert_owned() compara el token
                            # acquired_at contra la DB fresca.
                            await _fencear_ownership()
                            digest_final = await asyncio.to_thread(digest_arbol, mod_textures_cert)
                            # FENCING #2 (post-read, pre-durable-write): el
                            # digest corre en worker thread y puede tardar; el
                            # TTL puede vencer y la generación siguiente
                            # ADQUIRIR Y MUTAR el artifact mientras leíamos sus
                            # bytes. Sin este segundo fence firmaríamos un
                            # handoff cuyo expected_digest describe bytes ajenos
                            # (provenance falsa). Lo más cerca posible del
                            # boundary durable.
                            await _fencear_ownership()
                            game_key, mods_root_key, data_key = self._keys_de_identidad(runner)
                            registro = DeploymentHandoff(
                                handoff_id=0,
                                source_tx_id=tx_id,
                                state=HandoffState.AWAITING_DEPLOYMENT,
                                artifact_path=clave_de_artifact(mod_texgen_cert),
                                game_key=game_key,
                                mods_root_key=mods_root_key,
                                data_key=data_key,
                                expected_profile=self._mo2_profile or "desconocido",
                                expected_digest=digest_final.digest,
                                expected_files=digest_final.files,
                                expected_bytes=digest_final.bytes,
                                observed_digest=None,
                                observed_files=None,
                                observed_bytes=None,
                                created_at="",
                                updated_at="",
                                completed_at=None,
                                superseded_at=None,
                                superseded_by=None,
                            )
                            handoff_preservacion = await self._journal.crear_handoff_de_deployment(
                                tx_id,
                                descripcion=(
                                    # PR-586D: la acción pendiente se nombra, y el
                                    # literal del mod sale de la constante canónica
                                    # (ancla F-007: el literal vive sólo ahí).
                                    "TexGen generado y empaquetado; esperando deployment del perfil: "
                                    f"habilitar '{runner.TEXGEN_MOD_NAME}' en MO2 (DynDOLOD pendiente)"
                                    if result.handoff_action == "profile_enablement"
                                    else "TexGen generado y empaquetado; esperando deployment en el Data "
                                    "(DynDOLOD pendiente)"
                                ),
                                registro=registro,
                                # R-002B: también el INDETERMINATE previo se cierra acá
                                # (→ SUPERSEDED) — sin esto, el old activo rechazaba el
                                # INSERT del nuevo por el índice único de ownership.
                                viejo=handoff_en_supersede or handoff_previo_indeterminado,
                            )
                        except (OSError, JournalTransactionError, LockLeaseLostError) as e:
                            # F-02: fallo de certificación (digest, SQLite o
                            # fencing) ⇒ NO es needs_deployment. El artifact
                            # vive preservado pero NADIE lo autorizó: firmar
                            # AWAITING_DEPLOYMENT aquí haría que la GUI ofreciera
                            # Resume/“Continuar DynDOLOD” sobre identidad no
                            # certificada. Se degrada a fallo recuperable: TX1
                            # PENDING y el reconciler de arranque la degrada a
                            # INDETERMINATE (evidencia: TX que nombra el mod +
                            # mod vivo). LockLeaseLostError se mapea acá
                            # deliberadamente para no perder la señal en el
                            # handler genérico.
                            cert_error = e
                            logger.critical(
                                "DynDOLOD (stage 9): '%s' quedó PRESERVADA a propósito pero la "
                                "certificación bajo lease FALLÓ (%s): sin handoff durable — TX queda "
                                "para el reconciler de arranque.",
                                mod_texgen_cert,
                                e,
                                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
                            )
                        if handoff_preservacion is not None:
                            rolled_back = False
                            logger.warning(
                                "DynDOLOD (stage 9): '%s' queda PRESERVADA a propósito y CERTIFICADA "
                                "bajo lease — TX %d COMMITTED con handoff %d AWAITING_DEPLOYMENT. "
                                "Pendiente: %s para poder continuar.",
                                mod_texgen_cert,
                                tx_id,
                                handoff_preservacion,
                                _accion_humana_pendiente(result.handoff_action),
                                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
                            )
                            raise _CertificacionPreservadaError(
                                f"DynDOLOD pipeline failed: {'; '.join(result.errors) if result.errors else 'Unknown error'}",
                                handoff_id=handoff_preservacion,
                                handoff_action=result.handoff_action,
                            ) from None
                        # F-02: certificación fallida ⇒ needs_deployment NO es
                        # accionable. Se re-lanza el error de dominio original
                        # enriquecido para que el handler externo lo trate como
                        # fallo recuperable estándar (TX PENDING, sin clave
                        # needs_deployment en el payload).
                        needs_deployment = False
                        base_msg = "; ".join(result.errors) if result.errors else "Unknown error"
                        raise DynDOLODExecutionError(
                            f"DynDOLOD pipeline failed: {base_msg}. Certificación bajo lease falló: {cert_error}"
                        ) from cert_error
                    elif result.needs_deployment and not run_texgen:
                        # T-D6 (run_texgen=False): NO hubo generación nueva — el
                        # ownership previo sigue VÁLIDO y su handoff durable se
                        # CONSERVA tal cual. La sentinela apunta a ESE handoff
                        # preexistente (certificación previa, no una nueva).
                        activo_cons = await self._journal.consultar_handoff_activo(
                            clave_de_artifact(mods_path / runner.TEXGEN_MOD_NAME)
                        )
                        base_msg = "; ".join(result.errors) if result.errors else "Unknown error"
                        rolled_back = False
                        if activo_cons is not None:
                            logger.warning(
                                "DynDOLOD (stage 9): '%s' queda PRESERVADA a propósito — se CONSERVA el "
                                "handoff %d AWAITING_DEPLOYMENT del owner previo (sin generación nueva).",
                                mods_path / runner.TEXGEN_MOD_NAME,
                                activo_cons.handoff_id,
                                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
                            )
                            raise _CertificacionPreservadaError(
                                f"DynDOLOD pipeline failed: {base_msg}",
                                handoff_id=activo_cons.handoff_id,
                                handoff_action=result.handoff_action,
                            ) from None
                        # Legacy pre-#493 (T-F1-resume-stale): sin handoff previo
                        # no hay nada que certificar ni conservar — needs=True es
                        # el reporte factual heredado y la continuación falla
                        # cerrada aguas abajo al no existir owner durable.
                        logger.warning(
                            "DynDOLOD (stage 9): '%s' queda PRESERVADA a propósito sin handoff previo "
                            "(camino legacy run_texgen=False).",
                            mods_path / runner.TEXGEN_MOD_NAME,
                            extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
                        )
                        raise _CertificacionPreservadaError(
                            f"DynDOLOD pipeline failed: {base_msg}",
                            handoff_id=None,
                            handoff_action=result.handoff_action,
                        ) from None
                    errors_str = "; ".join(result.errors) if result.errors else "Unknown error"
                    raise DynDOLODExecutionError(f"DynDOLOD pipeline failed: {errors_str}")

                # D2 (PR #493): el cierre del éxito depende de qué camino se
                # recorrió. En un RESUME el principio 10 exige FS seal ANTES del
                # boundary DB (handoff→COMPLETED + TX2→COMMITTED). En un supersede
                # completado, el MISMO orden sella el FS y cierra TX+historia en
                # un boundary (viejo→SUPERSEDED, nuevo→COMPLETED). El camino sin
                # handoff conserva su orden histórico, anclado por los tests
                # preexistentes de cancelación post-commit.
                #
                # H-3: los dos cierres con handoff llegan al journal con la salida
                # ya confirmada en disco. Un fallo ahí no revierte nada, así que se
                # reintenta y, si no entra, el éxito lo avisa.
                aviso_historial: str | None = None
                if handoff_resume is not None:
                    await _commit_directory_rollbacks(dir_rollbacks)
                    salida_firme = True
                    aviso_historial = await commitear_o_avisar(
                        self._journal,
                        tx_id,
                        herramienta="DynDOLOD",
                        commit=functools.partial(
                            self._journal.completar_handoff_de_resume, tx_id, handoff_resume.handoff_id
                        ),
                    )
                    journal_committed = aviso_historial is None
                elif handoff_en_supersede is not None or handoff_previo_indeterminado is not None:
                    # R-002B: el MISMO boundary cierra tanto al SUPERSEDING
                    # real como al INDETERMINATE previo (que nunca pre-transicionó):
                    # old → SUPERSEDED enlazado al nuevo autorizado.
                    handoff_previo = handoff_en_supersede or handoff_previo_indeterminado
                    assert handoff_previo is not None
                    mod_textures = mods_path / DynDOLODRunner.TEXGEN_MOD_NAME / DynDOLODRunner.TEXGEN_OUTPUT_NAME
                    digest_final = await asyncio.to_thread(digest_arbol, mod_textures)
                    game_key, mods_root_key, data_key = self._keys_de_identidad(runner)
                    registro_completado = DeploymentHandoff(
                        handoff_id=0,
                        source_tx_id=tx_id,
                        state=HandoffState.COMPLETED,
                        artifact_path=clave_de_artifact(mods_path / DynDOLODRunner.TEXGEN_MOD_NAME),
                        game_key=game_key,
                        mods_root_key=mods_root_key,
                        data_key=data_key,
                        expected_profile=self._mo2_profile or "desconocido",
                        expected_digest=digest_final.digest,
                        expected_files=digest_final.files,
                        expected_bytes=digest_final.bytes,
                        observed_digest=None,
                        observed_files=None,
                        observed_bytes=None,
                        created_at="",
                        updated_at="",
                        completed_at=None,
                        superseded_at=None,
                        superseded_by=None,
                    )
                    await _commit_directory_rollbacks(dir_rollbacks)
                    salida_firme = True
                    aviso_historial = await commitear_o_avisar(
                        self._journal,
                        tx_id,
                        herramienta="DynDOLOD",
                        commit=functools.partial(
                            self._journal.crear_handoff_de_deployment,
                            tx_id,
                            descripcion=None,
                            registro=registro_completado,
                            viejo=handoff_previo,
                        ),
                    )
                    journal_committed = aviso_historial is None
                else:
                    # Commit en journal
                    await self._journal.commit_transaction(tx_id)
                    journal_committed = True

                    # F1 (review Codex #312): tras el commit el output es FINAL —
                    # confirmar los move-aside para que un fallo post-commit (incl. una
                    # CancelledError durante el informe best-effort, que evade el
                    # ``except Exception``) NO revierta una generación ya committeada al
                    # desenrollar el AsyncExitStack.
                    await _commit_directory_rollbacks(dir_rollbacks)

                # T-28: cerrar la caja negra tras el commit (best-effort — los
                # LODs ya se generaron; un fallo del informe no tumba el run).
                await self._emit_flight_report(tx_id)

                duration = time.monotonic() - start_time
                await self._log_result(result, preset, success=True)
                texgen_ok = result.texgen_result.success if result.texgen_result else False
                dyndolod_ok = result.dyndolod_result.success if result.dyndolod_result else False
                await self._publicar_evento_terminal(
                    estado=estado_de_publicacion,
                    tx_id=tx_id,
                    preset=preset,
                    run_texgen=run_texgen,
                    success=True,
                    texgen_success=texgen_ok,
                    dyndolod_success=dyndolod_ok,
                    errors=(),
                    duration_seconds=duration,
                    rolled_back=False,
                )

                logger.info(
                    "Pipeline DynDOLOD exitoso: texgen=%s, dyndolod=%s (%.1fs)",
                    result.texgen_mod_path,
                    result.dyndolod_mod_path,
                    duration,
                )

                # Normalizar pathlib.Path → str de forma recursiva para compatibilidad JSON/WS.
                def normalize_for_serialization(obj: Any) -> Any:
                    if isinstance(obj, pathlib.Path):
                        return str(obj)
                    if isinstance(obj, dict):
                        return {k: normalize_for_serialization(v) for k, v in obj.items()}
                    if isinstance(obj, list):
                        return [normalize_for_serialization(v) for v in obj]
                    return obj

                result_dict = normalize_for_serialization(dataclasses.asdict(result))

                # El ciclo cerró en verde: no hay log que atribuir (el contrato los
                # reserva para fallos de herramienta), así que el unwind del stack
                # se salta el sondeo en vez de pagar el digest de los archivos.
                corrida_exitosa = True

                return _attach_preflight(
                    {
                        "success": True,
                        "message": "",
                        **result_dict,
                        "duration_seconds": duration,
                        **({"aviso_historial": aviso_historial} if aviso_historial is not None else {}),
                    },
                    preflight_report,
                    modo_de_interaccion,
                )

        except _ActionManifestError as exc:
            # El logger.error del incidente va PRIMERO, antes de cualquier await
            # cancelable (review Qodo, PR #464, "Pérdida de señal"): si la task
            # se cancela durante `_cerrar_tx_tras_rollback` —rollback de
            # directorios, potencialmente largo—, la CancelledError se propaga
            # desde dentro de ESTE handler y nada de lo que venga después se
            # ejecuta. Antes del fix de "Duplicación de señal" el guard logueaba
            # inmediatamente antes de lanzar, así que la señal sobrevivía
            # cualquier cancelación posterior; moverla acá restaura esa garantía.
            logger.error(
                "DynDOLOD (stage 9): no se pudo emitir el ActionManifest; abortado: %s",
                exc,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
            )
            # La caja negra no se pudo emitir: ningún LOD se generó. Cerrar la TX
            # sólo si todos los DirectoryRollback observados confirman que no quedó
            # mutación sin resolver (M-7).
            rolled_back = await self._cerrar_tx_tras_rollback(
                tx_id,
                dir_rollbacks,
                journal_committed=journal_committed,
                mutation_started=mutation_started,
                mutation_coverage_complete=mutation_coverage_complete,
                contexto="fallo del manifiesto",
            )
            duration = time.monotonic() - start_time
            await self._publicar_evento_terminal(
                estado=estado_de_publicacion,
                tx_id=tx_id,
                preset=preset,
                run_texgen=run_texgen,
                success=False,
                texgen_success=False,
                dyndolod_success=False,
                errors=(str(exc),),
                duration_seconds=duration,
                rolled_back=_rolled_back_del_evento(tx_id=tx_id, confirmado=rolled_back),
            )
            detail = f"Manifiesto de vuelo requerido no emitido: {exc}"
            return _attach_preflight(
                {
                    "success": False,
                    "reason": "ActionManifestFailed",
                    "message": detail,
                    "errors": [detail],
                    "duration_seconds": duration,
                    "rolled_back": rolled_back,
                },
                preflight_report,
                modo_de_interaccion,
            )

        except LockAcquisitionError as exc:
            duration = time.monotonic() - start_time
            logger.error(
                "DynDOLOD (stage 9): no se pudo adquirir el lock del pipeline: %s",
                exc,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
            )
            await self._publicar_evento_terminal(
                estado=estado_de_publicacion,
                tx_id=tx_id,
                preset=preset,
                run_texgen=run_texgen,
                success=False,
                texgen_success=False,
                dyndolod_success=False,
                errors=(f"Lock acquisition failed: {exc}",),
                duration_seconds=duration,
                rolled_back=False,
            )
            return _attach_preflight(
                {
                    "success": False,
                    "message": f"Lock acquisition failed: {exc}",
                    "errors": [f"Lock acquisition failed: {exc}"],
                    "duration_seconds": duration,
                },
                preflight_report,
                modo_de_interaccion,
            )

        except _CertificacionPreservadaError as pres:
            # Respuesta PURA (exactly-once): la certificación durable ya ocurrió
            # BAJO el lease dentro del cuerpo; aquí sólo se reporta.
            logger.error(
                "DynDOLOD (stage 9): artifact preservado y certificado bajo lease: %s",
                pres,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
            )
            rolled_back = False
            duration = time.monotonic() - start_time
            await self._log_result_error(preset, str(pres), tx_id, False)
            await self._publicar_evento_terminal(
                estado=estado_de_publicacion,
                tx_id=tx_id,
                preset=preset,
                run_texgen=run_texgen,
                success=False,
                texgen_success=False,
                dyndolod_success=False,
                errors=(str(pres),),
                duration_seconds=duration,
                rolled_back=False,
            )
            payload: dict[str, Any] = {
                "success": False,
                "message": str(pres),
                "errors": [str(pres)],
                "duration_seconds": duration,
                "rolled_back": False,
                "needs_deployment": True,
                "dyndolod_started": False,
            }
            # PR-586D: `needs_deployment` generalizado = "falta la acción humana
            # de handoff"; la acción CONCRETA viaja aparte para que la GUI no
            # traduzca el flag a "materializá en Data físico" cuando lo que falta
            # es habilitar el mod en el perfil MO2.
            if pres.handoff_action is not None:
                payload["handoff_action"] = pres.handoff_action
            mod_texgen_resp = mods_path / runner.TEXGEN_MOD_NAME
            if mod_texgen_resp.is_dir():
                payload["texgen_mod_path"] = str(mod_texgen_resp)
            return _attach_preflight(payload, preflight_report, modo_de_interaccion)

        except (DynDOLODExecutionError, DynDOLODTimeoutError) as exc:
            # El logger.error del incidente va PRIMERO, antes de cualquier await
            # cancelable (review Qodo, PR #464, "Pérdida de señal"): con el log
            # después de `_cerrar_tx_tras_rollback` —que puede tardar y es
            # cancelable—, una cancelación en esa ventana propagaba la
            # CancelledError desde dentro de ESTE handler y el registro del
            # incidente original (el caso de validación de output, el más común)
            # nunca se emitía. `rolled_back` ya no va en el mismo mensaje —se
            # calcula DESPUÉS— pero no se pierde: si el rollback queda
            # incompleto, `_cerrar_tx_tras_rollback` emite su propio
            # warning/critical con pipeline_stage y tx_id; si se completa, no
            # hay nada urgente que reportar.
            logger.error(
                "DynDOLOD (stage 9): error de dominio del pipeline: %s",
                exc,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
            )

            # POST_RELEASE_ARTIFACT_PROVENANCE_RACE: la rama needs_deployment
            # vive ahora DENTRO del lease (certificación + sentinela
            # ``_CertificacionPreservadaError``); por este handler sólo pasan fallos
            # de dominio SIN artifact preservado — jamás repite la decisión
            # durable (exactly-once).
            rolled_back = await self._cerrar_tx_tras_rollback(
                tx_id,
                dir_rollbacks,
                journal_committed=journal_committed,
                mutation_started=mutation_started,
                mutation_coverage_complete=mutation_coverage_complete,
                contexto="error de dominio",
                preservado_para_deployment=preservado_para_deployment,
            )
            # D2: un supersede en curso que NO terminó en needs_deployment
            # resuelve su matriz de fallos A/B/C contra la identidad durable.
            if handoff_en_supersede is not None:
                await self._resolver_fallo_de_supersede(
                    runner=runner,
                    handoff_previo=handoff_en_supersede,
                    packaging_intentado=texgen_packaging_intentado,
                    create_snapshot=create_snapshot,
                    tx_id=tx_id,
                )

            duration = time.monotonic() - start_time

            await self._log_result_error(preset, str(exc), tx_id, rolled_back)
            await self._publicar_evento_terminal(
                estado=estado_de_publicacion,
                tx_id=tx_id,
                preset=preset,
                run_texgen=run_texgen,
                success=False,
                texgen_success=False,
                dyndolod_success=False,
                errors=(str(exc),),
                duration_seconds=duration,
                rolled_back=_rolled_back_del_evento(tx_id=tx_id, confirmado=rolled_back),
                # Éste ES el camino de los fallos de HERRAMIENTA, así que el
                # contrato de `log_paths` se cumple sin gate adicional. Las rutas
                # vienen de la captura BAJO LEASE (`_capturar_rutas_de_log_bajo_lease`),
                # nunca de un sondeo acá: en este punto el unwind ya soltó las
                # leases y sondear atribuiría el log de otra corrida. Los casos de
                # infraestructura que también desembocan acá (transición de
                # handoff, certificación) no aportan una ruta espuria: el runner no
                # corrió —no hay bytes nuevos— o su resultado YA es el fallo, y la
                # firma de continuidad rechaza lo que no creció.
                log_paths=rutas_de_log_de_esta_corrida,
            )
            # F1: el payload distingue "se rompió" de "está listo y falta
            # desplegarlo". `success` sigue en False —DynDOLOD no corrió y no hay
            # LODs— pero un rojo con `needs_deployment` tiene continuación, y el
            # path es la autoridad de esa continuación: es el artefacto que hay que
            # materializar, no una regeneración futura que podría diferir.
            payload: dict[str, Any] = {
                "success": False,
                "message": str(exc),
                "errors": [str(exc)],
                "duration_seconds": duration,
                "rolled_back": rolled_back,
            }
            # Rama defensiva INALCANZABLE hoy: needs_deployment=True lanza el
            # sentinela dentro del lease (exactly-once); si algún día llega
            # acá, es señal de un segundo camino durable no revisado.
            if needs_deployment:
                payload["needs_deployment"] = True
                payload["dyndolod_started"] = False
                if result.handoff_action is not None:
                    payload["handoff_action"] = result.handoff_action
                # D2 (F-D6): el path viaja en AMBAS formas — con y sin
                # create_snapshot, con y sin move-aside del mod — siempre que el
                # artifact empaquetado exista.
                mod_texgen = mods_path / runner.TEXGEN_MOD_NAME
                if mod_texgen.is_dir():
                    payload["texgen_mod_path"] = str(mod_texgen)
            return _attach_preflight(payload, preflight_report, modo_de_interaccion)

        except asyncio.CancelledError:
            # Cancelación de task — hacer cleanup mínimo y re-lanzar.
            duration = time.monotonic() - start_time
            if journal_committed:
                # Post-commit (review CodeRabbit, PR #464): `commit_transaction`
                # ya corrió, así que la etapa 9 YA tuvo éxito — lo cancelado es
                # post-proceso best-effort (confirmar rollbacks / emitir el
                # flight report), no la etapa en sí. Mismo criterio que
                # `_emit_flight_report`/`_log_result_error`: no pipeline_stage
                # para algo que ocurre después de que la etapa ya completó.
                logger.warning(
                    "DynDOLOD: cancelación post-commit tras %.1fs (TX %d ya committeada)",
                    duration,
                    tx_id,
                    extra={"operation_type": "dyndolod_post_commit_cancelled", "tx_id": tx_id},
                )
            else:
                logger.warning(
                    "DynDOLOD (stage 9): pipeline cancelado tras %.1fs",
                    duration,
                    extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
                )
            rolled_back = await self._cerrar_tx_tras_rollback(
                tx_id,
                dir_rollbacks,
                journal_committed=journal_committed,
                mutation_started=mutation_started,
                mutation_coverage_complete=mutation_coverage_complete,
                contexto="cancelación",
                preservado_para_deployment=preservado_para_deployment,
            )
            # El ÚNICO camino de salida que no publicaba `completed`: un consumidor
            # del bus veía `started` y nada más, o sea "corriendo" para siempre tras
            # una cancelación o un shutdown. Con la TX ya commiteada la etapa SÍ
            # tuvo éxito (ver el WARNING de arriba) y el evento lo dice; con la salida
            # ya firme de un cierre con handoff, también. Antes de eso es un fallo
            # cancelado. El contrato de `log_paths` reserva `()`
            # para una cancelación —no hay un fallo de herramienta que explicar— y
            # acá no se sondea a propósito: además de no aportar, sería una ventana
            # de cancelación más en el camino de salida.
            if (journal_committed or salida_firme) and result is not None:
                await self._publicar_evento_terminal(
                    estado=estado_de_publicacion,
                    tx_id=tx_id,
                    preset=preset,
                    run_texgen=run_texgen,
                    success=True,
                    texgen_success=bool(result.texgen_result and result.texgen_result.success),
                    dyndolod_success=bool(result.dyndolod_result and result.dyndolod_result.success),
                    errors=(),
                    duration_seconds=duration,
                    rolled_back=False,
                )
            else:
                await self._publicar_evento_terminal(
                    estado=estado_de_publicacion,
                    tx_id=tx_id,
                    preset=preset,
                    run_texgen=run_texgen,
                    success=False,
                    texgen_success=False,
                    dyndolod_success=False,
                    errors=("Pipeline cancelado antes de completarse.",),
                    duration_seconds=duration,
                    rolled_back=_rolled_back_del_evento(tx_id=tx_id, confirmado=rolled_back),
                )
            raise

        except Exception as exc:
            # El logger.error del incidente va PRIMERO, antes de cualquier await
            # cancelable (review Qodo, PR #464, "Pérdida de señal") — mismo
            # motivo que el handler de dominio arriba.
            logger.error(
                "DynDOLOD (stage 9): error inesperado del pipeline: %s",
                exc,
                exc_info=True,
                extra={"pipeline_stage": _ETAPA_DYNDOLOD, "tx_id": tx_id},
            )
            # PREVENCIÓN T11: red de seguridad final con resultado REAL del
            # rollback. Una TX queda PENDING a propósito si algún move-aside no
            # pudo confirmar su recuperación (ver handler de dominio arriba).
            rolled_back = await self._cerrar_tx_tras_rollback(
                tx_id,
                dir_rollbacks,
                journal_committed=journal_committed,
                mutation_started=mutation_started,
                mutation_coverage_complete=mutation_coverage_complete,
                contexto="error inesperado",
                preservado_para_deployment=preservado_para_deployment,
            )
            duration = time.monotonic() - start_time

            await self._log_result_error(preset, str(exc), tx_id, rolled_back)
            await self._publicar_evento_terminal(
                estado=estado_de_publicacion,
                tx_id=tx_id,
                preset=preset,
                run_texgen=run_texgen,
                success=False,
                texgen_success=False,
                dyndolod_success=False,
                errors=(str(exc),),
                duration_seconds=duration,
                rolled_back=_rolled_back_del_evento(tx_id=tx_id, confirmado=rolled_back),
                # Gate de PROCEDENCIA: este handler recibe, sobre todo, fallos de
                # INFRAESTRUCTURA posteriores a un runner exitoso (journal, digest,
                # empaquetado, postproceso). Adjuntar el log de las herramientas
                # como explicación de un error de journal manda al operador a leer
                # la evidencia equivocada, y el contrato reserva `log_paths` para
                # un fallo de herramienta. La decisión sale del resultado REAL del
                # runner, nunca de que haya un log nuevo.
                log_paths=(rutas_de_log_de_esta_corrida if self._el_fallo_admite_logs_de_herramienta(result) else ()),
            )
            return _attach_preflight(
                {
                    "success": False,
                    "message": str(exc),
                    "errors": [str(exc)],
                    "duration_seconds": duration,
                    "rolled_back": rolled_back,
                },
                preflight_report,
                modo_de_interaccion,
            )

    # ------------------------------------------------------------------
    # Dry-run / preview (plan-only estimate)
    # ------------------------------------------------------------------

    async def _preview(self, *, preset: str, run_texgen: bool) -> dict[str, Any]:
        """Plan-only dry-run: estimate the LODs DynDOLOD WOULD generate.

        The TexGen/DynDOLOD executables are never launched (matrix: DynDOLOD is
        plan-only — it is the most expensive stage), so nothing is locked,
        journaled, or written.  Output directories are derived from the path
        resolver alone, so no DynDOLOD binary is required to preview.
        """
        # Local import to avoid an import-time cycle (local.tools -> orchestrator).
        from sky_claw.app.orchestrator.preview.manifest import LODPlan, StageChangeSet

        mo2_mods_path = self._path_resolver.get_mo2_mods_path()
        dyndolod_dir = (
            str(mo2_mods_path / DynDOLODRunner.DYNDOLLOD_MOD_NAME)
            if mo2_mods_path
            else DynDOLODRunner.DYNDOLLOD_MOD_NAME
        )

        would_generate = ["DynDOLOD.esp"]
        output_dirs = [dyndolod_dir]
        if run_texgen:
            # F-007: el nombre del mod sale de la constante canónica del runner —
            # el ancla AST de tests exige que el flujo durable no hardcodee el
            # literal.
            texgen_dir = (
                str(mo2_mods_path / DynDOLODRunner.TEXGEN_MOD_NAME) if mo2_mods_path else DynDOLODRunner.TEXGEN_MOD_NAME
            )
            would_generate.append("TexGen textures")
            output_dirs.append(texgen_dir)

        lod_plan = LODPlan(
            preset=preset,
            would_generate=would_generate,
            # The exact asset count is unknowable without running DynDOLOD; the
            # estimate is intentionally 0 and flagged as such in the warnings.
            estimated_assets=0,
            output_dirs=output_dirs,
        )
        change_set = StageChangeSet(
            stage="dyndolod",
            executed_for_real=False,
            files_touched=output_dirs,
            lod_plan=lod_plan,
            warnings=["LOD asset count is an estimate; TexGen/DynDOLOD are not run in preview."],
            summary=(
                f"Would generate LODs (preset={preset}, texgen={run_texgen}) into {dyndolod_dir} — DynDOLOD not run."
            ),
        )
        logger.info("DynDOLOD dry-run preview: %s", change_set.summary)
        return {
            "status": "dry_run_preview",
            "message": change_set.summary,
            "change_set": change_set.model_dump(mode="json"),
        }

    # ------------------------------------------------------------------
    # Eventos
    # ------------------------------------------------------------------

    @property
    def progreso_actual(self) -> DynDOLODPipelineProgressPayload | None:
        """Última muestra de progreso de la corrida EN CURSO (H-11), o ``None`` si no hay.

        Es de UNA corrida: se descarta al iniciar la siguiente y en TODA salida de ``execute``
        (``_descarta_el_progreso_al_salir``), no solo al completar. La leen las superficies que
        muestran el estado (``lods_status`` del agente); el mismo dato viaja por el evento
        ``pipeline.dyndolod.progress`` para quien prefiera suscribirse.
        """
        return self._progreso_actual

    @property
    def corrida_en_curso(self) -> bool:
        """Si hay una corrida de etapa 9 de este servicio en curso (lo consulta el cierre de la GUI, rig MVP P21)."""
        return bool(getattr(self, "_corrida_en_curso", False))

    def rechazo_si_hay_corrida_en_curso(self, *, interaction_mode: object) -> dict[str, Any] | None:
        """El resultado con que se rechaza una etapa 9 mientras otra corre, o ``None`` si el turno está libre.

        Lo usa la autoridad (``_descarta_el_progreso_al_salir``, en el límite de ``execute``) y lo consultan las
        superficies antes de preguntar o lanzar (``rechazo_temprano_por_corrida_en_curso``): un solo control para
        la GUI y el agente. No toca el estado de la corrida en curso. Un modo inválido no es una corrida (lo rechaza
        ``execute`` por su cuenta): ``None``.
        """
        modo = _modo_de_interaccion_o_none(interaction_mode)
        if not self._corrida_en_curso or modo is None:
            return None
        mensaje = "DynDOLOD (stage 9): ya hay una corrida en curso en este proceso; no se lanza otra en paralelo"
        return _attach_preflight(
            {
                "status": "error",
                "success": False,
                "reason": RAZON_ETAPA_EN_CURSO,
                "message": mensaje,
                "errors": [mensaje],
                "guia": explicar_fallo(
                    mensaje_tecnico=mensaje, fase=None, herramienta=None, corte=None, razon=RAZON_ETAPA_EN_CURSO
                ),
            },
            None,
            modo,
        )

    @property
    def fase_actual(self) -> FaseEnCurso | None:
        """Qué espera Sky-Claw AHORA en la corrida asistida en curso (#997), o ``None``.

        Mismo ciclo de vida que :attr:`progreso_actual`: se descarta al iniciar y en TODA salida de ``execute``. La
        leen la GUI (``etapa9_estado``) y ``lods_status`` del agente; los dos muestran el MISMO texto.
        """
        return self._fase_actual

    async def _al_cambiar_de_fase(self, cambio: CambioDeFase) -> None:
        """Callback del runner (#997): guarda la fase; si es un corte, recuerda en qué fase estaba y con qué código."""
        if cambio.fase is FaseAsistida.CORTADA:
            anterior = self._fase_actual
            fase_previa = (
                anterior.cambio.fase if anterior is not None and anterior.cambio.tool_name == cambio.tool_name else None
            )
            self._corte_de_la_corrida = _CorteDeLaCorrida(
                herramienta=cambio.tool_name, fase_previa=fase_previa, corte=cambio.corte
            )
        self._fase_actual = FaseEnCurso(cambio=cambio)

    def _guia_del_fallo(self, resultado_de_la_corrida: dict[str, Any]) -> dict[str, str]:
        """La ``guia`` en criollo de un resultado fallido, con el corte que avisó el runner (si lo hubo)."""
        corte = self._corte_de_la_corrida
        razon = resultado_de_la_corrida.get("reason")
        return explicar_fallo(
            mensaje_tecnico=str(resultado_de_la_corrida.get("message") or ""),
            fase=corte.fase_previa if corte is not None else None,
            herramienta=corte.herramienta if corte is not None else None,
            corte=corte.corte if corte is not None else None,
            razon=razon if isinstance(razon, str) else None,
            paso_pendiente=bool(resultado_de_la_corrida.get("needs_deployment")),
        )

    async def _al_progresar(self, progreso: ProgresoDeHerramienta) -> None:
        """Callback del latido del runner: guarda el snapshot y publica ``pipeline.dyndolod.progress``.

        El snapshot va ANTES de publicar: ``lods_status`` no depende de que el bus esté vivo. Si la publicación
        falla la excepción sube; el guard best-effort (y su registro) vive en el runner, el único que decide que
        un observador roto no cambia el resultado de la corrida.
        """
        payload = DynDOLODPipelineProgressPayload(
            tool_name=progreso.tool_name,
            elapsed_seconds=progreso.elapsed_seconds,
            log_path=progreso.log_path,
            log_bytes=progreso.log_bytes,
            log_idle_seconds=progreso.log_idle_seconds,
        )
        self._progreso_actual = payload
        await self._event_bus.publish(
            Event(
                topic="pipeline.dyndolod.progress",
                payload=payload.to_log_dict(),
                source="dyndolod-pipeline-service",
            )
        )

    async def _publish_started(self, *, preset: str, run_texgen: bool, modo: ModoDeInteraccion) -> None:
        """Publica evento de inicio del pipeline con el modo de interacción de ESTA corrida."""
        # El progreso es de UNA corrida: lo de la anterior no puede mostrarse como si fuera de esta.
        self._progreso_actual = None
        payload = DynDOLODPipelineStartedPayload(
            preset=preset,
            run_texgen=run_texgen,
            assisted=modo is ModoDeInteraccion.ASISTIDO,
            operator_instructions=INSTRUCCIONES_POR_MODO[modo],
            interaction_mode=modo.value,
        )
        await self._event_bus.publish(
            Event(
                topic="pipeline.dyndolod.started",
                payload=payload.to_log_dict(),
                source="dyndolod-pipeline-service",
            )
        )

    async def _publish_completed(
        self,
        *,
        preset: str,
        run_texgen: bool,
        success: bool,
        texgen_success: bool,
        dyndolod_success: bool,
        errors: tuple[str, ...],
        duration_seconds: float,
        rolled_back: bool,
        log_paths: tuple[str, ...] = (),
    ) -> None:
        """Publica evento de finalización del pipeline."""
        # Primera sentencia, antes de cualquier await: aunque la publicación se cancele, el progreso de una
        # corrida que ya terminó no se queda disponible.
        self._progreso_actual = None
        payload = DynDOLODPipelineCompletedPayload(
            preset=preset,
            run_texgen=run_texgen,
            success=success,
            texgen_success=texgen_success,
            dyndolod_success=dyndolod_success,
            errors=errors,
            duration_seconds=duration_seconds,
            rolled_back=rolled_back,
            log_paths=log_paths,
        )
        await self._event_bus.publish(
            Event(
                topic="pipeline.dyndolod.completed",
                payload=payload.to_log_dict(),
                source="dyndolod-pipeline-service",
            )
        )

    async def _publicar_evento_terminal(
        self,
        *,
        estado: _EstadoDePublicacionTerminal,
        tx_id: int | None,
        **kwargs: Any,
    ) -> None:
        """Publica el evento terminal del ciclo UNA sola vez, sin enmascarar nada.

        Unifica la política de publicación que hasta ahora estaba repartida: cada
        handler llamaba a ``_publish_completed`` (o a su variante best-effort) por
        su cuenta, y un fallo del bus podía REEMPLAZAR lo que se estaba reportando
        —el error original, un retorno controlado, una cancelación, o el resultado
        transaccional de la corrida—. Peor: un fallo del bus en la publicación del
        ÉXITO caía en el handler genérico y la corrida terminaba reportándose como
        fallida. Acá el evento nunca cambia el veredicto:

        - **Un único intento** (``estado.intentado``): el segundo llamado se
          descarta y se registra. Sin esto, una cancelación durante el ``publish``
          del camino de éxito hacía que el handler de cancelación publicara OTRO
          ``completed`` —dos terminales para el mismo ciclo—.
        - **Un fallo del bus no se propaga**: se registra con ``operation_type``
          propio y ``tx_id``, y NO lleva ``pipeline_stage`` —no publicar el evento
          terminal es un fallo de la infraestructura de notificación, no de la
          etapa 9; mismo criterio que ``_emit_flight_report``, y la exención está
          declarada y anclada en ``tests/test_dyndolod_service.py``—.
        - **``CancelledError`` sí se propaga**, intacta: la cancelación externa
          conserva su instancia, su motivo y su precedencia. El intento queda
          INDETERMINADO (el evento pudo haber sido admitido en la cola) y se
          registra como tal; no se reintenta, porque reintentar es exactamente lo
          que duplica el terminal.
        """
        if estado.intentado:
            logger.warning(
                "DynDOLOD: ya se intentó publicar el evento terminal de esta corrida (TX %s): "
                "se descarta el reintento para no duplicar el evento.",
                tx_id,
                extra={"operation_type": "dyndolod_completed_intento_duplicado", "tx_id": tx_id},
            )
            return
        estado.intentado = True
        try:
            await self._publish_completed(**kwargs)
        except asyncio.CancelledError:
            logger.warning(
                "DynDOLOD: la publicación de pipeline.dyndolod.completed quedó CANCELADA y su desenlace "
                "es indeterminado (TX %s): el evento pudo haber sido admitido en la cola del bus o no. "
                "No se reintenta —reintentar duplicaría el terminal—.",
                tx_id,
                extra={"operation_type": "dyndolod_completed_indeterminado", "tx_id": tx_id},
            )
            raise
        except Exception:  # noqa: BLE001 — boundary best-effort del bus de eventos
            logger.warning(
                "DynDOLOD: no se pudo publicar pipeline.dyndolod.completed (TX %s)",
                tx_id,
                exc_info=True,
                extra={"operation_type": "dyndolod_completed_no_publicado", "tx_id": tx_id},
            )
            return
        estado.confirmada = True

    @staticmethod
    def _el_fallo_admite_logs_de_herramienta(result: DynDOLODPipelineResult | None) -> bool:
        """¿El fallo que se reporta es de HERRAMIENTA, según la evidencia del runner?

        El contrato de ``log_paths`` los reserva para un fallo de herramienta: son
        la evidencia que explica POR QUÉ la herramienta abortó. La presencia de un
        log nuevo NO alcanza para atribuir la causa —prueba que la herramienta
        corrió, no que su fallo sea lo que se está reportando—, así que la
        evidencia es el resultado REAL del runner:

        - ``result is None``: el runner nunca devolvió ⇒ no hay fallo de
          herramienta demostrado ⇒ omitir (error antes del spawn, fallo del gate,
          journal roto antes de correr).
        - ``result.success``: la corrida terminó bien y el fallo es POSTERIOR
          (journal, digest, empaquetado, postproceso) ⇒ los logs de las
          herramientas no explican nada ⇒ omitir.
        - ``not result.success``: el runner reportó el fallo de la herramienta ⇒
          adjuntar.

        En la duda se omite la ruta: adjuntar un log como causa de un error de
        journal manda al operador a leer la evidencia equivocada.
        """
        return result is not None and not result.success

    async def _firmar_logs_previos(self, runner: DynDOLODRunner, *, run_texgen: bool) -> dict[str, _FirmaDeLog]:
        """Firma los logs de las herramientas ANTES de cederle el control al runner.

        ``mtime`` no alcanza para atribuir: prueba que el archivo se tocó, no quién
        lo tocó. Un log de una corrida anterior con la marca cerca del inicio, o un
        proceso ajeno que lo modifica durante la corrida, pasan ese filtro igual. La
        firma de continuidad —``(tamaño, digest)`` del contenido, la MISMA técnica
        que el runner toma antes de cada spawn para su post-check— sí permite
        DEMOSTRARLO: al cerrar se exige que el archivo haya crecido y que el prefijo
        siga siendo byte-exacto. Es el criterio que el propio runner ya declaró
        (``_firma_del_log``: *"el append hay que demostrarlo, no suponerlo"*).

        Best-effort por contrato: si no se puede firmar, la herramienta queda sin
        firma y su ruta se OMITE — no poder sondear un log nunca tumba la corrida—.
        ``CancelledError`` sí se propaga: cancelar no es un fallo de sondeo.
        """
        herramientas = ("TexGen", "DynDOLOD") if run_texgen else ("DynDOLOD",)
        try:
            return await asyncio.to_thread(self._firmar_logs_sincronos, runner, herramientas)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — boundary best-effort: sondear no decide ningún veredicto
            return {}

    @staticmethod
    def _firmar_logs_sincronos(
        runner: DynDOLODRunner,
        herramientas: tuple[str, ...],
    ) -> dict[str, _FirmaDeLog]:
        return {herramienta: runner._firma_del_log(herramienta) for herramienta in herramientas}

    async def _rutas_de_log_de_esta_corrida(
        self,
        runner: DynDOLODRunner,
        *,
        run_texgen: bool,
        firmas_previas: dict[str, _FirmaDeLog],
    ) -> tuple[str, ...]:
        """Logs que ESCRIBIÓ esta corrida, demostrado por firma de continuidad.

        Un log de una corrida anterior no explica este fallo y adjuntarlo mandaría
        al operador a leer evidencia de otro día. La prueba no es ``mtime`` —que
        sólo dice que el archivo se tocó— sino que el archivo haya CRECIDO desde la
        firma tomada antes de cederle el control al runner y que su prefijo siga
        siendo byte-exacto (ver :meth:`_log_escrito_en_esta_corrida`).

        TexGen sólo cuenta si esta corrida lo ejecutó (``run_texgen``). Orden
        estable: TexGen primero. Un doble sin ``Path`` real, un log ausente,
        ilegible o sin firma previa no son evidencia y se omiten sin ruido: esto
        alimenta un evento best-effort y no decide ningún veredicto (el veredicto
        es del post-check del runner).

        **Límite declarado (TOCTOU):** entre esta selección y el momento en que un
        consumidor abra la ruta, el archivo puede cambiar de contenido o de destino.
        T2 transporta RUTAS, no contenido ni autorización: T3 debe volver a
        verificar procedencia y contención antes de abrir o adjuntar nada.
        """
        herramientas = ("TexGen", "DynDOLOD") if run_texgen else ("DynDOLOD",)
        try:
            return await asyncio.to_thread(self._rutas_de_log_sincronas, runner, herramientas, firmas_previas)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — boundary best-effort: sondear rutas no puede reemplazar el error que se reporta
            return ()

    @staticmethod
    def _rutas_de_log_sincronas(
        runner: DynDOLODRunner,
        herramientas: tuple[str, ...],
        firmas_previas: dict[str, _FirmaDeLog],
    ) -> tuple[str, ...]:
        rutas: list[str] = []
        for herramienta in herramientas:
            ruta = runner._ruta_del_log(herramienta)
            if not isinstance(ruta, pathlib.Path):
                continue
            if DynDOLODPipelineService._log_escrito_en_esta_corrida(
                runner, herramienta, firmas_previas.get(herramienta)
            ):
                rutas.append(str(ruta))
        return tuple(rutas)

    @staticmethod
    def _log_escrito_en_esta_corrida(
        runner: DynDOLODRunner,
        herramienta: str,
        firma_previa: _FirmaDeLog,
    ) -> bool:
        """¿Los bytes del log de ``herramienta`` los escribió ESTA corrida?

        Mismo criterio que ``DynDOLODRunner._validar_completitud_de_la_corrida``
        aplica al VEREDICTO, aplicado acá a la procedencia de la RUTA. Cuatro
        desenlaces, y ninguno adivina:

        - **Sin firma previa** (``None``: no se pudo sondear antes de lanzar) ⇒ no
          hay con qué distinguir lo nuevo de lo heredado ⇒ **omitir**.
        - **No había log antes** (tupla vacía) ⇒ todo el archivo es de esta corrida.
        - **Creció y el prefijo coincide** ⇒ append DEMOSTRADO ⇒ es de esta corrida.
        - **No creció, o el prefijo cambió** ⇒ no hay bytes nuevos atribuibles ⇒
          **omitir**. Un ``mtime`` distinto sobre el mismo tamaño no prueba nada.

        Un sondeo que falla (``stat``/lectura) devuelve ``False`` y no levanta: la
        procedencia de una ruta best-effort jamás puede reemplazar al error que se
        está reportando.
        """
        if firma_previa is None:
            return False
        try:
            firma_actual = runner._firma_del_log(herramienta)
            if firma_actual is None or len(firma_actual) == 0:
                return False
            if len(firma_previa) == 0:
                return int(firma_actual[0]) > 0
            previo = int(firma_previa[0])
            if int(firma_actual[0]) <= previo:
                return False
            return runner._digest_del_prefijo(herramienta, previo) == firma_previa[1]
        except Exception:  # noqa: BLE001 — boundary de sondeo: un fallo de filesystem no es evidencia
            return False

    # ------------------------------------------------------------------
    # Journal helpers
    # ------------------------------------------------------------------

    async def _log_result(
        self,
        result: DynDOLODPipelineResult,
        preset: str,
        *,
        success: bool,
    ) -> None:
        """Registra el resultado del pipeline mediante logging estructurado.

        El outcome transaccional ya queda persistido por
        ``commit_transaction``/``mark_transaction_rolled_back``; este helper
        añade un log estructurado con detalles del pipeline para observabilidad.
        """
        logger.info(
            "DynDOLOD pipeline result",
            extra={
                "agent_id": "dyndolod-pipeline-service",
                "operation_type": ("dyndolod_pipeline_complete" if success else "dyndolod_pipeline_failed"),
                "file_path": (str(result.dyndolod_mod_path) if result.dyndolod_mod_path else ""),
                "success": success,
                "preset": preset,
                "texgen_success": (result.texgen_result.success if result.texgen_result else False),
                "dyndolod_success": (result.dyndolod_result.success if result.dyndolod_result else False),
                "errors": result.errors,
            },
        )

    async def _log_result_error(
        self,
        preset: str,
        error_msg: str,
        tx_id: int | None = None,
        rolled_back: bool | None = None,
    ) -> None:
        """Registra el resultado fallido del pipeline mediante logging estructurado.

        Gemelo de `_log_result` (éxito) en el canal de fallo: ese usa ``info`` y
        ``operation_type="dyndolod_pipeline_complete"``; este usa ``error`` y
        ``operation_type="dyndolod_pipeline_failed"`` — ninguno de los dos lleva
        `pipeline_stage`, a propósito. Es el outcome-record del run, siempre
        emitido JUNTO al `logger.error` del handler que lo llama, nunca solo: por
        construcción es una repetición mecánica del MISMO incidente que ese
        handler ya reportó con la etapa, no un fallo adicional. Sí llevaba
        `pipeline_stage` hasta la review Qodo del PR #464 ("Sobreconteo de
        señal"): CodeRabbit/Codex pedían que este registro fuera identificable
        por stage para no quedar fuera de un filtro, pero eso hacía que un
        ``COUNT(*) WHERE pipeline_stage=9`` contara 2 por cada incidente de
        dominio/inesperado — el mismo sobreconteo que "Duplicación de señal" ya
        había señalado, reintroducido por el propio fix que lo cerraba. La
        identidad correcta para filtrar este registro YA existía:
        `operation_type`.
        """
        logger.error(
            "DynDOLOD pipeline failed",
            extra={
                "agent_id": "dyndolod-pipeline-service",
                "operation_type": "dyndolod_pipeline_failed",
                "file_path": "",
                "success": False,
                "preset": preset,
                "error": error_msg,
                # tx_id sí se mantiene: sin él, este registro y el del handler que
                # lo invoca no se pueden correlacionar entre sí ni con el rollback
                # posterior (review Qodo, PR #464, "Duplicación de señal"). `None`
                # es un caso real: los llamadores sin `tx_id` explícito son paths
                # donde la TX puede no haberse abierto aún.
                "tx_id": tx_id,
                # El resultado del rollback vive acá desde la review Qodo del PR
                # #464 ("Pérdida de señal", segunda vuelta). El fix de la primera
                # vuelta adelantó el `logger.error` del handler para que
                # sobreviviera a una cancelación, y al hacerlo perdió el
                # `rolled_back=%s` que ese mensaje llevaba —se calcula después—.
                # La justificación de entonces solo cubría la rama de FALLO (si el
                # rollback queda incompleto, `_cerrar_tx_tras_rollback` emite su
                # propio warning/critical): en la rama de ÉXITO no quedaba ningún
                # registro diciendo que el rollback se confirmó, así que en los
                # logs no se distinguía "rollback confirmado" de "rollback no
                # aplicable". Este es el sitio correcto para reponerlo: el
                # outcome-record ya se emite después de calcularlo, así que no
                # reintroduce la ventana de cancelación ni re-emite el incidente.
                # `None` = el llamador no lo computa (no todos los paths lo tienen).
                "rolled_back": rolled_back,
            },
        )
