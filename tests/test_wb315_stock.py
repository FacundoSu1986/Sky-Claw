"""Stage 6 sobre un snapshot de MO2 stock, sin habilitar WB por asignación tardía."""

from __future__ import annotations

import importlib
import importlib.util
import json
import pathlib
import sys

import pytest

from sky_claw.local.mo2 import wb315_portable as port
from sky_claw.local.mo2 import wrye_bash_binding as binding
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock
from sky_claw.local.mo2.vfs_contracts import TOOL_IDS_QUE_EXIGEN_JOB_LIST

RUN = "f14a4805-3759-4d5a-b407-c4e686ab9844"
LAUNCH = "2306f39d-8698-4df6-8802-496ce5d0088b"


def modulo():
    nombre = "sky_claw.local.mo2.wb315_stock"
    assert importlib.util.find_spec(nombre), "falta la admisión explícita de la edición stock"
    return importlib.import_module(nombre)


def test_el_backend_de_las_tres_superficies_distingue_esta_edicion():
    assert "wrye_bash" in TOOL_IDS_QUE_EXIGEN_JOB_LIST
    assert "stock" in binding.PreparedWryeBackend._destino.__code__.co_names
    assert "stock" in binding.PreparedWryeBackend._bajo_reserva.__code__.co_names
    assert "stock" in binding.PreparedWryeBackend.verify_saved.__code__.co_names


@pytest.mark.parametrize(
    ("perfil", "caso"), [("Otro", "build"), ("WB315RC", "cancel"), ("WB315RC", "timeout"), ("WB315RC", "drift")]
)
def test_la_edicion_no_admite_otro_perfil_ni_inyeccion(tmp_path, monkeypatch, perfil, caso):
    api = modulo()
    monkeypatch.setattr(vista_stock, "PADRE", tmp_path)
    root = tmp_path / "wb315-g54-01"
    root.mkdir()
    with pytest.raises(ValueError, match="operación"):
        api.admitir(root, RUN, perfil, caso)


def test_no_habilita_python_directo_ni_usa_la_raiz_de_joblist(tmp_path, monkeypatch):
    api = modulo()
    monkeypatch.setattr(vista_stock, "PADRE", tmp_path)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    root = tmp_path / "wb315-g54-01"
    root.mkdir()
    with pytest.raises(ValueError, match="congelado"):
        api.admitir(root, RUN, "WB315RC", "build")
    with pytest.raises(ValueError):
        port.admitir(root, RUN, frozen=True, executable=root / "candidate/mit/SkyClawApp.exe")


def control():
    salud = {
        "job_id": LAUNCH,
        "success": True,
        "exit_code": 0,
        "attestation": {
            "profile_fingerprint": "a" * 64,
            "profile": "WB315RC",
            "source_mod": "A",
            "relative_path": "X.esp",
            "visible_sha256": "e" * 64,
            "grandchild_sha256": "e" * 64,
        },
    }
    inicio = {
        "type": "launch_ack",
        "job_id": LAUNCH,
        "job_object": "Local\\SkyClawVfs-" + "0" * 32,
        "containment": "late_assign_v1",
    }
    fin = {
        "type": "event",
        "event": "worker_exit",
        "job_id": LAUNCH,
        "job_object": inicio["job_object"],
        "job_empty": True,
        "job_empty_without_termination": True,
        "wait_ok": True,
        "exit_code": 0,
    }
    return salud, [inicio, fin]


def test_acepta_solo_el_health_stock_con_su_propio_job():
    salud, eventos = control()
    modulo().exigir_health(salud, eventos, 0, salud["attestation"], RUN)


@pytest.mark.parametrize(
    "variacion",
    [
        "perdida",
        "orden",
        "duplicado",
        "falta",
        "vacio",
        "espera",
        "codigo",
        "proveedor",
        "id",
        "objeto",
        "sin-certeza",
        "atestacion",
        "propio",
    ],
)
def test_ningun_health_irregular_autoriza_exportar(variacion):
    api = modulo()
    salud, eventos = control()
    esperado = salud["attestation"].copy()
    if variacion == "orden":
        eventos.reverse()
    if variacion == "duplicado":
        eventos *= 2
    if variacion == "falta":
        eventos.pop()
    if variacion == "vacio":
        eventos[1]["job_empty"] = 1
    if variacion == "espera":
        eventos[1]["wait_ok"] = False
    if variacion == "codigo":
        eventos[1]["exit_code"] = False
    if variacion == "proveedor":
        eventos[0]["containment"] = "job_list_v1"
    if variacion == "id":
        eventos[0]["job_id"] = RUN
    if variacion == "objeto":
        eventos[1]["job_object"] = "otro"
    if variacion == "sin-certeza":
        eventos[1]["job_empty_without_termination"] = False
    if variacion == "atestacion":
        esperado["profile"] = "otro"
    with pytest.raises(ValueError):
        api.exigir_health(
            salud, eventos, int(variacion == "perdida"), esperado, LAUNCH if variacion == "propio" else RUN
        )


def test_se_exigen_las_tres_tablas_y_el_bsa_exacto():
    copia = modulo().copia
    valores = json.loads(json.dumps(copia.RECURSOS))
    copia.comprobar_textos(valores)
    assert len(valores["tables"]) == 3
    for campo in ("archive", "sha256", "tables"):
        with pytest.raises(ValueError):
            copia.comprobar_textos({**valores, campo: ""})
    valores["tables"].pop(next(iter(valores["tables"])))
    with pytest.raises(ValueError):
        copia.comprobar_textos(valores)


