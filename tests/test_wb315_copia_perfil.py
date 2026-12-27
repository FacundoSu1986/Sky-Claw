"""La copia de trabajo de WB deriva sólo del perfil aprobado. Nunca se entrega a una capa compartida."""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from sky_claw.local.mo2 import wb315_copia as copia
from sky_claw.local.mo2 import wb315_lista_ampliada as base
from sky_claw.local.mo2 import wb315_perfil as perfiles
from sky_claw.local.mo2 import wb315_stock as stock
from sky_claw.local.mo2 import wb315_transaction as tx
from sky_claw.local.mo2 import wb315_vista as vista
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock as puente

PERFIL = "Camino de Brétema"
UID = "c8a2d608-35ad-4904-b065-1b404f2094d1"
LOCAL = "local/Skyrim Special Edition/"
PLUGINS = LOCAL + "plugins.txt"
ORDEN = LOCAL + "loadorder.txt"


def dig(b):
    return hashlib.sha256(b).hexdigest()


def lista():
    return perfiles.ListaPerfil(
        (*base.PRIMARIOS, "Uno.esp", "Dos.esl", "Tres.esp"),
        ("Uno.esp", "Tres.esp"),
        PERFIL,
        ("Base", "Parcheadores"),
        [{"plugin": "Dos.esl", "tags": []}],
        "a" * 64,
        "b" * 64,
    )


@pytest.fixture()
def ubicacion(tmp_path, monkeypatch):
    monkeypatch.setattr(puente, "PADRE_PERFILES", tmp_path)
    raiz = tmp_path / "wb315-g55-09"
    run = raiz / "runs" / UID
    mo = raiz / "instances" / UID / "mo2"
    for sub in ("game/Data", "personal/My Games/Skyrim Special Edition", "local/Skyrim Special Edition"):
        (run / sub).mkdir(parents=True)
    (run / copia._INI).write_bytes(b"[General]\nsLanguage=ENGLISH\n")
    (run / PLUGINS).write_bytes(b"*Otro.esp\n")
    (run / ORDEN).write_bytes(b"Otro.esp\n")
    (mo / "profiles" / PERFIL).mkdir(parents=True)
    (mo / "profiles/Hermano").mkdir()
    (mo / "profiles/Hermano/plugins.txt").write_bytes(b"*Otro.esp\n")
    (mo / "overwrite").mkdir()
    (raiz / copia._MOTOR / "sources/Mopy").mkdir(parents=True)
    (raiz / copia._MOTOR / "sources/Mopy/ejemplo.txt").write_text("entrada del motor")
    return raiz, run, mo


def test_el_destino_no_se_comparte_con_otro_perfil(ubicacion):
    raiz, run, mo = ubicacion
    esp = stock.destino(raiz, UID)
    assert esp == run / "snapshot/out" / copia.PATCH_NAME
    assert not esp.is_relative_to(mo)


def test_la_copia_reconstruye_las_listas_sin_leer_otro_perfil(ubicacion, monkeypatch):
    raiz, run, mo = ubicacion
    monkeypatch.setattr(copia.lab, "ruta_de_sesion", lambda v: v)
    seleccion = lista()
    entradas = {}
    for nombre in seleccion.orden:
        path = run / "game/Data" / nombre
        path.write_bytes(nombre.encode("ascii"))
        entradas[nombre.lower()] = vista.Entrada(path, nombre, dig(path.read_bytes()))
    perfil_antes = tx.inventory(mo / "profiles")
    iniciales = copia.preparar(raiz, run, seleccion, entradas, "a" * 64)
    sitio = run / "snapshot"
    assert (sitio / ORDEN).read_bytes() == base.lineas(seleccion.orden)
    assert (sitio / PLUGINS).read_bytes() == base.lineas(seleccion.plugins(True))
    assert (run / PLUGINS).read_bytes() == b"*Otro.esp\n"
    solicitud = json.loads((sitio / "bridge-request.json").read_bytes())
    assert solicitud["profile"] == PERFIL
    assert solicitud["load_order"] == list(seleccion.activos)
    assert set(solicitud["inputs_sha256"]) == set(seleccion.activos)
    assert json.loads((sitio / "profile.json").read_bytes()) == {
        "profile": PERFIL,
        "run_id": UID,
        "profile_fingerprint": "a" * 64,
    }
    assert iniciales == tx.inventory(sitio) and tx.inventory(mo / "profiles") == perfil_antes
    assert not list((mo / "overwrite").iterdir())


def test_sello_de_perfiles_separa_hermanos_y_observa_los_cambios(ubicacion):
    _, _, mo = ubicacion
    original = stock.sello_hermanos(mo, PERFIL)
    (mo / "profiles" / PERFIL / "a.txt").write_text("elegido")
    assert stock.sello_hermanos(mo, PERFIL) == original
    (mo / "profiles/Hermano/plugins.txt").write_bytes(b"Otro.esp\n")
    assert stock.sello_hermanos(mo, PERFIL) != original


