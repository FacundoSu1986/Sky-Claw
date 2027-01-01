"""Lector único del overlay de ``grass/``: qué caché de pasto ve el juego a través de MO2.

**Por qué existe (plan Grass Cache, PR-B, invariante I-4).** Cada pregunta sobre la caché se
contestaba leyendo ``<raíz>/Grass`` a mano, con dos defectos que el plan registró:

* **mayúsculas** (#13): NGIO crea ``Grass``, el rig tiene ``grass`` y el CI corre en Linux, donde
  ``Grass`` y ``grass`` son carpetas distintas. La carpeta se busca sin distinguir mayúsculas,
  igual que la extensión de cada artefacto y el nombre del mod.
* **estacionales** (#14): con Seasons of Skyrim, GCH 1.0.3 lee ``<celda>.WIN.cgid`` (y SPR, SUM,
  AUT) **sin** fallback al normal, y en modo normal lee solo ``<celda>.cgid``. Una caché solo
  estacional no es una caché normal y no puede pasar el guard de la etapa 8.

**El overlay.** Los proveedores de ``grass/`` son las carpetas que USVFS monta sobre
``Data/Grass``: la de cada mod habilitado en ``modlist.txt``, en prioridad creciente, y la del
``overwrite`` al final (MO2 la pone por encima de todo mod; «último gana»). El ``Data/Grass``
físico del juego y los BSA no se leen todavía (preflight, PR-C).

**Fail-closed.** Un ``modlist.txt`` malformado cuenta como «sin mods habilitados» y una carpeta
ilegible como vacía: «no lo pude leer» nunca es «hay caché».

Este módulo no importa ``vfs``; ``read_enabled_mods`` se importa al usarlo, para que el worker VFS
pueda importar :func:`carpeta_grass` sin arrastrar más dependencias.
"""

from __future__ import annotations

import enum
import os
import pathlib
import re
import stat
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final

from sky_claw.app.security.links import reparse_tag_or_zero
from sky_claw.local.mo2.grass_consumo import GCH_DLL_REL, resolver_carpeta_de_mod
from sky_claw.local.tools.grass_cache_safety import EXTENSIONES_CACHE
from sky_claw.local.tools.grass_ini import _inspeccionar_cadena_existente_sin_enlaces

__all__ = [
    "TABLA_I2",
    "Artefacto",
    "ClaseProveedorGrass",
    "InventarioGrass",
    "ProveedorClasificado",
    "ProveedorGrass",
    "VeredictoI2",
    "carpeta_grass",
    "carpeta_grass_estricta",
    "clasificar",
    "clasificar_proveedores_de_grass",
    "ganador_del_overlay",
    "capas_gch_fisicas",
    "hay_cache_de_pasto_visible",
    "inventariar",
    "mod_que_provee",
    "proveedores_de_grass",
]

#: Grafía con la que NGIO crea la carpeta (F0-E3): la ruta que va a existir si todavía no está.
CARPETA_GRASS = "Grass"

#: Sufijos de estación de GCH 1.0.3 (mapa 1 WIN, 2 SPR, 3 SUM, 4 AUT), en minúscula.
_ESTACIONES = ("win", "spr", "sum", "aut")


class Artefacto(enum.Enum):
    """Vocabulario cerrado de lo que NGIO/GCH dejan en ``grass/``."""

    NORMAL = "normal"  # <celda>.cgid — lo que GCH lee sin Seasons
    ESTACIONAL = "estacional"  # <celda>.WIN.cgid etc. — lo que GCH lee con Seasons
    DGID = "dgid"  # celdas sin pasto que NGIO marcó
    FAIL = "fail"  # contador de intentos de una celda que no terminó


#: Nombre de celda de NGIO, ``<Worldspace>x<X>y<Y>`` (``"Grass\\%sx%04dy%04d.cgid"``). Es la misma
#: forma que ``grass_cache_runner._WS_DE_ARTEFACTO``: NGIO ignora un ``.cgid`` sin coordenadas
#: parseables, así que un nombre que no la cumple no es caché (review #1125).
_CELDA = re.compile(r"^.+x-?\d+y-?\d+$", re.IGNORECASE)

#: Centinela de "NO se proveyó una captura". ``None`` significa AUSENCIA PROBADA
#: de ``modlist.txt`` (``capturar_perfil`` ya miró el disco): jamás debe caer en
#: el fallback por ruta, que releería el archivo (lección C-01 de #1170).
_SIN_MODLIST = object()


def _estacion(nombre: str) -> str | None:
    """``"WIN"`` para ``x.WIN.cgid``; ``None`` si el ``.cgid`` es normal."""
    base = nombre[: -len(".cgid")]
    _, punto, sufijo = base.rpartition(".")
    if punto and sufijo.lower() in _ESTACIONES:
        return sufijo.upper()
    return None


