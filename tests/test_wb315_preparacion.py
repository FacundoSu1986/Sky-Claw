"""Contrato del asistente local de preparación. Ninguna prueba inicia MO2."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from sky_claw.local.mo2 import wb315_preparacion as prep
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock as puente


@pytest.fixture
def area(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(prep, "_BASE", tmp_path)
    monkeypatch.setattr(puente, "DESTINOS_PREPARADOS", (tmp_path / "rigs", tmp_path / "reconstrucciones"))
    for d in [
        "rigs",
        "reconstrucciones",
        "origenes/Bosque/profiles/Ñire",
        "origenes/Bosque/mods",
        "origenes/Bosque/overwrite",
    ]:
        (tmp_path / d).mkdir(parents=True)
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SKYCLAW_ISOLATED", "1")
    monkeypatch.setattr(prep, "disponible", lambda: True)
    return tmp_path


@pytest.mark.parametrize(
    "entrada", ["", ".", "..", "../Bosque", r"Bosque\otro", "Bosque:algo", "Bosque.", "COM1", "bosque"]
)
def test_rechaza_ruta_o_alias_antes_de_leer(area: Path, entrada: str) -> None:
    with pytest.raises(ValueError):
        prep.perfiles(entrada)
    assert not list((area / "rigs").iterdir())


def test_lista_solo_directorios_y_exige_grafia_exacta(area: Path) -> None:
    (area / "origenes/nota.txt").write_text("texto", encoding="utf8")
    assert prep.origenes() == ("Bosque",)
    assert prep.perfiles("Bosque") == ("Ñire",)
    with pytest.raises(ValueError):
        prep.prever("Bosque", "ñire", "Principal")
    with pytest.raises(ValueError):
        prep.prever("Bosque", "Ñire", "../Principal")


def test_sin_edicion_aislada_no_ofrece_catalogo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SKYCLAW_ISOLATED", raising=False)
    assert not prep.disponible()
    with pytest.raises(ValueError):
        prep.origenes()


def test_raices_cerradas_solo_uuid_de_su_edicion(area: Path) -> None:
    uid = str(uuid4())
    for padre in puente.DESTINOS_PREPARADOS:
        raiz = padre / ("wb315-" + uid)
        raiz.mkdir()
        puente.exigir_instancia(raiz, uid)
        with pytest.raises(ValueError):
            puente.exigir_instancia(raiz, str(uuid4()))
        assert not puente.es_de_calculo(padre / "wb315-basura")
    assert not puente.es_de_calculo(area / ("wb315-" + uid))
    assert puente.es_de_calculo(puente.PADRE_CALCULO / ("wb315-" + uid))


@pytest.mark.parametrize(
    "mod",
    [
        "util.exe",
        "script.DLL",
        "mod.pyd",
        "plugin.esp.ghost",
        "cambios.lnk",
        "Bashed Patch, 0.esp",
        "Bash Patches/a.txt",
        "otro.cmd",
    ],
)
def test_mod_incompatible_se_rechaza_en_frio(area: Path, mod: str) -> None:
    raiz = area / "origenes/Bosque/mods/Mod"
    (raiz / mod).parent.mkdir(parents=True)
    (raiz / mod).write_bytes(b"no usar")
    with pytest.raises(ValueError):
        prep._archivos_mod(raiz)


def test_enlace_duro_no_se_copia(area: Path) -> None:
    a = area / "origenes/Bosque/mods"
    p = a / "Mod"
    p.mkdir()
    (area / "externo").write_bytes(b"origen")
    os.link(area / "externo", p / "archivo.txt")
    with pytest.raises(ValueError):
        prep._archivos_mod(p)


def test_destino_no_se_puede_cambiar_ni_reutilizar(area: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    uid = str(uuid4())
    plan = prep.Plan("Bosque", "Ñire", "Principal", area / "rigs" / ("wb315-" + uid), 1, 2, 0, 42, "a" * 64)

    def falso(*args: object) -> prep.Plan:
        return plan

    monkeypatch.setattr(prep, "_plan", falso)
    for invalido in [replace(plan, huella="b" * 64), replace(plan, raiz=area / "otro"), replace(plan, activos=4)]:
        with pytest.raises(ValueError):
            prep.preparar(invalido)
    assert not plan.raiz.exists() and not (area / "otro").exists()
    plan.raiz.mkdir()
    testigo = plan.raiz / "testigo"
    testigo.write_bytes(b"original")
    with pytest.raises((ValueError, FileExistsError)):
        prep.preparar(plan)
    assert list(plan.raiz.iterdir()) == [testigo] and testigo.read_bytes() == b"original"


def test_error_a_mitad_conserva_parcial_sin_admitir(area: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plan = prep.Plan("Bosque", "Ñire", "Principal", area / "rigs" / ("wb315-" + str(uuid4())), 1, 2, 0, 42, "a" * 64)
    monkeypatch.setattr(prep, "_plan", lambda *args: plan)

    def interrumpida(actual: prep.Plan) -> None:
        (actual.raiz / "parcial").write_bytes(b"evidencia")
        raise OSError("prueba interrumpida")

    monkeypatch.setattr(prep, "_materializar", interrumpida)
    with pytest.raises(OSError, match="interrumpida"):
        prep.preparar(plan)
    assert (plan.raiz / "parcial").read_bytes() == b"evidencia"
    assert not (plan.raiz / "portable.json").exists()


@pytest.mark.parametrize("cambio", ["mod", "lista", "exe", "extra", "ninguno"])
def test_no_admite_deriva_en_el_destino_tras_escribir(area: Path, cambio: str) -> None:
    raiz = area / "rigs" / ("wb315-" + str(uuid4()))
    mo = raiz / "instancia"
    app = raiz / "candidate/mit/SkyClawApp.exe"
    arch = mo / "mods/M/nota.txt"
    lista = mo / "profiles/P/plugins.txt"
    for p in (app, arch, lista):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"original")
    archivos = {
        "mods/M/": "directory",
        "mods/M/nota.txt": prep.lab.digest(arch),
        "profiles/P/plugins.txt": prep.lab.digest(lista),
    }
    esperados = {app: prep.lab.digest(app)}
    if cambio == "ninguno":
        prep._validar_copia(mo, archivos, esperados)
        return
    destino = {"mod": arch, "lista": lista, "exe": app, "extra": arch.with_name("otro.txt")}[cambio]
    destino.write_bytes(b"posterior")
    with pytest.raises(ValueError, match="destino"):
        prep._validar_copia(mo, archivos, esperados)
    assert not (raiz / "portable.json").exists()


def test_publica_solo_despues_de_comprobar_el_destino_y_paquete() -> None:
    import inspect

    fn = inspect.getsource(prep._materializar)
    assert fn.index("_validar_copia(") < fn.index('"portable.json"')
    assert fn.index("port._catalogo(") < fn.index('"portable.json"')
    assert "reservar=False" in fn


def test_sesion_de_receta_recibe_sello_del_manifiesto_ya_emitido() -> None:
    """Reproduce panel02: stock.receta exige bool(sesion.sello) vía exigir_lanzamiento."""
    import ast
    import inspect

    fn = inspect.getsource(prep._materializar)
    assert fn.index('"manifest.json"') < fn.index("port.Sesion(")
    assert fn.index("port._catalogo(") < fn.index("port.Sesion(")
    assert fn.index("port.Sesion(") < fn.index("_validar_copia(")
    assert fn.index("port._catalogo(") < fn.index('"portable.json"')

    arbol = ast.parse(inspect.getsource(prep._materializar).lstrip())
    llamadas_sesion = [
        n
        for n in ast.walk(arbol)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "Sesion"
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "port"
    ]
    assert len(llamadas_sesion) == 1
    llamada = llamadas_sesion[0]
    tiene_sello = len(llamada.args) >= 4 or any(kw.arg == "sello" for kw in llamada.keywords)
    assert tiene_sello, "port.Sesion debe recibir el sello del manifiesto antes de invocar stock.receta"


def test_accion_no_aparece_en_otra_sesion_aislada() -> None:
    import ast

    f = Path(__file__).resolve().parents[1] / "sky_claw/app/gui/sky_claw_gui.py"
    nodos = [
        i
        for i in ast.walk(ast.parse(f.read_text("utf-8")))
        if isinstance(i, ast.If) and any(isinstance(t, ast.Assign) and "on_copia_wb" in ast.unparse(t) for t in i.body)
    ]
    assert len(nodos) == 1 and ast.unparse(nodos[0].test) == "copia_wb_disponible()"


@pytest.mark.skipif(os.name != "nt", reason="edición congelada de Windows")
def test_disponibilidad_kit_y_exe_de_copia(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = tmp_path
    monkeypatch.setattr(prep, "_BASE", base)
    app = base / "kit/SkyClawApp.exe"
    app.parent.mkdir()
    app.write_bytes(b"prueba")
    hogar = base / "sesion"
    hogar.mkdir()
    for k in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP"):
        monkeypatch.setenv(k, str(hogar))
    monkeypatch.setenv("SKYCLAW_ISOLATED", "1")
    monkeypatch.setattr(prep.sys, "frozen", True, raising=False)
    monkeypatch.setattr(prep.sys, "executable", str(app))
    assert prep.disponible()
    monkeypatch.setattr(prep.sys, "executable", str(base / "rigs/copia/candidate/mit/SkyClawApp.exe"))
    assert not prep.disponible()
    monkeypatch.setattr(prep.sys, "executable", str(app))
    monkeypatch.setenv("TEMP", str(base))
    assert not prep.disponible()


@pytest.mark.skipif(os.name != "nt", reason="edición congelada de Windows")
def test_disponibilidad_kit_independiente_y_rechazo_en_copia(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kit = tmp_path / "mi_kit"
    (kit / "base").mkdir(parents=True)
    (kit / "SkyClawWB315LL").mkdir()
    exe = kit / "SkyClawApp.exe"
    exe.write_bytes(b"exe")
    sesion = tmp_path / "sesion_usuario"
    sesion.mkdir()
    for k in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP"):
        monkeypatch.setenv(k, str(sesion))
    monkeypatch.setenv("SKYCLAW_ISOLATED", "1")
    monkeypatch.delenv("SKYCLAW_WB315_KIT_DIR", raising=False)
    monkeypatch.setattr(prep.sys, "frozen", True, raising=False)
    monkeypatch.setattr(prep.sys, "executable", str(exe))
    assert prep.disponible()
    # Si hay portable.json en la raíz, se trata de una copia y nunca ofrece el asistente.
    (kit / "portable.json").write_text("{}", encoding="utf-8")
    assert not prep.disponible()
    (kit / "portable.json").unlink()
    assert prep.disponible()
    # Entorno apuntando dentro del kit se rechaza.
    monkeypatch.setenv("TEMP", str(kit))
    assert not prep.disponible()


def test_alta_de_biblioteca_y_destino_de_usuario(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    bib = tmp_path / "mi_bib"
    dest = tmp_path / "mi_dest"
    perfil = bib / "profiles/BosqueTest"
    (bib / "mods/ModA").mkdir(parents=True)
    (bib / "overwrite").mkdir(parents=True)
    perfil.mkdir(parents=True)
    for lista in ("modlist.txt", "plugins.txt", "loadorder.txt"):
        (perfil / lista).write_text("", encoding="utf-8")
    dest.mkdir()
    monkeypatch.setattr(prep, "_BASE", tmp_path / "base_inexistente")
    monkeypatch.setattr(puente, "DESTINOS_PREPARADOS", (tmp_path / "rigs_no_existe",))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(prep, "disponible", lambda: True)
    monkeypatch.setattr(prep.shutil, "disk_usage", lambda _: type("U", (), {"free": 50 * 1024**3})())

    assert prep.registrar_biblioteca("BosqueUsuario", bib) == "BosqueUsuario"
    assert prep.origenes() == ("BosqueUsuario",)
    assert prep.perfiles("BosqueUsuario") == ("BosqueTest",)

    # Rechaza duplicado case-insensitive.
    with pytest.raises(ValueError, match="equivalente"):
        prep.registrar_biblioteca("bosqueusuario", bib)

    # Rechaza overwrite sucio sin alterar el origen.
    (bib / "overwrite/sucio.esp").write_bytes(b"x")
    with pytest.raises(ValueError, match="overwrite"):
        prep.registrar_biblioteca("OtraBib", bib)
    (bib / "overwrite/sucio.esp").unlink()

    # Destino válido se registra y persiste en catálogo aislado.
    assert prep.registrar_destino("DestinoUsuario", dest) == "DestinoUsuario"
    assert prep.destinos() == ("DestinoUsuario",)

    # Rechaza destino solapado con biblioteca o con HOME.
    with pytest.raises(ValueError, match="biblioteca"):
        prep.registrar_destino("DentroDeBib", bib / "mods")
    home.mkdir(parents=True, exist_ok=True)
    with pytest.raises(ValueError, match="HOME"):
        prep.registrar_destino("DentroDeHome", home)

    # Rechaza destino con menos de 30 GiB libres.
    monkeypatch.setattr(prep.shutil, "disk_usage", lambda _: type("U", (), {"free": 5 * 1024**3})())
    with pytest.raises(ValueError, match="30 GiB"):
        prep.registrar_destino(
            "PocoEspacio", tmp_path / "otro_dest" if (tmp_path / "otro_dest").mkdir() or True else tmp_path
        )


def test_configurar_escribe_loot_local_only_compatible_con_stage6(tmp_path: Path) -> None:
    import tomllib
    from unittest.mock import patch

    from sky_claw.app.gui.sky_claw_gui import _loot_local_only_en_config
    from sky_claw.local.tools import wrye_bash_service as wb_service

    raiz = tmp_path / "copia"
    ident = str(uuid4())
    mo = raiz / "instances" / ident / "mo2"
    run = raiz / "runs" / ident
    perfil = "BosqueTest"
    (mo / "profiles" / perfil).mkdir(parents=True)
    for n in ("plugins.txt", "loadorder.txt", "Skyrim.ini", "SkyrimCustom.ini", "SkyrimPrefs.ini"):
        (mo / "profiles" / perfil / n).write_text("", encoding="utf-8")
    (run / "game").mkdir(parents=True)
    (run / prep.copia._INI).parent.mkdir(parents=True, exist_ok=True)
    (run / prep.copia._INI).write_bytes(b"ini")

    sid = prep.vfs_instance_id(mo)
    loot_exe = raiz / "controller/loot-private" / sid / "LOOT.exe"
    loot_exe.parent.mkdir(parents=True, exist_ok=True)
    loot_exe.write_bytes(b"loot")
    wb_exe = raiz / "standalone315/Mopy/Wrye Bash.exe"
    wb_exe.parent.mkdir(parents=True, exist_ok=True)
    wb_exe.write_bytes(b"wb")

    with (
        patch.object(prep, "_copiar"),
        patch.object(prep, "MO2BridgeInstaller") as inst,
    ):
        inst.return_value.install.return_value = mo / "plugins/skyclaw_bridge"
        prep._configurar(raiz, mo, run, perfil, sid)

    cfg_path = raiz / "controller/home/.sky_claw/config.toml"
    parsed = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    assert parsed.get("loot_local_only") is True
    assert "loot_local_only" not in parsed["stage6"]
    assert wb_service._stage6_options(parsed["stage6"]) == wb_service.Stage6Options(
        mode=wb_service.Stage6Mode.HEADLESS_EXPERIMENTAL,
        operator_opt_in=True,
        profile=perfil,
        agent_opt_in=False,
    )
    assert _loot_local_only_en_config(cfg_path) is True


def test_kit_independiente_ignora_origenes_y_destinos_legado(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    legado = tmp_path / "g57"
    (legado / "origenes/BosqueLegado").mkdir(parents=True)
    (legado / "rigs").mkdir(parents=True)
    (legado / "reconstrucciones").mkdir(parents=True)
    kit_nuevo = tmp_path / "g58/kit"
    kit_nuevo.mkdir(parents=True)
    home = tmp_path / "g58/home"
    home.mkdir(parents=True)
    monkeypatch.setattr(prep, "_BASE", legado)
    monkeypatch.setattr(puente, "DESTINOS_PREPARADOS", (legado / "rigs", legado / "reconstrucciones"))
    monkeypatch.setattr(prep, "_kit_dir", lambda: kit_nuevo)
    monkeypatch.setenv("HOME", str(home))
    assert prep.disponible()
    assert prep.origenes() == ()
    assert prep.destinos() == ()
    with pytest.raises(ValueError, match="no admitido"):
        prep._padre("Principal")


def test_ini_codifica_gamepath_con_espacios_y_unicode(tmp_path: Path) -> None:
    import configparser

    from sky_claw.local.frozen_runtime.effective_runtime.mo2_ini import leer_game_path_de_mo2
    from sky_claw.local.frozen_runtime.effective_runtime.models import ObservationState
    from sky_claw.local.mo2 import wb315_candidate_lab as lab

    run = tmp_path / "Destinos Usuario Ñandú Árbol" / "runs" / str(uuid4())
    juego = run / "game"
    mo2 = tmp_path / "Destinos Usuario Ñandú Árbol" / "mo2"
    juego.mkdir(parents=True)
    mo2.mkdir(parents=True)
    perfil = "Bosque de Ñire 86"
    plantilla = b"[General]\ngamePath=@ByteArray(C:/Viejo)\nselected_profile=@ByteArray(Default)\n"
    generado = prep._ini(plantilla, juego, perfil)
    ini_path = mo2 / "ModOrganizer.ini"
    ini_path.write_bytes(generado)

    evidencia = leer_game_path_de_mo2(ini_path)
    assert evidencia.state is ObservationState.OBSERVED
    assert evidencia.path is not None and Path(evidencia.path).resolve() == juego.resolve()

    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(generado.decode("utf-8"))
    gp = parser.get("General", "gamePath")
    assert "\\x" in gp  # codificación @ByteArray independiente del codec de Qt
    assert gp.isascii()
    lab.exigir_ini_preparado(mo2, run, perfil, desde_perfil=True)
