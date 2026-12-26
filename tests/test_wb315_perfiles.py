"""Selección de perfil para la ejecución aislada de WB315 con MO2 original."""

from __future__ import annotations

import importlib
from types import SimpleNamespace

import pytest

from sky_claw.local.mo2 import wb315_stock as stock
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock as puente

RUN = "c8a2d608-35ad-4904-b065-1b404f2094d1"
INICIO = "de765a3f-2ca8-41a3-b4d4-59db91448cf7"
PERFIL = "Aventura de Ñandú"


def perfiles():
    return importlib.import_module("sky_claw.local.mo2.wb315_perfil")


@pytest.fixture()
def copia(tmp_path, monkeypatch):
    monkeypatch.setattr(puente, "PADRE_PERFILES", tmp_path, raising=False)
    raiz = tmp_path / "wb315-g55-07"
    mo = raiz / "instances" / RUN / "mo2"
    game = raiz / "runs" / RUN / "game"
    game.mkdir(parents=True)
    for nombre in ("Default", "Segundo", PERFIL, "Aventura del Sur", "探索者"):
        (mo / "profiles" / nombre).mkdir(parents=True)
    return raiz, mo, game


@pytest.mark.parametrize("nombre", ["Default", "Segundo", PERFIL, "Aventura del Sur", "探索者"])
def test_el_perfil_elegido_llega_al_ticket_y_a_qt(copia, monkeypatch, nombre):
    raiz, mo, game = copia
    monkeypatch.setattr(stock, "_sello", lambda *args: "a" * 64)
    monkeypatch.setattr(puente, "validar", lambda r, m, j: RUN)
    assert stock.es_copia(raiz)
    sesion = stock.admitir(raiz, RUN, nombre, "build")
    assert sesion.salida.perfil == nombre
    ticket = puente.sesion(mo, sesion.salida.lanzamiento, nombre)
    assert ticket == sesion.salida
    organizador = SimpleNamespace(
        managedGame=lambda: SimpleNamespace(gameDirectory=lambda: SimpleNamespace(absolutePath=lambda: str(game))),
        profileName=lambda: nombre,
    )
    ticket.exigir_juego(organizador)
    organizador.profileName = lambda: "WB315RC"
    with pytest.raises(ValueError, match="perfil"):
        ticket.exigir_juego(organizador)


@pytest.mark.parametrize(
    "nombre",
    [
        None,
        [],
        "",
        ".",
        "..",
        "G:/a",
        r"A\B",
        "C:",
        "A:B",
        "Perfil.",
        " Perfil",
        "Perfil ",
        "COM¹",
        "NUL.esp",
        "A\tB",
        "*",
        "Aux",
        "A" * 241,
    ],
)
def test_nombre_invalido_no_llega_al_disco(copia, nombre):
    raiz, mo, _ = copia
    with pytest.raises(ValueError):
        puente.SalidaStock(raiz, RUN, INICIO, nombre)


@pytest.mark.parametrize("nombre", ["default", "SEGUNDO", "WB315RC", "Desconocido", "Aventura de N\u0303andú"])
def test_no_adopta_el_hermano_ni_acepta_un_alias(copia, nombre):
    raiz, mo, _ = copia
    with pytest.raises(ValueError, match="perfil"):
        perfiles().carpeta(mo, nombre)


def test_colision_de_representaciones_de_unicode(copia):
    _, mo, _ = copia
    (mo / "profiles" / "Aventura de N\u0303andú").mkdir()
    with pytest.raises(ValueError, match="perfil"):
        perfiles().carpeta(mo, PERFIL)


@pytest.mark.parametrize(
    ("campo", "nombre"),
    [
        ("Viaje", "Viaje"),
        ("@ByteArray(Aventura del Sur)", "Aventura del Sur"),
        (r"@ByteArray(Aventura de \xc3\x91\x61nd\xc3\xba)", PERFIL),
        ('"@ByteArray(Perfil, uno)"', "Perfil, uno"),
        (r"@ByteArray(\xe6\x8e\xa2\xe7\xb4\xa2\xe8\x80\x85)", "探索者"),
    ],
)
def test_interpreta_la_grafia_de_qsettings(campo, nombre):
    assert perfiles().nombre_en_ini(campo) == nombre


@pytest.mark.parametrize(
    "campo",
    [
        r"@ByteArray(Otro\x2fPerfil)",
        r"@ByteArray(\xff)",
        r"@ByteArray(\x123)",
        r"@ByteArray(\q)",
        "@ByteArray(A",
        "@Variant(x)",
        r"@ByteArray(\x00)",
        "",
    ],
)
def test_no_cambia_de_perfil_ante_un_ini_malformado(campo):
    with pytest.raises(ValueError):
        perfiles().nombre_en_ini(campo)


def test_el_modo_de_perfiles_no_cruza_ediciones(copia, monkeypatch):
    raiz, _, _ = copia
    monkeypatch.setattr(puente, "PADRE", raiz.parent / "viejo")
    anterior = puente.PADRE / "wb315-g54-04"
    anterior.mkdir(parents=True)
    with pytest.raises(ValueError):
        puente.SalidaStock(anterior, RUN, INICIO, PERFIL)
    with pytest.raises(ValueError):
        puente.SalidaStock(raiz, RUN, INICIO)
    assert puente.SalidaStock(anterior, RUN, INICIO).perfil == "WB315RC"
    with pytest.raises(ValueError):
        puente.exigir_raiz(raiz.parent / "wb315-g54-07")


@pytest.mark.parametrize("caso", ["drift", "timeout", "cancel", "build-other"])
def test_tampoco_admite_inyecciones_en_la_edicion_de_perfiles(copia, caso):
    with pytest.raises(ValueError, match="operación"):
        stock.admitir(copia[0], RUN, PERFIL, caso)


def test_la_admision_ignora_perfiles_distintos_de_la_seleccion(copia, monkeypatch):
    raiz, _, _ = copia
    monkeypatch.setattr(stock, "_sello", lambda *args: "a" * 64)
    with pytest.raises(ValueError, match="perfil"):
        stock.admitir(raiz, RUN, "No existe", "build")
