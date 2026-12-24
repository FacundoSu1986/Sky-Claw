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
