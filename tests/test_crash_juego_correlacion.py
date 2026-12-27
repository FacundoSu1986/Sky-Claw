"""PR-2 de crash_juego: de qué mod es cada cosa que nombra un crash log.

Culpar a un mod equivocado es peor que no culpar a ninguno. Por eso los casos de acá son las formas en que la respuesta podría salir
mal: otro mod que gana, uno apagado, uno que no se pudo revisar o un nombre armado para que el lector mire afuera del perfil.
"""

from __future__ import annotations

import itertools
import os
import pathlib
from dataclasses import replace

import pytest

from sky_claw.local.crash_juego import correlacion, leer_crash_log
from sky_claw.local.crash_juego.correlacion import (
    Capa,
    PerfilNoLeidoError,
    Proveedor,
    Ubicacion,
    VistaDelPerfil,
    plugin_de_form_id,
    plugins_de_objeto,
)
from sky_claw.local.crash_juego.modelos import CrashLog, DllDeSkse, OrigenDeObjeto, PluginDelJuego, RutaDeArchivo
from sky_claw.local.mo2.grass_overlay import ganador_del_overlay
from sky_claw.local.mo2.plugin_sources import resolve_plugin_sources
from tests._instancia_de_mo2 import InstanciaDeMO2 as _Instancia
from tests._symlink_guard import crear_junction, junction_guard, symlink_guard

_FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "crash_juego"

_OVERWRITE = Proveedor(Capa.OVERWRITE)
_JUEGO = Proveedor(Capa.JUEGO)
_NADIE = Ubicacion(proveedores=(), sin_revisar=(), apagados=())

_DLL = "SKSE/Plugins/EjemploHUD.dll"


def _mod(nombre: str) -> Proveedor:
    return Proveedor(Capa.MOD, nombre)


def _lo_tiene(*proveedores: Proveedor) -> Ubicacion:
    return Ubicacion(proveedores=proveedores, sin_revisar=(), apagados=())


@pytest.fixture
def instancia(tmp_path: pathlib.Path) -> _Instancia:
    return _Instancia(tmp_path)


def _crash(nombre: str = "crash_logger_1_15.txt") -> CrashLog:
    crash = leer_crash_log(_FIXTURES / nombre).crash
    assert crash is not None
    return crash


def _ruta(ruta: str, *, exacta: bool = True) -> RutaDeArchivo:
    return RutaDeArchivo(linea=1, ruta=ruta, exacta=exacta, repeticiones=1)


# --- De quién es -----------------------------------------------------------------------------------------------------


def test_dice_de_que_mod_es_cada_cosa(instancia: _Instancia) -> None:
    instancia.mod("HUD", _DLL)
    instancia.mod("Personajes", "EjemploNPC.esp", "meshes/armor/ejemplo/casco_0.nif")
    instancia.modlist("+HUD", "+Personajes")
    vista = instancia.vista()
    crash = _crash()

    assert crash.excepcion.modulo is not None
    assert vista.ubicar_modulo(crash.excepcion.modulo) == _lo_tiene(_mod("HUD"))
    assert vista.ubicar_plugin(crash.plugins[6].nombre) == _lo_tiene(_mod("Personajes"))
    assert vista.ubicar_archivo(crash.rutas[1]) == _lo_tiene(_mod("Personajes"))


def test_entre_mods_gana_el_de_mas_prioridad_y_dice_quien_sigue(instancia: _Instancia) -> None:
    """El que sigue es el que pasaría a usar el juego si se apaga el primero."""
    for nombre in ("Arriba", "Medio", "Abajo"):
        instancia.mod(nombre, _DLL)
    instancia.modlist("+Arriba", "-Medio", "+Abajo")

    assert instancia.vista().ubicar_modulo("EjemploHUD.dll") == _lo_tiene(_mod("Arriba"), _mod("Abajo"))


@pytest.mark.parametrize("activos", [(), ("A",), ("B",), ("A", "B"), ("B", "A")])
def test_el_orden_es_el_de_mo2_en_todas_las_combinaciones(tmp_path: pathlib.Path, activos: tuple[str, ...]) -> None:
    """``overwrite`` le gana a cualquier mod y todos a la carpeta del juego, la tenga quien la tenga.

    Se compara además con los otros dos lectores del mismo perfil: no pueden contestar distinto.
    """
    for n, tienen in enumerate(itertools.product((True, False), repeat=4)):
        instancia = _Instancia(tmp_path / str(n))
        for nombre in "AB":
            instancia.mod(nombre)
        instancia.modlist(
            *(f"+{nombre}" for nombre in activos), *(f"-{nombre}" for nombre in "AB" if nombre not in activos)
        )
        carpetas = instancia.carpetas
        donde = {
            _OVERWRITE: carpetas.overwrite,
            _mod("A"): carpetas.mods / "A",
            _mod("B"): carpetas.mods / "B",
            _JUEGO: carpetas.juego / "Data",
        }
        for carpeta, lo_tiene in zip(donde.values(), tienen, strict=True):
            if lo_tiene:
                instancia.poner(carpeta, _DLL)

        proveedores = instancia.vista().ubicar_modulo("EjemploHUD.dll").proveedores

        orden = (_OVERWRITE, *map(_mod, activos), _JUEGO)
        assert proveedores == tuple(p for p in orden if (donde[p] / _DLL).exists())
        assert ganador_del_overlay(
            pathlib.PurePosixPath(_DLL),
            modlist_txt=carpetas.perfil / "modlist.txt",
            mods_dir=carpetas.mods,
            overwrite_dir=carpetas.overwrite,
            game_path=carpetas.juego,
        ) == (donde[proveedores[0]] / _DLL if proveedores else None)
        assert resolve_plugin_sources(
            game_data_dir=carpetas.juego / "Data",
            mo2_mods_dir=carpetas.mods,
            mo2_overwrite_dir=carpetas.overwrite,
            modlist_file=carpetas.perfil / "modlist.txt",
        ).capas_del_perfil == tuple(donde[p] for p in orden)


