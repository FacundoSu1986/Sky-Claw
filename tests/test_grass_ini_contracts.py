"""Tests de contratos INI de Grass Cache (PR-G).

Cubre las tres piezas de contratos INI + refactor de ``GrassProfileManager``:
- ``sky_claw.local.tools.grass_ini``: lector/escritor semántico de ``GrassControl.ini``
  (NGIO-NG 2.3.1, F0-E2) y gate de sombra compartido en ``overwrite`` (invariante I-3).
- ``sky_claw.local.tools.gch_ini``: emulación del parser C++ de ``GrassCacheHelperNG.ini``
  (sensibilidad a mayúsculas, comentarios ``#`` inline, defaults en código, validación
  ``std::stoi`` estricta y edición quirúrgica del token de valor).
- ``sky_claw.local.tools.seasons_ini``: lector y escritor de ``po3_SeasonsOfSkyrim.ini``
  (``Season Type`` 0..5, mapa de meses de Tamriel, comparación exacta ``Grass == "true"``
  en minúsculas y lista de worldspaces separada por ``|``).
- ``sky_claw.local.mo2.grass_profile``: staging limpio sin ``.bak`` residuales y
  delegación única en el gate de sombra compartido.
- Anclas AST de invariantes I-3 (escritores INI + gate de sombra) e I-6 (mypy estricto).
"""

from __future__ import annotations

import ast
import fnmatch
import pathlib
import sys
import tempfile
import tomllib

import pytest

from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local.mo2.grass_profile import GrassProfileError, GrassProfileManager
from sky_claw.local.tools import gch_ini, grass_ini, seasons_ini
from sky_claw.local.tools.gch_ini import (
    GCH_INI_REL,
    GchValorEnteroInvalidoError,
    editar_gch_ini,
    leer_gch_ini,
    parsear_gch_ini,
    validar_entero_stoi,
)
from sky_claw.local.tools.grass_ini import (
    CLAVE_QUE_COMPLETA_NGIO,
    CLAVES_DE_SKYCLAW,
    DEFAULTS_GRASSCONTROL_2_3_1,
    GRASSCONTROL_REL,
    SombraEnOverwriteError,
    construir_valores_grasscontrol,
    escribir_grasscontrol_ini,
    leer_grasscontrol_efectivo,
    leer_grasscontrol_ini,
    parsear_grasscontrol_ini,
    renderizar_grasscontrol_ini,
    seccion_de_clave,
    valor_comparable,
    verificar_sin_sombra_en_overwrite,
)
from sky_claw.local.tools.seasons_ini import (
    MESES_TAMRIEL,
    SEASONS_INI_REL,
    SeasonsIniError,
    TipoEstacion,
    escribir_seasons_ini,
    leer_seasons_ini,
    parsear_seasons_ini,
)
from tests._symlink_guard import crear_junction, junction_guard

RAIZ_REPO = pathlib.Path(__file__).resolve().parent.parent


def _puede_crear_symlinks() -> bool:
    try:
        with tempfile.TemporaryDirectory() as td:
            origen = pathlib.Path(td) / "origen.txt"
            origen.touch()
            (pathlib.Path(td) / "enlace.txt").symlink_to(origen)
        return True
    except (OSError, NotImplementedError):
        return False


_symlink_guard = pytest.mark.skipif(
    sys.platform == "win32" and not _puede_crear_symlinks(),
    reason="Crear symlinks requiere privilegios elevados en Windows",
)


# ---------------------------------------------------------------------------
# 1. grass_ini — GrassControl.ini (NGIO-NG 2.3.1, F0-E2)
# ---------------------------------------------------------------------------


#: Claves de ``GrassControl.ini`` de NGIO-NG 2.3.1 por sección, medidas en el archivo que escribió la DLL real
#: (rig F0-E2) y confirmadas en las cadenas del binario. Sólo nombres: el repo no redistribuye el INI de upstream.
_CLAVES_REALES_2_3_1 = {
    "Debug": {"Debug-Log-Enable", "Asked-Enable-Raycast-Warning"},
    "RayCastConfig": {
        "Ray-cast-enabled",
        "Ray-cast-height",
        "Ray-cast-depth",
        "Ray-cast-collision-layers",
        "Ray-cast-ignore-forms",
        "Ray-cast-texture-forms",
        "Ray-cast-ignore-grass-forms",
        "Ray-cast-texture-width",
        "Grass-cliffs-enabled",
        "Grass-cliffs-forms",
        "Ray-cast-mode",
        "Ray-cast-width",
        "Ray-cast-width-multiplier",
        "Ray-cast-error-message",
    },
    "GrassConfig": {
        "Super-dense-grass",
        "Super-dense-mode",
        "Profiler-report",
        "Use-grass-cache",
        "Extend-grass-distance",
        "Collision-preload-grid",
        "Extend-grass-count",
        "Ensure-max-grass-types-setting",
        "Overwrite-grass-distance",
        "Overwrite-grass-fade-range",
        "Overwrite-min-grass-size",
        "Overwrite-grass-fade-in-time",
        "Global-grass-scale",
        "Only-load-from-cache",
        "Skip-pregenerate-world-spaces",
        "Only-pregenerate-world-spaces",
        "DynDOLOD-Grass-Mode",
        "Max-Failures",
        "Freeze-check-enabled",
        "Freeze-check-time",
        "Updating-Cache",
        "Load-from-BSA",
        "Threaded-grass-placement",
        "Smooth-grass-placement",
    },
}


def test_el_catalogo_es_el_de_ngio_2_3_1_real_con_cada_clave_en_su_seccion() -> None:
    """NGIO lee cada clave en SU sección: una mal nombrada o corrida es, para él, una clave que falta."""
    por_seccion: dict[str, set[str]] = {}
    for clave in (*DEFAULTS_GRASSCONTROL_2_3_1, CLAVE_QUE_COMPLETA_NGIO):
        por_seccion.setdefault(seccion_de_clave(clave), set()).add(clave)
    assert por_seccion == _CLAVES_REALES_2_3_1


def test_los_valores_de_fabrica_no_pisan_la_distancia_ni_la_densidad_del_usuario() -> None:
    """En NGIO «0 o más» en ``Overwrite-*`` REEMPLAZA el ajuste del juego: con 0 el pasto queda a distancia cero.

    Sin un INI previo se escriben los valores de fábrica de la DLL (``-1``: respetar los INIs del juego).
    """
    for clave in (
        "Overwrite-grass-distance",
        "Overwrite-grass-fade-range",
        "Overwrite-min-grass-size",
        "Ensure-max-grass-types-setting",
    ):
        assert DEFAULTS_GRASSCONTROL_2_3_1[clave] == "-1", clave


def test_el_ini_se_escribe_por_secciones_y_ngio_no_encuentra_claves_faltantes() -> None:
    texto = renderizar_grasscontrol_ini(construir_valores_grasscontrol()).decode("utf-8")
    vistas: dict[str, set[str]] = {}
    seccion = ""
    for linea in texto.splitlines():
        if linea.startswith("["):
            seccion = linea.strip("[]")
        elif "=" in linea:
            vistas.setdefault(seccion, set()).add(linea.split("=", 1)[0])
    esperadas = {s: claves - {CLAVE_QUE_COMPLETA_NGIO} for s, claves in _CLAVES_REALES_2_3_1.items()}
    assert vistas == esperadas
    assert parsear_grasscontrol_ini(texto).claves_faltantes() == frozenset()


