"""PR-1 de crash_juego: qué se saca de cada crash log, y cuándo no alcanza para diagnosticar.

Las fixtures son sintéticas: los mods no existen y la forma sale de logs públicos, citados en el ADR 0021. Dos propiedades
importan más que los campos sueltos: *un log cortado nunca se da por bueno*, se corte donde se corte, y *lo que el parser no conoce
no ensucia lo que sí conoce*.
"""

from __future__ import annotations

import pathlib
from collections.abc import Mapping
from datetime import datetime

import pytest

from sky_claw.local.crash_juego import formatos
from sky_claw.local.crash_juego.formatos import fecha_del_nombre, interpretar_crash, parece_crash_log
from sky_claw.local.crash_juego.modelos import (
    CrashLog,
    DllDeSkse,
    LecturaDeCrash,
    Logger,
    MotivoInconcluso,
    ObjetoDelJuego,
    OrigenDeObjeto,
    PluginDelJuego,
    RutaDeArchivo,
    ScriptNombrado,
    Sistema,
    TextoDeLog,
)

_FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "crash_juego"
_CL_15 = "crash_logger_1_15"
_CL_20 = "crash_logger_1_20"
_TW = "trainwreck_1_4"
_NSF = "net_script_framework_15"
_TODOS = (_CL_15, _CL_20, _TW, _NSF)
_CON_PLUGINS = (_CL_15, _CL_20, _NSF)

#: Lo último que escribe cada logger, y por eso lo que prueba que el log está entero. Uno nuevo tiene que decir qué es en el suyo.
_LO_ULTIMO = {
    Logger.CRASH_LOGGER: "PLUGINS",
    Logger.TRAINWRECK: "DLLS",
    Logger.NET_SCRIPT_FRAMEWORK: "PLUGINS",
}


def _fixture(nombre: str) -> str:
    return (_FIXTURES / f"{nombre}.txt").read_text(encoding="utf-8")


def _leer(contenido: str, nombre: str = "renombrado.log") -> LecturaDeCrash:
    texto = TextoDeLog(
        nombre=nombre, huella="0" * 64, modificado_ns=0, lineas=tuple(contenido.split("\n")), recortado=False
    )
    return interpretar_crash(texto)


def _crash(contenido: str, nombre: str = "renombrado.log") -> CrashLog:
    lectura = _leer(contenido, nombre)
    assert (lectura.motivo, lectura.detalle) == (None, "")
    assert lectura.crash is not None
    return lectura.crash


def _plugins(crash: CrashLog) -> tuple[PluginDelJuego, ...]:
    assert crash.plugins is not None
    return crash.plugins


def _linea_de(contenido: str, fragmento: str) -> int:
    return next(n for n, linea in enumerate(contenido.split("\n"), start=1) if fragmento in linea)


def en_la_pila(fixture: str, *valores: str) -> Mapping[str, str]:
    """El cambio que pone *valores* al principio de la pila de esa fixture, escritos como los escribe su logger."""
    empieza, renglon = {
        _NSF: ("\nStack\n{\n", "  [SP+{:X}]     0x1E5A0900000        {}\n"),
        _TW: ("\nSTACK:\n", "    [RSP+{:<4X}] 0x1E5A0900000      {}\n"),
    }.get(fixture, ("\nSTACK:\n", "\t[RSP+{:<4X}] 0x1E5A0900000      {}\n"))
    return {empieza: empieza + "".join(renglon.format(n * 8, valor) for n, valor in enumerate(valores))}


def _con(fixture: str, *valores: str) -> str:
    contenido = _fixture(fixture)
    [(viejo, nuevo)] = en_la_pila(fixture, *valores).items()
    assert contenido.count(viejo) == 1
    return contenido.replace(viejo, nuevo)


# --- Reconocer el formato --------------------------------------------------------------------------------------------


def test_cada_formato_dice_que_prueba_que_el_log_esta_entero() -> None:
    """Enumera los formatos: uno sin su prueba, o sin una fixture que lo haga pasar por los tests de cortes, rompe acá."""
    assert {formato.logger: formato.lo_ultimo.name for formato in formatos._FORMATOS} == _LO_ULTIMO
    assert set(_LO_ULTIMO) == set(Logger)
    assert {_crash(_fixture(fixture)).logger for fixture in _TODOS} == set(Logger)
    assert {ruta.stem for ruta in _FIXTURES.glob("*.txt") if not ruta.stem.startswith("skse64")} == set(_TODOS)


@pytest.mark.parametrize("fixture", _TODOS)
def test_solo_trainwreck_no_dice_que_plugins_habia(fixture: str) -> None:
    """``None`` es «este log no lo dice»; vacío, «el juego no había cargado ninguno»."""
    crash = _crash(_fixture(fixture))

    assert (crash.plugins is None) is (crash.logger is Logger.TRAINWRECK) is (fixture not in _CON_PLUGINS)


@pytest.mark.parametrize(
    ("fixture", "logger", "version_del_logger", "version_del_juego"),
    [
        (_CL_15, Logger.CRASH_LOGGER, "1.15.0", "1.6.1170"),
        (_CL_20, Logger.CRASH_LOGGER, "1.20.1", "1.6.1170"),
        (_TW, Logger.TRAINWRECK, "1.4.0", "1.6.1170"),
        (_NSF, Logger.NET_SCRIPT_FRAMEWORK, "15", "1.5.97"),
    ],
)
def test_reconoce_el_formato_por_la_cabecera_y_no_por_el_nombre(
    fixture: str, logger: Logger, version_del_logger: str, version_del_juego: str
) -> None:
    crash = _crash(_fixture(fixture), nombre="Crash_2020_1_1_1-1-1.txt")

    assert (crash.logger, crash.version_del_logger, crash.version_del_juego) == (
        logger,
        version_del_logger,
        version_del_juego,
    )


@pytest.mark.parametrize(
    "contenido",
    [
        "Starfield v1.14.74\ntrainwreck v1.4.0\n\n" + _fixture(_TW).split("\n", 3)[3],
        "Skyrim VR v1.4.15\n" + _fixture(_CL_15).split("\n", 1)[1],
        "Skyrim SSE v1.6.1170\n\n" + _fixture(_CL_15).split("\n", 3)[3],
        _fixture(_NSF).replace("GameLibrary: SkyrimSE", "GameLibrary: Fallout4"),
        "Crash Log SE, version 2\nUnhandled exception at 0x7FF639724A96\n",
        "[12:00:00] po3_Tweaks cargado\n",
    ],
    ids=["starfield", "vr", "sin_logger", "nsf_de_otro_juego", "crash_log_se", "log_de_un_mod"],
)
def test_lo_que_no_es_de_skyrim_se_con_un_logger_conocido_no_se_interpreta(contenido: str) -> None:
    lectura = _leer(contenido)

    assert (lectura.crash, lectura.motivo) == (None, MotivoInconcluso.FORMATO_DESCONOCIDO)
    assert not parece_crash_log(contenido.split("\n"))


def test_un_volcado_de_hilos_no_es_un_crash() -> None:
    """Crash Logger también guarda uno a pedido, con la misma cabecera y sin que el juego se haya caído."""
    contenido = _fixture(_CL_15)
    lineas = [linea for linea in contenido.split("\n") if not linea.startswith("Unhandled exception")]

    lectura = _leer("\n".join(lineas))

    assert (lectura.crash, lectura.motivo) == (None, MotivoInconcluso.FORMATO_DESCONOCIDO)
    assert not parece_crash_log(lineas)


@pytest.mark.parametrize("fixture", _TODOS)
def test_alcanza_con_las_primeras_lineas_para_reconocerlo(fixture: str) -> None:
    assert parece_crash_log(_fixture(fixture).split("\n")[:20])


# --- Qué falló -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fixture", "nombre", "direccion", "ubicacion"),
    [
        (_CL_15, "EXCEPTION_ACCESS_VIOLATION", 0x7FFA12345678, "EjemploHUD.dll+45678"),
        (_CL_20, "EXCEPTION_ACCESS_VIOLATION", 0x7FF6040BE253, "SkyrimSE.exe+51E253"),
        (_TW, "EXCEPTION_ACCESS_VIOLATION", 0x7FF7674B1F22, "SkyrimSE.exe+CE9843"),
        (_NSF, None, 0x7FF6CC1CDDDA, "SkyrimSE.exe+D6DDDA"),
    ],
)
def test_dice_que_fallo_y_donde(fixture: str, nombre: str | None, direccion: int, ubicacion: str) -> None:
    contenido = _fixture(fixture)

    excepcion = _crash(contenido).excepcion

    assert (excepcion.nombre, excepcion.direccion, excepcion.ubicacion) == (nombre, direccion, ubicacion)
    assert excepcion.linea == _linea_de(contenido, "Unhandled")


@pytest.mark.parametrize(
    ("linea", "ubicacion"),
    [
        (
            'Unhandled exception "E06D7363" at 0x7FFB1234 Un Mod+Add v2.dll+00AB\tmov rax, [rcx+0x10]',
            "Un Mod+Add v2.dll+AB",
        ),
        ('Unhandled exception "EXCEPTION_BREAKPOINT" at 0x1E5A063C0E0 lea rax, rcx+10', None),
        ("Unhandled exception at 0x7FFB1234 EjemploHUD.dll+0045678", "EjemploHUD.dll+45678"),
    ],
    ids=["dll_con_espacios_y_mas", "fuera_de_todo_modulo", "sin_nombre"],
)
def test_la_linea_de_la_excepcion_puede_traer_menos_o_mas_datos(linea: str, ubicacion: str | None) -> None:
    contenido = _fixture(_CL_15)
    original = next(li for li in contenido.split("\n") if li.startswith("Unhandled"))

    assert _crash(contenido.replace(original, linea)).excepcion.ubicacion == ubicacion


