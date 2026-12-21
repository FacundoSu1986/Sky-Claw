"""El juego seleccionado por composición gobierna getters validados y crudos."""

import ast
import inspect
import pathlib

import pytest

from sky_claw.app.core.path_resolver import PathResolutionService
from sky_claw.app.security.path_validator import PathValidator


def test_toda_la_familia_de_getters_skyrim_esta_enumerada():
    names = {
        name
        for name, _ in inspect.getmembers(PathResolutionService, inspect.isfunction)
        if name.startswith("get_skyrim_path")
    }
    assert names == {"get_skyrim_path", "get_skyrim_path_raw"}


@pytest.mark.parametrize("getter", ["get_skyrim_path", "get_skyrim_path_raw"])
def test_juego_seleccionado_prevalece_sobre_entorno_o_ausencia(tmp_path, monkeypatch, getter):
    game, other = tmp_path / "game", tmp_path / "other"
    game.mkdir()
    other.mkdir()
    resolver = PathResolutionService(path_validator=PathValidator(roots=[tmp_path]), skyrim_install_dir=game)
    for value in (str(other), ""):
        monkeypatch.setenv("SKYRIM_PATH", value)
        assert getattr(resolver, getter)() == game


def test_juego_rechazado_no_hace_fallback_al_entorno(tmp_path, monkeypatch):
    allowed, outside = tmp_path / "allowed", tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    monkeypatch.setenv("SKYRIM_PATH", str(allowed))
    resolver = PathResolutionService(path_validator=PathValidator(roots=[allowed]), skyrim_install_dir=outside)
    assert resolver.get_skyrim_path() is None
    assert resolver.get_skyrim_path_raw() == outside


def test_composicion_inyecta_el_juego_del_mismo_config_que_el_backend():
    tree = ast.parse(pathlib.Path("sky_claw/app_context.py").read_text(encoding="utf-8"))
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "PathResolutionService"
    ]
    assert len(calls) == 1
    assert {k.arg: ast.unparse(k.value) for k in calls[0].keywords}["skyrim_install_dir"] == "skyrim_path"
