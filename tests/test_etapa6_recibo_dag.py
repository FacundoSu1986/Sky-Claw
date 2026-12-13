"""Transición durable atómica de testigo a recibo de etapa 6."""

from pathlib import Path
from unittest.mock import patch

import pytest

from sky_claw.local.tools.etapa6_testigos import AlmacenEnMemoria, AlmacenJSON, clave_de_testigo
from sky_claw.local.tools.wrye_bash_asistida import TestigoPrevio


@pytest.fixture(params=["memoria", "json"])
def almacen(request: pytest.FixtureRequest, tmp_path: Path):
    if request.param == "memoria":
        return AlmacenEnMemoria()
    return AlmacenJSON(tmp_path / "testigos.json")


def test_consumo_y_recibo_son_una_transicion_cas(almacen, tmp_path: Path) -> None:
    clave = clave_de_testigo(
        plugins_txt=tmp_path / "plugins.txt", destino_data=tmp_path / "Data" / "Bashed Patch, 0.esp"
    )
    testigo = TestigoPrevio(existia=False, sha256=None)
    anterior = almacen.guardar(clave, testigo, huella_contexto="a" * 64)
    assert not almacen.consumir_y_emitir_recibo(
        clave, testigo=testigo, generacion="f" * 32, huella_contexto="a" * 64, sha256_salida="b" * 64
    )
    assert almacen.leer(clave) == anterior
    assert almacen.leer_recibo(clave) is None
    assert almacen.consumir_y_emitir_recibo(
        clave, testigo=testigo, generacion=anterior.generacion, huella_contexto="a" * 64, sha256_salida="b" * 64
    )
    assert almacen.leer(clave) is None
    recibo = almacen.leer_recibo(clave)
    assert recibo is not None
    assert recibo.huella_contexto == "a" * 64
    assert recibo.sha256_salida == "b" * 64
    with pytest.raises(ValueError):
        almacen.consumir_y_emitir_recibo(
            clave, testigo=testigo, generacion=None, huella_contexto="a" * 64, sha256_salida="b" * 64
        )


def test_fallo_del_reemplazo_preserva_el_testigo_sin_recibo(tmp_path: Path) -> None:
    almacen = AlmacenJSON(tmp_path / "testigos.json")
    clave = clave_de_testigo(
        plugins_txt=tmp_path / "plugins.txt", destino_data=tmp_path / "Data" / "Bashed Patch, 0.esp"
    )
    testigo = TestigoPrevio(existia=False, sha256=None)
    anterior = almacen.guardar(clave, testigo, huella_contexto="a" * 64)
    with patch("sky_claw.local.tools.etapa6_testigos.os.replace", side_effect=OSError("falló")), pytest.raises(OSError):
        almacen.consumir_y_emitir_recibo(
            clave,
            testigo=testigo,
            generacion=anterior.generacion,
            huella_contexto="a" * 64,
            sha256_salida="b" * 64,
        )
    assert almacen.leer(clave) == anterior
    assert almacen.leer_recibo(clave) is None


def test_verificacion_fresca_habilitada_emite_recibo(tmp_path: Path) -> None:
    from sky_claw.local.tools.wrye_bash_asistida import huella_de_contexto
    from sky_claw.local.tools.wrye_bash_service import _verificar_con_almacen

    plugins = tmp_path / "plugins.txt"
    plugins.write_text("*Skyrim.esm\n*Bashed Patch, 0.esp\n", encoding="utf-8")
    patch_path = tmp_path / "Bashed Patch, 0.esp"
    patch_path.write_bytes(b"nuevo parche")
    destino = tmp_path / "Data" / patch_path.name
    almacen = AlmacenJSON(tmp_path / "testigos.json")
    clave = clave_de_testigo(plugins_txt=plugins, destino_data=destino)
    anterior = TestigoPrevio(existia=False, sha256=None)
    almacen.guardar(clave, anterior, huella_contexto=huella_de_contexto(plugins))
    veredicto, _, _ = _verificar_con_almacen(
        artefacto=patch_path, plugins_txt=plugins, destino_data=destino, testigo_previo=None, almacen=almacen
    )
    assert veredicto.frescura_probada
    recibo = almacen.leer_recibo(clave)
    assert recibo is not None
    assert recibo.sha256_salida == veredicto.huella.sha256
    assert almacen.leer(clave) is None
    repetido, _, _ = _verificar_con_almacen(
        artefacto=patch_path, plugins_txt=plugins, destino_data=destino, testigo_previo=None, almacen=almacen
    )
    assert not repetido.frescura_probada
    assert almacen.leer_recibo(clave) == recibo