def clasificar(nombre: str) -> Artefacto | None:
    """Tipo de artefacto por nombre, sin distinguir mayúsculas; ``None`` si no es de la caché.

    El tallo tiene que ser un nombre de celda de NGIO (sin el sufijo de estación, si lo hay):
    ``foo.cgid`` o ``<celda>.extra.cgid`` no son caché aunque terminen en ``.cgid``.
    """
    tallo, punto, extension = nombre.rpartition(".")
    if not punto:
        return None
    extension = extension.lower()
    if extension == "cgid":
        estacion = _estacion(nombre)
        celda = tallo[: -(len(estacion) + 1)] if estacion else tallo
        if not _CELDA.match(celda):
            return None
        return Artefacto.ESTACIONAL if estacion else Artefacto.NORMAL
    if not _CELDA.match(tallo):
        return None
    if extension == "dgid":
        return Artefacto.DGID
    if extension == "fail":
        return Artefacto.FAIL
    return None


def carpeta_grass(base: pathlib.Path) -> pathlib.Path:
    """La carpeta ``grass/`` de ``base`` con su grafía real, o ``base/Grass`` si no existe.

    ``base`` es el ``overwrite`` o la carpeta de un mod. Un archivo llamado ``grass`` no es la
    carpeta. Un error de lectura de ``base`` (distinto de «no existe») cae a la grafía de NGIO:
    quien lea después esa ruta ve el mismo error.
    """
    try:
        return carpeta_grass_estricta(base)
    except OSError:
        return base / CARPETA_GRASS


def carpeta_grass_estricta(base: pathlib.Path) -> pathlib.Path:
    """Como :func:`carpeta_grass`, pero un error al listar ``base`` (distinto de «no existe») se propaga.

    El overlay la usa para no confundir «no pude listar el mod» con «el mod no trae ``grass/``»
    (y desde PR-L también el embudo y la activación de Grass Cache, que no pueden leer «ilegible» como «vacío»):
    en un sistema que distingue mayúsculas, ``base/Grass`` puede no existir aunque exista
    ``base/grass`` (review #1125).
    """
    try:
        with os.scandir(base) as entradas:
            for entrada in entradas:
                if entrada.name.lower() == "grass" and entrada.is_dir(follow_symlinks=False):
                    return pathlib.Path(entrada.path)
    except (FileNotFoundError, NotADirectoryError):
        pass
    return base / CARPETA_GRASS


#: Alias de compatibilidad (PR-L): el nombre privado anterior sigue resolviendo a la misma función.
_carpeta_grass_estricta = carpeta_grass_estricta


@dataclass(frozen=True, slots=True)
class InventarioGrass:
    """Cuántos artefactos REALES hay en una carpeta ``grass/``, por tipo.

    Un ``.cgid`` cuenta solo si es archivo regular (no enlace, no carpeta) y no vacío: un
    placeholder de una corrida fallida o un enlace colgado también se llaman ``*.cgid``.
    """

    normales: int = 0
    estacionales: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    dgid: int = 0
    fail: int = 0

    @property
    def tiene_cache_normal(self) -> bool:
        return self.normales > 0


def inventariar(carpeta: pathlib.Path) -> InventarioGrass:
    """Inventario de ``carpeta`` (una ``grass/`` ya resuelta). Ausente o ilegible ⇒ vacío."""
    normales = dgid = fail = 0
    estacionales: dict[str, int] = {}
    try:
        with os.scandir(carpeta) as entradas:
            for entrada in entradas:
                tipo = clasificar(entrada.name)
                if tipo is None or not entrada.is_file(follow_symlinks=False):
                    continue
                if tipo in (Artefacto.NORMAL, Artefacto.ESTACIONAL):
                    if entrada.stat(follow_symlinks=False).st_size <= 0:
                        continue
                    if tipo is Artefacto.NORMAL:
                        normales += 1
                    else:
                        estacion = _estacion(entrada.name) or ""
                        estacionales[estacion] = estacionales.get(estacion, 0) + 1
                elif tipo is Artefacto.DGID:
                    dgid += 1
                else:
                    fail += 1
    except OSError:
        return InventarioGrass()
    return InventarioGrass(normales=normales, estacionales=MappingProxyType(estacionales), dgid=dgid, fail=fail)


@dataclass(frozen=True, slots=True)
class ProveedorGrass:
    """Una carpeta ``grass/`` que USVFS monta sobre ``Data/Grass``."""

    origen: str  # "mod" | "overwrite"
    mod: str | None
    carpeta: pathlib.Path
    #: ``False`` si no se pudo mirar (permisos, I/O): puede tapar a los de menos prioridad, así que
    #: quien recorra el overlay tiene que cortar ahí (fail-closed), no saltearlo.
    legible: bool = True


def _es_carpeta_real(ruta: pathlib.Path) -> bool:
    """¿``ruta`` es una carpeta de verdad? Sin seguir enlaces ni junctions (review #1125).

    «No existe» es ``False``; cualquier otro ``OSError`` se propaga: «no lo pude mirar».
    """
    try:
        info = ruta.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    return stat.S_ISDIR(info.st_mode) and not reparse_tag_or_zero(info)


def _proveedor(origen: str, mod: str | None, base: pathlib.Path | None) -> ProveedorGrass | None:
    """El proveedor de ``base`` (carpeta del mod o ``overwrite``), ilegible si no se pudo mirar."""
    if base is None:
        return None
    grass = base / CARPETA_GRASS
    try:
        if not _es_carpeta_real(base):
            return None
        grass = carpeta_grass_estricta(base)
        if not _es_carpeta_real(grass):
            return None
    except OSError:
        return ProveedorGrass(origen=origen, mod=mod, carpeta=grass, legible=False)
    return ProveedorGrass(origen=origen, mod=mod, carpeta=grass)


