"""Dónde aterriza la salida de cada ritual — fuente única (U-01 parte 2).

**El invariante, enunciado como propiedad del mecanismo.** Hay exactamente dos
formas de que la salida de un tool termine en el ``overwrite`` de MO2:

**(a) Redirección USVFS.** El tool escribe en ``Data/x`` y la VFS lo desvía a
``overwrite/x``. **Exige heredar la VFS**, y solo la hereda un proceso lanzado a
través de ``ModOrganizer.exe``. Todos los runners de este paquete se spawnean
directo con :func:`sky_claw.local.tools._process.run_capture`, así que **ninguno
la hereda**: para ellos (a) es inalcanzable. El único camino del repo que sí
corre bajo la USVFS es el broker (``local/mo2/brokered_loot.py``), cuya cobertura
productiva son ``health`` y dos entry points de LOOT.

**(b) Ruta explícita.** Al tool se le pasa la ruta en el comando y escribe ahí
**físicamente**. Funciona standalone y es perfectamente válido: es lo que hace
Synthesis apuntando al ``overwrite``.

De ahí sale la regla que este módulo materializa: **el ``overwrite`` solo se
alcanza por (b), nunca por (a)**. Quien no lleva la ruta en su línea de comandos
—**históricamente**, BodySlide con ``-o`` relativo al ``cwd`` (hoy recibe ``-t`` absoluto) y Wrye Bash con
``[bash, -b, <BASHED_PATCH_NAME>]`` y ``cwd=game_path``— escribe **físicamente**
relativo a su ``cwd``. (Este último comando es histórico: el runner headless que lo
intentaba se retiró en ADR 0016 §7.1 porque ``-b`` no construye nada. Se conserva
acá porque sigue explicando por qué ``bashed_patch_target`` apunta al ``Data``
físico, y porque hay un consumidor vivo de esa ruta: el sensor de permisos del
dominio físico.) Pandora usa (b): Sky-Claw le pasa una ruta explícita absoluta y
administrada bajo ``Pandora_Output``. Esta propiedad está verificada por código
y tests; no afirma un rig real de Pandora/MO2.

**Por qué es un módulo y no un comentario.** La premisa contraria ("el destino es
dependiente del entorno") estaba reescrita a mano en nueve lugares del árbol, y
en tres de ellos era el motivo declarado de que NO hubiera rollback
(``target_files=[]`` / ``snapshots=[]``, U-04). Mientras cada servicio la
reescribiera por su cuenta, corregir uno dejaba a los otros ocho — el defecto #1
del repo. Acá se enuncia una vez; ``tests/test_output_targets.py`` enumera la
familia y falla ante un servicio nuevo sin clasificar.

**Y las afirmaciones de este módulo se verifican contra el spawn, no contra otro
comentario.** El primer intento de U-01 parte 2 excluyó el ``cwd`` de las raíces
de DynDOLOD porque un comentario vecino decía que no era el del subproceso; el
``create_subprocess_exec`` decía lo contrario (review CodeRabbit #388). Con
``-o:`` esa discusión murió: DynDOLOD/TexGen reciben la raíz administrada única
y escriben solo ahí — la rama "el cwd es una raíz legítima" dejó de ser verdadera.
Cada rama de acá cita el mecanismo concreto que la sostiene.

Hermano del lado de la ENTRADA:
``LootSortingService._routes_through_physical_data`` (``loot_service.py``)
responde la misma pregunta —¿este run lee el ``Data`` físico o corre bajo la
USVFS?— para el único servicio donde la respuesta no es constante.

**El caso (a) dejó de ser inalcanzable para Wrye Bash, y lo hizo por la puerta del
operador, no por un runner.** La etapa 6 *asistida* (ADR 0016) no spawnea nada: el
humano abre Wrye Bash **desde MO2**, así que ese proceso sí hereda la USVFS y su
artefacto de la etapa 6 aterriza en ``overwrite/`` o en el mod de salida habilitado,
no en el ``Data`` físico. **El ejecutor que leía el ``Data`` físico ya no existe**
(el runner headless se retiró en ADR 0016 §7.1), así que ``bashed_patch_target``
quedó como la descripción de dónde escribiría un build físico — y como ruta del
sensor de permisos de ese dominio; para *verificar* lo que construyó el operador,
que es lo único que corre hoy, el artefacto se busca en la superposición del perfil
y eso es :func:`bashed_patch_en_overlay`. Las dos funciones conviven a propósito:
son las dos caras del mismo invariante, "quién ejecuta decide dónde escribe", y
borrar la primera exigiría un censo de consumidores que este módulo no hace solo.
"""