@pytest.mark.parametrize("modulo", ["SkyrimSE.exe", "d3d11.dll"])
def test_lo_que_esta_junto_al_juego_no_es_de_un_mod(instancia: _Instancia, modulo: str) -> None:
    instancia.poner(instancia.carpetas.juego, "d3d11.dll")

    assert instancia.vista().ubicar_modulo(modulo) == _lo_tiene(_JUEGO)


def test_junto_al_juego_se_busca_solo_si_no_es_una_dll_de_skse(
    instancia: _Instancia, monkeypatch: pytest.MonkeyPatch
) -> None:
    instancia.poner(instancia.carpetas.juego, "EjemploHUD.dll")
    instancia.mod("HUD", _DLL)
    instancia.modlist("+HUD")
    assert instancia.vista().ubicar_modulo("EjemploHUD.dll") == _lo_tiene(_mod("HUD"))

    instancia.modlist("-HUD")
    assert instancia.vista().ubicar_modulo("EjemploHUD.dll") == _lo_tiene(_JUEGO)

    instancia.modlist("+HUD")
    _no_dejar_abrir(monkeypatch, instancia.carpetas.mods / "HUD")
    assert instancia.vista().ubicar_modulo("EjemploHUD.dll") == Ubicacion(
        proveedores=(_JUEGO,), sin_revisar=(_mod("HUD"),)
    )


def test_lo_que_no_tiene_nadie_queda_sin_dueno(instancia: _Instancia) -> None:
    """Una DLL de Windows o del driver, o una malla que está dentro de un ``.bsa``."""
    vista = instancia.vista()

    assert vista.ubicar_modulo("ntdll.dll") == _NADIE
    assert vista.ubicar_plugin("Falta.esp") == _NADIE
    assert vista.ubicar_archivo(_ruta("meshes/falta.nif")) == _NADIE


def test_no_distingue_mayusculas(instancia: _Instancia) -> None:
    """Como Windows. El log escribe las rutas en minúsculas y cada mod nombra sus carpetas como quiere."""
    instancia.mod("Casco", "Meshes/Armor/Ejemplo/Casco_0.NIF", "skse/plugins/EJEMPLOHUD.DLL")
    instancia.modlist("+casco")
    vista = instancia.vista()

    assert vista.ubicar_archivo(_ruta("meshes/armor/ejemplo/casco_0.nif")) == _lo_tiene(_mod("Casco"))
    assert vista.ubicar_modulo("EjemploHUD.dll") == _lo_tiene(_mod("Casco"))


def test_un_pedazo_de_ruta_no_se_busca(instancia: _Instancia) -> None:
    """``skeleton.nif`` está en cientos de mods. ``None`` no es «no lo tiene nadie»."""
    instancia.mod("Esqueleto", "skeleton.nif")
    instancia.modlist("+Esqueleto")

    assert instancia.vista().ubicar_archivo(_ruta("skeleton.nif", exacta=False)) is None


@pytest.mark.parametrize(
    "archivo",
    [
        pytest.param("SKSE/Plugins/EjemploHUD.dll.mohidden", id="oculto_por_mo2"),
        pytest.param("SKSE.mohidden/Plugins/EjemploHUD.dll", id="carpeta_oculta_por_mo2"),
        pytest.param("SKSE/Plugins/EjemploHUD.dll/adentro.txt", id="es_una_carpeta"),
        pytest.param("SKSE/Plugins/otra/EjemploHUD.dll", id="en_una_subcarpeta"),
        pytest.param("SKSE", id="un_archivo_donde_va_la_carpeta"),
    ],
)
def test_lo_que_el_juego_no_va_a_cargar_no_cuenta(instancia: _Instancia, archivo: str) -> None:
    instancia.mod("HUD", archivo)
    instancia.modlist("+HUD")

    assert instancia.vista().ubicar_modulo("EjemploHUD.dll") == _NADIE


