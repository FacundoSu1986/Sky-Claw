"""PR-B — lector único del overlay de ``grass/`` (plan Grass Cache, invariante I-4).

Toda pregunta «¿hay caché de pasto?» pasa por ``sky_claw.local.mo2.grass_overlay``: no distingue
mayúsculas en la carpeta (el rig usa ``grass``, NGIO crea ``Grass``, el CI corre en Linux) y
clasifica cada artefacto. Una caché solo estacional NO cuenta: GCH en modo normal busca el
``.cgid`` normal y, en 1.0.3, el estacional no tiene fallback al normal (hallazgo #14 del plan).
"""

from __future__ import annotations

import ast
import os
import pathlib

import pytest

from sky_claw.local.mo2 import grass_overlay
from sky_claw.local.mo2.grass_overlay import (
    Artefacto,
    carpeta_grass,
    clasificar,
    hay_cache_de_pasto_visible,
    inventariar,
    proveedores_de_grass,
)

RAIZ_REPO = pathlib.Path(__file__).resolve().parent.parent
GRAFIAS = ("Grass", "grass", "GRASS")
CELDA = "Tamrielx0001y-002"


def _cgid(carpeta: pathlib.Path, nombre: str = f"{CELDA}.cgid", contenido: bytes = b"cgid") -> pathlib.Path:
    carpeta.mkdir(parents=True, exist_ok=True)
    archivo = carpeta / nombre
    archivo.write_bytes(contenido)
    return archivo


def _instancia(tmp_path: pathlib.Path, modlist: str) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    overwrite = tmp_path / "overwrite"
    overwrite.mkdir()
    mods = tmp_path / "mods"
    mods.mkdir()
    perfil = tmp_path / "profiles" / "Default"
    perfil.mkdir(parents=True)
    modlist_txt = perfil / "modlist.txt"
    modlist_txt.write_text(modlist, encoding="utf-8")
    return modlist_txt, mods, overwrite


# --- clasificación ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("nombre", "esperado"),
    [
        (f"{CELDA}.cgid", Artefacto.NORMAL),
        (f"{CELDA}.CGID", Artefacto.NORMAL),
        (f"{CELDA}.WIN.cgid", Artefacto.ESTACIONAL),
        (f"{CELDA}.spr.cgid", Artefacto.ESTACIONAL),
        (f"{CELDA}.SUM.CGID", Artefacto.ESTACIONAL),
        (f"{CELDA}.Aut.cgid", Artefacto.ESTACIONAL),
        (f"{CELDA}.dgid", Artefacto.DGID),
        (f"{CELDA}.DGID", Artefacto.DGID),
        (f"{CELDA}.fail", Artefacto.FAIL),
        (f"{CELDA}.FAIL", Artefacto.FAIL),
        ("PrecacheGrass.txt", None),
        ("leeme.cgid.txt", None),
        ("cgid", None),
        # Review #1125: NGIO ignora un nombre sin coordenadas de celda; no puede dar un falso verde.
        ("foo.cgid", None),
        (".cgid", None),
        ("Tamrielx0001y0002.extra.cgid", None),
        ("foo.WIN.cgid", None),
        ("Tamrielx0001.cgid", None),
        ("TAMRIELX0001Y-0002.cgid", Artefacto.NORMAL),
    ],
)
def test_clasifica_cada_artefacto_sin_distinguir_mayusculas(nombre: str, esperado: Artefacto | None) -> None:
    assert clasificar(nombre) is esperado


def test_el_vocabulario_de_artefactos_es_cerrado() -> None:
    assert {a.value for a in Artefacto} == {"normal", "estacional", "dgid", "fail"}


# --- carpeta grass/ ---------------------------------------------------------------------------


@pytest.mark.parametrize("grafia", GRAFIAS)
def test_carpeta_grass_encuentra_la_grafia_real(tmp_path: pathlib.Path, grafia: str) -> None:
    (tmp_path / grafia).mkdir()
    assert carpeta_grass(tmp_path).name == grafia


def test_carpeta_grass_sin_carpeta_devuelve_la_grafia_de_ngio(tmp_path: pathlib.Path) -> None:
    """NGIO crea ``Grass`` con mayúscula (F0-E3): es la ruta que va a existir."""
    assert carpeta_grass(tmp_path) == tmp_path / "Grass"
    assert carpeta_grass(tmp_path / "no-existe") == tmp_path / "no-existe" / "Grass"


def test_un_archivo_llamado_grass_no_es_la_carpeta(tmp_path: pathlib.Path) -> None:
    (tmp_path / "grass").write_text("x", encoding="utf-8")
    assert carpeta_grass(tmp_path) == tmp_path / "Grass"


# --- inventario -------------------------------------------------------------------------------


def test_inventario_cuenta_por_tipo_solo_archivos_regulares(tmp_path: pathlib.Path) -> None:
    carpeta = tmp_path / "grass"
    _cgid(carpeta)
    _cgid(carpeta, f"{CELDA}.WIN.cgid")
    _cgid(carpeta, f"{CELDA}.SUM.cgid")
    _cgid(carpeta, f"{CELDA}.dgid")
    _cgid(carpeta, f"{CELDA}.fail", b"1\n")
    _cgid(carpeta, "Tamrielx0002y0002.cgid", b"")  # una corrida fallida deja placeholders vacíos
    _cgid(carpeta, "Tamrielx0003y0003.WIN.cgid", b"")  # un estacional vacío tampoco cuenta
    (carpeta / "Tamrielx0004y0004.cgid").mkdir()  # el nombre solo no prueba nada
    _cgid(carpeta, "otro.txt")

    inv = inventariar(carpeta)

    assert inv.normales == 1
    assert inv.estacionales == {"WIN": 1, "SUM": 1}
    assert inv.dgid == 1
    assert inv.fail == 1
    assert inv.tiene_cache_normal is True


def test_una_cache_solo_estacional_no_es_cache_normal(tmp_path: pathlib.Path) -> None:
    carpeta = tmp_path / "Grass"
    _cgid(carpeta, f"{CELDA}.WIN.cgid")
    assert inventariar(carpeta).tiene_cache_normal is False


@pytest.mark.skipif(os.name == "nt", reason="crear symlinks en Windows exige privilegios")
def test_un_enlace_no_cuenta_como_cgid(tmp_path: pathlib.Path) -> None:
    real = _cgid(tmp_path / "afuera")
    carpeta = tmp_path / "Grass"
    carpeta.mkdir()
    (carpeta / f"{CELDA}.cgid").symlink_to(real)
    assert inventariar(carpeta).normales == 0


@pytest.mark.skipif(os.name != "nt", reason="los junctions son de Windows")
def test_un_junction_con_nombre_de_cgid_no_cuenta_en_el_inventario(tmp_path: pathlib.Path) -> None:
    """Un junction llamado ``<celda>.cgid`` no es archivo regular y no cuenta en ``inventariar``."""
    import _winapi

    afuera = tmp_path / "afuera"
    afuera.mkdir()
    carpeta = tmp_path / "Grass"
    carpeta.mkdir()
    _winapi.CreateJunction(str(afuera), str(carpeta / f"{CELDA}.cgid"))
    assert inventariar(carpeta).normales == 0


