"""Orden de la selección externa. El lector de LOOT es el control de la pareja de archivos."""

from __future__ import annotations

import codecs

import pytest

from sky_claw.local.loot.orden_perfil import OrdenIncompatibleError, OrdenPerfil
from sky_claw.local.mo2 import wb315_externo as externo
from sky_claw.local.mo2 import wb315_lista_ampliada as base
from sky_claw.local.mo2 import wb315_perfil
from sky_claw.local.mo2.vfs_attestation import _always_active_plugins
from tests.test_wb315_externo import _inventario, _perfil
from tests.test_wb315_prevision import NOR, SUR

_FIJOS = base.PRIMARIOS
_CC = base.CONTENIDO
_RESTO = ("*" + NOR, "*" + SUR, "Testigo.esp")
_TODOS = tuple("*" + x for x in _FIJOS)
_EXPLICITOS = tuple("*" + x for x in _CC)


def _preparar(tmp_path, monkeypatch, datos, filas):
    mo, juego, perfil = _perfil(tmp_path, monkeypatch, declarar_cc=False)
    if datos is not None:
        (juego / "Skyrim.ccc").write_bytes(datos)
    carpeta = mo / "profiles" / perfil
    (carpeta / "plugins.txt").write_bytes(base.lineas(filas))
    return mo, juego, perfil, carpeta


@pytest.mark.parametrize(
    ("declaracion", "explicitos", "aceptado"),
    [
        (None, (), False),
        (None, _EXPLICITOS, True),
        (None, _TODOS, True),
        (b"", _EXPLICITOS, True),
        (b"", (), False),
        (base.lineas(_CC), (), True),
        (base.lineas(_CC), _TODOS, True),
        (base.lineas(_CC[::2]), _EXPLICITOS[1::2], True),
        (base.lineas(_CC[::2]), _EXPLICITOS[3:], False),
        (base.lineas(_CC), (_TODOS[1], _TODOS[6], _TODOS[8]), True),
        (base.lineas((*_CC, "ccAusente.esl")), (), True),
        (base.lineas(n.swapcase() for n in _CC), (), True),
        (b"\t" + _CC[0].encode() + b" \r", _EXPLICITOS[1:], True),
        (base.lineas(("ccNoAsumir.esp",)), (), False),
    ],
)
def test_orden_externo_concuerda_con_la_preparacion_de_loot(tmp_path, monkeypatch, declaracion, explicitos, aceptado):
    mo, juego, perfil, carpeta = _preparar(tmp_path, monkeypatch, declaracion, (*explicitos, *_RESTO))
    antes = _inventario(tmp_path)
    completo = (carpeta / "loadorder.txt").read_bytes()
    listado = (carpeta / "plugins.txt").read_bytes()
    primarios = _always_active_plugins(juego / "Data")
    if aceptado:
        pareja = OrdenPerfil.comprobar(completo, listado, primarios)
        assert pareja.proyectar(listado) == completo
        lectura = externo.inspeccionar(mo, juego, perfil)
        assert (lectura.activos, lectura.inactivos) == (12, 1)
        assert lectura.fuentes == 2 and lectura.sesion_acreditada is False
    else:
        with pytest.raises(OrdenIncompatibleError):
            OrdenPerfil.comprobar(completo, listado, primarios)
        with pytest.raises(ValueError):
            externo.inspeccionar(mo, juego, perfil)
    assert _inventario(tmp_path) == antes


@pytest.mark.parametrize(
    "declaracion",
    [
        b"../ajeno.esl",
        b"# no es una entrada",
        b"\x00",
        pytest.param(b"X" * (1024**2 + 1), id="un-byte-sobre-el-limite"),
        b"ccDuplicado.esp\r\nCCDUPLICADO.ESP",
        b" Nombre sin extension\t",
        codecs.BOM_UTF8 + base.lineas(_CC),
        b"Skyrim.esm",
        b"Testigo.esp",
        NOR.encode("ascii"),
        b"Bashed Patch, 0.esp",
    ],
)
def test_no_se_asumen_primarios_ambiguos_o_ajenos_al_motor(tmp_path, monkeypatch, declaracion):
    mo, juego, perfil, _ = _preparar(tmp_path, monkeypatch, declaracion, (*_TODOS, *_RESTO))
    antes = _inventario(tmp_path)
    with pytest.raises(ValueError):
        externo.inspeccionar(mo, juego, perfil)
    assert _inventario(tmp_path) == antes