def test_una_clave_en_la_seccion_equivocada_no_vale() -> None:
    """Así la ignora NGIO: creer que está puesta dejaba, por ejemplo, el diálogo del raycast sin contestar."""
    cfg = parsear_grasscontrol_ini("[GrassConfig]\nAsked-Enable-Raycast-Warning = true\n")
    assert cfg.asked_enable_raycast_warning is False
    assert "Asked-Enable-Raycast-Warning" in cfg.claves_faltantes()


def test_parsear_grasscontrol_no_distingue_mayusculas_y_extrae_semantica() -> None:
    """CSimpleIniA ignora mayúsculas en sección/clave y trimea espacios."""
    texto = (
        "; comentario inicial\r\n"
        "[grassconfig]\r\n"
        "use-grass-cache = true\r\n"
        "ONLY-LOAD-FROM-CACHE = False\r\n"
        "extend-grass-distance = 1\r\n"
        "dyndolod-grass-mode = 2\r\n"
        "smooth-grass-placement = false\r\n"
        'only-pregenerate-world-spaces = "Tamriel;DLC2SolstheimWorld"\r\n'
        'skip-pregenerate-world-spaces = "KatariahWorld;TestWorld"\r\n'
        "[debug]\r\n"
        "asked-enable-raycast-warning = true\r\n"
        "[RAYCASTCONFIG]\r\n"
        "ray-cast-error-message = false\r\n"
    )
    cfg = parsear_grasscontrol_ini(texto)

    assert cfg.use_grass_cache is True
    assert cfg.only_load_from_cache is False
    assert cfg.extend_grass_distance is True
    assert cfg.dyndolod_grass_mode == "2"
    assert cfg.smooth_grass_placement is False
    assert cfg.only_pregenerate_world_spaces == ("Tamriel", "DLC2SolstheimWorld")
    assert cfg.skip_pregenerate_world_spaces == ("KatariahWorld", "TestWorld")
    assert cfg.asked_enable_raycast_warning is True
    assert cfg.ray_cast_error_message is False


def test_construir_grasscontrol_conserva_todo_lo_del_usuario_salvo_lo_que_decide_skyclaw() -> None:
    """El INI de Sky-Claw tapa al del usuario: lo que no se copia, se pierde (rocas, caminos, densidad, distancia)."""
    propios = {
        "Ray-cast-texture-forms": "1812A:Skyrim.esm;1812D:Skyrim.esm",
        "Ray-cast-height": "180.000000",
        "Overwrite-min-grass-size": "50",
        "Overwrite-grass-distance": "9000.000000",
        "Extend-grass-distance": "true",
        "DynDOLOD-Grass-Mode": "2",
        "Smooth-grass-placement": "false",
        "Skip-pregenerate-world-spaces": "KatariahWorld",
        CLAVE_QUE_COMPLETA_NGIO: "13303:Skyrim.esm",
    }
    lineas = ["[Debug]", "Asked-Enable-Raycast-Warning = false"]
    for seccion in ("RayCastConfig", "GrassConfig"):
        lineas += [f"[{seccion}]", *(f"{k} = {v}" for k, v in propios.items() if seccion_de_clave(k) == seccion)]
    lineas += ["Use-grass-cache = false", "Only-load-from-cache = true", "Updating-Cache = true"]
    existente = parsear_grasscontrol_ini("\n".join(lineas))

    valores = construir_valores_grasscontrol(existente=existente, worldspaces=["Tamriel"])

    assert CLAVES_DE_SKYCLAW == (
        "Use-grass-cache",
        "Only-load-from-cache",
        "Updating-Cache",
        "Asked-Enable-Raycast-Warning",
    )
    assert {k: valores[k] for k in CLAVES_DE_SKYCLAW} == {
        "Use-grass-cache": "true",
        # Modo tolerante (F0-E4): con ``true`` NGIO apaga ``bAllowCreateGrass`` y lo que no tiene caché queda pelado.
        "Only-load-from-cache": "false",
        # Con ``true`` NGIO seguiría GENERANDO caché durante la partida.
        "Updating-Cache": "false",
        "Asked-Enable-Raycast-Warning": "true",
    }
    assert {k: valores[k] for k in propios} == propios
    assert valores["Only-pregenerate-world-spaces"] == '"Tamriel"'

    # Un override explícito (incluso con otras mayúsculas) pisa el valor conservado.
    con_override = construir_valores_grasscontrol(
        existente=existente, overrides={"dyndolod-grass-mode": "1", "Smooth-grass-placement": "true"}
    )
    assert con_override["DynDOLOD-Grass-Mode"] == "1"
    assert con_override["Smooth-grass-placement"] == "true"
    assert "dyndolod-grass-mode" not in con_override


def test_generando_no_puede_aparecer_un_cartel_que_espere_un_clic() -> None:
    """``Ray-cast-error-message`` muestra un cartel: jugando lo decide el usuario, generando no hay quien lo cierre."""
    existente = parsear_grasscontrol_ini("[RayCastConfig]\nRay-cast-error-message = true\n")
    assert construir_valores_grasscontrol(existente=existente)["Ray-cast-error-message"] == "true"
    generando = construir_valores_grasscontrol(existente=existente, worldspaces=["Tamriel"], desatendido=True)
    assert generando["Ray-cast-error-message"] == "false"
    assert construir_valores_grasscontrol()["Ray-cast-error-message"] == "false"


def test_las_claves_de_una_version_mas_nueva_viajan_en_su_seccion() -> None:
    """NGIO 2.4 suma claves: si el usuario las configuró, el INI de Sky-Claw no se las puede comer."""
    existente = parsear_grasscontrol_ini(
        "[GrassConfig]\nSuper-dense-grass-exceptions = 1:Mod.esp\n[Nueva]\nClave-nueva = 7\n"
    )
    datos = renderizar_grasscontrol_ini(construir_valores_grasscontrol(existente=existente), ajenas=existente.ajenas)
    releido = parsear_grasscontrol_ini(datos.decode("utf-8"))
    assert releido.obtener("Super-dense-grass-exceptions") == "1:Mod.esp"
    assert releido.ajenas == (("Nueva", "Clave-nueva", "7"),)


@pytest.mark.parametrize(
    ("clave", "uno", "otro", "iguales"),
    [
        ("Smooth-grass-placement", "True", "true", True),
        ("Smooth-grass-placement", "on", "off", False),
        ("Ray-cast-height", "150", "150.000000", True),
        ("Ray-cast-height", "150", "180.000000", False),
        ("DynDOLOD-Grass-Mode", "2", " 2 ", True),
        ("DynDOLOD-Grass-Mode", "2", "2.0", False),
        ("Overwrite-min-grass-size", "50", "50.000000", False),
        ("Overwrite-grass-distance", "9000", "9000.000000", True),
        ("overwrite-grass-fade-range", "-1", "-1.000000", True),
        ("Skip-pregenerate-world-spaces", '"B;a"', "A;b", True),
        ("Ray-cast-texture-forms", "1812A:Skyrim.esm", "1812a:skyrim.esm;", True),
        ("Ray-cast-texture-forms", "1812A:Skyrim.esm", "", False),
        ("Ray-cast-collision-layers", "1 2 13", "1  2 13 ", True),
    ],
)
def test_dos_formas_de_escribir_lo_mismo_no_son_un_cambio(clave: str, uno: str, otro: str, iguales: bool) -> None:
    assert (valor_comparable(clave, uno) == valor_comparable(clave, otro)) is iguales