def test_inventario_de_una_carpeta_ausente_esta_vacio(tmp_path: pathlib.Path) -> None:
    inv = inventariar(tmp_path / "Grass")
    assert (inv.normales, inv.dgid, inv.fail, dict(inv.estacionales)) == (0, 0, 0, {})


# --- overlay ----------------------------------------------------------------------------------


@pytest.mark.parametrize("grafia", GRAFIAS)
def test_cache_en_overwrite_es_visible_con_cualquier_grafia(tmp_path: pathlib.Path, grafia: str) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "")
    _cgid(overwrite / grafia)
    assert hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)


@pytest.mark.parametrize("grafia", GRAFIAS)
def test_cache_en_un_mod_habilitado_es_visible_con_cualquier_grafia(tmp_path: pathlib.Path, grafia: str) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Grass Cache\n")
    _cgid(mods / "Grass Cache" / grafia)
    assert hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)


def test_el_nombre_del_mod_tampoco_distingue_mayusculas(tmp_path: pathlib.Path) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+grass cache\n")
    _cgid(mods / "Grass Cache" / "Grass")
    assert hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)


def test_una_cache_solo_estacional_no_es_visible(tmp_path: pathlib.Path) -> None:
    """Hallazgo #14: una caché solo estacional pasaba el guard del Stage 9."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Grass Cache\n")
    _cgid(overwrite / "Grass", f"{CELDA}.WIN.cgid")
    _cgid(mods / "Grass Cache" / "grass", f"{CELDA}.AUT.cgid")
    assert not hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)


@pytest.mark.parametrize(
    ("bajo", "alto"),
    [
        ("Grass Bajo", "Grass Alto"),  # mod de más prioridad tapa al de menos
        ("Grass Bajo", None),  # el overwrite tapa a todo mod
    ],
)
def test_solo_cuenta_el_archivo_que_gana_el_overlay(tmp_path: pathlib.Path, bajo: str, alto: str | None) -> None:
    """Review #1125: un ``.cgid`` vacío de más prioridad tapa al válido; MO2 expone el ganador."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Grass Alto\n+Grass Bajo\n")
    _cgid(mods / bajo / "Grass")
    destino_alto = (mods / alto) if alto else overwrite
    _cgid(destino_alto / "grass", f"{CELDA.upper()}.CGID", b"")  # misma ruta con otra grafía
    assert not hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)


def test_una_carpeta_con_el_nombre_del_cgid_tambien_lo_tapa(tmp_path: pathlib.Path) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Grass Bajo\n")
    _cgid(mods / "Grass Bajo" / "Grass")
    (overwrite / "Grass" / f"{CELDA}.cgid").mkdir(parents=True)
    assert not hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)


def test_un_ganador_valido_de_otra_celda_sigue_contando(tmp_path: pathlib.Path) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Grass Bajo\n")
    _cgid(mods / "Grass Bajo" / "Grass", "Tamrielx0005y0005.cgid")
    _cgid(overwrite / "Grass", f"{CELDA}.cgid", b"")
    assert hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)


def test_un_proveedor_ilegible_es_sin_cache(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-closed: si no se puede leer un proveedor, no se sabe qué gana en el overlay."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Grass Bajo\n")
    _cgid(mods / "Grass Bajo" / "Grass")
    ilegible = overwrite / "Grass"
    ilegible.mkdir()
    scandir_real = os.scandir

    def _scandir(ruta: object) -> object:
        if pathlib.Path(str(ruta)) == ilegible:
            raise PermissionError(13, "acceso denegado", str(ruta))
        return scandir_real(ruta)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "scandir", _scandir)
    assert not hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)


def _proveedor_ilegible(monkeypatch: pytest.MonkeyPatch, ilegible: pathlib.Path) -> None:
    scandir_real = os.scandir

    def _scandir(ruta: object) -> object:
        if pathlib.Path(str(ruta)) == ilegible:
            raise PermissionError(13, "acceso denegado", str(ruta))
        return scandir_real(ruta)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "scandir", _scandir)


def test_un_mod_ilegible_de_menos_prioridad_no_tapa_al_overwrite(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #1125: lo de menos prioridad no puede tapar al ``overwrite``; su ganador es seguro."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+High\n+Low\n")
    ilegible = mods / "Low" / "Grass"
    ilegible.mkdir(parents=True)
    (mods / "High" / "Grass").mkdir(parents=True)
    _cgid(overwrite / "Grass")
    _proveedor_ilegible(monkeypatch, ilegible)
    assert hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)


def test_lo_que_esta_debajo_de_un_proveedor_ilegible_queda_incierto(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El ilegible de más prioridad puede tapar a la caché de abajo: fail-closed."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+High\n+Low\n")
    _cgid(mods / "Low" / "Grass")
    ilegible = mods / "High" / "Grass"
    ilegible.mkdir(parents=True)
    _proveedor_ilegible(monkeypatch, ilegible)
    assert not hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)


def _lstat_ilegible(monkeypatch: pytest.MonkeyPatch, ilegible: pathlib.Path) -> None:
    lstat_real = pathlib.Path.lstat

    def _lstat(self: pathlib.Path) -> os.stat_result:
        if self == ilegible:
            raise PermissionError(13, "acceso denegado", str(self))
        return lstat_real(self)

    monkeypatch.setattr(pathlib.Path, "lstat", _lstat)


def test_un_grass_que_no_se_puede_mirar_corta_el_recorrido_sin_excepcion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #1125: un ``PermissionError`` al mirar ``grass/`` llega al corte fail-closed, no escapa."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+High\n+Low\n")
    _cgid(mods / "Low" / "Grass")
    ilegible = mods / "High" / "Grass"
    ilegible.mkdir(parents=True)
    _lstat_ilegible(monkeypatch, ilegible)

    proveedores = proveedores_de_grass(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)
    assert [(p.mod, p.legible) for p in proveedores] == [("Low", True), ("High", False)]
    assert not hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)


def test_un_grass_ilegible_debajo_del_overwrite_no_tapa_su_cache(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Low\n")
    ilegible = mods / "Low" / "Grass"
    ilegible.mkdir(parents=True)
    _cgid(overwrite / "Grass")
    _lstat_ilegible(monkeypatch, ilegible)
    assert hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)


def test_si_no_se_puede_listar_la_carpeta_del_mod_el_proveedor_queda_ilegible(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #1125: sin poder listar el mod no se sabe si trae ``grass/``; no se descarta."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+High\n+Low\n")
    _cgid(mods / "Low" / "Grass")
    (mods / "High" / "grass").mkdir(parents=True)  # minúscula: en Linux, ``High/Grass`` no existe
    _proveedor_ilegible(monkeypatch, mods / "High")

    proveedores = proveedores_de_grass(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)
    assert [(p.mod, p.legible) for p in proveedores] == [("Low", True), ("High", False)]
    assert not hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)


