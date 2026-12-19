"""Prueba fail-closed de que un worker observa el overlay del perfil MO2."""

from __future__ import annotations

import hashlib
import os
import pathlib
import re
import stat
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from sky_claw.app.security.links import ContencionFisicaVioladaError, exigir_contencion_fisica
from sky_claw.app.security.path_validator import PathViolationError, assert_safe_component
from sky_claw.local.mo2.ganadores import (
    GanadoresError,
    _coincidencias_de_mod,
    _es_carpeta_propia,
    _exigir_sin_repetidos,
)
from sky_claw.local.mo2.mod_effectivity import _ocupante_de_la_capa
from sky_claw.local.mo2.plugin_sources import OFFICIAL_MASTERS
from sky_claw.local.mo2.vfs_contracts import JsonValue

#: Dominio del digest del estado del perfil.
#:
#: `v2` (#633, 2026-09-24) **no reutiliza** `v1`: `plugins.txt` dejó de hashearse
#: byte a byte y pasó a hashearse por su estado semántico, así que la misma tupla
#: (perfil, archivos, canario) puede producir dos digests cuyo significado depende
#: de la implementación. Dos contratos distintos no comparten dominio.
_PROFILE_FINGERPRINT_DOMAIN = b"skyclaw-vfs-profile-v2"

#: Nombre canónico de la sección del modlist en ``section_digests`` y en disco.
MODLIST_SECTION_NAME: Final[str] = "modlist.txt"

#: Archivos de estado del perfil que se hashean **byte a byte**: no hay evidencia
#: de que MO2 los reserialice de forma semánticamente equivalente al lanzar una
#: aplicación (#633), así que su contrato sigue siendo "cualquier byte distinto
#: es un estado distinto".
_RAW_PROFILE_STATE_FILES = (MODLIST_SECTION_NAME, "loadorder.txt", "settings.ini", "settings.txt")

#: `plugins.txt` se hashea por su **estado semántico**, no por sus bytes: MO2 lo
#: reescribe al lanzar (`CreationGamePlugins::writePluginList`, MO2 2.5.2 →
#: master) y esa reserialización cambia BOM, header, EOL y hasta qué líneas
#: existen sin cambiar qué plugins carga el motor. Contrato en
#: :func:`_canonical_plugins_state`.
_PLUGINS_STATE_FILE = "plugins.txt"

#: Orden canónico de secciones del fingerprint del perfil para diagnóstico determinista.
_PROFILE_SECTION_ORDER: tuple[str, ...] = ("profile", _PLUGINS_STATE_FILE, *_RAW_PROFILE_STATE_FILES, "canary")

#: Extensiones que el motor acepta como plugin (SSE/AE: `CreationGamePlugins`).
_PLUGIN_EXTENSIONS = (b".esp", b".esm", b".esl")

#: BOM UTF-8 que algunos escritores (launcher del juego, herramientas de terceros)
#: anteponen al header. Para el lector de MO2 no es un comentario, pero tampoco
#: un plugin: es representación.
_UTF8_BOM = b"\xef\xbb\xbf"

#: Bytes prohibidos dentro del nombre de un plugin: separadores de ruta, el
#: marcador de habilitado y los metacaracteres de Windows. Los nombres son
#: nombres de archivo de Windows, no texto ASCII: todo byte imprimible de la
#: página de código (incluido el espacio interior) es admisible (ver
#: :func:`_validated_plugin_name`).
_PLUGIN_NAME_FORBIDDEN_BYTES = frozenset(b'*"<>:|?/\\')

#: Listado de contenido de Creation Club del juego: vive en el *game root* (al
#: lado del ejecutable) y `GameSkyrimSE::CCPlugins()` lo lee para armar
#: `primaryPlugins()`. Ausente o ilegible = "este juego no declara CC"; el
#: digest no se rompe, sólo cambia si el archivo aparece/desaparece/cambia.
_CC_PLUGINS_FILENAME = "Skyrim.ccc"

#: Masters base que el motor carga siempre, se listen o no en `plugins.txt`: se
#: fuerzan `ACTIVE` en el lector de MO2 (`CreationGamePlugins::readPluginList`)
#: y su escritor los omite por completo (`primaryPlugins()`), así que su línea no
#: aporta estado. Se reutiliza la política ya congelada de `plugin_sources` (un
#: solo hecho, una sola fuente) y el ancla de tests de este módulo vuelve a
#: congelar el conjunto efectivo. `primaryPlugins()` **no** es sólo esto:
#: `GameSkyrimSE::primaryPlugins()` agrega `CCPlugins()` (::data:`_CC_PLUGINS_FILENAME`);
#: el conjunto efectivo se arma en :func:`_always_active_plugins` con el game
#: root que cada lado ya recibe.
_ALWAYS_ACTIVE_PLUGINS = frozenset(name.lower() for name in OFFICIAL_MASTERS)

_IGNORED_ROOT_FILES = frozenset({"meta.ini"})

#: ``FILE_ATTRIBUTE_REPARSE_POINT`` de Windows: junctions y otros reparse points
#: que no son symlinks Python (``is_symlink()`` es False sobre una junction). Un
#: path físico con reparse no es una fuente de bytes que se pueda atribuir.
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


class VfsAttestationError(RuntimeError):
    """No se pudo probar una vista USVFS coherente con el perfil pedido."""


def _validated_sha256(value: object, *, field: str) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value.lower()):
        raise VfsAttestationError(f"{field} debe ser un SHA-256 hexadecimal")
    return value.lower()


def _ordenar_secciones(secciones: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    """Ordena pares ``(sección, sha256)`` en el orden canónico del fingerprint."""
    ordenadas: list[tuple[str, str]] = []
    vistas: set[str] = set()
    for nombre in _PROFILE_SECTION_ORDER:
        if nombre in secciones:
            ordenadas.append((nombre, secciones[nombre]))
            vistas.add(nombre)
    for nombre in sorted(secciones):
        if nombre not in vistas:
            ordenadas.append((nombre, secciones[nombre]))
    return tuple(ordenadas)


def _validated_section_digests(raw: object) -> tuple[tuple[str, str], ...]:
    """Valida ``section_digests`` al deserializar un challenge (opcional para legados)."""
    if raw is None:
        return ()
    if not isinstance(raw, Mapping):
        raise VfsAttestationError("section_digests debe ser un mapping")
    validado: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in key):
            raise VfsAttestationError("las claves de section_digests deben ser strings no vacíos")
        validado[key] = _validated_sha256(value, field=f"section_digests[{key!r}]")
    return _ordenar_secciones(validado)


def describe_fingerprint_drift(
    expected: Sequence[tuple[str, str]],
    current: Sequence[tuple[str, str]],
) -> tuple[str, ...]:
    """Devuelve los nombres de las secciones cuyo digest cambió, en orden determinista.

    Nunca incluye contenido de archivos: sólo nombres de sección.
    """
    exp_map = dict(expected)
    cur_map = dict(current)
    diferentes = {nombre for nombre in (set(exp_map) | set(cur_map)) if exp_map.get(nombre) != cur_map.get(nombre)}
    ordenadas = [nombre for nombre in _PROFILE_SECTION_ORDER if nombre in diferentes]
    extras = sorted(diferentes.difference(ordenadas))
    return tuple(ordenadas + extras)