def test_la_pila_probable_se_queda_con_los_diez_primeros_marcos() -> None:
    contenido = _fixture(_CL_15)

    crash = _crash(contenido)

    assert len(crash.pila) == 10
    assert (crash.pila[0].modulo, crash.pila[0].offset) == ("EjemploHUD.dll", 0x45678)
    assert (crash.pila[1].modulo, crash.pila[1].offset) == ("SkyrimSE.exe", 0x5E1F22)
    assert crash.pila[1].detalle == "-> 36553+0x12 test al, al"
    assert crash.pila[1].linea == _linea_de(contenido, "[ 1] 0x7FF7674B1F22")
    assert not crash.recortado, "la pila siempre se corta: no es evidencia perdida"


@pytest.mark.parametrize(
    ("fixture", "modulos", "detalle"),
    [
        (_CL_20, ["SkyrimSE.exe", "OtroMod.dll"], "-> 32101+0x13 cmp qword ptr [rcx+0x10], 0x00"),
        (_TW, ["SkyrimSE.exe", "EjemploIconos.dll", *["SkyrimSE.exe"] * 8], ""),
        (
            _NSF,
            ["SkyrimSE.exe", "SkyrimSE.exe", "KERNEL32.DLL"],
            "BSLightingShaderMaterialBase::LoadTextures_D6DDA0+3A",
        ),
    ],
)
def test_lee_la_pila_de_cada_logger(fixture: str, modulos: list[str], detalle: str) -> None:
    pila = _crash(_fixture(fixture)).pila

    assert [marco.modulo for marco in pila] == modulos
    assert pila[0].detalle == detalle


def test_un_simbolo_larguisimo_no_llena_el_diagnostico() -> None:
    contenido = _fixture(_CL_15).replace("-> 36553+0x12\ttest al, al", "std::map<" * 100)

    assert len(_crash(contenido).pila[1].detalle) == 160


# --- Objetos del juego -----------------------------------------------------------------------------------------------


def test_junta_cada_objeto_con_su_dueno_y_cuenta_las_repeticiones() -> None:
    """Un nodo suelto no dice nada; lo que ubica al mod es la referencia de la que cuelga."""
    contenido = _fixture(_CL_15)

    assert _crash(contenido).objetos == (
        ObjetoDelJuego(
            linea=_linea_de(contenido, "(BSFadeNode*)"),
            origen=OrigenDeObjeto.REGISTRO,
            tipo="BSFadeNode",
            nombre="skeleton.nif",
            form_id=0x0600ABCD,
            tipo_de_form="Character",
            plugins=("Skyrim.esm", "EjemploNPC.esp"),
            repeticiones=1,
        ),
        ObjetoDelJuego(
            linea=_linea_de(contenido, "[RSP+18  ]"),
            origen=OrigenDeObjeto.PILA,
            tipo="BSLightingShaderProperty",
            nombre=None,
            form_id=None,
            tipo_de_form=None,
            plugins=(),
            repeticiones=2,
        ),
        ObjetoDelJuego(
            linea=_linea_de(contenido, "(TESObjectREFR*)"),
            origen=OrigenDeObjeto.PILA,
            tipo="TESObjectREFR",
            nombre=None,
            form_id=0x0005118F,
            tipo_de_form="Activator",
            plugins=(),
            repeticiones=1,
        ),
    )


def test_los_objetos_relevantes_se_completan_con_lo_que_dicen_los_registros() -> None:
    contenido = _fixture(_CL_20)

    objetos = _crash(contenido).objetos

    assert [(o.tipo, o.form_id, o.origen, o.repeticiones) for o in objetos] == [
        ("TESObjectREFR", 0x00107D6F, OrigenDeObjeto.RELEVANTE, 2),
        ("PlayerCharacter", 0x00000014, OrigenDeObjeto.RELEVANTE, 2),
        ("TESObjectSTAT", 0xFE000812, OrigenDeObjeto.RELEVANTE, 1),
        ("BSResource::`anonymous namespace'::LooseFileStream", None, OrigenDeObjeto.RELEVANTE, 1),
        ("TESObjectCELL", 0xFF000EDA, OrigenDeObjeto.RELEVANTE, 2),
        # El registro no dice de qué personaje es: el FormID que trae es el del objeto de abajo.
        ("PlayerCharacter", None, OrigenDeObjeto.REGISTRO, 1),
    ]
    assert objetos[0].plugins == ("Ejemplo - Frescos ESL patch.esp",)
    assert objetos[0].tipo_de_form == "Reference"
    assert (objetos[1].nombre, objetos[1].plugins) == ("Prisionera", ("Skyrim.esm",))
    assert objetos[2].plugins == ("Ejemplo - Frescos ESL patch.esp",)


def test_al_sumar_apariciones_queda_la_cadena_de_plugins_mas_larga() -> None:
    """La lista corta nombra un solo plugin. Si es el que creó el objeto, quedarse con ese taparía al mod que lo pisa."""
    contenido = _fixture(_CL_20).replace("[0x00000014]", "[0x00000014] (Skyrim.esm)")
    contenido = contenido.replace(
        '\t\t\tFile: "Skyrim.esm"\n', '\t\t\tFile: "Skyrim.esm"\n\t\t\tModified by: Skyrim.esm -> EjemploNPC.esp\n'
    )
    con_otra_mas_corta = contenido.replace(
        "\nSTACK:\n",
        '\nSTACK:\n\t[RSP+0   ] 0x1E5A0C00000 (PlayerCharacter*)\n\t\tFile: "Skyrim.esm"\n\t\tFormID: 0x00000014\n',
    )

    for caso, repeticiones in ((contenido, 2), (con_otra_mas_corta, 3)):
        jugador = _crash(caso).objetos[1]
        assert (jugador.plugins, jugador.repeticiones) == (("Skyrim.esm", "EjemploNPC.esp"), repeticiones)


def test_net_script_framework_nombra_primero_al_ganador_y_se_da_vuelta() -> None:
    """``A <- B`` en .NET Script Framework y ``B -> A`` en Crash Logger dicen lo mismo: el orden queda uno solo."""
    objetos = _crash(_fixture(_NSF)).objetos

    assert [(o.tipo, o.nombre, o.form_id, o.plugins, o.repeticiones) for o in objetos] == [
        ("PlayerCharacter", None, 0x00000014, (), 3),
        ("TESNPC", "Prisionera", 0x00000007, ("Skyrim.esm", "EjemploNPC.esp"), 2),
        ("TESObjectSTAT", None, 0xFE001F3E, ("EjemploParche.esp",), 1),
        ("BSFadeNode", "skeleton.nif", None, (), 1),
    ]


def test_en_net_script_framework_cada_objeto_tambien_queda_con_lo_suyo() -> None:
    """Un nombre con paréntesis no abre ni cierra nada, y un dato que no conozco tampoco cambia de quién es lo que sigue."""
    contenido = _fixture(_NSF).replace(
        "TESObjectSTAT(FormId: FE001F3E, File: `EjemploParche.esp`)",
        "TESObjectREFR(FormId: 0300AAAA, BaseForm: BGSMovableStatic(Name: `Barril (roto), Base: X(`, "
        "Otro: (FormId: 0300BBBB, 2), FormId: FE001F3E), "
        "File: `EjemploParche.esp`)",
    )

    assert [(o.tipo, o.nombre, o.form_id, o.plugins) for o in _crash(contenido).objetos[2:5]] == [
        ("TESObjectREFR", None, 0x0300AAAA, ("EjemploParche.esp",)),
        ("BGSMovableStatic", "Barril (roto), Base: X(", 0xFE001F3E, ()),
        ("TESForm", None, 0x0300BBBB, ()),
    ]


@pytest.mark.parametrize("resto", ["))", ", File: 12)", ""])
def test_un_renglon_roto_de_net_script_framework_se_lee_hasta_donde_se_entiende(resto: str) -> None:
    contenido = _fixture(_NSF).replace("FormId: FE001F3E, File: `EjemploParche.esp`)", f"FormId: FE001F3E{resto}")

    assert [(o.form_id, o.plugins) for o in _crash(contenido).objetos if o.tipo == "TESObjectSTAT"] == [
        (0xFE001F3E, ())
    ]


_EL_DE_LA_FIXTURE = "TESObjectSTAT(FormId: FE001F3E, File: `EjemploParche.esp`)"


@pytest.mark.parametrize(
    ("renglon", "objetos"),
    [
        (
            "Character(BaseForm: TESNPC(FormId: 0300AAAA, File: `Base.esp`))",
            [("Character", None, ()), ("TESNPC", 0x0300AAAA, ("Base.esp",))],
        ),
        (
            "NiNode(Name: `casco`, De: Character(BaseForm: TESNPC(FormId: 0300AAAA, File: `Base.esp`)))",
            [("NiNode", None, ()), ("TESNPC", 0x0300AAAA, ("Base.esp",))],
        ),
        (
            "NiNode(De: Character(Malla: NiNode(De: TESNPC(FormId: 0300AAAA, File: `Base.esp`))))",
            [("NiNode", None, ()), ("TESNPC", 0x0300AAAA, ("Base.esp",))],
        ),
        (
            "NiNode(Name: `casco`, Padre: NiNode(De: Character(FormId: 0300AAAA, File: `Base.esp`)))",
            [("NiNode", 0x0300AAAA, ("Base.esp",))],
        ),
    ],
    ids=[
        "un_personaje",
        "una_malla_de_un_personaje_sin_id",
        "una_malla_que_pasa_por_un_personaje",
        "una_malla_con_duenio",
    ],
)
def test_en_net_script_framework_solo_una_malla_toma_los_datos_de_su_duenio(
    renglon: str, objetos: list[tuple[str, int | None, tuple[str, ...]]]
) -> None:
    """Lo que cuelga de un personaje es su base: con el ID de ella, se culparía al mod equivocado."""
    contenido = _fixture(_NSF).replace(_EL_DE_LA_FIXTURE, renglon)

    leidos = [(o.tipo, o.form_id, o.plugins) for o in _crash(contenido).objetos]

    assert leidos[2:-1] == objetos


