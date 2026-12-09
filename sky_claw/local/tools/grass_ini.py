"""Contrato de ``GrassControl.ini`` (NGIO-NG 2.3.1) y gate de sombra compartido (PR-G).

Responsabilidades:
1. **Gate de sombra compartido en ``overwrite`` (invariante I-3):** extrae la
   inspección link-safe y resistente a TOCTOU que verifica que ``overwrite/`` de
   MO2 no imponga bytes diferentes (ni contenga enlaces/junctions/reparse points)
   sobre los INIs escritos por Sky-Claw en un mod regular.
2. **Lector y escritor semántico de ``GrassControl.ini`` (F0-E2):** escribe el
   conjunto completo de claves documentadas de NGIO-NG 2.3.1 —incluyendo
   ``Asked-Enable-Raycast-Warning=True`` y ``Ray-cast-error-message=False`` para
   evitar el diálogo modal en el menú principal durante generaciones desatendidas—
   y conserva los valores efectivos de ``Extend-grass-distance``,
   ``DynDOLOD-Grass-Mode``, ``Smooth-grass-placement`` y
   ``Skip-pregenerate-world-spaces`` salvo override explícito.
3. **Escritura atómica sin ``.bak``:** los escritores de INI de grass escriben vía
   archivo temporal + ``os.replace`` y rechazan destinos enlazados, sin dejar
   archivos ``.bak`` sueltos dentro de los mods.
"""

from __future__ import annotations

import contextlib
import os
import pathlib
import stat
import uuid
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

from sky_claw.app.security.links import (
    link_kind_and_identity_or_raise_with_retry,
    reject_unclassified_reparse_point,
    same_file_identity,
)
from sky_claw.local.mo2.vfs_attestation import read_enabled_mods

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    _ReadBytesHook = Callable[[pathlib.Path, os.stat_result], bytes]
    _InspectLinkHook = Callable[[pathlib.Path], tuple[str | None, os.stat_result | None]]

#: Ruta relativa de ``GrassControl.ini`` dentro de un mod MO2 o de ``overwrite``.
GRASSCONTROL_REL = pathlib.PurePosixPath("SKSE/Plugins/GrassControl.ini")
#: Sección exigida por NGIO-NG (``CSimpleIniA``, ``[GrassConfig]``).
GRASSCONTROL_SECTION = "GrassConfig"
#: Clave que restringe la pregeneración a los worldspaces con pasto.
CLAVE_WORLDSPACES = "Only-pregenerate-world-spaces"

#: Claves efectivas que se conservan al regenerar ``GrassControl.ini`` salvo override explícito.
CLAVES_CONSERVADAS_GRASSCONTROL: tuple[str, ...] = (
    "Extend-grass-distance",
    "DynDOLOD-Grass-Mode",
    "Smooth-grass-placement",
    "Skip-pregenerate-world-spaces",
)

#: Conjunto completo de claves documentadas de NGIO-NG 2.3.1 (F0-E2).
#: Incluir todas evita que NGIO-NG 2.3.1 reescriba ``GrassControl.ini`` en ``overwrite/``
#: y evita el diálogo modal de raycast en el menú principal.
DEFAULTS_GRASSCONTROL_2_3_1: Mapping[str, str] = MappingProxyType(
    {
        "Use-grass-cache": "False",
        "Only-load-from-cache": "False",
        "Extend-grass-distance": "False",
        "Extend-grass-count": "False",
        "Super-dense-grass": "False",
        "Super-dense-mode": "8",
        "DynDOLOD-Grass-Mode": "0",
        "Overwrite-grass-distance": "0",
        "Overwrite-grass-fade-range": "0",
        "Overwrite-min-grass-size": "0",
        "Global-grass-scale": "1",
        "Ensure-max-grass-types-setting": "15",
        "Only-pregenerate-world-spaces": '""',
        "Skip-pregenerate-world-spaces": '""',
        "Max-failures-per-cell": "2",
        "Asked-Enable-Raycast-Warning": "True",
        "Ray-cast-error-message": "False",
        "Grass-cliffs-min-slope": "0",
        "Grass-cliffs-max-slope": "0",
        "Collision-preload-grid": "False",
        "Overwrite-grass-fade-in-time": "0",
        "Freeze-check-interval": "60",
        "Freeze-check-timeout": "60",
        "Updating-Cache": "False",
        "Load-from-BSA": "True",
        "Threaded-grass-placement": "True",
        "Smooth-grass-placement": "True",
    }
)

