"""La identidad del lote publicado viaja con la transacción de Synthesis."""

from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path

import pytest

from sky_claw.local.tools.stage_readiness import StageReadinessState, capturar_perfil
from sky_claw.local.tools.synthesis_recibo import guardar_recibos_synthesis
from tests.test_brokered_synthesis import _escenario_mo2, _sembrar_etapa6_synthesis
from tests.test_etapas_previas_lods import _resolver, _servicio
from tests.test_synthesis_promocion_administrada import (
    _ESP_VALIDO,
    _SALIDA_OK,
    _BrokerConCli,
    _correr,
    _sembrar_raiz_previa,
)


@pytest.mark.parametrize(
    "cambio",
    [
        "mismo_esp",
        "otro_esp",
        "otro_perfil",
        "otra_entrada",
        "settings",
        "sin_recibo",
        "recibo_danado",
        "split_externo",
    ],
)
async def test_la_etapa7_exige_identidad_del_lote_y_el_perfil(tmp_path, monkeypatch, cambio):
    rutas = _escenario_mo2(tmp_path)
    monkeypatch.setenv("SYNTHESIS_PIPELINE_SETTINGS", str(rutas["settings"]))
    monkeypatch.delenv("SYNTHESIS_PROFILE_IDENTIFIER", raising=False)
    raiz, plugins = rutas["output"], rutas["plugins"]
    esp = raiz / "Synthesis.esp"

    async def cli(*_args, **_kw):
        esp.write_bytes(_ESP_VALIDO)
        return _SALIDA_OK, b"", 0

    resultado, _, _ = await _correr(tmp_path, rutas, _BrokerConCli(rutas, cli))
    assert resultado["success"] is True, resultado
    modlist = plugins.with_name("modlist.txt")
    modlist.write_bytes(b"+Sky-Claw Synthesis Output\n+CanaryMod\n")
    plugins.write_bytes(plugins.read_bytes() + b"*Synthesis.esp\n")
    pasto = rutas["mo2"] / "overwrite" / "grass"
    pasto.mkdir(parents=True)
    (pasto / "Tamrielx0000y0000.cgid").write_bytes(b"cgid")
    resolver = _resolver(rutas["mo2"])
    resolver.get_skyrim_path.return_value = rutas["game"]
    servicio = _servicio(resolver)
    evidencia = servicio.verificar_etapas_previas()
    assert evidencia.completas(), evidencia.faltantes

    if cambio == "mismo_esp":
        esp.write_bytes(_ESP_VALIDO)
        assert servicio.verificar_etapas_previas().completas()
        return
    if cambio == "otro_esp":
        esp.write_bytes(_ESP_VALIDO + b"modificado")
    elif cambio == "otro_perfil":
        otro = plugins.parent.with_name("Otro perfil")
        otro.mkdir()
        for archivo in (plugins, modlist):
            (otro / archivo.name).write_bytes(archivo.read_bytes())
        resolver.get_active_profile.return_value = otro.name
        servicio._mo2_profile = otro.name
        monkeypatch.setenv("SYNTHESIS_PROFILE_IDENTIFIER", "Default")
    elif cambio == "otra_entrada":
        plugins.write_bytes(plugins.read_bytes() + b"*OtroMod.esp\n")
    elif cambio == "settings":
        config = json.loads(rutas["settings"].read_bytes())
        config["Profiles"][0]["Groups"][0]["Patchers"][0]["Nickname"] = "OtroPatcher"
        rutas["settings"].write_text(json.dumps(config))
    elif cambio == "split_externo":
        (raiz / "Synthesis_2.esp").write_bytes(_ESP_VALIDO)
        plugins.write_bytes(plugins.read_bytes() + b"*Synthesis_2.esp\n")
    else:
        (recibo,) = raiz.glob("*.json.mohidden")
        if cambio == "sin_recibo":
            recibo.unlink()
        else:
            recibo.write_bytes(b"{")
    evidencia = servicio.verificar_etapas_previas()
    assert evidencia.estados["7"] is not StageReadinessState.COMMITTED_FRESH, evidencia