from __future__ import annotations

import dataclasses
import enum
import os
import pathlib
import stat
from typing import TYPE_CHECKING

from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

#: Subdirectorio administrado que Sky-Claw pasa a Pandora como ruta de salida
#: explícita absoluta. Vive acá para que todos los consumidores compartan el
#: resolver sin ciclos de imports.
PANDORA_OUTPUT_DIR = "Pandora_Output"

#: Nombre del directorio de salida de Synthesis bajo ``mods/`` cuando no hay
#: ``overwrite`` en disco.
SYNTHESIS_MOD_NAME = "Synthesis Output"

#: Raíz administrada de Synthesis bajo ``mods/`` (ADR 0019 §2.3, PR-2b): el destino
#: del backend brokered. Nunca cae en ``overwrite`` —carpeta compartida y mutable de
#: MO2—, y lleva el namespace en el nombre para no chocar con el ``Synthesis Output``
#: que el usuario pudo haber creado a mano para la GUI upstream.
SYNTHESIS_MANAGED_MOD_NAME = "Sky-Claw Synthesis Output"

#: Directorio administrado por Sky-Claw para la salida de BodySlide (U-04). Desde la Activación
#: (plan 2026-12-16) el servicio construye en ``bodyslide_staging`` y publica en el mod de salida: esta
#: raíz queda como destino por defecto del runner aislado y para el reconciliador de arranque.
#: Sustituye al ``output_path`` que antes elegía el LLM como ruta física
#: literal: ese valor podía resolver bajo ``Data/meshes``, un árbol compartido
#: por miles de archivos de otros mods donde un move-aside de directorio
#: completo sería destructivo. Vive acá, no en ``system_tools``, por el mismo
#: motivo que ``PANDORA_OUTPUT_DIR``: que todos los consumidores compartan el
#: resolver sin ciclos de imports.
BODYSLIDE_OUTPUT_DIR = "BodySlide_Output"

#: Lock resource id de BodySlide. Vive acá (no en ``system_tools``) para que
#: ``rollback_reconciler`` lo consuma sin cruzar de ``local/tools`` hacia
#: ``app/agent/tools`` — mismo motivo que ``BEHAVIOR_GRAPHS_RESOURCE_ID`` vive
#: en ``pandora_service`` y no en ``system_tools.run_pandora``.
BODYSLIDE_MESHES_RESOURCE_ID = "bodyslide-meshes"

#: Namespace de Sky-Claw dentro del directorio del juego. Todo destino
#: administrado que lleve el nombre de una HERRAMIENTA cuelga de acá: sin el
#: namespace, ``game/DynDOLOD`` es exactamente la carpeta a la que extrae el
#: archivo DynDOLOD Standalone, así que ``-o:`` podía terminar apuntando al
#: directorio de instalación de la propia herramienta. Los destinos que ya
#: llevan sufijo ``_Output`` (Pandora, BodySlide) no lo necesitan: su nombre no
#: colisiona con el de un tercero.
SKY_CLAW_MANAGED_DIR = "Sky-Claw"

#: Namespace de la FAMILIA DynDOLOD dentro del ``external_work_root`` admitido.
#: NO es un destino de herramienta: es el directorio que contiene a los dos
#: subroots exclusivos (``TexGen`` y ``DynDOLOD``). Nunca se pasa como ``-o:``
#: —una herramienta recibe su subroot, no la familia— y nunca es unidad
#: empaquetable: sus hijos pueden pertenecer a herramientas distintas.
DYNDOLOD_OUTPUT_ROOT = "DynDOLOD"

#: Subroot EXCLUSIVO de TexGen. Recibe ``-o:<external>/DynDOLOD/TexGen``.
DYNDOLOD_TEXGEN_SUBROOT_NAME = "TexGen"

#: Subroot EXCLUSIVO de DynDOLOD. Recibe ``-o:<external>/DynDOLOD/DynDOLOD``.
DYNDOLOD_TOOL_SUBROOT_NAME = "DynDOLOD"


class HerramientaDynDOLOD(enum.Enum):
    """Herramienta de la familia DynDOLOD, dueña de UN subroot exclusivo.

    Es el selector tipado con el que el runner pide su raíz de ``-o:``. Existe
    para que esa selección no dependa de una cadena arbitraria del caller: la
    única forma de nombrar un subroot es este enum, y ``raiz_de`` no puede
    devolver la raíz de la familia (ver :meth:`DynDOLODOutputLayout.raiz_de`).
    """

    TEXGEN = "TexGen"
    DYNDOLOD = "DynDOLOD"


