"""Contrato de la edición que lee ganadores sin replicar el juego."""

from __future__ import annotations

import hashlib
import json

import pytest


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _ensayo(tmp_path, monkeypatch):
    from sky_claw.local.mo2 import wb315_externo as externo

    base = tmp_path / "auxiliar"
    base.mkdir()
    datos = {"SkyClawWB315LL.exe": b"prueba", "sources/LICENSE.md": b"aviso", "_internal/biblioteca": b"instalada"}
    hashes = {}
    for nombre, bruto in datos.items():
        archivo = base / nombre
        archivo.parent.mkdir(exist_ok=True)
        archivo.write_bytes(bruto)
        hashes[nombre] = _sha(bruto)
    monkeypatch.setattr(externo, "_CANTIDAD", len(datos))
    monkeypatch.setattr(externo, "_ADMITIDOS", (_par(hashes),))
    return externo, base


def _par(hashes):
    return hashes["SkyClawWB315LL.exe"], _sha(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode())


def test_exige_el_auxiliar_exacto_incluso_si_el_ejecutable_es_igual(tmp_path, monkeypatch):
    x, base = _ensayo(tmp_path, monkeypatch)
    assert x.comprobar_auxiliar(base) == base / "SkyClawWB315LL.exe"
    (base / "sources/LICENSE.md").write_bytes(b"distinto")
    with pytest.raises(ValueError, match="inventario"):
        x.comprobar_auxiliar(base)


def test_admite_cada_resultado_exacto_y_nunca_una_mezcla(tmp_path, monkeypatch):
    """Dos PC pueden dar dos auxiliares conocidos. El ejecutable de uno con los archivos del otro no es ninguno."""
    x, base = _ensayo(tmp_path, monkeypatch)
    exe, biblioteca, aviso = (base / n for n in ("SkyClawWB315LL.exe", "_internal/biblioteca", "sources/LICENSE.md"))
    otro = {exe: b"otra PC", biblioteca: b"otra biblioteca"}
    hashes = {p.relative_to(base).as_posix(): _sha(b) for p, b in {**otro, aviso: aviso.read_bytes()}.items()}
    monkeypatch.setattr(x, "_ADMITIDOS", (*x._ADMITIDOS, _par(hashes)))
    assert x.comprobar_auxiliar(base) == exe
    for ruta, bruto in otro.items():
        previo = ruta.read_bytes()
        ruta.write_bytes(bruto)
        with pytest.raises(ValueError, match="inventario"):
            x.comprobar_auxiliar(base)
        ruta.write_bytes(previo)
    for ruta, bruto in otro.items():
        ruta.write_bytes(bruto)
    assert x.comprobar_auxiliar(base) == exe


@pytest.mark.parametrize("caso", ["sin_exe", "dll", "exe", "vacio"])
def test_rechaza_faltantes_adiciones_o_un_exe_ajeno(tmp_path, monkeypatch, caso):
    x, base = _ensayo(tmp_path, monkeypatch)
    if caso == "sin_exe":
        base = base / "_internal"
    if caso == "exe":
        (base / "SkyClawWB315LL.exe").write_bytes(b"distinto")
    if caso == "dll":
        (base / "otro.dll").write_bytes(b"otra")
    if caso == "vacio":
        (base / "sobrante").mkdir()
    with pytest.raises(ValueError):
        x.comprobar_auxiliar(base)


