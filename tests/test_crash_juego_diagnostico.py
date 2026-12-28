"""PR-2b de crash_juego: por qué se cerró Skyrim, con cuánta confianza y cuándo no se puede decir.

Señalar un mod sin pruebas manda al usuario a romper algo que andaba. Por eso se enumeran los motivos para no señalar a nadie, y cada
regla se prueba con un log entero en el disco contra un perfil de MO2.
"""

from __future__ import annotations

import os
import pathlib
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pydantic
import pytest

from sky_claw.aislamiento import ENV_PERFIL_AISLADO
from sky_claw.local.crash_juego import fuentes, leer_crash_log, leer_skse_log, reglas
from sky_claw.local.crash_juego.diagnostico import CausaDeCrash, Confianza, DiagnosticoDeCrash, Lugar
from sky_claw.local.crash_juego.modelos import CrashLog, Logger, MotivoInconcluso
from sky_claw.local.crash_juego.servicio import diagnosticar_crash
from sky_claw.local.mo2.plugin_sources import OFFICIAL_MASTERS
from tests._instancia_de_mo2 import InstanciaDeMO2
from tests._symlink_guard import symlink_guard
from tests.test_crash_juego_formatos import _CL_20, _NSF, _TODOS, _TW, CORTES_QUE_NO_SE_VEN, en_la_pila

_FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "crash_juego"

#: Hora local, como la escriben los loggers. Es la que traen adentro las fixtures que la traen.
_CUANDO = datetime(2026, 2, 27, 12, 7, 45)
_CUANDO_DE_NSF = datetime(2024, 2, 7, 12, 7, 26)

_HUD = {"Ejemplo HUD": ("SKSE/Plugins/EjemploHUD.dll",)}
_OTRO = {"Otro Mod": ("SKSE/Plugins/OtroMod.dll",)}
_ICONOS = {"Ejemplo Iconos": ("SKSE/Plugins/EjemploIconos.dll",)}
_FAROS = {"Faros de Ejemplo": ("Scripts/Ejemplo_Faro.pex", "Scripts/Ejemplo_LuzEffect.pex")}

#: Cambio para el log de Trainwreck: saca de la pila a la única DLL de un mod.
_TW_SIN_PILA = {"    [1 ] 0x7FFB30022222 EjemploIconos.dll+0022222\n": ""}

#: Cambios para el log ``crash_logger_1_20``, que tiene a ``OtroMod.dll`` en la pila y a un parche en uso.
_SIN_PILA = {"\t[ 1][S] 0x7FFB20011111          OtroMod.dll+0011111\n": ""}
_SIN_OBJETOS = {"(Ejemplo - Frescos ESL patch.esp)": "(Skyrim.esm)", 'File: "Ejemplo - Frescos ESL patch.esp"': ""}
_CON_OTRA_DLL = {
    "OtroMod.dll+0011111\n": "OtroMod.dll+0011111\n\t[ 2][S] 0x7FFB20022222          Tercero.dll+0022222\n",
    "\tOtroMod.dll v2.0\n": "\tOtroMod.dll v2.0\n\tTercero.dll v1.0\n",
}

_CARGADOR = "(BSScript::CompiledScriptLoader*)"
#: Por fixture, lo que hay que cambiarle para que falle ``SkyrimSE.exe`` y el log no señale a ningún mod por otra cosa.
_SIN_OTRAS_PISTAS: Mapping[str, Mapping[str, str]] = {
    _CL_20: {**_SIN_PILA, **_SIN_OBJETOS},
    _TW: _TW_SIN_PILA,
    _NSF: {"D6DDDA": "D6DDDB", "EjemploParche.esp`": "Skyrim.esm`", "EjemploNPC.esp <- ": ""},
}


def _cargando_scripts(fixture: str, *textos: str) -> dict[str, str]:
    """Skyrim se cerró dentro del cargador de scripts, con *textos* en la memoria."""
    valores = (_CARGADOR, *(f'(char*) "{texto}"' for texto in textos))
    return {**_SIN_OTRAS_PISTAS[fixture], **en_la_pila(fixture, *valores)}