_CANONICO_POR_MINUSCULA: Mapping[str, str] = MappingProxyType(
    {clave.lower(): clave for clave in DEFAULTS_GRASSCONTROL_2_3_1}
)
_BOM = b"\xef\xbb\xbf"
_COMMENT_PREFIXES = (";", "#")
_EOL_CRLF = "\r\n"


class GrassIniError(Exception):
    """Error de lectura, validación o escritura de INIs de grass."""


class SombraEnOverwriteError(GrassIniError):
    """``overwrite/`` sombrea un INI generado con bytes distintos o no se pudo inspeccionar."""


# ---------------------------------------------------------------------------
# Gate de sombra compartido en overwrite (invariante I-3, link-safe / TOCTOU)
# ---------------------------------------------------------------------------


def _reject_link_or_reparse(
    path: pathlib.Path,
    link_kind: str | None,
    info: os.stat_result,
) -> None:
    """Rechaza enlaces conocidos y cualquier reparse tag no clasificado."""
    if link_kind is not None:
        raise OSError(f"el componente '{path}' es un {link_kind}")
    reject_unclassified_reparse_point(path, info)


def _inspect_real_directory_chain(
    root: pathlib.Path,
    *,
    _inspect_link: _InspectLinkHook | None = None,
) -> list[tuple[pathlib.Path, os.stat_result]]:
    """Captura cada directorio de *root* con lstat, sin cruzar enlaces/reparse points."""
    if not root.is_absolute() or ".." in root.parts:
        raise OSError(f"la raíz '{root}' no es una ruta absoluta segura")

    inspect_fn = _inspect_link or link_kind_and_identity_or_raise_with_retry
    current = pathlib.Path(root.anchor)
    captured: list[tuple[pathlib.Path, os.stat_result]] = []
    for component in ("", *root.parts[1:]):
        if component:
            current = current / component
        link_kind, info = inspect_fn(current)
        if info is None:
            raise FileNotFoundError(f"el directorio '{current}' no existe")
        _reject_link_or_reparse(current, link_kind, info)
        if not stat.S_ISDIR(info.st_mode):
            raise OSError(f"el componente '{current}' no es un directorio")
        captured.append((current, info))
    return captured


def _revalidate_real_directories(
    captured: list[tuple[pathlib.Path, os.stat_result]],
    *,
    _inspect_link: _InspectLinkHook | None = None,
) -> None:
    """Confirma que los directorios capturados siguen siendo los mismos y reales."""
    inspect_fn = _inspect_link or link_kind_and_identity_or_raise_with_retry
    for path, before in reversed(captured):
        link_kind, after = inspect_fn(path)
        if after is None:
            raise OSError(f"el directorio '{path}' desapareció durante la inspección")
        _reject_link_or_reparse(path, link_kind, after)
        if not stat.S_ISDIR(after.st_mode) or not same_file_identity(before, after):
            raise OSError(f"la identidad del directorio '{path}' cambió durante la inspección")


