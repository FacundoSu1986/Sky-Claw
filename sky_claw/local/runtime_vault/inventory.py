"""Inventario fail-closed de un árbol (RV-1).

Recorrido propio del Runtime Vault con esta política: un enlace inesperado
(symlink, junction o cualquier reparse point) dentro del scope NO se sigue NI
se ignora — el inventario falla cerrado con :class:`InventoryLinkError`. La
detección del enlace usa la primitiva canónica
:mod:`sky_claw.app.security.links` (módulo de ``main``), la única fuente de la
matriz symlink/junction del repo; acá NO se reimplementa esa detección (el
ancla ``tests/test_links.py`` rompe ante copias).

El inventario es COMPLETO (no muestreado) y determinista (orden lexicográfico
del relpath posix). La identidad de cada archivo es (relpath, size, sha256);
el mtime no participa de la identidad persistente ni del tree digest. El
tamaño sale de los bytes leídos junto al digest.

La observación de cada archivo queda SELLADA alrededor de su lectura
(PRE/READ/POST): se re-inspecciona la entrada después de leer y la
observación sólo se acepta si demuestra haber sido estable — misma identidad
de entrada, bytes leídos igual al tamaño final y mtime sin cambios durante la
captura. El mtime actúa acá como evidence gate de captura, NO como identidad.

**Lecturas compartidas.** Sellar el cofre inventaría varias veces los mismos árboles de más de 15 GB. Dentro
de :func:`lecturas_compartidas` un archivo ya leído no se relee mientras su ``lstat`` completo (volumen, file id,
tamaño, mtime y ctime) no cambie: es el mismo gate que sella cada lectura. El recorrido, los enlaces y la pasada
final se repiten siempre. La memoria no se persiste y la abre quien define la operación: fuera de ese bloque cada
inventario lee todo.

Límites declarados: la inspección es best-effort ante mutación concurrente del
filesystem — se inspecciona entrada por entrada sin handles ``O_NOFOLLOW`` y se
revalida la identidad de cada directorio tras abrirlo, pero no se promete una
garantía TOCTOU-fuerte (un doble overwrite que restaure mtime dentro de la
misma granularidad no es distinguible). Cualquier señal de mutación que el
recorrido SÍ vea (entrada desaparecida, identidad cambiada, tamaño o mtime
distintos tras la lectura) es un error, no un inventario parcial.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import stat
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from sky_claw.app.security.links import link_kind_and_identity_or_raise, same_file_identity
from sky_claw.local.runtime_vault.models import FileIdentity, InventoryError, InventoryLinkError

#: Chunk de lectura: los árboles verificados pueden llegar a GBs; nunca se
#: sostiene un archivo completo en memoria.
_CHUNK = 1024 * 1024

#: Hooks de sincronización para los tests de estabilidad de captura (F1/A).
#: No-op por defecto; los tests los reemplazan con funciones que mutan el
#: archivo en el punto exacto de la ventana PRE/READ/POST o de la pasada
#: estructural. Son la única forma determinista (sin sleeps) de ejercitar una
#: carrera real del filesystem.
_HOOK_ANTES_DE_ABRIR: Callable[[pathlib.Path], None] | None = None
_HOOK_DURANTE_LA_LECTURA: Callable[[pathlib.Path], None] | None = None
_HOOK_TRAS_LA_LECTURA: Callable[[pathlib.Path], None] | None = None


#: Un archivo tocado hace menos que esto no se recuerda: otro cambio podría caer en la misma marca de tiempo.
_MARGEN_MTIME_NS = 2_000_000_000

_Sello = tuple[int, int, int, int, int]


@dataclass(slots=True)
class MemoriaDeLecturas:
    """Digest de cada archivo leído durante UNA operación, con el ``lstat`` que lo respalda."""

    _leidos: dict[str, tuple[_Sello, str]] = field(default_factory=dict)

    @staticmethod
    def _sello(identidad: os.stat_result) -> _Sello:
        return (identidad.st_dev, identidad.st_ino, identidad.st_size, identidad.st_mtime_ns, identidad.st_ctime_ns)

    def recordar(self, ruta: pathlib.Path, identidad: os.stat_result, size: int, digest: str) -> None:
        if size != identidad.st_size or not identidad.st_ino:
            return
        if time.time_ns() - identidad.st_mtime_ns < _MARGEN_MTIME_NS:
            return
        self._leidos[os.path.abspath(ruta)] = (self._sello(identidad), digest)

    def digest_vigente(self, ruta: pathlib.Path, identidad: os.stat_result) -> str | None:
        leido = self._leidos.get(os.path.abspath(ruta))
        return leido[1] if leido is not None and leido[0] == self._sello(identidad) else None


_MEMORIA_ACTIVA: ContextVar[MemoriaDeLecturas | None] = ContextVar("lecturas_del_inventario", default=None)


@contextmanager
def lecturas_compartidas(memoria: MemoriaDeLecturas | None = None) -> Iterator[None]:
    """No relee, dentro del bloque, los archivos que ya se leyeron y no cambiaron.

    Con *memoria* usa esa. Sin ella sigue con la del bloque que lo contiene o, si no hay, abre una vacía.
    """
    ficha = _MEMORIA_ACTIVA.set(memoria or _MEMORIA_ACTIVA.get() or MemoriaDeLecturas())
    try:
        yield
    finally:
        _MEMORIA_ACTIVA.reset(ficha)


def _digest_estable(ruta: pathlib.Path, identidad_pre: os.stat_result) -> tuple[int, str, int]:
    """(bytes leídos, sha256 hex, mtime_ns del POST) sellando la observación.

    PRE: ``identidad_pre`` es el MISMO ``lstat`` con el que el recorrido decidió
    que ``ruta`` era un archivo regular propio. READ: streaming por chunks con
    conteo de bytes realmente leídos. POST: nuevo ``lstat`` (sin seguir
    enlaces) y tres gates, todos necesarios:

    - ``same_file_identity(pre, post)``: la entrada de directorio siguió siendo
      la misma (mismo tipo, mismo reparse tag, mismo file id) — un reemplazo
      por otro archivo o por un enlace rompe acá, y un ``post`` con tipo de
      enlace se rechaza con :class:`InventoryLinkError` ANTES de que la lectura
      del target pueda darse por válida (la ventana lstat → reemplazo por
      symlink/junction → open no sigue al nuevo target: la observación se
      descarta);
    - bytes leídos == ``post.st_size``: sin crecimiento ni truncamiento
      durante la lectura;
    - ``pre.st_mtime_ns == post.st_mtime_ns``: sin overwrite same-size ni
      modificación observada durante la lectura. El mtime es SOLO evidence
      gate de captura: no entra al ``FileIdentity`` ni al digest del árbol.

    El mtime del POST se devuelve como evidencia efímera para la pasada
    estructural final del árbol; tampoco se persiste.

    Límite declarado: no es una garantía TOCTOU-fuerte — un doble overwrite
    que restaura el mtime dentro de la granularidad del filesystem no es
    distinguible. Todo lo que SÍ se observa falla cerrado.
    """
    acumulador = hashlib.sha256()
    total = 0
    if _HOOK_ANTES_DE_ABRIR is not None:
        _HOOK_ANTES_DE_ABRIR(ruta)
    with ruta.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            acumulador.update(chunk)
            total += len(chunk)
            if _HOOK_DURANTE_LA_LECTURA is not None:
                _HOOK_DURANTE_LA_LECTURA(ruta)
    if _HOOK_TRAS_LA_LECTURA is not None:
        _HOOK_TRAS_LA_LECTURA(ruta)
    tipo_post, identidad_post = _clasificar(ruta)
    if identidad_post is None:
        raise InventoryError(f"'{ruta}' desapareció durante la lectura: la observación no es estable")
    if tipo_post is not None:
        raise InventoryLinkError(
            f"'{ruta}' fue reemplazado por un enlace ({tipo_post}) durante la lectura: "
            "no se sigue el nuevo target — la observación se descarta"
        )
    if not same_file_identity(identidad_pre, identidad_post):
        raise InventoryError(f"'{ruta}' fue reemplazado durante la lectura: la observación no es estable")
    if total != identidad_post.st_size:
        raise InventoryError(
            f"'{ruta}' cambió de tamaño durante la lectura ({total} bytes leídos vs "
            f"{identidad_post.st_size} finales): la observación no es estable"
        )
    if identidad_pre.st_mtime_ns != identidad_post.st_mtime_ns:
        raise InventoryError(
            f"'{ruta}' fue modificado durante la lectura (mtime {identidad_pre.st_mtime_ns} → "
            f"{identidad_post.st_mtime_ns}): la observación no es estable"
        )
    return total, acumulador.hexdigest(), identidad_post.st_mtime_ns


def _clasificar(ruta: pathlib.Path) -> tuple[str | None, os.stat_result | None]:
    """Clasifica *ruta* con la primitiva canónica; los OSError se traducen a InventoryError."""
    try:
        tipo, identidad = link_kind_and_identity_or_raise(ruta)
    except OSError as exc:
        raise InventoryError(f"No se pudo inspeccionar '{ruta}' para el inventario: {exc}") from exc
    return tipo, identidad


def _estructura_efimera(root: pathlib.Path) -> tuple[dict[str, tuple[int, int]], dict[str, int]]:
    """Recorrido estructural (solo lstat, sin hashing) del árbol.

    Devuelve la evidencia efímera con la que la pasada final compara la
    captura: archivos → ``relpath: (size, mtime_ns)`` y subdirectorios →
    ``relpath: mtime_ns``. Misma política de enlaces que el recorrido de
    captura (la detección NO se reimplementa: usa ``_clasificar``), pero sin
    tocar contenido: es la "FINAL STRUCTURAL VALIDATION PASS" del seal de
    árbol.
    """
    archivos: dict[str, tuple[int, int]] = {}
    dirs: dict[str, int] = {}
    pendientes: list[pathlib.Path] = [root]
    while pendientes:
        actual = pendientes.pop()
        tipo, identidad = _clasificar(actual)
        if identidad is None:
            raise InventoryError(f"'{actual}' desapareció durante la validación final: el árbol está cambiando")
        if tipo is not None:
            raise InventoryLinkError(
                f"Enlace inesperado durante la validación final: '{actual}' ({tipo}) — no se sigue ni se ignora"
            )
        if stat.S_ISREG(identidad.st_mode):
            archivos[actual.relative_to(root).as_posix()] = (identidad.st_size, identidad.st_mtime_ns)
            continue
        if not stat.S_ISDIR(identidad.st_mode):
            raise InventoryError(
                f"Entrada inesperada durante la validación final: '{actual}' no es archivo regular ni directorio"
            )
        try:
            with os.scandir(actual) as entradas:
                hijos = [pathlib.Path(entrada.path) for entrada in entradas]
        except OSError as exc:
            raise InventoryError(f"No se pudo recorrer '{actual}' durante la validación final: {exc}") from exc
        if actual != root:
            dirs[actual.relative_to(root).as_posix()] = identidad.st_mtime_ns
        pendientes.extend(hijos)
    return archivos, dirs


def _validar_estabilidad_final(
    root: pathlib.Path,
    archivos_capturados: dict[str, tuple[int, int]],
    dirs_capturados: dict[str, int],
) -> None:
    """Tree-level stability seal: la captura debe coincidir con el árbol final.

    Re-recorre el árbol (sin hashing) y exige igualdad EXACTA de membership y
    de evidencia efímera contra lo capturado. Cubre las mutaciones que el
    recorrido de captura ya pasó: una entrada agregada tras el snapshot del
    directorio, un archivo eliminado o renombrado después de ser procesado, un
    archivo ya hasheado que se modifica después, y directorios que aparecen o
    desaparecen. Cualquier diferencia es fail-closed: nunca una identidad
    incompleta como válida.
    """
    archivos_finales, dirs_finales = _estructura_efimera(root)
    if archivos_finales != archivos_capturados:
        solo_finales = set(archivos_finales) - set(archivos_capturados)
        solo_captura = set(archivos_capturados) - set(archivos_finales)
        cambiados = {
            r for r in set(archivos_capturados) & set(archivos_finales) if archivos_capturados[r] != archivos_finales[r]
        }
        detalle: list[str] = []
        if solo_finales:
            detalle.append(f"aparecieron {sorted(solo_finales)[:3]}")
        if solo_captura:
            detalle.append(f"desaparecieron {sorted(solo_captura)[:3]}")
        if cambiados:
            detalle.append(f"cambiaron {sorted(cambiados)[:3]}")
        raise InventoryError(
            f"El árbol bajo '{root}' cambió durante la captura ({'; '.join(detalle)}): la identidad no es estable"
        )
    if dirs_finales != dirs_capturados:
        raise InventoryError(
            f"La estructura de directorios bajo '{root}' cambió durante la captura: la identidad no es estable"
        )


def inventory_tree(root: pathlib.Path) -> tuple[FileIdentity, ...]:
    """Inventario completo del árbol bajo *root*, en orden lexicográfico del relpath.

    Args:
        root: raíz del árbol a inventariar. Si es un enlace, o no existe, o no
            es un directorio, no hay inventario que afirmar.

    Returns:
        Una tupla ordenada de :class:`FileIdentity`, una por archivo regular
        propio dentro del scope.

    Raises:
        InventoryError: raíz ausente/no-directorio/sin archivos propios,
            entrada ilegible o inesperada, o mutación concurrente detectada.
        InventoryLinkError: un enlace dentro del scope (fail closed).
    """
    tipo_raiz, identidad_raiz = _clasificar(root)
    if identidad_raiz is None:
        raise InventoryError(f"La raíz '{root}' no existe: no hay inventario que afirmar")
    if tipo_raiz is not None:
        raise InventoryLinkError(
            f"La raíz '{root}' es un enlace ({tipo_raiz}): no se sigue ni se ignora — no hay identidad que firmar"
        )
    if not stat.S_ISDIR(identidad_raiz.st_mode):
        raise InventoryError(f"La raíz '{root}' no es un directorio: no hay árbol que inventariar")

    memoria = _MEMORIA_ACTIVA.get()
    encontrados: list[FileIdentity] = []
    archivos_capturados: dict[str, tuple[int, int]] = {}
    dirs_capturados: dict[str, int] = {}
    pendientes: list[pathlib.Path] = [root]
    while pendientes:
        actual = pendientes.pop()
        tipo, identidad = _clasificar(actual)
        if identidad is None:
            raise InventoryError(f"'{actual}' desapareció durante el recorrido: el árbol está cambiando")
        if tipo is not None:
            raise InventoryLinkError(
                f"Enlace inesperado dentro del scope: '{actual}' ({tipo}) — no se sigue ni se ignora, el "
                "árbol deja de ser autorizable"
            )
        if stat.S_ISREG(identidad.st_mode):
            conocido = memoria.digest_vigente(actual, identidad) if memoria is not None else None
            if conocido is not None:
                size, digest, mtime_post = identidad.st_size, conocido, identidad.st_mtime_ns
            else:
                try:
                    size, digest, mtime_post = _digest_estable(actual, identidad)
                except OSError as exc:
                    raise InventoryError(f"No se pudo leer '{actual}' para el inventario: {exc}") from exc
                if memoria is not None:
                    memoria.recordar(actual, identidad, size, digest)
            rel = actual.relative_to(root).as_posix()
            encontrados.append(FileIdentity(rel_path=rel, size=size, digest=digest))
            # Evidencia efímera para la pasada estructural final: (size, mtime)
            # del MISMO lstat con el que el seal por archivo cerró la lectura.
            archivos_capturados[rel] = (size, mtime_post)
            continue
        if not stat.S_ISDIR(identidad.st_mode):
            raise InventoryError(f"Entrada inesperada dentro del scope: '{actual}' no es archivo regular ni directorio")
        try:
            with os.scandir(actual) as entradas:
                hijos = [pathlib.Path(entrada.path) for entrada in entradas]
        except OSError as exc:
            raise InventoryError(f"No se pudo recorrer el directorio '{actual}': {exc}") from exc
        # Revalidar DESPUÉS de abrir: un directorio reemplazado por un enlace
        # entre su lstat y el scandir no debe meterse en el inventario. Es la
        # misma revalidación de identidad que usa el walker compartido de
        # sky_claw.app.security.links, pero con desenlace fail-closed acá.
        tipo_despues, identidad_despues = _clasificar(actual)
        if identidad_despues is None:
            raise InventoryError(f"'{actual}' desapareció mientras se abría: el árbol está cambiando")
        if tipo_despues is not None:
            raise InventoryLinkError(
                f"'{actual}' se convirtió en un enlace ({tipo_despues}) durante el recorrido: no se sigue ni se ignora"
            )
        if not same_file_identity(identidad, identidad_despues):
            raise InventoryError(f"'{actual}' cambió mientras se abría: el árbol está cambiando")
        if actual != root:
            # El mtime de un directorio cambia con mutations de membership:
            # evidencia efímera adicional para la pasada estructural final.
            dirs_capturados[actual.relative_to(root).as_posix()] = identidad_despues.st_mtime_ns
        pendientes.extend(hijos)

    if not encontrados:
        raise InventoryError(
            f"El árbol bajo '{root}' no tiene archivos propios que identificar: un árbol vacío no tiene identidad"
        )
    # Tree-level stability seal: ninguna mutación observable durante la
    # captura completa puede dejar una identidad incompleta como válida.
    _validar_estabilidad_final(root, archivos_capturados, dirs_capturados)
    return tuple(sorted(encontrados, key=lambda f: f.rel_path))


__all__ = ["MemoriaDeLecturas", "inventory_tree", "lecturas_compartidas"]