def test_un_grass_enlazado_no_es_proveedor(tmp_path: pathlib.Path) -> None:
    """Review #1125: una carpeta ``Grass`` que es enlace no cuenta, ni en un mod ni en el overwrite."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Enlazado\n")
    afuera = tmp_path / "afuera"
    _cgid(afuera)
    (mods / "Enlazado").mkdir()
    try:
        (mods / "Enlazado" / "Grass").symlink_to(afuera, target_is_directory=True)
        (overwrite / "Grass").symlink_to(afuera, target_is_directory=True)
    except OSError:
        pytest.skip("no se pueden crear enlaces en este sistema")
    assert proveedores_de_grass(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite) == ()
    assert not hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)


@pytest.mark.skipif(os.name != "nt", reason="los junctions son de Windows")
def test_un_grass_junction_no_es_proveedor(tmp_path: pathlib.Path) -> None:
    """Review #1125: un junction no es symlink (``islink`` no lo ve); ``_es_carpeta_real`` lo
    descarta por su reparse tag, ni en un mod ni en el overwrite. Crear uno no exige admin."""
    import _winapi

    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Enlazado\n")
    afuera = tmp_path / "afuera"
    _cgid(afuera)
    (mods / "Enlazado").mkdir()
    _winapi.CreateJunction(str(afuera), str(mods / "Enlazado" / "Grass"))
    _winapi.CreateJunction(str(afuera), str(overwrite / "Grass"))
    assert proveedores_de_grass(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite) == ()
    assert not hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)


def test_un_mod_o_overwrite_enlazado_no_es_proveedor(tmp_path: pathlib.Path) -> None:
    """La guarda anti-enlaces cubre también la carpeta raíz del mod y el ``overwrite``."""
    modlist_txt, mods, _ = _instancia(tmp_path, "+Enlazado\n")
    afuera = tmp_path / "afuera"
    _cgid(afuera / "Grass")
    overwrite_enlazado = tmp_path / "overwrite_enlace"
    try:
        (mods / "Enlazado").symlink_to(afuera, target_is_directory=True)
        overwrite_enlazado.symlink_to(afuera, target_is_directory=True)
    except OSError:
        pytest.skip("no se pueden crear enlaces en este sistema")
    assert proveedores_de_grass(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite_enlazado) == ()
    assert not hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite_enlazado)


@pytest.mark.skipif(os.name != "nt", reason="los junctions son de Windows")
def test_un_mod_o_overwrite_junction_no_es_proveedor(tmp_path: pathlib.Path) -> None:
    """Un junction en ``mods/<mod>`` o en ``overwrite`` no puede colar caché externa al overlay."""
    import _winapi

    modlist_txt, mods, _ = _instancia(tmp_path, "+Enlazado\n")
    afuera = tmp_path / "afuera"
    _cgid(afuera / "Grass")
    overwrite_junction = tmp_path / "overwrite_junction"
    _winapi.CreateJunction(str(afuera), str(mods / "Enlazado"))
    _winapi.CreateJunction(str(afuera), str(overwrite_junction))
    assert proveedores_de_grass(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite_junction) == ()
    assert not hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite_junction)


def test_un_mod_deshabilitado_no_aporta_cache(tmp_path: pathlib.Path) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "-Grass Cache\n")
    _cgid(mods / "Grass Cache" / "Grass")
    assert not hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)


def test_un_modlist_malformado_es_sin_cache(tmp_path: pathlib.Path) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Grass Cache\nlinea rota\n")
    _cgid(mods / "Grass Cache" / "Grass")
    assert not hay_cache_de_pasto_visible(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)


def test_proveedores_en_orden_de_prioridad_con_overwrite_al_final(tmp_path: pathlib.Path) -> None:
    """Prioridad creciente («último gana»): MO2 pone el ``overwrite`` por encima de todo mod."""
    # modlist.txt en disco va de MAYOR a menor prioridad.
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Alto\n+Sin Grass\n+Bajo\n")
    _cgid(mods / "Alto" / "Grass")
    _cgid(mods / "Bajo" / "grass")
    (mods / "Sin Grass").mkdir()
    _cgid(overwrite / "GRASS")

    proveedores = proveedores_de_grass(modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite)

    assert [(p.origen, p.mod) for p in proveedores] == [("mod", "Bajo"), ("mod", "Alto"), ("overwrite", None)]
    assert proveedores[0].carpeta == mods / "Bajo" / "grass"
    assert proveedores[-1].carpeta == overwrite / "GRASS"


# --- censo (I-4) ------------------------------------------------------------------------------

#: Literales que delatan a un lector propio de la caché de pasto.
_LITERALES_DE_CACHE = frozenset({".cgid", "*.cgid", ".dgid", ".fail", "Grass", "grass", "GRASS"})

#: Módulos de ``sky_claw/`` con esos literales fuera de un docstring, por igualdad literal. Un
#: lector nuevo rompe el censo: o usa ``grass_overlay`` o se decide su exención acá.
#:  - ``grass_overlay``: el lector único.
#:  - ``grass_cache_runner`` y ``grass_cache_safety``: inventarían el directorio de SALIDA de
#:    NGIO (``overwrite/Grass``, que reciben ya resuelto) para el veredicto y el respaldo, no
#:    contestan «¿hay caché visible?». Migrarlos queda fuera de PR-B.
#:  - ``asset_scanner``: ``"grass"`` es una categoría de assets, no la caché.
#:  - ``seasons_ini``: ``"Grass"`` es el nombre de clave INI en ``po3_SeasonsOfSkyrim.ini``, no la caché.
CENSO_DE_LECTORES_DE_CACHE: dict[str, frozenset[str]] = {
    # Identificador de trabajo e icono del panel. Ambas superficies consultan al servicio.
    "sky_claw/app/agent/tools/grass_tools.py": frozenset({"grass"}),
    "sky_claw/app/gui/views/grass_panel.py": frozenset({"grass"}),
    "sky_claw/local/assets/asset_scanner.py": frozenset({"grass"}),
    "sky_claw/local/mo2/grass_overlay.py": frozenset({".cgid", "Grass", "grass"}),
    "sky_claw/local/tools/grass_cache_runner.py": frozenset({"*.cgid", ".cgid", ".dgid", ".fail"}),
    "sky_claw/local/tools/grass_cache_safety.py": frozenset({".cgid", ".dgid", ".fail"}),
    # PR-H: inventaría y verifica los .cgid del directorio de salida contra el manifiesto v1.
    "sky_claw/local/tools/grass_manifiesto.py": frozenset({".cgid"}),
    # PR-K: copia los .cgid certificados de overwrite/Grass a `<mod>/grass/` (D-K4: sólo .cgid).
    "sky_claw/local/tools/grass_publicacion.py": frozenset({".cgid", "grass"}),
    # Verifica la carpeta física del mod contra su manifiesto para comparar las entradas de las etapas 5 a 7.
    "sky_claw/local/tools/grass_salida_dag.py": frozenset({"grass"}),
    # PR-L: resuelve `grass/` con la variante estricta del lector único; el `.cgid` sólo valida que el journal de
    # SU apartado nombre `.cgid` (una ruta ajena en un journal adulterado nunca se mueve).
    "sky_claw/local/tools/grass_activacion.py": frozenset({".cgid"}),
    "sky_claw/local/tools/seasons_ini.py": frozenset({"Grass"}),
}


def _literales_fuera_de_docstrings(arbol: ast.AST) -> set[str]:
    docstrings: set[int] = set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and nodo.body:
            primero = nodo.body[0]
            if isinstance(primero, ast.Expr) and isinstance(primero.value, ast.Constant):
                docstrings.add(id(primero.value))
    return {
        nodo.value
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Constant)
        and isinstance(nodo.value, str)
        and id(nodo) not in docstrings
        and nodo.value in _LITERALES_DE_CACHE
    }


def test_censo_de_modulos_que_leen_la_cache_de_pasto() -> None:
    encontrados: dict[str, frozenset[str]] = {}
    for ruta in sorted((RAIZ_REPO / "sky_claw").rglob("*.py")):
        literales = _literales_fuera_de_docstrings(ast.parse(ruta.read_text(encoding="utf-8")))
        if literales:
            encontrados[ruta.relative_to(RAIZ_REPO).as_posix()] = frozenset(literales)
    assert encontrados == CENSO_DE_LECTORES_DE_CACHE


def test_las_rutas_de_la_cache_de_ngio_salen_del_lector_unico() -> None:
    """Los dos sitios que arman ``overwrite/Grass`` para el ritual y el fence son hermanos."""
    for rel in ("sky_claw/app/orchestrator/grass_runtime_deps.py", "sky_claw/local/mo2/vfs_worker.py"):
        arbol = ast.parse((RAIZ_REPO / rel).read_text(encoding="utf-8"))
        nombres = {n.id for n in ast.walk(arbol) if isinstance(n, ast.Name)} | {
            n.attr for n in ast.walk(arbol) if isinstance(n, ast.Attribute)
        }
        assert "carpeta_grass" in nombres, rel


def test_hay_cache_de_pasto_visible_tiene_una_sola_definicion() -> None:
    definiciones = [
        ruta.relative_to(RAIZ_REPO).as_posix()
        for ruta in (RAIZ_REPO / "sky_claw").rglob("*.py")
        for nodo in ast.walk(ast.parse(ruta.read_text(encoding="utf-8")))
        if isinstance(nodo, ast.FunctionDef) and nodo.name in {"hay_cache_de_pasto_visible", "_tiene_cgid"}
    ]
    assert definiciones == ["sky_claw/local/mo2/grass_overlay.py"]
    assert grass_overlay.hay_cache_de_pasto_visible is hay_cache_de_pasto_visible


# --- PR-D: tabla I-2 (el ``grass/`` del clon tiene que ser exactamente el ``overwrite``) ------------
#
# NGIO en modo NEW/REBUILD hace ``remove()`` de cada ``.cgid``/``.dgid``/``.fail`` que ve en
# ``Data/Grass`` a través de USVFS. Todo proveedor de ``grass/`` distinto del ``overwrite`` es, por lo
# tanto, un archivo del usuario al alcance del borrado. La tabla decide qué se apaga en el clon
# (``excluible``), qué frena el ritual (``bloqueante``) y qué se permite (``permitido``).

PERFIL_I2 = "Default"
MOD_PROPIO = "SkyClaw - Grass Cache [Default]"


def _clasificar_i2(
    modlist_txt: pathlib.Path,
    mods: pathlib.Path,
    overwrite: pathlib.Path,
    game_path: pathlib.Path | None = None,
) -> tuple[grass_overlay.ProveedorClasificado, ...]:
    return grass_overlay.clasificar_proveedores_de_grass(
        perfil=PERFIL_I2,
        modlist_txt=modlist_txt,
        mods_dir=mods,
        overwrite_dir=overwrite,
        game_path=game_path,
    )


def _clases(proveedores: tuple[grass_overlay.ProveedorClasificado, ...]) -> list[tuple[str, str | None, str]]:
    return [(p.origen, p.mod, p.clase.value) for p in proveedores]


def _mod_de_cache_publicado(mods: pathlib.Path, nombre: str = MOD_PROPIO, *, grafia: str = "grass") -> pathlib.Path:
    """El mod que publica PR-K/PR-L: ``grass/``, manifiesto y los dos INIs de consumo."""
    mod = mods / nombre
    _cgid(mod / grafia)
    (mod / "skyclaw_grass_manifest.json").write_text("{}", encoding="utf-8")
    plugins = mod / "SKSE" / "Plugins"
    plugins.mkdir(parents=True)
    (plugins / "GrassControl.ini").write_text("[GrassConfig]\n", encoding="utf-8")
    (plugins / "GrassCacheHelperNG.ini").write_text("[Settings]\nSetGrassLoadCreate = 0\n", encoding="utf-8")
    return mod


def test_la_tabla_i2_esta_congelada() -> None:
    """Igualdad literal: una clase nueva o un veredicto cambiado rompen el ancla hasta decidir su receta."""
    assert {clase.value: veredicto.value for clase, veredicto in grass_overlay.TABLA_I2.items()} == {
        "overwrite": "permitido",
        "mod_de_cache_propio": "excluible",
        "mod_solo_cache": "excluible",
        "mod_de_cache_ajeno": "bloqueante",
        "mod_hibrido": "bloqueante",
        "enlace": "bloqueante",
        "ilegible": "bloqueante",
        "data_fisico": "bloqueante",
    }
    assert set(grass_overlay.TABLA_I2) == set(grass_overlay.ClaseProveedorGrass)
    assert {v.value for v in grass_overlay.VeredictoI2} == {"permitido", "excluible", "bloqueante"}


@pytest.mark.parametrize("grafia", GRAFIAS)
def test_el_mod_de_cache_propio_legitimo_es_excluible(tmp_path: pathlib.Path, grafia: str) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, f"+{MOD_PROPIO.upper()}\n")
    _mod_de_cache_publicado(mods, grafia=grafia)
    (mods / MOD_PROPIO / "meta.ini").write_text("[General]\n", encoding="utf-8")
    proveedores = _clasificar_i2(modlist_txt, mods, overwrite)
    assert _clases(proveedores) == [("mod", MOD_PROPIO.upper(), "mod_de_cache_propio")]
    assert proveedores[0].veredicto is grass_overlay.VeredictoI2.EXCLUIBLE


@pytest.mark.parametrize(
    "intruso",
    [
        "Plugin.esp",
        "Maestro.ESM",
        "Ligero.esl",
        "Assets.bsa",
        "Assets.ba2",
        "SKSE/Plugins/Otra.dll",
        "SKSE/Plugins/Otro.ini",
        "SKSE/Otro.txt",
        "meshes/arbol.nif",
        "textures/pasto.dds",
    ],
)
def test_el_mod_de_cache_propio_contaminado_es_hibrido(tmp_path: pathlib.Path, intruso: str) -> None:
    """Un ``[P]`` con algo más que sus entradas legítimas no se apaga a ciegas: bloquea."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, f"+{MOD_PROPIO}\n")
    mod = _mod_de_cache_publicado(mods)
    destino = mod / intruso
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(b"x")
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [("mod", MOD_PROPIO, "mod_hibrido")]