def test_cada_clave_numerica_se_compara_con_el_tipo_que_le_da_ngio() -> None:
    """Los tipos salen de ``Config.h`` de NGIO-NG: leer ``2.0`` como entero le da 0. Una clave numérica nueva rompe
    esta lista hasta que se mire su tipo, porque un ``-1`` de fábrica no dice si es entero o decimal."""
    enteras, decimales = set(), set()
    for clave, fabrica in DEFAULTS_GRASSCONTROL_2_3_1.items():
        if fabrica.lstrip("-").replace(".", "", 1).isdigit():
            iguales = valor_comparable(clave, "7") == valor_comparable(clave, "7.000000")
            (decimales if iguales else enteras).add(clave)
    assert enteras == {
        "Ray-cast-mode",
        "Super-dense-mode",
        "Collision-preload-grid",
        "Ensure-max-grass-types-setting",
        "Overwrite-min-grass-size",
        "DynDOLOD-Grass-Mode",
        "Max-Failures",
        "Freeze-check-time",
    }
    assert decimales == {
        "Ray-cast-height",
        "Ray-cast-depth",
        "Ray-cast-texture-width",
        "Ray-cast-width",
        "Ray-cast-width-multiplier",
        "Overwrite-grass-distance",
        "Overwrite-grass-fade-range",
        "Overwrite-grass-fade-in-time",
        "Global-grass-scale",
    }


def test_escribir_grasscontrol_es_atomico_sin_bak_y_roundtrip(tmp_path: pathlib.Path) -> None:
    destino = tmp_path / "mod" / GRASSCONTROL_REL
    valores = construir_valores_grasscontrol(worldspaces=["Tamriel", "WhiterunWorld"])

    escribir_grasscontrol_ini(destino, valores)
    # Segunda escritura sobre el mismo destino tampoco debe dejar .bak ni .tmp.
    valores["DynDOLOD-Grass-Mode"] = "2"
    escribir_grasscontrol_ini(destino, valores)

    archivos_en_plugins = sorted(p.name for p in destino.parent.iterdir())
    assert archivos_en_plugins == ["GrassControl.ini"]

    leido = leer_grasscontrol_ini(destino)
    assert leido.use_grass_cache is True
    assert leido.only_load_from_cache is False
    assert leido.dyndolod_grass_mode == "2"
    assert leido.asked_enable_raycast_warning is True
    assert leido.only_pregenerate_world_spaces == ("Tamriel", "WhiterunWorld")
    assert leido.claves_faltantes() == frozenset()


# ---------------------------------------------------------------------------
# 2. Gate de sombra compartido en overwrite (invariante I-3)
# ---------------------------------------------------------------------------


