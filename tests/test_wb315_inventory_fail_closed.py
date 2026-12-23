"""Una enumeración fallida nunca acredita un inventario ni una recuperación."""

from __future__ import annotations

import errno
import os
import pathlib
from unittest.mock import Mock

import pytest

from sky_claw.local.mo2 import wb315_transaction as tx


def _denegar_enumeracion(monkeypatch, target, error):
    original = os.scandir

    def scandir(path):
        if not isinstance(path, int) and pathlib.Path(os.fspath(path)) == target:
            raise error
        return original(path)

    monkeypatch.setattr(tx.os, "scandir", scandir)


@pytest.mark.parametrize("include_directories", [False, True])
@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize(
    "error",
    [
        PermissionError(errno.EACCES, "acceso denegado"),
        FileNotFoundError(errno.ENOENT, "directorio desaparecido"),
        OSError(errno.EIO, "enumeración interrumpida"),
    ],
)
def test_cualquier_error_de_scandir_invalida_el_inventario(tmp_path, monkeypatch, include_directories, nested, error):
    root = tmp_path / "resource"
    child = root / "Unreadable"
    child.mkdir(parents=True)
    (root / "visible.txt").write_bytes(b"visible")
    (child / "hidden.txt").write_bytes(b"no puede omitirse")
    _denegar_enumeracion(monkeypatch, child if nested else root, error)

    with pytest.raises(type(error)) as caught:
        tx.inventory(root, include_directories=include_directories)
    assert caught.value.errno == error.errno


def test_directorio_que_desaparece_realmente_durante_walk_no_se_omite(tmp_path, monkeypatch):
    child = tmp_path / "Disappearing"
    child.mkdir()
    original = os.scandir

    def scandir(path):
        if pathlib.Path(os.fspath(path)) == child:
            child.rmdir()
        return original(path)

    monkeypatch.setattr(tx.os, "scandir", scandir)
    with pytest.raises(FileNotFoundError):
        tx.inventory(tmp_path)


@pytest.fixture
def resources(tmp_path):
    run = tmp_path / "runs/job"
    data = tmp_path / "instances/job/mo2"
    for path in (run, data / "overwrite", data / "mods", data / "profiles/LAB"):
        path.mkdir(parents=True)
        (path / "original.txt").write_bytes(b"original")
    (run / "HiddenEmpty").mkdir()
    (data / "ModOrganizer.ini").write_bytes(b"[General]\nselected_profile=LAB\n")
    return run, data, tmp_path / "proof"


def test_backup_ilegible_no_publica_un_snapshot_completo(resources, monkeypatch):
    run, data, proof = resources
    _denegar_enumeracion(
        monkeypatch, proof / "snapshot/0/HiddenEmpty", PermissionError(errno.EACCES, "backup ilegible")
    )

    with pytest.raises(PermissionError):
        tx.capture(run=run, data=data, profile="LAB", proof=proof, assert_owned=Mock())
    assert not (proof / "snapshot.json").exists()
    assert (run / "original.txt").read_bytes() == b"original"


@pytest.mark.parametrize("phase", ["live", "backup", "stage"])
def test_error_de_verificacion_no_mueve_destinos(resources, monkeypatch, phase):
    run, data, proof = resources
    snapshot = tx.capture(run=run, data=data, profile="LAB", proof=proof, assert_owned=Mock())
    (run / "audit.json").write_bytes(b"postimagen que debe conservarse")
    post = tx.observe(snapshot)
    target = {"live": run, "backup": snapshot.copies[run], "stage": proof / "restore-stage/0"}[phase]
    _denegar_enumeracion(monkeypatch, target / "HiddenEmpty", PermissionError(errno.EACCES, "verificación incompleta"))
    rename = Mock(side_effect=AssertionError("no se permite mover recursos con inventario parcial"))
    monkeypatch.setattr(pathlib.Path, "rename", rename)

    with pytest.raises(PermissionError):
        tx.restore(snapshot, expected_post=post, assert_owned=Mock(), allow_restore=lambda: True, tool_started=True)
    rename.assert_not_called()
    if phase != "stage":
        assert not (proof / "restore-stage").exists()
    assert not (proof / "failed-targets").exists()
    assert (run / "original.txt").read_bytes() == b"original"
    assert (run / "audit.json").read_bytes() == b"postimagen que debe conservarse"
