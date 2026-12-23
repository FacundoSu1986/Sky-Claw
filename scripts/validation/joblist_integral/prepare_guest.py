"""Prepara copias privadas del runtime y juego sintético; sólo en MO2-AUDIT."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

ROOT = Path("C:/SkyClaw_Spike_Sandbox/mo2-joblist-20261113-01/chain-integral-20261114-01")
LAB = ROOT.parent


def regular_tree(path: Path) -> None:
    for item in (path, *path.rglob("*")):
        if getattr(item.lstat(), "st_file_attributes", 0) & 0x400:
            raise RuntimeError("copia de laboratorio no admite reparse points")


def prepare() -> None:
    if os.environ.get("COMPUTERNAME") != "MO2-AUDIT" or not ROOT.is_dir():
        raise RuntimeError("preparación exclusiva de la VM descartable")
    for ancestor in (ROOT, *ROOT.parents):
        if getattr(ancestor.lstat(), "st_file_attributes", 0) & 0x400:
            raise RuntimeError("raíz indirecta no admitida")
    manifest = json.loads((ROOT / "source-manifest.json").read_text(encoding="utf-8"))
    for name, expected in manifest["files"].items():
        path = ROOT / name
        if not path.resolve().is_relative_to(ROOT):
            raise RuntimeError("entrada de manifiesto fuera de la cápsula")
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise RuntimeError("drift de fuente congelada: " + name)
    source_python = Path("C:/SkyClaw_Spike_Sandbox/spike-headless-wb/evidence/wb315-rc-20261112-04/testpython")
    source_game = LAB / "mo2-integration-01/game"
    regular_tree(source_python)
    regular_tree(source_game)
    shutil.copytree(source_python, ROOT / "python")
    shutil.copytree(source_game, ROOT / "game")
    if (ROOT / "game/Data/joblist-chain-canary.txt").exists():
        raise RuntimeError("canary virtual presente en Data físico")
    for pth in (ROOT / "python").glob("*._pth"):
        # El runtime aislado ignora PYTHONPATH; ninguna entrada absoluta vieja
        # debe permitir importar una revisión histórica en vez del corte fijado.
        archives = sorted((ROOT / "python").glob("python*.zip"))
        if len(archives) != 1:
            raise RuntimeError("runtime Python ambiguo")
        if not (ROOT / "python/site-packages").is_dir():
            raise RuntimeError("disposición del runtime Python distinta de la fijada")
        entries = [archives[0].name, ".", "site-packages", str(ROOT / "source"), "import site"]
        pth.write_text("\n".join(entries) + "\n", encoding="utf-8")
    shutil.copyfile(Path(__file__).with_name("site_audit.py"), ROOT / "python/site-packages/sitecustomize.py")
    runtime_inventory = {
        path.relative_to(ROOT / "python").as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (ROOT / "python").rglob("*")
        if path.is_file()
    }
    (ROOT / "runtime-manifest.json").write_text(json.dumps(runtime_inventory, indent=2), encoding="utf-8")
    (ROOT / "foreign.txt").write_text("CONTROL_AJENO_NO_MUTAR\n", encoding="ascii")
    (ROOT / "prepared.json").write_text(
        json.dumps({"mit_commit": manifest["mit_commit"], "verified_files": len(manifest["files"])}),
        encoding="utf-8",
    )


if __name__ == "__main__":
    prepare()