@pytest.mark.parametrize("caso", ["otro", "backup", "activado", "cambio-desconocido", "motor"])
def test_no_se_aceptan_escrituras_ajenas_a_la_copia(caso, tmp_path):
    copia = modulo().copia
    antes = {"game/Data/Lista.esp": "a", "Mopy/bash.ini": "f"}
    despues = antes.copy()
    if caso == "otro":
        despues["game/Data/nuevo.esp"] = "x"
    if caso == "backup":
        despues["bash-data/Backups/ajeno.esp"] = "b"
    if caso == "activado":
        despues["local/Skyrim Special Edition/plugins.txt"] = "cambio"
    if caso == "cambio-desconocido":
        despues["installers/BSA Cache/X.bsa/dato"] = "x"
    if caso == "motor":
        despues["Mopy/bash.ini"] = "otro"
    with pytest.raises(ValueError):
        copia.exigir_escrituras(antes, despues, tmp_path)


def test_salida_preexistente_inalterada(tmp_path: pathlib.Path):
    copia = modulo().copia
    anterior = tmp_path / "Bashed Patch, 0.esp"
    anterior.write_bytes(b"privado")
    datos = tmp_path / "nuevo"
    datos.write_bytes(b"nuevo")
    with pytest.raises((FileExistsError, ValueError)):
        copia.publicar(datos, anterior, "0" * 64)
    assert anterior.read_bytes() == b"privado"


@pytest.mark.parametrize(
    "cambio", ["ninguno", "ajeno", "renombrado", "tabla", "esp", "duplicado", "datos", "preexistente"]
)
def test_alta_de_bsa_y_esp_tiene_limites_exactos(cambio, tmp_path):
    api = modulo().copia
    cache = "installers/BSA Cache/" + api.RECURSOS["archive"] + "/"
    base = {"game/Data/base.esm": "original", "out/": "directory"}
    lista = {cache: "directory", cache + "Strings/": "directory"}
    lista.update({cache + "Strings/" + n: h for n, h in api.RECURSOS["tables"].items()})
    a, b = ("game/Data/Bashed Patch, 0.esp", "out/Bashed Patch, 0.esp")
    despues = {**base, **lista, a: "c" * 64, b: "c" * 64}
    if cambio == "ninguno":
        api.exigir_escrituras(base, despues, tmp_path)
        return
    tabla = next(n for n in lista if n.endswith(".strings"))
    if cambio == "ajeno":
        despues["temp/otro.txt"] = "ninguno"
    if cambio == "renombrado":
        despues[tabla + ".tmp"] = despues.pop(tabla)
    if cambio == "tabla":
        despues[tabla] = "d" * 64
    if cambio == "esp":
        despues[a] = "d" * 64
    if cambio == "duplicado":
        despues[tabla.upper()] = despues[tabla]
    if cambio == "datos":
        despues["game/Data/base.esm"] = "otro"
    if cambio == "preexistente":
        base[b] = despues[b]
    with pytest.raises(ValueError):
        api.exigir_escrituras(base, despues, tmp_path)


@pytest.mark.parametrize("cambio", ["ninguno", "otro-lanzamiento", "otra-instancia", "sin-acuse", "otra-consulta"])
def test_la_vista_necesita_cierre_propio_y_la_misma_consulta(tmp_path, monkeypatch, cambio):
    from types import SimpleNamespace

    api = modulo()
    monkeypatch.setattr(vista_stock, "PADRE", tmp_path)
    base = tmp_path / "wb315-g54-01"
    (base / "controller").mkdir(parents=True)
    salida = vista_stock.SalidaStock(base, RUN, LAUNCH)
    p = base / "a.esp"
    p.write_bytes(b"original")
    lista = SimpleNamespace(activos=(), testigo="a.esp")
    plan = api.Receta(lista, {"a.esp": api.vista.Entrada(p, "a.esp", "0" * 64)}, "original", {})
    plugins = SimpleNamespace(pluginNames=lambda: ["a.esp"], loadOrder=lambda _: -1)
    organizador = SimpleNamespace(
        profileName=lambda: "WB315RC", resolvePath=lambda _: str(p), pluginList=lambda: plugins
    )
    salida.consulta.write_text(json.dumps(["a.esp"]))
    salida.exportar(organizador)
    assert not salida.vista.exists()
    salida.solicitar()
    salida.exportar(organizador)
    with pytest.raises(FileExistsError):
        salida.exportar(organizador)
    if cambio != "sin-acuse":
        salida.confirmar()
    api_antes = json.loads(salida.vista.read_bytes())
    if cambio == "ninguno":
        api._vista(salida, plan)
        return
    if cambio == "otro-lanzamiento":
        api_antes["launch"] = RUN
    if cambio == "otra-instancia":
        api_antes["instance"] = LAUNCH
    if cambio == "otra-consulta":
        salida.consulta.write_text(json.dumps(["b.esp"]))
    salida.vista.write_text(json.dumps(api_antes))
    with pytest.raises(ValueError):
        api._vista(salida, plan)
