#!/usr/bin/env python3
"""Secuenciador del rig HOLD Synthesis: corre los pasos del PREREGISTRO en orden, cada uno en su proceso.

Se detiene en el primer paso con rc != 0 (cuarentena, lease viva, error de entorno): no improvisa ni reintenta.
Deja ``logs/secuencia.jsonl`` (un renglón por paso) y ``logs/<paso>.out`` con la salida de cada proceso.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import subprocess
import sys

PACKAGE = pathlib.Path(__file__).resolve().parent.parent
DRIVER = pathlib.Path(__file__).resolve().parent / "hold_driver.py"
TRAMOS = {
    "a": [
        ["serie", "--n", "10", "--label", "A"],
        ["e2", "--corte", "cli", "--label", "cli"],
        ["e2", "--corte", "shim", "--label", "shim"],
        ["e2", "--corte", "patcher", "--label", "patcher"],
        ["e3", "--timeout", "5", "--label", "1"],
        ["e4", "--label", "1"],
        ["nominal", "--label", "post-e4-1"],
        ["e4", "--label", "2"],
        ["nominal", "--label", "post-e4-2"],
        ["e5", "--label", "1"],
    ],
    "e6": [["e6", "--label", "1"]],
    "cierre": [["cierre", "--label", "1"]],
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("tramo", choices=sorted(TRAMOS))
    ap.add_argument("--worktree", required=True)
    ap.add_argument("--c1", required=True)
    ap.add_argument("--exe", required=True)
    ap.add_argument("--exe-sha256", required=True)
    ap.add_argument("--desde-paso", type=int, default=1)
    args = ap.parse_args()
    logs = PACKAGE / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    registro = logs / "secuencia.jsonl"
    comunes = ["--worktree", args.worktree, "--c1", args.c1, "--exe", args.exe, "--exe-sha256", args.exe_sha256]
    for n, paso in enumerate(TRAMOS[args.tramo], start=1):
        if n < args.desde_paso:
            continue
        nombre = f"{paso[0]}-{paso[paso.index('--label') + 1]}"
        inicio = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        with (logs / f"{nombre}.out").open("w", encoding="utf-8") as out:
            rc = subprocess.run([sys.executable, str(DRIVER), *paso, *comunes], stdout=out, stderr=subprocess.STDOUT).returncode
        fila = {"tramo": args.tramo, "paso": n, "nombre": nombre, "inicio": inicio,
                "fin": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "rc": rc}
        with registro.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(fila, ensure_ascii=False) + "\n")
        if rc != 0:
            (PACKAGE / "SECUENCIA_DETENIDA").write_text(json.dumps(fila) + "\n", encoding="utf-8")
            return rc
    (PACKAGE / f"TRAMO_{args.tramo.upper()}_TERMINADO").write_text(dt.datetime.now().isoformat() + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
