"""Por qué se cerró Skyrim: junta el crash log, la última partida de SKSE y el perfil de MO2 en una respuesta.

La GUI y el agente llaman a la misma función, así que contestan lo mismo. Mira el disco y es síncrona: desde el event loop se llama con
``asyncio.to_thread``.
"""

from __future__ import annotations

import logging
import pathlib
from collections.abc import Iterator, Sequence
from typing import Final

from sky_claw.local.crash_juego.correlacion import (
    CambiosDelPerfil,
    Capa,
    CarpetasDelPerfil,
    PerfilNoLeidoError,
    VistaDelPerfil,
)
from sky_claw.local.crash_juego.diagnostico import (
    Confianza,
    DatosDelCrash,
    DiagnosticoDeCrash,
    Evidencia,
    Fuente,
    OtroCrash,
)
from sky_claw.local.crash_juego.fuentes import buscar_crash_logs, por_que_no_vale, ultima_sesion
from sky_claw.local.crash_juego.lectura import LogNoLeidoError, leer_crash_log
from sky_claw.local.crash_juego.modelos import CrashLog, LecturaDeCrash, MotivoInconcluso
from sky_claw.local.crash_juego.reglas import falla, inconcluso, juzgar

__all__ = ["diagnosticar_crash"]

logger = logging.getLogger(__name__)

_LARGO_DE_ID: Final = 12
_TOPE_DE_OTROS: Final = 5
#: Cuántos se citan de una lista que puede tener cientos.
_TOPE_DE_NOMBRES: Final = 5
#: De los loggers que se leen, Trainwreck es el único que no lista los plugins.
_NO_ANOTA_LOS_PLUGINS: Final = (
    "Trainwreck no anota qué plugins cargó Skyrim: no sé de cuál era cada objeto ni si cambiaste alguno después"
)
_PUDO_SER_UN_PLUGIN: Final = "Trainwreck no anota los plugins, así que no puedo saber si fue uno de ellos."
_USA_CRASH_LOGGER: Final = (
    "Si se repite, usá Crash Logger SSE AE VR en lugar de Trainwreck: también anota los plugins, y puedo decirte más."
)
_CARPETAS: Final = {Capa.OVERWRITE: "la carpeta Overwrite de Mod Organizer 2", Capa.JUEGO: "la carpeta de Skyrim"}


def diagnosticar_crash(
    *, documentos: pathlib.Path | None, carpetas: CarpetasDelPerfil, crash_id: str | None = None
) -> DiagnosticoDeCrash:
    """El último crash, o el que se pida por el ``id`` que dio un diagnóstico anterior. No levanta y no escribe nada."""
    diagnostico = _diagnosticar(documentos, carpetas, crash_id)
    # Sin nombres de mods ni de archivos: el log de Sky-Claw se comparte para pedir ayuda.
    logger.info(
        "Diagnóstico de crash %s: confianza=%s causa=%s motivo=%s",
        diagnostico.crash.id if diagnostico.crash else "-",
        diagnostico.confianza,
        diagnostico.causa,
        diagnostico.motivo,
    )
    return diagnostico


def _diagnosticar(
    documentos: pathlib.Path | None, carpetas: CarpetasDelPerfil, crash_id: str | None
) -> DiagnosticoDeCrash:
    if documentos is None:
        return inconcluso(
            MotivoInconcluso.ILEGIBLE,
            "No pude ubicar tu carpeta Documentos, que es donde quedan los crash logs.",
        )
    try:
        lecturas = [leer_crash_log(encontrado.ruta) for encontrado in buscar_crash_logs(documentos, carpetas)]
    except LogNoLeidoError as error:
        return inconcluso(error.motivo, error.detalle)

    elegidas = lecturas if crash_id is None else [lectura for lectura in lecturas if _id(lectura) == crash_id]
    if not elegidas:
        nada = inconcluso(MotivoInconcluso.SIN_CRASH_LOG, "No encontré ningún crash log de Skyrim.")
        if crash_id is None:
            return nada
        return nada.con(success=False, message="No encontré ese crash: puede que borraran el log.")
    lectura = elegidas[0]
    otros = _otros(lectura, lecturas)
    if lectura.crash is None:
        motivo = lectura.motivo or MotivoInconcluso.FORMATO_DESCONOCIDO
        return inconcluso(motivo, lectura.detalle).con(otros_crashes=otros)
    diagnostico = _explicar(lectura.crash, lectura, documentos, carpetas)
    return diagnostico.con(crash=_datos(lectura.crash, lecturas), otros_crashes=otros)


