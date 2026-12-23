"""PR-1 de crash_juego: qué se saca de cada crash log, y cuándo no alcanza para diagnosticar.

Las fixtures son sintéticas: los mods no existen y la forma sale de logs públicos, citados en el ADR 0021. Dos propiedades
importan más que los campos sueltos: *un log cortado nunca se da por bueno*, se corte donde se corte, y *lo que el parser no conoce
no ensucia lo que sí conoce*.
"""

from __future__ import annotations

import pathlib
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
    Sistema,
    TextoDeLog,
)

_FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "crash_juego"
_CL_15 = "crash_logger_1_15"
_CL_20 = "crash_logger_1_20"
_TW = "trainwreck_1_4"
_NSF = "net_script_framework_15"
_TODOS = (_CL_15, _CL_20, _TW, _NSF)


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


def _linea_de(contenido: str, fragmento: str) -> int:
    return next(n for n, linea in enumerate(contenido.split("\n"), start=1) if fragmento in linea)


# --- Reconocer el formato --------------------------------------------------------------------------------------------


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
        (_TW, ["SkyrimSE.exe", "EjemploIconos.dll"], "mov rax, [rcx]"),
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
        ("PlayerCharacter", "Prisionera", 0x00000014, ("Skyrim.esm", "EjemploNPC.esp"), 3),
        ("TESObjectSTAT", None, 0xFE001F3E, ("EjemploParche.esp",), 1),
        ("BSFadeNode", "skeleton.nif", None, (), 1),
    ]


def test_la_propiedad_mas_cercana_al_objeto_le_gana_a_la_de_un_objeto_anidado() -> None:
    contenido = _fixture(_CL_15).replace(
        '\t\tName: "skeleton.nif"\n',
        '\t\tChecking Parent: 0x1E5A0700000\n\t\t\tName: "el padre"\n\t\tName: "skeleton.nif"\n\t\tName: "repetido"\n',
    )

    assert _crash(contenido).objetos[0].nombre == "skeleton.nif"


def test_un_texto_al_lado_del_objeto_no_tapa_el_plugin_que_viene_abajo() -> None:
    contenido = _fixture(_CL_15).replace("(BSFadeNode*)\n", '(BSFadeNode*) "un texto cualquiera"\n')

    assert _crash(contenido).objetos[0].plugins == ("Skyrim.esm", "EjemploNPC.esp")
    sin_cadena = contenido.replace("\t\t\t\tModified by: Skyrim.esm -> EjemploNPC.esp\n", "")
    assert _crash(sin_cadena).objetos[0].plugins == ("EjemploNPC.esp",)


@pytest.mark.parametrize("plugin", ["EnMayusculas.ESP", "ccejemplo001-pesca.esl"])
def test_el_que_pisa_un_objeto_puede_ser_cualquier_tipo_de_plugin(plugin: str) -> None:
    contenido = _fixture(_CL_15).replace("Skyrim.esm -> EjemploNPC.esp", f"Skyrim.esm -> {plugin}")

    assert _crash(contenido).objetos[0].plugins == ("Skyrim.esm", plugin)


