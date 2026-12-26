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
_CABECERA = "SKSE64 runtime: initialize (version = 2.2.6 01064920 01DC7B1627B5E000, os = 6.2 (9200))"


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
    [
        "Ejemplo (DEADBEEF) HUD",
        "Ejemplo DEADBEEF)",
        "Otra.dll (00000001 Otra 01000000) no",
        "00000001 runtime: initialize",
        "SKSE64 runtime: initialize (version = 2.2.6",
        'Ejemplo "DEADBEEF) SKSE64 runtime: initialize (version = 2.2.6',
        "SKSE64",
    ],
    ids=[
        "parece_una_version",
        "termina_como_una_version",
        "parece_otro_renglon",
        "parece_un_arranque",
        "parece_una_cabecera",
        "parece_que_termina_y_sigue_una_cabecera",
        "parece_una_cabecera_cortada",
    ],
)
def test_el_nombre_que_elige_el_mod_no_cambia_lo_que_dijo_skse(nombre: str) -> None:
    lineas = [
        *_lineas("skse64_1_6_1170")[:1],
        f'loading plugin "{nombre}"',
        f"plugin Raro.dll (00000001 {nombre} 01020010) loaded correctly (handle 1)",
        "",
    ]

    sesion = interpretar_skse_log(lineas)

    assert sesion is not None
    assert sesion.plugins == (PluginDeSkse(3, "Raro.dll", True, "loaded correctly"),)
    assert not sesion.recortado


def test_el_nombre_del_archivo_puede_repetir_la_extension() -> None:
    renglon = "plugin A.dll (1).dll (00000001 A 01020010) loaded correctly (handle 1)"

    sesion = interpretar_skse_log([_CABECERA, renglon, ""])

    assert sesion is not None
    assert sesion.plugins == (PluginDeSkse(2, "A.dll (1).dll", True, "loaded correctly"),)


def test_una_dll_que_no_es_de_skse_figura_con_lo_que_dijo_skse() -> None:
    """Es común en 1.5.97 y no es una falla, así que no se pierde ni se avisa que falte algo."""
    renglon = "plugin D:\\Juegos\\Data\\SKSE\\Plugins\\\\msdia140.dll does not appear to be an SKSE plugin"

    sesion = interpretar_skse_log([_CABECERA, renglon, ""])

    assert sesion is not None
    assert sesion.plugins == (PluginDeSkse(2, "msdia140.dll", False, "does not appear to be an SKSE plugin"),)
    assert not sesion.recortado


#: Lo que SKSE puede decir de una DLL, y si la cargó.
_SOBRE_NUEVA = pytest.mark.parametrize(
    ("renglon", "cargado"),
    [
        ("plugin Nueva.dll (00000001 Nueva 01000000) loaded correctly (handle 5)", True),
        ("plugin Nueva.dll (00000001 Nueva 01000000) disabled, no compatible version 0 (handle 0)", False),
        ("plugin D:\\Juegos\\Data\\SKSE\\Plugins\\Nueva.dll does not appear to be an SKSE plugin", False),
        ("couldn't load plugin D:\\Juegos\\Data\\SKSE\\Plugins\\Nueva.dll (Error 193)", False),
    ],
    ids=["cargo", "rechazada", "no_es_un_plugin", "no_abrio"],
)
#: Lo que hay donde se cortó: nada o, si se fue la luz, los nulos de lo que Windows no llegó a escribir. Lo que venía más adelante sí
#: puede estar.
_DONDE_SE_CORTO = pytest.mark.parametrize(
    "nulos", ["", "\0" * 30, "\0" * 30 + "rrectly (handle 7)"], ids=["nada", "nulos", "nulos_y_mas_texto"]
)
#: Al lado de la que se corta: si el aviso saliera por no nombrar ninguna DLL, no probaría nada.
_SANA = "plugin Sana.dll (00000001 Sana 01000000) loaded correctly (handle 1)"


@_SOBRE_NUEVA
@_DONDE_SE_CORTO
def test_una_dll_que_no_se_entiende_no_desaparece_sin_aviso(renglon: str, cargado: bool, nulos: str) -> None:
    """Se corte donde se corte el renglón: o dice qué pasó con ella, o se avisa que falta. Nunca pasa por rechazada."""
    for n in range(1, len(renglon) + 1):
        sesion = interpretar_skse_log([_CABECERA, renglon[:n] + nulos, _SANA, ""])

        assert sesion is not None
        *leida, sana = [(p.dll, p.cargado) for p in sesion.plugins]
        assert sana == ("Sana.dll", True)
        assert (leida, sesion.recortado) in (([("Nueva.dll", cargado)], False), ([], True)), renglon[:n]