def test_un_mod_solo_cache_es_excluible(tmp_path: pathlib.Path) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Pasto Ajeno\n")
    _cgid(mods / "Pasto Ajeno" / "GRASS", f"{CELDA}.WIN.cgid")
    (mods / "Pasto Ajeno" / "meta.ini").write_text("[General]\n", encoding="utf-8")
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [("mod", "Pasto Ajeno", "mod_solo_cache")]


@pytest.mark.parametrize(
    "extra",
    ["Paisaje.esp", "Paisaje.bsa", "meshes/x.nif", "SKSE/Plugins/GrassControl.ini", "leeme.txt"],
)
def test_un_mod_tercero_con_grass_y_algo_mas_es_hibrido(tmp_path: pathlib.Path, extra: str) -> None:
    """D-D3 (a): apagarlo rompería plugins/assets del clon o cambiaría la config de NGIO; nunca se muta."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Paisaje\n")
    _cgid(mods / "Paisaje" / "grass")
    destino = mods / "Paisaje" / extra
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(b"x")
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [("mod", "Paisaje", "mod_hibrido")]


def test_el_mod_de_cache_de_otro_perfil_bloquea(tmp_path: pathlib.Path) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+SkyClaw - Grass Cache [Otro]\n")
    _mod_de_cache_publicado(mods, "SkyClaw - Grass Cache [Otro]")
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [
        ("mod", "SkyClaw - Grass Cache [Otro]", "mod_de_cache_ajeno")
    ]


def test_un_grass_sin_artefactos_no_es_proveedor(tmp_path: pathlib.Path) -> None:
    """NGIO solo borra ``.cgid``/``.dgid``/``.fail``: un ``grass/`` con un leeme no está a su alcance."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Con Leeme\n")
    (mods / "Con Leeme" / "Grass").mkdir(parents=True)
    (mods / "Con Leeme" / "Grass" / "leeme.txt").write_text("hola", encoding="utf-8")
    (mods / "Con Leeme" / "Plugin.esp").write_bytes(b"x")
    assert _clasificar_i2(modlist_txt, mods, overwrite) == ()


