"""El juego seleccionado por composición gobierna getters validados y crudos."""

import ast
import inspect
import os
import pathlib
from unittest.mock import AsyncMock, Mock

import pytest

from sky_claw.app.core.path_resolver import PathResolutionService
from sky_claw.app.gui import _bootloader
from sky_claw.app.orchestrator.grass_runtime_deps import GrassRuntimeDepsProvider
from sky_claw.app.orchestrator.supervisor import SupervisorAgent
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local.discovery.environment import EnvironmentSnapshot, SkyrimInfo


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
    assert any(
        isinstance(n, ast.Assign)
        and any(ast.unparse(t) == "self.skyrim_install_dir" for t in n.targets)
        and ast.unparse(n.value) == "skyrim_path"
        for n in ast.walk(tree)
    )


def test_todo_resolver_de_produccion_recibe_el_juego_elegido_o_declara_por_que_no():
    """Un resolver sin la selección mira el entorno y puede operar sobre OTRO Skyrim: así falló la GUI.

    Se enumeran todos los constructores: uno nuevo rompe el ancla hasta que pase ``skyrim_install_dir`` o se
    lo exceptúe acá con su motivo.
    """
    # ``--mode vfs-health``: recibe el juego por ``--skyrim-path`` y sólo le pide a este resolver rutas de MO2.
    sin_juego = {"sky_claw/__main__.py"}
    raiz = pathlib.Path(__file__).resolve().parents[1]
    constructores = {}
    for archivo in sorted((raiz / "sky_claw").rglob("*.py")):
        codigo = archivo.read_text(encoding="utf-8")
        if "PathResolutionService(" not in codigo:
            continue
        for nodo in ast.walk(ast.parse(codigo)):
            if isinstance(nodo, ast.Call) and ast.unparse(nodo.func).split(".")[-1] == "PathResolutionService":
                claves = {clave.arg for clave in nodo.keywords}
                constructores.setdefault(archivo.relative_to(raiz).as_posix(), []).append(
                    "skyrim_install_dir" in claves
                )
    assert constructores == {
        "sky_claw/__main__.py": [False],
        "sky_claw/app/orchestrator/supervisor.py": [True],
        "sky_claw/app_context.py": [True],
    }
    assert {archivo for archivo, pasan in constructores.items() if not all(pasan)} == sin_juego


async def _componer_supervisor_gui(monkeypatch, ctx):
    """Captura el cableado real del arranque sin iniciar servidores ni daemons."""
    import nicegui

    class FinDelArranqueError(Exception):
        pass

    app = Mock()
    constructor = Mock(side_effect=FinDelArranqueError)
    monkeypatch.setattr(nicegui, "app", app)
    monkeypatch.setattr(nicegui.ui, "run", Mock())
    monkeypatch.setattr(_bootloader, "setup_app", Mock())
    monkeypatch.setattr(_bootloader, "install_loop_exception_handler", Mock())
    monkeypatch.setattr(_bootloader, "start_full", AsyncMock(return_value=ctx))
    monkeypatch.setattr(_bootloader, "SupervisorAgent", constructor)
    _bootloader.run_nicegui(None, port=0, title="prueba", show=False)
    with pytest.raises(FinDelArranqueError):
        await app.on_startup.call_args.args[0]()
    return SupervisorAgent(**constructor.call_args.kwargs)


@pytest.mark.parametrize(
    ("seleccion", "previo", "admitir_otra"),
    [
        ("elegida", None, False),
        ("elegida", "elegida", False),
        ("elegida", "otra", True),
        ("elegida", "otra", False),
        ("elegida", "", False),
        ("otra", "elegida", False),  # Selección inválida con entorno válido.
        (None, "otra", True),  # Sin selección manda el entorno.
        (None, None, False),  # Sin selección ni entorno vale el escaneo.
    ],
)
async def test_contexto_supervisor_y_grass_tras_hidratacion_gui(tmp_path, monkeypatch, seleccion, previo, admitir_otra):
    monkeypatch.chdir(tmp_path)
    mo2 = tmp_path / "MO2"
    (mo2 / "profiles" / "Default").mkdir(parents=True)
    (mo2 / "mods").mkdir()
    monkeypatch.delenv("MO2_MODS_PATH", raising=False)
    elegida, otra = tmp_path / "elegida", tmp_path / "otra"
    elegida.mkdir()
    otra.mkdir()
    validator = PathValidator(roots=[mo2, elegida, otra] if admitir_otra else [mo2, elegida])
    juego = tmp_path / seleccion if seleccion else None
    contexto = PathResolutionService(path_validator=validator, mo2_install_dir=mo2, skyrim_install_dir=juego)
    ctx = Mock(
        mo2_profile="Default",
        mo2_install_dir=mo2,
        skyrim_install_dir=juego,
        sandbox_validator=validator,
        dyndolod_spawn_strategy=None,
        synthesis_cableado=None,
        bodyslide_cableado=None,
    )
    valor = str(tmp_path / previo) if previo else previo
    monkeypatch.setenv("SKYRIM_PATH", valor or "")
    if valor is None:
        monkeypatch.delenv("SKYRIM_PATH")
    supervisor = await _componer_supervisor_gui(monkeypatch, ctx)
    assert supervisor._loot_service is ctx.loot_service
    assert supervisor._wrye_bash_service is ctx.wrye_bash_service
    provider = supervisor._grass_cache_service._runtime_deps_provider
    assert isinstance(provider, GrassRuntimeDepsProvider)
    snap = EnvironmentSnapshot(skyrim=SkyrimInfo(path=elegida, exe_name="SkyrimSE.exe"))
    _bootloader._hydrate_tool_env_from_snapshot(snap)
    assert os.environ["SKYRIM_PATH"] == (str(elegida) if valor is None else valor)
    cruda = juego if juego is not None else pathlib.Path(os.environ["SKYRIM_PATH"])
    esperada = None if cruda == otra and not admitir_otra else cruda
    deps = provider()
    assert contexto.get_skyrim_path() == esperada
    assert supervisor._path_resolver.get_skyrim_path() == esperada
    assert (deps.game_path if deps is not None else None) == esperada
    assert supervisor._path_resolver.get_skyrim_path_raw() == contexto.get_skyrim_path_raw() == cruda