@dataclasses.dataclass(frozen=True, slots=True)
class DynDOLODOutputLayout:
    """Derivación determinista del layout de salida bajo un ``external_work_root``.

    Tres paths, un solo origen. ``family_root`` es el namespace que CONTIENE a
    los dos subroots; ``texgen_root`` y ``dyndolod_root`` son hermanos y son los
    únicos que pueden viajar como ``-o:``. No hay ``dict[str, Path]`` ni tupla
    posicional: el nombre de cada campo es su contrato, y ``raiz_de`` sólo puede
    devolver los subroots de herramienta —nunca la familia—.
    """

    family_root: pathlib.Path
    texgen_root: pathlib.Path
    dyndolod_root: pathlib.Path

    def raiz_de(self, herramienta: HerramientaDynDOLOD) -> pathlib.Path:
        """Subroot exclusivo de ``herramienta``. Jamás ``family_root``."""
        if herramienta is HerramientaDynDOLOD.TEXGEN:
            return self.texgen_root
        if herramienta is HerramientaDynDOLOD.DYNDOLOD:
            return self.dyndolod_root
        # Fail-closed: un valor fuera del enum no tiene subroot asignable.
        raise ValueError(f"herramienta DynDOLOD desconocida: {herramienta!r}")  # pragma: no cover


def derivar_layout_de_dyndolod(*, external_work_root: pathlib.Path) -> DynDOLODOutputLayout:
    """Deriva el layout de salida del ``external_work_root`` YA admitido.

    Función PURA: no toca el filesystem, no crea directorios, no lee
    ``Config``/TOML/env, no infiere desde el juego y no tiene fallback al root
    legacy. Da por sentado que el caller ya resolvió la propiedad del root (P0
    de ADR 0011); admisión y binding viven en ``dyndolod_workspace``, no acá.

    El string de la familia y los de cada subroot son constantes de este
    módulo: la derivación existe UNA vez y el runner la consume, en vez de
    repartir los nombres por runner/servicio/tests.
    """
    base = pathlib.Path(external_work_root)
    family = base / DYNDOLOD_OUTPUT_ROOT
    return DynDOLODOutputLayout(
        family_root=family,
        texgen_root=family / DYNDOLOD_TEXGEN_SUBROOT_NAME,
        dyndolod_root=family / DYNDOLOD_TOOL_SUBROOT_NAME,
    )


def pandora_output_target(*, game: pathlib.Path | None) -> pathlib.Path | None:
    """Salida física única administrada, pasada por ``--output``.

    No admite override externo porque el mismo árbol se restaura
    transaccionalmente.
    """
    if game is None:
        return None
    return game.resolve() / PANDORA_OUTPUT_DIR


def bashed_patch_target(game: pathlib.Path | None) -> pathlib.Path | None:
    """Ruta física del artefacto de la etapa 6, o ``None`` si el juego no resuelve.

    ``bash.py`` corre con ``cwd=game_path`` y **sin ruta de salida en el
    comando** (caso (a) inalcanzable, caso (b) no aplicado): el plugin caería en el
    ``Data`` del juego. Que el destino fuera único y conocido es lo que habilitaba
    el snapshot/rollback de U-04 — **retirado con el camino headless** (ADR 0016
    §7.1): hoy nada escribe acá, y esta ruta sobrevive como destino del sensor de
    permisos del dominio físico. El post-check de artefacto de U-06 tampoco corre
    por acá: el veredicto de la etapa asistida se deriva de
    :func:`bashed_patch_en_overlay`, no de esta ruta.
    """
    if game is None:
        return None
    return game / "Data" / BASHED_PATCH_NAME


#: Nombre de la capa ``overwrite`` en :class:`ArtefactoEnOverlay`. Gana a todo mod.
CAPA_OVERWRITE = "overwrite"

#: Nombre de la capa del ``Data`` físico del juego. Es la de MENOR prioridad: en el
#: overlay de MO2 un mod siempre la pisa.
CAPA_DATA_JUEGO = "Data del juego"


