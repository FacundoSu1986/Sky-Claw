"""GrassCacheService — orquestador del ritual de grass cache NGIO (PR-5).

Compone las piezas ya mergeadas del plan (Stage 8 del SOP):

- **Fase A** (read-only, sin lock): :class:`GrassAnalyzer` (PR-2) — worldspaces
  con pasto para ``Only-pregenerate-world-spaces`` + detección del fallo
  silencioso de zero-bounds.
- **Fase B**: :class:`GrassProfileManager` (PR-3) — perfil MO2 dedicado clonado
  + mod de configuración; el perfil real jamás se toca.
- **Fase C**: :class:`GrassCacheRunner` (PR-4) — crash-loop supervisor.
- **Fase D**: restauración del entorno (``teardown()`` SIEMPRE, incluso en
  éxito); el cache generado queda en ``overwrite/Grass`` (MO2 lo sirve vía el
  overwrite; empaquetarlo como mod dedicado es follow-up documentado).

Disciplinas del repo:
- El ritual entero corre bajo DOS locks distribuidos: ``grass-cache`` (un solo
  ritual a la vez) y ``load-order`` (el juego lee ``loadorder.txt`` durante
  todo el crash-loop — un sort de LOOT concurrente lo corrompería).
  ``SnapshotTransactionLock`` sin snapshots: lease con auto-renew — un run de
  12 h excede cualquier TTL fijo. El cache parcial se conserva SIEMPRE, y el
  ``teardown()`` corre DENTRO del lock (fuera, borraría estado de otro run).
- **Journal por transacción** (patrón LOOT/DynDOLOD): commit en éxito,
  ``mark_transaction_rolled_back`` en fallo y en cancelación (nunca PENDING).
- **Guard Stage 5→8 (NUEVO)**: las dependencias de pipeline estaban
  documentadas pero no aplicadas (§5.2 del SOP exige guards en paths nuevos).
  Se verifica en el journal que LOOT (``loot-sorting-service``) tenga un
  **FlightReport commiteado** (el ActionManifest pre-sort queda COMPLETED
  aunque el sort falle, así que una operación COMPLETED pelada no alcanza);
  fail-closed sin journal y con frescura vigente del perfil (P0-C).
  ``force_stage_guard`` quedó INERTE: jamás saltea el guard; el intento se
  registra y se declara así en el prompt HITL.
- Contrato de retorno: dict ``success: bool`` + ``message: str`` (vacío en
  éxito) — ``normalize_tool_result`` jamás cae en "error desconocido".
- Eventos lifecycle al bus (``pipeline.grass_cache.started/completed``) +
  traducción del callback de progreso del runner a
  ``pipeline.grass_cache.progress`` (el runner es agnóstico del bus — D3).
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import hashlib
import logging
import os
import pathlib
import stat
import sys
import time
import uuid
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from sky_claw.app.db.journal import OperationType, TransactionStatus
from sky_claw.app.db.journal_contracts import (
    GRASS_VERDICT_KIND,
    TEARDOWN_INCOMPLETE_KIND,
)
from sky_claw.app.db.load_order_coordination import LoadOrderCoordination
from sky_claw.app.db.locks import (
    LockAcquisitionError,
    LockError,
    LockReleaseError,
    SnapshotTransactionLock,
    adquirir_lease_definitiva,
    liberar_lease_definitiva,
    sostener_lease,
)
from sky_claw.app.db.rollback_veto import exception_forbids_rollback
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.app.security.links import link_kind_or_raise, path_present
from sky_claw.config import SystemPaths
from sky_claw.local.mo2.brokered_xedit_grass import BrokeredXEditGrassRunner
from sky_claw.local.mo2.grass_consumo import resolver_carpeta_de_mod
from sky_claw.local.mo2.grass_overlay import CARPETA_GRASS, EXTENSIONES_BORRADAS_POR_NGIO, carpeta_grass
from sky_claw.local.mo2.vfs_broker import vfs_instance_id
from sky_claw.local.tools.grass_cache_fence import (
    Adquisicion,
    FenceAdquisicionError,
    FenceScope,
    adquirir_fence,
    bloqueo_por_fence_scope,
    exigir_fence_propio,
    liberar_fence_scope,
)
from sky_claw.local.tools.grass_cache_runner import (
    _PRECACHE_FLAG,  # fuente de verdad del nombre del flag (evita duplicar el string mágico)
    GrassCacheConfig,
    GrassCacheProgress,
    GrassCacheRunner,
    GrassCacheRunResult,
    bloqueo_ngio,
    esperar_terminar,
)
from sky_claw.local.tools.grass_cache_safety import (
    APROBACION_REBUILD,
    GrassCacheMode,
    GrassCacheSafetyError,
    preparar_arranque,
    registrar_hold_usvfs_en_memoria,
    registrar_hold_usvfs_incidente,
)
from sky_claw.local.tools.grass_cache_verdict import (
    VeredictoCache,
    invalidar_certificacion,
)
from sky_claw.local.tools.grass_preflight import (
    CacheFisicoDataInfo,
    ContextoPreflightGrass,
    ResultadoPreflightGrass,
    ejecutar_preflight_grass,
)
from sky_claw.local.tools.grass_publicacion import CertificadoGrassError, capturar_manifiesto, escribir_certificado
from sky_claw.local.tools.stage_guard_messages import ACCION_POR_ETAPA, registrar_denegacion
from sky_claw.local.tools.stage_readiness import StageReadinessState, VeredictoEtapa5, evaluar_guard_etapa5
from sky_claw.local.xedit.grass_analyzer import GrassAnalyzer

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from sky_claw.app.core.event_bus import CoreEventBus
    from sky_claw.app.db.journal import OperationJournal
    from sky_claw.app.db.locks import DistributedLockManager
    from sky_claw.local.mo2.grass_profile import GrassProfileManager
    from sky_claw.local.mo2.vfs import MO2Controller
    from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker
    from sky_claw.local.tools.grass_manifiesto import ManifiestoGrass
    from sky_claw.local.xedit.runner import XEditRunner

logger = logging.getLogger(__name__)

#: Recurso del lock distribuido: un solo ritual de grass a la vez.
GRASS_CACHE_RESOURCE_ID = "grass-cache"

#: Agente del reconciliador de arranque — distinto del servicio de grass, así el
#: lock que toma para barrer el flag no se confunde con el del ritual en sí.
_RECONCILE_AGENT_ID = "precache-flag-reconciler"
#: TTL corto: el lock solo cubre un exists()+unlink(). Si el proceso muere con él
#: tomado, expira solo (no wedgea el próximo ritual); mientras vive, ``sostener_lease``
#: lo renueva hasta que el borrado termina.
_RECONCILE_TTL_SECONDS = 30.0


def _retirar_fence_propio(estado: pathlib.Path, scope: FenceScope, run_id: str) -> None:
    liberacion = liberar_fence_scope(estado, scope, run_id=run_id, autorizado=True)
    if not liberacion.ok:
        detalle = ", ".join((*liberacion.conservados, *liberacion.fallos))
        raise FenceAdquisicionError(f"No se pudo liberar el fence propio: {detalle}")


async def reconcile_orphan_precache_flag(
    game_path: pathlib.Path,
    lock_manager: DistributedLockManager,
) -> bool:
    """Barre un ``PrecacheGrass.txt`` huérfano de una muerte dura previa (U-03).

    Una muerte dura del proceso Python (SIGKILL/OOM/corte de luz) durante el
    precache evade el ``finally`` que borra el flag en :class:`GrassCacheRunner`,
    dejando ``PrecacheGrass.txt`` junto a ``SkyrimSE.exe``. Si el usuario abre el
    juego con NGIO activo, ese flag lo re-mete en modo precache (800x400,
    crash-loop) — corrupción silenciosa de la experiencia de juego, sin rastro en
    el pipeline. Este hook idempotente de arranque lo detecta y lo borra.

    **Seguro ante concurrencia (atómico):** el borrado se hace bajo el MISMO lock
    ``grass-cache`` que serializa el ritual, adquirido de forma atómica. Si un
    ritual está en curso (aun en OTRA instancia de Sky-Claw) el flag es legítimo y
    no se toca. Un simple ``get_lock_info`` no alcanzaría: entre el chequeo y el
    ``unlink`` otra instancia podría arrancar el ritual y escribir el flag, que
    este proceso borraría (TOCTOU). Adquirir el lock cierra esa ventana — el que
    lo posee gana, y el perdedor no borra nada. El ``get_lock_info`` previo es solo
    un fast-path para no pagar el backoff de ``acquire_lock`` cuando ya hay dueño.

    Returns:
        ``True`` si se borró un flag huérfano; ``False`` si no había nada que
        hacer (sin flag, o hay un ritual activo que lo posee legítimamente).
    """
    flag = game_path / _PRECACHE_FLAG
    if not await asyncio.to_thread(flag.exists):
        return False

    # Fast-path: si el ritual ya está en curso, ni intentamos adquirir (evita el
    # backoff/retry de acquire_lock ante un lock tomado, que colgaría el arranque).
    info = await lock_manager.get_lock_info(GRASS_CACHE_RESOURCE_ID)
    if info is not None and not info.is_expired:
        logger.info(
            "PrecacheGrass.txt presente pero el lock '%s' sigue vivo (ritual en curso); no se toca el flag.",
            GRASS_CACHE_RESOURCE_ID,
        )
        return False

    # Cierre del TOCTOU: adquirimos el lock del ritual de forma atómica. Si otra
    # instancia arrancó un precache entre el chequeo de arriba y este punto,
    # acquire_lock falla (el ritual ya lo posee) y NO tocamos su flag legítimo.
    try:
        lease = await adquirir_lease_definitiva(
            lock_manager, GRASS_CACHE_RESOURCE_ID, _RECONCILE_AGENT_ID, ttl=_RECONCILE_TTL_SECONDS
        )
    except LockAcquisitionError:
        logger.info(
            "No se pudo adquirir '%s' para reconciliar (ritual activo); no se toca el flag.",
            GRASS_CACHE_RESOURCE_ID,
        )
        return False

    estado = GrassCacheService._raiz_de_estado()
    scope = FenceScope(game_path=game_path.resolve(), overwrite_grass_dir=None)
    run_id = uuid.uuid4().hex

    async def _lease_vigente() -> bool:
        actual = await lock_manager.get_lock_info(GRASS_CACHE_RESOURCE_ID)
        return (
            actual is not None
            and actual.agent_id == lease.agent_id
            and actual.acquired_at == lease.acquired_at
            and not actual.is_expired
        )

    def _barrer() -> bool:
        try:
            flag.unlink()
            return True
        except FileNotFoundError:
            return False

    try:
        # La lease vive hasta que el borrado llega a terminal: un unlink bloqueado (antivirus, disco
        # lento) puede pasar el TTL (tests/test_lease_renovacion_invariant.py).
        # `sostener_lease` queda POR FUERA del except interno para que `LockLeaseLostError`
        # jamás se trague como `False` si la lease se perdió con la mutación en vuelo.
        async with sostener_lease(
            lock_manager,
            GRASS_CACHE_RESOURCE_ID,
            _RECONCILE_AGENT_ID,
            ttl=_RECONCILE_TTL_SECONDS,
            acquired_at=lease.acquired_at,
        ):
            # Re-chequeo bajo el lock: entre el primer exists() y la adquisición el
            # estado pudo cambiar; solo borramos un flag que sigue presente.
            if not await asyncio.to_thread(flag.exists):
                return False

            try:
                async with (
                    LoadOrderCoordination() as autoridad,
                    autoridad.transaccion(
                        agent_id=_RECONCILE_AGENT_ID,
                        snapshot_manager=FileSnapshotManager(autoridad.db_path.parent),
                    ) as lo_tx,
                ):
                    lo_tx.acreditar_cierre()
                    if not await _lease_vigente():
                        return False
                    await lo_tx.assert_owned()
                    lo_tx.iniciar_mutacion()
                    reserva = await lo_tx.drenar_mutacion(
                        asyncio.to_thread(
                            adquirir_fence,
                            estado,
                            scope,
                            run_id=run_id,
                            intento=0,
                            lanzamiento="no_intentado",
                            pid=None,
                            create_time=None,
                            modo="reconciliar_flag",
                            creado=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                        )
                    )
                    if not reserva.ok:
                        raise FenceAdquisicionError(reserva.bloqueo or "No se pudo reservar el fence del reconciliador")
                    if not await _lease_vigente():
                        return False
                    await lo_tx.assert_owned()
                    removed = await lo_tx.drenar_mutacion(asyncio.to_thread(_barrer))
                    if not await _lease_vigente():
                        return False
                    await lo_tx.retirar_fence(lambda: _retirar_fence_propio(estado, scope, run_id))
                    if not await _lease_vigente():
                        return False
                    lo_tx.acreditar_cierre()
            except (LockError, FenceAdquisicionError, OSError):
                logger.warning("Se conserva el estado del reconciliador sin cierre acreditado", exc_info=True)
                return False
            if removed:
                logger.info("PrecacheGrass.txt huérfano barrido de %s bajo admisión durable", game_path)
            return removed
    finally:
        try:
            await liberar_lease_definitiva(
                lock_manager,
                GRASS_CACHE_RESOURCE_ID,
                _RECONCILE_AGENT_ID,
                acquired_at=lease.acquired_at,
            )
        except LockReleaseError:
            logger.warning(
                "Fallo al liberar '%s' tras reconciliar (el TTL lo recupera).",
                GRASS_CACHE_RESOURCE_ID,
                exc_info=True,
            )


class GrassCacheServiceError(Exception):
    """Configuración/estado inválido del servicio (mensaje accionable)."""


@dataclasses.dataclass(frozen=True, slots=True)
class GrassRuntimeDeps:
    """Deps de Fases B/C resueltas de forma perezosa (perfil MO2 + paths).

    Se arman al EJECUTAR el ritual, no al construir el servicio: en producción
    ``MO2_PATH``/``SKYRIM_PATH`` se hidratan después de crear el supervisor.
    """

    profile_manager: GrassProfileManager
    mo2: MO2Controller
    game_path: pathlib.Path
    overwrite_grass_dir: pathlib.Path


class GenerateGrassCacheParams(BaseModel):
    """Payload de ``generate`` (validación única, compartida con la strategy).

    Attributes:
        worldspaces: EditorIDs con pasto (salida de la Fase A) — obligatorio y
            no vacío: un precache sin filtro escanearía TODO el load order.
        conflicting_mods: Mods a desactivar SOLO en el clon (ENB helper, etc.).
        max_runtime_s / max_restarts / stall_threshold: Overrides opcionales de
            los presupuestos del runner.
        force_stage_guard: Campo LEGADO estrictamente INERTE (P0-C). Se
            conserva por compatibilidad de payload; NO saltea el guard
            Stage 5→8. El intento se registra con ``logger.warning``.
        mode: Contrato de arranque (P0 SAFE CACHE). ``new`` (default) sólo
            arranca con el caché vacío; ``resume`` continúa desde un progreso
            demostrable sin truncarlo; ``rebuild`` regenera desde cero y exige
            ``rebuild_approval``. NGIO borra el caché cuando el flag no tiene
            progreso, así que el default es el que no destruye nada.
        rebuild_approval: Token literal (``REBUILD``) que autoriza el modo
            destructivo. Viaja al prompt HITL en ``describe_for_approval``.
        ack_usvfs_no_verificado: Reconoce explícitamente que la cobertura USVFS
            del respaldo NO está demostrada (cubre ``overwrite/Grass``, no el
            ``Grass/`` de los mods que NGIO ve por la VFS). Sin esto, REBUILD
            queda en HOLD. También viaja al prompt HITL.
    """

    model_config = ConfigDict(strict=True)

    worldspaces: list[str] = Field(min_length=1)
    conflicting_mods: list[str] = Field(default_factory=list)
    max_runtime_s: float | None = None
    max_restarts: int | None = None
    stall_threshold: int | None = None
    force_stage_guard: bool = False
    mode: GrassCacheMode = "new"
    rebuild_approval: str | None = None
    ack_usvfs_no_verificado: bool = False

    @model_validator(mode="after")
    def _rebuild_exige_aprobacion(self) -> GenerateGrassCacheParams:
        """REBUILD sin el token no llega ni al HITL: se rechaza en el payload.

        La verificación de fondo (respaldo verificado) es del runner, que es el
        punto sin retorno; esto sólo evita pedirle al operador que apruebe algo
        que de todos modos va a ser rechazado.
        """
        if self.mode == "rebuild" and self.rebuild_approval != APROBACION_REBUILD:
            raise ValueError(
                f"mode='rebuild' exige rebuild_approval='{APROBACION_REBUILD}': regenera el caché desde cero "
                "y NGIO borra el anterior."
            )
        return self


_BLOQUE_HASH_INTEGRIDAD = 1024 * 1024


def _sha256_archivo_link_safe(ruta: pathlib.Path) -> tuple[int, str]:
    tipo = link_kind_or_raise(ruta)
    if tipo is not None:
        raise OSError(f"enlace ({tipo}) detectado en {ruta}")
    info = ruta.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise OSError(f"no es un archivo regular: {ruta}")
    digest = hashlib.sha256()
    total = 0
    with ruta.open("rb") as fh:
        while True:
            bloque = fh.read(_BLOQUE_HASH_INTEGRIDAD)
            if not bloque:
                break
            digest.update(bloque)
            total += len(bloque)
    return (total, digest.hexdigest())


def _recolectar_archivos_protegidos(carpeta: pathlib.Path) -> dict[str, tuple[int, str]]:
    """Mapa ``ruta_relativa_posix -> (bytes, sha256)`` de caché, manifiesto e INIs de un proveedor."""
    from sky_claw.local.tools.grass_manifiesto import NOMBRE_MANIFIESTO_GRASS
    from sky_claw.local.tools.grass_publicacion import INIS_DEL_MOD

    raiz_protegidos = frozenset({NOMBRE_MANIFIESTO_GRASS.lower()})
    inis_protegidos = frozenset(nombre.lower() for nombre in INIS_DEL_MOD)
    archivos: dict[str, tuple[int, str]] = {}
    if not path_present(carpeta):
        return archivos
    tipo_raiz = link_kind_or_raise(carpeta)
    if tipo_raiz is not None:
        raise OSError(f"raíz del mod es un enlace ({tipo_raiz}): {carpeta}")
    with os.scandir(carpeta) as entradas:
        for entrada in entradas:
            nombre_l = entrada.name.lower()
            ruta = pathlib.Path(entrada.path)
            if nombre_l in raiz_protegidos:
                archivos[entrada.name] = _sha256_archivo_link_safe(ruta)
            elif nombre_l == CARPETA_GRASS.lower():
                tipo_g = link_kind_or_raise(ruta)
                if tipo_g is not None:
                    raise OSError(f"carpeta grass/ es un enlace ({tipo_g}): {ruta}")
                info_g = ruta.lstat()
                if not stat.S_ISDIR(info_g.st_mode):
                    continue
                pila: list[tuple[pathlib.Path, str]] = [(ruta, entrada.name)]
                while pila:
                    actual, rel_dir = pila.pop()
                    with os.scandir(actual) as sub:
                        for item in sub:
                            item_path = pathlib.Path(item.path)
                            tipo_i = link_kind_or_raise(item_path)
                            if tipo_i is not None:
                                raise OSError(f"enlace ({tipo_i}) bajo grass/: {item_path}")
                            info_i = item_path.lstat()
                            rel_item = f"{rel_dir}/{item.name}"
                            if stat.S_ISDIR(info_i.st_mode):
                                pila.append((item_path, rel_item))
                            elif (
                                stat.S_ISREG(info_i.st_mode)
                                and item_path.suffix.lower() in EXTENSIONES_BORRADAS_POR_NGIO
                            ):
                                archivos[rel_item] = _sha256_archivo_link_safe(item_path)
            elif nombre_l == "skse":
                tipo_s = link_kind_or_raise(ruta)
                if tipo_s is not None:
                    raise OSError(f"carpeta SKSE/ es un enlace ({tipo_s}): {ruta}")
                if not stat.S_ISDIR(ruta.lstat().st_mode):
                    continue
                with os.scandir(ruta) as sub_skse:
                    for item_skse in sub_skse:
                        if item_skse.name.lower() != "plugins":
                            continue
                        plugins_path = pathlib.Path(item_skse.path)
                        tipo_p = link_kind_or_raise(plugins_path)
                        if tipo_p is not None:
                            raise OSError(f"carpeta SKSE/Plugins/ es un enlace ({tipo_p}): {plugins_path}")
                        if not stat.S_ISDIR(plugins_path.lstat().st_mode):
                            continue
                        with os.scandir(plugins_path) as sub_p:
                            for ini in sub_p:
                                if ini.name.lower() in inis_protegidos:
                                    rel_ini = f"{entrada.name}/{item_skse.name}/{ini.name}"
                                    archivos[rel_ini] = _sha256_archivo_link_safe(pathlib.Path(ini.path))
    return archivos


def _nombres_proveedores_a_vigilar(perfil_origen: str, mods_excluidos: Iterable[str]) -> tuple[str, ...]:
    from sky_claw.local.tools.grass_publicacion import nombre_del_mod

    candidatos: list[str] = []
    vistos: set[str] = set()
    try:
        propio = nombre_del_mod(perfil_origen)
        candidatos.append(propio)
        vistos.add(propio.lower())
    except ValueError:
        pass
    for nombre in mods_excluidos:
        clave = nombre.lower()
        if clave not in vistos:
            vistos.add(clave)
            candidatos.append(nombre)
    return tuple(candidatos)


def _capturar_snapshot_proveedores_excluidos(
    mods_dir: pathlib.Path,
    perfil_origen: str,
    mods_excluidos: Iterable[str],
) -> tuple[dict[str, dict[str, tuple[int, str]]], dict[str, Any] | None]:
    """Snapshot link-safe de `[P]` y todos los proveedores excluidos antes de lanzar NGIO (D-E4)."""
    snapshot: dict[str, dict[str, tuple[int, str]]] = {}
    for nombre in _nombres_proveedores_a_vigilar(perfil_origen, mods_excluidos):
        try:
            carpeta = resolver_carpeta_de_mod(mods_dir, nombre)
            if carpeta is None:
                continue
            archivos = _recolectar_archivos_protegidos(carpeta)
            if archivos:
                snapshot[nombre] = archivos
        except OSError as exc:
            return {}, {
                "mod_afectado": nombre,
                "detalle": f"No pude tomar el snapshot previo de integridad de '{nombre}': {exc}",
                "archivos_afectados": [{"mod": nombre, "ruta_relativa": ".", "estado": "ilegible_previo"}],
                "remediacion": "Revisá permisos y enlaces del mod antes de volver a generar.",
            }
    return snapshot, None


def _verificar_snapshot_proveedores_excluidos(
    mods_dir: pathlib.Path,
    snapshot: dict[str, dict[str, tuple[int, str]]],
) -> dict[str, Any] | None:
    """Compara el estado post-corrida de `[P]` y excluidos contra el snapshot previo (D-E4)."""
    afectados: list[dict[str, Any]] = []
    primer_mod = ""
    for nombre, esperado in snapshot.items():
        try:
            carpeta = resolver_carpeta_de_mod(mods_dir, nombre)
            actual = {} if carpeta is None else _recolectar_archivos_protegidos(carpeta)
        except OSError as exc:
            if not primer_mod:
                primer_mod = nombre
            afectados.append(
                {
                    "mod": nombre,
                    "ruta_relativa": ".",
                    "estado": "enlace_o_ilegible",
                    "detalle": str(exc),
                    "sha_esperado": None,
                    "sha_actual": None,
                }
            )
            continue
        for rel, (tam_esp, sha_esp) in sorted(esperado.items()):
            dato_act = actual.get(rel)
            if dato_act is None:
                if not primer_mod:
                    primer_mod = nombre
                afectados.append(
                    {
                        "mod": nombre,
                        "ruta_relativa": rel,
                        "estado": "borrado",
                        "sha_esperado": sha_esp,
                        "sha_actual": None,
                    }
                )
            elif dato_act != (tam_esp, sha_esp):
                if not primer_mod:
                    primer_mod = nombre
                afectados.append(
                    {
                        "mod": nombre,
                        "ruta_relativa": rel,
                        "estado": "alterado",
                        "sha_esperado": sha_esp,
                        "sha_actual": dato_act[1],
                    }
                )
    if not afectados:
        return None
    return {
        "mod_afectado": primer_mod,
        "detalle": f"Se detectaron {len(afectados)} archivo(s) alterados, borrados o ilegibles en proveedores excluidos.",
        "archivos_afectados": afectados,
        "remediacion": (
            "Verificá los archivos afectados, restaurá el mod desde tu respaldo y recién entonces "
            "retirá manualmente el marcador hold_usvfs_incidente.json."
        ),
    }


def _registrar_incidente_si_aplica(
    estado: pathlib.Path,
    *,
    perfil: str,
    run_id: str,
    incidente: dict[str, Any],
) -> None:
    registrar_hold_usvfs_incidente(
        estado,
        perfil=perfil,
        run_id=run_id,
        mod_afectado=str(incidente["mod_afectado"]),
        detalle=str(incidente["detalle"]),
        archivos_afectados=incidente["archivos_afectados"],
        remediacion=str(incidente["remediacion"]),
    )


def _persistir_incidente_fail_closed(
    estado: pathlib.Path,
    *,
    perfil: str,
    run_id: str,
    incidente: dict[str, Any],
    tx_id: int | None,
) -> BaseException | None:
    """Persiste el HOLD en disco; si falla, activa cerrojo fail-closed en memoria y loguea CRITICAL (#2)."""
    try:
        _registrar_incidente_si_aplica(
            estado,
            perfil=perfil,
            run_id=run_id,
            incidente=incidente,
        )
        return None
    except (OSError, GrassCacheSafetyError) as exc:
        registrar_hold_usvfs_en_memoria(
            estado,
            mod_afectado=str(incidente["mod_afectado"]),
            detalle=str(incidente["detalle"]),
            error_persistencia=str(exc),
        )
        incidente["hold_persistencia_error"] = str(exc)
        incidente["hold_en_memoria"] = True
        logger.critical(
            "CRITICAL: no se pudo persistir %s para '%s' (%s); cerrojo fail-closed activado en memoria. Detalle: %s",
            "hold_usvfs_incidente.json",
            incidente["mod_afectado"],
            exc,
            incidente["detalle"],
            extra={"pipeline_stage": 8, "tx_id": tx_id},
        )
        return exc


class GrassCacheService:
    """Orquesta las Fases A→D del precache de grass bajo lock + journal.

    Args:
        lock_manager / snapshot_manager: Infra del lease distribuido.
        journal: :class:`OperationJournal` (None solo en tests: el guard
            Stage 5→8 es fail-closed sin journal).
        event_bus: Bus de eventos lifecycle (opcional).
        profile_manager: Fase B (inyectable; requerido para ``generate``).
        analyzer: Fase A (default: :class:`GrassAnalyzer` real).
        xedit_runner_provider: Provider lazy del runner de xEdit para la
            Fase A (patrón ``XEditPipelineService._ensure_xedit_runner``).
        mo2: Controller para lanzar el juego (Fase C).
        game_path: Dir de ``SkyrimSE.exe`` (para el flag del runner).
        overwrite_grass_dir: ``<mo2>/overwrite/Grass``.
        runner_factory: Fábrica del runner (inyectable para tests).
        lock_factory: Fábrica del ``SnapshotTransactionLock`` (tests).
    """

    RESOURCE_ID: str = GRASS_CACHE_RESOURCE_ID
    AGENT_ID: str = "grass-cache-service"
    #: Agent id con el que LOOT journaliza (guard Stage 5→8).
    LOOT_AGENT_ID: str = "loot-sorting-service"

    def __init__(
        self,
        *,
        lock_manager: DistributedLockManager,
        snapshot_manager: FileSnapshotManager,
        journal: OperationJournal | None = None,
        event_bus: CoreEventBus | None = None,
        profile_manager: GrassProfileManager | None = None,
        analyzer: GrassAnalyzer | None = None,
        xedit_runner_provider: Callable[[], XEditRunner] | None = None,
        mo2: MO2Controller | None = None,
        game_path: pathlib.Path | None = None,
        overwrite_grass_dir: pathlib.Path | None = None,
        runtime_deps_provider: Callable[[], GrassRuntimeDeps | None] | None = None,
        runner_factory: Callable[..., GrassCacheRunner] | None = None,
        lock_factory: Callable[..., SnapshotTransactionLock] | None = None,
        vfs_broker: VfsExecutionBroker | None = None,
        preflight_runner: Callable[[ContextoPreflightGrass], ResultadoPreflightGrass] | None = None,
    ) -> None:
        self._lock_manager = lock_manager
        self._snapshot_manager = snapshot_manager
        self._journal = journal
        self._event_bus = event_bus
        self._vfs_broker = vfs_broker
        self._profile_manager = profile_manager
        self._analyzer = analyzer if analyzer is not None else GrassAnalyzer()
        self._xedit_runner_provider = xedit_runner_provider
        self._mo2 = mo2
        self._game_path = game_path
        self._overwrite_grass_dir = overwrite_grass_dir
        # Provider lazy de las deps de Fases B/C: se llama al ejecutar el ritual
        # (no en __init__), así los paths se resuelven DESPUÉS de la hidratación
        # de entorno de la GUI (review Codex #301). Las deps concretas de arriba
        # (inyectadas en tests) tienen precedencia.
        self._runtime_deps_provider = runtime_deps_provider
        self._runner_factory = runner_factory if runner_factory is not None else GrassCacheRunner
        self._lock_factory = lock_factory if lock_factory is not None else SnapshotTransactionLock
        self._preflight_runner = preflight_runner if preflight_runner is not None else ejecutar_preflight_grass

    def _ensure_runtime_deps(self) -> None:
        """Puebla (una vez) las deps de Fases B/C desde el provider lazy.

        En producción ``MO2_PATH``/``SKYRIM_PATH`` se hidratan DESPUÉS de
        construir el supervisor (escaneo de entorno de la GUI), así que
        resolverlas en ``__init__`` daría ``None`` permanente. Se resuelven al
        correr el ritual: si el entorno ya está listo, se pueblan; si no, quedan
        ``None`` y se reintenta en la próxima corrida.
        """
        if self._profile_manager is not None:
            return  # deps concretas (tests) o ya pobladas
        if self._runtime_deps_provider is None:
            return
        try:
            deps = self._runtime_deps_provider()
        except RuntimeError as exc:
            raise GrassCacheServiceError(f"Error resolviendo dependencias de MO2 para grass cache: {exc}") from exc
        if deps is None:
            return
        self._profile_manager = deps.profile_manager
        self._mo2 = deps.mo2
        self._game_path = deps.game_path
        self._overwrite_grass_dir = deps.overwrite_grass_dir

    async def _ejecutar_preflight(
        self,
        pm: GrassProfileManager,
        game_path: pathlib.Path,
        *,
        mods_excluidos: Sequence[str] = (),
    ) -> ResultadoPreflightGrass:
        """Ejecuta el preflight read-only (PR-C) fuera del event loop.

        Es la única entrada compartida por ``generate`` y ``analyze_prerequisites``.
        ``mods_excluidos`` son los ``conflicting_mods`` que el ritual deshabilita en el
        clon: el preflight evalúa el overlay que se va a lanzar, no el del perfil fuente.
        """
        overwrite_dir = self._overwrite_grass_dir.parent if self._overwrite_grass_dir is not None else None
        contexto = ContextoPreflightGrass(
            game_path=game_path,
            install_root=pm.install_root,
            data_root=pm.data_root,
            mods_dir=pm.mods_dir,
            profile_name=pm.source_profile,
            overwrite_dir=overwrite_dir,
            mods_excluidos=tuple(mods_excluidos),
        )
        return await asyncio.to_thread(self._preflight_runner, contexto)

    # ------------------------------------------------------------------
    # Fase A — diagnóstico bajo VFS Broker sobre el clon autorizado (PR-I)
    # ------------------------------------------------------------------

    async def analyze_prerequisites(
        self,
        plugins: list[str],
        *,
        timeout: int | None = None,
        conflicting_mods: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Worldspaces con pasto + zero-bounds (bajo VFS Broker sobre el clon) + preflight (PR-C).

        Reconcilia el ciclo de vida con Fase B (:class:`GrassProfileManager`): adquiere
        los locks ``grass-cache`` → ``load-order``, crea el clon autorizado, aplica
        ``conflicting_mods`` solo en el clon, prepara el modlist brokered, ejecuta
        xEdit Fase A vía :class:`BrokeredXEditGrassRunner` y garantiza ``teardown()``
        en ``finally`` (incluso ante error, timeout o ``CancelledError``).
        Falla cerrado si el VFS Broker no está disponible.
        """
        if self._vfs_broker is None:
            return {
                "success": False,
                "message": (
                    "La Fase A de Grass Cache requiere el VFS Broker activo para observar "
                    "el overlay real de MO2/USVFS sobre el perfil clonado (fail-closed)."
                ),
            }
        if self._xedit_runner_provider is None:
            return {
                "success": False,
                "message": (
                    "El runner de xEdit no está configurado (XEDIT_PATH/SKYRIM_PATH): "
                    "la Fase A necesita xEdit para el scan de worldspaces."
                ),
            }

        try:
            self._ensure_runtime_deps()
            pm = self._require(self._profile_manager, "profile_manager (GrassProfileManager)")
            mo2 = self._require(self._mo2, "mo2 (MO2Controller)")
            game_path = self._require(self._game_path, "game_path (dir de SkyrimSE.exe — SKYRIM_PATH)")
            base_runner = self._xedit_runner_provider()
            xedit_exe = getattr(base_runner, "xedit_path", None) or getattr(base_runner, "_xedit_path", None)
            if not isinstance(xedit_exe, pathlib.Path):
                raise GrassCacheServiceError(
                    "El runner de xEdit no expone una ruta válida al ejecutable para Fase A brokered."
                )
        except Exception as exc:  # noqa: BLE001 — contrato exige dict, no excepción
            logger.warning(
                "Fase A de grass falló al resolver dependencias",
                exc_info=True,
                extra={"pipeline_stage": 8, "tx_id": None},
            )
            mensaje_deps = str(exc)
            return {
                "success": False,
                "message": mensaje_deps,
                "ready": False,
                "preflight": {
                    "ok": False,
                    "disponible": False,
                    "status": "red",
                    "blocks_mutations": True,
                    "checks": [
                        {
                            "name": "preflight_no_disponible",
                            "status": "red",
                            "summary": mensaje_deps,
                            "details": [],
                        }
                    ],
                    "bloqueos": [],
                    "codigos_bloqueo": [],
                    "seasons_presente": False,
                    "plan_estacional": False,
                    "estaciones_plan": [],
                    "runtime_version": None,
                    "skse_dll_esperado": None,
                    "cache_fisico_data": CacheFisicoDataInfo(presente=False).to_dict(),
                    "bsas_detectados": [],
                    "advertencias": [],
                    "mensaje": mensaje_deps,
                },
                "bloqueos": [],
            }

        # Preflight read-only (PR-C) antes de tomar locks.
        preflight: ResultadoPreflightGrass | None = None
        causa_preflight: str | None = None
        try:
            preflight = await self._ejecutar_preflight(pm, game_path, mods_excluidos=conflicting_mods)
        except Exception as exc:  # noqa: BLE001 — fail-closed: preflight no disponible con la causa
            logger.warning(
                "Preflight de grass falló en la Fase A",
                exc_info=True,
                extra={"pipeline_stage": 8, "tx_id": None},
            )
            causa_preflight = str(exc)

        # Verificar que no haya un fence activo de una corrida previa sucia antes de tocar el clon.
        estado = self._raiz_de_estado()
        try:
            overwrite_grass = self._overwrite_grass_dir or carpeta_grass(pm.data_root / "overwrite")
            scope = FenceScope.desde_config(
                game_path=game_path,
                overwrite_grass_dir=overwrite_grass,
                rutas_mo2=(pm.install_root, pm.data_root, pm.data_root / "profiles", pm.mods_dir),
            )
            bloqueo_fence = await asyncio.to_thread(bloqueo_por_fence_scope, estado, scope)
        except (OSError, RuntimeError, TypeError, AttributeError) as exc:
            return {"success": False, "message": f"No se pudo verificar el fence de grass antes de Fase A: {exc}"}
        if bloqueo_fence is not None:
            return {"success": False, "message": bloqueo_fence}

        tx = self._lock_factory(
            lock_manager=self._lock_manager,
            snapshot_manager=self._snapshot_manager,
            resource_id=self.RESOURCE_ID,
            agent_id=self.AGENT_ID,
            metadata={"source": "grass_cache_phase_a", "plugins": len(plugins)},
        )
        autoridad = LoadOrderCoordination()
        lo_tx = autoridad.transaccion(
            snapshot_manager=self._snapshot_manager,
            agent_id=self.AGENT_ID,
            metadata={"source": "grass_cache_phase_a"},
        )

        teardown_failures: list[str] = []
        clone_dir = pm.data_root / "profiles" / pm.clone_profile
        try:
            async with tx, autoridad, lo_tx:
                lo_tx.acreditar_cierre()
                await tx.assert_owned(verify_db=True)
                await lo_tx.assert_owned(verify_db=True)
                clon_preexistente = await asyncio.to_thread(path_present, clone_dir)
                clone_iniciado = False
                clone_creado = False
                terminalidad_no_confirmada = False

                async def _crear_clon() -> None:
                    nonlocal clone_creado
                    await pm.create_clone_profile()
                    clone_creado = True

                try:
                    clone_iniciado = True
                    await esperar_terminar(_crear_clon(), descripcion="crear_clon_fase_a_grass")
                    if conflicting_mods:
                        await esperar_terminar(
                            pm.disable_conflicting_mods(conflicting_mods),
                            descripcion="deshabilitar_mods_fase_a_grass",
                        )
                    await esperar_terminar(
                        mo2.preparar_modlist_brokered(pm.clone_profile),
                        descripcion="preparar_modlist_fase_a_grass",
                    )

                    brokered_runner = BrokeredXEditGrassRunner(
                        broker=self._vfs_broker,
                        instance_id=vfs_instance_id(pm.install_root),
                        data_root=pm.data_root,
                        mods_dir=pm.mods_dir,
                        install_root=pm.install_root,
                        profile=pm.clone_profile,
                        source_profile=pm.source_profile,
                        game_data_dir=game_path / "Data",
                        xedit_exe=xedit_exe,
                        refresh_profile=True,
                    )
                    ws = await self._analyzer.list_grass_worldspaces(plugins, brokered_runner, timeout=timeout)
                    zb = await self._analyzer.detect_zero_bound_grass(plugins, brokered_runner, timeout=timeout)
                except BaseException as exc:
                    if exception_forbids_rollback(exc):
                        terminalidad_no_confirmada = True
                    raise
                finally:
                    cancelado_en_limpieza = False
                    if terminalidad_no_confirmada:
                        teardown_failures.append(
                            "teardown del clon OMITIDO: terminalidad del worker VFS no demostrada; "
                            "se conserva el perfil temporal"
                        )
                    else:
                        debe_limpiar_clon = clone_creado
                        if not debe_limpiar_clon and clone_iniciado and not clon_preexistente:
                            # Si copytree falló a mitad dejando un destino parcial propio (no existía
                            # antes de esta corrida bajo el lock), se limpia antes de soltar locks.
                            try:
                                debe_limpiar_clon = await esperar_terminar(
                                    asyncio.to_thread(path_present, clone_dir),
                                    descripcion="verificar_clon_parcial_fase_a_grass",
                                )
                            except asyncio.CancelledError:
                                # Ante cancelación durante el probe, limpiar de forma conservadora el
                                # clon propio y propagar CancelledError recién después del teardown.
                                cancelado_en_limpieza = True
                                debe_limpiar_clon = True
                            except OSError as exc:
                                teardown_failures.append(
                                    f"No se pudo verificar si quedó clon parcial en {clone_dir}: {exc}"
                                )
                        if debe_limpiar_clon:
                            try:
                                fallos_td = await esperar_terminar(
                                    self._teardown_best_effort(incluir_config_mod=False),
                                    descripcion="teardown_fase_a_grass",
                                )
                                teardown_failures = [*teardown_failures, *fallos_td]
                            except asyncio.CancelledError:
                                cancelado_en_limpieza = True
                    if cancelado_en_limpieza:
                        raise asyncio.CancelledError
        except LockAcquisitionError as exc:
            return {"success": False, "message": f"No se pudo tomar el lock para Fase A de grass: {exc}"}
        except (asyncio.CancelledError, KeyboardInterrupt, SystemExit):
            raise
        except Exception as exc:  # noqa: BLE001 — el contrato exige dict, no excepción
            logger.warning(
                "Fase A de grass bajo VFS Broker falló",
                exc_info=True,
                extra={"pipeline_stage": 8, "tx_id": None},
            )
            respuesta_error: dict[str, Any] = {"success": False, "message": str(exc)}
            if teardown_failures:
                respuesta_error["teardown_failures"] = teardown_failures
            return respuesta_error

        if preflight is not None:
            preflight_dict: dict[str, Any] = preflight.to_dict()
            bloqueos = list(preflight.codigos_de_bloqueo)
            preflight_ok = preflight.ok
        else:
            mensaje_sin_deps = (
                f"No se pudo ejecutar el preflight: {causa_preflight}"
                if causa_preflight is not None
                else "No se pudo ejecutar el preflight: faltan dependencias de MO2 o game_path."
            )
            preflight_dict = {
                "ok": False,
                "disponible": False,
                "status": "red",
                "blocks_mutations": True,
                "checks": [
                    {
                        "name": "preflight_no_disponible",
                        "status": "red",
                        "summary": mensaje_sin_deps,
                        "details": [],
                    }
                ],
                "bloqueos": [],
                "codigos_bloqueo": [],
                "seasons_presente": False,
                "plan_estacional": False,
                "estaciones_plan": [],
                "runtime_version": None,
                "skse_dll_esperado": None,
                "cache_fisico_data": CacheFisicoDataInfo(presente=False).to_dict(),
                "bsas_detectados": [],
                "advertencias": [],
                "mensaje": mensaje_sin_deps,
            }
            bloqueos = []
            preflight_ok = False

        ready = bool(ws.editor_ids) and not zb.has_findings and preflight_ok and not teardown_failures
        respuesta: dict[str, Any] = {
            "success": True,
            "message": "",
            "worldspaces": ws.to_dict(),
            "zero_bounds": zb.to_dict(),
            "editor_ids": ws.editor_ids,
            "preflight": preflight_dict,
            "bloqueos": bloqueos,
            "ready": ready,
        }
        if teardown_failures:
            respuesta["teardown_failures"] = teardown_failures
        return respuesta

    # ------------------------------------------------------------------
    # Fases B→D — el ritual mutante (lock + journal + HITL vía strategy)
    # ------------------------------------------------------------------

    def rechazo_de_generacion(self) -> dict[str, Any] | None:
        """El mismo rechazo antes del HITL y en llamadas directas. La Fase A usa xEdit y sigue disponible."""
        inicio = time.monotonic()
        motivo = bloqueo_ngio(self._vfs_broker)
        return self._error(motivo, inicio) if motivo is not None else None

    async def generate(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Ejecuta el precache completo; siempre devuelve el dict del contrato.

        Cualquier ``BaseException`` (``CancelledError``, ``KeyboardInterrupt``,
        ``SystemExit``) propaga tras cerrar el journal y correr el teardown —
        es la única no-devolución, semántica estándar del repo.

        Nota operativa: el ritual toma el lock ``load-order`` durante TODO su
        transcurso (hasta ``max_runtime_s``, 12 h por defecto), así que un sort
        de LOOT u otra mutación del orden de carga queda bloqueada mientras dura
        — es a propósito (correctitud > conveniencia): el juego lee
        ``loadorder.txt`` en cada relanzamiento. El escape es cancelar el ritual.
        """
        inicio = time.monotonic()
        try:
            params = GenerateGrassCacheParams(**payload)
        except Exception as exc:  # noqa: BLE001 — ValidationError y afines → contrato
            return self._error(f"Payload inválido para generate_grass_cache: {exc}", inicio)

        rechazo = self.rechazo_de_generacion()
        if rechazo is not None:
            return rechazo

        try:
            self._ensure_runtime_deps()  # resuelve MO2/paths lazy (post-hidratación)
            pm = self._require(self._profile_manager, "profile_manager (GrassProfileManager)")
            mo2 = self._require(self._mo2, "mo2 (MO2Controller)")
            config = self._build_runner_config(params, pm)
        except (GrassCacheServiceError, RuntimeError) as exc:
            return self._error(str(exc), inicio)

        # D-01: el journal es compartido entre instalaciones; el guard sólo
        # cuenta el sort de LOOT que tocó el perfil de ESTA instalación.
        guard = await self._stage_guard(
            force=params.force_stage_guard,
            perfil=pm.data_root / "profiles" / pm.source_profile,
        )
        if guard is not None:
            # Un ÚNICO registro por rechazo: lo emite ``registrar_denegacion``
            # en el mismo punto donde se decide (el helper compartido), con
            # ``pipeline_stage=8`` y ``tx_id`` para correlación estructurada.
            return self._error(guard, inicio)

        # PR-C: el preflight corre ANTES del fence y de cualquier lock o mutación.
        try:
            preflight = await self._ejecutar_preflight(pm, config.game_path, mods_excluidos=params.conflicting_mods)
        except Exception as exc:  # noqa: BLE001 — fail-closed al contrato ante fallo del preflight
            logger.warning(
                "Preflight de grass falló de forma inesperada",
                exc_info=True,
                extra={"pipeline_stage": 8, "tx_id": None},
            )
            return self._error(f"Error inesperado durante el preflight de Grass Cache: {exc}", inicio)
        if not preflight.ok:
            logger.warning(
                "Ritual de grass bloqueado por preflight: %s",
                ", ".join(preflight.codigos_de_bloqueo),
                extra={"pipeline_stage": 8, "tx_id": None},
            )
            return {
                **self._error(preflight.resumen_bloqueos(), inicio),
                "preflight": preflight.to_dict(),
                "bloqueos": list(preflight.codigos_de_bloqueo),
            }

        estado = self._raiz_de_estado()
        try:
            scope = FenceScope.desde_config(
                game_path=config.game_path,
                overwrite_grass_dir=config.overwrite_grass_dir,
                rutas_mo2=(pm.install_root, pm.data_root, pm.data_root / "profiles", pm.mods_dir),
            )
            bloqueo = await asyncio.to_thread(bloqueo_por_fence_scope, estado, scope)
        except (OSError, RuntimeError, TypeError, AttributeError) as exc:
            return self._error(f"No se pudo determinar el alcance físico del fence: {exc}", inicio)
        if bloqueo is not None:
            logger.warning(
                "Ritual de grass bloqueado por el fence: %s",
                bloqueo,
                extra={"pipeline_stage": 8, "tx_id": None},
            )
            return self._error(bloqueo, inicio)

        run_id = uuid.uuid4().hex
        config = dataclasses.replace(config, backup_root=estado, fence_scope=scope, fence_run_id=run_id)

        tx = self._lock_factory(
            lock_manager=self._lock_manager,
            snapshot_manager=self._snapshot_manager,
            resource_id=self.RESOURCE_ID,
            agent_id=self.AGENT_ID,
            metadata={"source": "grass_cache", "worldspaces": len(params.worldspaces)},
        )
        # El juego lee loadorder.txt/plugins.txt durante TODO el crash-loop: sin
        # el lock load-order, un sort de LOOT concurrente reescribiría el orden
        # a mitad del precache y el cache saldría de un orden inconsistente
        # (review Codex #291). Orden de adquisición fijo (grass-cache →
        # load-order); nadie toma load-order → grass-cache, así que no hay
        # deadlock. LOOT queda bloqueado mientras dura el ritual — es correcto.
        autoridad = LoadOrderCoordination()
        lo_tx = autoridad.transaccion(
            snapshot_manager=self._snapshot_manager,
            agent_id=self.AGENT_ID,
            metadata={"source": "grass_cache"},
        )
        config = dataclasses.replace(config, reserva_operacional=lo_tx)
        journal_tx: int | None = None
        run_result: GrassCacheRunResult | None = None
        error_msg: str | None = None
        teardown_failures: list[str] = []
        iniciado = False
        # PR-K (D-K1): manifiesto del caché certificado, capturado bajo el lock y ANTES del teardown
        # (el GrassControl.ini efectivo es el del mod de config del clon, que el teardown retira).
        captura: ManifiestoGrass | None = None
        captura_error: str | None = None
        incidente_usvfs: dict[str, Any] | None = None
        etapa_registrada = False

        async def _exigir_leases() -> None:
            await tx.assert_owned(verify_db=True)
            await lo_tx.assert_owned(verify_db=True)

        async def _exigir_reserva() -> None:
            await lo_tx.drenar_mutacion(asyncio.to_thread(exigir_fence_propio, estado, scope, run_id))
            await _exigir_leases()

        async def _publicar_interrupcion() -> None:
            if iniciado:
                await self._publish(
                    "pipeline.grass_cache.completed",
                    {
                        "success": False,
                        "outcome": "cancelled",
                        "duration_seconds": time.monotonic() - inicio,
                        "reserva_load_order_pendiente": not lo_tx.reserva_liberada,
                        "io_load_order_indeterminada": lo_tx.io_indeterminada,
                    },
                )

        try:
            async with tx, autoridad, lo_tx:
                lo_tx.acreditar_cierre()
                await _exigir_leases()
                # P0-C etapa (b): re-evaluación AUTORITATIVA bajo el lock, antes
                # de reservar el fence, ``begin_transaction``, crear el clon o
                # spawnear. Cierra la ventana TOCTOU entre la consulta previa y
                # la mutación; invoca el MISMO helper que la etapa (a).
                guard_bajo_lock = await self._stage_guard(
                    force=False,
                    perfil=pm.data_root / "profiles" / pm.source_profile,
                )
                if guard_bajo_lock is not None:
                    return self._error(guard_bajo_lock, inicio)
                bloqueo = await asyncio.to_thread(bloqueo_por_fence_scope, estado, scope)
                if bloqueo is not None:
                    return self._error(bloqueo, inicio)
                await _exigir_leases()
                reserva: Adquisicion | None = None

                async def _reservar() -> Adquisicion:
                    nonlocal reserva
                    reserva = await asyncio.to_thread(
                        adquirir_fence,
                        estado,
                        scope,
                        run_id=run_id,
                        intento=0,
                        lanzamiento="no_intentado",
                        pid=None,
                        create_time=None,
                        modo=config.mode,
                        creado=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    )
                    return reserva

                runner: GrassCacheRunner | None = None
                clone_iniciado = False
                clone_creado = False
                lanzamiento_iniciado = False
                snapshot_excluidos: dict[str, dict[str, tuple[int, str]]] = {}
                estado_integridad: dict[str, Any] = {
                    "verificada": False,
                    "incidente": None,
                    "error_persistencia": None,
                }

                def _verificar_y_registrar_integridad_sync(contexto: str) -> dict[str, Any] | None:
                    """Unidad síncrona drenable: verifica snapshot + persiste HOLD antes de marcar verificada (#1/#2)."""
                    inc = _verificar_snapshot_proveedores_excluidos(pm.mods_dir, snapshot_excluidos)
                    if inc is not None:
                        err_pers = _persistir_incidente_fail_closed(
                            estado,
                            perfil=pm.source_profile,
                            run_id=run_id,
                            incidente=inc,
                            tx_id=journal_tx,
                        )
                        estado_integridad["error_persistencia"] = err_pers
                        logger.error(
                            "INCIDENTE DE SEGURIDAD USVFS %s: %s",
                            contexto,
                            inc["detalle"],
                            extra={"pipeline_stage": 8, "tx_id": journal_tx},
                        )
                    estado_integridad["incidente"] = inc
                    estado_integridad["verificada"] = True
                    return inc

                async def _crear_clon() -> None:
                    nonlocal clone_creado
                    await pm.create_clone_profile()
                    clone_creado = True

                try:
                    lo_tx.iniciar_mutacion()
                    adquirida = await lo_tx.drenar_mutacion(_reservar())
                    if not adquirida.ok:
                        logger.error(
                            "No se adquirió el fence: %s",
                            adquirida.bloqueo,
                            extra={"pipeline_stage": 8, "tx_id": None},
                        )
                        raise FenceAdquisicionError(adquirida.bloqueo or "No se pudo reservar el fence de grass.")
                    await _exigir_reserva()
                    if await asyncio.to_thread(path_present, pm.config_mod_path):
                        raise GrassCacheServiceError(f"Ya existe el mod temporal {pm.config_mod_path}; se conserva.")
                    await _exigir_reserva()
                    await lo_tx.drenar_mutacion(
                        asyncio.to_thread(
                            preparar_arranque,
                            modo=config.mode,
                            game_path=config.game_path,
                            grass_dir=config.overwrite_grass_dir,
                            aprobacion=config.rebuild_approval,
                            raiz_estado=estado,
                            ack_usvfs_no_verificado=config.ack_usvfs_no_verificado,
                            perfil=config.perfil_de_progreso,
                            perfil_clon=pm.clone_profile,
                            diferir_cobertura_usvfs=(
                                self._vfs_broker is not None and not config.ack_usvfs_no_verificado
                            ),
                        ),
                        plazo=900.0,
                    )
                    if self._journal is not None:
                        journal_tx = await self._journal.begin_transaction(
                            "Grass precache (NGIO, Stage 8)", agent_id=self.AGENT_ID
                        )
                    iniciado = True
                    await self._publish(
                        "pipeline.grass_cache.started",
                        {"worldspaces": params.worldspaces, "conflicting_mods": params.conflicting_mods},
                    )
                    await _exigir_reserva()
                    clone_iniciado = True
                    await lo_tx.drenar_mutacion(_crear_clon())
                    # Los conflicting_mods se apagan ANTES de la verificación I-2: la tabla, el
                    # SetGrassLoadCreate de GCH y el mod de config tienen que describir el modlist con el
                    # que corre NGIO, no uno con mods que después se apagan (revisión de #1222).
                    if params.conflicting_mods:
                        await _exigir_reserva()
                        await lo_tx.drenar_mutacion(pm.disable_conflicting_mods(params.conflicting_mods))
                    await _exigir_reserva()
                    # PR-D (I-2) + #1228 ítem 1: loguear incidentes I-2/GCH antes del teardown en finally.
                    try:
                        evidencia_i2 = await lo_tx.drenar_mutacion(
                            pm.excluir_proveedores_de_grass(game_path=config.game_path)
                        )
                        if evidencia_i2.gch_habilitado and self._vfs_broker is None:
                            # Trampa 5: GCH solo entra en modo generación con PrecacheGrass.txt en su cwd; el
                            # broker lanza con cwd = raíz del juego. Sin él la corrida puede salir vacía.
                            raise GrassCacheServiceError(
                                "Grass Cache Helper NG está habilitado en el perfil y generar con él exige el VFS "
                                "Broker (lanza el juego desde su carpeta). Abrí Sky-Claw con el broker disponible, o "
                                "deshabilitá Grass Cache Helper NG en MO2 mientras generás."
                            )
                        await _exigir_reserva()
                        await lo_tx.drenar_mutacion(pm.build_config_mod(params.worldspaces))
                        if self._vfs_broker is not None:
                            await _exigir_reserva()
                            await lo_tx.drenar_mutacion(mo2.preparar_modlist_brokered(config.profile))
                            evidencia_autenticada = await lo_tx.drenar_mutacion(
                                pm.autenticar_evidencia_i2(
                                    evidencia=evidencia_i2,
                                    game_path=config.game_path,
                                    broker_activo=True,
                                )
                            )
                            await lo_tx.drenar_mutacion(
                                asyncio.to_thread(
                                    preparar_arranque,
                                    modo=config.mode,
                                    game_path=config.game_path,
                                    grass_dir=config.overwrite_grass_dir,
                                    aprobacion=config.rebuild_approval,
                                    raiz_estado=estado,
                                    ack_usvfs_no_verificado=config.ack_usvfs_no_verificado,
                                    perfil=config.perfil_de_progreso,
                                    perfil_clon=pm.clone_profile,
                                    evidencia_usvfs=evidencia_autenticada,
                                ),
                                plazo=900.0,
                            )
                            config = dataclasses.replace(config, evidencia_usvfs=evidencia_autenticada)
                    except Exception as exc:  # noqa: BLE001 — registrar antes del teardown en finally
                        etapa_registrada = True
                        logger.warning(
                            "Stage 8 (I-2/GCH): %s",
                            exc,
                            extra={"pipeline_stage": 8, "tx_id": journal_tx},
                        )
                        raise
                    snapshot_excluidos, incidente_previo = await esperar_terminar(
                        asyncio.to_thread(
                            _capturar_snapshot_proveedores_excluidos,
                            pm.mods_dir,
                            pm.source_profile,
                            evidencia_i2.mods_excluidos,
                        ),
                        descripcion="snapshot_proveedores_excluidos",
                    )
                    if incidente_previo is not None:
                        incidente_usvfs = incidente_previo
                        await esperar_terminar(
                            asyncio.to_thread(
                                _persistir_incidente_fail_closed,
                                estado,
                                perfil=pm.source_profile,
                                run_id=run_id,
                                incidente=incidente_previo,
                                tx_id=journal_tx,
                            ),
                            descripcion="registrar_hold_usvfs_incidente",
                        )
                        etapa_registrada = True
                        logger.error(
                            "INCIDENTE DE SEGURIDAD USVFS previo al lanzamiento: %s",
                            incidente_previo["detalle"],
                            extra={"pipeline_stage": 8, "tx_id": journal_tx},
                        )
                        raise GrassCacheServiceError(incidente_previo["detalle"])
                    if self._vfs_broker is not None:
                        runner = self._runner_factory(
                            config,
                            mo2,
                            on_progress=self._make_progress_publisher(),
                            exigir_reserva=_exigir_reserva,
                            vfs_broker=self._vfs_broker,
                        )
                    else:
                        runner = self._runner_factory(
                            config,
                            mo2,
                            on_progress=self._make_progress_publisher(),
                            exigir_reserva=_exigir_reserva,
                        )
                    lanzamiento_iniciado = True
                    run_result = await runner.run()
                    if snapshot_excluidos and not estado_integridad["verificada"]:
                        await esperar_terminar(
                            asyncio.to_thread(_verificar_y_registrar_integridad_sync, "post-corrida"),
                            descripcion="verificar_integridad_proveedores_excluidos",
                        )
                        incidente_usvfs = estado_integridad["incidente"]
                    if run_result.certificado and incidente_usvfs is None:
                        try:
                            # Guardarraíl 2: inventario y SHA-256 de los .cgid en un hilo retenido hasta
                            # terminal: el event loop (y el auto-renew de la lease) no se frena.
                            captura = await esperar_terminar(
                                asyncio.to_thread(
                                    functools.partial(
                                        capturar_manifiesto,
                                        overwrite_grass_dir=config.overwrite_grass_dir,
                                        plugins_txt=pm.data_root / "profiles" / pm.source_profile / "plugins.txt",
                                        modlist_clon=pm.data_root / "profiles" / pm.clone_profile / "modlist.txt",
                                        mods_dir=pm.mods_dir,
                                        overwrite_dir=config.overwrite_grass_dir.parent,
                                        alcance_w=tuple(params.worldspaces),
                                    )
                                ),
                                descripcion="capturar_manifiesto_grass",
                            )
                        except Exception as exc:  # noqa: BLE001 — la constancia nunca tumba el ritual
                            captura_error = str(exc)
                finally:
                    try:
                        if lanzamiento_iniciado and snapshot_excluidos and not estado_integridad["verificada"]:
                            try:
                                await esperar_terminar(
                                    asyncio.to_thread(_verificar_y_registrar_integridad_sync, "post-excepción"),
                                    descripcion="verificar_integridad_proveedores_excluidos",
                                )
                            except Exception:  # noqa: BLE001 — no enmascarar la excepción original
                                logger.exception(
                                    "No se pudo completar la verificación post-corrida de proveedores excluidos",
                                    extra={"pipeline_stage": 8, "tx_id": journal_tx},
                                )
                            finally:
                                incidente_usvfs = estado_integridad["incidente"]
                            err_pers = estado_integridad["error_persistencia"]
                            if err_pers is not None and not isinstance(sys.exc_info()[1], asyncio.CancelledError):
                                etapa_registrada = True
                                raise GrassCacheSafetyError(
                                    "usvfs_incidente_integridad",
                                    "HOLD de seguridad USVFS activo en memoria: se detectó alteración en "
                                    f"'{incidente_usvfs['mod_afectado'] if incidente_usvfs else 'proveedor excluido'}' "
                                    f"y falló la persistencia en disco ({err_pers}).",
                                ) from err_pers
                    finally:
                        if reserva is not None and reserva.ok:
                            sin_verificar = self._terminalidad_no_verificada(run_result)
                            if runner is not None and runner.terminalidad_integral is not True:
                                sin_verificar = sin_verificar or "ausencia_integral_no_demostrada"
                            limpieza = runner.neutralizacion if runner is not None else None
                            flag_residual = (
                                limpieza is not None and (not limpieza.borrado or limpieza.alternativo_residual)
                            ) or (
                                run_result is not None
                                and (run_result.flag_residual or run_result.flag_alternativo_residual)
                            )
                            if lo_tx.io_indeterminada:
                                sin_verificar = sin_verificar or "io_indeterminada"
                            if sin_verificar is not None:
                                if run_result is not None and run_result.success:
                                    error_msg = f"Terminalidad integral sin demostrar ({sin_verificar})."
                                teardown_failures = [
                                    "teardown del clon/mod OMITIDO: terminalidad del juego NO demostrada "
                                    f"({sin_verificar}); se conservan el perfil temporal y su configuración"
                                ]
                            elif clone_iniciado and not clone_creado:
                                teardown_failures = [
                                    "teardown del clon OMITIDO: esta ejecución no pudo acreditar la propiedad del clon"
                                ]
                            elif flag_residual:
                                teardown_failures = ["Se conservan el perfil y el fence porque quedó un flag residual."]
                            else:
                                try:
                                    await _exigir_reserva()
                                    if clone_creado:
                                        teardown_failures = await lo_tx.drenar_mutacion(self._teardown_best_effort())
                                    if not teardown_failures:
                                        await _exigir_reserva()
                                        await lo_tx.retirar_fence(lambda: _retirar_fence_propio(estado, scope, run_id))
                                        await _exigir_leases()
                                        lo_tx.acreditar_cierre()
                                except (LockError, FenceAdquisicionError) as exc:
                                    error_msg = f"Se perdió la exclusión del ritual: {exc}"
                                    teardown_failures.append(f"fence conservado: {exc}")
        except LockAcquisitionError as exc:
            # Sin lock no somos dueños de NINGÚN estado: ni Fase B ni teardown.
            return self._error(f"No se pudo tomar el lock del ritual de grass: {exc}", inicio)
        except Exception as exc:  # noqa: BLE001 — GrassProfileError y afines → contrato
            # SOP §5 regla 5: el stage index es la señal primaria de debugging (una sola emisión por incidente).
            if not etapa_registrada:
                logger.warning(
                    "Stage 8 (No Grass In Objects): el ritual de grass falló",
                    exc_info=True,
                    # ``None`` sólo si la falla ocurrió antes de abrir la transacción.
                    extra={"pipeline_stage": 8, "tx_id": journal_tx},
                )
            error_msg = str(exc)
        except (asyncio.CancelledError, KeyboardInterrupt, SystemExit):
            # Estos tres NO heredan de Exception (CancelledError deriva directo
            # de BaseException en 3.8+), así que sin este handler el cierre del
            # journal de más abajo se saltearía y la TX quedaría PENDING hasta el
            # sweep de 24 h. Se enumeran EXPLÍCITAMENTE (no `except BaseException`
            # desnudo, prohibido por coding_conventions §3) para no interceptar
            # excepciones interpreter-level inesperadas como GeneratorExit o
            # BaseExceptionGroup. Cierre best-effort ANTES de propagar (§1.3).
            if lo_tx.reserva_liberada:
                await self._journal_close(journal_tx, exito=False)
            else:
                await self._journalizar_teardown_incompleto(
                    journal_tx, ["Reserva load-order pendiente tras interrupción"]
                )
            await _publicar_interrupcion()
            raise

        # Un fallo posterior al runner (p.ej. lease perdido al liberar el lock)
        # invalida el éxito: la exclusividad no estuvo garantizada, así que el
        # journal NO se commitea aunque run_result diga success (Codex #291).
        # Una limpieza incompleta invalida el éxito: dejar el flag en disco pone
        # al juego del usuario en modo precache, y borrarlo sin archivar su
        # progreso se lleva la única evidencia de reanudación. Las dos cosas
        # viajan por la misma vía (resultado + marca en el journal).
        limpieza_incompleta = run_result is not None and (
            run_result.flag_residual or run_result.progreso_perdido or run_result.flag_alternativo_residual
        )
        exito = (
            error_msg is None
            and run_result is not None
            and run_result.success
            and not limpieza_incompleta
            and incidente_usvfs is None
        )
        if incidente_usvfs is not None:
            teardown_failures = [
                *teardown_failures,
                f"incidente de integridad USVFS en '{incidente_usvfs['mod_afectado']}': {incidente_usvfs['detalle']}",
            ]
        if run_result is not None and run_result.flag_residual:
            teardown_failures = [
                *teardown_failures,
                f"{_PRECACHE_FLAG} residual: " + ("; ".join(run_result.limpieza_errores) or "causa desconocida"),
            ]
        if run_result is not None and run_result.progreso_perdido:
            teardown_failures = [
                *teardown_failures,
                "progreso no archivado: " + ("; ".join(run_result.limpieza_errores) or "causa desconocida"),
            ]
        if run_result is not None and run_result.flag_alternativo_residual:
            # El alternativo no es nuestro y no se borra, pero mientras exista NGIO
            # puede abrirlo como flag de progreso: la limpieza no está completa.
            teardown_failures = [
                *teardown_failures,
                "flag alternativo residual: " + ("; ".join(run_result.limpieza_errores) or "causa desconocida"),
            ]
        # H6: la certificación del runner es sobre lo que OBSERVÓ. Si la operación quedó invalidada
        # (lease perdido, teardown a medias, error posterior), el resultado, el journal y el evento
        # no pueden publicar una certificación válida. El resultado se compone ANTES del cierre para
        # que las tres superficies digan lo mismo.
        resultado = self._componer_resultado(run_result, error_msg, inicio)
        if isinstance(resultado.get("evidencia"), dict):
            resultado["evidencia"] = {**resultado["evidencia"], "exito_operacional": exito}
        resultado["success"] = exito
        resultado["reserva_load_order_pendiente"] = not lo_tx.reserva_liberada
        resultado["io_load_order_indeterminada"] = lo_tx.io_indeterminada
        if run_result is not None and run_result.certificado and (not exito or teardown_failures):
            razon_inv = (
                "integridad_proveedor_excluido_violada"
                if incidente_usvfs is not None
                else ("limpieza_incompleta" if limpieza_incompleta or teardown_failures else "operacion_invalidada")
            )
            self._invalidar_certificacion(
                resultado,
                razon_inv,
                tx_id=journal_tx,
            )
        if incidente_usvfs is not None:
            resultado["incidente_seguridad_usvfs"] = incidente_usvfs
            if error_msg is None:
                nota_pers = (
                    f" Fallo al persistir HOLD en disco ({incidente_usvfs['hold_persistencia_error']}); "
                    "cerrojo fail-closed activo en memoria."
                    if incidente_usvfs.get("hold_en_memoria")
                    else ""
                )
                resultado["message"] = (
                    f"HOLD de seguridad USVFS: se detectó alteración en '{incidente_usvfs['mod_afectado']}' "
                    f"({incidente_usvfs['detalle']}).{nota_pers} {incidente_usvfs['remediacion']}"
                )
        if limpieza_incompleta and error_msg is None:
            resultado["message"] = "El ritual terminó, pero la limpieza del flag quedó incompleta: " + "; ".join(
                teardown_failures
            )
        if teardown_failures:
            # El cache en overwrite/Grass está OK, pero el clon/mod no se
            # limpiaron: el operador debe borrarlos a mano o el próximo run
            # fallará con "el clon ya existe" (fail-closed de create_clone_profile).
            resultado["teardown_failures"] = teardown_failures
        resultado["certificado_de_publicacion"] = None
        try:
            # U-09: la constancia del cleanup a medias va ANTES del cierre, para
            # que la entrada quede dentro de la TX que se está por commitear. Va
            # DENTRO del try: una cancelación acá tampoco puede dejar la TX
            # pendiente (antes escapaba sin ningún intento de cierre).
            await self._journalizar_teardown_incompleto(journal_tx, teardown_failures)
            # H6: se journaliza el veredicto RECONCILIADO, no el del runner.
            await self._journalizar_veredicto(journal_tx, resultado)
            if lo_tx.reserva_liberada:
                await self._journal_close(journal_tx, exito=exito)
        except (asyncio.CancelledError, KeyboardInterrupt, SystemExit):
            # Auditoría hostil (V-1): este cierre corre DESPUÉS de soltar los
            # locks, fuera del except de cancelación de arriba — sin este
            # reintento, una cancelación exacta durante el commit dejaría la
            # TX sin ningún intento de cierre.
            if lo_tx.reserva_liberada:
                await self._journal_rollback_si_sigue_pendiente(journal_tx)
            await _publicar_interrupcion()
            raise
        # PR-K (D-K1): el certificado de publicación se escribe SÓLO si la corrida quedó certificada
        # después de reconciliar (H6) y sin residuos. Va después de soltar los locks: si otra corrida
        # cambia overwrite/Grass en el medio, ``publicar`` lo detecta (verifica contra el manifiesto
        # bajo sus propios locks) y falla cerrado.
        if resultado.get("certificado") is True and exito and not teardown_failures:
            if captura is None:
                resultado["certificado_de_publicacion_error"] = captura_error or "sin manifiesto capturado"
            else:
                try:
                    ruta_cert = await esperar_terminar(
                        asyncio.to_thread(
                            functools.partial(
                                escribir_certificado,
                                mods_dir=pm.mods_dir,
                                perfil=pm.source_profile,
                                run_id=run_id,
                                manifiesto=captura,
                            )
                        ),
                        descripcion="escribir_certificado_grass",
                    )
                    resultado["certificado_de_publicacion"] = str(ruta_cert)
                except (CertificadoGrassError, OSError, ValueError) as exc:
                    resultado["certificado_de_publicacion_error"] = str(exc)
                except (asyncio.CancelledError, KeyboardInterrupt, SystemExit):
                    # Review CodeRabbit #1209: todo ``started`` tiene su evento terminal. El journal ya se
                    # cerró arriba, así que acá sólo se publica la interrupción antes de propagar.
                    await _publicar_interrupcion()
                    raise
            if resultado.get("certificado_de_publicacion_error"):
                logger.warning(
                    "Grass Cache: no se pudo dejar el certificado de publicación (la caché quedó generada, "
                    "pero no se podrá publicar hasta regenerar): %s",
                    resultado["certificado_de_publicacion_error"],
                )
        if iniciado:
            await esperar_terminar(
                self._publish(
                    "pipeline.grass_cache.completed",
                    {
                        "success": resultado["success"],
                        "outcome": resultado.get("outcome"),
                        "duration_seconds": resultado["duration_seconds"],
                        "verdict": resultado.get("verdict"),
                        "certificado": resultado.get("certificado"),
                        "alcance_certificado": resultado.get("alcance_certificado"),
                        "reserva_load_order_pendiente": resultado["reserva_load_order_pendiente"],
                        "io_load_order_indeterminada": resultado["io_load_order_indeterminada"],
                    },
                ),
                descripcion="publicar_cierre_grass",
            )
        return resultado

    # ------------------------------------------------------------------
    # Internos
    # ------------------------------------------------------------------

    async def _stage_guard(self, *, force: bool, perfil: pathlib.Path) -> str | None:
        """Guard Stage 5→8: evidencia LOOT de misma TX + frescura del perfil.

        ``force_stage_guard`` queda ESTRICTAMENTE INERTE (P0-C): se conserva el
        campo por compatibilidad de payload, pero jamás saltea el guard. Se
        registra el intento de bypass y se evalúa igual que al gemelo 5→6.
        """
        if force:
            logger.warning(
                "force_stage_guard=True ignorado: el bypass del guard Stage 5→8 está DESHABILITADO "
                "(P0-C); se evalúa la evidencia de LOOT igual que sin el flag.",
                extra={"pipeline_stage": 8, "tx_id": None},
            )
        if self._journal is None:
            return registrar_denegacion(
                logger,
                codigo="Guard Stage 5→8",
                estado=StageReadinessState.MISSING,
                detalle="Stage 5 (LOOT) no consta como completado: sin journal no puede verificarse el sort",
                accion=ACCION_POR_ETAPA[5],
                pipeline_stage=8,
                prefijo_log="Guard Stage 5→8 rechazó el precache de grass",
            )
        try:
            # Resolver igual que LOOT brokered (``mutation_targets`` journaliza
            # resueltos): paridad con el guard gemelo 5→6 (C-10 del PR #1169).
            perfil = perfil.resolve()
        except Exception:  # noqa: BLE001 — sin raíz confiable no hay evidencia que valga
            return registrar_denegacion(
                logger,
                codigo="Guard Stage 5→8",
                estado=StageReadinessState.MISSING,
                detalle="no se pudo resolver el perfil activo para comprobar el sort de LOOT",
                accion=ACCION_POR_ETAPA[5],
                pipeline_stage=8,
                prefijo_log="Guard Stage 5→8 rechazó el precache de grass",
            )
        try:
            veredicto = await evaluar_guard_etapa5(
                journal=self._journal,
                agent_id=self.LOOT_AGENT_ID,
                raiz=perfil,
                perfil=perfil,
            )
        except Exception as exc:  # noqa: BLE001 — fallo de journal nunca libera la etapa
            logger.warning("No se pudo consultar el journal para el guard Stage 5→8: %s", exc)
            veredicto = VeredictoEtapa5(StageReadinessState.MISSING, "no se pudo consultar el journal de LOOT")
        if veredicto.estado is StageReadinessState.COMMITTED_FRESH:
            return None
        if veredicto.estado is StageReadinessState.MISSING:
            # Código canónico que parsers y tests consultan: un informe legado
            # (o sin evidencia LOOT) es MISSING, no un verde.
            veredicto = VeredictoEtapa5(
                StageReadinessState.MISSING,
                f"Stage 5 (LOOT) no consta como completado: {veredicto.detalle}",
                veredicto.tx_id,
            )
        return registrar_denegacion(
            logger,
            codigo="Guard Stage 5→8",
            estado=veredicto.estado,
            detalle=veredicto.detalle,
            accion=ACCION_POR_ETAPA[5],
            pipeline_stage=8,
            tx_id=veredicto.tx_id,
            prefijo_log="Guard Stage 5→8 rechazó el precache de grass",
        )

    def _build_runner_config(self, params: GenerateGrassCacheParams, pm: GrassProfileManager) -> GrassCacheConfig:
        game_path = self._require(self._game_path, "game_path (dir de SkyrimSE.exe — SKYRIM_PATH)")
        grass_dir = self._require(self._overwrite_grass_dir, "overwrite_grass_dir (<mo2>/overwrite/Grass)")
        overrides: dict[str, Any] = {}
        if params.max_runtime_s is not None:
            overrides["max_runtime_s"] = params.max_runtime_s
        if params.max_restarts is not None:
            overrides["max_restarts"] = params.max_restarts
        if params.stall_threshold is not None:
            overrides["stall_threshold"] = params.stall_threshold
        try:
            return GrassCacheConfig(
                game_path=game_path,
                overwrite_grass_dir=grass_dir,
                profile=pm.clone_profile,
                mode=params.mode,
                rebuild_approval=params.rebuild_approval,
                backup_root=self._raiz_de_estado(),
                ack_usvfs_no_verificado=params.ack_usvfs_no_verificado,
                # `profile` es el CLON (constante, para lanzar); la evidencia de
                # progreso se ata al perfil de ORIGEN para que dos perfiles de la
                # misma instalación no se presten progreso.
                progress_profile=pm.source_profile,
                vfs_config_mod=pm.config_mod_path.name if self._vfs_broker is not None else None,
                # P1 (F-12/C1): los worldspaces pedidos son parte de la identidad de la corrida y
                # requisito de certificación (un worldspace pedido sin artefactos no certifica).
                worldspaces=tuple(params.worldspaces),
                **overrides,
            )
        except ValueError as exc:
            raise GrassCacheServiceError(f"Configuración del runner inválida: {exc}") from exc

    @property
    def tiene_vfs_broker(self) -> bool:
        """Indica si el servicio está cableado con un VFS Broker (consulta de solo lectura)."""
        return self._vfs_broker is not None

    @staticmethod
    def _raiz_de_estado() -> pathlib.Path:
        """Raíz durable del estado del ritual: respaldo + progreso archivado.

        En ``SystemPaths.runtime_state_dir()`` (per usuario, estable entre runs)
        por el mismo motivo que el resto de las etapas: una raíz relativa al
        ``cwd`` haría que el respaldo de un ``rebuild`` quedara en un lugar
        distinto según desde dónde se lanzó el ritual.
        """
        return SystemPaths.runtime_state_dir() / "grass_cache"

    def _make_progress_publisher(self) -> Callable[[GrassCacheProgress], Any]:
        """Callback runner→bus (el runner es agnóstico del bus — D3)."""

        async def _publicar(progreso: GrassCacheProgress) -> None:
            await self._publish("pipeline.grass_cache.progress", dataclasses.asdict(progreso))

        return _publicar

    async def _teardown_best_effort(self, *, incluir_config_mod: bool = True) -> list[str]:
        """Teardown de Fase D (o solo del clon en Fase A); devuelve los paths que no se pudieron limpiar.

        Nunca lanza (el teardown jamás enmascara el resultado del ritual), pero
        tampoco traga en silencio: la lista de fallos vuelve al caller para
        exponerla en el resultado (análisis hostil §1.6).
        """
        if self._profile_manager is None:
            return []
        try:
            if incluir_config_mod:
                fallidos = await self._profile_manager.teardown()
            else:
                fallidos = await self._profile_manager.teardown(incluir_config_mod=False)
        except Exception:  # noqa: BLE001 — el teardown jamás enmascara el resultado
            logger.warning("El teardown del ritual de grass lanzó (limpiar a mano el clon/mod)", exc_info=True)
            return ["<el teardown lanzó una excepción inesperada — revisar logs>"]
        return [str(p) for p in fallidos]

    async def _journal_close(self, journal_tx: int | None, *, exito: bool) -> None:
        if self._journal is None or journal_tx is None:
            return
        try:
            if exito:
                await self._journal.commit_transaction(journal_tx)
            else:
                await self._journal.mark_transaction_rolled_back(journal_tx)
        except Exception:  # noqa: BLE001 — cierre best-effort: nunca enmascara el resultado del ritual
            # Auditoría hostil (A-1): antes se tragaba en silencio total; un
            # fallo de BD acá desincroniza el journal sin dejar rastro.
            logger.warning(
                "No se pudo cerrar la transacción del journal de grass (tx=%s, exito=%s)",
                journal_tx,
                exito,
                exc_info=True,
            )

    async def _journalizar_teardown_incompleto(self, journal_tx: int | None, fallos: list[str]) -> None:
        """Registra en el journal que el teardown dejó residuos en disco (U-09).

        El caso que motivó el ítem es el ritual que termina con el cache bien
        generado (y preservado en ``overwrite/Grass``) pero con el clon de perfil
        o el mod de config sin borrar: eso solo viajaba en el dict de retorno, así
        que el journal commiteaba un éxito limpio y el audit trail afirmaba que el
        FS había quedado consistente.

        Degradar la TX a ``ROLLED_BACK`` NO es la respuesta — mentiría sobre un
        cache que sí existe y contradiría el ``success=True`` del resultado. Como
        ``transactions`` solo admite ``pending``/``committed``/``rolled_back``, ese
        estado mixto se expresa con una operación **fallida dentro de la TX
        commiteada**, marcada con :data:`TEARDOWN_INCOMPLETE_KIND`.

        **Se registra sea cual sea el desenlace del ritual, no solo en éxito.** El
        marcador afirma "estos paths quedaron sin limpiar", no "el producto está
        OK": los residuos son igual de reales cuando el run falló, y ahí el dato
        es aún más útil para el operador. Condicionarlo a ``exito`` reabriría la
        divergencia que este ítem cierra, porque ``result["teardown_failures"]``
        tampoco se condiciona: el journal quedaría afirmando menos que el dict de
        retorno sobre el mismo run.

        Best-effort, igual que :meth:`_journal_close`: el journal nunca enmascara
        el resultado del ritual. La metadata estructurada va en
        ``begin_operation`` porque ``fail_operation`` solo persiste ``$.error``.
        """
        if self._journal is None or journal_tx is None or not fallos:
            return
        try:
            entry_id = await self._journal.begin_operation(
                agent_id=self.AGENT_ID,
                operation_type=OperationType.FILE_DELETE,  # lo que falló es borrar el clon/mod
                target_path=fallos[0],
                transaction_id=journal_tx,
                metadata={"kind": TEARDOWN_INCOMPLETE_KIND, "paths": list(fallos)},
            )
            await self._journal.fail_operation(entry_id, error="; ".join(fallos))
        except Exception:  # noqa: BLE001 — best-effort: perder la anotación no puede tumbar el run
            logger.warning(
                "No se pudo journalizar el teardown incompleto del ritual de grass (tx=%s, fallos=%s)",
                journal_tx,
                fallos,
                exc_info=True,
            )

    @staticmethod
    def _terminalidad_no_verificada(run_result: GrassCacheRunResult | None) -> str | None:
        """Terminalidad observada cuando NO permite afirmar que el juego terminó (H2/H5)."""
        if run_result is None:
            return None
        evidencia = run_result.evidencia or {}
        terminalidad = evidencia.get("terminalidad") if isinstance(evidencia, dict) else None
        # Sólo los estados explícitamente no verificables bloquean el teardown; cualquier otro
        # valor (incluido el de un doble de test sin evidencia) no lo bloquea.
        return str(terminalidad) if terminalidad in ("vivo", "indeterminado") else None

    async def _journalizar_veredicto(self, journal_tx: int | None, resultado: dict[str, Any] | None) -> None:
        """Registra el VEREDICTO ya reconciliado dentro de la TX (P1 / H6).

        Una TX commiteada puede afirmar «el ritual produjo un caché» y a la vez «ese caché NO se
        pudo certificar». ``transactions`` no tiene metadata, así que el estado mixto se expresa con
        una operación —el mismo mecanismo que U-09—: ``complete_operation`` cuando certifica y
        ``fail_operation`` con las razones cuando no. La metadata **no** lleva ``files_touched``:
        sembrar evidencia de artefactos falsearía el oráculo de recovery.

        **El veredicto que se registra es el final, no el del runner**: si la operación perdió la
        exclusividad o el teardown quedó a medias, la certificación ya fue degradada antes de llegar
        acá y el journal no puede afirmar lo contrario.

        Best-effort, como el resto del cierre: el journal nunca enmascara el resultado del ritual.
        """
        if self._journal is None or journal_tx is None or resultado is None:
            return
        if "verdict" not in resultado:
            return
        evidencia = resultado.get("evidencia") or {}
        worldspaces = evidencia.get("worldspaces_solicitados") if isinstance(evidencia, dict) else None
        razones = list(resultado.get("verdict_razones") or ())
        metadata: dict[str, Any] = {
            "kind": GRASS_VERDICT_KIND,
            "verdict": resultado.get("verdict"),
            "certificado": bool(resultado.get("certificado")),
            "razones": razones,
            "alcance_certificado": resultado.get("alcance_certificado"),
            "mode": resultado.get("mode"),
            "worldspaces": list(worldspaces) if isinstance(worldspaces, list) else [],
        }
        try:
            entry_id = await self._journal.begin_operation(
                agent_id=self.AGENT_ID,
                # No hay un OperationType «verificar»: el veredicto describe la MUTACIÓN del caché
                # que esta corrida produjo (o no produjo). El discriminador real es `kind`.
                operation_type=OperationType.FILE_MODIFY,
                target_path=str(evidencia.get("overwrite_grass_dir") if isinstance(evidencia, dict) else None)
                or "overwrite/Grass",
                transaction_id=journal_tx,
                metadata=metadata,
            )
            if metadata["certificado"]:
                await self._journal.complete_operation(entry_id)
            else:
                detalle = "; ".join(razones) or "sin evidencia suficiente"
                await self._journal.fail_operation(entry_id, error=f"caché no certificado: {detalle}")
        except Exception:  # noqa: BLE001 — best-effort: perder el veredicto no puede tumbar el run
            logger.warning(
                "No se pudo journalizar el veredicto del ritual de grass (tx=%s, verdict=%s)",
                journal_tx,
                metadata["verdict"],
                exc_info=True,
                extra={"pipeline_stage": 8, "tx_id": journal_tx},
            )

    @staticmethod
    def _invalidar_certificacion(resultado: dict[str, Any], razon: str, *, tx_id: int | None = None) -> None:
        """Degrada la certificación del resultado cuando la OPERACIÓN quedó invalidada (H6).

        La evidencia observada no se falsea: se marca la certificación como no válida, se deja la
        razón y se alinea el ``evidencia`` serializado para que ninguna superficie lea lo anterior.
        """
        veredicto = VeredictoCache(
            verdict=resultado.get("verdict", "unknown"),
            certificado=bool(resultado.get("certificado")),
            exito_operacional=bool(resultado.get("success")),
            razones=tuple(resultado.get("verdict_razones") or ()),
            alcance_certificado=resultado.get("alcance_certificado", "ninguno"),
            trabajo_de_la_corrida="demostrado",
            integridad_observable="no_evaluada",
        )
        final = invalidar_certificacion(veredicto, razon=razon)
        resultado["verdict"] = final.verdict
        resultado["certificado"] = final.certificado
        resultado["verdict_razones"] = list(final.razones)
        resultado["alcance_certificado"] = final.alcance_certificado
        evidencia = resultado.get("evidencia")
        if isinstance(evidencia, dict):
            evidencia["verdict"] = final.verdict
            evidencia["certificado"] = final.certificado
            evidencia["verdict_razones"] = list(final.razones)
            evidencia["alcance_certificado"] = final.alcance_certificado
            # B5: el eje anidado no puede seguir afirmando éxito operacional cuando el `success`
            # final es False por invalidación de la operación.
            evidencia["exito_operacional"] = bool(resultado["success"])
        logger.warning(
            "Certificación invalidada por la operación (%s): %s → %s",
            razon,
            veredicto.verdict,
            final.verdict,
            extra={"pipeline_stage": 8, "tx_id": tx_id},
        )

    async def _journal_rollback_si_sigue_pendiente(self, journal_tx: int | None) -> None:
        """Reintento de cierre tras una cancelación en la ventana post-lock.

        ``mark_transaction_rolled_back`` no valida el estado (mismo gap que
        ``loot_service.py`` resolvió con un flag local — review Codex #249);
        acá no alcanza un flag local porque la cancelación puede llegar
        DESPUÉS de que el UPDATE de ``commit_transaction`` ya corrió en la
        BD, aunque el `await` de Python la reciba como interrumpida (Codex
        #317, review de este mismo PR). Rollback ciego sobre una TX ya
        COMMITTED corrompería el audit trail de un ritual exitoso. Se
        confirma el estado real antes de decidir.
        """
        if self._journal is None or journal_tx is None:
            return
        try:
            tx = await self._journal.get_transaction(journal_tx)
        except Exception:  # noqa: BLE001 — best-effort: no relanzar por sobre la cancelación real
            logger.warning(
                "No se pudo confirmar el estado del journal de grass tras la cancelación (tx=%s)",
                journal_tx,
                exc_info=True,
            )
            return
        if tx is not None and tx.status is not TransactionStatus.PENDING:
            # Ya COMMITTED (o ROLLED_BACK) por otra vía: no sobre-escribir.
            return
        await self._journal_close(journal_tx, exito=False)

    def _componer_resultado(
        self, run_result: GrassCacheRunResult | None, error_msg: str | None, inicio: float
    ) -> dict[str, Any]:
        duracion = time.monotonic() - inicio
        if run_result is None:
            return self._error(error_msg or "El ritual de grass no llegó a ejecutar el runner.", inicio)
        return {
            "success": run_result.success and error_msg is None,
            "message": run_result.message if error_msg is None else error_msg,
            "outcome": run_result.outcome,
            "crash_count": run_result.crash_count,
            "cgid_count": run_result.cgid_count,
            "cache_size_mb": run_result.cache_size_mb,
            "elapsed_s": run_result.elapsed_s,
            "cancelled": run_result.cancelled,
            "stalled": run_result.stalled,
            "mode": run_result.mode,
            "backup_dir": run_result.backup_dir,
            "flag_residual": run_result.flag_residual,
            "progreso_perdido": run_result.progreso_perdido,
            "flag_alternativo_residual": run_result.flag_alternativo_residual,
            "limpieza_errores": list(run_result.limpieza_errores),
            # P1: el veredicto viaja SIEMPRE. `success` no es certificación (D1 del propietario):
            # un consumidor que necesite una generación certificada mira `certificado`/`verdict`/
            # `alcance_certificado`, no `success`.
            "verdict": run_result.verdict,
            "certificado": run_result.certificado,
            "verdict_razones": list(run_result.verdict_razones),
            "alcance_certificado": run_result.alcance_certificado,
            "evidencia": run_result.evidencia,
            "duration_seconds": duracion,
        }

    async def _publish(self, topic: str, payload: dict[str, Any]) -> None:
        if self._event_bus is None:
            return
        try:
            from sky_claw.app.core.event_bus import Event

            await self._event_bus.publish(Event(topic=topic, payload=payload, source=self.AGENT_ID))
        except Exception:  # noqa: BLE001 — un bus roto no corta el ritual
            logger.warning("No se pudo publicar %s al bus", topic, exc_info=True)

    @staticmethod
    def _error(mensaje: str, inicio: float) -> dict[str, Any]:
        return {"success": False, "message": mensaje, "duration_seconds": time.monotonic() - inicio}

    @staticmethod
    def _require(valor: Any, nombre: str) -> Any:
        if valor is None:
            raise GrassCacheServiceError(f"Dependencia no configurada: {nombre}.")
        return valor


__all__ = [
    "GRASS_CACHE_RESOURCE_ID",
    "GenerateGrassCacheParams",
    "GrassCacheService",
    "GrassCacheServiceError",
    "GrassRuntimeDeps",
]
