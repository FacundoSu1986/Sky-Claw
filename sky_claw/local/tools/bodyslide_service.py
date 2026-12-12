"""Servicio compartido de BodySlide (PR 2a).

Propiedad del mecanismo: *toda superficie que lanza BodySlide pasa por el MISMO
servicio*, y por lo tanto por el mismo lock, la misma validación del grupo, el
mismo move-aside y el mismo puente fallo→rollback. Hoy la única superficie viva
es la tool del agente (``run_bodyslide_batch``); la GUI de PR 4 tiene que
construir este servicio y no una copia de la orquestación — el defecto dominante
del repo es arreglar un hermano y dejar al otro (AGENTS.md). Ancla:
``tests/test_bodyslide_servicio.py`` (censo AST de superficies).

PR 2a mueve el código que vivía inline en ``run_bodyslide_batch`` SIN cambiar el
comportamiento: mismo orden, mismos mensajes, mismo dict de salida. Lo nuevo es
el estado tipado (:class:`EstadoBodySlide`) en :class:`ResultadoDelServicio`;
desde PR 3c la tool del agente lo agrega como ``estado_contrato`` (D-F), aparte de ``success``/``message``.

**Publicación (2d-2c-2b, detrás de la barrera).** Con ``_CONTENCION_BODYSLIDE_VERIFICADA``
alta, la corrida publica al mod de salida (brief D10): precondición del mod → staging nuevo
(D2) retenido (D9) → runner sobre el staging → revalidación → armado en ``mod_nuevo`` → journal
``PUBLISHING_ASIDE`` → fence de lease → move-aside externo (C2) → rename → verificación →
``PUBLISHED``. Propiedad: *el mod de salida solo cambia por un rename journaleado de un árbol que
se verificó completo*; cualquier otro desenlace lo deja como estaba o en manos del journal, que
resuelve el arranque. Con la barrera baja, el camino legacy no cambia. Ancla:
``tests/test_bodyslide_servicio_publicacion.py`` (desenlaces enumerados).

Diseño: ``docs/design/specs/2026-11-23-bodyslide-pr2-concepts-brief.md`` §13.3 y §13.7.
"""

from __future__ import annotations

import asyncio
import contextlib
import enum
import functools
import json
import logging
import os
import pathlib
import secrets
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from sky_claw.app.db.rollback_veto import mark_unknown_terminality
from sky_claw.app.security.sanitize import sanitize_for_prompt
from sky_claw.local.tools.output_targets import BODYSLIDE_MESHES_RESOURCE_ID

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from sky_claw.local.tools.bodyslide_catalogo import Catalogo, SalidasDeGrupo
    from sky_claw.local.tools.bodyslide_copia import CopiaFija
    from sky_claw.local.tools.bodyslide_headless import ManifiestoArtefactos
    from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal
    from sky_claw.local.tools.bodyslide_salida import ManifiestoDePropiedad
    from sky_claw.local.tools.bodyslide_seleccion import PlanDeSeleccion
    from sky_claw.local.tools.bodyslide_sugerencia import EleccionDePreset, ModDeCuerpo

logger = logging.getLogger("SkyClaw.BodySlideService")

#: Barrera productiva de la ejecución brokered de BodySlide (brief §13.2 C5).
#: En PR 2a no hay backend brokered que habilitar; la barrera existe para que el
#: backend de 2c nazca detrás de ella. Sólo el PR de activación —con 2a–2d
#: mergeados, PR 3 (catálogo/preset/manifiesto certificados), el rig real con
#: preregistro y la firma del propietario— puede ponerla en ``True``. Ancla:
#: ``test_nadie_reasigna_la_barrera_productiva``.
_CONTENCION_BODYSLIDE_VERIFICADA = False


def construccion_con_preset_habilitada() -> bool:
    """``True`` solo con la barrera alta: el único camino que construye con el preset elegido (``-p`` verificado).

    La única lectura de la barrera para las superficies (GUI y agente LLM): con ella baja, la corrida no
    puede honrar un preset explícito, así que ninguna superficie ofrece construir; solo guardar la elección.
    """
    return bool(_CONTENCION_BODYSLIDE_VERIFICADA)


class EstadoBodySlide(enum.StrEnum):
    """Vocabulario CERRADO de estados de una corrida de BodySlide.

    Congelado por igualdad literal en ``tests/test_bodyslide_servicio.py``.
    Los éxitos son :data:`ESTADOS_DE_EXITO`: ``SUCCESS`` en el camino legacy (barrera baja) y
    ``PUBLISHED`` cuando se publica (barrera alta).
    """

    # Contrato y runner de PR 1 (``bodyslide_headless`` / ``bodyslide_runner``).
    SUCCESS = "SUCCESS"
    FAILURE = "FAILURE"
    EVIDENCE_INCOMPLETE = "EVIDENCE_INCOMPLETE"
    CAPABILITY_UNKNOWN = "CAPABILITY_UNKNOWN"
    CONFIG_PRECONDITION_FAILED = "CONFIG_PRECONDITION_FAILED"
    ARGS_INVALID = "ARGS_INVALID"
    STAGING_UNDETERMINED = "STAGING_UNDETERMINED"
    STAGING_UNVERIFIABLE = "STAGING_UNVERIFIABLE"
    # Precondiciones y desenlaces de la superficie (PR 2a).
    RUNNER_NOT_CONFIGURED = "RUNNER_NOT_CONFIGURED"
    PROTECTION_MISSING = "PROTECTION_MISSING"
    LOCK_UNAVAILABLE = "LOCK_UNAVAILABLE"
    EXECUTION_ERROR = "EXECUTION_ERROR"
    RESULT_WITHOUT_STATE = "RESULT_WITHOUT_STATE"
    # Reservados para 2b–2d (brief §6.4). Ningún camino los emite en 2a.
    PRECONDITION_FAILED = "PRECONDITION_FAILED"
    CONFIG_IO_HUNG = "CONFIG_IO_HUNG"
    WRITE_OUTSIDE_STAGING = "WRITE_OUTSIDE_STAGING"
    STAGING_TAMPERED = "STAGING_TAMPERED"
    CONCURRENT_MODIFICATION = "CONCURRENT_MODIFICATION"
    TIMEOUT = "TIMEOUT"
    CANCELLED = "CANCELLED"
    HOLD_TERMINALITY_UNKNOWN = "HOLD_TERMINALITY_UNKNOWN"
    HOLD_LEASE_LOST = "HOLD_LEASE_LOST"
    RESTORE_FAILED = "RESTORE_FAILED"
    OUTPUT_MOD_NOT_READY = "OUTPUT_MOD_NOT_READY"
    OUTPUT_MOD_NOT_OWNED = "OUTPUT_MOD_NOT_OWNED"
    CONFLICT_BETWEEN_GROUPS = "CONFLICT_BETWEEN_GROUPS"
    PUBLISH_ROLLED_BACK = "PUBLISH_ROLLED_BACK"
    PUBLISH_ROLLBACK_PENDING = "PUBLISH_ROLLBACK_PENDING"
    PUBLISHED = "PUBLISHED"
    # PR 3b-1: catálogo antes del spawn (D-E) y veto de sombra sobre los obligatorios (D-B).
    #: Dos outfits del grupo escriben la misma malla: la corrida no se lanza (HOLD).
    CONFLICT_IN_GROUP = "CONFLICT_IN_GROUP"
    #: Publicado, pero un mod de mayor prioridad tapa una ruta obligatoria. No es éxito; no se revierte.
    PUBLISHED_SHADOWED = "PUBLISHED_SHADOWED"
    #: Publicado, pero el chequeo de sombra no pudo correr: la falta de evidencia no aprueba (HOLD).
    HOLD_SHADOW_UNVERIFIED = "HOLD_SHADOW_UNVERIFIED"


#: Estados de 2c-2/2d: existen en el vocabulario para que el contrato no cambie de
#: forma en cada PR, pero un :class:`ResultadoDelServicio` no puede llevarlos todavía
#: y un runner que los reporte no se acepta. PR 2c-1 liberó los cuatro que el runner
#: emite con el journal: PRECONDITION_FAILED, CONFIG_IO_HUNG, CONCURRENT_MODIFICATION y
#: RESTORE_FAILED. PR 2c-2b liberó HOLD_TERMINALITY_UNKNOWN: lo emite el runner cuando el
#: lanzador no puede probar que el proceso terminó.
#: PR 2d-2c-2b liberó los ocho que emite la publicación: STAGING_TAMPERED, HOLD_LEASE_LOST,
#: OUTPUT_MOD_NOT_READY, OUTPUT_MOD_NOT_OWNED, CONFLICT_BETWEEN_GROUPS, PUBLISH_ROLLED_BACK,
#: PUBLISH_ROLLBACK_PENDING y PUBLISHED.
ESTADOS_RESERVADOS: frozenset[EstadoBodySlide] = frozenset(
    {
        EstadoBodySlide.WRITE_OUTSIDE_STAGING,
        EstadoBodySlide.TIMEOUT,
        EstadoBodySlide.CANCELLED,
    }
)