def _read_file_bytes_link_safe(path: pathlib.Path, expected: os.stat_result) -> bytes:
    """Lee un archivo regular y confirma la identidad del handle frente a lstat."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or not same_file_identity(expected, opened):
            raise OSError(f"el archivo '{path}' cambió entre lstat y open")

        content = bytearray()
        while chunk := os.read(descriptor, 64 * 1024):
            content.extend(chunk)

        after_read = os.fstat(descriptor)
        if (
            not same_file_identity(opened, after_read)
            or opened.st_size != after_read.st_size
            or opened.st_mtime_ns != after_read.st_mtime_ns
            or opened.st_ctime_ns != after_read.st_ctime_ns
        ):
            # El metadata solo detecta una mutación concurrente durante la
            # lectura; la identidad de contenido siempre se decide por bytes.
            raise OSError(f"el contenido del archivo '{path}' cambió durante la lectura")
        return bytes(content)
    finally:
        os.close(descriptor)


def _read_regular_file_beneath(
    root: pathlib.Path,
    relative_path: pathlib.PurePosixPath,
    *,
    allow_missing: bool,
    expected_size: int | None = None,
    _read_file_bytes: _ReadBytesHook | None = None,
    _inspect_link: _InspectLinkHook | None = None,
) -> bytes | None:
    """Lee un archivo bajo *root* tras inspeccionar y revalidar toda la cadena física.

    ``None`` significa exclusivamente que falta algún componente del path. Errores
    de permisos, I/O, enlaces, reparse points y tipos inesperados se propagan. Si
    se pasa ``expected_size``, un tamaño distinto se rechaza antes de leer; un
    tamaño igual nunca sustituye la comparación byte-exact del caller.
    """
    if relative_path.is_absolute() or not relative_path.parts or ".." in relative_path.parts:
        raise OSError(f"ruta relativa insegura: {relative_path}")

    inspect_fn = _inspect_link or link_kind_and_identity_or_raise_with_retry
    read_fn = _read_file_bytes or _read_file_bytes_link_safe

    captured_dirs = _inspect_real_directory_chain(root, _inspect_link=inspect_fn)
    current = root
    for index, component in enumerate(relative_path.parts):
        path = current / component
        link_kind, info = inspect_fn(path)
        if info is None:
            if not allow_missing:
                raise FileNotFoundError(f"falta el archivo generado '{path}'")
            _revalidate_real_directories(captured_dirs, _inspect_link=inspect_fn)
            # Re-chequea ausencia: un error transitorio de I/O no se convierte en
            # "no existe", y la segunda lectura detecta creación durante el gate.
            _link_kind, appeared = inspect_fn(path)
            if appeared is not None:
                raise OSError(f"el path '{path}' apareció durante la inspección")
            _revalidate_real_directories(captured_dirs, _inspect_link=inspect_fn)
            return None

        _reject_link_or_reparse(path, link_kind, info)
        is_file = index == len(relative_path.parts) - 1
        if is_file:
            if not stat.S_ISREG(info.st_mode):
                raise OSError(f"el archivo esperado '{path}' no es un archivo regular")
            if expected_size is not None and info.st_size != expected_size:
                raise OSError(f"tamaño distinto al generado: overwrite={info.st_size}, configuración={expected_size}")
            content = read_fn(path, info)
            final_kind, final_info = inspect_fn(path)
            if final_info is None:
                raise OSError(f"el archivo '{path}' desapareció durante la lectura")
            _reject_link_or_reparse(path, final_kind, final_info)
            if not stat.S_ISREG(final_info.st_mode) or not same_file_identity(info, final_info):
                raise OSError(f"la identidad del archivo '{path}' cambió durante la lectura")
            _revalidate_real_directories(captured_dirs, _inspect_link=inspect_fn)
            return content

        if not stat.S_ISDIR(info.st_mode):
            raise OSError(f"el componente intermedio '{path}' no es un directorio")
        captured_dirs.append((path, info))
        current = path

    raise OSError(f"la ruta relativa '{relative_path}' no identifica un archivo")


def verificar_sin_sombra_en_overwrite(
    data_root: pathlib.Path,
    mod_dir: pathlib.Path,
    rutas_relativas: Sequence[pathlib.PurePosixPath | str],
    *,
    esperados: Mapping[pathlib.PurePosixPath, bytes] | None = None,
    _read_file_bytes: _ReadBytesHook | None = None,
    _inspect_link: _InspectLinkHook | None = None,
) -> None:
    """Gate de sombra compartido (invariante I-3): ``overwrite`` ausente o byte-idéntico.

    En MO2 ``overwrite/`` tiene prioridad sobre todos los mods regulares. Antes de
    activar o pisar un INI en un mod, exige que ``overwrite`` no contenga una versión
    distinta ni enlaces/reparse points o rutas ilegibles (fail-closed).

    Args:
        data_root: Raíz de datos de la instancia MO2 (donde vive ``overwrite/``).
        mod_dir: Directorio del mod (o staging) que contiene los archivos generados.
        rutas_relativas: Rutas relativas (p.ej. ``SKSE/Plugins/GrassControl.ini``).
        esperados: Opcional; bytes ya renderizados en memoria para pre-chequear
            ``overwrite`` antes de escribir en disco.
    """
    if not rutas_relativas:
        raise ValueError("rutas_relativas no puede estar vacía")

    for raw_rel in rutas_relativas:
        raw_text = raw_rel.as_posix() if isinstance(raw_rel, pathlib.PurePosixPath) else raw_rel
        if "\\" in raw_text:
            raise ValueError(f"ruta relativa debe usar separador POSIX '/': {raw_rel!r}")
        relative_path = raw_rel if isinstance(raw_rel, pathlib.PurePosixPath) else pathlib.PurePosixPath(raw_rel)
        relative_name = relative_path.as_posix()

        if esperados is not None and relative_path in esperados:
            generated_bytes = esperados[relative_path]
        else:
            generated_path = mod_dir.joinpath(*relative_path.parts)
            try:
                leido = _read_regular_file_beneath(
                    mod_dir,
                    relative_path,
                    allow_missing=False,
                    _read_file_bytes=_read_file_bytes,
                    _inspect_link=_inspect_link,
                )
            except (OSError, ValueError) as exc:
                raise SombraEnOverwriteError(
                    f"No se pudo inspeccionar el archivo generado {relative_name} en {generated_path}: {exc}"
                ) from exc
            if leido is None:
                raise SombraEnOverwriteError(
                    f"No se pudo inspeccionar el archivo generado {relative_name} en {generated_path}: falta el archivo."
                )
            generated_bytes = leido

        overwrite_relative = pathlib.PurePosixPath("overwrite").joinpath(relative_path)
        overwrite_path = data_root.joinpath(*overwrite_relative.parts)
        try:
            overwrite_bytes = _read_regular_file_beneath(
                data_root,
                overwrite_relative,
                allow_missing=True,
                expected_size=len(generated_bytes),
                _read_file_bytes=_read_file_bytes,
                _inspect_link=_inspect_link,
            )
        except (OSError, ValueError) as exc:
            raise SombraEnOverwriteError(
                f"No se pudo demostrar que el archivo generado {relative_name} será efectivo: "
                f"no se pudo inspeccionar overwrite en {overwrite_path}: {exc}"
            ) from exc

        if overwrite_bytes is not None and overwrite_bytes != generated_bytes:
            raise SombraEnOverwriteError(
                f"El archivo generado {relative_name} no será efectivo: "
                f"overwrite contiene bytes diferentes en {overwrite_path}."
            )


# ---------------------------------------------------------------------------
# Escritura atómica compartida (sin .bak, rechaza destino enlazado)
# ---------------------------------------------------------------------------


def _inspeccionar_cadena_existente_sin_enlaces(ruta_dir: pathlib.Path) -> pathlib.Path:
    """Recorre todos los componentes existentes desde la raíz hasta *ruta_dir* sin resolver enlaces.

    Usa ``os.path.abspath`` (nunca ``Path.resolve()``) para no atravesar symlinks ni junctions
    antes de inspeccionar cada tramo con ``lstat``. Se detiene al primer componente ausente
    (que podrá ser creado luego con ``mkdir``).
    """
    abs_dir = pathlib.Path(os.path.abspath(ruta_dir))
    if not abs_dir.is_absolute() or ".." in abs_dir.parts:
        raise OSError(f"la ruta '{ruta_dir}' no es una ruta segura")

    actual = pathlib.Path(abs_dir.anchor)
    for componente in ("", *abs_dir.parts[1:]):
        if componente:
            actual = actual / componente
        lk, info = link_kind_and_identity_or_raise_with_retry(actual)
        if info is None:
            break
        _reject_link_or_reparse(actual, lk, info)
        if not stat.S_ISDIR(info.st_mode):
            raise OSError(f"el componente '{actual}' no es un directorio")
    return abs_dir


def validar_destino_en_mod(
    path: pathlib.Path,
    mod_dir: pathlib.Path,
    ruta_relativa: pathlib.PurePosixPath,
) -> None:
    """Exige que *path* coincida con ``mod_dir / ruta_relativa`` y sin enlaces en toda la cadena.

    Inspecciona fail-closed cada ancestro existente desde la raíz del volumen hasta ``mod_dir``
    (p.ej. ``mods/``) y cada componente existente de ``ruta_relativa`` antes de escribir en disco,
    para impedir escribir a través de un symlink/junction en directorios ancestros o intermedios.
    """
    esperado = os.path.normcase(os.path.abspath(mod_dir.joinpath(*ruta_relativa.parts)))
    actual = os.path.normcase(os.path.abspath(path))
    if actual != esperado:
        raise ValueError(
            f"El destino '{path}' no coincide con '{mod_dir.joinpath(*ruta_relativa.parts)}' para el gate de sombra."
        )
    if ruta_relativa.is_absolute() or not ruta_relativa.parts or ".." in ruta_relativa.parts:
        raise ValueError(f"ruta relativa insegura: {ruta_relativa}")

    mod_abs = _inspeccionar_cadena_existente_sin_enlaces(mod_dir)

    actual_dir = mod_abs
    for indice, tramo in enumerate(ruta_relativa.parts):
        actual_dir = actual_dir / tramo
        lk, info = link_kind_and_identity_or_raise_with_retry(actual_dir)
        if info is None:
            break
        _reject_link_or_reparse(actual_dir, lk, info)
        es_archivo = indice == len(ruta_relativa.parts) - 1
        if not es_archivo and not stat.S_ISDIR(info.st_mode):
            raise OSError(f"el componente intermedio '{actual_dir}' no es un directorio")
        if es_archivo and not stat.S_ISREG(info.st_mode):
            raise OSError(f"el destino '{actual_dir}' no es un archivo regular")


def escribir_archivo_atomico(path: pathlib.Path, data: bytes) -> None:
    """Escribe *data* en *path* de forma atómica (tmp → ``os.replace``), sin ``.bak``.

    Rechaza fail-closed si el destino o cualquier directorio ancestro existente es un enlace/reparse point.
    """
    _inspeccionar_cadena_existente_sin_enlaces(path.parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    lk_dest, info_dest = link_kind_and_identity_or_raise_with_retry(path)
    if info_dest is not None:
        _reject_link_or_reparse(path, lk_dest, info_dest)

    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Lector y escritor semántico de GrassControl.ini (NGIO-NG 2.3.1)
# ---------------------------------------------------------------------------


def _parsear_bool_simpleini(valor: str, *, default: bool = False) -> bool:
    """Semántica ``CSimpleIniA::GetBoolValue``: mira el primer carácter no vacío."""
    limpio = valor.strip()
    if not limpio:
        return default
    primero = limpio[0].lower()
    if primero in ("t", "y", "1"):
        return True
    if primero in ("f", "n", "0"):
        return False
    return default


def _parsear_lista_worldspaces(valor: str) -> tuple[str, ...]:
    """Parsea ``"WorldA;WorldB"`` (entre comillas o sin ellas) a tupla de EditorIDs."""
    limpio = valor.strip()
    if len(limpio) >= 2 and limpio[0] == '"' and limpio[-1] == '"':
        limpio = limpio[1:-1]
    return tuple(item.strip() for item in limpio.split(";") if item.strip())


def formatear_worldspaces_ngio(worldspaces: Sequence[str]) -> str:
    """Formatea ``Only-pregenerate-world-spaces``: comillas dobles y separador ``;``."""
    return '"' + ";".join(worldspaces) + '"'


@dataclass(frozen=True, slots=True)
class GrassControlConfig:
    """Vista semántica de ``[GrassConfig]`` en un ``GrassControl.ini`` de NGIO-NG."""

    valores: Mapping[str, str]

    def obtener(self, clave: str, default: str | None = None) -> str | None:
        """Busca *clave* sin distinguir mayúsculas."""
        objetivo = clave.lower()
        for k, v in self.valores.items():
            if k.lower() == objetivo:
                return v
        return default

    def claves_faltantes(self) -> frozenset[str]:
        """Claves del catálogo NGIO-NG 2.3.1 ausentes en este archivo."""
        presentes = {k.lower() for k in self.valores}
        return frozenset(k for k in DEFAULTS_GRASSCONTROL_2_3_1 if k.lower() not in presentes)

    @property
    def use_grass_cache(self) -> bool:
        return _parsear_bool_simpleini(self.obtener("Use-grass-cache", "False") or "False")

    @property
    def only_load_from_cache(self) -> bool:
        return _parsear_bool_simpleini(self.obtener("Only-load-from-cache", "False") or "False")

    @property
    def extend_grass_distance(self) -> bool:
        return _parsear_bool_simpleini(self.obtener("Extend-grass-distance", "False") or "False")

    @property
    def dyndolod_grass_mode(self) -> str:
        return self.obtener("DynDOLOD-Grass-Mode", "0") or "0"

    @property
    def smooth_grass_placement(self) -> bool:
        return _parsear_bool_simpleini(self.obtener("Smooth-grass-placement", "True") or "True", default=True)

    @property
    def asked_enable_raycast_warning(self) -> bool:
        return _parsear_bool_simpleini(self.obtener("Asked-Enable-Raycast-Warning", "False") or "False")

    @property
    def ray_cast_error_message(self) -> bool:
        return _parsear_bool_simpleini(self.obtener("Ray-cast-error-message", "False") or "False")

    @property
    def only_pregenerate_world_spaces(self) -> tuple[str, ...]:
        return _parsear_lista_worldspaces(self.obtener(CLAVE_WORLDSPACES, "") or "")

    @property
    def skip_pregenerate_world_spaces(self) -> tuple[str, ...]:
        return _parsear_lista_worldspaces(self.obtener("Skip-pregenerate-world-spaces", "") or "")


def _limpiar_valor_simpleini(raw_valor: str) -> str:
    """Recorta espacios y comentarios inline ``;`` / ``#`` fuera de comillas dobles."""
    en_comillas = False
    for indice, ch in enumerate(raw_valor):
        if ch == '"':
            en_comillas = not en_comillas
        elif not en_comillas and ch in _COMMENT_PREFIXES:
            return raw_valor[:indice].strip()
    return raw_valor.strip()


