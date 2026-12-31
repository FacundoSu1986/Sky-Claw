"""Selección específica de recursos WB315 para listas grandes de mods.

Evita resolver, hashear o copiar assets ajenos al parcheador de listas niveladas
(`.dds`, `.nif`, `.wav`, `.pex`, `.hkx`, etc.) sin ampliar los límites de
seguridad del protocolo del bridge (`vista_stock.py`: 2.048 rutas / 8 páginas).

Categorías acreditadas (verificadas contra Wrye Bash 315 `bosh/__init__.py` y
`game/skyrimse/__init__.py`):
- ``PLUGIN``: plugins raíz (`.esm`, `.esp`, `.esl`).
- ``TABLA_IDIOMA``: tablas sueltas `Strings/*.{strings,dlstrings,ilstrings}`.
- ``PLUGIN_INI``: `<plugin>.ini` raíz cuyo stem coincide con un plugin de la vista.
- ``BSA_REQUERIDO``: BSA sellado base, o BSA raíz adjunto a un plugin localizado
  (`TES4.flags & 0x80`) / declarado en `[Archive]` (`sResourceArchiveList`,
  `sResourceArchiveList2`) que contenga carpeta `strings` o no pueda descartarse
  de forma segura (fail-safe si la cabecera es ilegible o carece de nombres).
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import struct
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from sky_claw.local.mo2 import wb315_copia as copia
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock as puente
from sky_claw.local.mo2.wrye_bash_contract import _path
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME as PATCH_NAME
from sky_claw.local.validators.plugin_header import PluginHeaderError, read_tes4_record

if TYPE_CHECKING:
    from sky_claw.local.mo2.wb315_vista import Entrada

_EXT_PLUGIN = (".esm", ".esp", ".esl")
_EXT_STRINGS = (".strings", ".dlstrings", ".ilstrings")
_EXT_BSA = (".bsa", ".ba2")
_TES4_FLAG_LOCALIZED = 0x80
_BSA_MAGIC = b"BSA\x00"
_BSA_VERSIONS = (104, 105)
_BSA_HEADER_SIZE = 36
_BSA_ARCHIVE_FLAG_DIR_NAMES = 0x1
_BSA_MAX_FOLDERS = 100_000
_BSA_MAX_FILES_PER_FOLDER = 10_000_000
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_RE_PATCH_NAME = re.compile(r"bashed patch(?:,.*)?\.(esp|esm|esl)")
_TEXTURES_SUFFIX = " - textures.bsa"
_INI_ARCHIVE_KEYS = frozenset({"sresourcearchivelist", "sresourcearchivelist2"})


class CategoriaRecursoWB315(StrEnum):
    """Clasificación de los recursos acreditados que WB315 necesita en `game/Data`."""

    PLUGIN = "plugin"
    TABLA_IDIOMA = "tabla_idioma"
    PLUGIN_INI = "plugin_ini"
    BSA_REQUERIDO = "bsa_requerido"


@dataclass(frozen=True, slots=True)
class ResumenSeleccionWB315:
    """Métricas observables del filtrado sin exponer contenido de archivos."""

    archivos_escaneados: int
    archivos_seleccionados: int
    archivos_omitidos: int
    plugins: int
    tablas_idioma: int
    plugin_inis: int
    bsas_seleccionados: int
    bsas_omitidos: int
    bytes_origen_total: int
    bytes_seleccionados: int


@dataclass(frozen=True, slots=True)
class ResultadoSeleccionWB315:
    """Salida unificada del selector: ganadores virtuales, inventario de copia y métricas."""

    ganadores: dict[str, Entrada]
    inventario_mods: dict[str, str]
    resumen: ResumenSeleccionWB315
    #: Todos los que hay en la raíz de alguna capa, también los que Wrye Bash no necesita leer.
    bsa_a_la_vista: frozenset[str]


@dataclass(frozen=True, slots=True)
class _Candidato:
    archivo: Path
    ruta: str
    tamano: int


@dataclass(slots=True)
class _CapaEscaneada:
    nombre: str
    raiz: Path
    plugins: dict[str, _Candidato]
    strings: dict[str, _Candidato]
    inis: dict[str, _Candidato]
    bsas: dict[str, _Candidato]
    bsa_a_la_vista: set[str]
    archivos_escaneados: int = 0
    bytes_total: int = 0


def _validar_info_regular(info: os.stat_result, ruta: Path) -> None:
    if stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"reparse point no permitido: {ruta}")
    if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
        raise ValueError(f"hardlink no permitido: {ruta}")


def _sha256_archivo(ruta: Path) -> str:
    with ruta.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def bsa_tiene_carpeta_strings(ruta: Path) -> bool | None:
    """Determina si un BSA v104/v105 contiene la carpeta `strings` leyendo solo cabeceras.

    Devuelve ``True`` si contiene `strings`, ``False`` si es un BSA válido sin ella,
    o ``None`` (fail-safe) si no puede leerse, está truncado o no declara nombres de
    carpeta (`archive_flags & 0x1 == 0`).
    """
    try:
        with ruta.open("rb") as f:
            hdr = f.read(_BSA_HEADER_SIZE)
            if len(hdr) != _BSA_HEADER_SIZE:
                return None
            magic, version, offset, archive_flags, folder_count, _, _, _, _ = struct.unpack("<4s8I", hdr)
            if (
                magic != _BSA_MAGIC
                or version not in _BSA_VERSIONS
                or offset < _BSA_HEADER_SIZE
                or folder_count > _BSA_MAX_FOLDERS
                or not (archive_flags & _BSA_ARCHIVE_FLAG_DIR_NAMES)
            ):
                return None
            if folder_count == 0:
                return False
            f.seek(offset)
            rec_fmt = "<QIIQ" if version == 105 else "<QII"
            rec_size = struct.calcsize(rec_fmt)
            rec_buf = f.read(folder_count * rec_size)
            if len(rec_buf) != folder_count * rec_size:
                return None
            counts = [struct.unpack_from(rec_fmt, rec_buf, i * rec_size)[1] for i in range(folder_count)]
            for count in counts:
                if count > _BSA_MAX_FILES_PER_FOLDER:
                    return None
                nlen_raw = f.read(1)
                if len(nlen_raw) != 1:
                    return None
                nlen = nlen_raw[0]
                if nlen == 0:
                    return None
                raw_name = f.read(nlen)
                if len(raw_name) != nlen:
                    return None
                nombre = (
                    raw_name.rstrip(b"\x00").decode("cp1252", errors="replace").replace("\\", "/").strip("/").lower()
                )
                if nombre == "strings" or nombre.startswith("strings/"):
                    return True
                if count:
                    f.seek(count * 16, os.SEEK_CUR)
    except (OSError, struct.error):
        return None
    return False


def bsas_en_ini(ruta_ini: Path) -> frozenset[str]:
    """Extrae nombres `.bsa` (en minúsculas) de `[Archive]` `sResourceArchiveList(2)`."""
    try:
        bruto = ruta_ini.read_bytes()
    except OSError:
        return frozenset()
    try:
        texto = bruto.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = bruto.decode("cp1252", errors="replace")
    encontrados: set[str] = set()
    seccion = ""
    for linea_raw in texto.splitlines():
        linea = linea_raw.strip()
        if not linea or linea.startswith((";", "#")):
            continue
        if linea.startswith("[") and "]" in linea:
            seccion = linea[1 : linea.index("]")].strip().lower()
            continue
        if seccion != "archive" or "=" not in linea:
            continue
        clave, _, valor = linea.partition("=")
        if clave.strip().lower() not in _INI_ARCHIVE_KEYS:
            continue
        for item in valor.split(","):
            nombre = item.strip().lower()
            if nombre.endswith(".bsa"):
                encontrados.add(nombre)
    return frozenset(encontrados)


def plugin_es_localizado(ruta_plugin: Path) -> bool:
    """Devuelve ``True`` si la cabecera TES4 del plugin declara el flag `localized` (`0x80`)."""
    try:
        with ruta_plugin.open("rb") as f:
            tes4 = read_tes4_record(f, ruta_plugin.name)
    except (OSError, PluginHeaderError):
        return False
    return bool(tes4.flags & _TES4_FLAG_LOCALIZED)


def _es_adjunto_a_localizado(clave_bsa: str, stems_localizados: set[str]) -> bool:
    if not stems_localizados:
        return False
    if clave_bsa.endswith(_TEXTURES_SUFFIX):
        stem = clave_bsa[: -len(_TEXTURES_SUFFIX)]
        return stem in stems_localizados
    return clave_bsa[:-4] in stems_localizados


def _es_ruta_prohibida_wb315(partes: tuple[str, ...]) -> bool:
    """Detecta datos de Bash externos, archivos ocultos `.ghost` y parches Bashed previos."""
    nombre_low = partes[-1].lower()
    return (
        partes[0].lower() in {"bashtags", "bash patches"}
        or nombre_low.endswith(".ghost")
        or _RE_PATCH_NAME.fullmatch(nombre_low) is not None
    )


def _validar_componente_y_formato(
    partes: tuple[str, ...],
    *,
    es_directorio: bool,
    validar_formatos: frozenset[str],
) -> None:
    for parte in partes:
        puente.validar_nombre(parte)
    if es_directorio:
        return
    nombre = partes[-1]
    nombre_validado = nombre[: -len(".mohidden")] if nombre.lower().endswith(".mohidden") else nombre
    _, ext = os.path.splitext(nombre_validado)
    if (
        not nombre_validado
        or ext.lower() not in validar_formatos
        or _es_ruta_prohibida_wb315((*partes[:-1], nombre_validado))
    ):
        raise ValueError("Contenido de mod fuera del alcance de listas niveladas.")


def _escanear_capa(
    nombre: str,
    raiz: Path,
    *,
    es_mod: bool,
    validar_formatos: frozenset[str] | None,
) -> _CapaEscaneada:
    """Recorre una capa con `os.scandir` en una sola pasada link-aware.

    Valida la cadena de ancestros de `raiz` una sola vez y cada hijo mediante
    `os.lstat` (en Windows `DirEntry.stat()` deja `st_nlink == 0`, por lo que
    no detectaría hardlinks) sin seguir enlaces ni abrir archivos ajenos al
    contrato de WB315.
    """
    raiz_valida = _path(raiz)
    if not raiz_valida.is_dir():
        raise ValueError(f"carpeta de capa ausente o inválida: {raiz}")
    capa = _CapaEscaneada(
        nombre=nombre, raiz=raiz_valida, plugins={}, strings={}, inis={}, bsas={}, bsa_a_la_vista=set()
    )
    vistas: set[str] = set()
    pila: list[tuple[Path, tuple[str, ...], bool]] = [(raiz_valida, (), False)]
    while pila:
        actual, prefijo, en_mohidden = pila.pop()
        with os.scandir(actual) as it:
            entradas = sorted(it, key=lambda e: e.name)
        for entry in entradas:
            ruta_fisica = Path(entry.path)
            info = os.lstat(ruta_fisica)
            _validar_info_regular(info, ruta_fisica)
            partes = (*prefijo, entry.name)
            oculto = en_mohidden or entry.name.lower().endswith(".mohidden")
            if stat.S_ISDIR(info.st_mode):
                if validar_formatos is not None:
                    _validar_componente_y_formato(partes, es_directorio=True, validar_formatos=validar_formatos)
                if not oculto:
                    pila.append((ruta_fisica, partes, False))
                elif validar_formatos is not None:
                    # Incluso bajo .mohidden se validan enlaces y formatos cuando se exige validación de origen.
                    pila.append((ruta_fisica, partes, True))
                continue
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(f"entrada especial no permitida: {ruta_fisica}")
            if validar_formatos is not None:
                _validar_componente_y_formato(partes, es_directorio=False, validar_formatos=validar_formatos)
            capa.archivos_escaneados += 1
            capa.bytes_total += info.st_size
            if oculto:
                continue
            if _es_ruta_prohibida_wb315(partes):
                raise ValueError("datos de Bash externos, parche u ocultación sin correspondencia demostrada")
            if es_mod and len(partes) == 1 and entry.name.lower() == "meta.ini":
                continue
            rel = "/".join(partes)
            clave = rel.lower()
            if clave in vistas or clave == PATCH_NAME.lower() or not rel:
                raise ValueError("entrada ambigua o parche anterior en la vista")
            vistas.add(clave)
            _, ext = os.path.splitext(entry.name)
            ext_low = ext.lower()
            if len(partes) == 1:
                if ext_low in _EXT_BSA:
                    capa.bsa_a_la_vista.add(clave)
                if ext_low in _EXT_PLUGIN:
                    capa.plugins[clave] = _Candidato(ruta_fisica, rel, info.st_size)
                elif ext_low == ".ini":
                    capa.inis[clave] = _Candidato(ruta_fisica, rel, info.st_size)
                elif ext_low == ".bsa":
                    capa.bsas[clave] = _Candidato(ruta_fisica, rel, info.st_size)
            elif len(partes) == 2 and partes[0].lower() == "strings" and ext_low in _EXT_STRINGS:
                capa.strings[clave] = _Candidato(ruta_fisica, rel, info.st_size)
    return capa


def seleccionar_recursos_wb315(
    data: Path,
    capas_mods: Sequence[tuple[str, Path]],
    *,
    bsas_ini_paths: Sequence[Path] = (),
    validar_formatos: frozenset[str] | None = None,
    incluir_inventario_mods: bool = False,
) -> ResultadoSeleccionWB315:
    """Selecciona únicamente los recursos acreditados de WB315 preservando prioridades MO2."""
    from sky_claw.local.mo2.wb315_vista import Entrada

    capa_data = _escanear_capa("", data, es_mod=False, validar_formatos=None)
    capas_mod = [
        _escanear_capa(nombre, ruta_mod, es_mod=True, validar_formatos=validar_formatos)
        for nombre, ruta_mod in capas_mods
    ]

    plugins_win: dict[str, _Candidato] = {}
    strings_win: dict[str, _Candidato] = {}
    inis_win: dict[str, _Candidato] = {}
    bsas_win: dict[str, _Candidato] = {}

    for capa in (capa_data, *capas_mod):
        plugins_win.update(capa.plugins)
        strings_win.update(capa.strings)
        inis_win.update(capa.inis)
        bsas_win.update(capa.bsas)

    stems_plugins = {clave[:-4] for clave in plugins_win}
    stems_localizados = {clave[:-4] for clave, cand in plugins_win.items() if plugin_es_localizado(cand.archivo)}
    plugin_inis_sel = {clave: cand for clave, cand in inis_win.items() if clave[:-4] in stems_plugins}

    bsas_declarados: set[str] = set()
    for ini_path in bsas_ini_paths:
        bsas_declarados.update(bsas_en_ini(ini_path))
    for cand in plugin_inis_sel.values():
        bsas_declarados.update(bsas_en_ini(cand.archivo))

    bsa_sellado = str(copia.RECURSOS["archive"]).lower()
    bsas_sel: dict[str, _Candidato] = {}
    bsas_omitidos = 0
    for clave, cand in sorted(bsas_win.items()):
        if clave == bsa_sellado:
            bsas_sel[clave] = cand
            continue
        if (clave in bsas_declarados or _es_adjunto_a_localizado(clave, stems_localizados)) and (
            bsa_tiene_carpeta_strings(cand.archivo) is not False
        ):
            bsas_sel[clave] = cand
            continue
        bsas_omitidos += 1

    seleccionados_map: dict[str, _Candidato] = {}
    seleccionados_map.update(plugins_win)
    seleccionados_map.update(strings_win)
    seleccionados_map.update(plugin_inis_sel)
    seleccionados_map.update(bsas_sel)

    cache_hashes: dict[Path, str] = {}

    def _digest(ruta: Path) -> str:
        huella = cache_hashes.get(ruta)
        if huella is None:
            huella = _sha256_archivo(ruta)
            cache_hashes[ruta] = huella
        return huella

    ganadores: dict[str, Entrada] = {
        clave: Entrada(cand.archivo, cand.ruta, _digest(cand.archivo))
        for clave, cand in sorted(seleccionados_map.items())
    }

    inventario_mods: dict[str, str] = {}
    if incluir_inventario_mods:
        claves_sel = set(seleccionados_map)
        for capa in capas_mod:
            prefijo_mod = f"mods/{capa.nombre}/"
            inventario_mods[prefijo_mod] = "directory"
            for bucket in (capa.plugins, capa.strings, capa.inis, capa.bsas):
                for clave, cand in bucket.items():
                    if clave not in claves_sel:
                        continue
                    partes = cand.ruta.split("/")
                    if len(partes) > 1:
                        for i in range(1, len(partes)):
                            inventario_mods[prefijo_mod + "/".join(partes[:i]) + "/"] = "directory"
                    inventario_mods[prefijo_mod + cand.ruta] = _digest(cand.archivo)

    escaneados = capa_data.archivos_escaneados + sum(c.archivos_escaneados for c in capas_mod)
    bytes_total = capa_data.bytes_total + sum(c.bytes_total for c in capas_mod)
    bytes_sel = sum(cand.tamano for cand in seleccionados_map.values())
    seleccionados_n = len(seleccionados_map)
    resumen = ResumenSeleccionWB315(
        archivos_escaneados=escaneados,
        archivos_seleccionados=seleccionados_n,
        archivos_omitidos=max(0, escaneados - seleccionados_n),
        plugins=len(plugins_win),
        tablas_idioma=len(strings_win),
        plugin_inis=len(plugin_inis_sel),
        bsas_seleccionados=len(bsas_sel),
        bsas_omitidos=bsas_omitidos,
        bytes_origen_total=bytes_total,
        bytes_seleccionados=bytes_sel,
    )
    return ResultadoSeleccionWB315(
        ganadores=ganadores,
        inventario_mods=inventario_mods,
        resumen=resumen,
        bsa_a_la_vista=frozenset().union(*(c.bsa_a_la_vista for c in (capa_data, *capas_mod))),
    )
