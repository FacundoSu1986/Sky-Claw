"""Abre una copia ya preparada con el mismo programa que la preparó.

Sky-Claw puede actualizarse sin invalidar las copias, porque le pide la apertura a aquel programa. Él hace la
comprobación completa y contesta en un archivo. El comando, el entorno y esa respuesta son un contrato entre
versiones.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

from sky_claw.local.frozen_runtime.state import write_json_atomic
from sky_claw.local.mo2 import wb315_inicio as inicio
from sky_claw.local.mo2 import wb315_sesion as sesion
from sky_claw.local.mo2.wb315_asistente import PREFIJO_PROGRAMA, PROGRAMA, recordar
from sky_claw.local.mo2.wb315_candidate_lab import digest
from sky_claw.local.mo2.wb315_taller import Avance, PasoError, Taller, ruta_escrita
from sky_claw.local.mo2.wrye_bash_contract import _path
from sky_claw.local.tools._process import _kill_tree_windows

_VERSION = 1
_TOPE = 65536
_PULSO = 0.5
#: El ejecutable se descomprime (hasta 44 segundos en el equipo de pruebas) y después recorre toda la copia.
_PLAZO = 900.0
_CIERRE = 15.0


class NoAbreError(PasoError):
    """``reconciliable`` dice si a la copia sólo le falta completar una activación ya confirmada."""

    def __init__(self, motivo: str, *, reconciliable: bool = False) -> None:
        super().__init__(motivo)
        self.reconciliable = reconciliable


@dataclass(frozen=True, slots=True)
class Respuesta:
    success: bool
    message: str = ""
    reconciliable: bool = False


def publicar(archivo: Path, respuesta: Respuesta) -> None:
    """Aparece entera o no aparece."""
    write_json_atomic(archivo, {"version": _VERSION, **asdict(respuesta)})


def _leer(archivo: Path) -> Respuesta | None:
    try:
        if archivo.stat().st_size > _TOPE:
            return None
        datos = json.loads(archivo.read_bytes())
    except (OSError, ValueError):
        return None
    if not isinstance(datos, dict) or datos.pop("version", None) != _VERSION:
        return None
    tipos = {"success": bool, "message": str, "reconciliable": bool}
    if {k: type(v) for k, v in datos.items()} != tipos:
        return None
    return Respuesta(**datos)


def exigir_programa(p: inicio.Preparada, trabajo: Path) -> None:
    """La copia puede venir de otra persona. Su comprobante no elige qué se ejecuta en esta PC."""
    if p.programa != Path(sys.executable).resolve():
        carpeta = p.programa.parent
        if p.programa.name != PROGRAMA or not carpeta.name.startswith(PREFIJO_PROGRAMA) or carpeta.parent != trabajo:
            raise PasoError(
                "Esta copia se preparó con otro Sky-Claw. Elegí la carpeta de trabajo que usaste esa vez o abrila con "
                f"ese programa: {p.programa}"
            )
    if not p.programa.is_file() or digest(p.programa) != p.huella:
        raise PasoError(
            "Falta el Sky-Claw que preparó esta copia o cambió. Si borraste la carpeta de trabajo, usá otra copia limpia."
        )


def terminar(proceso: subprocess.Popen[bytes]) -> None:
    """El ejecutable son dos procesos. En Windows se termina el árbol mientras esa relación existe."""
    if proceso.poll() is None:
        if sys.platform == "win32":
            _kill_tree_windows(proceso.pid)
        with contextlib.suppress(OSError):
            proceso.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proceso.wait(timeout=_CIERRE)


def _esperar(proceso: subprocess.Popen[bytes], archivo: Path, avance: Avance, texto: str) -> Respuesta:
    limite = time.monotonic() + _PLAZO
    while True:
        termino = proceso.poll() is not None  # antes de leer, para no perder lo que publicó al salir
        if (respuesta := _leer(archivo)) is not None:
            return respuesta
        if termino:
            raise NoAbreError("El Sky-Claw de la copia se cerró sin responder. Volvé a intentar.")
        if time.monotonic() > limite:
            raise PasoError("La copia tardó demasiado en responder. Esperá unos minutos y volvé a intentar.")
        avance(texto)
        avance.esperar(_PULSO)


def _lanzar(control: Path, nombre: str, pedido: inicio.Lanzamiento) -> subprocess.Popen[bytes]:
    registro = _path(control / "logs" / f"{nombre}-{uuid.uuid4().hex}.log")
    registro.parent.mkdir(exist_ok=True)
    return sesion.lanzar_desacoplado(
        pedido.comando, directorio=pedido.directorio, entorno=pedido.entorno, registro=registro
    )


def _pedir(
    accion: str, copia: str, trabajo: str, avance: Avance, texto: str, wait_pid: int | None = None
) -> subprocess.Popen[bytes]:
    avance(texto)
    p = inicio.preparada(str(ruta_escrita(copia)))
    if p is None:
        raise PasoError("Todavía no está preparada. Revisá la copia y elegí «Preparar la copia».")
    carpeta = Taller.ubicar(trabajo, fuera_de=p.raiz).raiz
    exigir_programa(p, carpeta)
    control = p.raiz / "WB315/control"
    archivo = _path(control / "temp" / f"asistente-{uuid.uuid4().hex}.json")
    proceso = _lanzar(control, "apertura", inicio.delegar(p, accion, archivo, wait_pid=wait_pid))
    try:
        respuesta = _esperar(proceso, archivo, avance, texto)
        if not respuesta.success:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proceso.wait(timeout=_CIERRE)
            raise NoAbreError(respuesta.message, reconciliable=respuesta.reconciliable)
    except BaseException:
        # El que completa una activación tiene reservado el orden de carga. Cortarlo dejaría la copia sin poder abrir.
        if accion == "panel":
            terminar(proceso)
        raise
    finally:
        with contextlib.suppress(OSError):
            archivo.unlink()
    recordar(p.raiz, carpeta)
    return proceso


def abrir_panel(copia: str, trabajo: str, avance: Avance) -> subprocess.Popen[bytes]:
    """El Panel de la copia queda abierto y espera a que se cierre este Sky-Claw para usar sus puertos."""
    return _pedir(
        "panel", copia, trabajo, avance, "Abriendo el Panel de la copia. Puede tardar unos minutos", os.getpid()
    )


def completar(copia: str, trabajo: str, avance: Avance) -> None:
    """Completa el registro de una activación que MO2 ya había confirmado. No activa ni restaura nada.

    Una vez pedido, termina solo. Cancelar, cerrar Sky-Claw o agotar la espera dejan de mirarlo, sin cortarlo.
    """
    proceso = _pedir("reconciliar", copia, trabajo, avance, "Completando la activación pendiente de la copia")
    with contextlib.suppress(subprocess.TimeoutExpired):
        proceso.wait(timeout=_CIERRE)


def abrir_mo2(copia: Path, perfil: str, auxiliar: Path) -> None:
    """La pide el Panel de la copia, que corre con el programa que la preparó. Repite la comprobación completa."""
    solicitud = inicio.Solicitud(str(copia), perfil, sys.executable, str(auxiliar))
    inicio.reponer_configuracion(solicitud)
    _lanzar(copia / "WB315/control", "mo2", inicio.abrir(solicitud, "mo2"))