def _mods_habilitados(modlist_txt: pathlib.Path | None, modlist_bytes: bytes | None | object) -> tuple[str, ...]:
    """Mods habilitados en prioridad creciente, por la primitiva canónica. Un perfil ambiguo LANZA.

    Es el único punto de este módulo que lee el ``modlist.txt`` (censo de lectores de
    ``read_enabled_mods``). ``modlist_bytes`` es la captura autenticada (P0-C) o ``None``
    (ausencia probada); ``_SIN_MODLIST`` lee ``modlist_txt`` del disco.

    Raises:
        VfsAttestationError: el perfil no es afirmable (un mod repetido, bytes inválidos).
    """
    from sky_claw.local.mo2.vfs_attestation import parsear_modlist_bytes, read_enabled_mods

    if isinstance(modlist_bytes, bytes):
        return parsear_modlist_bytes(modlist_bytes)
    if modlist_bytes is None or modlist_txt is None:
        return ()
    return read_enabled_mods(modlist_txt)


def proveedores_de_grass(
    *,
    modlist_txt: pathlib.Path | None,
    mods_dir: pathlib.Path | None,
    overwrite_dir: pathlib.Path | None,
    modlist_bytes: bytes | None | object = _SIN_MODLIST,
) -> tuple[ProveedorGrass, ...]:
    """Proveedores de ``grass/`` en prioridad creciente: mods habilitados y el ``overwrite`` al final.

    Aparecen los que tienen una carpeta ``grass/`` real (cualquier grafía; un enlace no cuenta) y,
    marcados ``legible=False``, los que no se pudieron mirar: nunca se descartan en silencio.

    ``modlist_bytes`` es la captura AUTENTICADA del perfil (P0-C): cuando se
    provee, los mods habilitados salen de ``parsear_modlist_bytes`` sobre esos
    bytes y NO se vuelve a leer ``modlist.txt`` (cero TOCTOU). ``None`` declara
    ausencia probada ⇒ sin mods; el centinela ``_SIN_MODLIST`` conserva el
    camino histórico por ruta para todos los callers existentes.
    """
    from sky_claw.local.mo2.vfs_attestation import VfsAttestationError

    habilitados: tuple[str, ...] = ()
    if modlist_bytes is _SIN_MODLIST and (modlist_txt is None or mods_dir is None):
        habilitados = ()
    else:
        try:
            habilitados = _mods_habilitados(modlist_txt, modlist_bytes)
        except VfsAttestationError:
            habilitados = ()
    # modlist_bytes is None ⇒ ausencia probada: NO hay fallback a disco.

    proveedores: list[ProveedorGrass] = []
    if mods_dir is not None:
        for nombre in habilitados:
            try:
                carpeta_mod = resolver_carpeta_de_mod(mods_dir, nombre)
            except OSError:
                proveedores.append(
                    ProveedorGrass(origen="mod", mod=nombre, carpeta=mods_dir / nombre / CARPETA_GRASS, legible=False)
                )
                continue
            proveedor = _proveedor("mod", nombre, carpeta_mod)
            if proveedor is not None:
                proveedores.append(proveedor)
    proveedor = _proveedor("overwrite", None, overwrite_dir)
    if proveedor is not None:
        proveedores.append(proveedor)
    return tuple(proveedores)


def hay_cache_de_pasto_visible(
    *,
    modlist_txt: pathlib.Path | None,
    mods_dir: pathlib.Path | None,
    overwrite_dir: pathlib.Path | None,
    modlist_bytes: bytes | None | object = _SIN_MODLIST,
) -> bool:
    """¿El overlay EXPONE al menos un ``.cgid`` NORMAL real?

    Es la única pregunta «¿hay caché de pasto visible?» del repo: la usan el guard de la etapa 8
    y la advertencia de Grass Cache Helper NG de ``setup_tools``, así las dos contestan lo mismo.
    Una caché solo estacional no cuenta.

    Se evalúa el GANADOR de cada ruta (review #1125): MO2 expone el archivo del proveedor de más
    prioridad, así que un ``.cgid`` vacío (o una carpeta con ese nombre) en un mod de más
    prioridad o en el ``overwrite`` tapa al válido de abajo. La ruta se compara sin mayúsculas.

    Se recorre de MAYOR a menor prioridad: la primera aparición de una ruta es su ganador. Un
    proveedor que no se puede leer puede tapar cualquier ruta de los de abajo, así que el
    recorrido se corta ahí (fail-closed); los ganadores ya decididos por encima de él siguen
    siendo ciertos, porque nada de menos prioridad los tapa (review #1125).
    """
    proveedores = proveedores_de_grass(
        modlist_txt=modlist_txt,
        mods_dir=mods_dir,
        overwrite_dir=overwrite_dir,
        modlist_bytes=modlist_bytes,
    )
    ganadores: dict[str, bool] = {}
    for proveedor in reversed(proveedores):
        if not proveedor.legible:
            break
        try:
            with os.scandir(proveedor.carpeta) as entradas:
                propios = {
                    entrada.name.lower(): (
                        entrada.is_file(follow_symlinks=False) and entrada.stat(follow_symlinks=False).st_size > 0
                    )
                    for entrada in entradas
                    if clasificar(entrada.name) is Artefacto.NORMAL
                }
        except OSError:
            break
        for ruta, valido in propios.items():
            ganadores.setdefault(ruta, valido)
    return any(ganadores.values())