@dataclasses.dataclass(frozen=True, slots=True)
class ArtefactoEnOverlay:
    """Dónde está (o debería estar) el artefacto dentro de la superposición del perfil.

    Attributes:
        ruta: la ruta física de la capa ganadora. Puede **no existir**: si ninguna
            capa lo provee se devuelve la del ``Data`` del juego, que es donde el
            veredicto ``ARTEFACTO_AUSENTE`` tiene sentido.
        capa: nombre de la capa de la que sale *ruta* (``overwrite``, el mod que lo
            provee, o ``Data del juego``).
        cobertura_completa: ``False`` cuando no se pudieron enumerar todas las capas
            (p. ej. el modlist del perfil no se pudo leer). Con ``False`` la AUSENCIA
            **no está probada**: se miró en ``overwrite`` y en ``Data``, no en los mods.
    """

    ruta: pathlib.Path
    capa: str
    cobertura_completa: bool


def bashed_patch_en_overlay(
    *,
    game: pathlib.Path | None,
    mo2: pathlib.Path | None,
    mods_dir: pathlib.Path | None,
    mods_habilitados: Sequence[str] | None,
) -> ArtefactoEnOverlay | None:
    """Resolver del ``Bashed Patch`` para la etapa ASISTIDA: la capa que gana en el overlay.

    La etapa 6 asistida verifica lo que construyó el operador **dentro de MO2**, donde la
    USVFS está viva. Ahí el patch puede aterrizar en ``overwrite/`` o en un mod de salida
    habilitado, y :func:`bashed_patch_target` —que modela la corrida spawneada, sin
    VFS— devolvería el ``Data`` físico y el veredicto diría ``ARTEFACTO_AUSENTE`` sobre
    un artefacto que el juego va a cargar. Este es el resolver de esa otra mitad.

    Orden de capas, de mayor a menor prioridad — el mismo criterio que
    ``mo2.ganadores`` y ``mod_effectivity``: ``overwrite`` gana a todo mod, los mods
    habilitados van en orden de prioridad CRECIENTE (el último gana), y el ``Data``
    físico es el fondo (un mod siempre lo pisa). Se devuelve la PRIMERA capa que tiene
    el archivo, que es exactamente la copia que el perfil carga.

    ``mods_habilitados`` es la tupla de ``vfs_attestation.read_enabled_mods``: este
    módulo no parsea el perfil ni nombra su archivo. ``None`` = no se pudo enumerar, y
    entonces la cobertura es parcial. La tupla vacía, en cambio, es una respuesta: no
    hay mods habilitados, así que ``overwrite`` + ``Data`` **son** el overlay completo.

    Falla cerrado sin lanzar: sin ``game`` no hay ni ``Data`` ni capa de fondo donde
    buscar, así que devuelve ``None``. Una capa ilegible se saltea (best-effort, como
    todo lo que corre alrededor del preflight); el efecto de saltearla es
    ``cobertura_completa=False`` solo si la capa era la de los mods.
    """
    if not isinstance(game, pathlib.Path):
        return None

    data_juego = game / "Data" / BASHED_PATCH_NAME
    capas: list[tuple[str, pathlib.Path]] = []
    if isinstance(mo2, pathlib.Path):
        capas.append((CAPA_OVERWRITE, mo2 / "overwrite" / BASHED_PATCH_NAME))
    completo = True
    if mods_habilitados is None:
        completo = False
    elif mods_habilitados:
        if isinstance(mods_dir, pathlib.Path):
            # ``read_enabled_mods`` devuelve prioridad CRECIENTE: se invierte para que
            # la primera capa probada sea la que el juego carga.
            for nombre in reversed(tuple(mods_habilitados)):
                if not nombre or nombre in (".", "..") or any(sep in nombre for sep in ("/", "\\", ":")):
                    completo = False
                    continue
                capas.append((nombre, mods_dir / nombre / BASHED_PATCH_NAME))
        else:
            completo = False
    capas.append((CAPA_DATA_JUEGO, data_juego))

    for capa, ruta in capas:
        # ``os.lstat`` no sigue enlaces; un enlace roto igual "existe" para el veredicto.
        # Captura ``FileNotFoundError`` (ausencia probada) y degrada ``completo = False``
        # si otro ``OSError`` (p. ej. PermissionError) o un enlace en la carpeta de la capa
        # impide la inspección confiable.
        try:
            os.lstat(ruta)
            st_padre = os.lstat(ruta.parent)
            if stat.S_ISLNK(st_padre.st_mode) or (getattr(st_padre, "st_file_attributes", 0) & 0x400):
                completo = False
                if capa == CAPA_OVERWRITE:
                    return ArtefactoEnOverlay(ruta=ruta, capa=capa, cobertura_completa=False)
                continue
        except FileNotFoundError:
            continue
        except OSError:
            completo = False
            if capa == CAPA_OVERWRITE:
                return ArtefactoEnOverlay(ruta=ruta, capa=capa, cobertura_completa=False)
            continue
        # Un acierto en ``overwrite`` es concluyente AUNQUE no se hayan podido
        # enumerar los mods: esa capa gana a todas, así que ninguna capa no leída
        # puede taparla. La cobertura parcial sólo importa cuando el ganador está
        # en una capa que otra podría estar tapando.
        return ArtefactoEnOverlay(
            ruta=ruta,
            capa=capa,
            cobertura_completa=completo or capa == CAPA_OVERWRITE,
        )
    return ArtefactoEnOverlay(ruta=data_juego, capa=CAPA_DATA_JUEGO, cobertura_completa=completo)


