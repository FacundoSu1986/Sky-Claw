"""Observador de imports del Python privado; no reemplaza funciones del worker."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from types import CodeType

ROOT = Path("C:/SkyClaw_Spike_Sandbox/mo2-joblist-20261113-01/chain-integral-20261114-01")


def install() -> None:
    if os.environ.get("COMPUTERNAME") != "MO2-AUDIT":
        raise RuntimeError("instrumentación exclusiva de VM")
    directory = ROOT / "import-audit"
    directory.mkdir(exist_ok=True)
    (directory / (str(os.getpid()) + ".json")).write_text(
        json.dumps({"executable": sys.executable, "argv": sys.argv, "sys_path": sys.path}), encoding="utf-8"
    )
    observed: set[str] = set()
    # La fuente se materializa sin caches; los procesos no deben generar nuevos
    # caches propios del ensayo como evidencia de código ejecutado.
    sys.dont_write_bytecode = True

    def audit(event: str, args: tuple[object, ...]) -> None:
        if event != "exec" or not args or not isinstance(args[0], CodeType):
            return
        filename = args[0].co_filename
        if "sky_claw" not in filename.replace("\\", "/").split("/") or filename in observed:
            return
        path = Path(filename).resolve()
        if not path.is_relative_to(ROOT / "source/sky_claw"):
            raise RuntimeError("módulo Sky-Claw importado fuera del corte")
        observed.add(filename)
        record = {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "time": time.monotonic()}
        # El PID sólo nombra evidencia; nunca se reabre ni termina un proceso por él.
        with (directory / (str(os.getpid()) + ".jsonl")).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record) + "\n")

    sys.addaudithook(audit)


install()
