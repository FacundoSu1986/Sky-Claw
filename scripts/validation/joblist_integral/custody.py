"""Relectura de custodia: no libera, restaura ni modifica cuarentenas."""

import hashlib
from pathlib import Path


def verify_quarantine_history(root: Path, expected: str) -> dict[str, str]:
    root = root.resolve(strict=True)
    markers = list(root.rglob("*.quarantine"))
    for path in markers:
        if not path.resolve().is_relative_to(root) or getattr(path.lstat(), "st_file_attributes", 0) & 0x400:
            raise ValueError("marcador histórico indirecto o fuera de la raíz")
    records = {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in markers}
    if len(records) != 1 or list(records.values()) != [expected]:
        raise ValueError("cuarentena histórica ausente, duplicada o modificada")
    return records