def _setup_mo2_sombra(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    data_root = tmp_path / "mo2_data"
    (data_root / "overwrite").mkdir(parents=True)
    mod_dir = tmp_path / "mods" / "ModPrueba"
    (mod_dir / "SKSE" / "Plugins").mkdir(parents=True)
    return data_root, mod_dir


def test_gate_sombra_acepta_overwrite_ausente_y_byte_identico(tmp_path: pathlib.Path) -> None:
    data_root, mod_dir = _setup_mo2_sombra(tmp_path)
    ini_mod = mod_dir / GRASSCONTROL_REL
    escribir_grasscontrol_ini(ini_mod, construir_valores_grasscontrol(worldspaces=["Tamriel"]))

    # Caso 1: ausente en overwrite → pasa.
    verificar_sin_sombra_en_overwrite(data_root, mod_dir, (GRASSCONTROL_REL,))

    # Caso 2: byte-idéntico en overwrite → pasa.
    ini_ow = data_root / "overwrite" / GRASSCONTROL_REL
    ini_ow.parent.mkdir(parents=True, exist_ok=True)
    ini_ow.write_bytes(ini_mod.read_bytes())
    verificar_sin_sombra_en_overwrite(data_root, mod_dir, (GRASSCONTROL_REL,))


def test_gate_sombra_rechaza_bytes_distintos_y_tamano_distinto(tmp_path: pathlib.Path) -> None:
    data_root, mod_dir = _setup_mo2_sombra(tmp_path)
    ini_mod = mod_dir / GRASSCONTROL_REL
    escribir_grasscontrol_ini(ini_mod, construir_valores_grasscontrol(worldspaces=["Tamriel"]))
    contenido = ini_mod.read_bytes()

    ini_ow = data_root / "overwrite" / GRASSCONTROL_REL
    ini_ow.parent.mkdir(parents=True, exist_ok=True)

    # Mismo tamaño, bytes distintos.
    distinto = contenido.replace(b"Use-grass-cache=true", b"Use-grass-cache=fake", 1)
    assert len(distinto) == len(contenido)
    ini_ow.write_bytes(distinto)
    with pytest.raises(SombraEnOverwriteError, match=r"bytes diferentes"):
        verificar_sin_sombra_en_overwrite(data_root, mod_dir, (GRASSCONTROL_REL,))

    # Tamaño distinto.
    ini_ow.write_bytes(b"corto")
    with pytest.raises(SombraEnOverwriteError, match=r"tamaño distinto"):
        verificar_sin_sombra_en_overwrite(data_root, mod_dir, (GRASSCONTROL_REL,))


@_symlink_guard
def test_gate_sombra_rechaza_symlink_en_overwrite(tmp_path: pathlib.Path) -> None:
    data_root, mod_dir = _setup_mo2_sombra(tmp_path)
    ini_mod = mod_dir / GRASSCONTROL_REL
    escribir_grasscontrol_ini(ini_mod, construir_valores_grasscontrol(worldspaces=["Tamriel"]))

    externo = tmp_path / "externo.ini"
    externo.write_bytes(ini_mod.read_bytes())
    ini_ow = data_root / "overwrite" / GRASSCONTROL_REL
    ini_ow.parent.mkdir(parents=True, exist_ok=True)
    ini_ow.symlink_to(externo)

    with pytest.raises(SombraEnOverwriteError, match=r"symlink"):
        verificar_sin_sombra_en_overwrite(data_root, mod_dir, (GRASSCONTROL_REL,))


@junction_guard
def test_gate_sombra_rechaza_junction_en_overwrite(tmp_path: pathlib.Path) -> None:
    data_root, mod_dir = _setup_mo2_sombra(tmp_path)
    ini_mod = mod_dir / GRASSCONTROL_REL
    escribir_grasscontrol_ini(ini_mod, construir_valores_grasscontrol(worldspaces=["Tamriel"]))

    externo = tmp_path / "externo_skse"
    (externo / "Plugins").mkdir(parents=True)
    (externo / "Plugins" / "GrassControl.ini").write_bytes(ini_mod.read_bytes())
    motivo = crear_junction(data_root / "overwrite" / "SKSE", externo)
    assert motivo is None, motivo

    with pytest.raises(SombraEnOverwriteError, match=r"junction"):
        verificar_sin_sombra_en_overwrite(data_root, mod_dir, (GRASSCONTROL_REL,))


def test_escribir_grasscontrol_respeta_gate_de_sombra_sin_pisar_archivo(tmp_path: pathlib.Path) -> None:
    data_root, mod_dir = _setup_mo2_sombra(tmp_path)
    ini_mod = mod_dir / GRASSCONTROL_REL
    ini_mod.write_bytes(b"original-intacto")

    ini_ow = data_root / "overwrite" / GRASSCONTROL_REL
    ini_ow.parent.mkdir(parents=True, exist_ok=True)
    ini_ow.write_bytes(b"sombra-en-overwrite")

    with pytest.raises(SombraEnOverwriteError):
        escribir_grasscontrol_ini(
            ini_mod,
            construir_valores_grasscontrol(worldspaces=["Tamriel"]),
            data_root=data_root,
            mod_dir=mod_dir,
        )
    # Fail-closed: no pisó el archivo existente al detectar sombra.
    assert ini_mod.read_bytes() == b"original-intacto"


def test_escritores_rechazan_mod_dir_divergente_del_destino(tmp_path: pathlib.Path) -> None:
    """Los tres escritores validan fail-closed que destino y mod_dir coincidan."""
    data_root, mod_dir = _setup_mo2_sombra(tmp_path)
    otro_destino = tmp_path / "otro.ini"

    with pytest.raises(ValueError, match="no coincide"):
        escribir_grasscontrol_ini(
            otro_destino,
            construir_valores_grasscontrol(worldspaces=["Tamriel"]),
            data_root=data_root,
            mod_dir=mod_dir,
        )
    with pytest.raises(ValueError, match="no coincide"):
        editar_gch_ini(otro_destino, {"UsingGrassLOD": 1}, data_root=data_root, mod_dir=mod_dir)
    with pytest.raises(ValueError, match="no coincide"):
        escribir_seasons_ini(otro_destino, TipoEstacion.INVIERNO, data_root=data_root, mod_dir=mod_dir)


@junction_guard
def test_escritores_rechazan_directorio_intermedio_junction_sin_escribir_afuera(tmp_path: pathlib.Path) -> None:
    """Fail-closed: si ``mod_dir/SKSE`` es un junction hacia afuera, no debe escribir ni un byte en el destino ajeno."""
    data_root = tmp_path / "mo2_data"
    (data_root / "overwrite").mkdir(parents=True)
    mod_dir = tmp_path / "mods" / "ModEnlazado"
    mod_dir.mkdir(parents=True)
    externo = tmp_path / "externo_skse"
    (externo / "Plugins").mkdir(parents=True)
    motivo = crear_junction(mod_dir / "SKSE", externo)
    assert motivo is None, motivo

    with pytest.raises((OSError, SombraEnOverwriteError)):
        escribir_grasscontrol_ini(
            mod_dir / GRASSCONTROL_REL,
            construir_valores_grasscontrol(worldspaces=["Tamriel"]),
            data_root=data_root,
            mod_dir=mod_dir,
        )
    assert not (externo / "Plugins" / "GrassControl.ini").exists()

    with pytest.raises((OSError, SombraEnOverwriteError)):
        editar_gch_ini(
            mod_dir / GCH_INI_REL,
            {"UsingGrassLOD": 1},
            data_root=data_root,
            mod_dir=mod_dir,
        )
    assert not (externo / "Plugins" / "GrassCacheHelperNG.ini").exists()

    with pytest.raises((OSError, SombraEnOverwriteError)):
        escribir_seasons_ini(
            mod_dir / SEASONS_INI_REL,
            TipoEstacion.INVIERNO,
            data_root=data_root,
            mod_dir=mod_dir,
        )
    assert not (externo / "Plugins" / "po3_SeasonsOfSkyrim.ini").exists()


# ---------------------------------------------------------------------------
# 3. gch_ini — GrassCacheHelperNG.ini (emulación C++ GCH 1.0.3, trampas #9/#10)
# ---------------------------------------------------------------------------


def test_gch_defaults_en_codigo_cuando_faltan_claves() -> None:
    """Sin claves (o archivo vacío), GCH usa defaults en código (todos 0 / vacíos)."""
    cfg = parsear_gch_ini("")

    assert cfg.set_grass_load_create == 0
    assert cfg.auto_grass_distance_settings == 0
    assert cfg.using_grass_lod == 0
    assert cfg.force_grass_worlds == ()
    assert cfg.force_no_grass_worlds == ()


def test_gch_distingue_mayusculas_en_seccion_y_clave() -> None:
    """Trampa #9: [settings] o setgrassloadcreate NO matchean en GCH 1.0.3."""
    texto = (
        "[settings]\n"
        "SetGrassLoadCreate = 1\n"
        "[Settings]\n"
        "setgrassloadcreate = 1\n"
        "autograssdistancesettings = 1\n"
        "usinggrasslod = 1\n"
        "forcegrassworlds = WhiterunWorld\n"
    )
    cfg = parsear_gch_ini(texto)

    # Ninguna clave exacta matcheó → caen todas a los defaults en código.
    assert cfg.set_grass_load_create == 0
    assert cfg.auto_grass_distance_settings == 0
    assert cfg.using_grass_lod == 0
    assert cfg.force_grass_worlds == ()


def test_gch_corta_comentarios_inline_con_numeral() -> None:
    texto = (
        "# encabezado\r\n"
        "[Settings] # seccion principal\r\n"
        "SetGrassLoadCreate = 1 # activa modo estricto\r\n"
        "AutoGrassDistanceSettings = 1   # distancia automatica\r\n"
        "UsingGrassLOD = 0 # sin lod\r\n"
        "ForceGrassWorlds = WhiterunWorld, Tamriel # mundos con pasto\r\n"
        "ForceNoGrassWorlds = KatariahWorld # barco\r\n"
    )
    cfg = parsear_gch_ini(texto)

    assert cfg.set_grass_load_create == 1
    assert cfg.auto_grass_distance_settings == 1
    assert cfg.using_grass_lod == 0
    assert cfg.force_grass_worlds == ("WhiterunWorld", "Tamriel")
    assert cfg.force_no_grass_worlds == ("KatariahWorld",)


@pytest.mark.parametrize(
    "valor_invalido",
    [
        "",
        "   ",
        "true",
        "True",
        "false",
        "abc",
        "1.5",
        "1abc",
        "2147483648",  # overflow int32 positivo
        "-2147483649",  # underflow int32 negativo
    ],
)
def test_gch_rechaza_valores_no_stoi_en_claves_enteras(valor_invalido: str) -> None:
    """Trampa #10: un valor no válido para std::stoi crashea GCH al arrancar."""
    with pytest.raises(GchValorEnteroInvalidoError):
        validar_entero_stoi("SetGrassLoadCreate", valor_invalido)

    ini = f"[Settings]\nSetGrassLoadCreate = {valor_invalido} # comentario\n"
    with pytest.raises(GchValorEnteroInvalidoError, match="SetGrassLoadCreate"):
        parsear_gch_ini(ini)


def test_gch_edicion_quirurgica_preserva_comentarios_inline_y_espaciado(tmp_path: pathlib.Path) -> None:
    """Editar un valor reemplaza SOLO el token, dejando intactos comentarios #, BOM y CRLF."""
    original = (
        b"\xef\xbb\xbf# Comentario inicial\r\n"
        b"[Settings]\r\n"
        b"SetGrassLoadCreate = 1  # modo carga/creacion\r\n"
        b"AutoGrassDistanceSettings = 1 # ajuste distancia\r\n"
        b"UsingGrassLOD = 0   # activar tras DynDOLOD\r\n"
        b"ForceGrassWorlds = WhiterunWorld # forzar pasto\r\n"
    )
    archivo = tmp_path / "GrassCacheHelperNG.ini"
    archivo.write_bytes(original)

    resultado = editar_gch_ini(archivo, {"SetGrassLoadCreate": 0, "UsingGrassLOD": "1"})

    assert resultado.changed is True
    esperado = original.replace(
        b"SetGrassLoadCreate = 1  # modo carga/creacion\r\n",
        b"SetGrassLoadCreate = 0  # modo carga/creacion\r\n",
    ).replace(
        b"UsingGrassLOD = 0   # activar tras DynDOLOD\r\n",
        b"UsingGrassLOD = 1   # activar tras DynDOLOD\r\n",
    )
    assert archivo.read_bytes() == esperado
    # Sin .bak residuales.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["GrassCacheHelperNG.ini"]

    leido = leer_gch_ini(archivo)
    assert leido.set_grass_load_create == 0
    assert leido.using_grass_lod == 1
    assert leido.auto_grass_distance_settings == 1


def test_gch_editar_rechaza_valor_invalido_sin_mutar_archivo(tmp_path: pathlib.Path) -> None:
    archivo = tmp_path / "GrassCacheHelperNG.ini"
    original = b"[Settings]\r\nUsingGrassLOD = 0 # ok\r\n"
    archivo.write_bytes(original)

    with pytest.raises(GchValorEnteroInvalidoError):
        editar_gch_ini(archivo, {"UsingGrassLOD": "true"})

    assert archivo.read_bytes() == original


def test_gch_editar_respeta_gate_de_sombra(tmp_path: pathlib.Path) -> None:
    data_root, mod_dir = _setup_mo2_sombra(tmp_path)
    ini_mod = mod_dir / GCH_INI_REL
    original = b"[Settings]\r\nUsingGrassLOD = 0 # ok\r\n"
    ini_mod.write_bytes(original)

    ini_ow = data_root / "overwrite" / GCH_INI_REL
    ini_ow.parent.mkdir(parents=True, exist_ok=True)
    ini_ow.write_bytes(b"[Settings]\r\nUsingGrassLOD = 0 # sombra\r\n")

    with pytest.raises(SombraEnOverwriteError):
        editar_gch_ini(ini_mod, {"UsingGrassLOD": 1}, data_root=data_root, mod_dir=mod_dir)
    assert ini_mod.read_bytes() == original


# ---------------------------------------------------------------------------
# 4. seasons_ini — po3_SeasonsOfSkyrim.ini (F0-E7 y trampa #30)
# ---------------------------------------------------------------------------


def test_seasons_defaults_sin_claves_y_season_type_0_a_5() -> None:
    """F0-E7: Season Type por defecto es 5 (por meses) y Grass ausente no es 'true'."""
    vacio = parsear_seasons_ini("")
    assert vacio.season_type == TipoEstacion.POR_MESES
    assert vacio.estaciones_con_pasto_activo() == ()
    assert set(vacio.meses.keys()) == set(MESES_TAMRIEL)

    for codigo in range(6):
        cfg = parsear_seasons_ini(f"[Settings]\nSeason Type = {codigo}\n")
        assert cfg.season_type == TipoEstacion(codigo)

    with pytest.raises(SeasonsIniError):
        parsear_seasons_ini("[Settings]\nSeason Type = 6\n")
    with pytest.raises(SeasonsIniError):
        parsear_seasons_ini("[Settings]\nSeason Type = winter\n")


def test_seasons_comparacion_exacta_grass_minusculas() -> None:
    """Plan y F0-E7: GCH 1.0.3 compara Grass == 'true' exacto; 'True' y '1' dan False."""
    texto = (
        "[Settings]\r\n"
        "Season Type = 5\r\n"
        "Worldspaces = Tamriel|WhiterunWorld|DLC2SolstheimWorld\r\n"
        "[Winter]\r\n"
        "Grass = true\r\n"
        "[Spring]\r\n"
        "Grass = True\r\n"
        "[Summer]\r\n"
        "Grass = 1\r\n"
        "[Autumn]\r\n"
        "Grass = true\r\n"
    )
    cfg = parsear_seasons_ini(texto)

    assert cfg.grass_por_estacion == {
        "WIN": True,
        "SPR": False,
        "SUM": False,
        "AUT": True,
    }
    assert cfg.estaciones_con_pasto_activo() == ("WIN", "AUT")
    assert cfg.worldspaces == ("Tamriel", "WhiterunWorld", "DLC2SolstheimWorld")


def test_seasons_mapa_de_meses_tamriel() -> None:
    """Trampa #30: lee el mapa de meses para el modo Season Type = 5."""
    texto = (
        "[Settings]\n"
        "Season Type = 5\n"
        "[Months]\n"
        "Morning Star = 1\n"
        "Sun's Dawn = 1\n"
        "First Seed = 2\n"
        "Midyear = 3\n"
        "Frostfall = 4\n"
        "Evening Star = 0\n"
    )
    cfg = parsear_seasons_ini(texto)

    assert cfg.estacion_de_mes("Morning Star") == "WIN"
    assert cfg.estacion_de_mes("First Seed") == "SPR"
    assert cfg.estacion_de_mes("Midyear") == "SUM"
    assert cfg.estacion_de_mes("Frostfall") == "AUT"
    assert cfg.estacion_de_mes("Evening Star") is None

    with pytest.raises(SeasonsIniError):
        parsear_seasons_ini("[Months]\nMorning Star = 9\n")


def test_seasons_escritor_fuerza_season_type_sin_bak_y_con_gate_sombra(tmp_path: pathlib.Path) -> None:
    data_root, mod_dir = _setup_mo2_sombra(tmp_path)
    base = tmp_path / "base_po3.ini"
    base.write_text(
        "[Settings]\r\n"
        "Season Type = 5\r\n"
        "Worldspaces = Tamriel|WhiterunWorld\r\n"
        "[Winter]\r\n"
        "Grass = true\r\n"
        "[Spring]\r\n"
        "Grass = true\r\n"
        "[Summer]\r\n"
        "Grass = false\r\n"
        "[Autumn]\r\n"
        "Grass = true\r\n",
        encoding="utf-8",
    )

    destino = mod_dir / SEASONS_INI_REL
    escribir_seasons_ini(destino, TipoEstacion.INVIERNO, base=base, data_root=data_root, mod_dir=mod_dir)
    escribir_seasons_ini(destino, TipoEstacion.NORMAL, base=base, data_root=data_root, mod_dir=mod_dir)

    assert sorted(p.name for p in destino.parent.iterdir()) == ["po3_SeasonsOfSkyrim.ini"]
    leido = leer_seasons_ini(destino)
    assert leido.season_type == TipoEstacion.NORMAL
    assert leido.estaciones_con_pasto_activo() == ("WIN", "SPR", "AUT")
    assert leido.worldspaces == ("Tamriel", "WhiterunWorld")

    # Con sombra conflictiva en overwrite debe rechazar sin pisar el destino.
    bytes_antes = destino.read_bytes()
    ow = data_root / "overwrite" / SEASONS_INI_REL
    ow.parent.mkdir(parents=True, exist_ok=True)
    ow.write_bytes(b"[Settings]\r\nSeason Type = 5\r\n")
    with pytest.raises(SombraEnOverwriteError):
        escribir_seasons_ini(destino, TipoEstacion.VERANO, base=base, data_root=data_root, mod_dir=mod_dir)
    assert destino.read_bytes() == bytes_antes


# ---------------------------------------------------------------------------
# 5. grass_profile — staging limpio sin .bak y GrassControl 2.3.1 completo
# ---------------------------------------------------------------------------


async def test_build_config_mod_sin_bak_y_con_claves_ngio_2_3_1(tmp_path: pathlib.Path) -> None:
    mo2_root = tmp_path / "mo2"
    perfil = mo2_root / "profiles" / "Default"
    perfil.mkdir(parents=True)
    (perfil / "modlist.txt").write_bytes(b"\xef\xbb\xbf+ModA\r\n")
    (mo2_root / "mods").mkdir()
    (mo2_root / "overwrite").mkdir()

    mgr = GrassProfileManager(mo2_root, PathValidator(roots=[mo2_root]))
    await mgr.create_clone_profile()

    mod_dir = await mgr.build_config_mod(["Tamriel", "WhiterunWorld"])
    # Segunda llamada (reconstrucción idempotente) tampoco debe dejar .bak ni carpetas de staging.
    mod_dir = await mgr.build_config_mod(["Tamriel", "WhiterunWorld"])

    baks = list(mod_dir.rglob("*.bak"))
    assert baks == [], f"Se encontraron .bak residuales: {baks}"
    extras_en_mods = [p.name for p in (mo2_root / "mods").iterdir()]
    assert extras_en_mods == ["SkyClaw - Grass Precache Config"]

    cfg = leer_grasscontrol_ini(mod_dir / GRASSCONTROL_REL)
    assert cfg.claves_faltantes() == frozenset()
    assert cfg.asked_enable_raycast_warning is True
    assert cfg.ray_cast_error_message is False
    assert cfg.use_grass_cache is True
    assert cfg.only_load_from_cache is False
    assert cfg.only_pregenerate_world_spaces == ("Tamriel", "WhiterunWorld")


# ---------------------------------------------------------------------------
# 6. Anclas AST — Invariante I-3 (escritores INI + gate de sombra) e I-6 (mypy)
# ---------------------------------------------------------------------------

_INIS_PROTEGIDOS = (
    "grasscontrol.ini",
    "grasscachehelperng.ini",
    "po3_seasonsofskyrim.ini",
)

#: Módulos de ``sky_claw/`` que escriben alguno de los 3 INIs protegidos (igualdad literal).
ESCRITORES_INI_GRASS: frozenset[str] = frozenset(
    {
        "sky_claw/local/mo2/grass_profile.py",
        "sky_claw/local/tools/gch_ini.py",
        "sky_claw/local/tools/grass_ini.py",
        # Asienta el INI de la DLL en el mod sólo si los bytes actuales son los previstos.
        "sky_claw/local/tools/grass_ini_overwrite.py",
        "sky_claw/local/tools/seasons_ini.py",
        # PR-L grass cache: arma los bytes de los INIs de consumo (`Use-grass-cache`/`Only-load-from-cache` y
        # `SetGrassLoadCreate=0`) y verifica la sombra ANTES de mutar nada.
        "sky_claw/local/tools/grass_activacion.py",
        # PR-L grass cache (antes lector, D-K4): publica esos INIs dentro del mod de caché (`SKSE/Plugins`) y
        # vuelve a pasar por el gate de sombra sobre el staging.
        "sky_claw/local/tools/grass_publicacion.py",
    }
)

#: Módulos que nombran alguno de los 3 INIs únicamente para lectura/atestación (no escriben).
LECTORES_O_ATESTADORES_INI_GRASS: frozenset[str] = frozenset(
    {
        "sky_claw/local/tools/grass_cache_runner.py",
        # El servicio delega la escritura. La preparación vincula la huella y el pedido anuncia el cambio.
        "sky_claw/local/tools/grass_cache_service.py",
        "sky_claw/local/tools/grass_preparacion.py",
        # Comprueba las rutas de los INI permitidos en la salida certificada y en el mod de GCH.
        "sky_claw/local/tools/grass_salida_dag.py",
        "sky_claw/app/orchestrator/tool_strategies/generate_grass_cache.py",
        # PR-C grass cache: lee po3_SeasonsOfSkyrim.ini en solo lectura para armar el plan estacional.
        "sky_claw/local/tools/grass_preflight.py",
        # PR-L grass cache: la política del embudo nombra los INIs de consumo sólo para saber si un mod de mayor
        # prioridad provee esa capa (invariante estructural); no los lee ni los escribe.
        "sky_claw/local/mo2/grass_consumo.py",
    }
)

_SIMBOLOS_ESCRITURA_INI = frozenset(
    {
        "GRASSCONTROL_REL",
        "GCH_INI_REL",
        "SEASONS_INI_REL",
        "escribir_grasscontrol_ini",
        "editar_gch_ini",
        "escribir_seasons_ini",
    }
)


def _constantes_str_fuera_de_docstrings(arbol: ast.AST) -> set[str]:
    docstrings: set[int] = set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and nodo.body:
            primero = nodo.body[0]
            if isinstance(primero, ast.Expr) and isinstance(primero.value, ast.Constant):
                docstrings.add(id(primero.value))
    return {
        nodo.value
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Constant) and isinstance(nodo.value, str) and id(nodo) not in docstrings
    }