def test_dos_nodos_del_mismo_tipo_y_distinto_nombre_no_se_mezclan() -> None:
    contenido = _fixture(_CL_15).replace(
        "\nMODULES:",
        '\t[RSP+300 ] 0x1E5A0D00000 (NiNode*)\n\t\tName: "uno"\n\t[RSP+308 ] 0x1E5A0E00000 (NiNode*)\n\t\tName: "dos: el regreso"\n\nMODULES:',
    )

    assert [(o.nombre, o.repeticiones) for o in _crash(contenido).objetos if o.tipo == "NiNode"] == [
        ("uno", 1),
        ("dos: el regreso", 1),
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


@pytest.mark.parametrize("texto", [r"textures\\a.ddsx", "viaje.tripulacion", ".nif", "nif"])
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


# --- DLL, plugins, sistema y fecha -----------------------------------------------------------------------------------


def test_lista_las_dll_de_skse_con_su_version() -> None:
    assert _crash(_fixture(_CL_15)).dlls_de_skse == (
        DllDeSkse("CrashLogger.dll", "1.15"),
        DllDeSkse("EjemploHUD.dll", "1.2.0.1"),
        DllDeSkse("EngineFixes.dll", "7.0.19"),
        DllDeSkse("po3_SinVersion.dll", None),
    )


def test_los_plugins_de_net_script_framework_no_se_hacen_pasar_por_los_de_skse() -> None:
    """Su sección ``Plugins`` son módulos del propio framework: ``None`` es «este log no lo dice», no «no había»."""
    crash = _crash(_fixture(_NSF))

    assert crash.dlls_de_skse is None
    assert crash.plugins[0].nombre == "Skyrim.esm"


def test_lista_los_plugins_con_el_indice_que_usa_un_form_id() -> None:
    plugins = _crash(_fixture(_CL_15)).plugins

    assert plugins[10:] == (
        PluginDelJuego("Diez - con espacios.esp", 10, light=False),
        PluginDelJuego("Parche de X.esp - Y.esp", 11, light=False),
        PluginDelJuego("ccejemplo001-pesca.esl", 0, light=True),
        PluginDelJuego("EjemploParche.esp", 1, light=True),
    )
    assert _crash(_fixture(_NSF)).plugins[-1] == PluginDelJuego("EjemploParche.esp", 1, light=True)


def test_lee_la_memoria_y_la_placa_de_video() -> None:
    assert _crash(_fixture(_CL_15)).sistema == Sistema(13.6, 15.9, "Nvidia GA104 [GeForce RTX 3060 Ti]")
    assert _crash(_fixture(_NSF)).sistema == Sistema(None, None, None)


@pytest.mark.parametrize(
    ("fixture", "fecha"),
    [(_CL_20, datetime(2026, 2, 27, 12, 7, 45)), (_NSF, datetime(2024, 2, 7, 12, 7, 26))],
)
def test_la_fecha_que_trae_el_log_le_gana_a_la_del_nombre(fixture: str, fecha: datetime) -> None:
    assert _crash(_fixture(fixture), nombre="crash-2020-01-01-01-01-01.log").fecha == fecha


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


@pytest.mark.parametrize(("fixture", "seccion"), [(_CL_15, "PLUGINS:"), (_TW, "PLUGINS:"), (_NSF, "Game plugins (7)")])
def test_un_log_sin_lista_de_plugins_es_truncado(fixture: str, seccion: str) -> None:
    lineas = _fixture(fixture).split("\n")

    lectura = _leer("\n".join(lineas[: lineas.index(seccion)]))

    assert lectura.motivo is MotivoInconcluso.TRUNCADO
    assert lectura.detalle
    assert lectura.crash is not None, "lo que sí se leyó sirve como evidencia"
    assert lectura.crash.excepcion.modulo


@pytest.mark.parametrize("fixture", _TODOS)
def test_cortado_en_cualquier_punto_nunca_se_da_por_bueno(fixture: str) -> None:
    contenido = _fixture(fixture).rstrip("}\n")
    lineas = contenido.split("\n")
    # Línea por línea en todo el archivo, y letra por letra en el final de la lista de plugins.
    cortes = ["\n".join(lineas[:n]) for n in range(len(lineas))] + [contenido[:-n] for n in range(1, 60)]

    assert _leer(contenido).motivo is None
    assert [corte[-40:] for corte in cortes if _leer(corte).motivo is None] == []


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

    assert len(_crash(contenido).plugins) == 14
    assert _leer(contenido.rstrip("\n")[:-2]).motivo is MotivoInconcluso.TRUNCADO


def test_sin_una_cuenta_legible_cada_renglon_tiene_que_ser_un_plugin() -> None:
    """Si se saltea una cuenta rota, una lista cortada en un fin de línea pasa por completa."""
    contenido = _fixture(_CL_15).replace("\tLight: 2\t", "\tLight: ?\t")

    assert _leer(contenido).motivo is MotivoInconcluso.TRUNCADO


def test_acepta_la_lista_de_plugins_numerada_en_decimal() -> None:
    """De los plugins comunes solo vi los primeros diez, donde las dos bases dicen lo mismo."""
    contenido = _fixture(_CL_15).replace("[ A]", "[10]").replace("[ B]", "[11]")

    assert [p.indice for p in _crash(contenido).plugins[10:12]] == [10, 11]


def test_el_nombre_del_plugin_no_arrastra_lo_que_siga_en_la_linea() -> None:
    contenido = _fixture(_CL_15)

    assert _crash(contenido.replace("Siete.esp", "Siete.esp [falta un master]")).plugins[7].nombre == "Siete.esp"
    assert _leer(contenido.replace("Siete.esp", "Siete.espada")).motivo is MotivoInconcluso.TRUNCADO


def test_un_crash_antes_de_cargar_los_plugins_es_un_log_completo() -> None:
    contenido = _fixture(_TW)
    vacia = contenido[: contenido.index("PLUGINS:\n\tLight")] + "PLUGINS:\n\tLight: 0\tRegular: 0\tTotal: 0\n"

    assert _crash(vacia).plugins == ()


@pytest.mark.parametrize(
    ("encabezado", "con_sangria"),
    [("RECENT THINGS (3):", True), ("RECENT THINGS:", False), ("Loaded models - last 3", True)],
)
@pytest.mark.parametrize("fixture", _TODOS)
def test_una_seccion_desconocida_no_ensucia_a_las_conocidas(fixture: str, encabezado: str, con_sangria: bool) -> None:
    """Crash Logger suma secciones en cada versión: se saltean enteras."""
    contenido = _fixture(fixture)
    nueva = f'\n{encabezado}\n\tFormID: 0x12345678\n\t[ 3] Otro.esp\n\t[RSP+1] 0x1 (NiNode*)\n\t"meshes\\\\z.nif"\n\n'
    if not con_sangria:
        contenido, nueva = ("\n".join(linea.strip() for linea in t.split("\n")) for t in (contenido, nueva))
    esperado = _crash(contenido)

    for seccion in ("\nREGISTERS:", "\nSTACK:", "\nMODULES:", "\nPLUGINS:", "\nStack\n", "\nGame plugins"):
        if seccion in contenido:
            crash = _crash(contenido.replace(seccion, nueva + seccion.lstrip("\n"), 1))
            assert [(o.tipo, o.form_id) for o in crash.objetos] == [(o.tipo, o.form_id) for o in esperado.objetos]
            assert [r.ruta for r in crash.rutas] == [r.ruta for r in esperado.rutas]
            assert crash.plugins == esperado.plugins


def test_no_depende_de_la_sangria() -> None:
    """No pude ver un log real byte a byte: si la sangría no es la que espero, las secciones se leen igual."""
    contenido = _fixture(_CL_15)
    sin_sangria = "\n".join(linea.lstrip("\t") for linea in contenido.split("\n"))
    esperado = _crash(contenido)

    crash = _crash(sin_sangria)

    assert crash.plugins == esperado.plugins
    assert crash.dlls_de_skse == esperado.dlls_de_skse
    assert crash.pila == esperado.pila
    assert [(o.tipo, o.form_id) for o in crash.objetos] == [(o.tipo, o.form_id) for o in esperado.objetos]


def test_avisa_cuando_deja_evidencia_afuera(monkeypatch: pytest.MonkeyPatch) -> None:
    contenido = _fixture(_CL_15)
    monkeypatch.setattr(formatos, "TOPE_DE_OBJETOS", 2)
    con_menos_objetos = _crash(contenido)
    monkeypatch.undo()
    monkeypatch.setattr(formatos, "TOPE_DE_RUTAS", 1)
    con_menos_rutas = _crash(contenido)

    assert (len(con_menos_objetos.objetos), con_menos_objetos.recortado) == (2, True)
    assert (len(con_menos_rutas.rutas), con_menos_rutas.recortado) == (1, True)
