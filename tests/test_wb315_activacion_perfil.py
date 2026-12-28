"""La activación no borra la posición del ESP ni cambia la historia de LOOT."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from sky_claw.config import Config
from sky_claw.local.mo2 import wb315_externo as externo
from sky_claw.local.tools import etapa6_testigos as store
from sky_claw.local.tools import stage_readiness as dag
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME as BP
from tests.test_wb315_activacion_cas import _reserva
from tests.test_wb315_externo import _perfil
from tests.test_wb315_inicio import ingreso as ingreso
from tests.test_wb315_prevision import A, B, C, esperado

pytestmark = pytest.mark.usefixtures("estado_durable_real")

MOD = "Sky-Claw WB315"
FRESCO = dag.StageReadinessState.COMMITTED_FRESH


def _sha(datos):
    return hashlib.sha256(datos).hexdigest()


def _caso(tmp_path, monkeypatch, *, preparada=None):
    from sky_claw.local.mo2 import wb315_salida as salida

    mo, juego, nombre = (
        _perfil(tmp_path, monkeypatch) if not preparada else (tmp_path / "MO2", tmp_path / "Skyrim SE", preparada)
    )
    carpeta = mo / "profiles" / nombre
    wb = tmp_path / "WB315"
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_DIR", wb / "control/home/.sky_claw")
    a = store.almacen_por_defecto()
    clave = store.clave_de_testigo(plugins_txt=carpeta / "plugins.txt", destino_data=juego / "Data" / BP)
    antes = dag.capturar_perfil(carpeta)
    evidencia = dag.construir_evidencia_frescura(antes)
    datos = externo.inventario_perfil(mo, juego, nombre)
    reserva = _reserva()
    protocolo = wb / "salida" / ("wb315-" + reserva.corrida)
    privado = protocolo / "runs" / reserva.corrida / "snapshot/out" / BP
    privado.parent.mkdir(parents=True)
    privado.write_bytes(esperado((A, B, C)))
    pruebas = protocolo / "reports" / reserva.corrida
    pruebas.mkdir(parents=True)
    (pruebas / "job.json").write_bytes(b"{}")
    informe = json.dumps(
        {
            "job_sha256": _sha(b"{}"),
            "run_id": reserva.corrida,
            "profile": nombre,
            "tx_loot": 2,
            "journal_transaction_id": 3,
            "success": True,
            "terminal_state": "confirmed",
            "patch_not_activated": True,
            "result": {"sha256": _sha(privado.read_bytes())},
        }
    ).encode()
    (pruebas / "report.json").write_bytes(informe)
    r = replace(
        reserva,
        sha256_salida=_sha(privado.read_bytes()),
        informe=_sha(informe),
        contexto_loot=evidencia["huella_base"],
        entradas=salida.huella_entradas(datos.entradas, carpeta, juego),
    )
    assert a.reservar_wb315(clave, r)
    destino = mo / "mods" / MOD / BP
    destino.parent.mkdir()
    destino.write_bytes(privado.read_bytes())
    for archivo, fila in (("plugins.txt", "*" + BP), ("loadorder.txt", BP), ("modlist.txt", "+" + MOD)):
        nueva = (fila + "\r\n").encode()
        (carpeta / archivo).write_bytes(nueva + antes[archivo] if archivo == "modlist.txt" else antes[archivo] + nueva)
    despues = dag.capturar_perfil(carpeta)
    return SimpleNamespace(**locals())


def _cinco(d, tx=2):
    return dag.evaluar_frescura_de_informe(d.evidencia, perfil=d.carpeta, tx_loot=tx)


def _seis(d, **kw):
    return dag.evaluar_etapa6(
        perfil=d.carpeta,
        game=d.juego,
        mo2=d.mo,
        mods_dir=d.mo / "mods",
        outputs_plugins=kw.pop("outputs_plugins", ()),
        almacen=d.a,
        captura=dag.capturar_perfil(d.carpeta),
        **kw,
    )


def test_mismo_sort_y_mismo_ganador_solo_despues_de_confirmar(tmp_path, monkeypatch):
    d = _caso(tmp_path, monkeypatch)
    informe = json.dumps(d.evidencia)
    assert _cinco(d) != FRESCO and _seis(d) != FRESCO

    assert d.a.confirmar_wb315(d.clave, d.r, d.despues)
    assert _cinco(d) == FRESCO and _seis(d) == FRESCO
    assert json.dumps(d.evidencia) == informe
    assert _cinco(d, 6) != FRESCO
    assert dag.evaluar_frescura_de_informe(d.evidencia, perfil=d.carpeta) != FRESCO
    with pytest.raises(externo.DiagnosticoIncompletoError):
        externo.inventario_perfil(d.mo, d.juego, d.nombre)


@pytest.mark.parametrize(
    "caso",
    [
        "antes de fuente",
        "solo plugins",
        "antes de maestro",
        "duplicado",
        "inactivo",
        "nombre",
        "mod inactivo",
        "mod ajeno",
        "mod con extra",
        "ganador",
        "otro proveedor",
        "hardlink",
        "privado",
        "informe",
        "fuente",
        "falta recibo",
    ],
)
def test_identidad_y_orden_no_se_deducen_de_sha_ni_del_nombre(tmp_path, monkeypatch, caso):
    d = _caso(tmp_path, monkeypatch)
    assert d.a.confirmar_wb315(d.clave, d.r, d.despues)
    anterior = d.a.leer_recibo(d.clave)
    assert _seis(d) == FRESCO and _cinco(d) == FRESCO
    plugins = d.carpeta / "plugins.txt"
    orden = d.carpeta / "loadorder.txt"
    modlist = d.carpeta / "modlist.txt"
    if caso in ("antes de fuente", "solo plugins", "antes de maestro"):
        if caso != "antes de maestro":
            plugins.write_bytes(b"*Bashed Patch, 0.esp\r\n" + d.antes["plugins.txt"])
        if caso != "solo plugins":
            original = d.antes["loadorder.txt"]
            orden.write_bytes(
                b"Bashed Patch, 0.esp\r\n" + original
                if caso == "antes de maestro"
                else original.replace(b"Sur.esp", b"Bashed Patch, 0.esp\r\nSur.esp")
            )
        assert dag.huella_de_captura(dag.capturar_perfil(d.carpeta), outputs_plugins=()) == anterior.huella_contexto
    elif caso == "duplicado":
        plugins.write_bytes(plugins.read_bytes() + b"*bashed PATCH, 0.esp\r\n")
    elif caso == "inactivo":
        plugins.write_bytes(plugins.read_bytes().replace(b"*Bashed", b"Bashed"))
    elif caso == "nombre":
        orden.write_bytes(orden.read_bytes().replace(b"Bashed", b"BASHED"))
    elif caso == "mod inactivo":
        modlist.write_bytes(modlist.read_bytes().replace(b"+Sky-Claw", b"-Sky-Claw"))
    elif caso == "mod ajeno":
        modlist.write_bytes(b"+Mod tercero\n" + modlist.read_bytes())
    elif caso == "mod con extra":
        (d.destino.parent / "Otra.esp").write_bytes(b"ajeno")
    elif caso == "ganador":
        (d.mo / "overwrite" / BP).write_bytes(d.destino.read_bytes())
    elif caso == "otro proveedor":
        (d.mo / "mods/Mayor" / BP).write_bytes(d.destino.read_bytes())
    elif caso == "hardlink":
        (tmp_path / "otro.esp").hardlink_to(d.destino)
    elif caso == "privado":
        d.privado.write_bytes(b"cambio")
    elif caso == "informe":
        (d.pruebas / "report.json").write_bytes(b"{}")
    elif caso == "fuente":
        (d.mo / "mods/Mayor/Norte.esp").write_bytes(b"cambio")
    else:
        d.a.ruta.write_bytes(b"{}")

    assert _seis(d, recibo=anterior) != FRESCO
    assert _cinco(d) != FRESCO


@pytest.mark.parametrize(
    "caso", ["sin recibo", "activo", "privado alterado", "cambió el perfil", "pendiente", "otro proveedor"]
)
def test_abrir_solo_readmite_la_propia_salida_acreditada(ingreso, monkeypatch, caso):
    invocar, acciones, raiz, perfil, *_ = ingreso
    assert invocar() == 0
    d = _caso(raiz, monkeypatch, preparada=perfil.name)
    if caso != "pendiente":
        assert d.a.confirmar_wb315(d.clave, d.r, d.despues)
    if caso == "sin recibo":
        d.a.ruta.write_bytes(b"{}")
    elif caso == "privado alterado":
        d.privado.write_bytes(b"x")
    elif caso == "cambió el perfil":
        (perfil / "plugins.txt").write_bytes(d.antes["plugins.txt"])
    elif caso == "otro proveedor":
        (d.mo / "overwrite" / BP).write_bytes(d.destino.read_bytes())

    codigo = invocar("panel")
    if caso == "activo":
        assert codigo == 0 and invocar("mo2") == 0
        assert len(acciones) == 3
        assert invocar() != 0
    else:
        assert codigo != 0 and invocar("mo2") != 0
        assert len(acciones) == 1


@pytest.mark.parametrize("caso", ["sin maestro", "maestro apagado", "llenos full", "llenos light", "header roto"])
def test_cotejo_de_maestros_y_slots_sin_lanzar_motor(tmp_path, monkeypatch, caso):
    from sky_claw.local.mo2 import wb315_salida as salida

    mo, juego, perfil = _perfil(tmp_path, monkeypatch)
    inv = externo.inventario_perfil(mo, juego, perfil)
    parche = tmp_path / BP
    parche.write_bytes(esperado((A, B, C)))
    salida.comprobar_plugins(inv.orden, inv.entradas, parche)

    if caso.startswith("maestro") or caso == "sin maestro":
        nombre = "Testigo.esp" if caso == "maestro apagado" else "Ausente.esp"
        parche.write_bytes(esperado((A, B, C), maestros=(nombre,)))
    elif caso == "llenos full":
        monkeypatch.setattr(salida, "FULL_PLUGIN_LIMIT", 1)
    elif caso == "llenos light":
        monkeypatch.setattr(salida, "LIGHT_PLUGIN_LIMIT", 0)
    else:
        parche.write_bytes(b"sin cabecera")
    with pytest.raises(ValueError):
        salida.comprobar_plugins(inv.orden, inv.entradas, parche)


def test_salida_dependiente_solo_puede_ir_despues(tmp_path, monkeypatch):
    d = _caso(tmp_path, monkeypatch)
    assert d.a.confirmar_wb315(d.clave, d.r, d.despues)

    for nombre in ("plugins.txt", "loadorder.txt"):
        ruta = d.carpeta / nombre
        fila = (b"*" if nombre == "plugins.txt" else b"") + b"Synthesis.esp\r\n"
        ruta.write_bytes(d.antes[nombre] + fila + d.despues[nombre][len(d.antes[nombre]) :])
    assert _seis(d, outputs_plugins=("Synthesis.esp",)) != FRESCO
    assert _cinco(d) != FRESCO


def test_nombre_de_carpeta_fuera_de_la_copia_no_autoriza_ni_veta_a_loot(tmp_path, monkeypatch):
    d = _caso(tmp_path, monkeypatch)
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_DIR", tmp_path / "otra")
    for archivo, datos in d.antes.items():
        (d.carpeta / archivo).write_bytes(datos)
    assert _cinco(d) == FRESCO
    (d.carpeta / "modlist.txt").write_bytes(d.despues["modlist.txt"])
    assert _cinco(d) != FRESCO


def test_una_salida_administrada_no_se_degrada_a_recibo_asistido(tmp_path, monkeypatch):
    d = _caso(tmp_path, monkeypatch)
    assert d.a.confirmar_wb315(d.clave, d.r, d.despues)
    contenido = json.loads(d.a.ruta.read_bytes())
    (recibo,) = contenido.values()
    for k in ("wb315", "sello_wb315"):
        del recibo[k]
    d.a.ruta.write_text(json.dumps(contenido), encoding="utf-8")

    assert _seis(d) != FRESCO and _cinco(d) != FRESCO


@pytest.mark.parametrize("motivo", ["fuente tapada", "duplicado posterior"])
def test_no_esconder_un_proveedor_anterior_con_un_mod_dependiente(tmp_path, monkeypatch, motivo):
    d = _caso(tmp_path, monkeypatch)
    assert d.a.confirmar_wb315(d.clave, d.r, d.despues)
    if motivo == "fuente tapada":
        nuevo = d.mo / "mods" / "Synthesis Output"
        nuevo.mkdir()
        (nuevo / "Norte.esp").write_bytes(b"ajeno")
        (d.carpeta / "modlist.txt").write_bytes(b"+Synthesis Output\r\n" + d.despues["modlist.txt"])
    else:
        for archivo, prefijo in (("plugins.txt", b"*"), ("loadorder.txt", b"")):
            (d.carpeta / archivo).write_bytes(d.despues[archivo] + (prefijo + b"Synthesis.esp\r\n") * 2)

    assert _seis(d, outputs_plugins=("Synthesis.esp",), outputs_mods=("Synthesis Output",)) != FRESCO
