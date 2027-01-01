"""Preflight de Grass Cache (PR-C — NGIO + GCH + Seasons).

Evalúa en modo solo lectura las precondiciones duras antes de iniciar el ritual
de generación de caché de pasto (``GrassCacheService.generate`` — antes del
fence — y ``GrassCacheService.analyze_prerequisites``).

Vocabulario cerrado de bloqueos (:class:`BloqueoPreflightGrass`):

1. ``grass_cache_fixes_presente``: ``Grass Cache Fixes.esp`` habilitado en
   ``plugins.txt`` o ``Grass Cache Fixes.{esp,bsa}`` presente en ``Data`` /
   mods habilitados / ``overwrite`` (conflicto duro: ``.bsa`` con ``.gid`` vacíos).
2. ``flag_alternativo_presente``: ``PrecacheGrass.txt.txt`` junto a
   ``SkyrimSE.exe`` (NGIO lo abre como fallback y enmascara el progreso).
3. ``ngio_ausente``: falta ``SKSE/Plugins/NGIO-NG.dll`` o ``GrassControl.dll``
   en ``Data`` / mods habilitados / ``overwrite``.
4. ``skse_ausente``: falta ``skse64_loader.exe`` o la DLL de runtime de SKSE
   compatible con el ejecutable del juego en ``game_path``.
5. ``address_library_ausente``: falta ``SKSE/Plugins/versionlib-*.bin`` (AE) o
   ``version-<ver>.bin`` (SE) en ``Data`` / mods habilitados / ``overwrite``.
6. ``juego_en_ejecucion``: ``SkyrimSE.exe`` o ``skse64_loader.exe`` activo.
7. ``ini_globales`` (decisión D3 — HOLD bloqueante): ``LocalSettings=false``
   en el perfil o perfil sin INIs locales propios (MO2 usaría My Games).
8. ``runtime_no_soportado``: ejecutable ausente, VR o runtime no listado en
   ``skse_catalog.SKSE_RELEASES`` (familia 64-bit SE/AE).
9. ``plugin_activo_sin_proveedor`` (#1154): un plugin activo (``read_enabled_plugins``,
   el mismo conjunto que el worker exige en el Data virtual) no está en ``Data`` ni
   en un mod habilitado y no excluido ni en ``overwrite``. Caso típico: su único
   proveedor está en ``conflicting_mods`` y el clon lo pierde.
10. ``proveedor_grass_no_excluible`` (PR-D, invariante I-2): un mod habilitado u
    ``overwrite`` aporta ``grass/`` y la tabla I-2 lo marca BLOQUEANTE (mod híbrido,
    mod de caché de otro perfil, enlace o ilegible). El mod de caché propio legítimo
    y los mods solo-caché son EXCLUIBLES (el ritual los apaga en el clon) y no bloquean.
11. ``cache_fisico_en_data`` (PR-D, I-2): hay caché de pasto en el ``Data`` real del
    juego (o ``Data/Grass`` es un enlace o no se puede leer). NGIO la borraría al
    generar y MO2 no la aísla por perfil.

Además clasifica Seasons of Skyrim (``seasons_presente ⇒ plan_estacional``) y
resume la caché física en ``Data/Grass`` (reutilizando ``grass_overlay`` para
respetar la invariante I-4; el bloqueo lo decide la tabla I-2) y archivos ``.bsa``.

Propiedad fail-closed: un enlace (symlink/junction), un archivo corrupto o un
``OSError`` de lectura nunca producen un falso verde.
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
from typing import Any, Final

import psutil

from sky_claw.app.security.links import path_present, reparse_tag_or_zero
from sky_claw.app.security.path_validator import PathViolationError, assert_safe_component
from sky_claw.local.discovery.scanner import (
    read_skyrim_version,
    skse_dll_game_version,
    skyrim_version_matches,
)
from sky_claw.local.mo2.grass_consumo import resolver_carpeta_de_mod
from sky_claw.local.mo2.grass_overlay import (
    VeredictoI2,
    carpeta_grass,
    clasificar_proveedores_de_grass,
    inventariar,
)
from sky_claw.local.mo2.vfs_attestation import (
    VfsAttestationError,
    read_enabled_mods,
    read_enabled_plugins,
)
from sky_claw.local.tools.grass_cache_safety import (
    PRECACHE_FLAG_ALTERNATIVO,
    ruta_del_flag_alternativo,
)
from sky_claw.local.tools.seasons_ini import SeasonsIniError, parsear_seasons_ini
from sky_claw.local.tools.skse_catalog import SkseRelease, resolve_skse_release

__all__ = [
    "ESTACIONES_POR_DEFECTO",
    "BloqueoDetectado",
    "BloqueoPreflightGrass",
    "CacheFisicoDataInfo",
    "ContextoPreflightGrass",
    "ResultadoPreflightGrass",
    "ejecutar_preflight_grass",
]

#: Las cuatro estaciones canónicas de GCH 1.0.3 / Seasons of Skyrim (F0-E7).
ESTACIONES_POR_DEFECTO: Final[tuple[str, ...]] = ("WIN", "SPR", "SUM", "AUT")

#: Nombres de archivos que delatan a Grass Cache Fixes (conflicto duro).
_GRASS_CACHE_FIXES_PLUGIN: Final[str] = "grass cache fixes.esp"
_GRASS_CACHE_FIXES_ARCHIVOS: Final[frozenset[str]] = frozenset({"grass cache fixes.esp", "grass cache fixes.bsa"})

#: DLLs válidas de NGIO en ``SKSE/Plugins/`` (sin distinguir mayúsculas).
_NGIO_DLLS: Final[tuple[str, ...]] = ("ngio-ng.dll", "grasscontrol.dll")

#: Patrón estricto para los binarios de Address Library (SE: ``version-1-5-97-0.bin``,
#: AE: ``versionlib-1-6-1170-0.bin`` o variantes ``versionlib-*.bin``).
_RE_ADDRESS_LIBRARY_SE: Final[re.Pattern[str]] = re.compile(r"^version-\d+(?:-\d+)+\.bin$", re.IGNORECASE)

#: DLLs de SKSE en la raíz del juego que NO son el DLL de runtime.
_SKSE_NON_RUNTIME_DLLS: Final[frozenset[str]] = frozenset({"skse64_steam_loader.dll", "skse_steam_loader.dll"})

#: Procesos del juego que bloquean el arranque del precache.
_PROCESOS_JUEGO: Final[frozenset[str]] = frozenset({"skyrimse.exe", "skse64_loader.exe"})

#: BSAs base del juego/DLCs en ``Data/`` físico que se omiten del reporte informativo para evitar ruido.
_BSAS_VANILLA_DATA: Final[frozenset[str]] = frozenset(
    {
        "skyrim - animations.bsa",
        "skyrim - interface.bsa",
        "skyrim - meshes0.bsa",
        "skyrim - meshes1.bsa",
        "skyrim - misc.bsa",
        "skyrim - patch.bsa",
        "skyrim - shaders.bsa",
        "skyrim - sounds.bsa",
        "skyrim - textures0.bsa",
        "skyrim - textures1.bsa",
        "skyrim - textures2.bsa",
        "skyrim - textures3.bsa",
        "skyrim - textures4.bsa",
        "skyrim - textures5.bsa",
        "skyrim - textures6.bsa",
        "skyrim - textures7.bsa",
        "skyrim - textures8.bsa",
        "skyrim - voices_en0.bsa",
        "dawnguard.bsa",
        "hearthfires.bsa",
        "dragonborn.bsa",
    }
)

_VALORES_TRUE: Final[frozenset[str]] = frozenset({"true", "1"})
_VALORES_FALSE: Final[frozenset[str]] = frozenset({"false", "0"})


class _EnlaceDetectadoError(OSError):
    """Se encontró un symlink, junction o reparse point donde se exige ruta física real."""


class BloqueoPreflightGrass(enum.Enum):
    """Vocabulario cerrado de bloqueos del preflight de Grass Cache (PR-C)."""

    GRASS_CACHE_FIXES_PRESENTE = "grass_cache_fixes_presente"
    FLAG_ALTERNATIVO_PRESENTE = "flag_alternativo_presente"
    NGIO_AUSENTE = "ngio_ausente"
    SKSE_AUSENTE = "skse_ausente"
    ADDRESS_LIBRARY_AUSENTE = "address_library_ausente"
    JUEGO_EN_EJECUCION = "juego_en_ejecucion"
    INI_GLOBALES = "ini_globales"
    RUNTIME_NO_SOPORTADO = "runtime_no_soportado"
    PLUGIN_ACTIVO_SIN_PROVEEDOR = "plugin_activo_sin_proveedor"
    PROVEEDOR_GRASS_NO_EXCLUIBLE = "proveedor_grass_no_excluible"
    CACHE_FISICO_EN_DATA = "cache_fisico_en_data"
    REQUIERE_PASADAS_ESTACIONALES = "requiere_pasadas_estacionales"


@dataclass(frozen=True, slots=True)
class BloqueoDetectado:
    """Bloqueo individual del preflight con mensaje accionable en español."""

    codigo: BloqueoPreflightGrass
    mensaje: str
    detalle: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "codigo": self.codigo.value,
            "mensaje": self.mensaje,
            "detalle": self.detalle,
        }


@dataclass(frozen=True, slots=True)
class CacheFisicoDataInfo:
    """Resumen informativo de caché detectada en ``Data/Grass`` físico del juego."""

    presente: bool
    normales: int = 0
    estacionales: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    dgid: int = 0
    fail: int = 0
    ruta: str | None = None
    ilegible: bool = False
    detalle: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "presente": self.presente,
            "normales": self.normales,
            "estacionales": dict(self.estacionales),
            "dgid": self.dgid,
            "fail": self.fail,
            "ruta": self.ruta,
            "ilegible": self.ilegible,
            "detalle": self.detalle,
        }


@dataclass(frozen=True, slots=True)
class ContextoPreflightGrass:
    """Rutas de solo lectura de la instalación MO2 y del juego a auditar."""

    game_path: pathlib.Path
    install_root: pathlib.Path
    data_root: pathlib.Path
    mods_dir: pathlib.Path
    profile_name: str
    overwrite_dir: pathlib.Path | None = None
    #: Mods que el ritual deshabilita SOLO en el clon (``conflicting_mods``): no se montan en la
    #: generación, así que no cuentan como capas. Identidad sin mayúsculas con ``lower()`` (#838).
    mods_excluidos: tuple[str, ...] = ()

    @property
    def profile_dir(self) -> pathlib.Path:
        return self.data_root / "profiles" / self.profile_name

    @property
    def modlist_txt(self) -> pathlib.Path:
        return self.profile_dir / "modlist.txt"

    @property
    def plugins_txt(self) -> pathlib.Path:
        return self.profile_dir / "plugins.txt"

    @property
    def overwrite_efectivo(self) -> pathlib.Path:
        return self.overwrite_dir if self.overwrite_dir is not None else self.data_root / "overwrite"


@dataclass(frozen=True, slots=True)
class ResultadoPreflightGrass:
    """Veredicto estructurado y serializable del preflight de Grass Cache."""

    bloqueos: tuple[BloqueoDetectado, ...] = ()
    seasons_presente: bool = False
    plan_estacional: bool = False
    estaciones_plan: tuple[str, ...] = ()
    runtime_version: str | None = None
    skse_dll_esperado: str | None = None
    cache_fisico_data: CacheFisicoDataInfo = field(default_factory=lambda: CacheFisicoDataInfo(presente=False))
    bsas_detectados: tuple[str, ...] = ()
    advertencias: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return len(self.bloqueos) == 0

    @property
    def codigos_de_bloqueo(self) -> tuple[str, ...]:
        return tuple(b.codigo.value for b in self.bloqueos)

    def resumen_bloqueos(self) -> str:
        if not self.bloqueos:
            return ""
        partes = [f"[{b.codigo.value}] {b.mensaje}" for b in self.bloqueos]
        return "Preflight de Grass Cache bloqueado: " + "; ".join(partes)

    def to_dict(self) -> dict[str, Any]:
        if not self.ok:
            status = "red"
        elif self.advertencias:
            status = "yellow"
        else:
            status = "green"
        checks: list[dict[str, Any]] = [
            {
                "name": b.codigo.value,
                "status": "red",
                "summary": b.mensaje,
                "details": [b.detalle] if b.detalle else [],
            }
            for b in self.bloqueos
        ]
        for adv in self.advertencias:
            checks.append(
                {
                    "name": "advertencia_grass",
                    "status": "yellow",
                    "summary": adv,
                    "details": [],
                }
            )
        return {
            "ok": self.ok,
            "disponible": True,
            "status": status,
            "blocks_mutations": not self.ok,
            "checks": checks,
            "bloqueos": [b.to_dict() for b in self.bloqueos],
            "codigos_bloqueo": list(self.codigos_de_bloqueo),
            "seasons_presente": self.seasons_presente,
            "plan_estacional": self.plan_estacional,
            "estaciones_plan": list(self.estaciones_plan),
            "runtime_version": self.runtime_version,
            "skse_dll_esperado": self.skse_dll_esperado,
            "cache_fisico_data": self.cache_fisico_data.to_dict(),
            "bsas_detectados": list(self.bsas_detectados),
            "advertencias": list(self.advertencias),
        }


@dataclass(frozen=True, slots=True)
class _CapaInspeccion:
    """Una capa del overlay efectivo en prioridad creciente (``data`` → ``mod`` → ``overwrite``)."""

    origen: str
    etiqueta: str
    ruta: pathlib.Path


# ---------------------------------------------------------------------------
# Primitivas de inspección física fail-closed (sin seguir enlaces ni junctions)
# ---------------------------------------------------------------------------


def _inspeccionar_lstat(ruta: pathlib.Path) -> os.stat_result | None:
    """``lstat`` que devuelve ``None`` solo si no existe y rechaza enlaces/reparse points."""
    try:
        info = ruta.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    if stat.S_ISLNK(info.st_mode) or reparse_tag_or_zero(info) != 0:
        raise _EnlaceDetectadoError(f"{ruta} es un enlace o reparse point; no se sigue (fail-closed).")
    return info


def _es_carpeta_real(ruta: pathlib.Path) -> bool:
    info = _inspeccionar_lstat(ruta)
    return info is not None and stat.S_ISDIR(info.st_mode)


def _es_archivo_regular_real(ruta: pathlib.Path) -> bool:
    info = _inspeccionar_lstat(ruta)
    return info is not None and stat.S_ISREG(info.st_mode)


def _buscar_entrada_sin_mayusculas(
    carpeta: pathlib.Path,
    nombre: str,
    *,
    es_dir: bool,
) -> pathlib.Path | None:
    """Busca un hijo directo sin distinguir mayúsculas, rechazando enlaces y propagando ``OSError``."""
    if not _es_carpeta_real(carpeta):
        return None
    buscado = nombre.lower()
    with os.scandir(carpeta) as entradas:
        for entrada in entradas:
            if entrada.name.lower() != buscado:
                continue
            candidato = pathlib.Path(entrada.path)
            if es_dir:
                if _es_carpeta_real(candidato):
                    return candidato
            elif _es_archivo_regular_real(candidato):
                return candidato
    return None


def _resolver_subruta_real(
    base: pathlib.Path,
    partes: Sequence[str],
    *,
    archivo_final: bool = True,
) -> pathlib.Path | None:
    """Desciende por ``partes`` sin distinguir mayúsculas y sin seguir enlaces."""
    actual: pathlib.Path | None = base
    for tramo in partes[:-1]:
        if actual is None:
            return None
        actual = _buscar_entrada_sin_mayusculas(actual, tramo, es_dir=True)
    if actual is None:
        return None
    return _buscar_entrada_sin_mayusculas(actual, partes[-1], es_dir=not archivo_final)


def _listar_hijos_reales(carpeta: pathlib.Path) -> list[tuple[str, pathlib.Path]]:
    """Lista archivos regulares reales directos de ``carpeta`` (enlaces fallan cerrado)."""
    if not _es_carpeta_real(carpeta):
        return []
    archivos: list[tuple[str, pathlib.Path]] = []
    with os.scandir(carpeta) as entradas:
        for entrada in entradas:
            candidato = pathlib.Path(entrada.path)
            info = _inspeccionar_lstat(candidato)
            if info is not None and stat.S_ISREG(info.st_mode):
                archivos.append((entrada.name, candidato))
    return archivos


# ---------------------------------------------------------------------------
# Capas del overlay (prioridad creciente: Data < mods habilitados < overwrite)
# ---------------------------------------------------------------------------


def _recolectar_capas(
    contexto: ContextoPreflightGrass,
) -> tuple[tuple[_CapaInspeccion, ...], pathlib.Path | None, tuple[str, ...]]:
    """Arma las capas legibles en prioridad creciente y recoge errores de inspección fail-closed."""
    capas: list[_CapaInspeccion] = []
    errores: list[str] = []
    capa_data: pathlib.Path | None = None

    try:
        capa_data = _buscar_entrada_sin_mayusculas(contexto.game_path, "Data", es_dir=True)
        if capa_data is not None:
            capas.append(_CapaInspeccion(origen="data", etiqueta="Data", ruta=capa_data))
    except OSError as exc:
        errores.append(f"Data físico ({contexto.game_path}): {exc}")

    # Mods habilitados del perfil vía primitiva canónica `read_enabled_mods` (prioridad creciente).
    try:
        if _es_archivo_regular_real(contexto.modlist_txt):
            nombres_de_mods = read_enabled_mods(contexto.modlist_txt)
        else:
            # Sin modlist.txt legible no se sabe qué monta MO2: nunca equivale a un perfil sin mods.
            errores.append(
                f"modlist.txt ({contexto.modlist_txt}): ausente o no es un archivo regular; no se pueden verificar las capas de mods"
            )
            nombres_de_mods = ()
    except (VfsAttestationError, OSError) as exc:
        errores.append(f"modlist.txt ({contexto.modlist_txt}): {exc}")
        nombres_de_mods = ()

    if nombres_de_mods:
        try:
            mods_dir_ok = _es_carpeta_real(contexto.mods_dir)
        except OSError as exc:
            errores.append(f"mods_dir ({contexto.mods_dir}): {exc}")
            mods_dir_ok = False
        if mods_dir_ok:
            excluidos = {nombre.lower() for nombre in contexto.mods_excluidos}
            for nombre_mod in nombres_de_mods:
                if nombre_mod.lower() in excluidos:
                    continue
                try:
                    carpeta_mod = resolver_carpeta_de_mod(contexto.mods_dir, nombre_mod)
                    if carpeta_mod is not None and _es_carpeta_real(carpeta_mod):
                        capas.append(_CapaInspeccion(origen="mod", etiqueta=nombre_mod, ruta=carpeta_mod))
                except OSError as exc:
                    errores.append(f"mod '{nombre_mod}': {exc}")

    try:
        if _es_carpeta_real(contexto.overwrite_efectivo):
            capas.append(_CapaInspeccion(origen="overwrite", etiqueta="overwrite", ruta=contexto.overwrite_efectivo))
    except OSError as exc:
        errores.append(f"overwrite ({contexto.overwrite_efectivo}): {exc}")

    return tuple(capas), capa_data, tuple(errores)


# ---------------------------------------------------------------------------
# Chequeos individuales
# ---------------------------------------------------------------------------


def _chequear_grass_cache_fixes(
    contexto: ContextoPreflightGrass,
    capas: Sequence[_CapaInspeccion],
    capa_data: pathlib.Path | None,
    errores_capas: Sequence[str],
) -> BloqueoDetectado | None:
    # 1. Revisar plugins.txt del perfil (case-insensitive, fail-closed ante corrupción/enlaces).
    try:
        if _es_archivo_regular_real(contexto.plugins_txt):
            plugins_activos = read_enabled_plugins(contexto.plugins_txt, game_data_dir=capa_data)
            if _GRASS_CACHE_FIXES_PLUGIN in plugins_activos:
                return BloqueoDetectado(
                    codigo=BloqueoPreflightGrass.GRASS_CACHE_FIXES_PRESENTE,
                    mensaje=(
                        "Grass Cache Fixes.esp está habilitado en plugins.txt: entra en conflicto "
                        "directo con NGIO/GCH (su .bsa contiene .gid vacíos). Deshabilitalo antes de generar."
                    ),
                    detalle=str(contexto.plugins_txt),
                )
    except (VfsAttestationError, OSError) as exc:
        return BloqueoDetectado(
            codigo=BloqueoPreflightGrass.GRASS_CACHE_FIXES_PRESENTE,
            mensaje=(
                "No se pudo leer plugins.txt para descartar Grass Cache Fixes (fail-closed). "
                "Revisá el archivo del perfil antes de generar."
            ),
            detalle=str(exc),
        )

    # 2. Revisar archivos físicos de MAYOR a menor prioridad: se nombra la capa que gana en MO2.
    errores_locales: list[str] = list(errores_capas)
    for capa in reversed(capas):
        try:
            with os.scandir(capa.ruta) as entradas:
                for entrada in entradas:
                    if entrada.name.lower() in _GRASS_CACHE_FIXES_ARCHIVOS:
                        return BloqueoDetectado(
                            codigo=BloqueoPreflightGrass.GRASS_CACHE_FIXES_PRESENTE,
                            mensaje=(
                                f"Se detectó '{entrada.name}' en {capa.origen}:{capa.etiqueta}: "
                                "Grass Cache Fixes entra en conflicto duro con el caché de pasto. "
                                "Deshabilitalo antes de generar."
                            ),
                            detalle=str(pathlib.Path(entrada.path)),
                        )
        except OSError as exc:
            errores_locales.append(f"{capa.origen}:{capa.etiqueta}: {exc}")

    if errores_locales:
        return BloqueoDetectado(
            codigo=BloqueoPreflightGrass.GRASS_CACHE_FIXES_PRESENTE,
            mensaje=(
                "No se pudieron inspeccionar todas las capas del perfil para descartar Grass Cache Fixes "
                "(fail-closed). Revisá enlaces, permisos o modlist.txt."
            ),
            detalle="; ".join(errores_locales),
        )
    return None


def _chequear_flag_alternativo(game_path: pathlib.Path) -> BloqueoDetectado | None:
    alternativo = ruta_del_flag_alternativo(game_path)
    try:
        if path_present(alternativo):
            return BloqueoDetectado(
                codigo=BloqueoPreflightGrass.FLAG_ALTERNATIVO_PRESENTE,
                mensaje=(
                    f"Existe el flag alternativo '{PRECACHE_FLAG_ALTERNATIVO}' en {game_path}: "
                    "NGIO lo abre cuando falta PrecacheGrass.txt y deja a GCH fuera de modo generación. "
                    "Cerrá el juego y borrá o renombrá ese archivo."
                ),
                detalle=str(alternativo),
            )
        if _es_carpeta_real(game_path):
            buscado = PRECACHE_FLAG_ALTERNATIVO.lower()
            with os.scandir(game_path) as entradas:
                for entrada in entradas:
                    if entrada.name.lower() == buscado:
                        return BloqueoDetectado(
                            codigo=BloqueoPreflightGrass.FLAG_ALTERNATIVO_PRESENTE,
                            mensaje=(
                                f"Existe el flag alternativo '{entrada.name}' en {game_path}: "
                                "cerrá el juego y eliminá ese archivo antes de generar."
                            ),
                            detalle=entrada.path,
                        )
    except OSError as exc:
        return BloqueoDetectado(
            codigo=BloqueoPreflightGrass.FLAG_ALTERNATIVO_PRESENTE,
            mensaje=(
                f"No se pudo verificar la ausencia de '{PRECACHE_FLAG_ALTERNATIVO}' en {game_path} (fail-closed)."
            ),
            detalle=str(exc),
        )
    return None


def _chequear_runtime(
    game_path: pathlib.Path,
    *,
    version_reader: Callable[[pathlib.Path], str],
) -> tuple[BloqueoDetectado | None, str | None, SkseRelease | None]:
    try:
        skyrim_exe = _buscar_entrada_sin_mayusculas(game_path, "SkyrimSE.exe", es_dir=False)
    except OSError as exc:
        return (
            BloqueoDetectado(
                codigo=BloqueoPreflightGrass.RUNTIME_NO_SOPORTADO,
                mensaje=f"No se pudo inspeccionar el ejecutable de Skyrim en {game_path} (fail-closed).",
                detalle=str(exc),
            ),
            None,
            None,
        )

    if skyrim_exe is None:
        es_vr = False
        try:
            es_vr = _buscar_entrada_sin_mayusculas(game_path, "SkyrimVR.exe", es_dir=False) is not None
        except OSError:
            es_vr = False
        mensaje = (
            "Skyrim VR no está soportado para la generación de caché de pasto."
            if es_vr
            else f"No se encontró SkyrimSE.exe en {game_path}: runtime no soportado o ruta inválida."
        )
        return (
            BloqueoDetectado(
                codigo=BloqueoPreflightGrass.RUNTIME_NO_SOPORTADO,
                mensaje=mensaje,
                detalle=str(game_path),
            ),
            None,
            None,
        )

    try:
        version = version_reader(skyrim_exe).strip()
    except (OSError, RuntimeError, ValueError) as exc:
        return (
            BloqueoDetectado(
                codigo=BloqueoPreflightGrass.RUNTIME_NO_SOPORTADO,
                mensaje=f"No se pudo leer la versión PE de {skyrim_exe.name} (fail-closed).",
                detalle=str(exc),
            ),
            None,
            None,
        )

    release = resolve_skse_release(version) if version else None
    if release is None or not release.dll_name.lower().startswith("skse64_"):
        return (
            BloqueoDetectado(
                codigo=BloqueoPreflightGrass.RUNTIME_NO_SOPORTADO,
                mensaje=(
                    f"Runtime de Skyrim no soportado ({version or 'desconocido'}): "
                    "el catálogo de SKSE/NGIO requiere una versión SE/AE 64-bit soportada."
                ),
                detalle=f"exe={skyrim_exe}, version={version!r}",
            ),
            version or None,
            None,
        )

    return None, version, release


def _chequear_skse(
    game_path: pathlib.Path,
    *,
    runtime_version: str | None,
    release_esperado: SkseRelease | None,
) -> BloqueoDetectado | None:
    try:
        loader = _buscar_entrada_sin_mayusculas(game_path, "skse64_loader.exe", es_dir=False)
        if loader is None:
            return BloqueoDetectado(
                codigo=BloqueoPreflightGrass.SKSE_AUSENTE,
                mensaje=f"Falta skse64_loader.exe en {game_path}: SKSE64 es obligatorio para NGIO.",
                detalle=str(game_path),
            )
        archivos = _listar_hijos_reales(game_path)
    except OSError as exc:
        return BloqueoDetectado(
            codigo=BloqueoPreflightGrass.SKSE_AUSENTE,
            mensaje=f"No se pudo inspeccionar la instalación de SKSE en {game_path} (fail-closed).",
            detalle=str(exc),
        )

    dlls_runtime = [
        nombre
        for nombre, _ruta in archivos
        if nombre.lower().startswith("skse64_")
        and nombre.lower().endswith(".dll")
        and nombre.lower() not in _SKSE_NON_RUNTIME_DLLS
    ]
    if not dlls_runtime:
        return BloqueoDetectado(
            codigo=BloqueoPreflightGrass.SKSE_AUSENTE,
            mensaje=f"Falta la DLL de runtime de SKSE64 (skse64_*.dll) junto a skse64_loader.exe en {game_path}.",
            detalle=str(game_path),
        )

    if runtime_version and release_esperado is not None:
        # El loader carga la DLL por su nombre exacto: un backup (`skse64_old_1_6_1170.dll`) con la
        # misma versión al final del nombre no cuenta.
        dll_esperada = release_esperado.dll_name.lower()
        compatible = any(
            dll.lower() == dll_esperada and skyrim_version_matches(runtime_version, skse_dll_game_version(dll.lower()))
            for dll in dlls_runtime
        )
        if not compatible:
            return BloqueoDetectado(
                codigo=BloqueoPreflightGrass.SKSE_AUSENTE,
                mensaje=(
                    f"La DLL de SKSE instalada ({', '.join(sorted(dlls_runtime))}) no coincide con "
                    f"SkyrimSE.exe {runtime_version} (se esperaba {release_esperado.dll_name})."
                ),
                detalle=f"runtime={runtime_version}, encontradas={sorted(dlls_runtime)}",
            )
    return None


def _chequear_ngio(capas: Sequence[_CapaInspeccion]) -> BloqueoDetectado | None:
    """Busca ``NGIO-NG.dll`` o ``GrassControl.dll`` de MAYOR a menor prioridad (fail-closed ante enlaces)."""
    errores: list[str] = []
    for capa in reversed(capas):
        for dll in _NGIO_DLLS:
            try:
                if _resolver_subruta_real(capa.ruta, ("SKSE", "Plugins", dll), archivo_final=True) is not None:
                    return None
            except OSError as exc:
                # Una capa superior ilegible o enlazada puede tapar a las inferiores: cortar fail-closed.
                errores.append(f"{capa.origen}:{capa.etiqueta}: {exc}")
                return BloqueoDetectado(
                    codigo=BloqueoPreflightGrass.NGIO_AUSENTE,
                    mensaje=(
                        "No se pudo verificar No Grass In Objects en una capa de mayor prioridad (fail-closed). "
                        "Revisá enlaces, junctions o permisos en SKSE/Plugins."
                    ),
                    detalle="; ".join(errores),
                )
    detalle = "; ".join(errores) if errores else "No se encontró SKSE/Plugins/NGIO-NG.dll ni GrassControl.dll."
    return BloqueoDetectado(
        codigo=BloqueoPreflightGrass.NGIO_AUSENTE,
        mensaje=(
            "Falta No Grass In Objects (SKSE/Plugins/NGIO-NG.dll o GrassControl.dll) "
            "en los mods habilitados, overwrite o Data."
        ),
        detalle=detalle,
    )


def _mods_excluidos_que_proveen(
    contexto: ContextoPreflightGrass,
    plugins: Iterable[str],
) -> dict[str, list[str]]:
    """Por plugin faltante, los mods excluidos que lo traen. Solo enriquece el mensaje del bloqueo.

    Un ``OSError`` acá no cambia el veredicto (el plugin ya falta en el overlay lanzado), así
    que se descarta el mod que no se pudo leer en lugar de propagar el error.
    """
    buscados = {plugin.lower() for plugin in plugins}
    proveedores: dict[str, list[str]] = {}
    # En un disco que no distingue mayúsculas (Windows) ``resolver_carpeta_de_mod`` devuelve la
    # grafía pedida; el mensaje usa la que figura en disco, que es la que muestra MO2.
    try:
        with os.scandir(contexto.mods_dir) as entradas:
            nombres_en_disco = {e.name.lower(): e.name for e in entradas}
    except OSError:
        nombres_en_disco = {}
    for nombre_mod in contexto.mods_excluidos:
        try:
            carpeta_mod = resolver_carpeta_de_mod(contexto.mods_dir, nombre_mod)
            if carpeta_mod is None or not _es_carpeta_real(carpeta_mod):
                continue
            with os.scandir(carpeta_mod) as entradas:
                candidatos = [pathlib.Path(e.path) for e in entradas if e.name.lower() in buscados]
        except OSError:
            continue
        # Se inspecciona solo cada candidato: un enlace ajeno en la carpeta no borra al proveedor.
        for candidato in candidatos:
            try:
                if not _es_archivo_regular_real(candidato):
                    continue
            except OSError:
                continue
            nombre_en_disco = nombres_en_disco.get(carpeta_mod.name.lower(), carpeta_mod.name)
            proveedores.setdefault(candidato.name.lower(), []).append(nombre_en_disco)
    return proveedores


def _chequear_plugins_activos(
    contexto: ContextoPreflightGrass,
    capas: Sequence[_CapaInspeccion],
    capa_data: pathlib.Path | None,
    errores_capas: Sequence[str],
) -> BloqueoDetectado | None:
    """Cada plugin activo tiene al menos un proveedor en el overlay que se va a lanzar (#1154).

    El conjunto esperado sale de ``read_enabled_plugins``, la misma primitiva con la que el
    runner arma ``expected_plugins`` y el worker rechaza el load order si falta alguno en el
    Data virtual. Sin este chequeo, ``analyze`` prometía ``ready`` en un escenario que la
    generación después rechaza.

    Cada plugin se decide por su copia GANADORA: las capas se recorren de mayor a menor
    prioridad y la primera aparición manda, como en el overlay de MO2. Si esa copia es un
    enlace o no es un archivo regular, el plugin no cuenta como provisto aunque haya una
    copia sana debajo (el worker descarta los enlaces del Data virtual). Una capa que no se
    pudo inspeccionar también bloquea: podría tapar a la copia que sí se vio (fail-closed).
    """
    try:
        info_plugins = _inspeccionar_lstat(contexto.plugins_txt)
        if info_plugins is not None and not stat.S_ISREG(info_plugins.st_mode):
            raise OSError(f"{contexto.plugins_txt} no es un archivo regular")
        # Mismo ``game_data_dir`` que el runner aunque Data no exista: ``Skyrim.ccc`` vive en el
        # game root y sus plugins de Creation Club cuentan como primarios igual.
        data_del_runner = capa_data if capa_data is not None else contexto.game_path / "Data"
        esperados = read_enabled_plugins(contexto.plugins_txt, game_data_dir=data_del_runner)
    except (VfsAttestationError, OSError) as exc:
        return BloqueoDetectado(
            codigo=BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR,
            mensaje=(
                "No se pudo leer plugins.txt para verificar que cada plugin activo tenga quien lo "
                "provea (fail-closed). Revisá el archivo del perfil antes de generar."
            ),
            detalle=str(exc),
        )

    pendientes: dict[str, str] = {plugin.lower(): plugin for plugin in esperados}
    rechazados: list[str] = []
    errores: list[str] = list(errores_capas)
    for capa in reversed(capas):
        if not pendientes:
            break
        try:
            with os.scandir(capa.ruta) as entradas:
                candidatos = [pathlib.Path(e.path) for e in entradas if e.name.lower() in pendientes]
        except OSError as exc:
            errores.append(f"{capa.origen}:{capa.etiqueta}: {exc}")
            continue
        for candidato in sorted(candidatos, key=lambda ruta: ruta.name):
            if pendientes.pop(candidato.name.lower(), None) is None:
                continue
            try:
                es_regular = _es_archivo_regular_real(candidato)
            except _EnlaceDetectadoError:
                es_regular = False
            except OSError as exc:
                # La copia que gana no se pudo leer: no es un enlace, pero tampoco se puede dar
                # por buena ni caer a la de abajo (fail-closed, va al detalle).
                errores.append(f"{capa.origen}:{capa.etiqueta}:{candidato.name}: {exc}")
                continue
            if not es_regular:
                rechazados.append(
                    f"{candidato.name} (la copia que gana está en {capa.origen}:{capa.etiqueta} "
                    "y es un enlace o no es un archivo regular)"
                )

    if not pendientes and not rechazados and not errores:
        return None

    faltantes = sorted(pendientes.values(), key=str.lower)
    excluidos = _mods_excluidos_que_proveen(contexto, faltantes)
    descripciones: list[str] = []
    for plugin in faltantes:
        mods = excluidos.get(plugin.lower())
        if mods:
            descripciones.append(f"{plugin} (solo lo provee el mod excluido {', '.join(repr(m) for m in mods)})")
        else:
            descripciones.append(plugin)
    descripciones.extend(rechazados)
    if not descripciones:
        mensaje = (
            "No se pudieron inspeccionar todas las capas del perfil para verificar que cada plugin "
            "activo tenga quien lo provea (fail-closed). Revisá enlaces, permisos o modlist.txt."
        )
    else:
        # Una acción por cada causa presente, para que ninguna quede sin indicación.
        partes: list[str] = []
        if excluidos:
            partes.append("sacá ese mod de conflicting_mods")
        if any(plugin.lower() not in excluidos for plugin in faltantes):
            partes.append("habilitá el mod que lo provee")
        if rechazados:
            partes.append("reemplazá el enlace por el archivo real")
        acciones = ", ".join(partes)
        accion = acciones[0].upper() + acciones[1:] + " o desactivá el plugin en plugins.txt."
        mensaje = (
            "Plugin(s) activo(s) sin proveedor en el overlay que se va a lanzar: "
            + "; ".join(descripciones)
            + ". La generación fallaría al verificar el load order. "
            + accion
        )
    return BloqueoDetectado(
        codigo=BloqueoPreflightGrass.PLUGIN_ACTIVO_SIN_PROVEEDOR,
        mensaje=mensaje,
        detalle="; ".join([str(contexto.plugins_txt), *errores]),
    )


def _es_binario_address_library(nombre: str, *, runtime_version: str | None = None) -> bool:
    """Valida el nombre del binario de Address Library y, si se conoce el runtime, exige coincidencia."""
    bajo = nombre.lower()
    if runtime_version:
        segmentos = [s for s in runtime_version.strip().split(".") if s.isdigit()]
        if len(segmentos) >= 3:
            mayor, menor = int(segmentos[0]), int(segmentos[1])
            # CommonLibSSE arma el nombre con los 4 campos de la versión; un runtime de 3 segmentos
            # equivale a build 0. Se exige el nombre exacto: `versionlib-1-6-1170-old.bin` no cuenta.
            campos = [*segmentos[:4], *(["0"] * (4 - len(segmentos[:4])))]
            version_ver = "-".join(str(int(c)) for c in campos)
            prefijo = "versionlib" if (mayor, menor) >= (1, 6) else "version"
            return bajo == f"{prefijo}-{version_ver}.bin"
    if bajo.startswith("versionlib-") and bajo.endswith(".bin") and len(bajo) > len("versionlib-.bin"):
        return True
    return bool(_RE_ADDRESS_LIBRARY_SE.match(bajo))


def _chequear_address_library(
    capas: Sequence[_CapaInspeccion],
    *,
    runtime_version: str | None = None,
) -> BloqueoDetectado | None:
    """Busca el binario de Address Library de MAYOR a menor prioridad (compatible con el runtime detectado)."""
    for capa in reversed(capas):
        try:
            plugins_dir = _resolver_subruta_real(capa.ruta, ("SKSE", "Plugins"), archivo_final=False)
            if plugins_dir is None:
                continue
            for nombre, _ruta in _listar_hijos_reales(plugins_dir):
                if _es_binario_address_library(nombre, runtime_version=runtime_version):
                    return None
        except OSError as exc:
            # Una capa superior ilegible o enlazada puede tapar a las inferiores: cortar fail-closed.
            return BloqueoDetectado(
                codigo=BloqueoPreflightGrass.ADDRESS_LIBRARY_AUSENTE,
                mensaje=(
                    "No se pudo verificar Address Library en una capa de mayor prioridad (fail-closed). "
                    "Revisá enlaces, junctions o permisos en SKSE/Plugins."
                ),
                detalle=f"{capa.origen}:{capa.etiqueta}: {exc}",
            )
    sufijo_rt = f" para el runtime {runtime_version}" if runtime_version else ""
    detalle = f"No se encontró binario compatible de Address Library{sufijo_rt} en SKSE/Plugins/."
    return BloqueoDetectado(
        codigo=BloqueoPreflightGrass.ADDRESS_LIBRARY_AUSENTE,
        mensaje=(
            f"Falta Address Library for SKSE Plugins{sufijo_rt} (SKSE/Plugins/versionlib-*.bin) "
            "en los mods habilitados, overwrite o Data."
        ),
        detalle=detalle,
    )


def _listar_procesos_psutil() -> tuple[str, ...]:
    nombres: list[str] = []
    for proc in psutil.process_iter(["name"]):
        try:
            nombre = proc.info.get("name")
        except (psutil.NoSuchProcess, psutil.ZombieProcess, psutil.AccessDenied):
            continue
        if isinstance(nombre, str) and nombre:
            nombres.append(nombre)
    return tuple(nombres)


def _chequear_juego_en_ejecucion(process_lister: Callable[[], Iterable[str]]) -> BloqueoDetectado | None:
    try:
        activos = sorted(
            {nombre for nombre in process_lister() if isinstance(nombre, str) and nombre.lower() in _PROCESOS_JUEGO}
        )
    except Exception as exc:  # noqa: BLE001 — fail-closed ante cualquier fallo del observador de procesos
        return BloqueoDetectado(
            codigo=BloqueoPreflightGrass.JUEGO_EN_EJECUCION,
            mensaje="No se pudo verificar si SkyrimSE.exe está en ejecución (fail-closed).",
            detalle=str(exc),
        )
    if activos:
        return BloqueoDetectado(
            codigo=BloqueoPreflightGrass.JUEGO_EN_EJECUCION,
            mensaje=(
                f"El juego está en ejecución ({', '.join(activos)}). "
                "Cerrá Skyrim antes de iniciar la generación de caché de pasto."
            ),
            detalle=", ".join(activos),
        )
    return None


def _leer_clave_booleana_ini(
    ruta: pathlib.Path,
    *,
    secciones: frozenset[str],
    claves: frozenset[str],
) -> tuple[bool | None, str | None]:
    """Lee una clave booleana en secciones dadas de un INI estilo Qt.

    Devuelve ``(valor, error)``: ``(None, None)`` si la clave no existe;
    ``(None, motivo)`` si el valor es inválido o el archivo es ilegible.
    """
    try:
        texto = ruta.read_text(encoding="utf-8-sig", errors="strict")
    except (OSError, UnicodeError) as exc:
        return None, f"no se pudo leer {ruta}: {exc}"

    seccion_actual: str | None = None
    encontrado: str | None = None
    for linea_bruta in texto.splitlines():
        linea = linea_bruta.strip()
        if not linea or linea.startswith((";", "#")):
            continue
        if linea.startswith("[") and linea.endswith("]"):
            seccion_actual = linea[1:-1].strip().lower()
            continue
        if seccion_actual not in secciones or "=" not in linea:
            continue
        clave, _, valor = linea.partition("=")
        if clave.strip().lower() in claves:
            encontrado = valor.strip().strip('"').lower()

    if encontrado is None:
        return None, None
    if encontrado in _VALORES_TRUE:
        return True, None
    if encontrado in _VALORES_FALSE:
        return False, None
    return None, f"valor no booleano {encontrado!r} en {ruta}"


def _chequear_ini_globales(contexto: ContextoPreflightGrass) -> BloqueoDetectado | None:
    """Decisión D3 (HOLD bloqueante): exige INIs locales del perfil MO2 (nunca My Games globales)."""
    try:
        if not _es_carpeta_real(contexto.profile_dir):
            return BloqueoDetectado(
                codigo=BloqueoPreflightGrass.INI_GLOBALES,
                mensaje=(
                    f"No existe el directorio del perfil MO2 '{contexto.profile_name}': "
                    "no se puede verificar el aislamiento de INIs locales."
                ),
                detalle=str(contexto.profile_dir),
            )
    except OSError as exc:
        return BloqueoDetectado(
            codigo=BloqueoPreflightGrass.INI_GLOBALES,
            mensaje="No se pudo inspeccionar el directorio del perfil MO2 para verificar LocalSettings (fail-closed).",
            detalle=str(exc),
        )

    claves_perfil = frozenset({"localsettings", "local_game_settings"})
    secciones_perfil = frozenset({"general", "settings"})

    # 1. settings.ini dentro del perfil (si declara LocalSettings, manda).
    # MO2 lee LocalSettings sólo de settings.ini: un settings.txt sobrante no decide.
    for nombre_cfg in ("settings.ini",):
        try:
            archivo_cfg = _buscar_entrada_sin_mayusculas(contexto.profile_dir, nombre_cfg, es_dir=False)
        except OSError as exc:
            return BloqueoDetectado(
                codigo=BloqueoPreflightGrass.INI_GLOBALES,
                mensaje=f"No se pudo inspeccionar {nombre_cfg} del perfil MO2 (fail-closed).",
                detalle=str(exc),
            )
        if archivo_cfg is None:
            continue
        valor, error = _leer_clave_booleana_ini(archivo_cfg, secciones=secciones_perfil, claves=claves_perfil)
        if error is not None:
            return BloqueoDetectado(
                codigo=BloqueoPreflightGrass.INI_GLOBALES,
                mensaje="No se pudo interpretar LocalSettings del perfil MO2 (fail-closed).",
                detalle=error,
            )
        if valor is True:
            return None
        if valor is False:
            return BloqueoDetectado(
                codigo=BloqueoPreflightGrass.INI_GLOBALES,
                mensaje=(
                    f"El perfil '{contexto.profile_name}' tiene LocalSettings=false (usa los INIs globales "
                    "de My Games). Activá 'Use profile-specific game INI files' en MO2 antes de generar."
                ),
                detalle=str(archivo_cfg),
            )

    # 2. ModOrganizer.ini de la instancia (data_root o install_root).
    claves_instancia = frozenset({"profile_local_inis", "local_game_settings", "localsettings"})
    candidatos_raiz = (
        (contexto.data_root,)
        if contexto.data_root == contexto.install_root
        else (contexto.data_root, contexto.install_root)
    )
    for raiz in candidatos_raiz:
        try:
            mo2_ini = _buscar_entrada_sin_mayusculas(raiz, "ModOrganizer.ini", es_dir=False)
        except OSError as exc:
            return BloqueoDetectado(
                codigo=BloqueoPreflightGrass.INI_GLOBALES,
                mensaje=f"No se pudo inspeccionar ModOrganizer.ini en {raiz} (fail-closed).",
                detalle=str(exc),
            )
        if mo2_ini is None:
            continue
        valor, error = _leer_clave_booleana_ini(
            mo2_ini,
            secciones=frozenset({"settings"}),
            claves=claves_instancia,
        )
        if error is not None:
            return BloqueoDetectado(
                codigo=BloqueoPreflightGrass.INI_GLOBALES,
                mensaje="No se pudo interpretar ModOrganizer.ini para verificar INIs locales (fail-closed).",
                detalle=error,
            )
        if valor is False:
            return BloqueoDetectado(
                codigo=BloqueoPreflightGrass.INI_GLOBALES,
                mensaje=(
                    "ModOrganizer.ini declara profile_local_inis=false (INIs globales). "
                    "Activá los INIs específicos del perfil en MO2 antes de generar."
                ),
                detalle=str(mo2_ini),
            )
        break

    # 3. En MO2 2.5.2 real, un perfil sin settings.ini demuestra INIs locales con su propio Skyrim.ini.
    try:
        skyrim_ini = _buscar_entrada_sin_mayusculas(contexto.profile_dir, "Skyrim.ini", es_dir=False)
    except OSError as exc:
        return BloqueoDetectado(
            codigo=BloqueoPreflightGrass.INI_GLOBALES,
            mensaje="No se pudo inspeccionar Skyrim.ini del perfil MO2 (fail-closed).",
            detalle=str(exc),
        )
    if skyrim_ini is not None:
        return None

    return BloqueoDetectado(
        codigo=BloqueoPreflightGrass.INI_GLOBALES,
        mensaje=(
            f"El perfil '{contexto.profile_name}' no tiene LocalSettings=true ni Skyrim.ini propio: "
            "MO2 usaría los INIs globales de My Games. Activá 'Use profile-specific game INI files' en MO2."
        ),
        detalle=str(contexto.profile_dir),
    )


# ---------------------------------------------------------------------------
# Clasificación de Seasons y reporte informativo (Data/Grass físico y .bsa)
# ---------------------------------------------------------------------------


def _estaciones_desde_ini_seasons(ruta_ini: pathlib.Path) -> tuple[str, ...]:
    """Estaciones con pasto activo según ``po3_SeasonsOfSkyrim.ini`` (F0-E7).

    Delega en la primitiva canónica ``seasons_ini.parsear_seasons_ini`` (GCH 1.0.3:
    ``Grass == "true"`` exacto) para que el preflight y la escritura del INI no
    diverjan. Ante error de lectura o un INI que la primitiva rechaza, fail-closed
    a las 4 estaciones.
    """
    try:
        texto = ruta_ini.read_text(encoding="utf-8-sig", errors="strict")
        return parsear_seasons_ini(texto).estaciones_con_pasto_activo()
    except (OSError, UnicodeError, SeasonsIniError):
        return ESTACIONES_POR_DEFECTO


def _clasificar_seasons(
    capas: Sequence[_CapaInspeccion],
    advertencias: list[str],
) -> tuple[bool, bool, tuple[str, ...]]:
    """Detecta Seasons of Skyrim en el overlay y arma el plan estacional (F0-E7)."""
    dll_presente = False
    ini_ganador: pathlib.Path | None = None
    # Un INI ilegible en una capa tapa a los de abajo: no se cae a una capa inferior.
    ini_ilegible = False

    # Prioridad decreciente (overwrite → mods altos → mods bajos → Data): primer INI encontrado es el ganador.
    for capa in reversed(capas):
        if not dll_presente:
            try:
                dll = _resolver_subruta_real(
                    capa.ruta,
                    ("SKSE", "Plugins", "po3_SeasonsOfSkyrim.dll"),
                    archivo_final=True,
                )
                if dll is not None:
                    dll_presente = True
            except OSError as exc:
                advertencias.append(f"No se pudo inspeccionar Seasons en {capa.origen}:{capa.etiqueta}: {exc}")
        if ini_ganador is None and not ini_ilegible:
            try:
                ini = _resolver_subruta_real(
                    capa.ruta,
                    ("SKSE", "Plugins", "po3_SeasonsOfSkyrim.ini"),
                    archivo_final=True,
                )
                if ini is not None:
                    ini_ganador = ini
            except OSError as exc:
                ini_ilegible = True
                advertencias.append(
                    f"No se pudo inspeccionar po3_SeasonsOfSkyrim.ini en {capa.origen}:{capa.etiqueta}: {exc}. "
                    "Se planifican las 4 estaciones (fail-closed)."
                )

    if not dll_presente:
        if ini_ganador is not None:
            advertencias.append(
                f"Existe {ini_ganador} sin po3_SeasonsOfSkyrim.dll habilitada: "
                "Seasons of Skyrim no está activo (INI residual)."
            )
        return False, False, ()

    if ini_ilegible:
        return True, True, ESTACIONES_POR_DEFECTO
    estaciones = _estaciones_desde_ini_seasons(ini_ganador) if ini_ganador is not None else ESTACIONES_POR_DEFECTO
    return True, bool(estaciones), estaciones


def _inspeccionar_cache_fisico_data(
    capa_data: pathlib.Path | None,
    advertencias: list[str],
) -> CacheFisicoDataInfo:
    """Inspecciona ``Data/Grass`` físico reutilizando ``grass_overlay`` (invariante I-4)."""
    if capa_data is None:
        return CacheFisicoDataInfo(presente=False)
    carpeta_fisica = carpeta_grass(capa_data)
    try:
        if not _es_carpeta_real(carpeta_fisica):
            return CacheFisicoDataInfo(presente=False, ruta=str(carpeta_fisica))
        # Confirmar que la carpeta realmente permite enumeración antes de delegar en `inventariar`
        # (que degrada OSError a inventario vacío): distinguir carpeta vacía de carpeta ilegible.
        with os.scandir(carpeta_fisica):
            pass
    except OSError as exc:
        advertencias.append(f"No se pudo inspeccionar la caché física en {carpeta_fisica}: {exc}")
        return CacheFisicoDataInfo(presente=False, ruta=str(carpeta_fisica), ilegible=True, detalle=str(exc))

    inventario = inventariar(carpeta_fisica)
    presente = inventario.normales > 0 or bool(inventario.estacionales) or inventario.dgid > 0 or inventario.fail > 0
    if presente:
        advertencias.append(
            f"Se detectaron archivos de caché de pasto en Data físico ({carpeta_fisica}): MO2 no los aísla por perfil."
        )
    return CacheFisicoDataInfo(
        presente=presente,
        normales=inventario.normales,
        estacionales=inventario.estacionales,
        dgid=inventario.dgid,
        fail=inventario.fail,
        ruta=str(carpeta_fisica),
    )


def _chequear_proveedores_de_grass(contexto: ContextoPreflightGrass) -> list[BloqueoDetectado]:
    """Un bloqueo por cada proveedor de ``grass/`` que la tabla I-2 marca BLOQUEANTE (PR-D, D-D4).

    Es el MISMO clasificador que corre el servicio sobre el clon antes de generar: preflight y
    post-clon no pueden discrepar sobre qué proveedor es excluible. Los excluibles (mod de caché
    propio legítimo, mods solo-caché) no bloquean: el ritual los apaga en el clon. Los ``mods_excluidos``
    (``conflicting_mods``) se descuentan igual que en el clon, que los apaga ANTES de excluir.
    """
    bloqueos: list[BloqueoDetectado] = []
    for proveedor in clasificar_proveedores_de_grass(
        perfil=contexto.profile_name,
        modlist_txt=contexto.modlist_txt,
        mods_dir=contexto.mods_dir,
        overwrite_dir=contexto.overwrite_efectivo,
        game_path=contexto.game_path,
        mods_excluidos=contexto.mods_excluidos,
    ):
        if proveedor.veredicto is not VeredictoI2.BLOQUEANTE:
            continue
        codigo = (
            BloqueoPreflightGrass.CACHE_FISICO_EN_DATA
            if proveedor.origen == "data"
            else BloqueoPreflightGrass.PROVEEDOR_GRASS_NO_EXCLUIBLE
        )
        bloqueos.append(
            BloqueoDetectado(
                codigo=codigo,
                mensaje=proveedor.mensaje,
                detalle=f"{proveedor.clase.value}: {proveedor.ruta}",
            )
        )
    return bloqueos


def _detectar_bsas(capas: Sequence[_CapaInspeccion], advertencias: list[str]) -> tuple[str, ...]:
    """Lista archivos ``.bsa`` detectados en mods habilitados, overwrite y ``Data`` no-vanilla."""
    detectados: list[str] = []
    for capa in capas:
        try:
            archivos = _listar_hijos_reales(capa.ruta)
        except OSError as exc:
            advertencias.append(f"No se pudieron listar archivos .bsa en {capa.origen}:{capa.etiqueta}: {exc}")
            continue
        for nombre, _ruta in sorted(archivos, key=lambda par: par[0].lower()):
            bajo = nombre.lower()
            if not bajo.endswith(".bsa"):
                continue
            if capa.origen == "data" and bajo in _BSAS_VANILLA_DATA:
                continue
            detectados.append(f"{capa.origen}:{capa.etiqueta}:{nombre}")
    return tuple(detectados)


# ---------------------------------------------------------------------------
# Entrada única del preflight
# ---------------------------------------------------------------------------


def ejecutar_preflight_grass(
    contexto: ContextoPreflightGrass,
    *,
    process_lister: Callable[[], Iterable[str]] | None = None,
    version_reader: Callable[[pathlib.Path], str] | None = None,
) -> ResultadoPreflightGrass:
    """Ejecuta todos los chequeos de preflight en solo lectura y devuelve un veredicto estructurado."""
    bloqueos: list[BloqueoDetectado] = []
    advertencias: list[str] = []

    try:
        assert_safe_component(contexto.profile_name, field="profile_name")
    except PathViolationError as exc:
        return ResultadoPreflightGrass(
            bloqueos=(
                BloqueoDetectado(
                    codigo=BloqueoPreflightGrass.INI_GLOBALES,
                    mensaje=f"Nombre de perfil MO2 inválido: {exc}",
                    detalle=contexto.profile_name,
                ),
            )
        )

    capas, capa_data, errores_capas = _recolectar_capas(contexto)

    bloqueo_gcf = _chequear_grass_cache_fixes(contexto, capas, capa_data, errores_capas)
    if bloqueo_gcf is not None:
        bloqueos.append(bloqueo_gcf)

    bloqueo_flag = _chequear_flag_alternativo(contexto.game_path)
    if bloqueo_flag is not None:
        bloqueos.append(bloqueo_flag)

    bloqueo_runtime, runtime_version, release_esperado = _chequear_runtime(
        contexto.game_path,
        version_reader=version_reader if version_reader is not None else read_skyrim_version,
    )
    if bloqueo_runtime is not None:
        bloqueos.append(bloqueo_runtime)

    bloqueo_skse = _chequear_skse(
        contexto.game_path,
        runtime_version=runtime_version,
        release_esperado=release_esperado,
    )
    if bloqueo_skse is not None:
        bloqueos.append(bloqueo_skse)

    bloqueo_ngio = _chequear_ngio(capas)
    if bloqueo_ngio is not None:
        bloqueos.append(bloqueo_ngio)

    bloqueo_al = _chequear_address_library(capas, runtime_version=runtime_version)
    if bloqueo_al is not None:
        bloqueos.append(bloqueo_al)

    bloqueo_plugins = _chequear_plugins_activos(contexto, capas, capa_data, errores_capas)
    if bloqueo_plugins is not None:
        bloqueos.append(bloqueo_plugins)

    bloqueo_juego = _chequear_juego_en_ejecucion(
        process_lister if process_lister is not None else _listar_procesos_psutil
    )
    if bloqueo_juego is not None:
        bloqueos.append(bloqueo_juego)

    bloqueo_ini = _chequear_ini_globales(contexto)
    if bloqueo_ini is not None:
        bloqueos.append(bloqueo_ini)

    bloqueos.extend(_chequear_proveedores_de_grass(contexto))

    seasons_presente, plan_estacional, estaciones_plan = _clasificar_seasons(capas, advertencias)
    cache_fisico = _inspeccionar_cache_fisico_data(capa_data, advertencias)
    bsas_detectados = _detectar_bsas(capas, advertencias)

    return ResultadoPreflightGrass(
        bloqueos=tuple(bloqueos),
        seasons_presente=seasons_presente,
        plan_estacional=plan_estacional,
        estaciones_plan=estaciones_plan,
        runtime_version=runtime_version,
        skse_dll_esperado=release_esperado.dll_name if release_esperado is not None else None,
        cache_fisico_data=cache_fisico,
        bsas_detectados=bsas_detectados,
        advertencias=tuple(advertencias),
    )
