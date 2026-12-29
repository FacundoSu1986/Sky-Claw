"""La identidad del lote publicado viaja con la transacción de Synthesis."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sky_claw.local.tools.stage_readiness import StageReadinessState
from tests.test_brokered_synthesis import _escenario_mo2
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


async def test_si_falla_el_recibo_se_restaura_toda_la_raiz(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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
