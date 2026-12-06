"""Telemetría informativa desde ``masterlist.yaml`` de LOOT (dirty/ITM/UDR y Bash Tags).

Extrae dos señales útiles para el operador a partir del ``masterlist.yaml`` ya
provisionado por :mod:`sky_claw.local.loot.masterlist_provision`:

1. **Plugins sucios confirmados por CRC32**: calcula el CRC32 real de cada
   plugin activo que tenga entradas ``dirty:`` en el masterlist (resolviendo su
   archivo físico ganador según la prioridad de MO2: ``overwrite`` > mods
   habilitados en ``modlist.txt`` > ``game/Data``). Un plugin ya limpiado con
   SSEEdit tiene otro CRC32 y **no** genera falsas alarmas.
2. **Bash Tags incondicionales**: extrae las etiquetas directas declaradas en
   ``tag:`` y contabiliza aparte las entradas condicionales sin inventar su
   evaluación.

Contrato fail-open: esta telemetría es estrictamente informativa y **nunca**
debe hacer fallar un sort de LOOT. Cualquier error de lectura o parseo YAML
degrada a un resultado vacío con un aviso explícito.
"""

from __future__ import annotations

import logging
import os
import pathlib
import threading
import zlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

import yaml  # type: ignore[import-untyped,unused-ignore]  # stubs de pyyaml presentes en CI, ausentes en venvs locales

from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, read_enabled_mods

logger = logging.getLogger(__name__)

_MAX_MASTERLIST_BYTES: Final[int] = 32 * 1024 * 1024  # 32 MiB (el masterlist SSE ronda ~6-8 MiB)
_MAX_CACHE_ENTRIES: Final[int] = 4
_CRC_CHUNK_BYTES: Final[int] = 65_536
_REGEX_METACHARS: Final[frozenset[str]] = frozenset("*?[]()^$\\|+/")
_PLUGIN_EXTENSIONS: Final[tuple[str, ...]] = (".esm", ".esp", ".esl")


@dataclass(frozen=True, slots=True)
class PluginSucioMasterlist:
    """Entrada ``dirty:`` confirmada por coincidencia exacta de CRC32."""

    plugin: str
    crc: str
    itm: int
    udr: int
    nav: int
    util: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugin": self.plugin,
            "crc": self.crc,
            "itm": self.itm,
            "udr": self.udr,
            "nav": self.nav,
            "util": self.util,
        }


@dataclass(frozen=True, slots=True)
class BashTagsPluginMasterlist:
    """Bash Tags incondicionales declarados en el masterlist para un plugin activo."""

    plugin: str
    tags: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugin": self.plugin,
            "tags": list(self.tags),
        }


@dataclass(frozen=True, slots=True)
class TelemetriaMasterlist:
    """Resumen estructurado y serializable de telemetría del masterlist."""

    plugins_analizados: int
    sucios: tuple[PluginSucioMasterlist, ...]
    bash_tags: tuple[BashTagsPluginMasterlist, ...]
    tags_condicionales_omitidos: int
    sin_verificar_crc: int
    avisos: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugins_analizados": self.plugins_analizados,
            "sucios": [s.to_dict() for s in self.sucios],
            "bash_tags": [b.to_dict() for b in self.bash_tags],
            "tags_condicionales_omitidos": self.tags_condicionales_omitidos,
            "sin_verificar_crc": self.sin_verificar_crc,
            "avisos": list(self.avisos),
        }


@dataclass(frozen=True, slots=True)
class _EntradaDirty:
    crc: int
    itm: int
    udr: int
    nav: int
    util: str


@dataclass(frozen=True, slots=True)
class _EntradaPluginIndice:
    nombre_canonico: str
    dirty: tuple[_EntradaDirty, ...]
    tags_incondicionales: tuple[str, ...]
    tags_condicionales: int


_CacheKey = tuple[str, int, int]
_CACHE_LOCK = threading.Lock()
_CACHE_INDICES: dict[_CacheKey, dict[str, _EntradaPluginIndice]] = {}


def limpiar_cache_masterlist_telemetry() -> None:
    """Vacía la caché en memoria de índices YAML (útil en tests)."""
    with _CACHE_LOCK:
        _CACHE_INDICES.clear()