@pytest.mark.parametrize(
    ("renglon", "form_id", "recortado"),
    [
        ("TESObjectSTAT(Name: `literal FormId: 0300ABCD)", None, True),
        ("TESObjectSTAT(FormId: 0300AAAA, Name: `literal FormId: 0300ABCD)", 0x0300AAAA, True),
        ("TESObjectSTAT(Name: ``, FormId: 0300AAAA)", 0x0300AAAA, False),
        (f"TESObjectSTAT(Name: `{'x' * 5000} FormId: 0300ABCD`)", None, True),
        ("TESObjectSTAT(`texto) FormId: 0300ABCD`, FormId: 0300AAAA)", 0x0300AAAA, False),
    ],
    ids=["sin_nada_antes", "con_un_dato_antes", "nombre_vacio", "larguisimo", "sin_clave"],
)
def test_de_un_texto_sin_cerrar_no_se_saca_ningun_dato(renglon: str, form_id: int | None, recortado: bool) -> None:
    crash = _crash(_fixture(_NSF).replace(_EL_DE_LA_FIXTURE, renglon))

    assert [(o.nombre, o.form_id) for o in crash.objetos if o.tipo == "TESObjectSTAT"] == [(None, form_id)]
    assert crash.recortado is recortado


def test_la_propiedad_mas_cercana_al_objeto_le_gana_a_la_de_un_objeto_anidado() -> None:
    contenido = _fixture(_CL_15).replace(
        '\t\tName: "skeleton.nif"\n',
        '\t\tChecking Parent: 0x1E5A0700000\n\t\t\tName: "el padre"\n\t\tName: "skeleton.nif"\n\t\tName: "repetido"\n',
    )

    assert _crash(contenido).objetos[0].nombre == "skeleton.nif"


_BASE_DE_OTRO_MOD = (
    '\t\tObject Reference:\n\t\t\tFile: "Skyrim.esm"\n\t\t\tModified by: Skyrim.esm -> Otro.esp\n'
    "\t\t\tFormID: 0x000123AB\n\t\t\tFormType: Static (34)\n"
)


@pytest.mark.parametrize(
    ("archivo", "plugins"),
    [('\t\tFile: "Referencia.esp"\n', ("Referencia.esp",)), ('\t\tFile: ""\n', ()), ("", ())],
    ids=["con_archivo", "archivo_vacio", "sin_archivo"],
)
def test_un_objeto_no_se_queda_con_los_plugins_del_que_cuelga_de_el(archivo: str, plugins: tuple[str, ...]) -> None:
    """Mezclarlos culparía a un mod por el objeto de otro. El de abajo no se pierde: figura aparte, con lo suyo."""
    contenido = _fixture(_CL_15).replace("\t\tObject Reference: None\n", archivo + _BASE_DE_OTRO_MOD)

    assert [(o.tipo, o.form_id, o.tipo_de_form, o.plugins) for o in _crash(contenido).objetos[2:]] == [
        ("TESObjectREFR", 0x0005118F, "Activator", plugins),
        ("TESForm", 0x000123AB, "Static", ("Skyrim.esm", "Otro.esp")),
    ]


def test_dos_objetos_sin_form_id_no_son_el_mismo_por_no_tenerlo() -> None:
    contenido = _con_en_la_pila(
        '(Character*)\n\t\tFile: "Uno.esp"\n\t\tObject Reference:\n\t\t\tModified by: Skyrim.esm -> Dos.esp'
    )

    assert [(o.tipo, o.plugins) for o in _crash(contenido).objetos[3:]] == [
        ("Character", ("Uno.esp",)),
        ("TESForm", ("Skyrim.esm", "Dos.esp")),
    ]


def test_una_malla_toma_un_solo_duenio_aunque_abajo_haya_dos() -> None:
    contenido = _fixture(_CL_15).replace(
        "\t\t\t\tModified by: Skyrim.esm -> EjemploNPC.esp\n",
        "",
    )
    contenido = contenido.replace(
        "\t\t\t\tFormType: Character (62)\n",
        "\t\t\t\tFormType: Character (62)\n\t\tChecking Parent: 0x1E5A0700008\n"
        + _BASE_DE_OTRO_MOD.replace("\t\tO", "\t\t\tO").replace("\t\t\tF", "\t\t\t\tF").replace("\t\t\tM", "\t\t\t\tM"),
    )

    assert [(o.tipo, o.nombre, o.form_id, o.plugins) for o in _crash(contenido).objetos[:2]] == [
        ("BSFadeNode", "skeleton.nif", 0x0600ABCD, ("EjemploNPC.esp",)),
        ("TESForm", None, 0x000123AB, ("Skyrim.esm", "Otro.esp")),
    ]


def _con_el_duenio_mas_lejos_primero(fixture: str) -> str:
    if fixture == _NSF:
        return _fixture(_NSF).replace(
            "TESObjectSTAT(FormId: FE001F3E, File: `EjemploParche.esp`)",
            "NiNode(Name: `casco`, Padre: NiNode(De: TESObjectREFR(FormId: 01000001)), De: TESObjectREFR(FormId: 01000002))",
        )
    return _con_en_la_pila(
        "(NiNode*)\n\t\tChecking Parent: 0x1\n\t\t\tChecking User Data: 0x2\n\t\t\t\tFormID: 0x01000001"
        '\n\t\tName: "casco"\n\t\tChecking User Data: 0x3\n\t\t\tFormID: 0x01000002'
    )


@pytest.mark.parametrize("fixture", [_CL_15, _NSF])
def test_el_duenio_de_una_malla_es_el_que_tiene_mas_cerca(fixture: str) -> None:
    crash = _crash(_con_el_duenio_mas_lejos_primero(fixture))

    assert [o.form_id for o in crash.objetos if (o.tipo, o.nombre) == ("NiNode", "casco")] == [0x01000002]
    assert 0x01000001 in [o.form_id for o in crash.objetos]


def test_en_crash_logger_un_personaje_tampoco_toma_los_datos_de_su_objeto_base() -> None:
    contenido = _con_en_la_pila('(Character*)\n\t\tObject Reference:\n\t\t\tFile: "Base.esp"\n\t\t\tFormID: 0x02000007')

    assert [(o.tipo, o.form_id, o.plugins) for o in _crash(contenido).objetos[3:]] == [
        ("Character", None, ()),
        ("TESForm", 0x02000007, ("Base.esp",)),
    ]


def test_un_form_id_es_de_un_solo_objeto_lo_llame_como_lo_llame_el_log() -> None:
    """Debajo de otro objeto, Crash Logger no dice la clase. Si en otra parte la dice, es la que queda."""
    contenido = _con_en_la_pila(
        "(TESObjectREFR*)\n\t\tFormID: 0x01000001\n\t\tObject Reference:\n\t\t\tFormID: 0x02000002",
        '(TESNPC*)\n\t\tFormID: 0x02000002\n\t\tFile: "Uno.esp"',
    )

    assert [(o.tipo, o.form_id, o.plugins, o.repeticiones) for o in _crash(contenido).objetos[3:]] == [
        ("TESObjectREFR", 0x01000001, (), 1),
        ("TESNPC", 0x02000002, ("Uno.esp",), 2),
    ]


@pytest.mark.parametrize("clase", ["NiNode", "BSFadeNode", "bhkRigidBody", "hkpRigidBody"])
def test_lo_que_no_tiene_form_id_propio_lleva_el_de_su_duenio(clase: str) -> None:
    contenido = _con_en_la_pila(f"({clase}*)\n\t\tChecking User Data: 0x1\n\t\t\tFormID: 0x01000001")

    assert [(o.tipo, o.form_id) for o in _crash(contenido).objetos[3:]] == [(clase, 0x01000001)]


def test_una_malla_y_su_duenio_son_dos_objetos() -> None:
    contenido = _con_en_la_pila(
        "(NiNode*)\n\t\tChecking User Data: 0x1\n\t\t\tFormID: 0x01000001",
        '(Character*)\n\t\tFormID: 0x01000001\n\t\tChecking 3D: 0x2\n\t\t\tName: "un nodo"',
        "(BSFadeNode*)\n\t\tChecking User Data: 0x1\n\t\t\tFormID: 0x01000001",
    )

    assert [(o.tipo, o.form_id) for o in _crash(contenido).objetos[3:]] == [
        ("NiNode", 0x01000001),
        ("Character", 0x01000001),
        ("BSFadeNode", 0x01000001),
    ]


def test_la_primera_linea_de_un_objeto_puede_tener_mas_sangria_que_las_demas() -> None:
    contenido = _con_en_la_pila('(Character*)\n\t\t\tFlags: 0x0\n\t\tFormID: 0x01000001\n\t\tFile: "Uno.esp"')

    assert [(o.tipo, o.form_id, o.plugins) for o in _crash(contenido).objetos[3:]] == [
        ("Character", 0x01000001, ("Uno.esp",))
    ]


@pytest.mark.parametrize(
    "renglones",
    [
        "\t\t\tFlags: 0x0\n\t\tFormID: 0x01000001\n\t\tObject Reference:\n{base}",
        "\t\t\tObject Reference:\n{base}\n\t\tFormID: 0x01000001",
    ],
    ids=["un_dato", "un_titulo"],
)
def test_con_la_primera_linea_corrida_lo_de_abajo_sigue_siendo_de_otro(renglones: str) -> None:
    """El objeto está en la menor sangría, venga donde venga esa línea: lo que tiene más es de otro."""
    renglones = renglones.format(base='\t\t\tFile: "Dos.esp"\n\t\t\tFormID: 0x02000002')

    assert [
        (o.tipo, o.form_id, o.plugins) for o in _crash(_con_en_la_pila(f"(Character*)\n{renglones}")).objetos[3:]
    ] == [
        ("Character", 0x01000001, ()),
        ("TESForm", 0x02000002, ("Dos.esp",)),
    ]


def test_un_objeto_descripto_dos_veces_es_uno_solo() -> None:
    """``Object Reference`` puede repetir al mismo objeto de la línea de arriba: ahí sí se completan."""
    contenido = _fixture(_CL_20).replace("(PlayerCharacter*)\n", "(PlayerCharacter*) [0x00000014]\n")

    jugador = [o for o in _crash(contenido).objetos if o.form_id == 0x00000014]

    assert [(o.tipo, o.nombre, o.plugins, o.repeticiones) for o in jugador] == [
        ("PlayerCharacter", "Prisionera", ("Skyrim.esm",), 2)
    ]