# ---------------------------------------------------------------------------------------------------
# PR-D — tabla I-2: el ``grass/`` del clon de generación tiene que ser exactamente el ``overwrite``
# ---------------------------------------------------------------------------------------------------
#
# NGIO, cuando arranca sin progreso (NEW/REBUILD), hace ``remove()`` de cada ``.cgid``/``.dgid``/``.fail``
# que ve en ``Data/Grass`` a través de USVFS; en RESUME saltea las celdas que ya ve resueltas. Las dos
# cosas solo son seguras si NGIO no ve otra cosa que el ``overwrite``: cualquier otro proveedor es un
# archivo del usuario al alcance del borrado (o una celda que el certificado no va a inventariar).
#
# A diferencia de :func:`proveedores_de_grass` (una pregunta de LECTURA, donde «no lo pude leer» es «sin
# caché»), acá la pregunta es de BORRADO y todo lo incierto bloquea: un enlace (USVFS lo sigue y NGIO
# borraría en el destino), una carpeta ilegible o un perfil ambiguo.


class ClaseProveedorGrass(enum.Enum):
    """Vocabulario cerrado de proveedores de ``grass/`` para el clon de generación."""

    OVERWRITE = "overwrite"  # donde NGIO escribe; lo inventaría y respalda grass_cache_safety
    MOD_DE_CACHE_PROPIO = "mod_de_cache_propio"  # ``SkyClaw - Grass Cache [<P>]`` con solo sus entradas
    MOD_SOLO_CACHE = "mod_solo_cache"  # mod tercero con únicamente ``grass/`` (y ``meta.ini``)
    MOD_DE_CACHE_AJENO = "mod_de_cache_ajeno"  # ``SkyClaw - Grass Cache [<Q>]`` habilitado en P
    MOD_HIBRIDO = "mod_hibrido"  # ``grass/`` más plugins, BSA, DLL, assets o INIs
    ENLACE = "enlace"  # symlink/junction en la cadena de ``grass/`` o dentro de ella
    ILEGIBLE = "ilegible"  # no se pudo mirar (permisos, I/O, perfil ambiguo)
    DATA_FISICO = "data_fisico"  # artefactos en el ``Data/Grass`` real del juego


class VeredictoI2(enum.Enum):
    """Qué hace el ritual con un proveedor."""

    PERMITIDO = "permitido"
    EXCLUIBLE = "excluible"  # se apaga SOLO en el clon; el mod del usuario no se toca
    BLOQUEANTE = "bloqueante"  # el ritual no arranca: el operador tiene que resolverlo


#: Tabla congelada (igualdad literal en ``tests/test_grass_overlay.py``).
TABLA_I2: Final[Mapping[ClaseProveedorGrass, VeredictoI2]] = MappingProxyType(
    {
        ClaseProveedorGrass.OVERWRITE: VeredictoI2.PERMITIDO,
        ClaseProveedorGrass.MOD_DE_CACHE_PROPIO: VeredictoI2.EXCLUIBLE,
        ClaseProveedorGrass.MOD_SOLO_CACHE: VeredictoI2.EXCLUIBLE,
        ClaseProveedorGrass.MOD_DE_CACHE_AJENO: VeredictoI2.BLOQUEANTE,
        ClaseProveedorGrass.MOD_HIBRIDO: VeredictoI2.BLOQUEANTE,
        ClaseProveedorGrass.ENLACE: VeredictoI2.BLOQUEANTE,
        ClaseProveedorGrass.ILEGIBLE: VeredictoI2.BLOQUEANTE,
        ClaseProveedorGrass.DATA_FISICO: VeredictoI2.BLOQUEANTE,
    }
)

#: Entradas de primer nivel de un mod que trae SOLO caché (comparación sin mayúsculas).
_ENTRADAS_SOLO_CACHE: Final[frozenset[str]] = frozenset({"grass", "meta.ini"})

#: Lo que ``Init()`` de NGIO borra de ``Data/Grass`` al arrancar sin progreso: TODO archivo con
#: estas extensiones, por extensión y sin mirar el nombre. Sale de la única definición del contrato
#: de arranque (``grass_cache_safety.EXTENSIONES_CACHE``), la misma que inventaría y respalda el
#: ``overwrite``. I-2 pregunta qué puede BORRAR NGIO, no qué caché CONSUME:
#: ``foo.cgid`` no es caché para :func:`clasificar`, pero NGIO lo borra igual. Reverificar si cambia
#: la versión fijada de NGIO-NG.
EXTENSIONES_BORRADAS_POR_NGIO: Final[frozenset[str]] = frozenset(EXTENSIONES_CACHE)


@dataclass(frozen=True, slots=True)
class ProveedorClasificado:
    """Un proveedor de ``grass/`` con su clase I-2 y un mensaje accionable en español."""

    clase: ClaseProveedorGrass
    origen: str  # "data" | "mod" | "overwrite" | "modlist"
    mod: str | None
    ruta: pathlib.Path
    mensaje: str

    @property
    def veredicto(self) -> VeredictoI2:
        return TABLA_I2[self.clase]