@pytest.mark.parametrize("carpeta", ["Scripts", "scripts"])
def test_un_script_es_del_mod_que_trae_su_pex(instancia: _Instancia, carpeta: str) -> None:
    """El código fuente, ``.psc``, no se carga: que un mod lo traiga no dice nada."""
    instancia.mod("Faros", f"{carpeta}/Ejemplo_Faro.pex")
    instancia.mod("Fuentes", f"{carpeta}/Source/Ejemplo_Faro.psc", f"{carpeta}/Ejemplo_Faro.psc")
    instancia.modlist("+Fuentes", "+Faros")

    assert instancia.vista().ubicar_script("ejemplo_faro") == _lo_tiene(_mod("Faros"))
    assert instancia.vista().ubicar_script("otro") == _NADIE


@pytest.mark.parametrize("gana", ["+SKSE", "+Arreglos"])
def test_un_script_que_trae_skse_no_es_de_ningun_mod(instancia: _Instancia, gana: str) -> None:
    """``Actor`` y los demás del motor: los usan todos los scripts, aunque un mod traiga su versión. A SKSE lo delata ``skse.pex``."""
    instancia.mod("SKSE", "Scripts/skse.pex", "Scripts/Actor.pex")
    instancia.mod("Arreglos", "Scripts/Actor.pex", "Scripts/Ejemplo.pex")
    instancia.modlist(gana, "+SKSE" if gana == "+Arreglos" else "+Arreglos")
    vista = instancia.vista()

    assert [vista.ubicar_script(nombre) for nombre in ("skse", "actor")] == [None, None]
    assert vista.ubicar_script("Ejemplo") == _lo_tiene(_mod("Arreglos"))


def test_un_script_que_esta_en_la_carpeta_del_juego_no_es_de_ningun_mod(instancia: _Instancia) -> None:
    instancia.poner(instancia.carpetas.juego, "Data/Scripts/Actor.pex")
    instancia.mod("Arreglos", "Scripts/Actor.pex")
    instancia.modlist("+Arreglos")

    assert instancia.vista().ubicar_script("Actor") is None


def test_un_script_de_un_mod_apagado_se_sabe_salvo_que_sea_de_skse(instancia: _Instancia) -> None:
    instancia.mod("Faros", "Scripts/Ejemplo_Faro.pex")
    instancia.mod("SKSE", "Scripts/skse.pex", "Scripts/Actor.pex")
    instancia.modlist("-Faros", "-SKSE")
    vista = instancia.vista()

    assert vista.ubicar_script("Ejemplo_Faro") == Ubicacion(proveedores=(), apagados=("Faros",))
    assert vista.ubicar_script("Actor") is None


# --- Mods apagados y mods que no se pudieron revisar -----------------------------------------------------------------


def test_si_solo_lo_tiene_un_mod_apagado_lo_dice(instancia: _Instancia) -> None:
    """El caso típico: el usuario ya apagó el mod después del crash."""
    instancia.mod("HUD", _DLL)
    instancia.mod("Recién copiado", _DLL)
    instancia.mod("Otro", "otro.esp")
    instancia.modlist("-HUD", "+Otro")

    ubicacion = instancia.vista().ubicar_modulo("EjemploHUD.dll")

    assert ubicacion == Ubicacion(proveedores=(), sin_revisar=(), apagados=("HUD", "Recién copiado"))


def test_un_mod_apagado_no_se_nombra_si_otro_lo_tiene(instancia: _Instancia) -> None:
    instancia.mod("HUD", _DLL)
    instancia.mod("HUD viejo", _DLL)
    instancia.modlist("+HUD", "-HUD viejo")

    assert instancia.vista().ubicar_modulo("EjemploHUD.dll") == _lo_tiene(_mod("HUD"))


def _no_dejar_abrir(monkeypatch: pytest.MonkeyPatch, cerrada: pathlib.Path) -> None:
    original = os.scandir

    def scandir(ruta: pathlib.Path) -> object:
        if pathlib.Path(ruta) == cerrada:
            raise PermissionError(13, "Acceso denegado", str(ruta))
        return original(ruta)

    monkeypatch.setattr(correlacion.os, "scandir", scandir)


@pytest.mark.parametrize("cerrada", ["", "SKSE", "SKSE/Plugins"])
def test_un_mod_que_no_se_pudo_revisar_no_pasa_por_un_no(
    instancia: _Instancia, monkeypatch: pytest.MonkeyPatch, cerrada: str
) -> None:
    for nombre in ("Cerrado", "HUD"):
        instancia.mod(nombre, _DLL)
    instancia.modlist("+Cerrado", "+HUD")
    _no_dejar_abrir(monkeypatch, instancia.carpetas.mods / "Cerrado" / cerrada)

    assert instancia.vista().ubicar_modulo("EjemploHUD.dll") == Ubicacion(
        proveedores=(_mod("HUD"),), sin_revisar=(_mod("Cerrado"),), apagados=()
    )