def _referencias_simbolo(arbol: ast.AST) -> set[str]:
    nombres = {n.id for n in ast.walk(arbol) if isinstance(n, ast.Name)}
    atributos = {n.attr for n in ast.walk(arbol) if isinstance(n, ast.Attribute)}
    return nombres | atributos


def test_ancla_i3_censo_escritores_ini_y_gate_de_sombra_compartido() -> None:
    """I-3: todo escritor de los 3 INIs de grass está congelado y usa el gate compartido."""
    encontrados: set[str] = set()
    for ruta in sorted((RAIZ_REPO / "sky_claw").rglob("*.py")):
        rel = ruta.relative_to(RAIZ_REPO).as_posix()
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        constantes = _constantes_str_fuera_de_docstrings(arbol)
        nombra_ini = any(ini in s.lower() for s in constantes for ini in _INIS_PROTEGIDOS)
        usa_simbolo = bool(_referencias_simbolo(arbol) & _SIMBOLOS_ESCRITURA_INI)
        if nombra_ini or usa_simbolo:
            encontrados.add(rel)

    assert encontrados == ESCRITORES_INI_GRASS | LECTORES_O_ATESTADORES_INI_GRASS

    # Todo escritor debe invocar el gate de sombra compartido.
    for rel in sorted(ESCRITORES_INI_GRASS):
        arbol = ast.parse((RAIZ_REPO / rel).read_text(encoding="utf-8"))
        llamadas = {
            (n.func.id if isinstance(n.func, ast.Name) else n.func.attr)
            for n in ast.walk(arbol)
            if isinstance(n, ast.Call) and isinstance(n.func, (ast.Name, ast.Attribute))
        }
        assert "verificar_sin_sombra_en_overwrite" in llamadas, f"{rel} no invoca el gate de sombra compartido"

    # Una sola definición del gate de sombra compartido en todo sky_claw/, y cero duplicación en grass_profile.
    definiciones_gate = [
        ruta.relative_to(RAIZ_REPO).as_posix()
        for ruta in (RAIZ_REPO / "sky_claw").rglob("*.py")
        for nodo in ast.walk(ast.parse(ruta.read_text(encoding="utf-8")))
        if isinstance(nodo, ast.FunctionDef) and nodo.name == "verificar_sin_sombra_en_overwrite"
    ]
    assert definiciones_gate == ["sky_claw/local/tools/grass_ini.py"]

    arbol_gp = ast.parse((RAIZ_REPO / "sky_claw/local/mo2/grass_profile.py").read_text(encoding="utf-8"))
    defs_gp = {n.name for n in ast.walk(arbol_gp) if isinstance(n, ast.FunctionDef)}
    assert not (
        defs_gp
        & {
            "_reject_link_or_reparse",
            "_inspect_real_directory_chain",
            "_revalidate_real_directories",
            "_read_file_bytes_link_safe",
            "_read_regular_file_beneath",
        }
    ), "grass_profile.py no debe duplicar la lógica del gate de sombra"

    # Verificación de identidad importada de los tres módulos.
    assert grass_ini.verificar_sin_sombra_en_overwrite is gch_ini.verificar_sin_sombra_en_overwrite
    assert grass_ini.verificar_sin_sombra_en_overwrite is seasons_ini.verificar_sin_sombra_en_overwrite


