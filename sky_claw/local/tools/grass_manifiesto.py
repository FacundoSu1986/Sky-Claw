"""Manifiesto v1 cerrado y cobertura W para Grass Cache (PR-H).

Congela la procedencia y la integridad de un caché de pasto generado por NGIO:
- Esquema v1 cerrado (``SCHEMA_VERSION_MANIFIESTO = 1``): rechaza claves
  desconocidas, versiones distintas, hashes malformados o rutas con traversal.
- Huella criptográfica SHA-256 sobre:
  - plugins activos y su orden exacto,
  - sección ``[Grass]`` efectiva de los INIs del juego,
  - SHA-256 de las DLLs de NGIO / GCH / Seasons presentes,
  - configuración efectiva de ``GrassControl`` (incluyendo explícitamente
    ``Smooth-grass-placement`` por F0-E2), ``GCH`` (``gch_ini``) y ``Seasons``
    (``seasons_ini``),
  - alcance ``W`` de worldspaces esperados y excluidos por ``No Grass``.
- Inventario de cada ``.cgid`` (ruta relativa normalizada en minúsculas,
  SHA-256 y tamaño > 0) con verificación fail-closed ante symlinks/reparse
  points, archivos faltantes, alterados o sobrantes.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final

from sky_claw.app.security.links import (
    link_kind_and_identity_or_raise_with_retry,
    reject_unclassified_reparse_point,
)
from sky_claw.local.tools.gch_ini import GchConfig, leer_gch_ini
from sky_claw.local.tools.grass_ini import (
    GrassControlConfig,
    GrassIniError,
    escribir_archivo_atomico,
    leer_grasscontrol_ini,
)
from sky_claw.local.tools.seasons_ini import SeasonsConfig, leer_seasons_ini

#: Versión única aceptada del esquema del manifiesto de Grass Cache.
SCHEMA_VERSION_MANIFIESTO: Final[int] = 1

#: Nombre canónico del archivo de manifiesto dentro del mod/staging de caché.
NOMBRE_MANIFIESTO_GRASS: Final[str] = "skyclaw_grass_manifest.json"

_SHA256_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_CGID_WORLDSPACE_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?P<ws>.+?)x-?\d+y-?\d+(?:\.(?:win|spr|sum|aut))?\.cgid$",
    re.IGNORECASE,
)

_CLAVES_RAIZ_V1: Final[frozenset[str]] = frozenset({"schema_version", "huella", "artefactos"})
_CLAVES_HUELLA_V1: Final[frozenset[str]] = frozenset(
    {
        "sha256",
        "plugins_y_orden",
        "ini_grass_efectivo",
        "dll_hashes",
        "grasscontrol_resumen",
        "gch_resumen",
        "seasons_resumen",
        "alcance_w",
        "excluidos_no_grass",
    }
)
_CLAVES_ARTEFACTO_V1: Final[frozenset[str]] = frozenset({"ruta_relativa", "sha256", "bytes"})
_CLAVES_GRASSCONTROL_RESUMEN_V1: Final[frozenset[str]] = frozenset(
    {
        "extend_grass_distance",
        "dyndolod_grass_mode",
        "smooth_grass_placement",
        "only_pregenerate_world_spaces",
        "skip_pregenerate_world_spaces",
        "valores",
    }
)
_CLAVES_GCH_RESUMEN_V1: Final[frozenset[str]] = frozenset(
    {
        "set_grass_load_create",
        "auto_grass_distance_settings",
        "using_grass_lod",
        "force_grass_worlds",
        "force_no_grass_worlds",
    }
)
_CLAVES_SEASONS_RESUMEN_V1: Final[frozenset[str]] = frozenset(
    {
        "season_type",
        "meses",
        "grass_por_estacion",
        "estaciones_con_pasto_activo",
        "worldspaces",
    }
)


class ManifiestoGrassError(ValueError):
    """Error fail-closed al construir, leer o validar un manifiesto de Grass Cache."""


@dataclass(frozen=True, slots=True)
class HuellaGrass:
    """Huella determinística de entradas que condicionan la validez del caché."""

    sha256: str
    plugins_y_orden: tuple[str, ...]
    ini_grass_efectivo: Mapping[str, str]
    dll_hashes: Mapping[str, str]
    grasscontrol_resumen: Mapping[str, Any]
    gch_resumen: Mapping[str, Any] | None
    seasons_resumen: Mapping[str, Any] | None
    alcance_w: tuple[str, ...]
    excluidos_no_grass: tuple[str, ...]

    def a_dict(self) -> dict[str, Any]:
        return {
            "sha256": self.sha256,
            "plugins_y_orden": list(self.plugins_y_orden),
            "ini_grass_efectivo": dict(self.ini_grass_efectivo),
            "dll_hashes": dict(self.dll_hashes),
            "grasscontrol_resumen": _descongelar_json(self.grasscontrol_resumen),
            "gch_resumen": None if self.gch_resumen is None else _descongelar_json(self.gch_resumen),
            "seasons_resumen": None if self.seasons_resumen is None else _descongelar_json(self.seasons_resumen),
            "alcance_w": list(self.alcance_w),
            "excluidos_no_grass": list(self.excluidos_no_grass),
        }


@dataclass(frozen=True, slots=True)
class EntradaArtefactoGrass:
    """Registro inmutable de un archivo ``.cgid`` certificado por el manifiesto."""

    ruta_relativa: str
    sha256: str
    bytes: int

    def a_dict(self) -> dict[str, Any]:
        return {
            "ruta_relativa": self.ruta_relativa,
            "sha256": self.sha256,
            "bytes": self.bytes,
        }


@dataclass(frozen=True, slots=True)
class ManifiestoGrass:
    """Manifiesto v1 completo de un conjunto de caché de pasto."""

    schema_version: int
    huella: HuellaGrass
    artefactos: tuple[EntradaArtefactoGrass, ...]

    def a_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "huella": self.huella.a_dict(),
            "artefactos": [entrada.a_dict() for entrada in self.artefactos],
        }


@dataclass(frozen=True, slots=True)
class ResultadoVerificacionManifiesto:
    """Resultado de verificar un directorio de salida contra su manifiesto v1."""

    integro: bool
    faltantes: tuple[str, ...] = ()
    alterados: tuple[str, ...] = ()
    sobrantes: tuple[str, ...] = ()
    errores: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CoberturaWorldspaces:
    """Métrica de cobertura de artefactos respecto del alcance W (F0-E4)."""

    esperados: tuple[str, ...]
    cubiertos: tuple[str, ...]
    faltantes: tuple[str, ...]
    porcentaje: float
    completa: bool

    def a_dict(self) -> dict[str, Any]:
        return {
            "esperados": list(self.esperados),
            "cubiertos": list(self.cubiertos),
            "faltantes": list(self.faltantes),
            "porcentaje": self.porcentaje,
            "completa": self.completa,
        }


# ---------------------------------------------------------------------------
# Helpers internos de normalización, validación y hashing link-safe
# ---------------------------------------------------------------------------


def _congelar_json(valor: Any) -> Any:
    if isinstance(valor, Mapping):
        return MappingProxyType({str(k): _congelar_json(v) for k, v in sorted(valor.items())})
    if isinstance(valor, (list, tuple)):
        return tuple(_congelar_json(v) for v in valor)
    return valor


def _descongelar_json(valor: Any) -> Any:
    if isinstance(valor, Mapping):
        return {str(k): _descongelar_json(v) for k, v in valor.items()}
    if isinstance(valor, tuple):
        return [_descongelar_json(v) for v in valor]
    return valor


def _validar_sha256(valor: Any, *, campo: str) -> str:
    if not isinstance(valor, str) or not _SHA256_RE.match(valor):
        raise ManifiestoGrassError(f"El campo {campo!r} debe ser un SHA-256 hex minúsculas de 64 caracteres.")
    return valor


def _validar_ruta_relativa_cgid(ruta: Any) -> str:
    if not isinstance(ruta, str) or not ruta:
        raise ManifiestoGrassError("El campo 'ruta_relativa' debe ser una cadena no vacía.")
    if "\\" in ruta or ruta.startswith("/") or ":" in ruta:
        raise ManifiestoGrassError(f"Valor inválido en 'ruta_relativa': {ruta!r}.")
    partes = ruta.split("/")
    if any(p in ("", ".", "..") for p in partes):
        raise ManifiestoGrassError(f"Traversal o segmento inválido en 'ruta_relativa': {ruta!r}.")
    normalizada = ruta.lower()
    if not normalizada.endswith(".cgid"):
        raise ManifiestoGrassError(f"El artefacto en 'ruta_relativa' debe ser .cgid: {ruta!r}.")
    return normalizada


def _normalizar_lista_ordenada_ci(items: Sequence[str]) -> tuple[str, ...]:
    vistos: set[str] = set()
    resultado: list[str] = []
    for item in items:
        limpio = item.strip()
        if not limpio:
            continue
        clave = limpio.lower()
        if clave not in vistos:
            vistos.add(clave)
            resultado.append(limpio)
    return tuple(resultado)


def _normalizar_conjunto_ci_canonico(items: Sequence[str]) -> tuple[str, ...]:
    """Normaliza a minúsculas, sin duplicados y orden determinístico para la huella."""
    return tuple(sorted({item.strip().lower() for item in items if item.strip()}))


def _inspeccionar_sin_enlaces(path: pathlib.Path) -> os.stat_result:
    """Inspecciona *path* rechazando enlaces, junctions y reparse points no clasificados."""
    try:
        lk, info = link_kind_and_identity_or_raise_with_retry(path)
    except OSError as exc:
        raise ManifiestoGrassError(f"No se pudo inspeccionar {path}: {exc}") from exc
    if lk is not None:
        raise ManifiestoGrassError(f"Se rechazó enlace/reparse point ({lk}) en {path}.")
    if info is None:
        raise ManifiestoGrassError(f"La ruta no existe: {path}.")
    try:
        reject_unclassified_reparse_point(path, info)
    except OSError as exc:
        raise ManifiestoGrassError(f"Se rechazó reparse point no clasificado en {path}: {exc}") from exc
    return info


def _validar_ancestros_y_ruta_sin_enlaces(path: pathlib.Path) -> os.stat_result:
    """Valida toda la cadena de ancestros (sin seguir enlaces) antes de inspeccionar *path*."""
    ruta_abs = pathlib.Path(os.path.abspath(os.fspath(path)))
    ancestros: list[pathlib.Path] = []
    actual = ruta_abs.parent
    while actual != actual.parent:
        ancestros.append(actual)
        actual = actual.parent
    for ancestro in reversed(ancestros):
        info_anc = _inspeccionar_sin_enlaces(ancestro)
        if not stat.S_ISDIR(info_anc.st_mode):
            raise ManifiestoGrassError(f"El ancestro no es un directorio regular: {ancestro}.")
    return _inspeccionar_sin_enlaces(ruta_abs)


def _sha256_archivo_seguro(path: pathlib.Path, *, validar_ancestros: bool = True) -> tuple[str, int]:
    """Calcula SHA-256 y tamaño de un archivo regular rechazando symlinks/reparse points."""
    info = _validar_ancestros_y_ruta_sin_enlaces(path) if validar_ancestros else _inspeccionar_sin_enlaces(path)
    if not stat.S_ISREG(info.st_mode):
        raise ManifiestoGrassError(f"La ruta no es un archivo regular: {path}.")

    hasher = hashlib.sha256()
    total = 0
    try:
        with path.open("rb") as fh:
            while True:
                bloque = fh.read(65536)
                if not bloque:
                    break
                hasher.update(bloque)
                total += len(bloque)
    except OSError as exc:
        raise ManifiestoGrassError(f"Error leyendo {path}: {exc}") from exc
    return hasher.hexdigest(), total


def _resumir_grasscontrol(config: GrassControlConfig) -> dict[str, Any]:
    valores_ordenados = {k.lower(): v for k, v in sorted(config.valores.items(), key=lambda par: par[0].lower())}
    return {
        "extend_grass_distance": config.extend_grass_distance,
        "dyndolod_grass_mode": config.dyndolod_grass_mode,
        "smooth_grass_placement": config.smooth_grass_placement,
        "only_pregenerate_world_spaces": list(config.only_pregenerate_world_spaces),
        "skip_pregenerate_world_spaces": list(config.skip_pregenerate_world_spaces),
        "valores": valores_ordenados,
    }


def _resumir_gch(config: GchConfig) -> dict[str, Any]:
    return {
        "set_grass_load_create": config.set_grass_load_create,
        "auto_grass_distance_settings": config.auto_grass_distance_settings,
        "using_grass_lod": config.using_grass_lod,
        "force_grass_worlds": list(config.force_grass_worlds),
        "force_no_grass_worlds": list(config.force_no_grass_worlds),
    }


def _resumir_seasons(config: SeasonsConfig) -> dict[str, Any]:
    return {
        "season_type": int(config.season_type),
        "meses": {k: int(v) for k, v in sorted(config.meses.items())},
        "grass_por_estacion": {k: bool(v) for k, v in sorted(config.grass_por_estacion.items())},
        "estaciones_con_pasto_activo": list(config.estaciones_con_pasto_activo()),
        "worldspaces": list(config.worldspaces),
    }


def _calcular_sha_huella(payload_sin_sha: Mapping[str, Any]) -> str:
    canonico = json.dumps(payload_sin_sha, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonico.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# API pública: huella, inventario, manifiesto y cobertura W
# ---------------------------------------------------------------------------


def calcular_huella_grass(
    *,
    plugins_y_orden: Sequence[str],
    ini_grass_efectivo: Mapping[str, str],
    dll_hashes: Mapping[str, str],
    grasscontrol_efectivo: GrassControlConfig,
    gch_efectivo: GchConfig | None = None,
    seasons_efectivo: SeasonsConfig | None = None,
    alcance_w: Sequence[str] = (),
    excluidos_no_grass: Sequence[str] = (),
) -> HuellaGrass:
    """Construye una :class:`HuellaGrass` determinística con SHA-256 canónico."""
    plugins = tuple(p.strip() for p in plugins_y_orden if p.strip())
    ini_norm = {k.strip().lower(): str(v).strip() for k, v in sorted(ini_grass_efectivo.items()) if k.strip()}
    dlls_norm = {
        k.strip().lower(): _validar_sha256(v.strip().lower(), campo=f"dll_hashes[{k!r}]")
        for k, v in sorted(dll_hashes.items())
        if k.strip()
    }
    gc_resumen = _resumir_grasscontrol(grasscontrol_efectivo)
    gch_resumen = None if gch_efectivo is None else _resumir_gch(gch_efectivo)
    seasons_resumen = None if seasons_efectivo is None else _resumir_seasons(seasons_efectivo)
    w_norm = _normalizar_conjunto_ci_canonico(alcance_w)
    no_grass_norm = _normalizar_conjunto_ci_canonico(excluidos_no_grass)

    payload_base: dict[str, Any] = {
        "plugins_y_orden": list(plugins),
        "ini_grass_efectivo": ini_norm,
        "dll_hashes": dlls_norm,
        "grasscontrol_resumen": gc_resumen,
        "gch_resumen": gch_resumen,
        "seasons_resumen": seasons_resumen,
        "alcance_w": list(w_norm),
        "excluidos_no_grass": list(no_grass_norm),
    }
    sha = _calcular_sha_huella(payload_base)
    return HuellaGrass(
        sha256=sha,
        plugins_y_orden=plugins,
        ini_grass_efectivo=MappingProxyType(ini_norm),
        dll_hashes=MappingProxyType(dlls_norm),
        grasscontrol_resumen=_congelar_json(gc_resumen),
        gch_resumen=None if gch_resumen is None else _congelar_json(gch_resumen),
        seasons_resumen=None if seasons_resumen is None else _congelar_json(seasons_resumen),
        alcance_w=w_norm,
        excluidos_no_grass=no_grass_norm,
    )


def calcular_huella_desde_archivos(
    *,
    plugins_y_orden: Sequence[str],
    ini_grass_efectivo: Mapping[str, str],
    dll_paths: Mapping[str, pathlib.Path],
    grasscontrol_path: pathlib.Path,
    gch_ini_path: pathlib.Path | None = None,
    seasons_ini_path: pathlib.Path | None = None,
    alcance_w: Sequence[str] = (),
    excluidos_no_grass: Sequence[str] = (),
) -> HuellaGrass:
    """Lee los INIs con los contratos de PR-G, hashea las DLLs y calcula la huella."""
    try:
        gc_cfg = leer_grasscontrol_ini(grasscontrol_path)
        gch_cfg = None if gch_ini_path is None else leer_gch_ini(gch_ini_path)
        seasons_cfg = None if seasons_ini_path is None else leer_seasons_ini(seasons_ini_path)
    except (OSError, GrassIniError) as exc:
        raise ManifiestoGrassError(f"Error leyendo configuración INI para huella: {exc}") from exc

    dll_hashes: dict[str, str] = {}
    for nombre, ruta in sorted(dll_paths.items()):
        digest, _ = _sha256_archivo_seguro(ruta)
        dll_hashes[nombre] = digest

    return calcular_huella_grass(
        plugins_y_orden=plugins_y_orden,
        ini_grass_efectivo=ini_grass_efectivo,
        dll_hashes=dll_hashes,
        grasscontrol_efectivo=gc_cfg,
        gch_efectivo=gch_cfg,
        seasons_efectivo=seasons_cfg,
        alcance_w=alcance_w,
        excluidos_no_grass=excluidos_no_grass,
    )


def inventariar_cgid(directorio_grass: pathlib.Path) -> tuple[EntradaArtefactoGrass, ...]:
    """Inventaria todos los ``.cgid`` bajo *directorio_grass* sin seguir enlaces ni ancestros enlazados."""
    info_root = _validar_ancestros_y_ruta_sin_enlaces(directorio_grass)
    if not stat.S_ISDIR(info_root.st_mode):
        raise ManifiestoGrassError(f"El directorio de grass no es un directorio regular: {directorio_grass}")

    entradas: list[EntradaArtefactoGrass] = []
    por_clave: set[str] = set()

    def _recorrer(actual: pathlib.Path, prefijo: str) -> None:
        try:
            items = sorted(os.scandir(actual), key=lambda e: e.name.lower())
        except OSError as exc:
            raise ManifiestoGrassError(f"Error listando {actual}: {exc}") from exc
        for item in items:
            ruta = pathlib.Path(item.path)
            info = _inspeccionar_sin_enlaces(ruta)

            rel = f"{prefijo}/{item.name}" if prefijo else item.name
            if stat.S_ISDIR(info.st_mode):
                _recorrer(ruta, rel)
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            if not item.name.lower().endswith(".cgid"):
                continue

            rel_norm = _validar_ruta_relativa_cgid(rel)
            if rel_norm in por_clave:
                raise ManifiestoGrassError(f"Colisión case-insensitive de artefacto .cgid: {rel_norm!r}.")
            digest, tam = _sha256_archivo_seguro(ruta, validar_ancestros=False)
            if tam <= 0:
                raise ManifiestoGrassError(f"Artefacto .cgid inválido de 0 bytes: {rel_norm!r}.")
            por_clave.add(rel_norm)
            entradas.append(EntradaArtefactoGrass(ruta_relativa=rel_norm, sha256=digest, bytes=tam))

    _recorrer(directorio_grass, "")
    entradas.sort(key=lambda e: e.ruta_relativa)
    return tuple(entradas)


def construir_manifiesto_grass(
    *,
    huella: HuellaGrass,
    artefactos: Sequence[EntradaArtefactoGrass],
) -> ManifiestoGrass:
    """Arma un :class:`ManifiestoGrass` v1 ordenado y validado."""
    validadas: list[EntradaArtefactoGrass] = []
    vistas: set[str] = set()
    for entrada in artefactos:
        rel = _validar_ruta_relativa_cgid(entrada.ruta_relativa)
        sha = _validar_sha256(entrada.sha256, campo="artefacto.sha256")
        if isinstance(entrada.bytes, bool) or not isinstance(entrada.bytes, int) or entrada.bytes <= 0:
            raise ManifiestoGrassError(f"Tamaño inválido para artefacto {rel!r}: {entrada.bytes!r}.")
        if rel in vistas:
            raise ManifiestoGrassError(f"Artefacto duplicado en manifiesto: {rel!r}.")
        vistas.add(rel)
        validadas.append(EntradaArtefactoGrass(ruta_relativa=rel, sha256=sha, bytes=entrada.bytes))
    validadas.sort(key=lambda e: e.ruta_relativa)
    return ManifiestoGrass(
        schema_version=SCHEMA_VERSION_MANIFIESTO,
        huella=huella,
        artefactos=tuple(validadas),
    )


def serializar_manifiesto_grass(manifiesto: ManifiestoGrass) -> str:
    """Serializa el manifiesto v1 a JSON canónico con salto final."""
    return json.dumps(manifiesto.a_dict(), sort_keys=True, indent=2, ensure_ascii=True) + "\n"


def guardar_manifiesto_grass(destino: pathlib.Path, manifiesto: ManifiestoGrass) -> None:
    """Persiste el manifiesto de forma atómica sin ``.bak``."""
    datos = serializar_manifiesto_grass(manifiesto).encode("utf-8")
    try:
        escribir_archivo_atomico(destino, datos)
    except (OSError, GrassIniError) as exc:
        raise ManifiestoGrassError(f"No se pudo guardar el manifiesto en {destino}: {exc}") from exc


def _validar_claves_cerradas(obj: Any, *, esperadas: frozenset[str], contexto: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ManifiestoGrassError(f"Se esperaba un objeto JSON en {contexto}.")
    claves = set(obj.keys())
    extras = claves - esperadas
    if extras:
        raise ManifiestoGrassError(f"Claves no permitidas en {contexto}: {sorted(extras)}.")
    faltantes = esperadas - claves
    if faltantes:
        raise ManifiestoGrassError(f"Claves faltantes en {contexto}: {sorted(faltantes)}.")
    return obj


def _validar_lista_str(valor: Any, *, campo: str) -> tuple[str, ...]:
    if not isinstance(valor, list) or not all(isinstance(x, str) for x in valor):
        raise ManifiestoGrassError(f"El campo {campo!r} debe ser una lista de cadenas.")
    return tuple(valor)


def _validar_mapa_str(valor: Any, *, campo: str) -> dict[str, str]:
    if not isinstance(valor, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in valor.items()):
        raise ManifiestoGrassError(f"El campo {campo!r} debe ser un objeto de cadenas.")
    return dict(valor)


def _validar_entero_estricto(valor: object, *, campo: str) -> int:
    if isinstance(valor, bool) or not isinstance(valor, int):
        raise ManifiestoGrassError(f"El campo {campo!r} debe ser un entero.")
    return valor


def _validar_bool_estricto(valor: object, *, campo: str) -> bool:
    if not isinstance(valor, bool):
        raise ManifiestoGrassError(f"El campo {campo!r} debe ser un booleano.")
    return valor


def _validar_grasscontrol_resumen_v1(obj: Any) -> dict[str, Any]:
    res = _validar_claves_cerradas(
        obj, esperadas=_CLAVES_GRASSCONTROL_RESUMEN_V1, contexto="huella.grasscontrol_resumen"
    )
    _validar_bool_estricto(res["extend_grass_distance"], campo="huella.grasscontrol_resumen.extend_grass_distance")
    if not isinstance(res["dyndolod_grass_mode"], str):
        raise ManifiestoGrassError("El campo 'huella.grasscontrol_resumen.dyndolod_grass_mode' debe ser una cadena.")
    _validar_bool_estricto(res["smooth_grass_placement"], campo="huella.grasscontrol_resumen.smooth_grass_placement")
    _validar_lista_str(
        res["only_pregenerate_world_spaces"], campo="huella.grasscontrol_resumen.only_pregenerate_world_spaces"
    )
    _validar_lista_str(
        res["skip_pregenerate_world_spaces"], campo="huella.grasscontrol_resumen.skip_pregenerate_world_spaces"
    )
    _validar_mapa_str(res["valores"], campo="huella.grasscontrol_resumen.valores")
    return res


def _validar_gch_resumen_v1(obj: Any) -> dict[str, Any] | None:
    if obj is None:
        return None
    res = _validar_claves_cerradas(obj, esperadas=_CLAVES_GCH_RESUMEN_V1, contexto="huella.gch_resumen")
    _validar_entero_estricto(res["set_grass_load_create"], campo="huella.gch_resumen.set_grass_load_create")
    _validar_entero_estricto(
        res["auto_grass_distance_settings"], campo="huella.gch_resumen.auto_grass_distance_settings"
    )
    _validar_entero_estricto(res["using_grass_lod"], campo="huella.gch_resumen.using_grass_lod")
    _validar_lista_str(res["force_grass_worlds"], campo="huella.gch_resumen.force_grass_worlds")
    _validar_lista_str(res["force_no_grass_worlds"], campo="huella.gch_resumen.force_no_grass_worlds")
    return res


def _validar_seasons_resumen_v1(obj: Any) -> dict[str, Any] | None:
    if obj is None:
        return None
    res = _validar_claves_cerradas(obj, esperadas=_CLAVES_SEASONS_RESUMEN_V1, contexto="huella.seasons_resumen")
    _validar_entero_estricto(res["season_type"], campo="huella.seasons_resumen.season_type")
    meses = res["meses"]
    if not isinstance(meses, dict) or not all(
        isinstance(k, str) and not isinstance(v, bool) and isinstance(v, int) for k, v in meses.items()
    ):
        raise ManifiestoGrassError("El campo 'huella.seasons_resumen.meses' debe ser un objeto str->int.")
    grass_por_estacion = res["grass_por_estacion"]
    if not isinstance(grass_por_estacion, dict) or not all(
        isinstance(k, str) and isinstance(v, bool) for k, v in grass_por_estacion.items()
    ):
        raise ManifiestoGrassError("El campo 'huella.seasons_resumen.grass_por_estacion' debe ser un objeto str->bool.")
    _validar_lista_str(res["estaciones_con_pasto_activo"], campo="huella.seasons_resumen.estaciones_con_pasto_activo")
    _validar_lista_str(res["worldspaces"], campo="huella.seasons_resumen.worldspaces")
    return res


def deserializar_manifiesto_grass(texto: str) -> ManifiestoGrass:
    """Parsea y valida fail-closed un manifiesto JSON contra el esquema v1 cerrado."""
    try:
        crudo = json.loads(texto)
    except json.JSONDecodeError as exc:
        raise ManifiestoGrassError(f"JSON de manifiesto inválido: {exc}") from exc

    raiz = _validar_claves_cerradas(crudo, esperadas=_CLAVES_RAIZ_V1, contexto="manifiesto")
    version = raiz["schema_version"]
    if isinstance(version, bool) or version != SCHEMA_VERSION_MANIFIESTO:
        raise ManifiestoGrassError(
            f"Versión schema_version no soportada: {version!r} (esperada {SCHEMA_VERSION_MANIFIESTO})."
        )

    h_raw = _validar_claves_cerradas(raiz["huella"], esperadas=_CLAVES_HUELLA_V1, contexto="huella")
    sha = _validar_sha256(h_raw["sha256"], campo="huella.sha256")
    plugins = _validar_lista_str(h_raw["plugins_y_orden"], campo="huella.plugins_y_orden")
    ini_grass = _validar_mapa_str(h_raw["ini_grass_efectivo"], campo="huella.ini_grass_efectivo")
    dll_hashes_raw = _validar_mapa_str(h_raw["dll_hashes"], campo="huella.dll_hashes")
    dll_hashes = {k: _validar_sha256(v, campo=f"huella.dll_hashes[{k!r}]") for k, v in dll_hashes_raw.items()}
    grasscontrol_resumen = _validar_grasscontrol_resumen_v1(h_raw["grasscontrol_resumen"])
    gch_resumen = _validar_gch_resumen_v1(h_raw["gch_resumen"])
    seasons_resumen = _validar_seasons_resumen_v1(h_raw["seasons_resumen"])
    alcance_w = _validar_lista_str(h_raw["alcance_w"], campo="huella.alcance_w")
    excluidos = _validar_lista_str(h_raw["excluidos_no_grass"], campo="huella.excluidos_no_grass")

    payload_verif = {
        "plugins_y_orden": list(plugins),
        "ini_grass_efectivo": ini_grass,
        "dll_hashes": dll_hashes,
        "grasscontrol_resumen": grasscontrol_resumen,
        "gch_resumen": gch_resumen,
        "seasons_resumen": seasons_resumen,
        "alcance_w": list(alcance_w),
        "excluidos_no_grass": list(excluidos),
    }
    if _calcular_sha_huella(payload_verif) != sha:
        raise ManifiestoGrassError("El sha256 de la huella no coincide con su contenido serializado.")

    huella = HuellaGrass(
        sha256=sha,
        plugins_y_orden=plugins,
        ini_grass_efectivo=MappingProxyType(ini_grass),
        dll_hashes=MappingProxyType(dll_hashes),
        grasscontrol_resumen=_congelar_json(h_raw["grasscontrol_resumen"]),
        gch_resumen=None if h_raw["gch_resumen"] is None else _congelar_json(h_raw["gch_resumen"]),
        seasons_resumen=None if h_raw["seasons_resumen"] is None else _congelar_json(h_raw["seasons_resumen"]),
        alcance_w=alcance_w,
        excluidos_no_grass=excluidos,
    )

    artefactos_raw = raiz["artefactos"]
    if not isinstance(artefactos_raw, list):
        raise ManifiestoGrassError("El campo 'artefactos' debe ser una lista.")
    entradas: list[EntradaArtefactoGrass] = []
    for idx, item in enumerate(artefactos_raw):
        a_obj = _validar_claves_cerradas(item, esperadas=_CLAVES_ARTEFACTO_V1, contexto=f"artefactos[{idx}]")
        rel = _validar_ruta_relativa_cgid(a_obj["ruta_relativa"])
        a_sha = _validar_sha256(a_obj["sha256"], campo=f"artefactos[{idx}].sha256")
        tam = a_obj["bytes"]
        if isinstance(tam, bool) or not isinstance(tam, int) or tam <= 0:
            raise ManifiestoGrassError(f"Tamaño inválido en artefactos[{idx}].bytes: {tam!r}.")
        entradas.append(EntradaArtefactoGrass(ruta_relativa=rel, sha256=a_sha, bytes=tam))

    return construir_manifiesto_grass(huella=huella, artefactos=entradas)


def cargar_manifiesto_grass(ruta: pathlib.Path) -> ManifiestoGrass:
    """Lee y valida un manifiesto v1 desde disco sin seguir enlaces ni ancestros enlazados."""
    info = _validar_ancestros_y_ruta_sin_enlaces(ruta)
    if not stat.S_ISREG(info.st_mode):
        raise ManifiestoGrassError(f"El manifiesto no es un archivo regular: {ruta}.")
    try:
        texto = ruta.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ManifiestoGrassError(f"Error leyendo manifiesto {ruta}: {exc}") from exc
    return deserializar_manifiesto_grass(texto)


def verificar_directorio_contra_manifiesto(
    directorio_grass: pathlib.Path,
    manifiesto: ManifiestoGrass,
) -> ResultadoVerificacionManifiesto:
    """Verifica fail-closed que los ``.cgid`` del directorio coincidan byte-a-byte con el manifiesto."""
    try:
        actuales = inventariar_cgid(directorio_grass)
    except ManifiestoGrassError as exc:
        return ResultadoVerificacionManifiesto(integro=False, errores=(str(exc),))

    esperados_map = {e.ruta_relativa: e for e in manifiesto.artefactos}
    actuales_map = {e.ruta_relativa: e for e in actuales}

    faltantes = tuple(sorted(k for k in esperados_map if k not in actuales_map))
    sobrantes = tuple(sorted(k for k in actuales_map if k not in esperados_map))
    alterados = tuple(
        sorted(
            k
            for k in esperados_map
            if k in actuales_map
            and (actuales_map[k].sha256 != esperados_map[k].sha256 or actuales_map[k].bytes != esperados_map[k].bytes)
        )
    )
    integro = not faltantes and not alterados and not sobrantes
    return ResultadoVerificacionManifiesto(
        integro=integro,
        faltantes=faltantes,
        alterados=alterados,
        sobrantes=sobrantes,
    )


def extraer_worldspaces_de_artefactos(artefactos: Sequence[EntradaArtefactoGrass]) -> tuple[str, ...]:
    """Extrae los prefijos de worldspace únicos presentes en los ``.cgid`` (normales o estacionales)."""
    vistos: set[str] = set()
    resultado: list[str] = []
    for entrada in artefactos:
        nombre = entrada.ruta_relativa.rsplit("/", 1)[-1]
        match = _CGID_WORLDSPACE_RE.match(nombre)
        if not match:
            continue
        ws = match.group("ws").lower()
        if ws not in vistos:
            vistos.add(ws)
            resultado.append(ws)
    return tuple(resultado)


def calcular_cobertura_w(
    alcance_w: Sequence[str],
    worldspaces_con_artefactos: Sequence[str],
) -> CoberturaWorldspaces:
    """Calcula la cobertura de artefactos sobre el alcance W (métrica de calidad, F0-E4)."""
    esperados = _normalizar_lista_ordenada_ci(alcance_w)
    presentes = {ws.strip().lower() for ws in worldspaces_con_artefactos if ws.strip()}
    cubiertos = tuple(ws for ws in esperados if ws.lower() in presentes)
    faltantes = tuple(ws for ws in esperados if ws.lower() not in presentes)
    porcentaje = 100.0 if not esperados else round(100.0 * len(cubiertos) / len(esperados), 2)
    return CoberturaWorldspaces(
        esperados=esperados,
        cubiertos=cubiertos,
        faltantes=faltantes,
        porcentaje=porcentaje,
        completa=len(faltantes) == 0,
    )


__all__ = [
    "CoberturaWorldspaces",
    "EntradaArtefactoGrass",
    "HuellaGrass",
    "ManifiestoGrass",
    "ManifiestoGrassError",
    "NOMBRE_MANIFIESTO_GRASS",
    "ResultadoVerificacionManifiesto",
    "SCHEMA_VERSION_MANIFIESTO",
    "calcular_cobertura_w",
    "calcular_huella_desde_archivos",
    "calcular_huella_grass",
    "cargar_manifiesto_grass",
    "construir_manifiesto_grass",
    "deserializar_manifiesto_grass",
    "extraer_worldspaces_de_artefactos",
    "guardar_manifiesto_grass",
    "inventariar_cgid",
    "serializar_manifiesto_grass",
    "verificar_directorio_contra_manifiesto",
]
