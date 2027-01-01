"""TEMPORAL: qué puede hacer un proceso entre «Job vacío» y su fin real. No va al PR."""
import collections, ctypes, os, pathlib, subprocess, sys, tempfile, time
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2])); sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from ctypes import wintypes as w
from scripts import windows_job_probe as jp
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]; k.WaitForSingleObject.restype = w.DWORD
class C(ctypes.Structure):
    _fields_ = [(n, ctypes.c_longlong) for n in "abcd"] + [(n, w.DWORD) for n in ("f", "t", "activos", "x")]
def activos(job, k32):
    c = C(); d = w.DWORD(0)
    if not k32.QueryInformationJobObject(job, 1, ctypes.byref(c), ctypes.sizeof(c), ctypes.byref(d)): raise OSError(ctypes.get_last_error())
    return c.activos
HIJO = "import sys,os\nf=open(sys.argv[1],'wb',buffering=0)\nsys.stdout.write('x');sys.stdout.flush()\nwhile True: f.write(b'x'*64)"
def main():
    n, carga = int(sys.argv[1]), [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(int(sys.argv[2]))]
    r = collections.Counter(); ms = []; k32 = jp._kernel32()
    try:
        with tempfile.TemporaryDirectory() as t:
            for i in range(n):
                a = pathlib.Path(t, f"{i}.bin"); p = subprocess.Popen([sys.executable, "-c", HIJO, str(a)], stdout=subprocess.PIPE); p.stdout.read(1)
                job = jp.crear_job(); jp.asignar_a_job(job, int(p._handle)); jp.terminar_job(job)
                while activos(job, k32): pass
                t0 = time.perf_counter(); tam = os.stat(a).st_size
                with open(a, "rb") as g: tam = g.seek(0, 2)
                try: os.rename(a, str(a) + ".m"); r["renombrado YA"] += 1; a = pathlib.Path(str(a) + ".m")
                except PermissionError: r["archivo RETENIDO"] += 1
                r["ya señalado" if k.WaitForSingleObject(int(p._handle), 0) == 0 else "sin terminar"] += 1
                k.WaitForSingleObject(int(p._handle), 20000); ms.append(1000 * (time.perf_counter() - t0))
                with open(a, "rb") as g: r["siguió ESCRIBIENDO" if g.seek(0, 2) > tam else "no escribió más"] += 1
                try: os.rename(a, str(a) + ".f"); r["tras la señal: libre"] += 1
                except PermissionError: r["tras la señal: RETENIDO"] += 1
                p.wait(); p.stdout.close(); jp.cerrar_handle(job)
    finally:
        for c in carga: c.kill()
    ms.sort(); print("D", dict(r)); print("D ms hasta el fin real: mediana/p99/max", [round(ms[int((len(ms) - 1) * q)], 2) for q in (.5, .99, 1)])
main()
