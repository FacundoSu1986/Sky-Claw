"""Superficie de operador de BodySlide: ``--mode bodyslide-recovery`` (PR 2c-2b).

Las dos salidas MANUALES del journal de BodySlide —liberar la cuarentena del recurso
(2c-1) y registrar la terminalidad de un ``LANZADO`` (2c-2b, opción (a) del brief
§13.6)— no tenían llamador: un HOLD solo se resolvía editando archivos de estado a mano.
El propietario eligió (2026-11-25) darles una superficie CLI hermana de
``--mode vfs-quarantine``.

La tercera salida, ``restore-original`` (propietario, 2026-12-24), es la del journal que el
reconciliador no cierra nunca: alguien cambió la config después de la corrida. Guarda una copia
de lo actual y autoriza volver a los originales.

Propiedad: *el operador ve lo mismo que el reconciliador y solo cambia algo con evidencia
escrita*. ``status`` no escribe y dice qué cierra cada journal, también el de una publicación del mod de salida
que quedó a medias: esa no tiene acción propia, la resuelve el arranque. Las acciones que escriben exigen
evidencia, quedan en el log como CRITICAL y fallan cerradas, sin tocar el estado, ante
cualquier prueba que falte. Ninguna restaura la config: eso lo hace el reconciliador en
el próximo arranque, con sus propias pruebas.

La CLI corre con Sky-Claw cerrado: este módulo no construye ``AppContext`` (lo ancla
``tests/test_bodyslide_operador.py``). Arrancar el daemon tomaría el recurso que el
operador está liberando.

La ventana ofrece un solo botón, en «Forjar Cuerpos», que cierra los dos casos: la config que cambió y la corrida que
se cortó con BodySlide en marcha. Usa la misma ``autorizar_restauracion`` que la CLI, pero dentro del lock del recurso y
restaurando en el acto (``rollback_reconciler.restaurar_config_de_bodyslide_por_operador``). Para la corrida cortada no
pide evidencia: *la terminalidad la comprueba Sky-Claw, y si no puede, no hay botón* (propietario, 2026-12-27). Ancla:
``tests/test_bodyslide_boton_destrabar.py``.
"""

from __future__ import annotations

import dataclasses
import enum
import logging
import pathlib
from collections.abc import Iterable
from typing import Final

from sky_claw.local.tools import bodyslide_journal as bj
from sky_claw.local.tools.bodyslide_procesos import (
    CensoIlegibleError,
    describir,
    procesos_de_bodyslide,
    workers_de_sky_claw,
)
from sky_claw.local.tools.bodyslide_publicacion import (
    diagnosticar_publicacion,
    leer_publicacion,
    listar_publicaciones,
)

logger = logging.getLogger(__name__)


class AccionDelOperador(enum.StrEnum):
    """Acciones de ``--bodyslide-recovery-action``. Congeladas por igualdad en el test."""

    STATUS = "status"
    RELEASE_QUARANTINE = "release-quarantine"
    CONFIRM_TERMINAL = "confirm-terminal"
    RESTORE_ORIGINAL = "restore-original"


#: Los ``choices`` del parser salen de acá: una sola lista para la CLI y el módulo.
ACCIONES_DEL_OPERADOR: Final[tuple[str, ...]] = tuple(accion.value for accion in AccionDelOperador)

#: Estado que se muestra para un journal que no se pudo leer o validar.
ESTADO_CORRUPTO: Final[str] = "CORRUPTO"

#: Lo que dice la ventana cuando el botón puede funcionar: acá no hace falta cerrar Sky-Claw ni la terminal.
_CON_BOTON: Final[str] = (
    "La configuración de BodySlide cambió después de una construcción que se cortó, y Sky-Claw no la pisa sin tu "
    f"permiso. Para volver a construir, tocá «{bj.TEXTO_DEL_BOTON_DE_RESTAURAR}»."
)
#: Lo mismo para la corrida que se cortó con BodySlide en marcha.
_CON_BOTON_CORTADA: Final[str] = (
    "La última construcción de BodySlide se cortó antes de terminar y dejó su configuración a medio cambiar. BodySlide "
    f"ya está cerrado. Para volver a construir, tocá «{bj.TEXTO_DEL_BOTON_DE_RESTAURAR}»."
)


