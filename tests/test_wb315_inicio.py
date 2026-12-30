"""Primer uso de WB315. Sólo se simulan los procesos, el PE de LOOT y la red."""

from __future__ import annotations

import json
import shutil
import tomllib
from pathlib import Path

import pytest

from sky_claw.local.loot import masterlist_provision as listas
from sky_claw.local.mo2.bridge_bundle import RUTA_DEL_BUNDLE, digest_del_bundle_del_producto
from sky_claw.local.mo2.vfs_broker import vfs_instance_id
from sky_claw.local.mo2.vfs_contracts import VFS_PROTOCOL_VERSION
from tests.test_wb315_externo import _ensayo, _inventario, _perfil

_JUEGO = "Skyrim Special Edition"
_VERSION = "0.29.2"


def _instalar(lanzamiento, mo, exe):
    assert lanzamiento.comando == (str(exe), "--mode", "install-vfs-bridge", "--mo2-root", str(mo))
    instancia = vfs_instance_id(mo)
    base = Path(lanzamiento.entorno["HOME"]) / ".sky_claw"
    plugin = mo / "plugins/skyclaw_bridge"
    shutil.copytree(RUTA_DEL_BUNDLE, plugin, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
    descriptor = base / "vfs_bridge" / instancia / f"{instancia}.json"
    cuerpo = {
        "protocol_version": VFS_PROTOCOL_VERSION,
        "instance_id": instancia,
        "worker_executable": str(exe),
        "worker_prefix": ["--vfs-worker"],
        "descriptor_path": str(descriptor),
        "bundle_digest": digest_del_bundle_del_producto(),
    }
    (plugin / "bridge_config.json").write_text(json.dumps(cuerpo), encoding="utf8")


@pytest.fixture
def ingreso(tmp_path, monkeypatch):
    from scripts import wb315_panel as cli
    from sky_claw.local.mo2 import wb315_inicio as inicio

    _, aux = _ensayo(tmp_path, monkeypatch)
    raiz = tmp_path / "Copia Ñ"
    mo, juego, perfil = _perfil(raiz, monkeypatch)
    carpeta = mo / "profiles" / perfil
    (mo / "plugins").mkdir()
    (juego / "SkyrimSE.exe").write_bytes(b"test sin ejecucion")
    (carpeta / "Skyrim.ini").write_bytes(b"[General]\nsLanguage=ENGLISH\n[Launcher]\nbEnableFileSelection=1\n")
    (carpeta / "settings.ini").write_bytes(b"[General]\nLocalSettings=true\nLocalSaves=false\n")
    for n in ("SkyrimCustom.ini", "SkyrimPrefs.ini"):
        (carpeta / n).write_bytes(b"[General]\n")
    exe = tmp_path / "dist/SkyClawApp.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"gui de prueba")
    loot = raiz / "LOOT/LOOT.exe"
    loot.parent.mkdir()
    loot.write_bytes(b"solo un doble del PE")
    cache = tmp_path / "Listas previas"
    for p, url, b in [
        (listas.prelude_path(cache), listas.prelude_url(_VERSION), b"common: []"),
        (listas.masterlist_path(cache, _JUEGO), listas.masterlist_url(_JUEGO, _VERSION), b"plugins: []"),
    ]:
        p.parent.mkdir(parents=True)
        p.write_bytes(b)
        p.with_name(p.name + ".skyclaw-source").write_text(url, encoding="utf8")
    (cache / "settings.toml").write_bytes(b"esto nunca se copia")
    monkeypatch.setattr(cli, "_windows", lambda: True)
    monkeypatch.setattr(inicio, "read_loot_binary_version", lambda p: _VERSION if p == loot else "0.0.0")
    monkeypatch.setattr(inicio, "_LARGO_MAXIMO", 400)  # las carpetas de pytest son largas
    monkeypatch.setenv("SKYCLAW_ALLOW_DEV_WORKER", "1")
    monkeypatch.setenv("SKY_CLAW_GUI_NO_BROWSER", "1")
    monkeypatch.setenv("NEXUS_API_KEY", "no propagar")
    acciones = []

    def ejecutar(lanzamiento):
        acciones.append(lanzamiento)
        if "install-vfs-bridge" in lanzamiento.comando:
            _instalar(lanzamiento, mo, exe)
        return 0

    monkeypatch.setattr(cli, "_ejecutar", ejecutar)
    comunes = ["--copia", str(raiz), "--perfil", perfil, "--sky-claw", str(exe), "--auxiliar", str(aux)]

    def invocar(accion="preparar", *extra):
        if accion == "preparar" and not extra:
            extra = ("--confirmo-copia", "--listas", str(cache))
        return cli.main([accion, *comunes, *extra])

    return invocar, acciones, raiz, carpeta, cache, cli, inicio


def test_primera_vez_prepara_solo_la_copia_y_reutiliza_el_contrato_del_panel(ingreso, tmp_path, monkeypatch):
    from sky_claw import __main__ as app
    from sky_claw.app.modes.stage6_mode import validate_stage6_config

    invocar, acciones, raiz, carpeta, cache, _, _ = ingreso
    perfil, mo = carpeta.name, raiz / "MO2"
    privados = raiz / "WB315"
    control = privados / "control"
    home = control / "home/.sky_claw"
    salida = privados / "salida"
    antes = [_inventario(p) for p in (carpeta, raiz / "Skyrim SE", cache)]
    assert invocar() == 0
    assert len(acciones) == 1 and acciones[0].directorio == control
    assert antes == [_inventario(p) for p in (carpeta, raiz / "Skyrim SE", cache)]
    metadatos = home / "state/loot" / vfs_instance_id(mo) / perfil
    esperado = _inventario(cache)
    del esperado[Path("settings.toml")]
    assert _inventario(metadatos) == esperado
    config = home / "config.toml"
    conf = tomllib.loads(config.read_text(encoding="utf8"))
    assert conf["loot_local_only"] is True
    assert conf["stage6"] == {
        "mode": "headless_experimental",
        "profile": perfil,
        "operator_opt_in": True,
        "agent_opt_in": False,
    }
    assert invocar("panel") == invocar("mo2") == 0
    _, panel, organizador = acciones
    monkeypatch.setenv("SKYCLAW_ISOLATED", "1")
    args = app._parse_args(list(panel.comando[1:]))
    seleccion = validate_stage6_config(conf, config, args)
    assert seleccion.destino == salida and seleccion.auxiliar == tmp_path / "auxiliar"
    assert Path(args.db_path) == privados / "admin/mod_registry.db"
    assert organizador.comando == (str(mo / "ModOrganizer.exe"),) and organizador.directorio == mo
    for lanzador, base in [(acciones[0], control), (panel, control), (organizador, privados / "organizador")]:
        assert lanzador.entorno["SKYCLAW_ISOLATED"] == "1"
        assert lanzador.entorno["PYTHON_KEYRING_BACKEND"] == "keyring.backends.fail.Keyring"
        for nombre in ("TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "HOME", "USERPROFILE"):
            ruta = Path(lanzador.entorno[nombre])
            assert ruta.is_dir() and ruta.is_relative_to(base)
        assert {"SKYCLAW_ALLOW_DEV_WORKER", "SKY_CLAW_GUI_NO_BROWSER", "NEXUS_API_KEY"}.isdisjoint(lanzador.entorno)
    org = privados / "organizador"
    assert (org / "local" / _JUEGO / "plugins.txt").read_bytes() == (carpeta / "plugins.txt").read_bytes()
    assert (org / "home/Documents/My Games" / _JUEGO / "Skyrim.ini").read_bytes() == (
        carpeta / "Skyrim.ini"
    ).read_bytes()
    assert invocar("panel", "--navegador-manual") == 0
    assert acciones[-1].entorno["SKY_CLAW_GUI_NO_BROWSER"] == "1"
    assert not list(salida.iterdir()) and not list(raiz.rglob("Bashed Patch, 0.esp"))


@pytest.mark.parametrize(
    "caso", ["juego", "perfil", "ini", "puente", "salida", "aux", "local", "origen", "yaml", "otro"]
)
def test_entrada_no_admisible_no_instala_ni_corrige_el_perfil(ingreso, tmp_path, caso, capsys):
    invocar, acciones, raiz, carpeta, cache, _, _ = ingreso
    destino = {
        "juego": raiz / "MO2/ModOrganizer.ini",
        "perfil": carpeta / "plugins.txt",
        "ini": carpeta / "Skyrim.ini",
        "puente": raiz / "MO2/plugins/skyclaw_bridge/bridge_config.json",
        "salida": raiz / "WB315/resultado.txt",
        "aux": tmp_path / "auxiliar/sources/LICENSE.md",
        "local": carpeta / "settings.ini",
        "origen": cache / "prelude/prelude.yaml.skyclaw-source",
        "yaml": listas.masterlist_path(cache, _JUEGO),
        "otro": raiz / "otra/carpeta",
    }[caso]
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(b"[General]\nLocalSettings=false\n" if caso == "local" else b"ajeno")
    antes = _inventario(tmp_path)
    assert invocar() != 0 and acciones == []
    assert capsys.readouterr().err
    assert antes == _inventario(tmp_path)


@pytest.mark.parametrize(
    "caso", ["gui", "loot", "aux", "config", "descriptor", "bundle", "origen", "recibo", "registro"]
)
def test_revalida_antes_de_abrir_y_nunca_reinstala_encima(ingreso, tmp_path, caso):
    invocar, acciones, raiz, carpeta, _, _, _ = ingreso
    assert invocar() == 0
    assert invocar() != 0
    home = raiz / "WB315/control/home/.sky_claw"
    mo = raiz / "MO2"
    puente = mo / "plugins/skyclaw_bridge"
    destino = {
        "gui": tmp_path / "dist/SkyClawApp.exe",
        "loot": raiz / "LOOT/LOOT.exe",
        "aux": tmp_path / "auxiliar/sources/LICENSE.md",
        "config": home / "config.toml",
        "descriptor": puente / "bridge_config.json",
        "bundle": puente / "plugin.py",
        "origen": listas.prelude_path(home / "state/loot" / vfs_instance_id(mo) / carpeta.name),
        "recibo": raiz / "WB315/sesion.json",
        "registro": home / "vfs_bridge" / vfs_instance_id(mo) / f".{vfs_instance_id(mo)}.quarantine",
    }[caso]
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(b"ajeno")
    antes = _inventario(tmp_path)
    assert invocar("panel") != 0 and invocar("mo2") != 0 and len(acciones) == 1
    assert antes == _inventario(tmp_path)


def test_descarga_explicita_usa_el_gateway_con_la_rama_de_ese_loot(ingreso, monkeypatch):
    invocar, acciones, _, _, _, cli, _ = ingreso
    visitas = []

    async def descargar(url):
        visitas.append(url)
        return b"common: []" if "prelude" in url else b"plugins: []"

    monkeypatch.setattr(cli, "_descarga", lambda: descargar)
    assert invocar("preparar", "--confirmo-copia", "--descargar-listas") == 0
    assert visitas == [listas.prelude_url(_VERSION), listas.masterlist_url(_JUEGO, _VERSION)]
    assert invocar("panel") == 0 and len(visitas) == 2 and len(acciones) == 2


def test_fallo_de_red_no_habilita_la_sesion(ingreso, monkeypatch):
    invocar, acciones, raiz, _, _, cli, _ = ingreso

    async def falla(_url):
        raise OSError("red no disponible")

    monkeypatch.setattr(cli, "_descarga", lambda: falla)
    assert invocar("preparar", "--confirmo-copia", "--descargar-listas") != 0
    assert not acciones and not (raiz / "WB315/sesion.json").exists()
    assert invocar("panel") != 0 and not acciones


@pytest.mark.parametrize("codigo", [0, 3, 17])
def test_el_instalador_debe_terminar_bien_y_dejar_el_puente_exacto(ingreso, codigo, monkeypatch):
    invocar, _, raiz, _, _, cli, _ = ingreso
    monkeypatch.setattr(cli, "_ejecutar", lambda _: codigo)
    assert invocar() != 0
    assert not (raiz / "WB315/sesion.json").exists()
    assert invocar("mo2") != 0 and invocar("panel") != 0


@pytest.mark.parametrize("args", [("--descargar-listas",), ("--confirmo-copia",), ("--confirmo-copia", "--activar")])
def test_sin_confirmar_copia_y_origen_no_hay_preparacion(ingreso, args):
    invocar, acciones, raiz, *_ = ingreso
    with pytest.raises(SystemExit) as salida:
        invocar("preparar", *args)
    assert salida.value.code == 2 and not acciones and not (raiz / "WB315").exists()


def test_el_comando_declara_aislamiento_antes_de_cargar_sky_claw(monkeypatch):
    """El paquete inicializa el perfil al importarse. Interceptar antes de importarlo."""
    import builtins
    import os
    import runpy
    import sys

    original = builtins.__import__
    entornos = []

    class PrimerImportError(Exception):
        pass

    def observar(nombre, *args, **kwargs):
        if nombre == "sky_claw" or nombre.startswith("sky_claw."):
            entornos.append(os.environ.get("SKYCLAW_ISOLATED"))
            raise PrimerImportError
        return original(nombre, *args, **kwargs)

    monkeypatch.delenv("SKYCLAW_ISOLATED", raising=False)
    monkeypatch.setattr(
        sys, "argv", ["wb315_panel", "panel", "--copia", "x", "--perfil", "p", "--sky-claw", "x", "--auxiliar", "x"]
    )
    monkeypatch.setattr(builtins, "__import__", observar)
    with pytest.raises(PrimerImportError):
        runpy.run_path(str(Path(__file__).parents[1] / "scripts/wb315_panel.py"), run_name="__main__")
    assert entornos == ["1"]


def test_no_instala_si_cambia_el_exe_durante_la_provision_de_loot(ingreso, tmp_path, monkeypatch):
    invocar, acciones, raiz, _, _, cli, _ = ingreso

    async def descargar(url):
        (tmp_path / "dist/SkyClawApp.exe").write_bytes(b"cambio posterior")
        return b"common: []" if "prelude" in url else b"plugins: []"

    monkeypatch.setattr(cli, "_descarga", lambda: descargar)
    assert invocar("preparar", "--confirmo-copia", "--descargar-listas") != 0
    assert not acciones and not (raiz / "WB315/sesion.json").exists()


def test_lectura_fallida_no_abre_mo2_ni_admite_preparacion_parcial(ingreso, monkeypatch, capsys):
    invocar, acciones, raiz, _, _, _, inicio = ingreso

    def lectura_denegada(_p):
        raise PermissionError("lectura simulada")

    monkeypatch.setattr(inicio, "read_loot_binary_version", lectura_denegada)
    assert invocar() != 0 and "lectura simulada" in capsys.readouterr().err
    assert not acciones and not (raiz / "WB315").exists()


def test_la_guia_de_uso_no_pide_comandos():
    """Quien usa el asistente no escribe nada en una consola. Los comandos tienen su propia página."""
    guia = (Path(__file__).parents[1] / "docs/user/wb315.md").read_text(encoding="utf8")
    assert "\x60\x60\x60" not in guia and "scripts.wb315_panel" not in guia
    assert "](wb315_consola.md)" in guia


def test_los_comandos_de_la_guia_usan_un_interprete_que_sobrevive_al_build():
    import re

    from scripts.wb315_panel import _opciones

    texto = (Path(__file__).parents[1] / "docs/user/wb315_consola.md").read_text(encoding="utf8")
    bloques = "\n".join(re.findall(r"\x60{3}powershell\n(.*?)\x60{3}", texto, re.S))
    [temporal] = re.findall(r'--build-dir "([^"]+)"', bloques)
    [interprete] = re.findall(r'^\$py = "([^"]+)"', bloques, re.M)
    assert not interprete.lower().startswith(temporal.lower() + "\\"), "El build retira su propio entorno temporal"
    [persistente] = re.findall(r'--prepare-venv "([^"]+)"', bloques)
    assert interprete == persistente + r"\Scripts\python.exe"
    [opciones] = re.findall(r"\$opciones = @\((.*?)\n\)", bloques, re.S)
    comunes = re.findall(r'"([^"]+)"', opciones)
    lineas = re.findall(r"^& \$py -B -X utf8 -m scripts.wb315_panel (.+)$", bloques, re.M)
    assert [linea.split()[0] for linea in lineas] == ["preparar", "panel", "mo2", "reconciliar"]
    for linea in lineas:
        accion, variable, *extras = linea.split()
        assert variable == "@opciones"
        args = _opciones([accion, *comunes, *extras])
        assert args.sky_claw.endswith(r"\dist\SkyClawApp.exe")
        assert args.auxiliar.endswith(r"\build\dist\SkyClawWB315LL")
        if accion == "preparar":
            assert args.confirmo_copia and args.descargar_listas and not args.listas
        elif accion == "reconciliar":
            assert args.accion == "reconciliar" and not extras
            assert not hasattr(args, "confirmo_copia")


def test_rechaza_identidad_de_otra_instancia_antes_de_crear_el_estado(tmp_path):
    from sky_claw.local.mo2 import wb315_preparacion as prep

    mo = tmp_path / "MO2"
    mo.mkdir()
    raiz = tmp_path / "copia"
    raiz.mkdir()
    ajena = prep.vfs_instance_id(tmp_path / "otro")
    with pytest.raises(ValueError, match="instancia"):
        prep._configurar(raiz, mo, tmp_path / "run", "Perfil", ajena)
    assert not list(raiz.iterdir())


def test_orden_e_inventario_comparten_la_carpeta_de_mods_admitida(ingreso, monkeypatch):
    invocar, acciones, raiz, _, _, _, inicio = ingreso
    resolver = inicio.resolve_loot_data_path
    leer = inicio.externo.inventario_perfil
    inventarios, ordenes = [], []

    def inventario(*args, **kwargs):
        vista = leer(*args, **kwargs)
        inventarios.append(vista)
        return vista

    def resolver_observado(**kwargs):
        ordenes.append(kwargs["mods_dir"])
        return resolver(**kwargs)

    monkeypatch.setattr(inicio.externo, "inventario_perfil", inventario)
    monkeypatch.setattr(inicio, "resolve_loot_data_path", resolver_observado)
    assert invocar() == 0 and acciones
    assert ordenes and inventarios
    assert all(vista.mods_dir == raiz / "MO2" / "mods" for vista in inventarios)
    assert ordenes == [vista.mods_dir for vista in inventarios]


def test_mod_directory_ajeno_impide_preparar_o_instalar(ingreso, tmp_path):
    invocar, acciones, raiz, _, _, _, _ = ingreso
    otra = tmp_path / "Biblioteca ajena"
    otra.mkdir()
    ini = raiz / "MO2" / "ModOrganizer.ini"
    import configparser

    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(ini, encoding="utf-8-sig")
    if not cfg.has_section("Settings"):
        cfg.add_section("Settings")
    cfg["Settings"]["mod_directory"] = otra.as_posix()
    with ini.open("w", encoding="utf8") as f:
        cfg.write(f)
    assert invocar() != 0
    assert not acciones and not (raiz / "WB315").exists()
    assert not list(otra.iterdir())