def parsear_grasscontrol_ini(texto: str) -> GrassControlConfig:
    """Parsea ``GrassControl.ini`` con semántica ``CSimpleIniA`` (case-insensitive en ``[GrassConfig]``)."""
    if texto.startswith("\ufeff"):
        texto = texto[1:]

    valores: dict[str, str] = {}
    seccion_actual: str | None = None
    objetivo = GRASSCONTROL_SECTION.lower()

    for linea in texto.splitlines():
        limpia = linea.strip()
        if not limpia or limpia.startswith(_COMMENT_PREFIXES):
            continue
        if limpia.startswith("["):
            cierre = limpia.find("]")
            if cierre > 1:
                seccion_actual = limpia[1:cierre].strip().lower()
                continue
        if seccion_actual != objetivo or "=" not in linea:
            continue
        raw_clave, raw_valor = linea.split("=", 1)
        clave = raw_clave.strip()
        if not clave:
            continue
        clave_canonica = _CANONICO_POR_MINUSCULA.get(clave.lower(), clave)
        valores[clave_canonica] = _limpiar_valor_simpleini(raw_valor)

    return GrassControlConfig(valores=MappingProxyType(valores))


def _decodificar_grasscontrol_bytes(datos: bytes) -> GrassControlConfig:
    if datos.startswith(_BOM):
        datos = datos[len(_BOM) :]
    texto = datos.decode("utf-8", errors="surrogateescape")
    return parsear_grasscontrol_ini(texto)