class AccionDelOperadorRechazadaError(Exception):
    """Falta una prueba: no se cambió nada. El mensaje es para el operador, no un traceback."""


class AccionDelOperadorSinConfirmarError(Exception):
    """La acción pudo quedar hecha y no se pudo comprobar. No es un rechazo: no promete que nada cambió."""


def _sin_confirmar(exc: bj.TransicionSinConfirmarError) -> AccionDelOperadorSinConfirmarError:
    return AccionDelOperadorSinConfirmarError(
        f"{exc}. La acción pudo quedar hecha: antes de repetirla, mirá el estado con "
        f"--bodyslide-recovery-action {AccionDelOperador.STATUS.value}"
    )


@dataclasses.dataclass(frozen=True, slots=True)
class JournalVisto:
    """Un journal tal como lo ve el operador."""

    archivo: str
    estado: str
    run_id: str | None
    de_esta_instalacion: bool
    #: Qué lo cierra, en palabras del usuario. Vacío para un journal de otra instalación.
    que_hacer: str = ""


@dataclasses.dataclass(frozen=True, slots=True)
class PublicacionVista:
    """Una publicación del mod de salida que quedó a medias."""

    archivo: str
    estado: str
    run_id: str | None
    #: La carpeta de mods de esa publicación: el arranque la resuelve solo con el MO2 que la usa.
    mods_dir: str | None
    que_hacer: str


@dataclasses.dataclass(frozen=True, slots=True)
class EstadoParaLaVentana:
    """Lo que BodySlide dejó pendiente, para el panel de «Forjar Cuerpos». Vacío: no hay nada que decir."""

    mensajes: tuple[str, ...] = ()
    #: ``True`` solo si el botón puede funcionar ahora; con ``False``, el mensaje dice qué hacer.
    restaurable: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class InformeDelOperador:
    """Lo que el operador lee después de una acción."""

    accion: AccionDelOperador
    cuarentena_activa: bool
    journals: tuple[JournalVisto, ...]
    cambio: bool
    detalle: str
    publicaciones: tuple[PublicacionVista, ...] = ()


def _instancia_de(exe_dir: pathlib.Path | None) -> str | None:
    if exe_dir is None:
        return None
    try:
        return bj.identidad_de_instancia(exe_dir)
    except (OSError, bj.JournalError):
        return None


def _journals_vistos(
    almacen: bj.AlmacenDeJournal, exe_dir: pathlib.Path | None, exe: pathlib.Path | None
) -> tuple[JournalVisto, ...]:
    instancia = _instancia_de(exe_dir)
    vistos = []
    for ruta in almacen.listar():
        propio = instancia is not None and ruta.name == f"{instancia}.json"
        que_hacer = ""
        if propio and exe_dir is not None:
            maquina = bj.identidad_de_maquina()
            que_hacer = bj.diagnosticar_pendiente(
                ruta, almacen=almacen, maquina=maquina, exe_dir=exe_dir, exe=exe
            ).que_hacer
        try:
            documento = almacen.leer(ruta)
        except (bj.JournalCorruptoError, OSError):
            vistos.append(JournalVisto(ruta.name, ESTADO_CORRUPTO, None, propio, que_hacer))
            continue
        vistos.append(JournalVisto(ruta.name, documento.estado.value, documento.run_id, propio, que_hacer))
    return tuple(vistos)