@pytest.mark.parametrize("cerrada", range(5), ids=["overwrite", "primer_mod", "del_medio", "ultimo_mod", "juego"])
def test_lo_que_no_se_pudo_revisar_se_informa_este_donde_este(
    instancia: _Instancia, monkeypatch: pytest.MonkeyPatch, cerrada: int
) -> None:
    """Debajo del que gana también importa: si el usuario apaga ese mod, puede ser el que siga."""
    carpetas = instancia.carpetas
    capas = [
        (_OVERWRITE, carpetas.overwrite),
        *((_mod(nombre), carpetas.mods / nombre) for nombre in ("Uno", "Dos", "Tres")),
        (_JUEGO, carpetas.juego / "Data"),
    ]
    for _, raiz in capas:
        instancia.poner(raiz, _DLL)
    instancia.modlist("+Uno", "+Dos", "+Tres")
    sin_abrir, raiz_cerrada = capas.pop(cerrada)
    _no_dejar_abrir(monkeypatch, raiz_cerrada / "SKSE")

    assert instancia.vista().ubicar_modulo("EjemploHUD.dll") == Ubicacion(
        proveedores=tuple(proveedor for proveedor, _ in capas), sin_revisar=(sin_abrir,)
    )


def test_se_acuerda_de_todo_lo_que_no_pudo_revisar(instancia: _Instancia, monkeypatch: pytest.MonkeyPatch) -> None:
    """Así el aviso sale en la respuesta sin depender de qué regla lo buscó."""
    for nombre in ("Uno", "Dos"):
        instancia.mod(nombre, _DLL, "meshes/casco.nif")
    instancia.modlist("+Uno", "+Dos")
    carpetas = instancia.carpetas
    for cerrada in (carpetas.mods / "Dos" / "SKSE", carpetas.mods / "Uno" / "meshes", carpetas.juego):
        _no_dejar_abrir(monkeypatch, cerrada)
    vista = instancia.vista()
    assert vista.sin_revisar == ()

    for _ in range(2):
        vista.ubicar_modulo("otra_cosa.dll")
        vista.ubicar_archivo(_ruta("meshes/casco.nif"))

    assert vista.sin_revisar == (_mod("Uno"), _mod("Dos"), _JUEGO)  # del que gana al que pierde


@pytest.mark.parametrize(
    "tipo", [pytest.param("symlink", marks=symlink_guard), pytest.param("junction", marks=junction_guard)]
)
@pytest.mark.parametrize("enlazada", ["", "SKSE", "SKSE/Plugins"])
def test_un_enlace_no_se_sigue_y_cuenta_como_sin_revisar(instancia: _Instancia, tipo: str, enlazada: str) -> None:
    ajena = instancia.raiz / "ajena"
    instancia.poner(ajena, _DLL)
    enlace = instancia.carpetas.mods / "Enlazado" / enlazada
    enlace.parent.mkdir(parents=True, exist_ok=True)
    if tipo == "symlink":
        enlace.symlink_to(ajena / enlazada, target_is_directory=True)
    else:
        assert crear_junction(enlace, ajena / enlazada) is None
    instancia.modlist("+Enlazado")

    assert instancia.vista().ubicar_modulo("EjemploHUD.dll") == Ubicacion(
        proveedores=(), sin_revisar=(_mod("Enlazado"),), apagados=()
    )


@symlink_guard
def test_un_archivo_enlazado_tampoco_se_sigue(instancia: _Instancia) -> None:
    instancia.poner(instancia.raiz, "ajena.dll")
    instancia.mod("Enlazado", "SKSE/Plugins/otra.dll")
    (instancia.carpetas.mods / "Enlazado" / _DLL).symlink_to(instancia.raiz / "ajena.dll")
    instancia.modlist("+Enlazado")

    assert instancia.vista().ubicar_modulo("EjemploHUD.dll") == Ubicacion(
        proveedores=(), sin_revisar=(_mod("Enlazado"),), apagados=()
    )


@symlink_guard
def test_lo_que_esta_enlazado_junto_al_juego_tampoco(instancia: _Instancia) -> None:
    instancia.poner(instancia.raiz, "ajena.dll")
    (instancia.carpetas.juego / "d3d11.dll").symlink_to(instancia.raiz / "ajena.dll")

    assert instancia.vista().ubicar_modulo("d3d11.dll") == Ubicacion(proveedores=(), sin_revisar=(_JUEGO,))


