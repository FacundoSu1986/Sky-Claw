"""El juego y la carpeta de descargas salen de la instancia MO2 configurada (rig MVP del 2026-12-07: F5 y P4).

En el rig, con un MO2 portable descartable:

- **F5**: sin ``--staging-dir`` la descarga iba a ``<C:>\\MO2Portable\\downloads``. Esa carpeta no era de la
  instancia y quedaba fuera del sandbox del instalador, así que el zip aprobado nunca llegó a instalarse.
- **P4**: el arranque zero-config tomó el Skyrim de Steam (registro) y lo persistió en ``config.toml``, mientras MO2
  lanzaba el juego del rig desde su ``gamePath``. Eran dos juegos para un mismo perfil.

La propiedad que ata los dos casos es de mecanismo: *la instancia MO2 que Sky-Claw opera es la fuente de las rutas
que MO2 mismo usa*. Leer la config de esa instancia no es descubrir la máquina, así que vale también bajo perfil
aislado. La excepción es la instancia GLOBAL de ``%LOCALAPPDATA%``: esa sí es la máquina real, y en ese caso solo
se lee el INI portable.
"""

from __future__ import annotations

import argparse
import ast
import getpass
import importlib.util
import os
import pathlib
import sys
import tomllib
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from sky_claw import app_context as app_context_mod
from sky_claw.config import Config, SystemPaths
from sky_claw.local import auto_detect as auto_detect_mod
from sky_claw.local.auto_detect import juego_declarado_por_la_instancia_mo2 as _juego_declarado_por_la_instancia_mo2

RAIZ_DEL_REPO = pathlib.Path(__file__).resolve().parent.parent


def _mismo(a: pathlib.Path | str | None, b: pathlib.Path) -> bool:
    return a is not None and os.path.normcase(str(pathlib.Path(a).resolve())) == os.path.normcase(str(b.resolve()))


def _byte_array_qt(path: pathlib.Path) -> str:
    """``gamePath`` como lo serializa MO2: ``@ByteArray(...)`` con cada barra invertida duplicada."""
    return "@ByteArray(" + str(path).replace("\\", "\\\\") + ")"


def _juego(raiz: pathlib.Path, exe: str = "SkyrimSE.exe") -> pathlib.Path:
    raiz.mkdir(parents=True, exist_ok=True)
    (raiz / exe).write_bytes(b"MZ")
    return raiz


def _ini_mo2(directorio: pathlib.Path, *, game_path: pathlib.Path | None, **settings: str) -> pathlib.Path:
    directorio.mkdir(parents=True, exist_ok=True)
    lineas = ["[General]", "gameName=Skyrim Special Edition"]
    if game_path is not None:
        lineas.append(f"gamePath={_byte_array_qt(game_path)}")
    lineas += ["", "[Settings]", *(f"{k}={v}" for k, v in settings.items()), ""]
    (directorio / "ModOrganizer.ini").write_text("\n".join(lineas), encoding="utf-8")
    return directorio


@pytest.fixture
def storage_sin_clones(tmp_path: pathlib.Path) -> pathlib.Path:
    return tmp_path / "frozen-runtime"


# ── El helper, caso por caso ────────────────────────────────────────────────────


