#!/usr/bin/env python3
"""Driver de re-medición H3/U-08 (rig Synthesis 2026-12-08).

Casos: p0, p1, h3-kill, h3-control, h3-recover, cierre.
- H3-kill usa el worktree candidato y un watcher externo (h3_watch.py) que
  detecta el backup move-aside nuevo y mata el árbol del driver con taskkill /F /T.
- H3-control y H3-recover levantan SOLO AppContext (bridge=False) y esperan a que
  `start_full` termine; el log del producto va a logs/<caso>-producto.log.
- No se usa force_release ni release_quarantine. Si el broker está en cuarentena,
  el driver falla y lo reporta.
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import datetime as dt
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
import time
import traceback
from ctypes import wintypes

RIG = pathlib.Path(r"G:\SkyClaw_R0_Rig_G\synthesis_20261205")
HOME = RIG / "home"
MO2 = RIG / "mo2"
GAME = RIG / "game"
OUTPUT = MO2 / "mods" / "Sky-Claw Synthesis Output"
LOCKS_DB = HOME / ".sky_claw" / "state" / "locks" / "locks.db"
JOURNAL_DB = HOME / ".sky_claw" / "state" / "locks" / "journal.db"
CACHE = HOME / ".sky_claw" / "state" / "synthesis_cache" / "builds"
PERFIL = "SynthesisRig"
ARCHIVO = RIG / "_archivo_h3_20261208"
PACKAGE = pathlib.Path(__file__).resolve().parent.parent
CASES = PACKAGE / "cases"
LOGS = PACKAGE / "logs"
EXTRACTS = PACKAGE / "extracts"
FE9B = "fe9b7b8a9ef8d25eaae625abb161f7772d1d1b8461fdb27f307280ffb0625275"
LOCK_RESOURCE = "Synthesis.esp"
RELEVANTES = {
    "dotnet.exe", "msbuild.exe", "vbcscompiler.exe", "csc.exe",
    "synthesis.bethesda.cli.exe", "skyclawsynthesisshim.exe",
    "tofupatcher.exe", "waterdoesdamagepatcher.exe", "minimalpatcher.exe",
    "modorganizer.exe", "skyclawapp.exe",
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
    if isinstance(obj, (list, tuple)):
        return [redact_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {redact(k): redact_obj(v) for k, v in obj.items()}
    return obj


class RedactFormatter(logging.Formatter):
    def format(self, record):
        return redact(super().format(record))


class RedactingFileHandler(logging.FileHandler):
    def __init__(self, path, level=logging.DEBUG):
        super().__init__(path, encoding="utf-8")
        self.setLevel(level)
        self.setFormatter(RedactFormatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))


class ProductFilter(logging.Filter):
    def filter(self, record):
        return record.name.startswith("sky_claw") or record.name.startswith("SkyClaw")


def setup_log(destino: pathlib.Path, producto: pathlib.Path) -> logging.Logger:
    logger = logging.getLogger("h3")
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    logger.propagate = False
    logger.addHandler(RedactingFileHandler(destino))

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    ph = RedactingFileHandler(producto, level=logging.DEBUG)
    ph.addFilter(ProductFilter())
    root.addHandler(ph)
    return logger


def _sha(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def hash_tree(root: pathlib.Path) -> dict[str, str]:
    if not root.is_dir():
        return {}
    return {p.relative_to(root).as_posix(): _sha(p) for p in sorted(root.rglob("*")) if p.is_file()}


def stats(root: pathlib.Path) -> dict:
    if not root.exists():
        return {"existe": False, "archivos": 0, "bytes": 0, "vacio": True}
    files = [p for p in root.rglob("*") if p.is_file()]
    return {"existe": True, "archivos": len(files), "bytes": sum(p.stat().st_size for p in files), "vacio": len(files) == 0}


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def now_local() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def nonce(name: str) -> int | None:
    m = re.search(r"\.rollback-(\d+)$", name)
    return int(m.group(1)) if m else None


def rollbacks() -> list[dict]:
    if not (MO2 / "mods").is_dir():
        return []
    out = []
    for p in sorted((MO2 / "mods").iterdir()):
        if p.is_dir() and p.name.startswith(OUTPUT.name + ".rollback-"):
            tree = hash_tree(p)
            esp = p / "Synthesis.esp"
            out.append({
                "nombre": p.name,
                "nonce": nonce(p.name),
                "archivos": len(tree),
                "bytes": sum((p / k).stat().st_size for k in tree),
                "vacio": len(tree) == 0,
                "synthesis_esp_sha256": _sha(esp) if esp.is_file() else None,
                "synthesis_esp_bytes": esp.stat().st_size if esp.is_file() else None,
                "tree": tree,
            })
    return out


def journal_rows(limit: int = 8, ids: list[int] | None = None) -> list[dict]:
    if not JOURNAL_DB.exists():
        return []
    con = sqlite3.connect(f"file:{JOURNAL_DB.as_posix()}?mode=ro", uri=True)
    try:
        if ids:
            q = "select transaction_id,status,description,created_at,committed_at,rolled_back_at,owner_pid from transactions where transaction_id in (%s) order by transaction_id" % ",".join("?" * len(ids))
            rows = con.execute(q, ids).fetchall()
        else:
            rows = con.execute(
                "select transaction_id,status,description,created_at,committed_at,rolled_back_at,owner_pid "
                "from transactions order by transaction_id desc limit ?", (limit,)
            ).fetchall()[::-1]
        out = []
        for f in rows:
            entries = con.execute(
                "select id,status,operation_type,target_path,snapshot_path,rolled_back from journal_entries "
                "where transaction_id=? order by id", (f[0],)
            ).fetchall()
            out.append({
                "tx": f[0], "status": f[1], "description": f[2], "created_at": f[3],
                "committed_at": f[4], "rolled_back_at": f[5], "owner_pid": f[6],
                "entries": [{"id": e[0], "status": e[1], "operation_type": e[2],
                             "target_path": redact(e[3]), "snapshot_path": redact(e[4]),
                             "rolled_back": e[5]} for e in entries],
            })
        return out
    except Exception as exc:
        return [{"error": redact(f"{type(exc).__name__}: {exc}")}]
    finally:
        con.close()


def journal_text(caso: str, ids: list[int] | None = None) -> pathlib.Path:
    path = EXTRACTS / f"journal-{caso}.json"
    path.write_text(json.dumps(redact_obj(journal_rows(ids=ids)), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def lock_readonly() -> dict | None:
    if not LOCKS_DB.exists():
        return None
    con = sqlite3.connect(f"file:{LOCKS_DB.as_posix()}?mode=ro", uri=True)
    try:
        row = con.execute(
            "select resource_id,agent_id,acquired_at,expires_at from resource_locks where resource_id=?",
            (LOCK_RESOURCE,)
        ).fetchone()
    finally:
        con.close()
    if row is None:
        return None
    now = time.time()
    return {
        "resource_id": row[0], "agent_id": row[1],
        "acquired_at": row[2], "acquired_at_local": iso(row[2]),
        "expires_at": row[3], "expires_at_local": iso(row[3]),
        "is_expired": now >= row[3], "now": now, "now_local": iso(now),
        "remaining_s": max(0.0, row[3] - now),
    }


async def lock_info_product() -> dict | None:
    """Lee get_lock_info() real del producto, sin adquirir ni liberar nada."""
    from sky_claw.app.db.locks import DistributedLockManager
    mgr = DistributedLockManager(LOCKS_DB)
    await mgr.initialize()
    try:
        info = await mgr.get_lock_info(LOCK_RESOURCE)
    finally:
        await mgr.close()
    if info is None:
        return None
    return {
        "resource_id": info.resource_id, "agent_id": info.agent_id,
        "acquired_at": info.acquired_at, "acquired_at_local": iso(info.acquired_at),
        "expires_at": info.expires_at, "expires_at_local": iso(info.expires_at),
        "is_expired": info.is_expired, "now": time.time(), "now_local": now_local(),
        "remaining_s": max(0.0, info.expires_at - time.time()),
    }


def fs_type(path: pathlib.Path) -> dict:
    drive = path.drive or "?"
    out = {"unidad": drive}
    try:
        r = subprocess.run(["fsutil", "fsinfo", "volumeinfo", drive], capture_output=True, text=True, timeout=10)
        out["fsutil_rc"] = r.returncode
        out["fsutil"] = redact((r.stdout or "") + (r.stderr or ""))[:2000]
    except Exception as exc:
        out["fsutil_error"] = f"{type(exc).__name__}: {exc}"
    # API sin privilegios
    try:
        vol = ctypes.create_unicode_buffer(261)
        fsname = ctypes.create_unicode_buffer(261)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ok = k32.GetVolumePathNameW(str(path), vol, 261)
        if ok:
            ok2 = k32.GetVolumeInformationW(vol.value, None, 0, None, None, None, fsname, 261)
            out["volumen"] = vol.value
            out["filesystem"] = fsname.value if ok2 else None
            out["api_ok"] = bool(ok2)
        else:
            out["api_error"] = ctypes.get_last_error()
    except Exception as exc:
        out["api_exception"] = f"{type(exc).__name__}: {exc}"
    return out


def process_snapshot() -> list[dict]:
    import psutil
    out = []
    for p in psutil.process_iter(["pid", "ppid", "name", "exe", "cmdline", "create_time"]):
        try:
            i = p.info
            name = (i.get("name") or "").lower()
            cmd = " ".join(i.get("cmdline") or []).lower()
            if name in RELEVANTES or "synthesis" in name or "skyclaw" in name or "--vfs-worker" in cmd:
                out.append({"pid": p.pid, "ppid": i.get("ppid"), "nombre": redact(i.get("name") or ""),
                            "exe": redact(i.get("exe") or ""), "cmdline": redact(" ".join(i.get("cmdline") or []))})
        except Exception:
            continue
    return out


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
        raise OSError(ctypes.get_last_error(), f"OpenJobObjectW falló para {nombre_job}")
    try:
        info = Lista()
        ret = wintypes.DWORD()
        if not k32.QueryInformationJobObject(h, 3, ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(ret)):
            raise OSError(ctypes.get_last_error(), f"QueryInformationJobObject falló para {nombre_job}")
        return [int(info.pids[i]) for i in range(info.en_lista) if info.pids[i]]
    finally:
        k32.CloseHandle(h)


HITL_PATCHED = False


async def build_context(args, bridge: bool):
    global HITL_PATCHED
    from sky_claw.app.gui._bootloader import SupervisorAgent
    from sky_claw.app_context import start_full
    from sky_claw.__main__ import _parse_args
    from sky_claw.local.auto_detect import run_off_loop
    from sky_claw.app.core.cutover_admission import evaluar_admision
    from sky_claw.app.security.hitl import HITLGuard, Decision

    if not HITL_PATCHED:
        async def _aprobar(self, request_id=None, reason="", url=None, detail="", category="scope", timeout=None):
            HITLGuard._h3_eventos.append({"category": category, "reason": reason})
            return Decision.APPROVED
        HITLGuard._h3_eventos = []
        HITLGuard.request_approval = _aprobar
        HITL_PATCHED = True

    argv = ["--mode", "gui", "--mo2-root", str(MO2), "--skyrim-path", str(GAME), "--profile", PERFIL]
    ns = _parse_args(argv)
    ctx = await start_full(ns)
    if ctx.synthesis_jobs is None:
        raise RuntimeError("AppContext no expuso synthesis_jobs")
    if bridge:
        if ctx.vfs_broker is None:
            raise RuntimeError("vfs_broker ausente")
        reason = getattr(ctx.vfs_broker, "quarantine_reason", None)
        if reason:
            raise RuntimeError(f"broker VFS en cuarentena: {reason}")
        print("ABRIR_MO2_AHORA", flush=True)
        await ctx.vfs_broker.wait_until_ready(timeout=600)
        print("BRIDGE_CONECTADO", flush=True)

    admision = await run_off_loop(evaluar_admision)
    admision.exigir()
    supervisor = SupervisorAgent(
        admision_del_cutover=admision, profile_name=ctx.mo2_profile, hitl_guard=ctx.hitl,
        lifecycle=ctx.lifecycle.manager, path_validator=ctx.sandbox_validator,
        mo2_install_dir=ctx.mo2_install_dir, gateway=ctx.network.gateway,
        stage9_coordination=ctx.stage9_coordination, dyndolod_workspace=ctx.dyndolod_workspace,
        dyndolod_spawn_strategy=ctx.dyndolod_spawn_strategy, synthesis_cableado=ctx.synthesis_cableado,
        grass_vfs_broker=ctx.vfs_broker, loot_runner=ctx.vfs_loot_runner, require_vfs=True,
        patch_advisor_llm=ctx.make_patch_advisor_llm(),
    )
    task = asyncio.create_task(supervisor.start())
    try:
        await asyncio.wait_for(supervisor.esperar_listo(), timeout=60)
        listo = True
    except TimeoutError:
        listo = False
    ctx.publicar_entrada_de_synthesis(supervisor)
    print(f"SUPERVISOR_LISTO={listo}", flush=True)
    return ctx, supervisor, task


async def run_h3_kill(args, logger) -> None:
    from sky_claw.app.agent.tools.synthesis_tools import iniciar_run_synthesis
    ctx = None
    task = None
    control = PACKAGE / "driver" / "h3-control.json"
    datos = {
        "caso": "h3-kill", "inicio": now_local(), "pid": os.getpid(),
        "worktree": str(args.worktree), "home": str(HOME),
        "pre_output": hash_tree(OUTPUT), "pre_rollbacks": rollbacks(),
        "pre_root": stats(OUTPUT), "lock_previo": lock_readonly(),
        "estado": "pre-lanzamiento",
    }
    control.write_text(json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    logger.info("H3-kill control escrito pid=%s", os.getpid())
    try:
        ctx, supervisor, task = await build_context(args, bridge=True)
        if not OUTPUT.is_dir() or not (OUTPUT / "Synthesis.esp").is_file():
            raise RuntimeError("output previo ausente antes de lanzar")
        datos["estado"] = "lanzando"
        control.write_text(json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        res = json.loads(await iniciar_run_synthesis(ctx.synthesis_jobs, patcher_ids=None, create_snapshot=True))
        datos["inicio_job"] = res
        logger.info("H3-kill job %s; esperando move-aside", res.get("trabajo_id"))
        trabajo = ctx.synthesis_jobs.actual
        if trabajo is None or trabajo.tarea is None:
            raise RuntimeError("el gestor no creó el trabajo")
        await trabajo.tarea
        datos["estado"] = "terminado_sin_kill"
        from sky_claw.app.agent.tools.synthesis_tools import synthesis_status
        datos["status"] = json.loads(await synthesis_status(ctx.synthesis_jobs))
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        datos["error"] = redact(f"{type(exc).__name__}: {exc}")
    finally:
        (CASES / "h3-driver-final.json").write_text(
            json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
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
                logger.info("ctx.stop: %s", exc)


async def run_recover(caso: str, args, logger) -> None:
    from sky_claw.app_context import start_full
    from sky_claw.__main__ import _parse_args
    lock_antes = await lock_info_product()
    datos = {
        "caso": caso, "inicio": now_local(), "home": str(HOME),
        "lock_antes": lock_antes, "pre_output": hash_tree(OUTPUT),
        "pre_root": stats(OUTPUT), "rollbacks_antes": rollbacks(),
    }
    control = PACKAGE / "driver" / f"{caso}-control.json"
    control.write_text(json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if caso == "h3-control" and (lock_antes is None or lock_antes.get("is_expired")):
        datos["error"] = "H3-control requiere lock vivo; no hay lock vivo"
        (CASES / f"{caso}.json").write_text(json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return
    if caso == "h3-recover":
        if lock_antes is not None and not lock_antes["is_expired"]:
            objetivo = lock_antes["expires_at"] + 30
            logger.info("H3-recover esperando vencimiento+30 s hasta %s", iso(objetivo))
            while time.time() < objetivo:
                await asyncio.sleep(min(2.0, max(0.1, objetivo - time.time())))
            lock_antes = await lock_info_product()
            datos["lock_antes_de_arrancar"] = lock_antes
    ctx = None
    try:
        ns = _parse_args(["--mode", "gui", "--mo2-root", str(MO2), "--skyrim-path", str(GAME), "--profile", PERFIL])
        ctx = await start_full(ns)
        datos["arranque_terminado"] = now_local()
        # AppContext.start_full retorna cuando el arranque terminó; el log del
        # producto ya contiene el veredicto del reconciliador.
        if ctx.vfs_broker is not None and getattr(ctx.vfs_broker, "quarantine_reason", None):
            datos["error"] = f"broker VFS en cuarentena: {ctx.vfs_broker.quarantine_reason}"
        datos["post_output"] = hash_tree(OUTPUT)
        datos["post_root"] = stats(OUTPUT)
        datos["rollbacks_despues"] = rollbacks()
        datos["journal"] = journal_rows(limit=6)
        datos["lock_despues"] = await lock_info_product()
    except Exception as exc:
        datos["error"] = redact(f"{type(exc).__name__}: {exc}")
        datos["traceback"] = redact(traceback.format_exc())
    finally:
        if ctx is not None:
            try:
                await asyncio.wait_for(ctx.stop(), timeout=20)
            except Exception as exc:
                datos["ctx_stop"] = redact(f"{type(exc).__name__}: {exc}")
        (CASES / f"{caso}.json").write_text(json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        journal_text(caso)
        logger.info("EVIDENCIA %s", caso)


def run_p0(args, logger) -> None:
    datos = {
        "caso": "p0-inventario", "ts": now_local(), "rig": str(RIG),
        "fs_rig": fs_type(RIG), "fs_temp": fs_type(pathlib.Path(os.environ.get("TEMP", MO2 / "tmp"))),
        "lock": lock_readonly(), "root": stats(OUTPUT), "root_tree": hash_tree(OUTPUT),
        "rollbacks": rollbacks(), "journal_tx29_33": journal_rows(ids=[29, 30, 31, 32, 33]),
        "procesos": process_snapshot(),
    }
    (CASES / "p0-inventario.json").write_text(
        json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    journal_text("p0", ids=[29, 30, 31, 32, 33])
    logger.info("P0 inventario escrito; rollbacks=%d", len(datos["rollbacks"]))


def _copiar_y_verificar(src: pathlib.Path, dst: pathlib.Path) -> dict:
    if dst.exists():
        raise RuntimeError(f"snapshot ya existe: {dst}")
    shutil.copytree(src, dst)
    antes, despues = hash_tree(src), hash_tree(dst)
    if antes != despues:
        raise RuntimeError(f"snapshot no coincide para {src}")
    return {"origen": src.name, "destino": dst.name, "archivos": len(antes), "tree": antes}


def run_p1(args, logger) -> None:
    datos = {"caso": "p1-estado-inicial", "ts": now_local(), "archivo": str(ARCHIVO),
             "root_antes": stats(OUTPUT), "rollbacks_antes": rollbacks(), "lock_antes": lock_readonly(),
             "acciones": []}
    if ARCHIVO.exists():
        raise RuntimeError(f"archivo ya existe: {ARCHIVO}")
    (ARCHIVO / "snapshot").mkdir(parents=True, exist_ok=False)
    items = sorted((MO2 / "mods").glob(OUTPUT.name + "*"))
    for src in items:
        datos["acciones"].append({"copiar": _copiar_y_verificar(src, ARCHIVO / "snapshot" / src.name)})
    rbs = [p for p in items if p.is_dir() and p.name.startswith(OUTPUT.name + ".rollback-")]
    elegido = None
    candidatos = []
    for p in rbs:
        esp = p / "Synthesis.esp"
        if esp.is_file() and _sha(esp) == FE9B:
            candidatos.append(p)
    if candidatos:
        elegido = max(candidatos, key=lambda p: nonce(p.name) or 0)
        datos["elegido"] = elegido.name
        if OUTPUT.exists():
            if any(OUTPUT.iterdir()):
                raise RuntimeError("la raíz no está vacía; no se puede restaurar con rename")
            OUTPUT.rmdir()
            datos["acciones"].append({"rmdir": str(OUTPUT)})
        elegido.rename(OUTPUT)
        datos["acciones"].append({"rename": {"desde": elegido.name, "a": str(OUTPUT)}})
    for p in rbs:
        if elegido is not None and p == elegido:
            continue
        dst = ARCHIVO / "rollbacks" / p.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            raise RuntimeError(f"archivo rollback ya existe: {dst}")
        shutil.move(str(p), str(dst))
        datos["acciones"].append({"mover": {"desde": p.name, "a": str(dst)}})
    datos["root_despues"] = stats(OUTPUT)
    datos["root_tree_despues"] = hash_tree(OUTPUT)
    datos["rollbacks_despues"] = rollbacks()
    datos["lock_despues"] = lock_readonly()
    if datos["rollbacks_despues"]:
        datos["error"] = "quedaron rollbacks en mods"
    if not (OUTPUT / "Synthesis.esp").is_file() or _sha(OUTPUT / "Synthesis.esp") != FE9B:
        datos["error"] = "raíz sin Synthesis.esp fe9b"
    if datos["lock_despues"] is not None and not datos["lock_despues"]["is_expired"]:
        datos["error"] = "lock vivo"
    (CASES / "p1-estado-inicial.json").write_text(
        json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    logger.info("P1 estado inicial; rollbacks=%d error=%s", len(datos["rollbacks_despues"]), datos.get("error"))


async def run_cierre(args, logger) -> None:
    datos = {
        "caso": "cierre", "ts": now_local(),
        "root": stats(OUTPUT), "root_tree": hash_tree(OUTPUT),
        "rollbacks": rollbacks(), "lock": await lock_info_product(),
        "procesos": process_snapshot(), "archivo": stats(ARCHIVO),
    }
    (CASES / "cierre.json").write_text(
        json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    journal_text("cierre")
    logger.info("CIERRE")


def main() -> int:
    global HOME, CACHE
    ap = argparse.ArgumentParser()
    ap.add_argument("caso", choices=["p0", "p1", "h3-kill", "h3-control", "h3-recover", "cierre"])
    ap.add_argument("--worktree", required=True)
    ap.add_argument("--home", default=str(HOME))
    ap.add_argument("--label", default="1")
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
    logger = setup_log(LOGS / f"{args.caso}.log", LOGS / f"{args.caso}-producto.log")
    logger.info("INICIO caso=%s worktree=%s home=%s", args.caso, wt, HOME)
    try:
        if args.caso == "p0":
            run_p0(args, logger)
        elif args.caso == "p1":
            run_p1(args, logger)
        elif args.caso == "h3-kill":
            asyncio.run(run_h3_kill(args, logger))
        elif args.caso in {"h3-control", "h3-recover"}:
            asyncio.run(run_recover(args.caso, args, logger))
        elif args.caso == "cierre":
            asyncio.run(run_cierre(args, logger))
    except Exception:
        logger.exception("fallo no controlado")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
