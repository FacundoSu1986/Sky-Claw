"""Compila NumPy para el EXE opcional sin distribuir el runtime privado de su wheel.

Los .pyd de la wheel de PyPI para Windows piden una DLL renombrada. Quitar sólo
esa DLL rompe NumPy. La fuente de la misma versión se enlaza con el runtime
oficial de Visual C++ y las rutinas de álgebra incluidas en NumPy.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def fuente_fijada(uv: str, lock: str) -> tuple[str, str]:
    """Restringe el sdist al de la versión fijada para este perfil y presente en ambos locks."""
    entradas = [p for p in tomllib.loads(uv)["package"] if p["name"] == "numpy"]
    if len(entradas) != 1:
        raise ValueError("Se esperaba una sola versión de NumPy")
    paquete = entradas[0]
    ver = str(paquete["version"])
    fuente = paquete["sdist"]
    url = str(fuente["url"])
    sha = str(fuente["hash"])
    linea = re.search(r"(?m)^numpy==" + re.escape(ver) + r"(?: [\\]\n[ \t]+--hash=sha256:[0-9a-f]{64})+$", lock)
    if not (
        ver == "2.4.6"
        and re.fullmatch(
            r"https://files\.pythonhosted\.org/packages/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{60}/numpy-"
            + re.escape(ver)
            + r"\.tar\.gz",
            url,
        )
        and re.fullmatch(r"sha256:[a-f0-9]{64}", sha)
        and linea is not None
        and "--hash=" + sha in linea.group()
    ):
        raise ValueError("La fuente de NumPy no coincide con la versión y los hashes del perfil")
    return ver, url + "#sha256=" + sha.removeprefix("sha256:")


def compilar() -> None:
    if (
        sys.platform != "win32"
        or sys.version_info[:2] != (3, 11)
        or sys.maxsize <= 2**32
        or sys.prefix == sys.base_prefix
        or Path(sys.prefix) != Path(os.environ.get("VIRTUAL_ENV", ""))
    ):
        raise RuntimeError("Se necesita un venv de build de Windows x64 con CPython 3.11")
    ver, url = fuente_fijada(
        (ROOT / "uv.lock").read_text("utf-8"), (ROOT / "requirements-native-parallax.lock").read_text("utf-8")
    )
    if version("numpy") != ver:
        raise ValueError("El entorno no contiene la rueda original de la versión prevista")

    with tempfile.TemporaryDirectory(prefix="sc-np-") as td:
        temporal = Path(td)
        herramientas = temporal / "env"
        python = herramientas / "Scripts/python.exe"
        destino = temporal / "wheel"
        env = os.environ.copy()
        env.update(VIRTUAL_ENV=str(herramientas), PATH=str(python.parent) + os.pathsep + env["PATH"])
        # MSVC 19.51 puede aceptar las tres funciones opcionales de GCC y dar
        # resultados incorrectos con escalares. Usar las funciones estándar de C.
        flags = "/D__builtin_isnan=isnan /D__builtin_isfinite=isfinite /D__builtin_isinf=isinf"
        env.update(CC="cl", CXX="cl", CFLAGS=flags, CXXFLAGS=flags)

        def ejecutar(*cmd: str | Path) -> None:
            subprocess.run(cmd, cwd=temporal, env=env, check=True, timeout=1080)

        ejecutar(sys.executable, "-I", "-m", "venv", herramientas)
        ejecutar(
            python,
            "-I",
            "-m",
            "pip",
            "install",
            "--require-hashes",
            "--only-binary=:all:",
            "--no-deps",
            "-r",
            ROOT / "scripts/numpy_build_windows.txt",
        )
        ejecutar(python, "-I", "-m", "pip", "check")
        ejecutar(
            python,
            "-I",
            "-m",
            "pip",
            "wheel",
            "--no-build-isolation",
            "--no-deps",
            "--no-index",
            "--no-cache-dir",
            "--wheel-dir",
            destino,
            "-Csetup-args=--vsenv",
            "-Csetup-args=-Dblas=none",
            "-Csetup-args=-Dlapack=none",
            "-Ccompile-args=-j3",
            url,
        )
        (wheel,) = destino.glob("*.whl")
        if wheel.name != f"numpy-{ver}-cp311-cp311-win_amd64.whl":
            raise ValueError("La wheel local de NumPy no corresponde a Windows CPython 3.11 x64")
        with zipfile.ZipFile(wheel) as z:
            if any(n.lower().endswith(".dll") for n in z.namelist()):
                raise ValueError("La wheel compilada contiene una DLL externa")
        sha = hashlib.sha256(wheel.read_bytes()).hexdigest()
        print(f"NumPy {ver} desde {url}. SHA-256 de la wheel local {sha}")
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "pip",
                "install",
                "--no-index",
                "--no-deps",
                "--force-reinstall",
                wheel.as_uri() + "#sha256=" + sha,
            ],
            cwd=temporal,
            check=True,
            timeout=180,
        )


if __name__ == "__main__":
    compilar()