def _explicar(
    crash: CrashLog, lectura: LecturaDeCrash, documentos: pathlib.Path, carpetas: CarpetasDelPerfil
) -> DiagnosticoDeCrash:
    """Primero, si el log vale para lo que pasó recién. Recién después, a quién señala."""
    if lectura.motivo is not None:
        return inconcluso(lectura.motivo, lectura.detalle, [falla(crash)])
    sesion, es_seguro = ultima_sesion(documentos)
    if (problema := por_que_no_vale(crash, sesion)) is not None:
        return inconcluso(*problema, [falla(crash)])
    try:
        vista = VistaDelPerfil(carpetas)
        if faltan := vista.dlls_sin_anotar(crash):
            return inconcluso(
                MotivoInconcluso.TRUNCADO,
                f"Al log le falta el final: no llegó a anotar todo lo que Skyrim tenía cargado ({_nombrar(faltan)}).",
                [falla(crash)],
            )
        cambios = vista.cambios_desde(crash)
    except PerfilNoLeidoError as error:
        return inconcluso(MotivoInconcluso.PERFIL_ILEGIBLE, str(error), [falla(crash)])
    if cambios.ya_no_estan or cambios.nuevos:
        return inconcluso(
            MotivoInconcluso.PERFIL_DISTINTO,
            "Lo que tenés activado ahora no es lo que el juego tenía cargado cuando se cerró.",
            [falla(crash), *_contar_cambios(cambios)],
        )
    diagnostico = juzgar(crash, vista)
    evidencia = list(diagnostico.evidencia)
    confianza = diagnostico.confianza
    if not es_seguro and confianza is Confianza.MEDIUM:
        # No hay con qué comprobar que sea de la última partida.
        confianza = Confianza.LOW
    if confianza is not Confianza.MEDIUM:
        evidencia += _lo_que_no_se_sabe(crash, vista)
    if crash.plugins is None:
        evidencia.append(Evidencia(fuente=Fuente.CRASH_LOG, texto=_NO_ANOTA_LOS_PLUGINS))
        if confianza is not Confianza.MEDIUM:
            diagnostico = diagnostico.con(
                resumen=f"{diagnostico.resumen} {_PUDO_SER_UN_PLUGIN}", guia=(*diagnostico.guia, _USA_CRASH_LOGGER)
            )
    elif not crash.plugins:
        texto = "Skyrim se cerró al arrancar, antes de cargar los plugins"
        evidencia.append(Evidencia(fuente=Fuente.CRASH_LOG, texto=texto))
    if not es_seguro:
        texto = "No pude leer cuándo abriste Skyrim por última vez"
        evidencia.append(Evidencia(fuente=Fuente.SKSE_LOG, texto=texto))
    return diagnostico.con(confianza=confianza, evidencia=tuple(evidencia))


def _lo_que_no_se_sabe(crash: CrashLog, vista: VistaDelPerfil) -> Iterator[Evidencia]:
    """Por qué el culpable podría ser otro. Se dice acá y no en cada regla, que se lo puede olvidar."""
    if crash.recortado:
        yield Evidencia(fuente=Fuente.CRASH_LOG, texto="Al log le falta una parte: puede haber otros sospechosos")
    ubicaciones = [vista.ubicar_archivo(ruta) for ruta in crash.rutas]
    ubicaciones += [vista.ubicar_script(script.nombre) for script in crash.scripts or ()]
    if apagados := dict.fromkeys(mod for ubicacion in ubicaciones if ubicacion for mod in ubicacion.apagados):
        # No prueba que el perfil cambió: el juego pudo leerlos de un ``.bsa``.
        texto = f"Usaba archivos que están en mods desactivados: {_nombrar(list(apagados))}"
        yield Evidencia(fuente=Fuente.PERFIL, texto=texto)
    if vista.sin_revisar:
        donde = _nombrar([proveedor.mod or _CARPETAS[proveedor.capa] for proveedor in vista.sin_revisar])
        yield Evidencia(fuente=Fuente.PERFIL, texto=f"No pude revisar por completo: {donde}")


def _contar_cambios(cambios: CambiosDelPerfil) -> list[Evidencia]:
    return [
        Evidencia(fuente=Fuente.PERFIL, texto=f"{que}: {_nombrar(nombres)}")
        for que, nombres in (("Ya no están", cambios.ya_no_estan), ("Son nuevos", cambios.nuevos))
        if nombres
    ]


def _nombrar(nombres: Sequence[str]) -> str:
    """Los primeros, y cuántos más hay."""
    mas = f" y {len(nombres) - _TOPE_DE_NOMBRES} más" if len(nombres) > _TOPE_DE_NOMBRES else ""
    return ", ".join(nombres[:_TOPE_DE_NOMBRES]) + mas


def _id(lectura: LecturaDeCrash) -> str | None:
    return None if lectura.crash is None else lectura.crash.huella[:_LARGO_DE_ID]


def _firma(crash: CrashLog) -> tuple[str, str] | None:
    """La misma función tiene otro offset en cada versión del juego: sin la versión no identifica nada."""
    donde = crash.excepcion.ubicacion
    return None if donde is None else (crash.version_del_juego, donde.lower())


def _datos(crash: CrashLog, lecturas: Sequence[LecturaDeCrash]) -> DatosDelCrash:
    firma = _firma(crash)
    iguales = sum(firma is not None and otra.crash is not None and _firma(otra.crash) == firma for otra in lecturas)
    return DatosDelCrash(
        id=crash.huella[:_LARGO_DE_ID],
        archivo=crash.nombre_de_archivo,
        fecha=crash.fecha,
        logger=crash.logger,
        version_del_juego=crash.version_del_juego,
        excepcion=crash.excepcion.nombre,
        donde=crash.excepcion.ubicacion,
        repeticiones=max(iguales, 1),
    )


def _otros(elegida: LecturaDeCrash, lecturas: Sequence[LecturaDeCrash]) -> tuple[OtroCrash, ...]:
    return tuple(
        OtroCrash(id=otra.crash.huella[:_LARGO_DE_ID], fecha=otra.crash.fecha, donde=otra.crash.excepcion.ubicacion)
        for otra in lecturas
        if otra.crash is not None and otra is not elegida
    )[:_TOPE_DE_OTROS]