def synthesis_output_target(
    *,
    mo2: pathlib.Path | None,
    override: pathlib.Path | None,
    mods_dir: pathlib.Path | Callable[[], pathlib.Path | None] | None = None,
    administrada: bool = False,
) -> pathlib.Path | None:
    """Destino de Synthesis: el override del sandbox manda; si no, el de siempre.

    Synthesis **sí** recibe la ruta en su configuración (caso (b)), así que
    apuntar al ``overwrite`` es legítimo aunque el run sea standalone: la
    escritura es física, no redirigida. Se conserva el comportamiento histórico
    —``overwrite`` si existe, si no ``mods/Synthesis Output``—; lo que cambia es
    que deja de estar copiado en dos métodos que tenían que coincidir.

    ``override`` es el ``SandboxClone.overwrite_copy`` de T-27b: con él, el run
    sandboxeado escribe en el clon y no en el overwrite real.

    ``mo2`` es la raíz de DATOS de la instancia (no la instalación): el
    ``overwrite`` y el fallback ``mods/`` cuelgan de los datos. ``mods_dir`` es
    el MODS_DIR (puede ser un callable 0-arg que lo resuelve —evaluado SOLO en
    la rama mods, nunca cuando el ``overwrite`` existe y mods es
    irrelevante—). Manda sobre ``mo2/"mods"`` cuando se conoce, porque
    ``[Settings] mod_directory`` puede redefinir los mods fuera del árbol de
    datos; valores no-``Path`` (mocks) y ``None`` conservan el default
    histórico.

    ``administrada=True`` es el destino del backend brokered (ADR 0019 §2.3):
    ``<mods>/Sky-Claw Synthesis Output`` aunque exista ``overwrite``. El override
    del sandbox sigue mandando. Una sola función para los dos destinos a
    propósito: el runner y el preflight la llaman con el mismo flag, y dos
    resolvers separados volverían a ser el par de copias que U-01 parte 2 unificó.
    """
    if override is not None:
        return override
    if mo2 is None:
        return None
    if not administrada:
        overwrite = mo2 / "overwrite"
        if overwrite.exists():
            return overwrite
    if callable(mods_dir):
        mods_dir = mods_dir()
    base_mods = raiz_de_mods_de_synthesis(mo2=mo2, mods_dir=mods_dir)
    return base_mods / (SYNTHESIS_MANAGED_MOD_NAME if administrada else SYNTHESIS_MOD_NAME)


def raiz_de_mods_de_synthesis(*, mo2: pathlib.Path, mods_dir: object) -> pathlib.Path:
    """Raíz EFECTIVA de mods donde escribe Synthesis: el ``mods_dir`` resuelto o ``<mo2>/mods``.

    Fuente ÚNICA del fallback: la usan :func:`synthesis_output_target` (al construir el
    destino) y el guard bajo lock de Synthesis (al comparar el destino esperado contra el
    re-resuelto). Si cada lado aplicara su propio fallback, un default implícito y la misma
    carpeta declarada explícitamente se verían distintos (falso STALE, CodeRabbit #1183).
    """
    return mods_dir if isinstance(mods_dir, pathlib.Path) else mo2 / "mods"


