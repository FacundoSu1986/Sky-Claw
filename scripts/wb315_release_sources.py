"""Sella fuentes RC5 desde blobs Git; compilación y entrega usan el mismo ZIP."""

from __future__ import annotations

import hashlib
import pathlib
import subprocess
import zipfile
from typing import TypedDict

from sky_claw.local.mo2.wb315_transaction import inventory
from sky_claw.local.mo2.wrye_bash_contract import _path

PREFIX = "SkyClaw-MIT/"


class SourceSeal(TypedDict):
    schema: int
    revision: str
    tree: str
    archive_sha256: str
    files: dict[str, str]


def _git(repo: pathlib.Path, *args: str, data: bytes | None = None) -> bytes:
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-C", str(repo), *args], input=data, stderr=subprocess.PIPE
    )


def _sha(path: pathlib.Path) -> str:
    with _path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _relative(name: str) -> str:
    path = pathlib.PurePosixPath(name)
    if (
        not name
        or path.is_absolute()
        or "\\" in name
        or ":" in name
        or any(p in {"", ".", ".."} for p in name.split("/"))
    ):
        raise ValueError("ruta fuente ambigua")
    return name


def seal_sources(repo: pathlib.Path, revision: str, archive: pathlib.Path) -> SourceSeal:
    """Lee objetos comprometidos; no usa filtros, autocrlf ni bytes del worktree."""
    commit = _git(repo, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}").decode().strip()
    tree = _git(repo, "rev-parse", commit + "^{tree}").decode().strip()
    entries = []
    for entry in _git(repo, "ls-tree", "--full-tree", "-rz", commit).split(b"\0"):
        if not entry:
            continue
        metadata, raw_name = entry.split(b"\t", 1)
        mode, kind, oid = metadata.split()
        if mode not in {b"100644", b"100755"} or kind != b"blob":
            raise ValueError("fuente con enlaces/submódulos no admitidos")
        entries.append((_relative(raw_name.decode("utf-8")), mode, oid))
    if not entries:
        raise ValueError("árbol fuente vacío")
    # Un único proceso Git, sin shell; cada frame conserva tamaño e identidad.
    raw = _git(repo, "cat-file", "--batch", data=b"\n".join(oid for _, _, oid in entries) + b"\n")
    position = 0
    contents = []
    for name, mode, oid in entries:
        end = raw.index(b"\n", position)
        actual_oid, kind, size = raw[position:end].split()
        length = int(size)
        start = end + 1
        body = raw[start : start + length]
        if (
            actual_oid != oid
            or kind != b"blob"
            or len(body) != length
            or raw[start + length : start + length + 1] != b"\n"
        ):
            raise ValueError("objeto Git incompleto o divergente")
        contents.append((name, mode, body))
        position = start + length + 1
    if position != len(raw):
        raise ValueError("objetos Git adicionales")
    _path(archive)
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as z:
        for name, mode, body in contents:
            info = zipfile.ZipInfo(PREFIX + name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = int(mode, 8) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, body)
    return {
        "schema": 1,
        "revision": commit,
        "tree": tree,
        "archive_sha256": _sha(archive),
        "files": {name: hashlib.sha256(body).hexdigest() for name, _, body in contents},
    }


def extract_sources(archive: pathlib.Path, destination: pathlib.Path, seal: SourceSeal) -> None:
    """Verifica todos los bytes antes de crear el destino de compilación."""
    if seal["schema"] != 1 or _sha(archive) != seal["archive_sha256"]:
        raise ValueError("ZIP fuente distinto del sello")
    files = {_relative(name): sha for name, sha in seal["files"].items()}
    with zipfile.ZipFile(archive) as z:
        names = z.namelist()
        if len(names) != len(files) or set(names) != {PREFIX + name for name in files}:
            raise ValueError("ZIP fuente incompleto o con entradas adicionales/duplicadas")
        contents = {name: z.read(PREFIX + name) for name in files}
    if any(hashlib.sha256(body).hexdigest() != files[name] for name, body in contents.items()):
        raise ValueError("ZIP fuente no coincide con sus hashes")
    _path(destination).mkdir(parents=True, exist_ok=False)
    for name, body in contents.items():
        target = _path(destination / name)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(body)
    verify_source_tree(destination, seal)


def verify_source_tree(root: pathlib.Path, seal: SourceSeal) -> None:
    """Incluye faltantes, extras y errores de enumeración; nunca normaliza hashes."""
    expected = dict(seal["files"])
    for name in seal["files"]:
        for parent in pathlib.PurePosixPath(name).parents:
            if parent != pathlib.PurePosixPath("."):
                expected[parent.as_posix() + "/"] = "directory"
    if inventory(root) != expected:
        raise ValueError("árbol fuente distinto del sello")