class _Caso(InstanciaDeMO2):
    """Un crash recién ocurrido, con el perfil que el juego tenía cargado."""

    def __init__(self, raiz: pathlib.Path) -> None:
        super().__init__(raiz)
        self.documentos = raiz / "Documentos"
        self.skse = self.documentos / "My Games" / "Skyrim Special Edition" / "SKSE"
        self.skse.mkdir(parents=True)

    def log(
        self,
        fixture: str = "crash_logger_1_15",
        cuando: datetime = _CUANDO,
        *,
        en: pathlib.Path | None = None,
        cambios: Mapping[str, str] | None = None,
    ) -> pathlib.Path:
        texto = (_FIXTURES / f"{fixture}.txt").read_text(encoding="utf-8")
        for viejo, nuevo in (cambios or {}).items():
            assert viejo in texto
            texto = texto.replace(viejo, nuevo)
        carpeta = en or self.skse
        carpeta.mkdir(parents=True, exist_ok=True)
        return self.guardar(carpeta / f"crash-{cuando:%Y-%m-%d-%H-%M-%S}.log", texto, cuando)

    def guardar(self, ruta: pathlib.Path, texto: str, cuando: datetime) -> pathlib.Path:
        ruta.write_text(texto, encoding="utf-8")
        os.utime(ruta, (cuando.timestamp(), cuando.timestamp()))
        return ruta

    def skse_arranco(self, cuando: datetime) -> None:
        """*cuando* es hora local, como la del crash. SKSE la guarda en UTC."""
        ticks = (cuando.astimezone(UTC) - datetime(1601, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1) * 10
        self.guardar(
            self.skse / "skse64.log",
            f"SKSE64 runtime: initialize (version = 2.2.6 01064920 {ticks:016X}, os = 6.2 (9200))\ninit complete\n",
            cuando,
        )

    def perfil(self, crash: CrashLog, mods: Mapping[str, tuple[str, ...]]) -> None:
        """Activa *mods*, del que gana al que pierde, y otro con todo lo que el log nombra y ellos no traen."""
        plugins = [plugin.nombre for plugin in crash.plugins or ()]
        oficiales = [nombre for nombre in plugins if nombre in OFFICIAL_MASTERS]
        nombres = [nombre for nombre in plugins if nombre not in OFFICIAL_MASTERS]
        traidos = {archivo for archivos in mods.values() for archivo in archivos}
        demas = {*nombres, *(f"SKSE/Plugins/{dll.nombre}" for dll in crash.dlls_de_skse or ())} - traidos
        for nombre, archivos in {**mods, "Lo demás": tuple(demas)}.items():
            self.mod(nombre, *archivos)
        self.poner(self.carpetas.juego, *(f"Data/{nombre}" for nombre in oficiales))
        self.modlist(*(f"+{nombre}" for nombre in (*mods, "Lo demás")))
        self.plugins(*(f"*{nombre}" for nombre in nombres))

    def crash(
        self,
        fixture: str = "crash_logger_1_15",
        cuando: datetime = _CUANDO,
        *,
        mods: Mapping[str, tuple[str, ...]] | None = None,
        cambios: Mapping[str, str] | None = None,
    ) -> CrashLog:
        crash = leer_crash_log(self.log(fixture, cuando, cambios=cambios)).crash
        assert crash is not None
        self.perfil(crash, _HUD if mods is None else mods)
        self.skse_arranco(cuando - timedelta(hours=1))
        return crash

    def diagnosticar(self, crash_id: str | None = None) -> DiagnosticoDeCrash:
        resultado = diagnosticar_crash(documentos=self.documentos, carpetas=self.carpetas, crash_id=crash_id)
        assert self.raiz.name not in resultado.model_dump_json()  # ni entera ni en parte
        return resultado


@pytest.fixture
def caso(tmp_path: pathlib.Path) -> _Caso:
    return _Caso(tmp_path)


def _que_dice(resultado: DiagnosticoDeCrash) -> tuple[object, ...]:
    return resultado.confianza, resultado.causa, [(s.nombre, s.mod, s.lugar) for s in resultado.sospechosos]


# --- Quién fue -------------------------------------------------------------------------------------------------------


def test_culpa_al_mod_que_trae_la_dll_que_fallo(caso: _Caso) -> None:
    caso.crash()

    resultado = caso.diagnosticar()

    assert _que_dice(resultado) == (
        Confianza.MEDIUM,
        CausaDeCrash.DLL_DE_UN_MOD,
        [("EjemploHUD.dll", "Ejemplo HUD", Lugar.MOD)],
    )
    assert (resultado.success, resultado.message, resultado.motivo) == (True, "", None)
    assert "EjemploHUD.dll" in resultado.resumen
    assert "«Ejemplo HUD»" in resultado.resumen
    assert "Desactivá «Ejemplo HUD»" in resultado.guia[0]
    assert any("1.6.1170" in paso for paso in resultado.guia)
    [evidencia] = resultado.evidencia
    assert evidencia.linea == 4  # la de la excepción, para poder ir a verla


def test_si_dos_mods_traen_la_dll_apagar_uno_no_alcanza(caso: _Caso) -> None:
    caso.crash(mods={**_HUD, "HUD viejo": _HUD["Ejemplo HUD"]})

    resultado = caso.diagnosticar()

    assert _que_dice(resultado) == (
        Confianza.LOW,
        CausaDeCrash.DLL_DE_UN_MOD,
        [("EjemploHUD.dll", "Ejemplo HUD", Lugar.MOD)],
    )
    assert resultado.sospechosos[0].tambien_en == ("HUD viejo",)
    assert "Desactivá «Ejemplo HUD»" in resultado.guia[0]  # es la que usa el juego
    assert "«HUD viejo»" in resultado.guia[1]


def _mod_ilegible(caso: _Caso, nombre: str) -> None:
    caso.mod(nombre)
    (caso.carpetas.mods / nombre / "SKSE").symlink_to(caso.raiz, target_is_directory=True)


@symlink_guard
@pytest.mark.parametrize("mods", [("+Ilegible", "+Ejemplo HUD"), ("+Ejemplo HUD", "+Ilegible")], ids=["gana", "pierde"])
@pytest.mark.parametrize("modulo", ["EjemploHUD.dll", "nvwgf2umx.dll"])
def test_si_quedo_un_mod_sin_revisar_lo_dice_y_baja_la_confianza(
    caso: _Caso, modulo: str, mods: tuple[str, ...]
) -> None:
    """Ahí podría estar la DLL que de verdad se cargó, o la que se cargue cuando apaguen al otro."""
    caso.crash(cambios={"EjemploHUD.dll+0045678": f"{modulo}+0045678"})
    _mod_ilegible(caso, "Ilegible")
    caso.modlist(*mods, "+Lo demás")

    resultado = caso.diagnosticar()

    if modulo == "EjemploHUD.dll":
        assert (resultado.confianza, resultado.causa) == (Confianza.LOW, CausaDeCrash.DLL_DE_UN_MOD)
    else:  # Nadie la tiene, pero no se miró en todos: no se puede decir que sea de Windows.
        assert (resultado.motivo, resultado.sospechosos) == (MotivoInconcluso.SIN_SOSPECHOSO, ())
        assert "driver" not in " ".join((resultado.resumen, *resultado.guia))
    assert any("Ilegible" in evidencia.texto for evidencia in resultado.evidencia)


@pytest.mark.parametrize("cambios", [{}, {"\tEjemploHUD.dll v1.2.0.1\n": ""}], ids=["la_cargo_skse", "no_la_lista"])
def test_una_dll_que_no_aparece_no_es_de_afuera_si_no_se_pudo_mirar_todo(
    caso: _Caso, cambios: Mapping[str, str]
) -> None:
    """Puede estar en lo que no se miró, y más todavía si el log dice que la cargó SKSE."""
    caso.crash(mods={}, cambios=cambios)
    (caso.carpetas.mods / "Lo demás" / "SKSE" / "Plugins" / "EjemploHUD.dll").unlink(missing_ok=True)
    caso.carpetas.overwrite.rmdir()

    resultado = caso.diagnosticar()

    assert _que_dice(resultado) == (Confianza.INCONCLUSIVE, None, [])
    assert resultado.motivo is MotivoInconcluso.SIN_SOSPECHOSO
    assert "EjemploHUD.dll" in resultado.resumen


@symlink_guard
def test_si_no_pudo_revisar_muchos_mods_nombra_algunos_y_dice_cuantos_mas(caso: _Caso) -> None:
    caso.crash()
    ilegibles = [f"Ilegible {n}" for n in range(9)]
    for nombre in ilegibles:
        _mod_ilegible(caso, nombre)
    caso.modlist("+Ejemplo HUD", *(f"+{nombre}" for nombre in ilegibles), "+Lo demás")

    [_, sin_revisar] = caso.diagnosticar().evidencia

    assert sin_revisar.texto.count("Ilegible") == 5
    assert sin_revisar.texto.endswith(" y 4 más")


@pytest.mark.parametrize(
    ("carpeta", "archivo", "lugar", "confianza"),
    [
        ("overwrite", "SKSE/Plugins/EjemploHUD.dll", Lugar.OVERWRITE, Confianza.MEDIUM),
        ("juego", "Data/SKSE/Plugins/EjemploHUD.dll", Lugar.JUEGO, Confianza.MEDIUM),
        ("juego", "EjemploHUD.dll", Lugar.JUEGO, Confianza.MEDIUM),
        # Windows y el driver de video están afuera de todo lo que se puede mirar.
        ("juego", "otra_cosa.dll", Lugar.DESCONOCIDO, Confianza.LOW),
    ],
)
def test_una_dll_que_no_es_de_ningun_mod_no_se_le_carga_a_ninguno(
    caso: _Caso, carpeta: str, archivo: str, lugar: Lugar, confianza: Confianza
) -> None:
    caso.crash(mods={}, cambios={"\tEjemploHUD.dll v1.2.0.1\n": ""})
    caso.poner(getattr(caso.carpetas, carpeta), archivo)

    assert _que_dice(caso.diagnosticar()) == (
        confianza,
        CausaDeCrash.FUERA_DE_LOS_MODS,
        [("EjemploHUD.dll", None, lugar)],
    )


def test_si_fallo_el_driver_cuenta_tambien_que_estaba_usando(caso: _Caso) -> None:
    """Un driver puede fallar por la malla que le dieron."""
    caso.crash(mods={}, cambios={"EjemploHUD.dll+0045678": "nvwgf2umx.dll+0045678"})

    textos = [evidencia.texto for evidencia in caso.diagnosticar().evidencia]

    assert textos[1:] == ["Estaba usando BSFadeNode «skeleton.nif», de Skyrim.esm → EjemploNPC.esp"]


def test_no_manda_a_sacar_lo_que_vino_con_el_juego(caso: _Caso) -> None:
    """Sin ``steam_api64.dll`` Skyrim ni siquiera abre."""
    caso.crash(mods={}, cambios={"EjemploHUD.dll+0045678": "steam_api64.dll+0045678"})
    caso.poner(caso.carpetas.juego, "steam_api64.dll")

    resultado = caso.diagnosticar()

    assert resultado.sospechosos[0].lugar is Lugar.JUEGO
    assert "Si vino con el juego, dejalo donde está." in resultado.guia


def test_una_dll_que_skse_cargo_no_es_de_windows_aunque_no_aparezca(caso: _Caso) -> None:
    """El log no pudo escribir bien su nombre."""
    caso.crash(mods={}, cambios={"EjemploHUD.dll": "Ejemplo\ufffdHUD.dll"})
    dll = caso.carpetas.mods / "Lo demás" / "SKSE" / "Plugins" / "Ejemplo\ufffdHUD.dll"
    dll.rename(dll.with_name("EjemploÑHUD.dll"))

    resultado = caso.diagnosticar()

    assert _que_dice(resultado) == (
        Confianza.LOW,
        CausaDeCrash.FUERA_DE_LOS_MODS,
        [("Ejemplo\ufffdHUD.dll", None, Lugar.DESCONOCIDO)],
    )
    assert "Windows" not in resultado.resumen


@pytest.mark.parametrize(
    ("version", "causa"),
    [("1.5.97", CausaDeCrash.MEMORIA), ("1.6.1170", CausaDeCrash.MOD_EN_LA_PILA)],
)
def test_la_falta_de_memoria_se_reconoce_por_su_firma(caso: _Caso, version: str, causa: CausaDeCrash) -> None:
    """En otra versión del juego, el mismo offset es otro lugar."""
    caso.crash(
        "crash_logger_1_20",
        mods=_OTRO,
        cambios={"SkyrimSE.exe+051E253\tcmp": "SkyrimSE.exe+0D6DDDA\tcmp", "v1.6.1170": f"v{version}"},
    )

    resultado = caso.diagnosticar()

    assert resultado.causa is causa
    con_la_memoria = "Memoria en uso: 16.14 de 31.75 GB" in [evidencia.texto for evidencia in resultado.evidencia]
    assert con_la_memoria == (causa is CausaDeCrash.MEMORIA)


def test_por_falta_de_memoria_no_se_culpa_a_ningun_mod(caso: _Caso) -> None:
    caso.crash("net_script_framework_15", _CUANDO_DE_NSF, mods={})

    assert _que_dice(caso.diagnosticar()) == (Confianza.MEDIUM, CausaDeCrash.MEMORIA, [])


def test_las_firmas_conocidas_estan_congeladas() -> None:
    """La misma función tiene otro offset en cada versión del juego. Agregar una exige su fuente en el ADR 0021."""
    assert {("1.5.97", 0xD6DDDA)} == reglas.FIRMAS_DE_MEMORIA


def test_el_mod_que_solo_aparece_en_la_pila_es_una_pista_y_no_un_culpable(caso: _Caso) -> None:
    caso.crash("crash_logger_1_20", mods=_OTRO)

    resultado = caso.diagnosticar()

    assert _que_dice(resultado) == (
        Confianza.LOW,
        CausaDeCrash.MOD_EN_LA_PILA,
        [("OtroMod.dll", "Otro Mod", Lugar.MOD)],
    )
    assert len(resultado.evidencia) == 2  # dónde falló y la pista: a este log no le falta nada


@pytest.mark.parametrize(
    ("donde", "en_la_lista"),
    [("mods/Lo demás/SKSE/Plugins", False), ("overwrite/SKSE/Plugins", False), ("juego/Data/SKSE/Plugins", True)],
)
def test_una_dll_de_la_pila_es_de_un_mod_si_la_trae_uno_o_si_la_cargo_skse(
    caso: _Caso, donde: str, en_la_lista: bool
) -> None:
    """.NET Script Framework no dice cuáles cargó SKSE."""
    caso.crash("crash_logger_1_20", mods={}, cambios={} if en_la_lista else {"\tOtroMod.dll v2.0\n": ""})
    (caso.carpetas.mods / "Lo demás" / "SKSE" / "Plugins" / "OtroMod.dll").unlink(missing_ok=True)
    raiz = {"mods": caso.carpetas.mods, "overwrite": caso.carpetas.overwrite, "juego": caso.carpetas.juego}
    carpeta, _, resto = donde.partition("/")
    caso.poner(raiz[carpeta], f"{resto}/OtroMod.dll")

    assert caso.diagnosticar().causa is CausaDeCrash.MOD_EN_LA_PILA


def test_windows_fallo_pero_la_pista_es_quien_lo_llamo(caso: _Caso) -> None:
    caso.crash("crash_logger_1_20", mods=_OTRO, cambios={"SkyrimSE.exe+051E253\tcmp": "KERNELBASE.dll+002C1B9\tcmp"})

    assert _que_dice(caso.diagnosticar())[:2] == (Confianza.LOW, CausaDeCrash.MOD_EN_LA_PILA)


def test_dos_mods_en_la_pila_empatan(caso: _Caso) -> None:
    caso.crash(
        "crash_logger_1_20",
        mods={**_OTRO, "Tercero": ("SKSE/Plugins/Tercero.dll",)},
        cambios=_CON_OTRA_DLL,
    )

    resultado = caso.diagnosticar()

    assert resultado.motivo is MotivoInconcluso.VARIOS_SOSPECHOSOS
    assert _que_dice(resultado) == (
        Confianza.INCONCLUSIVE,
        None,
        [("OtroMod.dll", "Otro Mod", Lugar.MOD), ("Tercero.dll", "Tercero", Lugar.MOD)],
    )
    assert "«Otro Mod», «Tercero»" in resultado.resumen


def test_con_muchos_sospechosos_nombra_algunos_y_dice_cuantos_son(caso: _Caso) -> None:
    dlls = [f"Mod{n}.dll" for n in range(7)]
    caso.crash(
        "crash_logger_1_20",
        mods={f"Mod {n}": (f"SKSE/Plugins/{dll}",) for n, dll in enumerate(dlls)},
        cambios={
            "\t[ 1][S] 0x7FFB20011111          OtroMod.dll+0011111\n": "".join(
                f"\t[ {n + 1}][S] 0x7FFB20011111          {dll}+0011111\n" for n, dll in enumerate(dlls)
            ),
            "\tOtroMod.dll v2.0\n": "".join(f"\t{dll} v2.0\n" for dll in dlls),
        },
    )

    resultado = caso.diagnosticar()

    assert [sospechoso.nombre for sospechoso in resultado.sospechosos] == dlls[:5]
    assert "7 sospechosos" in resultado.resumen


def test_dos_dll_del_mismo_mod_no_empatan(caso: _Caso) -> None:
    caso.crash(
        "crash_logger_1_20",
        mods={"Otro Mod": ("SKSE/Plugins/OtroMod.dll", "SKSE/Plugins/Tercero.dll")},
        cambios=_CON_OTRA_DLL,
    )

    assert _que_dice(caso.diagnosticar())[1:] == (
        CausaDeCrash.MOD_EN_LA_PILA,
        [("OtroMod.dll", "Otro Mod", Lugar.MOD)],
    )


def test_sin_dll_sospechosa_la_pista_es_lo_que_el_juego_estaba_usando(caso: _Caso) -> None:
    caso.crash("crash_logger_1_20", mods={"Frescos": ("Ejemplo - Frescos ESL patch.esp",)}, cambios=_SIN_PILA)

    assert _que_dice(caso.diagnosticar()) == (
        Confianza.LOW,
        CausaDeCrash.EN_USO,
        [("Ejemplo - Frescos ESL patch.esp", "Frescos", Lugar.MOD)],
    )


def test_a_la_pila_se_recurre_solo_si_no_hay_nada_mas_cerca(caso: _Caso) -> None:
    """En la pila quedan restos de lo que el juego hizo antes."""
    parche = "Ejemplo - Frescos ESL patch.esp"
    con_restos = {
        **_SIN_PILA,
        "\t\tFormType: Cell (60)\n": "\t\tFormType: Cell (60)\n\t[RSP+500 ] 0x1E5A0B00500       (TESObjectREFR*)\n"
        '\t\tFile: "Restos.esp"\n\t\tFormID: 0xFE001001\n\t\tFormType: Reference (61)\n',
        "Light: 1\tRegular: 5\tTotal: 6": "Light: 2\tRegular: 5\tTotal: 7",
        f"[FE:  0] {parche}": f"[FE:  0] {parche}\n\t[FE:  1] Restos.esp",
    }
    caso.crash("crash_logger_1_20", mods={"Restos": ("Restos.esp",)}, cambios=con_restos)
    assert [sospechoso.nombre for sospechoso in caso.diagnosticar().sospechosos] == [parche]

    caso.log("crash_logger_1_20", cambios={**con_restos, **_SIN_OBJETOS})
    assert [sospechoso.nombre for sospechoso in caso.diagnosticar().sospechosos] == ["Restos.esp"]


def test_el_archivo_que_estaba_usando_tambien_es_una_pista(caso: _Caso) -> None:
    caso.crash(
        "trainwreck_1_4",
        mods={"Cascos": ("meshes/armor/ejemplo/casco_0.nif",)},
        cambios={
            **_TW_SIN_PILA,
            '(char*) "\\x07"': '(char*) "data\\\\MESHES\\\\armor\\\\ejemplo\\\\casco_0.nif"',
        },
    )

    assert _que_dice(caso.diagnosticar())[1:] == (
        CausaDeCrash.EN_USO,
        [("meshes/armor/ejemplo/casco_0.nif", "Cascos", Lugar.MOD)],
    )


def test_si_usaba_un_archivo_de_un_mod_apagado_lo_cuenta_y_no_lo_acusa(caso: _Caso) -> None:
    """No prueba que lo apagaron después: el juego pudo leer ese archivo de un ``.bsa``, que no se mira."""
    casco = "Meshes/Armor/Ejemplo/casco_0.nif"
    caso.crash(mods={"Cascos": (casco,)}, cambios={"EjemploHUD.dll+0045678": "SkyrimSE.exe+0045678"})
    assert "Cascos" in {sospechoso.mod for sospechoso in caso.diagnosticar().sospechosos}
    caso.modlist("-Cascos", "+Lo demás")

    resultado = caso.diagnosticar()

    assert [sospechoso.mod for sospechoso in resultado.sospechosos] == ["Lo demás"]
    assert "Usaba archivos que están en mods desactivados: Cascos" in [e.texto for e in resultado.evidencia]


def test_una_pista_que_no_esta_en_un_mod_no_manda_a_desactivar_ninguno(caso: _Caso) -> None:
    caso.crash("crash_logger_1_20", mods={})
    (caso.carpetas.mods / "Lo demás" / "SKSE" / "Plugins" / "OtroMod.dll").unlink()
    caso.poner(caso.carpetas.overwrite, "SKSE/Plugins/OtroMod.dll")

    resultado = caso.diagnosticar()

    assert _que_dice(resultado)[1:] == (
        CausaDeCrash.MOD_EN_LA_PILA,
        [("OtroMod.dll", None, Lugar.OVERWRITE)],
    )
    assert "OtroMod.dll" in resultado.guia[0]


@pytest.mark.parametrize("form_id", ["00000007", "00000014", "0000003C"])
def test_lo_que_esta_en_todos_los_crashes_no_es_una_pista(caso: _Caso, form_id: str) -> None:
    """El jugador y el mundo: si contaran, cualquier mod que los edite sería sospechoso siempre."""
    caso.crash(
        "net_script_framework_15",
        _CUANDO_DE_NSF,
        mods={},
        cambios={"D6DDDA": "D6DDDB", "FormId: 00000007": f"FormId: {form_id}"},
    )

    resultado = caso.diagnosticar()

    assert [sospechoso.nombre for sospechoso in resultado.sospechosos] == ["EjemploParche.esp"]


def test_un_master_oficial_no_es_una_pista_aunque_este_en_un_mod(caso: _Caso) -> None:
    """Es común guardar en un mod los que se limpiaron con xEdit."""
    caso.crash(
        "crash_logger_1_20",
        mods={"Masters limpios": ("Update.esm",)},
        cambios={
            **_SIN_PILA,
            "(Ejemplo - Frescos ESL patch.esp)": "(Update.esm)",
            'File: "Ejemplo - Frescos ESL patch.esp"': 'File: "Update.esm"',
        },
    )

    assert caso.diagnosticar().motivo is MotivoInconcluso.SIN_SOSPECHOSO


def test_lo_que_el_juego_trae_en_su_carpeta_no_es_una_pista(caso: _Caso) -> None:
    """Desde la versión 1.6, Skyrim viene con contenido de Creation Club: tampoco es un mod."""
    plugin = "Ejemplo - Frescos ESL patch.esp"
    caso.crash("crash_logger_1_20", mods={}, cambios=_SIN_PILA)
    (caso.carpetas.mods / "Lo demás" / plugin).rename(caso.carpetas.juego / "Data" / plugin)

    assert caso.diagnosticar().motivo is MotivoInconcluso.SIN_SOSPECHOSO


#: Cómo llegar a cada cosa que las reglas pueden contestar: el log, qué cambiarle, los mods que trae y cuál se apagó después.
_RESPUESTAS: Mapping[CausaDeCrash | MotivoInconcluso, tuple[str, Mapping[str, str], Mapping[str, tuple[str, ...]], str]]
_RESPUESTAS = {
    CausaDeCrash.DLL_DE_UN_MOD: ("crash_logger_1_15", {}, _HUD, ""),
    CausaDeCrash.FUERA_DE_LOS_MODS: ("crash_logger_1_15", {"EjemploHUD.dll+0045678": "nvwgf2umx.dll+0045678"}, {}, ""),
    CausaDeCrash.MEMORIA: (
        "crash_logger_1_20",
        {"SkyrimSE.exe+051E253\tcmp": "SkyrimSE.exe+0D6DDDA\tcmp", "v1.6.1170": "v1.5.97"},
        {},
        "",
    ),
    CausaDeCrash.MOD_EN_LA_PILA: ("crash_logger_1_20", {}, _OTRO, ""),
    CausaDeCrash.SCRIPT: (_CL_20, _cargando_scripts(_CL_20, "ejemplo_faro"), _FAROS, ""),
    CausaDeCrash.EN_USO: ("crash_logger_1_20", _SIN_PILA, {}, ""),
    MotivoInconcluso.VARIOS_SOSPECHOSOS: (
        "crash_logger_1_20",
        _CON_OTRA_DLL,
        {**_OTRO, "Tercero": ("SKSE/Plugins/Tercero.dll",)},
        "",
    ),
    MotivoInconcluso.SIN_SOSPECHOSO: ("crash_logger_1_20", {**_SIN_PILA, **_SIN_OBJETOS}, {}, ""),
    MotivoInconcluso.PERFIL_DISTINTO: ("crash_logger_1_20", {"\tOtroMod.dll v2.0\n": ""}, _OTRO, "Otro Mod"),
}


@pytest.mark.parametrize("respuesta", _RESPUESTAS)
def test_si_no_se_pudo_mirar_todo_lo_dice_cualquier_respuesta(
    caso: _Caso, respuesta: CausaDeCrash | MotivoInconcluso
) -> None:
    """Que un mod no figure no prueba que no estaba. La falta de memoria no depende de los mods."""
    fixture, cambios, mods, apagado = _RESPUESTAS[respuesta]
    caso.crash(fixture, mods=mods, cambios={**cambios, "GeForce": "\0"})
    caso.modlist(*(f"{'-' if nombre == apagado else '+'}{nombre}" for nombre in (*mods, "Lo demás")))
    caso.carpetas.overwrite.rmdir()

    resultado = caso.diagnosticar()

    if respuesta is CausaDeCrash.FUERA_DE_LOS_MODS:
        respuesta = MotivoInconcluso.SIN_SOSPECHOSO  # la DLL podría estar en lo que no se pudo mirar
    assert (resultado.causa or resultado.motivo) is respuesta
    avisos = [e.texto for e in resultado.evidencia if e.texto.startswith(("Al log le falta", "No pude revisar"))]
    assert avisos == (
        []
        if respuesta is CausaDeCrash.MEMORIA
        else [
            "Al log le falta una parte: puede haber otros sospechosos",
            "No pude revisar por completo: la carpeta Overwrite de Mod Organizer 2",
        ]
    )


@pytest.mark.parametrize("respuesta", _RESPUESTAS)
def test_si_la_confianza_baja_por_no_saber_de_la_partida_tambien_dice_lo_que_falta(
    caso: _Caso, respuesta: CausaDeCrash | MotivoInconcluso
) -> None:
    """La regla llegó a ``MEDIUM``, pero la respuesta no: cuenta con qué confianza sale."""
    fixture, cambios, mods, apagado = _RESPUESTAS[respuesta]
    caso.crash(fixture, mods=mods, cambios={**cambios, "GeForce": "\0"})
    caso.modlist(*(f"{'-' if nombre == apagado else '+'}{nombre}" for nombre in (*mods, "Lo demás")))
    (caso.skse / "skse64.log").unlink()

    resultado = caso.diagnosticar()

    assert (resultado.causa or resultado.motivo) is respuesta
    assert resultado.confianza is not Confianza.MEDIUM
    assert "Al log le falta una parte: puede haber otros sospechosos" in [e.texto for e in resultado.evidencia]


def test_la_lista_de_respuestas_esta_completa() -> None:
    """Una causa nueva tiene que pasar por las pruebas de arriba."""
    assert set(_RESPUESTAS) == {
        *CausaDeCrash,
        MotivoInconcluso.VARIOS_SOSPECHOSOS,
        MotivoInconcluso.SIN_SOSPECHOSO,
        MotivoInconcluso.PERFIL_DISTINTO,
    }


def test_de_un_objeto_cuenta_quienes_lo_tocaron(caso: _Caso) -> None:
    """El que gana puede ser un parche que solo junta lo de otros."""
    caso.crash("crash_logger_1_15", mods={}, cambios={"EjemploHUD.dll+0045678": "SkyrimSE.exe+0045678"})

    texto = " ".join(evidencia.texto for evidencia in caso.diagnosticar().evidencia)

    assert "Skyrim.esm → EjemploNPC.esp" in texto


def test_lo_que_trae_el_juego_no_es_sospechoso(caso: _Caso) -> None:
    caso.crash("trainwreck_1_4", mods={}, cambios=_TW_SIN_PILA)

    resultado = caso.diagnosticar()

    assert resultado.motivo is MotivoInconcluso.SIN_SOSPECHOSO
    assert _que_dice(resultado) == (Confianza.INCONCLUSIVE, None, [])


# --- Se cerró al cargar un script -------------------------------------------------------------------------------------

_POR_FIXTURE = {_CL_20: _CUANDO, _TW: _CUANDO, _NSF: _CUANDO_DE_NSF}


@pytest.mark.parametrize("fixture", _POR_FIXTURE)
def test_si_se_cerro_al_cargar_un_script_nombra_al_mod_que_lo_trae(caso: _Caso, fixture: str) -> None:
    """Con cada logger. Los tres nombres son del mismo mod, así que no hay empate."""
    textos = ("ejemplo_faro", "un texto cualquiera", "Ejemplo_Faro.psc", "Ejemplo_LuzEffect", "ActiveMagicEffect")
    cambios = _cargando_scripts(fixture, *textos)
    mods = {**_FAROS, "SKSE": ("Scripts/skse.pex", "Scripts/activemagiceffect.pex")}
    caso.crash(fixture, _POR_FIXTURE[fixture], mods=mods, cambios=cambios)

    resultado = caso.diagnosticar()

    assert _que_dice(resultado) == (
        Confianza.LOW,
        CausaDeCrash.SCRIPT,
        [("ejemplo_faro.pex", "Faros de Ejemplo", Lugar.MOD)],
    )
    assert "mientras cargaba ejemplo_faro.pex, del mod «Faros de Ejemplo»" in resultado.resumen
    assert "Es una pista, no una prueba." in resultado.resumen
    assert "Desactivá «Faros de Ejemplo»" in resultado.guia[0]
    assert "reinstal" in " ".join(resultado.guia)
    log = (caso.skse / f"crash-{_POR_FIXTURE[fixture]:%Y-%m-%d-%H-%M-%S}.log").read_text(encoding="utf-8")
    assert resultado.evidencia[1].linea is not None
    assert '"ejemplo_faro"' in log.split("\n")[resultado.evidencia[1].linea - 1]


@pytest.mark.parametrize("fixture", _POR_FIXTURE)
@pytest.mark.parametrize("extension", ["", ".psc"])
@pytest.mark.parametrize(
    ("donde", "archivos"),
    [
        ("juego", ("Data/Scripts/Ejemplo_Faro.pex",)),
        ("mods", ("SKSE/Scripts/skse.pex", "SKSE/Scripts/Ejemplo_Faro.pex")),
        ("mods", ("Faros de Ejemplo/Faros.bsa",)),
        ("mods", ()),
    ],
    ids=["del_juego", "de_skse", "en_un_bsa", "de_nadie"],
)
def test_si_no_se_sabe_de_que_mod_es_el_script_no_culpa_a_nadie(
    caso: _Caso, fixture: str, extension: str, donde: str, archivos: tuple[str, ...]
) -> None:
    caso.crash(
        fixture,
        _POR_FIXTURE[fixture],
        mods={"SKSE": (), "Faros de Ejemplo": ()},
        cambios=_cargando_scripts(fixture, f"Ejemplo_Faro{extension}"),
    )
    caso.poner(getattr(caso.carpetas, donde), *archivos)

    resultado = caso.diagnosticar()

    assert _que_dice(resultado) == (Confianza.INCONCLUSIVE, None, [])
    assert resultado.motivo is MotivoInconcluso.SIN_SOSPECHOSO
    assert "mientras cargaba un script, y no pude saber de qué mod es" in resultado.resumen
    # Un nombre suelto puede ser cualquier texto. Con extensión es un script: sirve para buscarlo a mano.
    es_de_base = donde == "juego" or "skse.pex" in " ".join(archivos)
    lo_nombra = any("Ejemplo_Faro.pex" in e.texto and ".bsa" in e.texto for e in resultado.evidencia)
    assert lo_nombra is (bool(extension) and not es_de_base)


def test_scripts_de_mods_distintos_empatan(caso: _Caso) -> None:
    caso.crash(
        _CL_20,
        mods={**_FAROS, "Otro Faro": ("Scripts/Otro_Faro.pex",)},
        cambios=_cargando_scripts(_CL_20, "Ejemplo_Faro.psc", "Otro_Faro.psc"),
    )

    resultado = caso.diagnosticar()

    assert (resultado.confianza, resultado.motivo) == (Confianza.INCONCLUSIVE, MotivoInconcluso.VARIOS_SOSPECHOSOS)
    assert [sospechoso.mod for sospechoso in resultado.sospechosos] == ["Faros de Ejemplo", "Otro Faro"]


def test_si_ademas_nombra_un_script_que_no_encontro_tambien_lo_cuenta(caso: _Caso) -> None:
    """El culpable podría ser ese, y con señalar al que sí encontró parecería que no hay otro."""
    cambios = _cargando_scripts(_CL_20, "ejemplo_faro", "Ejemplo_Empaquetado.psc")
    caso.crash(_CL_20, mods=_FAROS, cambios=cambios)

    resultado = caso.diagnosticar()

    assert resultado.causa is CausaDeCrash.SCRIPT
    assert any("Ejemplo_Empaquetado.pex" in e.texto and ".bsa" in e.texto for e in resultado.evidencia)


@pytest.mark.parametrize("es_del_mismo", [True, False])
def test_el_script_no_tapa_a_la_dll_que_estaba_trabajando(caso: _Caso, es_del_mismo: bool) -> None:
    """Las dos cosas pasaban a la vez: si son de mods distintos, elegir una sería esconder la otra."""
    scripts = next(iter(_FAROS.values()))
    mods = {"Otro Mod": (*_OTRO["Otro Mod"], *scripts)} if es_del_mismo else {**_OTRO, **_FAROS}
    caso.crash(_CL_20, mods=mods, cambios={**_SIN_OBJETOS, **en_la_pila(_CL_20, _CARGADOR, '(char*) "ejemplo_faro"')})

    resultado = caso.diagnosticar()

    if es_del_mismo:
        assert _que_dice(resultado)[1:] == (CausaDeCrash.SCRIPT, [("ejemplo_faro.pex", "Otro Mod", Lugar.MOD)])
    else:
        assert resultado.motivo is MotivoInconcluso.VARIOS_SOSPECHOSOS
        assert [sospechoso.mod for sospechoso in resultado.sospechosos] == ["Faros de Ejemplo", "Otro Mod"]


@pytest.mark.parametrize("se_sabe_de_quien_es", [True, False])
def test_si_fallo_windows_mientras_cargaba_un_script_no_es_del_driver(caso: _Caso, se_sabe_de_quien_es: bool) -> None:
    """Para copiar texto o pedir memoria, Skyrim llama a Windows: el que falla es ese módulo."""
    cambios = {**_cargando_scripts(_CL_20, "ejemplo_faro"), "SkyrimSE.exe+051E253\tcmp": "ntdll.dll+002C1B9\tcmp"}
    caso.crash(_CL_20, mods=_FAROS if se_sabe_de_quien_es else {}, cambios=cambios)

    resultado = caso.diagnosticar()

    esperada = CausaDeCrash.SCRIPT if se_sabe_de_quien_es else MotivoInconcluso.SIN_SOSPECHOSO
    assert (resultado.causa or resultado.motivo) is esperada
    assert "driver" not in " ".join((resultado.resumen, *resultado.guia))


def test_si_fallo_la_dll_de_un_mod_el_script_no_cambia_nada(caso: _Caso) -> None:
    """Dónde falló es un dato; el script, una pista."""
    caso.crash(mods={**_HUD, **_FAROS}, cambios=en_la_pila("crash_logger_1_15", _CARGADOR, '(char*) "ejemplo_faro"'))

    assert _que_dice(caso.diagnosticar())[:2] == (Confianza.MEDIUM, CausaDeCrash.DLL_DE_UN_MOD)


def test_lo_que_ademas_estaba_en_uso_se_cuenta_y_no_se_acusa(caso: _Caso) -> None:
    """Estar cerca no explica un script que no se pudo cargar."""
    cambios = {**_SIN_PILA, **en_la_pila(_CL_20, _CARGADOR, '(char*) "Ejemplo_Faro.psc"')}
    caso.crash(_CL_20, mods={"Frescos": ("Ejemplo - Frescos ESL patch.esp",)}, cambios=cambios)

    resultado = caso.diagnosticar()

    assert (resultado.motivo, resultado.sospechosos) == (MotivoInconcluso.SIN_SOSPECHOSO, ())
    assert any(e.texto.startswith("Estaba usando TESObjectREFR") for e in resultado.evidencia)


def test_fuera_del_cargador_el_nombre_de_un_script_no_es_una_pista(caso: _Caso) -> None:
    cambios = {**_SIN_OTRAS_PISTAS[_CL_20], **en_la_pila(_CL_20, '(char*) "Ejemplo_Faro.psc"')}
    caso.crash(_CL_20, mods=_FAROS, cambios=cambios)

    resultado = caso.diagnosticar()

    assert (resultado.motivo, resultado.sospechosos) == (MotivoInconcluso.SIN_SOSPECHOSO, ())
    assert "script" not in resultado.model_dump_json()


def test_si_el_script_es_de_un_mod_apagado_lo_cuenta_y_no_lo_acusa(caso: _Caso) -> None:
    """Puede ser que lo apagaron después o que el juego lo leyó del ``.bsa`` de otro."""
    caso.crash(_CL_20, mods=_FAROS, cambios=_cargando_scripts(_CL_20, "Ejemplo_Faro.psc"))
    caso.modlist("-Faros de Ejemplo", "+Lo demás")

    resultado = caso.diagnosticar()

    assert (resultado.motivo, resultado.sospechosos) == (MotivoInconcluso.SIN_SOSPECHOSO, ())
    assert "Usaba archivos que están en mods desactivados: Faros de Ejemplo" in [e.texto for e in resultado.evidencia]


def test_si_otro_mod_trae_el_mismo_script_apagar_uno_no_alcanza(caso: _Caso) -> None:
    mods = {**_FAROS, "Parche de los faros": ("Scripts/Ejemplo_Faro.pex",)}
    caso.crash(_CL_20, mods=mods, cambios=_cargando_scripts(_CL_20, "ejemplo_faro"))

    resultado = caso.diagnosticar()

    assert resultado.sospechosos[0].tambien_en == ("Parche de los faros",)
    assert "el mismo script: «Parche de los faros»" in resultado.guia[1]


# --- Un log que no dice qué plugins había ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cambios", "confianza", "causa", "sospechosos"),
    [
        (
            {"at 0x7FF7674B1F22 SkyrimSE.exe+0CE9843": "at 0x7FFB30022222 EjemploIconos.dll+0022222"},
            Confianza.MEDIUM,
            CausaDeCrash.DLL_DE_UN_MOD,
            [("EjemploIconos.dll", "Ejemplo Iconos", Lugar.MOD)],
        ),
        ({}, Confianza.LOW, CausaDeCrash.MOD_EN_LA_PILA, [("EjemploIconos.dll", "Ejemplo Iconos", Lugar.MOD)]),
        (_TW_SIN_PILA, Confianza.INCONCLUSIVE, None, []),
    ],
    ids=["fallo_su_dll", "su_dll_esta_en_la_pila", "sin_sospechoso"],
)
def test_con_trainwreck_contesta_con_lo_que_trae_y_dice_lo_que_no(
    caso: _Caso,
    cambios: Mapping[str, str],
    confianza: Confianza,
    causa: CausaDeCrash | None,
    sospechosos: list[tuple[str, str, Lugar]],
) -> None:
    """No lista los plugins. Si la DLL que falló es de un mod, no cambia nada; si no, el culpable puede ser uno de ellos."""
    caso.crash(_TW, mods=_ICONOS, cambios=cambios)

    resultado = caso.diagnosticar()

    assert _que_dice(resultado) == (confianza, causa, sospechosos)
    assert resultado.motivo is (None if causa else MotivoInconcluso.SIN_SOSPECHOSO)
    assert "Trainwreck no anota qué plugins" in " ".join(evidencia.texto for evidencia in resultado.evidencia)
    # Lo que se lee sin abrir el detalle: el resumen lo dice y la guía explica cómo saberlo la próxima.
    es_una_duda = confianza is not Confianza.MEDIUM
    assert ("Trainwreck no anota los plugins, así que no puedo saber si fue uno de ellos." in resultado.resumen) is (
        es_una_duda
    )
    assert any("Crash Logger SSE AE VR" in paso for paso in resultado.guia) is es_una_duda
    assert "antes de cargar" not in " ".join(evidencia.texto for evidencia in resultado.evidencia)