def test_un_texto_al_lado_del_objeto_no_tapa_el_plugin_que_viene_abajo() -> None:
    contenido = _fixture(_CL_15).replace("(BSFadeNode*)\n", '(BSFadeNode*) "un texto cualquiera"\n')

    assert _crash(contenido).objetos[0].plugins == ("Skyrim.esm", "EjemploNPC.esp")
    sin_cadena = contenido.replace("\t\t\t\tModified by: Skyrim.esm -> EjemploNPC.esp\n", "")
    assert _crash(sin_cadena).objetos[0].plugins == ("EjemploNPC.esp",)


@pytest.mark.parametrize("plugin", ["EnMayusculas.ESP", "ccejemplo001-pesca.esl"])
def test_el_que_pisa_un_objeto_puede_ser_cualquier_tipo_de_plugin(plugin: str) -> None:
    contenido = _fixture(_CL_15).replace("Skyrim.esm -> EjemploNPC.esp", f"Skyrim.esm -> {plugin}")

    assert _crash(contenido).objetos[0].plugins == ("Skyrim.esm", plugin)


def _con_en_la_pila(*entradas: str) -> str:
    """La fixture de Crash Logger con estos objetos agregados al final de la pila."""
    return _fixture(_CL_15).replace(
        "\nMODULES:", "".join(f"\t[RSP+{300 + i} ] 0x1E5A0D00000 {e}\n" for i, e in enumerate(entradas)) + "\nMODULES:"
    )


@pytest.mark.parametrize("duenio", [None, 0x00000014])
def test_dos_nodos_del_mismo_tipo_y_distinto_nombre_no_se_mezclan(duenio: int | None) -> None:
    """Aunque cuelguen del mismo personaje: la que está dañada puede ser la segunda."""
    de_quien = "" if duenio is None else f"\n\t\tChecking User Data: 0x1\n\t\t\tFormID: 0x{duenio:08X}"
    contenido = _con_en_la_pila(
        f'(NiNode*)\n\t\tName: "uno"{de_quien}',
        f'(NiNode*)\n\t\tName: "dos: el regreso"{de_quien}',
        f'(NiNode*)\n\t\tName: "uno"{de_quien}',
    )

    assert [(o.nombre, o.form_id, o.repeticiones) for o in _crash(contenido).objetos if o.tipo == "NiNode"] == [
        ("uno", duenio, 2),
        ("dos: el regreso", duenio, 1),
    ]


@pytest.mark.parametrize("propiedad", ["Name", "FormType"])
def test_dos_nombres_largos_que_difieren_al_final_son_dos_objetos(propiedad: str) -> None:
    """Se acortan para mostrarlos, no para compararlos."""
    largo = "x" * 200
    contenido = _con_en_la_pila(*(f'(TESForm*)\n\t\t{propiedad}: "{largo}{fin}"' for fin in ("a", "b", "a")))

    objetos = [o for o in _crash(contenido).objetos if o.tipo == "TESForm"]

    assert [(o.nombre or o.tipo_de_form, o.repeticiones) for o in objetos] == [(largo, 2), (largo, 1)]


def test_sin_form_id_solo_es_el_mismo_objeto_si_el_log_dice_lo_mismo() -> None:
    """Sumarlos por la clase armaría uno que no existe, con el tipo de uno y el plugin de otro."""
    contenido = _con_en_la_pila(
        "(TESForm*)\n\t\tFormType: Static (34)",
        "(TESForm*)\n\t\tFormType: Tree (38)",
        '(TESForm*)\n\t\tFile: "Uno.esp"',
        '(TESForm*)\n\t\tFile: "Uno.esp"',
        '(TESForm*)\n\t\tFile: "Dos.esp"',
    )

    assert [(o.tipo_de_form, o.plugins, o.repeticiones) for o in _crash(contenido).objetos if o.tipo == "TESForm"] == [
        ("Static", (), 1),
        ("Tree", (), 1),
        (None, ("Uno.esp",), 2),
        (None, ("Dos.esp",), 1),
    ]


def test_un_form_id_nulo_no_es_un_objeto_del_plugin_cero() -> None:
    """``00000000`` se leería como «el objeto 0 de Skyrim.esm»."""
    contenido = _fixture(_CL_15).replace("FormID: 0x0005118F", "FormID: 0x00000000")

    assert _crash(contenido).objetos[2].form_id is None


# --- Rutas de archivos -----------------------------------------------------------------------------------------------


def test_junta_las_mallas_y_texturas_que_nombra_la_memoria() -> None:
    contenido = _fixture(_CL_15)

    assert _crash(contenido).rutas == (
        RutaDeArchivo(linea=_linea_de(contenido, '"skeleton.nif"'), ruta="skeleton.nif", exacta=False, repeticiones=1),
        RutaDeArchivo(
            linea=_linea_de(contenido, "casco_0.nif"),
            ruta="meshes/armor/ejemplo/casco_0.nif",
            exacta=True,
            repeticiones=1,
        ),
    )
    assert [r.ruta for r in _crash(_fixture(_NSF)).rutas] == ["skeleton.nif", "textures/armor/ejemplo/casco.dds"]


@pytest.mark.parametrize(
    "texto", [r"textures\\a.ddsx", "viaje.tripulacion", ".nif", "nif", r"textures\\casco.nif\\color", r"casco.nif/"]
)
def test_lo_que_solo_se_parece_a_una_extension_no_es_un_archivo(texto: str) -> None:
    contenido = _fixture(_CL_15).replace(r"data\\MESHES\\armor\\ejemplo\\casco_0.nif", texto)

    assert [r.ruta for r in _crash(contenido).rutas] == ["skeleton.nif"]


@pytest.mark.parametrize(
    ("cruda", "ruta", "exacta"),
    [
        (r"meshes\\Interface/Logo/Logo.nif", "meshes/interface/logo/logo.nif", True),
        (r"Data\Textures\a b\c.DDS", "textures/a b/c.dds", True),
        (r"ta\\MESHES\\actors\\x.hkx", "meshes/actors/x.hkx", True),
        (r"HES\\clutter\\campfire01.nif", "hes/clutter/campfire01.nif", False),
        (r"D\\MiscSack02Large.nif.Dm", "d/miscsack02large.nif", False),
        (r"actors\\character\\female.tri", "actors/character/female.tri", False),
        (r"C:\\Users\\Persona\\Juego\\Data\\meshes\\x.nif", "meshes/x.nif", True),
        (r"C:\\Users\\Persona\\x.nif", "x.nif", False),
        (r"C:\\Users\\a\\meshes\\x.nif", "x.nif", False),
        (r"meshes\\..\\..\\Persona\\x.nif", "x.nif", False),
        (r"..\\Persona\\Data\\meshes\\x.nif", "x.nif", False),
        (r"textures\\C:\\Users\\Autor\\x.dds", "x.dds", False),
        (r"meshes\\x.nif:oculto.nif", "meshes/x.nif", True),
        (r"meshes\\.\\x.nif", "meshes/x.nif", True),
        (r"C:x.nif", "x.nif", False),
        (r"a\\x.nif", "a/x.nif", False),
        (r"a\\otra\\meshes\\x.nif", "a/otra/meshes/x.nif", False),
        (r"textures\\casco.nif\\color.dds", "textures/casco.nif/color.dds", True),
        (r"meshes\\a.nif/b.nif\\c.nif", "meshes/a.nif/b.nif/c.nif", True),
        (r"textures\\color.dds.dds", "textures/color.dds.dds", True),
        (r"meshes\\casco.dds.NIF", "meshes/casco.dds.nif", True),
        (r"meshes\\casco.nif.nif.Dm", "meshes/casco.nif.nif", True),
        (r"meshes\\casco.nif.nifty", "meshes/casco.nif", True),
    ],
)
def test_la_ruta_queda_relativa_y_sin_salirse_de_data(cruda: str, ruta: str, exacta: bool) -> None:
    """Después se busca dentro de cada mod, así que no puede llevar ``..`` ni una carpeta de otro disco."""
    contenido = _fixture(_CL_15).replace(r"data\\MESHES\\armor\\ejemplo\\casco_0.nif", cruda)

    encontradas = _crash(contenido).rutas

    assert (encontradas[1].ruta, encontradas[1].exacta) == (ruta, exacta)


def test_una_ruta_repetida_se_cuenta_una_vez() -> None:
    contenido = _fixture(_CL_15).replace(
        "STACK:\n", 'STACK:\n\t[RSP+0   ] 0x1E5A0800000       (char*) "MESHES/armor/ejemplo/CASCO_0.nif"\n', 1
    )
    # El primer «STACK:» es el de «PROBABLE CALL STACK:», que no aporta rutas: se agrega también en la pila de verdad.
    contenido = contenido.replace(
        "\nSTACK:\n", '\nSTACK:\n\t[RSP+0   ] 0x1E5A0800000       (char*) "MESHES/armor/ejemplo/CASCO_0.nif"\n'
    )

    casco = [r for r in _crash(contenido).rutas if "casco" in r.ruta]

    assert [(r.ruta, r.repeticiones) for r in casco] == [("meshes/armor/ejemplo/casco_0.nif", 2)]


# --- Scripts ---------------------------------------------------------------------------------------------------------

_CARGADOR = "(BSScript::CompiledScriptLoader*)"


@pytest.mark.parametrize("clase", ["BSScript::CompiledScriptLoader", "BSScript::LinkerProcessor"])
@pytest.mark.parametrize("fixture", _TODOS)
def test_si_skyrim_cargaba_un_script_se_queda_con_los_nombres(fixture: str, clase: str) -> None:
    """Los dos objetos con los que lo hace. El nombre está suelto o es el del archivo del que salió."""
    contenido = _con(fixture, '(char*) "ejemplo_luz"', f"({clase}*)", '(char*) "Ejemplo_Faro.psc"')

    assert _crash(contenido).scripts == (
        ScriptNombrado(linea=_linea_de(contenido, "ejemplo_luz"), nombre="ejemplo_luz", es_seguro=False),
        ScriptNombrado(linea=_linea_de(contenido, "Ejemplo_Faro"), nombre="Ejemplo_Faro", es_seguro=True),
    )


