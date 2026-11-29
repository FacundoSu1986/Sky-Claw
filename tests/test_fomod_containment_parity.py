"""Paridad de contención FOMOD con tools_installer (H04 follow-up).

Cubre:
- rechazo explícito de miembros symlink en 7z (cadena de 2 miembros)
- lexical estricto (absolutas / drive)
"""

from __future__ import annotations

import pathlib
from unittest.mock import MagicMock

import pytest

from sky_claw.app.security.path_validator import PathViolationError
from sky_claw.local.fomod.installer import _extract_7z, _is_safe_path


def test_is_safe_path_rechaza_absolutas() -> None:
    assert _is_safe_path("/tmp/evil") is False
    assert _is_safe_path("C:/Windows/System32/evil.dll") is False
    assert _is_safe_path("data/file.dds") is True


def test_extract_7z_rechaza_symlink_antes_de_extractall(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