@pytest.mark.parametrize("no_deja", [pytest.param(False, id="dice_que_no_existe"), pytest.param(True, id="no_deja")])
@pytest.mark.parametrize("perdida", ["SKSE", "SKSE/Plugins", _DLL])
def test_lo_que_figura_y_no_se_puede_abrir_cuenta_como_sin_revisar(
    instancia: _Instancia, monkeypatch: pytest.MonkeyPatch, perdida: str, no_deja: bool
) -> None:
    """Windows contesta «no existe» si la ruta pasa los 260 caracteres, aunque el archivo esté."""
    instancia.mod("Largo", _DLL)
    instancia.modlist("+Largo")
    original = correlacion.link_kind_and_identity_or_raise

    def inspeccionar(ruta: pathlib.Path) -> object:
        if ruta != instancia.carpetas.mods / "Largo" / perdida:
            return original(ruta)
        if no_deja:
            raise PermissionError(13, "Acceso denegado", str(ruta))
        return None, None

    monkeypatch.setattr(correlacion, "link_kind_and_identity_or_raise", inspeccionar)

    assert instancia.vista().ubicar_modulo("EjemploHUD.dll") == Ubicacion(proveedores=(), sin_revisar=(_mod("Largo"),))


def test_un_mod_activado_sin_carpeta_no_frena_al_resto(instancia: _Instancia) -> None:
    """MO2 lo ignora: no hay nada que revisar."""
    instancia.mod("HUD", _DLL)
    instancia.modlist("+Borrado a mano", "+HUD")

    assert instancia.vista().ubicar_modulo("EjemploHUD.dll") == _lo_tiene(_mod("HUD"))


# --- El texto del log no elige dónde mirar ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "nombre",
    [
        "../secreto.dll",
        "..\\secreto.dll",
        "../../../../secreto.dll",
        "..\\..\\..\\..\\secreto.dll",
        "SKSE/Plugins/EjemploHUD.dll",
        "SKSE\\Plugins\\EjemploHUD.dll",
        "{absoluta}",
        "/secreto.dll",
        "EjemploHUD.dll:oculto",
        "EjemploHUD.dll\0",
        "EjemploHUD.dll ",
        "EjemploHUD.dll.",
        "",
        ".",
        "..",
    ],
)
def test_un_nombre_armado_a_proposito_no_encuentra_nada(instancia: _Instancia, nombre: str) -> None:
    """El archivo existe en cada lugar al que apuntan: si alguno se usara para armar una ruta, aparecería."""
    instancia.mod("HUD", _DLL, "SKSE/secreto.dll", "secreto.dll")
    instancia.modlist("+HUD")
    for carpeta in (instancia.raiz, instancia.raiz / "mo2", instancia.carpetas.mods, instancia.carpetas.juego):
        instancia.poner(carpeta, "secreto.dll")
    nombre = nombre.format(absoluta=instancia.raiz / "secreto.dll")
    vista = instancia.vista()

    assert vista.ubicar_modulo(nombre) == _NADIE
    assert vista.ubicar_plugin(nombre) == _NADIE
    if nombre != "SKSE/Plugins/EjemploHUD.dll":  # Como ruta es válida: las de las mallas también llevan carpetas.
        assert vista.ubicar_archivo(_ruta(nombre)) == _NADIE


# --- Qué pasa si el perfil no se puede leer --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "modlist",
    [
        pytest.param(None, id="no_esta"),
        pytest.param("+HUD\n+hud\n", id="mod_repetido"),
        pytest.param("HUD\n", id="renglon_sin_signo"),
    ],
)
def test_si_no_se_puede_leer_el_perfil_no_contesta(instancia: _Instancia, modlist: str | None) -> None:
    ruta = instancia.carpetas.perfil / "modlist.txt"
    if modlist is None:
        ruta.unlink()
    else:
        ruta.write_text(modlist, encoding="utf-8")

    with pytest.raises(PerfilNoLeidoError) as error:
        instancia.vista()

    assert str(instancia.raiz) not in str(error.value), "la ruta lleva el usuario de Windows"


@pytest.mark.parametrize("carpeta", ["mods", "juego"])
def test_si_falta_una_carpeta_no_dice_que_nadie_lo_tiene(instancia: _Instancia, carpeta: str) -> None:
    """Sin esto, una ruta mal configurada se vería igual que un perfil donde nadie tiene nada."""
    carpetas = replace(instancia.carpetas, **{carpeta: instancia.raiz / "no existe"})

    with pytest.raises(PerfilNoLeidoError):
        VistaDelPerfil(carpetas)


def test_una_carpeta_de_juego_sin_data_no_es_la_del_juego(instancia: _Instancia) -> None:
    (instancia.raiz / "otra").mkdir()

    with pytest.raises(PerfilNoLeidoError):
        VistaDelPerfil(replace(instancia.carpetas, juego=instancia.raiz / "otra"))


def test_si_falta_overwrite_lo_avisa_en_vez_de_saltearla(instancia: _Instancia) -> None:
    """MO2 la crea siempre: si no está, el usuario la tiene en otro lado, y lo que haya ahí le gana a todos los mods."""
    instancia.mod("HUD", _DLL)
    instancia.modlist("+HUD")
    instancia.carpetas.overwrite.rmdir()

    assert instancia.vista().ubicar_modulo("EjemploHUD.dll") == Ubicacion(
        proveedores=(_mod("HUD"),), sin_revisar=(_OVERWRITE,)
    )