def _cambios(orden):
    previo = dig(base.lineas(orden.plugins(True)))
    anterior = {PLUGINS: previo, ORDEN: dig(base.lineas(orden.orden)), "home/": "directory", "profile.json": "a" * 64}
    cache = "installers/BSA Cache/" + copia.RECURSOS["archive"] + "/"
    actual = {
        **anterior,
        PLUGINS + ".bak": previo,
        PLUGINS: dig(base.lineas((*orden.plugins(False), copia.PATCH_NAME))),
        cache: "directory",
        cache + "Strings/": "directory",
        "out/" + copia.PATCH_NAME: "f" * 64,
        "game/Data/" + copia.PATCH_NAME: "f" * 64,
    }
    actual.update({cache + "Strings/" + k: v for k, v in copia.RECURSOS["tables"].items()})
    return anterior, actual


@pytest.mark.parametrize(
    "error",
    [None, "activo", "cambia", "copia", "alta", "orden", "metadatos", "origen", "sin backup", "ausente", "otra lista"],
)
def test_solo_acepta_la_reescritura_exacta_y_el_backup_del_perfil(error, tmp_path):
    plan = lista()
    antes, despues = _cambios(plan)
    if error == "activo":
        despues[PLUGINS] = dig(base.lineas((*plan.plugins(False), "*" + copia.PATCH_NAME)))
    if error == "cambia":
        despues[PLUGINS] = dig(base.lineas(("Uno.esp", "*Dos.esl", "*Tres.esp", copia.PATCH_NAME)))
    if error == "copia":
        despues[PLUGINS + ".bak"] = "b" * 64
    if error == "alta":
        despues["perfil-ajeno.txt"] = "a" * 64
    if error == "orden":
        despues[ORDEN] = "c" * 64
    if error == "metadatos":
        despues["profile.json"] = "0" * 64
    if error == "origen":
        antes[PLUGINS] = despues[PLUGINS + ".bak"] = "d" * 64
    if error == "sin backup":
        despues.pop(PLUGINS + ".bak")
    if error == "ausente":
        despues.pop(PLUGINS)
    if error == "otra lista":
        antes[ORDEN] = despues[ORDEN] = "a" * 64
    if error is None:
        copia.exigir_escrituras(antes, despues, tmp_path, lista=plan)
    else:
        with pytest.raises(ValueError):
            copia.exigir_escrituras(antes, despues, tmp_path, lista=plan)


@pytest.mark.parametrize("cambio", [None, "maestros", "magia", "duplicado", "vacio", "orden", "id", "sin maestro"])
def test_la_referencia_solo_puede_contener_listas_del_perfil(cambio):
    plan = lista()
    registro = {("LVLI", 0x00002222): (b"abc",)}
    item = SimpleNamespace(masters=("Skyrim.esm", "Dos.esl"), registros=registro)
    if cambio == "maestros":
        item.masters = ("Otro.esm",)
    if cambio == "magia":
        registro["MGEF", 0x101] = (b"a",)
    if cambio == "duplicado":
        registro["LVLN", 0x22] = (b"a", b"b")
    if cambio == "vacio":
        registro.clear()
    if cambio == "orden":
        item.masters = tuple(reversed(item.masters))
    if cambio == "id":
        registro["LVLI", 0x04001122] = (b"a",)
    if cambio == "sin maestro":
        item.masters = ()
    if cambio is None:
        copia.validar_estructura(item, plan)
    else:
        with pytest.raises(ValueError):
            copia.validar_estructura(item, plan)


def test_referencia_de_otro_perfil_se_rechaza_antes_de_construir(ubicacion):
    raiz, _, _ = ubicacion
    carpeta = raiz / "candidate/fixtures/wb315_ll"
    carpeta.mkdir(parents=True)
    (carpeta / "perfil.esp").write_bytes(b"otro")
    with pytest.raises(ValueError, match="referencia"):
        copia.referencia(raiz, lista())


def _informe(orden):
    activos = [f"* {i:02X} {n}" for i, n in enumerate(orden.activos)]
    activos[-1] += " [Version 1.2.3] [Delev, Relev]"
    return (
        "= Overview\n\n=== Date/Time\n* Wed Dec 23 20:08:59 2026\n"
        "* Elapsed Time: TIMEPLACEHOLDER\n\n=== Active Plugins\n"
        + "\n".join(activos)
        + "\n\n= Leveled Lists\n\n=== Merged Item Lists\n* Testigo\n"
    )


