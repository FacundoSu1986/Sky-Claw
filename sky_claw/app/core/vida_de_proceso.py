"""Identidad y vida de un proceso dueño (PID + ``create_time``).

Fuente única de la pregunta «¿el dueño de esto sigue vivo?». La usan el lock de
instancia del broker VFS (``sky_claw.local.mo2.vfs_broker``) y el barrido de TX
``PENDING`` viejas del journal (``OperationJournal.sweep_stale_pending``). Dos
copias de la misma regla terminan desalineadas; por eso vive acá.
"""

from __future__ import annotations

import math
import os

import psutil


def identidad_del_proceso_actual() -> tuple[int, float | None]:
    """``(pid, create_time)`` del proceso actual.

    ``create_time`` es ``None`` si psutil no lo puede leer. Un dueño registrado
    sin ``create_time`` se trata siempre como vivo (ver
    :func:`proceso_dueno_sigue_vivo`), que es el lado conservador.
    """
    pid = os.getpid()
    try:
        return pid, psutil.Process(pid).create_time()
    except psutil.Error:
        return pid, None


def proceso_dueno_sigue_vivo(pid: int, create_time_esperado: object) -> bool:
    """¿El proceso ``pid`` sigue siendo el dueño original (mismo PID Y misma identidad)?

    Conservadora: ante la duda, el dueño está vivo. ``create_time_esperado`` es el ``create_time`` que el dueño
    registró; sin él (registro antiguo) no se puede probar que el PID cambió de dueño y se asume vivo.
    """
    # Sin atajo para el PID propio: el SO puede haberle dado a ESTE proceso el PID de un dueño que ya murió (reciclado), y
    # entonces el ``create_time`` registrado no coincide con el propio y el dueño original no está vivo. Con identidad
    # igual (o sin ella, en un registro antiguo) sigue siendo «vivo».
    # Liveness vía psutil + create_time, NO os.kill(pid, 0): en Windows os.kill
    # sobre un PID reciclado por un proceso protegido del SO lanza un SystemError
    # irrecuperable (OSError con excepción C sin traducir), y un PID simplemente
    # reusado se leería como "vivo" y el lock jamás se reclamaría (deadlock de
    # arranque tras un crash del broker). create_time da la identidad estable del
    # proceso, mismo patrón que vfs.MO2Controller._kill_process_tree (review #302).
    try:
        create_time: float = psutil.Process(pid).create_time()
    except psutil.NoSuchProcess:
        return False  # el dueño murió: PID libre
    except psutil.Error:
        return True  # no verificable (AccessDenied/…): conservador
    # Vivo salvo que el create_time registrado no coincida (PID reusado por otro
    # proceso ⇒ el dueño original ya murió). Un registro sin create_time (None)
    # no dispara la reclamación: se trata como vivo (conservador).
    if (
        isinstance(create_time_esperado, bool)
        or not isinstance(create_time_esperado, (int, float))
        or not 0 < create_time_esperado < math.inf
    ):
        return True
    return create_time == create_time_esperado
