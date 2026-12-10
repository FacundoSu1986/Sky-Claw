#!/usr/bin/env python3
"""Verificación de OPERADOR antes de liberar la cuarentena del broker VFS (no es parte de la medición).

Sin ``--liberar`` solo inspecciona: lock de instancia (pid vivo), procesos ``--vfs-worker``/CLI/patchers vivos y,
por cada manifiesto de jobs, si su Job Object por nombre todavía existe. Cualquier error de inspección aborta (no
se libera a ciegas). Con ``--liberar --decision "<texto del operador>"`` libera SOLO si todo está limpio. Los logs
se AGREGAN (no se pisan): ``logs/cuarentena.jsonl``.
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import datetime as dt
import json
import os
import pathlib
import re
import sys
from ctypes import wintypes

RIG = pathlib.Path(r"G:\SkyClaw_R0_Rig_G\synthesis_20261205")
MO2 = RIG / "mo2"
HOME = RIG / "home"
PACKAGE = pathlib.Path(__file__).resolve().parent.parent
NOMBRES = ("synthesis.bethesda.cli", "skyclawsynthesisshim", "tofupatcher", "waterdoesdamage", "minimalpatcher")


def job_existe(nombre: str) -> bool:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k32.OpenJobObjectW.restype = wintypes.HANDLE
    h = k32.OpenJobObjectW(0x0004, False, nombre)
    if h:
        k32.CloseHandle(h)
        return True
    err = ctypes.get_last_error()
    if err == 2:
        return False
    raise OSError(err, f"OpenJobObjectW({nombre})")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--worktree", required=True)
    ap.add_argument("--liberar", action="store_true")
    ap.add_argument("--decision", default="")
    args = ap.parse_args()
    os.environ["SKYCLAW_ISOLATED"] = "1"
    for var in ("HOME", "USERPROFILE"):
        os.environ[var] = str(HOME)
    os.environ["LOCALAPPDATA"] = str(HOME / "AppData" / "Local")
    os.environ["APPDATA"] = str(HOME / "AppData" / "Roaming")
    os.environ["TEMP"] = os.environ["TMP"] = str(MO2 / "tmp")
    os.chdir(MO2)
    sys.path.insert(0, str(pathlib.Path(args.worktree).resolve()))
    import psutil

    from sky_claw.config import Config
    from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker, vfs_instance_id

    instance_id = vfs_instance_id(MO2)
    state_dir = Config.DEFAULT_CONFIG_DIR / "vfs_bridge" / instance_id
    lock = state_dir / f".{instance_id}.lock"
    quarantine = state_dir / f".{instance_id}.quarantine"
    fila: dict = {"ts": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "instance_id": instance_id}
    problemas = []
    try:
        lock_data = json.loads(lock.read_text(encoding="utf-8")) if lock.exists() else None
        fila["lock"] = lock_data
        lock_pid = lock_data.get("pid") if isinstance(lock_data, dict) else None
        if lock_pid and psutil.pid_exists(int(lock_pid)):
            problemas.append(f"lock de instancia con pid vivo {lock_pid}")
        vivos = []
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                argv = p.info.get("cmdline") or []
                nombre = (p.info.get("name") or "").lower()
            except Exception:  # noqa: BLE001
                continue
            if "--vfs-worker" in argv or any(n in nombre for n in NOMBRES):
                vivos.append({"pid": p.pid, "nombre": p.info.get("name")})
        fila["procesos_vivos"] = vivos
        if vivos:
            problemas.append(f"{len(vivos)} procesos del worker/CLI vivos")
        jobs = []
        jobs_dir = state_dir / "jobs"
        for m in sorted(jobs_dir.glob("*.json")) if jobs_dir.is_dir() else []:
            nombres = set(re.findall(r"Local\\\\SkyClawVfs-[0-9a-fA-F]+", m.read_text(encoding="utf-8")))
            for n in nombres:
                n = n.replace("\\\\", "\\")
                existe = job_existe(n)
                jobs.append({"manifiesto": m.name, "job": n, "existe": existe})
                if existe:
                    problemas.append(f"el Job {n} del manifiesto {m.name} todavía existe")
        fila["jobs_de_manifiestos"] = jobs
        fila["cuarentena"] = quarantine.read_text(encoding="utf-8") if quarantine.exists() else None
    except Exception as exc:  # noqa: BLE001
        problemas.append(f"error de inspección: {type(exc).__name__}: {exc}")
    fila["problemas"] = problemas
    fila["limpio"] = not problemas
    if args.liberar:
        if problemas:
            fila["liberacion"] = "ABORTADA: hay problemas"
        elif not args.decision.strip():
            fila["liberacion"] = "ABORTADA: falta --decision del operador"
        else:
            broker = VfsExecutionBroker(instance_id=instance_id, state_dir=state_dir)
            await broker.start()
            antes = broker.quarantine_reason
            if antes is None:
                fila["liberacion"] = "sin cuarentena activa"
            else:
                await broker.release_quarantine(evidence=f"operador: {args.decision.strip()}")
                fila["liberacion"] = "liberada"
            fila["cuarentena_antes"] = antes
            await broker.close()
            fila["cuarentena_despues_existe"] = quarantine.exists()
    (PACKAGE / "logs").mkdir(parents=True, exist_ok=True)
    with (PACKAGE / "logs" / "cuarentena.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(fila, ensure_ascii=False) + "\n")
    print(json.dumps(fila, indent=1, ensure_ascii=False))
    return 0 if not problemas else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