def leer_grasscontrol_ini(path: pathlib.Path) -> GrassControlConfig:
    """Lee y parsea un ``GrassControl.ini`` desde disco (tolera BOM UTF-8 y bytes ANSI)."""
    return _decodificar_grasscontrol_bytes(path.read_bytes())


def _resolver_ruta_ci_sin_enlaces(
    raiz: pathlib.Path,
    partes: Sequence[str],
) -> pathlib.PurePosixPath | None:
    """Resuelve *partes* bajo *raiz* sin distinguir mayúsculas y sin seguir enlaces.

    Devuelve ``None`` solo si algún tramo no existe en disco; enlaces, reparse points o
    errores de lectura se propagan como ``OSError``.
    """
    actual = raiz
    resueltas: list[str] = []
    for indice, objetivo in enumerate(partes):
        candidato = actual / objetivo
        lk, info = link_kind_and_identity_or_raise_with_retry(candidato)
        if info is not None:
            _reject_link_or_reparse(candidato, lk, info)
            nombre_real = objetivo
        else:
            objetivo_lower = objetivo.lower()
            encontrado: str | None = None
            with os.scandir(actual) as it:
                for entrada in it:
                    if entrada.name.lower() == objetivo_lower:
                        ruta_entrada = actual / entrada.name
                        lk_e, info_e = link_kind_and_identity_or_raise_with_retry(ruta_entrada)
                        if info_e is None:
                            continue
                        _reject_link_or_reparse(ruta_entrada, lk_e, info_e)
                        encontrado = entrada.name
                        info = info_e
                        break
            if encontrado is None or info is None:
                return None
            nombre_real = encontrado

        es_archivo = indice == len(partes) - 1
        if not es_archivo and not stat.S_ISDIR(info.st_mode):
            raise OSError(f"el componente intermedio '{actual / nombre_real}' no es un directorio")
        if es_archivo and not stat.S_ISREG(info.st_mode):
            raise OSError(f"el archivo esperado '{actual / nombre_real}' no es un archivo regular")
        resueltas.append(nombre_real)
        actual = actual / nombre_real
    return pathlib.PurePosixPath(*resueltas)