@pytest.mark.parametrize("activado_antes_de_wrye", [True, False])
async def test_regenerar_un_grupo_conserva_el_perfil_y_el_recibo_del_otro(
    tmp_path, monkeypatch, activado_antes_de_wrye
):
    rutas = _escenario_mo2(tmp_path)
    monkeypatch.setenv("SYNTHESIS_PIPELINE_SETTINGS", str(rutas["settings"]))
    monkeypatch.delenv("SYNTHESIS_PROFILE_IDENTIFIER", raising=False)
    config = json.loads(rutas["settings"].read_bytes())
    grupos = config["Profiles"][0]["Groups"]
    grupos[0]["Name"] = "Alpha"
    beta = json.loads(json.dumps(grupos[0]))
    beta["Name"] = "Beta"
    beta["Patchers"][0].update(ID="id-patcher-b", Nickname="PatcherB")
    grupos.append(beta)
    rutas["settings"].write_text(json.dumps(config), encoding="utf-8")

    raiz, plugins = rutas["output"], rutas["plugins"]
    if not activado_antes_de_wrye:
        _sembrar_etapa6_synthesis(rutas)
    plugins.with_name("modlist.txt").write_bytes(b"+Sky-Claw Synthesis Output\n+CanaryMod\n")
    plugins.write_bytes(plugins.read_bytes() + b"*Alpha.esp\n*Beta.esp\n*Beta_2.esp\n")
    if activado_antes_de_wrye:
        _sembrar_etapa6_synthesis(rutas)
    # El arnés debe conservar el recibo original de Wrye Bash en los dos casos.
    monkeypatch.setattr("tests._recibo_etapa6.sembrar_recibo", lambda **_kw: None)
    salidas = tuple(raiz / nombre for nombre in ("Alpha.esp", "Beta.esp", "Beta_2.esp"))
    for ruta in salidas:
        ruta.write_bytes(_ESP_VALIDO)
        if ruta != salidas[0]:
            # Al apartar Alpha, la vista de MO2 mantiene el grupo Beta.
            (rutas["data_virtual"] / ruta.name).write_bytes(_ESP_VALIDO)
    guardar_recibos_synthesis(
        salidas,
        plugins.parent,
        capturar_perfil(plugins.parent),
        "Default",
        hashlib.sha256(rutas["settings"].read_bytes()).hexdigest(),
        ("Alpha", "Beta"),
    )
    originales = {p.name: p.read_bytes() for p in raiz.iterdir()}
    perfil_original = capturar_perfil(plugins.parent)
    (recibo_alpha,) = [
        nombre
        for nombre, datos in originales.items()
        if nombre.endswith(".json.mohidden") and "alpha.esp" in json.loads(datos)["salidas"]
    ]
    # Cambiar el próximo ID de objeto del subregistro HEDR, manteniendo los mismos masters.
    nuevo = bytearray(_ESP_VALIDO)
    struct.pack_into("<I", nuevo, nuevo.index(b"HEDR") + 6 + 8, 0x801)
    assert nuevo != originales["Alpha.esp"]
    resolver = _resolver(rutas["mo2"])
    resolver.get_skyrim_path.return_value = rutas["game"]
    lods = _servicio(resolver)
    assert lods.verificar_etapas_previas().estados["7"] is StageReadinessState.COMMITTED_FRESH

    async def cli(*_args, **_kw):
        salidas[0].write_bytes(nuevo)
        return _SALIDA_OK, b"", 0

    resultado, _, _ = await _correr(tmp_path, rutas, _BrokerConCli(rutas, cli))
    assert resultado["success"] is True, resultado
    prueba = lods.verificar_etapas_previas()
    assert prueba.estados["7"] is StageReadinessState.COMMITTED_FRESH, prueba.faltantes
    assert capturar_perfil(plugins.parent) == perfil_original
    actuales = {p.name: p.read_bytes() for p in raiz.iterdir()}
    assert actuales.keys() == originales.keys()
    assert {p for p in originales if actuales[p] != originales[p]} == {"Alpha.esp", recibo_alpha}
    assert actuales["Alpha.esp"] == nuevo
    assert json.loads(actuales[recibo_alpha])["salidas"] == {"alpha.esp": hashlib.sha256(nuevo).hexdigest()}
    # Un archivo ajeno con prefijo parecido debe seguir contando como entrada.
    plugins.write_bytes(plugins.read_bytes() + b"*BetaCompat.esp\n")
    assert lods.verificar_etapas_previas().estados["7"] is StageReadinessState.STALE