#: Estados que solo emite la publicación del servicio. Un runner que los reporte no se acepta
#: (``RESULT_WITHOUT_STATE``): no puede declarar que publicó ni que el mod no estaba listo.
ESTADOS_DE_LA_PUBLICACION: frozenset[EstadoBodySlide] = frozenset(
    {
        EstadoBodySlide.STAGING_TAMPERED,
        EstadoBodySlide.HOLD_LEASE_LOST,
        EstadoBodySlide.OUTPUT_MOD_NOT_READY,
        EstadoBodySlide.OUTPUT_MOD_NOT_OWNED,
        EstadoBodySlide.CONFLICT_BETWEEN_GROUPS,
        EstadoBodySlide.PUBLISH_ROLLED_BACK,
        EstadoBodySlide.PUBLISH_ROLLBACK_PENDING,
        EstadoBodySlide.PUBLISHED,
        EstadoBodySlide.CONFLICT_IN_GROUP,
        EstadoBodySlide.PUBLISHED_SHADOWED,
        EstadoBodySlide.HOLD_SHADOW_UNVERIFIED,
    }
)

#: Los únicos estados con ``success=True``. ``SUCCESS`` es el éxito del camino legacy (barrera
#: baja); con la barrera alta el único éxito es ``PUBLISHED`` (brief §6.4).
ESTADOS_DE_EXITO: frozenset[EstadoBodySlide] = frozenset({EstadoBodySlide.SUCCESS, EstadoBodySlide.PUBLISHED})


@dataclass(frozen=True, slots=True)
class ResultadoDelServicio:
    """Desenlace tipado de :meth:`BodySlidePipelineService.ejecutar`.

    ``payload`` es EXACTAMENTE el dict que la tool del agente serializaba antes de
    PR 2a (contrato ``success``/``message`` de AGENTS.md, salvo la rama legacy
    ``{"error": ...}`` de runner ausente / protección faltante, que se conserva).
    Invariante: ``success`` es verdadero si y sólo si ``estado`` está en
    :data:`ESTADOS_DE_EXITO`; cualquier otra combinación falla cerrada al construir.
    """

    estado: EstadoBodySlide
    payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.estado in ESTADOS_RESERVADOS:
            raise ValueError(f"estado reservado: {self.estado}")
        exito_del_payload = self.payload.get("success") is True
        if exito_del_payload != (self.estado in ESTADOS_DE_EXITO):
            raise ValueError(f"resultado incoherente: estado={self.estado} success={self.payload.get('success')!r}")

    @property
    def success(self) -> bool:
        return self.estado in ESTADOS_DE_EXITO

    @property
    def message(self) -> str:
        mensaje = self.payload.get("message", self.payload.get("error", ""))
        return mensaje if isinstance(mensaje, str) else ""


class _ConfigDelRunner(Protocol):
    game_path: pathlib.Path | None
    bodyslide_exe: pathlib.Path


class RunnerDeBodySlide(Protocol):
    """Lo que el servicio usa de ``BodySlideRunner`` (inyectado, no importado:
    el censo de importadores del runner está congelado en
    ``test_animation_tool_consolidation``)."""

    config: _ConfigDelRunner

    async def run_batch(
        self,
        group: str,
        output_path: str,
        *,
        preset: str | None = ...,
        preset_verified: bool = ...,
        build_morphs: bool = ...,
        staging: Any = ...,
        manifest: Any = ...,
        project_path: pathlib.Path | None = ...,
        seleccion: Any = ...,
    ) -> Any: ...


class _BodySlideRunFallidoError(Exception):
    """Interno (U-04): un resultado con ``success=False`` se convierte en excepción
    DENTRO del lock para disparar el rollback real de la salida.

    Mismo patrón que ``pandora_service._RunFallidoError``: tanto
    ``SnapshotTransactionLock`` como ``DirectoryRollback`` sólo restauran en la
    rama de excepción de su ``__aexit__``; un resultado ``success=False`` sale
    "limpio" del ``async with`` si no se puentea, y el backup se descartaría con
    el parcial fallido pisando la salida previa.

    Carga el resultado completo para que el ``except`` arme el MISMO dict de
    salida que el camino no excepcional.
    """

    def __init__(self, result: Any) -> None:
        self.result = result
        super().__init__(getattr(result, "stderr", "") or getattr(result, "stdout", "") or "BodySlide run failed")


def _entradas_del_staging(raiz: pathlib.Path) -> list[str]:
    """Nombres de la raíz del staging de BodySlide; raíz ausente ⇒ ninguno (cierre #1003)."""
    try:
        return [entrada.name for entrada in os.scandir(raiz)]
    except FileNotFoundError:
        return []


def _dict_de_resultado(result: Any) -> dict[str, Any]:
    """Dict de salida compartido por el camino exitoso y el de ``_BodySlideRunFallidoError``.

    Contrato ``success``/``message`` (AGENTS.md, mismo patrón que
    ``pandora_service._dict_de_resultado``): ``message`` canónico vacío en
    éxito, detalle de fallo si no (CodeRabbit, PR #430), saneado con
    ``sanitize_for_prompt`` como ``stdout``/``stderr``.
    """
    # ``message`` del runner primero: para un binario ``/SUBSYSTEM:Windows``
    # ``stdout``/``stderr`` son SIEMPRE vacíos, así que derivar el detalle sólo de
    # ellos producía ``success=False`` con ``message=""``. Se exige ``str`` para
    # que un doble de test que no fije el atributo no filtre un repr de mock al LLM.
    mensaje_del_runner = getattr(result, "message", "")
    if not isinstance(mensaje_del_runner, str):
        mensaje_del_runner = ""
    detalle_fallo = mensaje_del_runner or result.stderr or result.stdout or ""
    return {
        "success": result.success,
        "message": "" if result.success else sanitize_for_prompt(detalle_fallo),
        "return_code": result.return_code,
        "stdout": sanitize_for_prompt(result.stdout) if result.stdout else "",
        "stderr": sanitize_for_prompt(result.stderr) if result.stderr else "",
        "duration_seconds": result.duration_seconds,
    }


def _estado_del_resultado(result: Any) -> EstadoBodySlide:
    """Estado tipado de un resultado del runner.

    ``success is True`` ⇒ ``SUCCESS`` (el dict del agente dice éxito y el tipo no
    puede contradecirlo). En fallo se toma el ``estado`` del runner sólo si
    pertenece al vocabulario, no es ``SUCCESS`` y no es reservado; cualquier otra
    cosa es ``RESULT_WITHOUT_STATE`` (fail-closed, nunca éxito).
    """
    if getattr(result, "success", False) is True:
        return EstadoBodySlide.SUCCESS
    crudo = getattr(result, "estado", None)
    if isinstance(crudo, str):
        try:
            estado = EstadoBodySlide(crudo)
        except ValueError:
            return EstadoBodySlide.RESULT_WITHOUT_STATE
        if estado not in ESTADOS_DE_EXITO | ESTADOS_RESERVADOS | ESTADOS_DE_LA_PUBLICACION:
            return estado
    return EstadoBodySlide.RESULT_WITHOUT_STATE


def _fallo(estado: EstadoBodySlide, detalle: str) -> ResultadoDelServicio:
    return ResultadoDelServicio(estado=estado, payload={"success": False, "message": detalle, "error": detalle})


class _LeasePerdidaError(Exception):
    """La lease se perdió dentro del commit: sale por excepción para que el veto conserve el backup."""


@dataclass(frozen=True, slots=True)
class DestinoDePublicacion:
    """Lo que la publicación necesita de la instancia MO2 (2d-2c-2b). Inyectado, nunca del LLM.

    Attributes:
        mods_dir: ``<instancia>/mods``; el mod de salida y el staging cuelgan de acá.
        modlist: ``modlist.txt`` del perfil: el mod de salida tiene que estar habilitado.
        data_root: raíz de datos de MO2 (``overwrite``), para el informe ``published_shadowed``.
        almacen: almacén de journals (el mismo de la recuperación del arranque).
        maquina: identidad de la máquina; sin ella no se journalea, así que no se publica.
    """

    mods_dir: pathlib.Path
    modlist: pathlib.Path
    data_root: pathlib.Path
    almacen: AlmacenDeJournal
    maquina: str | None


def identidad_de_maquina() -> str | None:
    """Identidad de la máquina para el journal (indirección para que los tests la fijen)."""
    from sky_claw.local.tools.bodyslide_journal import identidad_de_maquina as _identidad

    return _identidad()


