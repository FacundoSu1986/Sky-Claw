"""Mod de salida de BodySlide: propiedad, armado y verificación (PR 2d-2b2, brief D10).

BodySlide publica en un único mod preconfigurado, ``Sky-Claw BodySlide Output`` (P-1), que el
operador crea y habilita. Sky-Claw no edita ``modlist.txt`` ni ``plugins.txt``. Varios grupos
conviven en ese mod, y el manifiesto ``.skyclaw/bodyslide_ownership.json`` registra qué archivo
es de qué grupo, con su hash.

Propiedad: *se publica sobre el mod de salida solo lo que Sky-Claw puede demostrar como suyo, y
lo publicado es exactamente lo que el manifiesto declara*.

- :func:`exigir_mod_de_salida`: el mod existe, es carpeta real y figura **una sola vez**, con
  ``+``, en el ``modlist.txt`` del perfil. Si no se cumple, ``OUTPUT_MOD_NOT_READY``. Además,
  todo archivo del mod es propio según el manifiesto, con su hash exacto, salvo ``meta.ini``. Un
  archivo ajeno, editado, faltante, con enlaces duros o un enlace es ``OUTPUT_MOD_NOT_OWNED``.
  Un manifiesto inválido también, porque sin él no hay propiedad demostrable.
- :func:`armar_mod_nuevo`: en una carpeta nueva copia los archivos de los **otros** grupos
  (verificando su hash contra el manifiesto), ``meta.ini`` y la salida del grupo, y escribe el
  manifiesto actualizado. Un archivo del grupo que coincide con otro grupo sin distinguir
  mayúsculas (MO2 y NTFS no las distinguen) es ``CONFLICT_BETWEEN_GROUPS`` y se rechaza
  **antes** de crear nada. Resolverlo es PR 3. Si algo falla a mitad, la carpeta nueva se borra.
  El mod vigente nunca se escribe: publicar es el rename de 2d-2c.
- :func:`verificar_mod_publicado`: después del rename, el árbol coincide con el manifiesto
  archivo por archivo y hash por hash, y el manifiesto en disco es el esperado.

Límite declarado: entre la inspección ``lstat`` y la apertura de cada archivo hay una ventana
TOCTOU. En POSIX se cierra con ``O_NOFOLLOW``; en Windows no existe ese flag. Por eso el hash de lo
copiado se compara contra el manifiesto **después** de escribir, y la verificación final recorre
el árbol publicado entero.

Único usuario: el servicio (``BodySlidePipelineService``, 2d-2c-2b) (ancla en ``tests/test_bodyslide_salida.py``).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import pathlib
import re
import stat
from collections.abc import Iterable, Mapping
from typing import Any, Final

from sky_claw.app.security.links import rmtree_link_aware

NOMBRE_DEL_MOD_DE_SALIDA: Final[str] = "Sky-Claw BodySlide Output"
MANIFIESTO_EN_EL_MOD: Final[str] = ".skyclaw/bodyslide_ownership.json"
META_INI: Final[str] = "meta.ini"
SCHEMA_VERSION: Final[int] = 1
CLAVES_DEL_MANIFIESTO: Final[frozenset[str]] = frozenset({"schema_version", "grupos"})
CLAVES_DE_GRUPO: Final[frozenset[str]] = frozenset({"archivos", "obligatorios"})
#: Lo único que BodySlide produce; mismo conjunto que acepta el staging (2d-1).
EXTENSIONES_PROPIAS: Final[frozenset[str]] = frozenset({".nif", ".tri"})

_SHA256: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{64}")
_ATRIBUTO_REPARSE: Final[int] = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT
_BLOQUE: Final[int] = 1 << 20


class ModDeSalidaError(Exception):
    """Base de los fallos del mod de salida."""


class ModDeSalidaNoListoError(ModDeSalidaError):
    """``OUTPUT_MOD_NOT_READY``: el mod no existe, no es carpeta real o no está habilitado."""


class ModDeSalidaAjenoError(ModDeSalidaError):
    """``OUTPUT_MOD_NOT_OWNED``: el mod contiene algo que Sky-Claw no puede demostrar como suyo."""


class ConflictoEntreGruposError(ModDeSalidaError):
    """``CONFLICT_BETWEEN_GROUPS``: el grupo produce un archivo que pertenece a otro grupo.

    ``choques`` lleva cada ``(ruta producida, grupo dueño)`` para que quien tiene el catálogo
    nombre los outfits que chocan (PR 3c): este módulo no conoce outfits.
    """

    def __init__(self, mensaje: str, choques: tuple[tuple[str, str], ...] = ()) -> None:
        super().__init__(mensaje)
        self.choques = choques


class PublicacionNoVerificadaError(ModDeSalidaError):
    """El árbol publicado no coincide con el manifiesto."""


@dataclasses.dataclass(frozen=True, slots=True)
class ArchivosDeGrupo:
    """Archivos de un grupo (ruta POSIX relativa al mod → sha256) y los que no pueden quedar tapados."""

    archivos: Mapping[str, str]
    obligatorios: frozenset[str]


@dataclasses.dataclass(frozen=True, slots=True)
class ManifiestoDePropiedad:
    """Manifiesto de propiedad del mod de salida, schema v1 cerrado."""

    grupos: Mapping[str, ArchivosDeGrupo]

    def a_bytes(self) -> bytes:
        documento = {
            "schema_version": SCHEMA_VERSION,
            "grupos": {
                grupo: {"archivos": dict(sorted(g.archivos.items())), "obligatorios": sorted(g.obligatorios)}
                for grupo, g in sorted(self.grupos.items())
            },
        }
        return (json.dumps(documento, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")

    @classmethod
    def desde_bytes(cls, crudo: bytes) -> ManifiestoDePropiedad:
        """Parsea y valida el schema v1 cerrado.

        Raises:
            ValueError: JSON inválido, claves de más o de menos, versión desconocida, ruta o hash
                inválidos, obligatorio no declarado o ruta repetida sin distinguir mayúsculas.
        """
        try:
            documento = json.loads(crudo.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"manifiesto ilegible: {exc}") from exc
        if not isinstance(documento, dict) or set(documento) != CLAVES_DEL_MANIFIESTO:
            raise ValueError("manifiesto con claves distintas de las del schema v1")
        if type(documento["schema_version"]) is not int or documento["schema_version"] != SCHEMA_VERSION:
            raise ValueError(f"schema_version desconocido: {documento['schema_version']!r}")
        crudos = documento["grupos"]
        if not isinstance(crudos, dict):
            raise ValueError("'grupos' no es un objeto")
        grupos: dict[str, ArchivosDeGrupo] = {}
        vistas: dict[str, str] = {}
        for grupo, datos in crudos.items():
            _validar_grupo(grupo)
            grupos[grupo] = _parsear_grupo(grupo, datos)
            for ruta in grupos[grupo].archivos:
                clave = ruta.casefold()
                if clave in vistas:
                    raise ValueError(f"'{ruta}' figura dos veces (grupos '{vistas[clave]}' y '{grupo}')")
                vistas[clave] = grupo
        return cls(grupos=grupos)


def _parsear_grupo(grupo: str, datos: Any) -> ArchivosDeGrupo:
    if not isinstance(datos, dict) or set(datos) != CLAVES_DE_GRUPO:
        raise ValueError(f"grupo '{grupo}' con claves distintas de las del schema v1")
    archivos, obligatorios = datos["archivos"], datos["obligatorios"]
    if not isinstance(archivos, dict) or not isinstance(obligatorios, list):
        raise ValueError(f"grupo '{grupo}' con tipos inválidos")
    for ruta, sha in archivos.items():
        validar_ruta_propia(ruta)
        if not isinstance(sha, str) or not _SHA256.fullmatch(sha):
            raise ValueError(f"hash inválido para '{ruta}'")
    if not all(isinstance(o, str) for o in obligatorios) or len(set(obligatorios)) != len(obligatorios):
        raise ValueError(f"obligatorios inválidos en el grupo '{grupo}'")
    if not set(obligatorios) <= set(archivos):
        raise ValueError(f"el grupo '{grupo}' declara obligatorios que no son archivos suyos")
    return ArchivosDeGrupo(archivos=dict(archivos), obligatorios=frozenset(obligatorios))


def _validar_grupo(grupo: Any) -> None:
    if (
        not isinstance(grupo, str)
        or not grupo
        or grupo != grupo.strip()
        or any(ord(c) < 0x20 for c in grupo)
        or "/" in grupo
        or "\\" in grupo
    ):
        raise ValueError(f"nombre de grupo inválido: {grupo!r}")


def validar_ruta_propia(ruta: Any) -> None:
    """Una ruta que el manifiesto puede declarar: POSIX relativa, sin ``..`` y ``.nif``/``.tri``.

    Raises:
        ValueError: si la ruta no cumple.
    """
    if not isinstance(ruta, str) or not ruta or "\\" in ruta or ":" in ruta or ruta.startswith("/"):
        raise ValueError(f"ruta inválida en el manifiesto: {ruta!r}")
    partes = ruta.split("/")
    if any(p in ("", ".", "..") for p in partes) or any(ord(c) < 0x20 for c in ruta):
        raise ValueError(f"ruta inválida en el manifiesto: {ruta!r}")
    if partes[0].casefold() == ".skyclaw":
        raise ValueError(f"ruta reservada en el manifiesto: {ruta!r}")
    if pathlib.PurePosixPath(ruta).suffix.casefold() not in EXTENSIONES_PROPIAS:
        raise ValueError(f"extensión que BodySlide no produce: {ruta!r}")


# --- recorrido ------------------------------------------------------------


def _es_enlace(estado: os.stat_result) -> bool:
    if stat.S_ISLNK(estado.st_mode):
        return True
    return bool(getattr(estado, "st_file_attributes", 0) & _ATRIBUTO_REPARSE)


def _recorrer(mod: pathlib.Path) -> dict[str, pathlib.Path]:
    """Archivos del mod (ruta POSIX relativa → ruta), sin seguir enlaces.

    Raises:
        ValueError: enlace o reparse point, algo que no es archivo regular o enlaces duros.
        OSError: si el recorrido no se pudo completar.
    """
    archivos: dict[str, pathlib.Path] = {}
    pendientes = [mod]
    while pendientes:
        carpeta = pendientes.pop()
        for entrada in sorted(os.scandir(carpeta), key=lambda e: e.name):
            ruta = pathlib.Path(entrada.path)
            # ``os.lstat`` y no ``DirEntry.stat``: en Windows este devuelve ``st_nlink`` en 0.
            estado = os.lstat(ruta)
            relativa = ruta.relative_to(mod).as_posix()
            if _es_enlace(estado):
                raise ValueError(f"'{relativa}' es un enlace o reparse point")
            if stat.S_ISDIR(estado.st_mode):
                pendientes.append(ruta)
                continue
            if not stat.S_ISREG(estado.st_mode):
                raise ValueError(f"'{relativa}' no es un archivo regular")
            if estado.st_nlink != 1:
                raise ValueError(f"'{relativa}' tiene {estado.st_nlink} enlaces duros")
            archivos[relativa] = ruta
    return archivos


def _sha256_de(ruta: pathlib.Path) -> str:
    resumen = hashlib.sha256()
    with open(_abrir_sin_seguir(ruta), "rb", closefd=True) as origen:
        while bloque := origen.read(_BLOQUE):
            resumen.update(bloque)
    return resumen.hexdigest()


def _abrir_sin_seguir(ruta: pathlib.Path) -> int:
    estado = os.lstat(ruta)
    if _es_enlace(estado) or not stat.S_ISREG(estado.st_mode):
        raise OSError(f"'{ruta}' es un enlace o no es un archivo regular")
    return os.open(ruta, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))


def _origen_sin_enlaces(base: pathlib.Path, relativa: str) -> pathlib.Path:
    """``base / relativa`` tras exigir que ni ``base`` ni un directorio intermedio sean enlaces.

    :func:`_abrir_sin_seguir` sólo mira el componente final: un directorio enlazado más arriba
    (review CodeRabbit #1060) haría leer un árbol de afuera como si fuera del staging o del mod.

    Raises:
        OSError: un ancestro es enlace, reparse point o no es carpeta.
    """
    carpeta = base
    for componente in ("", *pathlib.PurePosixPath(relativa).parts[:-1]):
        carpeta = carpeta / componente if componente else carpeta
        estado = os.lstat(carpeta)
        if _es_enlace(estado) or not stat.S_ISDIR(estado.st_mode):
            raise OSError(f"'{carpeta}' es un enlace o no es una carpeta")
    return base / relativa


def _diferencias(mod: pathlib.Path, manifiesto: ManifiestoDePropiedad) -> list[str]:
    """Lo que separa el árbol del mod de lo que declara el manifiesto (vacío si coinciden)."""
    try:
        en_disco = _recorrer(mod)
    except (ValueError, OSError) as exc:
        return [str(exc)]
    declarados = {ruta.casefold(): (ruta, sha) for g in manifiesto.grupos.values() for ruta, sha in g.archivos.items()}
    permitidos = {MANIFIESTO_EN_EL_MOD.casefold(), META_INI.casefold()}
    problemas: list[str] = []
    vistos: set[str] = set()
    for relativa, ruta in sorted(en_disco.items()):
        clave = relativa.casefold()
        if clave in permitidos:
            continue
        if clave not in declarados:
            problemas.append(f"'{relativa}' no figura en el manifiesto")
            continue
        vistos.add(clave)
        try:
            sha = _sha256_de(ruta)
        except OSError as exc:
            problemas.append(f"'{relativa}' no se pudo leer: {exc}")
            continue
        if sha != declarados[clave][1]:
            problemas.append(f"'{relativa}' tiene otro hash que el del manifiesto")
    for clave, (ruta_declarada, _sha) in sorted(declarados.items()):
        if clave not in vistos:
            problemas.append(f"falta '{ruta_declarada}', que el manifiesto declara")
    return problemas


# --- precondiciones -------------------------------------------------------


def _exigir_habilitado(modlist: pathlib.Path, nombre: str) -> None:
    try:
        texto = modlist.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ModDeSalidaNoListoError(f"no se pudo leer el modlist '{modlist}': {exc}") from exc
    lineas = [linea.strip() for linea in texto.splitlines()]
    propias = [linea for linea in lineas if linea[:1] in ("+", "-") and linea[1:].strip() == nombre]
    if not propias:
        raise ModDeSalidaNoListoError(
            f"falta el mod '{nombre}' en tu perfil de MO2 ('{modlist}'): actualizá la lista de MO2 (F5) y habilitalo"
        )
    if len(propias) > 1:
        raise ModDeSalidaNoListoError(f"el mod '{nombre}' figura {len(propias)} veces en '{modlist}'")
    if propias[0][0] != "+":
        raise ModDeSalidaNoListoError(
            f"el mod '{nombre}' está deshabilitado en tu perfil de MO2 ('{modlist}'): habilitalo"
        )


def _leer_manifiesto(mod: pathlib.Path) -> ManifiestoDePropiedad:
    ruta = mod / MANIFIESTO_EN_EL_MOD
    try:
        with open(_abrir_sin_seguir(ruta), "rb", closefd=True) as archivo:
            crudo = archivo.read()
    except FileNotFoundError:
        return ManifiestoDePropiedad(grupos={})
    except OSError as exc:
        raise ModDeSalidaAjenoError(f"el manifiesto de propiedad '{ruta}' no se pudo leer: {exc}") from exc
    try:
        return ManifiestoDePropiedad.desde_bytes(crudo)
    except ValueError as exc:
        raise ModDeSalidaAjenoError(f"el manifiesto de propiedad '{ruta}' es inválido: {exc}") from exc


def exigir_mod_de_salida(
    mods_dir: pathlib.Path, modlist: pathlib.Path, *, nombre: str = NOMBRE_DEL_MOD_DE_SALIDA
) -> ManifiestoDePropiedad:
    """Admite el mod de salida y devuelve su manifiesto vigente. No escribe nada.

    Raises:
        ModDeSalidaNoListoError: ``OUTPUT_MOD_NOT_READY``.
        ModDeSalidaAjenoError: ``OUTPUT_MOD_NOT_OWNED``.
    """
    mod = mods_dir / nombre
    try:
        estado = os.lstat(mod)
    except FileNotFoundError as exc:
        raise ModDeSalidaNoListoError(
            f"falta el mod '{nombre}' en MO2 ('{mod}'): crealo vacío y habilitalo; ahí deja Sky-Claw lo que construye"
        ) from exc
    except OSError as exc:
        raise ModDeSalidaNoListoError(f"no se pudo inspeccionar el mod de salida '{mod}': {exc}") from exc
    if _es_enlace(estado):
        raise ModDeSalidaNoListoError(f"el mod de salida es un enlace o reparse point: '{mod}'")
    if not stat.S_ISDIR(estado.st_mode):
        raise ModDeSalidaNoListoError(f"el mod de salida no es una carpeta: '{mod}'")
    _exigir_habilitado(modlist, nombre)
    manifiesto = _leer_manifiesto(mod)
    problemas = _diferencias(mod, manifiesto)
    if problemas:
        raise ModDeSalidaAjenoError(f"el mod de salida '{mod}' tiene contenido ajeno: " + "; ".join(problemas[:10]))
    return manifiesto


def sha_de_meta_ini(mod: pathlib.Path) -> str | None:
    """Hash del ``meta.ini`` de ``mod`` sin seguir enlaces, o ``None`` si no existe.

    Raises:
        OSError: el ``meta.ini`` o la carpeta son enlaces, o no se pudo leer.
    """
    if not os.path.lexists(mod / META_INI):
        return None
    return _sha256_de(_origen_sin_enlaces(mod, META_INI))


def exigir_sin_cambios(mod: pathlib.Path, manifiesto: ManifiestoDePropiedad, *, meta_ini_sha: str | None) -> None:
    """Exige que ``mod`` siga siendo el que admitió :func:`exigir_mod_de_salida` con ``manifiesto``.

    La admisión ocurre antes de correr BodySlide; la publicación, después. Un cambio en el medio
    (un archivo que el operador agregó, un hash editado) iría al backup del move-aside, y el
    camino de éxito descarta ese backup. El servicio lo llama sobre el backup, ya fuera de
    ``mods/``, antes del rename: si no coincide, se restaura en vez de publicar.

    ``meta.ini`` no figura en el manifiesto, pero el armado copia el vigente al mod nuevo:
    ``meta_ini_sha`` es el hash de esa copia (``None`` si no había), y el del backup tiene que
    coincidir, o la edición del operador se perdería con el backup (review Codex #1066).

    Raises:
        ModDeSalidaAjenoError: el árbol, el manifiesto o el ``meta.ini`` no son los admitidos.
    """
    try:
        estado = os.lstat(mod)
    except OSError as exc:
        raise ModDeSalidaAjenoError(f"no se pudo inspeccionar '{mod}': {exc}") from exc
    if _es_enlace(estado) or not stat.S_ISDIR(estado.st_mode):
        raise ModDeSalidaAjenoError(f"'{mod}' ya no es una carpeta real")
    problemas = _diferencias(mod, manifiesto)
    if _leer_manifiesto(mod) != manifiesto:
        problemas.append("el manifiesto en disco cambió desde la admisión")
    try:
        if sha_de_meta_ini(mod) != meta_ini_sha:
            problemas.append(f"'{META_INI}' cambió desde el armado")
    except OSError as exc:
        problemas.append(f"'{META_INI}' no se pudo leer: {exc}")
    if problemas:
        raise ModDeSalidaAjenoError("el mod de salida cambió durante la corrida: " + "; ".join(problemas[:10]))


# --- armado ---------------------------------------------------------------


def _copiar_con_hash(origen: pathlib.Path, destino: pathlib.Path) -> str:
    """Copia sin seguir enlaces a un archivo nuevo (``O_EXCL``) y devuelve el hash de lo escrito."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    resumen = hashlib.sha256()
    fd_destino = os.open(destino, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    # El destino entra a su ``with`` ANTES de abrir el origen (review Codex #1060): si el origen
    # falla, el descriptor no queda abierto, y en Windows no bloquea la limpieza del destino.
    with open(fd_destino, "wb", closefd=True) as salida, open(_abrir_sin_seguir(origen), "rb", closefd=True) as fuente:
        while bloque := fuente.read(_BLOQUE):
            resumen.update(bloque)
            salida.write(bloque)
        salida.flush()
        os.fsync(salida.fileno())
    return resumen.hexdigest()


def _exigir_sin_conflictos(manifiesto: ManifiestoDePropiedad, grupo: str, rutas: Iterable[str]) -> None:
    ajenas = {
        ruta.casefold(): (otro, ruta) for otro, g in manifiesto.grupos.items() if otro != grupo for ruta in g.archivos
    }
    choques = tuple((r, ajenas[r.casefold()][0]) for r in rutas if r.casefold() in ajenas)
    if choques:
        detalle = "; ".join(f"'{ruta}' ya es del grupo '{otro}'" for ruta, otro in choques[:10])
        raise ConflictoEntreGruposError(
            f"el grupo '{grupo}' produce archivos de otro grupo (elegir ganador llega en PR 4): {detalle}", choques
        )


def armar_mod_nuevo(
    *,
    mod_vigente: pathlib.Path,
    manifiesto: ManifiestoDePropiedad,
    grupo: str,
    staging_salida: pathlib.Path,
    artefactos: Iterable[pathlib.PurePosixPath],
    destino: pathlib.Path,
    obligatorios: frozenset[str] = frozenset(),
) -> ManifiestoDePropiedad:
    """Arma en ``destino`` (que no puede existir) el mod completo y devuelve su manifiesto.

    ``manifiesto`` tiene que ser el que devolvió :func:`exigir_mod_de_salida` para ``mod_vigente``.

    Raises:
        ValueError: grupo, ruta u obligatorio inválidos. No crea nada.
        ConflictoEntreGruposError: ``CONFLICT_BETWEEN_GROUPS``. No crea nada.
        FileExistsError: ``destino`` ya existe. No lo toca.
        ModDeSalidaAjenoError: un archivo de otro grupo cambió después de la precondición.
        OSError: fallo de E/S o un artefacto que es enlace.
    """
    _validar_grupo(grupo)
    rutas = [str(a) for a in artefactos]
    for ruta in rutas:
        validar_ruta_propia(ruta)
    if len({r.casefold() for r in rutas}) != len(rutas):
        raise ValueError(f"el grupo '{grupo}' produce rutas repetidas sin distinguir mayúsculas")
    if not obligatorios <= set(rutas):
        raise ValueError(f"obligatorio que la corrida no produjo: {sorted(obligatorios - set(rutas))}")
    _exigir_sin_conflictos(manifiesto, grupo, rutas)

    destino.mkdir()
    try:
        grupos: dict[str, ArchivosDeGrupo] = {}
        for otro, archivos_de_otro in manifiesto.grupos.items():
            if otro == grupo:
                continue
            for ruta, sha in archivos_de_otro.archivos.items():
                if _copiar_con_hash(_origen_sin_enlaces(mod_vigente, ruta), destino / ruta) != sha:
                    raise ModDeSalidaAjenoError(f"'{ruta}' del grupo '{otro}' cambió después de la precondición")
            grupos[otro] = archivos_de_otro
        meta = mod_vigente / META_INI
        if os.path.lexists(meta):
            _copiar_con_hash(_origen_sin_enlaces(mod_vigente, META_INI), destino / META_INI)
        nuevos = {ruta: _copiar_con_hash(_origen_sin_enlaces(staging_salida, ruta), destino / ruta) for ruta in rutas}
        grupos[grupo] = ArchivosDeGrupo(archivos=nuevos, obligatorios=obligatorios)
        nuevo = ManifiestoDePropiedad(grupos=grupos)
        _escribir_manifiesto(destino, nuevo)
    except BaseException:
        rmtree_link_aware(destino)
        raise
    return nuevo


def _escribir_manifiesto(destino: pathlib.Path, manifiesto: ManifiestoDePropiedad) -> None:
    ruta = destino / MANIFIESTO_EN_EL_MOD
    ruta.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(ruta, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with open(fd, "wb", closefd=True) as salida:
        salida.write(manifiesto.a_bytes())
        salida.flush()
        os.fsync(salida.fileno())


# --- verificación ---------------------------------------------------------


def verificar_mod_publicado(mod: pathlib.Path, manifiesto: ManifiestoDePropiedad) -> None:
    """Exige que el árbol publicado sea exactamente el que declara ``manifiesto``.

    Raises:
        PublicacionNoVerificadaError: archivo de más, faltante, con otro hash, o manifiesto en
            disco distinto del esperado.
    """
    # Hermano de :func:`exigir_mod_de_salida` (review CodeRabbit #1060): una raíz enlazada haría
    # verificar el árbol de su destino, no el que se publicó.
    try:
        estado = os.lstat(mod)
    except OSError as exc:
        raise PublicacionNoVerificadaError(f"no se pudo inspeccionar el mod publicado '{mod}': {exc}") from exc
    if _es_enlace(estado):
        raise PublicacionNoVerificadaError(f"el mod publicado es un enlace o reparse point: '{mod}'")
    if not stat.S_ISDIR(estado.st_mode):
        raise PublicacionNoVerificadaError(f"el mod publicado no es una carpeta: '{mod}'")
    problemas = _diferencias(mod, manifiesto)
    try:
        en_disco = _leer_manifiesto(mod)
    except ModDeSalidaAjenoError as exc:
        problemas.append(str(exc))
    else:
        if en_disco != manifiesto or not os.path.lexists(mod / MANIFIESTO_EN_EL_MOD):
            problemas.append("el manifiesto en disco no es el publicado")
    if problemas:
        raise PublicacionNoVerificadaError(f"el mod publicado '{mod}' no coincide: " + "; ".join(problemas[:10]))