def test_el_cargador_puede_figurar_solo_entre_los_objetos_relevantes() -> None:
    contenido = _con(_CL_20, '(char*) "ejemplo_luz"').replace(
        "POSSIBLE RELEVANT OBJECTS:\n", "POSSIBLE RELEVANT OBJECTS:\n\tRSP+60: (BSScript::CompiledScriptLoader*)\n"
    )

    assert [script.nombre for script in _crash(contenido).scripts or ()] == ["ejemplo_luz"]


@pytest.mark.parametrize("fixture", _TODOS)
def test_si_no_cargaba_ninguno_un_nombre_no_dice_nada(fixture: str) -> None:
    """La máquina de scripts está en la pila de muchos crashes, y un texto puede decir cualquier cosa."""
    contenido = _con(
        fixture, "(BSScript::Internal::VirtualMachine*)", '(char*) "Ejemplo_Faro.psc"', f'(char*) "{_CARGADOR}"'
    )

    assert _crash(contenido).scripts is None


@pytest.mark.parametrize(
    ("texto", "nombre", "es_seguro"),
    [
        ("ejemplo_faro", "ejemplo_faro", False),
        ("_Ejemplo2", "_Ejemplo2", False),
        ("EJEMPLO.PEX", "EJEMPLO", True),
        ("Scripts\\\\Ejemplo.pex", "Ejemplo", True),
        # Quien lo compiló dejó su carpeta, que lleva su usuario de Windows: no se guarda.
        ("C:\\Users\\Alguien\\Mis Mods\\Scripts\\Source\\Ejemplo.psc", "Ejemplo", True),
        ("Data/Scripts/Source/Ejemplo.psc", "Ejemplo", True),
    ],
)
def test_de_un_texto_sale_el_nombre_del_script_y_nada_mas(texto: str, nombre: str, es_seguro: bool) -> None:
    [script] = _crash(_con(_TW, _CARGADOR, f'(char*) "{texto}"')).scripts or ()

    assert (script.nombre, script.es_seguro) == (nombre, es_seguro)


@pytest.mark.parametrize(
    "texto",
    [
        "",
        "un texto cualquiera",
        "2veces",
        "Scripts\\ejemplo",
        "\\x07",
        "ejemplo.dll",
        "ejemplo.psc.bak",
        ".psc",
        "../ejemplo",
        "Ejemplo\u00f1.psc",
        "a" * 201,
    ],
)
def test_lo_que_no_puede_ser_un_script_no_se_busca(texto: str) -> None:
    assert _crash(_con(_TW, _CARGADOR, f'(char*) "{texto}"')).scripts == ()


@pytest.mark.parametrize("valor", ['(char*) "ejemplo', "(char*) ejemplo", '(wchar_t*) "ejemplo"', '(char*) "eje"mplo"'])
def test_un_texto_que_no_se_cierra_puede_estar_cortado(valor: str) -> None:
    """Un nombre a medias podría ser el de otro script."""
    assert _crash(_con(_TW, _CARGADOR, valor)).scripts == ()


def test_un_script_nombrado_varias_veces_es_uno_solo() -> None:
    """Skyrim no distingue mayúsculas. Alcanza con que una vez diga la extensión para saber que es un script."""
    contenido = _con(_TW, '(char*) "ejemplo_faro"', '(char*) "Ejemplo_Faro.psc"', _CARGADOR)

    [script] = _crash(contenido).scripts or ()

    assert (script.nombre, script.es_seguro) == ("ejemplo_faro", True)
    assert script.linea == _linea_de(contenido, "ejemplo_faro")


# --- DLL, plugins, sistema y fecha -----------------------------------------------------------------------------------


def test_lista_las_dll_de_skse_con_su_version() -> None:
    assert _crash(_fixture(_CL_15)).dlls_de_skse == (
        DllDeSkse("CrashLogger.dll", "1.15"),
        DllDeSkse("EjemploHUD.dll", "1.2.0.1"),
        DllDeSkse("EngineFixes.dll", "7.0.19"),
        DllDeSkse("po3_SinVersion.dll", None),
    )


def test_el_nombre_de_una_dll_puede_repetir_la_extension() -> None:
    contenido = _fixture(_CL_15).replace("\tpo3_SinVersion.dll", "\tpo3.dll (1).dll v1.0")

    assert _crash(contenido).dlls_de_skse[-1] == DllDeSkse("po3.dll (1).dll", "1.0")  # type: ignore[index]


def test_una_dll_cortada_en_cualquier_letra_no_pasa_por_entera() -> None:
    """Sin aviso quedan solo los cortes iguales a un renglón sano: no todas las DLL dicen su versión."""
    contenido = _fixture(_CL_15)
    sano = "EjemploHUD.dll v1.2.0.1"

    leidas = {}
    for n in range(1, len(sano) + 1):
        crash = _crash(contenido.replace(f"\t{sano}\n", f"\t{sano[:n]}\n"))
        if not crash.recortado:
            leidas[sano[:n]] = crash.dlls_de_skse[1]  # type: ignore[index]

    assert leidas == {
        "EjemploHUD.dll": DllDeSkse("EjemploHUD.dll", None),
        "EjemploHUD.dll ": DllDeSkse("EjemploHUD.dll", None),
        "EjemploHUD.dll v1": DllDeSkse("EjemploHUD.dll", "1"),
        "EjemploHUD.dll v1.2": DllDeSkse("EjemploHUD.dll", "1.2"),
        "EjemploHUD.dll v1.2.0": DllDeSkse("EjemploHUD.dll", "1.2.0"),
        "EjemploHUD.dll v1.2.0.1": DllDeSkse("EjemploHUD.dll", "1.2.0.1"),
    }


@pytest.mark.parametrize(
    ("resto", "version", "recortado"),
    [(" v", None, True), (" v1.", None, True), (" [algo nuevo]", None, True), (" v1.2 [algo nuevo]", "1.2", False)],
)
def test_si_no_se_entiende_la_version_de_una_dll_queda_el_nombre_y_se_avisa(
    resto: str, version: str | None, recortado: bool
) -> None:
    crash = _crash(_fixture(_CL_15).replace("EjemploHUD.dll v1.2.0.1", f"EjemploHUD.dll{resto}"))

    assert crash.dlls_de_skse[1] == DllDeSkse("EjemploHUD.dll", version)  # type: ignore[index]
    assert crash.recortado is recortado


def test_skse_no_es_un_plugin_de_skse() -> None:
    """Trainwreck lo pone en la misma lista. Suele estar en la pila sin tener la culpa: contarlo como mod lo haría sospechoso."""
    dlls = _crash(_fixture(_TW)).dlls_de_skse

    assert dlls is not None
    assert [(dll.nombre, dll.version) for dll in dlls] == [
        ("EjemploConNombreLargo.dll", None),
        ("EjemploIconos.dll", "3.1.0"),
        ("trainwreck.dll", "1.4.0"),
        ("ViajeEjemplo.dll", "1.0.2"),
        ("ZonasEjemplo.dll", "2.0.0"),
    ]


@pytest.mark.parametrize("fixture", [_CL_15, _CL_20])
def test_una_dll_que_no_se_entiende_no_desaparece_sin_aviso(fixture: str) -> None:
    contenido = _fixture(fixture)
    una = _crash(contenido).dlls_de_skse[0]  # type: ignore[index]

    crash = _crash(contenido.replace(f"\t{una.nombre} v", "\tEjemplo.d", 1))

    assert crash.dlls_de_skse == _crash(contenido).dlls_de_skse[1:]  # type: ignore[index]
    assert crash.recortado


def test_los_plugins_de_net_script_framework_no_se_hacen_pasar_por_los_de_skse() -> None:
    """Su sección ``Plugins`` son módulos del propio framework: ``None`` es «este log no lo dice», no «no había»."""
    crash = _crash(_fixture(_NSF))

    assert crash.dlls_de_skse is None
    assert _plugins(crash)[0].nombre == "Skyrim.esm"


def test_lista_los_plugins_con_el_indice_que_usa_un_form_id() -> None:
    plugins = _plugins(_crash(_fixture(_CL_15)))

    assert plugins[10:] == (
        PluginDelJuego("Diez - con espacios.esp", 10, light=False),
        PluginDelJuego("Parche de X.esp - Y.esp", 11, light=False),
        PluginDelJuego("ccejemplo001-pesca.esl", 0, light=True),
        PluginDelJuego("EjemploParche.esp", 1, light=True),
    )
    assert _plugins(_crash(_fixture(_NSF)))[-1] == PluginDelJuego("EjemploParche.esp", 1, light=True)


def test_lee_la_memoria_y_la_placa_de_video() -> None:
    assert _crash(_fixture(_CL_15)).sistema == Sistema(13.6, 15.9, "Nvidia GA104 [GeForce RTX 3060 Ti]")
    assert _crash(_fixture(_TW)).sistema == Sistema(18.89, 31.91, "AMD Radeon RX 7900 XT")
    assert _crash(_fixture(_NSF)).sistema == Sistema(None, None, None)


@pytest.mark.parametrize(
    ("fixture", "fecha"),
    [(_CL_20, datetime(2026, 2, 27, 12, 7, 45)), (_NSF, datetime(2024, 2, 7, 12, 7, 26))],
)
def test_la_fecha_que_trae_el_log_le_gana_a_la_del_nombre(fixture: str, fecha: datetime) -> None:
    """Haya lo que haya antes de la cabecera."""
    for antes in ("", "\n", "un renglón de otra cosa\n"):
        assert _crash(antes + _fixture(fixture), nombre="crash-2020-01-01-01-01-01.log").fecha == fecha