@dataclass(frozen=True, slots=True)
class VfsAttestationChallenge:
    """Canary físico esperado dentro de la vista virtual del worker."""

    profile: str
    source_mod: str
    relative_path: pathlib.PurePosixPath
    sha256: str
    profile_fingerprint: str
    section_digests: tuple[tuple[str, str], ...] = ()

    @classmethod
    def from_dict(cls, raw: Mapping[str, object]) -> VfsAttestationChallenge:
        profile = raw.get("profile")
        source_mod = raw.get("source_mod")
        relative_text = raw.get("relative_path")
        sha256 = raw.get("sha256")
        fingerprint = raw.get("profile_fingerprint")
        if not isinstance(profile, str) or not isinstance(source_mod, str):
            raise VfsAttestationError("profile y source_mod deben ser strings")
        if not isinstance(relative_text, str) or not relative_text:
            raise VfsAttestationError("relative_path debe ser un string no vacío")
        relative = pathlib.PurePosixPath(relative_text)
        if relative.is_absolute() or any(part in ("", ".", "..") for part in relative.parts):
            raise VfsAttestationError("relative_path debe quedar dentro de Data")
        return cls(
            profile=_validated_profile(profile),
            source_mod=_validated_profile(source_mod),
            relative_path=relative,
            sha256=_validated_sha256(sha256, field="sha256"),
            profile_fingerprint=_validated_sha256(fingerprint, field="profile_fingerprint"),
            section_digests=_validated_section_digests(raw.get("section_digests")),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        data: dict[str, JsonValue] = {
            "profile": self.profile,
            "source_mod": self.source_mod,
            "relative_path": self.relative_path.as_posix(),
            "sha256": self.sha256,
            "profile_fingerprint": self.profile_fingerprint,
        }
        if self.section_digests:
            secciones: dict[str, JsonValue] = {nombre: sha for nombre, sha in self.section_digests}
            data["section_digests"] = secciones
        return data


@dataclass(frozen=True, slots=True)
class VfsAttestationProof:
    """Evidencia observada por el worker antes de ejecutar una herramienta."""

    profile: str
    source_mod: str
    relative_path: pathlib.PurePosixPath
    visible_sha256: str
    profile_fingerprint: str

    def to_dict(self) -> dict[str, str]:
        return {
            "profile": self.profile,
            "source_mod": self.source_mod,
            "relative_path": self.relative_path.as_posix(),
            "visible_sha256": self.visible_sha256,
            "profile_fingerprint": self.profile_fingerprint,
        }


def _validated_profile(profile: str) -> str:
    try:
        return assert_safe_component(profile, field="profile")
    except PathViolationError as exc:
        raise VfsAttestationError(str(exc)) from exc


def _capa_propia(raiz: pathlib.Path, *, etiqueta: str) -> bool:
    """``True`` si *raiz* es una carpeta propia, ``False`` si no existe; un enlace o un no-directorio falla cerrado.

    Es la validación de ``ganadores`` (misma fuente): ``is_dir()`` sigue enlaces, y una capa que es un enlace haría que el
    canary saliera de —o se descartara por— un árbol que el overlay no entrega (#875).
    """
    try:
        return _es_carpeta_propia(raiz, etiqueta=etiqueta)
    except GanadoresError as exc:
        raise VfsAttestationError(str(exc)) from exc


def _roots_de_overwrite(data_resolved: pathlib.Path) -> list[pathlib.Path]:
    """``[overwrite]`` si es una carpeta propia; ``[]`` si no existe (un perfil sin ``overwrite`` es válido). Un enlace falla cerrado."""
    overwrite = data_resolved / "overwrite"
    return [overwrite] if _capa_propia(overwrite, etiqueta="overwrite") else []


def _ocupa_el_path(raiz: pathlib.Path, relativo: pathlib.Path) -> bool:
    """``True`` si la capa *raiz* ocupa *relativo*: lo provee o lo atraviesa con un enlace, que nunca es contenido propio.

    Recorre el path componente por componente con ``lstat`` (``Path.exists()`` sigue enlaces en todos los componentes). Un
    error del SO no se absorbe como "ausente" ni escapa crudo: es ``VfsAttestationError``.
    """
    try:
        ocupa, _enlace = _ocupante_de_la_capa(raiz, relativo)
    except OSError as exc:
        raise VfsAttestationError(f"no se pudo inspeccionar la capa {raiz} en {relativo.as_posix()!r}: {exc}") from exc
    return ocupa


#: Designador de unidad de Windows (`C:`) como componente: `mod_root / "C:"` es
#: una ruta relativa a la unidad, no un nombre. Aunque la restricción sólo se usa
#: para COMPARAR componentes ya enumerados, se rechaza en la puerta.
_DRIVE_DESIGNATOR = re.compile(r"^[A-Za-z]:$")


def _partes_del_subarbol_autorizado(raw: object) -> tuple[str, ...] | None:
    """Normaliza la restricción al subárbol autorizado del artifact.

    ``None`` significa "sin restricción": es el contrato histórico de los
    consumidores que no atestiguan un artifact concreto (LOOT, health, legacy).
    Un ``str`` se interpreta como ruta RELATIVA al mod en forma POSIX
    (``textures``, ``textures/sub``) y se descompone en componentes seguros.

    Se rechaza todo lo que podría escapar del artifact: rutas absolutas,
    designadores de unidad, separadores de Windows, componentes ``.``/``..``,
    componentes vacíos, NUL y caracteres de control. La restricción **nunca se
    une a un path**: sólo compara componentes de rutas ya enumeradas por
    :func:`_iter_mod_files`, así que un valor inválido no puede redirigir una
    lectura; aun así falla cerrado en la puerta.
    """
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise VfsAttestationError(f"subárbol autorizado inválido: se esperaba str, llegó {type(raw).__name__}")
    if not raw.strip():
        raise VfsAttestationError("subárbol autorizado inválido: no puede estar vacío")
    if "\\" in raw:
        raise VfsAttestationError(
            f"subárbol autorizado inválido: {raw!r} usa separador de Windows; se espera una ruta POSIX relativa al mod"
        )
    if raw.startswith("/"):
        raise VfsAttestationError(f"subárbol autorizado inválido: {raw!r} es una ruta absoluta")
    partes = tuple(raw.split("/"))
    for parte in partes:
        if not parte:
            raise VfsAttestationError(f"subárbol autorizado inválido: {raw!r} tiene un componente vacío")
        if _DRIVE_DESIGNATOR.match(parte):
            raise VfsAttestationError(f"subárbol autorizado inválido: {raw!r} contiene un designador de unidad")
        try:
            assert_safe_component(parte, field="subarbol_autorizado")
        except PathViolationError as exc:
            raise VfsAttestationError(str(exc)) from exc
    return partes


def _en_subarbol(relative: pathlib.Path, subarbol: tuple[str, ...] | None) -> bool:
    """¿El archivo enumerado vive DENTRO del subárbol autorizado del mod?

    La comparación es exacta (sensible a mayúsculas) a propósito: es el mismo
    criterio que la comprobación de pertenencia al staging del gate, que sigue
    siendo la autoridad final. Una comparación laxa elegiría un candidato que la
    comprobación posterior rechaza, reproduciendo el falso negativo que este
    filtro elimina.

    El archivo debe quedar estrictamente debajo del prefijo: el prefijo nombra
    un directorio del artifact, nunca un archivo suelto.
    """
    if subarbol is None:
        return True
    partes = relative.parts
    return len(partes) > len(subarbol) and partes[: len(subarbol)] == subarbol


def _describir_subarbol(subarbol: tuple[str, ...] | None) -> str:
    """Sufijo de diagnóstico para los errores de selección."""
    return "" if subarbol is None else f" (subárbol autorizado {'/'.join(subarbol)})"


def _sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
    except OSError as exc:
        raise VfsAttestationError(f"no se pudo leer {path}: {exc}") from exc
    return digest.hexdigest()


def _inspeccionar_fisico_seguro(path: pathlib.Path, *, ausente_ok: bool) -> os.stat_result | None:
    """``lstat`` fail-closed de un path del ``Data`` físico.

    Un symlink, junction u otro reparse point no es una fuente de bytes
    atribuible; un path presente que no es archivo regular tampoco. Con
    ``ausente_ok`` un path inexistente devuelve ``None``; cualquier otro
    ``OSError`` (permiso, bloqueo, IO) se propaga como
    :class:`VfsAttestationError` porque no hay evidencia que firmar.
    """
    try:
        identidad = os.lstat(path)
    except FileNotFoundError:
        if ausente_ok:
            return None
        raise VfsAttestationError(f"el archivo físico {path} no existe: no hay bytes que comparar") from None
    except OSError as exc:
        raise VfsAttestationError(f"no se pudo inspeccionar el archivo físico {path}: {exc}") from exc
    es_enlace = stat.S_ISLNK(identidad.st_mode) or bool(
        getattr(identidad, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT
    )
    if es_enlace:
        raise VfsAttestationError(
            f"el archivo físico {path} es un enlace/reparse point: sus bytes no se pueden atribuir al Data físico"
        )
    if not stat.S_ISREG(identidad.st_mode):
        raise VfsAttestationError(f"el archivo físico {path} no es un archivo regular: no hay bytes que comparar")
    return identidad


def _sha256_fisico_seguro(path: pathlib.Path) -> str:
    """SHA-256 de un archivo del ``Data`` físico, con la inspección fail-closed."""
    _inspeccionar_fisico_seguro(path, ausente_ok=False)
    return _sha256_file(path)


def assert_canary_fisicamente_distinguible(
    *,
    challenge: VfsAttestationChallenge,
    physical_data_dir: pathlib.Path,
) -> None:
    """El ``Data`` físico no puede entregar los BYTES ESPERADOS del canary.

    Es el invariante que hace segura la modalidad diferencial: el canary solo
    prueba el mapping si su path, leído desde el ``Data`` físico, tiene bytes
    distintos de los autorizados. Ausente cumple (la variante clásica, más
    fuerte); presente con bytes distintos cumple; presente con bytes idénticos
    NO: sin overlay la ejecución leería exactamente el SHA esperado y el canary
    sería un falso PASS.

    Falla cerrado ante un path físico que existe pero no se puede leer o no es
    un archivo regular propio (incluye symlinks, junctions y reparse points).

    Limitación temporal: es un chequeo de estado en un instante. Un cambio
    físico transitorio (los bytes esperados sólo durante el probe y revertido
    antes del chequeo posterior) no es observable desde el host; los chequeos
    pre/post/spawn reducen la ventana, no la eliminan.
    """
    relative = pathlib.Path(*challenge.relative_path.parts)
    fisico = physical_data_dir.resolve() / relative
    if _inspeccionar_fisico_seguro(fisico, ausente_ok=True) is None:
        return
    sha_fisico = _sha256_file(fisico)
    if sha_fisico == challenge.sha256:
        raise VfsAttestationError(
            f"el Data físico ya entrega los bytes del canary '{challenge.relative_path.as_posix()}': "
            "sin overlay no habría diferencia observable, así que la evidencia no probaría el mapping virtual"
        )


def _exigir_perfil_no_ambiguo(enabled: Sequence[str]) -> None:
    """Traduce la unicidad del modlist al error de este gate (#852).

    Un perfil con el mismo mod dos veces (``+x`` y ``+X``) no tiene prioridad
    efectiva resoluble: todos los consumidores de la tupla tienen que rechazarlo
    en la PUERTA, no cada uno con su propio criterio.
    """
    try:
        _exigir_sin_repetidos(enabled)
    except GanadoresError as exc:
        raise VfsAttestationError(str(exc)) from exc


def read_enabled_mods(modlist_path: pathlib.Path) -> tuple[str, ...]:
    """Mods HABILITADOS del ``modlist.txt`` del perfil, en orden de prioridad creciente.

    Primitive PÚBLICA (una sola semántica, todos los consumidores): la construcción de
    canaries de este módulo, el gate de efectividad del handoff TexGen → DynDOLOD
    (``sky_claw/local/mo2/mod_effectivity.py``) y los analizadores de assets
    (``sky_claw/local/assets/asset_scanner.py``) comparten esta única lectura.
    El contrato del formato y su normalización están centralizados acá:

    * **Formato físico MO2:** En el archivo en disco (``modlist.txt``), Mod Organizer 2
      escribe los mods en orden de prioridad **DESCENDENTE** (``Profile::doWriteModlist``
      itera ``m_ModIndexByPriority.crbegin()`` a ``crend()``), de modo que la primera
      línea habilitada es la de mayor prioridad y la última es la de menor prioridad.
    * **Normalización en el boundary:** Esta función invierte ese orden al leer
      (``tuple(reversed(enabled))``) para que la representación interna de Sky-Claw
      sea estrictamente de **prioridad CRECIENTE** (índice 0 = menor prioridad,
      último índice = mayor prioridad / convención "último gana").
    * ``+Nombre`` — mod habilitado.
    * ``-Nombre`` / ``#comentario`` / ``*separador`` — no habilitado o no-mod.
    * cualquier otra forma es un archivo malformado ⇒ falla cerrado.
    * **Ambigüedad (#852):** el mismo mod dos veces bajo la identidad canónica
      (``+x`` / ``+X``) ⇒ ``VfsAttestationError``. La prioridad efectiva no se
      puede afirmar, así que la comprobación vive acá, en la ÚNICA lectura del
      perfil, y no se reparte entre los consumidores.

    Raises:
        VfsAttestationError: archivo ilegible o línea inválida. "No pude leer el
            perfil" jamás colapsa en "perfil vacío".
    """
    try:
        datos = modlist_path.read_bytes()
    except OSError as exc:
        raise VfsAttestationError(f"no se pudo leer el modlist del perfil: {exc}") from exc
    return parsear_modlist_bytes(datos)


def parsear_modlist_bytes(datos: bytes) -> tuple[str, ...]:
    """Interpreta una captura de modlist con las reglas canónicas de prioridad MO2."""
    try:
        lines = datos.decode("utf-8-sig", errors="strict").splitlines()
    except UnicodeError as exc:
        raise VfsAttestationError(f"no se pudo leer el modlist del perfil: {exc}") from exc
    enabled: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith(("#", "-", "*")):
            continue
        if not line.startswith("+") or not line[1:].strip():
            raise VfsAttestationError(f"línea inválida en modlist.txt: {line!r}")
        enabled.append(line[1:].strip())
    _exigir_perfil_no_ambiguo(enabled)
    return tuple(reversed(enabled))


def _iter_mod_files(mod_root: pathlib.Path) -> Iterator[tuple[pathlib.Path, pathlib.Path]]:
    try:
        for current, dirs, files in os.walk(mod_root):
            dirs[:] = sorted(name for name in dirs if not name.endswith(".mohidden"))
            current_path = pathlib.Path(current)
            for name in sorted(files):
                source = current_path / name
                relative = source.relative_to(mod_root)
                if len(relative.parts) == 1 and name.casefold() in _IGNORED_ROOT_FILES:
                    continue
                if name.endswith(".mohidden") or source.is_symlink() or not source.is_file():
                    continue
                yield relative, source
    except OSError as exc:
        raise VfsAttestationError(f"no se pudo enumerar el mod {mod_root.name!r}: {exc}") from exc


def _iter_plugins_lines(data: bytes) -> Iterator[bytes]:
    """Separa líneas aceptando LF, CRLF y CR.

    `QFile::readLine` + `trimmed()` cubre LF y CRLF (ambos producen el mismo
    nombre); CR suelto se trata también como separador para que la
    canonicalización sea determinista en cualquier estilo de fin de línea.
    """
    return iter(data.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n"))


def _case_insensitive_key(raw: bytes) -> str:
    """Identidad case-insensitive de un nombre de plugin (bytes sin codepage declarada).

    ``plugins.txt`` se escribe con encoding ``System`` (la página de código de la
    máquina), así que los nombres pueden traer bytes > 0x7E legítimos
    (``EspadaÉlfica.esp``) y no hay una decodificación UTF-8 que valga. `latin-1`
    es una biyección sobre bytes —nunca falla, nunca pierde información y es
    determinista para cualquier entrada— y su bloque de letras pares coincide con
    el de las páginas de código en juego:

    * **cp1252 (y latin-1)**: exacto. ``0xC0-0xDE``/``0xE0-0xFE`` son las mismas
      letras acentuadas y ``0x80-0x9F`` no tiene pares de caja en ninguna de las
      dos, así que el pareo coincide con el del sistema.
    * **cp1251 (cirílico)**: exacto en el bloque alfabético (``0xC0-0xDF`` ↔
      ``0xE0-0xFF``); ``Ё``/``ё`` (``0xA8``/``0xB8``) quedan como bytes distintos,
      igual que en un cotejo byte a byte — es la dirección conservadora: dos
      grafías que Windows uniría se tratan como estados distintos, nunca al
      revés.
    * **otras páginas de código** (p. ej. cp1250, cp932): determinista y estable,
      pero **no** se afirma equivalencia con la tabla de mayúsculas de Windows.
      La garantía declarada es la de los casos probados, no una promesa general.

    Se usa ``lower()`` y **no** ``casefold()``: `casefold` colapsa pares que
    Windows no unifica (``Straße.esp`` vs ``Strasse.esp``) y fabricaría un
    "duplicado" que no existe. Esta clave es también la **identidad** que entra
    al payload canónico, para que el digest no dependa de la grafía.
    """
    return raw.decode("latin-1").lower()


def _validated_plugin_name(raw: bytes) -> bytes:
    """Nombre de plugin admisible o ``VfsAttestationError`` (fail-closed).

    El contrato es el de un nombre de archivo de Windows (lo que el motor
    compara): bytes imprimibles de cualquier página de código —el espacio
    interior incluido, como en ``Unofficial Skyrim Special Edition Patch.esp``—
    sin caracteres de control, sin metacaracteres de Windows y con extensión de
    plugin. Un nombre que no se puede interpretar de forma determinista (UTF-16
    ⇒ NULs, caracteres de control, metacaracteres, sin extensión) no se ignora
    en silencio: se rechaza.
    """
    if not raw:
        raise VfsAttestationError("plugins.txt contiene una entrada sin nombre de plugin")
    for byte in raw:
        if byte < 0x20 or byte in _PLUGIN_NAME_FORBIDDEN_BYTES:
            raise VfsAttestationError(f"plugins.txt contiene un nombre de plugin inválido: {raw!r}")
    # `bytes.lower()` sólo toca letras ASCII, que es exactamente lo que hace
    # falta para la extensión (siempre ASCII) sin asumir la codepage del resto.
    if not raw.lower().endswith(_PLUGIN_EXTENSIONS):
        raise VfsAttestationError(
            f"plugins.txt contiene un nombre que no es de plugin (.esp/.esm/.esl): {raw.decode('latin-1')!r}"
        )
    return raw


def _iter_cc_plugin_keys(game_data_dir: pathlib.Path) -> Iterator[str]:
    """Claves case-insensitive de los plugins de Creation Club del juego.

    ``GameSkyrimSE::CCPlugins()`` lee ``Skyrim.ccc`` del *game root* (el padre
    del ``Data``) con ``forEachLineInFile`` y deduplica por minúsculas. Ese
    conjunto entra a ``primaryPlugins()``, así que sus líneas en ``plugins.txt``
    tampoco aportan estado. Un archivo ausente o ilegible no es un error: es un
    juego sin contenido CC declarado.
    """
    try:
        data = (game_data_dir.parent / _CC_PLUGINS_FILENAME).read_bytes()
    except OSError:
        return
    seen: set[str] = set()
    for raw_line in _iter_plugins_lines(data):
        line = raw_line.strip(b" \t")
        if not line:
            continue
        key = _case_insensitive_key(line)
        if key not in seen:
            seen.add(key)
            yield key


def _always_active_plugins(game_data_dir: pathlib.Path) -> frozenset[str]:
    """Conjunto efectivo de ``primaryPlugins()`` para el game root de ``Data``.

    Masters base (política congelada en :data:`_ALWAYS_ACTIVE_PLUGINS`) más el
    contenido de Creation Club declarado por el juego
    (:func:`_iter_cc_plugin_keys`). **No** se usa un prefijo ``cc``: un mod
    llamado ``ccAlgo.esp`` que el juego no declara sigue siendo estado del
    perfil.
    """
    return _ALWAYS_ACTIVE_PLUGINS | frozenset(_iter_cc_plugin_keys(game_data_dir))


def _canonical_plugins_state(data: bytes | None, *, always_active: frozenset[str]) -> bytes:
    """Estado semántico de ``plugins.txt`` en el dialecto Creation (SSE/AE).

    Contrato (evidencia: ``CreationGamePlugins::readPluginList`` y
    ``writePluginList`` + ``GameSkyrimSE::primaryPlugins``, MO2 2.5.2 → master;
    rig real de #586C en #633):

    * comentarios (``#``), líneas vacías y espacios alrededor del nombre no
      aportan estado — el lector los descarta o los reduce con `trimmed()`;
    * ``*nombre`` = plugin habilitado. ``nombre`` sin estrella = listado pero
      deshabilitado, y para el lector de MO2 "deshabilitado" y "ausente" son el
      **mismo** estado (ambos caminos llaman `setState(INACTIVE)`), así que las
      líneas sin estrella son inertes: una reserialización puede agregarlas o
      quitarlas;
    * los plugins de :data:`always_active` —``primaryPlugins()``: masters base
      más el contenido de Creation Club que declara el juego— se fuerzan
      `ACTIVE` y el escritor de MO2 no los emite, así que su línea —con o sin
      estrella— tampoco aporta estado;
    * BOM, header y estilo de fin de línea son representación.

    Lo que **sí** es estado: qué plugins no primarios están habilitados y en qué
    orden aparecen sus líneas. La identidad de cada uno es su **clave
    case-insensitive** (:func:`_case_insensitive_key`) y no la grafía del
    archivo: en un filesystem case-insensitive dos grafías del mismo nombre son
    el mismo plugin, así que hashearlas distinto volvería a atar el digest a una
    reescritura sin significado. Un nombre repetido —bajo esa misma clave— es
    ambiguo y el formato no lo admite: falla cerrado. La forma devuelta no es un
    archivo: es un payload canónico con esas claves separadas por ``NUL``; los
    nombres validados nunca contienen ``NUL``.
    """
    if data is None:
        # Ausente, vacío y "solo header" son el mismo estado para el lector de
        # MO2 (`pluginsTxtExists = false` ⇒ todo INACTIVE): sin plugins
        # habilitados no oficiales.
        return b""
    # BOM UTF-8: el lector de MO2 no lo reconoce como comentario en la primera
    # línea, pero tampoco lo transforma en un plugin real (un nombre con BOM no
    # matchea ningún archivo), así que no cambia el estado. Se descarta acá para
    # que un archivo con BOM no falle por "nombre inválido".
    if data.startswith(_UTF8_BOM):
        data = data[len(_UTF8_BOM) :]
    enabled: list[bytes] = []
    seen: set[str] = set()
    for raw_line in _iter_plugins_lines(data):
        line = raw_line.strip(b" \t")
        if not line or line.startswith(b"#"):
            continue
        starred = line.startswith(b"*")
        name_bytes = (line[1:] if starred else line).strip(b" \t")
        name = _validated_plugin_name(name_bytes)
        key = _case_insensitive_key(name)
        if key in seen:
            raise VfsAttestationError(f"plugins.txt repite el plugin {name.decode('latin-1')!r}")
        seen.add(key)
        if starred and key not in always_active:
            # Se guarda la IDENTIDAD case-insensitive, no la grafía del archivo:
            # en un filesystem case-insensitive `*RigCanary.esp` y
            # `*rigcanary.esp` son el MISMO plugin, y el digest no puede depender
            # de cómo lo escribió el último que tocó el perfil. `latin-1` es
            # biyectiva con los bytes, así que la clave vuelve a bytes sin
            # pérdida y sigue sin contener ``NUL`` (los rechaza el validador).
            enabled.append(key.encode("latin-1"))
    return b"\x00".join(enabled)


def read_enabled_plugins(
    plugins_path: pathlib.Path,
    *,
    game_data_dir: pathlib.Path | None,
) -> tuple[str, ...]:
    """Plugins activos esperados en Data, con la misma semántica del fingerprint.

    Incluye los primary plugins (masters oficiales + Creation Club declarado)
    y los plugins no primarios marcados con `*` en plugins.txt. Los nombres se
    expresan mediante su identidad case-insensitive canónica; el orden sólo es
    determinista y no representa prioridad.

    ``game_data_dir=None`` (game root desconocido para el caller): sólo los
    masters base cuentan como primary. Es la dirección conservadora: un plugin
    de Creation Club listado con estrella queda como estado del perfil en vez de
    perderse en silencio.
    """
    always_active = _always_active_plugins(game_data_dir) if game_data_dir is not None else _ALWAYS_ACTIVE_PLUGINS
    state = _canonical_plugins_state(_read_profile_file(plugins_path), always_active=always_active)
    enabled = () if not state else tuple(part.decode("latin-1") for part in state.split(b"\x00"))
    return tuple(sorted(always_active)) + enabled


def _state_section(label: str, payload: bytes) -> bytes:
    """Sección con largo explícito: el contenido no puede reencuadrar el digest.

    El esquema v1 concatenaba ``\\0file\\0<nombre>`` con los bytes crudos, así
    que el contenido de un archivo podía imitar el delimitador de otra sección y
    hacer colisionar dos estados distintos (p. ej. `modlist.txt` vacío +
    `loadorder.txt` con el literal ``\\0file\\0loadorder.txt`` contra el reparto
    inverso). Con el largo por delante, cada (label, payload) produce una
    secuencia de bytes distinta y el digest es inyectivo.
    """
    return b"\x00state\x00" + label.encode("ascii") + b"\x00" + len(payload).to_bytes(8, "big") + payload


def _read_profile_file(path: pathlib.Path) -> bytes | None:
    """Bytes del archivo, ``None`` si no existe; otro ``OSError`` falla cerrado."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise VfsAttestationError(f"no se pudo fingerprintar {path}: {exc}") from exc


def _raw_bytes_payload(data: bytes | None) -> bytes:
    """Payload canónico en crudo: distingue "falta" (``\\x00``) de "vacío" (``\\x01``)."""
    return b"\x00" if data is None else b"\x01" + data


def _raw_file_payload(path: pathlib.Path) -> bytes:
    """Payload de un archivo hasheado en crudo: distingue "falta" de "vacío"."""
    return _raw_bytes_payload(_read_profile_file(path))


def digest_seccion_modlist(datos: bytes | None) -> str:
    """SHA-256 de la sección ``modlist.txt`` con el MISMO framing que el fingerprint v2."""
    return hashlib.sha256(_state_section(f"file:{MODLIST_SECTION_NAME}", _raw_bytes_payload(datos))).hexdigest()


def ruta_modlist_del_perfil(data_root: pathlib.Path, profile: str) -> pathlib.Path:
    """Ruta canónica del ``modlist.txt`` del perfil."""
    return data_root / "profiles" / _validated_profile(profile) / MODLIST_SECTION_NAME


def capturar_modlist_bytes_seguro(modlist_path: pathlib.Path) -> bytes:
    """Lee ``modlist.txt`` de forma link-safe y valida que el perfil sea afirmable.

    Rechaza enlaces/reparse points en toda la cadena de ancestros y en el archivo,
    archivos no regulares, errores de I/O y perfiles duplicados/inválidos (#852).
    """
    ancla = pathlib.Path(modlist_path.anchor)
    if not modlist_path.is_absolute() or ancla == modlist_path:
        raise VfsAttestationError(f"ruta de modlist debe ser absoluta y real: {modlist_path}")
    try:
        exigir_contencion_fisica(ancla, modlist_path.parent)
    except (ContencionFisicaVioladaError, OSError) as exc:
        raise VfsAttestationError(
            f"la ruta del modlist atraviesa un enlace o no es real ({modlist_path}): {exc}"
        ) from exc
    _inspeccionar_fisico_seguro(modlist_path, ausente_ok=False)
    try:
        datos = modlist_path.read_bytes()
    except OSError as exc:
        raise VfsAttestationError(f"no se pudo leer el modlist del perfil: {exc}") from exc
    parsear_modlist_bytes(datos)
    return datos


def exigir_challenge_con_modlist(challenge: VfsAttestationChallenge, digest_esperado: str) -> None:
    """Exige que la sección ``modlist.txt`` del challenge coincida con el digest autenticado."""
    actual = dict(challenge.section_digests).get(MODLIST_SECTION_NAME)
    if actual != digest_esperado:
        raise VfsAttestationError(
            "la sección modlist.txt del challenge VFS no coincide con la captura autenticada de I-2"
        )


def _compute_profile_fingerprint(
    *,
    profile_dir: pathlib.Path,
    profile: str,
    source_mod: str,
    relative_path: pathlib.PurePosixPath,
    canary_sha256: str,
    always_active: frozenset[str],
) -> tuple[str, tuple[tuple[str, str], ...]]:
    """Calcula en una sola pasada el digest global ``v2`` y un SHA-256 por sección.

    Cada archivo del perfil se lee una única vez: los mismos bytes exactos que
    alimentan el digest global ``v2`` producen el digest diagnóstico de su
    sección, eliminando carreras TOCTOU entre ambos cálculos.
    """
    digest = hashlib.sha256()
    digest.update(_PROFILE_FINGERPRINT_DOMAIN)
    sections: list[tuple[str, str]] = []

    def _agregar_seccion(nombre_diagnostico: str, etiqueta_wire: str, payload: bytes) -> None:
        bloque = _state_section(etiqueta_wire, payload)
        digest.update(bloque)
        sections.append((nombre_diagnostico, hashlib.sha256(bloque).hexdigest()))

    _agregar_seccion("profile", "profile", profile.encode("utf-8"))
    _agregar_seccion(
        _PLUGINS_STATE_FILE,
        f"file:{_PLUGINS_STATE_FILE}",
        _canonical_plugins_state(
            _read_profile_file(profile_dir / _PLUGINS_STATE_FILE),
            always_active=always_active,
        ),
    )
    for filename in _RAW_PROFILE_STATE_FILES:
        _agregar_seccion(filename, f"file:{filename}", _raw_file_payload(profile_dir / filename))
    _agregar_seccion(
        "canary",
        "canary",
        source_mod.encode("utf-8")
        + b"\x00"
        + relative_path.as_posix().encode("utf-8")
        + b"\x00"
        + canary_sha256.encode("ascii"),
    )
    return digest.hexdigest(), tuple(sections)


def _profile_fingerprint(
    *,
    profile_dir: pathlib.Path,
    profile: str,
    source_mod: str,
    relative_path: pathlib.PurePosixPath,
    canary_sha256: str,
    always_active: frozenset[str],
) -> str:
    global_digest, _ = _compute_profile_fingerprint(
        profile_dir=profile_dir,
        profile=profile,
        source_mod=source_mod,
        relative_path=relative_path,
        canary_sha256=canary_sha256,
        always_active=always_active,
    )
    return global_digest


def _construir_challenge(
    *,
    data_resolved: pathlib.Path,
    mods_resolved: pathlib.Path,
    profile_dir: pathlib.Path,
    profile_name: str,
    data: pathlib.Path,
    always_active: frozenset[str],
    source_mod: str | None,
    permitir_diferencial: bool,
    subarbol_autorizado: str | None = None,
) -> VfsAttestationChallenge:
    """Walk común de selección de canary (libre, restringido a un mod o a un subárbol).

    Un canary elegible es un archivo propio de un mod habilitado que ningún root
    de mayor prioridad (``overwrite`` o un mod más alto en el ``modlist``)
    reemplaza, y que el ``Data`` físico **no entrega con los bytes esperados**.
    Se distinguen dos modalidades, en este orden determinista:

    (a) **ausente** — el path no existe en el ``Data`` físico. Es el
    comportamiento histórico y el más fuerte: sin overlay la lectura falla.
    (b) **diferencial** — el path existe en el ``Data`` físico como archivo
    regular propio, pero sus bytes difieren de los del mod. Sin overlay la
    ejecución leería esos bytes y no superaría el SHA esperado; con overlay lee
    los bytes autorizados. Un archivo físico con bytes idénticos NO es evidencia
    (no habría diferencia observable) y un archivo físico ilegible o con
    reparse point falla cerrado.

    "Ausente" lo decide :func:`_inspeccionar_fisico_seguro` en **ambas** pasadas:
    sólo un ``lstat`` con ``ENOENT`` es ausencia. Un enlace (aunque cuelgue), un
    reparse point, un path que no es archivo regular o un error de inspección
    fallan cerrado en las dos — un enlace colgante NO es "el path no existe", y
    un ``EACCES`` no es una ausencia.

    Con ``source_mod`` el walk se restringe a ESE mod y los roots de mayor
    prioridad se calculan respecto de su posición; sin él se recorren todos los
    mods habilitados como candidatos.

    Con ``subarbol_autorizado`` (ruta relativa al mod) la ELEGIBILIDAD se
    restringe además a ese subárbol, en **ambas** pasadas y ANTES de tocar el
    ``Data`` físico. Es la diferencia entre "un canario de este mod" y "un canario
    del artifact autorizado": sin el filtro, un archivo externo al artifact
    (p. ej. ``meshes/a.nif``) puede ganar por orden de recorrido y hacer que el
    llamador —que después exige pertenencia al staging— bloquee un handoff que
    sí tenía un candidato válido adentro. El filtro no reemplaza esa comprobación
    posterior: la deja como defensa redundante.

    Las capas (mods superiores, candidatos y ``overwrite``) se validan como
    carpetas PROPIAS (:func:`_capa_propia`) y el path se busca en ellas sin seguir
    enlaces (:func:`_ocupa_el_path`): un enlace nunca es contenido de la capa, igual
    que en el ``Data`` físico. Un enlace en la raíz de una capa falla cerrado; uno
    dentro de una capa superior cuenta como que la capa ocupa el path (el
    candidato no es elegible).

    Elegibilidad = "este archivo llega efectivo al namespace virtual", que es la
    mitad estructural de lo que el runtime prueba después. NO reemplaza al
    digest del artifact completo: un canary es UN archivo representativo.
    """
    subarbol = _partes_del_subarbol_autorizado(subarbol_autorizado)
    if subarbol is not None and source_mod is None:
        raise VfsAttestationError(
            "el subárbol autorizado exige un mod fuente: sin mod no hay artifact cuyo subconjunto restringir"
        )
    profile_modlist = profile_dir / "modlist.txt"
    enabled = read_enabled_mods(profile_modlist)
    # Defensa en profundidad: el lector ya falla cerrado, pero este gate también
    # recibe ``enabled`` inyectado y ninguna de sus DOS modalidades puede elegir
    # una entrada por grafía (#852).
    _exigir_perfil_no_ambiguo(enabled)
    if source_mod is not None:
        safe_source = _validated_profile(source_mod)
        coincidencias = _coincidencias_de_mod(enabled, source_mod)
        if not coincidencias:
            raise VfsAttestationError(f"el mod {source_mod!r} no está habilitado en el perfil {profile_name!r}")
        indice = coincidencias[0]
        candidatos: tuple[str, ...] = (source_mod,)
        # modlist.txt crece de menor a mayor prioridad. Al bajar desde el final
        # hasta el mod fuente, se acumulan exactamente los roots que lo eclipsan.
        roots_eclipsantes: list[pathlib.Path] = _roots_de_overwrite(data_resolved)
        for superior in reversed(enabled[indice + 1 :]):
            safe_superior = _validated_profile(superior)
            root_superior = mods_resolved / safe_superior
            if not _capa_propia(root_superior, etiqueta=f"el mod {superior!r}"):
                raise VfsAttestationError(f"el mod habilitado {superior!r} no existe en {mods_resolved}")
            roots_eclipsantes.append(root_superior)
    else:
        safe_source = None
        if not enabled:
            raise VfsAttestationError("el perfil no tiene mods habilitados para construir un canary elegible")
        candidatos = tuple(reversed(enabled))
        # En la selección libre de canary, overwrite también tiene precedencia máxima
        # sobre cualquier mod normal (H1 - Fase 4).
        roots_eclipsantes = _roots_de_overwrite(data_resolved)

    higher_roots: list[pathlib.Path] = list(roots_eclipsantes)

    def _challenge(mod_name: str, relative: pathlib.PurePosixPath, sha256: str) -> VfsAttestationChallenge:
        fingerprint, section_digests = _compute_profile_fingerprint(
            profile_dir=profile_dir,
            profile=profile_name,
            source_mod=mod_name,
            relative_path=relative,
            canary_sha256=sha256,
            always_active=always_active,
        )
        return VfsAttestationChallenge(
            profile=profile_name,
            source_mod=mod_name,
            relative_path=relative,
            sha256=sha256,
            profile_fingerprint=fingerprint,
            section_digests=section_digests,
        )

    # Primera pasada: canary AUSENTE del Data físico (comportamiento histórico, más
    # fuerte: sin overlay el archivo no existe y la lectura falla cerrada).
    for mod_name in candidatos:
        safe_mod = safe_source if safe_source is not None else _validated_profile(mod_name)
        mod_root = mods_resolved / safe_mod
        if not _capa_propia(mod_root, etiqueta=f"el mod {mod_name!r}"):
            raise VfsAttestationError(f"el mod habilitado {mod_name!r} no existe en {mods_resolved}")
        for relative, source in _iter_mod_files(mod_root):
            if not _en_subarbol(relative, subarbol):
                # Fuera del artifact autorizado: no es evidencia de nada que el
                # llamador pueda usar, y su estado físico no debe influir en la
                # selección (ni siquiera fallando cerrado).
                continue
            # La ausencia se decide con la MISMA primitiva que la segunda pasada.
            # `Path.exists()` sigue el enlace y sólo absorbe ENOENT/ENOTDIR/EBADF/
            # ELOOP: un enlace colgante se lee como "ausente" (el canario MÁS
            # fuerte de la escala) y un EACCES escapa como `PermissionError` crudo.
            # `_inspeccionar_fisico_seguro` distingue los tres estados y corta en
            # el que no es atribuible.
            fisico = data / relative
            if _inspeccionar_fisico_seguro(fisico, ausente_ok=True) is not None:
                continue
            if any(_ocupa_el_path(higher, relative) for higher in higher_roots):
                continue
            sha256 = _sha256_file(source)
            return _challenge(mod_name, pathlib.PurePosixPath(*relative.parts), sha256)
        if safe_source is None:
            higher_roots.append(mod_root)

    if not permitir_diferencial:
        if source_mod is not None:
            raise VfsAttestationError(
                f"no existe un canary elegible dentro de {source_mod!r}{_describir_subarbol(subarbol)}: no hay "
                "archivo ausente del Data físico o queda eclipsado por overwrite/mods de mayor prioridad "
                "(modo diferencial no habilitado para este call site)"
            )
        raise VfsAttestationError(
            "no existe un canary elegible: no hay archivo de mod ausente del Data físico y el modo "
            "diferencial no está habilitado para este call site"
        )

    # Segunda pasada: canary DIFERENCIAL. El path existe en el Data físico pero
    # con bytes distintos de los del mod, así que una ejecución sin overlay lee
    # esos bytes físicos y NO supera el SHA esperado; con overlay lee los bytes
    # del mod. Sólo se acepta si el mod es el ganador del path (ningún root de
    # mayor prioridad lo eclipsa) y el archivo físico es un regular propio
    # legible (enlaces/reparse points fallan cerrado, no se saltan).
    higher_roots = list(roots_eclipsantes)
    for mod_name in candidatos:
        safe_mod = safe_source if safe_source is not None else _validated_profile(mod_name)
        mod_root = mods_resolved / safe_mod
        if not _capa_propia(mod_root, etiqueta=f"el mod {mod_name!r}"):
            raise VfsAttestationError(f"el mod habilitado {mod_name!r} no existe en {mods_resolved}")
        for relative, source in _iter_mod_files(mod_root):
            if not _en_subarbol(relative, subarbol):
                continue
            fisico = data / relative
            if _inspeccionar_fisico_seguro(fisico, ausente_ok=True) is None:
                continue
            if any(_ocupa_el_path(higher, relative) for higher in higher_roots):
                continue
            sha_fisico = _sha256_fisico_seguro(fisico)
            sha256 = _sha256_file(source)
            if sha_fisico == sha256:
                # Bytes idénticos: no prueba diferenciación; no es evidencia.
                continue
            return _challenge(mod_name, pathlib.PurePosixPath(*relative.parts), sha256)
        if safe_source is None:
            higher_roots.append(mod_root)

    if source_mod is not None:
        raise VfsAttestationError(
            f"no existe un canary elegible dentro de {source_mod!r}{_describir_subarbol(subarbol)}: no hay "
            "archivo ausente del Data físico ni archivo propio con bytes distintos en el Data físico, o "
            "queda eclipsado por overwrite/mods de mayor prioridad"
        )
    raise VfsAttestationError(
        "no existe un canary elegible: no hay archivo de mod ausente del Data físico ni con bytes "
        "distintos en un archivo propio, o queda sobrescrito"
    )


def _raices_del_overlay(
    *,
    mo2_root: pathlib.Path | None,
    data_root: pathlib.Path | None,
    mods_dir: pathlib.Path | None,
) -> tuple[pathlib.Path, pathlib.Path]:
    """Resolución ÚNICA de ``(data_resolved, mods_resolved)`` del overlay MO2.

    ``<data_root>/mods`` es el mismo concepto "directorio de mods de la
    instancia activa" que ``get_mo2_mods_path()`` centraliza en el resolver
    (ver el ancla de constructores manuales de
    ``tests/test_path_resolution_service.py``): este helper existe para que
    ningún builder de challenge lo reconstruya a mano.
    """
    root = data_root or mo2_root
    if root is None:
        raise VfsAttestationError("se requiere data_root o mo2_root")
    data_resolved = root.resolve()
    mods_resolved = mods_dir.resolve() if mods_dir is not None else (data_resolved / "mods")
    return data_resolved, mods_resolved


def build_attestation_challenge(
    *,
    mo2_root: pathlib.Path | None = None,
    data_root: pathlib.Path | None = None,
    mods_dir: pathlib.Path | None = None,
    profile: str,
    physical_data_dir: pathlib.Path,
    permitir_diferencial: bool = False,
) -> VfsAttestationChallenge:
    """Elige un archivo efectivo de mod que el ``Data`` físico no entregue con los bytes esperados.

    Prefiere un canary ausente del ``Data`` físico y, sólo si no existe ninguno y
    ``permitir_diferencial`` está habilitado, acepta un canary diferencial (path
    presente con bytes distintos). Por defecto es clásico: el diferencial es
    opt-in de los call sites que además revalidan el estado físico (gate
    brokered de handoff TexGen → DynDOLOD).

    El conjunto de plugins que el motor carga siempre (``primaryPlugins()``) se
    deriva del game root de ``physical_data_dir``; el worker deriva el mismo
    conjunto del game root de su ``virtual_data_dir``. En producción ambos son
    el mismo ``<juego>/Data`` (USVFS expone la misma ruta que lee el preview).
    """
    profile_name = _validated_profile(profile)
    data_resolved, mods_resolved = _raices_del_overlay(mo2_root=mo2_root, data_root=data_root, mods_dir=mods_dir)
    data = physical_data_dir.resolve()
    return _construir_challenge(
        data_resolved=data_resolved,
        mods_resolved=mods_resolved,
        profile_dir=data_resolved / "profiles" / profile_name,
        profile_name=profile_name,
        data=data,
        always_active=_always_active_plugins(data),
        source_mod=None,
        permitir_diferencial=permitir_diferencial,
    )


def build_attestation_challenge_for_source(
    *,
    source_mod: str,
    mo2_root: pathlib.Path | None = None,
    data_root: pathlib.Path | None = None,
    mods_dir: pathlib.Path | None = None,
    profile: str,
    physical_data_dir: pathlib.Path,
    permitir_diferencial: bool = False,
    subarbol_autorizado: str | None = None,
) -> VfsAttestationChallenge:
    """Canary elegible perteneciente a UN mod concreto (p. ej. ``TexGen Output``).

    Es la primitive que el gate del handoff TexGen → DynDOLOD usa para elegir
    evidencia runtime que le pertenece al artifact: el ``source_mod`` del
    challenge devuelto es EXACTAMENTE el mod pedido, nunca un mod vecino que
    resultara conveniente. Igual que la variante libre, exige que el archivo no
    esté eclipsado por un root de mayor prioridad y que el ``Data`` físico no
    entregue sus bytes esperados: sirve un canary ausente del ``Data`` físico o,
    en su defecto, uno diferencial (path presente con bytes distintos). En ambos
    casos el probe runtime distingue la vista USVFS de la física; falla cerrado
    si ese mod no aporta ningún canary elegible. ``permitir_diferencial`` es
    opt-in: el call site debe revalidar el estado físico antes y después del
    probe (el gate brokered lo hace).

    ``subarbol_autorizado`` restringe la ELEGIBILIDAD a una ruta relativa al mod
    (``textures``), es decir, al artifact autorizado cuando el mod empaqueta más
    de lo que se autorizó. Se aplica antes de seleccionar y en las dos pasadas,
    de modo que un candidato externo al artifact no puede consumir el turno ni
    provocar que el llamador bloquee por no pertenecer al staging. Es opcional:
    ``None`` conserva la selección histórica sobre el mod entero.

    El nombre del mod se valida como componente de path seguro; la firma NO
    acepta rutas. El subárbol se valida como ruta relativa POSIX sin ``..``,
    sin rutas absolutas y sin separadores de Windows.
    """
    safe_mod = _validated_profile(source_mod)
    profile_name = _validated_profile(profile)
    data_resolved, mods_resolved = _raices_del_overlay(mo2_root=mo2_root, data_root=data_root, mods_dir=mods_dir)
    data = physical_data_dir.resolve()
    return _construir_challenge(
        data_resolved=data_resolved,
        mods_resolved=mods_resolved,
        profile_dir=data_resolved / "profiles" / profile_name,
        profile_name=profile_name,
        data=data,
        always_active=_always_active_plugins(data),
        source_mod=safe_mod,
        permitir_diferencial=permitir_diferencial,
        subarbol_autorizado=subarbol_autorizado,
    )


def verify_vfs_attestation(
    *,
    challenge: VfsAttestationChallenge,
    mo2_root: pathlib.Path | None = None,
    data_root: pathlib.Path | None = None,
    mods_dir: pathlib.Path | None = None,
    profile: str,
    virtual_data_dir: pathlib.Path,
) -> VfsAttestationProof:
    """Verifica fingerprint y visibilidad/hash antes de cualquier mutación.

    El conjunto ``primaryPlugins()`` se deriva del game root del
    ``virtual_data_dir`` (la ruta ``<juego>/Data`` que ve el proceso atestado
    bajo USVFS); es el mismo game root con el que el preview construyó el
    challenge en todos los call sites de producción.
    """
    profile_name = _validated_profile(profile)
    if profile_name != challenge.profile:
        raise VfsAttestationError(f"perfil incorrecto: worker={profile_name!r}, challenge={challenge.profile!r}")
    data_resolved, mods_resolved = _raices_del_overlay(mo2_root=mo2_root, data_root=data_root, mods_dir=mods_dir)
    relative = pathlib.Path(*challenge.relative_path.parts)
    source = mods_resolved / _validated_profile(challenge.source_mod) / relative
    current_source_sha = _sha256_file(source)
    if current_source_sha != challenge.sha256:
        raise VfsAttestationError("el canary cambió después del preview")
    current_fingerprint, current_sections = _compute_profile_fingerprint(
        profile_dir=data_resolved / "profiles" / profile_name,
        profile=profile_name,
        source_mod=challenge.source_mod,
        relative_path=challenge.relative_path,
        canary_sha256=current_source_sha,
        always_active=_always_active_plugins(virtual_data_dir.resolve()),
    )
    if current_fingerprint != challenge.profile_fingerprint:
        if challenge.section_digests:
            secciones = describe_fingerprint_drift(challenge.section_digests, current_sections)
            if secciones:
                raise VfsAttestationError(f"fingerprint del perfil cambió después del preview: {', '.join(secciones)}")
        raise VfsAttestationError("fingerprint del perfil cambió después del preview")

    visible = virtual_data_dir.resolve() / relative
    if not visible.is_file():
        raise VfsAttestationError(f"canary no visible bajo USVFS: {challenge.relative_path.as_posix()}")
    visible_sha = _sha256_file(visible)
    if visible_sha != challenge.sha256:
        raise VfsAttestationError("el canary visible no coincide con el hash esperado")
    return VfsAttestationProof(
        profile=profile_name,
        source_mod=challenge.source_mod,
        relative_path=challenge.relative_path,
        visible_sha256=visible_sha,
        profile_fingerprint=current_fingerprint,
    )
