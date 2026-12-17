"""``Settings.json`` de Pandora 5: la única forma de decirle dónde leer y escribir.

Hechos medidos en el rig del 15/12/2026 con Pandora 5.0.0-beta (sha 1f26bbc2),
evidencia en ``docs/pending_ooda_status.md`` (U-04):

* Pandora **ignora** ``--tesv`` y ``--output`` (probado con espacio, ``:`` y ``-o``).
  Lee ``games.SkyrimSE.gameDataPath``/``outputPath`` de ``<dir del exe>/Settings.json``.
* Si ese archivo no existe, en el primer arranque lo crea copiando
  ``%LOCALAPPDATA%\\Pandora Behaviour Engine\\Settings.json``: una ruta de otra
  sesión del GUI. Así terminó escribiendo en un proyecto ajeno.
* Si ``outputPath`` no existe como carpeta, escribe en ``gameDataPath`` y reescribe
  el archivo con ``outputPath = gameDataPath``.

Política: antes de cada corrida Sky-Claw fija esas dos claves (y nada más) con
escritura atómica; después lee qué salida quedó configurada para detectar la caída
a ``gameDataPath``; al terminar —también ante timeout o cancelación— devuelve el
archivo a sus bytes previos, o lo borra si no existía. Fail-closed: un archivo que
no se entiende o que es un enlace no se toca y Pandora no se lanza.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import pathlib
import stat
import tempfile
from dataclasses import dataclass
from typing import Any, Final

from sky_claw.app.security.links import link_kind_and_identity_or_raise_with_retry

logger = logging.getLogger(__name__)

#: Nombre exacto del archivo junto al ejecutable.
NOMBRE_DE_SETTINGS: Final[str] = "Settings.json"

#: Clave del juego bajo ``games`` (Settings.json real de Pandora 5).
CLAVE_DEL_JUEGO: Final[str] = "SkyrimSE"

_CLAVE_DATOS: Final[str] = "gameDataPath"
_CLAVE_SALIDA: Final[str] = "outputPath"


class PandoraSettingsError(Exception):
    """``Settings.json`` no se puede gestionar con garantías: Pandora NO se lanza."""


@dataclass(frozen=True, slots=True)
class SettingsPrevios:
    """Estado del archivo antes de tocarlo: ``contenido=None`` si no existía."""

    ruta: pathlib.Path
    contenido: bytes | None


def _ruta_de_settings(exe: pathlib.Path) -> pathlib.Path:
    return exe.parent / NOMBRE_DE_SETTINGS


def _leer_si_es_archivo_real(ruta: pathlib.Path) -> bytes | None:
    """Bytes del archivo, ``None`` si no existe. Un enlace o un no-archivo fallan cerrado."""
    try:
        tipo, identidad = link_kind_and_identity_or_raise_with_retry(ruta)
    except OSError as exc:
        raise PandoraSettingsError(f"No se pudo inspeccionar '{ruta}': {exc}") from exc
    if tipo is not None:
        raise PandoraSettingsError(f"'{ruta}' es un enlace ({tipo}); Sky-Claw no escribe a través de él.")
    if identidad is None:
        return None
    if not stat.S_ISREG(identidad.st_mode):
        raise PandoraSettingsError(f"'{ruta}' existe pero no es un archivo regular.")
    try:
        return ruta.read_bytes()
    except OSError as exc:
        raise PandoraSettingsError(f"No se pudo leer '{ruta}': {exc}") from exc


def _parsear(ruta: pathlib.Path, crudo: bytes) -> dict[str, Any]:
    """Documento con ``games.SkyrimSE`` como objeto; cualquier otra forma falla cerrado."""
    try:
        documento = json.loads(crudo.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PandoraSettingsError(f"'{ruta}' no es JSON UTF-8 válido; no se modifica: {exc}") from exc
    if not isinstance(documento, dict):
        raise PandoraSettingsError(f"'{ruta}' no es un objeto JSON; no se modifica.")
    juegos = documento.get("games", {})
    if not isinstance(juegos, dict) or not isinstance(juegos.get(CLAVE_DEL_JUEGO, {}), dict):
        raise PandoraSettingsError(f"'{ruta}' tiene 'games' con una forma desconocida; no se modifica.")
    return documento


def _escribir_atomico(destino: pathlib.Path, contenido: bytes) -> None:
    """Temporal en el MISMO directorio + fsync + ``os.replace`` (nunca trunca el destino)."""
    descriptor, temporal = tempfile.mkstemp(prefix=f".{destino.name}.", suffix=".skyclaw-tmp", dir=destino.parent)
    try:
        with os.fdopen(descriptor, "wb") as archivo:
            archivo.write(contenido)
            archivo.flush()
            os.fsync(archivo.fileno())
        os.replace(temporal, destino)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporal)
        raise


def fijar_rutas_de_pandora(exe: pathlib.Path, *, datos: pathlib.Path, salida: pathlib.Path) -> SettingsPrevios:
    """Fija ``gameDataPath``/``outputPath`` del juego preservando todo lo demás.

    Devuelve el estado previo para :func:`restaurar_settings`.

    Raises:
        PandoraSettingsError: la carpeta del exe no existe, o el archivo es un enlace,
            no es un archivo regular, no es JSON UTF-8 o tiene una forma desconocida.
    """
    if not exe.parent.is_dir():
        raise PandoraSettingsError(f"La carpeta del ejecutable de Pandora no existe: '{exe.parent}'.")
    ruta = _ruta_de_settings(exe)
    crudo = _leer_si_es_archivo_real(ruta)
    documento: dict[str, Any] = {} if crudo is None else _parsear(ruta, crudo)
    juegos = documento.setdefault("games", {})
    juego = dict(juegos.get(CLAVE_DEL_JUEGO, {}))
    juego[_CLAVE_DATOS] = str(datos)
    juego[_CLAVE_SALIDA] = str(salida)
    juegos[CLAVE_DEL_JUEGO] = juego
    try:
        _escribir_atomico(ruta, json.dumps(documento, indent=2, ensure_ascii=False).encode("utf-8"))
    except OSError as exc:
        raise PandoraSettingsError(f"No se pudo escribir '{ruta}': {exc}") from exc
    return SettingsPrevios(ruta=ruta, contenido=crudo)


def salida_que_usara_pandora(exe: pathlib.Path) -> pathlib.Path | None:
    """``outputPath`` del juego tal como está ahora, o ``None`` si no se puede afirmar."""
    ruta = _ruta_de_settings(exe)
    try:
        crudo = _leer_si_es_archivo_real(ruta)
        if crudo is None:
            return None
        valor = _parsear(ruta, crudo).get("games", {}).get(CLAVE_DEL_JUEGO, {}).get(_CLAVE_SALIDA)
    except PandoraSettingsError:
        return None
    return pathlib.Path(valor) if isinstance(valor, str) and valor else None


def misma_ruta(a: pathlib.Path, b: pathlib.Path) -> bool:
    """Igualdad de rutas de Windows: sin distinguir mayúsculas ni separadores."""
    return os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(os.path.normpath(str(b)))


def restaurar_settings(previos: SettingsPrevios) -> None:
    """Devuelve el archivo a sus bytes previos, o lo borra si no existía.

    Síncrono a propósito: se llama desde un ``finally`` que también corre ante una
    cancelación, donde un ``await`` podría interrumpirse antes de restaurar.
    ``os.replace``/``unlink`` sobre un enlace reemplazan o borran el enlace, nunca
    su destino.

    Raises:
        OSError: no se pudo restaurar; el caller lo informa sin enmascarar su resultado.
    """
    if previos.contenido is None:
        previos.ruta.unlink(missing_ok=True)
        return
    _escribir_atomico(previos.ruta, previos.contenido)