def destino_de_instancia(*, mods_dir: pathlib.Path, data_root: pathlib.Path, perfil: str) -> DestinoDePublicacion:
    """El destino de la publicación para una instancia MO2 (2d-2c-2c). Bloqueante: llamar en un hilo.

    Sale de la instancia que el registry ya resolvió, nunca de argumentos del LLM. El almacén es
    el mismo que recorre la recuperación del arranque (``AlmacenDeJournal()``); sin identidad de
    máquina el servicio falla cerrado antes del lock.
    """
    from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal

    return DestinoDePublicacion(
        mods_dir=mods_dir,
        modlist=data_root / "profiles" / perfil / "modlist.txt",
        data_root=data_root,
        almacen=AlmacenDeJournal(),
        maquina=identidad_de_maquina(),
    )


def _descartar_staging(corrida: pathlib.Path) -> None:
    """Borra la carpeta de la corrida sin seguir enlaces. Best-effort: un residuo no cambia el desenlace."""
    from sky_claw.app.security.links import rmtree_link_aware

    try:
        rmtree_link_aware(corrida, limpiar_readonly=True)
    except OSError:
        logger.warning("BodySlide: no se pudo descartar el staging '%s'", corrida, exc_info=True)


def _informe_de_sombra(
    destino: DestinoDePublicacion, manifiesto: ManifiestoDePropiedad, grupo: str
) -> tuple[list[dict[str, str]] | None, str | None]:
    """Archivos publicados del grupo que otro mod de mayor prioridad tapa (solo lectura, D10).

    Nunca deshace una publicación ya verificada: devuelve ``(sombras, None)`` o ``(None, error)``.
    Quién decide si eso es éxito es :func:`_desenlace_de_sombra` (veto sobre los obligatorios).
    """
    from sky_claw.local.mo2.ganadores import GanadoresError, indexar_ganadores
    from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, read_enabled_mods
    from sky_claw.local.tools.bodyslide_salida import NOMBRE_DEL_MOD_DE_SALIDA

    try:
        ganadores = indexar_ganadores(
            mods_dir=destino.mods_dir,
            data_root=destino.data_root,
            enabled=read_enabled_mods(destino.modlist),
            prefijo="meshes",
        )
        sombras: list[dict[str, str]] = []
        for ruta in sorted(manifiesto.grupos[grupo].archivos):
            ganador = ganadores.ganador(ruta)
            if ganador is None:
                # Ningún mod habilitado la provee (p. ej. la salida se deshabilitó después de la
                # admisión): no es una sombra, pero tampoco se ve. ``ganador`` vacío lo marca.
                sombras.append({"ruta": ruta, "ganador": ""})
            elif ganador.capa != NOMBRE_DEL_MOD_DE_SALIDA:
                sombras.append({"ruta": ruta, "ganador": ganador.capa})
    except (GanadoresError, VfsAttestationError, OSError, ValueError) as exc:
        return None, sanitize_for_prompt(str(exc))
    except Exception as exc:  # noqa: BLE001 — paso posterior a una publicación verificada y cerrada
        # Un error no declarado del índice (un bug, no E/S) no puede convertirse en EXECUTION_ERROR:
        # el mod ya está publicado y el journal cerrado (review PR-Agent #1066). Con obligatorios es
        # HOLD_SHADOW_UNVERIFIED, igual que un fallo de E/S.
        logger.warning("BodySlide: el informe published_shadowed falló de forma inesperada", exc_info=True)
        return None, sanitize_for_prompt(str(exc))
    return sombras, None


def _desenlace_de_sombra(
    obligatorios: frozenset[str], sombras: list[dict[str, str]] | None, error: str | None
) -> tuple[EstadoBodySlide, str]:
    """Veto de sombra (PR 3b-1, D-B): ``PUBLISHED`` solo si ninguna ruta obligatoria quedó tapada.

    Una ruta sin ganador (``ganador == ""``) cuenta igual que una tapada: no se ve.
    Con obligatorios y un chequeo que no pudo correr ⇒ ``HOLD_SHADOW_UNVERIFIED``: la falta de
    evidencia no aprueba. Decisión del propietario: el mod queda publicado y el mensaje lo dice.
    Las rutas se comparan por la clave ``lower()`` de ``ganadores``.
    """
    if not obligatorios:
        return EstadoBodySlide.PUBLISHED, ""
    if sombras is None:
        return (
            EstadoBodySlide.HOLD_SHADOW_UNVERIFIED,
            f"El mod quedó publicado, pero no se pudo verificar que sus mallas obligatorias se vean: {error}",
        )
    claves = {ruta.lower() for ruta in obligatorios}
    tapadas = [s for s in sombras if s["ruta"].lower() in claves]
    if not tapadas:
        return EstadoBodySlide.PUBLISHED, ""
    detalle = "; ".join(
        f"'{s['ruta']}' la tapa '{s['ganador']}'"
        if s["ganador"]
        else f"'{s['ruta']}' no la provee ningún mod habilitado"
        for s in tapadas[:10]
    )
    return (
        EstadoBodySlide.PUBLISHED_SHADOWED,
        f"El mod quedó publicado, pero hay mallas obligatorias que no se ven: {detalle}",
    )


#: Nombre de la copia fija dentro de la carpeta de la corrida (hermana de ``out``).
_NOMBRE_DE_LA_COPIA = "proyecto"


def _indexar_catalogo(destino: DestinoDePublicacion) -> Any:
    """La vista de MO2 bajo ``CalienteTools/BodySlide`` (catálogo y ``ShapeData``)."""
    from sky_claw.local.mo2.ganadores import indexar_ganadores
    from sky_claw.local.mo2.vfs_attestation import read_enabled_mods
    from sky_claw.local.tools.bodyslide_catalogo import RAIZ_VIRTUAL_DE_BODYSLIDE

    return indexar_ganadores(
        mods_dir=destino.mods_dir,
        data_root=destino.data_root,
        enabled=read_enabled_mods(destino.modlist),
        prefijo=RAIZ_VIRTUAL_DE_BODYSLIDE,
    )


def _catalogo_para_leer(destino: DestinoDePublicacion) -> Catalogo:
    """El catálogo de la vista del perfil, con el MISMO índice que la corrida (``_indexar_catalogo``). Bloqueante.

    Raises:
        PresetsNoLegiblesError: el catálogo o la vista del perfil no se pudieron leer.
    """
    from sky_claw.local.mo2.ganadores import GanadoresError
    from sky_claw.local.mo2.vfs_attestation import VfsAttestationError
    from sky_claw.local.tools.bodyslide_catalogo import CatalogoError, construir_catalogo
    from sky_claw.local.tools.bodyslide_sugerencia import PresetsNoLegiblesError

    try:
        return construir_catalogo(_indexar_catalogo(destino))
    except CatalogoError as exc:
        raise PresetsNoLegiblesError(
            sanitize_for_prompt(f"catálogo de BodySlide inválido ({exc.codigo}): {exc.mensaje}")
        ) from exc
    except (GanadoresError, VfsAttestationError, OSError) as exc:
        raise PresetsNoLegiblesError(sanitize_for_prompt(f"no se pudo leer la vista del perfil de MO2: {exc}")) from exc


def salidas_vigentes_de_grupo(destino: DestinoDePublicacion, grupo: str) -> SalidasDeGrupo:
    """D-N7: las salidas del grupo sobre la vista vigente del perfil (la "copia actual" del brief).

    Mismo índice que la corrida (``_indexar_catalogo``). Bloqueante: quien la llama en async lo
    hace en un hilo. Falla cerrado: sin catálogo legible o sin grupo no hay membresía que afirmar
    y el guardado del ganador se rechaza.

    Raises:
        PresetsNoLegiblesError: no se pudo leer la vista del perfil.
        CatalogoError: el grupo no existe o no tiene outfits.
    """
    return _catalogo_para_leer(destino).salidas_de_grupo(grupo)


def _leer_grupos(destino: DestinoDePublicacion) -> tuple[str, ...]:
    """PR 4b2b: los grupos del catálogo que la corrida aceptaría con ``-g``. Bloqueante.

    Mismo criterio que D-J para los presets: un grupo con un nombre que el runner rechaza no se ofrece.
    """
    from sky_claw.local.tools.bodyslide_headless import HeadlessContractError, validar_nombre_de_grupo

    aceptados: list[str] = []
    for nombre in _catalogo_para_leer(destino).grupos():
        try:
            validar_nombre_de_grupo(nombre)
        except HeadlessContractError:
            continue
        aceptados.append(nombre)
    return tuple(aceptados)


def _leer_presets_verificados(destino: DestinoDePublicacion, grupo: str) -> tuple[str, ...]:
    """D-J (PR 4b1): los presets del perfil que la corrida aceptaría con ``-p`` para *grupo*. Bloqueante.

    Mismo índice y mismo catálogo que la corrida (``_indexar_catalogo``), más el contrato de nombres del
    runner: un preset único con un nombre que ``-p`` rechaza no se ofrece.
    """
    from sky_claw.local.tools.bodyslide_headless import HeadlessContractError, validar_nombre_de_preset

    catalogo = _catalogo_para_leer(destino)
    aceptados: list[str] = []
    for nombre in catalogo.presets_verificados(grupo):
        try:
            validar_nombre_de_preset(nombre)
        except HeadlessContractError:
            continue
        aceptados.append(nombre)
    return tuple(aceptados)


