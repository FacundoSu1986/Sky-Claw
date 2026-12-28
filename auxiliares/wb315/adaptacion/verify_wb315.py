# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify a WB315 source archive before extracting it. Python 3.11+."""
from __future__ import annotations
import argparse
import hashlib
import io
import json
from pathlib import Path, PureWindowsPath
import re
import stat
import zipfile

REF = "9b3e1c57a28f60580a6f15a7c0f5650a91781c89"
VERSION = "315.0.61.2"
REQUIRED = frozenset({
    "LICENSE.md", "Mopy/LICENSE-THIRD-PARTY", "Mopy/bash/parsers.py",
    "Mopy/bash/patcher/patchers/mergers.py", "bootstrap_portable.py",
    "ll315/config.py", "ll315/safety.py", "portable315/build.py",
    "portable315/layout.py", "portable315/bridge_entry.py", "version.txt",
    "REBUILD_WB315_AUX.md", "CHANGELOG.md", "rebuild_wb315.py",
    "SkyClawWB315LL.spec", "requirements-wb315.lock", "build-flags.json",
    "source-inventory.json", "SHA256SUMS.txt", "verify_wb315.py",
})
OTHER = frozenset({
    "ll315/__init__.py", "ll315/gui_oracle.py", "portable315/__init__.py",
    "Mopy/bash/images/ICON_LICENSES.md", "upstream.json",
})
LIMIT = 24 * 1024 * 1024


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def check_name(name: str) -> None:
    if name in REQUIRED or name in OTHER:
        return
    if not re.fullmatch(r"Mopy/bash/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+\.py", name):
        raise ValueError("file outside the source selection")
    if "tests" in name.casefold().split("/") or any(PureWindowsPath(s).is_reserved() for s in name.split("/")):
        raise ValueError("test resource or reserved name")


def check_content(name: str, b: bytes) -> None:
    if not b or b.startswith((b"MZ", b"PK\x03\x04", b"TES4", b"BSA\x00")) or b"\x00" in b:
        raise ValueError(f"empty or binary data in {name}")
    t = b.decode("utf-8-sig").casefold().replace("\\", "/")
    if any(x in t for x in ("tests_" + "agentes", "spike_" + "sandbox", "%userprofile%" + "/.sky_claw")):
        raise ValueError(f"private data in {name}")


def unique(entries: list[tuple[str, object]]) -> dict[str, object]:
    if len(entries) != len(dict(entries)):
        raise ValueError("duplicate JSON key")
    return dict(entries)


def verify_files(files: dict[str, bytes]) -> dict:
    if not REQUIRED.issubset(files) or len({n.casefold() for n in files}) != len(files):
        raise ValueError("missing or duplicate files")
    for n, content in files.items():
        check_name(n)
        check_content(n, content)
    table = {k: sha(v) for k, v in files.items() if k != "SHA256SUMS.txt"}
    if files["SHA256SUMS.txt"] != "".join(f"{v}  {k}\n" for k, v in sorted(table.items())).encode("utf8"):
        raise ValueError("SHA256SUMS does not match the archive")
    inventory = json.loads(files["source-inventory.json"].decode("utf8"), object_pairs_hook=unique)
    table.pop("source-inventory.json")
    if (not isinstance(inventory, dict) or inventory.get("files") != table or
        inventory.get("upstream_commit") != REF or inventory.get("version") != VERSION or
        inventory.get("gitlinks_required") != [] or inventory.get("legal_certification") is not False or
        inventory.get("public_distribution_satisfied") is not False):
        raise ValueError("invalid source inventory")
    return inventory


def verify_archive(data: bytes, expected: str) -> dict[str, bytes]:
    if not re.fullmatch("[0-9a-f]{64}", expected) or sha(data) != expected or len(data) > LIMIT:
        raise ValueError("unexpected archive hash or size")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        entries = z.infolist()
        if len(entries) > 240 or sum(i.file_size for i in entries) > LIMIT:
            raise ValueError("unreasonable archive size")
        files: dict[str, bytes] = {}
        for i in entries:
            check_name(i.filename)
            if (i.filename in files or i.orig_filename != i.filename or i.file_size > 2 * 1024 * 1024
                or i.flag_bits & 1 or stat.S_IFMT(i.external_attr >> 16) not in (0, stat.S_IFREG)
                or i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                raise ValueError("invalid ZIP member")
            files[i.filename] = z.read(i)
    verify_files(files)
    return files


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--extract-to", type=Path)
    args = parser.parse_args()
    if args.archive.stat().st_size > LIMIT:
        raise ValueError("oversize archive")
    files = verify_archive(args.archive.read_bytes(), args.expected_sha256)
    if args.extract_to:
        root = args.extract_to.absolute()
        if ".." in root.parts:
            raise ValueError("use a fresh directory")
        for parent in root.parents:
            s = parent.lstat()
            if not stat.S_ISDIR(s.st_mode) or getattr(s,"st_file_attributes",0) & 1024:
                raise ValueError("linked extraction parent")
        root.mkdir()
        for name, payload in files.items():
            out = root / name
            out.parent.mkdir(parents=True, exist_ok=True)
            with out.open("xb") as stream:
                stream.write(payload)
    print(f"Verified {len(files)} files, {VERSION}. Technical verification only.")


if __name__ == "__main__":
    main()