def _publicaciones_vistas(
    almacen: bj.AlmacenDeJournal, mods_dir: pathlib.Path | None = None
) -> tuple[PublicacionVista, ...]:
    vistas = []
    for ruta in listar_publicaciones(almacen):
        que_hacer = diagnosticar_publicacion(
            ruta, almacen=almacen, maquina=bj.identidad_de_maquina(), mods_dir=mods_dir
        ).que_hacer
        try:
            documento = leer_publicacion(almacen, ruta)
        except (bj.JournalCorruptoError, OSError):
            vistas.append(PublicacionVista(ruta.name, ESTADO_CORRUPTO, None, None, que_hacer))
            continue
        vistas.append(
            PublicacionVista(ruta.name, documento.estado.value, documento.run_id, documento.mods_dir, que_hacer)
        )
    return tuple(vistas)


def _boton_de_la_ventana(
    visto: JournalVisto, *, almacen: bj.AlmacenDeJournal, exe_dir: pathlib.Path, exe: pathlib.Path | None
) -> tuple[bool, str]:
    """Si el clic puede funcionar ahora y qué se le dice al usuario. Mira lo mismo que después exige la acción."""
    disponible = bj.restauracion_disponible(
        almacen.directorio / visto.archivo,
        almacen=almacen,
        identidad_actual=bj.identidad_actual(exe_dir),
        exe_dir=exe_dir,
    )
    if not disponible:
        return False, f"Para volver a construir: {visto.que_hacer}"
    cortada = visto.estado == bj.EstadoDelJournal.LANZADO.value
    try:
        cerrar = _que_cerrar(_programa(exe_dir, exe), con_workers=cortada)
    except CensoIlegibleError as exc:
        return False, f"No se pudo comprobar qué hay abierto ({exc}). Para volver a construir: {visto.que_hacer}"
    if cerrar is not None:
        return False, f"Para volver a construir, {cerrar} y volvé a entrar a «Forjar Cuerpos»."
    return True, _CON_BOTON_CORTADA if cortada else _CON_BOTON


def estado_para_la_ventana(
    almacen: bj.AlmacenDeJournal, *, exe: pathlib.Path | None, mods_dir: pathlib.Path | None
) -> EstadoParaLaVentana:
    """Lo mismo que ``status``, en lo que frena a ESTA ventana: su BodySlide y las publicaciones a medias. No escribe.

    No sabe si hay una corrida en curso, que también tiene su journal abierto: eso lo mira el llamador
    (``AppContext.estado_de_bodyslide``). Bloqueante: llamar en un hilo.
    """
    exe_dir = None if exe is None else exe.parent
    mensajes: list[str] = []
    restaurable = False
    for visto in _journals_vistos(almacen, exe_dir, exe):
        if not visto.de_esta_instalacion or exe_dir is None:
            continue
        restaurable, mensaje = _boton_de_la_ventana(visto, almacen=almacen, exe_dir=exe_dir, exe=exe)
        mensajes.append(mensaje)
    mensajes += [f"Para volver a construir: {vista.que_hacer}" for vista in _publicaciones_vistas(almacen, mods_dir)]
    return EstadoParaLaVentana(tuple(mensajes), restaurable)


def avisos_de_publicaciones_recuperadas(informes: Iterable[bj.InformeDeRecuperacion]) -> tuple[str, ...]:
    """Qué decirle al usuario de lo que el arranque resolvió solo. El resto de los veredictos no movió nada suyo."""
    return tuple(
        f"Una construcción de BodySlide se había cortado mientras se guardaba en su mod. Al abrirse, Sky-Claw dejó el "
        f"mod como estaba antes, sin borrar nada tuyo. Detalle: {informe.detalle}."
        for informe in informes
        if informe.veredicto is bj.Veredicto.RESTAURADO
    )