def _perfil(tmp_path, monkeypatch, *, declarar_cc=True):
    from sky_claw.local.mo2 import wb315_copia as copia
    from sky_claw.local.mo2 import wb315_lista_ampliada as lista
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock
    from tests.test_wb315_lectura import plugin
    from tests.test_wb315_prevision import BASE, NOR, SUR, A, B, C, bloque

    mo = tmp_path / "MO2"
    juego = tmp_path / "Skyrim SE"
    perfil = "Montañas del Sur"
    papeles = mo / "profiles" / perfil
    mod = mo / "mods" / "Mayor"
    bajo = mo / "mods" / "Menor"
    datos = juego / "Data"
    for d in (papeles, mod, bajo, datos, mo / "overwrite"):
        d.mkdir(parents=True)
    (mo / "ModOrganizer.ini").write_text(
        f"[General]\nselected_profile={perfil}\ngamePath=@ByteArray({juego.as_posix()})\n[Settings]\n", encoding="utf8"
    )
    for n in vista_stock.ORIGINALES:
        (mo / n).write_bytes(b"test")
        monkeypatch.setitem(vista_stock.ORIGINALES, n, _sha(b"test"))
    (mo / "portable.txt").write_bytes(b"")
    if declarar_cc:
        (juego / "Skyrim.ccc").write_bytes(lista.lineas(lista.CONTENIDO))
    (papeles / "modlist.txt").write_text("+Mayor\n+Menor\n", encoding="utf8")
    inactivo = "Testigo.esp"
    (papeles / "loadorder.txt").write_bytes(lista.lineas((*lista.PRIMARIOS, NOR, SUR, inactivo)))
    (papeles / "plugins.txt").write_bytes(lista.lineas(("*" + NOR, "*" + SUR, inactivo)))
    for nombre in lista.PRIMARIOS:
        (datos / nombre).write_bytes(
            plugin(bloque((A,)) if nombre == BASE else b"", flags=128 if "Survival" in nombre else 0)
        )
    (mod / NOR).write_bytes(plugin(bloque((A, B)), (BASE,)))
    (bajo / NOR).write_bytes(b"perdedor")
    (mod / SUR).write_bytes(plugin(bloque((A, C)), (BASE,)))
    (mod / inactivo).write_bytes(plugin())
    (mod / copia.RECURSOS["archive"]).write_bytes(b"BSA")
    monkeypatch.setitem(copia.RECURSOS, "sha256", _sha(b"BSA"))
    return mo, juego, perfil


def _inventario(raiz):
    return {p.relative_to(raiz): _sha(p.read_bytes()) if p.is_file() else None for p in raiz.rglob("*")}


def test_diagnostico_solo_lectura_coteja_capa_y_orden_sin_aprobar(tmp_path, monkeypatch):
    from sky_claw.local.mo2 import wb315_externo as externo
    from tests.test_wb315_prevision import NOR

    mo, juego, perfil = _perfil(tmp_path, monkeypatch)
    antes = _inventario(tmp_path)
    diagnostico = externo.inspeccionar(mo, juego, perfil)
    assert (diagnostico.mods, diagnostico.activos, diagnostico.inactivos) == (2, 12, 1)
    assert diagnostico.registros > 0 and diagnostico.fuentes > 0 and diagnostico.perfil == perfil
    assert diagnostico.sesion_acreditada is False
    assert _inventario(tmp_path) == antes
    (mo / "mods/Mayor" / NOR).write_bytes(b"modificado")
    with pytest.raises(ValueError):
        externo.inspeccionar(mo, juego, perfil)


@pytest.mark.parametrize(
    "caso", ["perfil", "juego", "overwrite", "bsa", "seleccion", "orden", "original", "ini", "directorio"]
)
def test_diagnostico_rechaza_entradas_incompatibles_sin_escribir(tmp_path, monkeypatch, caso):
    from sky_claw.local.mo2 import wb315_copia as copia
    from sky_claw.local.mo2 import wb315_externo as externo

    mo, juego, perfil = _perfil(tmp_path, monkeypatch)
    if caso == "perfil":
        perfil = "Diferente"
    if caso == "juego":
        juego = mo / "mods"
    if caso == "overwrite":
        (mo / "overwrite/archivo").write_bytes(b"existe")
    if caso == "bsa":
        (mo / "mods/Mayor" / copia.RECURSOS["archive"]).write_bytes(b"otro")
    if caso == "seleccion":
        (mo / "mods/Mayor/Otro.esp").write_bytes(b"fuera")
    if caso == "orden":
        (mo / "profiles" / perfil / "plugins.txt").write_bytes(b"otro")
    if caso == "original":
        (mo / "ModOrganizer.exe").write_bytes(b"otra version")
    if caso == "ini":
        (mo / "ModOrganizer.ini").write_bytes(b"[General]\nselected_profile=Otro")
    if caso == "directorio":
        with (mo / "ModOrganizer.ini").open("a") as f:
            f.write("overwrite_directory=otro\n")
    prev = _inventario(tmp_path)
    with pytest.raises((ValueError, OSError)):
        externo.inspeccionar(mo, juego, perfil)
    assert prev == _inventario(tmp_path)