def leer_grasscontrol_efectivo(
    modlist_txt: pathlib.Path,
    mods_dir: pathlib.Path,
    *,
    overwrite_dir: pathlib.Path | None = None,
    excluir_mods: Sequence[str] = (),
) -> GrassControlConfig | None:
    """Lee el ``GrassControl.ini`` efectivo ganador en el overlay MO2 (prioridad descendente).

    Inspecciona ``overwrite_dir`` primero (si se provee) y luego los mods habilitados en
    ``modlist_txt`` de MAYOR a MENOR prioridad (``reversed(read_enabled_mods(...))``),
    omitiendo los nombres en *excluir_mods* (comparación insensible a mayúsculas).
    Es link-safe y fail-closed ante enlaces/reparse points o errores de lectura; devuelve
    ``None`` únicamente cuando ninguna capa contiene ``SKSE/Plugins/GrassControl.ini``.
    """
    enabled = read_enabled_mods(modlist_txt)
    excluidos = {nombre.lower() for nombre in excluir_mods}

    if overwrite_dir is not None:
        lk_ow, info_ow = link_kind_and_identity_or_raise_with_retry(overwrite_dir)
        if info_ow is not None:
            _reject_link_or_reparse(overwrite_dir, lk_ow, info_ow)
            rel_ow = _resolver_ruta_ci_sin_enlaces(overwrite_dir, GRASSCONTROL_REL.parts)
            if rel_ow is not None:
                datos_ow = _read_regular_file_beneath(overwrite_dir, rel_ow, allow_missing=True)
                if datos_ow is not None:
                    return _decodificar_grasscontrol_bytes(datos_ow)

    lk_mods, info_mods = link_kind_and_identity_or_raise_with_retry(mods_dir)
    if info_mods is None:
        return None
    _reject_link_or_reparse(mods_dir, lk_mods, info_mods)

    for mod_name in reversed(enabled):
        if mod_name.lower() in excluidos:
            continue
        if (
            mod_name in {"", ".", ".."}
            or pathlib.PurePath(mod_name).name != mod_name
            or "/" in mod_name
            or "\\" in mod_name
        ):
            continue
        rel_mod = _resolver_ruta_ci_sin_enlaces(mods_dir, (mod_name, *GRASSCONTROL_REL.parts))
        if rel_mod is None:
            continue
        datos = _read_regular_file_beneath(mods_dir, rel_mod, allow_missing=True)
        if datos is not None:
            return _decodificar_grasscontrol_bytes(datos)

    return None


