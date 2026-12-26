"""Las consultas extensas de WB no pueden mezclar datos de dos vistas de MO2."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock as puente


def organizador():
    return SimpleNamespace(
        resolvePath=Mock(side_effect=lambda n: "G:/copia/" + n),
        pluginList=Mock(return_value=SimpleNamespace(pluginNames=lambda: ["Uno.esp"], loadOrder=Mock(return_value=0))),
        profileName=Mock(return_value="Bosque Ñ"),
    )


def archivos(n):
    return [f"Datos/texto{i}.txt" for i in range(n)]


@pytest.mark.parametrize("n", [1, 256, 257, 513, 2048])
def test_misma_vista_en_cada_lote(n):
    o = organizador()
    rutas = archivos(n)
    respuesta = puente.capturar_perfil(o, rutas, "Bosque Ñ")
    assert respuesta == {
        "perfil": "Bosque Ñ",
        "orden": {"uno.esp": 0},
        "archivos": {r.lower(): "G:/copia/" + r for r in rutas},
    }
    assert o.resolvePath.call_count == n
    assert o.pluginList.call_count == (n + 255) // 256


def test_limite_original_por_lote_intacto():
    with pytest.raises(ValueError):
        puente.capturar(organizador(), archivos(257))


@pytest.mark.parametrize("defecto", ["perfil", "otro_desde_inicio", "orden", "negativo", "tipo"])
def test_rechaza_cambio_de_lista_o_perfil(defecto):
    o = organizador()
    if defecto == "perfil":
        o.profileName.side_effect = ["Bosque Ñ", "Default"]
    elif defecto == "otro_desde_inicio":
        o.profileName.return_value = "Default"
    else:
        o.pluginList.return_value.loadOrder.side_effect = [0, {"negativo": -1, "orden": 1, "tipo": False}[defecto]]
    with pytest.raises(ValueError):
        puente.capturar_perfil(o, archivos(257), "Bosque Ñ")


@pytest.mark.parametrize(
    "rutas",
    [
        [],
        None,
        archivos(2049),
        archivos(256) + ["DATOS/TEXTO0.TXT"],
        archivos(256) + ["../Otro.esp"],
        archivos(256) + [None],
        [f"{'ñ' * 120}{i}.txt" for i in range(100)],
    ],
    ids=["vacio", "tipo", "exceso", "duplicado_global", "relativo", "invalido", "bytes"],
)
def test_no_consulta_una_parte_si_otra_es_invalida(rutas):
    o = organizador()
    with pytest.raises(ValueError):
        puente.capturar_perfil(o, rutas, "Bosque Ñ")
    o.resolvePath.assert_not_called()
