# SPDX-License-Identifier: GPL-3.0-or-later
"""Rebuild the separate Windows onedir from the verified source tree."""
from __future__ import annotations
from pathlib import Path
import argparse
import importlib.metadata as metadata
import json
import os
import re
import stat
import struct
import subprocess
import sys

ROOT = Path(__file__).absolute().parent
sys.path.insert(0, str(ROOT))
from verify_wb315 import sha, verify_files, VERSION

MS_DLL = re.compile(r"^(?:api-ms-win-|ext-ms-win-|vcruntime|msvcp|msvcr|concrt|vcomp|vcamp|vccorlib|mfc\d|mfcm\d|ucrtbase).*\.dll$", re.I)
PRODUCT = "SkyClawWB315LL"


def tree(root: Path) -> dict[str, bytes]:
    result = {}
    def walk(folder: Path) -> None:
        for item in sorted(folder.iterdir()):
            meta = item.lstat()
            if meta.st_file_attributes & 1024:
                raise ValueError("unexpected link or junction")
            if stat.S_ISDIR(meta.st_mode):
                walk(item)
            elif stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1:
                result[item.relative_to(root).as_posix()] = item.read_bytes()
            else:
                raise ValueError("expected ordinary file")
    walk(root)
    return result


def verify_python(lock: str) -> None:
    if (sys.platform != "win32" or tuple(sys.version_info[:3]) != (3,11,9)
            or sys.prefix == sys.base_prefix or struct.calcsize("P") != 8
            or not sys.flags.isolated or not sys.dont_write_bytecode):
        raise ValueError("use a fresh Windows x64 CPython 3.11.9 venv, python -I -B")
    normalize = lambda s: re.sub(r"[-_.]+", "-", s.lower())
    expected = {}
    for line in lock.splitlines():
        match = re.fullmatch(r"([A-Za-z0-9_.-]+)==([A-Za-z0-9_.-]+) --hash=sha256:[a-f0-9]{64}", line)
        if match is None:
            raise ValueError("unlocked dependency")
        expected[normalize(match[1])] = match[2]
    installed = list(metadata.distributions())
    found = {normalize(item.metadata["Name"]):item.version for item in installed}
    if found != expected or len(expected) != len(installed) or len(found) != 21 or "lxml" in found:
        raise ValueError("install the exact lock in a clean environment without pip")


def put(p: Path, data: bytes) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("xb") as stream:
        stream.write(data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="new, empty location outside the sources")
    args = parser.parse_args()
    files = tree(ROOT)
    verify_files(files)
    verify_python(files["requirements-wb315.lock"].decode("ascii"))
    target = args.output.absolute()
    if (".." in target.parts or target.is_relative_to(ROOT)
            or target.is_relative_to(Path(sys.prefix)) or target.drive.startswith("\\")):
        raise ValueError("separate local output required")
    for part in (*target.parents, ROOT, *ROOT.parents):
        if part.lstat().st_file_attributes & 1024:
            raise ValueError("linked path")
    target.mkdir()
    env = {k: v for k, v in os.environ.items() if k.upper() in (
        "COMSPEC", "SYSTEMDRIVE", "SYSTEMROOT", "WINDIR", "PATHEXT",
        "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
    )}
    for name, subdir in {
        "TEMP":"tmp", "TMP":"tmp", "TMPDIR":"tmp", "HOME":"home", "USERPROFILE":"home",
        "APPDATA":"roaming", "LOCALAPPDATA":"local", "PYINSTALLER_CONFIG_DIR":"cache",
    }.items():
        folder = target / subdir
        folder.mkdir(exist_ok=True)
        env[name] = str(folder)
    windows = Path(env["SYSTEMROOT"])
    env.update(
        PATH=os.pathsep.join(map(str,(Path(sys.executable).parent,windows/"System32",windows))),
        HOMEDRIVE=target.drive, HOMEPATH=env["HOME"][len(target.drive):],
        PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1", PYTHONUTF8="1",
        PIP_NO_INDEX="1", PIP_CONFIG_FILE=os.devnull, SOURCE_DATE_EPOCH="1798243200",
        PYTHONHASHSEED="0",
    )
    dist = target / "dist"
    with (target / "build.log").open("xb") as log:
        subprocess.run([sys.executable, "-B", "-I", "-X", "utf8", "-m", "PyInstaller",
            "--distpath", str(dist), "--workpath", str(target / "work"),
            str(ROOT / (PRODUCT + ".spec"))], cwd=target, env=env, stdin=subprocess.DEVNULL,
            stdout=log, stderr=subprocess.STDOUT, timeout=600, check=True)
    if files != tree(ROOT):
        raise RuntimeError("the build changed the source tree")
    bundle = dist / PRODUCT
    for key, data in sorted(files.items()):
        put(bundle / "sources" / key, data)
    for name in ("LICENSE.md","source-inventory.json","CHANGELOG.md","REBUILD_WB315_AUX.md"):
        put(bundle / name, files[name])
    exe = bundle / (PRODUCT + ".exe")
    runtime = tree(bundle)
    if not (bundle / "_internal" / "python311.dll").is_file() or any(
        MS_DLL.match(Path(name).name) or name.lower().endswith((".bsa",".esp",".esl",".esm",".rng",".xsl",".xslt"))
        or any(p.lower().startswith("lxml") for p in Path(name).parts)
        or (name.lower().endswith(".exe") and name != exe.name)
        for name in runtime
    ):
        raise ValueError("unexpected runtime contents")
    from PyInstaller.archive.readers import CArchiveReader
    import pefile
    exe_info = pefile.PE(str(exe))
    try:
        block, = exe_info.VS_FIXEDFILEINFO
        for ms, ls in [(block.FileVersionMS,block.FileVersionLS),(block.ProductVersionMS,block.ProductVersionLS)]:
            if ".".join(map(str,(ms>>16,ms&65535,ls>>16,ls&65535))) != VERSION:
                raise ValueError("wrong PE resource")
    finally:
        exe_info.close()
    pkg = CArchiveReader(str(exe))
    pyz, = [name for name in pkg.toc if name.lower().endswith(".pyz")]
    modules = set(pkg.open_embedded_archive(pyz).toc)
    required = {"ll315.config","ll315.safety","portable315.layout","portable315.bridge_entry","portable315.build"}
    if not required.issubset(modules) or any(k.split(".")[0] in {"wx","tkinter","bash","lxml"} for k in modules):
        raise ValueError("unexpected embedded Python modules")
    result = subprocess.run([str(exe), "--help"], env=env, cwd=target, capture_output=True,
                            stdin=subprocess.DEVNULL, timeout=45, check=True)
    if b"--run-root" not in result.stdout:
        raise RuntimeError("missing real CLI argument")
    hashes = {name:sha(v) for name,v in runtime.items()}
    if {name:sha(v) for name,v in tree(bundle).items()} != hashes:
        raise RuntimeError("smoke changed the package")
    report = dict(version=VERSION, exe_sha256=hashes[exe.name], files=hashes, modules=len(modules),
                  inventory_sha256=sha(json.dumps(hashes,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()),
                  legal_certification=False, public_distribution_satisfied=False, installed=False,
                  smoke="--help", engine_run=False, source_zip_required=True)
    put(target/"verification.json", (json.dumps(report,indent=2,sort_keys=True)+"\n").encode())
    print("Build and --help verified.",VERSION,len(runtime),"files.",hashes[exe.name])


if __name__ == "__main__":
    main()