def carpetas_de_salida_de_synthesis(
    *, data_root: pathlib.Path | None, mods_dir: pathlib.Path | None
) -> tuple[pathlib.Path, ...]:
    """Toda carpeta donde una corrida de Synthesis pudo dejar su salida (lado de la LECTURA).

    Es el conjunto de destinos de :func:`synthesis_output_target` en todas sus ramas: el
    ``overwrite``, el ``Synthesis Output`` histórico y la raíz administrada del backend
    brokered. La consume el guard de etapas previas de los LODs para descubrir los splits
    ``<Grupo>_N.esp`` que la etapa 9 exige habilitados: un destino que el resolver pueda
    devolver y esta lista no mire es un split que nadie exige (falso verde). El ancla
    ``test_las_carpetas_de_salida_cubren_todo_destino_posible`` recorre las ramas del
    resolver y exige igualdad con este conjunto.

    Sin ``mods_dir`` resuelto se usa ``<data_root>/mods``, el MISMO fallback que aplica el
    resolver: si la lista lo omitiera, los destinos de esa rama quedarían sin escanear.
    """
    carpetas: list[pathlib.Path] = []
    if isinstance(data_root, pathlib.Path):
        carpetas.append(data_root / "overwrite")
    base_mods = mods_dir if isinstance(mods_dir, pathlib.Path) else None
    if base_mods is None and isinstance(data_root, pathlib.Path):
        base_mods = data_root / "mods"
    if base_mods is not None:
        carpetas.append(base_mods / SYNTHESIS_MOD_NAME)
        carpetas.append(base_mods / SYNTHESIS_MANAGED_MOD_NAME)
    return tuple(carpetas)


def bodyslide_output_root(*, game: pathlib.Path | None) -> pathlib.Path | None:
    """Raíz EXCLUSIVA de Sky-Claw para la salida de BodySlide.

    "Exclusiva" no es un adjetivo suelto: nada más que ``run_bodyslide_batch``
    crea contenido acá (a diferencia de ``mods/`` o ``game/``, que sí son
    compartidos). Esa propiedad es la que ``rollback_reconciler`` usa para
    descubrir destinos por escaneo en vez de declararlos a mano — ver
    :mod:`sky_claw.local.tools.rollback_reconciler`.
    """
    if game is None:
        return None
    return game.resolve() / BODYSLIDE_OUTPUT_DIR


def bodyslide_output_target(*, game: pathlib.Path | None, group: str) -> pathlib.Path | None:
    """Salida física administrada de BodySlide: un subárbol propio POR GRUPO.

    Un directorio único compartido entre grupos violaría la propiedad que
    :class:`~sky_claw.local.tools._dir_rollback.DirectoryRollback` exige (*"la
    herramienta regenera el target por completo"*): ``-b <group>`` sólo
    (re)escribe las mallas de ESE grupo, así que un rebuild de ``"CBBE"``
    sobre un directorio compartido descartaría lo que ya existía de ``"3BA"``
    al restaurar/descartar el backup. Un subárbol por grupo hace que cada
    corrida sea, para su propio target, exactamente la propiedad que el
    move-aside necesita.

    ``group`` llega ya validado (patrón + rechazo de ``"."``/``".."`` como
    componente completo, PR de U-04) por ``AsyncToolRegistry.execute()`` vía
    ``BodySlideBatchParams`` antes de llegar acá — pero esta función es
    pública y nada en su firma impide un llamador futuro que la invoque sin
    pasar por ese validador. Defensa en profundidad (review CodeRabbit, PR
    #430): revalida ``"."``/``".."`` como valor completo y separadores de ruta
    ANTES de construir el target, con el mismo comportamiento de error que ya
    usa esta función para ``game=None`` (``None``, no una excepción).
    """
    if group in (".", "..") or "/" in group or "\\" in group:
        return None
    root = bodyslide_output_root(game=game)
    if root is None:
        return None
    return root / group


def dyndolod_legacy_recovery_target(*, game: pathlib.Path | None) -> pathlib.Path | None:
    """``LEGACY_RECOVERY_ONLY_TARGET``: ``<game>/Sky-Claw/DynDOLOD``.

    **Rol inequívoco: recovery, nunca producción.** Un productor nuevo NO usa,
    mueve, adopta ni pasa este path como ``-o:``. Su único consumidor es el
    reconciliador de arranque, que necesita derivar el destino histórico
    ``<game>/Sky-Claw/DynDOLOD/textures`` para restaurar un backup de move-aside
    huérfano (predicado cerrado de ADR 0011 §2.9). El layout productivo es
    :func:`derivar_layout_de_dyndolod`.

    El nombre lo dice a propósito: hasta PR-2 esta función era
    ``dyndolod_output_target`` y el default del runner; llamarla "output target"
    invitaba a un camino productivo que PR-2 elimina. El árbol legacy queda
    intacto: no se migra, no se borra, no se adopta y no se le crean
    ``DirectoryRollback`` nuevos.
    """
    if game is None:
        return None
    return game.resolve() / SKY_CLAW_MANAGED_DIR / DYNDOLOD_OUTPUT_ROOT