@pytest.mark.parametrize(
    ("nombre", "fecha"),
    [
        ("crash-2026-01-10-21-30-05.log", datetime(2026, 1, 10, 21, 30, 5)),
        ("2025-09-09-20-30-27.log", datetime(2025, 9, 9, 20, 30, 27)),
        ("Crash_2025_7_13_21-35-17.txt", datetime(2025, 7, 13, 21, 35, 17)),
        ("crash-2026-13-40-21-30-05.log", None),
        ("skse64.log", None),
        ("copia de crash-2026-01-10-21-30-05.log", None),
    ],
)
def test_lee_la_fecha_del_nombre_que_pone_cada_logger(nombre: str, fecha: datetime | None) -> None:
    assert fecha_del_nombre(nombre) == fecha
    assert _crash(_fixture(_TW), nombre=nombre).fecha == fecha


@pytest.mark.parametrize("fecha", ["07 ene. 2024", "07 Ene 2024", "47 Feb 2024"])
def test_una_fecha_que_no_se_entiende_no_impide_leer_el_resto(fecha: str) -> None:
    """.NET puede escribir el mes en el idioma de Windows: queda la del nombre, que es numérica."""
    contenido = _fixture(_NSF).replace("07 Feb 2024", fecha)

    assert _crash(contenido, nombre="Crash_2024_1_7_12-7-26.txt").fecha == datetime(2024, 1, 7, 12, 7, 26)


# --- Cuándo no alcanza -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fixture", "seccion"),
    [
        (_CL_15, "PLUGINS:"),
        (_CL_20, "PLUGINS:"),
        (_TW, "SCRIPT EXTENDER PLUGINS:"),
        (_NSF, "Game plugins (7)"),
    ],
)
def test_un_log_sin_lo_ultimo_que_se_escribe_es_truncado(fixture: str, seccion: str) -> None:
    lineas = _fixture(fixture).split("\n")

    lectura = _leer("\n".join(lineas[: lineas.index(seccion)]))

    assert lectura.motivo is MotivoInconcluso.TRUNCADO
    assert lectura.detalle
    assert lectura.crash is not None, "lo que sí se leyó sirve como evidencia"
    assert lectura.crash.excepcion.modulo


#: Los renglones donde un corte deja un log igual a uno entero. Trainwreck no dice cuántas DLL lista, pero lista la suya y van en
#: orden: no se ve solo el corte justo al final de un renglón de ahí para abajo. Ese lo nota la comparación con el perfil:
#: ``test_lo_que_le_falta_al_final_de_un_log_de_trainwreck_lo_delata_el_perfil``.
CORTES_QUE_NO_SE_VEN = {_TW: ["trainwreck.dll            v1.4.0", "ViajeEjemplo.dll          v1.0.2"]}


@pytest.mark.parametrize("fixture", _TODOS)
def test_cortado_en_cualquier_punto_nunca_se_da_por_bueno(fixture: str) -> None:
    contenido = _fixture(fixture)
    fin = len(contenido.rstrip("}\n"))
    # En todo el archivo, al final de cada línea con y sin su salto. Y letra por letra en lo último, que es la prueba.
    saltos = [n for n in range(fin) if contenido[n] == "\n"]
    cortes = {*saltos, *(n + 1 for n in saltos), *range(fin - 320, fin)}

    assert _leer(contenido[:fin]).motivo is None
    pasan = [contenido[:corte].rstrip("\n") for corte in sorted(cortes) if _leer(contenido[:corte]).motivo is None]
    renglones = dict.fromkeys(corte.rpartition("\n")[2].strip() for corte in pasan)
    assert list(renglones) == CORTES_QUE_NO_SE_VEN.get(fixture, [])


@pytest.mark.parametrize(
    ("sano", "roto"),
    [
        ("SCRIPT EXTENDER PLUGINS:\n    EjemploConNombreLargo.dll ", "SCRIPT EXTENDER PLUGINS:o.dll "),
        ("trainwreck.dll            v1.4.0\n", "\n"),
        ("trainwreck.dll            v1.4.0\n", "trainwreck.dll            v1.\n"),
        ("ZonasEjemplo.dll          v2.0.0\n", "ZonasEjemplo.dll          v2.0"),
        ("ZonasEjemplo.dll          v2.0.0\n", "ZonasEjemplo.dll"),
        ("trainwreck.dll            v1.4.0\n", "trainwreck.dll            v1.4.0\n    Ejemplo.d\n"),
        ("    EjemploConNombreLargo.dll \n", ""),
        ("Iconos.dll         v3.1.0\n    skse64_1_6_1170.dll       v", "Iconos.dll  v"),
        ("ConNombreLargo.dll \n    EjemploIconos.dll ", "ConNombrIconos.dll "),
        ("ViajeEjemplo.dll          v1.0.2", "ViajeEjemplo.dll          \0\0\0\0\0\0"),
    ],
    ids=[
        "encabezado_pegado",
        "sin_la_del_logger",
        "version_cortada",
        "version_mas_corta",
        "sin_llegar_a_la_version",
        "renglon_de_mas",
        "sin_el_nombre_mas_largo",
        "dos_renglones_en_uno",
        "un_nombre_que_no_estaba_cargado",
        "corte_de_luz",
    ],
)
def test_en_trainwreck_la_lista_de_dll_tiene_que_cerrar(sano: str, roto: str) -> None:
    contenido = _fixture(_TW)
    antes, encabezado, lista = contenido.rpartition("SCRIPT EXTENDER PLUGINS:")
    assert sano in encabezado + lista

    lectura = _leer(antes + (encabezado + lista).replace(sano, roto))

    assert lectura.motivo is MotivoInconcluso.TRUNCADO
    assert "Trainwreck" in lectura.detalle
    assert lectura.crash is not None


def test_si_falta_un_pedazo_de_la_lista_de_dll_no_aparece_ninguna_que_no_estaba() -> None:
    """Sin un total no se nota que falten renglones enteros del medio. Pero dos pedazos nunca forman una DLL que no existe."""
    contenido = _fixture(_TW)
    contenido = contenido[: contenido.index("SYSTEM SPECS:")] + contenido[contenido.index("MODULES:") :]
    inicio = contenido.rindex("SCRIPT EXTENDER PLUGINS:")
    leidas = {
        dll
        for desde in range(inicio, len(contenido))
        for hasta in range(desde + 1, len(contenido))
        if (lectura := _leer(contenido[:desde] + contenido[hasta:])).motivo is None and lectura.crash is not None
        for dll in lectura.crash.dlls_de_skse or ()
    }

    assert leidas == set(_crash(contenido).dlls_de_skse or ())


def test_en_trainwreck_los_nombres_sin_ascii_no_corren_la_columna() -> None:
    """Se guardan según el idioma de Windows: acá no se sabe cuántas letras contó el logger, así que por eso no se rechaza."""
    contenido = _fixture(_TW).replace("EjemploConNombreLargo.dll", "\ufffdjemploConNombreLar\ufffd\ufffdo.dll")

    assert len(_crash(contenido).dlls_de_skse or ()) == 5


@pytest.mark.parametrize("version", ["", "        Version: \n"], ids=["sin_el_dato", "vacia"])
def test_una_dll_sin_version_puede_no_decirlo_o_dejarla_en_blanco(version: str) -> None:
    sha = f"        SHA: {0:040}\n"

    assert _crash(_fixture(_TW).replace(sha, sha + version)).dlls_de_skse == _crash(_fixture(_TW)).dlls_de_skse


@pytest.mark.parametrize("despues", [" ", "\0\0\0", "\0\0\0\n", "x\n", "\nALGO NUEVO:\n    un dato\n"])
def test_despues_de_la_lista_de_dll_no_puede_haber_nada(despues: str) -> None:
    """El principio de otro renglón, lo que deja un corte de luz o una versión que no conozco: así no se sabe si terminó."""
    contenido = _fixture(_TW)

    assert _leer(f"{contenido}{despues}").motivo is MotivoInconcluso.TRUNCADO
    assert [_leer(contenido.rstrip("\n") + saltos).motivo for saltos in ("", "\n\n")] == [None, None]


def test_lo_que_iria_despues_de_la_ultima_dll_queda_a_la_vista() -> None:
    """Con el log solo, no se sabe si alguna es de un mod. ``ZumoEjemplo.DLL`` no cuenta: las que terminan así no se listan nunca."""
    contenido = _fixture(_TW).replace("\nSCRIPT", "    ZumoEjemplo.DLL\n        Address: 0x7FFB30B00000\n\nSCRIPT")
    cortado = contenido[: contenido.rindex("    ViajeEjemplo.dll")]

    assert _crash(contenido).sin_anotar == ()
    assert _crash(cortado).sin_anotar == ("USER32.dll", "VCRUNTIME140.dll", "ViajeEjemplo.dll", "ZonasEjemplo.dll")
    assert {_crash(_fixture(fixture)).sin_anotar for fixture in _CON_PLUGINS} == {()}


@pytest.mark.parametrize("primero", _TODOS)
@pytest.mark.parametrize("segundo", _TODOS)
def test_dos_crashes_en_un_archivo_nunca_se_mezclan(primero: str, segundo: str) -> None:
    """Se corte donde se corte cualquiera de los dos: o se dice que no alcanza, o vale entero uno solo.

    El primero se corta desde la quinta línea. Antes, en la cabecera, lo mira letra por letra otro test.
    """
    uno, otro = (_fixture(f).rstrip("\n").split("\n") for f in (primero, segundo))
    solo = _crash("\n".join(uno))

    mezclados = [n for n in range(1, len(otro) + 1) if _leer("\n".join([*uno, *otro[:n]])).crash not in (None, solo)]
    cortados = [n for n in range(5, len(uno)) if _leer("\n".join([*uno[:n], *otro])).motivo is None]

    assert (mezclados, cortados) == ([], [])
    enteros = _leer("\n".join([*uno, *otro]))
    assert (enteros.crash, enteros.motivo) == (None, MotivoInconcluso.FORMATO_DESCONOCIDO)
    assert "más de un crash" in enteros.detalle