def _es_nombre_literal_plugin(nombre: str) -> bool:
    """Descarta patrones regex o rutas: sólo nombres literales de plugin."""
    if not nombre or any(ch in _REGEX_METACHARS for ch in nombre):
        return False
    return nombre.lower().endswith(_PLUGIN_EXTENSIONS)


def _parsear_crc(valor: object) -> int | None:
    if isinstance(valor, bool):
        return None
    if isinstance(valor, int):
        return valor if 0 <= valor <= 0xFFFFFFFF else None
    if isinstance(valor, str):
        texto = valor.strip()
        if not texto:
            return None
        try:
            parsed = int(texto, 16)
        except ValueError:
            return None
        return parsed if 0 <= parsed <= 0xFFFFFFFF else None
    return None


def _parsear_entero_no_negativo(valor: object) -> int:
    if isinstance(valor, bool) or not isinstance(valor, int) or valor < 0:
        return 0
    return valor


def _parsear_dirty(raw_dirty: object) -> tuple[_EntradaDirty, ...]:
    if not isinstance(raw_dirty, list):
        return ()
    entradas: list[_EntradaDirty] = []
    for item in raw_dirty:
        if not isinstance(item, Mapping):
            continue
        crc = _parsear_crc(item.get("crc"))
        if crc is None:
            continue
        util_raw = item.get("util")
        util = util_raw.strip() if isinstance(util_raw, str) else ""
        entradas.append(
            _EntradaDirty(
                crc=crc,
                itm=_parsear_entero_no_negativo(item.get("itm")),
                udr=_parsear_entero_no_negativo(item.get("udr")),
                nav=_parsear_entero_no_negativo(item.get("nav")),
                util=util,
            )
        )
    return tuple(entradas)


def _parsear_tags(raw_tags: object) -> tuple[tuple[str, ...], int]:
    if not isinstance(raw_tags, list):
        return (), 0
    vistos: set[str] = set()
    directos: list[str] = []
    condicionales = 0
    for item in raw_tags:
        if isinstance(item, str):
            etiqueta = item.strip()
            if etiqueta and etiqueta not in vistos:
                vistos.add(etiqueta)
                directos.append(etiqueta)
        elif isinstance(item, Mapping):
            cond = item.get("condition")
            if isinstance(cond, str) and cond.strip():
                condicionales += 1
                continue
            nombre_raw = item.get("name")
            if isinstance(nombre_raw, str):
                etiqueta = nombre_raw.strip()
                if etiqueta and etiqueta not in vistos:
                    vistos.add(etiqueta)
                    directos.append(etiqueta)
    return tuple(directos), condicionales


def _indexar_documento_yaml(doc: object) -> dict[str, _EntradaPluginIndice]:
    if not isinstance(doc, Mapping):
        raise ValueError("El masterlist YAML no contiene un mapa raíz válido")
    plugins_raw = doc.get("plugins")
    if plugins_raw is None:
        return {}
    if not isinstance(plugins_raw, list):
        raise ValueError("La sección 'plugins' del masterlist YAML no es una lista")

    indice: dict[str, _EntradaPluginIndice] = {}
    for entry in plugins_raw:
        if not isinstance(entry, Mapping):
            continue
        nombre_raw = entry.get("name")
        if not isinstance(nombre_raw, str):
            continue
        nombre = nombre_raw.strip()
        if not _es_nombre_literal_plugin(nombre):
            continue
        dirty = _parsear_dirty(entry.get("dirty"))
        tags_dir, tags_cond = _parsear_tags(entry.get("tag"))
        if not dirty and not tags_dir and tags_cond == 0:
            continue
        clave = nombre.lower()
        previa = indice.get(clave)
        if previa is None:
            indice[clave] = _EntradaPluginIndice(
                nombre_canonico=nombre,
                dirty=dirty,
                tags_incondicionales=tags_dir,
                tags_condicionales=tags_cond,
            )
        else:
            # Si el masterlist declarara entradas repetidas para el mismo nombre,
            # se fusionan preservando orden y deduplicando tags.
            vistos = set(previa.tags_incondicionales)
            combinados = list(previa.tags_incondicionales)
            for tag in tags_dir:
                if tag not in vistos:
                    vistos.add(tag)
                    combinados.append(tag)
            indice[clave] = _EntradaPluginIndice(
                nombre_canonico=previa.nombre_canonico,
                dirty=previa.dirty + dirty,
                tags_incondicionales=tuple(combinados),
                tags_condicionales=previa.tags_condicionales + tags_cond,
            )
    return indice