def test_ancla_i6_modulos_ini_de_grass_en_mypy_estricto() -> None:
    """I-6: grass_ini, gch_ini y seasons_ini nacen en el override estricto de mypy."""
    with (RAIZ_REPO / "pyproject.toml").open("rb") as fh:
        pyproject = tomllib.load(fh)
    estrictos: set[str] = set()
    for override in pyproject["tool"]["mypy"]["overrides"]:
        if override.get("strict") is True and override.get("ignore_errors") is False:
            estrictos.update(override["module"])

    modulos_nuevos = {
        "sky_claw.local.tools.grass_ini",
        "sky_claw.local.tools.gch_ini",
        "sky_claw.local.tools.seasons_ini",
    }
    assert modulos_nuevos.issubset(estrictos)

    # Todos los módulos *grass*.py, *gch_ini*.py y *seasons_ini*.py bajo sky_claw/ cubiertos.
    patrones = ("*grass*.py", "*gch_ini*.py", "*seasons_ini*.py")
    descubiertos = {
        ".".join(py.relative_to(RAIZ_REPO).with_suffix("").parts)
        for patron in patrones
        for py in (RAIZ_REPO / "sky_claw").rglob(patron)
    }
    fuera = {m for m in descubiertos if not any(fnmatch.fnmatchcase(m, p) for p in estrictos)}
    assert fuera == set()


