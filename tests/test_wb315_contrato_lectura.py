"""Cotejo del motor independiente. Ningún caso concede permiso para despachar ni publicar."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from tests.test_wb315_externo import _inventario, _perfil

ID = "592dd923-a787-4cdf-b0f4-2856dd80db54"


def preparar(tmp_path, monkeypatch):
    from sky_claw.local.mo2 import wb315_autoperfil as auto
    from sky_claw.local.mo2 import wb315_perfil as perfiles
    from sky_claw.local.mo2 import wb315_prevision as previo
    from sky_claw.local.mo2 import wb315_stock as stock
    from sky_claw.local.mo2 import wb315_vista as vista

    mo, juego, perfil = _perfil(tmp_path, monkeypatch)
    d = mo / "profiles" / perfil
    orden = perfiles.leer_orden(d)
    mods = vista.habilitados(mo, perfil)
    entradas = vista.resolver(mo, juego / "Data", perfil=perfil, solo_wb315=True)
    fuentes, meta = auto.comprobar_entradas(orden, entradas, d / "modlist.txt")
    lista = auto.ListaCalculada(
        orden.orden, orden.inactivos, perfil, mods, fuentes, "a" * 64, previo.huella(meta), meta
    )
    plan = stock.Receta(lista, entradas, "e" * 64, {"profile_fingerprint": "b" * 64, "profile": perfil})
    respuesta = {
        "perfil": perfil,
        "archivos": {k: str(e.archivo) for k, e in entradas.items()},
        "orden": {**{n.lower(): i for i, n in enumerate(orden.activos)}, **{n.lower(): -1 for n in orden.inactivos}},
    }
    return tmp_path / ("wb315-" + ID), plan, respuesta


def sha(b):
    return hashlib.sha256(b).hexdigest()


def test_solo_documentos_generados_sin_duplicar_el_juego_ni_mods(tmp_path, monkeypatch):
    from sky_claw.local.mo2 import wb315_contrato_lectura as lectura

    raiz, plan, respuesta = preparar(tmp_path, monkeypatch)
    antes = _inventario(tmp_path)
    proyeccion = lectura.proyectar(raiz, ID, plan, respuesta, mo=tmp_path / "MO2")
    assert _inventario(tmp_path) == antes
    datos = proyeccion.archivos
    assert not any(
        Path(n).suffix.lower() in {".esp", ".esl", ".esm", ".exe", ".dll", ".bsa", ".strings"} for n in datos
    )
    solicitud = json.loads(datos["bridge-request.json"])
    assert solicitud["view_sha256"] == sha(datos["vista.json"])
    assert solicitud["manifest_sha256"] == sha(datos["manifest.json"])
    assert solicitud["profile"] == plan.perfil and solicitud["profile_fingerprint"] == plan.huella
    assert solicitud["load_order"] == list(plan.lista.activos)
    assert solicitud["output_root"] == str(raiz / "runs" / ID / "snapshot/out")
    assert json.loads(datos["vista.json"])["inactive"] == ["Testigo.esp"]
    assert json.loads(proyeccion.portable)["view_sha256"] == solicitud["view_sha256"]
    assert proyeccion.inventario["vista.json"] == solicitud["view_sha256"]
    assert proyeccion.inventario["game/Data/"] == "directory"


@pytest.mark.parametrize("caso", ["vista", "perfil", "activado", "ganador", "huella", "deriva", "id", "ruta", "tag"])
def test_cambios_entre_la_seleccion_y_la_proyeccion_se_rechazan(tmp_path, monkeypatch, caso):
    from sky_claw.local.mo2 import wb315_contrato_lectura as lectura

    raiz, plan, respuesta = preparar(tmp_path, monkeypatch)
    if caso == "vista":
        respuesta.pop("perfil")
    if caso == "perfil":
        respuesta["perfil"] = "Otra"
    if caso == "activado":
        respuesta["orden"]["testigo.esp"] = 12
    if caso == "ganador":
        respuesta["archivos"]["norte.esp"] = str(tmp_path / "otro.esp")
    if caso == "huella":
        plan.atestacion["profile_fingerprint"] = "x"
    if caso == "deriva":
        plan.fuentes["norte.esp"].archivo.write_bytes(b"nuevo")
    if caso == "id":
        raiz = tmp_path / "wb315-otro"
    if caso == "ruta":
        raiz = raiz / ".." / raiz.name
    if caso == "tag":
        plan.lista.fuentes[0]["tags"] = ["Delev"]
    with pytest.raises(ValueError):
        lectura.proyectar(raiz, ID, plan, respuesta, mo=tmp_path / "MO2")


def test_una_respuesta_de_lectura_no_se_acepta_como_copia(tmp_path):
    from sky_claw.local.mo2 import wrye_bash_contract as contrato

    doc = {"sidecar_version": "wb315-ll-read/1", "view_sha256": "0" * 64}
    (tmp_path / "result.json").write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        contrato.read_wrye_snapshot_result(tmp_path)
    with pytest.raises(ValueError):
        contrato.read_wrye_readonly_result(tmp_path)


def _escribir(ruta, bruto):
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_bytes(bruto if isinstance(bruto, bytes) else json.dumps(bruto).encode())


def _simular(tmp_path, monkeypatch, caso):
    from sky_claw.local.mo2 import wb315_contrato_lectura as lectura
    from sky_claw.local.mo2 import wb315_copia as copia
    from sky_claw.local.mo2 import wb315_externo as externo
    from sky_claw.local.mo2.wrye_bash_contract import MERGER_SHA256
    from tests.test_wb315_prevision import A, B, C, esperado

    raiz, plan, respuesta = preparar(tmp_path, monkeypatch)
    lista = plan.lista
    proy = lectura.proyectar(raiz, ID, plan, respuesta, mo=tmp_path / "MO2")
    motor = raiz / "candidate/gpl/SkyClawWB315LL"
    exe = motor / "SkyClawWB315LL.exe"
    _escribir(exe, b"falso")
    monkeypatch.setattr(externo, "_IMAGEN", sha(b"falso"))
    monkeypatch.setattr(externo, "_CANTIDAD", 1)
    monkeypatch.setattr(externo, "_ARBOL", sha(json.dumps({exe.name: sha(b"falso")}, separators=(",", ":")).encode()))
    _escribir(raiz / "portable.json", proy.portable)
    sitio = raiz / "runs" / ID / "snapshot"
    for n in proy.inventario:
        if n.endswith("/"):
            (sitio / n).mkdir(parents=True, exist_ok=True)
    for n, datos in proy.archivos.items():
        _escribir(sitio / n, datos)
    previo = lectura.comprobar_inicio(raiz, ID, plan, respuesta, mo=tmp_path / "MO2")
    req = json.loads(proy.archivos["bridge-request.json"])
    job = {
        "run": ID,
        "inicio": "al_crear",
        "pertenencia": True,
        "raices": 1,
        "activos": 0,
        "total": 1,
        "exit_code": 0,
        "espera": True,
        "cierre_natural": True,
    }
    parche = "Bashed Patch, 0.esp"
    bruto = esperado((A, B, C) if caso != "semantica" else (A, C))
    virtual = sitio / "game/Data" / parche
    out = sitio / "out" / parche
    _escribir(virtual, bruto)
    _escribir(out, bruto)
    informe = [
        "=== Date/Time",
        "=== Active Plugins",
        *[f"* {i:02X} {n}" for i, n in enumerate(lista.activos)],
        "",
        "= Leveled Lists",
        "=== Merged Item Lists",
    ]
    _escribir(sitio / "patch-log.txt", ("\n".join(informe) + "\n").encode())
    archivo = sitio / "local/Skyrim Special Edition/plugins.txt"
    _escribir(archivo.with_suffix(".txt.bak"), archivo.read_bytes())
    _escribir(archivo, copia._lineas((*lista.plugins(False), parche)))
    audit = {"path": str(sitio / "audit.json"), "events_count": 33, "violations": []}
    imports = ["bash", "portable315.motor"]
    config = {
        "ListsMerger": {
            "remove_empty_sublists": False,
            "sources": {f["plugin"]: sorted(f["tags"]) for f in lista.fuentes},
        }
    }
    tablas = {
        "strings/" + n: {"source": copia.RECURSOS["archive"], "sha256": h} for n, h in copia.RECURSOS["tables"].items()
    }
    data = {
        "schema": 1,
        "sidecar_version": "wb315-ll-read/1",
        "success": True,
        "message": "",
        "engine": "v315",
        "run_id": ID,
        "profile": plan.perfil,
        "profile_fingerprint": plan.huella,
        "request_sha256": sha(proy.archivos["bridge-request.json"]),
        "merger_sha256": MERGER_SHA256,
        "patchers": ["LeveledListsPatcher"],
        "config": config,
        "load_order": req["load_order"],
        "inputs_sha256": req["inputs_sha256"],
        "view_sha256": req["view_sha256"],
        "audit": audit,
        "imports_path": str(sitio / "imports.json"),
        "artifact": {
            "snapshot_path": str(virtual),
            "physical_path": str(out),
            "size": len(bruto),
            "sha256": sha(bruto),
        },
        "resources": tablas,
    }
    if caso == "job":
        job["activos"] = 1
    if caso == "job_ajeno":
        job["run"] = "otra"
    if caso == "terminalidad":
        job["espera"] = False
    if caso == "audit":
        audit["violations"].append("prohibido")
    if caso == "codigo":
        job["exit_code"] = 1
    if caso == "version":
        data["sidecar_version"] = "wb315-ll-profile/1"
    if caso == "entrada":
        data["view_sha256"] = "0" * 64
    if caso == "cambio":
        plan.fuentes["norte.esp"].archivo.write_bytes(b"nuevo")
    if caso == "vista":
        respuesta["orden"]["testigo.esp"] = 1
    if caso == "escritura":
        _escribir(sitio / "ajeno.txt", b"nuevo")
    if caso == "extraccion":
        _escribir(sitio / "installers/BSA Cache/mod.bsa/Strings/otro.strings", b"tabla")
    if caso == "orden":
        _escribir(archivo.with_name("loadorder.txt"), b"otro")
    if caso == "backup":
        _escribir(archivo.with_suffix(".txt.bak"), b"otro")
    if caso == "activo":
        _escribir(archivo, copia._lineas((*lista.plugins(False), "*" + parche)))
    if caso == "vista_disco":
        _escribir(sitio / "vista.json", b"{}")
    if caso == "escaneo":
        _escribir(sitio / "patch-log.txt", b"incompleto")
    if caso == "tabla":
        tablas.pop(next(iter(tablas)))
    if caso == "tabla_extra":
        tablas["extra"] = next(iter(tablas.values()))
    if caso == "origen":
        next(iter(tablas.values()))["source"] = "ajeno"
    if caso == "salida":
        _escribir(virtual, b"cambiado")
    if caso == "config":
        config["ListsMerger"]["remove_empty_sublists"] = True
    if caso == "protocolo":
        data["schema"] = True
    if caso == "semilla":
        _escribir(raiz / "portable.json", b"{}")
    if caso == "img":
        _escribir(exe, b"nuevo")
    if caso == "import":
        imports.append("wx")
    if caso == "omision":
        previo.pop("manifest.json")
    _escribir(sitio / "result.json", data)
    _escribir(sitio / "audit.json", audit)
    _escribir(sitio / "imports.json", imports)
    return raiz, plan, respuesta, job, previo


def test_el_contrato_externo_se_verifica_por_separado_y_no_promueve(tmp_path, monkeypatch):
    from sky_claw.local.mo2 import wb315_contrato_lectura as lectura
    from sky_claw.local.mo2 import wrye_bash_contract as contrato

    raiz, plan, respuesta, job, previo = _simular(tmp_path, monkeypatch, "normal")
    antes = _inventario(tmp_path)
    r = lectura.cotejar(raiz, ID, plan, respuesta, job, previo, mo=tmp_path / "MO2")
    assert r.registros == 1 and r.maestros == 1 and r.tablas == 3
    assert _inventario(tmp_path) == antes
    with pytest.raises(ValueError):
        contrato.read_wrye_snapshot_result(raiz / "runs" / ID / "snapshot")


@pytest.mark.parametrize(
    "caso",
    [
        "job",
        "job_ajeno",
        "terminalidad",
        "codigo",
        "audit",
        "version",
        "entrada",
        "cambio",
        "vista",
        "escritura",
        "extraccion",
        "orden",
        "backup",
        "activo",
        "vista_disco",
        "escaneo",
        "tabla",
        "tabla_extra",
        "origen",
        "salida",
        "config",
        "protocolo",
        "semilla",
        "img",
        "import",
        "omision",
        "semantica",
    ],
)
def test_un_esp_y_un_resultado_exitoso_no_bastan(tmp_path, monkeypatch, caso):
    from sky_claw.local.mo2 import wb315_contrato_lectura as lectura

    raiz, plan, respuesta, job, previo = _simular(tmp_path, monkeypatch, caso)
    antes = _inventario(tmp_path)
    with pytest.raises(ValueError):
        lectura.cotejar(raiz, ID, plan, respuesta, job, previo, mo=tmp_path / "MO2")
    assert antes == _inventario(tmp_path)


def test_solo_declara_en_el_ini_el_archivo_de_interfaz_admitido_si_esta_en_la_vista(tmp_path, monkeypatch):
    from sky_claw.local.mo2 import wb315_contrato_lectura as lectura
    from sky_claw.local.mo2 import wb315_vista as vista
    from tests.test_wb315_externo import _ingles

    raiz, plan, respuesta = preparar(tmp_path, monkeypatch)
    ini = "personal/My Games/Skyrim Special Edition/Skyrim.ini"
    assert b"[Archive]" not in lectura.proyectar(raiz, ID, plan, respuesta, mo=tmp_path / "MO2").archivos[ini]
    archivo, _ = _ingles(tmp_path / "MO2", tmp_path / "Skyrim SE", plan.perfil, monkeypatch)
    for p in (archivo, archivo.parent / "Update.esm"):
        plan.fuentes[p.name.lower()] = vista.Entrada(p, p.name, sha(p.read_bytes()))
        respuesta["archivos"][p.name.lower()] = str(p)
    antes = _inventario(tmp_path)
    proyectado = lectura.proyectar(raiz, ID, plan, respuesta, mo=tmp_path / "MO2")
    assert proyectado.archivos[ini].endswith(b"[Archive]\r\nsResourceArchiveList=Skyrim - Interface.bsa\r\n")
    assert _inventario(tmp_path) == antes


def test_proyectar_requiere_que_el_perfil_siga_declarando_el_bsa(tmp_path, monkeypatch):
    from sky_claw.local.mo2 import wb315_contrato_lectura as lectura
    from sky_claw.local.mo2 import wb315_externo as externo
    from sky_claw.local.mo2 import wb315_vista as vista
    from tests.test_wb315_externo import _ingles

    raiz, plan, respuesta = preparar(tmp_path, monkeypatch)
    mo = tmp_path / "MO2"
    juego = tmp_path / "Skyrim SE"
    _ingles(mo, juego, plan.perfil, monkeypatch)
    d = mo / "profiles" / plan.perfil
    ini = d / "Skyrim.ini"
    (mo / "mods/Mayor/Testigo.ini").write_bytes(ini.read_bytes())
    entradas = vista.resolver(mo, juego / "Data", perfil=plan.perfil, solo_wb315=True, inis_juego=externo._inis(d))
    plan.fuentes.update(entradas)
    respuesta["archivos"].update({k: str(e.archivo) for k, e in entradas.items()})
    proyecto = lectura.proyectar(raiz, ID, plan, respuesta, mo=tmp_path / "MO2")
    assert b"Skyrim - Interface.bsa" in proyecto.archivos["personal/My Games/Skyrim Special Edition/Skyrim.ini"]
    ini.write_bytes(b"[General]\nsLanguage=ENGLISH\n")
    # Los mismos archivos siguen siendo visibles en el selector general por Testigo.ini.
    assert entradas == vista.resolver(
        mo, juego / "Data", perfil=plan.perfil, solo_wb315=True, inis_juego=externo._inis(d)
    )
    antes = _inventario(tmp_path)
    with pytest.raises(externo.DiagnosticoIncompletoError, match="perfil"):
        lectura.proyectar(raiz, ID, plan, respuesta, mo=tmp_path / "MO2")
    assert _inventario(tmp_path) == antes
