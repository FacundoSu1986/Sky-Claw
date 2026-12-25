"""Encontrar y leer los logs de un crash sin confiar en los archivos.

El log lo escribe otro proceso mientras el juego se muere, en una carpeta donde también escriben los mods. La propiedad de este módulo:
*un log se lee entero y sin que haya cambiado, o se dice por qué no*; una lectura a medias nunca pasa por completa.

Solo abre para leer, no sigue enlaces y no deja archivos abiertos. Es síncrono: desde el event loop se llama con
``asyncio.to_thread``. Qué carpetas mirar lo decide quien llama.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import re
import stat
from dataclasses import dataclass
from itertools import islice
from typing import Final

from sky_claw.app.security.links import link_kind_and_identity_or_raise, same_file_identity
from sky_claw.local.crash_juego.formatos import fecha_del_nombre, interpretar_crash, parece_crash_log
from sky_claw.local.crash_juego.modelos import LecturaDeCrash, MotivoInconcluso, SesionDeSkse, TextoDeLog
from sky_claw.local.crash_juego.skse_log import interpretar_skse_log

__all__ = [
    "CrashLogEncontrado",
    "LogNoLeidoError",
    "leer_crash_log",
    "leer_skse_log",
    "leer_texto_de_log",
    "listar_crash_logs",
]

#: Un crash log real pesa de cientos de KB a unos pocos MB.
TOPE_DE_BYTES: Final = 16 * 1024 * 1024
#: Aparte del tope de bytes: 16 MB de saltos de línea serían 16 millones de textos en memoria. Cuentan también los tramos de nulos.
TOPE_DE_LINEAS: Final = 250_000
TOPE_DE_LARGO_DE_LINEA: Final = 4_096
#: Cuántos crash logs se devuelven: alcanza para ver si el mismo crash se repite.
TOPE_DE_CRASH_LOGS: Final = 20
#: Cuántos archivos de la carpeta se miran, empezando por los más nuevos. ``SKSE`` tiene un log por DLL: son cientos, no miles.
TOPE_DE_ARCHIVOS: Final = 2_000
#: Cuánto se lee de un archivo solo para saber si es un crash log.
_BYTES_DE_CABECERA: Final = 64 * 1024

_EXTENSIONES: Final = (".log", ".txt")
_SEPARADORES: Final = re.compile(rb"\n|\0+")


class LogNoLeidoError(Exception):
    """No hay lectura posible. ``detalle`` es para el usuario y no nombra la carpeta, que lleva su usuario de Windows."""

    def __init__(self, motivo: MotivoInconcluso, detalle: str) -> None:
        super().__init__(detalle)
        self.motivo = motivo
        self.detalle = detalle


class LogInexistenteError(LogNoLeidoError):
    """No está, que no es lo mismo que no poder leerlo."""


@dataclass(frozen=True, slots=True)
class CrashLogEncontrado:
    ruta: pathlib.Path
    modificado_ns: int


def listar_crash_logs(carpeta: pathlib.Path) -> tuple[CrashLogEncontrado, ...]:
    """Los crash logs de *carpeta*, del más nuevo al más viejo. Vacío si la carpeta no existe.

    Alcanza con que el nombre **o** la cabecera sean de un crash log. Un archivo vacío o ilegible con nombre de crash también entra:
    saltearlo haría pasar por «el último crash» a uno anterior.
    """
    try:
        tipo, info = link_kind_and_identity_or_raise(carpeta)
        if info is None:
            return ()
        if tipo is not None:
            raise LogNoLeidoError(MotivoInconcluso.ILEGIBLE, "La carpeta de crash logs es un enlace y no la sigo.")
        candidatos = []
        with os.scandir(carpeta) as entradas:
            for entrada in entradas:
                if entrada.name.lower().endswith(_EXTENSIONES):
                    datos = entrada.stat(follow_symlinks=False)
                    if stat.S_ISREG(datos.st_mode):
                        candidatos.append(CrashLogEncontrado(carpeta / entrada.name, datos.st_mtime_ns))
    except OSError as error:
        raise LogNoLeidoError(
            MotivoInconcluso.ILEGIBLE, f"Windows no dejó abrir la carpeta de crash logs ({type(error).__name__})."
        ) from None

    candidatos.sort(key=lambda candidato: (candidato.modificado_ns, candidato.ruta.name), reverse=True)
    encontrados: list[CrashLogEncontrado] = []
    for candidato in candidatos[:TOPE_DE_ARCHIVOS]:
        if fecha_del_nombre(candidato.ruta.name) is not None or _tiene_cabecera_de_crash(candidato.ruta):
            encontrados.append(candidato)
            if len(encontrados) == TOPE_DE_CRASH_LOGS:
                break
    return tuple(encontrados)


def leer_crash_log(ruta: pathlib.Path) -> LecturaDeCrash:
    """Lee e interpreta un crash log. No levanta: si no se puede, lo dice ``LecturaDeCrash.motivo``."""
    try:
        texto = leer_texto_de_log(ruta)
    except LogNoLeidoError as error:
        return LecturaDeCrash(crash=None, motivo=error.motivo, detalle=error.detalle)
    return interpretar_crash(texto)


def leer_skse_log(ruta: pathlib.Path) -> SesionDeSkse:
    """La última corrida que registró ``skse64.log``. Levanta ``LogNoLeidoError`` si no hay ninguna creíble."""
    datos, _ = _leer_log(ruta)
    # Las líneas van enteras: al recortar una se podría perder dónde arrancó la última corrida, y contestaría la anterior.
    sesion = interpretar_skse_log(_partir_en_lineas(datos))
    if sesion is None:
        raise LogNoLeidoError(
            MotivoInconcluso.FORMATO_DESCONOCIDO, "El log de SKSE no dice qué versión corrió ni cuándo arrancó."
        )
    return sesion


def leer_texto_de_log(ruta: pathlib.Path) -> TextoDeLog:
    """El log entero, partido en las mismas líneas que numera un editor."""
    datos, info = _leer_log(ruta)
    lineas = tuple(map(_hasta_el_tope, _partir_en_lineas(datos)))
    return TextoDeLog(
        nombre=ruta.name,
        huella=hashlib.sha256(datos).hexdigest(),
        modificado_ns=info.st_mtime_ns,
        lineas=lineas,
        recortado=any("\0" in linea for linea in lineas),
    )


def _leer_log(ruta: pathlib.Path) -> tuple[bytes, os.stat_result]:
    """Un archivo con algo adentro y que entra en los topes."""
    datos, info = _leer_bytes(ruta, TOPE_DE_BYTES + 1)
    # Antes de decir que está vacío: de lo que pasa el tope no se leyó nada.
    if len(datos) > TOPE_DE_BYTES or _pasa_el_tope_de_lineas(datos):
        raise LogNoLeidoError(
            MotivoInconcluso.DEMASIADO_GRANDE, "El archivo es demasiado grande para ser un log del juego."
        )
    if not datos.strip(b"\0 \t\r\n"):
        raise LogNoLeidoError(
            MotivoInconcluso.VACIO, "El archivo está vacío: el juego se cerró sin llegar a escribirlo."
        )
    return datos, info


def _tiene_cabecera_de_crash(ruta: pathlib.Path) -> bool:
    try:
        datos, _ = _leer_bytes(ruta, _BYTES_DE_CABECERA)
    except LogNoLeidoError:
        return False
    return parece_crash_log(_partir_en_lineas(datos))


def _pasa_el_tope_de_lineas(datos: bytes) -> bool:
    # Deja de contar al llegar: contar todos los de un archivo armado a propósito ya sería lento.
    return next(islice(_SEPARADORES.finditer(datos), TOPE_DE_LINEAS - 1, None), None) is not None


def _partir_en_lineas(datos: bytes) -> list[str]:
    # ``splitlines`` corta también en ``\x0b``, ``\x85`` o ``\u2028``: la línea citada no sería la que muestra el Bloc de notas.
    return [linea.removesuffix("\r") for linea in datos.decode("utf-8-sig", errors="replace").split("\n")]


def _hasta_el_tope(linea: str) -> str:
    """La línea, o lo que entra de ella: si queda texto afuera, termina en un nulo."""
    if len(linea) > TOPE_DE_LARGO_DE_LINEA:
        linea = linea[: TOPE_DE_LARGO_DE_LINEA - 1] + "\0"
    return linea


def _leer_bytes(ruta: pathlib.Path, tope: int) -> tuple[bytes, os.stat_result]:
    """Hasta *tope* bytes de un archivo común que no cambió mientras se leía."""
    try:
        tipo, info = link_kind_and_identity_or_raise(ruta)
        if info is None:
            raise LogInexistenteError(MotivoInconcluso.ILEGIBLE, "El archivo no existe.")
        if tipo is not None or not stat.S_ISREG(info.st_mode):
            raise LogNoLeidoError(MotivoInconcluso.ILEGIBLE, "No es un archivo común: es una carpeta o un enlace.")
        with open(ruta, "rb", opener=_abrir_sin_seguir_enlaces) as archivo:
            antes = os.fstat(archivo.fileno())
            if not same_file_identity(info, antes):
                raise LogNoLeidoError(MotivoInconcluso.ILEGIBLE, "Reemplazaron el archivo justo antes de abrirlo.")
            datos = archivo.read(tope)
            despues = os.fstat(archivo.fileno())
    except OSError as error:
        raise LogNoLeidoError(
            MotivoInconcluso.ILEGIBLE, f"Windows no dejó leer el archivo ({type(error).__name__})."
        ) from None
    if (antes.st_size, antes.st_mtime_ns) != (despues.st_size, despues.st_mtime_ns):
        raise LogNoLeidoError(
            MotivoInconcluso.EN_ESCRITURA, "El archivo cambió mientras se leía: esperá unos segundos y probá de nuevo."
        )
    return datos, despues


def _abrir_sin_seguir_enlaces(ruta: str, banderas: int) -> int:
    # En Windows no existen estas banderas: ahí la defensa es comparar la identidad antes y después de abrir.
    return os.open(ruta, banderas | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
