"""Consulta paginada de MO2. Un único ticket, lotes acotados y doble observación."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wb315_portable as port
from sky_claw.local.mo2 import wb315_stock as stock
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock as puente
from tests.test_wb315_consulta_perfil import organizador

ID = "2fe1aadd-2818-48c8-af59-cb72940b1b79"
LANZAMIENTO = "66eafa58-f446-4eba-883f-768776039616"
PERFIL = "Bosque Ñ"


@pytest.fixture
def ticket(tmp_path, monkeypatch):
    monkeypatch.setattr(puente, "PADRE_CALCULO", tmp_path)
    raiz = tmp_path / ("wb315-" + ID)
    (raiz / "controller").mkdir(parents=True)
    return puente.SalidaStock(raiz, ID, LANZAMIENTO, PERFIL)


def rutas(n=800):
    return [f"meshes/collection/{'x' * 80}/fila{i}.nif" for i in range(n)]


def test_el_lote_unico_no_basta_para_la_coleccion(ticket):
    archivos = rutas(2048)
    with pytest.raises(ValueError, match="grande"):
        puente.exigir_consulta(archivos, perfiles=True)
    ticket.escribir_consulta(archivos)
    assert ticket.leer_consulta() == archivos
    assert len(list(ticket.consulta.parent.glob("*.json"))) == 9
    assert max(p.stat().st_size for p in ticket.consulta.parent.glob("*.json")) <= 65536
    o = organizador()
    ticket.solicitar()
    ticket.exportar(o)
    salida = lab.read(ticket.vista)
    assert salida["launch"] == LANZAMIENTO and salida["instance"] == ID
    assert salida["view"]["archivos"] == {x.lower(): "G:/copia/" + x for x in archivos}
    assert o.resolvePath.call_count == 2 * len(archivos)
    assert o.pluginList.call_count == 16


@pytest.mark.parametrize(
    "caso", ["uid", "inicio", "duplicada", "reemplazo", "truncada", "bytes", "sobrante", "anterior", "más"]
)
def test_sin_consulta_parcial_si_una_pagina_falla(ticket, caso):
    ticket.escribir_consulta(rutas())
    ticket.solicitar()
    o = organizador()
    hoja = ticket.pagina(2)
    if caso == "uid":
        ticket.consulta.write_bytes(ticket.consulta.read_bytes().replace(ID.encode(), LANZAMIENTO.encode()))
    if caso == "inicio":
        ticket.consulta.write_bytes(ticket.consulta.read_bytes().replace(LANZAMIENTO.encode(), ID.encode()))
    if caso == "duplicada":
        hoja.write_bytes(ticket.pagina(0).read_bytes())
    if caso == "reemplazo":
        hoja.write_bytes(hoja.read_bytes().replace(b"fila", b"algo"))
    if caso == "truncada":
        hoja.write_bytes(b"[]")
    if caso == "bytes":
        hoja.write_bytes(b"x" * 65537)
    if caso == "sobrante":
        ticket.pagina(6).write_bytes(b"[]")
    if caso == "anterior":
        ticket.consulta.write_bytes(json.dumps(rutas(12)).encode())
    if caso == "más":
        ticket.consulta.write_bytes(b'{"profile":"Oculto",' + ticket.consulta.read_bytes()[1:])
    with pytest.raises(ValueError):
        ticket.exportar(o)
    o.resolvePath.assert_not_called()
    assert not ticket.vista.exists()


@pytest.mark.parametrize("cambio", ["perfil", "orden", "ganador", "vacío"])
def test_no_publica_una_captura_que_cambio_entre_lecturas(ticket, cambio):
    archivos = rutas(350)
    ticket.escribir_consulta(archivos)
    ticket.solicitar()
    o = organizador()
    if cambio == "perfil":
        o.profileName.side_effect = [PERFIL, PERFIL, "Default", PERFIL]
    if cambio == "orden":
        o.pluginList.return_value.loadOrder.side_effect = [0, 0, -1, -1]
    if cambio == "ganador":
        o.resolvePath.side_effect = lambda n: ("A/" if o.resolvePath.call_count <= 350 else "B/") + n
    if cambio == "vacío":
        o.resolvePath.side_effect = lambda _ruta: ""
    with pytest.raises(ValueError):
        ticket.exportar(o)
    assert not ticket.vista.exists()


@pytest.mark.parametrize("error", ["muchas", "directorio", "repetida", "previa", "capacidad", "vacia", "larga", "tipo"])
def test_primero_se_valida_la_consulta_completa(ticket, error):
    archivos = rutas(300)
    if error == "muchas":
        archivos = rutas(2049)
    if error == "directorio":
        archivos.append("origen/../otro")
    if error == "repetida":
        archivos.append(archivos[0].upper())
    if error == "previa":
        ticket.pagina(6).write_bytes(b"anterior")
    if error == "capacidad":
        archivos = [f"{'ñ' * 196}{i}.nif" for i in range(900)]
    if error == "vacia":
        archivos = []
    if error == "larga":
        archivos.append("s" * 241)
    if error == "tipo":
        archivos.append(None)
    inicio = lab.hashes(ticket.consulta.parent)
    with pytest.raises(ValueError):
        ticket.escribir_consulta(archivos)
    assert lab.hashes(ticket.consulta.parent) == inicio


def test_las_paginas_respetan_el_limite_real_en_bytes(ticket):
    archivos = [f"{'ñ' * 196}{i}.nif" for i in range(200)]
    ticket.escribir_consulta(archivos)
    assert ticket.leer_consulta() == archivos
    assert ticket.pagina(3).is_file()
    assert ticket.pagina(3).stat().st_size <= 65536
    with pytest.raises(ValueError):
        ticket.pagina(-1)
    with pytest.raises(ValueError):
        ticket.pagina(8)


def test_tras_el_acuse_se_requiere_la_misma_consulta(ticket, monkeypatch):
    archivos = rutas(340)
    ticket.escribir_consulta(archivos)
    ticket.solicitar()
    o = organizador()
    ticket.exportar(o)
    plan = SimpleNamespace(
        consulta=lambda: archivos, perfil=PERFIL, fuentes={}, lista=SimpleNamespace(activos=(), testigo="X")
    )
    vistos = []
    monkeypatch.setattr(stock.vista, "contrastar", lambda *a, **kw: vistos.append(a[1]))
    with pytest.raises(ValueError):
        stock._vista(ticket, plan)
    ticket.confirmar()
    stock._vista(ticket, plan)
    assert len(vistos) == 1
    ticket.pagina(1).write_bytes(b"[]")
    with pytest.raises(ValueError):
        stock._vista(ticket, plan)
    assert len(vistos) == 1


def test_consulta_clasica_no_admite_el_formato_nuevo(tmp_path, monkeypatch):
    monkeypatch.setattr(puente, "PADRE_PERFILES", tmp_path)
    d = tmp_path / "wb315-g55-02"
    (d / "controller").mkdir(parents=True)
    anterior = puente.SalidaStock(d, ID, LANZAMIENTO, PERFIL)
    anterior.escribir_consulta(rutas(20))
    assert json.loads(anterior.consulta.read_bytes()) == rutas(20)
    assert anterior.leer_consulta() == rutas(20)
    anterior.solicitar()
    o = organizador()
    anterior.exportar(o)
    assert o.resolvePath.call_count == 20
    with pytest.raises(ValueError):
        anterior.pagina(0)


def test_seleccion_calculada_exige_edicion_y_paquete_sin_esp(ticket):
    raiz = ticket.raiz
    c = raiz / "candidate"
    aux = c / "gpl/SkyClawWB315LL"
    aux.mkdir(parents=True)
    (aux / "ejemplo.txt").write_bytes(b"datos")
    sello = lab._pin_canonico(lab.hashes(aux))
    ficha = c / "fixtures/wb315-primary.json"
    ficha.parent.mkdir()
    ficha.write_bytes(json.dumps({"schema": 2, "variant": "perfil-ll-auto-v1", "run_id": ID}).encode())

    def sellar():
        datos = {k: v for k, v in lab.hashes(c).items() if k != "manifest.json"}
        (c / "manifest.json").write_bytes(json.dumps({"schema": 1, "files": datos}).encode())
        h = lab.digest(c / "manifest.json")
        (raiz / "portable.json").write_bytes(
            json.dumps({"edition": "wb315-perfiles-v2", "run_id": ID, "manifest_sha256": h}).encode()
        )
        return h

    h = sellar()
    assert port._paquete(raiz, ID, "wb315-perfiles-v2", sello) == h
    with pytest.raises(ValueError):
        port._paquete(raiz, ID, "wb315-perfiles-v1", sello)
    with pytest.raises(ValueError):
        port._paquete(raiz, ID, "wb315-perfiles-v2", "0" * 64)
    (ficha.parent / "perfil.esp").write_bytes(b"otro")
    sellar()
    with pytest.raises(ValueError):
        port._paquete(raiz, ID, "wb315-perfiles-v2", sello)