async def test_si_falla_el_recibo_se_restaura_toda_la_raiz(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog):
    rutas = _escenario_mo2(tmp_path)
    previos = _sembrar_raiz_previa(rutas)

    async def cli(*_args, **_kw):
        (rutas["output"] / "Synthesis.esp").write_bytes(_ESP_VALIDO)
        return _SALIDA_OK, b"", 0

    def fallar(*_args, **_kw):
        raise OSError("sin espacio para el recibo")

    monkeypatch.setattr("sky_claw.local.tools.synthesis_service.guardar_recibos_synthesis", fallar)
    out, journal, _ = await _correr(tmp_path, rutas, _BrokerConCli(rutas, cli))
    assert out["success"] is False
    assert {p.name: p.read_bytes() for p in rutas["output"].iterdir()} == previos
    journal.commit_transaction.assert_not_awaited()
    (registro,) = [r for r in caplog.records if "sin espacio para el recibo" in r.message and r.exc_info]
    assert registro.pipeline_stage == 7 and registro.tx_id == 21


async def test_el_perfil_debe_seguir_intacto_al_terminar_de_publicar_los_recibos(tmp_path, monkeypatch):
    from sky_claw.local.tools import synthesis_recibo

    rutas = _escenario_mo2(tmp_path)
    previos = _sembrar_raiz_previa(rutas)
    guardar = synthesis_recibo._guardar

    async def cli(*_args, **_kw):
        (rutas["output"] / "Synthesis.esp").write_bytes(_ESP_VALIDO)
        return _SALIDA_OK, b"", 0

    def cambio_tardio(destino, datos):
        guardar(destino, datos)
        rutas["plugins"].with_name("modlist.txt").write_bytes(b"+Cambio concurrente\n")

    monkeypatch.setattr(synthesis_recibo, "_guardar", cambio_tardio)
    out, journal, _ = await _correr(tmp_path, rutas, _BrokerConCli(rutas, cli))
    assert out["success"] is False
    assert {p.name: p.read_bytes() for p in rutas["output"].iterdir()} == previos
    journal.commit_transaction.assert_not_awaited()


@pytest.mark.parametrize("nombre", ["modlist.txt", "loadorder.txt"])
async def test_cambio_de_perfil_durante_la_corrida_no_recibe_un_sello_nuevo(tmp_path, nombre):
    rutas = _escenario_mo2(tmp_path)
    previos = _sembrar_raiz_previa(rutas)
    archivo = rutas["plugins"].with_name(nombre)

    async def cli(*_args, **_kw):
        (rutas["output"] / "Synthesis.esp").write_bytes(_ESP_VALIDO)
        archivo.write_bytes(b"+Cambio concurrente\n")
        return _SALIDA_OK, b"", 0

    out, journal, _ = await _correr(tmp_path, rutas, _BrokerConCli(rutas, cli))
    assert out["success"] is False
    assert {p.name: p.read_bytes() for p in rutas["output"].iterdir()} == previos
    assert archivo.read_bytes() == b"+Cambio concurrente\n"
    journal.commit_transaction.assert_not_awaited()