def _leer_mods_de_cuerpo(destino: DestinoDePublicacion) -> frozenset[ModDeCuerpo]:
    """D-K (PR 4b1): los mods de cuerpo activos en el perfil. Bloqueante.

    Es solo una fuente de sugerencia: si la vista no se puede leer, no hay sugerencia (conjunto vacío).
    """
    from sky_claw.local.mo2.ganadores import GanadoresError, indexar_ganadores
    from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, read_enabled_mods
    from sky_claw.local.tools.bodyslide_sugerencia import PREFIJO_DE_PLUGINS_SKSE, detectar_mods_de_cuerpo

    try:
        ganadores = indexar_ganadores(
            mods_dir=destino.mods_dir,
            data_root=destino.data_root,
            enabled=read_enabled_mods(destino.modlist),
            prefijo=PREFIJO_DE_PLUGINS_SKSE,
        )
    except (GanadoresError, VfsAttestationError, OSError) as exc:
        logger.warning("No se pudieron detectar mods de cuerpo en el perfil (%s): sin sugerencia D-K", exc)
        return frozenset()
    return detectar_mods_de_cuerpo(ganadores)


def _preparar_catalogo(
    destino: DestinoDePublicacion,
    grupo: str,
    corrida: pathlib.Path,
    preset: str | None,
    ganadores_del_grupo: Mapping[str, str] | None = None,
) -> tuple[ManifiestoArtefactos, CopiaFija, bool, PlanDeSeleccion] | ResultadoDelServicio:
    """Copia fija del catálogo y lo que ``-g grupo`` tiene que escribir según ESA copia (PR 3b-2a).

    BodySlide leerá la copia como ``ProjectPath`` (D-D): el catálogo, las rutas del manifiesto y la
    procedencia salen de lo que se copió, no de la vista viva. Devuelve un
    :class:`ResultadoDelServicio` de fallo, sin lanzar nada, si el índice, la copia o el catálogo
    fallan, si dos outfits del grupo escriben la misma malla (D-E) o si el preset pedido no está
    verificado en la copia (D-C).

    PR 3b-2b: este es el ÚNICO productor de ``ManifiestoArtefactos(verificado=True)`` y de
    ``preset_verified=True`` (D-G, censo en ``tests/test_bodyslide_certificacion_censo.py``). El
    manifiesto queda certificado con la procedencia de la copia, y el tercer elemento dice si hay
    un preset verificado para pasar con ``-p``.

    4c-1c (D-N4/D-N6): los choques del grupo se resuelven con ``ganadores_del_grupo`` (lo que el
    operador guardó, ``{clave.lower(): outfit}``). Sin ganador ⇒ ``CONFLICT_IN_GROUP``; con un
    ganador que ya no escribe esa clave ⇒ ``PRECONDITION_FAILED``. Las mallas del manifiesto son
    las del plan (solo outfits que no perdieron) y el manifiesto declara los mismos ganadores.
    """
    from sky_claw.local.mo2.ganadores import GanadoresError
    from sky_claw.local.mo2.vfs_attestation import VfsAttestationError
    from sky_claw.local.tools.bodyslide_catalogo import CatalogoError
    from sky_claw.local.tools.bodyslide_copia import CopiaError, tomar_copia_fija
    from sky_claw.local.tools.bodyslide_headless import HeadlessContractError, ManifiestoArtefactos
    from sky_claw.local.tools.bodyslide_seleccion import (
        MOTIVO_GANADOR_INVALIDO,
        RechazoDeSeleccion,
        resolver_plan_de_seleccion,
    )

    try:
        copia = tomar_copia_fija(_indexar_catalogo(destino), corrida / _NOMBRE_DE_LA_COPIA, grupo)
        salidas = copia.catalogo.salidas_de_grupo(grupo)
    except CatalogoError as exc:
        return _fallo(
            EstadoBodySlide.PRECONDITION_FAILED,
            sanitize_for_prompt(f"BodySlide no se lanzó: catálogo inválido ({exc.codigo}): {exc.mensaje}"),
        )
    except CopiaError as exc:
        return _fallo(
            EstadoBodySlide.PRECONDITION_FAILED,
            sanitize_for_prompt(f"BodySlide no se lanzó: no se pudo copiar el catálogo: {exc}"),
        )
    except (GanadoresError, VfsAttestationError, OSError, ValueError) as exc:
        return _fallo(
            EstadoBodySlide.PRECONDITION_FAILED,
            sanitize_for_prompt(f"BodySlide no se lanzó: no se pudo indexar el catálogo del perfil: {exc}"),
        )
    # D-C sobre la copia: un preset que BodySlide no encontraría, repetido o de otro grupo cambiaría
    # en silencio las mallas construidas. No se degrada a "sin preset": se falla antes del spawn.
    preset_verified = preset is not None and copia.catalogo.preset_verificado(preset, grupo)
    if preset is not None and not preset_verified:
        return _fallo(
            EstadoBodySlide.PRECONDITION_FAILED,
            sanitize_for_prompt(
                f"BodySlide no se lanzó: el preset {preset!r} no está verificado para el grupo '{grupo}' "
                "(tiene que existir una sola vez en SliderPresets y declarar el grupo)."
            ),
        )
    plan = resolver_plan_de_seleccion(salidas, ganadores_del_grupo or {})
    if isinstance(plan, RechazoDeSeleccion):
        # D-N4: el operador elige por CLAVE, así que cada mensaje la nombra junto a sus candidatos.
        if plan.motivo == MOTIVO_GANADOR_INVALIDO:
            detalle = "; ".join(
                f"'{clave}' la escriben {', '.join(outfits)}"
                for clave, outfits in [p for p in plan.pendientes if p[0] in plan.invalidos][:10]
            )
            return _fallo(
                EstadoBodySlide.PRECONDITION_FAILED,
                sanitize_for_prompt(
                    f"BodySlide no se lanzó ({MOTIVO_GANADOR_INVALIDO}): en el grupo '{grupo}' el ganador "
                    f"guardado ya no escribe la salida; hay que volver a elegirlo: {detalle}."
                ),
            )
        detalle = "; ".join(
            f"'{salida}' la escriben {', '.join(outfits)}"
            for salida, outfits in (plan.sin_clave_comun or plan.pendientes)[:10]
        )
        return _fallo(
            EstadoBodySlide.CONFLICT_IN_GROUP,
            sanitize_for_prompt(
                f"BodySlide no se lanzó: outfits del grupo '{grupo}' escriben la misma malla: {detalle}"
            ),
        )
    try:
        esperado = ManifiestoArtefactos(
            nif_requeridos=len(plan.nif),
            nif_rutas=frozenset(plan.nif),
            verificado=True,
            procedencia=copia.catalogo.procedencia,
            ganadores=tuple(sorted(plan.ganadores.items())),
        )
    except HeadlessContractError as exc:
        return _fallo(
            EstadoBodySlide.PRECONDITION_FAILED,
            sanitize_for_prompt(f"BodySlide no se lanzó: el catálogo declara una salida inválida: {exc}"),
        )
    return esperado, copia, preset_verified, plan


# El mensaje viaja dos veces (``message`` y ``error``) y el router corta todo tool result en 4000
# caracteres: sin este tope, un conflicto con rutas largas perdía ``estado_contrato`` y el JSON entero.
# Se mide ya serializado (review CodeRabbit #1101): una comilla o un carácter de control ocupan 2 o 6.
_MAXIMO_DETALLE_DE_CONFLICTO = 1400
# ASCII a propósito: el NFKC de ``sanitize_for_prompt`` convierte «…» en «...» y crecería tras el tope.
_ELIPSIS = "..."


def _acotar_serializado(texto: str, maximo: int) -> str:
    """El prefijo más largo de ``texto`` cuyo JSON (peor caso, ``ensure_ascii``) ocupa ``<= maximo``."""
    if len(json.dumps(texto)) - 2 <= maximo:
        return texto
    disponible = maximo - len(_ELIPSIS)
    corte = 0
    for caracter in texto:
        costo = len(json.dumps(caracter)) - 2
        if costo > disponible:
            break
        disponible -= costo
        corte += 1
    return texto[:corte] + _ELIPSIS


def _outfits_de_la_ruta(autores: Mapping[str, tuple[str, ...]], ruta: str) -> tuple[str, ...]:
    """Los outfits que escriben ``ruta``. Un ``.tri`` se atribuye por sus mallas hermanas.

    El catálogo no predice ``.tri``, pero BodySlide lo escribe junto a ``<salida>.nif`` (sin pesos) o a
    ``<salida>_0/_1.nif`` (con pesos): dos outfits pueden chocar solo en el ``.tri`` con mallas distintas.
    """
    clave = ruta.lower()
    if clave in autores:
        return autores[clave]
    if not clave.endswith(".tri"):
        return ()
    base = clave[: -len(".tri")]
    vistos: dict[str, None] = {}
    for malla in (f"{base}.nif", f"{base}_0.nif", f"{base}_1.nif"):
        vistos.update(dict.fromkeys(autores.get(malla, ())))
    return tuple(vistos)