@_SOBRE_NUEVA
@_DONDE_SE_CORTO
def test_lo_que_quedo_a_medio_escribir_no_se_cree(renglon: str, cargado: bool, nulos: str) -> None:
    """El último renglón, sin su salto de línea, podía seguir: ``disabled, no compat`` no es lo que dijo SKSE."""
    for n in range(1, len(renglon) + 1):
        sesion = interpretar_skse_log([_CABECERA, _SANA, renglon[:n] + nulos])

        assert sesion is not None
        assert ([p.dll for p in sesion.plugins], sesion.recortado) == (["Sana.dll"], True), renglon[:n]


@pytest.mark.parametrize("ultimo", ["init complete", "hooked dinput", "dispatch message (0) to plugin listeners"])
def test_que_el_archivo_no_termine_en_un_salto_de_linea_no_alcanza_para_avisar(ultimo: str) -> None:
    """No está confirmado que SKSE lo escriba: si no lo hiciera, un aviso en cada log sano no serviría de nada."""
    sesion = interpretar_skse_log([_CABECERA, _SANA, ultimo])

    assert sesion is not None
    assert ([p.dll for p in sesion.plugins], sesion.recortado) == (["Sana.dll"], False)


@pytest.mark.parametrize("fixture", ["skse64_1_5_97", "skse64_1_6_1170"])
def test_un_log_entero_no_avisa_que_falte_ninguna_dll(fixture: str) -> None:
    sesion = interpretar_skse_log(_lineas(fixture))

    assert sesion is not None
    assert not sesion.recortado


@pytest.mark.parametrize("fixture", ["skse64_1_5_97", "skse64_1_6_1170"])
def test_un_log_cortado_en_cualquier_letra_no_pasa_por_entero(fixture: str) -> None:
    """O están todas las DLL, o se avisa. Se escapa un solo corte: justo después del renglón que dice qué pasó con una."""
    lineas = _lineas(fixture)
    texto = "\n".join(lineas)
    entera = interpretar_skse_log(lineas)
    assert entera is not None

    se_escapan = []
    for n in range(texto.index(",") + 1, len(texto)):
        cortada = interpretar_skse_log(texto[:n].split("\n"))
        assert cortada is not None
        if cortada.plugins != entera.plugins and not cortada.recortado:
            se_escapan.append(texto[:n])

    assert se_escapan == ["\n".join(lineas[: plugin.linea]) + "\n" for plugin in entera.plugins[:-1]]


def test_las_versiones_viejas_traen_la_ruta_entera_y_solo_queda_el_nombre() -> None:
    sesion = interpretar_skse_log(_lineas("skse64_1_5_97"))

    assert sesion is not None
    assert [(p.dll, p.cargado, p.estado) for p in sesion.plugins] == [
        ("EngineFixes.dll", True, "loaded correctly"),
        ("SoloParaAE.dll", False, "reported as incompatible during query"),
        ("jcontainers.dll", False, "couldn't load plugin (Error 193)"),
    ]


def test_los_espacios_alrededor_de_un_renglon_no_cambian_lo_que_dice() -> None:
    sesion = interpretar_skse_log([f"\t{_CABECERA} \r", f"  {_SANA}\t", ""])

    assert sesion is not None
    assert ([(p.dll, p.estado) for p in sesion.plugins], sesion.recortado) == (
        [("Sana.dll", "loaded correctly")],
        False,
    )


def test_reconoce_una_sesion_de_vr() -> None:
    lineas = ["SKSEVR runtime: initialize (version = 2.0.12 010400F1 01DAA2D65B692B14, os = 6.2 (9200))"]

    sesion = interpretar_skse_log(lineas)

    assert sesion is not None
    assert (sesion.vr, sesion.version_del_juego) == (True, "1.4.15.1")


def test_si_hay_varias_corridas_vale_la_ultima() -> None:
    """Sirve tanto si SKSE reescribe el archivo en cada arranque como si le agrega al final: no está confirmado cuál hace."""
    sesion = interpretar_skse_log([*_lineas("skse64_1_5_97"), "plugin Cortada.dl", *_lineas("skse64_1_6_1170")])

    assert sesion is not None
    assert sesion.version_del_juego == "1.6.1170"
    assert "EngineFixes.dll" not in [p.dll for p in sesion.plugins]
    assert not sesion.recortado, "lo que faltó es de la otra corrida"