def test_diagnostico_explica_si_falla_la_compilacion_o_el_perfil_sin_volcar_datos(tmp_path, monkeypatch, capsys):
    x, base = _ensayo(tmp_path, monkeypatch)
    mo, juego, perfil = _perfil(tmp_path, monkeypatch)
    pre = ["--auxiliar", str(base)]
    args = [*pre, "--mo2", str(mo), "--juego", str(juego), "--perfil", perfil]
    assert x.main(args) == 0
    assert "Sólo diagnóstico" in capsys.readouterr().out
    (mo / "overwrite" / "secreto.txt").write_bytes(b"ajeno")
    assert x.main(args) == 1
    msg = capsys.readouterr().err
    assert "Overwrite" in msg and str(mo) not in msg and "secreto" not in msg
    (base / "sources/LICENSE.md").write_bytes(b"otra")
    assert x.main(pre) == 1
    msg = capsys.readouterr().err
    assert "auxiliar" in msg and str(base) not in msg


def test_no_acepta_como_compatible_un_perfil_sin_tablas_verificables(tmp_path, monkeypatch):
    from sky_claw.local.mo2 import wb315_externo as x
    from tests.test_wb315_lectura import plugin

    mo, juego, perfil = _perfil(tmp_path, monkeypatch)
    (juego / "Data/Update.esm").write_bytes(plugin(flags=128))
    with pytest.raises(ValueError, match="tablas|idioma"):
        x.inspeccionar(mo, juego, perfil)


def test_declara_idioma_incompatible_sin_cambiarlo(tmp_path, monkeypatch):
    from sky_claw.local.mo2 import wb315_externo as x

    mo, juego, perfil = _perfil(tmp_path, monkeypatch)
    archivo = mo / "profiles" / perfil / "Skyrim.ini"
    archivo.write_bytes(b"[General]\nsLanguage=SPANISH\n")
    with pytest.raises(ValueError, match="ingl"):
        x.inspeccionar(mo, juego, perfil)
    assert archivo.read_bytes() == b"[General]\nsLanguage=SPANISH\n"


def _ingles(mo, juego, perfil, monkeypatch):
    from sky_claw.local.mo2 import wb315_idioma as idioma
    from tests.test_wb315_lectura import plugin

    (juego / "Data/Update.esm").write_bytes(plugin(flags=128))
    (mo / "profiles" / perfil / "Skyrim.ini").write_bytes(
        b"[General]\nsLanguage=ENGLISH\n[Archive]\nsResourceArchiveList=Skyrim - Interface.bsa\n"
    )
    archivo = juego / "Data/Skyrim - Interface.bsa"
    archivo.write_bytes(b"prueba BSA")
    nombres = {f"update_english.{ext}": _sha(ext.encode()) for ext in ("dlstrings", "ilstrings", "strings")}
    monkeypatch.setitem(idioma.BSA_INGLES, archivo.name, (_sha(archivo.read_bytes()), nombres))
    return archivo, nombres