@pytest.mark.parametrize("segundo", _TODOS)
def test_un_resto_que_solo_llego_a_decir_que_fallo_tambien_es_otro_crash(segundo: str) -> None:
    """.NET Script Framework escribe la excepción antes de firmar: sin contarla, sería la del crash de abajo."""
    lectura = _leer(_fixture(_NSF).split("\n")[0] + "\n" + _fixture(segundo))

    assert (lectura.crash, lectura.motivo) == (None, MotivoInconcluso.FORMATO_DESCONOCIDO)
    assert "más de un crash" in lectura.detalle


@pytest.mark.parametrize("fixture", _TODOS)
@pytest.mark.parametrize(
    "renglon",
    [
        "CrashLoggerSSE v1.20.0",
        "trainwreck v1.4.0",
        "FrameworkName: NetScriptFramework",
        "Skyrim SSE v1.6.1170",
        "SkyrimSE v1.6.1170",
        "GameLibrary: SkyrimSE",
        "Unhandled exception at 0x7FF612345678",
        "Unhandled native exception occurred at 0x7FF612345678",
    ],
)
def test_que_logger_que_juego_y_que_fallo_se_dicen_una_sola_vez(fixture: str, renglon: str) -> None:
    """Alcanza con un renglón de otro crash, antes o después, para no saber de cuál es cada dato."""
    for contenido in (f"{renglon}\n{_fixture(fixture)}", f"{_fixture(fixture)}{renglon}"):
        lectura = _leer(contenido)

        assert (lectura.crash, lectura.motivo) == (None, MotivoInconcluso.FORMATO_DESCONOCIDO)
        assert "más de un crash" in lectura.detalle


@pytest.mark.parametrize("primero", _TODOS)
@pytest.mark.parametrize("segundo", _TODOS)
def test_un_crash_cortado_en_la_cabecera_no_le_deja_nada_al_que_sigue(primero: str, segundo: str) -> None:
    """Qué falló, en qué versión y cuándo también son de uno solo.

    Letra por letra, con y sin un salto de línea entre los dos. Y también si no quedó más que un renglón, cualquiera.
    """
    # Con otros números: si fueran los del segundo, una mezcla no se notaría.
    uno = _fixture(primero).translate(str.maketrans("125678", "216587"))
    otro = _fixture(segundo)
    cabecera = "\n".join(uno.split("\n")[:5])
    restos = [cabecera[:n] + union for n in range(1, len(cabecera) + 1) for union in ("", "\n")]
    restos += [f"{renglon}\n" for renglon in uno.split("\n")[:20]]

    mezclados = set()
    for resto in restos:
        lectura = _leer(resto + otro)
        # El segundo solo, en la misma línea. Si el resto no terminó la suya, el segundo tampoco queda al principio.
        solo = _leer("\n" * resto.count("\n") + " " * (not resto.endswith("\n")) + otro)
        if lectura.motivo is None and lectura.crash != solo.crash:
            mezclados.add(resto)

    # Una línea ``CRASH TIME`` entera, delante de un Crash Logger que no trae la suya, es igual a la de un log entero.
    indistinguible = {uno.split("\n")[0] + "\n"} if (primero, segundo) == (_CL_20, _CL_15) else set()
    assert mezclados == indistinguible


def test_una_lista_de_plugins_salteada_no_se_da_por_buena() -> None:
    """Con un renglón de menos, todos los FormID siguientes apuntarían al mod equivocado."""
    sin_uno = _fixture(_CL_15).replace("\t[ 7] Siete.esp\n", "")
    sin_uno_y_sin_cuenta = sin_uno.replace("\tLight: 2\tRegular: 12\tTotal: 14\n", "")

    assert _leer(sin_uno).motivo is MotivoInconcluso.TRUNCADO
    assert _leer(sin_uno_y_sin_cuenta).motivo is MotivoInconcluso.FORMATO_DESCONOCIDO


def test_acepta_la_lista_de_plugins_sin_cuenta_y_con_ceros() -> None:
    """Es la forma de las versiones viejas: sin total declarado, la prueba es que cada renglón sea un plugin entero."""
    contenido = _fixture(_CL_15).replace("\tLight: 2\tRegular: 12\tTotal: 14\n", "")
    for espacios, ceros in (("[ A]", "[0A]"), ("[ B]", "[0B]"), ("[FE:  0]", "[FE:000]"), ("[FE:  1]", "[FE:001]")):
        contenido = contenido.replace(espacios, ceros)

    assert len(_plugins(_crash(contenido))) == 14
    assert _leer(contenido.rstrip("\n")[:-2]).motivo is MotivoInconcluso.TRUNCADO


def test_sin_una_cuenta_legible_cada_renglon_tiene_que_ser_un_plugin() -> None:
    """Si se saltea una cuenta rota, una lista cortada en un fin de línea pasa por completa."""
    contenido = _fixture(_CL_15).replace("\tLight: 2\t", "\tLight: ?\t")

    assert _leer(contenido).motivo is MotivoInconcluso.TRUNCADO


def test_una_cuenta_rota_no_se_lee_como_cero() -> None:
    """``Total: 0x7FF…`` y ningún renglón no es un juego sin plugins: es un log dañado."""
    contenido = _fixture(_CL_15).replace("Total: 14\n", "Total: 0x7FF7674B9000\n")

    assert _leer(contenido[: contenido.index("\t[ 0] Skyrim.esm")]).motivo is MotivoInconcluso.TRUNCADO


@pytest.mark.parametrize(("diez", "once"), [("10", "11"), (" a", " b")], ids=["decimal", "hexadecimal_en_minusculas"])
def test_acepta_otras_formas_de_numerar_los_plugins(diez: str, once: str) -> None:
    """De los plugins comunes solo vi los primeros diez, que se escriben igual en todas."""
    contenido = _fixture(_CL_15).replace("[ A]", f"[{diez}]").replace("[ B]", f"[{once}]")

    assert [p.indice for p in _plugins(_crash(contenido))[10:12]] == [10, 11]


@pytest.mark.parametrize("prefijo", ["", "FE:"], ids=["comunes", "light"])
@pytest.mark.parametrize("base", ["X", "d"], ids=["hexadecimal", "decimal"])
def test_si_faltan_plugins_en_el_medio_lo_delata_la_numeracion(base: str, prefijo: str) -> None:
    """Falten los que falten, aunque el log no declare cuántos son. Con dos bases a la vez, ``[F]`` y ``[16]`` parecían seguidos."""
    contenido = _fixture(_CL_15)
    hasta_la_lista = contenido[: contenido.index("SYSTEM SPECS:")] + "PLUGINS:\n" + "\t[0] Skyrim.esm\n" * bool(prefijo)
    renglones = [f"\t[{prefijo}{n:{base}}] Plugin {n}.esp\n" for n in range(26)]

    pasan = [
        (desde, hasta)
        for desde in range(25)
        for hasta in range(desde + 1, 26)
        if _leer(hasta_la_lista + "".join(renglones[:desde] + renglones[hasta:])).motivo is None
    ]

    assert len(_plugins(_crash(hasta_la_lista + "".join(renglones)))) == 26 + bool(prefijo)
    # Sin los de ``[A]`` a ``[F]``, una lista en hexadecimal es igual, letra por letra, a una en decimal.
    assert pasan == ([(10, 16)] if base == "X" else [])


def test_los_plugins_comunes_y_los_light_se_numeran_aparte() -> None:
    """Los light se vieron en hexadecimal; de los comunes no se sabe. Que cada uno use la suya no quiere decir que falte algo."""
    contenido = _fixture(_CL_15).replace("[ A]", "[10]").replace("[ B]", "[11]").replace("Light: 2", "Light: 11")
    contenido = contenido.replace("Total: 14", "Total: 23")
    contenido += "".join(f"\t[FE:{n:03X}] Light {n}.esl\n" for n in range(2, 11))

    assert _plugins(_crash(contenido))[-1] == PluginDelJuego("Light 10.esl", 10, light=True)


@pytest.mark.parametrize("fixture", _CON_PLUGINS)
def test_un_nombre_cortado_que_ya_tenia_otra_extension_no_pasa_por_entero(fixture: str) -> None:
    """``Parche.esp - Otro.e`` no es ``Parche.esp``: sería otro mod."""
    contenido = _fixture(fixture).rstrip("}\n")
    contenido = contenido[: contenido.rindex("]") + 1] + " Parche.esp - Otro.esp"

    assert _plugins(_crash(contenido))[-1].nombre == "Parche.esp - Otro.esp"
    assert [_leer(contenido[:-n]).motivo for n in range(1, len(" - Otro.esp") - 1)] == [MotivoInconcluso.TRUNCADO] * 9


@pytest.mark.parametrize("renglon", ["Siete.espada", "Siete.esp [falta un master]"])
def test_un_renglon_que_no_termina_en_un_plugin_no_se_adivina(renglon: str) -> None:
    contenido = _fixture(_CL_15).replace("Siete.esp", renglon)

    assert _leer(contenido).motivo is MotivoInconcluso.TRUNCADO


def test_un_crash_antes_de_cargar_los_plugins_es_un_log_completo() -> None:
    contenido = _fixture(_CL_15)
    vacia = contenido[: contenido.index("PLUGINS:\n\tLight")] + "PLUGINS:\n\tLight: 0\tRegular: 0\tTotal: 0\n"

    assert _crash(vacia).plugins == ()
    assert _leer(vacia + "\t[ 0] Skyrim.e").motivo is MotivoInconcluso.TRUNCADO


def test_la_llave_que_cierra_termina_la_seccion_y_no_es_un_renglon() -> None:
    contenido = _fixture(_NSF)
    vacia = contenido[: contenido.index("Game plugins (7)")] + "Game plugins (0)\n{\n}\n\nOtra cosa (1)\n{\n  Algo\n}\n"
    con_sangria = contenido.replace("\n}", "\n  }")

    assert _crash(vacia).plugins == ()
    assert _crash(con_sangria).plugins == _crash(contenido).plugins


