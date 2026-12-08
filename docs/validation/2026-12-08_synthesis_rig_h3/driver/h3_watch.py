#!/usr/bin/env python3
"""Watcher externo de H3-kill: detecta el move-aside y mata el árbol del driver.

No construye AppContext. Escribe cases/h3-kill.json después de la muerte dura,
con el estado de la raíz, el backup único, el journal y el lock.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import pathlib
import re
import sqlite3
import subprocess
import sys
import time
import traceback

RIG = pathlib.Path(r"G:\SkyClaw_R0_Rig_G\synthesis_20261205")
MO2 = RIG / "mo2"
OUTPUT = MO2 / "mods" / "Sky-Claw Synthesis Output"
LOCK_DB = RIG / "home" / ".sky_claw" / "state" / "locks" / "locks.db"
JOURNAL_DB = RIG / "home" / ".sky_claw" / "state" / "locks" / "journal.db"
RELEVANTES = {
    "dotnet.exe", "msbuild.exe", "vbcscompiler.exe", "csc.exe",
    "synthesis.bethesda.cli.exe", "skyclawsynthesisshim.exe",
    "tofupatcher.exe", "waterdoesdamagepatcher.exe", "minimalpatcher.exe",
    "modorganizer.exe", "skyclawapp.exe",
}


def sha(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def tree(root: pathlib.Path) -> dict[str, str]:
    if not root.is_dir():
        return {}
    return {p.relative_to(root).as_posix(): sha(p) for p in sorted(root.rglob("*")) if p.is_file()}


def stats(root: pathlib.Path) -> dict:
    if not root.exists():
        return {"existe": False, "archivos": 0, "bytes": 0, "vacio": True}
    files = [p for p in root.rglob("*") if p.is_file()]
    return {"existe": True, "archivos": len(files), "bytes": sum(p.stat().st_size for p in files), "vacio": len(files) == 0}


def nonce(n: str) -> int | None:
    m = re.search(r"\.rollback-(\d+)$", n)
    return int(m.group(1)) if m else None


def iso(ts: float | None) -> str | None:
    return dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds") if ts is not None else None


def lock() -> dict | None:
    if not LOCK_DB.exists():
        return None
    con = sqlite3.connect(f"file:{LOCK_DB.as_posix()}?mode=ro", uri=True)
    try:
        row = con.execute("select resource_id,agent_id,acquired_at,expires_at from resource_locks where resource_id='Synthesis.esp'").fetchone()
    finally:
        con.close()
    if not row:
        return None
    ahora = time.time()
    return {"resource_id": row[0], "agent_id": row[1], "acquired_at": row[2],
            "acquired_at_local": iso(row[2]), "expires_at": row[3],
            "expires_at_local": iso(row[3]), "is_expired": ahora >= row[3],
            "now": ahora, "now_local": iso(ahora)}


def journal() -> list[dict]:
    if not JOURNAL_DB.exists():
        return []
    con = sqlite3.connect(f"file:{JOURNAL_DB.as_posix()}?mode=ro", uri=True)
    try:
        rows = con.execute("select transaction_id,status,description,created_at,committed_at,rolled_back_at,owner_pid "
                           "from transactions order by transaction_id desc limit 6").fetchall()[::-1]
        out = []
        for r in rows:
            ent = con.execute("select id,status,operation_type,target_path,snapshot_path,rolled_back "
                              "from journal_entries where transaction_id=? order by id", (r[0],)).fetchall()
            out.append({"tx": r[0], "status": r[1], "description": r[2], "created_at": r[3],
                        "committed_at": r[4], "rolled_back_at": r[5], "owner_pid": r[6],
                        "entries": [{"id": e[0], "status": e[1], "operation_type": e[2],
                                     "target_path": e[3], "snapshot_path": e[4], "rolled_back": e[5]} for e in ent]})
        return out
    finally:
        con.close()


def procesos() -> list[dict]:
    import psutil
    out = []
    for p in psutil.process_iter(["pid", "ppid", "name", "exe", "cmdline"]):
        try:
            i = p.info
            name = (i.get("name") or "").lower()
            cmd = " ".join(i.get("cmdline") or [])
            if name in RELEVANTES or "synthesis" in name or "skyclaw" in name or "--vfs-worker" in cmd:
                out.append({"pid": p.pid, "ppid": i.get("ppid"), "nombre": i.get("name"),
                            "exe": i.get("exe"), "cmdline": cmd})
        except Exception:
            continue
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--control", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--timeout", type=float, default=900)
    args = ap.parse_args()
    control_path = pathlib.Path(args.control)
    out = pathlib.Path(args.out)
    limite = time.time() + args.timeout
    while time.time() < limite and not control_path.exists():
        time.sleep(0.05)
    if not control_path.exists():
        out.write_text(json.dumps({"caso": "h3-kill", "error": "sin control"}, indent=2) + "\n", encoding="utf-8")
        return 2
    control = json.loads(control_path.read_text(encoding="utf-8"))
    pre = {r["nombre"] for r in control.get("pre_rollbacks", [])}
    driver_pid = int(control["pid"])
    nuevo = None
    while time.time() < limite:
        actuales = {p.name for p in (MO2 / "mods").iterdir()
                    if p.is_dir() and p.name.startswith(OUTPUT.name + ".rollback-")}
        diff = sorted(actuales - pre)
        if diff:
            nuevo = diff[0]
            break
        time.sleep(0.025)
    datos = {"caso": "h3-kill", "control": control, "nuevo_backup": nuevo,
             "kill": None, "pre_output": control.get("pre_output")}
    if nuevo is None:
        datos["error"] = "timeout sin move-aside"
    else:
        ts = time.time()
        datos["kill"] = {"ts": iso(ts), "ts_epoch": ts, "driver_pid": driver_pid,
                          "comando": f"taskkill /F /T /PID {driver_pid}"}
        try:
            r = subprocess.run(["taskkill", "/F", "/T", "/PID", str(driver_pid)],
                               capture_output=True, text=True, timeout=30)
            datos["kill"]["rc"] = r.returncode
            datos["kill"]["stdout"] = r.stdout
            datos["kill"]["stderr"] = r.stderr
        except Exception as exc:
            datos["kill"]["error"] = f"{type(exc).__name__}: {exc}"
        time.sleep(2.0)
        rb = MO2 / "mods" / nuevo
        datos.update({
            "post_root": stats(OUTPUT), "post_root_tree": tree(OUTPUT),
            "backup": {"nombre": nuevo, "nonce": nonce(nuevo), "stats": stats(rb), "tree": tree(rb),
                       "synthesis_esp_sha256": sha(rb / "Synthesis.esp") if (rb / "Synthesis.esp").is_file() else None},
            "rollbacks": [{"nombre": p.name, "stats": stats(p), "tree": tree(p),
                           "synthesis_esp_sha256": sha(p / "Synthesis.esp") if (p / "Synthesis.esp").is_file() else None}
                          for p in sorted((MO2 / "mods").iterdir())
                          if p.is_dir() and p.name.startswith(OUTPUT.name + ".rollback-")],
            "lock": lock(), "journal": journal(), "procesos": procesos(),
            "driver_vivo": __import__("psutil").pid_exists(driver_pid),
        })
    out.write_text(json.dumps(datos, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