def avisos_de_recuperacion_salteada(almacen: bj.AlmacenDeJournal, omitida_por_lock: bool) -> tuple[str, ...]:
    """Qué decirle al usuario si el arranque no pudo revisar lo pendiente porque BodySlide figura en uso.

    Con el candado tomado el panel calla (una corrida en curso no es una traba) y la recuperación no se repite hasta el
    próximo arranque: sin esto, nadie se entera. Puede tocar el disco: llamar en un hilo.
    """
    if not omitida_por_lock or not (almacen.listar() or listar_publicaciones(almacen)):
        return ()
    return (
        "Hay una construcción de BodySlide sin cerrar y Sky-Claw no pudo revisarla, porque BodySlide figura en uso. Si "
        "tenés otro Sky-Claw abierto, esperá a que termine y cerralo. Si no, esperá 10 minutos. Después volvé a abrir "
        "Sky-Claw: al arrancar la revisa solo.",
    )


def _exigir_evidencia(evidencia: str | None) -> str:
    if evidencia is None or not evidencia.strip():
        raise AccionDelOperadorRechazadaError(
            "esta acción exige evidencia escrita del operador (--bodyslide-evidence): qué verificaste"
        )
    return evidencia.strip()


def _exigir_instalacion(exe_dir: pathlib.Path | None) -> tuple[pathlib.Path, bj.IdentidadDeEjecucion]:
    """La carpeta de BodySlide y su identidad: sin ellas no se sabe a qué journal se refiere el operador."""
    if exe_dir is None:
        raise AccionDelOperadorRechazadaError(
            "no hay carpeta de BodySlide configurada (bodyslide_exe): sin ella no se puede probar la instalación"
        )
    identidad = bj.identidad_actual(exe_dir)
    if identidad is None:
        raise AccionDelOperadorRechazadaError(
            "no se pudo establecer la identidad de la máquina o de la instalación de BodySlide "
            "(con SKYCLAW_ISOLATED=1 la declara SKYCLAW_ISOLATED_MACHINE_ID): sin ella no se registra nada"
        )
    return exe_dir, identidad


def _programa(exe_dir: pathlib.Path, exe: pathlib.Path | None) -> pathlib.Path:
    """El BodySlide que se busca abierto, además de los que se reconocen por el nombre."""
    return exe if exe is not None else exe_dir / "BodySlide.exe"


def _que_cerrar(exe: pathlib.Path, *, con_workers: bool) -> str | None:
    """Qué tiene que cerrar el usuario, en una frase que sigue con «y …», o ``None`` si no queda nada. Bloqueante.

    ``con_workers`` es para la corrida cortada. El orden es la prueba: sin workers (y con el dueño del journal muerto,
    que se exige antes) ya nadie puede lanzar, y recién entonces no ver un BodySlide quiere decir que terminó.

    Raises:
        CensoIlegibleError: no se pudo mirar.
    """
    return (_worker_a_cerrar() if con_workers else None) or _bodyslide_a_cerrar(exe)


def _worker_a_cerrar() -> str | None:
    workers = workers_de_sky_claw()
    if not workers:
        return None
    return (
        f"esperá a que termine la herramienta que Sky-Claw abrió dentro de MO2, {describir(workers)}, o cerrá MO2 si no "
        "termina,"
    )


def _bodyslide_a_cerrar(exe: pathlib.Path) -> str | None:
    abiertos = procesos_de_bodyslide(exe)
    return f"cerrá {describir(abiertos)}" if abiertos else None


def _exigir_todo_cerrado(exe: pathlib.Path, *, con_workers: bool = True) -> None:
    """Rechaza si algo sigue abierto o si no se pudo mirar.

    BodySlide reescribe su config al cerrarse: con uno abierto, la copia no sería lo último del usuario.
    """
    try:
        cerrar = _que_cerrar(exe, con_workers=con_workers)
    except CensoIlegibleError as exc:
        raise AccionDelOperadorRechazadaError(f"no se pudo comprobar que BodySlide esté cerrado ({exc})") from exc
    if cerrar is not None:
        raise AccionDelOperadorRechazadaError(f"{cerrar} y volvé a intentar")