def test_un_cgid_vacio_tambien_cuenta(tmp_path: pathlib.Path) -> None:
    """NGIO borra el archivo aunque esté vacío: para I-2 cuenta (no es «caché visible», pero se pierde)."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Vacio\n")
    _cgid(mods / "Vacio" / "Grass", contenido=b"")
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [("mod", "Vacio", "mod_solo_cache")]


def test_un_grass_con_artefactos_en_subcarpetas_cuenta(tmp_path: pathlib.Path) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Anidado\n")
    _cgid(mods / "Anidado" / "Grass" / "sub")
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [("mod", "Anidado", "mod_solo_cache")]


def test_un_mod_deshabilitado_o_ausente_no_es_proveedor(tmp_path: pathlib.Path) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "-Apagado\n+Ausente\n")
    _cgid(mods / "Apagado" / "Grass")
    assert _clasificar_i2(modlist_txt, mods, overwrite) == ()


def test_el_overwrite_con_cache_es_permitido(tmp_path: pathlib.Path) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "")
    _cgid(overwrite / "grass")
    proveedores = _clasificar_i2(modlist_txt, mods, overwrite)
    assert _clases(proveedores) == [("overwrite", None, "overwrite")]
    assert proveedores[0].veredicto is grass_overlay.VeredictoI2.PERMITIDO


@pytest.mark.parametrize("data", ["Data", "data", "DATA"])
def test_el_data_fisico_con_cache_bloquea(tmp_path: pathlib.Path, data: str) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "")
    juego = tmp_path / "juego"
    _cgid(juego / data / "Grass")
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite, juego)) == [("data", None, "data_fisico")]


def test_el_data_fisico_sin_artefactos_no_es_proveedor(tmp_path: pathlib.Path) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "")
    juego = tmp_path / "juego"
    (juego / "Data" / "Grass").mkdir(parents=True)
    assert _clasificar_i2(modlist_txt, mods, overwrite, juego) == ()


def test_el_orden_es_data_mods_por_prioridad_y_overwrite(tmp_path: pathlib.Path) -> None:
    # modlist.txt en disco va de MAYOR a menor prioridad.
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Alto\n+Bajo\n")
    juego = tmp_path / "juego"
    _cgid(juego / "Data" / "Grass")
    _cgid(mods / "Bajo" / "Grass")
    _cgid(mods / "Alto" / "Grass")
    _cgid(overwrite / "Grass")
    assert [(p.origen, p.mod) for p in _clasificar_i2(modlist_txt, mods, overwrite, juego)] == [
        ("data", None),
        ("mod", "Bajo"),
        ("mod", "Alto"),
        ("overwrite", None),
    ]


def test_un_modlist_ambiguo_bloquea_en_vez_de_ignorarse(tmp_path: pathlib.Path) -> None:
    """A diferencia de ``proveedores_de_grass`` («sin caché»), para borrar «no lo pude leer» bloquea."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Repetido\n+repetido\n")
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [("modlist", None, "ilegible")]


def _enlazar(enlace: pathlib.Path, destino: pathlib.Path, *, directorio: bool = True) -> None:
    try:
        enlace.symlink_to(destino, target_is_directory=directorio)
    except OSError:
        pytest.skip("no se pueden crear enlaces en este sistema")