class TestJuegoDeclaradoPorLaInstancia:
    @pytest.fixture(autouse=True)
    def _sin_instancias_globales(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata_vacio"))
        monkeypatch.delenv("SKYCLAW_ISOLATED", raising=False)
        monkeypatch.delenv("MO2_PATH", raising=False)

    def test_game_path_portable_con_el_exe_se_adopta(self, tmp_path: pathlib.Path, storage_sin_clones) -> None:
        juego = _juego(tmp_path / "juego del rig")
        mo2 = _ini_mo2(tmp_path / "mo2", game_path=juego)

        assert _mismo(_juego_declarado_por_la_instancia_mo2(mo2, storage_root=storage_sin_clones), juego)

    def test_legendary_edition_tambien(self, tmp_path: pathlib.Path, storage_sin_clones) -> None:
        juego = _juego(tmp_path / "Skyrim", exe="Skyrim.exe")
        mo2 = _ini_mo2(tmp_path / "mo2", game_path=juego)

        assert _mismo(_juego_declarado_por_la_instancia_mo2(mo2, storage_root=storage_sin_clones), juego)

    def test_game_path_sin_el_exe_no_se_adopta(self, tmp_path: pathlib.Path, storage_sin_clones) -> None:
        vacia = tmp_path / "carpeta_sin_juego"
        vacia.mkdir()
        mo2 = _ini_mo2(tmp_path / "mo2", game_path=vacia)

        assert _juego_declarado_por_la_instancia_mo2(mo2, storage_root=storage_sin_clones) is None

    def test_sin_game_path_no_inventa_nada(self, tmp_path: pathlib.Path, storage_sin_clones) -> None:
        mo2 = _ini_mo2(tmp_path / "mo2", game_path=None)

        assert _juego_declarado_por_la_instancia_mo2(mo2, storage_root=storage_sin_clones) is None

    def test_sin_ini_no_inventa_nada(self, tmp_path: pathlib.Path, storage_sin_clones) -> None:
        mo2 = tmp_path / "mo2"
        mo2.mkdir()

        assert _juego_declarado_por_la_instancia_mo2(mo2, storage_root=storage_sin_clones) is None

    def test_game_path_ilegible_no_se_adopta(self, tmp_path: pathlib.Path, storage_sin_clones) -> None:
        mo2 = tmp_path / "mo2"
        mo2.mkdir()
        (mo2 / "ModOrganizer.ini").write_text("[General]\ngamePath=@ByteArray(C:\\\\truncado\n", encoding="utf-8")

        assert _juego_declarado_por_la_instancia_mo2(mo2, storage_root=storage_sin_clones) is None

    def test_con_clones_del_frozen_runtime_no_se_adopta(self, tmp_path: pathlib.Path) -> None:
        """Con Clones registrados el ``gamePath`` puede ser un Clone: la superficie 1 la gobierna P5 (ADR 0012 §29.4)."""
        juego = _juego(tmp_path / "juego")
        mo2 = _ini_mo2(tmp_path / "mo2", game_path=juego)
        storage = tmp_path / "frozen-runtime"
        clones = storage / "state" / "clones"
        clones.mkdir(parents=True)
        (clones / "clone-1.json").write_text("{}", encoding="utf-8")

        assert _juego_declarado_por_la_instancia_mo2(mo2, storage_root=storage) is None

    def test_instancia_global_se_adopta_fuera_de_un_perfil_aislado(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, storage_sin_clones
    ) -> None:
        juego = _juego(tmp_path / "juego")
        local = tmp_path / "localappdata"
        _ini_mo2(local / "ModOrganizer" / "Skyrim Special Edition", game_path=juego)
        monkeypatch.setenv("LOCALAPPDATA", str(local))
        instalacion = tmp_path / "mo2_instalado"
        instalacion.mkdir()

        assert _mismo(_juego_declarado_por_la_instancia_mo2(instalacion, storage_root=storage_sin_clones), juego)

    def test_perfil_aislado_no_lee_la_instancia_global_de_la_maquina(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, storage_sin_clones
    ) -> None:
        """La instancia global es la máquina REAL: leerla bajo aislamiento repetiría P4 dentro del perfil aislado."""
        juego = _juego(tmp_path / "juego_real")
        local = tmp_path / "localappdata"
        _ini_mo2(local / "ModOrganizer" / "Skyrim Special Edition", game_path=juego)
        monkeypatch.setenv("LOCALAPPDATA", str(local))
        monkeypatch.setenv("SKYCLAW_ISOLATED", "1")
        instalacion = tmp_path / "mo2_instalado"
        instalacion.mkdir()

        assert _juego_declarado_por_la_instancia_mo2(instalacion, storage_root=storage_sin_clones) is None

    def test_perfil_aislado_si_lee_el_ini_portable_del_rig(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, storage_sin_clones
    ) -> None:
        monkeypatch.setenv("SKYCLAW_ISOLATED", "1")
        juego = _juego(tmp_path / "juego del rig")
        mo2 = _ini_mo2(tmp_path / "mo2-portable", game_path=juego)

        assert _mismo(_juego_declarado_por_la_instancia_mo2(mo2, storage_root=storage_sin_clones), juego)


# ── Cableado real: start_full ───────────────────────────────────────────────────


def _args(tmp_path: pathlib.Path, mo2_root: pathlib.Path) -> argparse.Namespace:
    return argparse.Namespace(
        db_path=tmp_path / "test.db",
        mo2_root=mo2_root,
        loot_exe=pathlib.Path("loot.exe"),
        operator_chat_id=None,
        staging_dir=None,
        provider=None,
        xedit_exe=None,
        install_dir=tmp_path / "tools",
    )


async def test_start_full_toma_juego_y_descargas_de_la_instancia(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reproduce el rig: MO2 portable, sin ``--staging-dir`` ni ``skyrim_path``, y un Skyrim de Steam detectable."""
    from sky_claw.__main__ import AppContext

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata_vacio"))
    juego_del_rig = _juego(tmp_path / "juego del rig")
    descargas = tmp_path / "mo2-portable" / "bajadas"
    mo2 = _ini_mo2(
        tmp_path / "mo2-portable",
        game_path=juego_del_rig,
        download_directory=str(descargas).replace("\\", "/"),
    )
    (mo2 / "mods").mkdir()
    steam = AsyncMock(return_value=_juego(tmp_path / "steam" / "Skyrim Special Edition"))
    monkeypatch.setattr(auto_detect_mod, "default_storage_root", lambda: tmp_path / "frozen-runtime")

    config_toml = tmp_path / "config.toml"
    config_toml.write_text("")
    with (
        patch.object(Config, "DEFAULT_CONFIG_FILE", config_toml),
        patch.object(app_context_mod.AutoDetector, "find_skyrim", steam),
        patch("keyring.get_password", side_effect=lambda _svc, key: {"nexus_api_key": "k"}.get(key)),
        patch("keyring.set_password"),
    ):
        ctx = AppContext(_args(tmp_path, mo2))
        await ctx.start_minimal()
        await ctx.start_full()

    try:
        assert ctx.network.downloader is not None
        assert _mismo(ctx.network.downloader.staging_dir, descargas), "F5: la descarga no fue a la carpeta de MO2"
        en_disco = tomllib.loads(config_toml.read_text(encoding="utf-8"))
        assert _mismo(en_disco.get("skyrim_path"), juego_del_rig), "P4: se persistió un juego distinto del de MO2"
        steam.assert_not_awaited()
    finally:
        await ctx.stop()


async def test_staging_dir_explicito_sigue_mandando(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sky_claw.__main__ import AppContext

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata_vacio"))
    mo2 = _ini_mo2(tmp_path / "mo2", game_path=None)
    (mo2 / "mods").mkdir()
    explicito = tmp_path / "staging_del_operador"
    args = _args(tmp_path, mo2)
    args.staging_dir = explicito

    config_toml = tmp_path / "config.toml"
    config_toml.write_text("")
    with (
        patch.object(Config, "DEFAULT_CONFIG_FILE", config_toml),
        patch.object(app_context_mod.AutoDetector, "find_skyrim", AsyncMock(return_value=None)),
        patch("keyring.get_password", side_effect=lambda _svc, key: {"nexus_api_key": "k"}.get(key)),
        patch("keyring.set_password"),
    ):
        ctx = AppContext(args)
        await ctx.start_minimal()
        await ctx.start_full()

    try:
        assert ctx.network.downloader is not None
        assert ctx.network.downloader.staging_dir == explicito
    finally:
        await ctx.stop()


# ── Ancla: defaults de ruta del CLI en la unidad del sistema ────────────────────


def test_los_defaults_de_ruta_en_la_unidad_del_sistema_estan_congelados(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un default de ruta nuevo en la unidad del sistema rompe acá hasta que se decide a propósito.

    Los dos que quedan son centinelas que ``AppContext`` reemplaza por la config o la autodetección. ``--staging-dir``
    ya no está: sin valor explícito, la carpeta sale de la instancia MO2.
    """
    from sky_claw import __main__ as main_mod

    config_toml = tmp_path / "config.toml"
    config_toml.write_text("")
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_FILE", config_toml)

    parser = main_mod._build_parser()
    base = SystemPaths.get_base_drive()
    en_la_unidad_del_sistema = {
        accion.dest
        for accion in parser._actions
        if isinstance(accion.default, pathlib.Path) and accion.default.is_relative_to(base)
    }

    assert en_la_unidad_del_sistema == {"mo2_root", "install_dir"}
    assert parser.get_default("staging_dir") is None


# ── Hermano: el asistente inicial también escribe skyrim_path ────────────────────


def _cargar_first_run() -> types.ModuleType:
    """``first_run.py`` no es un paquete importable: se carga por ruta, sin dejar su ``sys.path`` mutado."""
    ruta = RAIZ_DEL_REPO / "local_scripts" / "scripts" / "first_run.py"
    spec = importlib.util.spec_from_file_location("first_run_rutas_mo2", ruta)
    assert spec is not None and spec.loader is not None
    modulo = importlib.util.module_from_spec(spec)
    snapshot = list(sys.path)
    try:
        spec.loader.exec_module(modulo)
    finally:
        sys.path[:] = snapshot
    return modulo


async def test_el_asistente_inicial_propone_el_juego_de_la_instancia(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, storage_sin_clones: pathlib.Path
) -> None:
    """El operador que acepta los defaults del asistente no termina con el Skyrim de Steam si MO2 lanza otro (P4)."""
    first_run = _cargar_first_run()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata_vacio"))
    monkeypatch.setattr(auto_detect_mod, "default_storage_root", lambda: storage_sin_clones)
    juego_del_rig = _juego(tmp_path / "juego del rig")
    steam = _juego(tmp_path / "steam" / "Skyrim Special Edition")
    mo2 = _ini_mo2(tmp_path / "mo2-portable", game_path=juego_del_rig)
    (mo2 / "ModOrganizer.exe").write_bytes(b"MZ")
    config = SimpleNamespace(
        llm_provider="ollama",
        ollama_model="",
        nexus_api_key="",
        mo2_root="",
        skyrim_path="",
        telegram_bot_token="",
        telegram_chat_id="",
        _data={},
        _config_path=tmp_path / "config.toml",
        save=Mock(),
    )
    monkeypatch.setattr(first_run, "Config", lambda: config)
    detectado = {"mo2_root": str(mo2), "skyrim_path": str(steam)}
    monkeypatch.setattr(first_run.AutoDetector, "detect_all", AsyncMock(return_value=detectado))
    monkeypatch.setattr("builtins.input", lambda _pregunta: "")
    monkeypatch.setattr(getpass, "getpass", lambda _pregunta: "")

    await first_run.first_run_wizard()

    assert _mismo(config._data["skyrim_path"], juego_del_rig), "P4: el asistente propuso el juego de Steam"


#: Entradas de la autodetección del juego. Quien las llama elige un ``skyrim_path``.
_AUTODETECCION_DEL_JUEGO = {"find_skyrim", "detect_all"}

#: Quienes autodetectan el juego, congelados por igualdad. Todos consultan antes la instancia MO2.
LLAMADORES_DE_LA_AUTODETECCION_DEL_JUEGO = {
    "sky_claw/app_context.py",
    "local_scripts/scripts/first_run.py",
}


def _nombres_llamados(arbol: ast.AST) -> set[str]:
    nombres: set[str] = set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Call):
            if isinstance(nodo.func, ast.Attribute):
                nombres.add(nodo.func.attr)
            elif isinstance(nodo.func, ast.Name):
                nombres.add(nodo.func.id)
    return nombres


def _nombres_referidos(arbol: ast.AST) -> set[str]:
    """Llamada o referencia: ``asyncio.to_thread(f, ...)`` consulta a ``f`` sin un ``ast.Call`` sobre ella."""
    return {n.id for n in ast.walk(arbol) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(arbol) if isinstance(n, ast.Attribute)
    }


def test_todo_el_que_autodetecta_el_juego_consulta_antes_la_instancia_mo2() -> None:
    """Propiedad: *ningún camino elige el juego por autodetección sin preguntarle antes a la instancia MO2*.

    Un llamador nuevo de ``find_skyrim``/``detect_all`` rompe la igualdad hasta que se decide su receta.
    """
    llamadores: dict[str, bool] = {}
    for carpeta in ("sky_claw", "scripts", "local_scripts"):
        for archivo in sorted((RAIZ_DEL_REPO / carpeta).rglob("*.py")):
            relativo = archivo.relative_to(RAIZ_DEL_REPO).as_posix()
            if relativo == "sky_claw/local/auto_detect.py":
                continue  # donde viven las entradas: detect_all llama a find_skyrim por diseño
            arbol = ast.parse(archivo.read_text(encoding="utf-8"), filename=relativo)
            if _nombres_llamados(arbol) & _AUTODETECCION_DEL_JUEGO:
                llamadores[relativo] = "juego_declarado_por_la_instancia_mo2" in _nombres_referidos(arbol)

    assert set(llamadores) == LLAMADORES_DE_LA_AUTODETECCION_DEL_JUEGO
    assert all(llamadores.values()), f"autodetectan el juego sin consultar la instancia MO2: {llamadores}"