@pytest.mark.parametrize("fixture", _TODOS)
def test_solo_de_trainwreck_se_dice_que_no_anota_los_plugins(caso: _Caso, fixture: str) -> None:
    """El texto lo nombra: otro formato sin plugins necesita el suyo."""
    cuando = _CUANDO_DE_NSF if fixture == "net_script_framework_15" else _CUANDO
    crash = caso.crash(fixture, cuando, mods={})

    texto = caso.diagnosticar().model_dump_json()

    assert ("no anota" in texto) is (crash.plugins is None) is (crash.logger is Logger.TRAINWRECK)


@pytest.mark.parametrize("fixture", _TODOS)
def test_un_log_entero_tiene_respuesta_y_uno_cortado_no(caso: _Caso, fixture: str) -> None:
    """Con cada logger soportado: ni un formato que siempre parezca cortado, ni uno que nunca."""
    cuando = _CUANDO_DE_NSF if fixture == "net_script_framework_15" else _CUANDO
    caso.crash(fixture, cuando, mods={})
    entero = caso.diagnosticar()
    ruta = caso.skse / f"crash-{cuando:%Y-%m-%d-%H-%M-%S}.log"
    texto = ruta.read_text(encoding="utf-8")
    caso.guardar(ruta, texto[: len(texto) * 9 // 10], cuando)

    cortado = caso.diagnosticar()

    assert entero.motivo in (None, MotivoInconcluso.SIN_SOSPECHOSO, MotivoInconcluso.VARIOS_SOSPECHOSOS)
    assert (cortado.motivo, cortado.sospechosos) == (MotivoInconcluso.TRUNCADO, ())


@pytest.mark.parametrize("ahora", ["+", "-"], ids=["activado", "apagado_despues"])
@pytest.mark.parametrize("renglon", CORTES_QUE_NO_SE_VEN[_TW])
def test_lo_que_le_falta_al_final_de_un_log_de_trainwreck_lo_delata_el_perfil(
    caso: _Caso, renglon: str, ahora: str
) -> None:
    """El log cortado es igual a uno entero. Pero la que falta estaba cargada, y es de un mod."""
    caso.crash(_TW, mods={"Zonas": ("SKSE/Plugins/ZonasEjemplo.dll",), "Viaje": ("SKSE/Plugins/ViajeEjemplo.dll",)})
    caso.modlist(f"{ahora}Zonas", f"{ahora}Viaje", "+Lo demás")
    ruta = caso.skse / f"crash-{_CUANDO:%Y-%m-%d-%H-%M-%S}.log"
    texto = ruta.read_text(encoding="utf-8")
    cortado = texto[: texto.rindex(renglon) + len(renglon)] + "\n"
    caso.guardar(ruta, cortado, _CUANDO)
    assert leer_crash_log(ruta).motivo is None

    resultado = caso.diagnosticar()

    assert (resultado.motivo, resultado.sospechosos) == (MotivoInconcluso.TRUNCADO, ())
    assert "ZonasEjemplo.dll" in resultado.resumen
    assert resultado.crash is not None
    assert resultado.crash.donde == "SkyrimSE.exe+CE9843"


def test_una_dll_que_trainwreck_no_lista_nunca_no_es_un_corte(caso: _Caso) -> None:
    """Solo anota lo que termina en ``.dll``: ``DynDOLOD.DLL`` es de un mod, se carga siempre y no figura."""
    en_modules = "\nSCRIPT EXTENDER PLUGINS:"
    cambios = {en_modules: f"    ZumoEjemplo.DLL\n        Address: 0x7FFB30B00000\n{en_modules}"}
    caso.crash(_TW, mods={**_ICONOS, "Zumo": ("SKSE/Plugins/ZumoEjemplo.DLL",)}, cambios=cambios)

    assert caso.diagnosticar().motivo is None


def test_skse_en_la_pila_no_es_una_pista_ni_un_cambio_en_el_perfil(caso: _Caso) -> None:
    """Trainwreck la lista con los plugins de SKSE. Con Root Builder, al cerrar el juego ya no está en su carpeta."""
    caso.crash(
        _TW, mods={}, cambios={"EjemploIconos.dll+0022222\n        test": "skse64_1_6_1170.dll+0010638\n        test"}
    )

    resultado = caso.diagnosticar()

    assert _que_dice(resultado) == (Confianza.INCONCLUSIVE, None, [])
    assert resultado.motivo is MotivoInconcluso.SIN_SOSPECHOSO


# --- Cuándo no se puede decir ----------------------------------------------------------------------------------------


def _borrar_los_logs(caso: _Caso) -> None:
    for ruta in caso.skse.iterdir():
        ruta.unlink()


def _vaciar(caso: _Caso) -> None:
    caso.guardar(caso.skse / "crash-2026-02-27-13-00-00.log", "", datetime(2026, 2, 27, 13))


def _cortar(caso: _Caso) -> None:
    caso.log(cuando=_CUANDO, cambios={"\nPLUGINS:": "\n"})


def _renombrar(caso: _Caso) -> None:
    (caso.skse / f"crash-{_CUANDO:%Y-%m-%d-%H-%M-%S}.log").rename(caso.skse / "para el foro.log")


def _copiar_despues(caso: _Caso) -> None:
    ruta = caso.skse / f"crash-{_CUANDO:%Y-%m-%d-%H-%M-%S}.log"
    despues = (_CUANDO + timedelta(minutes=6)).timestamp()
    os.utime(ruta, (despues, despues))


def _volver_a_jugar(caso: _Caso) -> None:
    caso.skse_arranco(_CUANDO + timedelta(minutes=1))


def _romper_el_perfil(caso: _Caso) -> None:
    (caso.carpetas.perfil / "modlist.txt").unlink()


def _romper_los_plugins(caso: _Caso) -> None:
    (caso.carpetas.perfil / "plugins.txt").unlink()


def _apagar_un_plugin(caso: _Caso) -> None:
    ruta = caso.carpetas.perfil / "plugins.txt"
    ruta.write_text(ruta.read_text(encoding="cp1252").replace("*Siete.esp", "Siete.esp"), encoding="cp1252")


def _activar_otro_plugin(caso: _Caso) -> None:
    caso.poner(caso.carpetas.mods / "Lo demás", "Nuevo.esp")
    ruta = caso.carpetas.perfil / "plugins.txt"
    ruta.write_text(ruta.read_text(encoding="cp1252") + "*Nuevo.esp\n", encoding="cp1252")


def _apagar_el_mod(caso: _Caso) -> None:
    """No trae plugins, así que ``plugins.txt`` no cambia: la única señal es que falta su DLL."""
    caso.modlist("-Ejemplo HUD", "+Lo demás")


def _apagar_un_mod_de_plugins(caso: _Caso) -> None:
    """Desde afuera de MO2 solo cambia ``modlist.txt``: en ``plugins.txt`` sigue activado."""
    (caso.carpetas.mods / "Lo demás" / "Siete.esp").unlink()
    caso.mod("Siete", "Siete.esp")
    caso.modlist("+Ejemplo HUD", "-Siete", "+Lo demás")


@pytest.mark.parametrize(
    ("que_paso", "motivo"),
    [
        (_borrar_los_logs, MotivoInconcluso.SIN_CRASH_LOG),
        (_vaciar, MotivoInconcluso.VACIO),
        (_cortar, MotivoInconcluso.TRUNCADO),
        (_renombrar, MotivoInconcluso.FECHA_DUDOSA),
        (_copiar_despues, MotivoInconcluso.FECHA_DUDOSA),
        (_volver_a_jugar, MotivoInconcluso.SESION_ANTERIOR),
        (_romper_el_perfil, MotivoInconcluso.PERFIL_ILEGIBLE),
        (_romper_los_plugins, MotivoInconcluso.PERFIL_ILEGIBLE),
        (_apagar_un_plugin, MotivoInconcluso.PERFIL_DISTINTO),
        (_activar_otro_plugin, MotivoInconcluso.PERFIL_DISTINTO),
        (_apagar_el_mod, MotivoInconcluso.PERFIL_DISTINTO),
        (_apagar_un_mod_de_plugins, MotivoInconcluso.PERFIL_DISTINTO),
    ],
)
def test_si_el_log_no_alcanza_no_senala_a_nadie(caso: _Caso, que_paso, motivo: MotivoInconcluso) -> None:
    caso.crash()
    que_paso(caso)

    resultado = caso.diagnosticar()

    assert resultado.motivo is motivo
    assert _que_dice(resultado) == (Confianza.INCONCLUSIVE, None, [])
    assert resultado.success
    assert resultado.resumen
    assert resultado.guia


def test_sin_la_carpeta_documentos_no_dice_que_no_hay_crashes(caso: _Caso) -> None:
    """Que Windows no conteste dónde está no prueba que esté vacía."""
    caso.crash()

    resultado = diagnosticar_crash(documentos=None, carpetas=caso.carpetas)

    assert resultado.motivo is MotivoInconcluso.ILEGIBLE


@pytest.mark.parametrize("que_paso", [_cortar, _volver_a_jugar, _apagar_un_plugin, _romper_el_perfil])
def test_aunque_no_alcance_cuenta_donde_se_cerro(caso: _Caso, que_paso) -> None:
    """Es lo que dice el log, sin interpretar: le sirve a quien quiera seguir por su cuenta."""
    caso.crash()
    que_paso(caso)

    resultado = caso.diagnosticar()

    assert resultado.crash is not None
    assert resultado.crash.donde == "EjemploHUD.dll+45678"


@pytest.mark.parametrize(
    ("fixture", "mods", "renglon", "resumen"),
    [
        (
            "crash_logger_1_15",
            _HUD,
            "\tEjemploHUD.dll v1.2.0.1\n",
            "Skyrim se cerró dentro de EjemploHUD.dll, del mod «Ejemplo HUD», que ahora está desactivado.",
        ),
        (
            "crash_logger_1_20",
            _OTRO,
            "\tOtroMod.dll v2.0\n",
            "Skyrim se cerró mientras trabajaba OtroMod.dll, del mod «Otro Mod», que ahora está desactivado.",
        ),
    ],
    ids=["la_que_fallo", "una_de_la_pila"],
)
def test_si_el_log_no_lista_las_dll_igual_se_nota_que_la_apagaron(
    caso: _Caso, fixture: str, mods: Mapping[str, tuple[str, ...]], renglon: str, resumen: str
) -> None:
    caso.crash(fixture, mods=mods, cambios={renglon: ""})
    caso.modlist(*(f"-{nombre}" for nombre in mods), "+Lo demás")

    resultado = caso.diagnosticar()

    assert (resultado.motivo, resultado.sospechosos) == (MotivoInconcluso.PERFIL_DISTINTO, ())
    assert resultado.resumen == resumen


def test_si_se_cerro_antes_de_cargar_los_plugins_el_perfil_no_es_otro(caso: _Caso) -> None:
    """Pasa al arrancar: la lista está vacía porque el juego no llegó, no porque los hayan apagado."""
    texto = (_FIXTURES / "crash_logger_1_15.txt").read_text(encoding="utf-8")
    lista = texto[texto.index("\nPLUGINS:\n") :]
    caso.crash(cambios={lista: "\nPLUGINS:\n\tLight: 0\tRegular: 0\tTotal: 0\n"})
    caso.poner(caso.carpetas.mods / "Lo demás", "Siete.esp")
    caso.plugins("*Siete.esp")

    resultado = caso.diagnosticar()

    assert (resultado.confianza, resultado.causa) == (Confianza.MEDIUM, CausaDeCrash.DLL_DE_UN_MOD)
    assert "antes de cargar los plugins" in resultado.evidencia[-1].texto


def test_nombra_lo_que_cambio_en_el_perfil(caso: _Caso) -> None:
    caso.crash()
    _apagar_un_plugin(caso)
    _apagar_el_mod(caso)

    texto = " ".join(evidencia.texto for evidencia in caso.diagnosticar().evidencia)

    assert "Siete.esp" in texto
    assert "EjemploHUD.dll" in texto


def test_si_cambio_mucho_nombra_algunos_y_dice_cuantos_mas(caso: _Caso) -> None:
    caso.crash()
    caso.plugins()

    [_, cambios] = caso.diagnosticar().evidencia

    assert cambios.texto.count(".es") == 5
    assert cambios.texto.endswith(" y 4 más")


@pytest.mark.parametrize("minutos", [-5, 5])
def test_cinco_minutos_de_diferencia_no_son_otra_fecha(caso: _Caso, minutos: int) -> None:
    """El logger tarda en escribir."""
    caso.crash()
    momento = (_CUANDO + timedelta(minutes=minutos)).timestamp()
    os.utime(caso.skse / f"crash-{_CUANDO:%Y-%m-%d-%H-%M-%S}.log", (momento, momento))

    assert caso.diagnosticar().motivo is None


@pytest.mark.parametrize(
    ("archivo", "partida", "motivo"),
    [
        pytest.param(
            timedelta(minutes=4), timedelta(minutes=2), MotivoInconcluso.SESION_ANTERIOR, id="tardo_en_escribir"
        ),
        pytest.param(timedelta(minutes=-3), timedelta(minutes=-1), None, id="archivo_de_antes"),
        pytest.param(timedelta(), timedelta(milliseconds=900), None, id="mismo_segundo"),
        pytest.param(timedelta(), timedelta(seconds=1), MotivoInconcluso.SESION_ANTERIOR, id="un_segundo_despues"),
    ],
)
@pytest.mark.parametrize("huso", [0, 9], ids=["log_en_UTC", "log_en_hora_local"])
def test_la_partida_se_compara_con_el_momento_del_crash_y_no_con_el_del_archivo(
    caso: _Caso,
    monkeypatch: pytest.MonkeyPatch,
    archivo: timedelta,
    partida: timedelta,
    motivo: MotivoInconcluso | None,
    huso: int,
) -> None:
    """El archivo puede quedar escrito minutos después. La fecha del log no trae fracciones de segundo."""
    monkeypatch.setattr(fuentes, "_en_hora_local", lambda momento: momento.replace(tzinfo=None) + timedelta(hours=9))
    crash = caso.crash()
    momento = _CUANDO.replace(tzinfo=UTC) - timedelta(hours=huso)
    crash = replace(crash, modificado_ns=int((momento + archivo).timestamp()) * 10**9)
    caso.skse_arranco(_CUANDO)
    sesion = replace(leer_skse_log(caso.skse / "skse64.log"), inicio=momento + partida)

    problema = fuentes.por_que_no_vale(crash, sesion)

    assert (problema and problema[0]) == motivo


@pytest.mark.parametrize(
    ("escrita_en", "motivo"),
    [
        pytest.param(9, None, id="hora_local"),
        pytest.param(0, None, id="UTC"),
        pytest.param(4, MotivoInconcluso.FECHA_DUDOSA, id="ninguna"),
    ],
)
def test_la_fecha_del_log_puede_estar_en_hora_local_o_en_utc(
    caso: _Caso, monkeypatch: pytest.MonkeyPatch, escrita_en: int, motivo: MotivoInconcluso | None
) -> None:
    """En una máquina que está nueve horas adelante de UTC."""
    monkeypatch.setattr(fuentes, "_en_hora_local", lambda momento: momento.replace(tzinfo=None) + timedelta(hours=9))
    crash = caso.crash()
    guardado = _CUANDO.replace(tzinfo=UTC) - timedelta(hours=escrita_en)

    problema = fuentes.por_que_no_vale(replace(crash, modificado_ns=int(guardado.timestamp()) * 10**9), None)

    assert (problema and problema[0]) == motivo


@pytest.mark.parametrize("texto", [None, "cualquier cosa\n"])
def test_sin_saber_cuando_fue_la_ultima_partida_no_pasa_de_una_pista(caso: _Caso, texto: str | None) -> None:
    caso.crash()
    (caso.skse / "skse64.log").unlink()
    if texto is not None:
        caso.guardar(caso.skse / "skse64.log", texto, _CUANDO)

    resultado = caso.diagnosticar()

    assert (resultado.confianza, resultado.causa) == (Confianza.LOW, CausaDeCrash.DLL_DE_UN_MOD)


@pytest.mark.parametrize("texto", ["", "cualquier cosa\n"], ids=["vacio", "otro_formato"])
@pytest.mark.parametrize("edicion", ["Skyrim Special Edition GOG", "Skyrim Special Edition EPIC"])
def test_si_no_se_puede_leer_el_log_de_otra_edicion_la_ultima_partida_pudo_ser_esa(
    caso: _Caso, edicion: str, texto: str
) -> None:
    caso.crash()
    otra = caso.documentos / "My Games" / edicion / "SKSE"
    otra.mkdir(parents=True)
    caso.guardar(otra / "skse64.log", texto, _CUANDO + timedelta(hours=1))

    resultado = caso.diagnosticar()

    assert (resultado.confianza, resultado.causa) == (Confianza.LOW, CausaDeCrash.DLL_DE_UN_MOD)
    assert resultado.evidencia[-1].texto == "No pude leer cuándo abriste Skyrim por última vez"


def test_sin_saber_cuando_fue_la_ultima_partida_un_empate_sigue_siendo_un_empate(caso: _Caso) -> None:
    caso.crash("trainwreck_1_4", mods={}, cambios=_TW_SIN_PILA)
    (caso.skse / "skse64.log").unlink()

    assert caso.diagnosticar().confianza is Confianza.INCONCLUSIVE


@pytest.mark.parametrize("modificado_ns", [10**21, -(10**20)])
def test_una_fecha_de_archivo_imposible_no_rompe_el_diagnostico(caso: _Caso, modificado_ns: int) -> None:
    crash = replace(caso.crash(), modificado_ns=modificado_ns)

    problema = fuentes.por_que_no_vale(crash, None)

    assert problema is not None
    assert problema[0] is MotivoInconcluso.FECHA_DUDOSA


# --- Dónde se busca --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "carpeta",
    [
        "Documentos/My Games/Skyrim Special Edition/SKSE",
        "Documentos/My Games/Skyrim Special Edition/SKSE/Crashlogs",
        "Documentos/My Games/Skyrim Special Edition GOG/SKSE",
        "Documentos/My Games/Skyrim Special Edition GOG/SKSE/Crashlogs",
        "Documentos/My Games/Skyrim Special Edition EPIC/SKSE",
        "Documentos/My Games/Skyrim Special Edition EPIC/SKSE/Crashlogs",
        "mo2/overwrite/NetScriptFramework/Crash",
        "juego/Data/NetScriptFramework/Crash",
    ],
)
def test_mira_en_cada_carpeta_donde_un_logger_escribe(caso: _Caso, carpeta: str) -> None:
    ruta = caso.log(en=caso.raiz / carpeta)

    encontrados = fuentes.buscar_crash_logs(caso.documentos, caso.carpetas)

    assert [encontrado.ruta for encontrado in encontrados] == [ruta]


def test_el_mas_nuevo_es_el_de_todas_las_carpetas(caso: _Caso) -> None:
    caso.crash()
    caso.log("crash_logger_1_20", _CUANDO + timedelta(days=1), en=caso.skse / "Crashlogs")

    resultado = caso.diagnosticar()

    assert resultado.crash is not None
    assert resultado.crash.donde == "SkyrimSE.exe+51E253"


def test_lee_los_ultimos_y_no_los_ultimos_de_cada_carpeta(caso: _Caso) -> None:
    for n in range(24):
        caso.log(cuando=_CUANDO + timedelta(days=n), en=caso.skse / "Crashlogs" if n % 2 else caso.skse)

    encontrados = fuentes.buscar_crash_logs(caso.documentos, caso.carpetas)

    assert [fuentes._EPOCA + timedelta(microseconds=e.modificado_ns // 1000) for e in encontrados] == [
        (_CUANDO + timedelta(days=n)).astimezone(UTC) for n in range(23, 3, -1)
    ]


def test_la_ultima_partida_es_la_mas_nueva_de_todas_las_ediciones(caso: _Caso) -> None:
    """Quien pasó de Steam a GOG tiene las dos carpetas."""
    caso.crash()
    caso.skse = caso.skse.parents[1] / "Skyrim Special Edition GOG" / "SKSE"
    caso.skse.mkdir(parents=True)
    caso.skse_arranco(_CUANDO + timedelta(minutes=1))

    assert caso.diagnosticar().motivo is MotivoInconcluso.SESION_ANTERIOR


def test_una_partida_posterior_alcanza_aunque_no_se_pueda_leer_otra_edicion(caso: _Caso) -> None:
    """Ya se sabe que el crash es viejo: lo que diga la otra edición no lo cambia."""
    caso.crash()
    caso.skse_arranco(_CUANDO + timedelta(minutes=1))
    otra = caso.skse.parents[1] / "Skyrim Special Edition GOG" / "SKSE"
    otra.mkdir(parents=True)
    caso.guardar(otra / "skse64.log", "cualquier cosa\n", _CUANDO)

    assert caso.diagnosticar().motivo is MotivoInconcluso.SESION_ANTERIOR


@symlink_guard
def test_si_una_carpeta_no_se_puede_abrir_no_se_sabe_cual_es_el_ultimo(caso: _Caso) -> None:
    caso.crash()
    (caso.skse / "Crashlogs").symlink_to(caso.raiz, target_is_directory=True)

    assert caso.diagnosticar().motivo is MotivoInconcluso.ILEGIBLE


def test_con_el_perfil_aislado_no_busca_la_carpeta_del_usuario(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(fuentes, "resolver_known_folder", lambda nombre: tmp_path / nombre)
    monkeypatch.delenv(ENV_PERFIL_AISLADO, raising=False)
    assert fuentes.documentos_del_usuario() == tmp_path / "Documents"

    monkeypatch.setenv(ENV_PERFIL_AISLADO, "1")
    assert fuentes.documentos_del_usuario() is None


# --- Los demás crashes -----------------------------------------------------------------------------------------------


def test_cuenta_cuantas_veces_paso_lo_mismo(caso: _Caso) -> None:
    caso.crash()
    caso.log(cuando=_CUANDO - timedelta(days=1), cambios={"13.60 GB": "12.00 GB"})
    caso.log(cuando=_CUANDO - timedelta(days=2), cambios={"v1.6.1170": "v1.6.640"})
    caso.log("trainwreck_1_4", _CUANDO - timedelta(days=3))
    caso.guardar(caso.skse / "crash-2026-01-01-00-00-00.log", "", datetime(2026, 1, 1))

    resultado = caso.diagnosticar()

    assert resultado.crash is not None
    assert resultado.crash.repeticiones == 2
    assert [otro.fecha for otro in resultado.otros_crashes] == [_CUANDO - timedelta(days=n) for n in (1, 2, 3)]


def test_fuera_de_todo_modulo_no_hay_con_que_comparar(caso: _Caso) -> None:
    afuera = {"at 0x7FF6040BE253 SkyrimSE.exe+051E253": "at 0x000000000010"}
    caso.crash("crash_logger_1_20", cambios=afuera)
    caso.log("crash_logger_1_20", _CUANDO - timedelta(days=1), cambios={**afuera, "16.14 GB": "12.00 GB"})

    resultado = caso.diagnosticar()

    assert resultado.crash is not None
    assert (resultado.crash.donde, resultado.crash.repeticiones) == (None, 1)


def test_fuera_de_todo_modulo_no_dice_que_fallo_el_codigo_de_skyrim(caso: _Caso) -> None:
    afuera = {"at 0x7FF6040BE253 SkyrimSE.exe+051E253": "at 0x000000000010"}
    caso.crash("crash_logger_1_20", mods={}, cambios={**afuera, **_SIN_PILA, **_SIN_OBJETOS})

    resultado = caso.diagnosticar()

    assert resultado.motivo is MotivoInconcluso.SIN_SOSPECHOSO
    assert "su propio código" not in resultado.resumen
    assert "0x10, fuera de todo módulo" in resultado.evidencia[0].texto


def test_de_los_demas_crashes_cuenta_los_ultimos_cinco_aunque_este_no_se_pueda_leer(caso: _Caso) -> None:
    caso.crash()
    for n in range(1, 7):
        caso.log(cuando=_CUANDO - timedelta(days=n), cambios={"13.60 GB": f"{n}.00 GB"})
    _vaciar(caso)

    resultado = caso.diagnosticar()

    assert resultado.motivo is MotivoInconcluso.VACIO
    assert [otro.fecha for otro in resultado.otros_crashes] == [_CUANDO - timedelta(days=n) for n in range(5)]


def test_el_registro_de_sky_claw_no_nombra_mods(caso: _Caso, caplog: pytest.LogCaptureFixture) -> None:
    """Se comparte para pedir ayuda."""
    caplog.set_level("DEBUG")
    crash = caso.crash()

    caso.diagnosticar()

    assert crash.huella[:12] in caplog.text
    assert "HUD" not in caplog.text
    assert caso.raiz.name not in caplog.text


def test_se_puede_pedir_uno_anterior(caso: _Caso) -> None:
    caso.crash()
    viejo = leer_crash_log(caso.log("trainwreck_1_4", _CUANDO - timedelta(days=1))).crash
    assert viejo is not None

    resultado = caso.diagnosticar(viejo.huella[:12])

    assert resultado.crash is not None
    assert resultado.crash.id == viejo.huella[:12]
    assert resultado.motivo is MotivoInconcluso.SESION_ANTERIOR
    assert "último crash" not in resultado.resumen


def test_pedir_uno_que_no_esta_es_un_error(caso: _Caso) -> None:
    caso.crash()

    resultado = caso.diagnosticar("0" * 12)

    assert not resultado.success
    assert resultado.message


# --- El contrato -----------------------------------------------------------------------------------------------------


def test_cada_motivo_dice_que_hacer() -> None:
    assert set(reglas.QUE_HACER) == set(MotivoInconcluso)


@pytest.mark.parametrize(
    "campos",
    [
        {"confianza": Confianza.INCONCLUSIVE},
        {"confianza": Confianza.INCONCLUSIVE, "causa": CausaDeCrash.MEMORIA},
        {"confianza": Confianza.LOW, "motivo": MotivoInconcluso.VACIO},
        {"confianza": Confianza.LOW},
        {"confianza": Confianza.LOW, "causa": CausaDeCrash.MEMORIA, "motivo": MotivoInconcluso.VACIO},
        {"confianza": Confianza.LOW, "causa": CausaDeCrash.MEMORIA, "success": False},
        {"confianza": Confianza.LOW, "causa": CausaDeCrash.MEMORIA, "message": "algo falló"},
    ],
)
def test_no_se_puede_armar_un_diagnostico_contradictorio(campos: dict[str, object]) -> None:
    with pytest.raises(pydantic.ValidationError):
        DiagnosticoDeCrash.model_validate({"resumen": "x", "guia": ("x",), **campos})
    sano = reglas.inconcluso(MotivoInconcluso.SIN_SOSPECHOSO, "x")
    with pytest.raises(pydantic.ValidationError):
        sano.con(**{"motivo": None, **campos})