@pytest.mark.parametrize("donde", ["mod", "overwrite"])
def test_un_grass_enlazado_bloquea(tmp_path: pathlib.Path, donde: str) -> None:
    """USVFS sigue el enlace: NGIO borraría en el destino. Para leer no cuenta; para borrar bloquea."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Enlazado\n")
    afuera = tmp_path / "afuera"
    _cgid(afuera)
    base = mods / "Enlazado" if donde == "mod" else overwrite
    base.mkdir(exist_ok=True)
    _enlazar(base / "Grass", afuera)
    assert [p.clase.value for p in _clasificar_i2(modlist_txt, mods, overwrite)] == ["enlace"]


@pytest.mark.parametrize("anidado", ["archivo", "carpeta"])
def test_un_enlace_dentro_de_grass_bloquea(tmp_path: pathlib.Path, anidado: str) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Anidado\n")
    afuera = tmp_path / "afuera"
    real = _cgid(afuera)
    grass = mods / "Anidado" / "Grass"
    grass.mkdir(parents=True)
    if anidado == "archivo":
        _enlazar(grass / real.name, real, directorio=False)
    else:
        _enlazar(grass / "sub", afuera)
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [("mod", "Anidado", "enlace")]


def test_un_mod_enlazado_que_trae_grass_bloquea(tmp_path: pathlib.Path) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Enlazado\n")
    afuera = tmp_path / "afuera"
    _cgid(afuera / "Grass")
    _enlazar(mods / "Enlazado", afuera)
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [("mod", "Enlazado", "enlace")]


def test_un_data_grass_enlazado_bloquea(tmp_path: pathlib.Path) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "")
    juego = tmp_path / "juego"
    (juego / "Data").mkdir(parents=True)
    afuera = tmp_path / "afuera"
    _cgid(afuera)
    _enlazar(juego / "Data" / "Grass", afuera)
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite, juego)) == [("data", None, "enlace")]


@pytest.mark.skipif(os.name != "nt", reason="los junctions son de Windows")
def test_un_grass_junction_bloquea(tmp_path: pathlib.Path) -> None:
    from tests._symlink_guard import crear_junction

    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Junction\n")
    afuera = tmp_path / "afuera"
    _cgid(afuera)
    (mods / "Junction").mkdir()
    motivo = crear_junction(mods / "Junction" / "Grass", afuera)
    assert motivo is None, motivo
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [("mod", "Junction", "enlace")]


@pytest.mark.parametrize("que", ["grass", "subcarpeta", "mod"])
def test_un_proveedor_ilegible_bloquea(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, que: str) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Ilegible\n")
    _cgid(mods / "Ilegible" / "Grass" / "sub")
    ilegible = {
        "grass": mods / "Ilegible" / "Grass",
        "subcarpeta": mods / "Ilegible" / "Grass" / "sub",
        "mod": mods / "Ilegible",
    }[que]
    _proveedor_ilegible(monkeypatch, ilegible)
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [("mod", "Ilegible", "ilegible")]


@pytest.mark.parametrize("que", ["juego", "data", "grass"])
def test_un_data_ilegible_bloquea(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, que: str) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "")
    juego = tmp_path / "juego"
    _cgid(juego / "Data" / "Grass")
    ilegible = {"juego": juego, "data": juego / "Data", "grass": juego / "Data" / "Grass"}[que]
    _proveedor_ilegible(monkeypatch, ilegible)
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite, juego)) == [("data", None, "ilegible")]


def test_cada_bloqueante_trae_un_mensaje_accionable(tmp_path: pathlib.Path) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Paisaje\n")
    _cgid(mods / "Paisaje" / "grass")
    (mods / "Paisaje" / "Paisaje.esp").write_bytes(b"x")
    (proveedor,) = _clasificar_i2(modlist_txt, mods, overwrite)
    assert "Paisaje" in proveedor.mensaje and "grass" in proveedor.mensaje


def test_ganador_del_overlay_respeta_la_prioridad(tmp_path: pathlib.Path) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Alto\n-Apagado\n+Bajo\n")
    juego = tmp_path / "juego"
    rel = pathlib.PurePosixPath("SKSE/Plugins/Algo.ini")
    for base in (juego / "Data", mods / "Bajo", mods / "Alto", mods / "Apagado", overwrite):
        (base / "skse" / "PLUGINS").mkdir(parents=True, exist_ok=True)
        (base / "skse" / "PLUGINS" / "algo.INI").write_text(base.name, encoding="utf-8")

    def ganador() -> str | None:
        ruta = grass_overlay.ganador_del_overlay(
            rel, modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite, game_path=juego
        )
        return None if ruta is None else ruta.read_text(encoding="utf-8")

    assert ganador() == "overwrite"
    (overwrite / "skse" / "PLUGINS" / "algo.INI").unlink()
    assert ganador() == "Alto"
    (mods / "Alto" / "skse" / "PLUGINS" / "algo.INI").unlink()
    assert ganador() == "Bajo"
    (mods / "Bajo" / "skse" / "PLUGINS" / "algo.INI").unlink()
    assert ganador() == "Data"
    (juego / "Data" / "skse" / "PLUGINS" / "algo.INI").unlink()
    assert ganador() is None


def test_ganador_del_overlay_falla_cerrado_ante_un_enlace(tmp_path: pathlib.Path) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Mod\n")
    afuera = tmp_path / "afuera"
    (afuera / "Plugins").mkdir(parents=True)
    (afuera / "Plugins" / "Algo.ini").write_text("x", encoding="utf-8")
    (mods / "Mod").mkdir()
    _enlazar(mods / "Mod" / "SKSE", afuera)
    with pytest.raises(OSError):
        grass_overlay.ganador_del_overlay(
            pathlib.PurePosixPath("SKSE/Plugins/Algo.ini"),
            modlist_txt=modlist_txt,
            mods_dir=mods,
            overwrite_dir=overwrite,
            game_path=None,
        )


# --- PR-D, revisión de #1222 ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("perfil", "mod", "clase"),
    [
        pytest.param("Straße", "SkyClaw - Grass Cache [Strasse]", "mod_de_cache_ajeno", id="sz-vs-ss"),
        pytest.param("Strasse", "SkyClaw - Grass Cache [Straße]", "mod_de_cache_ajeno", id="ss-vs-sz"),
        pytest.param("Straße", "SKYCLAW - GRASS CACHE [STRAßE]", "mod_de_cache_propio", id="mayusculas"),
    ],
)
def test_la_identidad_del_mod_propio_usa_lower_y_no_casefold(
    tmp_path: pathlib.Path, perfil: str, mod: str, clase: str
) -> None:
    """#838: NTFS distingue ``Straße`` de ``Strasse``; la caché de otro perfil no se confunde con la propia."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, f"+{mod}\n")
    _mod_de_cache_publicado(mods, mod)
    proveedores = grass_overlay.clasificar_proveedores_de_grass(
        perfil=perfil, modlist_txt=modlist_txt, mods_dir=mods, overwrite_dir=overwrite, game_path=None
    )
    assert _clases(proveedores) == [("mod", mod, clase)]


def test_los_mods_excluidos_del_clon_no_cuentan_como_proveedores(tmp_path: pathlib.Path) -> None:
    """Los ``conflicting_mods`` no se montan al generar: el clasificador los descuenta (sin mayúsculas)."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Hibrido\n+Otro Hibrido\n")
    for nombre in ("Hibrido", "Otro Hibrido"):
        _cgid(mods / nombre / "grass")
        (mods / nombre / "Pasto.esp").write_bytes(b"TES4")
    proveedores = grass_overlay.clasificar_proveedores_de_grass(
        perfil=PERFIL_I2,
        modlist_txt=modlist_txt,
        mods_dir=mods,
        overwrite_dir=overwrite,
        game_path=None,
        mods_excluidos=("HIBRIDO",),
    )
    assert _clases(proveedores) == [("mod", "Otro Hibrido", "mod_hibrido")]


@pytest.mark.parametrize("donde", ["overwrite", "mod", "data"])
def test_ganador_del_overlay_rechaza_una_raiz_de_capa_enlazada(tmp_path: pathlib.Path, donde: str) -> None:
    """Un enlace en la RAÍZ de la capa (no solo dentro) también falla cerrado: no se lee a través de él."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Mod\n")
    afuera = tmp_path / "afuera"
    (afuera / "SKSE" / "Plugins").mkdir(parents=True)
    (afuera / "SKSE" / "Plugins" / "Algo.ini").write_text("x", encoding="utf-8")
    juego = tmp_path / "juego"
    juego.mkdir()
    if donde == "overwrite":
        overwrite.rmdir()
        _enlazar(overwrite, afuera)
    elif donde == "mod":
        _enlazar(mods / "Mod", afuera)
    else:
        _enlazar(juego / "Data", afuera)
    with pytest.raises(OSError, match="enlace"):
        grass_overlay.ganador_del_overlay(
            pathlib.PurePosixPath("SKSE/Plugins/Algo.ini"),
            modlist_txt=modlist_txt,
            mods_dir=mods,
            overwrite_dir=overwrite,
            game_path=juego,
        )


# --- PR-D: [P]/[Q] sin caché (revisión de CodeRabbit sobre 9f98c113) ---------------------------
#
# Un mod de caché de Sky-Claw (el propio ``[P]`` o el de otro perfil ``[Q]``) con ``grass/`` vacío o
# ausente no le da a NGIO nada que borrar, pero SUS INIs de consumo siguen en el overlay del clon:
# el ``GrassControl.ini`` congelado reabre D2 y su ``SetGrassLoadCreate=0`` gana. La identidad de
# caché, no la cantidad de artefactos, decide si se clasifica.

ESTADOS_SIN_CACHE = ("grass_vacio", "grass_ausente")