def _es_enlace(info: os.stat_result) -> bool:
    """Symlink o reparse point (junction, Cloud Files...): fail-closed, cualquier tag cuenta."""
    return stat.S_ISLNK(info.st_mode) or bool(reparse_tag_or_zero(info))


def _entrada_sin_mayusculas(base: pathlib.Path, nombre: str, *, unica: bool = False) -> os.DirEntry[str] | None:
    """La entrada ``nombre`` de ``base`` sin distinguir mayúsculas. «No existe» es ``None``; otro error lanza."""
    buscado = nombre.lower()
    encontrada = None
    try:
        with os.scandir(base) as entradas:
            for entrada in entradas:
                if entrada.name.lower() != buscado:
                    continue
                if not unica:
                    return entrada
                if encontrada is not None:
                    raise OSError(f"Ruta ambigua en '{base}': hay dos entradas para '{nombre}'")
                encontrada = entrada
    except (FileNotFoundError, NotADirectoryError):
        return None
    return encontrada


def _lo_borra_ngio(nombre: str) -> bool:
    """¿NGIO borra este archivo al arrancar sin progreso? Solo la extensión, sin distinguir mayúsculas."""
    _, punto, extension = nombre.rpartition(".")
    return bool(punto) and f".{extension.lower()}" in EXTENSIONES_BORRADAS_POR_NGIO


def _recorrer_grass(carpeta: pathlib.Path) -> tuple[int, pathlib.Path | None]:
    """Cuenta los archivos que NGIO borraría bajo ``carpeta``, sin seguir enlaces.

    Devuelve ``(artefactos, enlace)``: el primer enlace encontrado corta el recorrido. Cuenta TODO
    archivo de :data:`EXTENSIONES_BORRADAS_POR_NGIO`, vacío o no y tenga o no nombre de celda: NGIO
    lo borra igual. ``OSError`` se propaga.
    """
    artefactos = 0
    pendientes = [carpeta]
    while pendientes:
        actual = pendientes.pop()
        with os.scandir(actual) as entradas:
            for entrada in entradas:
                info = entrada.stat(follow_symlinks=False)
                if _es_enlace(info):
                    return artefactos, pathlib.Path(entrada.path)
                if stat.S_ISDIR(info.st_mode):
                    pendientes.append(pathlib.Path(entrada.path))
                elif stat.S_ISREG(info.st_mode) and _lo_borra_ngio(entrada.name):
                    artefactos += 1
    return artefactos, None


@dataclass(frozen=True, slots=True)
class _Escaneo:
    estado: str  # "ausente" | "sin_artefactos" | "con_artefactos" | "enlace" | "ilegible"
    ruta: pathlib.Path
    detalle: str = ""


def _escanear_base(base: pathlib.Path) -> _Escaneo:
    """Qué hay en el ``grass/`` (cualquier grafía) de ``base``: un mod, el ``overwrite`` o ``Data``."""
    try:
        info_base = base.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return _Escaneo("ausente", base)
    except OSError as exc:
        return _Escaneo("ilegible", base, str(exc))
    try:
        entrada = _entrada_sin_mayusculas(base, CARPETA_GRASS)
        if entrada is None:
            return _Escaneo("ausente", base / CARPETA_GRASS)
        grass = pathlib.Path(entrada.path)
        info = entrada.stat(follow_symlinks=False)
        if _es_enlace(info_base):
            return _Escaneo("enlace", base, f"'{base}' es un enlace y trae '{entrada.name}/'")
        if _es_enlace(info):
            return _Escaneo("enlace", grass, f"'{grass}' es un enlace")
        if not stat.S_ISDIR(info.st_mode):
            return _Escaneo("ausente", grass)
        artefactos, enlace = _recorrer_grass(grass)
    except OSError as exc:
        return _Escaneo("ilegible", base, str(exc))
    if enlace is not None:
        return _Escaneo("enlace", enlace, f"'{enlace}' es un enlace dentro de '{grass}'")
    return _Escaneo("con_artefactos" if artefactos else "sin_artefactos", grass, f"{artefactos} artefactos")


def _contenido_es(carpeta: pathlib.Path, permitidas: frozenset[str]) -> bool:
    """¿Las entradas de primer nivel de ``carpeta`` están todas en ``permitidas`` (sin mayúsculas) y no son enlaces?"""
    with os.scandir(carpeta) as entradas:
        for entrada in entradas:
            if entrada.name.lower() not in permitidas or _es_enlace(entrada.stat(follow_symlinks=False)):
                return False
    return True