def test_mira_cada_carpeta_una_sola_vez(instancia: _Instancia, monkeypatch: pytest.MonkeyPatch) -> None:
    """Un perfil puede tener miles de mods y un crash nombra decenas de cosas: sin esto serían cientos de miles de lecturas."""
    miradas: list[pathlib.Path] = []
    original = os.scandir

    def scandir(ruta: pathlib.Path) -> object:
        miradas.append(pathlib.Path(ruta))
        return original(ruta)

    for n in range(20):
        instancia.mod(f"Mod {n}", f"Plugin {n}.esp", f"SKSE/Plugins/Dll {n}.dll")
    instancia.modlist(*(f"+Mod {n}" for n in range(20)))
    monkeypatch.setattr(correlacion.os, "scandir", scandir)
    vista = instancia.vista()

    for n in range(30):
        vista.ubicar_plugin(f"Plugin {n}.esp")
        vista.ubicar_modulo(f"Dll {n}.dll")
        vista.ubicar_archivo(_ruta(f"meshes/ejemplo/{n}.nif"))

    assert len(miradas) == len(set(miradas))


# --- De un FormID a su plugin ----------------------------------------------------------------------------------------


_PLUGINS = (
    PluginDelJuego("Skyrim.esm", 0, light=False),
    PluginDelJuego("Update.esm", 1, light=False),
    PluginDelJuego("Pesca.esl", 0, light=True),
    PluginDelJuego("Parche.esp", 1, light=True),
    PluginDelJuego("Light 291.esp", 0x123, light=True),
)


@pytest.mark.parametrize(
    ("form_id", "plugin"),
    [
        (0x00000014, "Skyrim.esm"),
        (0x00FFFFFF, "Skyrim.esm"),
        (0x01000800, "Update.esm"),
        (0xFE000812, "Pesca.esl"),
        (0xFE001FFF, "Parche.esp"),
        (0xFE123800, "Light 291.esp"),
        (0x02000800, None),
        (0xFE002800, None),
        (0xFF000EDA, None),
    ],
)
def test_el_form_id_dice_que_plugin_creo_el_objeto(form_id: int, plugin: str | None) -> None:
    """``FE`` es de un plugin light; ``FF`` se creó durante la partida y no es de ninguno."""
    assert plugin_de_form_id(_PLUGINS, form_id) == plugin


def test_un_plugin_numerado_255_no_se_queda_con_lo_que_creo_la_partida() -> None:
    assert plugin_de_form_id((PluginDelJuego("Raro.esp", 0xFF, light=False),), 0xFF000EDA) is None


@pytest.mark.parametrize(
    ("form_id", "plugins", "esperado"),
    [
        pytest.param(0x00000014, ("Update.esm",), ("Skyrim.esm", "Update.esm"), id="el_log_nombra_solo_al_que_gana"),
        pytest.param(
            0x00000014, ("skyrim.esm", "Update.esm"), ("skyrim.esm", "Update.esm"), id="el_log_nombra_a_todos"
        ),
        pytest.param(0x01000014, (), ("Update.esm",), id="el_log_no_nombra_a_ninguno"),
        pytest.param(0xFF000014, ("Update.esm",), ("Update.esm",), id="creado_en_la_partida"),
        pytest.param(None, (), (), id="sin_form_id"),
    ],
)
def test_los_plugins_de_un_objeto_van_del_que_lo_crea_al_que_gana(
    form_id: int | None, plugins: tuple[str, ...], esperado: tuple[str, ...]
) -> None:
    crash = replace(_crash(), plugins=_PLUGINS)
    objeto = replace(crash.objetos[0], origen=OrigenDeObjeto.PILA, form_id=form_id, plugins=plugins)

    assert plugins_de_objeto(crash, objeto) == esperado


@pytest.mark.parametrize("del_log", [(), ("Update.esm",)], ids=["no_nombra_a_ninguno", "nombra_a_uno"])
def test_si_el_log_no_lista_los_plugins_un_form_id_no_dice_de_quien_es(del_log: tuple[str, ...]) -> None:
    """Sin la numeración del log no hay a quién buscar: vale solo lo que el log diga del objeto con todas las letras."""
    crash = replace(_crash(), plugins=None)
    objeto = replace(crash.objetos[0], origen=OrigenDeObjeto.PILA, form_id=0x00000014, plugins=del_log)

    assert plugins_de_objeto(crash, objeto) == del_log


# --- Qué cambió en el perfil desde el crash --------------------------------------------------------------------------


def _con_plugins(*nombres: str, dlls: tuple[str, ...] = ()) -> CrashLog:
    return replace(
        _crash(),
        plugins=tuple(PluginDelJuego(nombre, n, light=False) for n, nombre in enumerate(nombres)),
        dlls_de_skse=tuple(DllDeSkse(dll, None) for dll in dlls),
    )


