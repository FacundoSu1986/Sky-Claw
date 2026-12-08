#!/usr/bin/env python3
"""Killer externo de H3: espera el move-aside y mata el driver con taskkill.

Uso:
  python h3_kill.py --control <paquete>/driver/h3-control.json --log <paquete>/logs/h3-run.log
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import time


def sha(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def tree(root: pathlib.Path) -> dict:
    if not root.is_dir():
        return {}
    return {p.relative_to(root).as_posix(): sha(p) for p in sorted(root.rglob("*")) if p.is_file()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--control", required=True)
    ap.add_argument("--log", default=None)
    ap.add_argument("--timeout", type=float, default=300)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    control = json.loads(pathlib.Path(args.control).read_text(encoding="utf-8"))
    rig = pathlib.Path(r"G:\SkyClaw_R0_Rig_G\synthesis_20261205")
    out = pathlib.Path(args.out)
    package = out.parent.parent if out.parent.name == "cases" else out.parent
    (package / "extracts").mkdir(parents=True, exist_ok=True)
    mods = rig / "mo2" / "mods"
    pre_rollbacks = {p.name for p in mods.glob("Sky-Claw Synthesis Output.rollback-*")}
    limite = time.time() + args.timeout
    linea = None
    nuevo_rollback = None
    while time.time() < limite:
        actuales = {p.name for p in mods.glob("Sky-Claw Synthesis Output.rollback-*")}
        nuevos = sorted(actuales - pre_rollbacks)
        if nuevos:
            nuevo_rollback = nuevos[0]
            linea = f"nuevo rollback: {nuevo_rollback}"
            break
        time.sleep(0.03)
    datos = {
        "caso": "h3-kill",
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "control": control,
        "linea_move_aside": linea,
        "nuevo_rollback": nuevo_rollback,
        "driver_pid": control.get("pid"),
        "kill": None,
        "pre_output": control.get("pre_output"),
        "rollbacks": sorted(p.name for p in mods.glob("Sky-Claw Synthesis Output.rollback-*")),
        "post_output": tree(mods / "Sky-Claw Synthesis Output"),
        "post_rollbacks": {},
    }
    if not linea:
        datos["error"] = "no se vio move-aside en el timeout"
        out.write_text(json.dumps(datos, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return 2
    t0 = time.time()
    driver_pid = control.get("pid")
    try:
        import psutil
        for p in psutil.process_iter(["pid", "cmdline"]):
            cmd = " ".join(p.info.get("cmdline") or [])
            if "huecos_driver.py" in cmd and " h3 " in f" {cmd} ":
                driver_pid = p.pid
                break
    except Exception:
        pass
    datos["driver_pid_efectivo"] = driver_pid
    try:
        proc = subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(driver_pid)],
            capture_output=True, text=True, errors="replace", timeout=30,
        )
        datos["kill"] = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "rc": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}
    except Exception as exc:  # noqa: BLE001
        datos["kill"] = {"error": f"{type(exc).__name__}: {exc}"}
    time.sleep(3)
    for rb in sorted(mods.glob("Sky-Claw Synthesis Output.rollback-*")):
        datos["post_rollbacks"][rb.name] = tree(rb)
    datos["post_output"] = tree(mods / "Sky-Claw Synthesis Output")
    db = rig / "home" / ".sky_claw" / "state" / "locks" / "journal.db"
    copia = package / "extracts" / "h3-journal.db"
    if db.exists():
        shutil.copy2(db, copia)
        datos["journal_copy"] = str(copia)
        con = sqlite3.connect(f"file:{copia.as_posix()}?mode=ro", uri=True)
        try:
            datos["journal_tx"] = [
                dict(zip(["tx", "status", "created_at", "committed_at", "owner_pid"], row))
                for row in con.execute("select transaction_id,status,created_at,committed_at,owner_pid from transactions order by transaction_id desc limit 8")
            ]
        finally:
            con.close()
    datos["kill_elapsed_s"] = round(time.time() - t0, 3)
    out.write_text(json.dumps(datos, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