def _es_mod_de_cache_legitimo(carpeta: pathlib.Path) -> bool:
    """¿El mod publicado trae solo lo que publica PR-K/PR-L (``grass/``, manifiesto, INIs de consumo)?

    ``meta.ini`` se admite porque MO2 lo crea al abrir el mod. Cualquier otra cosa (un plugin, un BSA,
    una DLL, assets) lo vuelve híbrido: apagarlo a ciegas cambiaría más que la caché.
    """
    from sky_claw.local.mo2.grass_consumo import _INIS_DE_CONSUMO
    from sky_claw.local.tools.grass_manifiesto import NOMBRE_MANIFIESTO_GRASS

    if not _contenido_es(carpeta, frozenset({"grass", "meta.ini", "skse", NOMBRE_MANIFIESTO_GRASS.lower()})):
        return False
    skse = _entrada_sin_mayusculas(carpeta, "SKSE")
    if skse is None:
        return True
    if not skse.is_dir(follow_symlinks=False) or not _contenido_es(pathlib.Path(skse.path), frozenset({"plugins"})):
        return False
    plugins = _entrada_sin_mayusculas(pathlib.Path(skse.path), "Plugins")
    if plugins is None:
        return True
    if not plugins.is_dir(follow_symlinks=False):
        return False
    consumo = frozenset(nombre.lower() for nombre in _INIS_DE_CONSUMO)
    return _contenido_es(pathlib.Path(plugins.path), consumo)


def _nombres_de_cache(perfil: str) -> tuple[str | None, str, str]:
    """(mod propio en minúsculas o ``None``, prefijo y sufijo de los mods de caché, en minúsculas).

    Identidad de MO2 (#838): ``lower()`` y nunca ``casefold()``, que uniría ``Straße`` con ``Strasse``
    (NTFS los distingue) y tomaría la caché de otro perfil por la propia.
    """
    from sky_claw.local.tools import grass_publicacion as gp

    try:
        propio: str | None = gp.nombre_del_mod(perfil).lower()
    except ValueError:
        propio = None
    return propio, gp._PREFIJO_DEL_MOD.lower(), gp._SUFIJO_DEL_MOD.lower()


def _es_mod_de_cache(nombre: str, perfil: str) -> bool:
    """¿``nombre`` es un mod de caché de Sky-Claw (el propio ``[P]`` o el de otro perfil ``[Q]``)?"""
    propio, prefijo, sufijo = _nombres_de_cache(perfil)
    clave = nombre.lower()
    return clave == propio or (clave.startswith(prefijo) and clave.endswith(sufijo))


def _clasificar_mod_de_cache_sin_artefactos(
    nombre: str, carpeta: pathlib.Path, escaneo: _Escaneo, perfil: str
) -> ProveedorClasificado:
    """Un ``[P]``/``[Q]`` sin artefactos: misma tabla que con caché, sin inspeccionar a través de un enlace.

    ``_escanear_base`` responde ``ausente`` sin mirar la raíz cuando no hay ``grass/``: acá la raíz
    enlazada (symlink o junction) o ilegible se decide antes de listar su contenido.
    """
    try:
        raiz = _Escaneo("enlace", carpeta, f"'{carpeta}' es un enlace") if _es_enlace(carpeta.lstat()) else escaneo
    except OSError as exc:
        raiz = _Escaneo("ilegible", carpeta, str(exc))
    proveedor = _por_escaneo("mod", nombre, raiz, f"El mod '{nombre}'")
    return proveedor if proveedor is not None else _clasificar_mod(nombre, carpeta, escaneo, perfil)


def _clasificar_mod(nombre: str, carpeta: pathlib.Path, escaneo: _Escaneo, perfil: str) -> ProveedorClasificado:
    propio, prefijo, sufijo = _nombres_de_cache(perfil)
    clave = nombre.lower()
    try:
        if clave == propio:
            legitimo = _es_mod_de_cache_legitimo(carpeta)
            clase = ClaseProveedorGrass.MOD_DE_CACHE_PROPIO if legitimo else ClaseProveedorGrass.MOD_HIBRIDO
        elif clave.startswith(prefijo) and clave.endswith(sufijo):
            clase = ClaseProveedorGrass.MOD_DE_CACHE_AJENO
        elif _contenido_es(carpeta, _ENTRADAS_SOLO_CACHE):
            clase = ClaseProveedorGrass.MOD_SOLO_CACHE
        else:
            clase = ClaseProveedorGrass.MOD_HIBRIDO
    except OSError as exc:
        return ProveedorClasificado(
            ClaseProveedorGrass.ILEGIBLE,
            "mod",
            nombre,
            carpeta,
            f"No pude inspeccionar el mod '{nombre}', que trae una caché de pasto ({exc}): revisá sus permisos.",
        )
    mensajes = {
        ClaseProveedorGrass.MOD_DE_CACHE_PROPIO: f"'{nombre}' es la caché publicada de este perfil: se apaga solo en el clon.",
        ClaseProveedorGrass.MOD_SOLO_CACHE: f"'{nombre}' trae solo una caché de pasto: se apaga solo en el clon.",
        ClaseProveedorGrass.MOD_DE_CACHE_AJENO: (
            f"'{nombre}' es la caché de pasto de OTRO perfil y está habilitada en '{perfil}': deshabilitala en MO2 "
            "antes de generar (cada perfil usa solo su propia caché)."
        ),
        ClaseProveedorGrass.MOD_HIBRIDO: (
            f"'{nombre}' trae una carpeta '{escaneo.ruta.name}/' con caché de pasto y además otros archivos (plugins, "
            "assets o INIs): NGIO borraría esa caché al generar y apagarlo en el clon cambiaría el juego. Mové su "
            f"carpeta '{escaneo.ruta.name}/' a un mod aparte, o deshabilitá '{nombre}' en MO2, y volvé a intentar."
        )
        if escaneo.estado == "con_artefactos"
        else (
            f"'{nombre}' es la caché publicada de este perfil, ya sin caché, y trae otros archivos además de sus INIs "
            "de consumo de NGIO y de Grass Cache Helper NG: apagarlo en el clon cambiaría el juego y dejarlo prendido "
            "metería esos INIs en la generación. Quitá los archivos ajenos de ese mod, o deshabilitá "
            f"'{nombre}' en MO2, y volvé a intentar."
        ),
    }
    return ProveedorClasificado(clase, "mod", nombre, carpeta, mensajes[clase])