def _detalle_del_conflicto(mensaje: str, choques: tuple[tuple[str, str], ...], catalogo: Catalogo, grupo: str) -> str:
    """Agrega al ``CONFLICT_BETWEEN_GROUPS`` qué outfits chocan (PR 3c, D-E), desde la copia certificada.

    El lado del otro grupo solo se nombra si la copia lo puede afirmar: un grupo que ya no está en el
    catálogo (o que no se puede resolver) queda «fuera del catálogo»; uno presente cuya ruta no se puede
    atribuir queda «sin atribución». Nunca con outfits inventados. El total se acota al presupuesto.
    """
    from sky_claw.local.tools.bodyslide_catalogo import CatalogoError

    def _autores(de_grupo: str) -> Mapping[str, tuple[str, ...]] | None:
        try:
            return catalogo.salidas_de_grupo(de_grupo).autores
        except CatalogoError:
            return None

    propios = _autores(grupo) or {}
    ajenos: dict[str, Mapping[str, tuple[str, ...]] | None] = {}
    partes = []
    for ruta, otro in choques[:10]:
        if otro not in ajenos:
            ajenos[otro] = _autores(otro)
        de_aca = ", ".join(_outfits_de_la_ruta(propios, ruta)) or "?"
        del_otro = ajenos[otro]
        if del_otro is None:
            de_alla = "fuera del catálogo"
        else:
            de_alla = ", ".join(_outfits_de_la_ruta(del_otro, ruta)) or "sin atribución"
        partes.append(f"'{ruta}': {grupo} [{de_aca}] contra {otro} [{de_alla}]")
    completo = f"{mensaje}. Outfits que chocan: " + "; ".join(partes) if partes else mensaje
    # Sanear ANTES de acotar y una sola vez (review #1101): el NFKC de sanitize_for_prompt expande (U+FDFA
    # son 18 caracteres) y el saneado no es idempotente, así que el llamador entrega este texto tal cual.
    return _acotar_serializado(sanitize_for_prompt(completo), _MAXIMO_DETALLE_DE_CONFLICTO)


def _aviso_de_tri(esperado: ManifiestoArtefactos, *, build_morphs: bool) -> str | None:
    """D-B: con ``-tri`` emitido y ningún ``.tri`` exigido, el informe lo declara no verificado.

    El veredicto lo deciden las mallas; el ``.tri`` solo entra como requisito cuando se puede afirmar
    que el set declara morfos, y el catálogo todavía no lo predice. Sin ``-tri`` no hay nada que avisar.
    """
    if not build_morphs or esperado.tri_requeridos > 0:
        return None
    return ".tri no verificado: se pidieron morfos (-tri), pero el catálogo no predice cuáles; el veredicto lo deciden las mallas."


def _catalogo_sin_cambios(destino: DestinoDePublicacion, procedencia: str) -> str | None:
    """Re-indexado TOCTOU (D-D): ``None`` si la vista final coincide con la copia; si no, el motivo.

    Un índice que no se puede armar tampoco aprueba: sin comparación no hay evidencia.
    """
    from sky_claw.local.mo2.ganadores import GanadoresError
    from sky_claw.local.mo2.vfs_attestation import VfsAttestationError
    from sky_claw.local.tools.bodyslide_catalogo import CatalogoError, construir_catalogo

    try:
        vigente = construir_catalogo(_indexar_catalogo(destino)).procedencia
    except CatalogoError as exc:
        return f"el catálogo cambió durante el build y ya no es válido ({exc.codigo}): {exc.mensaje}"
    except (GanadoresError, VfsAttestationError, OSError, ValueError) as exc:
        return f"no se pudo volver a indexar el catálogo después del build: {exc}"
    if vigente != procedencia:
        return "el catálogo cambió durante el build: lo que BodySlide leyó ya no es lo que ve el perfil"
    return None


