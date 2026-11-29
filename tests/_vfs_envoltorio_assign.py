"""Envoltorio de los e2e de Windows: el worker real empieza a verificarse recién DENTRO del Job (helper de tests).

**El problema.** Los e2e de «``assign`` a tiempo» lanzaban el worker con ``startApplication`` → ``assign`` inmediato
y daban por hecho que la asignación le gana al arranque del intérprete. Es una apuesta al reloj: la auditoría
``docs/audits/2026-11-03_identidad_del_job_onefile.md`` §11.3 mide que el umbral de esa carrera varía entre runners,
y en ``main`` 4aff8a73 (shard 4/6, py3.12) el worker se verificó ANTES del ``assign``. El worker salió con 72 (fallo
cerrado, correcto) y el ``AssignProcessToJobObject`` sobre ese proceso ya terminado devolvió ACCESS_DENIED (5). El
test no llegó a su estado de partida.

**La forma.** Mismo idioma que ``arranque_lento_s`` del e2e de identidad: el proceso que el bridge asigna es este
envoltorio, que espera a estar en el Job NOMBRADO (``OpenJobObjectW(JOB_OBJECT_QUERY)`` + ``IsProcessInJob`` contra ESE
handle, nunca ``NULL``, igual que ``vfs_job_identity``) y recién entonces ejecuta el módulo del worker EN EL MISMO
proceso (``runpy``). «El ``assign`` ocurrió antes de la verificación» pasa a ser un estado construido.

**Lo que NO cambia.** La verificación de identidad del worker es la de producción y corre completa. Si el ``assign``
no llega en el plazo, el envoltorio igual ejecuta el worker: se verifica fuera del Job, sale con 72 y el test falla con
su propio mensaje, nunca con un PASS falso. Los e2e de «``assign`` tardío» NO usan el envoltorio: prueban la carrera.
"""

from __future__ import annotations

#: Plazo máximo de espera del ``assign``. Generoso: el bridge asigna apenas ``startApplication`` devuelve el handle.
PLAZO_DEL_ASSIGN_S = 30.0

_ENVOLTORIO = r"""
import ctypes, runpy, sys, time
from ctypes import wintypes

def _en_el_job(nombre):
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k32.OpenJobObjectW.restype = wintypes.HANDLE
    k32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    k32.IsProcessInJob.restype = wintypes.BOOL
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    job = k32.OpenJobObjectW(0x0004, False, nombre)
    if not job:
        return False
    try:
        dentro = wintypes.BOOL(0)
        return bool(k32.IsProcessInJob(k32.GetCurrentProcess(), job, ctypes.byref(dentro))) and bool(dentro.value)
    finally:
        k32.CloseHandle(job)

modulo = sys.argv.pop(1)
nombre = sys.argv[sys.argv.index("--job-object") + 1]
limite = time.monotonic() + PLAZO
while not _en_el_job(nombre) and time.monotonic() < limite:
    time.sleep(0.01)
runpy.run_module(modulo, run_name="__main__", alter_sys=True)
"""


def argv_que_espera_el_assign(
    python: str, modulo: str, argumentos: list[str], *, plazo_s: float = PLAZO_DEL_ASSIGN_S
) -> list[str]:
    """``[python, -c, <envoltorio>, modulo, *argumentos]``: ejecuta ``modulo`` recién con el proceso en su Job.

    ``argumentos`` debe traer ``--job-object <nombre>`` (el Job que el bridge creó para este launch).
    """
    if "--job-object" not in argumentos:
        raise ValueError("el envoltorio necesita --job-object para saber en qué Job esperar")
    return [python, "-c", _ENVOLTORIO.replace("PLAZO", repr(float(plazo_s))), modulo, *argumentos]


__all__ = ["PLAZO_DEL_ASSIGN_S", "argv_que_espera_el_assign"]
