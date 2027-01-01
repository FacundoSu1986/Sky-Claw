"""TEMPORAL: ¿psutil da por vivo a un proceso terminado? ¿Y WaitForSingleObject? No va al PR."""
import collections, ctypes, json, pathlib, subprocess, sys, time
from ctypes import wintypes as w
import psutil
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from scripts import windows_job_probe as jp

k = ctypes.WinDLL("kernel32", use_last_error=True)
k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]; k.OpenProcess.restype = w.HANDLE
k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]; k.WaitForSingleObject.restype = w.DWORD
k.CloseHandle.argtypes = [w.HANDLE]

def so(pid):
    h = k.OpenProcess(0x00100000, False, pid)
    if not h: return f"no_abre_{ctypes.get_last_error()}"
    try: return {0: "TERMINADO", 258: "vivo"}.get(k.WaitForSingleObject(h, 0), "otro")
    finally: k.CloseHandle(h)

def ps(pid, creado):
    try:
        p = psutil.Process(pid)
        return "VIVO" if p.create_time() == creado and p.is_running() else "otro"
    except psutil.NoSuchProcess: return "muerto"

def listado(pid):
    for p in psutil.process_iter(["pid", "exe"]):
        if p.info["pid"] == pid: return "LISTADO_con_exe" if p.info["exe"] else "listado_sin_exe"
    return "no_listado"

class Cuentas(ctypes.Structure):
    _fields_ = [(n, ctypes.c_longlong) for n in "abcd"] + [(n, w.DWORD) for n in ("fallos", "total", "activos", "term")]

def activos(job):
    c = Cuentas(); d = w.DWORD(0)
    k32 = jp._kernel32()
    if not k32.QueryInformationJobObject(job, 1, ctypes.byref(c), ctypes.sizeof(c), ctypes.byref(d)): raise OSError(ctypes.get_last_error())
    return c.activos

HIJO = [sys.executable, "-c", "import sys,os; sys.stdout.write('x'); sys.stdout.flush(); sys.stdin.read(); os._exit(9)"]
def hijo():
    p = subprocess.Popen(HIJO, stdin=subprocess.PIPE, stdout=subprocess.PIPE); p.stdout.read(1); return p

def main():
    carga = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(int(sys.argv[2]))]
    N = int(sys.argv[1]); r = {k_: collections.Counter() for k_ in "AB"}; r["C"] = collections.Counter(); demora = []
    try:
        for _ in range(N):
            # A: el hijo terminó y Popen todavía retiene su handle.  B: ya soltado, como después de subprocess.run.
            p = hijo(); pid = p.pid; creado = psutil.Process(pid).create_time()
            p.stdin.close(); p.wait(); p.stdout.close()
            r["A"][(ps(pid, creado), so(pid))] += 1
            p._handle.Close(); t = time.perf_counter()
            r["B"][(ps(pid, creado), so(pid))] += 1
            while ps(pid, creado) == "VIVO" and time.perf_counter() - t < 20: time.sleep(0.001)
            demora.append(time.perf_counter() - t)
            # C: Job terminado y ActiveProcesses == 0 (lo que mira el bridge), sin esperar al proceso.
            q = hijo(); job = jp.crear_job()
            jp.asignar_a_job(job, int(q._handle)); q2 = q.pid
            jp.terminar_job(job)
            while activos(job): pass
            primero = so(q2); lst = listado(q2); r["C"][(primero, lst, so(q2))] += 1
            jp.cerrar_handle(job); q.wait(); q.stdin.close(); q.stdout.close()
    finally:
        for c in carga: c.kill()
    for k_, v in r.items(): print(k_, {" | ".join(x): n for x, n in v.most_common()})
    demora.sort(); print("B: cuánto lo siguió dando por vivo (ms) max/p99/mediana", [round(1000 * demora[int((len(demora) - 1) * q)], 2) for q in (1, .99, .5)])
main()