def _exigir_nada_a_la_vista(exe: pathlib.Path) -> None:
    """Lo que ``confirm-terminal`` no puede contradecir: lo que se VE vivo. Donde no se puede mirar vale la evidencia.

    Es la salida para cuando Sky-Claw no puede comprobarlo solo: rechazarla ahí dejaría al journal sin ninguna.
    """
    for mirar in (_worker_a_cerrar, lambda: _bodyslide_a_cerrar(exe)):
        try:
            cerrar = mirar()
        except CensoIlegibleError as exc:
            logger.warning("BodySlide: %s; vale lo que verificó el operador", exc)
            continue
        if cerrar is not None:
            raise AccionDelOperadorRechazadaError(f"{cerrar} y volvé a intentar")


def _confirmar_terminal(
    almacen: bj.AlmacenDeJournal, exe_dir: pathlib.Path | None, exe: pathlib.Path | None, evidencia: str
) -> str:
    exe_dir, identidad = _exigir_instalacion(exe_dir)
    programa = _programa(exe_dir, exe)
    ruta = almacen.ruta_de(identidad.instancia)
    try:
        documento = bj.registrar_terminalidad_por_operador(
            ruta,
            almacen=almacen,
            identidad_actual=identidad,
            exe_dir=exe_dir,
            evidencia=evidencia,
            exigir_terminada=lambda: _exigir_nada_a_la_vista(programa),
        )
    except FileNotFoundError as exc:
        raise AccionDelOperadorRechazadaError("no hay journal de esta instalación de BodySlide") from exc
    except bj.JournalCorruptoError as exc:
        raise AccionDelOperadorRechazadaError(f"el journal no es válido (corrupto): {exc}") from exc
    except bj.TransicionSinConfirmarError as exc:
        raise _sin_confirmar(exc) from exc
    except (bj.JournalError, OSError, ValueError) as exc:
        raise AccionDelOperadorRechazadaError(str(exc)) from exc
    return (
        f"Corrida {documento.run_id}: LANZADO → TERMINAL. La config se restaura en el próximo arranque de "
        "Sky-Claw, si los archivos siguen siendo los que dejó la corrida."
    )


def autorizar_restauracion(
    almacen: bj.AlmacenDeJournal,
    *,
    exe_dir: pathlib.Path | None,
    exe: pathlib.Path | None,
    evidencia: str | None,
    desde_lanzado: bool = False,
) -> bj.RestauracionAutorizada:
    """La autorización de ``restore-original``, una sola para la CLI y la ventana. No restaura.

    ``desde_lanzado`` la pide solo la ventana: cierra también una corrida cortada, si se comprueba que no queda nada
    vivo. En la terminal eso son dos comandos, con lo que el operador verificó escrito.

    Raises:
        AccionDelOperadorRechazadaError: falta una prueba; no se cambió nada.
        AccionDelOperadorSinConfirmarError: el journal pudo cambiar y no se pudo releer.
    """
    evidencia = _exigir_evidencia(evidencia)
    exe_dir, identidad = _exigir_instalacion(exe_dir)
    programa = _programa(exe_dir, exe)
    _exigir_todo_cerrado(programa, con_workers=False)
    ruta = almacen.ruta_de(identidad.instancia)
    try:
        return bj.autorizar_restauracion_por_operador(
            ruta,
            almacen=almacen,
            identidad_actual=identidad,
            exe_dir=exe_dir,
            evidencia=evidencia,
            exigir_terminada=(lambda: _exigir_todo_cerrado(programa)) if desde_lanzado else None,
        )
    except FileNotFoundError as exc:
        raise AccionDelOperadorRechazadaError("no hay journal de esta instalación de BodySlide") from exc
    except bj.JournalCorruptoError as exc:
        raise AccionDelOperadorRechazadaError(f"el journal no es válido (corrupto): {exc}") from exc
    except bj.TransicionSinConfirmarError as exc:
        raise _sin_confirmar(exc) from exc
    except (bj.ModificacionConcurrenteError, bj.RestauracionNoAutorizableError) as exc:
        # La salida la da el mismo diagnóstico que ve el usuario en ``status`` y al construir.
        pendiente = bj.diagnosticar_pendiente(
            ruta, almacen=almacen, maquina=identidad.maquina, exe_dir=exe_dir, exe=exe
        )
        raise AccionDelOperadorRechazadaError(f"{exc}. Para seguir: {pendiente.que_hacer}") from exc
    except (bj.JournalError, OSError, ValueError) as exc:
        raise AccionDelOperadorRechazadaError(str(exc)) from exc