@pytest.mark.parametrize(
    "filas",
    [
        (_FIJOS[0], *_RESTO),
        (_CC[0], *_RESTO),
        (_TODOS[0], _TODOS[0], *_RESTO),
        (_TODOS[2], _TODOS[1], *_RESTO),
        (*_RESTO, _TODOS[3]),
        (_TODOS[0].swapcase(), *_RESTO),
        (_RESTO[1], _RESTO[0], _RESTO[2]),
        (_RESTO[0], _RESTO[1]),
        (*_RESTO, "*ccOtro.esp"),
    ],
)
def test_la_tolerancia_de_loot_no_basta_para_admitir_el_perfil_en_wb(tmp_path, monkeypatch, filas):
    mo, juego, perfil, _ = _preparar(tmp_path, monkeypatch, base.lineas(_CC), filas)
    with pytest.raises(ValueError):
        externo.inspeccionar(mo, juego, perfil)


def test_perfil_con_bom_comentarios_y_distintos_finales_de_linea(tmp_path, monkeypatch):
    mo, juego, perfil, carpeta = _preparar(tmp_path, monkeypatch, None, (*_EXPLICITOS, *_RESTO))
    for nombre in ("plugins.txt", "loadorder.txt"):
        p = carpeta / nombre
        p.write_bytes(codecs.BOM_UTF8 + b"# MO2\n\n" + p.read_bytes().removesuffix(b"\r\n"))
    assert externo.inspeccionar(mo, juego, perfil).activos == 12


def test_copia_historica_sigue_exigiendo_sus_dos_representaciones(tmp_path, monkeypatch):
    *_, carpeta = _preparar(tmp_path, monkeypatch, None, (*_EXPLICITOS, *_RESTO))
    with pytest.raises(ValueError):
        wb315_perfil.leer_orden(carpeta)


@pytest.mark.parametrize("archivo", ["Skyrim.ccc", "plugins.txt", "loadorder.txt"])
def test_cambio_durante_la_lectura_no_produce_un_diagnostico(tmp_path, monkeypatch, archivo):
    mo, juego, perfil, carpeta = _preparar(tmp_path, monkeypatch, None, (*_TODOS, *_RESTO))
    anterior = externo.vista.resolver

    def cambiante(*args, **kwargs):
        resultado = anterior(*args, **kwargs)
        if archivo == "Skyrim.ccc":
            (juego / archivo).write_bytes(b"")
        else:
            with (carpeta / archivo).open("ab") as f:
                f.write(b"# cambiado\n")
        return resultado

    monkeypatch.setattr(externo.vista, "resolver", cambiante)
    with pytest.raises(ValueError):
        externo.inspeccionar(mo, juego, perfil)


def test_no_confunde_una_declaracion_ilegible_con_su_ausencia(tmp_path, monkeypatch):
    mo, juego, perfil, _ = _preparar(tmp_path, monkeypatch, None, (*_TODOS, *_RESTO))
    (juego / "Skyrim.ccc").mkdir()
    with pytest.raises(ValueError):
        externo.inspeccionar(mo, juego, perfil)


def test_las_1024_combinaciones_de_primarios_cc_y_activacion_explicita():
    from sky_claw.local.mo2.wb315_primarios import SeleccionExterna

    todos = (1 << len(_CC)) - 1
    completo = base.lineas((*_FIJOS, NOR, SUR, "Testigo.esp"))
    for declarados in range(todos + 1):
        datos = base.lineas(n for i, n in enumerate(_CC) if declarados & (1 << i))
        for escritos in range(todos + 1):
            prefijo = tuple(n for i, n in enumerate(_EXPLICITOS) if escritos & (1 << i))
            captura = SeleccionExterna(completo, base.lineas((*prefijo, *_RESTO)), datos)
            if declarados | escritos == todos:
                orden = captura.orden()
                assert orden.activos == (*_FIJOS, NOR, SUR)
                assert orden.inactivos == ("Testigo.esp",)
            else:
                with pytest.raises(ValueError):
                    captura.orden()


def test_ausencia_y_declaracion_vacia_son_estados_distintos(tmp_path, monkeypatch):
    mo, juego, perfil, _ = _preparar(tmp_path, monkeypatch, None, (*_TODOS, *_RESTO))
    antes = externo._leer(mo, juego, perfil)
    (juego / "Skyrim.ccc").write_bytes(b"")
    despues = externo._leer(mo, juego, perfil)
    assert antes.diagnostico == despues.diagnostico and antes.vista == despues.vista
    assert antes.disco != despues.disco


def test_lectura_denegada_simulada_no_se_trata_como_ausencia(tmp_path, monkeypatch):
    from pathlib import Path

    mo, juego, perfil, _ = _preparar(tmp_path, monkeypatch, b"", (*_TODOS, *_RESTO))
    abrir = Path.open

    def impedir(p, *args, **kwargs):
        if p == juego / "Skyrim.ccc":
            raise PermissionError("simulado")
        return abrir(p, *args, **kwargs)

    monkeypatch.setattr(Path, "open", impedir)
    with pytest.raises(externo.DiagnosticoIncompletoError, match="Skyrim.ccc"):
        externo.inspeccionar(mo, juego, perfil)