def _por_escaneo(origen: str, nombre: str | None, escaneo: _Escaneo, que: str) -> ProveedorClasificado | None:
    """Clase común de enlaces e ilegibles; ``None`` si el escaneo no es ninguno de los dos."""
    if escaneo.estado == "enlace":
        return ProveedorClasificado(
            ClaseProveedorGrass.ENLACE,
            origen,
            nombre,
            escaneo.ruta,
            f"{que}: {escaneo.detalle}. NGIO borraría a través del enlace: reemplazalo por una carpeta real.",
        )
    if escaneo.estado == "ilegible":
        return ProveedorClasificado(
            ClaseProveedorGrass.ILEGIBLE,
            origen,
            nombre,
            escaneo.ruta,
            f"{que}: no pude leer '{escaneo.ruta}' ({escaneo.detalle}); sin saber qué caché hay no se genera.",
        )
    return None


def clasificar_proveedores_de_grass(
    *,
    perfil: str,
    modlist_txt: pathlib.Path,
    mods_dir: pathlib.Path,
    overwrite_dir: pathlib.Path,
    game_path: pathlib.Path | None,
    modlist_bytes: bytes | None | object = _SIN_MODLIST,
    mods_excluidos: Iterable[str] = (),
) -> tuple[ProveedorClasificado, ...]:
    """Proveedores de ``grass/`` del perfil, clasificados por la tabla I-2. Solo lectura.

    Orden: ``Data`` físico, mods habilitados en prioridad creciente y ``overwrite``. Un proveedor sin
    artefactos de celda no aparece (NGIO no tiene nada que leer ni borrar ahí), salvo un mod de caché de
    Sky-Claw (``[P]``/``[Q]``): sus INIs de consumo cambian la generación aunque no traiga caché. ``perfil`` es el perfil
    de ORIGEN: define cuál es el mod de caché propio (``SkyClaw - Grass Cache [<perfil>]``), también
    cuando se clasifica el ``modlist.txt`` del clon. ``mods_excluidos`` son los ``conflicting_mods`` que
    el ritual apaga en el clon antes de generar: no se montan, así que no cuentan (identidad ``lower()``).
    """
    from sky_claw.local.mo2.vfs_attestation import VfsAttestationError

    proveedores: list[ProveedorClasificado] = []

    if game_path is not None:
        try:
            entrada = _entrada_sin_mayusculas(game_path, "Data")
            data = pathlib.Path(entrada.path) if entrada is not None else game_path / "Data"
            escaneo = _escanear_base(data)
        except OSError as exc:
            escaneo = _Escaneo("ilegible", game_path, str(exc))
        proveedor = _por_escaneo("data", None, escaneo, "El Data del juego")
        if proveedor is not None:
            proveedores.append(proveedor)
        elif escaneo.estado == "con_artefactos":
            proveedores.append(
                ProveedorClasificado(
                    ClaseProveedorGrass.DATA_FISICO,
                    "data",
                    None,
                    escaneo.ruta,
                    f"Hay caché de pasto suelta en el Data real del juego ('{escaneo.ruta}', {escaneo.detalle}): "
                    "NGIO la borraría al generar. Movela a un mod de MO2 (o borrala si no la usás) y volvé a intentar.",
                )
            )

    try:
        habilitados = _mods_habilitados(modlist_txt, modlist_bytes)
    except (VfsAttestationError, OSError) as exc:
        proveedores.append(
            ProveedorClasificado(
                ClaseProveedorGrass.ILEGIBLE,
                "modlist",
                None,
                modlist_txt,
                f"No pude afirmar qué mods habilita '{modlist_txt}' ({exc}): sin eso no se sabe qué caché ve NGIO.",
            )
        )
        habilitados = ()

    excluidos = frozenset(nombre.lower() for nombre in mods_excluidos)
    for nombre in habilitados:
        if nombre.lower() in excluidos:
            continue
        try:
            carpeta = resolver_carpeta_de_mod(mods_dir, nombre)
        except OSError as exc:
            proveedores.append(
                ProveedorClasificado(
                    ClaseProveedorGrass.ILEGIBLE,
                    "mod",
                    nombre,
                    mods_dir / nombre,
                    f"No pude inspeccionar el mod '{nombre}' ({exc}): revisá sus permisos.",
                )
            )
            continue
        if carpeta is None:
            continue
        escaneo = _escanear_base(carpeta)
        proveedor = _por_escaneo("mod", nombre, escaneo, f"El mod '{nombre}'")
        if proveedor is not None:
            proveedores.append(proveedor)
        elif escaneo.estado == "con_artefactos":
            proveedores.append(_clasificar_mod(nombre, carpeta, escaneo, perfil))
        elif _es_mod_de_cache(nombre, perfil):
            # Sin artefactos NGIO no tiene nada que borrar, pero los INIs de consumo del mod de caché
            # siguen en el overlay del clon (D2 y ``SetGrassLoadCreate``): decide la identidad.
            proveedores.append(_clasificar_mod_de_cache_sin_artefactos(nombre, carpeta, escaneo, perfil))

    escaneo = _escanear_base(overwrite_dir)
    proveedor = _por_escaneo("overwrite", None, escaneo, "El overwrite de MO2")
    if proveedor is not None:
        proveedores.append(proveedor)
    elif escaneo.estado == "con_artefactos":
        proveedores.append(
            ProveedorClasificado(
                ClaseProveedorGrass.OVERWRITE,
                "overwrite",
                None,
                escaneo.ruta,
                "El overwrite es donde NGIO escribe; su caché la inventaría y respalda el arranque.",
            )
        )
    return tuple(proveedores)