def _restaurar_original(
    almacen: bj.AlmacenDeJournal, exe_dir: pathlib.Path | None, exe: pathlib.Path | None, evidencia: str
) -> tuple[bool, str]:
    autorizada = autorizar_restauracion(almacen, exe_dir=exe_dir, exe=exe, evidencia=evidencia)
    if not autorizada.cambio:
        return False, (
            f"Corrida {autorizada.run_id}: nadie cambió la configuración de BodySlide después de construir; no hace "
            "falta. Para terminar, abrí Sky-Claw: al arrancar la restaura sola."
        )
    copia = f"Copia de la actual: {autorizada.copia}. " if autorizada.copia is not None else ""
    return True, (
        f"Corrida {autorizada.run_id}: cambió {', '.join(autorizada.ajenos)}. {copia}Ahora abrí Sky-Claw antes que "
        "BodySlide: al arrancar repone la configuración que tenías antes de construir."
    )


def ejecutar_accion_del_operador(
    accion: AccionDelOperador,
    *,
    almacen: bj.AlmacenDeJournal,
    exe_dir: pathlib.Path | None,
    evidencia: str | None,
    exe: pathlib.Path | None = None,
) -> InformeDelOperador:
    """Ejecuta una acción del operador y devuelve lo que quedó.

    ``exe`` sirve para reconocer un BodySlide abierto con otro nombre de archivo y para que los comandos que se
    muestran apunten a esta instalación.

    Raises:
        AccionDelOperadorRechazadaError: falta una prueba; no se cambió nada.
        AccionDelOperadorSinConfirmarError: el journal pudo cambiar y no se pudo releer.
    """
    cambio = False
    detalle = ""
    if accion is AccionDelOperador.RELEASE_QUARANTINE:
        texto = _exigir_evidencia(evidencia)
        cambio = bj.liberar_cuarentena(almacen, evidencia=texto)
        detalle = (
            "Cuarentena de bodyslide-meshes liberada."
            if cambio
            else "El recurso bodyslide-meshes no estaba en cuarentena; no se cambió nada."
        )
    elif accion is AccionDelOperador.CONFIRM_TERMINAL:
        detalle = _confirmar_terminal(almacen, exe_dir, exe, _exigir_evidencia(evidencia))
        cambio = True
    elif accion is AccionDelOperador.RESTORE_ORIGINAL:
        cambio, detalle = _restaurar_original(almacen, exe_dir, exe, _exigir_evidencia(evidencia))
    return InformeDelOperador(
        accion=accion,
        cuarentena_activa=bj.cuarentena_activa(almacen),
        journals=_journals_vistos(almacen, exe_dir, exe),
        cambio=cambio,
        detalle=detalle,
        publicaciones=_publicaciones_vistas(almacen),
    )


__all__ = [
    "ACCIONES_DEL_OPERADOR",
    "ESTADO_CORRUPTO",
    "AccionDelOperador",
    "AccionDelOperadorRechazadaError",
    "AccionDelOperadorSinConfirmarError",
    "EstadoParaLaVentana",
    "InformeDelOperador",
    "JournalVisto",
    "PublicacionVista",
    "autorizar_restauracion",
    "avisos_de_publicaciones_recuperadas",
    "avisos_de_recuperacion_salteada",
    "ejecutar_accion_del_operador",
    "estado_para_la_ventana",
]