class BodySlidePipelineService:
    """Orquestación transaccional de una corrida de BodySlide.

    Args:
        runner: ``BodySlideRunner`` (o ``None`` si no está configurado).
        lock_manager: gestor de locks distribuidos; sin él, falla cerrada.
        snapshot_manager: gestor de snapshots; sin él, falla cerrada.
        publicacion: destino de la publicación (2d-2c-2b). Solo se usa con la barrera
            ``_CONTENCION_BODYSLIDE_VERIFICADA`` alta; con la barrera alta y sin destino, falla cerrada.
        presets: lector BLOQUEANTE de los presets que eligió el operador, ``{grupo: preset}`` (PR 4a,
            D-H/D-I). Se llama en cada corrida, en un hilo, para ver lo que otra superficie haya
            guardado. Solo se usa con la barrera alta; sin lector, falla cerrada.
        ganadores: lector BLOQUEANTE de los ganadores guardados, ``{grupo: {clave: outfit}}``
            (4c-1c, D-N4). Sin lector no hay ganadores: un choque sigue siendo ``CONFLICT_IN_GROUP``.
    """

    def __init__(
        self,
        *,
        runner: RunnerDeBodySlide | None,
        lock_manager: Any | None,
        snapshot_manager: Any | None,
        publicacion: DestinoDePublicacion | None = None,
        presets: Callable[[], Mapping[str, str]] | None = None,
        ganadores: Callable[[], Mapping[str, Mapping[str, str]]] | None = None,
    ) -> None:
        self._runner = runner
        self._lock_manager = lock_manager
        self._snapshot_manager = snapshot_manager
        self._publicacion = publicacion
        self._presets = presets
        self._ganadores = ganadores

    async def ejecutar(self, *, group: str, preset: str | None, build_morphs: bool) -> ResultadoDelServicio:
        """Corre BodySlide para ``group`` bajo el lock ``bodyslide-meshes``.

        U-04: el destino físico es ``output_targets.bodyslide_output_target``, un
        subárbol propio POR GRUPO que Sky-Claw administra (la misma propiedad que
        habilita el move-aside de Pandora/DynDOLOD), nunca un path que mande el
        LLM. Sin lock manager o snapshot manager, la ejecución falla cerrada.
        """
        runner = self._runner
        if runner is None:
            return ResultadoDelServicio(
                estado=EstadoBodySlide.RUNNER_NOT_CONFIGURED,
                payload={
                    "error": (
                        "BodySlideRunner is not configured. Set bodyslide_exe in config or install it via setup_tools."
                    )
                },
            )

        missing_managers = [
            name
            for name, manager in (
                ("lock_manager", self._lock_manager),
                ("snapshot_manager", self._snapshot_manager),
            )
            if manager is None
        ]
        if missing_managers:
            return ResultadoDelServicio(
                estado=EstadoBodySlide.PROTECTION_MISSING,
                payload={"error": f"BodySlide requiere protección; faltan: {', '.join(missing_managers)}"},
            )
        lock_manager: Any = self._lock_manager
        snapshot_manager: Any = self._snapshot_manager

        # La barrera se lee en cada corrida (como ``resolve_bodyslide_lanzador``): una sola
        # barrera para toda la tool. Con ella baja, el camino legacy de abajo no cambia.
        if _CONTENCION_BODYSLIDE_VERIFICADA:
            if self._publicacion is None:
                return _fallo(
                    EstadoBodySlide.PROTECTION_MISSING,
                    "BodySlide con la barrera alta publica al mod de salida; falta el destino de publicación.",
                )
            resuelto = await self._resolver_preset(group, preset)
            if isinstance(resuelto, ResultadoDelServicio):
                return resuelto
            return await self._publicar(
                runner,
                self._publicacion,
                lock_manager=lock_manager,
                snapshot_manager=snapshot_manager,
                group=group,
                preset=resuelto,
                build_morphs=build_morphs,
            )

        # Imports diferidos, como en la tool original: los tests (y los dobles)
        # parchean ``sky_claw.app.db.locks.SnapshotTransactionLock`` en su módulo.
        from sky_claw.app.db.locks import LockAcquisitionError, SnapshotTransactionLock
        from sky_claw.local.tools._dir_rollback import DirectoryRollback
        from sky_claw.local.tools.bodyslide_headless import (
            HeadlessContractError,
            exigir_identidad_de_grupo_unica,
            validar_nombre_de_grupo,
        )
        from sky_claw.local.tools.output_targets import bodyslide_output_target

        game_path = getattr(getattr(runner, "config", None), "game_path", None)
        target = bodyslide_output_target(game=game_path, group=group)
        if target is None:
            return _fallo(
                EstadoBodySlide.STAGING_UNDETERMINED,
                "No se pudo resolver el destino administrado de BodySlide (game_path no configurado).",
            )

        try:
            async with contextlib.AsyncExitStack() as stack:
                tx = await stack.enter_async_context(
                    SnapshotTransactionLock(
                        lock_manager=lock_manager,
                        snapshot_manager=snapshot_manager,
                        resource_id=BODYSLIDE_MESHES_RESOURCE_ID,
                        agent_id="bodyslide-tool",
                        target_files=[],
                        metadata={"source": "bodyslide_batch", "group": group},
                    )
                )
                # U-04: move-aside DENTRO del lock (mismo orden que pandora_service) —
                # el AsyncExitStack cierra en orden LIFO, así que el restore corre
                # mientras todavía se tiene la exclusividad del lock. El veto de
                # lease (`not tx.lease_lost`) hace que el move-aside y el lock que
                # lo envuelve apliquen el MISMO criterio (review Codex #399).
                # Cierre #1003: identidad del grupo y reglas Win32 ANTES del
                # move-aside — en NTFS el rename de ``.../cbbe`` (o ``CBBE.``)
                # movería la carpeta ``CBBE``.
                try:
                    validar_nombre_de_grupo(group)
                    nombres = await asyncio.to_thread(_entradas_del_staging, target.parent)
                    exigir_identidad_de_grupo_unica(group, nombres)
                except (HeadlessContractError, OSError) as exc:
                    return _fallo(EstadoBodySlide.ARGS_INVALID, sanitize_for_prompt(f"BodySlide no se lanzó: {exc}"))
                await stack.enter_async_context(DirectoryRollback(target, should_rollback=lambda: not tx.lease_lost))
                result = await runner.run_batch(
                    group,
                    str(target),
                    preset=preset,
                    build_morphs=build_morphs,
                )
                if not result.success:
                    # U-04: el puente fallo→excepción. Sin esto, un fallo sale limpio
                    # del stack, DirectoryRollback DESCARTA el backup y el árbol
                    # parcial queda en disco.
                    fallo = _BodySlideRunFallidoError(result)
                    if getattr(result, "estado", None) == EstadoBodySlide.HOLD_TERMINALITY_UNKNOWN:
                        # Review Codex #1025: sin terminalidad probada BodySlide puede seguir
                        # escribiendo en el destino. El veto llega a DirectoryRollback y a
                        # SnapshotTransactionLock: ni se borra el parcial ni se descarta el backup.
                        mark_unknown_terminality(fallo)
                    raise fallo
        except LockAcquisitionError as exc:
            return _fallo(
                EstadoBodySlide.LOCK_UNAVAILABLE,
                sanitize_for_prompt(f"Could not acquire '{BODYSLIDE_MESHES_RESOURCE_ID}' lock: {exc}"),
            )
        except _BodySlideRunFallidoError as exc:
            return ResultadoDelServicio(
                estado=_estado_del_resultado(exc.result), payload=_dict_de_resultado(exc.result)
            )
        except Exception as exc:  # noqa: BLE001 — boundary de la tool: el contrato devuelve dict, nunca propaga
            # Mismo patrón que ``run_pandora``: una excepción inesperada puede
            # envolver salida cruda del runner.
            return _fallo(EstadoBodySlide.EXECUTION_ERROR, sanitize_for_prompt(str(exc)))

        return ResultadoDelServicio(estado=_estado_del_resultado(result), payload=_dict_de_resultado(result))

    async def _resolver_preset(self, group: str, preset: str | None) -> str | ResultadoDelServicio:
        """PR 4a (D-I): el preset de la corrida es el que eligió el operador para el grupo.

        Propiedad: *el preset efectivo es conocido solo si TODAS las superficies lo resuelven en el
        mismo lugar*: acá, antes de tomar el lock y sin mutar nada. Sin lector, con un lector que falla
        o sin elección guardada, BodySlide no se lanza (``PRECONDITION_FAILED``). Solo corre con la
        barrera alta: el camino legacy no cambia en 4a (brief §3, «Alcance de D-I»).
        """
        from sky_claw.local.tools.bodyslide_presets import resolver_preset

        if self._presets is None:
            return _fallo(
                EstadoBodySlide.PRECONDITION_FAILED,
                "BodySlide no se lanzó: no hay de dónde leer el preset que eligió el operador.",
            )
        try:
            guardados = await asyncio.to_thread(self._presets)
        except (OSError, ValueError) as exc:
            return _fallo(
                EstadoBodySlide.PRECONDITION_FAILED,
                sanitize_for_prompt(f"BodySlide no se lanzó: no se pudo leer el preset que eligió el operador: {exc}"),
            )
        resuelto = resolver_preset(guardados, group, preset)
        if resuelto.preset is None:
            return _fallo(EstadoBodySlide.PRECONDITION_FAILED, sanitize_for_prompt(resuelto.motivo))
        return resuelto.preset

    # ------------------------------------------------------------------
    # PR 4b1 (D-J, D-J2, D-K): lecturas para la vista de elección. Nunca escriben ni lanzan BodySlide.
    # ------------------------------------------------------------------

    def _destino_para_leer(self, grupo: str) -> DestinoDePublicacion:
        from sky_claw.local.tools.bodyslide_headless import HeadlessContractError, validar_nombre_de_grupo
        from sky_claw.local.tools.bodyslide_sugerencia import PresetsNoLegiblesError

        try:
            validar_nombre_de_grupo(grupo)
        except HeadlessContractError as exc:
            raise PresetsNoLegiblesError(sanitize_for_prompt(f"grupo de BodySlide inválido: {exc}")) from exc
        if self._publicacion is None:
            raise PresetsNoLegiblesError("no hay perfil de MO2 configurado de donde leer los presets de BodySlide")
        return self._publicacion

    async def grupos_disponibles(self) -> tuple[str, ...]:
        """PR 4b2b: los grupos que el operador puede elegir en la vista.

        Raises:
            PresetsNoLegiblesError: sin perfil configurado o catálogo ilegible.
        """
        from sky_claw.local.tools.bodyslide_sugerencia import PresetsNoLegiblesError

        if self._publicacion is None:
            raise PresetsNoLegiblesError("no hay perfil de MO2 configurado de donde leer los grupos de BodySlide")
        return await asyncio.to_thread(_leer_grupos, self._publicacion)

    async def presets_verificados(self, grupo: str) -> tuple[str, ...]:
        """D-J: los presets que el operador puede elegir para *grupo*.

        Raises:
            PresetsNoLegiblesError: grupo inválido, sin perfil configurado o catálogo ilegible.
        """
        destino = self._destino_para_leer(grupo)
        return await asyncio.to_thread(_leer_presets_verificados, destino, grupo)

    async def mods_de_cuerpo(self) -> frozenset[ModDeCuerpo]:
        """D-K: los mods de cuerpo activos en el perfil (vacío si no hay perfil o no se puede leer)."""
        if self._publicacion is None:
            return frozenset()
        return await asyncio.to_thread(_leer_mods_de_cuerpo, self._publicacion)

    async def eleccion_de_ganadores(self, grupo: str) -> dict[str, list[dict[str, object]]]:
        """D-N7: los choques de *grupo* para el selector de la GUI. Solo lectura.

        Raises:
            PresetsNoLegiblesError: grupo inválido, sin perfil configurado o vista ilegible.
            CatalogoError: el grupo no existe o sus salidas no se pueden afirmar.
            OSError, ValueError: no se pudieron leer los ganadores guardados.
        """
        from sky_claw.local.tools.bodyslide_seleccion import choques_para_elegir, resolver_plan_de_seleccion

        destino = self._destino_para_leer(grupo)
        salidas = await asyncio.to_thread(salidas_vigentes_de_grupo, destino, grupo)
        guardados: Mapping[str, str] = {}
        if self._ganadores is not None:
            guardados = (await asyncio.to_thread(self._ganadores)).get(grupo, {})
        return choques_para_elegir(salidas, guardados, resolver_plan_de_seleccion(salidas, guardados))

    async def eleccion_de_preset(self, grupo: str) -> EleccionDePreset:
        """Lo que la vista de elección necesita para *grupo*: la lista, lo guardado y la sugerencia.

        La lista y lo guardado son hechos: si no se pueden leer, se lanza. Las fuentes de sugerencia
        (el último preset de BodySlide y los mods de cuerpo) degradan a «sin sugerencia».

        Raises:
            PresetsNoLegiblesError: la lista o la elección guardada no se pudieron leer.
        """
        from sky_claw.local.tools.bodyslide_sugerencia import (
            EleccionDePreset,
            PresetsNoLegiblesError,
            leer_preset_seleccionado,
            sugerir_preset,
        )

        verificados = await self.presets_verificados(grupo)
        guardado: str | None = None
        if self._presets is not None:
            try:
                guardado = (await asyncio.to_thread(self._presets)).get(grupo)
            except (OSError, ValueError) as exc:
                raise PresetsNoLegiblesError(
                    sanitize_for_prompt(f"no se pudo leer el preset guardado del grupo: {exc}")
                ) from exc
        seleccionado: str | None = None
        exe = getattr(getattr(self._runner, "config", None), "bodyslide_exe", None)
        if isinstance(exe, pathlib.Path):
            seleccionado = await asyncio.to_thread(leer_preset_seleccionado, exe)
        sugerencia = sugerir_preset(
            verificados=verificados,
            guardado=guardado,
            seleccionado=seleccionado,
            mods_de_cuerpo=await self.mods_de_cuerpo(),
        )
        return EleccionDePreset(grupo=grupo, verificados=verificados, guardado=guardado, sugerencia=sugerencia)

    async def _publicar(
        self,
        runner: RunnerDeBodySlide,
        destino: DestinoDePublicacion,
        *,
        lock_manager: Any,
        snapshot_manager: Any,
        group: str,
        preset: str | None,
        build_morphs: bool,
    ) -> ResultadoDelServicio:
        """Corrida que publica al mod de salida (2d-2c-2b, brief D10 y §13.7).

        Propiedad: *el mod de salida solo cambia por un rename journaleado de un árbol que se
        verificó completo*. Todo ocurre bajo el lock ``bodyslide-meshes``, el mismo de la
        recuperación del arranque.
        """
        from sky_claw.app.db.locks import LockAcquisitionError, SnapshotTransactionLock

        if not destino.maquina:
            return _fallo(
                EstadoBodySlide.PRECONDITION_FAILED,
                "Sin identidad de máquina no se journalea la publicación: BodySlide no se lanzó.",
            )
        try:
            async with SnapshotTransactionLock(
                lock_manager=lock_manager,
                snapshot_manager=snapshot_manager,
                resource_id=BODYSLIDE_MESHES_RESOURCE_ID,
                agent_id="bodyslide-tool",
                target_files=[],
                metadata={"source": "bodyslide_publicacion", "group": group},
            ) as tx:
                return await self._publicar_bajo_el_lock(
                    runner, destino, tx, group=group, preset=preset, build_morphs=build_morphs
                )
        except LockAcquisitionError as exc:
            return _fallo(
                EstadoBodySlide.LOCK_UNAVAILABLE,
                sanitize_for_prompt(f"Could not acquire '{BODYSLIDE_MESHES_RESOURCE_ID}' lock: {exc}"),
            )
        except Exception as exc:  # noqa: BLE001 — boundary de la tool: el contrato devuelve dict, nunca propaga
            return _fallo(EstadoBodySlide.EXECUTION_ERROR, sanitize_for_prompt(str(exc)))

    async def _publicar_bajo_el_lock(
        self,
        runner: RunnerDeBodySlide,
        destino: DestinoDePublicacion,
        tx: Any,
        *,
        group: str,
        preset: str | None,
        build_morphs: bool,
    ) -> ResultadoDelServicio:
        from sky_claw.local.tools import bodyslide_salida as salida
        from sky_claw.local.tools.bodyslide_headless import (
            HeadlessContractError,
            emparejar_rutas,
            exigir_identidad_de_grupo_unica,
            validar_nombre_de_grupo,
        )
        from sky_claw.local.tools.bodyslide_publicacion import listar_publicaciones
        from sky_claw.local.tools.bodyslide_staging import (
            StagingAlteradoError,
            StagingNoAdmitidoError,
            crear_staging,
            retener_staging,
            revalidar_staging,
        )

        # 1. Precondiciones, sin mutar nada: grupo, mod de salida y ninguna publicación pendiente.
        try:
            validar_nombre_de_grupo(group)
            manifiesto = await asyncio.to_thread(salida.exigir_mod_de_salida, destino.mods_dir, destino.modlist)
            exigir_identidad_de_grupo_unica(group, manifiesto.grupos)
        except HeadlessContractError as exc:
            return _fallo(EstadoBodySlide.ARGS_INVALID, sanitize_for_prompt(f"BodySlide no se lanzó: {exc}"))
        except salida.ModDeSalidaNoListoError as exc:
            return _fallo(EstadoBodySlide.OUTPUT_MOD_NOT_READY, sanitize_for_prompt(str(exc)))
        except salida.ModDeSalidaAjenoError as exc:
            return _fallo(EstadoBodySlide.OUTPUT_MOD_NOT_OWNED, sanitize_for_prompt(str(exc)))
        if await asyncio.to_thread(listar_publicaciones, destino.almacen):
            return _fallo(
                EstadoBodySlide.PRECONDITION_FAILED,
                "Hay una publicación de BodySlide sin recuperar: la resuelve el arranque antes de otra corrida.",
            )
        # 2. Staging nuevo de la corrida (D2) y BodySlide sobre él, con los handles retenidos (D9).
        run_id = secrets.token_hex(16)
        try:
            staging = await asyncio.to_thread(crear_staging, destino.mods_dir, run_id)
        except StagingNoAdmitidoError as exc:
            return _fallo(EstadoBodySlide.PRECONDITION_FAILED, sanitize_for_prompt(str(exc)))
        mod = destino.mods_dir / salida.NOMBRE_DEL_MOD_DE_SALIDA
        mod_nuevo = staging.corrida / "mod_nuevo"
        # Antes del spawn nada escribe en el staging: un fallo acá lo descarta.
        conservar_staging = False
        try:
            # Catálogo (PR 3b-1) sobre la copia fija que BodySlide leerá (PR 3b-2a, D-D).
            # ``mutar_hasta_terminal`` y no ``to_thread``: la copia escribe en la carpeta de la corrida, y
            # cancelar un ``to_thread`` no detiene el hilo. El ``finally`` descarta el staging recién
            # cuando la copia terminó; si no, la recrearía después (review Codex #1092).
            from sky_claw.local.tools._dir_rollback import mutar_hasta_terminal

            ganadores_del_grupo: Mapping[str, str] = {}
            if self._ganadores is not None:
                try:
                    ganadores_del_grupo = (await asyncio.to_thread(self._ganadores)).get(group, {})
                except (OSError, ValueError) as exc:
                    return _fallo(
                        EstadoBodySlide.PRECONDITION_FAILED,
                        sanitize_for_prompt(
                            f"BodySlide no se lanzó: no se pudieron leer los ganadores guardados: {exc}"
                        ),
                    )
            preparado = await mutar_hasta_terminal(
                _preparar_catalogo, destino, group, staging.corrida, preset, ganadores_del_grupo
            )
            if isinstance(preparado, ResultadoDelServicio):
                return preparado
            esperado, copia, preset_verified, plan = preparado
            # Sin un resultado del runner, la terminalidad de BodySlide no está probada: el staging se
            # preserva (puede seguir escribiendo ahí). Solo un resultado con terminalidad probada lo libera.
            conservar_staging = True
            try:
                with retener_staging(staging):
                    result = await runner.run_batch(
                        group,
                        str(staging.salida),
                        preset=preset,
                        preset_verified=preset_verified,
                        build_morphs=build_morphs,
                        staging=staging,
                        manifest=esperado,
                        project_path=copia.raiz,
                        seleccion=plan,
                    )
                    terminalidad_desconocida = (
                        getattr(result, "estado", None) == EstadoBodySlide.HOLD_TERMINALITY_UNKNOWN
                    )
                    conservar_staging = terminalidad_desconocida
                    if not result.success:
                        return ResultadoDelServicio(
                            estado=_estado_del_resultado(result), payload=_dict_de_resultado(result)
                        )
                    if tx.lease_lost:
                        return _fallo(
                            EstadoBodySlide.HOLD_LEASE_LOST,
                            "Se perdió la lease de 'bodyslide-meshes' durante la corrida: no se publica.",
                        )
                    # D-D: la vista final tiene que ser la copia que BodySlide leyó; si no, no se publica.
                    cambio = await asyncio.to_thread(_catalogo_sin_cambios, destino, copia.catalogo.procedencia)
                    if cambio is not None:
                        return _fallo(EstadoBodySlide.EVIDENCE_INCOMPLETE, sanitize_for_prompt(cambio))
                    artefactos = await asyncio.to_thread(revalidar_staging, staging)
                    # Cada malla del catálogo, con la grafía de DISCO (clave lower()): son los
                    # obligatorios de la publicación. El servicio no se cree el éxito del runner.
                    emparejadas = emparejar_rutas(esperado.nif_rutas, {str(a) for a in artefactos})
                    if emparejadas.faltantes or emparejadas.ambiguas:
                        return _fallo(
                            EstadoBodySlide.FAILURE,
                            sanitize_for_prompt(
                                "El staging no tiene exactamente las mallas del catálogo: faltan "
                                f"{list(emparejadas.faltantes[:10])}, ambiguas {list(emparejadas.ambiguas[:10])}"
                            ),
                        )
                    nuevo = await asyncio.to_thread(
                        functools.partial(
                            salida.armar_mod_nuevo,
                            mod_vigente=mod,
                            manifiesto=manifiesto,
                            grupo=group,
                            staging_salida=staging.salida,
                            artefactos=artefactos,
                            destino=mod_nuevo,
                            obligatorios=emparejadas.en_disco,
                        )
                    )
            except StagingAlteradoError as exc:
                return _fallo(EstadoBodySlide.STAGING_TAMPERED, sanitize_for_prompt(str(exc)))
            except salida.ConflictoEntreGruposError as exc:
                return _fallo(
                    EstadoBodySlide.CONFLICT_BETWEEN_GROUPS,
                    # Ya saneado y acotado: otra pasada lo agrandaría (el saneado no es idempotente).
                    _detalle_del_conflicto(str(exc), exc.choques, copia.catalogo, group),
                )
            except salida.ModDeSalidaAjenoError as exc:
                return _fallo(EstadoBodySlide.OUTPUT_MOD_NOT_OWNED, sanitize_for_prompt(str(exc)))

            # 3. Commit: journal, fence de lease, move-aside externo, rename, verificación.
            return await self._confirmar(
                destino,
                tx,
                run_id=run_id,
                mod=mod,
                mod_nuevo=mod_nuevo,
                admitido=manifiesto,
                manifiesto=nuevo,
                group=group,
                result=result,
                aviso_tri=_aviso_de_tri(esperado, build_morphs=build_morphs),
            )
        finally:
            if not conservar_staging:
                await asyncio.to_thread(_descartar_staging, staging.corrida)

    async def _confirmar(
        self,
        destino: DestinoDePublicacion,
        tx: Any,
        *,
        run_id: str,
        mod: pathlib.Path,
        mod_nuevo: pathlib.Path,
        admitido: ManifiestoDePropiedad,
        manifiesto: ManifiestoDePropiedad,
        group: str,
        result: Any,
        aviso_tri: str | None = None,
    ) -> ResultadoDelServicio:
        from sky_claw.local.tools import bodyslide_salida as salida
        from sky_claw.local.tools._dir_rollback import DirectoryRollback, mutar_hasta_terminal
        from sky_claw.local.tools.bodyslide_journal import JournalError
        from sky_claw.local.tools.bodyslide_publicacion import abrir_publicacion

        maquina = destino.maquina
        assert maquina  # lo exige ``_publicar`` antes del lock
        try:
            pub = await asyncio.to_thread(
                functools.partial(
                    abrir_publicacion, destino.almacen, mods_dir=destino.mods_dir, run_id=run_id, maquina=maquina
                )
            )
        except (JournalError, OSError) as exc:
            return _fallo(EstadoBodySlide.PRECONDITION_FAILED, sanitize_for_prompt(f"No se journaleó: {exc}"))
        # Fence de lease antes del primer cambio sobre ``mods/`` (D10).
        if tx.lease_lost:
            await asyncio.to_thread(pub.cerrar)
            return _fallo(
                EstadoBodySlide.HOLD_LEASE_LOST,
                "Se perdió la lease de 'bodyslide-meshes' antes de publicar: el mod no se tocó.",
            )
        # Una vez INTENTADO ``PUBLISHED``, restaurar el mod viejo puede contradecir al journal: si el
        # proceso muere a mitad de esa restauración, el arranque descarta el backup que todavía hacía
        # falta (review CodeRabbit #1066). Intentado y no confirmado es igual de peligroso: el journal
        # se reemplaza y RECIÉN DESPUÉS se relee, así que un fallo puede dejar ``PUBLISHED`` en disco.
        # La marca la pone el MISMO hilo que escribe, antes de escribir: una cancelación retenida por
        # ``mutar_hasta_terminal`` llega con la marca ya puesta. El veto solo cambia si el cuerpo SALE
        # POR EXCEPCIÓN tras el intento; la salida limpia (que también consulta el veto para descartar
        # el backup) sigue igual. El arranque resuelve ambos journals sin perder nada.
        intento_de_publicar = threading.Event()
        abortada_tras_publicar = threading.Event()

        def _marcar_publicada() -> None:
            intento_de_publicar.set()
            pub.marcar_publicada()

        rollback = DirectoryRollback(
            mod,
            backup_dir=pub.backup_dir,
            should_rollback=lambda: not tx.lease_lost and not abortada_tras_publicar.is_set(),
            # El backup es el mod previo (legacy o tocado por el operador): puede traer archivos
            # read-only. El arranque ya lo borra con el flag; sin él el descarte falla en Windows y
            # el journal bloquea la corrida siguiente (review CodeRabbit #1066).
            limpiar_readonly_al_borrar=True,
        )
        try:
            async with rollback:
                # El backup es el mod que se admitió antes de correr BodySlide: si cambió en el medio,
                # el camino de éxito lo descartaría con el cambio adentro. Se restaura en su lugar.
                # Cada paso muta ``mods/`` o decide sobre él en un hilo: ``mutar_hasta_terminal``
                # retiene una cancelación hasta que el hilo terminó, así el rollback no restaura
                # mientras un rename todavía corre (review Codex #1066).
                apartado = rollback.backup
                if apartado is None:
                    raise salida.ModDeSalidaNoListoError(f"el mod de salida desapareció durante la corrida: '{mod}'")
                meta_ini = await mutar_hasta_terminal(salida.sha_de_meta_ini, mod_nuevo)
                await mutar_hasta_terminal(
                    functools.partial(salida.exigir_sin_cambios, apartado, admitido, meta_ini_sha=meta_ini)
                )
                # Fence de lease antes de instalar: si se perdió mientras se validaba el backup, sin
                # dueño ``mods/`` no se toca más. El veto conserva backup y journal; el mod queda
                # apartado y el arranque lo restaura (review CodeRabbit #1066).
                if tx.lease_lost:
                    raise _LeasePerdidaError("se perdió la lease de 'bodyslide-meshes' antes de instalar")
                await mutar_hasta_terminal(os.rename, mod_nuevo, mod)
                await mutar_hasta_terminal(salida.verificar_mod_publicado, mod, manifiesto)
                # Fence de lease antes de ``PUBLISHED``: sin él, una lease perdida durante la
                # verificación llegaría al journal publicado y el servicio reportaría ``PUBLISHED``
                # sin ser dueño. Por excepción, el veto conserva el backup (review Codex #1066).
                if tx.lease_lost:
                    raise _LeasePerdidaError("se perdió la lease de 'bodyslide-meshes' antes de confirmar")
                try:
                    await mutar_hasta_terminal(_marcar_publicada)
                except BaseException:
                    if intento_de_publicar.is_set():
                        abortada_tras_publicar.set()
                    raise
        except Exception as exc:  # noqa: BLE001 — todo fallo del commit se clasifica abajo, nunca propaga
            detalle = sanitize_for_prompt(str(exc))
            if rollback.rollback_completed:
                try:
                    await asyncio.to_thread(pub.cerrar)
                except (JournalError, OSError):
                    logger.warning("BodySlide: el journal '%s' queda para el arranque", pub.ruta, exc_info=True)
                return _fallo(
                    EstadoBodySlide.PUBLISH_ROLLED_BACK, f"La publicación falló y el mod se restauró: {detalle}"
                )
            if tx.lease_lost:
                return _fallo(
                    EstadoBodySlide.HOLD_LEASE_LOST,
                    f"Se perdió la lease durante la publicación; el backup y el journal quedan: {detalle}",
                )
            if abortada_tras_publicar.is_set():
                return _fallo(
                    EstadoBodySlide.PUBLISH_ROLLBACK_PENDING,
                    "No se pudo confirmar el journal de la publicación; el mod verificado, el backup y el "
                    f"journal quedan para el arranque: {detalle}",
                )
            return _fallo(
                EstadoBodySlide.PUBLISH_ROLLBACK_PENDING,
                f"La publicación falló y la restauración no terminó; el arranque restaura o deja el journal en HOLD: {detalle}",
            )

        if rollback.finalization_completed:
            try:
                await asyncio.to_thread(pub.cerrar)
            except (JournalError, OSError):
                logger.warning("BodySlide: el journal '%s' queda para el arranque", pub.ruta, exc_info=True)
        else:
            # El journal sigue en PUBLISHED: el arranque descarta el backup redundante.
            logger.warning("BodySlide: el backup de '%s' no se descartó; lo descarta el arranque", mod)
        sombras, error_de_sombra = await asyncio.to_thread(_informe_de_sombra, destino, manifiesto, group)
        estado, aviso = _desenlace_de_sombra(manifiesto.grupos[group].obligatorios, sombras, error_de_sombra)
        payload = {**_dict_de_resultado(result), "published_shadowed": sombras}
        if error_de_sombra is not None:
            payload["published_shadowed_error"] = error_de_sombra
        if aviso_tri is not None:
            payload["aviso_tri"] = aviso_tri
        if estado is not EstadoBodySlide.PUBLISHED:
            payload.update({"success": False, "message": aviso, "error": aviso})
        return ResultadoDelServicio(estado=estado, payload=payload)
