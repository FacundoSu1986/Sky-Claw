"""Listas de perfiles. La referencia y los tags anteceden a la ejecución."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wb315_lista_ampliada as base
from sky_claw.local.mo2 import wb315_perfil as perfiles
from sky_claw.local.mo2 import wb315_vista as vista

PERFIL = "Partida Ñ"
IDENT = "c8a2d608-35ad-4904-b065-1b404f2094d1"
ORDEN = (*base.PRIMARIOS, "A.esp", "B.esp", "C.esp")
TAGS = [{"plugin": "B.esp", "tags": ["Relev", "Delev"]}]
FUENTES = ("Base", "Elección")
REF = "b" * 64
MODS = "e" * 64


def escribir(p, filas):
    p.write_bytes(("# Lista de MO2\r\n" + "\r\n".join(filas) + "\r\n").encode("utf-8-sig"))


def test_sin_conversion_con_perdida_del_nombre_del_plugin_para_wb315():
    with pytest.raises(ValueError, match="codificación"):
        perfiles.Orden((*base.PRIMARIOS, "雪.esp"), ())


def test_nombre_de_perfil_unicode_independiente_del_archivo_de_plugins():
    o = perfiles.Orden((*base.PRIMARIOS, "Añil.esp"), ())
    p = perfiles.contrato(IDENT, "雪", o, FUENTES, [{"plugin": "Añil.esp", "tags": []}], MODS, REF)
    assert p["profile"] == "雪"
    assert p["order"][-1] == "Añil.esp"


@pytest.fixture()
def instancia(tmp_path: Path):
    mo = tmp_path / "instances" / IDENT / "mo2"
    run = tmp_path / "runs" / IDENT
    game = run / "game"
    data = game / "Data"
    data.mkdir(parents=True)
    perfil = mo / "profiles" / PERFIL
    hermano = mo / "profiles" / "WB315RC"
    for d in (perfil, hermano, mo / "mods/Base", mo / "mods/Elección", mo / "mods/Desactivado", mo / "overwrite"):
        d.mkdir(parents=True)
    for n in base.PRIMARIOS:
        (data / n).write_bytes(b"base")
    for n in ORDEN[len(base.PRIMARIOS) :]:
        (mo / "mods/Base" / n).write_bytes(n.encode("utf8"))
    (mo / "mods/Elección/B.esp").write_bytes(b"seleccionado")
    (mo / "mods/Desactivado/B.esp").write_bytes(b"ausente")
    (mo / "mods/Elección/oculto.esp.mohidden").write_bytes(b"oculto")
    escribir(perfil / "plugins.txt", ["A.esp", "*B.esp", "C.esp"])
    escribir(perfil / "loadorder.txt", ORDEN)
    escribir(perfil / "modlist.txt", ["+Elección", "-Desactivado", "+Base"])
    escribir(hermano / "modlist.txt", ["+Desactivado"])
    return SimpleNamespace(mo=mo, p=perfil, h=hermano, run=run, data=data)


@pytest.mark.parametrize("nombre", [PERFIL, "WB315RC"])
def test_la_prioridad_corresponde_al_perfil_y_no_a_un_nombre_fijo(instancia, nombre):
    s = instancia
    ganador = "Elección" if nombre == PERFIL else "Desactivado"
    resultado = vista.resolver(s.mo, s.data, perfil=nombre)
    assert resultado["b.esp"].archivo == s.mo / "mods" / ganador / "B.esp"
    assert "oculto.esp.mohidden" not in resultado


@pytest.mark.parametrize("inactivos", [(), ("A.esp",), ("A.esp", "C.esp")])
@pytest.mark.parametrize("primarios", [True, False])
def test_la_misma_seleccion_admite_cero_uno_o_varios_inactivos(instancia, inactivos, primarios):
    p = instancia.p
    filas = tuple(n if n in inactivos else "*" + n for n in ORDEN)
    escribir(p / "plugins.txt", filas if primarios else filas[len(base.PRIMARIOS) :])
    orden = perfiles.leer_orden(p)
    assert orden.orden == ORDEN
    assert orden.inactivos == inactivos
    assert orden.activos == tuple(n for n in ORDEN if n not in inactivos)
    assert orden.plugins(True) == filas
    assert orden.plugins(False) == filas[len(base.PRIMARIOS) :]


@pytest.mark.parametrize(
    "caso",
    [
        "orden",
        "primario",
        "desactivado",
        "incompleto",
        "duplicado",
        "parche",
        "activo",
        "ruta",
        "extension",
        "vacio",
        "espacio",
    ],
)
def test_rechaza_un_orden_inconsistente(instancia, caso):
    orden = list(ORDEN)
    plugins = ["A.esp", "*B.esp", "C.esp"]
    if caso == "orden":
        plugins.reverse()
    if caso == "primario":
        orden.pop(1)
    if caso == "desactivado":
        plugins = [orden[0], *["*" + n for n in orden[1:-3]], *plugins]
    if caso == "incompleto":
        plugins.pop()
    if caso == "duplicado":
        orden.append("b.ESP")
        plugins.append("b.ESP")
    if caso in ("parche", "activo", "ruta", "extension", "espacio"):
        n = {
            "parche": "Bashed Patch, 0.esp",
            "activo": "BASHED PATCH, 0.ESP",
            "ruta": "../a.esp",
            "extension": "ajeno.txt",
            "espacio": " C.esp",
        }[caso]
        orden.append(n)
        plugins.append(("*" if caso == "activo" else "") + n)
    if caso == "vacio":
        plugins = []
    escribir(instancia.p / "loadorder.txt", orden)
    escribir(instancia.p / "plugins.txt", plugins)
    with pytest.raises(ValueError):
        perfiles.leer_orden(instancia.p)


def test_mo2_contrasta_todos_los_inactivos_del_perfil(instancia):
    s = instancia
    entradas = vista.resolver(s.mo, s.data, perfil=PERFIL)
    lista = perfiles.leer_orden(s.p)
    obs = {
        "archivos": {n: str(x.archivo) for n, x in entradas.items()},
        "orden": {n.lower(): i for i, n in enumerate(lista.activos)},
        "perfil": PERFIL,
    }
    obs["orden"].update({n.lower(): -1 for n in lista.inactivos})
    vista.contrastar(entradas, obs, list(lista.activos), lista.inactivos, perfil=PERFIL)
    for mal in (
        {**obs, "perfil": "WB315RC"},
        {**obs, "orden": {**obs["orden"], "c.esp": 0}},
        {**obs, "orden": {**obs["orden"], "skyrim.esm": False}},
        {**obs, "archivos": {**obs["archivos"], "b.esp": str(s.mo / "mods/Base/B.esp")}},
    ):
        with pytest.raises(ValueError):
            vista.contrastar(entradas, mal, list(lista.activos), lista.inactivos, perfil=PERFIL)


def _datos(s):
    orden = perfiles.leer_orden(s.p)
    datos = perfiles.contrato(IDENT, PERFIL, orden, FUENTES, TAGS, MODS, REF)
    return orden, datos


def test_no_se_necesita_el_catalogo_historico_para_otros_perfiles(instancia):
    orden, datos = _datos(instancia)
    plan = perfiles.admitir_lista(datos, IDENT, PERFIL, orden, FUENTES, MODS)
    assert plan.activos == (*base.PRIMARIOS, "B.esp")
    assert plan.inactivos == ("A.esp", "C.esp")
    assert plan.fuentes == TAGS
    assert plan.referencia == REF and plan.perfil == PERFIL
    assert plan.mods == FUENTES
    assert plan.orden == ORDEN


@pytest.mark.parametrize(
    "invalido",
    [
        [],
        [{"plugin": "A.esp", "tags": []}],
        [{"plugin": "Z.esp", "tags": []}],
        [{"plugin": "B.esp", "tags": ["Otro"]}],
        [{"plugin": "B.esp", "tags": ["Relev", "Relev"]}],
        [{"plugin": "B.esp", "tags": None}],
        [{"plugin": "B.esp", "tags": [], "extra": 1}],
        TAGS * 2,
    ],
)
def test_las_fuentes_y_los_tags_son_explicitos(instancia, invalido):
    orden, _ = _datos(instancia)
    with pytest.raises(ValueError):
        perfiles.contrato(IDENT, PERFIL, orden, FUENTES, invalido, MODS, REF)


@pytest.mark.parametrize(
    "caso",
    [
        "otro perfil",
        "otro id",
        "otro orden",
        "otra prioridad",
        "cambio en mods",
        "otro activo",
        "schema",
        "sobra",
        "sin referencia",
        "ruta",
    ],
)
def test_no_acepta_un_catalogo_ajeno(instancia, caso):
    orden, datos = _datos(instancia)
    if caso == "otro perfil":
        datos["profile"] = "WB315RC"
    if caso == "otro id":
        datos["run_id"] = "b" * 36
    if caso == "schema":
        datos["schema"] = True
    if caso == "sobra":
        datos["nuevo"] = 1
    if caso == "sin referencia":
        datos["reference_sha256"] = None
    if caso == "ruta":
        datos["reference_path"] = "C:/juego"
    if caso == "otro orden":
        escribir(instancia.p / "loadorder.txt", (*base.PRIMARIOS, "C.esp", "A.esp", "B.esp"))
        escribir(instancia.p / "plugins.txt", ("C.esp", "A.esp", "*B.esp"))
    if caso == "otro activo":
        escribir(instancia.p / "plugins.txt", ("*A.esp", "*B.esp", "C.esp"))
    orden = perfiles.leer_orden(instancia.p)
    mods = FUENTES[::-1] if caso == "otra prioridad" else FUENTES
    inv = "f" * 64 if caso == "cambio en mods" else MODS
    with pytest.raises(ValueError):
        perfiles.admitir_lista(datos, IDENT, PERFIL, orden, mods, inv)


@pytest.mark.parametrize(
    "campo", [PERFIL, r"@ByteArray(Partida \xc3\x91)", "WB315RC", "@ByteArray(Otro)", r"@ByteArray(\xff)"]
)
def test_ini_compara_con_el_valor_qt_real_y_conserva_las_raices(instancia, campo):
    s = instancia
    ini = s.mo / "ModOrganizer.ini"
    ini.write_text(
        f"[General]\nselected_profile={campo}\ngamePath=@ByteArray({(s.run / 'game').as_posix()})\n[Settings]\n",
        encoding="utf8",
    )
    if campo in (PERFIL, r"@ByteArray(Partida \xc3\x91)"):
        lab.exigir_ini_preparado(s.mo, s.run, PERFIL, desde_perfil=True)
    else:
        with pytest.raises(ValueError):
            lab.exigir_ini_preparado(s.mo, s.run, PERFIL, desde_perfil=True)
    ini.write_text(ini.read_text(encoding="utf8") + "profiles_directory=G:/ajena\n", encoding="utf8")
    with pytest.raises(ValueError):
        lab.exigir_ini_preparado(s.mo, s.run, PERFIL, desde_perfil=True)