def test_instalacion_con_idioma_en_bsa_sin_extraer_tablas(tmp_path, monkeypatch):
    from sky_claw.local.mo2 import wb315_externo as x
    from sky_claw.local.mo2 import wb315_perfil as perfiles
    from sky_claw.local.mo2 import wb315_vista as vista

    mo, juego, perfil = _perfil(tmp_path, monkeypatch)
    archivo, nombres = _ingles(mo, juego, perfil, monkeypatch)
    antes = _inventario(tmp_path)
    assert x.inspeccionar(mo, juego, perfil).sesion_acreditada is False
    carpeta = mo / "profiles" / perfil
    ganador = vista.resolver(mo, juego / "Data", perfil=perfil, solo_wb315=True, inis_juego=x._inis(carpeta))
    orden = perfiles.leer_orden(carpeta)
    tablas = x.tablas_verificables(orden.orden, ganador)
    assert len(tablas) == 6
    for n, h in nombres.items():
        assert tablas["strings/" + n] == {"source": archivo.name, "sha256": h}
    assert _inventario(tmp_path) == antes


@pytest.mark.parametrize("tipo", ["ausente", "otro", "suplantado", "sin_ini", "ambiguo"])
def test_rechaza_bsa_sin_procedencia_acreditada_aunque_tenga_nombre_valido(tmp_path, monkeypatch, tipo):
    from sky_claw.local.mo2 import wb315_externo as x

    mo, juego, perfil = _perfil(tmp_path, monkeypatch)
    archivo, tablas = _ingles(mo, juego, perfil, monkeypatch)
    if tipo == "otro":
        archivo.write_bytes(b"version desconocida")
    if tipo == "sin_ini":
        (mo / "profiles" / perfil / "Skyrim.ini").write_bytes(b"[General]\n")
    if tipo == "ausente":
        tablas.pop("update_english.strings")
    if tipo == "suplantado":
        (mo / "mods/Mayor" / archivo.name).write_bytes(b"otro BSA")
    if tipo == "ambiguo":
        (mo / "mods/Mayor/Update.bsa").write_bytes(b"otro BSA")
    antes = _inventario(tmp_path)
    with pytest.raises(x.DiagnosticoIncompletoError, match="idioma|BSA"):
        x.inspeccionar(mo, juego, perfil)
    assert _inventario(tmp_path) == antes


def test_tablas_sueltas_tienen_prioridad_sin_perder_el_pin_de_supervivencia(tmp_path, monkeypatch):
    from sky_claw.local.mo2 import wb315_externo as x
    from sky_claw.local.mo2 import wb315_perfil as perfiles
    from sky_claw.local.mo2 import wb315_vista as vista

    mo, juego, perfil = _perfil(tmp_path, monkeypatch)
    _ingles(mo, juego, perfil, monkeypatch)
    d = mo / "mods/Mayor/Strings"
    d.mkdir()
    (d / "Update_ENGLISH.STRINGS").write_bytes(b"ganadora")
    carpeta = mo / "profiles" / perfil
    orden = perfiles.leer_orden(carpeta)
    ganador = vista.resolver(mo, juego / "Data", perfil=perfil, solo_wb315=True, inis_juego=x._inis(carpeta))
    tablas = x.tablas_verificables(orden.orden, ganador)
    assert tablas["strings/update_english.strings"] == {"source": "loose", "sha256": _sha(b"ganadora")}
    assert tablas["strings/update_english.ilstrings"]["source"] == "Skyrim - Interface.bsa"
    (d / "ccQDRSSE001-SurvivalMode_english.strings").write_bytes(b"no admitida")
    with pytest.raises(x.DiagnosticoIncompletoError):
        x.inspeccionar(mo, juego, perfil)


def test_un_ini_de_plugin_inactivo_no_declara_el_bsa_para_el_perfil(tmp_path, monkeypatch):
    from sky_claw.local.mo2 import wb315_externo as externo

    mo, juego, perfil = _perfil(tmp_path, monkeypatch)
    _ingles(mo, juego, perfil, monkeypatch)
    ini = mo / "profiles" / perfil / "Skyrim.ini"
    (mo / "mods/Mayor/Testigo.ini").write_bytes(ini.read_bytes())
    ini.write_bytes(b"[General]\nsLanguage=ENGLISH\n")
    antes = _inventario(tmp_path)
    with pytest.raises(externo.DiagnosticoIncompletoError, match="perfil"):
        externo.inspeccionar(mo, juego, perfil)
    assert _inventario(tmp_path) == antes