# ---------------------------------------------------------------------------
# 7. Regresión P1 de revisión (Codex / Qodo)
# ---------------------------------------------------------------------------


def test_las_listas_sin_comillas_se_leen_enteras_como_las_escribe_ngio() -> None:
    """NGIO escribe ``A;B;C`` sin comillas y su lector no tiene comentarios en línea: cortar en ``;`` perdía mundos."""
    cfg = parsear_grasscontrol_ini(
        "[GrassConfig]\r\n"
        ";If this is not empty then skip every worldspace that isn't in this list.\r\n"
        "Skip-pregenerate-world-spaces = DLC2ApocryphaWorld;DLC01Boneyard;WindhelmPitWorldspace\r\n"
        'Only-pregenerate-world-spaces = "Tamriel;WhiterunWorld"\r\n'
        "[RayCastConfig]\r\n"
        "Ray-cast-texture-forms = 1812A:Skyrim.esm;1812D:Skyrim.esm\r\n"
    )
    assert cfg.skip_pregenerate_world_spaces == ("DLC2ApocryphaWorld", "DLC01Boneyard", "WindhelmPitWorldspace")
    assert cfg.only_pregenerate_world_spaces == ("Tamriel", "WhiterunWorld")
    assert cfg.obtener("Ray-cast-texture-forms") == "1812A:Skyrim.esm;1812D:Skyrim.esm"


def test_un_entero_con_basura_atras_vale_cero_como_en_ngio() -> None:
    """``GetLongValue`` descarta el valor entero si sobra texto: leerlo como ``2`` prometía un modo que no corre."""
    assert parsear_grasscontrol_ini("[GrassConfig]\nDynDOLOD-Grass-Mode = 2 # full\n").dyndolod_grass_mode == "0"
    assert parsear_grasscontrol_ini("[GrassConfig]\nDynDOLOD-Grass-Mode = 2\n").dyndolod_grass_mode == "2"


def test_gate_sombra_rechaza_rutas_con_backslash(tmp_path: pathlib.Path) -> None:
    """El gate compartido exige rutas POSIX '/' y rechaza '\\' explícitamente."""
    data_root = tmp_path / "mo2"
    mod_dir = data_root / "mods" / "TestMod"
    mod_dir.mkdir(parents=True)

    with pytest.raises(ValueError, match="POSIX"):
        verificar_sin_sombra_en_overwrite(data_root, mod_dir, ("SKSE\\Plugins\\GrassControl.ini",))
    with pytest.raises(ValueError, match="POSIX"):
        verificar_sin_sombra_en_overwrite(
            data_root, mod_dir, (pathlib.PurePosixPath("SKSE\\Plugins\\GrassControl.ini"),)
        )


def test_seasons_rechaza_float_y_no_enteros_en_season_type(tmp_path: pathlib.Path) -> None:
    """``Season Type`` no trunca floats como ``1.5`` ni acepta strings o booleanos."""
    destino = tmp_path / "po3_SeasonsOfSkyrim.ini"
    for invalido in (1.5, "1", True, False):
        with pytest.raises(SeasonsIniError):
            escribir_seasons_ini(destino, invalido)  # type: ignore[arg-type]


async def test_build_config_mod_conserva_automaticamente_grasscontrol_efectivo_del_perfil(
    tmp_path: pathlib.Path,
) -> None:
    """En producción ``build_config_mod`` lee el ``GrassControl.ini`` efectivo del perfil sin caller extra."""
    mo2_root = tmp_path / "mo2"
    perfil = mo2_root / "profiles" / "Default"
    perfil.mkdir(parents=True)
    # Prioridad MO2: primera línea = MAYOR prioridad. "NGIO Preset" gana sobre "No Grass In Objects".
    (perfil / "modlist.txt").write_bytes(b"\xef\xbb\xbf+NGIO Preset\r\n+No Grass In Objects\r\n")
    (mo2_root / "overwrite").mkdir()

    base_mod = mo2_root / "mods" / "No Grass In Objects" / "SKSE" / "Plugins"
    base_mod.mkdir(parents=True)
    (base_mod / "GrassControl.ini").write_text(
        "[GrassConfig]\r\n"
        "Extend-grass-distance=False\r\n"
        "DynDOLOD-Grass-Mode=1\r\n"
        "Smooth-grass-placement=True\r\n"
        'Skip-pregenerate-world-spaces="LowWorld"\r\n',
        encoding="utf-8",
    )

    preset_mod = mo2_root / "mods" / "NGIO Preset" / "SKSE" / "Plugins"
    preset_mod.mkdir(parents=True)
    (preset_mod / "GrassControl.ini").write_text(
        "[GrassConfig]\r\n"
        "Extend-grass-distance = True ; comentario inline\r\n"
        "DynDOLOD-Grass-Mode = 2\r\n"
        "Smooth-grass-placement = False\r\n"
        'Skip-pregenerate-world-spaces = "ApocryphaWorld;Blackreach"\r\n',
        encoding="utf-8",
    )

    # Verifica también la primitiva pública leer_grasscontrol_efectivo con overwrite opcional.
    efectivo = leer_grasscontrol_efectivo(perfil / "modlist.txt", mo2_root / "mods")
    assert efectivo is not None
    assert efectivo.extend_grass_distance is True
    assert efectivo.dyndolod_grass_mode == "2"

    mgr = GrassProfileManager(mo2_root, PathValidator(roots=[mo2_root]))
    await mgr.create_clone_profile()

    # Llamada de producción SIN pasar existing_grasscontrol.
    mod_dir = await mgr.build_config_mod(["Tamriel", "WhiterunWorld"])
    cfg = leer_grasscontrol_ini(mod_dir / GRASSCONTROL_REL)
    assert cfg.extend_grass_distance is True
    assert cfg.dyndolod_grass_mode == "2"
    assert cfg.smooth_grass_placement is False
    assert cfg.skip_pregenerate_world_spaces == ("ApocryphaWorld", "Blackreach")
    assert cfg.only_pregenerate_world_spaces == ("Tamriel", "WhiterunWorld")

    # Override explícito en params sigue ganando sobre lo conservado.
    mod_dir = await mgr.build_config_mod(["Tamriel"], params={"DynDOLOD-Grass-Mode": "1"})
    cfg2 = leer_grasscontrol_ini(mod_dir / GRASSCONTROL_REL)
    assert cfg2.extend_grass_distance is True
    assert cfg2.dyndolod_grass_mode == "1"


