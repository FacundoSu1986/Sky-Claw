"""PR-1 de crash_juego: qué dijo SKSE al arrancar el juego.

``skse64.log`` responde dos preguntas que el crash log no puede: **cuándo** arrancó la última partida —para no diagnosticar el crash
de otra— y **qué DLL rechazó** SKSE, que es la causa típica de un cierre en el menú después de una actualización.
"""

from __future__ import annotations

import pathlib
from datetime import UTC, datetime

import pytest

from sky_claw.local.crash_juego.modelos import PluginDeSkse
from sky_claw.local.crash_juego.skse_log import interpretar_skse_log

_FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "crash_juego"


def _lineas(nombre: str) -> list[str]:
    return (_FIXTURES / f"{nombre}.txt").read_text(encoding="utf-8").split("\n")


@pytest.mark.parametrize(
    ("fixture", "version_de_skse", "version_del_juego", "inicio"),
    [
        ("skse64_1_6_1170", "2.2.6", "1.6.1170", datetime(2026, 1, 1, 12, 0, tzinfo=UTC)),
        ("skse64_1_5_97", "2.0.20", "1.5.97", datetime(2024, 12, 28, 19, 0, 30, tzinfo=UTC)),
    ],
)
def test_la_cabecera_dice_que_corrio_y_cuando(
    fixture: str, version_de_skse: str, version_del_juego: str, inicio: datetime
) -> None:
    sesion = interpretar_skse_log(_lineas(fixture))

    assert sesion is not None
    assert (sesion.version_de_skse, sesion.version_del_juego, sesion.vr) == (version_de_skse, version_del_juego, False)
    assert sesion.inicio == inicio


def test_distingue_las_dll_que_cargaron_de_las_que_skse_rechazo() -> None:
    lineas = _lineas("skse64_1_6_1170")

    sesion = interpretar_skse_log(lineas)

    assert sesion is not None
    assert sesion.plugins == (
        PluginDeSkse(8, "msdia140.dll", False, "no version data"),
        PluginDeSkse(10, "MotorViejo.dll", False, "disabled, incompatible with current version of the game"),
        PluginDeSkse(12, "NoAbre.dll", False, "couldn't load plugin 0000007E"),
        PluginDeSkse(14, "EjemploHUD.dll", True, "loaded correctly"),
        PluginDeSkse(16, "CastingBar.dll", False, "disabled, fatal error occurred while loading plugin"),
    )
    assert "EjemploHUD.dll" in lineas[13]


@pytest.mark.parametrize(
    "nombre",
    ["Ejemplo (DEADBEEF) HUD", "00000001 runtime: initialize", "SKSE64 runtime: initialize (version = 2.2.6"],
    ids=["parece_una_version", "parece_un_arranque", "parece_una_cabecera"],
)
def test_el_nombre_que_elige_el_mod_no_cambia_lo_que_dijo_skse(nombre: str) -> None:
    lineas = [
        *_lineas("skse64_1_6_1170")[:1],
        f'loading plugin "{nombre}"',
        f"plugin Raro.dll (00000001 {nombre} 01020010) loaded correctly (handle 1)",
    ]

    sesion = interpretar_skse_log(lineas)

    assert sesion is not None
    assert sesion.plugins == (PluginDeSkse(3, "Raro.dll", True, "loaded correctly"),)


def test_las_versiones_viejas_traen_la_ruta_entera_y_solo_queda_el_nombre() -> None:
    sesion = interpretar_skse_log(_lineas("skse64_1_5_97"))

    assert sesion is not None
    assert [(p.dll, p.cargado, p.estado) for p in sesion.plugins] == [
        ("EngineFixes.dll", True, "loaded correctly"),
        ("SoloParaAE.dll", False, "reported as incompatible during query"),
        ("jcontainers.dll", False, "couldn't load plugin (Error 193)"),
    ]


def test_reconoce_una_sesion_de_vr() -> None:
    lineas = ["SKSEVR runtime: initialize (version = 2.0.12 010400F1 01DAA2D65B692B14, os = 6.2 (9200))"]

    sesion = interpretar_skse_log(lineas)

    assert sesion is not None
    assert (sesion.vr, sesion.version_del_juego) == (True, "1.4.15.1")


def test_si_hay_varias_corridas_vale_la_ultima() -> None:
    """Sirve tanto si SKSE reescribe el archivo en cada arranque como si le agrega al final: no está confirmado cuál hace."""
    sesion = interpretar_skse_log(_lineas("skse64_1_5_97") + _lineas("skse64_1_6_1170"))

    assert sesion is not None
    assert sesion.version_del_juego == "1.6.1170"
    assert "EngineFixes.dll" not in [p.dll for p in sesion.plugins]


@pytest.mark.parametrize(
    "cabecera",
    [
        "SKSE64 runtime: initialize (version = 2.2.6 01064920 0000000000000000, os = 6.2 (9200))",
        "SKSE64 runtime: initialize (version = 2.2.6 01064920)",
        "SKSE64 runtime: initialize (version = 2.2.6 1.6.1170 01DC7B1627B5E000, os = 6.2 (9200))",
        "SKSE64 runtime: initialize (version = 2.2",
        "\0\0\0\0SKSE64 runtime: initialize (version = 2.2.6 01064920 01DC7B1627B5E000, os = 6.2 (9200))",
    ],
    ids=["hora_cero", "sin_hora", "otra_forma", "cortada", "con_basura_adelante"],
)
def test_si_la_ultima_cabecera_no_es_creible_no_vale_la_anterior(cabecera: str) -> None:
    """Contestar con la corrida anterior sería decir cuándo arrancó otra partida, y mezclar las DLL de las dos."""
    lineas = [*_lineas("skse64_1_5_97"), cabecera, "plugin Nueva.dll (00000001 Nueva 01000000) loaded correctly"]

    assert interpretar_skse_log(lineas) is None


@pytest.mark.parametrize(
    "cabecera",
    [
        "cualquier cosa",
        "SKSE64 runtime: initialize (version = 2.2.6 01064920)",
        "SKSE64 runtime: initialize (version = 2.2.6 01064920 FFFFFFFFFFFFFFFF, os = 6.2 (9200))",
        "SKSE64 runtime: initialize (version = 2.2.6 01064920 0000000000000000, os = 6.2 (9200))",
    ],
    ids=["otro_log", "sin_hora", "hora_imposible", "hora_cero"],
)
def test_sin_una_cabecera_creible_no_hay_sesion(cabecera: str) -> None:
    assert interpretar_skse_log([cabecera, "plugin A.dll (00000001 A 01000000) loaded correctly"]) is None
