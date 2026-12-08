#!/usr/bin/env python3
"""Acción MANUAL de operador: verifica que no haya workers/jobs vivos y recién
entonces levanta la cuarentena del broker VFS.

NO es parte del driver de medición. Se ejecuta a mano, una sola vez, y deja
`logs/quarantine-verificacion.json` + `logs/quarantine-release.log`.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import pathlib
import socket
import sys
import time

RIG = pathlib.Path(r"G:\SkyClaw_R0_Rig_G\synthesis_20261205")
MO2 = RIG / "mo2"
HOME = RIG / "home"
PACKAGE = pathlib.Path(__file__).resolve().parent.parent
LOGS = PACKAGE / "logs"


def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--worktree", required=True)
    args = ap.parse_args()
    wt = pathlib.Path(args.worktree).resolve()
    os.environ["SKYCLAW_ISOLATED"] = "1"
    os.environ["HOME"] = str(HOME)
    os.environ["USERPROFILE"] = str(HOME)
    os.environ["LOCALAPPDATA"] = str(HOME / "AppData" / "Local")
    os.environ["APPDATA"] = str(HOME / "AppData" / "Roaming")
    os.environ["TEMP"] = str(MO2 / "tmp")
    os.environ["TMP"] = os.environ["TEMP"]
    os.chdir(MO2)
    sys.path.insert(0, str(wt))

    from sky_claw.config import Config
    from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker, vfs_instance_id

    instance_id = vfs_instance_id(MO2)
    state_dir = Config.DEFAULT_CONFIG_DIR / "vfs_bridge" / instance_id
    lock = state_dir / f".{instance_id}.lock"
    quarantine = state_dir / f".{instance_id}.quarantine"
    jobs_dir = state_dir / "jobs"
    lock_data = json.loads(lock.read_text(encoding="utf-8")) if lock.exists() else None

    import psutil
    nombres_worker = {
        "skyclawapp.exe", "modorganizer.exe", "dotnet.exe",
        "synthesis.bethesda.cli.exe", "skyclawsynthesisshim.exe",
    }
    procesos = []
    for p in psutil.process_iter(["pid", "name", "exe", "cmdline"]):
        try:
            i = p.info
            cmd = " ".join(i.get("cmdline") or [])
            exe = i.get("exe") or ""
            nombre = (i.get("name") or "").lower()
            if nombre in nombres_worker or "--vfs-worker" in cmd:
                procesos.append({"pid": p.pid, "nombre": i.get("name"), "exe": exe, "cmdline": cmd})
        except Exception:
            continue
    lock_pid = lock_data.get("pid") if isinstance(lock_data, dict) else None
    lock_vivo = bool(lock_pid) and psutil.pid_exists(int(lock_pid))
    jobs = [p.name for p in jobs_dir.iterdir()] if jobs_dir.is_dir() else []
    verificacion = {
        "ts": now(), "instance_id": instance_id, "lock": lock_data,
        "lock_pid_vivo": lock_vivo, "procesos_rig_vivos": procesos,
        "jobs_historicos": jobs, "quarantine_antes": quarantine.read_text(encoding="utf-8") if quarantine.exists() else None,
    }
    (LOGS / "quarantine-verificacion.json").write_text(
        json.dumps(verificacion, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if lock_vivo:
        (LOGS / "quarantine-release.log").write_text(
            json.dumps({"ts": now(), "resultado": "ABORTADO", "motivo": f"lock vivo pid {lock_pid}"}, indent=2) + "\n",
            encoding="utf-8")
        return 1
    if procesos:
        (LOGS / "quarantine-release.log").write_text(
            json.dumps({"ts": now(), "resultado": "ABORTADO", "motivo": "procesos vivos en el rig", "procesos": procesos}, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")
        return 1

    broker = VfsExecutionBroker(instance_id=instance_id, state_dir=state_dir)
    await broker.start()
    reason = broker.quarantine_reason
    evidencia = (f"operador lead 2026-12-08: lock {lock_pid} muerto; "
                 f"0 procesos SkyClaw/dotnet/CLI del rig; {len(jobs)} manifiestos históricos sin workers vivos")
    if reason is None:
        resultado = "sin cuarentena activa"
    else:
        await broker.release_quarantine(evidence=evidencia)
        resultado = "liberada"
    await broker.close()
    release = {
        "ts": now(), "resultado": resultado, "quarantine_reason_antes": reason,
        "evidencia": evidencia, "quarantine_despues_existe": quarantine.exists(),
        "lock_despues_existe": lock.exists(), "procesos_rig_vivos": procesos,
    }
    (LOGS / "quarantine-release.log").write_text(
        json.dumps(release, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (LOGS / "quarantine-verificacion.json").write_text(
        json.dumps({**verificacion, "release": release}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
