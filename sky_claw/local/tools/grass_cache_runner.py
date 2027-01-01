"""GrassCacheRunner — crash-loop supervisor del precache de grass NGIO (PR-4).

Fase C del Stage 8 del SOP (No Grass In Objects). El precache lanza SkyrimSE.exe
(vía MO2, perfil dedicado del PR-3) con el flag ``PrecacheGrass.txt`` junto al
exe; NGIO escanea celdas escribiendo ``.cgid`` en ``overwrite/Grass/`` y el
juego **crashea repetidamente por diseño** (memory leak del Creation Engine).
El plugin MO2 de NGIO que auto-relanza corre dentro del GUI (no headless):
**Sky-Claw ES el "Restart on Crash"**.

Semántica de señales (ninguna única es autoritativa — D5):
- **Fin** = NGIO borró el flag (mecanismo documentado para gestores sin plugin).
  Postcheck fail-closed: flag borrado + cero ``.cgid`` → ``success=False``
  (fallo silencioso por zero-bounds).
- **Crash** = el proceso del juego murió Y el flag sigue presente → relanzar.

Disciplinas del repo que este runner respeta:
- **Agnóstico de HITL/bus** (gate único en ``HitlGateMiddleware``, PR #173;
  capa agente lock-only #217): stall/disco/timeout cortan y devuelven un
  resultado estructurado (``outcome``) para que la capa strategy (PR-5) decida.
- **El caché previo no se destruye sin decisión** (P0 SAFE CACHE, F-01): NGIO
  borra ``.cgid``/``.dgid``/``.fail`` cuando el flag no tiene progreso, así que
  escribir el flag es el punto sin retorno. Lo decide
  ``grass_cache_safety.preparar_arranque`` —``new`` exige caché vacío,
  ``resume`` nunca trunca, ``rebuild`` exige aprobación + respaldo verificado—
  y al salir el flag se archiva antes de neutralizarlo.
- **Progreso por callback inyectado** (patrón ``router.progress_callback``):
  jamás publica al CoreEventBus; un observador roto no mata un run de 12 h.
- **Anti-huérfanos**: todo camino de salida pasa por ``close_game()`` (árbol de
  MO2, M-8) MÁS el kill directo del PID del juego (D7b — si MO2 salió tras
  lanzar, el juego reparentado queda fuera del árbol de ``close_game``).

⚠️ Relojes: ``psutil.create_time`` es epoch wall-clock (``time.time()``); los
deadlines usan ``time.monotonic()``. Jamás mezclarlos (D1).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import logging
import pathlib
import re
import shutil  # import de módulo completo: los tests mockean shutil.disk_usage
import stat
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final, Literal, TypeVar

import psutil  # import de módulo completo: los tests reemplazan el objeto entero

from sky_claw.app.db.locks import LockLeaseLostError
from sky_claw.app.security.links import path_present
from sky_claw.app.security.path_validator import assert_safe_component
from sky_claw.local.mo2.grass_overlay import VeredictoI2, clasificar_proveedores_de_grass
from sky_claw.local.mo2.grass_profile import EvidenciaI2Autenticada
from sky_claw.local.mo2.vfs import GameLaunchTimeoutError, MO2Controller, spawn_no_creado
from sky_claw.local.mo2.vfs_attestation import (
    VfsAttestationError,
    build_attestation_challenge_for_source,
    capturar_modlist_bytes_seguro,
    digest_seccion_modlist,
    exigir_challenge_con_modlist,
    read_enabled_plugins,
    ruta_modlist_del_perfil,
)
from sky_claw.local.mo2.vfs_contracts import NGIO_BROKERED_UNAVAILABLE, VfsJob
from sky_claw.local.tools.grass_cache_fence import (
    Adquisicion,
    FenceAdquisicionError,
    FenceScope,
    adquirir_fence,
    exigir_fence_propio,
)
from sky_claw.local.tools.grass_cache_safety import (
    EXTENSIONES_CACHE,
    MODOS_GRASS_CACHE,
    PRECACHE_FLAG,
    EstadoAplicacion,
    GrassCacheMode,
    GrassCacheSafetyError,
    InventarioCache,
    NeutralizacionFlag,
    PlanArranque,
    aplicar_plan,
    exigir_cobertura_usvfs,
    exigir_flag_conservado,
    exigir_sin_flag_alternativo,
    inventariar_cache,
    neutralizar_flag,
    preparar_arranque,
    ruta_de_respaldo,
    ruta_del_flag_alternativo,
    verificar_respaldo_para_borrado,
)
from sky_claw.local.tools.grass_cache_verdict import (
    AlcanceCertificado,
    CacheObservado,
    EstadoLanzamiento,
    EvidenciaVeredicto,
    GrassCacheOutcome,
    GrassCacheVerdict,
    Terminalidad,
    VeredictoCache,
    evaluar_veredicto,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Coroutine

    from sky_claw.app.db.load_order_coordination import LoadOrderTransaction
    from sky_claw.app.security.path_validator import PathValidator
    from sky_claw.local.mo2.vfs_attestation import VfsAttestationChallenge
    from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker
    from sky_claw.local.mo2.vfs_session import VfsProcessSession

logger = logging.getLogger(__name__)

#: Espejo de ``vfs_broker._CONNECTED_WORKER_EXIT_DEADLINE_SECONDS``: cuánto puede
#: tardar el broker en confirmar la salida del worker tras cancelar un job.
_PLAZO_TEARDOWN_BROKER_S: Final = 90.0
#: Holgura del drenaje del lanzamiento brokered sobre la suma de sus esperas.
_MARGEN_DRENAJE_LANZAMIENTO_S: Final = 60.0

T = TypeVar("T")

_GIB = 1024**3
#: Flag que NGIO consume junto a SkyrimSE.exe; su borrado señala el fin.
#: La constante vive en ``grass_cache_safety`` (inventario, plan y runner tienen
#: que hablar del MISMO archivo); se re-exporta porque el servicio la importa
#: de acá desde PR-5.
_PRECACHE_FLAG = PRECACHE_FLAG
#: Margen (s) restado al wall-clock del lanzamiento para el filtro por
#: create_time (granularidad del reloj en Windows).
_CREATE_TIME_EPSILON = 1.0
#: Tope de bytes que el watchdog lee del flag por muestra (lectura incremental, en hilo).
_TOPE_LECTURA_FLAG = 1 << 20
#: Tope de bytes que se leen de un `.fail` (su contenido es un contador: `<n>\n`).
_TOPE_FALLO_BYTES = 64
#: Espera entre reintentos de la verificación de terminalidad (RD-10).
_ESPERA_TERMINALIDAD_S = 0.2
#: ``<WorldspaceEditorID>x<XXXX>y<YYYY>.cgid`` — el artefacto es POR CELDA, no por worldspace:
#: contar `.cgid` y compararlos con worldspaces esperados no es una comparación válida (1.0.13,
#: ``GidFileCache.cpp``: ``"Grass\\\\%sx%04dy%04d.cgid"``).
_WS_DE_ARTEFACTO = re.compile(r"^(?P<ws>.+)x-?\d+y-?\d+$", re.IGNORECASE)
#: Texto operatorio por razón del vocabulario cerrado (``grass_cache_verdict``).
_RAZONES_LEGIBLES: Final[dict[str, str]] = {
    "cache_ilegible": "no se pudo leer el caché al salir",
    "terminalidad_no_verificada": "no se pudo demostrar que SkyrimSE.exe terminó",
    "cache_vacio": "el caché quedó vacío (posible fallo silencioso por bounds nulos)",
    "limpieza_incompleta": "la limpieza del flag de precache no fue completa",
    "archivos_heredados_sin_procedencia": (
        "el caché presente ya estaba antes de esta corrida: no hay evidencia de regeneración"
    ),
    "sin_evidencia_de_esta_corrida": "no hay evidencia de avance de esta corrida sobre ese caché",
    "fallos_de_celda_atribuibles": "hay celdas que fallaron en esta corrida (archivos .fail)",
    "fallos_de_celda_historicos": "quedan celdas sin completar de intentos anteriores (archivos .fail)",
    "worldspaces_sin_artefactos": "hay worldspaces solicitados sin ningún artefacto",
    "outcome_no_completado": "el ritual no llegó a completarse",
    "sin_certificacion": "sin evidencia suficiente para certificar",
    "cancelado": "cancelado por el operador",
    "integridad_proveedor_excluido_violada": (
        "se detectó una alteración o borrado en un proveedor de grass excluido durante la corrida"
    ),
}

#: Cómo terminó el ritual. La definición vive en ``grass_cache_verdict`` (la política pura que
#: decide el veredicto la necesita y no puede depender de este módulo: sería un ciclo). Se re-exporta
#: porque el servicio y los tests la importan de acá desde PR-5.
#: ``GrassCacheOutcome`` se importa arriba.
GrassCachePhase = Literal["launching", "scanning", "crashed", "relaunching", "finished"]


def bloqueo_ngio(broker: VfsExecutionBroker | None) -> str | None:
    """Consulta local antes de preparar el perfil o el flag. Un broker sin capacidad explícita falla cerrado."""
    if broker is not None and getattr(broker, "admite_ngio", False) is not True:
        return NGIO_BROKERED_UNAVAILABLE
    return None


@dataclass(frozen=True, slots=True)
class _GamePid:
    """PID del juego + su ``create_time`` en el momento de la ATRIBUCIÓN.

    Se captura una sola vez, cuando ``_scan_for_game_sync`` identifica el
    proceso (no en el kill, más tarde): revalidar contra el ``create_time``
    capturado AHÍ es lo que demuestra que, al matar, seguimos hablando del
    MISMO proceso que atribuimos — no uno que el SO reusó después para otro
    ``SkyrimSE.exe`` de la misma instalación (p. ej. el usuario relanzó el
    juego manualmente entre la atribución y el kill — review Codex #316,
    mismo patrón que ``vfs.py`` #302). Además del tiempo de creación, un kill
    requiere haber observado el proceso en el árbol del lanzador del ritual.
    """

    pid: int
    create_time: float | None
    en_arbol_del_lanzador: bool = False


@dataclass(frozen=True, slots=True)
class GrassCacheConfig:
    """Configuración del crash-loop. TODOS los tiempos viven acá (los tests
    pasan intervalos diminutos — sin monkeypatch de constantes de módulo).

    Attributes:
        game_path: Directorio que contiene ``SkyrimSE.exe`` (ahí va el flag).
        overwrite_grass_dir: ``<mo2>/overwrite/Grass`` — NGIO lo crea al
            escribir el primer ``.cgid``; puede no existir aún.
        profile: Perfil MO2 dedicado a LANZAR (PR-3, el clon ``SkyClaw-GrassCache``).
            NO es la identidad del progreso: el clon es constante entre perfiles.
        progress_profile: Perfil MO2 de ORIGEN — la identidad con la que se
            archiva y se restaura la evidencia de progreso. Dos perfiles de
            origen distintos comparten ``overwrite/Grass`` y el mismo clon, así
            que atar el progreso al nombre del clon dejaría que el ``resume`` de
            uno reanudara con el progreso del otro (otro conjunto de mods). El
            servicio pasa acá el perfil activo del usuario. Vacío = se usa
            ``profile`` (compatibilidad con construcciones directas).
        max_runtime_s: Deadline global del ritual (default 12 h).
        max_restarts: Presupuesto de relanzamientos tras el intento inicial.
        stall_threshold: Crashes consecutivos sin ``.cgid`` nuevos → stall.
        relaunch_delay_s: Espera entre la muerte y el relanzamiento.
        spawn_window_s: Cuánto esperar a que SkyrimSE.exe aparezca tras MO2.
        poll_interval_s: Poll de la vigilancia (vida del juego, flag, disco).
        spawn_poll_interval_s: Poll más fino durante la ventana de spawn.
        heartbeat_interval_s: Cadencia del callback de progreso.
        min_free_bytes: Umbral de disco libre; por debajo se corta (disk_full).
        game_exe_names: Nombres de proceso del juego a localizar.
        mode: Contrato de arranque (P0 SAFE CACHE) — ``new`` exige caché
            vacío y sin progreso; ``resume`` exige progreso demostrable y no
            trunca el flag; ``rebuild`` exige aprobación y respaldo verificado.
            NGIO borra ``*.cgid``/``*.dgid``/``*.fail`` cuando el flag no tiene
            progreso, así que el default es el modo que NO destruye.
        rebuild_approval: Token literal de aprobación (``REBUILD``) para el
            modo destructivo. Se exige explícito en el payload HITL.
        backup_root: Raíz durable donde viven el respaldo verificado y la
            evidencia de progreso archivada (``<state>/grass_cache``). Sin ella
            no hay ``rebuild`` con caché preexistente ni ``resume`` archivado.
        ack_usvfs_no_verificado: Reconocimiento explícito de que la cobertura
            USVFS **no** está demostrada: el respaldo cubre ``overwrite/Grass``,
            no el ``Grass/`` de los mods habilitados que NGIO ve vía la VFS.
            Sin este reconocimiento, ``rebuild`` queda en HOLD.
    """

    game_path: pathlib.Path
    overwrite_grass_dir: pathlib.Path
    profile: str = "SkyClaw-GrassCache"
    max_runtime_s: float = 43200.0
    max_restarts: int = 200
    stall_threshold: int = 5
    relaunch_delay_s: float = 5.0
    spawn_window_s: float = 120.0
    poll_interval_s: float = 5.0
    spawn_poll_interval_s: float = 1.0
    heartbeat_interval_s: float = 60.0
    min_free_bytes: int = _GIB
    game_exe_names: tuple[str, ...] = ("SkyrimSE.exe",)
    mode: GrassCacheMode = "new"
    rebuild_approval: str | None = None
    backup_root: pathlib.Path | None = None
    ack_usvfs_no_verificado: bool = False
    progress_profile: str = ""
    #: Worldspaces que el payload pidió precachear (Fase A). Viaja al resultado como identidad de
    #: la corrida y como requisito de certificación: un worldspace pedido sin NINGÚN artefacto no
    #: permite certificar (F-12/C1). Vacío = no se pidió filtro explícito.
    worldspaces: tuple[str, ...] = ()
    #: Cada cuánto se muestrea el progreso durante la vigilancia (barato: nombres, no `stat`).
    progress_poll_interval_s: float = 30.0
    #: Sin NINGÚN cambio observable en el caché ni en el flag durante este tiempo, con el proceso
    #: vivo, el run se corta como ``stalled``. NGIO usa 60 s para su propio freeze-check: 600 s es
    #: 10× más conservador y evita competir con él.
    stall_progress_s: float = 600.0
    #: Gracia desde el spawn del ciclo antes de empezar a medir: cargar el mundo puede tardar.
    stall_grace_s: float = 1200.0
    #: Cuánto esperar, después de matar, para poder DEMOSTRAR que el proceso terminó. Sin esto, la
    #: latencia normal de muerte degradaría a ``unknown`` un run perfecto (RD-10).
    terminality_wait_s: float = 10.0
    fence_scope: FenceScope | None = None
    fence_run_id: str | None = None
    vfs_config_mod: str | None = None
    reserva_operacional: LoadOrderTransaction | None = dataclasses.field(default=None, compare=False, repr=False)
    #: Evidencia I-2 autenticada post-preparar_modlist_brokered (PR-E).
    evidencia_usvfs: EvidenciaI2Autenticada | None = dataclasses.field(default=None, compare=False, repr=False)

    @property
    def perfil_de_progreso(self) -> str:
        """Identidad del progreso archivado: perfil de ORIGEN, no el del clon.

        Único punto donde se decide: las DOS superficies que archivan/restauran
        evidencia —``preparar_arranque`` y ``neutralizar_flag``— leen de acá, así
        que no pueden divergir. El fallback a ``profile`` mantiene el
        comportamiento de una construcción directa (tests, uso embebido); en
        producción el servicio siempre pasa ``progress_profile``.
        """
        return self.progress_profile or self.profile

    def __post_init__(self) -> None:
        if not self.game_path.is_dir():
            raise ValueError(f"game_path no es un directorio existente: {self.game_path}")
        if not self.overwrite_grass_dir.parent.is_dir():
            raise ValueError(
                f"El parent de overwrite_grass_dir no existe: {self.overwrite_grass_dir.parent} "
                "(el probe de disco necesita un ancestro real)."
            )
        assert_safe_component(self.profile, field="profile")
        if self.mode not in MODOS_GRASS_CACHE:
            raise ValueError(f"mode debe ser uno de {MODOS_GRASS_CACHE}, no {self.mode!r}")
        if self.max_restarts < 1:
            raise ValueError(f"max_restarts debe ser >= 1, no {self.max_restarts}")
        if self.stall_threshold < 1:
            raise ValueError(f"stall_threshold debe ser >= 1, no {self.stall_threshold}")
        for campo in ("max_runtime_s", "spawn_window_s", "poll_interval_s", "spawn_poll_interval_s"):
            if getattr(self, campo) <= 0:
                raise ValueError(f"{campo} debe ser > 0")
        if not self.game_exe_names:
            raise ValueError("game_exe_names no puede estar vacío")
        if self.terminality_wait_s < 0:
            raise ValueError("terminality_wait_s no puede ser negativo")
        if self.stall_progress_s <= 0:
            raise ValueError("stall_progress_s debe ser > 0")
        if self.stall_grace_s < 0:
            raise ValueError("stall_grace_s no puede ser negativo")
        if self.progress_poll_interval_s <= 0:
            raise ValueError("progress_poll_interval_s debe ser > 0")
        if self.progress_poll_interval_s > self.stall_progress_s:
            raise ValueError(
                "progress_poll_interval_s no puede superar stall_progress_s: "
                "el watchdog no detectaría el stall antes de que venza el deadline"
            )
        for ws in self.worldspaces:
            assert_safe_component(ws, field="worldspaces")
        if not any((self.game_path / nombre).is_file() for nombre in self.game_exe_names):
            # Sin este guard, un game_path equivocado (p.ej. la raíz de MO2)
            # recibe el flag donde NGIO jamás lo ve: el juego corre en modo
            # normal hasta agotar el deadline de 12 h.
            raise ValueError(
                f"game_path no contiene el ejecutable del juego ({', '.join(self.game_exe_names)}): {self.game_path}"
            )


@dataclass(frozen=True, slots=True)
class GrassCacheProgress:
    """Foto de progreso para el callback (GUI/Telegram vía capa servicio)."""

    phase: GrassCachePhase
    crash_count: int
    cgid_count: int
    cache_size_mb: float
    elapsed_s: float


@dataclass(frozen=True, slots=True)
class GrassCacheRunResult:
    """Resultado estructurado del ritual (el dict success/message es de PR-5).

    ``success=True`` SOLO con ``outcome="completed"`` y ``cgid_count > 0``
    (postcheck fail-closed — D5). ``cancelled``/``stalled`` son derivables de
    ``outcome`` pero explícitos (contrato del plan maestro).
    """

    success: bool
    message: str
    outcome: GrassCacheOutcome
    crash_count: int
    cgid_count: int
    cache_size_mb: float
    elapsed_s: float
    cancelled: bool = False
    stalled: bool = False
    #: Modo con el que arrancó el ritual (contrato P0 SAFE CACHE).
    mode: GrassCacheMode = "new"
    #: Respaldo verificado del intento (cadena vacía si no hubo rebuild con caché).
    backup_dir: str = ""
    #: True si el flag ``PrecacheGrass.txt`` NO se pudo eliminar al salir.
    flag_residual: bool = False
    #: True si el flag se borró pero su progreso NO se pudo archivar: la
    #: evidencia de reanudación de este caché se perdió.
    progreso_perdido: bool = False
    #: True si quedó el flag ALTERNATIVO (``PrecacheGrass.txt.txt``) en disco: no es
    #: nuestro y no se borra, pero la limpieza no es completa mientras exista.
    flag_alternativo_residual: bool = False
    #: Errores concretos de la limpieza (archivado/borrado del flag).
    limpieza_errores: tuple[str, ...] = ()
    #: Veredicto de la política (P1): qué se puede afirmar del caché que quedó.
    verdict: GrassCacheVerdict = "unknown"
    #: True SÓLO si ``verdict == "completed_verified"`` (D1: ``success`` no es certificación).
    certificado: bool = False
    #: Por qué NO se certificó (vocabulario cerrado de ``grass_cache_verdict``).
    verdict_razones: tuple[str, ...] = ()
    #: Alcance de la certificación (D2): corrida completa / trabajo de la corrida / ninguno.
    alcance_certificado: AlcanceCertificado = "ninguno"
    #: Evidencia observada, serializable (identidad, inventarios, `.fail`, progreso, terminalidad).
    evidencia: dict[str, Any] = field(default_factory=dict)


class _PerfilNgioRechazadoError(OSError):
    """La atestación o el respaldo ya no describen el perfil autorizado. Nunca se reintenta."""


class _CancelacionAntesDeAbrirNgioError(OSError):
    """El operador canceló durante el escaneo final, antes de remitir el job NGIO."""


class _PlazoGlobalNgioError(TimeoutError):
    """El escaneo final consumió el plazo global antes de remitir el job NGIO."""


class _AperturaNgioVencidaError(Exception):
    """La apertura NGIO superó su plazo de arranque y se canceló.

    ``confirmada`` dice si el broker observó el cierre del job antes de
    propagar la cancelación (sólo así la salida puede ir por no-spawn).
    """

    def __init__(self, *, confirmada: bool) -> None:
        super().__init__("plazo de arranque de la sesión NGIO vencido")
        self.confirmada = confirmada


@dataclass(frozen=True, slots=True)
class _CorteDeLanzamiento:
    """Veredicto que BLOQUEA un lanzamiento, con su código del contrato.

    Lo devuelve :meth:`GrassCacheRunner._autorizar_lanzamiento`, el único punto
    que autoriza un ``launch_game()``. ``outcome`` es el código que viaja al
    resultado/journal; ``motivo`` explica el estado concreto que lo invalidó.
    """

    outcome: GrassCacheOutcome
    motivo: str


async def esperar_terminar(trabajo: Awaitable[T], *, descripcion: str) -> T:
    """Espera un trabajo en HILO sin poder abandonarlo por cancelación.

    ``asyncio.to_thread`` no es cancelable: al cancelar la tarea, el ``await``
    levanta ``CancelledError`` y **el hilo sigue escribiendo**. Cualquier
    ``await`` normal devuelve el control con el trabajo en vuelo, y quien espera
    suelta lo que protegía —locks, la limpieza del flag— sobre un estado que
    todavía cambia. Los dos casos que lo necesitan: la escritura del flag del
    runner (B11) y la preparación del respaldo del servicio (con los dos locks
    del ritual tomados).

    **Cómo lo garantiza.** ``asyncio.shield`` sobre la tarea del hilo: al recibir
    ``CancelledError`` no se propaga mientras el trabajo siga vivo; se vuelve a
    esperar hasta que TERMINA y recién entonces se levanta la cancelación (o el
    error del trabajo, si falló). El llamador nunca ve un ``return`` con trabajo
    pendiente, así que puede decidir con el estado consolidado.

    Args:
        trabajo: awaitable que corre en otro hilo (``asyncio.to_thread(...)``).
        descripcion: qué trabajo es, para el mensaje de diagnóstico.

    Raises:
        asyncio.CancelledError: el llamador fue cancelado (después de drenar).
    """
    tarea = asyncio.ensure_future(trabajo)
    cancelado = False
    fallo: BaseException | None = None
    while True:
        try:
            await asyncio.shield(tarea)
            break
        except asyncio.CancelledError:
            # Si la tarea ya terminó, el estado está consolidado: se sale.
            # Si no, se sigue esperando al hilo antes de propagar.
            cancelado = True
            if tarea.done():
                break
        except Exception as exc:  # noqa: BLE001 — el error del hilo es opaco: se re-lanza tal cual
            fallo = exc
            break
    if cancelado:
        with contextlib.suppress(Exception):
            tarea.result()  # consume la excepción del trabajo: gana la cancelación
        raise asyncio.CancelledError
    if fallo is not None:
        raise fallo
    return tarea.result()


class GrassCacheRunner:
    """Supervisor del crash-loop: lanza, vigila, relanza y corta con criterio.

    Args:
        config: Presupuestos y paths del ritual.
        mo2: Controller inyectado (``launch_game``/``close_game`` — D2).
        path_validator: Sandbox opcional; valida el path del flag en el ctor
            (patrón ``XEditRunner``: fallar temprano, antes de tocar nada).
        on_progress: Callback async opcional (D3). Sus excepciones ``Exception``
            se suprimen con warning; ``CancelledError`` propaga.

    Raises:
        PathViolationError: Si el path del flag queda fuera del sandbox del
            *path_validator* (fail-early: antes de escribir nada).
    """

    def __init__(
        self,
        config: GrassCacheConfig,
        mo2: MO2Controller,
        *,
        path_validator: PathValidator | None = None,
        on_progress: Callable[[GrassCacheProgress], Awaitable[None]] | None = None,
        exigir_reserva: Callable[[], Awaitable[None]] | None = None,
        vfs_broker: VfsExecutionBroker | None = None,
    ) -> None:
        self._config = config
        self._mo2 = mo2
        self._on_progress = on_progress
        self._exigir_reserva = exigir_reserva
        self._vfs_broker = vfs_broker
        self._sesion_ngio: VfsProcessSession | None = None
        self._apertura_ngio_cerrada = False
        flag = config.game_path / _PRECACHE_FLAG
        self._flag_path = path_validator.validate(flag, strict_symlink=False) if path_validator else flag
        self._start_mono = 0.0
        #: Plan de arranque aplicado (None si el run no llegó al preflight).
        self._plan: PlanArranque | None = None
        #: Bytes exactos del flag que la autorización del intento EN CURSO aceptó.
        #: En el primer lanzamiento son los del plan; en un relanzamiento, el
        #: progreso que NGIO escribió y que `_corte_del_relanzamiento` validó. El
        #: job brokered firma ESTOS bytes: firmar los del plan haría que el worker
        #: rechace todo relanzamiento tras un crash productivo.
        self._flag_autorizado: bytes | None = None
        #: Evento de cancelación del run en curso (lo consulta la apertura brokered).
        self._cancel_evento: asyncio.Event | None = None
        #: Respaldo verificado de este run ("" si no hubo rebuild con caché).
        self._backup_dir = ""
        #: Resultado de archivar+borrar el flag (None si el run no adoptó el flag).
        self._neutralizacion: NeutralizacionFlag | None = None
        #: True si el fallo de limpieza ya se logueó al neutralizar: `run()` no lo repite.
        self._limpieza_logueada = False
        # -- P1: evidencia y watchdog (ver `grass_cache_verdict`) --
        #: Evidencia de egreso; `run()` la RE-EVALÚA con el resultado real de la limpieza (RD-11).
        self._evidencia: EvidenciaVeredicto | None = None
        #: (nombre, tamaño) del caché ANTES del primer lanzamiento: procedencia de lo heredado.
        self._baseline_entradas: frozenset[tuple[str, int]] = frozenset()
        #: nombre → contenido de cada `.fail` del baseline (atribución por contenido, no por fecha).
        self._fallos_previos: dict[str, bytes] = {}
        #: El watchdog observó avanzar algún indicador durante la corrida.
        self._progreso_observado = False
        #: Segundos sin avance observable en el corte por stall (None si no aplica).
        self._progreso_detenido_s: float | None = None
        #: Tri-estado de terminalidad del proceso del juego (RD-10 / H2).
        # H2/H5: ANTES de cualquier spawn el estado correcto es "sin_proceso", no "terminado".
        self._terminalidad: Terminalidad = "sin_proceso"
        #: Atribución POR INTENTO: un PID de un intento anterior no prueba nada sobre el actual.
        self._atribuciones: dict[int, _GamePid] = {}
        #: ¿Se pidió el spawn en este intento? y ¿desde qué epoch wall-clock buscarlo?
        self._spawn_solicitado: dict[int, bool] = {}
        self._epoch_del_intento: dict[int, float] = {}
        self._intento_actual = 0
        #: Qué pasó con el lanzamiento del intento actual (H2/H5).
        self._lanzamiento: EstadoLanzamiento = "no_intentado"
        #: Conteo barato de TODOS los artefactos al cerrar (H-C: `.dgid`/`.fail` también son caché).
        self._conteo_artefactos: CacheObservado | None = None
        #: El conteo al cerrar no se pudo leer: la evidencia de salidas parciales es incompleta.
        self._conteo_ilegible = False
        #: `.fail` presentes pero ilegibles en el inventario de egreso (B4).
        self._fallos_ilegibles: frozenset[str] = frozenset()
        #: PID de MO2 por intento: si el lanzador sigue vivo, una búsqueda vacía no es ausencia (B2).
        self._mo2_pid_del_intento: dict[int, int] = {}
        #: Identidad de la corrida y ámbito físico del fence (I1).
        self._run_id = config.fence_run_id or uuid.uuid4().hex
        self._scope = config.fence_scope or FenceScope.desde_config(
            game_path=self._config.game_path,
            overwrite_grass_dir=self._config.overwrite_grass_dir,
        )
        #: Adquisición vigente de esta corrida (None = no se intentó o se compensó).
        self._fence: Adquisicion | None = None
        #: ¿Se demostró ausencia integral de procesos del intento al cerrar? (I3)
        self._ausencia_integral = True  # todavía no se pidió ningún lanzamiento
        #: Worldspaces que NGIO DECLARÓ terminados (líneas `ws_` del flag): evidencia, no requisito.
        self._ws_declarados: set[str] = set()
        #: Offset de lectura incremental del flag y última muestra del watchdog.
        self._flag_offset = 0
        self._muestra_previa: tuple[int, int, int, int] | None = None
        self._ultimo_avance_mono: float | None = None
        self._proximo_probe_mono = 0.0

    @property
    def neutralizacion(self) -> NeutralizacionFlag | None:
        """Resultado de archivar/borrar el flag, o ``None`` si no se adoptó."""
        return self._neutralizacion

    @property
    def terminalidad(self) -> Terminalidad:
        """Última terminalidad observada del proceso del juego (H2/H5).

        El servicio la consulta también cuando el run propaga una excepción (cancelación dura): sin
        esto, un teardown destruiría el perfil temporal que un proceso vivo pueda estar usando.
        """
        return self._terminalidad

    @property
    def terminalidad_integral(self) -> bool:
        """¿Se demostró el cierre INTEGRAL del intento? (I3)

        Verdadero sólo si la terminalidad es `terminado`/`sin_proceso` **y** el último re-escaneo
        demostró ausencia de procesos relevantes. Es la evidencia que el servicio exige para
        autorizar la liberación del fence.
        """
        return self._terminalidad in ("terminado", "sin_proceso") and self._ausencia_integral

    @property
    def fence_run_id(self) -> str:
        """Identidad de la corrida para el marcador persistido."""
        return self._run_id

    @property
    def lanzamiento(self) -> EstadoLanzamiento:
        """Estado del último lanzamiento intentado (``no_intentado``/``rechazado``/…)."""
        return self._lanzamiento

    # ------------------------------------------------------------------
    # API pública
    # ------------------------------------------------------------------

    async def run(self, cancel_event: asyncio.Event | None = None) -> GrassCacheRunResult:
        """Ejecuta el ritual y publica si el flag quedó NEUTRALIZADO.

        El cuerpo real es :meth:`_run_interno`; este wrapper existe porque la
        limpieza del flag ocurre en su ``finally`` (tiene que correr también
        ante ``CancelledError``/``KeyboardInterrupt``), o sea DESPUÉS de que el
        resultado está construido. Sin este paso, un ``unlink`` que falla se
        reportaba como limpieza exitosa y el juego del usuario quedaba
        arrancando en modo precache sin que nadie lo supiera.

        Raises:
            FileNotFoundError: ``ModOrganizer.exe`` ausente (misconfiguración —
                propaga desde ``launch_game``; la capa servicio la reporta).
            GrassCacheSafetyError: El arranque no cumple las precondiciones de
                su modo (F-01). Se levanta ANTES de tocar el flag o lanzar nada.
        """
        try:
            resultado = await self._run_interno(cancel_event)
        except BaseException:
            # La cancelación (o un bug) NO puede tragarse una limpieza fallida:
            # el ``finally`` de ``_run_interno`` ya archivó y borró el flag, pero
            # si esa limpieza no fue completa el resultado nunca se construye y
            # el fallo no llega a ningún lado —el flag queda en disco y nadie lo
            # dice—. Se publica ANTES de propagar y se preserva la excepción
            # original (la cancelación sigue siendo cancelación para el llamador).
            self._avisar_limpieza_incompleta()
            raise
        limpieza = self._neutralizacion
        limpio = limpieza is None or limpieza.limpio
        # RD-11: el veredicto NO puede quedar cerrado antes de neutralizar el flag. Se RE-EVALÚA la
        # misma evidencia con el resultado real de la limpieza; el provisional nunca se publica.
        resultado = self._veredicto_final(resultado, limpio=limpio)
        # El runner NO libera el fence: la autoridad sobre los leases es del servicio (I5). Publica
        # la evidencia (run_id + terminalidad integral) y el servicio decide con assert_owned real.
        if self._neutralizacion is not None and self._terminalidad not in ("terminado", "sin_proceso"):
            # H2/H5: el archivado del progreso se omitió a propósito (caché posiblemente en curso).
            # Aplica también a los caminos sin evidencia de egreso (timeout, cancelación, cortes).
            resultado = dataclasses.replace(resultado, evidencia={**resultado.evidencia, "archivado_omitido": True})
        if limpieza is not None and not limpieza.limpio:
            self._avisar_limpieza_incompleta()
            # Una limpieza incompleta no es éxito, ni aunque el outcome haya
            # sido "completed": el contrato no depende de que el servicio lo
            # corrija más arriba.
            return dataclasses.replace(
                resultado,
                success=False,
                message=(f"{resultado.message} | " if resultado.message else "")
                + "Limpieza del flag incompleta: "
                + ("; ".join(limpieza.errores) or "causa desconocida"),
                flag_residual=not limpieza.borrado,
                flag_alternativo_residual=limpieza.alternativo_residual,
                progreso_perdido=limpieza.progreso_perdido,
                limpieza_errores=limpieza.errores,
            )
        return resultado

    def _veredicto_final(self, resultado: GrassCacheRunResult, *, limpio: bool) -> GrassCacheRunResult:
        """Cierra el veredicto con el resultado REAL de la neutralización (RD-11).

        El veredicto provisional se calculó al salir del ritual, cuando todavía no se sabía si el
        flag quedó limpio. Se re-evalúa la MISMA evidencia con ``limpieza_limpia`` real (una sola
        política, un solo lugar que decide) y se publica recién ahora. Los caminos que no dejan
        evidencia de egreso (timeout, cancelación, cortes de contrato) conservan su veredicto.
        """
        if self._evidencia is None:
            return resultado
        evidencia = dataclasses.replace(self._evidencia, limpieza_limpia=limpio)
        self._evidencia = evidencia
        veredicto = evaluar_veredicto(evidencia)
        evidencia_dict = {**resultado.evidencia, **veredicto.a_dict()}
        if self._neutralizacion is not None and self._terminalidad not in ("terminado", "sin_proceso"):
            # H2/H5: el archivado del progreso se omitió a propósito (caché posiblemente en curso).
            evidencia_dict["archivado_omitido"] = True
        return dataclasses.replace(
            resultado,
            success=veredicto.exito_operacional,
            verdict=veredicto.verdict,
            certificado=veredicto.certificado,
            verdict_razones=veredicto.razones,
            alcance_certificado=veredicto.alcance_certificado,
            evidencia=evidencia_dict,
            message=self._mensaje_de_veredicto(veredicto),
        )

    @staticmethod
    def _mensaje_de_veredicto(veredicto: VeredictoCache) -> str:
        """Mensaje operatorio. Un resultado no certificado NUNCA recomienda rebuild (D1)."""
        if veredicto.certificado:
            return ""
        razones = "; ".join(_RAZONES_LEGIBLES.get(razon, razon) for razon in veredicto.razones)
        return (
            "El precache terminó, pero NO se pudo certificar el caché: "
            f"{razones or 'sin evidencia suficiente'}. El caché se conserva y la evidencia queda en "
            "el campo `evidencia` del resultado; no se declara una generación válida."
        )

    def _avisar_limpieza_incompleta(self) -> None:
        """Publica el fallo de limpieza del ``finally`` — también al propagar.

        Es el único punto donde el fallo de ``neutralizar_flag`` se hace visible
        cuando el run NO termina devolviendo un resultado (cancelación, error):
        sin esto, un ``unlink`` fallido después de adoptar el flag quedaba
        silencioso. El resultado estructurado (``success=False``,
        ``flag_residual``, ``limpieza_errores``) sigue siendo el otro camino.
        """
        limpieza = self._neutralizacion
        if limpieza is None or limpieza.limpio:
            return
        if self._limpieza_logueada:
            # El fallo ya se publicó al neutralizar (`_neutralizar_flag_drenado`):
            # repetirlo acá duplicaba el mismo warning en el camino normal.
            return
        self._limpieza_logueada = True
        if limpieza.alternativo_residual:
            logger.warning(
                "Queda un flag ALTERNATIVO residual (%s): no es de este run y no se borra, pero NGIO "
                "puede abrirlo como flag de progreso. La limpieza no es completa. Errores: %s",
                ruta_del_flag_alternativo(self._config.game_path),
                "; ".join(limpieza.errores) or "desconocido",
            )
        if limpieza.borrado:
            logger.warning(
                "El flag %s se borró, pero su progreso NO se archivó: la reanudación de este "
                "caché se perdió. Errores: %s",
                self._flag_path,
                "; ".join(limpieza.errores) or "desconocido",
            )
        else:
            logger.warning(
                "El flag %s NO se pudo eliminar: el juego puede arrancar en modo precache. Errores: %s",
                self._flag_path,
                "; ".join(limpieza.errores) or "desconocido",
            )

    async def _run_interno(self, cancel_event: asyncio.Event | None = None) -> GrassCacheRunResult:
        """Crash-loop supervisado (ver :meth:`run`)."""
        cancel = cancel_event if cancel_event is not None else asyncio.Event()
        self._cancel_evento = cancel
        self._start_mono = time.monotonic()
        crash_count = 0
        stall_streak = 0
        game_ever_seen = False
        game_pid: _GamePid | None = None
        # Un flag que NO escribimos nosotros no es nuestro para borrarlo: si el
        # guard de abajo se niega, el ``finally`` no puede destruir el progreso
        # de un precache ajeno (sería cambiar un borrado de caché por otro).
        flag_apropiado = False

        # -- Pre-vuelo: sin side effects hasta pasar estos guards --
        if cancel.is_set():
            return self._resultado("cancelled", "Cancelado antes de iniciar.", crash_count, (0, 0))
        bloqueo = bloqueo_ngio(self._vfs_broker)
        if bloqueo is not None:
            return self._resultado("spawn_failed", bloqueo, crash_count, (0, 0))
        if await self._free_disk_bytes() < self._config.min_free_bytes:
            return self._resultado(
                "disk_full",
                "Espacio en disco insuficiente para arrancar el precache.",
                crash_count,
                await self._snapshot_cache(),
            )

        try:
            await self._comprobar_reserva()
            # P0 SAFE CACHE (F-01): NGIO borra .cgid/.dgid/.fail cuando el flag
            # no tiene progreso, así que escribir el flag es el punto sin
            # retorno. El plan lo decide grass_cache_safety (misma función que
            # usa el servicio): NEW exige caché vacío, RESUME nunca trunca,
            # REBUILD exige aprobación + respaldo VERIFICADO.
            # Drenada: si la cancelación llega mientras se COPIA el respaldo, el
            # servicio soltaría los dos locks y haría teardown del perfil con el
            # hilo todavía escribiendo. `esperar_terminar` retiene la cancelación
            # hasta que el hilo termina.
            plan = await self._drenar_mutacion(
                asyncio.to_thread(
                    preparar_arranque,
                    modo=self._config.mode,
                    game_path=self._config.game_path,
                    grass_dir=self._config.overwrite_grass_dir,
                    aprobacion=self._config.rebuild_approval,
                    raiz_estado=self._config.backup_root,
                    ack_usvfs_no_verificado=self._config.ack_usvfs_no_verificado,
                    perfil=self._config.perfil_de_progreso,
                    perfil_clon=self._config.profile,
                    evidencia_usvfs=self._evidencia_usvfs_efectiva(),
                ),
                descripcion="preparar_arranque",
            )
            self._plan = plan
            # Cancelación COOPERATIVA pedida durante la preparación: sin este
            # corte, el runner escribía el flag vacío y lanzaba el juego igual,
            # porque el evento sólo se miraba después del lanzamiento.
            if cancel.is_set():
                return self._resultado(
                    "cancelled",
                    "Cancelado durante la preparación del arranque.",
                    crash_count,
                    (0, 0),
                )
            self._backup_dir = ruta_de_respaldo(plan)
            # Baseline de PROCEDENCIA (P1/H4): qué archivos ya estaban ANTES del primer spawn. Se
            # captura antes de aplicar el plan porque escribir el flag es el punto sin retorno: si el
            # inventario inicial no se puede verificar, no se toca el disco ni se lanza nada.
            try:
                self._baseline_entradas, self._fallos_previos = await esperar_terminar(
                    asyncio.to_thread(self._capturar_baseline_sync),
                    descripcion="baseline_cache",
                )
            except OSError:
                logger.warning(
                    "No se pudo inventariar el caché antes de arrancar: el run se detiene sin lanzar.",
                    exc_info=True,
                )
                evidencia = EvidenciaVeredicto(
                    outcome="cache_cambio_despues_del_plan",
                    modo=self._config.mode,
                    terminalidad="terminado",
                    limpieza_limpia=None,
                    evidencia_ilegible=True,
                    baseline_ilegible=True,
                )
                self._evidencia = evidencia
                veredicto = evaluar_veredicto(evidencia)
                return self._resultado(
                    "cache_cambio_despues_del_plan",
                    "No se pudo verificar el inventario inicial del caché de grass (baseline "
                    "ilegible): sin procedencia demostrable no se lanza el juego ni se escribe el flag.",
                    crash_count,
                    (0, 0),
                    veredicto=veredicto,
                    evidencia={**self._evidencia_a_dict(evidencia), **veredicto.a_dict()},
                )
            if self._config.fence_run_id is None:
                adquisicion = await self._persistir_fence(0, lanzamiento="no_intentado")
                if not adquisicion.ok:
                    return self._resultado(
                        "spawn_failed",
                        f"No se pudo garantizar la exclusión del ritual. {adquisicion.bloqueo or ''}",
                        0,
                        (0, 0),
                    )
            await self._comprobar_reserva()
            # El try cubre DESDE la escritura del flag: una cancelación dura
            # durante el snapshot inicial o el primer progress (que propaga
            # CancelledError) también debe limpiar el flag en el finally.
            # El estado de la aplicación se lee TAMBIÉN si la verificación
            # posterior falla: si la sustitución ocurrió, el flag en disco es
            # nuestro y limpiarlo sigue siendo responsabilidad de este run.
            estado_aplicacion = EstadoAplicacion()
            try:
                await self._aplicar_plan_en_seccion_critica(plan, estado_aplicacion)
            finally:
                # La sección crítica NO vuelve mientras el hilo de escritura
                # siga vivo, así que acá el estado en disco ya es conocido: si
                # la sustitución ocurrió (aunque la cancelación o un error
                # lleguen después), el flag es nuestro y limpiarlo es
                # responsabilidad de este run.
                if estado_aplicacion.escrito:
                    flag_apropiado = True
            # Con la escritura consolidada, el flag —escrito por el plan o
            # conservado como evidencia de reanudación— queda bajo custodia de
            # este run, que es quien lo archiva y lo neutraliza al salir.
            flag_apropiado = True
            # Baseline del stall detector: el estado del cache ANTES del primer
            # lanzamiento — un primer ciclo sin .cgid nuevos ya cuenta como racha.
            last_snapshot = await self._snapshot_cache()
            await self._emit_progress("launching", crash_count)

            # ``intento`` = lanzamientos ya hechos: el 0 es el autorizado por el plan.
            for intento in range(self._config.max_restarts + 1):
                if time.monotonic() - self._start_mono >= self._config.max_runtime_s:
                    # Deadline global también entre relanzamientos: acota el
                    # overshoot a un relaunch_delay (auditoría #287).
                    await self._cerrar_y_verificar(game_pid, cancel)
                    return self._resultado(
                        "timeout",
                        f"Deadline global de {self._config.max_runtime_s:.0f}s alcanzado; "
                        "el cache parcial se conserva.",
                        crash_count,
                        await self._snapshot_cache(),
                    )
                if cancel.is_set():
                    # Entre relanzamientos y antes del PRIMER spawn: el evento
                    # pedido durante el snapshot o el progress no puede terminar
                    # en un juego recién lanzado que nadie va a mirar.
                    return self._resultado(
                        "cancelled",
                        "Cancelado antes del lanzamiento.",
                        crash_count,
                        await self._snapshot_cache(),
                    )
                # Contrato único de autorización: se corre para TODOS los
                # lanzamientos —el primero incluido— inmediatamente antes del
                # spawn. Cubre los seis invariantes (flag esperado, inventario
                # sin cambios en NEW, respaldo aún válido en REBUILD, progreso
                # concordante en RESUME, progreso válido en todo relanzamiento y
                # ausencia del flag alternativo siempre).
                corte = await self._autorizar_lanzamiento(intento=intento, plan=plan)
                if corte is not None:
                    await self._cerrar_y_verificar(game_pid, cancel)
                    return self._resultado(corte.outcome, corte.motivo, crash_count, await self._snapshot_cache())
                # Invariante 6: la inspección hace E/S (hilo) y el callback
                # `launching` ya corrió. Entre el veredicto y el spawn se vuelven
                # a mirar cancelación y deadline: un juego que nadie va a mirar —
                # o un run fuera de plazo— no se lanza.
                if cancel.is_set():
                    await self._cerrar_y_verificar(game_pid, cancel)
                    return self._resultado(
                        "cancelled",
                        "Cancelado durante la autorización del lanzamiento.",
                        crash_count,
                        await self._snapshot_cache(),
                    )
                if time.monotonic() - self._start_mono >= self._config.max_runtime_s:
                    await self._cerrar_y_verificar(game_pid, cancel)
                    return self._resultado(
                        "timeout",
                        f"Deadline global de {self._config.max_runtime_s:.0f}s alcanzado durante la "
                        "autorización del lanzamiento; el cache parcial se conserva.",
                        crash_count,
                        await self._snapshot_cache(),
                    )
                # H2/H5: la atribución es POR INTENTO y ningún lanzamiento nuevo se autoriza si el
                # estado del intento anterior es vivo o indeterminado. Un `launch_game` sobre un
                # proceso potencialmente vivo duplica el crash-loop y puede escribir el caché con
                # dos juegos a la vez.
                if intento > 0 and not self.terminalidad_integral:
                    return self._resultado(
                        "terminalidad_indeterminada",
                        "No se relanza: el intento anterior no tiene terminalidad demostrada "
                        f"({self._lanzamiento}/{self._terminalidad}). El caché y el proceso quedan "
                        "como están; verificar a mano antes de reintentar.",
                        crash_count,
                        await self._snapshot_cache(),
                    )
                # F1: el marcador se escribe ANTES de pedir el spawn. Si Sky-Claw muere entre acá y
                # el kill, el próximo arranque encuentra incertidumbre en vez de silencio.
                # F1 (contrato): el fence es OBLIGATORIO y fail-closed. Sin marcador persistido y
                # verificado no se lanza Skyrim: un ritual sin fence podría dejar un proceso vivo que
                # otro ritual no vería.
                # I2: adquisición EXCLUSIVA (O_EXCL) de TODOS los recursos del scope, antes del spawn
                # y sin trabajo intermedio no controlado. Un marcador ajeno o ilegible bloquea.
                await self._comprobar_reserva()
                adquisicion = await self._persistir_fence(intento, lanzamiento="solicitado")
                if not adquisicion.ok:
                    logger.error("Fence no adquirido: no se lanza. %s", adquisicion.bloqueo)
                    return self._resultado(
                        "spawn_failed",
                        "No se lanza: no se pudo garantizar la exclusión de los recursos del ritual. "
                        + (adquisicion.bloqueo or ""),
                        crash_count,
                        await self._snapshot_cache(),
                    )
                await self._comprobar_reserva()
                if cancel.is_set() or time.monotonic() - self._start_mono >= self._config.max_runtime_s:
                    await self._cerrar_y_verificar(game_pid, cancel)
                    cancelado = cancel.is_set()
                    return self._resultado(
                        "cancelled" if cancelado else "timeout",
                        "Cancelado antes del lanzamiento." if cancelado else "Deadline global antes del lanzamiento.",
                        crash_count,
                        await self._snapshot_cache(),
                    )
                # Sólo el spawn efectivo consume el índice. Hasta este punto cualquier salida
                # debe conservar la evidencia del intento anterior.
                game_pid = None
                self._intento_actual = intento
                self._lanzamiento = "solicitado_sin_atribucion"
                self._terminalidad = "indeterminado"
                self._ausencia_integral = False
                self._spawn_solicitado[intento] = True
                min_create_epoch = time.time() - _CREATE_TIME_EPSILON
                self._epoch_del_intento[intento] = min_create_epoch
                motivo_sin_juego = ""
                try:
                    mo2_pid: int | None = await self._drenar_mutacion(
                        self._lanzar(intento), descripcion="lanzar_mo2_grass"
                    )
                except FileNotFoundError as exc:
                    # ModOrganizer.exe ausente: misconfiguración (contrato de run()). Si el
                    # controlador PRUEBA que rechazó antes de crear proceso alguno, el intento no
                    # tuvo spawn: el handler de `_run_interno` lo clasifica `sin_proceso` y el
                    # servicio puede liberar perfil, fence y reserva B4. Sin esa prueba (otro
                    # origen del error) queda indeterminado (fail-closed).
                    if self._vfs_broker is None and spawn_no_creado(exc):
                        self._spawn_solicitado[intento] = False
                    raise
                except _PerfilNgioRechazadoError as exc:
                    # El motivo de seguridad prevalece aunque durante el escaneo se haya agotado el plazo
                    # o cancelado el pedido. Tampoco se relanza si divergió en un intento posterior.
                    await self._cerrar_y_verificar(None, cancel)
                    return self._resultado("spawn_failed", str(exc), crash_count, await self._snapshot_cache())
                except _CancelacionAntesDeAbrirNgioError as exc:
                    await self._cerrar_y_verificar(None, cancel)
                    return self._resultado("cancelled", str(exc), crash_count, await self._snapshot_cache())
                except _PlazoGlobalNgioError as exc:
                    await self._cerrar_y_verificar(None, cancel)
                    return self._resultado("timeout", str(exc), crash_count, await self._snapshot_cache())
                except (GameLaunchTimeoutError, OSError) as exc:
                    # PermissionError/OSError del spawn = mismo trato que un
                    # no-spawn: outcome estructurado, no excepción cruda
                    # (auditoría #287).
                    logger.warning("El lanzamiento de MO2 falló; se trata como no-spawn.", exc_info=True)
                    mo2_pid = None
                    motivo_sin_juego = str(exc)
                t_spawn_mono = time.monotonic()

                # ---- Ventana de spawn: localizar SkyrimSE.exe (D1) ----
                exito_temprano = False
                if mo2_pid is not None:
                    while time.monotonic() - t_spawn_mono < self._config.spawn_window_s:
                        if cancel.is_set():
                            await self._cerrar_y_verificar(
                                await self._ultima_atribucion(game_pid, mo2_pid, min_create_epoch), cancel
                            )
                            return self._resultado(
                                "cancelled", "Cancelado durante el arranque.", crash_count, await self._snapshot_cache()
                            )
                        if time.monotonic() - self._start_mono >= self._config.max_runtime_s:
                            # El deadline es GLOBAL: sin este check, ciclos de
                            # no-spawn repetidos lo excederían por hasta
                            # stall_threshold * spawn_window_s.
                            await self._cerrar_y_verificar(
                                await self._ultima_atribucion(game_pid, mo2_pid, min_create_epoch), cancel
                            )
                            return self._resultado(
                                "timeout",
                                f"Deadline global de {self._config.max_runtime_s:.0f}s alcanzado "
                                "durante la ventana de spawn; el cache parcial se conserva.",
                                crash_count,
                                await self._snapshot_cache(),
                            )
                        if self._exigir_reserva is not None:
                            await self._exigir_reserva()
                        if not await self._flag_exists():
                            # NGIO terminó durante el boot (reanudación casi
                            # completa): éxito, no spawn-fail.
                            exito_temprano = True
                            break
                        pid = await self._find_game_pid(mo2_pid, min_create_epoch)
                        if pid is not None:
                            game_pid = pid
                            game_ever_seen = True
                            break
                        # La muerte de MO2 acá NO es fallo: el juego pudo
                        # reparentarse; el fallback por nombre lo sigue buscando.
                        if await self._sleep_or_cancel(cancel, self._config.spawn_poll_interval_s):
                            await self._cerrar_y_verificar(
                                await self._ultima_atribucion(game_pid, mo2_pid, min_create_epoch), cancel
                            )
                            return self._resultado(
                                "cancelled", "Cancelado durante el arranque.", crash_count, await self._snapshot_cache()
                            )
                if exito_temprano:
                    # Última atribución (auditoría #287, D7b): el flag pudo
                    # borrarse ANTES de localizar al juego — sin esta búsqueda
                    # final, un juego reparentado quedaría vivo en modo normal.
                    return await self._salida_exito(
                        crash_count,
                        await self._ultima_atribucion(game_pid, mo2_pid, min_create_epoch),
                        cancel,
                    )

                if game_pid is None:
                    # Ventana agotada sin juego localizado.
                    await self._cerrar_y_verificar(None, cancel)
                    if not game_ever_seen:
                        # Abrir la sesión puede tardar minutos: si en ese rato lo cortaron (o
                        # venció el plazo), el resultado es ése y no un arranque roto.
                        if cancel.is_set():
                            return self._resultado(
                                "cancelled", "Cancelado durante el arranque.", crash_count, await self._snapshot_cache()
                            )
                        if time.monotonic() - self._start_mono >= self._config.max_runtime_s:
                            return self._resultado(
                                "timeout",
                                f"Deadline global de {self._config.max_runtime_s:.0f}s alcanzado mientras se abría "
                                "el juego; el cache parcial se conserva.",
                                crash_count,
                                await self._snapshot_cache(),
                            )
                        # Ciclo 0: entorno roto (Steam sin login, SKSE mal
                        # instalado) — reintentar quema la ventana en vano (D7).
                        mensaje = "SkyrimSE.exe no apareció en la ventana de spawn: revisar SKSE/Steam/NGIO."
                        return self._resultado(
                            "spawn_failed",
                            f"{mensaje} Motivo: {motivo_sin_juego}" if motivo_sin_juego else mensaje,
                            crash_count,
                            await self._snapshot_cache(),
                        )
                    # Fallo transitorio tras ciclos exitosos: cuenta como crash;
                    # el stall detector acota la repetición.
                    crash_count += 1
                else:
                    # ---- Vigilancia mientras el juego vive (D7) ----
                    salida = await self._vigilar(game_pid, cancel, crash_count, t_spawn_mono=t_spawn_mono)
                    if salida is not None:
                        return salida
                    # I8/C3: el cierre del lanzamiento va ANTES de la terminalidad integral, no
                    # después. close_game() es un PEDIDO de kill; la muerte EFECTIVA se demuestra
                    # recién con _verificar_terminalidad(), que re-escanea juego, candidatos y
                    # lanzador. Sin este orden, el lanzador todavía vivo convierte un crash
                    # demostrado en `indeterminado` y bloquea el relanzamiento.
                    # H2/H5: el ciclo terminó por muerte OBSERVADA, pero antes de decidir un
                    # relanzamiento se registra la terminalidad del intento que acaba de cerrar:
                    # el guard de la próxima iteración no puede basarse en una suposición.
                    await self._cerrar_y_verificar(game_pid, cancel)
                    crash_count += 1

                # ---- Post-crash ----
                snap = await self._snapshot_cache()
                if snap == last_snapshot:
                    stall_streak += 1
                else:
                    stall_streak = 0
                last_snapshot = snap
                await self._emit_progress("crashed", crash_count, snap)
                if not await self._flag_exists():
                    # NGIO borró el flag justo antes de morir: completó. Este
                    # check va ANTES que el de stall (auditoría #287): un
                    # resume casi terminado muere sin escribir nada y NO debe
                    # reportarse como stalled. Un relanzamiento acá abriría el
                    # juego en modo normal (falso "vivo eterno" hasta timeout).
                    return await self._salida_exito(crash_count, game_pid, cancel)
                if stall_streak >= self._config.stall_threshold:
                    await self._cerrar_y_verificar(game_pid, cancel)
                    return self._resultado(
                        "stalled",
                        f"{stall_streak} relanzamientos consecutivos sin ningún .cgid nuevo: "
                        "el juego muere siempre en la misma celda.",
                        crash_count,
                        snap,
                    )
                if await self._sleep_or_cancel(cancel, self._config.relaunch_delay_s):
                    await self._cerrar_y_verificar(game_pid, cancel)
                    return self._resultado("cancelled", "Cancelado entre relanzamientos.", crash_count, snap)
                await self._emit_progress("relaunching", crash_count)

            await self._cerrar_y_verificar(game_pid, cancel)
            return self._resultado(
                "max_restarts",
                f"Presupuesto de {self._config.max_restarts} relanzamientos agotado sin completar.",
                crash_count,
                await self._snapshot_cache(),
            )
        except (LockLeaseLostError, FenceAdquisicionError):
            reserva = self._config.reserva_operacional
            if not self.terminalidad_integral and (reserva is None or not reserva.io_indeterminada):
                await self._cerrar_y_verificar(game_pid, cancel)
            raise
        except asyncio.CancelledError:
            if not self.terminalidad_integral:
                try:
                    await self._drenar_mutacion(
                        self._cerrar_y_verificar(game_pid, cancel), descripcion="cancelar_grass"
                    )
                except Exception:  # noqa: BLE001 — conservar la cancelación y la incertidumbre ante un fallo de cierre
                    self._ausencia_integral = False
                    self._terminalidad = "indeterminado"
                    logger.exception("Falló el cierre del lanzador durante la cancelación del precache.")
            raise
        except BaseException:
            # Cancelación dura o bug: jamás dejar huérfanos. Best-effort para
            # no enmascarar la excepción original.
            #
            # I3/C3: acá NO se puede esperar NI re-escanear (un `await` re-lanzaría la cancelación
            # y enmascararía la excepción original). El cierre es SÍNCRONO: kill directo del último
            # proceso atribuido. Pero la muerte de ESE PID NO demuestra la ausencia integral: pudo
            # quedar vivo el lanzador MO2, un juego reparentado u otro candidato relevante.
            # Clasificar `terminado` por un solo PID habilitaría teardown destructivo y archivado
            # estable sobre recursos potencialmente activos (C3). Salvo que NO se haya pedido
            # ningún spawn, la terminalidad queda `indeterminado`: se preservan perfil,
            # configuración y fence, y `_neutralizar_flag_drenado` omite el archivado.
            # No se introduce un supervisor nuevo ni una espera para "demostrar" terminalidad.
            # B1: identidad del intento ACTUAL, nunca un PID de otro intento.
            if self.terminalidad_integral:
                raise  # ningún spawn pendiente, o cierre ya demostrado en el intento actual
            intento = self._intento_actual
            objetivo = game_pid if game_pid is not None else self._atribuciones.get(intento)
            if objetivo is not None and objetivo.en_arbol_del_lanzador:
                with contextlib.suppress(Exception):
                    self._kill_game_tree_sync(objetivo.pid, objetivo.create_time)
            self._ausencia_integral = False
            if objetivo is None and not self._spawn_solicitado.get(intento, False):
                # Único caso demostrable sin re-escaneo: jamás se pidió un lanzamiento.
                self._lanzamiento = "no_intentado"
                self._terminalidad = "sin_proceso"
                self._ausencia_integral = True
            else:
                if objetivo is None:
                    # B1/B2: sin atribución del intento actual, un PID anterior NO prueba nada.
                    self._lanzamiento = "solicitado_sin_atribucion"
                self._terminalidad = "indeterminado"
            logger.warning(
                "Run abortado SIN cierre integral demostrado (%s/%s, PID %s): se conservan perfil, "
                "configuración y fence; no se archiva un caché potencialmente activo.",
                self._lanzamiento,
                self._terminalidad,
                objetivo.pid if objetivo is not None else None,
            )
            raise
        finally:
            # Antes de borrar el flag se archiva el progreso: neutralizar el flag
            # no puede costar la reanudación (P0, evidencia de F-01).
            #
            # Se hace en un HILO, no en el loop: archivar lee y hashea TODO el
            # caché parcial (miles de .cgid/.dgid/.fail), y el heartbeat de los
            # locks `grass-cache` y `load-order` vive en este mismo loop. Un hash
            # largo bloqueaba la renovación y el lease podía expirar en silencio
            # mientras el run seguía mutando (F2).
            #
            # Y se hace DRENADO (`esperar_terminar`): un await normal durante una
            # CancelledError abandonaría el hilo y dejaría el flag vivo sin dueño
            # (B11). La cancelación se propaga recién cuando el worker terminó, y
            # `self._neutralizacion` queda cargado para que `run()` publique la
            # limpieza incompleta antes de propagar.
            if flag_apropiado and (
                self._config.reserva_operacional is None or not self._config.reserva_operacional.io_indeterminada
            ):
                await self._neutralizar_flag_drenado()

    async def _drenar_mutacion(self, trabajo: Coroutine[Any, Any, T], *, descripcion: str) -> T:
        reserva = self._config.reserva_operacional
        if reserva is None:
            return await esperar_terminar(trabajo, descripcion=descripcion)
        plazo = 900.0 if descripcion == "preparar_arranque" else None
        if descripcion == "lanzar_mo2_grass" and self._vfs_broker is not None:
            # La apertura brokered encadena tres esperas acotadas: el bridge, el
            # health probe y el arranque de la sesión (cada una ≤ spawn_window_s,
            # las dos últimas más el teardown confirmado del worker). El plazo
            # del drenaje las cubre a todas: con el genérico de 120 s el drenaje
            # vencía antes que el arranque y dejaba la apertura huérfana con la
            # reserva B4 y los fences retenidos.
            plazo = 3 * self._config.spawn_window_s + 2 * _PLAZO_TEARDOWN_BROKER_S + _MARGEN_DRENAJE_LANZAMIENTO_S
        return await reserva.drenar_mutacion(trabajo, plazo=plazo)

    async def _comprobar_reserva(self) -> None:
        if self._exigir_reserva is not None:
            await self._exigir_reserva()
        elif self._config.backup_root is not None and (self._fence is not None or self._config.fence_run_id):
            await asyncio.to_thread(exigir_fence_propio, self._config.backup_root, self._scope, self._run_id)

    def _evidencia_usvfs_efectiva(self) -> EvidenciaI2Autenticada | None:
        """Solo el camino con VFS Broker puede consumir EvidenciaI2Autenticada (fail-closed sin broker)."""
        return self._config.evidencia_usvfs if self._vfs_broker is not None else None

    async def _lanzar(self, intento: int) -> int:
        if self._vfs_broker is not None:
            return await self._lanzar_ngio_brokered()
        info = await self._mo2.launch_game(self._config.profile)
        pid = int(info["pid"])
        self._mo2_pid_del_intento[intento] = pid
        return pid

    async def _lanzar_ngio_brokered(self) -> int:
        from sky_claw.app.db.rollback_veto import mark_unknown_terminality
        from sky_claw.local.mo2.vfs_broker import VfsBrokerError, vfs_instance_id

        self._sesion_ngio = None
        self._apertura_ngio_cerrada = False
        broker = self._vfs_broker
        plan = self._plan
        config_mod = self._config.vfs_config_mod
        flag_autorizado = self._flag_autorizado
        if (
            broker is None
            or plan is None
            or flag_autorizado is None
            or self._config.reserva_operacional is None
            or config_mod is None
        ):
            raise RuntimeError(
                "falta el plan P0, el flag autorizado, el mod de configuración o la reserva B4 del precache brokered"
            )
        virtual_data = self._config.game_path / "Data"

        evidencia_usvfs = self._evidencia_usvfs_efectiva()

        def verificar_proveedores_i2(ruta_ml: pathlib.Path, actual_bytes: bytes) -> None:
            if evidencia_usvfs is None:
                return
            proveedores = clasificar_proveedores_de_grass(
                perfil=evidencia_usvfs.perfil_origen,
                modlist_txt=ruta_ml,
                mods_dir=self._mo2.mods_dir,
                overwrite_dir=self._config.overwrite_grass_dir.parent,
                game_path=self._config.game_path,
                modlist_bytes=actual_bytes,
            )
            sobrantes = [p for p in proveedores if p.veredicto is not VeredictoI2.PERMITIDO]
            if sobrantes:
                raise VfsAttestationError(
                    "aparecieron proveedores de grass/ no permitidos (Data físico, enlace o mod) antes de lanzar: "
                    + "; ".join(f"{p.mod or p.ruta} ({p.clase.value})" for p in sobrantes)
                )

        def challenge_config() -> VfsAttestationChallenge:
            if evidencia_usvfs is not None:
                ruta_ml = ruta_modlist_del_perfil(self._mo2.data_root, self._config.profile)
                actual_bytes = capturar_modlist_bytes_seguro(ruta_ml)
                if digest_seccion_modlist(actual_bytes) != evidencia_usvfs.modlist_digest:
                    raise VfsAttestationError(
                        "el perfil clonado cambió después de autenticar I-2 (digest divergente antes de lanzar)"
                    )
                verificar_proveedores_i2(ruta_ml, actual_bytes)
            resultado = build_attestation_challenge_for_source(
                source_mod=config_mod,
                data_root=self._mo2.data_root,
                mods_dir=self._mo2.mods_dir,
                profile=self._config.profile,
                physical_data_dir=virtual_data,
                subarbol_autorizado="SKSE/Plugins",
            )
            if resultado.relative_path != pathlib.PurePosixPath("SKSE/Plugins/GrassControl.ini"):
                raise RuntimeError("el canary NGIO debe atestar el GrassControl.ini efectivo")
            if evidencia_usvfs is not None:
                exigir_challenge_con_modlist(resultado, evidencia_usvfs.modlist_digest)
            return resultado

        try:
            autorizado = await asyncio.to_thread(challenge_config)
        except (VfsAttestationError, OSError) as exc:
            self._apertura_ngio_cerrada = True
            raise _PerfilNgioRechazadoError(str(exc)) from exc
        restante = self._config.max_runtime_s - (time.monotonic() - self._start_mono)
        if restante <= 0:
            self._apertura_ngio_cerrada = True
            raise OSError("deadline del ritual antes de conectar con MO2")
        try:
            await broker.wait_until_ready(timeout=min(restante, self._config.spawn_window_s))
        except VfsBrokerError as exc:
            # Sólo se esperó el bridge. Aún no se remitió ningún job.
            self._apertura_ngio_cerrada = True
            raise OSError(str(exc)) from exc
        try:
            challenge = await asyncio.to_thread(challenge_config)
        except (VfsAttestationError, OSError) as exc:
            self._apertura_ngio_cerrada = True
            raise _PerfilNgioRechazadoError(str(exc)) from exc
        if challenge != autorizado:
            self._apertura_ngio_cerrada = True
            raise _PerfilNgioRechazadoError("MO2 modificó el perfil autorizado de NGIO durante el arranque del bridge")
        await self._comprobar_reserva()
        identidad = vfs_instance_id(self._mo2.install_root)
        probe = VfsJob.create(
            instance_id=identidad,
            profile=self._config.profile,
            tool_id="health",
            payload={},
            timeout_seconds=min(self._config.spawn_window_s, 86_400),
            expected_fingerprint=challenge.profile_fingerprint,
            mutation_targets=(),
        )
        try:
            estado = await broker.submit(
                probe,
                challenge=challenge,
                install_root=self._mo2.install_root,
                data_root=self._mo2.data_root,
                mods_dir=self._mo2.mods_dir,
                virtual_data_dir=virtual_data,
                refresh_profile=True,
            )
        except Exception as exc:  # noqa: BLE001 — sólo el broker certifica el cierre
            # Mismo criterio que `_abrir_sesion_ngio`: el probe no abre sesión NGIO, así
            # que un fallo con el worker del probe demostradamente cerrado (o nunca
            # remitido) es una apertura cerrada. Sin esa prueba, o con veto, se propaga.
            from sky_claw.app.db.rollback_veto import exception_confirms_terminality, exception_forbids_rollback
            from sky_claw.local.mo2.vfs_broker import job_no_remitido

            if not job_no_remitido(exc) and (
                not exception_confirms_terminality(exc) or exception_forbids_rollback(exc)
            ):
                raise
            self._apertura_ngio_cerrada = True
            raise OSError(str(exc)) from exc
        try:
            challenge_post = await asyncio.to_thread(challenge_config)
        except (VfsAttestationError, OSError) as exc:
            self._apertura_ngio_cerrada = True
            raise _PerfilNgioRechazadoError(str(exc)) from exc
        if not estado.success or challenge_post != challenge:
            self._apertura_ngio_cerrada = True
            raise _PerfilNgioRechazadoError(
                estado.message or "MO2 modificó el perfil NGIO durante el probe de sincronización"
            )
        await self._comprobar_reserva()
        await self._config.reserva_operacional.assert_owned(verify_db=True)
        restante = self._config.max_runtime_s - (time.monotonic() - self._start_mono)
        if restante <= 0:
            # Todavía no se remitió el job NGIO: la apertura está cerrada y la
            # salida va por el no-spawn acotado, no por terminalidad incierta.
            self._apertura_ngio_cerrada = True
            raise TimeoutError("deadline del ritual antes del lanzamiento NGIO")
        expected_plugins = await asyncio.to_thread(
            read_enabled_plugins,
            self._mo2.data_root / "profiles" / self._config.profile / "plugins.txt",
            game_data_dir=virtual_data,
        )
        # El health probe y la espera del bridge pueden tardar: antes de abrir la
        # sesión se vuelven a mirar el estado que el plan autorizó, la
        # cancelación y el deadline. Hasta acá no se remitió ningún job NGIO, así
        # que cerrar la apertura es seguro.
        if plan.respaldo is not None and not self._sesion_previa_lanzada():
            # Hermano del camino directo: `_corte_del_primer_lanzamiento` verifica
            # el respaldo inmediatamente antes del spawn. Acá entre esa
            # verificación y el job median la espera del bridge y el health probe;
            # si el caché cambió, el `remove()` de NGIO borraría bytes sin copia.
            try:
                await asyncio.to_thread(
                    verificar_respaldo_para_borrado,
                    grass_dir=self._config.overwrite_grass_dir,
                    respaldo=plan.respaldo,
                )
            except GrassCacheSafetyError as exc:
                self._apertura_ngio_cerrada = True
                raise _PerfilNgioRechazadoError(str(exc)) from exc
        # Chequeo tras la preparación (lectura de plugins.txt
        # y verificación del respaldo): cualquiera de esas esperas puede
        # coincidir con una cancelación o consumir el presupuesto restante.
        if self._cancel_evento is not None and self._cancel_evento.is_set():
            self._apertura_ngio_cerrada = True
            raise OSError("cancelado antes de abrir la sesión NGIO")
        restante = self._config.max_runtime_s - (time.monotonic() - self._start_mono)
        if restante <= 0:
            self._apertura_ngio_cerrada = True
            raise TimeoutError("deadline del ritual antes del lanzamiento NGIO")
        if evidencia_usvfs is not None:
            # #7: última re-verificación de Data/Grass, enlaces y modlist justo antes de open_session.
            try:
                challenge_final = await asyncio.to_thread(challenge_config)
            except (VfsAttestationError, OSError) as exc:
                self._apertura_ngio_cerrada = True
                raise _PerfilNgioRechazadoError(str(exc)) from exc
            if challenge_final != challenge:
                self._apertura_ngio_cerrada = True
                raise _PerfilNgioRechazadoError("MO2 modificó el perfil NGIO antes de abrir la sesión NGIO")
            if self._cancel_evento is not None and self._cancel_evento.is_set():
                self._apertura_ngio_cerrada = True
                raise _CancelacionAntesDeAbrirNgioError("Cancelado antes de abrir la sesión NGIO.")
            restante = self._config.max_runtime_s - (time.monotonic() - self._start_mono)
            if restante <= 0:
                self._apertura_ngio_cerrada = True
                raise _PlazoGlobalNgioError("Se agotó el plazo global antes del lanzamiento NGIO.")
        # El job y la espera del arranque usan el presupuesto VIGENTE al admitir,
        # no el calculado antes de la preparación: la apertura nunca excede el
        # deadline global (el teardown confirmado se espera igual).
        plazo_arranque = min(self._config.spawn_window_s, restante)
        job = VfsJob.create(
            instance_id=identidad,
            profile=self._config.profile,
            tool_id="ngio",
            payload={
                "run_id": self._run_id,
                "mode": self._config.mode,
                "flag_sha256": hashlib.sha256(flag_autorizado).hexdigest(),
                "expected_plugins": list(expected_plugins),
            },
            timeout_seconds=min(restante, 86_400),
            expected_fingerprint=challenge.profile_fingerprint,
            mutation_targets=(),
        )
        apertura = asyncio.ensure_future(
            self._abrir_sesion_ngio(
                broker,
                job,
                challenge=challenge,
                virtual_data=virtual_data,
            )
        )
        # La cancelación del operador también corre contra la apertura: con el lock
        # de instancia ocupado, `open_session` puede esperar después del último
        # chequeo y remitir el job al liberarse. Se observa el evento mientras tanto.
        cancel_ev = self._cancel_evento
        espera_cancel = asyncio.ensure_future(cancel_ev.wait()) if cancel_ev is not None else None
        try:
            await asyncio.wait(
                {apertura} | ({espera_cancel} if espera_cancel is not None else set()),
                timeout=plazo_arranque,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            if espera_cancel is not None and not espera_cancel.done():
                espera_cancel.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await espera_cancel
        if not apertura.done():
            # Plazo de ARRANQUE separado de la vida de la generación: el job lleva
            # el presupuesto restante del ritual, pero SKSE tiene `spawn_window_s`
            # para producir Skyrim. Al vencer (o al cancelar el operador) se cancela
            # la apertura y se espera el teardown del broker; sólo un cierre
            # confirmado vuelve al camino acotado de no-spawn.
            cancelado = cancel_ev is not None and cancel_ev.is_set()
            motivo = "cancelado por el operador" if cancelado else f"NGIO no arrancó en {plazo_arranque:.0f}s"
            apertura.cancel()
            try:
                await apertura
            except _AperturaNgioVencidaError as vencida:
                if not vencida.confirmada:
                    error = OSError(f"{motivo} y el broker no confirmó el cierre del job")
                    mark_unknown_terminality(error)
                    raise error from vencida
                self._apertura_ngio_cerrada = True
                if cancelado:
                    raise OSError(
                        "cancelado mientras se abría la sesión NGIO; el broker confirmó el cierre"
                    ) from vencida
                raise OSError(
                    f"NGIO no produjo Skyrim en {plazo_arranque:.0f}s; el broker confirmó el cierre"
                ) from vencida
        self._sesion_ngio = apertura.result()
        return self._sesion_ngio.pid

    def _sesion_previa_lanzada(self) -> bool:
        """True si un intento anterior ya entregó el caché a NGIO (relanzamiento)."""
        return self._intento_actual > 0

    async def _abrir_sesion_ngio(
        self,
        broker: VfsExecutionBroker,
        job: VfsJob,
        *,
        challenge: VfsAttestationChallenge,
        virtual_data: pathlib.Path,
    ) -> VfsProcessSession:
        """Abre la sesión NGIO; traduce la cancelación del plazo de arranque.

        ``open_session`` espera el teardown completo del broker antes de propagar
        la cancelación y la marca como confirmada sólo si observó la salida del
        worker. Esa marca se lee acá, sobre la MISMA excepción, porque el
        ``CancelledError`` que re-levanta una task cancelada es otro objeto.
        """
        from sky_claw.app.db.rollback_veto import exception_confirms_terminality, exception_forbids_rollback
        from sky_claw.local.mo2.vfs_broker import job_no_remitido

        try:
            return await broker.open_session(
                job,
                challenge=challenge,
                install_root=self._mo2.install_root,
                data_root=self._mo2.data_root,
                mods_dir=self._mo2.mods_dir,
                virtual_data_dir=virtual_data,
            )
        except asyncio.CancelledError as exc:
            # Cancelado esperando el lock de instancia o antes del driver: el job
            # nunca se remitió, así que no hay worker que confirmar.
            raise _AperturaNgioVencidaError(
                confirmada=job_no_remitido(exc)
                or (exception_confirms_terminality(exc) and not exception_forbids_rollback(exc))
            ) from exc
        except Exception as exc:  # noqa: BLE001 — sólo el broker certifica el cierre
            if not job_no_remitido(exc) and (
                not exception_confirms_terminality(exc) or exception_forbids_rollback(exc)
            ):
                raise
            self._apertura_ngio_cerrada = True
            raise OSError(str(exc)) from exc

    async def _persistir_fence(self, intento: int, *, lanzamiento: str) -> Adquisicion:
        raiz = self._config.backup_root
        if raiz is None:
            return Adquisicion(False, "No se puede persistir el fence: falta la raíz de estado.", (), ())

        async def _persistir() -> Adquisicion:
            resultado = await asyncio.to_thread(
                adquirir_fence,
                raiz,
                self._scope,
                run_id=self._run_id,
                intento=intento,
                lanzamiento=lanzamiento,
                pid=None,
                create_time=None,
                modo=self._config.mode,
                creado=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            )
            if resultado.ok:
                self._fence = resultado
            return resultado

        return await self._drenar_mutacion(_persistir(), descripcion="persistir_fence_grass")

    async def _aplicar_plan_en_seccion_critica(self, plan: PlanArranque, estado: EstadoAplicacion) -> None:
        """Escribe el flag sin poder abandonar la escritura a medias.

        ``asyncio.to_thread`` NO es cancelable: al cancelar la tarea el ``await``
        levanta ``CancelledError`` y el hilo SIGUE escribiendo. Un ``finally`` que
        consulta ``estado.escrito`` en ese instante ve ``False``, se saltea la
        limpieza, y el hilo termina después dejando un flag vacío sin dueño —que
        el próximo arranque del juego convierte en borrado del caché—. Atrapar
        ``GrassCacheSafetyError`` no cambia nada: la cancelación no pasa por ahí.

        La espera la hace :func:`esperar_terminar`: al recibir ``CancelledError``
        no se propaga mientras el hilo siga en vuelo; se espera a que TERMINE y
        recién entonces se levanta. Así el run conoce el resultado real de la
        escritura antes de salir y el ``finally`` neutraliza lo que sea nuestro.
        La neutralización usa el mismo patrón (``_neutralizar_flag_drenado``):
        corre en un hilo para no bloquear el heartbeat de los locks, y se espera
        drenada para que la cancelación no la abandone a mitad de camino.
        """
        await self._drenar_mutacion(
            asyncio.to_thread(aplicar_plan, plan, self._flag_path, estado=estado),
            descripcion="aplicar_plan",
        )

    # ------------------------------------------------------------------
    # Fases internas
    # ------------------------------------------------------------------

    async def _vigilar(
        self, game_pid: _GamePid, cancel: asyncio.Event, crash_count: int, *, t_spawn_mono: float
    ) -> GrassCacheRunResult | None:
        """Poll de la vida del juego y de su PROGRESO. ``None`` = crash (el caller relanza).

        El watchdog de progreso (F-05) cubre el caso que el deadline global no cubre: un
        ``SkyrimSE.exe`` **vivo pero congelado**. NGIO detecta sus propios freezes a los 60 s, pero
        reacciona con ``RE::DebugMessageBox`` ANTES de abortar: si nadie cierra el diálogo, el
        proceso queda vivo con PID válido y el ritual quema hasta 12 h. Acá se mide progreso
        observable —conteo de nombres `.cgid`/`.dgid`/`.fail` y tamaño del flag de NGIO— y se corta
        de forma acotada: una sola pasada de kill, sin relanzar y conservando el caché parcial.
        """
        last_heartbeat = time.monotonic()
        self._ultimo_avance_mono = t_spawn_mono
        while True:
            if cancel.is_set():
                await self._cerrar_y_verificar(game_pid, cancel)
                return self._resultado(
                    "cancelled",
                    "Cancelado; el cache parcial se conserva.",
                    crash_count,
                    await self._snapshot_cache(),
                )
            if not await self._flag_exists():
                return await self._salida_exito(crash_count, game_pid, cancel)
            if time.monotonic() - self._start_mono >= self._config.max_runtime_s:
                await self._cerrar_y_verificar(game_pid, cancel)
                return self._resultado(
                    "timeout",
                    f"Deadline global de {self._config.max_runtime_s:.0f}s alcanzado; el cache parcial se conserva.",
                    crash_count,
                    await self._snapshot_cache(),
                )
            if await self._free_disk_bytes() < self._config.min_free_bytes:
                await self._cerrar_y_verificar(game_pid, cancel)
                return self._resultado(
                    "disk_full",
                    "Espacio en disco por debajo del umbral; liberar espacio y reanudar.",
                    crash_count,
                    await self._snapshot_cache(),
                )
            if self._vfs_broker is not None:
                cerrado = await asyncio.to_thread(self._clasificar_terminalidad, game_pid) == "terminado"
            else:
                cerrado = not await self._pid_alive(game_pid.pid)
            if cerrado:
                return None  # crash: murió con el flag presente
            if self._exigir_reserva is not None:
                await self._exigir_reserva()
            corte = await self._vigilar_progreso(game_pid, cancel, crash_count, t_spawn_mono=t_spawn_mono)
            if corte is not None:
                return corte
            if time.monotonic() - last_heartbeat >= self._config.heartbeat_interval_s:
                await self._emit_progress("scanning", crash_count)
                last_heartbeat = time.monotonic()
            # La cancelación que llegue durante el sleep la atiende el check ①
            # del próximo ciclo (el sleep despierta al instante con el event).
            await self._sleep_or_cancel(cancel, self._config.poll_interval_s)

    async def _vigilar_progreso(
        self, game_pid: _GamePid, cancel: asyncio.Event, crash_count: int, *, t_spawn_mono: float
    ) -> GrassCacheRunResult | None:
        """Muestrea progreso y devuelve un corte si el proceso vivo dejó de avanzar.

        ``None`` = sigue avanzando (o todavía no se puede juzgar). Las muestras son baratas —
        nombres de archivo, sin ``stat`` por archivo— y corren en un hilo: el event loop sigue libre
        para renovar los leases ``grass-cache``/``load-order`` (F2 de P0).
        """
        if self._config.stall_progress_s <= 0:
            return None
        ahora = time.monotonic()
        if ahora < self._proximo_probe_mono:
            return None
        self._proximo_probe_mono = ahora + self._config.progress_poll_interval_s
        # La gracia suspende la DECISIÓN de stall, no el registro de progreso (H3): una corrida que
        # sólo avanza durante los primeros minutos (RESUME sin `.cgid` nuevos) tiene que dejar
        # evidencia de avance.
        await self._muestrear_progreso(linea_base=self._muestra_previa is None)
        if ahora - t_spawn_mono < self._config.stall_grace_s:
            return None
        if self._ultimo_avance_mono is None:
            return None
        detenido = ahora - self._ultimo_avance_mono
        if detenido < self._config.stall_progress_s:
            return None
        self._progreso_detenido_s = round(detenido, 3)
        logger.warning(
            "Progreso detenido %.0fs con SkyrimSE.exe PID=%s vivo (última muestra: %s). "
            "Se corta el run como stalled: el caché parcial se conserva.",
            detenido,
            game_pid.pid,
            self._muestra_previa,
        )
        await self._cerrar_y_verificar(game_pid, cancel)
        await self._emit_progress("finished", crash_count)
        cierre = (
            "Se mató el proceso"
            if self.terminalidad_integral
            else "Se pidió el cierre pero no se pudo confirmar que el proceso terminó: revisalo antes de recuperar"
        )
        return self._resultado(
            "stalled",
            f"Sin progreso observable durante {detenido:.0f}s con el proceso vivo: el juego se "
            f"congeló (freeze o diálogo modal de NGIO). {cierre}; el caché parcial se "
            "conserva y NO se relanza.",
            crash_count,
            await self._snapshot_cache(),
        )

    async def _muestrear_progreso(self, *, linea_base: bool) -> None:
        """Actualiza el latido de progreso. Un fallo de lectura NUNCA aborta el run."""
        try:
            muestra = await asyncio.to_thread(self._muestra_de_progreso_sync)
        except OSError:
            return
        if linea_base or self._muestra_previa is None:
            self._muestra_previa = muestra
            self._ultimo_avance_mono = time.monotonic()
            return
        if muestra != self._muestra_previa:
            self._muestra_previa = muestra
            self._ultimo_avance_mono = time.monotonic()
            self._progreso_observado = True

    def _artefactos_reconocidos_sync(self) -> tuple[int, int, int]:
        """Cuenta artefactos reconocidos (`.cgid`, `.dgid`, `.fail`) que son archivos regulares.

        **Cierre común** del watchdog y de la evidencia de egreso (B5 del anexo): los dos caminos
        tienen que ver el mismo universo. Un directorio o enlace con nombre de artefacto no es caché,
        y un caché parcial compuesto sólo por `.dgid`/`.fail` sí cuenta como artefacto.
        """
        cgid = dgid = fail = 0
        with contextlib.suppress(FileNotFoundError, NotADirectoryError, OSError):
            for archivo in self._config.overwrite_grass_dir.iterdir():
                sufijo = archivo.suffix.lower()
                if sufijo not in EXTENSIONES_CACHE:
                    continue
                try:
                    if not stat.S_ISREG(archivo.stat().st_mode):
                        continue
                except OSError:
                    continue
                if sufijo == ".cgid":
                    cgid += 1
                elif sufijo == ".dgid":
                    dgid += 1
                else:
                    fail += 1
        return cgid, dgid, fail

    def _muestra_de_progreso_sync(self) -> tuple[int, int, int, int]:
        """(nombres `.cgid`, nombres `.dgid`, nombres `.fail`, tamaño del flag).

        ``iterdir`` aparece acá porque el censo de ``tests/test_borrado_recursivo.py`` ya declara a
        este módulo (sólo lee; no borra ni copia árboles).
        """
        cgid, dgid, fail = self._artefactos_reconocidos_sync()
        try:
            tamano = int(self._flag_path.stat().st_size)
        except OSError:
            tamano = 0
        return cgid, dgid, fail, tamano

    def _leer_avance_del_flag(self, tamano: int) -> None:
        """Lee SÓLO los bytes nuevos del flag y guarda los worldspaces que NGIO declaró.

        NGIO appendea una línea por celda y una por worldspace terminado (``ws_<EditorID>``), pero
        **sin** ``flush`` por línea: lo que se ve acá es un límite inferior del avance real. Por eso
        es evidencia y nunca requisito. La lectura incremental y el tope por muestra mantienen el
        costo acotado (decenas de miles de celdas ⇒ archivo de MB, no de GB).
        """
        if tamano <= 0 or tamano <= self._flag_offset:
            if tamano < self._flag_offset:
                self._flag_offset = 0  # el flag se reescribió: releer desde el principio
            return
        tope = min(tamano, self._flag_offset + _TOPE_LECTURA_FLAG)
        try:
            with self._flag_path.open("rb") as fh:
                fh.seek(self._flag_offset)
                crudo = fh.read(tope - self._flag_offset)
        except OSError:
            return
        self._flag_offset = tope
        for linea in crudo.splitlines():
            texto = linea.strip()
            if texto.startswith(b"ws_"):
                with contextlib.suppress(UnicodeDecodeError):
                    self._ws_declarados.add(texto[3:].decode("utf-8"))

    async def _salida_exito(
        self, crash_count: int, game_pid: _GamePid | None, cancel: asyncio.Event
    ) -> GrassCacheRunResult:
        """Fin del ritual: el flag desapareció. **Terminación NO es certificación** (F-02).

        Antes bastaba «flag ausente + algún `.cgid` + bytes > 0», y eso convertía un caché
        PREEXISTENTE en salida nueva. Ahora se reúne la evidencia (procedencia contra el baseline,
        `.fail` por contenido, worldspaces con artefactos, progreso observado y terminalidad) y la
        decide ``grass_cache_verdict.evaluar_veredicto``: una sola política.
        """
        await self._cerrar_y_verificar(game_pid, cancel)
        snap = await self._snapshot_cache()
        await self._emit_progress("finished", crash_count)
        evidencia = await esperar_terminar(
            asyncio.to_thread(self._reunir_evidencia_de_egreso),
            descripcion="evidencia_egreso",
        )
        self._evidencia = evidencia
        veredicto = evaluar_veredicto(evidencia)
        return self._resultado(
            "completed",
            "",
            crash_count,
            snap,
            success=veredicto.exito_operacional,
            veredicto=veredicto,
            evidencia={**self._evidencia_a_dict(evidencia), **veredicto.a_dict()},
        )

    async def _ultima_atribucion(
        self, game_pid: _GamePid | None, mo2_pid: int | None, min_create_epoch: float
    ) -> _GamePid | None:
        """Búsqueda final del juego antes de una salida desde la spawn window.

        El flag puede borrarse (o llegar una cancelación/timeout) ANTES de que
        el juego fuera atribuido. La búsqueda conserva evidencia incluso cuando
        sólo permite observar un candidato, como sucede tras un reparentado.
        """
        if game_pid is not None or mo2_pid is None:
            return game_pid
        return await self._find_game_pid(mo2_pid, min_create_epoch)

    async def _matar_todo(self, game_pid: _GamePid | None) -> None:
        """``close_game()`` (árbol MO2, M-8) + kill directo del juego (D7b).

        Si el juego se reparentó DESPUÉS de observarlo en el árbol, la identidad
        capturada permite cerrarlo. La coincidencia global de ruta y tiempo
        permite observar un candidato sin atribuirle propiedad al ritual.
        """
        if self._vfs_broker is not None:
            if self._sesion_ngio is not None and not self._sesion_ngio.confirmed_terminal:
                await self._sesion_ngio.cancel()
            return
        await self._mo2.close_game()
        if game_pid is not None and game_pid.en_arbol_del_lanzador and await self._pid_alive(game_pid.pid):
            await asyncio.to_thread(self._kill_game_tree_sync, game_pid.pid, game_pid.create_time)

    # ------------------------------------------------------------------
    # Helpers (I/O y psutil sync detrás de to_thread)
    # ------------------------------------------------------------------

    async def _sleep_or_cancel(self, cancel: asyncio.Event, seconds: float) -> bool:
        """Espera *seconds* o hasta la cancelación (reacción instantánea)."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(cancel.wait(), timeout=seconds)
        return cancel.is_set()

    async def _flag_exists(self) -> bool:
        return await asyncio.to_thread(self._flag_path.exists)

    async def _autorizar_lanzamiento(self, *, intento: int, plan: PlanArranque) -> _CorteDeLanzamiento | None:
        """ÚNICO contrato de autorización, justo antes de CADA ``launch_game()``.

        ``None`` = lanzamiento autorizado; un corte = no se lanza (fail-closed).

        **Por qué un solo punto.** Antes había comprobaciones repartidas —el plan
        en ``preparar_arranque``, el flag en ``aplicar_plan``, el progreso en el
        viejo guard de relanzamiento—, y cada una veía una foto distinta del
        disco. Entre la última de ellas y el ``launch_game()`` había una ventana
        real: el callback ``launching`` corre exactamente ahí. Este método se
        ejecuta inmediatamente antes del spawn y contesta por los seis
        invariantes del contrato, con las primitivas del módulo de seguridad
        (sin un segundo motor de planificación):

        1. ``new`` en el primer lanzamiento: flag esperado, inventario físico
           todavía vacío y autorización USVFS vigente;
        2. ``rebuild`` en el primer lanzamiento: flag esperado y respaldo todavía
           íntegro **y** correspondiente al caché actual (si el caché cambió
           después del respaldo, no se lanza);
        3. ``resume`` en el primer lanzamiento: progreso válido y concordante con
           el plan aplicado, byte a byte;
        4. todo relanzamiento: progreso válido, sea cual sea el modo y el
           inventario físico (un caché físico vacío **no** acredita nada: la VFS
           puede superponer ``.cgid`` de mods en ``Data/Grass``);
        5. todos los lanzamientos: ausencia del flag ALTERNATIVO, incluso cuando
           el primario tiene progreso (NGIO lo abre si el primario falta);
        6. la cancelación y el deadline se vuelven a comprobar **después** de
           esta inspección (que hace E/S) y antes del spawn — ver el bucle.

        La E/S corre en un hilo drenado: si la cancelación llega mientras se
        inspecciona, ``esperar_terminar`` espera al hilo y recién entonces
        propaga, así que el veredicto nunca se pierde a mitad de camino.
        """
        return await esperar_terminar(
            asyncio.to_thread(self._inspeccionar_antes_de_lanzar, intento=intento, plan=plan),
            descripcion="autorizar_lanzamiento",
        )

    def _inspeccionar_antes_de_lanzar(self, *, intento: int, plan: PlanArranque) -> _CorteDeLanzamiento | None:
        """Inspección síncrona (en hilo) de la matriz de autorización."""
        try:
            # Invariante 5: primero el alternativo, para todos los lanzamientos.
            exigir_sin_flag_alternativo(self._config.game_path)
        except GrassCacheSafetyError as exc:
            return _CorteDeLanzamiento("flag_alternativo_presente", str(exc))
        inventario = inventariar_cache(
            grass_dir=self._config.overwrite_grass_dir,
            flag_path=self._flag_path,
        )
        if intento:
            corte = self._corte_del_relanzamiento(inventario)
            if corte is None:
                self._flag_autorizado = inventario.flag_progreso
            return corte
        corte = self._corte_del_primer_lanzamiento(plan, inventario)
        if corte is None:
            self._flag_autorizado = plan.contenido
        return corte

    def _corte_del_primer_lanzamiento(
        self, plan: PlanArranque, inventario: InventarioCache
    ) -> _CorteDeLanzamiento | None:
        """Invariantes 1-3: el estado tiene que seguir siendo el que el plan autorizó."""
        try:
            # El flag que el plan aplicó (vacío en new/rebuild, progreso exacto en
            # resume) sigue siendo ese: si un tercero lo tocó, el plan ya no rige.
            exigir_flag_conservado(self._flag_path, plan.contenido)
            if plan.modo == "resume":
                if inventario.flag_progreso is None:
                    return _CorteDeLanzamiento(
                        "cache_cambio_despues_del_plan",
                        "El flag de precache dejó de tener progreso entre el plan y el lanzamiento: "
                        "NGIO empezaría de cero y borraría el caché. No se lanza el juego.",
                    )
            else:
                evidencia_usvfs = self._evidencia_usvfs_efectiva()
                exigir_cobertura_usvfs(
                    self._config.ack_usvfs_no_verificado,
                    evidencia_usvfs=evidencia_usvfs,
                    perfil=self._config.perfil_de_progreso,
                    perfil_clon=self._config.profile,
                )
                if evidencia_usvfs is not None:
                    try:
                        ruta_ml = ruta_modlist_del_perfil(self._mo2.data_root, self._config.profile)
                        actual_bytes = capturar_modlist_bytes_seguro(ruta_ml)
                    except (VfsAttestationError, OSError) as exc:
                        return _CorteDeLanzamiento(
                            "cache_cambio_despues_del_plan",
                            f"No se pudo re-verificar el perfil clonado antes de lanzar ({exc}).",
                        )
                    if (
                        digest_seccion_modlist(actual_bytes) != evidencia_usvfs.modlist_digest
                        or actual_bytes != evidencia_usvfs.modlist_bytes
                    ):
                        return _CorteDeLanzamiento(
                            "cache_cambio_despues_del_plan",
                            "El perfil clonado cambió entre la autenticación I-2 y el primer lanzamiento.",
                        )
                    proveedores = clasificar_proveedores_de_grass(
                        perfil=evidencia_usvfs.perfil_origen,
                        modlist_txt=ruta_ml,
                        mods_dir=self._mo2.mods_dir,
                        overwrite_dir=self._config.overwrite_grass_dir.parent,
                        game_path=self._config.game_path,
                        modlist_bytes=actual_bytes,
                    )
                    sobrantes = [p for p in proveedores if p.veredicto is not VeredictoI2.PERMITIDO]
                    if sobrantes:
                        return _CorteDeLanzamiento(
                            "cache_cambio_despues_del_plan",
                            "Aparecieron proveedores de grass/ no permitidos (Data físico, enlace o mod) "
                            "después del plan: " + "; ".join(f"{p.mod or p.ruta} ({p.clase.value})" for p in sobrantes),
                        )
                if plan.modo == "new":
                    if inventario.tiene_cache:
                        return _CorteDeLanzamiento(
                            "cache_cambio_despues_del_plan",
                            f"Aparecieron {inventario.archivos_cache} archivo(s) en el caché físico después "
                            "de que NEW autorizara el arranque con el caché vacío: lanzar ahora dejaría que "
                            "NGIO borre contenido que el plan no evaluó. No se lanza y no se toca el caché.",
                        )
                elif plan.respaldo is None:
                    if inventario.tiene_cache:
                        return _CorteDeLanzamiento(
                            "cache_cambio_despues_del_plan",
                            f"REBUILD se autorizó con el caché vacío y ahora hay {inventario.archivos_cache} "
                            "archivo(s), sin respaldo: no hay copia verificada de lo que NGIO borraría. "
                            "No se lanza y no se toca el caché.",
                        )
                else:
                    # Vuelve a leer origen y destino: si el caché cambió después del
                    # respaldo (o el respaldo fue alterado), REBUILD no arranca.
                    verificar_respaldo_para_borrado(
                        grass_dir=self._config.overwrite_grass_dir,
                        respaldo=plan.respaldo,
                    )
        except GrassCacheSafetyError as exc:
            return _CorteDeLanzamiento(
                "cache_cambio_despues_del_plan",
                f"El estado cambió después de que el plan autorizara el lanzamiento [{exc.codigo}]: {exc}",
            )
        return None

    def _corte_del_relanzamiento(self, inventario: InventarioCache) -> _CorteDeLanzamiento | None:
        """Invariante 4: sin progreso válido no hay relanzamiento, en ningún modo.

        Que el archivo exista no es lo mismo que NGIO lo lea como progreso: con el
        flag sin progreso y ``.cgid/.dgid/.fail`` alcanzables, el ``remove()`` de
        ``GidFileCache.cpp::Init()`` (1.0.13) borra el caché en el próximo
        arranque. El caché físico vacío tampoco habilita nada (§17.2).
        """
        if inventario.flag_progreso is not None:
            return None  # NGIO reanuda: el relanzamiento continúa el trabajo
        if self._config.mode == "resume":
            motivo = (
                "El flag de precache quedó SIN progreso: `resume` exige progreso siempre, así que no "
                f"se relanza. El caché ({inventario.archivos_cache} archivo(s) en el caché físico) no se "
                "borra ni se restaura; revisá qué vació el flag y, si hay que regenerar, usá "
                "mode='rebuild' con respaldo verificado."
            )
        else:
            motivo = (
                f"El flag de precache quedó sin progreso en modo '{self._config.mode}': no se autoriza "
                f"otro lanzamiento automático. El caché físico tiene {inventario.archivos_cache} archivo(s) "
                "y no se borra ni se restaura. Si NGIO murió antes de registrar progreso, el ritual se "
                "detiene acá: decidí resume/rebuild con la evidencia a la vista."
            )
        return _CorteDeLanzamiento("flag_sin_progreso", motivo)

    async def _snapshot_cache(self) -> tuple[int, int]:
        return await asyncio.to_thread(self._scan_cgid_sync)

    def _scan_cgid_sync(self) -> tuple[int, int]:
        """(count, total_bytes) de los ``.cgid``; (0, 0) si Grass/ no existe aún."""
        count = 0
        total = 0
        try:
            for archivo in self._config.overwrite_grass_dir.glob("*.cgid"):
                with contextlib.suppress(OSError):
                    total += archivo.stat().st_size
                    count += 1
        except (FileNotFoundError, NotADirectoryError):
            return (0, 0)
        return (count, total)

    async def _free_disk_bytes(self) -> int:
        probe = (
            self._config.overwrite_grass_dir
            if self._config.overwrite_grass_dir.is_dir()
            else self._config.overwrite_grass_dir.parent
        )
        try:
            uso = await asyncio.to_thread(shutil.disk_usage, probe)
        except OSError:
            # TOCTOU (probe borrado entre is_dir y disk_usage) o share de red
            # parpadeando: un error de MEDICIÓN no debe abortar un run de 12h
            # ni confundirse con disco lleno (auditoría #287). Se devuelve el
            # umbral exacto (no corta) y se deja rastro.
            logger.warning("No se pudo medir el disco libre en %s; el ritual continúa.", probe, exc_info=True)
            return self._config.min_free_bytes
        return int(uso.free)

    async def _find_game_pid(self, mo2_pid: int, min_create_epoch: float) -> _GamePid | None:
        if self._vfs_broker is not None:
            sesion = self._sesion_ngio
            pid = (
                _GamePid(sesion.pid, sesion.create_time)
                if sesion is not None and sesion.create_time is not None
                else None
            )
        else:
            pid = await asyncio.to_thread(self._scan_for_game_sync, mo2_pid, min_create_epoch)
        if pid is not None:
            self._atribuciones[self._intento_actual] = pid
            await self._comprobar_reserva()
            await self._drenar_mutacion(
                asyncio.to_thread(self._actualizar_fence_con_identidad, pid), descripcion="atribuir_fence_grass"
            )
        return pid

    def _actualizar_fence_con_identidad(self, pid: _GamePid) -> None:
        """Reescribe el marcador con el PID/create_time atribuidos (F1, identidad atómica).

        Preserva ``run_id`` e ``intento``. Un fallo de actualización **no** borra el marcador
        conservador anterior (el que dice «lanzamiento solicitado, sin identidad»): perderlo sería
        abrir el pipeline con un proceso que sí existe.
        """
        if self._config.backup_root is None or self._fence is None:
            return
        actualizada = adquirir_fence(
            self._config.backup_root,
            self._scope,
            run_id=self._run_id,
            intento=self._intento_actual,
            lanzamiento="atribuido",
            pid=pid.pid,
            create_time=pid.create_time,
            modo=self._config.mode,
            creado=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        )
        if not actualizada.ok:
            # Se conserva el marcador anterior (más conservador): no se borra nada.
            logger.warning(
                "No se pudo actualizar el fence con la identidad del proceso; se conserva el marcador anterior. %s",
                actualizada.bloqueo,
            )
            return
        self._fence = actualizada

    def _scan_for_game_sync(self, mo2_pid: int, min_create_epoch: float) -> _GamePid | None:
        """UNA pasada de búsqueda del juego (el caller polea).

        Rama B (D1): hijo del árbol de MO2. Rama C (fallback): búsqueda global
        por nombre acotada por ``create_time >= min_create_epoch`` **y** por el
        exe residente en ``game_path`` — no adopta un Skyrim preexistente del
        usuario, ni uno de otra instalación lanzado en la ventana, ni pierde al
        juego reparentado. La búsqueda global detecta candidatos para vigilancia
        y terminalidad. Sin genealogía, el candidato carece de autorización de kill.

        El ``create_time`` capturado ACÁ (no en el kill) es lo que le permite a
        ``_kill_game_tree_sync`` revalidar identidad más tarde — review Codex
        #316: un PID reusado por otro exe de la MISMA instalación pasaría el
        chequeo de nombre+exe pero tendría un ``create_time`` distinto.
        """
        nombres = {n.lower() for n in self._config.game_exe_names}
        game_dir = self._config.game_path.resolve()
        try:
            hijos = psutil.Process(mo2_pid).children(recursive=True)
        except psutil.Error:
            hijos = []
        for hijo in hijos:
            try:
                if hijo.name().lower() in nombres:
                    creado: float | None
                    try:
                        creado = hijo.create_time()
                    except psutil.Error:
                        creado = None
                    return _GamePid(pid=int(hijo.pid), create_time=creado, en_arbol_del_lanzador=True)
            except psutil.Error:
                continue
        try:
            for proc in psutil.process_iter(["name", "create_time", "exe"]):
                try:
                    info = proc.info
                    nombre = str(info.get("name") or "")
                    creado_raw = info.get("create_time")
                    creado_fallback = float(creado_raw or 0.0)
                    exe = info.get("exe")
                except psutil.Error:
                    continue
                if nombre.lower() not in nombres or creado_fallback < min_create_epoch:
                    continue
                if not exe:
                    # exe ilegible (AccessDenied: proceso elevado/de otro
                    # usuario): fail-closed — adoptar a ciegas podría terminar
                    # matando la sesión de OTRO Skyrim (auditoría #287).
                    logger.warning(
                        "Se ignora %s (pid=%s): exe ilegible, no se puede verificar la instalación.",
                        nombre,
                        proc.pid,
                    )
                    continue
                try:
                    if pathlib.Path(str(exe)).resolve().parent != game_dir:
                        continue  # mismo nombre pero OTRA instalación: no se adopta
                except OSError:
                    continue
                return _GamePid(pid=int(proc.pid), create_time=creado_raw)
        except psutil.Error:
            logger.warning("process_iter falló durante la búsqueda del juego.", exc_info=True)
        return None

    async def _pid_alive(self, pid: int) -> bool:
        return bool(await asyncio.to_thread(psutil.pid_exists, pid))

    def _es_proceso_del_juego(self, proc: psutil.Process, expected_create_time: float | None) -> bool:
        """True si *proc* es el MISMO juego atribuido (nombre + exe + create_time).

        Misma verificación de nombre+exe que ``_scan_for_game_sync`` usa al
        ATRIBUIR el juego, MÁS ``create_time`` (review Codex #316): un PID
        reusado por OTRO ``SkyrimSE.exe`` de la MISMA instalación (p. ej. el
        usuario relanza el juego manualmente entre la atribución y el kill)
        pasaría el chequeo de nombre+exe solo, pero tendría un ``create_time``
        distinto al capturado en la atribución — matar su árbol a ciegas
        cerraría la sesión que el usuario acaba de abrir. Fail-closed: nombre
        que no matchea, exe ilegible (AccessDenied) o ``create_time`` que no
        coincide conserva el proceso. La identidad requiere el ``create_time`` observado al atribuir.
        """
        nombres = {n.lower() for n in self._config.game_exe_names}
        try:
            if proc.name().lower() not in nombres:
                return False
            if expected_create_time is None or proc.create_time() != expected_create_time:
                return False
            exe = proc.exe()
        except psutil.Error:
            return False
        if not exe:
            return False
        try:
            return pathlib.Path(exe).resolve().parent == self._config.game_path.resolve()
        except OSError:
            return False

    def _kill_game_tree_sync(self, pid: int, expected_create_time: float | None = None) -> None:
        """Kill directo del árbol del juego (réplica acotada de M-8 sobre el
        game_pid — D7b). Best-effort.

        Revalida la identidad del PID raíz ANTES de matar (§2.5 + #316): un PID
        reusado por el SO tras morir/relanzarse el juego original tendría otro
        nombre/exe/create_time → no se mata un proceso ajeno del usuario. Los
        hijos se matan solo si la raíz verificó (son descendientes del juego
        real)."""
        try:
            root = psutil.Process(pid)
        except psutil.Error:
            return
        if not self._es_proceso_del_juego(root, expected_create_time):
            logger.warning(
                "No se mata el pid=%s: ya no es el mismo exe del juego bajo %s (PID reusado por el SO).",
                pid,
                self._config.game_path,
            )
            return
        try:
            procs = list(root.children(recursive=True))
        except psutil.Error:
            procs = []
        procs.append(root)
        for proc in procs:
            with contextlib.suppress(psutil.Error):
                proc.kill()

    async def _emit_progress(
        self, phase: GrassCachePhase, crash_count: int, snap: tuple[int, int] | None = None
    ) -> None:
        """Foto de progreso al callback; un observador roto no mata el ritual.

        *snap* permite reutilizar un snapshot recién computado por el caller —
        hacia el final del precache ``Grass/`` tiene decenas de miles de
        ``.cgid`` y un glob+stat duplicado por crash no es gratis.
        """
        if self._on_progress is None:
            return
        if snap is None:
            snap = await self._snapshot_cache()
        progreso = GrassCacheProgress(
            phase=phase,
            crash_count=crash_count,
            cgid_count=snap[0],
            cache_size_mb=snap[1] / (1024 * 1024),
            elapsed_s=time.monotonic() - self._start_mono,
        )
        try:
            await self._on_progress(progreso)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — cualquier fallo del observador se aísla
            logger.warning("El callback on_progress falló; el ritual continúa.", exc_info=True)

    async def _neutralizar_flag_drenado(self) -> NeutralizacionFlag:
        """Archiva el progreso y borra el flag en un hilo, sin abandonarlo.

        El borrado es obligatorio —un flag residual haría que el juego del
        usuario arranque en modo precache—, pero el contenido se archiva antes,
        atado a la huella del caché de este momento: es lo que un ``resume``
        posterior restaura. ``neutralizar_flag`` no propaga errores: devuelve el
        resultado con ``errores``/``progreso_perdido`` y ``run()`` lo publica.

        ``esperar_terminar`` es lo que hace que sacarlo del loop NO reabra B11:
        si la tarea se cancela, la espera no se propaga hasta que el hilo
        termina, así que el flag queda neutralizado (o su fallo registrado)
        ANTES de que el servicio suelte los locks y haga teardown.
        """

        async def _archivar_y_registrar() -> NeutralizacionFlag:
            try:
                await self._comprobar_reserva()
            except (LockLeaseLostError, FenceAdquisicionError) as exc:
                resultado = NeutralizacionFlag(
                    borrado=False, archivado=False, errores=(f"Neutralización omitida por pérdida de exclusión: {exc}",)
                )
                self._neutralizacion = resultado
                return resultado
            resultado = await asyncio.to_thread(
                neutralizar_flag,
                flag_path=self._flag_path,
                grass_dir=self._config.overwrite_grass_dir,
                raiz_estado=self._config.backup_root,
                perfil=self._config.perfil_de_progreso,
                # H2/H5: si la terminalidad no está demostrada, el caché puede seguir escribiéndose
                # y NO se archiva esa foto como evidencia de reanudación. El flag igual se borra.
                archivar=self.terminalidad_integral,
            )
            # Se registra ACÁ, no en el llamador: si la cancelación llega
            # mientras el hilo neutraliza, `esperar_terminar` espera a que
            # termine y recién entonces propaga, así que un
            # `self._neutralizacion = await …` del llamador NUNCA correría y un
            # flag que no se pudo borrar se perdería en silencio.
            # El flag ALTERNATIVO no es nuestro: no se borra. Pero mientras exista,
            # NGIO puede abrirlo como flag de progreso si el primario falta, así
            # que la limpieza NO es completa y el resultado tiene que declararlo.
            alternativo = ruta_del_flag_alternativo(self._config.game_path)
            try:
                residual = path_present(alternativo)
            except OSError:
                residual = True  # no se pudo inspeccionar: fail-closed
            if residual:
                resultado = dataclasses.replace(
                    resultado,
                    alternativo_residual=True,
                    errores=(
                        *resultado.errores,
                        f"Queda el flag ALTERNATIVO {alternativo} en disco: no lo escribió este run, así "
                        "que no se borra, pero NGIO lo abre como flag de progreso cuando falta el primario. "
                        "La limpieza NO es completa: resolvelo con el juego cerrado.",
                    ),
                )
            self._neutralizacion = resultado
            if resultado.errores or not resultado.limpio:
                self._limpieza_logueada = True
                logger.warning(
                    "Neutralización del flag incompleta (borrado=%s, progreso_perdido=%s): %s",
                    resultado.borrado,
                    resultado.progreso_perdido,
                    "; ".join(resultado.errores) or "sin detalle",
                )
            return resultado

        return await self._drenar_mutacion(_archivar_y_registrar(), descripcion="neutralizar_flag")

    # ------------------------------------------------------------------
    # P1: evidencia de egreso, terminalidad y veredicto
    # ------------------------------------------------------------------

    async def _verificar_terminalidad(self, game_pid: _GamePid | None, cancel: asyncio.Event) -> Terminalidad:
        """Terminalidad del INTENTO ACTUAL, sin colapsar «no hay proceso» en «terminado» (H2/H5).

        Seis estados observables, vía ``terminalidad`` + ``lanzamiento``:

        | situación                                   | ``lanzamiento``            | ``terminalidad`` |
        |---------------------------------------------|----------------------------|------------------|
        | spawn no intentado                          | ``no_intentado``           | ``sin_proceso``  |
        | spawn rechazado / ausencia DEMOSTRADA       | ``rechazado``              | ``sin_proceso``  |
        | spawn solicitado con atribución desconocida | ``solicitado_sin_atribucion`` | ``indeterminado`` |
        | proceso atribuido y muerto                  | ``atribuido``              | ``terminado``    |
        | proceso atribuido vivo                      | ``atribuido``              | ``vivo``         |
        | no se puede clasificar                      | ``atribuido``              | ``indeterminado`` |

        **Un PID de un intento anterior NO prueba la terminalidad del actual**: la atribución es por
        intento. Si el actual no atribuyó, se busca EXHAUSTIVAMENTE un proceso nacido en su ventana;
        encontrarlo lo adopta, no encontrarlo (con la búsqueda funcionando) demuestra ausencia, y una
        búsqueda que falla deja ``indeterminado`` — nunca ``sin_proceso``.
        """
        intento = self._intento_actual
        objetivo = game_pid if game_pid is not None else self._atribuciones.get(intento)
        self._ausencia_integral = False
        if self._vfs_broker is not None and self._spawn_solicitado.get(intento, False):
            sesion = self._sesion_ngio
            if self._apertura_ngio_cerrada and sesion is None:
                self._lanzamiento = "rechazado"
                self._ausencia_integral = True
                return "sin_proceso"
            if objetivo is not None:
                self._atribuciones[intento] = objetivo
                self._lanzamiento = "atribuido"
            if not self._apertura_ngio_cerrada and (sesion is None or not sesion.confirmed_terminal):
                return "indeterminado"
            self._ausencia_integral = True
            return "terminado"
        if objetivo is None:
            if not self._spawn_solicitado.get(intento, False):
                self._lanzamiento = "no_intentado"
                self._ausencia_integral = True
                return "sin_proceso"
            resultado, encontrado = await asyncio.to_thread(self._buscar_proceso_del_intento, intento)
            if resultado == "ausente":
                self._lanzamiento = "rechazado"
                self._ausencia_integral = True
                return "sin_proceso"
            if encontrado is None:
                self._lanzamiento = "solicitado_sin_atribucion"
                return "indeterminado"
            objetivo = encontrado
        self._atribuciones[intento] = objetivo
        self._lanzamiento = "atribuido"
        estado = await self._esperar_muerte(objetivo, cancel)
        if estado != "terminado":
            return estado
        # I3: la muerte del PID atribuido NO cierra el intento por sí sola. Se re-escanea: si queda
        # otro proceso relevante, un candidato ilegible o el lanzador todavía vivo, el intento sigue
        # indeterminado y el fence se conserva.
        # NO se excluye el PID ya muerto por su número: el SO puede reciclarlo para un proceso NUEVO
        # y un filtro por número lo ocultaría, certificando una ausencia falsa (C3, I3).
        resultado, encontrado = await asyncio.to_thread(self._buscar_proceso_del_intento, intento)
        if resultado == "ausente":
            self._ausencia_integral = True
            return "terminado"
        if encontrado is not None:
            return "vivo"
        return "indeterminado"

    async def _esperar_muerte(self, objetivo: _GamePid, cancel: asyncio.Event) -> Terminalidad:
        """Espera ACOTADA a que el proceso atribuido muera (RD-10). La corta la cancelación."""
        limite = time.monotonic() + self._config.terminality_wait_s
        while True:
            estado = await asyncio.to_thread(self._clasificar_terminalidad, objetivo)
            if estado != "vivo":
                return estado
            if time.monotonic() >= limite:
                return "vivo"
            if await self._sleep_or_cancel(cancel, _ESPERA_TERMINALIDAD_S):
                return "vivo"

    def _buscar_proceso_del_intento(self, intento: int) -> tuple[str, _GamePid | None]:
        """Busca un proceso del juego nacido en la ventana del intento.

        Devuelve ``("encontrado", pid)``, ``("ausente", None)`` cuando la búsqueda corrió completa y
        no hay ninguno, o ``("fallo", None)`` cuando no se pudo inspeccionar el sistema: eso es
        ``indeterminado``, jamás una ausencia.
        """
        minimo = self._epoch_del_intento.get(intento, 0.0)
        nombres = {nombre.lower() for nombre in self._config.game_exe_names}
        auxiliares = {"skse64_loader.exe", "skyrimselauncher.exe"}
        game_dir = self._config.game_path.resolve()
        encontrados: list[_GamePid] = []
        incompleta = False
        # Primero se observa el lanzador: si muere DESPUÉS de la enumeración,
        # pudo crear un juego invisible para esa foto. PID vivo o desconocido
        # conserva incertidumbre incluso cuando no se ve Skyrim.
        mo2_pid = self._mo2_pid_del_intento.get(intento)
        try:
            lanzador_terminado = mo2_pid is not None and not psutil.pid_exists(mo2_pid)
        except psutil.Error:
            lanzador_terminado = False
        try:
            for proc in psutil.process_iter(["name", "create_time", "exe"]):
                try:
                    nombre = proc.name().lower()
                except psutil.NoSuchProcess:
                    continue
                except psutil.Error:
                    incompleta = True
                    continue
                if nombre not in nombres and nombre not in auxiliares:
                    continue
                # Es un SkyrimSE.exe: si no se puede leer su identidad, la evidencia es incompleta.
                try:
                    creado = proc.create_time()
                    exe = proc.exe()
                except psutil.NoSuchProcess:
                    continue
                except psutil.Error:
                    incompleta = True
                    continue
                if creado < minimo:
                    continue  # de un intento anterior: no cuenta para éste
                if not exe:
                    incompleta = True
                    continue
                try:
                    if pathlib.Path(exe).resolve().parent != game_dir:
                        continue
                except OSError:
                    incompleta = True
                    continue
                if nombre in auxiliares:
                    incompleta = True  # cada auxiliar aún puede crear Skyrim tras la enumeración
                else:
                    encontrados.append(_GamePid(pid=int(proc.pid), create_time=creado))
        except psutil.Error:
            logger.warning("No se pudo inspeccionar el sistema para verificar el lanzamiento.", exc_info=True)
            return ("incompleto", None)
        if incompleta:
            # P1 (anexo): un candidato legible NO convierte en demostrada una búsqueda incompleta:
            # puede haber OTRO proceso relevante que no se pudo inspeccionar. Con incertidumbre no
            # se libera el fence, ni se certifica, ni se relanza, ni se hace teardown destructivo.
            logger.warning(
                "Búsqueda de procesos del intento %s incompleta (%d candidato(s) legible(s)): se "
                "mantiene la terminalidad indeterminada.",
                intento,
                len(encontrados),
            )
            return ("incompleto", None)
        if encontrados:
            return ("encontrado", encontrados[0])
        return ("ausente" if lanzador_terminado else "incompleto", None)

    async def _cerrar_y_verificar(self, game_pid: _GamePid | None, cancel: asyncio.Event) -> None:
        """ÚNICO cierre de una salida terminal: pide el kill y DEMUESTRA (o declara) terminalidad.

        Una solicitud de kill NO es prueba de terminación (H2/H5). Todo camino que termina el
        ritual —cancelación, disco, deadline, stall, spawn fallido, agotamiento de reintentos,
        cortes de contrato— pasa por acá antes de construir el resultado.
        """
        objetivo = game_pid if game_pid is not None else self._atribuciones.get(self._intento_actual)
        await self._drenar_mutacion(self._matar_todo(objetivo), descripcion="cerrar_mo2_grass")
        self._terminalidad = await self._verificar_terminalidad(game_pid, cancel)
        try:
            self._conteo_artefactos = await asyncio.to_thread(self._conteo_rapido_sync)
        except OSError:
            # B5: un inventario ilegible NO es un caché vacío.
            self._conteo_artefactos = None
            self._conteo_ilegible = True
            logger.warning("No se pudo contar el caché al cerrar: la evidencia queda incompleta.", exc_info=True)

    def _conteo_rapido_sync(self) -> CacheObservado:
        """Conteo barato de TODOS los artefactos reconocidos, para la evidencia de salidas parciales.

        ``_snapshot_cache`` cuenta sólo ``.cgid``; un caché parcial compuesto por ``.dgid``/``.fail``
        no es «vacío» (H-C). Sólo se hace `stat` de los `.cgid` (hace falta el tamaño para decidir el
        fallo de zero-bounds); el resto es conteo de nombres.
        """
        cgid = cgid_bytes = dgid = fail = 0
        try:
            candidatos = list(self._config.overwrite_grass_dir.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            return CacheObservado()
        for archivo in candidatos:
            sufijo = archivo.suffix.lower()
            if sufijo not in EXTENSIONES_CACHE:
                continue
            info = archivo.stat()  # si falla, el cierre marca la evidencia como ilegible
            if not stat.S_ISREG(info.st_mode):
                continue  # B5: directorios y enlaces no son artefactos
            if sufijo == ".cgid":
                cgid += 1
                cgid_bytes += int(info.st_size)
            elif sufijo == ".dgid":
                dgid += 1
            else:
                fail += 1
        return CacheObservado(
            cgid_count=cgid,
            cgid_bytes=cgid_bytes,
            dgid_count=dgid,
            fail_count=fail,
            archivos=cgid + dgid + fail,
        )

    def _clasificar_terminalidad(self, game_pid: _GamePid) -> Terminalidad:
        """``terminado`` / ``vivo`` / ``indeterminado`` sin matar ni tocar a nadie.

        ``terminado`` cubre dos casos: el proceso ya no existe, o el PID ahora es OTRO proceso (el
        SO lo recicló). ``indeterminado`` es fail-closed: no poder leer nombre/exe/create_time no
        autoriza a afirmar que terminó.
        """
        try:
            root = psutil.Process(game_pid.pid)
        except psutil.NoSuchProcess:
            return "terminado"
        except psutil.Error:
            return "indeterminado"
        if game_pid.create_time is None:
            return "indeterminado"
        try:
            if root.name().lower() not in {nombre.lower() for nombre in self._config.game_exe_names}:
                return "terminado"
            if root.create_time() != game_pid.create_time:
                return "terminado"  # otro SkyrimSE.exe: el PID se recicló
            exe = root.exe()
        except psutil.Error:
            return "indeterminado"
        if not exe:
            return "indeterminado"
        try:
            if pathlib.Path(exe).resolve().parent != self._config.game_path.resolve():
                return "terminado"
        except OSError:
            return "indeterminado"
        return "vivo"

    def _capturar_baseline_sync(self) -> tuple[frozenset[tuple[str, int]], dict[str, bytes]]:
        """(nombre, tamaño) y contadores `.fail` del caché ANTES del primer lanzamiento.

        Es la medida de «esto ya estaba»: un archivo final que coincide con una entrada del baseline
        no lo produjo esta corrida. La atribución de `.fail` usa **contenido**, nunca la fecha.

        **Fail-closed (H4).** Cualquier error de listado, `stat` o lectura **propaga**: degradarlo a
        «caché vacío» convertiría todo lo heredado en «nuevo» y produciría un falso `completed_verified`.
        """
        entradas: set[tuple[str, int]] = set()
        fallos: dict[str, bytes] = {}
        try:
            candidatos = list(self._config.overwrite_grass_dir.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            # Caché INEXISTENTE: es un estado legítimo (primer run), no un error de lectura. Sólo
            # esta forma de ausencia se degrada a baseline vacío; cualquier otro OSError propaga.
            return frozenset(), {}
        for archivo in candidatos:
            sufijo = archivo.suffix.lower()
            if sufijo not in EXTENSIONES_CACHE:
                continue
            info = archivo.stat()
            if not stat.S_ISREG(info.st_mode):
                continue  # B5: mismo criterio que el inventario de egreso; no es caché
            entradas.add((archivo.name, int(info.st_size)))
            if sufijo == ".fail":
                fallos[archivo.name] = archivo.read_bytes()[:_TOPE_FALLO_BYTES]
        return frozenset(entradas), fallos

    def _inventario_de_egreso_sync(
        self,
    ) -> tuple[CacheObservado, dict[str, bytes], tuple[str, ...], int, int, int]:
        """Una sola pasada al salir: conteos, `.fail` por contenido y worldspaces con artefactos.

        Un `.fail` que existe pero no se puede leer **no desaparece** (H1): se cuenta en
        ``fallos_no_evaluables`` y la política no certifica. Un fallo de `stat` o de listado
        invalida la evidencia entera (el caller lo declara ilegible).
        """
        cgid = cgid_bytes = dgid = fail = 0
        no_evaluables = 0
        entradas: set[tuple[str, int]] = set()
        fallos: dict[str, bytes] = {}
        worldspaces: set[str] = set()
        ilegibles: set[str] = set()
        try:
            candidatos = list(self._config.overwrite_grass_dir.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            candidatos = []
        for archivo in candidatos:
            sufijo = archivo.suffix.lower()
            if sufijo not in EXTENSIONES_CACHE:
                continue
            info = archivo.stat()
            if not stat.S_ISREG(info.st_mode):
                continue  # B5: un directorio o enlace con nombre de artefacto no es caché
            entradas.add((archivo.name, int(info.st_size)))
            if sufijo == ".cgid":
                cgid += 1
                cgid_bytes += int(info.st_size)
            elif sufijo == ".dgid":
                dgid += 1
            else:
                fail += 1
                try:
                    fallos[archivo.name] = archivo.read_bytes()[:_TOPE_FALLO_BYTES]
                except OSError:
                    # No se transforma un fallo de lectura en ausencia de fallo (H1/B4).
                    no_evaluables += 1
                    ilegibles.add(archivo.name)
                    logger.warning("No se pudo leer %s: queda como fallo NO EVALUABLE.", archivo)
            worldspace = self._worldspace_de_archivo(archivo.name)
            if worldspace is not None:
                worldspaces.add(worldspace)
        inventario = CacheObservado(
            cgid_count=cgid,
            cgid_bytes=cgid_bytes,
            dgid_count=dgid,
            fail_count=fail,
            archivos=len(entradas),
        )
        heredados = len(entradas & self._baseline_entradas)
        nuevos = len(entradas - self._baseline_entradas)
        self._fallos_ilegibles = frozenset(ilegibles)
        return inventario, fallos, tuple(sorted(worldspaces)), heredados, nuevos, no_evaluables

    @staticmethod
    def _worldspace_de_archivo(nombre: str) -> str | None:
        """``Tamrielx0007y-003.cgid`` → ``Tamriel``. ``None`` si no sigue el patrón de NGIO."""
        tallo = nombre.rsplit(".", 1)[0]
        coincidencia = _WS_DE_ARTEFACTO.match(tallo)
        return coincidencia.group("ws") if coincidencia is not None else None

    def _reunir_evidencia_de_egreso(self) -> EvidenciaVeredicto:
        """Foto completa para la política. Un fallo de lectura se declara, no se disfraza."""
        try:
            inventario, fallos, worldspaces, heredados, nuevos, no_evaluables = self._inventario_de_egreso_sync()
        except OSError:
            logger.warning("No se pudo leer el caché al salir: el veredicto queda sin evidencia.", exc_info=True)
            return EvidenciaVeredicto(
                outcome="completed",
                modo=self._config.mode,
                terminalidad=self._terminalidad,
                limpieza_limpia=None,
                evidencia_ilegible=True,
            )
        return EvidenciaVeredicto(
            outcome="completed",
            modo=self._config.mode,
            terminalidad=self._terminalidad,
            limpieza_limpia=None,  # el `finally` todavía no neutralizó el flag (RD-11)
            inventario_final=inventario,
            archivos_heredados=heredados,
            archivos_nuevos=nuevos,
            fallos_finales=fallos,
            fallos_previos=dict(self._fallos_previos),
            worldspaces_solicitados=tuple(self._config.worldspaces),
            worldspaces_con_artefactos=worldspaces,
            worldspaces_declarados_por_ngio=tuple(sorted(self._ws_declarados)),
            progreso_observado=self._progreso_observado,
            fallos_no_evaluables=no_evaluables,
            fallos_ilegibles=self._fallos_ilegibles,
            lanzamiento=self._lanzamiento,
        )

    def _evidencia_a_dict(self, evidencia: EvidenciaVeredicto) -> dict[str, Any]:
        """Evidencia serializable: identidad de la corrida + lo observado (F-12/C1)."""
        atribuibles = sum(
            1
            for nombre, contenido in evidencia.fallos_finales.items()
            if evidencia.fallos_previos.get(nombre) != contenido
        )
        return {
            "mode": self._config.mode,
            "perfil_de_lanzamiento": self._config.profile,
            "perfil_de_origen": self._config.perfil_de_progreso,
            "game_path": str(self._config.game_path),
            "overwrite_grass_dir": str(self._config.overwrite_grass_dir),
            "backup_dir": self._backup_dir,
            "worldspaces_solicitados": list(evidencia.worldspaces_solicitados),
            "worldspaces_con_artefactos": list(evidencia.worldspaces_con_artefactos),
            "worldspaces_declarados_por_ngio": list(evidencia.worldspaces_declarados_por_ngio),
            "inventario_final": evidencia.inventario_final.a_dict() if evidencia.inventario_final else None,
            "archivos_heredados": evidencia.archivos_heredados,
            "archivos_nuevos": evidencia.archivos_nuevos,
            "fallos_de_celda_total": (
                evidencia.inventario_final.fail_count if evidencia.inventario_final else len(evidencia.fallos_finales)
            ),
            "fallos_de_celda_atribuibles": atribuibles,
            "fallos_de_celda_historicos": len(evidencia.fallos_finales) - atribuibles,
            # H1: `.fail` que existen y no se pudieron leer. Nunca se reportan como «ninguno».
            "fallos_de_celda_no_evaluables": max(
                evidencia.fallos_no_evaluables,
                max(
                    0,
                    (evidencia.inventario_final.fail_count if evidencia.inventario_final else 0)
                    - len(evidencia.fallos_finales),
                ),
            ),
            "baseline_ilegible": evidencia.baseline_ilegible,
            "progreso_observado": evidencia.progreso_observado,
            # H2/H5: «no lancé», «lancé y no sé qué pasó» y «lancé y murió» no se confunden.
            "lanzamiento": evidencia.lanzamiento,
            "terminalidad_verificada": evidencia.terminalidad in ("terminado", "sin_proceso"),
            "terminalidad_integral": self.terminalidad_integral,
            "fence_run_id": self._run_id,
            "progreso_detenido_s": self._progreso_detenido_s,
            "terminalidad": evidencia.terminalidad,
            # I-2 acredita el aislamiento del clon al lanzar, independientemente de cuántas celdas genere NGIO.
            "cobertura_usvfs": (
                self._plan.cobertura_usvfs
                if self._plan is not None and self._vfs_broker is not None and evidencia.lanzamiento == "atribuido"
                else "no_verificada"
            ),
            "completitud_de_celdas": "no_verificada",
        }

    def _resultado(
        self,
        outcome: GrassCacheOutcome,
        message: str,
        crash_count: int,
        snap: tuple[int, int],
        *,
        success: bool | None = None,
        veredicto: VeredictoCache | None = None,
        evidencia: dict[str, Any] | None = None,
    ) -> GrassCacheRunResult:
        """Construye el resultado. El veredicto NUNCA se inventa acá: sale de la política.

        Los caminos que no reúnen evidencia completa (timeout, cancelación, cortes de contrato)
        igual pasan por la política, con la evidencia mínima que tienen. ``success`` sale de
        ``exito_operacional`` (D1): sin evidencia de finalización legítima no hay éxito.
        """
        if veredicto is None:
            ligera = self._evidencia_ligera(outcome, snap)
            veredicto = evaluar_veredicto(ligera)
            if evidencia is None:
                # La evidencia viaja SIEMPRE (F-12), también en los cortes: progreso, terminalidad
                # e identidad son lo que explica el desenlace.
                evidencia = self._evidencia_a_dict(ligera)
        return GrassCacheRunResult(
            success=veredicto.exito_operacional if success is None else success,
            message=message,
            outcome=outcome,
            crash_count=crash_count,
            cgid_count=snap[0],
            cache_size_mb=snap[1] / (1024 * 1024),
            elapsed_s=time.monotonic() - self._start_mono,
            cancelled=outcome == "cancelled",
            stalled=outcome == "stalled",
            mode=self._config.mode,
            backup_dir=self._backup_dir,
            verdict=veredicto.verdict,
            certificado=veredicto.certificado,
            verdict_razones=veredicto.razones,
            alcance_certificado=veredicto.alcance_certificado,
            evidencia={**(evidencia or {}), **veredicto.a_dict()},
        )

    def _evidencia_ligera(self, outcome: GrassCacheOutcome, snap: tuple[int, int]) -> EvidenciaVeredicto:
        """Evidencia mínima para los caminos que no pasan por ``_salida_exito``.

        H-C: usa el conteo de TODOS los artefactos (``.cgid`` + ``.dgid`` + ``.fail``) cuando el
        cierre lo tomó. ``snap`` sólo cuenta ``.cgid``: un caché parcial compuesto por ``.dgid`` o
        ``.fail`` no es «vacío» y no puede reportarse como tal.
        """
        conteo = self._conteo_artefactos or CacheObservado(
            cgid_count=snap[0],
            cgid_bytes=snap[1],
            archivos=snap[0],
        )
        return EvidenciaVeredicto(
            outcome=outcome,
            modo=self._config.mode,
            terminalidad=self._terminalidad,
            limpieza_limpia=None,
            inventario_final=conteo,
            progreso_observado=self._progreso_observado,
            worldspaces_solicitados=tuple(self._config.worldspaces),
            evidencia_ilegible=self._conteo_ilegible,
            lanzamiento=self._lanzamiento,
        )


__all__ = [
    "GrassCacheConfig",
    "GrassCacheOutcome",
    "GrassCachePhase",
    "GrassCacheProgress",
    "GrassCacheRunResult",
    "GrassCacheRunner",
    "esperar_terminar",
]