def test_si_el_perfil_es_el_mismo_no_hay_cambios(instancia: _Instancia) -> None:
    instancia.mod("Ejemplo", "Ejemplo.esp", "Apagado.esp")
    instancia.modlist("+Ejemplo")
    instancia.plugins("*ejemplo.ESP", "Apagado.esp")

    cambios = instancia.vista().cambios_desde(_con_plugins("Skyrim.esm", "Ejemplo.esp"))

    assert (cambios.ya_no_estan, cambios.nuevos) == ((), ())


def test_dice_que_plugins_cambiaron_desde_el_crash(instancia: _Instancia) -> None:
    instancia.mod("Ejemplo", "Apagado.esp", "Nuevo.esp")
    instancia.mod("Borrado", "Borrado.esp")
    instancia.modlist("+Ejemplo", "-Borrado")
    instancia.plugins("Apagado.esp", "*Nuevo.esp")

    cambios = instancia.vista().cambios_desde(_con_plugins("Skyrim.esm", "Apagado.esp", "Borrado.esp"))

    assert cambios.ya_no_estan == ("Apagado.esp", "Borrado.esp")
    assert cambios.nuevos == ("nuevo.esp",)


def test_una_dll_que_ya_no_esta_tambien_es_un_cambio(instancia: _Instancia) -> None:
    """Muchos mods son solo una DLL: apagarlos no cambia ``plugins.txt``."""
    instancia.mod("Sigue", "SKSE/Plugins/Sigue.dll")
    instancia.mod("Apagado", "SKSE/Plugins/Apagada.dll")
    instancia.modlist("+Sigue", "-Apagado")

    cambios = instancia.vista().cambios_desde(_con_plugins("Skyrim.esm", dlls=("sigue.DLL", "Apagada.dll")))

    assert cambios.ya_no_estan == ("Apagada.dll",)


@pytest.mark.parametrize("dll", ["Pre\ufffdmbulo.dll", "Pre?mbulo.dll"])
def test_de_una_dll_que_el_log_no_escribe_bien_no_dice_que_falta(instancia: _Instancia, dll: str) -> None:
    instancia.mod("Preámbulo", "SKSE/Plugins/Preámbulo.dll")
    instancia.modlist("+Preámbulo")

    assert instancia.vista().cambios_desde(_con_plugins("Skyrim.esm", dlls=(dll,))).ya_no_estan == ()


@symlink_guard
def test_de_una_dll_que_no_pudo_buscar_no_dice_que_falta(instancia: _Instancia) -> None:
    instancia.mod("Enlazado")
    (instancia.carpetas.mods / "Enlazado" / "SKSE").symlink_to(instancia.raiz, target_is_directory=True)
    instancia.modlist("+Enlazado")

    assert instancia.vista().cambios_desde(_con_plugins("Skyrim.esm", dlls=("X.dll",))).ya_no_estan == ()


def test_si_el_juego_no_llego_a_cargar_los_plugins_no_son_nuevos(instancia: _Instancia) -> None:
    """Un crash al arrancar deja la lista vacía."""
    instancia.mod("Ejemplo", "Ejemplo.esp")
    instancia.modlist("+Ejemplo")
    instancia.plugins("*Ejemplo.esp")

    assert instancia.vista().cambios_desde(_con_plugins()).nuevos == ()


def test_si_el_log_no_lista_los_plugins_igual_se_nota_que_falta_una_dll(instancia: _Instancia) -> None:
    """Que no los liste no dice nada de los plugins, pero de las DLL sí se sabe."""
    instancia.mod("Ejemplo", "Ejemplo.esp", "SKSE/Plugins/Sigue.dll")
    instancia.mod("Apagado", "SKSE/Plugins/Apagada.dll")
    instancia.modlist("+Ejemplo", "-Apagado")
    instancia.plugins("*Ejemplo.esp")
    crash = replace(_con_plugins(dlls=("Sigue.dll", "Apagada.dll")), plugins=None)

    cambios = instancia.vista().cambios_desde(crash)

    assert (cambios.ya_no_estan, cambios.nuevos) == (("Apagada.dll",), ())


@pytest.mark.parametrize("activo", ["*Falta.esp", "*Oficial que no compraste.esl"])
def test_un_plugin_activado_que_no_esta_en_el_disco_no_es_un_cambio(instancia: _Instancia, activo: str) -> None:
    """El juego no lo pudo cargar: que no figure en el log es lo esperable. Pasa con el contenido de Creation Club."""
    instancia.plugins(activo)

    assert instancia.vista().cambios_desde(_con_plugins("Skyrim.esm")).nuevos == ()


def test_el_contenido_de_creation_club_declarado_por_el_juego_no_es_un_cambio(instancia: _Instancia) -> None:
    """MO2 no lo escribe en ``plugins.txt``: el juego lo carga siempre."""
    (instancia.carpetas.juego / "Skyrim.ccc").write_text("ccEjemplo001-Pesca.esl\nccEjemplo002-Falta.esl\n")
    instancia.poner(instancia.carpetas.juego / "Data", "ccEjemplo001-Pesca.esl")

    cambios = instancia.vista().cambios_desde(_con_plugins("Skyrim.esm", "ccejemplo001-pesca.esl"))

    assert (cambios.ya_no_estan, cambios.nuevos) == ((), ())


