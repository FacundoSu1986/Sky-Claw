"""Reconciliación de arranque de los backups que sobreviven a una muerte dura (U-08).

Los locks distribuidos se auto-curan por TTL; las promesas de filesystem no. Una
muerte dura —SIGKILL, OOM, corte de luz— entre el move-aside y su restauración
evade todo ``finally``, ``__aexit__`` y ``try/except`` in-process, y deja residuo
durable en disco. La mitad 1 de U-08 (#378) cubrió la cancelación cooperativa en
``clone()``; esta es la red para lo que ningún código en vuelo puede atrapar,
porque no queda código en vuelo.

**El invariante, enunciado como propiedad del mecanismo:** *un backup solo se
descarta cuando el filesystem prueba que ya no es la única copia de algo.* De ahí
salen las tres acciones, y ninguna es "borrar porque sobró":

- **Restaurar** — el estado previo es lo único que hay, y devolverlo es lo que el
  ``__aexit__`` interrumpido habría hecho.
- **Preservar + avisar** — hay dos estados y el filesystem no dice cuál vale.
  Elegir por el operador destruye trabajo; el reconciliador informa y se corre.
- **Descartar** — hay prueba de que el residuo es copia redundante.

**Por qué no alcanza "GC de backups huérfanos" a secas** (el piso que plantea
U-08): un ``<dir>.rollback-<nonce>`` de DynDOLOD es la **única** copia de la
generación de LODs anterior, varios GB y horas de cómputo. Un reconciliador que
lo borre por estar "huérfano" es un destructor de datos con nombre amable. El
marcador durable que decide en cada familia ya está en disco — este módulo lo lee
en vez de inventar uno nuevo.

Hermano de la ENTRADA de este mismo hook:
:func:`~sky_claw.local.tools.grass_cache_service.reconcile_orphan_precache_flag`
(U-03), del que se replica el guard de concurrencia: se adquiere el lock del
ritual que produce el residuo, y si otra instancia lo tiene, no se toca nada.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import pathlib
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from sky_claw.app.db.locks import (
    LockAcquisitionError,
    LockLeaseLostError,
    adquirir_lease_definitiva,
    liberar_lease_definitiva,
    sostener_lease,
)
from sky_claw.app.security.links import is_link, path_present, rmtree_link_aware
from sky_claw.local.tools._dir_rollback import descartar_si_es_carpeta_vacia, mutar_hasta_terminal
from sky_claw.local.tools.bodyslide_journal import (
    AlmacenDeJournal,
    IdentidadDeEjecucion,
    InformeDeRecuperacion,
    JournalError,
    RestauracionAutorizada,
    Veredicto,
    identidad_de_instancia,
    recuperar_journal,
    recuperar_todos,
)
from sky_claw.local.tools.bodyslide_journal import identidad_actual as leer_identidad_actual
from sky_claw.local.tools.bodyslide_operador import (
    AccionDelOperadorRechazadaError,
    AccionDelOperadorSinConfirmarError,
    autorizar_restauracion,
)
from sky_claw.local.tools.bodyslide_publicacion import recuperar_publicaciones
from sky_claw.local.tools.dyndolod_runner import DynDOLODRunner
from sky_claw.local.tools.dyndolod_workspace import Stage9Coordination
from sky_claw.local.tools.grass_activacion import recuperar_apartados_grass
from sky_claw.local.tools.grass_publicacion import RECURSO as GRASS_CACHE_RECURSO
from sky_claw.local.tools.grass_publicacion import recuperar_publicaciones_grass
from sky_claw.local.tools.output_targets import (
    BODYSLIDE_MESHES_RESOURCE_ID,
    SYNTHESIS_MANAGED_MOD_NAME,
    bodyslide_output_root,
    derivar_layout_de_dyndolod,
    dyndolod_legacy_recovery_target,
    pandora_output_target,
)
from sky_claw.local.tools.pandora_service import BEHAVIOR_GRAPHS_RESOURCE_ID

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from sky_claw.app.db.locks import DistributedLockManager

logger = logging.getLogger(__name__)

#: Agente del reconciliador — distinto del de cada ritual, para que el lock que
#: toma para barrer no se confunda con el del ritual en sí (espejo de U-03).
_RECONCILE_AGENT_ID = "rollback-backup-reconciler"

#: TTL corto: si el proceso muere con el lock tomado, expira solo y no wedgea el próximo
#: ritual. Mientras el proceso vive, ``sostener_lease`` lo renueva hasta que la mutación termina.
_RECONCILE_TTL_SECONDS = 60.0

#: Sufijo que ``DirectoryRollback.__aenter__`` le pone al directorio movido aparte:
#: ``.rollback-<time.time_ns()>``.
#:
#: Se exigen **≥12 dígitos** a propósito. Aunque cada productor declara destinos
#: exactos, sus padres son directorios que pueden contener artefactos del usuario;
#: el piso distingue nuestros nonces de un backup corto con el mismo basename.
#: ``time_ns()`` devuelve 19 dígitos (y ≥16 desde 1970), así que el piso no deja
#: afuera ningún backup real y vuelve el falso positivo prácticamente imposible.
#:
#: PÚBLICO a propósito (P0 de ADR 0011): la validación de transición de
#: `dyndolod_workspace` necesita RECONOCER un residuo de move-aside para negarse
#: a olvidar un root viejo que todavía tiene backups. Escribir allá su propia
#: regex sería el defecto hermano en su forma más barata — dos definiciones de
#: "esto es un backup nuestro" que se pueden endurecer por separado.
SUFIJO_MOVE_ASIDE = re.compile(r"\.rollback-\d{12,}$")

#: Nombre del backup que ``ProfileSandbox._apply_changes`` crea dentro del clon
#: antes de tocar el árbol real (fase 0).
_PREFIJO_BACKUP_PROMOTE = "rollback-"

#: Forma de un clon de ``ProfileSandbox.clone()``: ``<perfil>-<12 hex>``. El GC
#: solo toca lo que matchea — el ``.skyclaw_sandbox`` puede tener cosas que el
#: operador dejó ahí, y un reconciliador no es un ``rm -rf`` del directorio.
_NOMBRE_DE_CLON = re.compile(r"^.+-[0-9a-f]{12}$")

#: Un clon sobrevive al ritual **a propósito**: espera la decisión HITL del
#: operador, y en esa ventana NINGÚN lock lo protege (el del ritual ya se liberó
#: al terminar la corrida). Sin esta gracia, arrancar una segunda instancia de
#: Sky-Claw mientras hay una aprobación pendiente le borraría el clon a la
#: primera. 24 h es deliberadamente holgado: lo que se recupera es disco, no
#: corrección, y el costo de equivocarse es re-correr el ritual.
VENTANA_DE_GRACIA_SEGUNDOS: float = 24 * 60 * 60

#: Lock del ritual que produce clones bajo ``.skyclaw_sandbox/``. El único que
#: corre sandboxeado hoy es Synthesis ("corre SIEMPRE en sandbox", tool_dispatcher).
#: Es el ``RESOURCE_ID`` del servicio de Synthesis, y por eso también el lock del
#: productor ``synthesis`` de la raíz administrada (anclado por igualdad en los tests).
LOCK_DEL_SANDBOX = "Synthesis.esp"

#: Nombres de productor que el cableado de producción construye
#: (:func:`construir_productores_de_move_aside`). El ancla de
#: ``tests/test_rollback_reconciler.py`` exige que todo módulo que use
#: ``DirectoryRollback`` esté mapeado a uno de estos.
#:
#: ``dyndolod`` agrupa los **ACTIVE_TARGET** de las corridas nuevas (los dos mods
#: empaquetados y los dos roots crudos del ``external_work_root``);
#: ``dyndolod-legacy-recovery`` es la superficie **recovery-only** del
#: ``LEGACY_RECOVERY_ONLY_TARGET`` (ADR 0011 §2.9). Se separan por rol a
#: propósito: un productor nuevo nunca declara el legacy como destino propio, y
#: el barrido histórico no puede confundirse con la familia mutante.
PRODUCTOR_DYNDOLOD: Final[str] = "dyndolod"
PRODUCTOR_LEGACY: Final[str] = "dyndolod-legacy-recovery"
#: ``synthesis`` (PR-2b2, ADR 0019 §2.3): la raíz administrada ``<mods>/Sky-Claw Synthesis Output``
#: que el backend brokered regenera con move-aside, bajo el MISMO lock del servicio
#: (``SynthesisPipelineService.RESOURCE_ID``), que es también el del clon del sandbox.
PRODUCTOR_SYNTHESIS: Final[str] = "synthesis"
PRODUCTORES_CABLEADOS: frozenset[str] = frozenset(
    {PRODUCTOR_DYNDOLOD, PRODUCTOR_LEGACY, "pandora", "bodyslide", PRODUCTOR_SYNTHESIS}
)


@dataclass(frozen=True, slots=True)
class ProductorDeMoveAside:
    """Un ritual que deja residuo ``<dir>.rollback-<nonce>``, con qué y bajo qué lock.

    **Por qué los tres datos viajan juntos.** La primera versión de este módulo
    asumía que había *una* familia move-aside: una raíz (``<mo2>/mods``) y un lock
    (``dyndolod-pipeline``). Las dos suposiciones son propiedades de DynDOLOD, no
    del mecanismo — Pandora mueve aparte su único ``Pandora_Output`` administrado,
    que cuelga del juego y se serializa con ``behavior-graphs``.
    Barrer su residuo mirando el lock de DynDOLOD sería peor que no barrerlo:
    restauraría un backup mientras el ritual que lo creó sigue corriendo.

    Enunciado como propiedad del mecanismo: *cada residuo se reconcilia bajo el
    lock del ritual que lo produjo, y solo si corresponde a un destino exacto que
    ese ritual regenera por completo.* Un productor nuevo declara ambas cosas o
    no se barre. Declarar solo el directorio padre daría autoridad sobre siblings
    ajenos que compartan la forma ``*.rollback-<nonce>``.
    """

    #: Identificador corto, para logs y para el reporte de omitidos.
    nombre: str
    #: Lock del ritual: mientras esté vivo, su residuo es legítimo y no se toca.
    lock_resource_id: str
    #: Directorios exactos que el ritual regenera y puede restaurar.
    destinos: tuple[pathlib.Path, ...]
    #: Subconjunto de ``destinos`` cuyo estado COMPROMETIDO nunca es una carpeta
    #: vacía (un mod empaquetado lleva al menos ``meta.ini``). Para ellos, una
    #: carpeta vacía con su backup al lado sólo puede ser una corrida interrumpida
    #: antes de regenerar (R0 brokered 1: el servicio recrea vacío el mod apartado),
    #: así que se descarta y se restaura el backup. Un destino que no figure acá
    #: conserva "destino presente ⇒ preservar ambos" aunque esté vacío.
    destinos_nunca_vacios: tuple[pathlib.Path, ...] = ()


@dataclass(frozen=True, slots=True)
class ReconcileOutcome:
    """Qué hizo el reconciliador. Todos los campos son observables en disco."""

    #: Directorios devueltos a su lugar desde su backup move-aside.
    restaurados: tuple[pathlib.Path, ...] = ()
    #: Residuo descartado por ser copia redundante probada (GC de disco).
    descartados: tuple[pathlib.Path, ...] = ()
    #: Backups que NO se tocaron: son la única ruta de recuperación y el
    #: filesystem no alcanza para decidir por el operador.
    preservados: tuple[pathlib.Path, ...] = ()
    #: Familias salteadas porque su ritual está en curso (posiblemente en otra
    #: instancia). No es un error: es el guard funcionando.
    omitidos_por_lock: tuple[str, ...] = ()


@dataclass
class _Acumulador:
    restaurados: list[pathlib.Path] = field(default_factory=list)
    descartados: list[pathlib.Path] = field(default_factory=list)
    preservados: list[pathlib.Path] = field(default_factory=list)
    omitidos: list[str] = field(default_factory=list)

    def cerrar(self) -> ReconcileOutcome:
        return ReconcileOutcome(
            restaurados=tuple(self.restaurados),
            descartados=tuple(self.descartados),
            preservados=tuple(self.preservados),
            omitidos_por_lock=tuple(self.omitidos),
        )


async def reconcile_orphan_rollback_backups(
    *,
    productores: Sequence[ProductorDeMoveAside],
    sandbox_root: pathlib.Path | None,
    lock_manager: DistributedLockManager,
    coordinacion_etapa9: Stage9Coordination | None = None,
) -> ReconcileOutcome:
    """Reconcilia el residuo de rollback de una muerte dura previa (U-08 mitad 2).

    Idempotente por construcción: cada acción borra su propio disparador (el
    backup restaurado deja de existir, el clon descartado también), y lo que se
    preserva se vuelve a reportar en el próximo arranque — que es lo deseado, no
    un efecto colateral: el operador debe seguir viendo que hay algo pendiente.

    Args:
        productores: Rituales que dejan residuo move-aside, cada uno con sus
            destinos exactos y su lock (ver :class:`ProductorDeMoveAside`). Lista vacía →
            no se barre ninguno. Construir con
            :func:`construir_productores_de_move_aside`.
        sandbox_root: ``<mo2>/.skyclaw_sandbox``. ``None`` → no-op.
        lock_manager: El MISMO que serializa los rituales, para que el guard de
            concurrencia mire los locks reales y no una copia.
        coordinacion_etapa9: Coordinación cross-process de etapa 9 (P0 de
            ADR 0011). Cuando se inyecta, el guard del productor ``dyndolod``
            consulta SU lock manager en vez del de ``.skyclaw_backups/``. No es
            un detalle de cableado: desde P0.2 el servicio toma el ritual en la
            base durable, así que un reconciliador que siguiera mirando la base
            relativa al cwd vería el lock LIBRE con la corrida en vuelo en otra
            instancia — y restauraría un backup que su productor todavía está
            usando. Es el defecto hermano exacto que este repo comete: arreglar
            el camino del servicio y dejar el de recovery mirando otra cosa.

    Returns:
        El :class:`ReconcileOutcome` con lo que se hizo y lo que se dejó.
    """
    acc = _Acumulador()
    for productor in productores:
        await _bajo_el_lock_del_ritual(
            nombre=productor.nombre,
            resource_id=productor.lock_resource_id,
            lock_manager=await _manager_del_ritual(productor.lock_resource_id, lock_manager, coordinacion_etapa9),
            acc=acc,
            accion=functools.partial(
                _reconciliar_move_aside,
                productor.destinos,
                acc,
                nunca_vacios=frozenset(productor.destinos_nunca_vacios),
            ),
            con_pruebas_propias=False,
        )
    if sandbox_root is not None:
        await _bajo_el_lock_del_ritual(
            nombre="clon-sandbox",
            resource_id=LOCK_DEL_SANDBOX,
            lock_manager=lock_manager,
            acc=acc,
            accion=functools.partial(_reconciliar_clones_sandbox, sandbox_root, acc),
            con_pruebas_propias=False,
        )
    return acc.cerrar()


async def _manager_del_ritual(
    resource_id: str,
    por_defecto: DistributedLockManager,
    coordinacion: Stage9Coordination | None,
) -> DistributedLockManager:
    """El lock manager donde vive REALMENTE el lock de ese ritual, ya ABIERTO.

    Enunciado como propiedad del mecanismo y no como caso especial de DynDOLOD:
    *el guard de un ritual sólo sirve si mira la MISMA base donde ese ritual
    toma su lock*. La etapa 9 se mudó a la base durable por usuario (P0.2 de
    ADR 0011); los demás rituales siguen en la base relativa al cwd. El ruteo
    va por el `resource_id` del productor —no por su nombre— para que un
    productor nuevo que declare `dyndolod-pipeline` quede coordinado por
    construcción.

    Es `async` porque la coordinación abre su DB de forma perezosa y este es su
    PRIMER uso en el arranque: el camino que la construye —``AppContext``— no
    resuelve el workspace cuando `external_work_root` está sin configurar, que
    es el default. Pedir el manager por el accesor async lo abre; tomarlo crudo
    devolvía uno cerrado, cuyo `LockError` abortaba el barrido completo (todos
    los productores, no sólo DynDOLOD) dentro de un boundary best-effort que lo
    hacía invisible.
    """
    if coordinacion is not None and resource_id == Stage9Coordination.RECURSO_DEL_RITUAL:
        return await coordinacion.manager_del_ritual()
    return por_defecto


def construir_productores_de_move_aside(
    *,
    mo2_root: pathlib.Path | None = None,
    mods_dir: pathlib.Path | None = None,
    game: pathlib.Path | None = None,
    external_work_roots: Sequence[pathlib.Path] = (),
) -> list[ProductorDeMoveAside]:
    """Los productores reales, con destinos exactos — fuente única del cableado.

    Vive acá y no en ``app_context`` para que el conjunto de rituales barridos sea
    testeable sin levantar la app, y para que agregar uno sea un cambio en un solo
    lugar. ``PRODUCTORES_CABLEADOS`` enumera los nombres que esta función puede
    devolver; el ancla exige que todo usuario de ``DirectoryRollback`` mapee a uno.

    **Roles separados (P2.3).** Los ``ACTIVE_TARGET`` de las corridas nuevas —los
    dos mods empaquetados y los dos roots crudos por herramienta— van al productor
    ``dyndolod``; el ``LEGACY_RECOVERY_ONLY_TARGET`` va al productor
    ``dyndolod-legacy-recovery``. Un productor nuevo jamás declara el legacy como
    destino propio, y el barrido histórico queda con su propia identidad aunque
    comparta el lock del ritual (``dyndolod-pipeline``).

    **Los roots externos no salen del workspace resuelto, sino del registro
    durable**: el barrido de arranque corre ANTES de resolver el workspace (el
    orden de §25 lo exige), así que ``external_work_roots`` llega del
    ``RegistroDeRootActivo`` — root activo más el ``desde`` de una transición
    pendiente—. Cambiar la preferencia no puede hacer perder la referencia a los
    backups del root anterior.

    Un productor cuyos destinos no resuelven se omite —no se inventa una ruta— y
    el resto barre igual.
    """
    productores: list[ProductorDeMoveAside] = []
    # DynDOLOD/TexGen mueven aparte sus destinos ACTIVOS: los dos mods de salida
    # empaquetados (bajo `<mo2>/mods` o el mods_dir explícito en topología
    # dividida) y los dos roots crudos exclusivos derivados del
    # `external_work_root` (P2.1). Barrer el padre daría autoridad sobre siblings
    # ajenos con la misma forma `*.rollback-<nonce>`.
    activos_dyndolod: list[pathlib.Path] = []
    mods = mods_dir if mods_dir is not None else (mo2_root / "mods" if mo2_root is not None else None)
    mods_de_salida_dyndolod: list[pathlib.Path] = []
    if mods is not None:
        mods_de_salida_dyndolod = [
            mods / DynDOLODRunner.DYNDOLLOD_MOD_NAME,
            mods / DynDOLODRunner.TEXGEN_MOD_NAME,
        ]
        activos_dyndolod += mods_de_salida_dyndolod
    for external in external_work_roots:
        layout = derivar_layout_de_dyndolod(external_work_root=external)
        activos_dyndolod += [layout.texgen_root, layout.dyndolod_root]
    if activos_dyndolod:
        productores.append(
            ProductorDeMoveAside(
                nombre=PRODUCTOR_DYNDOLOD,
                lock_resource_id=Stage9Coordination.RECURSO_DEL_RITUAL,
                destinos=tuple(activos_dyndolod),
                # Sólo los dos mods empaquetados: un root crudo externo puede
                # quedar vacío en un estado legítimo, un mod empaquetado no.
                destinos_nunca_vacios=tuple(mods_de_salida_dyndolod),
            )
        )

    # El staging crudo entró al move-aside con el fix B del review de #493. P2.1
    # retiró ese destino de la ruta PRODUCTIVA (los productores nuevos escriben en
    # los subroots del external_work_root), así que acá sólo queda como
    # LEGACY_RECOVERY_ONLY_TARGET: la raíz se deriva de la MISMA función que
    # nombraba el destino histórico para que el barrido de un backup huérfano siga
    # restaurando `<game>/Sky-Claw/DynDOLOD/textures`. Productor PROPIO por rol:
    # el reconciliador histórico restaura, nunca adopta ni migra.
    raiz_legacy = dyndolod_legacy_recovery_target(game=game)
    if raiz_legacy is not None:
        productores.append(
            ProductorDeMoveAside(
                nombre=PRODUCTOR_LEGACY,
                lock_resource_id=Stage9Coordination.RECURSO_DEL_RITUAL,
                destinos=(raiz_legacy / DynDOLODRunner.TEXGEN_OUTPUT_NAME,),
            )
        )

    # Pandora mueve aparte su único `Pandora_Output` administrado, que NO cuelga
    # de `<mo2>/mods` sino del juego. El reconciliador deriva la raíz de la MISMA
    # función que usa el servicio: si cambia el destino administrado, el barrido lo
    # sigue sin duplicar el cálculo (hermano del defecto #388).
    output_pandora = pandora_output_target(game=game)
    if output_pandora is not None:
        productores.append(
            ProductorDeMoveAside(
                nombre="pandora",
                lock_resource_id=BEHAVIOR_GRAPHS_RESOURCE_ID,
                destinos=(output_pandora,),
            )
        )

    # BodySlide, a diferencia de DynDOLOD/Pandora, no tiene un nombre de
    # destino fijo: el LLM elige `group` en cada corrida, así que no hay una
    # lista que declarar de antemano. `BodySlide_Output` sí es una raíz
    # EXCLUSIVA de Sky-Claw (ver `output_targets.bodyslide_output_root`), así
    # que sus destinos se DESCUBREN escaneando los backups `.rollback-*` que
    # ya existen, en vez de declararse — sin el riesgo de "autoridad sobre
    # siblings ajenos" que correría hacerlo sobre un padre COMPARTIDO como
    # `mods/` o `game/`.
    # Synthesis brokered (PR-2b2) aparta su raíz administrada, que cuelga del MISMO mods_dir que
    # resolvió DynDOLOD arriba. Destino exacto, nunca el padre `mods/` (compartido con el usuario).
    # Una raíz confirmada lleva al menos un `<Grupo>.esp`: vacía junto a su backup sólo puede ser
    # una corrida interrumpida antes de regenerar.
    if mods is not None:
        raiz_synthesis = mods / SYNTHESIS_MANAGED_MOD_NAME
        productores.append(
            ProductorDeMoveAside(
                nombre=PRODUCTOR_SYNTHESIS,
                lock_resource_id=LOCK_DEL_SANDBOX,
                destinos=(raiz_synthesis,),
                destinos_nunca_vacios=(raiz_synthesis,),
            )
        )

    raiz_bodyslide = bodyslide_output_root(game=game)
    if raiz_bodyslide is not None:
        productores.append(
            ProductorDeMoveAside(
                nombre="bodyslide",
                lock_resource_id=BODYSLIDE_MESHES_RESOURCE_ID,
                destinos=_destinos_bodyslide_por_escaneo(raiz_bodyslide),
            )
        )
    return productores


def _destinos_bodyslide_por_escaneo(raiz: pathlib.Path) -> tuple[pathlib.Path, ...]:
    """Backups huérfanos YA presentes bajo la raíz exclusiva de BodySlide.

    ``raiz`` puede no existir todavía (ningún run corrió) — no es un error,
    simplemente no hay nada que reconciliar. Solo cuentan los hijos DIRECTOS
    cuyo nombre termina en el sufijo de move-aside; un grupo ya commiteado
    (sin backup pendiente) no es un destino.
    """
    if not raiz.is_dir():
        return ()
    # Un hijo cuyo nombre ENTERO es el sufijo (p.ej. ".rollback-123456789012",
    # nada antes del punto) deja basename vacío tras el ``sub`` — y
    # ``with_name("")`` levanta ``ValueError`` (Copilot, PR #430). No es un
    # destino real: se ignora en vez de tirar abajo el constructor entero.
    destinos = {
        hijo.with_name(basename)
        for hijo in raiz.iterdir()
        if SUFIJO_MOVE_ASIDE.search(hijo.name) and (basename := SUFIJO_MOVE_ASIDE.sub("", hijo.name))
    }
    return tuple(sorted(destinos))


async def _bajo_el_lock_del_ritual(
    *,
    nombre: str,
    resource_id: str,
    lock_manager: DistributedLockManager,
    acc: _Acumulador,
    accion: Callable[[], Awaitable[None]],
    con_pruebas_propias: bool = False,
) -> None:
    """Corre ``accion`` bajo el lock del ritual que produce ese residuo.

    Guard idéntico al de ``reconcile_orphan_precache_flag`` (U-03), y por el mismo
    motivo: sin adquirir el lock hay un TOCTOU real — entre "no veo el lock" y el
    ``rename``/``rmtree``, otra instancia puede arrancar el ritual y crear el
    backup que este proceso destruiría. El ``get_lock_info`` previo es solo un
    fast-path para no pagar el backoff de ``acquire_lock`` cuando ya hay dueño.

    Es **por productor**, no global: un ritual de Pandora en curso no debe frenar
    el barrido del residuo de DynDOLOD, y —sobre todo— el residuo de Pandora no
    puede barrerse mirando el lock de DynDOLOD.

    ``con_pruebas_propias``: ``accion`` exige por su cuenta, además del lock, que el dueño haya muerto y que ningún
    programa externo siga escribiendo lo que va a mover. Solo entonces la lease de un Sky-Claw que ya no existe no
    frena: si no, reabrirlo antes de los diez minutos del TTL se leía como «ritual en curso» y esta recuperación, que
    corre una vez por arranque, se perdía (rig 2026-12-27, C5). Un barrido sin esas pruebas la respeta hasta que vence:
    la herramienta puede seguir escribiendo aunque Sky-Claw haya muerto. Ancla:
    ``tests/test_candado_de_proceso_muerto.py``.

    La lease se sostiene hasta que ``accion`` termina (:func:`sostener_lease`). Si
    aun así se pierde, ``accion`` termina igual pero sube ``LockLeaseLostError``: el
    resultado no se confirma, y el barrido de arranque que lo llamó corta ahí (lo
    contiene su try best-effort; lo que quede se reintenta en el próximo arranque).
    """
    info = await lock_manager.get_lock_info(resource_id)
    if info is not None and not info.is_expired:
        if not (con_pruebas_propias and info.dueno is not None and info.de_un_proceso_muerto):
            logger.info(
                "Reconciliación de '%s' salteada: el lock '%s' sigue vivo (ritual en curso).",
                nombre,
                resource_id,
            )
            acc.omitidos.append(nombre)
            return
        # Otro proceso puede retomar el recurso con el mismo token entre la lectura y el DELETE.
        # Sólo se suelta si la fila sigue identificando al proceso que se comprobó muerto.
        logger.info(
            "El lock '%s' quedó de un Sky-Claw que ya no existe: se suelta para reconciliar '%s'.", resource_id, nombre
        )
        await lock_manager.release_lock(
            resource_id, info.agent_id, acquired_at=info.acquired_at, dueno_muerto=info.dueno
        )

    try:
        lease = await adquirir_lease_definitiva(
            lock_manager,
            resource_id,
            _RECONCILE_AGENT_ID,
            ttl=_RECONCILE_TTL_SECONDS,
        )
    except LockAcquisitionError:
        logger.info(
            "Reconciliación de '%s' salteada: no se pudo adquirir '%s' (ritual activo).",
            nombre,
            resource_id,
        )
        acc.omitidos.append(nombre)
        return

    try:
        # La lease vive hasta que la mutación llega a terminal: un ``rmtree`` de un backup grande puede
        # pasar el TTL (tests/test_lease_renovacion_invariant.py).
        async with sostener_lease(
            lock_manager,
            resource_id,
            _RECONCILE_AGENT_ID,
            ttl=_RECONCILE_TTL_SECONDS,
            acquired_at=lease.acquired_at,
        ):
            await accion()
    finally:
        await liberar_lease_definitiva(
            lock_manager,
            resource_id,
            _RECONCILE_AGENT_ID,
            acquired_at=lease.acquired_at,
        )


async def _reconciliar_move_aside(
    destinos: Sequence[pathlib.Path],
    acc: _Acumulador,
    *,
    nunca_vacios: frozenset[pathlib.Path] = frozenset(),
) -> None:
    """Familia ``<dir>.rollback-<nonce>``: el marcador durable es el target.

    - **Target ausente** → el run murió entre el move-aside y la regeneración; el
      backup es el último estado bueno. Se restaura: es literalmente lo que hace
      ``DirectoryRollback._restore_backup`` en su camino de excepción.
    - **Target presente** → el tool alcanzó a escribir salida nueva y el run no
      llegó a commitear (si hubiera commiteado, ``DirectoryRollback.commit()``
      habría descartado el backup). No hay forma de saber desde el filesystem si
      esa salida está completa, y las dos acciones posibles destruyen trabajo:
      borrar el backup tira la generación anterior, pisar el target tira la nueva.
      Se preservan ambos y se avisa.
    - **Target vacío de un destino ``nunca_vacios``** → es la carpeta que el
      servicio recreó tras el move-aside (R0 brokered 1), no salida nueva: se
      descarta (``rmdir``, que falla si tiene algo) y se restaura como el caso
      ausente. Un enlace nunca cuenta como vacío propio.
    - **Varios backups del MISMO destino** → no se elige ninguno: se preservan todos y
      no se toca el destino. ``DirectoryRollback`` aparta lo que encuentre, incluida la
      carpeta recreada vacía, así que el más nuevo puede no tener nada y el más viejo
      puede ser anterior a un commit intermedio (rig H3, PR #1123). Desde el disco no
      hay forma de saber cuál es el último estado bueno.
    """
    backups = await asyncio.to_thread(_listar_backups_move_aside, destinos)
    por_destino: dict[pathlib.Path, list[pathlib.Path]] = {}
    for backup in backups:
        por_destino.setdefault(backup.with_name(SUFIJO_MOVE_ASIDE.sub("", backup.name)), []).append(backup)
    for destino, grupo in por_destino.items():
        if len(grupo) > 1:
            logger.warning(
                "Hay %d backups de rollback huérfanos para '%s' (%s): no se restaura ninguno "
                "porque desde el disco no se sabe cuál es el último estado bueno. Se preservan "
                "todos y el destino queda como está. Resolución manual.",
                len(grupo),
                destino,
                ", ".join(b.name for b in grupo),
            )
            acc.preservados.extend(grupo)
            continue
        backup = grupo[0]
        # ``path_present`` y no ``exists``: si el destino es un enlace ROTO,
        # ``exists()`` da False y caeríamos al ``rename`` de abajo, que **reemplaza**
        # el enlace en silencio — destruyendo algo del usuario que este
        # reconciliador no tiene por qué tocar. "Hay algo acá" es la pregunta
        # correcta, y la respuesta segura es preservar los dos y avisar.
        if destino in nunca_vacios and await mutar_hasta_terminal(descartar_si_es_carpeta_vacia, destino):
            logger.info(
                "Destino '%s' vacío descartado: es el mod recreado tras el move-aside de una "
                "corrida interrumpida antes de empaquetar, no salida nueva.",
                destino,
            )
        if await asyncio.to_thread(path_present, destino):
            logger.warning(
                "Backup de rollback huérfano en '%s' CON el destino '%s' ya presente: "
                "no se toca ninguno (la salida nueva puede estar incompleta y el backup "
                "es la única copia de la anterior). Resolución manual.",
                backup,
                destino,
            )
            acc.preservados.append(backup)
            continue
        try:
            await asyncio.to_thread(backup.rename, destino)
        except OSError:
            logger.warning("No se pudo restaurar el backup huérfano '%s' a '%s'", backup, destino, exc_info=True)
            acc.preservados.append(backup)
            continue
        logger.info(
            "Restaurado '%s' desde el backup huérfano de una muerte dura previa: "
            "el ritual no llegó a regenerarlo y este era el último estado bueno.",
            destino,
        )
        acc.restaurados.append(destino)


def _listar_backups_move_aside(destinos: Sequence[pathlib.Path]) -> list[pathlib.Path]:
    """Backups de los destinos exactos del productor, sin repetir.

    Cada parent puede contener residuos de otros componentes. Solo entra un hijo
    real cuyo basename, tras quitar un sufijo válido, coincide exactamente con el
    nombre del destino declarado. No se usa glob: nombres con metacaracteres no
    amplían el alcance. Destinos y backups se deduplican defensivamente.
    """
    destinos_vistos: set[pathlib.Path] = set()
    vistos: set[pathlib.Path] = set()
    backups: list[pathlib.Path] = []
    for destino in destinos:
        if destino in destinos_vistos:
            continue
        destinos_vistos.add(destino)
        raiz = destino.parent
        if not raiz.is_dir():
            continue
        for hijo in sorted(raiz.iterdir()):
            sufijo = SUFIJO_MOVE_ASIDE.search(hijo.name)
            if sufijo is None or SUFIJO_MOVE_ASIDE.sub("", hijo.name) != destino.name:
                continue
            # ``is_dir()`` **sigue** el enlace, así que un symlink/junction a
            # directorio llamado ``X.rollback-<nonce>`` entraba como backup legítimo
            # y el ``backup.rename(destino)`` de abajo lo movía encima del target
            # real: el target quedaba siendo un enlace a un árbol ajeno, reportado
            # como "restaurado desde el último estado bueno". Los parents que se
            # inspeccionan incluyen directorios del USUARIO (el juego para Pandora),
            # no sólo los nuestros, así que el impostor no es hipotético.
            #
            # Este módulo es el que NO tiene el fail-closed de
            # ``DirectoryRollback.__aenter__``: opera sobre lo que encuentra en disco
            # al arrancar, así que es el único camino por el que un artefacto
            # enlazado alcanza una operación destructiva.
            if is_link(hijo):
                logger.warning(
                    "Se ignora '%s': tiene nombre de backup de rollback pero es un enlace, "
                    "no un directorio real. Un backup legítimo lo produce un rename O(1) de "
                    "%s, que nunca deja un enlace.",
                    hijo,
                    "DirectoryRollback",
                )
                continue
            if hijo.is_dir() and hijo not in vistos:
                vistos.add(hijo)
                backups.append(hijo)
    return backups


#: Consumidor del journal de la config de BodySlide (PR 2b, brief D5/C1). **No** es un
#: productor de move-aside: no barre ``.rollback-*`` ni figura en
#: ``PRODUCTORES_CABLEADOS``. Comparte con el productor ``bodyslide`` sólo el lock del
#: recurso, porque es el mismo ritual el que produce los dos residuos.
PRODUCTOR_BODYSLIDE_CONFIG: Final[str] = "bodyslide-config"


@dataclass(frozen=True, slots=True)
class ResultadoDeConfigBodySlide:
    """Qué hizo el consumidor ``bodyslide-config``: un informe por journal, o nada si el recurso estaba tomado."""

    informes: tuple[InformeDeRecuperacion, ...] = ()
    omitido_por_lock: bool = False


async def reconcile_bodyslide_config_journals(
    *,
    almacen: AlmacenDeJournal,
    exe_dir: pathlib.Path,
    identidad_actual: IdentidadDeEjecucion | None,
    lock_manager: DistributedLockManager,
) -> ResultadoDeConfigBodySlide:
    """Recupera los journals de config de BodySlide bajo el lock ``bodyslide-meshes``.

    Mismo guard que el resto del reconciliador (:func:`_bajo_el_lock_del_ritual`): si
    otra instancia tiene el recurso, la corrida puede estar viva y no se toca nada. La
    recuperación corre en un hilo retenido hasta terminal (:func:`mutar_hasta_terminal`)
    para que una cancelación no suelte el lock con una restauración en vuelo.

    PR 2b la deja **sin call site productivo** (ancla en ``tests/test_bodyslide_journal.py``):
    la cablea PR 2c junto con el journal en la corrida.
    """
    acc = _Acumulador()
    informes: list[InformeDeRecuperacion] = []

    async def _recuperar() -> None:
        informes.extend(
            await mutar_hasta_terminal(
                lambda: recuperar_todos(almacen=almacen, identidad_actual=identidad_actual, exe_dir=exe_dir)
            )
        )

    await _bajo_el_lock_del_ritual(
        nombre=PRODUCTOR_BODYSLIDE_CONFIG,
        resource_id=BODYSLIDE_MESHES_RESOURCE_ID,
        lock_manager=lock_manager,
        acc=acc,
        accion=_recuperar,
        con_pruebas_propias=True,
    )
    return ResultadoDeConfigBodySlide(
        informes=tuple(informes),
        omitido_por_lock=PRODUCTOR_BODYSLIDE_CONFIG in acc.omitidos,
    )


async def restaurar_config_de_bodyslide_por_operador(
    *,
    almacen: AlmacenDeJournal,
    exe: pathlib.Path,
    lock_manager: DistributedLockManager,
    evidencia: str,
) -> RestauracionAutorizada:
    """El botón de «Forjar Cuerpos»: ``restore-original`` y la restauración del arranque, en el acto.

    Propiedad: *las dos escrituras corren en UNA sola toma del lock ``bodyslide-meshes`` y en un solo hilo retenido*:
    ninguna corrida entra entre la copia y la restauración, y una cancelación no suelta el lock con una a medias. No
    agrega ni saltea pruebas: la autorización es la de la CLI y la restauración, la del arranque. Lo único que la CLI
    no hace es cerrar de un paso la corrida que se cortó con BodySlide en marcha (``desde_lanzado``).

    Raises:
        AccionDelOperadorRechazadaError: falta una prueba, el recurso está en uso o no había nada ajeno que
            autorizar; no se cambió nada.
        AccionDelOperadorSinConfirmarError: se autorizó y la configuración no quedó repuesta, o no se pudo
            comprobar. El mensaje dice dónde está la copia y cómo seguir, igual que el panel.
    """
    exe_dir = exe.parent
    acc = _Acumulador()
    autorizadas: list[RestauracionAutorizada] = []

    def _sin_confirmar(motivo: str, *, cambio_otra_vez: bool = False) -> AccionDelOperadorSinConfirmarError:
        # Ya autorizada, repetir se rechaza (no queda nada ajeno) y el botón no está: la termina el arranque. Solo si
        # alguien volvió a cambiarla hay algo nuevo que autorizar.
        seguir = (
            "Cerrá BodySlide y volvé a intentar"
            if cambio_otra_vez
            else "Cerrá Sky-Claw y volvé a abrirlo: al arrancar la repone sola y, si no puede, el panel dice cómo seguir"
        )
        copia = next((f" Copia de la que había: {a.copia}." for a in autorizadas if a.copia is not None), "")
        return AccionDelOperadorSinConfirmarError(f"{motivo}.{copia} {seguir}")

    def _autorizar_y_restaurar() -> None:
        try:
            autorizada = autorizar_restauracion(
                almacen, exe_dir=exe_dir, exe=exe, evidencia=evidencia, desde_lanzado=True
            )
        except AccionDelOperadorSinConfirmarError as exc:
            # Su texto manda a la terminal. La causa trae el motivo y dónde quedó la copia.
            raise _sin_confirmar(str(exc.__cause__ or exc)) from exc
        if not autorizada.cambio:
            raise AccionDelOperadorRechazadaError(
                "nadie cambió la configuración de BodySlide después de construir. Cerrá Sky-Claw y volvé a abrirlo: "
                "al arrancar la restaura sola"
            )
        autorizadas.append(autorizada)
        try:
            informe = recuperar_journal(
                almacen.ruta_de(identidad_de_instancia(exe_dir)),
                almacen=almacen,
                identidad_actual=leer_identidad_actual(exe_dir),
                exe_dir=exe_dir,
            )
        except (JournalError, OSError) as exc:
            raise _sin_confirmar(str(exc)) from exc
        if informe.veredicto not in {Veredicto.RESTAURADO, Veredicto.SIN_CAMBIOS}:
            raise _sin_confirmar(
                f"{informe.veredicto.value}, {informe.detalle}",
                cambio_otra_vez=informe.veredicto is Veredicto.CONCURRENT_MODIFICATION,
            )

    async def _accion() -> None:
        await mutar_hasta_terminal(_autorizar_y_restaurar)

    try:
        await _bajo_el_lock_del_ritual(
            nombre=PRODUCTOR_BODYSLIDE_CONFIG,
            resource_id=BODYSLIDE_MESHES_RESOURCE_ID,
            lock_manager=lock_manager,
            acc=acc,
            accion=_accion,
            con_pruebas_propias=True,
        )
    except LockLeaseLostError as exc:
        raise _sin_confirmar("se perdió el turno sobre BodySlide mientras se reponía") from exc
    if acc.omitidos:
        raise AccionDelOperadorRechazadaError("BodySlide está en uso por otra operación. Esperá a que termine")
    return autorizadas[0]


#: Consumidor del journal de publicación del mod de salida de BodySlide (2d-2b1, brief C2).
#: Tampoco es un productor de move-aside: su backup vive FUERA de ``mods/``
#: (``.skyclaw/bodyslide/backups/<run_id>/``) y se encuentra por el journal, nunca escaneando.
#: Comparte el lock ``bodyslide-meshes`` porque es el mismo ritual.
PRODUCTOR_BODYSLIDE_PUBLICACION: Final[str] = "bodyslide-publicacion"


async def reconcile_bodyslide_publicaciones(
    *,
    almacen: AlmacenDeJournal,
    mods_dir: pathlib.Path,
    maquina: str | None,
    lock_manager: DistributedLockManager,
) -> ResultadoDeConfigBodySlide:
    """Recupera las publicaciones interrumpidas del mod de salida bajo el lock ``bodyslide-meshes``.

    Mismo guard y mismo hilo retenido hasta terminal que :func:`reconcile_bodyslide_config_journals`.
    Call site productivo: el barrido de arranque de ``app_context`` (2d-2c), después del barrido de
    move-aside y en su propio try best-effort (ancla en ``tests/test_bodyslide_publicacion.py``).
    """
    acc = _Acumulador()
    informes: list[InformeDeRecuperacion] = []

    async def _recuperar() -> None:
        informes.extend(
            await mutar_hasta_terminal(
                lambda: recuperar_publicaciones(almacen=almacen, mods_dir=mods_dir, maquina=maquina)
            )
        )

    await _bajo_el_lock_del_ritual(
        nombre=PRODUCTOR_BODYSLIDE_PUBLICACION,
        resource_id=BODYSLIDE_MESHES_RESOURCE_ID,
        lock_manager=lock_manager,
        acc=acc,
        accion=_recuperar,
        con_pruebas_propias=True,
    )
    return ResultadoDeConfigBodySlide(
        informes=tuple(informes),
        omitido_por_lock=PRODUCTOR_BODYSLIDE_PUBLICACION in acc.omitidos,
    )


#: Consumidor del journal de publicación del caché de pasto (PR-K). Tampoco es un productor de
#: move-aside: el backup vive en ``.skyclaw/grass/backups/<run_id>/`` y se encuentra por el journal.
#: Comparte el lock ``grass-cache`` con el ritual de generación y con la publicación.
PRODUCTOR_GRASS_PUBLICACION: Final[str] = "grass-publicacion"


async def reconcile_grass_publicaciones(
    *,
    almacen: AlmacenDeJournal,
    mods_dir: pathlib.Path,
    profiles_dir: pathlib.Path,
    maquina: str | None,
    lock_manager: DistributedLockManager,
) -> ResultadoDeConfigBodySlide:
    """Recupera las publicaciones interrumpidas del caché de pasto bajo el lock ``grass-cache``.

    Mismo guard y mismo hilo retenido hasta terminal que :func:`reconcile_bodyslide_publicaciones`.
    Todo ``grass-*`` que no corresponda a un único perfil de ``profiles_dir`` queda en HOLD sin tocar.
    Call site productivo: el barrido de arranque de ``app_context``, en su propio try best-effort.
    """
    acc = _Acumulador()
    informes: list[InformeDeRecuperacion] = []

    async def _recuperar() -> None:
        informes.extend(
            await mutar_hasta_terminal(
                lambda: recuperar_publicaciones_grass(
                    almacen=almacen, mods_dir=mods_dir, profiles_dir=profiles_dir, maquina=maquina
                )
            )
        )

    await _bajo_el_lock_del_ritual(
        nombre=PRODUCTOR_GRASS_PUBLICACION,
        resource_id=GRASS_CACHE_RECURSO,
        lock_manager=lock_manager,
        acc=acc,
        accion=_recuperar,
        con_pruebas_propias=True,
    )
    return ResultadoDeConfigBodySlide(
        informes=tuple(informes),
        omitido_por_lock=PRODUCTOR_GRASS_PUBLICACION in acc.omitidos,
    )


PRODUCTOR_GRASS_APARTADO: Final[str] = "grass-apartado"


async def reconcile_grass_apartados(
    *,
    data_root: pathlib.Path,
    maquina: str | None,
    lock_manager: DistributedLockManager,
) -> ResultadoDeConfigBodySlide:
    """Recupera los apartados de ``overwrite/Grass`` que una activación dejó a medias (PR-L, D-L6).

    Hermano de :func:`reconcile_grass_publicaciones`: mismo lock ``grass-cache`` (la activación lo toma
    mientras aparta), mismo hilo retenido hasta terminal. Un apartado sin confirmar se RESTAURA; uno ya
    confirmado (modlist verificado) se descarta. Call site productivo: el barrido de arranque de
    ``app_context``, en su propio try best-effort, después de las publicaciones.
    """
    acc = _Acumulador()
    informes: list[InformeDeRecuperacion] = []

    async def _recuperar() -> None:
        informes.extend(
            await mutar_hasta_terminal(lambda: recuperar_apartados_grass(data_root=data_root, maquina=maquina))
        )

    await _bajo_el_lock_del_ritual(
        nombre=PRODUCTOR_GRASS_APARTADO,
        resource_id=GRASS_CACHE_RECURSO,
        lock_manager=lock_manager,
        acc=acc,
        accion=_recuperar,
        con_pruebas_propias=True,
    )
    return ResultadoDeConfigBodySlide(
        informes=tuple(informes),
        omitido_por_lock=PRODUCTOR_GRASS_APARTADO in acc.omitidos,
    )


async def _reconciliar_clones_sandbox(sandbox_root: pathlib.Path, acc: _Acumulador) -> None:
    """Familia ``.skyclaw_sandbox/<clon>``: el marcador durable es su ``rollback-*``.

    - **Con ``rollback-*``** → ``_apply_changes`` llegó a su fase 0 (backup) y no
      llegó a limpiarla: el perfil real puede haber quedado medio-aplicado y ese
      directorio es la ÚNICA ruta de recuperación manual — el propio mensaje de
      ``SandboxRollbackError`` apunta ahí. Se preserva SIEMPRE.
    - **Sin ``rollback-*``** → nada se promovió, así que el clon es una copia del
      árbol real más la salida de un ritual que ya nadie va a aprobar: puro leak
      de disco (varios GB por corrida). Es el piso de GC que pide U-08.

    La ventana de gracia protege el caso legítimo que NO tiene lock: un clon
    esperando la aprobación HITL del operador.
    """
    ahora = time.time()
    for clon in await asyncio.to_thread(_listar_clones, sandbox_root):
        backup_de_promote = await asyncio.to_thread(_backup_de_promote, clon)
        if backup_de_promote is not None:
            logger.warning(
                "Clon de sandbox '%s' con un backup de promote a medio aplicar ('%s'): "
                "el perfil real pudo quedar inconsistente. NO se descarta — es la única "
                "ruta de recuperación manual.",
                clon,
                backup_de_promote,
            )
            acc.preservados.append(backup_de_promote)
            continue
        edad = ahora - await asyncio.to_thread(_mtime, clon)
        if edad < VENTANA_DE_GRACIA_SEGUNDOS:
            logger.debug("Clon de sandbox '%s' dentro de la ventana de gracia (%.0fs); no se toca.", clon, edad)
            continue
        try:
            # `limpiar_readonly`: el clon sale de `shutil.copytree(...,
            # copy_function=shutil.copy2)` sobre el perfil real, y `copy2`
            # propaga el modo de la fuente — un mod extraído de un archive
            # read-only produce un clon read-only. Sin el flag, este descarte
            # falla en silencio (el `except` de abajo lo traga) y el clon de
            # varios GB queda huérfano, que es justo el leak que este
            # reconciliador existe para cerrar (U-08).
            await asyncio.to_thread(rmtree_link_aware, clon, limpiar_readonly=True)
        except OSError:
            logger.warning("No se pudo descartar el clon de sandbox huérfano '%s'", clon, exc_info=True)
            continue
        if await asyncio.to_thread(clon.exists):
            logger.warning(
                "El clon de sandbox huérfano '%s' sobrevivió al descarte; queda para el próximo arranque.", clon
            )
            continue
        logger.info(
            "Clon de sandbox huérfano '%s' descartado (%.1f h sin actividad y sin promote pendiente).",
            clon,
            edad / 3600,
        )
        acc.descartados.append(clon)


def _mtime(ruta: pathlib.Path) -> float:
    """Función con nombre en vez de un ``lambda``: el lambda capturaba la variable
    del bucle por referencia (ruff B023) y una evaluación diferida habría medido la
    edad del clon equivocado."""
    return ruta.stat().st_mtime


def _listar_clones(sandbox_root: pathlib.Path) -> list[pathlib.Path]:
    """Clones candidatos a descarte, **excluyendo enlaces**.

    Un enlace acá no puede ser un clon legítimo: ``ProfileSandbox.clone()`` los
    crea copiando, nunca enlazando.

    Este filtro cubre la RAÍZ; el borrado usa ``rmtree_link_aware``, que cubre
    además cualquier enlace **anidado**. Hasta que esa primitiva existió, el
    descarte era ``shutil.rmtree(clon, True)``: sobre un junction ``rmtree`` no
    falla —lo atraviesa y borra el árbol destino— y el ``ignore_errors``
    garantizaba que nadie se enterara. Este módulo nació nombrando ese modo de
    falla en su propio docstring y descartando con la llamada que lo tenía.
    """
    if not sandbox_root.is_dir():
        return []
    return sorted(
        hijo
        for hijo in sandbox_root.iterdir()
        if not is_link(hijo) and hijo.is_dir() and _NOMBRE_DE_CLON.match(hijo.name)
    )


def _backup_de_promote(clon: pathlib.Path) -> pathlib.Path | None:
    """Primer ``rollback-*`` dentro del clon, o ``None`` si el promote no arrancó."""
    for hijo in sorted(clon.iterdir()):
        if hijo.is_dir() and hijo.name.startswith(_PREFIJO_BACKUP_PROMOTE):
            return hijo
    return None
