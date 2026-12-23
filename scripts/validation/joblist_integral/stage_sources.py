"""Materializa blobs Git canónicos; no copia archivos vivos ni credenciales."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import subprocess
import zipfile
from pathlib import Path

LAB = Path("C:/SkyClaw_Spike_Sandbox/mo2-joblist-20261113-01")


def stage(repository: Path, destination: Path) -> None:
    if not destination.resolve().is_relative_to(LAB) or destination.exists():
        raise ValueError("destino nuevo dentro del laboratorio requerido")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repository, text=True).strip()  # noqa: S603
    archive = subprocess.check_output(  # noqa: S603
        ["git", "archive", "--format=zip", commit, "sky_claw", "scripts", "tests", "pyproject.toml"], cwd=repository
    )
    files: dict[str, str] = {}
    destination.parent.mkdir(parents=True, exist_ok=True)
    with (
        zipfile.ZipFile(io.BytesIO(archive)) as original,
        zipfile.ZipFile(destination, "x", zipfile.ZIP_DEFLATED) as output,
    ):
        for info in original.infolist():
            if info.is_dir():
                continue
            data = original.read(info)
            name = "source/" + info.filename
            output.writestr(name, data)
            files[name] = hashlib.sha256(data).hexdigest()
        manifest = {"mit_commit": commit, "files": files}
        output.writestr("source-manifest.json", json.dumps(manifest, indent=2))
    print(
        json.dumps(
            {"commit": commit, "files": len(files), "zip_sha256": hashlib.sha256(destination.read_bytes()).hexdigest()}
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    args = parser.parse_args()
    stage(args.repository, args.destination)
