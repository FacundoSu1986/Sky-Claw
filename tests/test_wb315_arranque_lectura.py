"""Activación explícita del lector experimental de listas en la GUI aislada."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from sky_claw import __main__ as cli
from sky_claw.app.modes import stage6_mode as inicio
from sky_claw.config import Config
from tests.test_wb315_externo import _ensayo, _perfil


def _sesion(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_FILE", tmp_path / "config/config.toml")
    monkeypatch.setenv("SKYCLAW_ISOLATED", "1")
    _, aux = _ensayo(tmp_path, monkeypatch)
    mo, juego, perfil = _perfil(tmp_path, monkeypatch)
    destino = tmp_path / "Carpeta de salida"
    destino.mkdir()
    loot = tmp_path / "LOOT/LOOT.exe"
    loot.parent.mkdir()
    loot.write_bytes(b"ejecutable de prueba")
    herramientas = tmp_path / "herramientas"
    herramientas.mkdir()
    rutas = dict(mo2_root=mo, skyrim_path=juego, install_dir=herramientas, loot_exe=loot)
    datos = {
        **{k: str(v) for k, v in rutas.items()},
        "loot_local_only": True,
        "stage6": {"mode": "headless_experimental", "profile": perfil, "operator_opt_in": True, "agent_opt_in": False},
    }
    args = ["--mode", "gui", "--profile", perfil, "--wb315-lectura", str(aux), str(destino)]
    for k, v in rutas.items():
        args.extend(["--" + k.replace("_", "-"), str(v)])
    return cli._parse_args(args), datos, aux, destino


def test_opcion_de_gui_elige_auxiliar_y_salida_sin_cambiar_la_configuracion(tmp_path, monkeypatch):
    args, datos, aux, destino = _sesion(tmp_path, monkeypatch)
    sesion = inicio.validate_stage6_config(datos, Config.DEFAULT_CONFIG_FILE, args)
    assert sesion.auxiliar == aux and sesion.destino == destino and sesion.ultimo is None
    assert not list(destino.iterdir())
    ini = args.mo2_root
    raices = SimpleNamespace(install_root=ini, data_root=ini, mods_dir=ini / "mods")
    inicio.validate_stage6_roots(raices, args)
    raices.mods_dir = tmp_path / "mods"
    with pytest.raises(ValueError):
        inicio.validate_stage6_roots(raices, args)
    args.wb315_lectura = None
    assert inicio.validate_stage6_config(datos, Config.DEFAULT_CONFIG_FILE, args) is None
    inicio.validate_stage6_roots(raices, args)


@pytest.mark.parametrize(
    "caso",
    [
        "sin_permiso",
        "asistido",
        "perfil",
        "modo",
        "sin_aislar",
        "auditoria",
        "juego",
        "loot",
        "solapado",
        "raiz",
        "auxiliar",
        "red",
    ],
)
def test_una_seleccion_incompatible_se_rechaza_antes_de_descubrir_instalaciones(tmp_path, monkeypatch, caso):
    args, datos, aux, destino = _sesion(tmp_path, monkeypatch)
    if caso == "sin_permiso":
        datos["stage6"]["operator_opt_in"] = False
    if caso == "asistido":
        datos["stage6"]["mode"] = "assisted"
    if caso == "perfil":
        args.profile = "Otro"
    if caso == "modo":
        args.mode = "cli"
    if caso == "sin_aislar":
        monkeypatch.delenv("SKYCLAW_ISOLATED")
    if caso == "auditoria":
        args.stage6_audit_case = "timeout"
    if caso == "juego":
        datos["skyrim_path"] = str(destino)
    if caso == "loot":
        args.loot_exe = tmp_path / "Falta/LOOT.exe"
        datos["loot_exe"] = str(args.loot_exe)
    if caso == "solapado":
        args.wb315_lectura = [aux, args.mo2_root / "overwrite"]
    if caso == "raiz":
        args.wb315_lectura = [aux, destino.parent]
    if caso == "auxiliar":
        args.wb315_lectura = [tmp_path / "Falta", destino]
    if caso == "red":
        datos["loot_local_only"] = False
    with pytest.raises(ValueError):
        inicio.validate_stage6_config(datos, Config.DEFAULT_CONFIG_FILE, args)
    assert not list(destino.iterdir())
