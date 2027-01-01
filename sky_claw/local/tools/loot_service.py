"""LootSortingService — LOOT load-order sorting under the distributed lock.

Audit #190 fast-follow. LOOT ``--auto-sort`` may rewrite the shared load order
(``plugins.txt`` / ``loadorder.txt`` — only when the sorted order differs, see
PR-2 below), exactly the serializable state the other mutating runners (xEdit,
Synthesis, DynDOLOD) already guard with :class:`SnapshotTransactionLock`. The
real-execution path previously called the deprecated, lock-free
``ModdingToolsAgent.run_loot``; this service closes that gap so a real sort
serializes against:

* another concurrent LOOT sort, and
* the dry-run preview chain (which snapshots and force-reverts the same load
  order) — both share :data:`LOAD_ORDER_RESOURCE_ID`.

**La lista que se juzga no es la unión.** El preflight y la validación post-run
miran los plugins activos de UNA carpeta, la que LOOT lee en esa corrida
(:meth:`LootSortingService._load_order_en_uso`). La unión de abajo existe para
cubrir: snapshot, rollback y permisos.

**Snapshot rollback (T-06):** los ``target_files`` se resuelven con
:class:`LoadOrderFileResolver` — la unión de ``plugins.txt``/``loadorder.txt``
existentes en LOCALAPPDATA (LOOT corre fuera del VFS con ``--game-path``), el
profile de MO2 y un override explícito. Un sort que lanza (timeout) o sale con
error restaura el snapshot; si no se encuentra ningún candidato (entorno no
configurado), el sort se rechaza ANTES de ejecutar LOOT: sin targets observables
no hay evidencia para atribuir ni verificar el éxito (fail-closed — review
adversarial #495; el "serialización-sola con warning" previo al T-06 reportaba
éxito sin haber podido observar nada).

**Resultado verificable (PR-2):** el veredicto es CHANGED / NO_CHANGE / FAIL
(:mod:`sky_claw.local.loot.outcome`), nunca "rc 0 ⇒ éxito" ni "ningún archivo
cambió ⇒ fallo". El gate previo mezclaba dos estados: el NO_CHANGE legítimo
(LOOT 0.29.1 no reescribe nada si el orden no cambia) y la segunda instancia
bloqueada por el mutex ``LOOT.Shell.Instance`` (sale 0 sin ordenar). Ahora los
separa el testigo de ejecución que ``LOOTRunner`` captura alrededor del proceso
(:mod:`sky_claw.local.loot.execution_witness`) más la comparación SEMÁNTICA del
load order leída antes y después dentro del mismo lock.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import pathlib
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Protocol

from sky_claw.app.db.journal_contracts import ultimo_manifiesto_loot
from sky_claw.app.db.load_order_coordination import (
    LOAD_ORDER_RESOURCE_ID,
    CutoverNoProvisionadoError,
    LoadOrderCoordination,
    LoadOrderTransaction,
    ReservaPendienteError,
)
from sky_claw.app.db.locks import (
    DistributedLockManager,
    LockAcquisitionError,
    SnapshotTransactionLock,
)
from sky_claw.app.db.rollback_veto import exception_confirms_terminality, exception_forbids_rollback
from sky_claw.app.security.path_validator import PathViolationError
from sky_claw.local.loot.binary_version import LootBinaryVersionError, read_loot_binary_version
from sky_claw.local.loot.cli import (
    DEFAULT_LOOT_INTERNAL_GAME_ID,
    LOOTConfig,
    LOOTGameIdError,
    LOOTNotFoundError,
    LOOTPreconditionError,
    LOOTRunner,
    LOOTTimeoutError,
    LOOTWorkerProtocolError,
    to_loot_cli_game_id,
)
from sky_claw.local.loot.data_root import (
    ensure_loot_data_path_exists,
    resolve_loot_data_path,
)
from sky_claw.local.loot.debug_log import LootLogFindings, read_loot_log_findings
from sky_claw.local.loot.masterlist_provision import (
    LootMasterlistError,
    MasterlistFetcher,
    MasterlistProvisionReport,
    masterlist_path,
    provision_masterlist,
)
from sky_claw.local.loot.masterlist_telemetry import (
    TelemetriaMasterlist,
    analizar_telemetria_masterlist,
)
from sky_claw.local.loot.orden_perfil import OrdenIncompatibleError
from sky_claw.local.loot.outcome import (
    ActivePluginsState,
    LoadOrderSemanticState,
    LoadOrderUnobservableError,
    LootSortFailureReason,
    LootSortOutcome,
    LootSortVerdict,
    classify_loot_sort,
    read_active_plugins_state,
    read_load_order_semantics,
)
from sky_claw.local.loot.parser import LOOTResult
from sky_claw.local.mo2.candado_de_mods import CandadoDeModsError, candado_de_mods
from sky_claw.local.mo2.load_order import LoadOrderFileResolver, LoadOrderPaths
from sky_claw.local.mo2.plugins_txt import texto_de_plugins
from sky_claw.local.tools.cierre_historial import commitear_o_avisar
from sky_claw.local.tools.loot_perfil import PerfilLoot
from sky_claw.local.tools.stage_readiness import capturar_perfil

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sky_claw.app.core.models import LootExecutionParams
    from sky_claw.app.core.path_resolver import PathResolutionService
    from sky_claw.app.db.journal import OperationJournal
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.app.security.path_validator import PathValidator
    from sky_claw.local.mo2.brokered_loot import VfsBrokerProtocol
    from sky_claw.local.mo2.vfs_attestation import VfsAttestationChallenge
    from sky_claw.local.validators.preflight import (
        PermissionsCheck,
        PreflightReport,
        PreflightService,
    )
    from sky_claw.local.validators.write_permissions import WriteAccessReport

logger = logging.getLogger(__name__)

#: Centinelas de la base de ``modlist.txt`` para la evidencia de frescura (P0-C, CodeRabbit #1183):
#: sin base (llamadores que no la pasan) se conserva la captura directa; ilegible ⇒ sin evidencia.
_SIN_BASE_DE_MODLIST = object()
_MODLIST_ILEGIBLE = object()


class LootRunnerProtocol(Protocol):
    async def sort(self, *, update_masterlist: bool = False) -> LOOTResult: ...


#: Shared lock resource id for the Skyrim load order (``plugins.txt`` /
#: ``loadorder.txt``). Used by this service AND the dry-run preview chain so a
#: real sort and a preview serialize on the load order instead of racing.

#: Default LOOT timeout in seconds. Preserves the prior ``run_loot`` allowance
#: (120s) rather than ``LOOTRunner``'s 60s default, so a slow masterlist update
#: or a large load order completing between 60 and 120s is not falsely timed out.
_DEFAULT_LOOT_TIMEOUT_SECONDS = 120

#: Prioridad al elegir el archivo cuyo orden refleja el load order: loadorder.txt
#: tiene el orden completo; plugins.txt lista los activos con marca ``*``.
_LOAD_ORDER_FILE_PRIORITY = ("loadorder.txt", "plugins.txt")


def _is_per_profile_runner(runner: object) -> bool:
    """True si *runner* declara el factory ``for_profile`` (runner VFS-aware).

    Solo ``BrokeredLootRunner``/``VfsRequiredLootRunner`` lo implementan, así que
    su presencia es lo único que certifica que el sort va a correr DENTRO de la
    USVFS. Se exige el factory también en la CLASE: ``MagicMock`` fabrica
    atributos arbitrarios, y mirar solo la instancia confundiría un mock (o un
    runner legacy) con esta extensión.

    **Fuente única de esa detección.** La consultan los dos lugares que tienen
    que coincidir:

    * :meth:`LootSortingService._ensure_loot_runner` — qué runner construir.
    * :meth:`LootSortingService._routes_through_physical_data` — si el gate de
      visibilidad (U-01) aplica.

    Si divergieran, el preflight opinaría sobre un modo de lanzamiento distinto
    del que realmente va a correr: o un ROJO falso que bloquea un sort correcto
    bajo USVFS, o el falso verde de U-01 reabierto en standalone. Tenerlo una
    sola vez es lo que hace imposible ese desfasaje (clase de defecto #1 del
    repo — ver ``AGENTS.md``).
    """
    return callable(getattr(type(runner), "for_profile", None)) and callable(getattr(runner, "for_profile", None))


# ---------------------------------------------------------------------------
# API pública de la detección de runner por perfil
# ---------------------------------------------------------------------------
# El tercer consumidor de esta detección vive fuera del módulo: la rama SIN lock
# de `run_loot_sort` (agente LLM) también tiene que rebindear el runner al perfil
# pedido antes de ordenar. Consume el alias en vez del helper privado —mismo
# criterio que `bajo_lock_de_instalacion` / `install_lock_resource_id` en
# `tools_installer` (T-31)—: un rename interno rompe el import time del paquete,
# no la corrida real. Si esta detección se duplicara allá, sería exactamente el
# desfasaje que el docstring de arriba existe para hacer imposible.
es_runner_por_perfil = _is_per_profile_runner

#: Perfil de la corrida en curso mientras corren su preflight y su post-run: el binario que se mide y los
#: plugins que se juzgan son los de ESE perfil. ``ContextVar`` y no atributo: la GUI y el agente comparten
#: la instancia del servicio y una corrida no puede pisar el perfil de la otra.
_PERFIL_DE_LA_CORRIDA: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "loot_perfil_de_la_corrida", default=None
)


@contextlib.contextmanager
def _en_la_corrida_de(perfil: str) -> Iterator[None]:
    """Deja *perfil* a la vista de los sensores mientras dure el bloque."""
    token = _PERFIL_DE_LA_CORRIDA.set(perfil)
    try:
        yield
    finally:
        _PERFIL_DE_LA_CORRIDA.reset(token)


#: Identidad de un ``LOOT.exe`` para la caché de versión: ruta, tamaño y fecha. Instalar o actualizar LOOT
#: cambia la identidad aunque la ruta sea la misma, y entonces se vuelve a medir.
_IdentidadDeLoot = tuple[str, int, int]


def _identidad_de_loot(exe: pathlib.Path) -> _IdentidadDeLoot | None:
    """Identidad del binario, o ``None`` si no existe o no se puede leer (no hay nada que recordar)."""
    try:
        estado = exe.stat()
    except OSError:
        return None
    return (str(exe), estado.st_size, estado.st_mtime_ns)


def _game_data_dir_del_runner(runner: object) -> pathlib.Path | None:
    """``Data`` del juego que el runner va a ordenar, o ``None`` si no lo declara.

    Los dos runners de producción lo exponen (``BrokeredLootRunner.game_data_dir``
    y ``LOOTRunner.game_data_dir``) y el runner es la fuente correcta: es el que
    comparten la GUI y el agente LLM. Se exige un ``Path`` real porque un
    ``MagicMock`` fabrica atributos arbitrarios. Sin él, el caso G compara sólo
    con los masters base (ver :func:`read_active_plugins_state`).
    """
    valor = getattr(runner, "game_data_dir", None)
    return valor if isinstance(valor, pathlib.Path) else None


def _loot_data_path_del_runner(runner: object) -> pathlib.Path | None:
    """Data root aislado de LOOT que usa el runner (donde vive ``LOOTDebugLog.txt``).

    Los dos runners de producción lo exponen (``BrokeredLootRunner.loot_data_path``
    y ``LOOTRunner.loot_data_path``). Se exige un ``Path`` real (un ``MagicMock``
    fabrica atributos). Sin él no se leen hallazgos del log (A4).
    """
    valor = getattr(runner, "loot_data_path", None)
    return valor if isinstance(valor, pathlib.Path) else None


def _loot_exe_del_runner(runner: object) -> pathlib.Path | None:
    """``LOOT.exe`` del runner (``LOOTRunner``/``BrokeredLootRunner.loot_exe``); ``Path`` real o ``None``."""
    valor = getattr(runner, "loot_exe", None)
    return valor if isinstance(valor, pathlib.Path) else None


def _mods_dir_del_runner(runner: object) -> pathlib.Path | None:
    """``mods/`` que el runner le monta a LOOT, o ``None`` si LOOT lee el ``Data`` físico, sin MO2.

    ``BrokeredLootRunner.mods_dir`` es la carpeta que el worker monta; ``Path`` real (un ``MagicMock``
    fabrica atributos).
    """
    valor = getattr(runner, "mods_dir", None)
    return valor if isinstance(valor, pathlib.Path) else None


def _juego_del_runner(runner: object) -> str:
    """Id interno del juego del runner; el default si no lo declara como ``str``."""
    valor = getattr(runner, "game", None)
    return valor if isinstance(valor, str) else DEFAULT_LOOT_INTERNAL_GAME_ID


def _campos_del_log(hallazgos: LootLogFindings | None) -> dict[str, Any]:
    """``loot_log`` para la respuesta, sólo si la corrida registró errores (A4)."""
    if hallazgos is None or not hallazgos.errores:
        return {}
    return {"loot_log": hallazgos.to_payload()}


def _tiene_archivo_de_activacion(paths: list[pathlib.Path]) -> bool:
    """True si algún target es un ``plugins.txt`` (la activación vive ahí)."""
    return any(path.name.lower() == "plugins.txt" for path in paths)


def _de_una_sola_carpeta(paths: list[pathlib.Path]) -> list[pathlib.Path]:
    """Los archivos de la primera carpeta con ``plugins.txt`` (o, sin ninguna, de la primera a secas).

    LOOT lee y escribe en una sola carpeta. Elegir cada archivo por separado sobre la unión podía juntar la
    activación del host con el ``loadorder.txt`` del perfil: una pareja que no existe en ningún lado.
    """
    if not paths:
        return []
    elegido = next((path for path in paths if path.name.lower() == "plugins.txt"), paths[0])
    return [path for path in paths if path.parent == elegido.parent]


def _primary_load_order_file(paths: list[pathlib.Path]) -> pathlib.Path | None:
    """Elige el archivo de load order que mejor refleja el orden de plugins.

    Dentro de la carpeta que usa la corrida (:func:`_de_una_sola_carpeta`):
    ``loadorder.txt`` primero (orden completo), luego ``plugins.txt``, y como
    último recurso el primer candidato. ``None`` si no hay ninguno.
    """
    paths = _de_una_sola_carpeta(paths)
    for preferido in _LOAD_ORDER_FILE_PRIORITY:
        for path in paths:
            if path.name.lower() == preferido:
                return path
    return paths[0] if paths else None


def _read_plugin_order(path: pathlib.Path | None) -> list[str]:
    """Lee el orden de plugins de un plugins.txt/loadorder.txt (best-effort).

    Ignora líneas vacías y comentarios (``#``) y quita la marca de activo
    (``*``), de modo que los nombres queden comparables con
    ``LOOTResult.sorted_plugins``. Devuelve ``[]`` ante cualquier problema de
    lectura/decodificación — el informe simplemente no llevará diff de orden.
    """
    if path is None:
        return []
    try:
        text = texto_de_plugins(path.read_bytes())
    except (OSError, ValueError):
        return []
    plugins: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        plugins.append(line.lstrip("*").strip())
    return plugins


@dataclass(frozen=True, slots=True)
class _EstadoDeArchivo:
    """Evidencia física de un target: presente (con metadata), ausente o ilegible.

    La distinción importa para el gate de atribución: "ausente" es un estado
    observable; "ilegible" (``stat`` falló por permisos/IO, no por ausencia) es
    NO observabilidad — indistinguible en runtime de un archivo presente cuya
    metadata no se pudo leer. Mapear "ilegible" a "ausente" (o a "cambió") es
    un falso verde: el gate nunca deduce mutación de un ``stat`` fallido
    (review adversarial #495 P1).
    """

    tipo: str  # "presente" | "ausente" | "ilegible"
    mtime_ns: int = 0
    size: int = 0


def _capturar_estado_de_un_archivo(path: pathlib.Path) -> _EstadoDeArchivo:
    """Tri-estado de un target: presente/ausente/ilegible (nunca confundidos)."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return _EstadoDeArchivo(tipo="ausente")
    except OSError:
        return _EstadoDeArchivo(tipo="ilegible")
    return _EstadoDeArchivo(tipo="presente", mtime_ns=st.st_mtime_ns, size=st.st_size)


def _capturar_estado_de_archivos(
    paths: list[pathlib.Path],
) -> dict[pathlib.Path, _EstadoDeArchivo]:
    """Telemetría física pre-sort (mtime/size) de cada target — NO clasifica.

    PR-2 corrigió la premisa previa ("LOOT reescribe plugins.txt/loadorder.txt
    incluso cuando el orden no cambia"), que es FALSA para loot/loot 0.29.1:
    ``SetLoadOrder`` sólo se alcanza por ``actionApplySort``, que
    ``handlePluginsAutoSorted`` dispara sólo si ``handlePluginsSorted`` entró en
    ``enterSortingState()`` porque ``hasLoadOrderChanged`` fue verdadero
    (``src/gui/qt/main_window.cpp:124-137,1040-1051,1596-1617,2870-2884``;
    backup + ``SetLoadOrder`` en ``src/gui/state/game/game.cpp:788-791``). En el
    NO_CHANGE legítimo ningún target cambia, así que "ningún archivo cambió" NO
    prueba no-ejecución. La atribución la da el testigo de ejecución
    (:mod:`sky_claw.local.loot.execution_witness`) y CHANGED vs NO_CHANGE lo
    decide la comparación SEMÁNTICA (:mod:`sky_claw.local.loot.outcome`). Esta
    captura queda como observabilidad (``stat`` ilegible ⇒ inobservable) y como
    dato ``load_order_rewritten`` para el rig y el diagnóstico.
    """
    return {path: _capturar_estado_de_un_archivo(path) for path in paths}


def _evaluar_evidencia(
    antes: dict[pathlib.Path, _EstadoDeArchivo],
    paths: list[pathlib.Path],
) -> tuple[bool, pathlib.Path | None]:
    """Devuelve ``(hubo_cambio, ilegible)`` comparando estado pre vs post.

    ``ilegible is not None`` → la evidencia NO es verificable (estado previo o
    final inobservable) y el caller debe fallar cerrado: nunca se deduce
    "cambió" ni "no cambió" de un ``stat`` fallido.
    """
    cambio = False
    for path in paths:
        estado_post = _capturar_estado_de_un_archivo(path)
        estado_pre = antes.get(path)
        if estado_post.tipo == "ilegible" or (estado_pre is not None and estado_pre.tipo == "ilegible"):
            return False, path
        if estado_pre is None or estado_post != estado_pre:
            cambio = True
    return cambio, None


class _LootSortFailedError(Exception):
    """Interno: un sort que no puede confirmarse como exitoso debe lanzar
    DENTRO del lock para que ``SnapshotTransactionLock.__aexit__`` restaure el
    load order; el resultado original y el veredicto FAIL (con su razón
    tipada) viajan en la excepción para armar la respuesta al caller."""

    def __init__(self, result: LOOTResult, verdict: LootSortVerdict) -> None:
        if verdict.outcome is not LootSortOutcome.FAIL:
            raise ValueError("_LootSortFailedError exige un veredicto FAIL")
        super().__init__(verdict.detail)
        self.result = result
        self.verdict = verdict


class _OrdenMO2NoConfirmadoError(_LootSortFailedError):
    """LOOT ya devolvió su resultado. Falta acreditar el orden en el organizador."""


def _mensaje_de_fallo_de_proceso(result: LOOTResult) -> str:
    """Diagnóstico mínimo accionable de un fallo: errores, stderr, stdout o rc.

    El ``strip`` evita que un stderr/stdout solo-whitespace cuente como mensaje
    visualmente vacío (review adversarial #495); LOOT GUI no imprime por consola
    (upstream main.cpp), así que el exit code es el último recurso.
    """
    return (
        "; ".join(str(e) for e in result.errors)
        or result.raw_stderr.strip()
        or result.raw_stdout.strip()
        or f"LOOT sort failed with exit code {result.return_code}."
    )


@dataclass(frozen=True, slots=True)
class _Recuperacion:
    """Qué prueba el filesystem tras un fallo dentro del lock (A1).

    Attributes:
        vetado: el restore se VETÓ por terminalidad desconocida del worker/LOOT
            (``rollback_veto.exception_forbids_rollback``): restaurar pisaría la
            escritura de un LOOT que pudo seguir vivo.
        intentado: el lock ejecutó el restore (``rollback_attempted``). No lo
            intenta con el veto ni con la lease perdida: en ese caso otra
            operación pudo escribir el load order y restaurar a ciegas la pisaría.
        probada: el lock restauró TODOS los snapshots sin veto
            (``SnapshotTransactionLock.rollback_completed``).
        sin_mutacion: la operación frenó antes de lanzar LOOT y el lock comprobó
            que el perfil sigue como al entrar: no había nada que restaurar. Solo
            ``probada`` y ``sin_mutacion`` autorizan marcar la TX del journal como
            ROLLED_BACK.
        snapshots: ``(original, snapshot)`` de cada archivo protegido, para la
            recuperación manual cuando ``probada`` es False.
    """

    vetado: bool
    intentado: bool
    probada: bool
    snapshots: tuple[tuple[str, str], ...]
    deriva: bool = False
    sin_mutacion: bool = False
    orden_mo2_sin_confirmar: bool = False

    @classmethod
    def del_lock(cls, tx: SnapshotTransactionLock) -> _Recuperacion:
        deriva = isinstance(tx, LoadOrderTransaction) and tx.rollback_vetado_por_deriva
        vetado = tx.rollback_vetoed_unknown_terminality or deriva
        return cls(
            vetado=vetado,
            deriva=deriva,
            sin_mutacion=isinstance(tx, LoadOrderTransaction) and tx.rechazo_previo_cerrado,
            intentado=tx.rollback_attempted,
            probada=tx.rollback_completed and not vetado,
            snapshots=tuple((snap.original_path, snap.snapshot_path) for snap in tx.snapshots),
        )

    def aviso(self) -> str:
        """Instrucción para el operador cuando la recuperación no quedó probada."""
        if self.probada or self.sin_mutacion or not self.snapshots:
            return ""
        if self.deriva:
            return (
                "Se detectó un cambio externo o no se pudo acreditar el perfil. Se vetó la restauración "
                "automática y se conservan los snapshots y la reserva. Revisá el perfil antes de recuperar."
            )
        if self.vetado and self.orden_mo2_sin_confirmar:
            return (
                "La sincronización con MO2 quedó sin confirmar. Se vetó la restauración automática y "
                "la operación sigue pendiente. Conservá la reserva y los snapshots. Antes de volver a "
                "ordenar, verificá el cierre de las herramientas y revisá el perfil de la copia."
            )
        if self.vetado:
            return (
                "El rollback automático se VETÓ: LOOT o su worker USVFS pudieron seguir vivos "
                "(terminalidad desconocida) y restaurar pisaría su escritura. La transacción del "
                "journal queda PENDIENTE. Verificá que no queden procesos de LOOT/usvfs, liberá la "
                "cuarentena de la instancia (`--mode vfs-quarantine`, docs/operations/recovery.md) "
                "y restaurá plugins.txt/loadorder.txt desde los snapshots indicados."
            )
        if not self.intentado:
            return (
                "El rollback automático NO se ejecutó: el lock perdió la exclusividad del load "
                "order y otra operación pudo escribir plugins.txt/loadorder.txt después de LOOT. "
                "La transacción del journal queda PENDIENTE. Verificá quién escribió último antes "
                "de restaurar desde los snapshots indicados: restaurar a ciegas podría pisar ese "
                "cambio."
            )
        return (
            "El rollback quedó INCOMPLETO: no se pudieron reinstalar todos los snapshots. La "
            "transacción del journal queda PENDIENTE; restaurá plugins.txt/loadorder.txt a mano "
            "desde los snapshots indicados antes de volver a ordenar."
        )


def _aplicar_recuperacion(response: dict[str, Any], recuperacion: _Recuperacion | None) -> None:
    """Agrega la evidencia de recuperación a una respuesta FAIL (A1)."""
    if recuperacion is None:
        return
    response["rollback_vetoed"] = recuperacion.vetado
    aviso = recuperacion.aviso()
    if not aviso:
        return
    response["snapshots"] = [
        {"original_path": original, "snapshot_path": snapshot} for original, snapshot in recuperacion.snapshots
    ]
    for clave in ("message", "outcome_detail", "logs"):
        previo = response.get(clave)
        response[clave] = f"{previo} {aviso}" if previo else aviso


#: Qué decirle al operador cuando una corrida anterior dejó la reserva de load-order pendiente (rig MVP 10/12, P24).
MENSAJE_RESERVA_PENDIENTE = (
    "Una corrida anterior de LOOT quedó sin cerrar y el orden de carga sigue reservado. Antes de recuperarlo, "
    "confirmá en el Administrador de tareas que no queda ningún LOOT ni «SkyClawApp.exe --vfs-worker», y que "
    "plugins.txt y loadorder.txt del perfil están como los querés (si no, restauralos desde los snapshots que "
    "guardó Sky-Claw). Después usá «Recuperar orden de carga»."
)


def _respuesta_de_fallo(
    reason: LootSortFailureReason,
    message: str,
    *,
    recuperacion: _Recuperacion | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """Respuesta FAIL de las rutas sin resultado de proceso (PR-2).

    Única fábrica de esas respuestas: garantiza ``outcome``/``failure_reason``
    en TODAS (``test_toda_salida_de_sort_load_order_lleva_outcome`` lo ancla
    por AST: ningún ``return`` de ``sort_load_order`` puede armar su dict a mano).
    ``recuperacion`` (A1) suma ``rollback_vetoed`` y, si el filesystem no probó
    la recuperación, los snapshots y la instrucción para el operador.
    """
    response: dict[str, Any] = {
        "status": "error",
        "success": False,
        "message": message,
        "logs": message,
        "outcome": LootSortOutcome.FAIL.value,
        "failure_reason": reason.value,
        "outcome_detail": message,
    }
    response.update(extra)
    _aplicar_recuperacion(response, recuperacion)
    return response


def _detalle_de_timeout(exc: LOOTTimeoutError, hallazgos: LootLogFindings | None = None) -> str:
    """Diagnóstico de TIMEOUT sin afirmar una causa que no se observó (PR-2).

    Enumera los caminos de loot/loot 0.29.1 que dejan ``--auto-sort`` sin salir
    solo y que los settings gestionados NO neutralizan; con la evidencia
    disponible no se distinguen entre sí. "First-Time Tips" (``lastVersion``),
    el modal de NO_CHANGE y el mensaje del update check ya no figuran: se
    siembran antes de cada corrida (``headless_settings``).
    """
    return (
        f"LOOT no terminó dentro de {exc.timeout}s y fue detenido. La evidencia disponible no "
        "distingue la causa: un diálogo modal (fallo de sort main_window.cpp:1585, load order "
        "ambiguo main_window.cpp:1655/2357, error al actualizar masterlist/prelude "
        "main_window.cpp:1291-1292), mensajes de error (p. ej. de plugins) que cancelan el "
        "auto-sort o el auto-cierre (main_window.cpp:2835-2845/2878-2880) o un sort más lento "
        "que el timeout."
    ) + _resumen_del_log(hallazgos)


def _resumen_del_log(hallazgos: LootLogFindings | None) -> str:
    """Frase con lo que registró el log de ESTA corrida (A4), o vacía."""
    if hallazgos is None or not hallazgos.errores:
        return ""
    citadas = hallazgos.fatales or hallazgos.errores[-3:]
    return " El log de LOOT de esta corrida registra: " + " | ".join(citadas[:3])


class _ActionManifestError(Exception):
    """Interno (T-26): la emisión del manifiesto de vuelo falló. Se lanza DENTRO
    del lock (antes de mutar) para que el sort NO proceda sin manifiesto — la
    caja negra no es opcional cuando el journal está cableado."""


class LootSortingService:
    """Run LOOT's load-order sort under the shared distributed lock.

    Dependencies are injected (DI). ``loot_runner`` is built lazily from
    ``path_resolver`` on first use because tool paths may be unconfigured at
    construction time (mirrors ``SynthesisPipelineService._ensure_*``); it can
    also be injected directly for tests.
    """

    RESOURCE_ID: str = LOAD_ORDER_RESOURCE_ID
    AGENT_ID: str = "loot-sorting-service"

    def __init__(
        self,
        *,
        lock_manager: DistributedLockManager | None = None,
        snapshot_manager: FileSnapshotManager,
        path_resolver: PathResolutionService | None = None,
        path_validator: PathValidator | None = None,
        loot_exe: pathlib.Path | None = None,
        timeout: int = _DEFAULT_LOOT_TIMEOUT_SECONDS,
        loot_runner: LootRunnerProtocol | None = None,
        load_order_resolver: LoadOrderFileResolver | None = None,
        preflight: PreflightService | None = None,
        mo2_root: pathlib.Path | None = None,
        profile: str | None = None,
        journal: OperationJournal | None = None,
        vfs_broker: VfsBrokerProtocol | None = None,
        vfs_instance_id: str = "portable-main",
        require_vfs: bool = False,
        masterlist_fetcher: MasterlistFetcher | None = None,
    ) -> None:
        # PR-B: egress del daemon para proveer masterlist/prelude (updateMasterlist=false).
        # None = superficie sin red cableada: sólo vale una copia previa vigente.
        self._masterlist_fetcher = masterlist_fetcher
        self._lock_manager = lock_manager
        self._snapshot_manager = snapshot_manager
        self._path_resolver = path_resolver
        self._path_validator = path_validator
        self._loot_exe = loot_exe
        self._timeout = timeout
        self._loot_runner = loot_runner
        self._load_order_resolver = load_order_resolver
        self._preflight = preflight
        # Hint para el preflight en call sites sin path_resolver (agente):
        # la raíz de la instancia MO2 ya conocida por el caller.
        self._mo2_root = mo2_root
        # Hint de perfil en call sites sin path_resolver (agente): el perfil de
        # ESTA corrida —el mismo que ``params.profile_name`` lleva a
        # ``_ensure_loot_runner``— para que el resolver lea
        # ``profiles/<perfil>/`` y la evidencia del sort quede bajo el perfil
        # que el guard de grass exige. Sin hint el resolver caía a "Default"
        # aunque el perfil activo fuera otro (A3, #1176 / §R7.5.15).
        self._profile = profile
        # T-26 (ADR 0002): cuando el journal está cableado, el sort emite un
        # ActionManifest ANTES de mutar. Opcional para no romper callers legacy.
        self._journal = journal
        self._vfs_broker = vfs_broker
        self._vfs_instance_id = vfs_instance_id
        self._require_vfs = require_vfs
        self._brokered_runners: dict[str, LootRunnerProtocol] = {}
        # Caché de la versión de LOOT por IDENTIDAD del binario (revisión adversarial PR #1192): el servicio
        # vive toda la sesión y la versión decide el rojo compuesto del preflight (enlaces + LOOT <0.29).
        # Sólo se recuerda una versión CONFIRMADA: un «desconocido» se vuelve a medir en la próxima corrida.
        self._versiones_de_loot: dict[_IdentidadDeLoot, tuple[int, int, int]] = {}
        # T-21: resolver de fuentes compartido con el validador post-run; lo
        # setea _ensure_preflight (None hasta entonces o con preflight inyectado).
        self._sources_resolver = None

    def _ensure_preflight(self) -> PreflightService | None:
        """Construye perezosamente el preflight con las piezas disponibles.

        Review Codex PR #239 (P1): los call sites de producción no inyectaban
        ``preflight``, así que el guard era un no-op fuera de los tests — la
        construcción perezosa protege a todos sin cambiarlos. Usa las rutas
        CRUDAS (P2): las resueltas siguen los symlinks y borran exactamente lo
        que el VfsHealthChecker necesita inspeccionar. Review PR #240: también
        cubre el call site del agente (sin path_resolver, con ``mo2_root``/
        ``loot_exe``), cae al auto-detect de MO2 cuando el env no está, espeja
        el fallback ``loot.exe`` del runner, y solo enumera ``mods/`` cuando
        la ruta tiene contraparte validada por el sandbox.
        """
        if self._preflight is not None:
            return self._preflight

        # Import perezoso: validators.preflight (y los builders compartidos que
        # llegan a él) alcanzan tools._process vía loot.version; importarlos a
        # nivel módulo desde tools/ podría ciclar.
        from sky_claw.local.validators.preflight import PreflightService
        from sky_claw.local.validators.preflight_sensors import (
            build_modlist_sensors,
            build_overwrite_sensor,
            build_vfs_sensor,
            build_vfs_visibility_sensor,
        )

        raw_game: pathlib.Path | None = None
        raw_mo2: pathlib.Path | None = None
        mo2_validated = False
        # MODS_DIR declarado de la instancia resuelta (``mod_directory`` puede
        # vivir fuera de <datos>/mods; enumerar el default sería un scan ciego).
        mods_dir: pathlib.Path | None = None

        if self._path_resolver is not None:
            raw_game = self._path_resolver.get_skyrim_path_raw()
            # Raíz de DATOS validada (no instalación): mods/overwrite del
            # preflight cuelgan de la instancia. Es también el raw (no existe
            # representación cruda sin resolver de la metadata).
            raw_mo2 = self._path_resolver.get_mo2_instance_data_root()
            if raw_mo2 is not None:
                mo2_validated = True
                mods_dir = self._path_resolver.get_mo2_mods_path_best_effort()
            elif self._path_resolver.has_explicit_mo2_install_selection():
                # Hint presente pero inválido: prohibido degradar a detectar
                # otra instalación (la selección explícita invalidada no es
                # vía libre para B).
                mo2_validated = False
            else:
                # Sin MO2_PATH, el Supervisor puede resolver la instancia por
                # auto-detección; ese candidato ya viene resuelto (pierde
                # symlinks de ancestros) pero sí permite ver mods enlazados.
                raw_mo2 = self._path_resolver.detect_mo2_path()
                mo2_validated = raw_mo2 is not None

        if raw_mo2 is None and self._mo2_root is not None:
            raw_mo2 = self._mo2_root
            mo2_validated = True  # raíz provista por el caller (instancia MO2 real)

        # Builder compartido (T-16d): rutas CRUDAS, guard de "al menos una raíz".
        vfs_checker = build_vfs_sensor(
            raw_game=raw_game,
            raw_mo2=raw_mo2,
            scan_mods_dir=mo2_validated,
            mods_dir=mods_dir,
        )

        # T-30w/T-21: el resolver de fuentes de plugins se comparte entre los
        # sensores de modlist y el check de headers del validador post-run.
        sources_resolver = self._build_sources_resolver(raw_mo2, mo2_validated, mods_dir)
        self._sources_resolver = sources_resolver

        # T-30w (builder compartido T-16d): cablear los sensores de
        # masters/límites cuando las fuentes de plugins son resolubles. Si no lo
        # son, quedan en None → el semáforo reporta "no configurado" en vez de
        # mentir verde (regla de honestidad).
        masters_check, limits_check = build_modlist_sensors(sources_resolver)

        # T-30·3 (builder compartido T-16d): sensor de overwrite sucio. Solo
        # requiere una raíz MO2 validada (el overwrite es <mo2>/overwrite, fuera
        # del árbol del perfil), así que se cablea aparte de los de modlist.
        overwrite_dir = raw_mo2 / "overwrite" if (mo2_validated and isinstance(raw_mo2, pathlib.Path)) else None
        overwrite_check = build_overwrite_sensor(overwrite_dir)

        # T-30·4: sensor de permisos de escritura sobre las rutas que ESTE
        # Ritual (el sort de LOOT) reescribe — los dirs de los archivos de load
        # order resueltos, no rutas de otros rituales (review Codex #256).
        permissions_check = self._build_permissions_check()

        # U-01: ¿el modlist del perfil se ve en el Data que LOOT va a leer? Sin
        # este sensor, un run standalone (sin heredar la USVFS de MO2) ordena el
        # juego base y reporta verde. Reusa el resolver de fuentes ya armado.
        #
        # SOLO aplica al lanzamiento STANDALONE: el sensor mide el Data FÍSICO, y
        # con broker LOOT corre DENTRO de la USVFS (`BrokeredLootRunner`), donde
        # ve los mods virtualizados que ese Data no tiene. Medirlo ahí daría un
        # ROJO falso que bloquea un sort correcto — exactamente el falso positivo
        # que este sensor existe para evitar. El modo de lanzamiento es una
        # PRECONDICIÓN del sensor, no un detalle del caller: sin él, la medición
        # no significa nada. Con `None` el checkpoint sale "no configurado" —
        # honesto: no se midió (lección #250).
        #
        # "vfs_broker configurado" no prueba "USVFS en uso" (review CodeRabbit,
        # posterior a 134d9e0): un `loot_runner` inyectado sin `for_profile` hace
        # que `_ensure_loot_runner` devuelva ESE runner y jamás toque el broker.
        # `_routes_through_physical_data` espeja esa misma decisión para que el
        # gate no pueda desincronizarse de lo que el sort va a ejecutar de verdad.
        visibility_check = (
            build_vfs_visibility_sensor(
                game=self._path_resolver.get_skyrim_path() if self._path_resolver is not None else None,
                sources_resolver=sources_resolver,
            )
            if self._routes_through_physical_data()
            else None
        )

        # La versión de LOOT la mide el servicio, no el preflight: sobre el binario que el runner de la
        # corrida VA a lanzar (``_exe_de_loot_para_el_preflight``) y con caché por identidad. El preflight
        # no cachea (``cachear_version=False``): con el servicio vivo toda la sesión, una caché de por vida
        # dejaba la decisión vieja tras instalar o actualizar LOOT. Revisión adversarial PR #1192.
        self._preflight = PreflightService(
            vfs_checker=vfs_checker,
            loot_version_detector=self._detectar_version_de_loot,
            cachear_version=False,
            masters_check=masters_check,
            limits_check=limits_check,
            overwrite_check=overwrite_check,
            permissions_check=permissions_check,
            visibility_check=visibility_check,
        )
        return self._preflight

    async def _exe_de_loot_para_el_preflight(self) -> pathlib.Path | None:
        """El ``LOOT.exe`` que va a lanzar el sort de ESTA corrida: una sola fuente con el lanzamiento.

        Con un runner VFS-aware (producción: ``BrokeredLootRunner`` o la guardia rearmable de ``AppContext``)
        contesta el runner del perfil de la corrida, que eligió su binario con las rutas vigentes
        (``LOOT_EXE``, la config, la CLI o la instancia de MO2). Antes el preflight sólo miraba ``LOOT_EXE``
        y caía a un ``loot.exe`` desnudo: versión desconocida y el rojo compuesto desaparecía. Un runner
        ya armado sin ``for_profile`` (``LOOTRunner``) declara su ``loot_exe``. Sin runner todavía, la misma
        cadena que usa ``_ensure_loot_runner`` para armarlo. ``None`` = no hay binario que medir.
        """
        runner: object | None = self._loot_runner
        if runner is not None and _is_per_profile_runner(runner):
            perfil = _PERFIL_DE_LA_CORRIDA.get() or self._profile or "Default"
            runner = self._ensure_loot_runner(perfil)
            efectivo = getattr(type(runner), "loot_exe_efectivo", None)
            if callable(efectivo):
                resultado = await efectivo(runner)
                return resultado if isinstance(resultado, pathlib.Path) else None
            return _loot_exe_del_runner(runner)
        declarado = _loot_exe_del_runner(runner) if runner is not None else None
        if declarado is not None:
            return declarado
        resuelto = self._path_resolver.get_loot_exe() if self._path_resolver is not None else None
        return self._loot_exe or resuelto or pathlib.Path("loot.exe")

    async def _detectar_version_de_loot(self) -> tuple[int, int, int] | None:
        """Versión del LOOT de esta corrida, cacheada por identidad del binario (ruta, tamaño, fecha).

        Lee el ``VERSIONINFO`` del PE (no lanza el proceso). El mismo binario no se vuelve a medir; uno
        instalado o actualizado sí. Una versión desconocida no se recuerda: la próxima corrida mide de nuevo.
        """
        from sky_claw.local.loot.version import detect_loot_version

        exe = await self._exe_de_loot_para_el_preflight()
        if exe is None:
            return None
        identidad = await asyncio.to_thread(_identidad_de_loot, exe)
        if identidad is not None and identidad in self._versiones_de_loot:
            return self._versiones_de_loot[identidad]
        version = await detect_loot_version(exe)
        if identidad is not None and version is not None:
            self._versiones_de_loot[identidad] = version
        return version

    def _build_permissions_check(self) -> PermissionsCheck | None:
        """Construye el closure del sensor de permisos de escritura (T-30·4).

        Prueba escritura exactamente en lo que ESTE Ritual reescribe: los
        directorios de los archivos de load order resueltos —
        ``plugins.txt``/``loadorder.txt`` en LOCALAPPDATA, el perfil de MO2 y
        overrides — la misma unión que ``target_files`` snapshotea. Acotarlo a lo
        que LOOT toca evita falsos rojos por un ``Data``/``overwrite`` de solo
        lectura que no afectan al sort, e incluye LOCALAPPDATA/overrides que un
        target por-directorio de MO2 no cubría (review Codex #256). El perfil ya
        viene validado por ``LoadOrderFileResolver`` (no se re-arma la ruta acá,
        así se evita el traversal de un ``MO2_PROFILE`` con ``..``). El closure
        re-resuelve por run (freshness); sin archivos resolubles → ``None`` → el
        semáforo dice "no configurado" (no miente verde).
        """
        if not self._ensure_load_order_resolver().resolve().files:
            return None
        from sky_claw.local.validators.write_permissions import WritePermissionsChecker

        def _permissions() -> WriteAccessReport:
            files = self._ensure_load_order_resolver().resolve().files
            seen: set[pathlib.Path] = set()
            targets: list[pathlib.Path] = []
            for load_order_file in files:
                parent = load_order_file.parent
                if isinstance(parent, pathlib.Path) and parent not in seen:
                    seen.add(parent)
                    targets.append(parent)
            return WritePermissionsChecker(targets=targets).check()

        return _permissions

    def _build_sources_resolver(
        self,
        raw_mo2: pathlib.Path | None,
        mo2_validated: bool,
        mods_dir: pathlib.Path | None = None,
    ):
        """Closure que re-resuelve las fuentes de plugins en cada llamada.

        Compartido por los sensores de modlist (T-30w) y el check de headers
        del post-run (T-21). Re-resolver por llamada evita quedar con un
        snapshot viejo: si el usuario instala/activa plugins después del
        primer sort, las corridas siguientes ven el estado nuevo (review
        Codex #252).
        """
        from sky_claw.local.mo2.plugin_sources import modlist_junto_a, resolve_plugin_sources

        game_data_dir: pathlib.Path | None = None
        if self._path_resolver is not None:
            skyrim = self._path_resolver.get_skyrim_path()
            # isinstance defiende de resolvers mockeados que devuelven no-Path.
            if isinstance(skyrim, pathlib.Path):
                game_data_dir = skyrim / "Data"

        mo2_ok = mo2_validated and isinstance(raw_mo2, pathlib.Path)
        # El MODS_DIR DECLARADO (pasado por el caller, `mod_directory` puede
        # vivir fuera de <datos>/mods) manda sobre el default; la coacción
        # isinstance defiende de resolvers mockeados y conserva el default
        from sky_claw.app.core.path_resolver import MODS_DIR_UNAVAILABLE

        if mods_dir is MODS_DIR_UNAVAILABLE:
            mo2_mods_dir = None
        elif mo2_ok and isinstance(mods_dir, pathlib.Path):
            mo2_mods_dir = mods_dir
        else:
            mo2_mods_dir = raw_mo2 / "mods" if mo2_ok else None
        mo2_overwrite_dir = raw_mo2 / "overwrite" if mo2_ok else None

        # Los dos archivos aportan información distinta: plugins.txt da la
        # activación explícita (activos con `*`) y loadorder.txt el orden del
        # perfil. Se pasan por separado; preferir uno y descartar el otro hacía
        # que los masters oficiales implícitos se leyeran como deshabilitados
        # (#585). Usar solo loadorder.txt también daría falsos rojos por
        # plugins inactivos (review #252). La selección se rehace por llamada
        # (vigencia): archivos que aparecen/desaparecen tras construir el
        # preflight cacheado se reflejan en la corrida siguiente.
        def _resolve():
            mo2_root = raw_mo2 if mo2_ok else None
            load_order_files = self._load_order_en_uso(mo2_root)
            plugins_file = next((f for f in load_order_files if f.name.lower() == "plugins.txt"), None)
            order_file = next((f for f in load_order_files if f.name.lower() == "loadorder.txt"), None)
            if plugins_file is None and order_file is None:
                # Resolver con nombres inesperados: fallback histórico.
                plugins_file = _primary_load_order_file(load_order_files)
            return resolve_plugin_sources(
                game_data_dir=game_data_dir,
                mo2_mods_dir=mo2_mods_dir,
                mo2_overwrite_dir=mo2_overwrite_dir,
                plugins_file=plugins_file,
                order_file=order_file,
                # Fuera de MO2 la lista sale de %LOCALAPPDATA%, que no tiene modlist.txt: sin
                # buscarlo también en el perfil no se sabría qué copia de un plugin gana.
                modlist_file=modlist_junto_a(*load_order_files, *self._load_order_del_perfil(mo2_root)),
            )

        return _resolve

    def _load_order_en_uso(self, mo2_root: pathlib.Path | None) -> list[pathlib.Path]:
        """Los archivos de load order que LOOT lee en ESTA corrida: lo que se juzga, no lo que se cubre.

        * Dentro de MO2: sólo el perfil de la corrida. El worker se lo pasa a LOOT como ``local_path``, así
          que ni ``%LOCALAPPDATA%`` ni un ``explicit_dir`` participan. Si falta no se juzga otra en su
          lugar: los sensores ven a lo sumo los masters oficiales y la corrida se rechaza antes de LOOT.
        * Standalone: la primera carpeta de la unión, que ya viene en ese orden: el ``explicit_dir``
          declarado, ``%LOCALAPPDATA%`` (lo que lee un LOOT sin ``local_path``) y al final el perfil.
        """
        if self._routes_through_physical_data():
            return _de_una_sola_carpeta(list(self._ensure_load_order_resolver().resolve().files))
        return self._load_order_del_perfil(mo2_root)

    def _load_order_del_perfil(self, mo2_root: pathlib.Path | None) -> list[pathlib.Path]:
        """Los archivos del perfil de la corrida, buscados igual que los buscan los runners.

        ``mo2_root`` es la MISMA raíz de datos de la que cuelgan los ``mods`` que se revisan.
        """
        try:
            resolver = LoadOrderFileResolver(mo2_root=mo2_root, profile=self._perfil_a_juzgar(), solo_perfil=True)
        except PathViolationError:
            logger.warning("LOOT: el nombre del perfil no es válido; sus plugins no se revisan.")
            return []
        return list(resolver.resolve().files)

    def _perfil_a_juzgar(self) -> str:
        """El perfil del pedido en curso; fuera de una corrida, el de la sesión."""
        perfil = _PERFIL_DE_LA_CORRIDA.get() or self._profile
        if perfil is None and self._path_resolver is not None:
            perfil = self._path_resolver.get_active_profile()
        # isinstance defiende de resolvers mockeados que devuelven no-str.
        return perfil if isinstance(perfil, str) else "Default"

    def _ensure_load_order_resolver(self) -> LoadOrderFileResolver:
        """Construye perezosamente el resolver de la UNIÓN de load order: lo que se cubre con snapshot,
        rollback y permisos. Para juzgar los plugins activos va :meth:`_load_order_en_uso`.

        Mismo patrón que ``_ensure_loot_runner``: MO2 root/profile del path resolver si están
        configurados; LOCALAPPDATA lo toma el resolver de su entorno.

        Precedencia del perfil (A3, #1176): el hint ``profile`` de la corrida
        (el mismo que viaja al runner vía ``params.profile_name``) manda sobre
        el perfil activo del ``path_resolver`` —igual que ``explicit_dir``
        manda sobre el env en ``LoadOrderFileResolver``—; sin ninguno de los
        dos, ``"Default"``.
        """
        if self._load_order_resolver is not None:
            return self._load_order_resolver

        mo2_root: pathlib.Path | None = None
        profile = self._profile if self._profile is not None else "Default"
        if self._path_resolver is not None:
            # Raíz de DATOS: el resolver de load order lee profiles/<perfil>/.
            mo2_root = self._path_resolver.get_mo2_instance_data_root()
            if mo2_root is not None and self._profile is None:
                profile = self._path_resolver.get_active_profile()

        # Call site del agente (sin path_resolver): usar el mo2_root provisto por
        # el caller para encontrar el plugins.txt del profile (review Copilot #252).
        # isinstance defiende de un mo2_root mockeado (no-Path) en tests.
        if mo2_root is None and isinstance(self._mo2_root, pathlib.Path):
            mo2_root = self._mo2_root

        self._load_order_resolver = LoadOrderFileResolver(mo2_root=mo2_root, profile=profile)
        return self._load_order_resolver

    def _routes_through_physical_data(self) -> bool:
        """¿El runner que ``_ensure_loot_runner`` va a devolver lee el ``Data``
        físico, en vez de correr bajo la USVFS del broker?

        Espeja el mismo árbol de decisión de ``_ensure_loot_runner`` sin
        construir el runner real (esto se evalúa en el preflight, antes de
        que exista un job): un ``loot_runner`` inyectado SIN ``for_profile``
        gana siempre, ignorando ``_vfs_broker`` por completo — solo
        ``BrokeredLootRunner``/``VfsRequiredLootRunner`` implementan esa
        fábrica, así que su presencia es lo único que certifica que el
        runner es VFS-aware. Sin runner inyectado, decide el broker.
        """
        if self._loot_runner is not None:
            return not _is_per_profile_runner(self._loot_runner)
        return self._vfs_broker is None

    def _ensure_loot_runner(self, profile: str = "Default") -> LootRunnerProtocol:
        """Lazily build the LOOTRunner, resolving the LOOT exe + game path on first use.

        The LOOT executable is taken from (in order) the injected ``loot_exe``,
        the path resolver (``LOOT_EXE``), then a bare ``loot.exe`` last resort —
        so a configured/discovered install is honored instead of always assuming
        ``loot.exe`` is on the cwd/PATH.
        """
        if self._loot_runner is not None:
            # La detección vive en _is_per_profile_runner (fuente única): este
            # predicado y el de _routes_through_physical_data TIENEN que decidir
            # lo mismo, o el gate de visibilidad opinaría sobre otro modo de
            # lanzamiento que el real.
            if not _is_per_profile_runner(self._loot_runner):
                return self._loot_runner
            cached = self._brokered_runners.get(profile)
            if cached is None:
                cached = self._loot_runner.for_profile(profile)  # type: ignore[attr-defined]
                self._brokered_runners[profile] = cached
            return cached

        if self._vfs_broker is not None:
            cached = self._brokered_runners.get(profile)
            if cached is not None:
                return cached
            if self._path_resolver is None:
                raise LOOTNotFoundError("Cannot run LOOT under USVFS: no path_resolver configured.")
            game_path = self._path_resolver.get_skyrim_path()
            try:
                data_root = self._path_resolver.get_mo2_instance_data_root_estricto()
                mods_dir = self._path_resolver.get_mo2_mods_path()
            except RuntimeError as exc:
                raise LOOTNotFoundError(f"Cannot run LOOT under USVFS: {exc}") from exc

            install_root = self._path_resolver.get_mo2_path()
            loot_exe = self._loot_exe or self._path_resolver.get_loot_exe()
            if game_path is None or data_root is None or install_root is None or loot_exe is None:
                raise LOOTNotFoundError("Cannot run LOOT under USVFS: MO2, Skyrim or LOOT path is not configured.")
            from sky_claw.local.mo2.brokered_loot import BrokeredLootRunner

            resolver = LoadOrderFileResolver(mo2_root=data_root, profile=profile, solo_perfil=True)
            # PR-1: resolver LOOT data root propiedad de Sky-Claw
            try:
                loot_data_path = resolve_loot_data_path(
                    instance_id=self._vfs_instance_id,
                    profile=profile,
                    base_dir=None,
                    game_path=game_path,
                    loot_exe=loot_exe,
                    mods_dir=mods_dir,
                    data_root=data_root,
                )
                ensure_loot_data_path_exists(loot_data_path)
            except Exception as exc:
                if self._require_vfs:
                    raise LOOTNotFoundError(f"F8 guard / PR-1: no se pudo resolver loot_data_path: {exc}") from exc
                loot_data_path = None
            runner = BrokeredLootRunner(
                broker=self._vfs_broker,
                instance_id=self._vfs_instance_id,
                install_root=install_root,
                data_root=data_root,
                mods_dir=mods_dir,
                profile=profile,
                game_data_dir=game_path / "Data",
                loot_exe=loot_exe,
                timeout=self._timeout,
                mutation_targets=lambda: tuple(resolver.resolve().files),
                loot_data_path=loot_data_path,
            )
            self._brokered_runners[profile] = runner
            return runner

        if self._require_vfs:
            raise LOOTNotFoundError(
                "F8 guard: LOOT requiere un VfsExecutionBroker conectado a MO2/USVFS; "
                "se rechazó el subprocess standalone."
            )

        if self._path_resolver is None:
            raise LOOTNotFoundError("Cannot run LOOT: no loot_runner injected and no path_resolver configured.")

        game_path = self._path_resolver.get_skyrim_path()
        if game_path is None:
            raise LOOTNotFoundError("Cannot run LOOT: SKYRIM_PATH is not configured.")

        loot_exe = self._loot_exe or self._path_resolver.get_loot_exe() or pathlib.Path("loot.exe")

        self._loot_runner = LOOTRunner(
            LOOTConfig(loot_exe=loot_exe, game_path=game_path, timeout=self._timeout),
            path_validator=self._path_validator,
        )
        return self._loot_runner

    async def respuesta_si_no_puede_correr(self, params: LootExecutionParams | None = None) -> dict[str, Any] | None:
        """H-6: la respuesta FAIL si esta corrida no puede servirse; ``None`` si puede.

        Dos preguntas, en orden. La primera es la que ``sort_load_order`` se hace al empezar
        (``_ensure_loot_runner``: LOOT sin configurar, Skyrim sin ruta, guardia F8 sin broker). La segunda
        es la del broker (``motivo_si_el_backend_no_puede_servir`` del runner): instancia en cuarentena o
        bridge de MO2 sin conectar, que ``submit`` rechazaría después de la aprobación. Preguntar antes no
        cambia el desenlace: sólo evita pedirle al operador que apruebe una corrida que va a fallar. No
        mira el disco ni el VFS: eso sigue siendo del preflight y de la atestación.
        """
        profile = str(getattr(params, "profile_name", "Default"))
        try:
            runner = self._ensure_loot_runner(profile)
        except LOOTNotFoundError as exc:
            logger.error("LOOT runner unavailable: %s", exc)
            return _respuesta_de_fallo(LootSortFailureReason.PRECONDITION_FAILED, str(exc))
        # Sólo si la CLASE del runner lo declara (mismo criterio que ``mutation_targets``): un doble
        # ``MagicMock`` inventa cualquier atributo y su retorno no es awaitable.
        declarado = getattr(type(runner), "motivo_si_el_backend_no_puede_servir", None)
        consultar = getattr(runner, "motivo_si_el_backend_no_puede_servir", None)
        if not callable(declarado) or not callable(consultar):
            return None
        motivo = await consultar()
        if motivo is None:
            return None
        logger.error("LOOT backend unavailable: %s", motivo)
        return _respuesta_de_fallo(
            LootSortFailureReason.PRECONDITION_FAILED, f"LOOT no puede correr bajo MO2: {motivo}"
        )

    async def prepare_vfs_attestation(
        self,
        params: LootExecutionParams | None = None,
    ) -> VfsAttestationChallenge | None:
        """Captura el fingerprint antes del HITL sin mantener un worker vivo."""
        profile = str(getattr(params, "profile_name", "Default"))
        runner = self._ensure_loot_runner(profile)
        prepare = getattr(runner, "prepare_attestation", None)
        if prepare is None:
            return None
        challenge = await prepare()
        return challenge

    def clear_vfs_attestation(self, params: LootExecutionParams | None = None) -> None:
        """Descarta el preview de esta invocación, incluso si HITL deniega o cancela."""
        profile = str(getattr(params, "profile_name", "Default"))
        runner = self._brokered_runners.get(profile)
        if runner is None and self._loot_runner is not None:
            declared_factory = getattr(type(self._loot_runner), "for_profile", None)
            if not callable(declared_factory):
                runner = self._loot_runner
        if runner is None:
            return
        clear = getattr(runner, "clear_prepared_attestation", None)
        if callable(clear):
            clear()

    async def _resolve_load_order_for_runner(self, runner: LootRunnerProtocol) -> LoadOrderPaths:
        """Usa los targets del perfil VFS; runners legacy conservan el resolver actual."""
        declared_provider = getattr(type(runner), "mutation_targets", None)
        provider = getattr(runner, "mutation_targets", None)
        if callable(declared_provider) and callable(provider):
            targets = await asyncio.to_thread(provider)
            if not isinstance(targets, tuple) or any(not isinstance(path, pathlib.Path) for path in targets):
                raise TypeError("mutation_targets del runner VFS debe devolver tuple[Path, ...]")
            return LoadOrderPaths(
                files=tuple(path.resolve() for path in targets),
                sources=("vfs_profile",),
            )
        return self._ensure_load_order_resolver().resolve()

    def _mods_quietos(self, runner: LootRunnerProtocol) -> contextlib.AbstractAsyncContextManager[None]:
        """Mientras LOOT ordena, nadie cambia los mods que está leyendo.

        Se toma por la carpeta que el runner monta. Si no declara ninguna, LOOT lee el ``Data`` físico y
        los mods de MO2 no intervienen: no hay nada que cuidar.
        """
        mods_dir = _mods_dir_del_runner(runner)
        return contextlib.nullcontext() if mods_dir is None else candado_de_mods(self._lock_manager, mods_dir)

    async def sort_load_order(
        self,
        params: LootExecutionParams | None = None,
        *,
        update_masterlist: bool | None = None,
        override_preflight: bool = False,
    ) -> dict[str, Any]:
        """Sort the load order under the load-order lock.

        Always returns a serializable ``dict`` for known failure modes (lock
        contention, missing LOOT, timeout) so the caller can forward it verbatim
        instead of propagating an exception.

        ``update_masterlist`` takes precedence when given (the agent tool passes
        ``False`` to preserve its no-network behavior); otherwise it falls back
        to ``params.update_masterlist`` (LootExecutionParams default is True).

        Un preflight en ROJO (T-15: p.ej. symlinks + LOOT <0.29, el escenario
        de LOOT ciego ante el VFS) bloquea el sort salvo ``override_preflight``
        explícito (flujo HITL); el reporte viaja en la respuesta.

        PR-2 — contrato de resultado verificable. TODA respuesta lleva
        ``outcome`` (``"changed"`` | ``"no_change"`` | ``"fail"``); FAIL además
        ``failure_reason`` tipado (:class:`LootSortFailureReason`). Compatibilidad:
        CHANGED y NO_CHANGE → ``success=True``/``status="success"``/``message=""``
        (canon del repo: message vacío en éxito; el texto humano va en
        ``outcome_detail``); FAIL → ``success=False``/``status="error"``. El
        veredicto lo decide :func:`classify_loot_sort` con el testigo de
        ejecución que transporta el runner y el estado semántico del load order
        leído ANTES y DESPUÉS dentro del MISMO lock. Un código 0 sin testigo
        fresco NUNCA es éxito (mutex ``LOOT.Shell.Instance``); un NO_CHANGE con
        testigo fresco NUNCA es fallo ni dispara rollback.
        """
        if update_masterlist is None:
            update_masterlist = bool(getattr(params, "update_masterlist", True))

        # Versión de LOOT para el ActionManifest (T-26): la detecta el preflight
        # sin relanzar el binario (review Codex PR #243). None si no corrió.
        loot_version: tuple[int, int, int] | None = None
        preflight_report: PreflightReport | None = None
        profile = str(getattr(params, "profile_name", "Default"))
        # Armarlo también va adentro: ahí se decide si hay fuentes que revisar, y son las de este perfil.
        with _en_la_corrida_de(profile):
            preflight = None if override_preflight else self._ensure_preflight()
            if preflight is not None:
                preflight_report = await preflight.run()
        if preflight is not None and preflight_report is not None:
            loot_version = preflight.loot_version
            if preflight_report.blocks_mutations:
                detail = "Preflight en rojo: el sort de LOOT quedó bloqueado. " + "; ".join(
                    c.summary for c in preflight_report.checks if c.status.value == "red"
                )
                logger.warning("%s", detail)
                return _respuesta_de_fallo(
                    LootSortFailureReason.PRECONDITION_FAILED,
                    detail,
                    preflight=preflight_report.to_dict(),
                )

        from sky_claw.local.mo2.brokered_loot import VfsRequiredLootRunner

        try:
            runner = self._ensure_loot_runner(profile)
            if isinstance(runner, VfsRequiredLootRunner):
                # La guardia puede haberse rearmado en el preview. Tomar del mismo
                # runner atestado los destinos del perfil, Data, EXE y listas de LOOT.
                runner = await runner.runner_efectivo()
        except LOOTNotFoundError as exc:
            logger.error("LOOT runner unavailable: %s", exc)
            return _respuesta_de_fallo(LootSortFailureReason.PRECONDITION_FAILED, str(exc))

        # T-06: snapshotear lo que LOOT realmente puede reescribir. Sin
        # candidatos (entorno no configurado) el sort se rechaza ANTES de
        # ejecutar: sin targets observables no hay evidencia para atribuir ni
        # verificar (fail-closed — review adversarial #495).
        load_order = await self._resolve_load_order_for_runner(runner)
        target_files = list(load_order.files)
        rolled_back = False
        # T-21: se llena solo en el path de éxito (el validador es post-vuelo).
        post_run_payload: dict[str, Any] | None = None
        # P0-C: huella del perfil observada DENTRO del lock, antes de soltarlo.
        evidencia_frescura: dict[str, Any] | None = None
        # PR-2: veredicto verificado + telemetría física (no clasificadora).
        verdict: LootSortVerdict | None = None
        load_order_rewritten: bool | None = None
        # C1: ``True``/``False`` sólo si la activación se observó antes Y después.
        activos_preservados: bool | None = None
        game_data_dir = _game_data_dir_del_runner(runner)
        # A4: el log de la corrida se lee del data root aislado del runner.
        loot_data_path = _loot_data_path_del_runner(runner)
        inicio_corrida: float | None = None
        hallazgos_log: LootLogFindings | None = None
        informe_masterlist: MasterlistProvisionReport | None = None
        activos_despues: ActivePluginsState | None = None
        perfil_vfs: PerfilLoot | None = None

        # Referencia al lock fuera del with: rolled_back se deriva del resultado
        # REAL del rollback (tx.rollback_completed) — un restore fallido en la
        # ruta de excepción solo se loguea, así que bool(target_files) mentiría
        # (review Codex PR #238).
        coordinacion = LoadOrderCoordination()
        tx = coordinacion.transaccion(
            snapshot_manager=self._snapshot_manager,
            agent_id=self.AGENT_ID,
            target_files=target_files,
            metadata={
                "source": "loot_sorting",
                "update_masterlist": update_masterlist,
                "load_order_sources": list(load_order.sources),
            },
        )
        journal_tx_id: int | None = None
        # A1: sólo se llena en la rama del veredicto FAIL (las demás responden ahí mismo).
        recuperacion: _Recuperacion | None = None
        # Una vez commiteada la TX, ninguna ruta posterior debe re-marcarla
        # rolled-back: una cancelación mientras se compone/persiste el informe
        # (post-commit) corrompería el audit trail de una TX ya exitosa
        # (mark_transaction_rolled_back no valida el estado) — review Codex #249.
        journal_committed = False
        aviso_historial: str | None = None
        try:
            async with self._mods_quietos(runner), coordinacion, tx:
                tx.acreditar_cierre()
                raiz = self._perfil_de_targets(target_files)
                if load_order.sources == ("vfs_profile",) and raiz is not None and game_data_dir is not None:
                    # El snapshot ya existe. Hasta cotejarlo, ni una excepción
                    # de lectura autoriza a reponerlo sobre una edición ajena.
                    tx.exigir_perfil_para_restaurar(
                        lambda restaurados: perfil_vfs is not None and perfil_vfs.admite_restaurar(restaurados)
                    )
                    try:
                        inicial = await asyncio.to_thread(capturar_perfil, raiz)
                        perfil_vfs = PerfilLoot(raiz, game_data_dir, inicial)
                        perfil_vfs.cotejar_snapshots(tx, target_files)
                    except (OSError, OrdenIncompatibleError) as exc:
                        raise _LootSortFailedError(
                            LOOTResult(return_code=-1, errors=[]),
                            LootSortVerdict.fail(LootSortFailureReason.PRECONDITION_FAILED, str(exc)),
                        ) from exc
                # PRECONDICIONES ANTES DE MUTAR (review adversarial #495 ronda 3):
                # toda incertidumbre conocida antes de ejecutar LOOT debe bloquear
                # ANTES — correr LOOT igual dejaría una mutación sin red (cero
                # snapshots si no hay targets; baseline inverificable si es
                # ilegible) y un rollback que no restaura nada.
                if not target_files:
                    raise _LootSortFailedError(
                        LOOTResult(return_code=-1, errors=[]),
                        LootSortVerdict.fail(
                            LootSortFailureReason.PRECONDITION_FAILED,
                            "No hay archivos de load order observables (plugins.txt/"
                            "loadorder.txt) para snapshotear, verificar ni atribuir el "
                            "sort: LOOT no se ejecutó. Configurá LOCALAPPDATA/MO2 (o el "
                            "override) para que el servicio pueda proteger y validar los "
                            "targets.",
                        ),
                    )
                # Telemetría física (mtime/size) + primer gate de observabilidad.
                estado_pre_sort = _capturar_estado_de_archivos(target_files)
                pre_ilegible = next(
                    (path for path, estado in estado_pre_sort.items() if estado.tipo == "ilegible"),
                    None,
                )
                # PR-2: estado SEMÁNTICO antes, DENTRO del lock (mismo dominio de
                # serialización que el después: nada ajeno se atribuye al sort).
                semantica_antes: LoadOrderSemanticState | None = None
                if pre_ilegible is None:
                    try:
                        semantica_antes = read_load_order_semantics(target_files)
                    except LoadOrderUnobservableError as exc:
                        pre_ilegible = exc.path
                if pre_ilegible is not None or semantica_antes is None:
                    # Sin baseline verificable no hay evidencia con qué comparar:
                    # abortar ANTES de mutar (el post solo puede detectarse después).
                    raise _LootSortFailedError(
                        LOOTResult(return_code=-1, errors=[]),
                        LootSortVerdict.fail(
                            LootSortFailureReason.STATE_UNOBSERVABLE,
                            f"No se pudo establecer la evidencia base del load order "
                            f"({pre_ilegible}) antes de correr LOOT: sin baseline "
                            "verificable, el sort no se ejecutó.",
                        ),
                    )
                # C1 (caso G): la activación vive en plugins.txt. Sin él entre los
                # targets no hay forma de probar que el sort sólo reordenó, y un
                # plugins.txt ilegible o ambiguo tampoco es baseline: ANTES de mutar.
                if not _tiene_archivo_de_activacion(target_files):
                    raise _LootSortFailedError(
                        LOOTResult(return_code=-1, errors=[]),
                        LootSortVerdict.fail(
                            LootSortFailureReason.STATE_UNOBSERVABLE,
                            "Ningún plugins.txt observable entre los archivos de load order: sin él "
                            "no se puede verificar que LOOT sólo reordene (sin activar ni "
                            "desactivar plugins). LOOT no se ejecutó.",
                        ),
                    )
                try:
                    activos_antes: ActivePluginsState = read_active_plugins_state(
                        target_files, game_data_dir=game_data_dir
                    )
                except LoadOrderUnobservableError as exc:
                    raise _LootSortFailedError(
                        LOOTResult(return_code=-1, errors=[]),
                        LootSortVerdict.fail(
                            LootSortFailureReason.STATE_UNOBSERVABLE,
                            f"No se pudo establecer qué plugins estaban habilitados ({exc}) antes "
                            "de correr LOOT: sin esa evidencia el sort no se ejecutó.",
                        ),
                    ) from exc
                # MO2 interpreta loadorder.txt además del archivo de activación de Skyrim SE.
                if perfil_vfs is not None:
                    try:
                        perfil_vfs.preparar(semantica_antes)
                    except (OSError, OrdenIncompatibleError) as exc:
                        raise _LootSortFailedError(
                            LOOTResult(return_code=-1, errors=[]),
                            LootSortVerdict.fail(LootSortFailureReason.PRECONDITION_FAILED, str(exc)),
                        ) from exc
                # PR-B: con updateMasterlist=false LOOT ordena con lo que haya en el
                # data root; sin masterlist lo haría SIN metadatos y en silencio. Se
                # provee ANTES del manifiesto: sin él no hay corrida que registrar.
                if loot_data_path is not None:
                    informe_masterlist = await self._provisionar_masterlist(
                        runner, loot_data_path, update_masterlist=update_masterlist
                    )
                # T-28: el "antes" del informe se lee DENTRO del lock, en el mismo
                # dominio de serialización que el "después" (review adversarial
                # #495). Best-effort: si no se puede leer, el informe no lleva diff.
                before_order = (
                    perfil_vfs.nombres() if perfil_vfs else _read_plugin_order(_primary_load_order_file(target_files))
                )
                # T-26 (ADR 0002): emitir la "caja negra de vuelo" ANTES de
                # mutar. Si el journal está cableado y la emisión falla, el sort
                # NO procede (se lanza dentro del lock → __aexit__ revierte).
                if self._journal is not None:
                    journal_tx_id = await self._emit_action_manifest(tx, target_files, loot_version)
                # P0-C (CodeRabbit #1183): ``modlist.txt`` ANTES del sort. MO2 no
                # participa del lock de LOOT; si cambia durante la corrida, la huella
                # posterior describiría un perfil que LOOT nunca vio.
                modlist_antes = self._leer_modlist_del_perfil(target_files)
                inicio_corrida = time.time()
                await tx.assert_owned()
                if perfil_vfs:
                    try:
                        perfil_vfs.iniciar()
                    except (OSError, OrdenIncompatibleError) as exc:
                        raise _LootSortFailedError(
                            LOOTResult(return_code=-1, errors=[]),
                            LootSortVerdict.fail(LootSortFailureReason.STATE_UNOBSERVABLE, str(exc)),
                        ) from exc
                tx.iniciar_mutacion()
                try:
                    result = await runner.sort(update_masterlist=update_masterlist)
                except (Exception, asyncio.CancelledError) as exc:
                    if perfil_vfs is not None and isinstance(exc, (LOOTNotFoundError, LOOTPreconditionError)):
                        perfil_vfs.sin_lanzamiento()
                    terminalidad = exception_confirms_terminality(exc) or isinstance(
                        exc, (LOOTNotFoundError, LOOTPreconditionError, LOOTTimeoutError, LOOTWorkerProtocolError)
                    )
                    if terminalidad and not exception_forbids_rollback(exc):
                        tx.acreditar_cierre()
                    raise
                tx.acreditar_cierre()
                if perfil_vfs:
                    try:
                        perfil_vfs.observar_salida()
                    except (OSError, OrdenIncompatibleError) as exc:
                        raise _LootSortFailedError(
                            result, LootSortVerdict.fail(LootSortFailureReason.STATE_UNOBSERVABLE, str(exc))
                        ) from exc
                # A4: sólo con testigo fresco el log es de ESTA corrida.
                testigo = result.execution_witness
                if loot_data_path is not None and testigo is not None and testigo.fresh:
                    # Sin ``desde``: el testigo fresco ya prueba que el log es de esta
                    # corrida, y filtrar por mtime lo haría depender del reloj
                    # daemon↔filesystem (un desfase descartaría la firma fatal: fail-open).
                    hallazgos_log = await asyncio.to_thread(read_loot_log_findings, loot_data_path)
                # P0-C: huella del perfil DENTRO del lock y ANTES de leer el estado
                # post-sort que juzga el veredicto (CodeRabbit #1183): lo que queda en
                # el informe es el orden que LOOT verificó. Un cambio posterior (MO2 no
                # participa del lock) hace diferir lo guardado del perfil vivo y el
                # guard lo ve como STALE. Sin esta captura el informe sería legado y
                # los guards cortarían.
                if perfil_vfs is None:
                    evidencia_frescura = self._capturar_evidencia_frescura(target_files, modlist_antes=modlist_antes)
                # PR-2: estado final, TODAVÍA dentro del lock. La telemetría física
                # ya no clasifica (en 0.29.1 un NO_CHANGE legítimo no reescribe
                # nada, ver _capturar_estado_de_archivos): sólo aporta
                # observabilidad (stat ilegible ⇒ inobservable) y el dato
                # `load_order_rewritten` para el rig/diagnóstico.
                load_order_rewritten, post_ilegible = _evaluar_evidencia(estado_pre_sort, target_files)
                semantica_despues: LoadOrderSemanticState | None = None
                if post_ilegible is None:
                    try:
                        semantica_despues = read_load_order_semantics(target_files)
                    except LoadOrderUnobservableError as exc:
                        post_ilegible = exc.path
                if post_ilegible is not None:
                    load_order_rewritten = None
                    logger.warning("Estado del load order inobservable tras la corrida de LOOT: %s", post_ilegible)
                activos_despues: ActivePluginsState | None = None
                try:
                    activos_despues = read_active_plugins_state(target_files, game_data_dir=game_data_dir)
                except LoadOrderUnobservableError as exc:
                    logger.warning("Activación de plugins inobservable tras la corrida de LOOT: %s", exc)
                if activos_despues is not None:
                    activos_preservados = activos_antes == activos_despues
                verdict = classify_loot_sort(
                    process_success=result.success,
                    process_detail=_mensaje_de_fallo_de_proceso(result),
                    witness=result.execution_witness,
                    before=semantica_antes,
                    after=semantica_despues,
                    active_before=activos_antes,
                    active_after=activos_despues,
                    log_fatal=hallazgos_log.fatales if hallazgos_log is not None else (),
                    # F-04 (caso I): el juego que LOOT abrió tiene que ser el del runner. Sólo
                    # hay log que lo pruebe con data root aislado (un runner sin él no
                    # produce testigo fresco en una corrida real).
                    game_path_expected=(
                        str(game_data_dir.parent) if game_data_dir is not None and loot_data_path is not None else None
                    ),
                    game_path_logged=hallazgos_log.game_path if hallazgos_log is not None else None,
                )
                if verdict.outcome is LootSortOutcome.FAIL:
                    # Lanzar DENTRO del lock para que __aexit__ restaure el snapshot.
                    raise _LootSortFailedError(result, verdict)
                # T-28: el "después" real se lee del archivo que LOOT reescribió,
                # DENTRO del lock (atribuible a esta corrida). `result.sorted_plugins`
                # es telemetría opcional: con LOOT real llega vacía (la GUI no
                # imprime la lista — upstream main.cpp) y usarla como "después"
                # haría que el informe omita el diff aunque el orden haya cambiado.
                # Misma fuente que `before_order` (loadorder.txt primero), así el
                # diff compara archivo contra archivo. En NO_CHANGE no hay diff y no
                # se inventa (from_orders + `diff.changed` en _emit_flight_report).
                if perfil_vfs:
                    await tx.assert_owned()
                    try:
                        perfil_vfs.publicar(semantica_despues)
                        after_order = perfil_vfs.nombres()
                    except (OSError, OrdenIncompatibleError) as exc:
                        raise _LootSortFailedError(
                            result, LootSortVerdict.fail(LootSortFailureReason.STATE_UNOBSERVABLE, str(exc))
                        ) from exc
                else:
                    after_order = _read_plugin_order(_primary_load_order_file(target_files))
                asentar = getattr(type(runner), "asentar_tras_sort", None)
                if verdict.success and callable(asentar):
                    await tx.assert_owned()
                    try:
                        if perfil_vfs:
                            perfil_vfs.exigir_vigente()
                        # La segunda sesión puede escribir y tiene su propio cierre.
                        # Si se interrumpe, la primera no autoriza restaurar archivos.
                        tx.iniciar_mutacion()
                        con_tx = getattr(type(runner), "asentar_tras_sort_con_transaccion", None)
                        asentado = await con_tx(runner, journal_tx_id) if callable(con_tx) else await asentar(runner)
                        tx.acreditar_cierre()
                        if perfil_vfs:
                            perfil_vfs.exigir_vigente(asentado_por_mo2=asentado is True)
                    except Exception as exc:  # noqa: BLE001 — mantener el fallo dentro de los locks y TX
                        logger.error("Falló el asentamiento de MO2 original tras LOOT: %s", exc, exc_info=True)
                        raise _OrdenMO2NoConfirmadoError(
                            result,
                            LootSortVerdict.fail(
                                LootSortFailureReason.STATE_UNOBSERVABLE,
                                f"El sort de LOOT terminó, pero el asentamiento de MO2 original falló: {exc}",
                            ),
                        ) from exc
                # T-21: validar DENTRO del lock — con el lock liberado, otro
                # Ritual concurrente podría mutar el load order antes de la
                # lectura y el reporte quedaría atribuido a este sort (review
                # Copilot #264). El helper no lanza (best-effort), así que no
                # puede disparar el rollback de un sort exitoso.
                with _en_la_corrida_de(profile):
                    post_run_payload = await self._run_post_run_validation()
                if perfil_vfs:
                    await tx.assert_owned()
                    try:
                        evidencia_frescura = perfil_vfs.evidencia()
                    except (OSError, ValueError) as exc:
                        raise _LootSortFailedError(
                            result, LootSortVerdict.fail(LootSortFailureReason.STATE_UNOBSERVABLE, str(exc))
                        ) from exc
            if journal_tx_id is not None and self._journal is not None:
                # CHANGED y NO_CHANGE son transacciones EXITOSAS (PR-2): ambas se
                # commitean. El sort ya terminó y el lock se liberó; un fallo de
                # commit del journal es de estado (el manifiesto ya quedó
                # persistido), no debe romper el contrato "siempre devolver dict"
                # (review Copilot PR #243). Se reintenta y, si no entra, el
                # resultado lo avisa (H-3).
                aviso_historial = await commitear_o_avisar(self._journal, journal_tx_id, herramienta="LOOT")
                journal_committed = aviso_historial is None
                # T-28 (ADR 0002): cerrar la caja negra con el informe
                # post-vuelo. Va DESPUÉS del commit para leer el estado real
                # de la TX; también best-effort — el sort ya fue exitoso.
                await self._emit_flight_report(
                    journal_tx_id,
                    before_order=before_order,
                    after_order=after_order,
                    post_run_validation=post_run_payload,
                    evidencia_frescura=evidencia_frescura,
                )
        except CutoverNoProvisionadoError as exc:
            # P11 (rig MVP 2026-12-07): no es contención. Es un usuario nuevo sin la autoridad durable de load-order,
            # y el mensaje ya trae la salida. `cutover_requerido` le dice a la GUI que ofrezca habilitarla.
            logger.info("LOOT: falta habilitar el orden de carga (cutover) para este usuario.")
            return _respuesta_de_fallo(LootSortFailureReason.PRECONDITION_FAILED, str(exc), cutover_requerido=True)
        except ReservaPendienteError as exc:
            # P24 (rig MVP 10/12): una corrida anterior dejó la reserva pendiente. `reserva_pendiente` le dice a la GUI
            # que ofrezca la recuperación supervisada; el mensaje dice qué revisar antes.
            logger.warning("LOOT: hay una reserva de load-order pendiente de recuperación: %s", exc)
            return _respuesta_de_fallo(
                LootSortFailureReason.PRECONDITION_FAILED,
                MENSAJE_RESERVA_PENDIENTE,
                reserva_pendiente=True,
            )
        except CandadoDeModsError as exc:
            logger.warning("LOOT no arrancó: no se pudo tomar el candado de mods/ (%s)", exc)
            return _respuesta_de_fallo(LootSortFailureReason.PRECONDITION_FAILED, str(exc))
        except LockAcquisitionError as exc:
            logger.warning("No se pudo entrar al dominio de load-order '%s': %s", self.RESOURCE_ID, exc)
            detail = f"Could not acquire load-order lock '{self.RESOURCE_ID}': {exc}"
            return _respuesta_de_fallo(LootSortFailureReason.PRECONDITION_FAILED, detail)
        except _ActionManifestError as exc:
            # La TX recién abierta ya la cerró _emit_action_manifest (journal_tx_id
            # sigue en None acá): el helper no tiene nada que marcar.
            recuperacion = await self._cerrar_journal_tras_fallo(journal_tx_id, tx, contexto="manifiesto")
            logger.error("No se pudo emitir el ActionManifest; sort abortado: %s", exc)
            detail = f"Manifiesto de vuelo requerido no emitido: {exc}"
            return _respuesta_de_fallo(
                LootSortFailureReason.PRECONDITION_FAILED,
                detail,
                recuperacion=recuperacion,
                rolled_back=tx.rollback_completed,
            )
        except _LootSortFailedError as exc:
            recuperacion = await self._cerrar_journal_tras_fallo(
                journal_tx_id, tx, contexto=f"veredicto {exc.verdict.failure_reason}"
            )
            if isinstance(exc, _OrdenMO2NoConfirmadoError):
                recuperacion = replace(recuperacion, orden_mo2_sin_confirmar=True)
            result = exc.result
            verdict = exc.verdict
            rolled_back = tx.rollback_completed
            if verdict.failure_reason is not LootSortFailureReason.PROCESS_ERROR:
                # Rechazo del CONTRATO (precondición, inobservable, no atribuible):
                # el resultado de PROCESO puede ser "exitoso" (rc=0). Se agrega el
                # detalle como error para que status/success/message/errors de la
                # respuesta no mientan (el return_code queda en su valor real: es
                # la verdad del proceso; el detalle explica el rechazo).
                result = replace(result, errors=[*result.errors, verdict.detail])
        except LOOTTimeoutError as exc:
            recuperacion = await self._cerrar_journal_tras_fallo(journal_tx_id, tx, contexto="timeout")
            hallazgos_log = await self._hallazgos_tras_fallo(loot_data_path, inicio_corrida)
            logger.error("LOOT sort failed: %s", exc)
            return _respuesta_de_fallo(
                LootSortFailureReason.TIMEOUT,
                str(exc),
                recuperacion=recuperacion,
                outcome_detail=_detalle_de_timeout(exc, hallazgos_log),
                rolled_back=tx.rollback_completed,
                **_campos_del_log(hallazgos_log),
            )
        except (LOOTNotFoundError, LOOTPreconditionError) as exc:
            recuperacion = await self._cerrar_journal_tras_fallo(journal_tx_id, tx, contexto="precondición")
            logger.error("LOOT sort failed: %s", exc)
            return _respuesta_de_fallo(
                LootSortFailureReason.PRECONDITION_FAILED,
                str(exc),
                recuperacion=recuperacion,
                rolled_back=tx.rollback_completed,
            )
        except LOOTWorkerProtocolError as exc:
            # Resultado del worker fuera de contrato: ningún campo es evidencia
            # (ni el success ni el kind). El __aexit__ ya intentó el restore.
            recuperacion = await self._cerrar_journal_tras_fallo(journal_tx_id, tx, contexto="protocolo del worker")
            hallazgos_log = await self._hallazgos_tras_fallo(loot_data_path, inicio_corrida)
            logger.error("LOOT sort failed (protocolo del worker): %s", exc)
            return _respuesta_de_fallo(
                LootSortFailureReason.PROTOCOL_ERROR,
                str(exc),
                recuperacion=recuperacion,
                rolled_back=tx.rollback_completed,
                **_campos_del_log(hallazgos_log),
            )
        except asyncio.CancelledError:
            # La cancelación propaga. Cerrar la TX del journal es best-effort (no
            # debe tragar la cancelación). Si ya se commiteó (cancelación durante
            # el informe post-vuelo) NO se toca: la TX fue exitosa y el audit
            # trail no debe mentir (#249). Si no, el helper decide entre
            # ROLLED_BACK (restore probado) y PENDIENTE (vetado/incompleto).
            if not journal_committed:
                await self._cerrar_journal_tras_fallo(journal_tx_id, tx, contexto="cancelación")
            raise
        except Exception as exc:  # noqa: BLE001 — contrato: sort_load_order SIEMPRE devuelve dict
            # runner.sort() u otra pieza puede lanzar algo fuera de las excepciones
            # LOOT-específicas (RuntimeError de subproceso, error de validador). La
            # TX del manifiesto se cierra según lo que probó el restore (A1) y se
            # devuelve un dict serializable en vez de propagar (review Codex PR
            # #243). Si ya se commiteó, no se toca (#249).
            recuperacion = None
            if not journal_committed:
                recuperacion = await self._cerrar_journal_tras_fallo(journal_tx_id, tx, contexto="error inesperado")
            hallazgos_log = await self._hallazgos_tras_fallo(loot_data_path, inicio_corrida)
            logger.error("Error inesperado en el sort de LOOT: %s", exc, exc_info=True)
            detail = f"Error inesperado durante el sort: {exc}"
            return _respuesta_de_fallo(
                LootSortFailureReason.PROCESS_ERROR,
                detail,
                recuperacion=recuperacion,
                logs=str(exc),
                rolled_back=tx.rollback_completed,
                **_campos_del_log(hallazgos_log),
            )

        # Invariante: toda ruta que llega acá produjo un veredicto (éxito dentro
        # del lock o _LootSortFailedError). Nunca se infiere éxito por omisión.
        assert verdict is not None
        # Contrato compartido (deuda #5): ``message`` canónico junto a los campos
        # estructurados; en éxito queda vacío (el consumidor arma su copy). En
        # fallo, incluir raw_stderr: LOOT puede salir non-zero con el error solo
        # en stderr no estructurado (errors=[] del parser) — review Codex #222.
        # Si nada de eso existe (LOOT GUI no imprime por consola — upstream
        # main.cpp), el mensaje mínimo accionable es el exit code: nunca dejar
        # success=False con message vacío cuando la causa es identificable.
        success = verdict.success
        message = "" if success else _mensaje_de_fallo_de_proceso(result)
        witness = result.execution_witness
        response: dict[str, Any] = {
            "status": "success" if success else "error",
            "success": success,
            "message": message,
            "outcome": verdict.outcome.value,
            "outcome_detail": verdict.detail,
            "return_code": result.return_code,
            "sorted_plugins": result.sorted_plugins,
            "warnings": result.warnings,
            "errors": result.errors,
            "logs": result.raw_stdout or "",
            "rolled_back": rolled_back,
            # PR-2: evidencia observable para el rig real (R1-R5), no clasificadora
            # por sí sola: estado del testigo y telemetría física de reescritura.
            "verification": {
                "execution_witness": witness.state.value if witness is not None else None,
                "load_order_rewritten": load_order_rewritten,
                # C1: el sort no activó ni desactivó plugins (None = no observado).
                "active_plugins_preserved": activos_preservados,
            },
        }
        if verdict.failure_reason is not None:
            response["failure_reason"] = verdict.failure_reason.value
        response["rollback_vetoed"] = False
        response.update(_campos_del_log(hallazgos_log))
        if informe_masterlist is not None:
            response["masterlist"] = {
                "acciones": dict(informe_masterlist.acciones),
                "avisos": list(informe_masterlist.avisos),
            }
        if success and loot_data_path is not None and activos_despues:
            try:
                game_folder = to_loot_cli_game_id(_juego_del_runner(runner))
            except LOOTGameIdError:
                game_folder = "Skyrim Special Edition"
            ml_yaml = masterlist_path(loot_data_path, game_folder=game_folder)
            if informe_masterlist is not None or ml_yaml.is_file():
                plugins_activos = sorted({p for _ruta, activos in activos_despues for p in activos})
                telemetria = await self._analizar_telemetria_masterlist(
                    masterlist_yaml=ml_yaml,
                    plugins_activos=plugins_activos,
                    game_data_dir=game_data_dir,
                    runner=runner,
                    profile=profile,
                )
                if telemetria is not None:
                    response["masterlist_telemetria"] = telemetria.to_dict()
        _aplicar_recuperacion(response, recuperacion)
        if aviso_historial is not None:
            response["aviso_historial"] = aviso_historial
        # Superficie de los warnings del preflight (T-30·3): un preflight no-verde
        # que NO bloquea (amarillo, p.ej. overwrite sucio) igual debe llegar al
        # operador. Sin esto solo se loguearía y el agente/GUI vería un success
        # limpio, perdiendo el aviso antes del próximo Ritual (review Codex #254).
        if preflight_report is not None and preflight_report.status.value != "green":
            response["preflight"] = preflight_report.to_dict()
        # T-21: los hallazgos del validador post-run llegan al caller — sin
        # esto solo quedarían en el journal y el operador vería un success
        # limpio (misma lección que el surfacing amarillo del preflight, #254).
        if post_run_payload is not None and post_run_payload.get("has_findings"):
            response["post_run"] = post_run_payload
        vfs_result = getattr(runner, "last_vfs_result", None)
        if vfs_result is not None and vfs_result.attestation is not None:
            response["vfs_attestation"] = vfs_result.attestation
        return response

    async def _emit_action_manifest(
        self,
        tx: SnapshotTransactionLock,
        target_files: list[pathlib.Path],
        loot_version: tuple[int, int, int] | None,
    ) -> int:
        """Construye y persiste el ActionManifest del sort dentro del lock (T-26).

        Se llama ANTES de ``runner.sort()`` con el journal ya cableado: los
        snapshots del lock (``tx.snapshots``) ya existen acá, así que el plan de
        rollback del manifiesto apunta a snapshots reales. Devuelve el id de la
        transacción del journal para poder commit/rollback después.

        Args:
            tx: El lock activo (sus ``snapshots`` alimentan el plan de rollback).
            target_files: Archivos que el sort tocará.
            loot_version: Versión de LOOT detectada por el preflight, o None.

        Raises:
            _ActionManifestError: Si begin_transaction/persist falla — el sort
                no debe proceder sin la caja negra emitida. La TX del journal
                recién abierta se marca rolled-back para no dejarla PENDING
                (review Codex PR #243).
        """
        from sky_claw.app.orchestrator.preview.action_manifest import build_action_manifest

        assert self._journal is not None  # cableado verificado por el caller
        journal_tx_id: int | None = None
        try:
            journal_tx_id = await self._journal.begin_transaction(
                description="loot_sort",
                agent_id=self.AGENT_ID,
            )
            manifest = build_action_manifest(
                ritual_id=f"loot-sort-{journal_tx_id}",
                tool="LOOT",
                tool_version=".".join(map(str, loot_version)) if loot_version else None,
                target_files=[str(f) for f in target_files],
                snapshots=tx.snapshots,
                summary="Ordenar orden de carga con LOOT.",
            )
            await self._journal.persist_action_manifest(
                manifest,
                agent_id=self.AGENT_ID,
                transaction_id=journal_tx_id,
            )
            return journal_tx_id
        except Exception as exc:  # noqa: BLE001 — boundary: cualquier fallo del journal
            # El journal puede lanzar JournalTransactionError, sqlite3.Error, etc.
            # Todos deben convertirse a _ActionManifestError para que el
            # enforcement devuelva un dict serializable en vez de propagar y
            # romper el contrato de sort_load_order (review Copilot PR #243).
            # No dejar la TX recién abierta en PENDING (review Codex PR #243).
            await self._mark_journal_rolled_back(journal_tx_id)
            raise _ActionManifestError(str(exc)) from exc

    async def _run_post_run_validation(self) -> dict[str, Any] | None:
        """Corre el validador post-run (T-21) — best-effort, post-vuelo.

        Reusa el MISMO ``PreflightService`` del gate previo (sus closures
        re-resuelven por run, así que acá ven el estado post-mutación) y el
        resolver de fuentes compartido para el check de headers. El guard
        ``isinstance`` deja afuera los preflight mockeados/inyectados de tests
        y callers ad-hoc: sin un servicio real no hay validación que afirmar.
        Un fallo se loguea y devuelve ``None`` — jamás rompe un sort exitoso
        (misma disciplina que el flight report, reviews #243/#249).
        """
        try:
            from sky_claw.local.validators.post_run import PostRunValidator
            from sky_claw.local.validators.preflight import PreflightService

            preflight = self._ensure_preflight()
            if not isinstance(preflight, PreflightService):
                return None
            validator = PostRunValidator(preflight=preflight, plugin_sources=self._sources_resolver)
            return (await validator.run()).to_dict()
        except Exception:  # noqa: BLE001 — post-vuelo best-effort (disciplina del flight report)
            logger.error("El validador post-run falló (best-effort)", exc_info=True)
            return None

    async def _informe_fue_superado(self, journal_tx_id: int) -> bool:
        """¿Otro ritual LOOT manifestó después que esta TX? Solo el ritual más
        nuevo publica evidencia.

        El informe se compone/persiste post-lock (diseño deliberado, Codex
        #249), así que un informe tardío puede aterrizar DESPUÉS del manifiesto
        de un sort posterior y prevalecer como último COMPLETED con ese sort
        pendiente — liberando los guards 5→6/5→8 sobre un orden no estabilizado.
        La comparación es por id de op (reloj monótono append-only), acotada a
        las raíces de ESTE manifiesto: un ritual de otro perfil no suprime.
        """
        assert self._journal is not None  # cableado verificado por el caller
        propias = await self._journal.get_operations_by_transaction(journal_tx_id)
        manifiestos = [
            op for op in propias if not (isinstance(op.metadata, dict) and op.metadata.get("kind") == "flight_report")
        ]
        if not manifiestos:
            return False  # degradado sin manifiesto: componer igual (inocuo para guards)
        manifiesto = min(manifiestos, key=lambda op: op.id)
        metadata = manifiesto.metadata if isinstance(manifiesto.metadata, dict) else {}
        tocadas = [t for t in metadata.get("files_touched", []) if isinstance(t, str)]
        tocadas.append(manifiesto.target_path)
        raices = {p.parent for t in tocadas if (p := pathlib.Path(t)).is_absolute()}
        if not raices:
            return False  # sin raíces absolutas no se puede acotar: componer igual
        for raiz in raices:
            # Misma primitiva que los guards 5→6/5→8 (``evaluar_evidencia_loot``):
            # el ritual vigente es el del último MANIFIESTO bajo la raíz.
            ultima = await ultimo_manifiesto_loot(self._journal, agent_id=self.AGENT_ID, raiz=raiz)
            if ultima is not None and ultima.id != manifiesto.id:
                logger.warning(
                    "Informe LOOT suprimido por tardío: ritual loot-sort-%s superado (última op %s bajo %s)",
                    journal_tx_id,
                    ultima.id,
                    raiz,
                )
                return True
        return False

    @staticmethod
    def _perfil_de_targets(target_files: list[pathlib.Path]) -> pathlib.Path | None:
        """Directorio del perfil MO2 (``<datos>/profiles/<perfil>/``) según los targets resueltos."""
        for archivo in target_files:
            if archivo.name.lower() == "plugins.txt" and archivo.parent.parent.name.casefold() == "profiles":
                return archivo.parent
        return None

    def _leer_modlist_del_perfil(self, target_files: list[pathlib.Path]) -> bytes | None | object:
        """Bytes de ``modlist.txt`` del perfil ANTES del sort (``None`` si no existe).

        Un error de lectura devuelve ``_MODLIST_ILEGIBLE``: sin base verificable la
        captura posterior no puede probar que MO2 no cambió el perfil, y no se guarda
        evidencia (fail-closed).
        """
        perfil = self._perfil_de_targets(target_files)
        if perfil is None:
            return _MODLIST_ILEGIBLE
        try:
            return (perfil / "modlist.txt").read_bytes()
        except FileNotFoundError:
            return None
        except OSError as exc:
            logger.warning("LOOT: no se pudo leer modlist.txt antes del sort: %s", exc)
            return _MODLIST_ILEGIBLE

    def _capturar_evidencia_frescura(
        self, target_files: list[pathlib.Path], *, modlist_antes: bytes | None | object = _SIN_BASE_DE_MODLIST
    ) -> dict[str, Any] | None:
        """Captura la huella canónica del perfil MO2 DENTRO del lock del sort.

        El directorio del perfil se deriva de los ``target_files`` ya resueltos
        por ``LoadOrderFileResolver`` (bajo ``<datos>/profiles/<perfil>/``): no
        se usa ``Path.cwd()`` ni se agrega una resolución nueva de accessors.
        Sin perfil MO2 verificable no se fabrica evidencia: el informe queda
        legado y los guards 5→6/5→8 fallan cerrados.

        ``modlist_antes`` son los bytes de ``modlist.txt`` leídos ANTES de correr
        LOOT. Si la captura posterior difiere (MO2 no participa del lock y el
        usuario pudo tocar mods durante el sort), la huella describiría un perfil
        que LOOT no ordenó: no se guarda evidencia y los guards piden repetir LOOT.
        """
        perfil = self._perfil_de_targets(target_files)
        if perfil is None:
            return None
        if modlist_antes is _MODLIST_ILEGIBLE:
            return None
        try:
            from sky_claw.local.tools.stage_readiness import construir_evidencia_frescura

            captura = capturar_perfil(perfil)
            if modlist_antes is not _SIN_BASE_DE_MODLIST and captura.get("modlist.txt") != modlist_antes:
                logger.warning(
                    "LOOT: modlist.txt cambió mientras corría el sort; no se guarda evidencia de frescura "
                    "(los pasos siguientes pedirán volver a ordenar con LOOT)"
                )
                return None
            return construir_evidencia_frescura(captura)
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            logger.warning("LOOT: no se pudo capturar la frescura del perfil activo: %s", exc)
            return None

    async def _emit_flight_report(
        self,
        journal_tx_id: int,
        *,
        before_order: list[str] | None = None,
        after_order: list[str] | None = None,
        post_run_validation: dict[str, Any] | None = None,
        evidencia_frescura: dict[str, Any] | None = None,
    ) -> None:
        """Compone y persiste el FlightReport del sort ya terminado (T-28).

        Lee la caja negra desde el journal — el manifiesto persistido en
        ``_emit_action_manifest`` y el estado REAL de la transacción (si el
        commit best-effort falló, el informe dirá ``pending``: verdad antes
        que optimismo). El manifiesto se emite ANTES del sort y es inmutable,
        así que no puede cargar el orden resultante; el diff real (orden antes
        vs orden leído del archivo post-sort, ambos dentro del lock) se calcula
        acá y se adjunta al informe (review Codex #249). ``after_order`` viene
        del load order FÍSICO, no de ``sorted_plugins`` — con LOOT real esa
        lista llega vacía (la GUI no la imprime) y el diff mentiría "sin
        cambio" (review CodeRabbit #495).
        Best-effort con la misma disciplina que el commit:
        un fallo se loguea y NO rompe el contrato "siempre devolver dict" ni
        revierte el sort exitoso.
        """
        from sky_claw.app.orchestrator.preview.flight_report import (
            compose_flight_report_from_journal,
        )
        from sky_claw.app.orchestrator.preview.manifest import LoadOrderDiff

        assert self._journal is not None  # cableado verificado por el caller
        try:
            if await self._informe_fue_superado(journal_tx_id):
                return None
            report = await compose_flight_report_from_journal(self._journal, transaction_id=journal_tx_id)
            # Adjuntar el diff real solo si hay orden antes/después y cambió;
            # from_orders solo genera moves para plugins presentes en ambos, así
            # que un listado parcial de LOOT no puede fabricar movimientos falsos.
            if before_order and after_order:
                diff = LoadOrderDiff.from_orders(before_order, after_order)
                if diff.changed:
                    report = report.model_copy(update={"load_order_diff": diff})
            # T-21: llenar el slot que T-28 dejó esperando al validador
            # post-run — el informe deja de decir "T-21 pendiente".
            if post_run_validation is not None:
                report = report.model_copy(update={"post_run_validation": post_run_validation})
            # P0-C: la evidencia se capturó DENTRO del lock y se adjunta acá, en
            # la MISMA operación FlightReport (misma TX que el manifiesto, #1177).
            if evidencia_frescura is not None:
                report = report.model_copy(update={"evidencia_frescura": evidencia_frescura})
            await self._journal.persist_flight_report(
                report,
                agent_id=self.AGENT_ID,
                transaction_id=journal_tx_id,
            )
        except Exception:  # noqa: BLE001 — boundary best-effort del journal
            logger.error(
                "Fallo al persistir el informe de vuelo de la transacción %d",
                journal_tx_id,
                exc_info=True,
            )

    async def _hallazgos_tras_fallo(
        self, loot_data_path: pathlib.Path | None, inicio_corrida: float | None
    ) -> LootLogFindings | None:
        """Errores del log de ESTA corrida para diagnosticar un fallo sin resultado (A4).

        Sin ``inicio_corrida`` LOOT nunca se lanzó. ``desde`` descarta el log de una
        corrida anterior (el worker pudo no llegar a armar el sentinel) y el lector
        ignora el sentinel: sólo queda un log que LOOT escribió durante este sort.
        """
        if loot_data_path is None or inicio_corrida is None:
            return None
        return await asyncio.to_thread(read_loot_log_findings, loot_data_path, desde=inicio_corrida)

    async def _provisionar_masterlist(
        self, runner: object, loot_data_path: pathlib.Path, *, update_masterlist: bool
    ) -> MasterlistProvisionReport:
        """Provee masterlist + prelude de la rama del ``LOOT.exe`` del runner (PR-B), o falla cerrado."""
        loot_exe = _loot_exe_del_runner(runner)
        try:
            if loot_exe is None:
                raise LootMasterlistError("el runner no declara su LOOT.exe: no se puede elegir la rama del masterlist")
            loot_version = await asyncio.to_thread(read_loot_binary_version, loot_exe)
            return await provision_masterlist(
                loot_data_path,
                game_folder=to_loot_cli_game_id(_juego_del_runner(runner)),
                loot_version=loot_version,
                # Sin actualización se valida la copia local incluso si el servicio tiene red.
                fetch=self._masterlist_fetcher if update_masterlist else None,
            )
        except (LootMasterlistError, LootBinaryVersionError, LOOTGameIdError) as exc:
            raise _LootSortFailedError(
                LOOTResult(return_code=-1, errors=[]),
                LootSortVerdict.fail(
                    LootSortFailureReason.PRECONDITION_FAILED,
                    f"Masterlist de LOOT no disponible: {exc}. LOOT no se ejecutó.",
                ),
            ) from exc

    async def _analizar_telemetria_masterlist(
        self,
        *,
        masterlist_yaml: pathlib.Path,
        plugins_activos: list[str],
        game_data_dir: pathlib.Path | None,
        runner: object,
        profile: str,
    ) -> TelemetriaMasterlist | None:
        """Extrae telemetría dirty/ITM/UDR y Bash Tags fuera del lock (fail-open).

        Prioriza ``runner.data_root`` y ``runner.mods_dir`` (propiedades públicas
        de ``BrokeredLootRunner``) para mantener paridad exacta entre GUI y el
        agente LLM (donde ``path_resolver`` es ``None``) y nunca confundir
        ``install_root`` con ``data_root``. Todo acceso a disco corre dentro de
        ``asyncio.to_thread`` para no bloquear el event loop.
        """

        def _ejecutar() -> TelemetriaMasterlist:
            raw_runner_data = getattr(runner, "data_root", None)
            mo2_data_root: pathlib.Path | None = raw_runner_data if isinstance(raw_runner_data, pathlib.Path) else None
            raw_runner_mods = getattr(runner, "mods_dir", None)
            mods_dir: pathlib.Path | None = raw_runner_mods if isinstance(raw_runner_mods, pathlib.Path) else None
            if self._path_resolver is not None:
                if mo2_data_root is None:
                    raw_data = self._path_resolver.get_mo2_instance_data_root()
                    if isinstance(raw_data, pathlib.Path):
                        mo2_data_root = raw_data
                if mods_dir is None:
                    raw_mods = self._path_resolver.get_mo2_mods_path_best_effort()
                    if isinstance(raw_mods, pathlib.Path):
                        mods_dir = raw_mods
            return analizar_telemetria_masterlist(
                masterlist_yaml=masterlist_yaml,
                plugins_activos=plugins_activos,
                game_data_dir=game_data_dir,
                mo2_data_root=mo2_data_root,
                mods_dir=mods_dir,
                profile=profile,
            )

        try:
            return await asyncio.to_thread(_ejecutar)
        except Exception as exc:  # noqa: BLE001 — telemetría informativa: nunca debe romper un sort exitoso
            logger.warning("Fallo inesperado al calcular telemetría del masterlist: %s", exc)
            return None

    async def _cerrar_journal_tras_fallo(
        self,
        journal_tx_id: int | None,
        tx: SnapshotTransactionLock,
        *,
        contexto: str,
    ) -> _Recuperacion:
        """Cierra la TX del journal según lo que PROBÓ el restore (A1). Helper único.

        Propiedad: la TX sólo pasa a ROLLED_BACK si el lock restauró todos los
        snapshots sin veto, o si probó que la operación frenó antes de mutar y el
        perfil sigue como al entrar (``sin_mutacion``). Un restore VETADO por terminalidad desconocida (LOOT
        o el worker pudieron seguir vivos) o INCOMPLETO deja la TX PENDIENTE con
        un ``critical`` correlacionable por ``tx_id`` — misma regla que
        ``synthesis_service`` y ``dyndolod_service``. Toda rama ``except`` de
        :meth:`sort_load_order` con TX pasa por acá (ancla:
        ``tests/test_loot_journal_veto.py``).

        Sin ``pipeline_stage`` a propósito: el servicio está clasificado sin
        cobertura de etapa (``_SERVICIOS_SIN_COBERTURA`` en
        ``tests/test_dyndolod_service.py``) y cerrarla es otro cambio.
        """
        recuperacion = _Recuperacion.del_lock(tx)
        if journal_tx_id is None or self._journal is None:
            return recuperacion
        if not recuperacion.probada and not recuperacion.sin_mutacion:
            logger.critical(
                "LOOT: la transacción %d del journal queda PENDIENTE tras %s: rollback %s; "
                "recuperación manual desde los snapshots %s",
                journal_tx_id,
                contexto,
                "VETADO por deriva"
                if recuperacion.deriva
                else "VETADO por terminalidad desconocida"
                if recuperacion.vetado
                else "incompleto o no ejecutado",
                [snapshot for _, snapshot in recuperacion.snapshots],
                extra={"tx_id": journal_tx_id},
            )
            return recuperacion
        await self._mark_journal_rolled_back(journal_tx_id)
        return recuperacion

    async def _mark_journal_rolled_back(self, journal_tx_id: int | None) -> None:
        """Marca la transacción del journal como rolled-back (best-effort).

        Se llama en los caminos de excepción del sort; si el journal falla acá
        (sqlite/IO) NO debe enmascarar el error original ni romper el contrato
        de respuesta serializable — se suprime con log (review Copilot PR #243).
        """
        if journal_tx_id is None or self._journal is None:
            return
        try:
            await self._journal.mark_transaction_rolled_back(journal_tx_id)
        except Exception:  # noqa: BLE001 — boundary best-effort del journal
            logger.error(
                "Fallo al marcar la transacción del journal %d como rolled-back",
                journal_tx_id,
                exc_info=True,
            )
