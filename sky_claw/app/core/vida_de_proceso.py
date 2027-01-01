"""Identidad y vida de un proceso dueño (PID + ``create_time``).

Fuente única de la pregunta «¿el dueño de esto sigue vivo?». La usan el lock de
instancia del broker VFS (``sky_claw.local.mo2.vfs_broker``) y el barrido de TX
``PENDING`` viejas del journal (``OperationJournal.sweep_stale_pending``). Dos
copias de la misma regla terminan desalineadas; por eso vive acá.
"""

from __future__ import annotations

import ctypes
import math
import os
import sys

import psutil

if sys.platform == "win32":
    from ctypes import wintypes

    _SYNCHRONIZE = 0x00100000
    _WAIT_OBJECT_0 = 0

    # Instancia propia de ``WinDLL``: los prototipos no se comparten con otros módulos. Sin ``argtypes`` ctypes trunca
    # los handles de 64 bits.
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL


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


def proceso_ya_termino(pid: int) -> bool:
    """¿Windows CONFIRMA que el proceso ``pid`` ya terminó? Ante la duda, y fuera de Windows, ``False``.

    Hace falta además de ``psutil``, que da por existente a un proceso terminado mientras su PID siga en la lista del
    sistema (medido: 11 de 300 con la máquina cargada, hasta 2 ms). El fin lo señala el propio proceso recién cuando
    ya no puede ejecutar ni escribir nada, igual que en ``golden_mutation_lock.is_owner_alive``.

    Un ``True`` vale aunque el PID se haya reciclado: si lo que hay en ese PID terminó, su dueño anterior también.
    """
    if sys.platform != "win32":
        return False
    handle = _kernel32.OpenProcess(_SYNCHRONIZE, False, pid)
    if not handle:
        return False  # no existe o no deja mirarlo: lo decide ``psutil``
    try:
        return bool(_kernel32.WaitForSingleObject(handle, 0) == _WAIT_OBJECT_0)
    finally:
        _kernel32.CloseHandle(handle)


def proceso_dueno_sigue_vivo(pid: int, create_time_esperado: object) -> bool:
    """¿El proceso ``pid`` sigue siendo el dueño original (mismo PID Y misma identidad)?

    Conservadora: ante la duda, el dueño está vivo. ``create_time_esperado`` es el ``create_time`` que el dueño
    registró; sin él (registro antiguo) no se puede probar que el PID cambió de dueño y se asume vivo.
    """
    if proceso_ya_termino(pid):
        return False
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