def _mod_de_cache_sin_cache(mods: pathlib.Path, nombre: str, estado: str) -> pathlib.Path:
    """Un mod de caché publicado al que le quedan sus INIs y manifiesto, pero ningún artefacto."""
    mod = _mod_de_cache_publicado(mods, nombre)
    for artefacto in (mod / "grass").iterdir():
        artefacto.unlink()
    if estado == "grass_ausente":
        (mod / "grass").rmdir()
    return mod


@pytest.mark.parametrize("estado", ESTADOS_SIN_CACHE)
def test_el_mod_de_cache_propio_sin_cache_sigue_siendo_excluible(tmp_path: pathlib.Path, estado: str) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, f"+{MOD_PROPIO}\n")
    _mod_de_cache_sin_cache(mods, MOD_PROPIO, estado)
    (mods / MOD_PROPIO / "meta.ini").write_text("[General]\n", encoding="utf-8")
    proveedores = _clasificar_i2(modlist_txt, mods, overwrite)
    assert _clases(proveedores) == [("mod", MOD_PROPIO, "mod_de_cache_propio")]
    assert proveedores[0].veredicto is grass_overlay.VeredictoI2.EXCLUIBLE


@pytest.mark.parametrize("estado", ESTADOS_SIN_CACHE)
@pytest.mark.parametrize("intruso", ["Plugin.esp", "SKSE/Plugins/Otra.dll", "textures/pasto.dds"])
def test_el_mod_de_cache_propio_contaminado_sin_cache_bloquea(
    tmp_path: pathlib.Path, estado: str, intruso: str
) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, f"+{MOD_PROPIO}\n")
    mod = _mod_de_cache_sin_cache(mods, MOD_PROPIO, estado)
    destino = mod / intruso
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(b"x")
    proveedores = _clasificar_i2(modlist_txt, mods, overwrite)
    assert _clases(proveedores) == [("mod", MOD_PROPIO, "mod_hibrido")]
    # El mensaje no puede prometer una caché que no hay: nombra los INIs que quedarían en el clon.
    assert "INI" in proveedores[0].mensaje
    assert "con caché de pasto" not in proveedores[0].mensaje


@pytest.mark.parametrize("estado", ESTADOS_SIN_CACHE)
def test_el_mod_de_cache_de_otro_perfil_sin_cache_bloquea(tmp_path: pathlib.Path, estado: str) -> None:
    ajeno = "SkyClaw - Grass Cache [Otro]"
    modlist_txt, mods, overwrite = _instancia(tmp_path, f"+{ajeno}\n")
    _mod_de_cache_sin_cache(mods, ajeno, estado)
    proveedores = _clasificar_i2(modlist_txt, mods, overwrite)
    assert _clases(proveedores) == [("mod", ajeno, "mod_de_cache_ajeno")]
    assert proveedores[0].veredicto is grass_overlay.VeredictoI2.BLOQUEANTE


@pytest.mark.parametrize("nombre", [MOD_PROPIO, "SkyClaw - Grass Cache [Otro]"])
@pytest.mark.parametrize("estado", ESTADOS_SIN_CACHE)
def test_un_mod_de_cache_sin_cache_enlazado_bloquea(tmp_path: pathlib.Path, nombre: str, estado: str) -> None:
    """La raíz del mod es un symlink: no se inspecciona a través del enlace, bloquea."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, f"+{nombre}\n")
    afuera = _mod_de_cache_sin_cache(tmp_path / "afuera", nombre, estado)
    _enlazar(mods / nombre, afuera)
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [("mod", nombre, "enlace")]


def test_el_grass_vacio_enlazado_del_mod_propio_bloquea(tmp_path: pathlib.Path) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, f"+{MOD_PROPIO}\n")
    mod = _mod_de_cache_sin_cache(mods, MOD_PROPIO, "grass_ausente")
    (tmp_path / "vacio").mkdir()
    _enlazar(mod / "grass", tmp_path / "vacio")
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [("mod", MOD_PROPIO, "enlace")]


@pytest.mark.skipif(os.name != "nt", reason="los junctions son de Windows")
@pytest.mark.parametrize("estado", ESTADOS_SIN_CACHE)
def test_un_mod_de_cache_propio_sin_cache_junction_bloquea(tmp_path: pathlib.Path, estado: str) -> None:
    from tests._symlink_guard import crear_junction

    modlist_txt, mods, overwrite = _instancia(tmp_path, f"+{MOD_PROPIO}\n")
    afuera = _mod_de_cache_sin_cache(tmp_path / "afuera", MOD_PROPIO, estado)
    motivo = crear_junction(mods / MOD_PROPIO, afuera)
    assert motivo is None, motivo
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [("mod", MOD_PROPIO, "enlace")]


@pytest.mark.parametrize("estado", ESTADOS_SIN_CACHE)
def test_un_mod_de_cache_propio_sin_cache_ilegible_bloquea(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, estado: str
) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, f"+{MOD_PROPIO}\n")
    _mod_de_cache_sin_cache(mods, MOD_PROPIO, estado)
    _proveedor_ilegible(monkeypatch, mods / MOD_PROPIO)
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [("mod", MOD_PROPIO, "ilegible")]


def test_un_mod_tercero_sin_cache_sigue_sin_ser_proveedor(tmp_path: pathlib.Path) -> None:
    """La identidad de caché es lo que amplía la clasificación: un mod cualquiera sin artefactos no aparece."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Paisaje\n")
    (mods / "Paisaje" / "grass").mkdir(parents=True)
    (mods / "Paisaje" / "SKSE" / "Plugins").mkdir(parents=True)
    (mods / "Paisaje" / "SKSE" / "Plugins" / "GrassControl.ini").write_text("[GrassConfig]\n", encoding="utf-8")
    assert _clasificar_i2(modlist_txt, mods, overwrite) == ()


def test_un_mod_de_cache_propio_sin_cache_que_se_vuelve_ilegible_al_mirar_la_raiz_bloquea(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Carrera: la raíz se lee al escanear y falla al re-mirarla para decidir el enlace: fail-closed."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, f"+{MOD_PROPIO}\n")
    raiz = _mod_de_cache_sin_cache(mods, MOD_PROPIO, "grass_ausente")
    lstat_real = pathlib.Path.lstat
    vistas = {"n": 0}

    def _lstat(self: pathlib.Path) -> os.stat_result:
        if self == raiz:
            vistas["n"] += 1
            if vistas["n"] > 1:
                raise PermissionError(13, "acceso denegado", str(self))
        return lstat_real(self)

    monkeypatch.setattr(pathlib.Path, "lstat", _lstat)
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [("mod", MOD_PROPIO, "ilegible")]


# ---------------------------------------------------------------------------
# PR-D: el predicado de I-2 es el de borrado de NGIO, no el de nombre de celda
# ---------------------------------------------------------------------------
# ``Init()`` de NGIO-NG 1.0.13 borra TODO ``.cgid``/``.dgid``/``.fail`` de ``Data/Grass`` por
# extensión (``grass_cache_safety``): un nombre que ``clasificar`` no reconoce como celda se pierde
# igual. ``clasificar`` sigue decidiendo qué es caché consumible; I-2 decide qué puede borrar NGIO.

NO_CELDAS = (
    f"{CELDA}.extra.cgid",
    "foo.cgid",
    "foo.dgid",
    "foo.fail",
    "FOO.CGID",
    "Tamriel.Dgid",
)


def test_el_predicado_de_i2_es_el_de_borrado_de_ngio() -> None:
    """Ancla: lo que ``Init()`` de NGIO-NG 1.0.13 borra, congelado por igualdad literal.

    Cambiar la versión fijada de NGIO-NG obliga a reverificar el predicado en su fuente.
    """
    assert {".cgid", ".dgid", ".fail"} == grass_overlay.EXTENSIONES_BORRADAS_POR_NGIO


@pytest.mark.parametrize("nombre", NO_CELDAS)
def test_un_archivo_que_ngio_borra_sin_nombre_de_celda_vuelve_proveedor_al_mod(
    tmp_path: pathlib.Path, nombre: str
) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Paisaje\n")
    _cgid(mods / "Paisaje" / "Grass", nombre)
    (mods / "Paisaje" / "Landscape.esp").write_bytes(b"x")
    assert grass_overlay.clasificar(nombre) is None
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [("mod", "Paisaje", "mod_hibrido")]


@pytest.mark.parametrize("nombre", NO_CELDAS)
def test_un_archivo_que_ngio_borra_sin_nombre_de_celda_en_el_data_fisico_bloquea(
    tmp_path: pathlib.Path, nombre: str
) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "")
    juego = tmp_path / "juego"
    _cgid(juego / "Data" / "Grass", nombre)
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite, juego)) == [("data", None, "data_fisico")]