def _cargar_indice_masterlist(ruta: pathlib.Path) -> dict[str, _EntradaPluginIndice]:
    if ruta.is_symlink() or not ruta.is_file():
        raise FileNotFoundError(f"Masterlist no disponible en {ruta}")
    st = ruta.stat()
    if st.st_size > _MAX_MASTERLIST_BYTES:
        raise ValueError(f"Masterlist excede el límite permitido ({st.st_size} bytes)")
    clave: _CacheKey = (str(ruta.resolve()), st.st_mtime_ns, st.st_size)

    with _CACHE_LOCK:
        en_cache = _CACHE_INDICES.get(clave)
        if en_cache is not None:
            return en_cache

    texto = ruta.read_text(encoding="utf-8")
    doc = (
        yaml.load(texto, Loader=yaml.CSafeLoader)  # nosec B506
        if hasattr(yaml, "CSafeLoader")
        else yaml.safe_load(texto)
    )
    indice = _indexar_documento_yaml(doc)

    with _CACHE_LOCK:
        if len(_CACHE_INDICES) >= _MAX_CACHE_ENTRIES:
            _CACHE_INDICES.pop(next(iter(_CACHE_INDICES)))
        _CACHE_INDICES[clave] = indice
    return indice


def _construir_capas_busqueda(
    *,
    game_data_dir: pathlib.Path | None,
    mo2_data_root: pathlib.Path | None,
    mods_dir: pathlib.Path | None,
    profile: str | None,
) -> tuple[list[pathlib.Path], bool]:
    """Devuelve ``(capas, capas_incompletas)`` en orden de prioridad decreciente de MO2.

    1. ``<mo2_data_root>/overwrite`` (máxima prioridad en MO2)
    2. Mods habilitados en ``modlist.txt`` del perfil (mayor prioridad primero)
    3. ``game_data_dir`` (base del juego + Creation Club)

    Si alguna capa superior (``overwrite``, ``modlist.txt`` o la carpeta ``mods``)
    no se pudo inspeccionar, ``capas_incompletas`` vale ``True`` y **no** se agrega
    ``game_data_dir`` para evitar confirmar un CRC sucio de una capa inferior que
    podría estar pisada por un mod limpio inaccesible.
    """
    capas: list[pathlib.Path] = []
    capas_incompletas = False
    if mo2_data_root is not None:
        overwrite = mo2_data_root / "overwrite"
        if overwrite.is_symlink():
            capas_incompletas = True
        elif overwrite.is_dir():
            capas.append(overwrite)
        if profile and not capas_incompletas:
            modlist_path = mo2_data_root / "profiles" / profile / "modlist.txt"
            if modlist_path.is_symlink():
                capas_incompletas = True
            elif modlist_path.is_file():
                try:
                    # read_enabled_mods devuelve prioridad CRECIENTE (último = ganador).
                    habilitados = read_enabled_mods(modlist_path)
                except (VfsAttestationError, OSError) as exc:
                    logger.warning("No se pudo leer modlist.txt para telemetría masterlist: %s", exc)
                    capas_incompletas = True
                    habilitados = ()
                if habilitados:
                    if mods_dir is None or mods_dir.is_symlink() or not mods_dir.is_dir():
                        capas_incompletas = True
                    else:
                        for nombre_mod in reversed(habilitados):
                            mod_dir = mods_dir / nombre_mod
                            if mod_dir.is_symlink():
                                capas_incompletas = True
                                break
                            if mod_dir.is_dir():
                                capas.append(mod_dir)
    if (
        not capas_incompletas
        and game_data_dir is not None
        and not game_data_dir.is_symlink()
        and game_data_dir.is_dir()
    ):
        capas.append(game_data_dir)
    return capas, capas_incompletas


