"""Paridad de contención FOMOD con tools_installer (H04 follow-up).

Cubre:
- lexical estricto (absolutas / drive)
- rechazo de symlink en los tres extractores (antes de materializar)
- rechazo en el lector selectivo 7z ante nombres duplicados o enlaces
"""

from __future__ import annotations

import pathlib
import zipfile
from unittest.mock import MagicMock

import pytest

from sky_claw.app.security.path_validator import PathViolationError
from sky_claw.local.fomod.installer import (
    FomodInstaller,
    _extract_7z,
    _extract_rar,
    _extract_zip,
    _is_safe_path,
)


def test_is_safe_path_rechaza_absolutas() -> None:
    assert _is_safe_path("/tmp/evil") is False
    assert _is_safe_path("C:/Windows/System32/evil.dll") is False
    assert _is_safe_path("data/file.dds") is True


def test_extract_7z_rechaza_symlink_antes_de_extractall(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un miembro is_symlink=True debe abortar sin llamar a extractall."""
    member = MagicMock()
    member.filename = "enlace"
    member.is_symlink = True

    szf = MagicMock()
    szf.list.return_value = [member]
    szf.__enter__ = MagicMock(return_value=szf)
    szf.__exit__ = MagicMock(return_value=False)

    monkeypatch.setattr("py7zr.SevenZipFile", MagicMock(return_value=szf))

    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(PathViolationError, match="enlace simbólico"):
        _extract_7z(tmp_path / "dummy.7z", dest)

    szf.extractall.assert_not_called()


def test_extract_zip_rechaza_symlink_antes_de_escribir(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Metadata de symlink en external_attr debe abortar sin abrir el stream."""
    info = MagicMock(spec=zipfile.ZipInfo)
    info.filename = "enlace"
    info.is_dir.return_value = False
    # Unix symlink: S_IFLNK << 16
    info.external_attr = (0o120000) << 16

    zf = MagicMock()
    zf.infolist.return_value = [info]
    zf.__enter__ = MagicMock(return_value=zf)
    zf.__exit__ = MagicMock(return_value=False)

    monkeypatch.setattr("zipfile.ZipFile", MagicMock(return_value=zf))

    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(PathViolationError, match="enlace simbólico"):
        _extract_zip(tmp_path / "dummy.zip", dest)

    zf.open.assert_not_called()


def test_extract_rar_rechaza_symlink_antes_de_escribir(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """is_symlink() True debe abortar sin abrir el stream."""
    info = MagicMock()
    info.filename = "enlace"
    info.is_dir.return_value = False
    info.is_symlink.return_value = True

    rf = MagicMock()
    rf.infolist.return_value = [info]
    rf.__enter__ = MagicMock(return_value=rf)
    rf.__exit__ = MagicMock(return_value=False)

    monkeypatch.setattr("rarfile.RarFile", MagicMock(return_value=rf))

    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(PathViolationError, match="enlace simbólico"):
        _extract_rar(tmp_path / "dummy.rar", dest)

    rf.open.assert_not_called()


def test_lector_selectivo_7z_rechaza_nombre_duplicado_con_symlink(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si hay un regular y un symlink con el mismo nombre XML, no se extrae."""
    regular = MagicMock()
    regular.filename = "fomod/ModuleConfig.xml"
    regular.is_symlink = False

    enlace = MagicMock()
    enlace.filename = "fomod/ModuleConfig.xml"
    enlace.is_symlink = True

    szf = MagicMock()
    szf.list.return_value = [regular, enlace]
    szf.__enter__ = MagicMock(return_value=szf)
    szf.__exit__ = MagicMock(return_value=False)

    monkeypatch.setattr("py7zr.SevenZipFile", MagicMock(return_value=szf))

    result = FomodInstaller._read_fomod_xml_7z(tmp_path / "dummy.7z")
    assert result is None
    szf.extract.assert_not_called()