@pytest.mark.parametrize(
    ("previo", "nuevo"),
    [
        ("=== Active Plugins", "=== Load Error Plugins\n* Skyrim.esm: missing strings\n=== Active Plugins"),
        ("=== Active Plugins", "===Plugins Needing Filter Tag\n* Dos.esl\n=== Active Plugins"),
        ("=== Active Plugins", "=== Skipped Imports\n=== Active Plugins"),
        ("=== Active Plugins", "=== Active Plugins\n=== Active Plugins"),
        ("* 00 Skyrim.esm\n", ""),
        ("* 01 Update.esm", "* 02 Update.esm"),
        ("* 0A Dos.esl", "* 0A Uno.esp"),
        ("* 0A Dos.esl", "* 0A Dos.esl.esp"),
        ("* 0A Dos.esl", "* 0A Dos.esl\n* 0B Tres.esp"),
        ("* 00 Skyrim.esm\n* 01 Update.esm", "* 00 Update.esm\n* 01 Skyrim.esm"),
        ("= Leveled Lists", "= Otro patcher"),
        ("=== Merged Item Lists", "=== Load Error Plugins"),
    ],
)
def test_informe_incompleto_o_con_omisiones_no_acredita_un_perfil(tmp_path, previo, nuevo):
    plan = lista()
    texto = _informe(plan)
    assert texto.count(previo) == 1
    informe = tmp_path / "patch-log.txt"
    informe.write_text(texto.replace(previo, nuevo), encoding="utf-8")
    with pytest.raises(ValueError, match="escaneo"):
        copia.exigir_escaneo(tmp_path, plan)


def test_escaneo_requiere_evidencia_y_conserva_el_hash_de_los_bytes(tmp_path):
    plan = lista()
    informe = tmp_path / "patch-log.txt"
    with pytest.raises(ValueError, match="escaneo"):
        copia.exigir_escaneo(tmp_path, plan)
    for contenido in (b"", b"\xff", b"\0", b" " * (16 * 1024**2 + 1)):
        informe.write_bytes(contenido)
        with pytest.raises(ValueError, match="escaneo"):
            copia.exigir_escaneo(tmp_path, plan)
    for fin in ("\n", "\r\n"):
        datos = _informe(plan).replace("\n", fin).encode()
        informe.write_bytes(datos)
        assert copia.exigir_escaneo(tmp_path, plan) == dig(datos)


@pytest.mark.parametrize("omision", [True, False])
def test_incluso_con_job_y_esp_correctos_se_exige_escaneo_completo(ubicacion, monkeypatch, omision):
    """El orden declarado por WB puede incluir un master que el lector no consiguió cargar."""
    raiz, run, mo = ubicacion
    plan = lista()
    sitio = run / "snapshot"
    (sitio / "out").mkdir(parents=True)
    archivo = sitio / "out" / copia.PATCH_NAME
    archivo.write_bytes(b"ESP verificado por el doble del comparador")
    texto = _informe(plan)
    if omision:
        texto = texto.replace(
            "=== Active Plugins", "=== Load Error Plugins\n* Skyrim.esm: missing strings\n=== Active Plugins"
        )
    informe = sitio / "patch-log.txt"
    informe.write_bytes(texto.encode())
    ganador = vista.Entrada(mo / "mods/Base/Dos.esl", "Dos.esl", "c" * 64)
    receta = stock.Receta(plan, {"dos.esl": ganador}, "d" * 64, {"profile_fingerprint": "e" * 64}, "f" * 64)
    datos = {
        "health.json": {"launch": UID, "job_id": UID, "health": {"job_id": UID}, "events": [], "dropped": 0},
        "job.json": {"exit_code": 0},
        "inputs.json": {},
    }
    monkeypatch.setattr(stock, "_comprobar_frontera", lambda *args: run)
    monkeypatch.setattr(stock.lab, "read", lambda p: datos[p.name])
    monkeypatch.setattr(stock.lab, "digest", lambda p: dig(archivo.read_bytes()) if p == archivo else "a" * 64)
    monkeypatch.setattr(stock, "exigir_health", lambda *args: None)
    monkeypatch.setattr(stock, "_vista", lambda *args: None)
    monkeypatch.setattr(stock.motor, "exigir_salida", lambda *args: None)
    monkeypatch.setattr(copia, "verificar", lambda *args: ({"success": True}, archivo))
    for entregado in (None, dig(archivo.read_bytes())):
        if omision:
            with pytest.raises(ValueError, match="escaneo"):
                stock._pruebas(raiz, UID, receta, entregado)
        else:
            recibo, destino = stock._pruebas(raiz, UID, receta, entregado)
            assert destino == archivo and recibo["selection"]["scan_log_sha256"] == dig(informe.read_bytes())
    assert not list((mo / "overwrite").iterdir())