def _ubicar_plugins_fisicos(
    claves_buscadas: set[str],
    capas: list[pathlib.Path],
) -> dict[str, pathlib.Path]:
    """Resuelve la ruta física ganadora (case-insensitive) para cada plugin solicitado.

    Fail-closed en la cadena de prioridad: si una capa superior falla al listarse
    (p. ej. ``PermissionError``), se detiene la búsqueda y no se cae a capas
    inferiores para los candidatos aún no resueltos (contarán como ``sin_verificar_crc``).
    """
    if not claves_buscadas or not capas:
        return {}
    encontrados: dict[str, pathlib.Path] = {}
    pendientes = set(claves_buscadas)
    for capa in capas:
        if not pendientes:
            break
        try:
            with os.scandir(capa) as it:
                for entry in it:
                    nombre_lower = entry.name.lower()
                    if nombre_lower not in pendientes:
                        continue
                    try:
                        if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    encontrados[nombre_lower] = pathlib.Path(entry.path)
                    pendientes.discard(nombre_lower)
        except OSError as exc:
            logger.warning("No se pudo inspeccionar la capa %s para telemetría masterlist: %s", capa, exc)
            break
    return encontrados


def _crc32_archivo(ruta: pathlib.Path) -> int | None:
    try:
        if ruta.is_symlink() or not ruta.is_file():
            return None
        crc = 0
        with ruta.open("rb") as fh:
            while chunk := fh.read(_CRC_CHUNK_BYTES):
                crc = zlib.crc32(chunk, crc)
        return crc & 0xFFFFFFFF
    except OSError:
        return None


def analizar_telemetria_masterlist(
    *,
    masterlist_yaml: pathlib.Path,
    plugins_activos: Iterable[str],
    game_data_dir: pathlib.Path | None = None,
    mo2_data_root: pathlib.Path | None = None,
    mods_dir: pathlib.Path | None = None,
    profile: str | None = None,
) -> TelemetriaMasterlist:
    """Analiza plugins activos contra ``masterlist.yaml`` (fail-open).

    Sólo calcula CRC32 para plugins activos que poseen entradas ``dirty:`` en el
    masterlist, evitando leer del disco el resto del load order.
    """
    activos_norm: list[str] = []
    vistos_activos: set[str] = set()
    for p in plugins_activos:
        clave = p.strip().lower()
        if clave and clave not in vistos_activos:
            vistos_activos.add(clave)
            activos_norm.append(clave)

    try:
        indice = _cargar_indice_masterlist(masterlist_yaml)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        logger.warning("Telemetría masterlist omitida: %s", exc)
        return TelemetriaMasterlist(
            plugins_analizados=len(activos_norm),
            sucios=(),
            bash_tags=(),
            tags_condicionales_omitidos=0,
            sin_verificar_crc=0,
            avisos=(f"No se pudo leer telemetría del masterlist: {exc}",),
        )

    candidatos_dirty = {clave for clave in activos_norm if (ent := indice.get(clave)) is not None and ent.dirty}
    capas, _capas_incompletas = _construir_capas_busqueda(
        game_data_dir=game_data_dir,
        mo2_data_root=mo2_data_root,
        mods_dir=mods_dir,
        profile=profile,
    )
    rutas_fisicas = _ubicar_plugins_fisicos(candidatos_dirty, capas)

    sucios: list[PluginSucioMasterlist] = []
    bash_tags: list[BashTagsPluginMasterlist] = []
    tags_cond_omitidos = 0
    sin_verificar_crc = 0

    for clave in activos_norm:
        entrada = indice.get(clave)
        if entrada is None:
            continue
        if entrada.tags_incondicionales:
            bash_tags.append(
                BashTagsPluginMasterlist(
                    plugin=entrada.nombre_canonico,
                    tags=entrada.tags_incondicionales,
                )
            )
        tags_cond_omitidos += entrada.tags_condicionales

        if entrada.dirty:
            ruta_plugin = rutas_fisicas.get(clave)
            if ruta_plugin is None:
                sin_verificar_crc += 1
                continue
            crc_real = _crc32_archivo(ruta_plugin)
            if crc_real is None:
                sin_verificar_crc += 1
                continue
            for dirty_info in entrada.dirty:
                if dirty_info.crc == crc_real:
                    sucios.append(
                        PluginSucioMasterlist(
                            plugin=entrada.nombre_canonico,
                            crc=f"0x{crc_real:08X}",
                            itm=dirty_info.itm,
                            udr=dirty_info.udr,
                            nav=dirty_info.nav,
                            util=dirty_info.util,
                        )
                    )
                    break

    return TelemetriaMasterlist(
        plugins_analizados=len(activos_norm),
        sucios=tuple(sucios),
        bash_tags=tuple(bash_tags),
        tags_condicionales_omitidos=tags_cond_omitidos,
        sin_verificar_crc=sin_verificar_crc,
        avisos=(),
    )