@pytest.mark.parametrize("nombre", NO_CELDAS)
def test_un_archivo_que_ngio_borra_sin_nombre_de_celda_en_otro_perfil_bloquea(
    tmp_path: pathlib.Path, nombre: str
) -> None:
    ajeno = "SkyClaw - Grass Cache [Otro]"
    modlist_txt, mods, overwrite = _instancia(tmp_path, f"+{ajeno}\n")
    _cgid(mods / ajeno / "Grass", nombre)
    assert _clases(_clasificar_i2(modlist_txt, mods, overwrite)) == [("mod", ajeno, "mod_de_cache_ajeno")]


@pytest.mark.parametrize("nombre", ["leeme.txt", "foo.cgid.bak", "foo.cgidx", "cgid", ".cgid.txt"])
def test_lo_que_ngio_no_borra_sigue_sin_volver_proveedor(tmp_path: pathlib.Path, nombre: str) -> None:
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+Paisaje\n")
    _cgid(mods / "Paisaje" / "Grass", nombre)
    (mods / "Paisaje" / "Landscape.esp").write_bytes(b"x")
    assert _clasificar_i2(modlist_txt, mods, overwrite) == ()


# ---------------------------------------------------------------------------
# PR-E (#1228 ítem 2): ganador_del_overlay consume modlist_bytes autenticado
# ---------------------------------------------------------------------------


def test_ganador_del_overlay_usa_modlist_bytes_sin_releer_disco(tmp_path: pathlib.Path) -> None:
    """Si el disco mutó después de la captura autenticada, prevalecen los bytes en memoria."""
    modlist_txt, mods, overwrite = _instancia(tmp_path, "+ModB\n+ModA\n")
    ini_a = mods / "ModA" / "SKSE" / "Plugins" / "GrassCacheHelperNG.ini"
    ini_a.parent.mkdir(parents=True)
    ini_a.write_text("[Settings]\nSetGrassLoadCreate = 1\n", encoding="utf-8")
    ini_b = mods / "ModB" / "SKSE" / "Plugins" / "GrassCacheHelperNG.ini"
    ini_b.parent.mkdir(parents=True)
    ini_b.write_text("[Settings]\nSetGrassLoadCreate = 0\n", encoding="utf-8")

    # Captura autenticada solo habilita ModA (ModB deshabilitado).
    bytes_autenticados = b"-ModB\n+ModA\n"
    # En disco el modlist fue alterado para habilitar ModB por encima.
    modlist_txt.write_bytes(b"+ModB\n+ModA\n")

    ganador = grass_overlay.ganador_del_overlay(
        pathlib.PurePosixPath("SKSE/Plugins/GrassCacheHelperNG.ini"),
        modlist_txt=modlist_txt,
        mods_dir=mods,
        overwrite_dir=overwrite,
        game_path=None,
        modlist_bytes=bytes_autenticados,
    )
    assert ganador == ini_a


@pytest.mark.parametrize("capa", ["Data", "overwrite"])
def test_gch_fisico_no_atraviesa_enlaces(tmp_path: pathlib.Path, capa: str) -> None:
    externo = tmp_path / "externo"
    _cgid(externo / "Plugins", "GrassCacheHelperNG.dll")
    enlace = tmp_path / capa / "SKSE"
    enlace.parent.mkdir()
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(externo), str(enlace))
    else:
        enlace.symlink_to(externo, target_is_directory=True)
    with pytest.raises(OSError, match="enlace"):
        grass_overlay.capas_gch_fisicas(tmp_path, tmp_path)


def test_gch_fisico_enumera_ambas_capas_y_descarta_mohidden(tmp_path: pathlib.Path) -> None:
    juego = tmp_path / "Skyrim"
    for base in (tmp_path / "OVERWRITE", juego / "dAta"):
        carpeta = base / "SKSE" / "Plugins"
        _cgid(carpeta, "GrassCacheHelperNG.dll.mohidden")
    assert grass_overlay.capas_gch_fisicas(tmp_path, juego) == ()
    for base in (tmp_path / "OVERWRITE", juego / "dAta"):
        _cgid(base / "SKSE" / "Plugins", "GrassCacheHelperNG.DLL")
    assert grass_overlay.capas_gch_fisicas(tmp_path, juego) == ("overwrite", "Data")


def test_gch_fisico_rechaza_capas_ambiguas(tmp_path: pathlib.Path) -> None:
    (tmp_path / "Data").mkdir()
    if (tmp_path / "data").exists():
        pytest.skip("El volumen no distingue mayúsculas")
    _cgid(tmp_path / "data" / "SKSE" / "Plugins", "GrassCacheHelperNG.dll")
    with pytest.raises(OSError, match="ambigua"):
        grass_overlay.capas_gch_fisicas(tmp_path, tmp_path)


@pytest.mark.parametrize("capa", ["Data", "overwrite"])
def test_gch_rechaza_ancestro_redirigido_tras_admision(tmp_path: pathlib.Path, capa: str) -> None:
    from sky_claw.app.security.path_validator import PathValidator
    from sky_claw.local.mo2.vfs import MO2Controller

    padre = tmp_path / "admitido"
    juego = padre / "Skyrim" if capa == "Data" else tmp_path / "Skyrim"
    instancia = padre / "MO2" if capa == "overwrite" else tmp_path / "MO2"
    juego.mkdir(parents=True)
    instancia.mkdir(parents=True)
    mo2 = MO2Controller(instancia, path_validator=PathValidator(roots=[juego, instancia]), game_path=juego)
    assert grass_overlay.capas_gch_fisicas(mo2.data_root, mo2.game_path) == ()
    ajeno = padre.rename(tmp_path / "ajeno")
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(ajeno), str(padre))
    else:
        _enlazar(padre, ajeno)
    with pytest.raises(OSError):
        grass_overlay.capas_gch_fisicas(mo2.data_root, mo2.game_path)