@junction_guard
async def test_build_config_mod_falla_cerrado_si_mod_efectivo_es_junction(tmp_path: pathlib.Path) -> None:
    """Un junction en un mod habilitado al leer ``GrassControl.ini`` falla cerrado sin mutar el clon."""
    mo2_root = tmp_path / "mo2"
    perfil = mo2_root / "profiles" / "Default"
    perfil.mkdir(parents=True)
    (perfil / "modlist.txt").write_bytes(b"\xef\xbb\xbf+ModEnlazado\r\n")
    (mo2_root / "mods").mkdir()
    (mo2_root / "overwrite").mkdir()

    afuera = tmp_path / "afuera"
    (afuera / "SKSE" / "Plugins").mkdir(parents=True)
    (afuera / "SKSE" / "Plugins" / "GrassControl.ini").write_text("[GrassConfig]\r\n", encoding="utf-8")
    crear_junction(mo2_root / "mods" / "ModEnlazado", afuera)

    mgr = GrassProfileManager(mo2_root, PathValidator(roots=[mo2_root]))
    await mgr.create_clone_profile()

    with pytest.raises(GrassProfileError, match="GrassControl.ini"):
        await mgr.build_config_mod(["Tamriel"])


@junction_guard
def test_validar_destino_en_mod_rechaza_junction_en_ancestro_de_mod_dir(tmp_path: pathlib.Path) -> None:
    """Un junction en un ancestro de ``mod_dir`` (p.ej. ``mods/``) se rechaza ANTES de escribir bytes."""
    data_root = tmp_path / "mo2"
    (data_root / "overwrite").mkdir(parents=True)
    externo = tmp_path / "externo"
    (externo / "ModTest" / "SKSE" / "Plugins").mkdir(parents=True)
    crear_junction(data_root / "mods", externo)

    mod_dir = data_root / "mods" / "ModTest"
    destino = mod_dir / GRASSCONTROL_REL

    with pytest.raises(OSError, match="junction"):
        escribir_grasscontrol_ini(
            destino,
            construir_valores_grasscontrol(worldspaces=["Tamriel"]),
            data_root=data_root,
            mod_dir=mod_dir,
        )

    assert not (externo / "ModTest" / "SKSE" / "Plugins" / "GrassControl.ini").exists()


def test_leer_grasscontrol_efectivo_resuelve_rutas_sin_distinguir_mayusculas(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ancla QA (M5a / #838): ``_resolver_ruta_ci_sin_enlaces`` resuelve casing distinto vía ``scandir``."""
    mo2_root = tmp_path / "mo2"
    perfil = mo2_root / "profiles" / "Default"
    perfil.mkdir(parents=True)
    # Grafía en modlist distinta a la carpeta física y subcarpetas en minúsculas.
    (perfil / "modlist.txt").write_text("+MI MOD NGIO\n", encoding="utf-8")
    carpeta_ini = mo2_root / "mods" / "mi mod ngio" / "skse" / "plugins"
    carpeta_ini.mkdir(parents=True)
    (carpeta_ini / "grasscontrol.ini").write_text(
        "[GrassConfig]\r\nExtend-grass-distance=True\r\nDynDOLOD-Grass-Mode=2\r\n",
        encoding="utf-8",
    )

    # En Linux el lookup exacto falla de forma natural; en Windows NTFS forzamos el miss exacto
    # en la primera consulta para ejercitar la rama ``os.scandir`` case-insensitive también en Windows.
    inspect_real = grass_ini.link_kind_and_identity_or_raise_with_retry
    nombres_forzados = {"MI MOD NGIO", "SKSE", "Plugins", "GrassControl.ini"}

    def _inspect_case_sensitive(ruta: pathlib.Path) -> tuple[str | None, object | None]:
        if ruta.name in nombres_forzados and not any(e.name == ruta.name for e in ruta.parent.iterdir()):
            return None, None
        return inspect_real(ruta)

    monkeypatch.setattr(grass_ini, "link_kind_and_identity_or_raise_with_retry", _inspect_case_sensitive)

    efectivo = leer_grasscontrol_efectivo(perfil / "modlist.txt", mo2_root / "mods")
    assert efectivo is not None
    assert efectivo.extend_grass_distance is True
    assert efectivo.dyndolod_grass_mode == "2"


async def test_build_config_mod_revalida_overwrite_tras_promocion_antes_de_mutar_modlist(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cierra ventana TOCTOU (P2-2): si ``overwrite`` cambia durante la promoción, aborta antes de tocar ``modlist``."""
    mo2_root = tmp_path / "mo2"
    perfil = mo2_root / "profiles" / "Default"
    perfil.mkdir(parents=True)
    (perfil / "modlist.txt").write_bytes(b"\xef\xbb\xbf+ModA\r\n")
    (mo2_root / "mods").mkdir()
    (mo2_root / "overwrite").mkdir()

    mgr = GrassProfileManager(mo2_root, PathValidator(roots=[mo2_root]))
    await mgr.create_clone_profile()
    modlist_clon = mo2_root / "profiles" / "SkyClaw-GrassCache" / "modlist.txt"
    modlist_antes = modlist_clon.read_bytes()

    promote_real = mgr._promote_staging_sync

    def _promote_con_mutacion_concurrente(staging_dir: pathlib.Path, mod_dir: pathlib.Path) -> None:
        promote_real(staging_dir, mod_dir)
        sombra = mo2_root / "overwrite" / GRASSCONTROL_REL
        sombra.parent.mkdir(parents=True, exist_ok=True)
        sombra.write_bytes(b"[GrassConfig]\r\nUse-grass-cache=False\r\n")

    monkeypatch.setattr(mgr, "_promote_staging_sync", _promote_con_mutacion_concurrente)

    with pytest.raises(GrassProfileError, match=r"GrassControl\.ini.*overwrite"):
        await mgr.build_config_mod(["Tamriel"])

    assert modlist_clon.read_bytes() == modlist_antes