def construir_valores_grasscontrol(
    *,
    existente: GrassControlConfig | None = None,
    worldspaces: Sequence[str] | None = None,
    use_grass_cache: bool = True,
    only_load_from_cache: bool = True,
    overrides: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Arma el diccionario completo de ``[GrassConfig]`` para NGIO-NG 2.3.1.

    Parte de :data:`DEFAULTS_GRASSCONTROL_2_3_1` (incluyendo
    ``Asked-Enable-Raycast-Warning=True`` y ``Ray-cast-error-message=False``),
    aplica los flags de caché, conserva los valores efectivos de
    :data:`CLAVES_CONSERVADAS_GRASSCONTROL` si *existente* los define, aplica
    *worldspaces* (si se pasan) y finalmente aplica *overrides* (matcheando claves
    conocidas sin distinguir mayúsculas para no crear duplicados).
    """
    resultado: dict[str, str] = dict(DEFAULTS_GRASSCONTROL_2_3_1)
    resultado["Use-grass-cache"] = "True" if use_grass_cache else "False"
    resultado["Only-load-from-cache"] = "True" if only_load_from_cache else "False"

    if existente is not None:
        for clave in CLAVES_CONSERVADAS_GRASSCONTROL:
            valor_previo = existente.obtener(clave)
            if valor_previo is not None:
                resultado[clave] = valor_previo

    if worldspaces is not None:
        resultado[CLAVE_WORLDSPACES] = formatear_worldspaces_ngio(worldspaces)

    if overrides:
        for clave, valor in overrides.items():
            clave_canonica = _CANONICO_POR_MINUSCULA.get(clave.lower(), clave)
            resultado[clave_canonica] = valor

    return resultado


def renderizar_grasscontrol_ini(valores: Mapping[str, str]) -> bytes:
    """Serializa ``[GrassConfig]`` sin BOM y con CRLF (estilo ``key=value``)."""
    lineas = [f"[{GRASSCONTROL_SECTION}]"]
    for clave, valor in valores.items():
        if "\r" in clave or "\n" in clave or "\r" in valor or "\n" in valor:
            raise GrassIniError(f"salto de línea inválido en entrada de GrassControl.ini: {clave!r}")
        lineas.append(f"{clave}={valor}")
    texto = _EOL_CRLF.join(lineas) + _EOL_CRLF
    return texto.encode("utf-8", errors="surrogateescape")


def escribir_grasscontrol_ini(
    path: pathlib.Path,
    valores: Mapping[str, str],
    *,
    data_root: pathlib.Path | None = None,
    mod_dir: pathlib.Path | None = None,
) -> pathlib.Path:
    """Escribe ``GrassControl.ini`` atómicamente (sin ``.bak``) y valida sombra si aplica."""
    if (data_root is None) != (mod_dir is None):
        raise ValueError("data_root y mod_dir deben proveerse juntos para el gate de sombra")

    datos = renderizar_grasscontrol_ini(valores)
    if data_root is not None and mod_dir is not None:
        validar_destino_en_mod(path, mod_dir, GRASSCONTROL_REL)
        verificar_sin_sombra_en_overwrite(
            data_root,
            mod_dir,
            (GRASSCONTROL_REL,),
            esperados={GRASSCONTROL_REL: datos},
        )

    escribir_archivo_atomico(path, datos)

    if data_root is not None and mod_dir is not None:
        verificar_sin_sombra_en_overwrite(data_root, mod_dir, (GRASSCONTROL_REL,))

    return path


__all__ = [
    "CLAVES_CONSERVADAS_GRASSCONTROL",
    "CLAVE_WORLDSPACES",
    "DEFAULTS_GRASSCONTROL_2_3_1",
    "GRASSCONTROL_REL",
    "GRASSCONTROL_SECTION",
    "GrassControlConfig",
    "GrassIniError",
    "SombraEnOverwriteError",
    "construir_valores_grasscontrol",
    "escribir_archivo_atomico",
    "escribir_grasscontrol_ini",
    "formatear_worldspaces_ngio",
    "leer_grasscontrol_efectivo",
    "leer_grasscontrol_ini",
    "parsear_grasscontrol_ini",
    "renderizar_grasscontrol_ini",
    "validar_destino_en_mod",
    "verificar_sin_sombra_en_overwrite",
]