def test_contexto_de_etapa6_usa_huella_compartida_y_rechaza_ausencia(tmp_path: Path) -> None:
    from sky_claw.local.tools.stage_readiness import huella_perfil
    from sky_claw.local.tools.wrye_bash_asistida import huella_de_contexto

    plugins = tmp_path / "plugins.txt"
    assert huella_de_contexto(plugins) is None
    plugins.write_text("*Skyrim.esm\n", encoding="utf-8")
    assert huella_de_contexto(plugins) == huella_perfil(tmp_path, outputs_plugins=())


def test_cas_concurrente_solo_un_consumidor_gana(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    ruta = tmp_path / "testigos.json"
    almacen = AlmacenJSON(ruta)
    clave = clave_de_testigo(
        plugins_txt=tmp_path / "plugins.txt", destino_data=tmp_path / "Data" / "Bashed Patch, 0.esp"
    )
    testigo = TestigoPrevio(existia=False, sha256=None)
    anterior = almacen.guardar(clave, testigo, huella_contexto="a" * 64)

    def consumir(salida: str) -> bool:
        return AlmacenJSON(ruta).consumir_y_emitir_recibo(
            clave, testigo=testigo, generacion=anterior.generacion, huella_contexto="a" * 64, sha256_salida=salida * 64
        )

    with ThreadPoolExecutor(max_workers=2) as ejecutor:
        resultados = list(ejecutor.map(consumir, ("b", "c")))
    assert sorted(resultados) == [False, True]
    recibo = almacen.leer_recibo(clave)
    assert recibo is not None and recibo.sha256_salida in {"b" * 64, "c" * 64}
    assert almacen.leer(clave) is None


def test_sin_activacion_no_se_emite_recibo(tmp_path: Path) -> None:
    from sky_claw.local.tools.wrye_bash_asistida import huella_de_contexto
    from sky_claw.local.tools.wrye_bash_service import _verificar_con_almacen

    plugins = tmp_path / "plugins.txt"
    plugins.write_text("*Skyrim.esm\nBashed Patch, 0.esp\n", encoding="utf-8")
    parche = tmp_path / "Bashed Patch, 0.esp"
    parche.write_bytes(b"parche nuevo")
    destino = tmp_path / "Data" / parche.name
    almacen = AlmacenJSON(tmp_path / "testigos.json")
    clave = clave_de_testigo(plugins_txt=plugins, destino_data=destino)
    previo = almacen.guardar(
        clave, TestigoPrevio(existia=False, sha256=None), huella_contexto=huella_de_contexto(plugins)
    )
    veredicto, _, _ = _verificar_con_almacen(
        artefacto=parche, plugins_txt=plugins, destino_data=destino, testigo_previo=None, almacen=almacen
    )
    assert not veredicto.frescura_probada
    assert almacen.leer_recibo(clave) is None
    assert almacen.leer(clave) == previo


def test_recibo_conserva_captura_autenticada_para_filtrar_splits(tmp_path: Path) -> None:
    from sky_claw.local.tools.stage_readiness import huella_de_captura, huella_perfil
    from sky_claw.local.tools.wrye_bash_asistida import huella_de_contexto
    from sky_claw.local.tools.wrye_bash_service import _verificar_con_almacen

    plugins = tmp_path / "plugins.txt"
    plugins.write_text("*Skyrim.esm\n*Bashed Patch, 0.esp\n*Synthesis_2.esp\n", encoding="utf-8")
    parche = tmp_path / "Bashed Patch, 0.esp"
    parche.write_bytes(b"parche")
    destino = tmp_path / "Data" / parche.name
    almacen = AlmacenJSON(tmp_path / "testigos.json")
    clave = clave_de_testigo(plugins_txt=plugins, destino_data=destino)
    almacen.guardar(clave, TestigoPrevio(existia=False, sha256=None), huella_contexto=huella_de_contexto(plugins))
    _verificar_con_almacen(
        artefacto=parche, plugins_txt=plugins, destino_data=destino, testigo_previo=None, almacen=almacen
    )
    recibo = almacen.leer_recibo(clave)
    assert recibo is not None and recibo.captura is not None
    assert huella_de_captura(recibo.captura, outputs_plugins=()) == recibo.huella_contexto
    plugins.write_text("*Skyrim.esm\n*Bashed Patch, 0.esp\n*Synthesis.esp\n", encoding="utf-8")
    outputs = ("Synthesis.esp", "Synthesis_2.esp")
    assert huella_perfil(tmp_path, outputs_plugins=outputs) == huella_de_captura(
        recibo.captura, outputs_plugins=outputs
    )


def test_cambio_en_captura_no_consume_testigo_ni_emite_recibo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sky_claw.local.tools import stage_readiness
    from sky_claw.local.tools.wrye_bash_asistida import huella_de_contexto
    from sky_claw.local.tools.wrye_bash_service import _verificar_con_almacen

    plugins = tmp_path / "plugins.txt"
    plugins.write_text("*Skyrim.esm\n*Bashed Patch, 0.esp\n", encoding="utf-8")
    parche = tmp_path / "Bashed Patch, 0.esp"
    parche.write_bytes(b"parche")
    destino = tmp_path / "Data" / parche.name
    almacen = AlmacenJSON(tmp_path / "testigos.json")
    clave = clave_de_testigo(plugins_txt=plugins, destino_data=destino)
    previo = almacen.guardar(
        clave, TestigoPrevio(existia=False, sha256=None), huella_contexto=huella_de_contexto(plugins)
    )
    capturar = stage_readiness.capturar_perfil
    llamadas = 0

    def cambiar_antes_de_capturar(perfil: Path):
        nonlocal llamadas
        llamadas += 1
        if llamadas == 2:
            plugins.write_text("*Otro.esp\n*Bashed Patch, 0.esp\n", encoding="utf-8")
        return capturar(perfil)

    monkeypatch.setattr(stage_readiness, "capturar_perfil", cambiar_antes_de_capturar)
    _verificar_con_almacen(
        artefacto=parche, plugins_txt=plugins, destino_data=destino, testigo_previo=None, almacen=almacen
    )
    assert almacen.leer(clave) == previo
    assert almacen.leer_recibo(clave) is None


def test_consumo_captura_perfil_una_sola_vez_tras_veredicto(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sky_claw.local.tools import stage_readiness, wrye_bash_service
    from sky_claw.local.tools.wrye_bash_asistida import huella_de_contexto

    plugins = tmp_path / "plugins.txt"
    plugins.write_text("*Skyrim.esm\n*Bashed Patch, 0.esp\n", encoding="utf-8")
    parche = tmp_path / "Bashed Patch, 0.esp"
    parche.write_bytes(b"parche")
    destino = tmp_path / "Data" / parche.name
    almacen = AlmacenJSON(tmp_path / "testigos.json")
    clave = clave_de_testigo(plugins_txt=plugins, destino_data=destino)
    almacen.guardar(clave, TestigoPrevio(existia=False, sha256=None), huella_contexto=huella_de_contexto(plugins))
    capturar_real = stage_readiness.capturar_perfil
    veredicto_real = wrye_bash_service.veredicto_etapa_asistida
    despues_de_veredicto = False
    capturas = 0

    def veredicto(**kwargs):
        nonlocal despues_de_veredicto
        resultado = veredicto_real(**kwargs)
        despues_de_veredicto = True
        return resultado

    def capturar(perfil):
        nonlocal capturas
        if despues_de_veredicto:
            capturas += 1
        return capturar_real(perfil)

    monkeypatch.setattr(wrye_bash_service, "veredicto_etapa_asistida", veredicto)
    monkeypatch.setattr(stage_readiness, "capturar_perfil", capturar)
    wrye_bash_service._verificar_con_almacen(
        artefacto=parche, plugins_txt=plugins, destino_data=destino, testigo_previo=None, almacen=almacen
    )
    assert capturas == 1
    assert almacen.leer(clave) is None
    assert almacen.leer_recibo(clave) is not None


def test_veredicto_fresco_pero_inhabilitado_no_consume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace

    from sky_claw.local.tools import wrye_bash_service
    from sky_claw.local.tools.wrye_bash_asistida import EstadoEnPlugins, huella_de_contexto

    plugins = tmp_path / "plugins.txt"
    plugins.write_text("*Skyrim.esm\n*Bashed Patch, 0.esp\n", encoding="utf-8")
    parche = tmp_path / "Bashed Patch, 0.esp"
    parche.write_bytes(b"parche")
    destino = tmp_path / "Data" / parche.name
    almacen = AlmacenJSON(tmp_path / "testigos.json")
    clave = clave_de_testigo(plugins_txt=plugins, destino_data=destino)
    previo = almacen.guardar(
        clave, TestigoPrevio(existia=False, sha256=None), huella_contexto=huella_de_contexto(plugins)
    )
    real = wrye_bash_service.veredicto_etapa_asistida

    def inconsistente(**kwargs):
        return replace(real(**kwargs), frescura_probada=True, estado_plugins=EstadoEnPlugins.DESHABILITADO)

    monkeypatch.setattr(wrye_bash_service, "veredicto_etapa_asistida", inconsistente)
    resultado, _, _ = wrye_bash_service._verificar_con_almacen(
        artefacto=parche, plugins_txt=plugins, destino_data=destino, testigo_previo=None, almacen=almacen
    )
    assert resultado.frescura_probada
    assert almacen.leer(clave) == previo
    assert almacen.leer_recibo(clave) is None


@pytest.mark.skipif(__import__("sys").platform == "win32", reason="fsync del directorio en POSIX")
@pytest.mark.parametrize(("codigo", "debe_fallar"), [(22, False), (5, True)])
def test_fsync_directorio_solo_tolera_errores_no_soportados(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, codigo: int, debe_fallar: bool
) -> None:
    import os
    import stat

    from sky_claw.local.tools.etapa6_testigos import _fsync_directorio_padre

    original = os.fsync

    def fallar_directorio(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(codigo, "fallo simulado")
        original(fd)

    monkeypatch.setattr(os, "fsync", fallar_directorio)
    if debe_fallar:
        with pytest.raises(OSError):
            _fsync_directorio_padre(tmp_path)
    else:
        _fsync_directorio_padre(tmp_path)


def test_leer_recibo_ausente_no_crea_directorio_ni_lock(tmp_path: Path) -> None:
    import json

    ruta = tmp_path / "estado" / "testigos.json"
    clave = clave_de_testigo(
        plugins_txt=tmp_path / "plugins.txt", destino_data=tmp_path / "Data" / "Bashed Patch, 0.esp"
    )
    almacen = AlmacenJSON(ruta)
    assert almacen.leer_recibo(clave) is None
    assert not ruta.parent.exists()
    ruta.parent.mkdir()
    ruta.write_text(json.dumps({}), encoding="utf-8")
    assert almacen.leer_recibo(clave) is None
    assert sorted(p.name for p in ruta.parent.iterdir()) == ["testigos.json"]


def test_cas_perdido_deja_rastro_sin_cambiar_el_veredicto(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    from sky_claw.local.tools.wrye_bash_asistida import huella_de_contexto
    from sky_claw.local.tools.wrye_bash_service import _verificar_con_almacen

    plugins = tmp_path / "plugins.txt"
    plugins.write_text("*Skyrim.esm\n*Bashed Patch, 0.esp\n", encoding="utf-8")
    parche = tmp_path / "Bashed Patch, 0.esp"
    parche.write_bytes(b"parche")
    almacen = AlmacenJSON(tmp_path / "testigos.json")
    destino = tmp_path / "Data" / parche.name
    clave = clave_de_testigo(plugins_txt=plugins, destino_data=destino)
    almacen.guardar(clave, TestigoPrevio(existia=False, sha256=None), huella_contexto=huella_de_contexto(plugins))
    with patch.object(almacen, "consumir_y_emitir_recibo", return_value=False):
        veredicto, _, _ = _verificar_con_almacen(
            artefacto=parche, plugins_txt=plugins, destino_data=destino, testigo_previo=None, almacen=almacen
        )
    assert veredicto.frescura_probada
    assert almacen.leer_recibo(clave) is None
    assert "recibo durable" in caplog.text and "CAS" in caplog.text
