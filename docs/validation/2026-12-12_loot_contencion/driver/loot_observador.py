#!/usr/bin/env python3
"""Observador de UNA corrida de LOOT brokered (rig de contención de LOOT, 2026-12).

Adaptado de ``docs/validation/2026-12-08_synthesis_hold/driver/hold_observador.py`` (mismo muestreo y mismas
reglas). Cambios: el disparo por defecto es ``loot.exe`` y ``--matar mo2`` mata al ModOrganizer.exe padre del
worker raíz (caso L4). Proceso aparte del host. Solo lee, salvo la acción de corte declarada (``--matar``) de
L3/L4. No importa ``sky_claw``.

1. Espera el worker raíz: proceso con ``--vfs-worker`` nacido después de ``--desde`` cuyo padre es
   ModOrganizer.exe. Lee ``--job-object`` y ``--job-id`` de su línea de comando.
2. Cada ~100 ms abre el Job por nombre (solo JOB_OBJECT_QUERY), lee la lista de PIDs (clase 3), la contabilidad
   básica (clase 1) y los límites extendidos (clase 9), y CIERRA el handle en la misma muestra: un handle retenido
   por el arnés demoraría el KILL_ON_JOB_CLOSE y taparía una falla. Un error de la API es una muestra INVÁLIDA,
   nunca «Job vacío». Después de haberlo abierto, ERROR_FILE_NOT_FOUND significa que el Job dejó de existir.
3. Con psutil registra el árbol de descendientes del worker raíz (pid + create_time).
4. Al desaparecer el Job, revisa sobrevivientes a +0/+2/+10/+30 s sobre TODO proceso visto en el árbol o en el
   Job (identidad = pid + create_time) y guarda la lista completa de procesos a +30 s para el cruce con la traza.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import pathlib
import subprocess
import sys
import time
from ctypes import wintypes

import psutil

ERROR_FILE_NOT_FOUND = 2
JOB_OBJECT_QUERY = 0x0004
LIMIT_BREAKAWAY_OK = 0x00000800
LIMIT_SILENT_BREAKAWAY_OK = 0x00001000
LIMIT_KILL_ON_JOB_CLOSE = 0x00002000


class _Lista(ctypes.Structure):
    _fields_ = [("asignados", wintypes.DWORD), ("en_lista", wintypes.DWORD), ("pids", ctypes.c_size_t * 4096)]


class _Contabilidad(ctypes.Structure):
    _fields_ = [
        ("total_user", ctypes.c_int64), ("total_kernel", ctypes.c_int64),
        ("periodo_user", ctypes.c_int64), ("periodo_kernel", ctypes.c_int64),
        ("page_faults", wintypes.DWORD), ("total_processes", wintypes.DWORD),
        ("active_processes", wintypes.DWORD), ("total_terminated", wintypes.DWORD),
    ]


class _Basicos(ctypes.Structure):
    _fields_ = [
        ("per_process_time", ctypes.c_int64), ("per_job_time", ctypes.c_int64), ("limit_flags", wintypes.DWORD),
        ("min_ws", ctypes.c_size_t), ("max_ws", ctypes.c_size_t), ("active_limit", wintypes.DWORD),
        ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD),
    ]


class _Io(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in ("r_ops", "w_ops", "o_ops", "r_bytes", "w_bytes", "o_bytes")]


class _Extendidos(ctypes.Structure):
    _fields_ = [
        ("basicos", _Basicos), ("io", _Io), ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
        ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
    ]


_K32 = ctypes.WinDLL("kernel32", use_last_error=True)
_K32.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
_K32.OpenJobObjectW.restype = wintypes.HANDLE
_K32.QueryInformationJobObject.argtypes = [
    wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
]
_K32.QueryInformationJobObject.restype = wintypes.BOOL
_K32.CloseHandle.argtypes = [wintypes.HANDLE]


class JobDesaparecido(Exception):
    pass


def leer_job(nombre: str) -> dict:
    """Una muestra completa del Job. Lanza JobDesaparecido u OSError (muestra inválida)."""
    h = _K32.OpenJobObjectW(JOB_OBJECT_QUERY, False, nombre)
    if not h:
        err = ctypes.get_last_error()
        if err == ERROR_FILE_NOT_FOUND:
            raise JobDesaparecido(nombre)
        raise OSError(err, f"OpenJobObjectW({nombre})")
    try:
        ret = wintypes.DWORD()
        lista = _Lista()
        if not _K32.QueryInformationJobObject(h, 3, ctypes.byref(lista), ctypes.sizeof(lista), ctypes.byref(ret)):
            raise OSError(ctypes.get_last_error(), "QueryInformationJobObject(clase 3)")
        cont = _Contabilidad()
        if not _K32.QueryInformationJobObject(h, 1, ctypes.byref(cont), ctypes.sizeof(cont), ctypes.byref(ret)):
            raise OSError(ctypes.get_last_error(), "QueryInformationJobObject(clase 1)")
        ext = _Extendidos()
        if not _K32.QueryInformationJobObject(h, 9, ctypes.byref(ext), ctypes.sizeof(ext), ctypes.byref(ret)):
            raise OSError(ctypes.get_last_error(), "QueryInformationJobObject(clase 9)")
        if lista.en_lista < lista.asignados:
            raise OSError(0, f"lista de PIDs truncada {lista.en_lista}/{lista.asignados}")
        flags = int(ext.basicos.limit_flags)
        return {
            "pids": sorted(int(lista.pids[i]) for i in range(lista.en_lista)),
            "asignados": int(lista.asignados),
            "total_processes": int(cont.total_processes),
            "active_processes": int(cont.active_processes),
            "total_terminated": int(cont.total_terminated),
            "limit_flags": flags,
            "kill_on_job_close": bool(flags & LIMIT_KILL_ON_JOB_CLOSE),
            "breakaway_ok": bool(flags & LIMIT_BREAKAWAY_OK),
            "silent_breakaway_ok": bool(flags & LIMIT_SILENT_BREAKAWAY_OK),
        }
    finally:
        _K32.CloseHandle(h)


def tabla_procesos() -> dict[int, dict]:
    out: dict[int, dict] = {}
    for p in psutil.process_iter(["pid", "ppid", "name", "create_time"]):
        try:
            i = p.info
            out[p.pid] = {"pid": p.pid, "ppid": i.get("ppid"), "nombre": i.get("name"), "ct": i.get("create_time")}
        except Exception:
            continue
    return out


def descendientes(tabla: dict[int, dict], raiz: int, ct_raiz: float) -> list[dict]:
    """Descendientes por ppid; un hijo debe haber nacido después que su padre (descarta PID reciclado)."""
    hijos: dict[int, list[int]] = {}
    for pid, info in tabla.items():
        hijos.setdefault(info.get("ppid") or -1, []).append(pid)
    if raiz not in tabla or abs((tabla[raiz].get("ct") or 0) - ct_raiz) > 0.5:
        return []
    out, cola, vistos = [], [raiz], set()
    while cola:
        actual = cola.pop()
        if actual in vistos:
            continue
        vistos.add(actual)
        out.append(tabla[actual])
        for h in hijos.get(actual, []):
            if (tabla[h].get("ct") or 0) + 0.001 >= (tabla[actual].get("ct") or 0):
                cola.append(h)
    return out


def cmdline(pid: int) -> list[str]:
    try:
        return psutil.Process(pid).cmdline()
    except Exception:
        return []


def buscar_raiz(desde: float) -> dict | None:
    for p in psutil.process_iter(["pid", "ppid", "name", "create_time", "cmdline"]):
        try:
            i = p.info
            cmd = i.get("cmdline") or []
            if "--vfs-worker" not in cmd or (i.get("create_time") or 0) < desde:
                continue
            padre = psutil.Process(i["ppid"]).name().lower() if i.get("ppid") else ""
            if padre != "modorganizer.exe":
                continue
            arg = {cmd[k]: cmd[k + 1] for k in range(len(cmd) - 1) if cmd[k].startswith("--")}
            return {"pid": p.pid, "ct": i.get("create_time"), "nombre": i.get("name"), "ppid": i.get("ppid"),
                    "mo2_ct": psutil.Process(i["ppid"]).create_time(),
                    "job_object": arg.get("--job-object"), "job_id": arg.get("--job-id")}
        except Exception:
            continue
    return None


def es_disparo(info: dict, cmd: list[str], al_ver: str) -> bool:
    texto = ((info.get("nombre") or "") + " " + " ".join(cmd)).lower()
    if al_ver == "loot.exe":
        # Solo el ejecutable de LOOT; el worker no se llama así.
        return (info.get("nombre") or "").lower() == "loot.exe"
    return al_ver in texto


def vivo(pid: int, ct: float | None) -> bool:
    try:
        return ct is not None and abs(psutil.Process(pid).create_time() - ct) < 0.01
    except Exception:
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--salida", required=True)
    ap.add_argument("--desde", type=float, required=True)
    ap.add_argument("--matar", choices=["worker", "host", "mo2"], default=None)
    ap.add_argument("--al-ver", default="loot.exe")
    ap.add_argument("--host-pid", type=int, default=None)
    ap.add_argument("--host-ct", type=float, default=None)
    ap.add_argument("--espera-raiz", type=float, default=900.0)
    ap.add_argument("--max-job", type=float, default=1800.0)
    args = ap.parse_args()
    salida = pathlib.Path(args.salida)
    datos: dict = {"desde": args.desde, "observador_pid": psutil.Process().pid, "matar": args.matar,
                   "al_ver": args.al_ver, "muestras": [], "invalidas": [], "vistos": {}, "corte": None}

    def guardar() -> None:
        salida.write_text(json.dumps(datos, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")

    t0 = time.time()
    raiz = None
    while time.time() - t0 < args.espera_raiz:
        raiz = buscar_raiz(args.desde)
        if raiz and raiz.get("job_object"):
            break
        time.sleep(0.05)
    datos["raiz"] = raiz
    if not raiz or not raiz.get("job_object"):
        datos["error"] = "no apareció el worker raíz con --job-object"
        guardar()
        return 2
    nombre_job = raiz["job_object"]
    abierto_alguna_vez = False
    fin_job = None
    while time.time() - t0 < args.max_job:
        ts = time.time()
        muestra: dict = {"ts": round(ts, 3)}
        try:
            muestra["job"] = leer_job(nombre_job)
            abierto_alguna_vez = True
        except JobDesaparecido:
            if abierto_alguna_vez:
                fin_job = ts
                break
            muestra["job"] = None
        except OSError as exc:
            datos["invalidas"].append({"ts": round(ts, 3), "error": f"{exc}"})
            muestra["job"] = None
        tabla = tabla_procesos()
        arbol = descendientes(tabla, raiz["pid"], raiz["ct"])
        muestra["arbol"] = [[p["pid"], p["ct"]] for p in arbol]
        for p in arbol:
            clave = f"{p['pid']}@{p['ct']}"
            if clave not in datos["vistos"]:
                datos["vistos"][clave] = {**p, "cmdline": cmdline(p["pid"]), "visto_ts": round(ts, 3)}
        for pid in (muestra["job"] or {}).get("pids", []):
            info = tabla.get(pid)
            if info is not None:
                clave = f"{pid}@{info['ct']}"
                if clave not in datos["vistos"]:
                    datos["vistos"][clave] = {**info, "cmdline": cmdline(pid), "visto_ts": round(ts, 3),
                                              "solo_en_job": True}
        datos["muestras"].append(muestra)
        if args.matar and datos["corte"] is None:
            for p in arbol:
                if es_disparo(p, datos["vistos"].get(f"{p['pid']}@{p['ct']}", {}).get("cmdline", []), args.al_ver):
                    if args.matar == "worker":
                        # Worker EFECTIVO: el hijo onefile (mismo exe, con --vfs-worker) si existe; si no, la raíz.
                        hijos = [q for q in arbol if q.get("ppid") == raiz["pid"]
                                 and "--vfs-worker" in datos["vistos"].get(f"{q['pid']}@{q['ct']}", {}).get("cmdline", [])]
                        objetivo = hijos[0]["pid"] if hijos else raiz["pid"]
                    elif args.matar == "mo2":
                        # ModOrganizer.exe que lanzó al worker raíz, verificado por identidad (pid + create_time).
                        objetivo = raiz.get("ppid")
                        if objetivo is None or not vivo(objetivo, raiz.get("mo2_ct")):
                            datos["error"] = "MO2 a matar ausente o con otra identidad"
                            guardar()
                            return 2
                    else:
                        objetivo = args.host_pid
                        if objetivo is None or not vivo(objetivo, args.host_ct):
                            datos["error"] = "host a matar ausente o con otra identidad"
                            guardar()
                            return 2
                    r = subprocess.run(["taskkill", "/F", "/PID", str(objetivo)], capture_output=True, text=True,
                                       timeout=30)
                    datos["corte"] = {"ts": round(time.time(), 3), "objetivo": objetivo, "tipo": args.matar,
                                      "disparo": p, "taskkill_rc": r.returncode,
                                      "taskkill": (r.stdout or "") + (r.stderr or "")}
                    break
        time.sleep(max(0.0, 0.1 - (time.time() - ts)))
    datos["fin_job"] = fin_job
    if fin_job is None:
        datos["error"] = "el Job no desapareció dentro del máximo"
    base = fin_job or time.time()
    datos["sobrevivientes"] = []
    for etiqueta, espera in (("+0s", 0), ("+2s", 2), ("+10s", 10), ("+30s", 30)):
        while time.time() < base + espera:
            time.sleep(0.05)
        vivos = [v for v in datos["vistos"].values() if vivo(v["pid"], v["ct"])]
        datos["sobrevivientes"].append({"etiqueta": etiqueta, "ts": round(time.time(), 3), "vivos": vivos})
    datos["tabla_final"] = list(tabla_procesos().values())
    guardar()
    return 0


if __name__ == "__main__":
    sys.exit(main())
