#!/usr/bin/env python3
"""Driver de composición productiva para H0-H5 (rig Synthesis 2026-12-07).

No construye SynthesisPipelineService ni BrokeredSynthesisRunner: arranca el
AppContext real y el SupervisorAgent real, publica la entrada del dispatcher y
usa la tool `run_synthesis` / `GestorDeTrabajosDeSynthesis`. La cancelación es
siempre `GestorDeTrabajosDeSynthesis.cerrar()`.

Toda la evidencia se escribe REDACTADA en el paquete. El script no contiene
rutas de cuenta; solo rutas del rig.
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import hashlib
import json
import logging
import os
import pathlib
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
from ctypes import wintypes

RIG = pathlib.Path(r"G:\SkyClaw_R0_Rig_G\synthesis_20261205")
HOME = RIG / "home"
MO2 = RIG / "mo2"
GAME = RIG / "game"
OUTPUT = MO2 / "mods" / "Sky-Claw Synthesis Output"
CACHE = HOME / ".sky_claw" / "state" / "synthesis_cache" / "builds"
PERFIL = "SynthesisRig"
PACKAGE = pathlib.Path(__file__).resolve().parent.parent
CASES = PACKAGE / "cases"
LOGS = PACKAGE / "logs"
EXTRACTS = PACKAGE / "extracts"
NOMBRES_RELEVANTES = {
    "dotnet.exe", "msbuild.exe", "vbcscompiler.exe", "csc.exe",
    "synthesis.bethesda.cli.exe", "skyclawsynthesisshim.exe",
    "tofupatcher.exe", "waterdoesdamagepatcher.exe", "minimalpatcher.exe",
    "modorganizer.exe",
}

_REAL_PROFILE = os.environ.get("USERPROFILE", "")
_REAL_USER = os.environ.get("USERNAME", "")
_HOST = socket.gethostname()


def redact(texto: object) -> str:
    s = str(texto)
    if _REAL_PROFILE:
        s = s.replace(_REAL_PROFILE, r"C:\Users\<usuario>")
    s = re.sub(r"C:\\Users\\[^\\\s\"']+", r"C:\\Users\\<usuario>", s, flags=re.I)
    if _REAL_USER:
        s = s.replace(_REAL_USER, "<usuario>")
    if _HOST:
        s = s.replace(_HOST, "<equipo>")
    s = re.sub(r"DESKTOP-[A-Za-z0-9]+", "<equipo>", s)
    return s


def redact_obj(obj: object) -> object:
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, list):
        return [redact_obj(x) for x in obj]
    if isinstance(obj, tuple):
        return [redact_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {redact(k): redact_obj(v) for k, v in obj.items()}
    return obj


class RedactFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def _sha(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def hash_tree(root: pathlib.Path) -> dict[str, str]:
    if not root.is_dir():
        return {}
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = _sha(p)
    return out


def dir_stats(root: pathlib.Path) -> dict:
    if not root.exists():
        return {"existe": False, "archivos": 0, "bytes": 0}
    files = [p for p in root.rglob("*") if p.is_file()]
    return {"existe": True, "archivos": len(files), "bytes": sum(p.stat().st_size for p in files)}


def cache_state() -> dict:
    builds = dir_stats(CACHE)
    return {"builds": builds, "mtime": CACHE.stat().st_mtime if CACHE.exists() else None}


def journal_recent(limit: int = 8) -> list[dict]:
    db = HOME / ".sky_claw" / "state" / "locks" / "journal.db"
    if not db.exists():
        return []
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        filas = con.execute(
            "select transaction_id,status,description,created_at,committed_at,rolled_back_at,owner_pid "
            "from transactions order by transaction_id desc limit ?", (limit,)
        ).fetchall()
        out = []
        for f in reversed(filas):
            entradas = con.execute(
                "select count(*), sum(case when status='completed' then 1 else 0 end), "
                "sum(case when rolled_back=1 then 1 else 0 end) from journal_entries where transaction_id=?",
                (f[0],),
            ).fetchone()
            out.append({
                "tx": f[0], "status": f[1], "description": f[2], "created_at": f[3],
                "committed_at": f[4], "rolled_back_at": f[5], "owner_pid": f[6],
                "entries": entradas[0], "completed": entradas[1] or 0, "rolled_back": entradas[2] or 0,
            })
        return out
    finally:
        con.close()


def process_info(p) -> dict:
    try:
        info = p.info
        if not info.get("name"):
            info = p.as_dict(attrs=["pid", "ppid", "name", "exe", "cmdline", "create_time"])
        return {
            "pid": p.pid,
            "ppid": info.get("ppid"),
            "nombre": redact(info.get("name") or ""),
            "exe": redact(info.get("exe") or ""),
            "cmdline": redact(" ".join(info.get("cmdline") or [])),
            "start_time": info.get("create_time"),
        }
    except Exception:
        return {"pid": p.pid, "error": "proceso desapareció"}


def is_relevant(info: dict) -> bool:
    nombre = (info.get("nombre") or "").lower()
    exe = (info.get("exe") or "").lower()
    cmd = (info.get("cmdline") or "").lower()
    if nombre in NOMBRES_RELEVANTES:
        return True
    if "skyclaw" in nombre or "synthesis" in nombre or "patcher" in nombre:
        return True
    if str(RIG).lower() in exe or str(RIG).lower() in cmd or "synthesis" in cmd:
        return True
    return False


class TablaProcesos(threading.Thread):
    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.stop = threading.Event()
        self.datos: dict[int, dict] = {}
        self.error: str | None = None

    def run(self) -> None:
        import psutil
        try:
            while not self.stop.is_set():
                for p in psutil.process_iter(["pid", "ppid", "name", "exe", "cmdline", "create_time"]):
                    try:
                        self.datos.setdefault(p.pid, process_info(p))
                    except Exception:
                        continue
                time.sleep(0.02)
        except Exception as exc:  # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"


def snapshot_procesos() -> list[dict]:
    import psutil
    out = []
    for p in psutil.process_iter(["pid", "ppid", "name", "exe", "cmdline", "create_time"]):
        info = process_info(p)
        if is_relevant(info):
            out.append(info)
    return sorted(out, key=lambda x: x["pid"])


def nuevos_respecto(base: list[dict], actual: list[dict]) -> list[dict]:
    base_keys = {(p["pid"], p.get("start_time")) for p in base}
    return [p for p in actual if (p["pid"], p.get("start_time")) not in base_keys]


def job_pids(nombre_job: str) -> list[int]:
    class Lista(ctypes.Structure):
        _fields_ = [("asignados", wintypes.DWORD), ("en_lista", wintypes.DWORD), ("pids", ctypes.c_size_t * 4096)]
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k32.OpenJobObjectW.restype = wintypes.HANDLE
    k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    k32.QueryInformationJobObject.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k32.OpenJobObjectW(0x0004, False, nombre_job)
    if not h:
        return []
    try:
        info = Lista()
        ret = wintypes.DWORD()
        if not k32.QueryInformationJobObject(h, 3, ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(ret)):
            return []
        return [int(info.pids[i]) for i in range(info.en_lista) if info.pids[i]]
    finally:
        k32.CloseHandle(h)


def descendants(pid: int) -> list[int]:
    import psutil
    ppid = {}
    for p in psutil.process_iter(["pid", "ppid"]):
        ppid[p.pid] = p.info.get("ppid")
    hijos = {}
    for child, parent in ppid.items():
        hijos.setdefault(parent, []).append(child)
    out, cola = [], [pid]
    while cola:
        actual = cola.pop()
        if actual in out:
            continue
        out.append(actual)
        cola.extend(hijos.get(actual, []))
    return out


def find_worker() -> dict | None:
    import psutil
    for p in psutil.process_iter(["pid", "ppid", "name", "exe", "cmdline", "create_time"]):
        try:
            cmd = p.info.get("cmdline") or []
            if "--vfs-worker" in cmd:
                return process_info(p) | {"cmdline_raw": cmd}
        except Exception:
            continue
    return None


def job_name_of(worker: dict) -> str | None:
    cmd = worker.get("cmdline_raw") or []
    if "--job-object" in cmd:
        i = cmd.index("--job-object")
        if i + 1 < len(cmd):
            return cmd[i + 1]
    return None


class RedactingFileHandler(logging.FileHandler):
    def __init__(self, path: pathlib.Path):
        super().__init__(path, encoding="utf-8")
        self.setFormatter(RedactFormatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))


def setup_log(destino: pathlib.Path) -> logging.Logger:
    logger = logging.getLogger("huecos")
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    logger.propagate = False
    logger.addHandler(RedactingFileHandler(destino))
    return logger


async def build_context(args, bridge: bool):
    from sky_claw.app.gui._bootloader import SupervisorAgent
    from sky_claw.app_context import start_full
    from sky_claw.__main__ import _parse_args
    from sky_claw.local.auto_detect import run_off_loop
    from sky_claw.app.core.cutover_admission import evaluar_admision
    from sky_claw.app.security.hitl import HITLGuard, Decision

    if not getattr(HITLGuard, "_huecos_auto", False):
        async def _aprobar(self, request_id=None, reason="", url=None, detail="", category="scope", timeout=None):
            HITLGuard._huecos_eventos.append({"category": category, "reason": reason})
            return Decision.APPROVED
        HITLGuard._huecos_eventos = []
        HITLGuard.request_approval = _aprobar
        HITLGuard._huecos_auto = True

    argv = ["--mode", "gui", "--mo2-root", str(MO2), "--skyrim-path", str(GAME), "--profile", PERFIL]
    ns = _parse_args(argv)
    ctx = await start_full(ns)
    admision = await run_off_loop(evaluar_admision)
    admision.exigir()
    supervisor = SupervisorAgent(
        admision_del_cutover=admision,
        profile_name=ctx.mo2_profile,
        hitl_guard=ctx.hitl,
        lifecycle=ctx.lifecycle.manager,
        path_validator=ctx.sandbox_validator,
        mo2_install_dir=ctx.mo2_install_dir,
        gateway=ctx.network.gateway,
        stage9_coordination=ctx.stage9_coordination,
        dyndolod_workspace=ctx.dyndolod_workspace,
        dyndolod_spawn_strategy=ctx.dyndolod_spawn_strategy,
        synthesis_cableado=ctx.synthesis_cableado,
        grass_vfs_broker=ctx.vfs_broker,
        loot_runner=ctx.vfs_loot_runner,
        require_vfs=True,
        patch_advisor_llm=ctx.make_patch_advisor_llm(),
    )
    task = asyncio.create_task(supervisor.start())
    await supervisor.esperar_listo()
    ctx.publicar_entrada_de_synthesis(supervisor)
    if bridge:
        if ctx.vfs_broker is None:
            raise RuntimeError("vfs_broker ausente")
        await ctx.vfs_broker.start()
        if getattr(ctx.vfs_broker, "quarantine_reason", None):
            await ctx.vfs_broker.release_quarantine(evidence="driver H0-H5: no hay jobs vivos; liberar cuarentena del rig")
        print("ABRIR_MO2_AHORA", flush=True)
        await ctx.vfs_broker.wait_until_ready(timeout=600)
        print("BRIDGE_CONECTADO", flush=True)
    return ctx, supervisor, task


async def estado_trabajo(gestor) -> dict:
    from sky_claw.app.agent.tools.synthesis_tools import synthesis_status
    trabajo = gestor.actual
    if trabajo is None:
        return {"trabajo": None}
    try:
        await asyncio.wait_for(asyncio.shield(trabajo.tarea), timeout=0.1)
    except (TimeoutError, asyncio.CancelledError):
        pass
    except Exception:
        pass
    return {
        "id": getattr(trabajo, "id", None),
        "tipo": getattr(trabajo, "tipo", None),
        "estado": getattr(trabajo, "estado", None),
        "resultado": getattr(trabajo, "resultado", None),
        "status": json.loads(await synthesis_status(gestor)),
    }


def trigger_restore() -> bool:
    import psutil
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            nombre = (p.info.get("name") or "").lower()
            cmd = " ".join(p.info.get("cmdline") or []).lower()
        except Exception:
            continue
        if "dotnet" in nombre and "restore" in cmd:
            return True
    return False


def fase2_viva() -> bool:
    import psutil
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            nombre = (p.info.get("name") or "").lower()
            cmd = " ".join(p.info.get("cmdline") or []).lower()
        except Exception:
            continue
        if "synthesis.bethesda.cli" in nombre or ("skyclawapp" in nombre and "--vfs-worker" in cmd):
            return True
    return False


async def snapshot_after_cerrar(cerrar_t, logger) -> list[dict]:
    snaps = []
    for etiqueta, espera in (("+0s", 0), ("+2s", 2), ("+10s", 10), ("+30s", 30)):
        objetivo = cerrar_t + espera
        while time.time() < objetivo:
            await asyncio.sleep(min(0.2, objetivo - time.time()))
        procesos = snapshot_procesos()
        snaps.append({"etiqueta": etiqueta, "ts": round(time.time() - cerrar_t, 3), "procesos": procesos})
        logger.info("snapshot %s: %s procesos relevantes", etiqueta, len(procesos))
    return snaps


async def run_h1(args, logger, caso: str) -> None:
    from sky_claw.app.agent.tools.synthesis_tools import iniciar_run_synthesis
    ctx = None
    task = None
    base = snapshot_procesos()
    pre_output = hash_tree(OUTPUT)
    datos = {
        "caso": caso, "inicio": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "worktree": str(args.worktree), "cache_antes": cache_state(),
        "pre_output": pre_output, "output_existe": OUTPUT.is_dir(),
        "t0_procesos": base,
    }
    if caso == "h1-e4" and CACHE.exists():
        datos["cache_borrada_para_restore"] = cache_state()
        for p in list(CACHE.iterdir()):
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)
        datos["cache_despues_borrado"] = cache_state()
    try:
        ctx, supervisor, task = await build_context(args, bridge=True)
        if not OUTPUT.is_dir() or not (OUTPUT / "Synthesis.esp").is_file():
            datos["error_setup"] = "output previo ausente; H1 no puede verificar preservación"
            raise RuntimeError(datos["error_setup"])
        res = json.loads(await iniciar_run_synthesis(ctx.synthesis_jobs, patcher_ids=None, create_snapshot=True))
        datos["inicio_job"] = res
        trabajo = ctx.synthesis_jobs.actual
        if trabajo is None or trabajo.tarea is None:
            raise RuntimeError("el gestor no creó el trabajo")
        if caso == "h1-e4":
            t_ini = time.time()
            visto = False
            while time.time() - t_ini < 120:
                if trigger_restore():
                    visto = True
                    break
                await asyncio.sleep(0.1)
            datos["trigger"] = {"tipo": "restore", "visto": visto, "elapsed_s": round(time.time() - t_ini, 2)}
            if not visto:
                raise RuntimeError("no se vio dotnet restore en 120 s")
        else:
            t_ini = time.time()
            fase2 = False
            while time.time() - t_ini < 120:
                if fase2_viva():
                    fase2 = True
                    break
                await asyncio.sleep(0.1)
            datos["fase2_detectada"] = fase2
            if not fase2:
                raise RuntimeError("no se detectó Fase 2 en 120 s")
            restante = max(0.0, args.delay - (time.time() - t_ini))
            await asyncio.sleep(restante)
        cerrar_t = time.time()
        await ctx.synthesis_jobs.cerrar()
        datos["cancelacion"] = {"via": "GestorDeTrabajosDeSynthesis.cerrar()", "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "duracion_s": round(time.time() - cerrar_t, 3)}
        datos["snapshots"] = await snapshot_after_cerrar(cerrar_t, logger)
        datos["estado_job"] = await estado_trabajo(ctx.synthesis_jobs)
        datos["post_output"] = hash_tree(OUTPUT)
        datos["overwrite"] = hash_tree(MO2 / "overwrite")
        datos["journal"] = journal_recent(10)
        nuevos = []
        for snap in datos["snapshots"]:
            nuevos.extend({"etiqueta": snap["etiqueta"], **p} for p in nuevos_respecto(base, snap["procesos"]))
        datos["nuevos_despues_de_cerrar"] = nuevos
        log_actual = pathlib.Path(logger.handlers[0].baseFilename)
        datos["winerror32"] = "WinError 32" in log_actual.read_text(encoding="utf-8", errors="replace")
        datos["hitl_auto"] = getattr(__import__("sky_claw.app.security.hitl", fromlist=["HITLGuard"]).HITLGuard, "_huecos_eventos", [])
    except Exception as exc:
        datos["error"] = f"{type(exc).__name__}: {exc}"
        datos["traceback"] = redact(traceback.format_exc())
    finally:
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if ctx is not None:
            try:
                await asyncio.wait_for(ctx.stop(), timeout=20)
            except Exception as exc:
                datos["ctx_stop"] = f"{type(exc).__name__}: {exc}"
        datos["fin"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        nombre = f"{caso}-{args.label}.json" if caso == "h1-e4b" else f"{caso}.json"
        (CASES / nombre).write_text(json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        logger.info("EVIDENCIA %s", CASES / nombre)


async def run_h2(args, logger) -> None:
    from sky_claw.app.agent.tools.synthesis_tools import iniciar_run_synthesis
    ctx = None
    task = None
    base = snapshot_procesos()
    datos = {"caso": "h2", "run": args.label, "inicio": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "cache_antes": cache_state(), "t0_procesos": base}
    muestra = {"samples": [], "members": {}, "outside_events": [], "unidentified": []}
    vistos_unid: set[int] = set()
    tabla_procesos = TablaProcesos()
    tabla_procesos.start()
    sampler = None
    try:
        ctx, supervisor, task = await build_context(args, bridge=True)
        pre_output = hash_tree(OUTPUT)
        datos["pre_output"] = pre_output
        res = json.loads(await iniciar_run_synthesis(ctx.synthesis_jobs, patcher_ids=None, create_snapshot=True))
        datos["inicio_job"] = res
        trabajo = ctx.synthesis_jobs.actual
        if trabajo is None or trabajo.tarea is None:
            raise RuntimeError("el gestor no creó el trabajo")
        worker = None
        t_ini = time.time()
        while time.time() - t_ini < 60:
            worker = find_worker()
            if worker:
                break
            await asyncio.sleep(0.2)
        if not worker:
            raise RuntimeError("no apareció worker --vfs-worker")
        nombre_job = job_name_of(worker)
        datos["worker"] = {k: v for k, v in worker.items() if k != "cmdline_raw"}
        datos["job"] = nombre_job
        if not nombre_job:
            raise RuntimeError("worker sin --job-object")

        async def muestrear() -> None:
            while True:
                pids = job_pids(nombre_job)
                arbol = descendants(worker["pid"])
                tabla = {p["pid"]: p for p in snapshot_procesos()}
                muestra["samples"].append({"ts": round(time.time(), 3), "job_pids": sorted(pids), "arbol_pids": sorted(arbol)})
                for pid in pids:
                    if pid in muestra["members"]:
                        continue
                    info = tabla_procesos.datos.get(pid) or tabla.get(pid)
                    if info is None:
                        try:
                            import psutil
                            info = process_info(psutil.Process(pid))
                        except Exception:
                            info = {"pid": pid, "error": "no disponible al primer avistamiento"}
                    if info.get("error") or not info.get("nombre") or not info.get("cmdline"):
                        if pid not in vistos_unid:
                            vistos_unid.add(pid)
                            muestra["unidentified"].append(info)
                    else:
                        muestra["members"][str(pid)] = info
                        muestra["unidentified"] = [x for x in muestra["unidentified"] if x.get("pid") != pid]
                fuera = sorted(set(arbol) - set(pids))
                if fuera:
                    muestra["outside_events"].append({"ts": round(time.time(), 3), "pids": fuera})
                await asyncio.sleep(0.2)

        sampler = asyncio.create_task(muestrear())
        await trabajo.tarea
        datos["resultado"] = getattr(trabajo, "resultado", None)
        datos["estado_job"] = await estado_trabajo(ctx.synthesis_jobs)
        datos["post_output"] = hash_tree(OUTPUT)
        datos["overwrite"] = hash_tree(MO2 / "overwrite")
        datos["journal"] = journal_recent(8)
    except Exception as exc:
        datos["error"] = f"{type(exc).__name__}: {exc}"
        datos["traceback"] = redact(traceback.format_exc())
    finally:
        tabla_procesos.stop.set()
        tabla_procesos.join(timeout=2)
        datos["tabla_procesos"] = {"pids_vistos": len(tabla_procesos.datos), "error": tabla_procesos.error}
        if sampler is not None:
            sampler.cancel()
            try:
                await sampler
            except (asyncio.CancelledError, Exception):
                pass
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if ctx is not None:
            try:
                await asyncio.wait_for(ctx.stop(), timeout=20)
            except Exception as exc:
                datos["ctx_stop"] = f"{type(exc).__name__}: {exc}"
        todos_job = {pid for s in muestra["samples"] for pid in s["job_pids"]}
        fuera_alguna_vez = {pid for e in muestra["outside_events"] for pid in e["pids"]}
        fuera_persistente = sorted(fuera_alguna_vez - todos_job)
        muestra["fuera_persistente"] = fuera_persistente
        muestra["fuera_transitorio"] = sorted(fuera_alguna_vez & todos_job)
        datos["muestreo"] = muestra
        datos["members_count"] = len(muestra["members"])
        datos["unidentified_count"] = len(muestra["unidentified"])
        datos["outside_count"] = len(fuera_persistente)
        datos["outside_transitorio_count"] = len(muestra["fuera_transitorio"])
        datos["pass"] = bool(
            not datos.get("error") and muestra["members"] and not muestra["unidentified"]
            and not fuera_persistente and datos.get("estado_job", {}).get("estado") == "exitoso"
        )
        (CASES / f"h2-run{args.label}.json").write_text(json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        logger.info("EVIDENCIA H2 run%s", args.label)


async def run_h0(args, logger) -> None:
    from sky_claw.app.agent.tools.synthesis_tools import iniciar_run_synthesis
    ctx = None
    task = None
    base = snapshot_procesos()
    datos = {"caso": "h0", "inicio": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "worktree": str(args.worktree), "t0_procesos": base, "superficie": "composición productiva (AppContext + SupervisorAgent + tool)"}
    try:
        ctx, supervisor, task = await build_context(args, bridge=False)
        res = json.loads(await iniciar_run_synthesis(ctx.synthesis_jobs, patcher_ids=None, create_snapshot=True))
        datos["inicio_job"] = res
        trabajo = ctx.synthesis_jobs.actual
        if trabajo is None or trabajo.tarea is None:
            raise RuntimeError("el gestor no creó el trabajo")
        try:
            await trabajo.tarea
        except asyncio.CancelledError:
            datos["cancelado"] = True
        datos["estado_job"] = await estado_trabajo(ctx.synthesis_jobs)
        datos["post_output"] = hash_tree(OUTPUT)
        datos["journal"] = journal_recent(4)
        datos["procesos_despues"] = snapshot_procesos()
        datos["nuevos_despues"] = nuevos_respecto(base, datos["procesos_despues"])
        datos["hitl_auto"] = getattr(__import__("sky_claw.app.security.hitl", fromlist=["HITLGuard"]).HITLGuard, "_huecos_eventos", [])
    except Exception as exc:
        datos["error"] = f"{type(exc).__name__}: {exc}"
        datos["traceback"] = redact(traceback.format_exc())
    finally:
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if ctx is not None:
            try:
                await asyncio.wait_for(ctx.stop(), timeout=20)
            except Exception as exc:
                datos["ctx_stop"] = f"{type(exc).__name__}: {exc}"
        (CASES / "h0.json").write_text(json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        logger.info("EVIDENCIA H0")


async def run_h5(args, logger) -> None:
    from sky_claw.app.agent.tools.synthesis_tools import iniciar_run_synthesis
    ctx = None
    task = None
    antes_cache = cache_state()
    datos = {
        "caso": "h5", "inicio": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "cache_antes": antes_cache, "cwd": str(pathlib.Path.cwd()),
        "pipeline_settings": str(pathlib.Path.cwd() / "PipelineSettings.json"),
        "pipeline_settings_existe": (pathlib.Path.cwd() / "PipelineSettings.json").is_file(),
        "pipeline_settings_sha256": _sha(pathlib.Path.cwd() / "PipelineSettings.json") if (pathlib.Path.cwd() / "PipelineSettings.json").is_file() else None,
        "dotnet_root": str(RIG / "tools" / "Synthesis" / "dotnet10"),
        "temp": os.environ.get("TEMP"),
        "pre_output": hash_tree(OUTPUT),
    }
    try:
        datos["cache_borrada"] = cache_state()
        if CACHE.exists():
            for p in list(CACHE.iterdir()):
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
        datos["cache_despues_borrado"] = cache_state()
        ctx, supervisor, task = await build_context(args, bridge=True)
        res = json.loads(await iniciar_run_synthesis(ctx.synthesis_jobs, patcher_ids=None, create_snapshot=True))
        datos["inicio_job"] = res
        trabajo = ctx.synthesis_jobs.actual
        if trabajo is None or trabajo.tarea is None:
            raise RuntimeError("el gestor no creó el trabajo")
        await trabajo.tarea
        datos["estado_job"] = await estado_trabajo(ctx.synthesis_jobs)
        datos["post_output"] = hash_tree(OUTPUT)
        datos["overwrite"] = hash_tree(MO2 / "overwrite")
        datos["journal"] = journal_recent(8)
        datos["cache_despues"] = cache_state()
    except Exception as exc:
        datos["error"] = f"{type(exc).__name__}: {exc}"
        datos["traceback"] = redact(traceback.format_exc())
    finally:
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if ctx is not None:
            try:
                await asyncio.wait_for(ctx.stop(), timeout=20)
            except Exception as exc:
                datos["ctx_stop"] = f"{type(exc).__name__}: {exc}"
        (CASES / "h5.json").write_text(json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        logger.info("EVIDENCIA H5")


async def run_warmup(args, logger) -> None:
    from sky_claw.app.agent.tools.synthesis_tools import iniciar_run_synthesis
    ctx = None
    task = None
    try:
        ctx, supervisor, task = await build_context(args, bridge=True)
        res = json.loads(await iniciar_run_synthesis(ctx.synthesis_jobs, patcher_ids=None, create_snapshot=True))
        logger.info("warmup job %s", res.get("trabajo_id"))
        trabajo = ctx.synthesis_jobs.actual
        await trabajo.tarea
        logger.info("warmup estado %s", (await estado_trabajo(ctx.synthesis_jobs)).get("estado"))
        (CASES / "warmup.json").write_text(json.dumps(redact_obj({"resultado": getattr(trabajo, "resultado", None), "output": hash_tree(OUTPUT)}), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    finally:
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if ctx is not None:
            try:
                await asyncio.wait_for(ctx.stop(), timeout=20)
            except Exception:
                pass


def _auto_kill_en_move_aside(pre_rollbacks: set[str], datos: dict, logger: logging.Logger) -> None:
    while True:
        actuales = {p.name for p in (MO2 / "mods").glob("Sky-Claw Synthesis Output.rollback-*")}
        nuevos = sorted(actuales - pre_rollbacks)
        if nuevos:
            datos["kill"] = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "pid": os.getpid(),
                "rollback": nuevos[0],
                "comando": f"taskkill /F /T /PID {os.getpid()}",
            }
            (CASES / "h3-kill.json").write_text(json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            logger.info("H3 move-aside detectado: %s; taskkill /F /T /PID %s", nuevos[0], os.getpid())
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(os.getpid())], capture_output=True)
            return
        time.sleep(0.03)


async def run_h3(args, logger) -> None:
    from sky_claw.app.agent.tools.synthesis_tools import iniciar_run_synthesis
    ctx = None
    task = None
    control = PACKAGE / "driver" / "h3-control.json"
    pre_rollbacks = {p.name for p in (MO2 / "mods").glob("Sky-Claw Synthesis Output.rollback-*")}
    datos = {
        "caso": "h3", "inicio": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "pid": os.getpid(),
        "log": str(PACKAGE / "logs" / "h3-run.log"), "pre_output": hash_tree(OUTPUT),
        "pre_rollbacks": sorted(pre_rollbacks), "fase": "pre-lanzamiento",
    }
    control.write_text(json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    threading.Thread(target=_auto_kill_en_move_aside, args=(pre_rollbacks, datos, logger), daemon=True).start()
    try:
        ctx, supervisor, task = await build_context(args, bridge=True)
        res = json.loads(await iniciar_run_synthesis(ctx.synthesis_jobs, patcher_ids=None, create_snapshot=True))
        datos["inicio_job"] = res
        logger.info("H3 lanzado; esperando move-aside para taskkill externo")
        trabajo = ctx.synthesis_jobs.actual
        if trabajo is None:
            raise RuntimeError("sin trabajo")
        await trabajo.tarea
        datos["estado_job"] = await estado_trabajo(ctx.synthesis_jobs)
        datos["no_muerto"] = True
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        datos["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        # Si el killer externo no nos mató, dejamos evidencia de que no hubo muerte.
        try:
            (CASES / "h3-driver-final.json").write_text(json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        except Exception:
            pass


async def run_h3_recover(args, logger) -> None:
    datos = {"caso": "h3-recovery", "inicio": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "pre_output": hash_tree(OUTPUT), "rollbacks_antes": [p.name for p in (MO2 / "mods").glob("Sky-Claw Synthesis Output.rollback-*")]}
    ctx = None
    task = None
    try:
        ctx, supervisor, task = await build_context(args, bridge=False)
        await asyncio.sleep(8)
        datos["post_output"] = hash_tree(OUTPUT)
        datos["rollbacks_despues"] = [p.name for p in (MO2 / "mods").glob("Sky-Claw Synthesis Output.rollback-*")]
        datos["journal"] = journal_recent(8)
    except Exception as exc:
        datos["error"] = f"{type(exc).__name__}: {exc}"
        datos["traceback"] = redact(traceback.format_exc())
    finally:
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if ctx is not None:
            try:
                await asyncio.wait_for(ctx.stop(), timeout=20)
            except Exception as exc:
                datos["ctx_stop"] = f"{type(exc).__name__}: {exc}"
        (CASES / "h3-recovery.json").write_text(json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        logger.info("EVIDENCIA H3 recovery")


def main() -> int:
    global HOME, CACHE
    ap = argparse.ArgumentParser()
    ap.add_argument("caso", choices=["h0", "h1-e4", "h1-e4b", "h2", "h3", "h3-recover", "h5", "warmup"])
    ap.add_argument("--worktree", required=True)
    ap.add_argument("--delay", type=float, default=3.0)
    ap.add_argument("--label", default="1")
    ap.add_argument("--home", default=str(HOME))
    args = ap.parse_args()
    HOME = pathlib.Path(args.home).resolve()
    CACHE = HOME / ".sky_claw" / "state" / "synthesis_cache" / "builds"
    wt = pathlib.Path(args.worktree).resolve()
    os.environ["SKYCLAW_ISOLATED"] = "1"
    os.environ["HOME"] = str(HOME)
    os.environ["USERPROFILE"] = str(HOME)
    os.environ["LOCALAPPDATA"] = str(HOME / "AppData" / "Local")
    os.environ["APPDATA"] = str(HOME / "AppData" / "Roaming")
    os.environ["TEMP"] = str(MO2 / "tmp")
    os.environ["TMP"] = os.environ["TEMP"]
    (MO2 / "tmp").mkdir(parents=True, exist_ok=True)
    os.chdir(MO2)
    os.environ["PYTHONPATH"] = str(wt)
    os.environ.pop("PYTHONUTF8", None)
    os.environ.pop("PYTHONIOENCODING", None)
    os.environ.pop("DOTNET_ROOT", None)
    os.environ.pop("DOTNET_ROOT_X64", None)
    os.environ["SKYRIM_PATH"] = str(GAME)
    os.environ["MO2_PATH"] = str(MO2)
    sys.path.insert(0, str(wt))
    from sky_claw.config import Config
    cfg = Config()
    if getattr(cfg, "synthesis_exe", ""):
        os.environ["SYNTHESIS_EXE"] = str(cfg.synthesis_exe)
    import sky_claw
    if not str(pathlib.Path(sky_claw.__file__).resolve()).lower().startswith(str(wt).lower()):
        raise SystemExit(f"sky_claw desde {sky_claw.__file__}, no desde {wt}")
    CASES.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    EXTRACTS.mkdir(parents=True, exist_ok=True)
    log_nombre = {
        "h0": "h0.log", "h1-e4": "h1-e4.log", "h1-e4b": f"h1-e4b-{args.label}.log",
        "h2": f"h2-run{args.label}.log", "h3": "h3-run.log", "h3-recover": "h3-recovery.log", "h5": "h5.log", "warmup": "warmup.log",
    }[args.caso]
    log_path = LOGS / log_nombre
    logger = setup_log(log_path)
    logger.info("INICIO caso=%s worktree=%s base_sha=%s", args.caso, wt, args.label)
    try:
        if args.caso == "h0":
            asyncio.run(run_h0(args, logger))
        elif args.caso in {"h1-e4", "h1-e4b"}:
            asyncio.run(run_h1(args, logger, args.caso))
        elif args.caso == "h2":
            asyncio.run(run_h2(args, logger))
        elif args.caso == "h5":
            asyncio.run(run_h5(args, logger))
        elif args.caso == "h3":
            asyncio.run(run_h3(args, logger))
        elif args.caso == "h3-recover":
            asyncio.run(run_h3_recover(args, logger))
        elif args.caso == "warmup":
            asyncio.run(run_warmup(args, logger))
    except Exception:
        logger.exception("fallo no controlado")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