@pytest.mark.parametrize("fixture", _CON_PLUGINS)
def test_si_falta_un_pedazo_de_la_lista_no_pasa_por_una_mas_corta(fixture: str) -> None:
    """Empiece donde empiece: el total está en las primeras dos líneas, y sin él parece una versión que no lo declara."""
    contenido = _fixture(fixture)
    enteros = _crash(contenido).plugins
    encabezado = contenido.rindex("\nGame plugins" if fixture == _NSF else "\nPLUGINS") + 1
    primero = contenido.rindex("\n", 0, contenido.rindex("Skyrim.esm"))
    renglones = [n for n in range(primero, len(contenido) - 1) if contenido[n] == "\n"]

    acortadas = []
    for desde in range(encabezado, primero + 1):
        # Se sigue desde el salto de línea, desde el margen o desde la misma columna, que es lo que arma un renglón creíble.
        columna = desde - contenido.rindex("\n", 0, desde)
        for hasta in (n + corrimiento for n in renglones for corrimiento in (0, 1, columna)):
            lectura = _leer(contenido[:desde] + contenido[hasta:])
            if lectura.motivo is None and lectura.crash is not None and lectura.crash.plugins != enteros:
                acortadas.append(f"{contenido[encabezado:desde]}…{contenido[hasta:][:30]}")

    assert acortadas == []


@pytest.mark.parametrize(
    ("fixture", "sano", "roto"),
    [
        (_CL_15, "PLUGINS:\n\tLight: 2", "PLUGINS:\tLight: 2"),
        (_CL_20, "Total: 6\n", "Total: 6)\n"),
        (_CL_15, "PLUGINS:\n\tLight", "PLUGINS:ight"),
        (_NSF, "Game plugins (7)", "Game plugins (7x)"),
        (_NSF, "Game plugins (7)", "Game plugins ()"),
    ],
)
def test_el_encabezado_y_el_total_tambien_tienen_que_entenderse(fixture: str, sano: str, roto: str) -> None:
    contenido = _fixture(fixture)
    assert contenido.count(sano) >= 1

    lectura = _leer(roto.join(contenido.rsplit(sano, 1)))

    assert lectura.motivo is MotivoInconcluso.TRUNCADO


@pytest.mark.parametrize("fixture", _CON_PLUGINS)
def test_un_renglon_roto_no_se_tapa_con_una_cuenta_que_coincide(fixture: str) -> None:
    contenido = _fixture(fixture).rstrip("}\n")

    lectura = _leer(contenido + "\n\t[ 0] Skyrim.e")

    assert lectura.motivo is MotivoInconcluso.TRUNCADO
    assert "declara" not in lectura.detalle, "las cantidades coinciden: decir que no, confunde"


_LAS_ULTIMAS = ("\nSCRIPT EXTENDER PLUGINS:", "\nPLUGINS:", "\nStack\n", "\nGame plugins")


@pytest.mark.parametrize(
    ("encabezado", "con_sangria"),
    [("RECENT THINGS (3):", True), ("RECENT THINGS:", False), ("Loaded models - last 3", True)],
)
@pytest.mark.parametrize("fixture", _TODOS)
def test_una_seccion_desconocida_no_ensucia_a_las_conocidas(fixture: str, encabezado: str, con_sangria: bool) -> None:
    """Crash Logger suma secciones en cada versión: se saltean enteras."""
    contenido = _fixture(fixture)
    nueva = f'\n{encabezado}\n\tFormID: 0x12345678\n\t[ 3] Otro.esp\n\t[RSP+1] 0x1 (NiNode*)\n\t"meshes\\\\z.nif"\n\n'
    if con_sangria:
        nueva += '\t(char*) "Unhandled exception at 0x1"\n\n'
    else:
        contenido, nueva = ("\n".join(linea.strip() for linea in t.split("\n")) for t in (contenido, nueva))
    esperado = _crash(contenido)

    primera = "\nPossible relevant objects" if fixture == _NSF else "\nSYSTEM SPECS:"
    for seccion in (primera, "\nREGISTERS:", "\nSTACK:", "\nMODULES:", *_LAS_ULTIMAS):
        if seccion in contenido:
            crash = _crash(contenido.replace(seccion, nueva + seccion.lstrip("\n"), 1))
            assert [(o.tipo, o.form_id) for o in crash.objetos] == [(o.tipo, o.form_id) for o in esperado.objetos]
            assert [r.ruta for r in crash.rutas] == [r.ruta for r in esperado.rutas]
            assert (crash.plugins, crash.dlls_de_skse) == (esperado.plugins, esperado.dlls_de_skse)


@pytest.mark.parametrize("fixture", _TODOS)
def test_la_sangria_puede_tener_otro_ancho(fixture: str) -> None:
    """De quién es cada dato lo dice cuál línea tiene más, no cuánto más."""
    contenido = _fixture(fixture)
    mas_ancha = "\n".join(linea[: -len(linea.lstrip()) or None] * 2 + linea for linea in contenido.split("\n"))

    assert _crash(mas_ancha) == _crash(contenido)


@pytest.mark.parametrize("con_sangria", [True, False], ids=["con_sangria", "sin_sangria"])
@pytest.mark.parametrize("fixture", _TODOS)
def test_un_texto_de_la_memoria_no_pasa_por_la_cabecera(fixture: str, con_sangria: bool) -> None:
    """Puede decir cualquier cosa y estar en cualquier renglón: ni es otro crash, ni cambia qué logger lo escribió."""
    lineas = _fixture(fixture).split("\n")
    texto = (
        '\tRAX 0x1 (char*) "Unhandled exception at 0x1 a.dll+1, Unhandled native exception occurred at 0x1, '
        'Skyrim SSE v9, SkyrimSE v9, GameLibrary: SkyrimSE, CrashLoggerSSE v9, trainwreck v9, FrameworkName: NetScriptFramework"'
    )
    if not con_sangria:
        lineas, texto = [linea.strip() for linea in lineas], texto.strip()
    primera = next(n for n, li in enumerate(lineas) if li.startswith(("SYSTEM SPECS", "Possible relevant objects")))
    ultima = next(n for n, li in enumerate(lineas) if li.startswith(("MODULES", "Modules")))

    identidades = {
        (crash.logger, crash.version_del_logger, crash.version_del_juego, crash.excepcion, crash.fecha)
        for crash in (_crash("\n".join([*lineas[:n], texto, *lineas[n:]])) for n in range(primera + 1, ultima + 1))
    }

    sano = _crash("\n".join(lineas))
    assert identidades == {(sano.logger, sano.version_del_logger, sano.version_del_juego, sano.excepcion, sano.fecha)}


@pytest.mark.parametrize("fixture", _TODOS)
def test_la_cabecera_no_termina_en_un_renglon_con_sangria(fixture: str) -> None:
    """Las secciones empiezan al margen: el mismo nombre con sangría es un dato de otra cosa."""
    lineas = _fixture(fixture).split("\n")
    sano = _crash("\n".join(lineas))

    crash = _crash("\n".join([*lineas[:2], "\tStack", *lineas[2:]]))

    assert (crash.logger, crash.excepcion.direccion) == (sano.logger, sano.excepcion.direccion)


def test_no_depende_de_la_sangria() -> None:
    """No pude ver un log real byte a byte: sin sangría las secciones se leen igual.

    Lo que no se sabe es de qué objeto es cada propiedad: no se le adjudica a ninguno, y se avisa que quedó afuera.
    """
    contenido = _fixture(_CL_15)
    sin_sangria = "\n".join(linea.lstrip("\t") for linea in contenido.split("\n"))
    esperado = _crash(contenido)

    crash = _crash(sin_sangria)

    assert crash.plugins == esperado.plugins
    assert crash.dlls_de_skse == esperado.dlls_de_skse
    assert crash.pila == esperado.pila
    assert [o.tipo for o in crash.objetos] == [o.tipo for o in esperado.objetos]
    assert {(o.form_id, o.plugins) for o in crash.objetos} == {(None, ())}
    assert (crash.recortado, esperado.recortado) == (True, False)


def test_avisa_cuando_deja_evidencia_afuera(monkeypatch: pytest.MonkeyPatch) -> None:
    contenido = _fixture(_CL_15)
    monkeypatch.setattr(formatos, "TOPE_DE_OBJETOS", 2)
    con_menos_objetos = _crash(contenido)
    monkeypatch.undo()
    monkeypatch.setattr(formatos, "TOPE_DE_RUTAS", 1)
    con_menos_rutas = _crash(contenido)
    monkeypatch.undo()
    monkeypatch.setattr(formatos, "TOPE_DE_SCRIPTS", 1)
    con_menos_scripts = _crash(_con(_CL_15, _CARGADOR, '(char*) "uno"', '(char*) "UNO"', '(char*) "dos"'))

    assert [script.nombre for script in con_menos_scripts.scripts or ()] == ["uno"]
    assert con_menos_scripts.recortado
    assert (len(con_menos_objetos.objetos), con_menos_objetos.recortado) == (2, True)
    assert (len(con_menos_rutas.rutas), con_menos_rutas.recortado) == (1, True)


@pytest.mark.parametrize("fixture", _TODOS)
def test_un_log_entero_no_avisa_que_falte_nada(fixture: str) -> None:
    assert not _crash(_fixture(fixture)).recortado


@pytest.mark.parametrize(
    ("renglones", "se_avisa"),
    [
        ("\tFlags: 0x0", False),
        ("\tFormID: 0x01000001\n\tFlags: 0x0", True),
        ('\tXMM0 0x1 (Otro*)\n\t\tFormID: 0x01000001\n\t\tFile: "Ajeno.esp"', True),
        ('\tRBX 0x1 <Otro>\n\t\tFormID: 0x01000001\n\t\tFile: "Ajeno.esp"', True),
    ],
    ids=["nada_que_perder", "sin_sangria", "de_un_registro_desconocido", "de_un_valor_desconocido"],
)
def test_un_dato_que_no_se_sabe_de_quien_es_no_se_adjudica_y_se_avisa(renglones: str, se_avisa: bool) -> None:
    crash = _crash(_con_en_la_pila(f"(Character*)\n{renglones}"))

    assert [(o.tipo, o.form_id, o.plugins) for o in crash.objetos[3:]] == [("Character", None, ())]
    assert crash.recortado is se_avisa
