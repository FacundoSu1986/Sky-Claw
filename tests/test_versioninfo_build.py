"""Metadatos de Windows de Sky-Claw en el entorno que crea PyInstaller al ejecutar el spec."""

from __future__ import annotations

import importlib.metadata
from pathlib import Path
from unittest.mock import Mock

import pytest

_SPEC = Path(__file__).resolve().parents[1] / "sky_claw.spec"


def _resolver(directorio: Path, monkeypatch: pytest.MonkeyPatch, version: str | None = None) -> object:
    # El builder expone SPECPATH y SPEC, sin __file__. Sólo ejecutamos el prefijo de metadatos.
    leer = Mock(return_value=version, side_effect=importlib.metadata.PackageNotFoundError if version is None else None)
    monkeypatch.setattr(importlib.metadata, "version", leer)
    codigo = _SPEC.read_text(encoding="utf-8").split("def _build_version_info(", 1)[0]
    entorno: dict[str, object] = {"SPECPATH": str(directorio), "SPEC": str(directorio / _SPEC.name)}
    exec(compile(codigo, str(_SPEC), "exec"), entorno)  # noqa: S102
    leer.assert_called_once_with("sky-claw")
    return entorno["_VERSION_TUPLE"]


def test_version_del_paquete_instalado_tolera_sufijo_vcs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _resolver(tmp_path, monkeypatch, "2.31.7.dev2+g1abc") == (2, 31, 7, 0)


def test_sin_dist_info_usa_el_literal_del_arbol_de_la_spec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paquete = tmp_path / "sky_claw"
    paquete.mkdir()
    (paquete / "__init__.py").write_text(
        'raise AssertionError("no importar")\n__version__ = "1.4.6"\n', encoding="utf-8"
    )
    assert _resolver(tmp_path, monkeypatch) == (1, 4, 6, 0)


@pytest.mark.parametrize(
    "version",
    [
        None,
        "",
        "ilegible",
        "0.0.0",
        pytest.param("0.1.dev1+g1234567", id="sin-historial-vcs"),
        "1.65536.2",
        "1.2.3no-valida",
        "2.0.1.9",
    ],
)
def test_falla_antes_de_congelar_version_ausente_o_invalida(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str | None
) -> None:
    with pytest.raises(ValueError, match="VERSIONINFO"):
        _resolver(tmp_path, monkeypatch, version)
