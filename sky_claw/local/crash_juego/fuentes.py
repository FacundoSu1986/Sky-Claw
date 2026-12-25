"""Dónde están los crash logs, y si el que se encontró es de la última partida.

La propiedad: *si no se sabe cuál fue el último crash, no se contesta con otro*. Un log viejo culpa a un mod que quizás ya no está.
"""

from __future__ import annotations

import pathlib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Final

from sky_claw.aislamiento import perfil_aislado
from sky_claw.app.security.known_folders import resolver_known_folder
from sky_claw.local.crash_juego.correlacion import CarpetasDelPerfil
from sky_claw.local.crash_juego.lectura import (
    TOPE_DE_CRASH_LOGS,
    CrashLogEncontrado,
    LogInexistenteError,
    LogNoLeidoError,
    leer_skse_log,
    listar_crash_logs,
)
from sky_claw.local.crash_juego.modelos import CrashLog, MotivoInconcluso, SesionDeSkse

__all__ = ["buscar_crash_logs", "documentos_del_usuario", "por_que_no_vale", "ultima_sesion"]

#: La carpeta del juego en ``My Games`` depende de la tienda. Se miran todas: no hace falta saber cuál es.
_EDICIONES: Final = ("Skyrim Special Edition", "Skyrim Special Edition GOG", "Skyrim Special Edition EPIC")
#: Con MO2 cae en ``overwrite``.
_DE_NET_SCRIPT_FRAMEWORK: Final = ("NetScriptFramework", "Crash")

#: Lo que puede tardar un logger entre el crash y terminar de escribirlo.
_TOLERANCIA: Final = timedelta(minutes=5)
#: La fecha del log no trae fracciones: el crash fue en algún momento de ese segundo.
_UN_SEGUNDO: Final = timedelta(seconds=1)
_EPOCA: Final = datetime(1970, 1, 1, tzinfo=UTC)


def documentos_del_usuario() -> pathlib.Path | None:
    """``Documentos``, aunque la hayan movido. ``None`` si Windows no dice dónde está o si el perfil es aislado."""
    if perfil_aislado():
        return None
    carpeta = resolver_known_folder("Documents")
    return None if carpeta is None else pathlib.Path(carpeta)


def buscar_crash_logs(documentos: pathlib.Path, carpetas: CarpetasDelPerfil) -> tuple[CrashLogEncontrado, ...]:
    """Los de todos los loggers, del más nuevo al más viejo.

    Levanta ``LogNoLeidoError`` si no se pudo mirar una de las carpetas: el último podría estar ahí.
    """
    donde = [carpeta for skse in _carpetas_de_skse(documentos) for carpeta in (skse, skse / "Crashlogs")]
    donde += [raiz.joinpath(*_DE_NET_SCRIPT_FRAMEWORK) for raiz in (carpetas.overwrite, carpetas.juego / "Data")]
    encontrados = [encontrado for carpeta in donde for encontrado in listar_crash_logs(carpeta)]
    encontrados.sort(key=lambda encontrado: (encontrado.modificado_ns, encontrado.ruta.name), reverse=True)
    return tuple(encontrados[:TOPE_DE_CRASH_LOGS])


def ultima_sesion(documentos: pathlib.Path) -> tuple[SesionDeSkse | None, bool]:
    """La última vez que se sabe que SKSE arrancó, y si es seguro que fue la última.

    Que una edición no tenga ``skse64.log`` es normal. Si lo tiene y no se pudo leer, la última partida pudo ser esa. Las que sí
    se leyeron valen igual: si una ya es posterior al crash, alcanza.
    """
    sesiones = []
    es_seguro = True
    for skse in _carpetas_de_skse(documentos):
        try:
            sesiones.append(leer_skse_log(skse / "skse64.log"))
        except LogInexistenteError:
            continue
        except LogNoLeidoError:
            es_seguro = False
    return max(sesiones, key=lambda sesion: sesion.inicio, default=None), es_seguro and bool(sesiones)


def por_que_no_vale(crash: CrashLog, sesion: SesionDeSkse | None) -> tuple[MotivoInconcluso, str] | None:
    """Por qué el crash no es, o no se sabe si es, de la última partida. ``None`` si no hay nada en contra."""
    if crash.fecha is None:
        return MotivoInconcluso.FECHA_DUDOSA, "El log no dice cuándo fue el crash: no sé si es de tu última partida."
    try:
        guardado = _EPOCA + timedelta(microseconds=crash.modificado_ns // 1000)
        # Los loggers escriben la hora local, pero ninguno aclara cuál es.
        horas = (_en_hora_local(guardado), guardado.replace(tzinfo=None))
    except (OverflowError, OSError, ValueError):
        return MotivoInconcluso.FECHA_DUDOSA, "El archivo tiene una fecha imposible: no sé si es de tu última partida."
    # Cuánto antes o después de guardar el archivo fue el crash, según en qué hora esté la fecha del log.
    diferencias = [crash.fecha - hora for hora in horas if abs(crash.fecha - hora) <= _TOLERANCIA]
    if not diferencias:
        return MotivoInconcluso.FECHA_DUDOSA, (
            f"El log dice que el crash fue el {crash.fecha:%d/%m/%Y a las %H:%M}, pero el archivo es del "
            f"{horas[0]:%d/%m/%Y a las %H:%M}: no sé si es de tu última partida."
        )
    if sesion is not None and sesion.inicio >= guardado + max(diferencias) + _UN_SEGUNDO:
        return MotivoInconcluso.SESION_ANTERIOR, (
            f"El crash log es del {crash.fecha:%d/%m/%Y a las %H:%M}. Después abriste Skyrim otra vez, el "
            f"{_en_hora_local(sesion.inicio):%d/%m/%Y a las %H:%M}, así que no explica lo último que pasó."
        )
    return None


def _carpetas_de_skse(documentos: pathlib.Path) -> Iterator[pathlib.Path]:
    return (documentos / "My Games" / edicion / "SKSE" for edicion in _EDICIONES)


def _en_hora_local(momento: datetime) -> datetime:
    return momento.astimezone().replace(tzinfo=None)