@pytest.mark.parametrize("donde", ["nadie", "juego", "overwrite", "mod_activado", "mod_apagado"])
@pytest.mark.parametrize("linea", ["*Ejemplo.esp", "Ejemplo.esp", None], ids=["activado", "apagado", "sin_listar"])
@pytest.mark.parametrize("oficial", [False, True], ids=["comun", "de_creation_club"])
def test_compara_con_lo_que_el_juego_cargaria_ahora(
    instancia: _Instancia, donde: str, linea: str | None, oficial: bool
) -> None:
    """Carga los activados que están en el disco, y sin preguntar los que declara ``Skyrim.ccc``. Estar en ``Data`` no alcanza.

    Un mod apagado deja a su plugin activado en ``plugins.txt`` hasta que MO2 lo reescribe: ``toggle_mod`` toca solo el modlist.
    """
    carpetas = instancia.carpetas
    instancia.mod("Encendido")
    instancia.mod("Apagado")
    instancia.modlist("+Encendido", "-Apagado")
    raices = {
        "juego": carpetas.juego / "Data",
        "overwrite": carpetas.overwrite,
        "mod_activado": carpetas.mods / "Encendido",
        "mod_apagado": carpetas.mods / "Apagado",
    }
    if donde in raices:
        instancia.poner(raices[donde], "Ejemplo.esp")
    if oficial:
        (carpetas.juego / "Skyrim.ccc").write_text("Ejemplo.esp\n")
    instancia.plugins(*([linea] if linea else []))
    lo_carga = (oficial or linea == "*Ejemplo.esp") and donde not in ("nadie", "mod_apagado")

    si_estaba = instancia.vista().cambios_desde(_con_plugins("Skyrim.esm", "Ejemplo.esp"))
    si_no_estaba = instancia.vista().cambios_desde(_con_plugins("Skyrim.esm"))

    assert (si_estaba.ya_no_estan, si_estaba.nuevos) == (() if lo_carga else ("Ejemplo.esp",), ())
    assert (si_no_estaba.ya_no_estan, si_no_estaba.nuevos) == ((), ("ejemplo.esp",) if lo_carga else ())


def test_si_no_pudo_mirar_en_todos_lados_no_dice_que_falta(instancia: _Instancia) -> None:
    instancia.carpetas.overwrite.rmdir()
    instancia.plugins("*Ejemplo.esp")

    cambios = instancia.vista().cambios_desde(_con_plugins("Skyrim.esm", "Ejemplo.esp"))

    assert (cambios.ya_no_estan, cambios.nuevos) == ((), ())


def test_un_nombre_con_acentos_no_parece_un_cambio(instancia: _Instancia) -> None:
    """El log y ``plugins.txt`` lo guardan distinto, según el idioma de Windows: se comparan sin las letras que no son ASCII."""
    instancia.mod("Traducción", "Traducción.esp")
    instancia.modlist("+Traducción")
    instancia.plugins("*Traducción.esp")

    cambios = instancia.vista().cambios_desde(_con_plugins("Skyrim.esm", "Traducci\ufffdn.esp"))

    assert (cambios.ya_no_estan, cambios.nuevos) == ((), ())


def test_si_el_nombre_no_es_de_este_idioma_de_windows_no_dice_que_falta(instancia: _Instancia) -> None:
    """``plugins.txt`` en ruso se lee con otras letras y no se encuentra en el disco: no se sabe si está."""
    instancia.mod("Ruso", "Перевод.esp")
    instancia.modlist("+Ruso")
    (instancia.carpetas.perfil / "plugins.txt").write_bytes("*Перевод.esp\n".encode("cp1251"))

    cambios = instancia.vista().cambios_desde(_con_plugins("Skyrim.esm", "\ufffd\ufffd\ufffd.esp"))

    assert (cambios.ya_no_estan, cambios.nuevos) == ((), ())


@pytest.mark.parametrize(
    "contenido", [pytest.param(None, id="no_esta"), pytest.param("*A.esp\n*a.esp\n", id="repetido")]
)
def test_si_no_se_puede_leer_la_lista_de_plugins_no_dice_que_cambio_todo(
    instancia: _Instancia, contenido: str | None
) -> None:
    ruta = instancia.carpetas.perfil / "plugins.txt"
    if contenido is None:
        ruta.unlink()
    else:
        ruta.write_text(contenido, encoding="utf-8")
    vista = instancia.vista()

    with pytest.raises(PerfilNoLeidoError) as error:
        vista.cambios_desde(_con_plugins("Skyrim.esm"))

    assert str(instancia.raiz) not in str(error.value)