def test_un_corte_de_luz_en_la_corrida_anterior_no_toca_a_la_ultima() -> None:
    """Letra por letra: aunque quede pegada a lo que se salvó de la otra, la última se entiende y está entera."""
    anterior, ultima = "\n".join(_lineas("skse64_1_5_97")), "\n".join(_lineas("skse64_1_6_1170"))
    sola = interpretar_skse_log(ultima.split("\n"))
    assert sola is not None

    for n in range(len(anterior) + 1):
        sesion = interpretar_skse_log((anterior[:n] + "\0" * 30 + ultima).split("\n"))

        assert sesion is not None, anterior[:n]
        assert (sesion.inicio, sesion.recortado) == (sola.inicio, False), anterior[:n]
        assert [p.dll for p in sesion.plugins] == [p.dll for p in sola.plugins], anterior[:n]


def test_si_nada_separa_dos_corridas_nunca_contesta_con_la_anterior() -> None:
    """Letra por letra y sin nulos en el medio: o se entiende la última, o no hay sesión."""
    anterior, ultima = "\n".join(_lineas("skse64_1_5_97")), "\n".join(_lineas("skse64_1_6_1170"))

    leidas = [interpretar_skse_log((anterior[:n] + ultima).split("\n")) for n in range(len(anterior) + 1)]

    assert {sesion.version_del_juego for sesion in leidas if sesion is not None} == {"1.6.1170"}


@pytest.mark.parametrize(
    "cabecera",
    [
        "SKSE64 runtime: initialize (version = 2.2.6 01064920 0000000000000000, os = 6.2 (9200))",
        "SKSE64 runtime: initialize (version = 2.2.6 01064920)",
        "SKSE64 runtime: initialize (version = 2.2.6 1.6.1170 01DC7B1627B5E000, os = 6.2 (9200))",
        "SKSE64 runtime: initialize (version = 2.2",
        "\ufffd\ufffdSKSE64 runtime: initialize (version = 2.2.6 01064920 01DC7B1627B5E000, os = 6.2 (9200))",
        f'loading plugin "Cort{_CABECERA}',
        f"plugin Cortado.dll (00000001 Cort{_CABECERA}",
        "plugin Cortado.dll (00000001 CortSKSE64 runtime: initialize",
        f"plugin Cortado.dll (00000001 Cortado 01000000) loaded corr{_CABECERA}",
        f'loading plugin "{"x" * 5_000}{_CABECERA}"',
    ],
    ids=[
        "hora_cero",
        "sin_hora",
        "otra_forma",
        "cortada",
        "con_basura_adelante",
        "pegada_a_un_nombre_entre_comillas",
        "pegada_a_un_nombre",
        "pegada_a_un_nombre_y_cortada",
        "pegada_a_un_estado",
        "adentro_de_un_nombre_larguisimo",
    ],
)
def test_si_la_ultima_cabecera_no_es_creible_no_vale_la_anterior(cabecera: str) -> None:
    """Contestar con la corrida anterior sería decir cuándo arrancó otra partida, y mezclar las DLL de las dos."""
    lineas = [*_lineas("skse64_1_5_97"), cabecera, "plugin Nueva.dll (00000001 Nueva 01000000) loaded correctly"]

    assert interpretar_skse_log(lineas) is None


@pytest.mark.parametrize("antes", ["", "\0" * 30], ids=["sola", "despues_de_nulos"])
@_DONDE_SE_CORTO
@pytest.mark.parametrize("cual", ["SKSE64", "SKSEVR"])
def test_se_corte_donde_se_corte_la_ultima_cabecera_no_vale_la_anterior(cual: str, nulos: str, antes: str) -> None:
    """Letra por letra: o se entiende la nueva, o no hay sesión. Contestar con la anterior sería hablar de otra partida."""
    cabecera = _CABECERA.replace("SKSE64", cual)

    leidas = [
        interpretar_skse_log([*_lineas("skse64_1_5_97"), antes + cabecera[:n] + nulos])
        for n in range(1, len(cabecera) + 1)
    ]

    assert {sesion.version_del_juego for sesion in leidas if sesion is not None} == {"1.6.1170"}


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
