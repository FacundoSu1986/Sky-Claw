"""Calibra JobObjectBasicAccountingInformation.TotalProcesses con un Job anidado (patrón run_capture)."""
import ctypes, subprocess, sys, time, json
from ctypes import wintypes
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateJobObjectW.restype = wintypes.HANDLE
k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
k32.OpenProcess.restype = wintypes.HANDLE
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]

class Acc(ctypes.Structure):
    _fields_ = [("tu", ctypes.c_int64), ("tk", ctypes.c_int64), ("pu", ctypes.c_int64), ("pk", ctypes.c_int64),
                ("pf", wintypes.DWORD), ("total", wintypes.DWORD), ("active", wintypes.DWORD), ("terminated", wintypes.DWORD)]

def acc(h):
    a = Acc()
    assert k32.QueryInformationJobObject(h, 1, ctypes.byref(a), ctypes.sizeof(a), None), ctypes.get_last_error()
    return {"total": a.total, "active": a.active, "terminated": a.terminated}

def assign(job, pid):
    hp = k32.OpenProcess(0x0100 | 0x0001, False, pid)
    ok = k32.AssignProcessToJobObject(job, hp)
    return bool(ok), ctypes.get_last_error()

if len(sys.argv) > 1 and sys.argv[1] == "hijo":
    # Dentro del Job A: crea B (anidado) y un nieto que nace en A y luego se asigna a B (como run_capture).
    b = k32.CreateJobObjectW(None, None)
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3)"])
    print(json.dumps({"assign_nieto_a_B": assign(b, p.pid), "B": acc(b)}), flush=True)
    p.wait()
    sys.exit(0)

py = getattr(sys, "_base_executable", sys.executable)
a = k32.CreateJobObjectW(None, None)
h = subprocess.Popen([py, __file__, "hijo"], stdout=subprocess.PIPE, text=True, creationflags=0x4)  # CREATE_SUSPENDED
r = {"assign_hijo_a_A": assign(a, h.pid)}
r["A_tras_assign"] = acc(a)
th = ctypes.WinDLL("ntdll").NtResumeProcess
hp = k32.OpenProcess(0x0800, False, h.pid)
th(hp)
line = h.stdout.readline()
r["hijo"] = json.loads(line)
r["A_con_nieto_anidado"] = acc(a)
h.wait()
time.sleep(0.5)
r["A_final"] = acc(a)
r["python"] = py
print(json.dumps(r, indent=1))