def _resolver_sin_enlaces(base: pathlib.Path, partes: tuple[str, ...]) -> pathlib.Path | None:
    """``base/partes`` sin distinguir mayúsculas; ``None`` si falta un tramo. Un enlace en la cadena LANZA.

    La cadena incluye la propia ``base`` (raíz de la capa: overwrite, carpeta del mod o ``Data``): un
    ``scandir`` sobre una raíz enlazada enumeraría el destino del enlace.
    """
    _inspeccionar_cadena_existente_sin_enlaces(base)
    actual = base
    for indice, parte in enumerate(partes):
        entrada = _entrada_sin_mayusculas(actual, parte, unica=True)
        if entrada is None:
            return None
        info = entrada.stat(follow_symlinks=False)
        if _es_enlace(info):
            raise OSError(f"'{entrada.path}' es un enlace: no se sigue")
        ultimo = indice == len(partes) - 1
        if not (stat.S_ISREG(info.st_mode) if ultimo else stat.S_ISDIR(info.st_mode)):
            return None
        actual = pathlib.Path(entrada.path)
    return actual


def capas_gch_fisicas(data_root: pathlib.Path, game_path: pathlib.Path | None) -> tuple[str, ...]:
    """Capas con DLL que ningún toggle apaga, incluso si hoy un mod tapa la de Data.

    La raíz de MO2 es la de la instancia, independiente de mods_dir. Sin juego
    configurado (controlador portable) solo se conoce overwrite.
    """
    capas = []
    for base, capa in ((data_root, "overwrite"), (game_path, "Data")):
        if base is None:
            continue
        if not base.is_absolute() or ".." in base.parts:
            raise OSError(f"Raíz de {capa} ambigua: {base}")
        if _resolver_sin_enlaces(base, (capa, *GCH_DLL_REL)) is not None:
            capas.append(capa)
    return tuple(capas)


def mod_que_provee(
    rels: Sequence[pathlib.PurePosixPath],
    *,
    modlist_txt: pathlib.Path,
    mods_dir: pathlib.Path,
    omitir: Callable[[str], bool] = lambda _nombre: False,
) -> tuple[str, pathlib.Path] | None:
    """El mod habilitado de mayor prioridad que trae alguno de ``rels``, con la ruta real del archivo.

    Sólo mira ``mods/`` (ni ``overwrite`` ni ``Data``). ``omitir`` deja afuera mods por nombre. Un enlace en la
    cadena o un perfil ambiguo LANZAN, igual que en :func:`ganador_del_overlay`.
    """
    for nombre in reversed(_mods_habilitados(modlist_txt, _SIN_MODLIST)):
        if omitir(nombre):
            continue
        for rel in rels:
            if (ruta := _resolver_sin_enlaces(mods_dir, (nombre, *rel.parts))) is not None:
                return nombre, ruta
    return None


def ganador_del_overlay(
    rel: pathlib.PurePosixPath,
    *,
    modlist_txt: pathlib.Path,
    mods_dir: pathlib.Path,
    overwrite_dir: pathlib.Path,
    game_path: pathlib.Path | None,
    modlist_bytes: bytes | None | object = _SIN_MODLIST,
) -> pathlib.Path | None:
    """El archivo ``rel`` que gana en el overlay: ``overwrite``, mods de mayor a menor prioridad y ``Data``.

    Sin distinguir mayúsculas y sin seguir enlaces: un enlace en la cadena o un perfil ambiguo LANZAN
    (``OSError``/``VfsAttestationError``) para que el caller falle cerrado. ``None``: nadie lo provee.
    Cuando se provee ``modlist_bytes`` (captura autenticada), no se relee ``modlist_txt`` de disco.
    """
    partes = rel.parts
    ganador = _resolver_sin_enlaces(overwrite_dir.parent, (overwrite_dir.name, *partes))
    if ganador is not None:
        return ganador
    for nombre in reversed(_mods_habilitados(modlist_txt, modlist_bytes)):
        ganador = _resolver_sin_enlaces(mods_dir, (nombre, *partes))
        if ganador is not None:
            return ganador
    if game_path is None:
        return None
    return _resolver_sin_enlaces(game_path, ("Data", *partes))
