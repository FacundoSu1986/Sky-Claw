"""NP-A0d: ¿qué archivo de textura gana de verdad en el overlay de un perfil de Mod Organizer 2?

El generador nativo de parallax necesita saber, para cada ``textures/.../x_n.dds``, qué mod la provee en el perfil: medir sobre
el archivo equivocado (el de un mod que otro tapa) produce un ``_p.dds`` para una textura que el juego ni va a ver. Y la misma
pregunta, al revés, descubre un producto enmascarado: el mod de control que está POR ENCIMA de nuestra salida (#792 H12).

Qué se verifica, con discos reales (``tmp_path``) y sin mocks:

- la prioridad: gana el último de ``enabled`` (orden CRECIENTE, el de ``vfs_attestation.read_enabled_mods``, la única fuente de la
  semántica del ``modlist.txt``) y ``overwrite`` gana a todos;
- que el recorrido es el compartido (``links.iter_archivos_propios``): no entra a enlaces; los ``*.mohidden`` no están en el overlay;
- fail-closed: un mod habilitado sin carpeta, un nombre repetido o un árbol que pasa el tope no se resuelven "a ojo";
- las rutas virtuales se comparan sin distinguir mayúsculas (Windows) y se rechazan las que salen del árbol.

Límite: es una vista ESTRUCTURAL del perfil. No prueba que USVFS mapee lo que acá se resuelve (eso es el canary del broker) ni
considera el game data físico, que un mod siempre gana.
"""

from __future__ import annotations

import itertools
import pathlib
from collections.abc import Callable

import pytest

from sky_claw.local.mo2.ganadores import (
    TOPE_DE_ARCHIVOS_POR_DEFECTO,
    GanadoresDelPerfil,
    GanadoresError,
    indexar_ganadores,
)
from sky_claw.local.mo2.vfs_attestation import read_enabled_mods

_RUTA = "textures/architecture/whiterun/muro01_n.dds"


def _archivo(raiz: pathlib.Path, mod: str, ruta: str, contenido: bytes = b"x") -> pathlib.Path:
    destino = raiz / mod / pathlib.Path(*ruta.split("/"))
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(contenido)
    return destino


class Perfil:
    """Una instalación de MO2 mínima: ``<raiz>/mods/<mod>/...`` y ``<raiz>/overwrite``."""

    def __init__(self, raiz: pathlib.Path) -> None:
        self.raiz = raiz
        self.mods = raiz / "mods"
        self.mods.mkdir()
        self.overwrite = raiz / "overwrite"

    def mod(self, nombre: str, *rutas: str) -> None:
        (self.mods / nombre).mkdir(exist_ok=True)
        for ruta in rutas:
            _archivo(self.mods, nombre, ruta, nombre.encode())

    def en_overwrite(self, ruta: str) -> None:
        _archivo(self.raiz, "overwrite", ruta, b"overwrite")

    def indexar(self, *enabled: str, **kwargs: object) -> GanadoresDelPerfil:
        return indexar_ganadores(mods_dir=self.mods, data_root=self.raiz, enabled=enabled, **kwargs)  # type: ignore[arg-type]


@pytest.fixture
def perfil(tmp_path: pathlib.Path) -> Perfil:
    return Perfil(tmp_path)


# ---------------------------------------------------------------------------
# Prioridad
# ---------------------------------------------------------------------------


def test_gana_el_ultimo_mod_habilitado_que_provee_la_ruta(perfil: Perfil) -> None:
    perfil.mod("Base", _RUTA)
    perfil.mod("Retextura", _RUTA)

    ganador = perfil.indexar("Base", "Retextura").ganador(_RUTA)

    assert ganador is not None and ganador.capa == "Retextura"
    assert ganador.archivo.read_bytes() == b"Retextura"


def test_un_mod_de_mayor_prioridad_que_no_provee_la_ruta_no_tapa_nada(perfil: Perfil) -> None:
    perfil.mod("Base", _RUTA)
    perfil.mod("OtraCosa", "textures/otra/cosa_n.dds")

    ganador = perfil.indexar("Base", "OtraCosa").ganador(_RUTA)

    assert ganador is not None and ganador.capa == "Base"


def test_overwrite_gana_a_todos_los_mods(perfil: Perfil) -> None:
    perfil.mod("Base", _RUTA)
    perfil.mod("Retextura", _RUTA)
    perfil.en_overwrite(_RUTA)

    ganador = perfil.indexar("Base", "Retextura").ganador(_RUTA)

    assert ganador is not None and ganador.capa == "overwrite"
    assert ganador.archivo.read_bytes() == b"overwrite"


def test_una_ruta_que_nadie_provee_no_tiene_ganador(perfil: Perfil) -> None:
    perfil.mod("Base", _RUTA)

    assert perfil.indexar("Base").ganador("textures/no/existe_n.dds") is None


def test_un_mod_que_no_esta_habilitado_no_participa(perfil: Perfil) -> None:
    perfil.mod("Base", _RUTA)
    perfil.mod("Deshabilitado", _RUTA)  # existe en disco pero no figura en `enabled`

    ganador = perfil.indexar("Base").ganador(_RUTA)

    assert ganador is not None and ganador.capa == "Base"


def test_el_modlist_real_con_el_control_por_encima_de_la_salida_tapa_la_salida(
    perfil: Perfil, tmp_path: pathlib.Path
) -> None:
    """#792 H12: ``SkyClaw-Control-Visual`` (línea 3) está por ENCIMA de la salida real (línea 4) y gana la ruta."""
    ruta_p = "textures/architecture/whiterun/muro01_p.dds"
    perfil.mod("ParallaxGen Output")
    perfil.mod("SkyClaw-Control-Visual", ruta_p)
    perfil.mod("Sky-Claw - Native Parallax Output", ruta_p)
    modlist = tmp_path / "modlist.txt"
    modlist.write_text(
        "# This file was automatically generated by Mod Organizer.\n"
        "+ParallaxGen Output\n+SkyClaw-Control-Visual\n+Sky-Claw - Native Parallax Output\n",
        encoding="utf-8",
    )

    ganador = perfil.indexar(*read_enabled_mods(modlist)).ganador(ruta_p)

    assert ganador is not None and ganador.capa == "SkyClaw-Control-Visual"


def test_si_se_invierte_el_orden_del_modlist_gana_la_salida(perfil: Perfil, tmp_path: pathlib.Path) -> None:
    ruta_p = "textures/architecture/whiterun/muro01_p.dds"
    perfil.mod("SkyClaw-Control-Visual", ruta_p)
    perfil.mod("Sky-Claw - Native Parallax Output", ruta_p)
    modlist = tmp_path / "modlist.txt"
    modlist.write_text("+Sky-Claw - Native Parallax Output\n+SkyClaw-Control-Visual\n", encoding="utf-8")

    ganador = perfil.indexar(*read_enabled_mods(modlist)).ganador(ruta_p)

    assert ganador is not None and ganador.capa == "Sky-Claw - Native Parallax Output"


# ---------------------------------------------------------------------------
# A quién tapa el ganador
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "presentes",
    [c for n in range(5) for c in itertools.combinations(("Base", "Medio", "Arriba", "overwrite"), n)],
    ids=lambda c: "+".join(c) or "nadie",
)
def test_lo_tapado_es_la_capa_que_ganaria_si_la_ganadora_no_estuviera(
    perfil: Perfil, presentes: tuple[str, ...]
) -> None:
    """La definición, contra el propio resolutor y en todas las combinaciones de quién trae la ruta."""
    for mod in ("Base", "Medio", "Arriba"):
        perfil.mod(mod, *([_RUTA] if mod in presentes else []))
    if "overwrite" in presentes:
        perfil.en_overwrite(_RUTA)

    indice = perfil.indexar("Base", "Medio", "Arriba")

    ganador = indice.ganador(_RUTA)
    if ganador is not None:
        ganador.archivo.unlink()
    sin_el_ganador = perfil.indexar("Base", "Medio", "Arriba").ganador(_RUTA)
    assert indice.capa_tapada(_RUTA) == (None if sin_el_ganador is None else sin_el_ganador.capa)
    assert (indice.capa_tapada(_RUTA) is None) is (len(presentes) < 2)
    # Y al revés, preguntando por capa: la única que tapa algo es la ganadora, y solo si había otra.
    for capa in ("Base", "Medio", "Arriba", "overwrite"):
        tapa = len(presentes) > 1 and ganador is not None and ganador.capa == capa
        assert indice.tapadas_por(capa.upper()) == (((_RUTA, indice.capa_tapada(_RUTA)),) if tapa else ()), capa


def test_lo_que_tapa_una_capa_sale_ordenado_y_con_la_grafia_del_que_gana(perfil: Perfil) -> None:
    perfil.mod("Base", "textures/b_n.dds", "textures/a_n.dds", "textures/solo_base_n.dds")
    perfil.mod("Arriba", "textures/B_n.dds", "textures/a_n.dds", "textures/solo_arriba_n.dds")

    assert perfil.indexar("Base", "Arriba").tapadas_por("Arriba") == (
        ("textures/a_n.dds", "Base"),
        ("textures/B_n.dds", "Base"),
    )


def test_lo_que_mo2_no_entrega_no_cuenta_como_tapado(perfil: Perfil) -> None:
    perfil.mod("Oculto", f"{_RUTA}.mohidden")
    perfil.mod("Base", _RUTA)

    assert perfil.indexar("Oculto", "Base").capa_tapada(_RUTA) is None


def test_lo_tapado_se_busca_como_el_ganador_y_rechaza_las_mismas_rutas(perfil: Perfil) -> None:
    perfil.mod("Base", _RUTA)
    perfil.mod("Arriba", _RUTA)
    indice = perfil.indexar("Base", "Arriba")

    assert indice.capa_tapada(_RUTA.upper().replace("/", "\\")) == "Base"
    with pytest.raises(GanadoresError):
        indice.capa_tapada("../fuera_n.dds")


def test_un_mod_no_se_tapa_a_si_mismo_por_traer_la_ruta_con_dos_grafias(perfil: Perfil) -> None:
    """Solo se puede en un disco que distingue mayúsculas: ahí ``a_N.dds`` y ``a_n.dds`` son dos archivos y UNA ruta virtual."""
    perfil.mod("Base", "textures/a_n.dds")
    perfil.mod("Doble", "textures/a_n.dds", "textures/A_N.dds")
    if len(list((perfil.mods / "Doble" / "textures").iterdir())) != 2:
        pytest.skip("este disco no distingue mayúsculas: las dos grafías son el mismo archivo")

    assert perfil.indexar("Base", "Doble").capa_tapada("textures/a_n.dds") == "Base"
    assert perfil.indexar("Doble").capa_tapada("textures/a_n.dds") is None


@pytest.mark.parametrize("pregunta", [lambda i: i.capa_tapada(_RUTA), lambda i: i.tapadas_por("Base")])
def test_un_indice_armado_a_mano_no_dice_que_no_tapa_a_nadie(pregunta: Callable[[GanadoresDelPerfil], object]) -> None:
    """``bodyslide_copia`` arma uno con los ganadores que copió: ahí lo tapado no se conoce, y «nadie» sería una afirmación falsa."""
    with pytest.raises(GanadoresError, match="tapa"):
        pregunta(GanadoresDelPerfil({}))


# ---------------------------------------------------------------------------
# Rutas virtuales
# ---------------------------------------------------------------------------


def test_las_rutas_se_comparan_sin_distinguir_mayusculas_ni_separadores(perfil: Perfil) -> None:
    perfil.mod(
        "Base", "textures/Architecture/Whiterun/Muro01_N.dds"
    )  # solo el prefijo es minúscula: el FS de pruebas distingue

    indice = perfil.indexar("Base")

    for variante in (_RUTA, _RUTA.upper(), _RUTA.replace("/", "\\")):
        ganador = indice.ganador(variante)
        assert ganador is not None and ganador.capa == "Base"


@pytest.mark.parametrize(
    "ruta",
    [
        "",
        "/textures/x_n.dds",
        "textures/../../fuera.dds",
        "C:/textures/x_n.dds",
        "textures//x_n.dds",
        "textures/./x_n.dds",
    ],
)
def test_una_ruta_virtual_que_sale_del_arbol_o_esta_mal_formada_se_rechaza(perfil: Perfil, ruta: str) -> None:
    with pytest.raises(GanadoresError, match="ruta virtual"):
        perfil.indexar().ganador(ruta)


def test_se_listan_los_ganadores_por_sufijo_ya_resueltos(perfil: Perfil) -> None:
    perfil.mod("Base", _RUTA, "textures/a/otro_p.dds", "textures/a/mas_n.dds")
    perfil.mod("Retextura", _RUTA)

    normales = perfil.indexar("Base", "Retextura").con_sufijo("_n.dds")

    assert {(g.ruta_virtual, g.capa) for g in normales} == {(_RUTA, "Retextura"), ("textures/a/mas_n.dds", "Base")}


# ---------------------------------------------------------------------------
# Lo que NO está en el overlay
# ---------------------------------------------------------------------------


def test_un_archivo_ocultado_con_mohidden_deja_ver_al_de_menor_prioridad(perfil: Perfil) -> None:
    perfil.mod("Base", _RUTA)
    perfil.mod("Retextura", _RUTA + ".mohidden")

    indice = perfil.indexar("Base", "Retextura")

    ganador = indice.ganador(_RUTA)
    assert ganador is not None and ganador.capa == "Base"
    assert indice.ganador(_RUTA + ".mohidden") is None  # el marcador mismo no es una ruta del overlay


def test_un_symlink_dentro_de_un_mod_no_se_sigue(perfil: Perfil, tmp_path: pathlib.Path) -> None:
    perfil.mod("Base")
    afuera = tmp_path / "afuera"
    _archivo(afuera, "carpeta", "x_n.dds")
    try:
        (perfil.mods / "Base" / "textures").symlink_to(afuera, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("este SO no permite crear symlinks sin privilegios")

    assert perfil.indexar("Base").ganador("textures/carpeta/x_n.dds") is None


def test_solo_se_indexa_el_prefijo_pedido(perfil: Perfil) -> None:
    perfil.mod("Base", _RUTA, "meshes/arch/muro.nif")

    indice = perfil.indexar("Base")

    assert indice.ganador("meshes/arch/muro.nif") is None
    assert indice.ganador(_RUTA) is not None


# ---------------------------------------------------------------------------
# Fail-closed
# ---------------------------------------------------------------------------


def test_un_mod_habilitado_sin_carpeta_es_un_perfil_corrupto_y_no_se_ignora(perfil: Perfil) -> None:
    perfil.mod("Base", _RUTA)

    with pytest.raises(GanadoresError, match="Fantasma"):
        perfil.indexar("Base", "Fantasma")


def test_un_mod_repetido_en_el_modlist_hace_la_prioridad_ambigua(perfil: Perfil) -> None:
    perfil.mod("Base", _RUTA)
    perfil.mod("Otro", _RUTA)

    with pytest.raises(GanadoresError, match="repite"):
        perfil.indexar("Base", "Otro", "base")  # MO2 no distingue mayúsculas en los nombres


def test_un_arbol_que_pasa_el_tope_no_se_resuelve_a_medias(perfil: Perfil) -> None:
    perfil.mod("Base", "textures/a_n.dds", "textures/b_n.dds", "textures/c_n.dds")

    with pytest.raises(GanadoresError, match="tope"):
        perfil.indexar("Base", maximo_de_archivos=2)


def test_el_tope_exacto_alcanza(perfil: Perfil) -> None:
    perfil.mod("Base", "textures/a_n.dds", "textures/b_n.dds")

    assert len(perfil.indexar("Base", maximo_de_archivos=2)) == 2


@pytest.mark.parametrize("valor", [0, -1, True, 1.5])
def test_un_tope_invalido_se_rechaza(perfil: Perfil, valor: object) -> None:
    with pytest.raises(GanadoresError, match="tope"):
        perfil.indexar(maximo_de_archivos=valor)


def test_el_tope_por_defecto_es_un_entero_positivo() -> None:
    assert isinstance(TOPE_DE_ARCHIVOS_POR_DEFECTO, int) and TOPE_DE_ARCHIVOS_POR_DEFECTO > 0


def test_un_perfil_sin_mods_ni_overwrite_es_un_indice_vacio(perfil: Perfil) -> None:
    assert len(perfil.indexar()) == 0


def test_un_tope_de_uno_alcanza_para_un_archivo(perfil: Perfil) -> None:
    perfil.mod("Base", _RUTA)

    assert len(perfil.indexar("Base", maximo_de_archivos=1)) == 1


def test_un_error_de_lectura_del_arbol_es_un_error_tipado_del_modulo(
    perfil: Perfil, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sky_claw.local.mo2 import ganadores

    perfil.mod("Base", _RUTA)

    def fallar(_ruta: pathlib.Path) -> object:
        raise PermissionError("acceso denegado")

    monkeypatch.setattr(ganadores, "iter_archivos_propios", fallar)

    with pytest.raises(GanadoresError, match="no se pudo recorrer"):
        perfil.indexar("Base")


def test_el_modulo_no_lee_el_modlist_por_su_cuenta() -> None:
    """Ancla de la regla del hermano: la semántica del ``modlist.txt`` vive SOLO en ``read_enabled_mods`` (una fuente).

    Este módulo recibe la tupla ya normalizada; si algún día abre un archivo de texto o define su propio lector, el censo de
    ``test_mo2_modlist_priority`` ya no alcanza (el módulo seguiría "en la familia D") y este test lo ataja.
    """
    import ast

    from sky_claw.local.mo2 import ganadores

    arbol = ast.parse(pathlib.Path(ganadores.__file__).read_text(encoding="utf-8"))
    llamadas = {
        nodo.func.attr if isinstance(nodo.func, ast.Attribute) else getattr(nodo.func, "id", "")
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call)
    }
    definidas = {nodo.name for nodo in ast.walk(arbol) if isinstance(nodo, ast.FunctionDef)}

    assert llamadas.isdisjoint({"read_text", "open", "readlines", "read_bytes"})
    assert "read_enabled_mods" not in definidas


# ---------------------------------------------------------------------------
# Revisión de Codex en #806: raíz de capa que es un enlace, carpetas ocultas, identidad en Windows
# ---------------------------------------------------------------------------


def _enlace_a_directorio(enlace: pathlib.Path, destino: pathlib.Path) -> None:
    try:
        enlace.symlink_to(destino, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("este SO no permite crear symlinks sin privilegios")


def test_un_mod_cuya_carpeta_es_un_enlace_no_se_recorre(perfil: Perfil, tmp_path: pathlib.Path) -> None:
    """``is_dir()`` sigue enlaces: sin validar la raíz de la capa, el recorrido arrancaba DENTRO del árbol ajeno."""
    afuera = tmp_path / "ajeno"
    _archivo(afuera, "", "textures/foreign_n.dds")
    _enlace_a_directorio(perfil.mods / "ModEnlazado", afuera)

    with pytest.raises(GanadoresError, match=r"ModEnlazado.*es un enlace"):
        perfil.indexar("ModEnlazado")


def test_overwrite_que_es_un_enlace_no_se_recorre(perfil: Perfil, tmp_path: pathlib.Path) -> None:
    afuera = tmp_path / "ajeno"
    _archivo(afuera, "", "textures/foreign_n.dds")
    _enlace_a_directorio(perfil.overwrite, afuera)

    with pytest.raises(GanadoresError, match=r"overwrite es un enlace"):
        perfil.indexar()


def test_una_carpeta_oculta_con_mohidden_saca_a_todos_sus_descendientes_del_overlay(perfil: Perfil) -> None:
    """Mismo criterio que ``vfs_attestation._iter_mod_files``, que poda las carpetas ``*.mohidden``."""
    perfil.mod("Base", "textures/visible_n.dds", "textures/apagada.mohidden/oculta_n.dds")

    indice = perfil.indexar("Base")

    assert indice.ganador("textures/apagada.mohidden/oculta_n.dds") is None
    assert [g.ruta_virtual for g in indice.con_sufijo("_n.dds")] == ["textures/visible_n.dds"]


def test_dos_nombres_que_casefold_unifica_y_windows_distingue_son_rutas_distintas(perfil: Perfil) -> None:
    """``casefold`` colapsa «ß» con «ss»; NTFS no: serían dos archivos. ``vfs_attestation`` documenta el mismo choque."""
    perfil.mod("Base", "textures/Straße_n.dds")
    perfil.mod("Retextura", "textures/Strasse_n.dds")

    indice = perfil.indexar("Base", "Retextura")

    primera = indice.ganador("textures/Straße_n.dds")
    segunda = indice.ganador("textures/Strasse_n.dds")
    assert primera is not None and primera.capa == "Base"
    assert segunda is not None and segunda.capa == "Retextura"
    assert len(indice) == 2


def test_dos_mods_con_nombres_que_casefold_unifica_no_son_un_duplicado(perfil: Perfil) -> None:
    perfil.mod("Straße", "textures/a_n.dds")
    perfil.mod("Strasse", "textures/b_n.dds")

    assert len(perfil.indexar("Straße", "Strasse")) == 2


def test_un_mod_que_es_un_archivo_y_no_una_carpeta_se_rechaza(perfil: Perfil) -> None:
    (perfil.mods / "Archivo").write_bytes(b"no soy una carpeta")

    with pytest.raises(GanadoresError, match="no es una carpeta"):
        perfil.indexar("Archivo")


def test_un_error_al_inspeccionar_la_raiz_de_una_capa_es_un_error_tipado(
    perfil: Perfil, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sky_claw.local.mo2 import ganadores

    perfil.mod("Base", _RUTA)

    def fallar(_ruta: pathlib.Path) -> object:
        raise PermissionError("acceso denegado")

    monkeypatch.setattr(ganadores, "link_kind_and_identity_or_raise", fallar)

    with pytest.raises(GanadoresError, match="no se pudo inspeccionar"):
        perfil.indexar("Base")


def test_se_rechaza_un_punto_de_reanalisis_no_clasificado_de_una_carpeta_propia(
    perfil: Perfil, monkeypatch: pytest.MonkeyPatch
) -> None:
    """En Windows hay puntos de reanálisis que no son symlink ni junction; ``links`` los rechaza y acá se traduce a error tipado."""
    from sky_claw.local.mo2 import ganadores

    perfil.mod("Base", _RUTA)
    llamadas: list[pathlib.Path] = []

    def rechazar(ruta: pathlib.Path, _identidad: object) -> None:
        llamadas.append(ruta)
        raise PermissionError("punto de reanálisis no clasificado")

    monkeypatch.setattr(ganadores, "reject_unclassified_reparse_point", rechazar)

    with pytest.raises(GanadoresError, match="no se pudo inspeccionar"):
        perfil.indexar("Base")
    assert llamadas == [perfil.mods / "Base"]


def test_el_chequeo_de_reanalisis_se_hace_una_vez_por_capa_y_no_para_los_enlaces(
    perfil: Perfil, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    from sky_claw.local.mo2 import ganadores

    perfil.mod("Base", _RUTA)
    perfil.mod("Otro", "textures/otro_n.dds")
    perfil.en_overwrite("textures/ov_n.dds")
    llamadas: list[pathlib.Path] = []
    monkeypatch.setattr(ganadores, "reject_unclassified_reparse_point", lambda ruta, _i: llamadas.append(ruta))

    perfil.indexar("Base", "Otro")

    assert llamadas == [perfil.mods / "Base", perfil.mods / "Otro", perfil.overwrite]


def test_el_chequeo_de_reanalisis_no_corre_ni_para_un_enlace_ni_para_una_capa_que_no_existe(
    perfil: Perfil, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    from sky_claw.local.mo2 import ganadores

    afuera = tmp_path / "ajeno"
    _archivo(afuera, "", "textures/foreign_n.dds")
    _enlace_a_directorio(perfil.mods / "ModEnlazado", afuera)
    llamadas: list[pathlib.Path] = []
    monkeypatch.setattr(ganadores, "reject_unclassified_reparse_point", lambda ruta, _i: llamadas.append(ruta))

    with pytest.raises(GanadoresError):
        perfil.indexar("ModEnlazado")
    with pytest.raises(GanadoresError):
        perfil.indexar("NoExiste")

    assert llamadas == []


# ---------------------------------------------------------------------------
# Revisión de CodeRabbit en #806: raíces de la instancia y nombres que se escapan de la capa
# ---------------------------------------------------------------------------


def test_un_mods_dir_que_no_existe_no_es_un_perfil_vacio(tmp_path: pathlib.Path) -> None:
    """Una instancia equivocada no puede presentarse como un perfil válido sin mods."""
    with pytest.raises(GanadoresError, match="mods_dir"):
        indexar_ganadores(mods_dir=tmp_path / "no_existe", data_root=tmp_path, enabled=())


def test_un_data_root_que_no_existe_no_es_un_overwrite_ausente(perfil: Perfil, tmp_path: pathlib.Path) -> None:
    perfil.mod("Base", _RUTA)

    with pytest.raises(GanadoresError, match="data_root"):
        indexar_ganadores(mods_dir=perfil.mods, data_root=tmp_path / "no_existe", enabled=("Base",))


def test_un_overwrite_ausente_bajo_un_data_root_valido_sigue_siendo_valido(perfil: Perfil) -> None:
    perfil.mod("Base", _RUTA)

    assert not perfil.overwrite.exists()
    assert len(perfil.indexar("Base")) == 1


@pytest.mark.parametrize("nombre", ["../afuera", "..", ".", "a/b", "a\\b", "/abs", "C:\\x", "", "x\x00y"])
def test_un_nombre_de_mod_que_no_es_una_sola_carpeta_se_rechaza(perfil: Perfil, nombre: str) -> None:
    """``read_enabled_mods`` valida la sintaxis de la línea, no que el nombre sea un componente: acá no se confía."""
    with pytest.raises(GanadoresError, match="nombre de mod"):
        perfil.indexar(nombre)


@pytest.mark.parametrize("prefijo", ["", "..", "../x", "/textures", "a/../b", "C:/x", "textures//x", "."])
def test_un_prefijo_que_se_escapa_de_la_capa_se_rechaza(perfil: Perfil, prefijo: str) -> None:
    with pytest.raises(GanadoresError, match="prefijo"):
        perfil.indexar(prefijo=prefijo)


def test_un_prefijo_de_varios_componentes_es_valido(perfil: Perfil) -> None:
    perfil.mod("Base", "textures/architecture/a_n.dds")

    assert len(perfil.indexar("Base", prefijo="textures/architecture")) == 1


# ---------------------------------------------------------------------------
# Segunda pasada de Qodo en #806
# ---------------------------------------------------------------------------


def test_un_mod_sin_la_carpeta_del_prefijo_no_rompe_el_indice(perfil: Perfil) -> None:
    """Un perfil real tiene mods que solo traen meshes o scripts: no aportan texturas, y eso no es un error."""
    perfil.mod("SoloMeshes", "meshes/arch/muro.nif")
    perfil.mod("ConTexturas", _RUTA)

    indice = perfil.indexar("SoloMeshes", "ConTexturas")

    ganador = indice.ganador(_RUTA)
    assert ganador is not None and ganador.capa == "ConTexturas"
    assert len(indice) == 1


@pytest.mark.parametrize("ruta", ["textures/C:/x_n.dds", "textures/x_n.dds:flujo", "textures/a:b/x_n.dds"])
def test_una_ruta_virtual_con_dos_puntos_en_cualquier_componente_se_rechaza(perfil: Perfil, ruta: str) -> None:
    """``:`` no es válido en un nombre de Windows y abre flujos alternativos de datos de NTFS."""
    with pytest.raises(GanadoresError, match="ruta virtual"):
        perfil.indexar().ganador(ruta)


def test_se_listan_los_ganadores_debajo_de_una_carpeta_sin_distinguir_mayusculas(perfil: Perfil) -> None:
    """``bajo`` (PR 3b-2a): todo lo que cuelga de la carpeta, ya resuelto, y nada de una vecina."""
    perfil.mod("Base", "textures/A/uno.dds", "textures/a/sub/dos.dds", "textures/ab/vecina.dds")
    perfil.mod("Retextura", "textures/a/uno.dds")

    debajo = perfil.indexar("Base", "Retextura").bajo("TEXTURES/a")

    # En NTFS ``textures/a/sub`` cae dentro de la carpeta ``A`` ya creada y conserva esa grafía
    # (review CodeRabbit #1092): se compara sin mayúsculas; la búsqueda sigue siendo con ``TEXTURES``.
    assert [(g.ruta_virtual.lower(), g.capa) for g in debajo] == [
        ("textures/a/sub/dos.dds", "Base"),
        ("textures/a/uno.dds", "Retextura"),
    ]


@pytest.mark.parametrize("carpeta", ["", "/textures", "textures/../x", "C:/textures"])
def test_una_carpeta_invalida_para_bajo_se_rechaza(perfil: Perfil, carpeta: str) -> None:
    perfil.mod("Base", _RUTA)
    with pytest.raises(GanadoresError, match="ruta virtual"):
        perfil.indexar("Base").bajo(carpeta)


def test_un_sufijo_vacio_se_rechaza_en_vez_de_devolver_todo_el_indice(perfil: Perfil) -> None:
    perfil.mod("Base", _RUTA)

    with pytest.raises(GanadoresError, match="sufijo"):
        perfil.indexar("Base").con_sufijo("")


def test_el_modulo_no_lee_ni_pide_leer_el_modlist(perfil: Perfil) -> None:
    """El anclaje cubre también la llamada a la función oficial: este módulo recibe `enabled`, no una ruta de modlist."""
    import ast

    from sky_claw.local.mo2 import ganadores

    arbol = ast.parse(pathlib.Path(ganadores.__file__).read_text(encoding="utf-8"))
    nombres = {n.id for n in ast.walk(arbol) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(arbol) if isinstance(n, ast.Attribute)
    }
    importados = {a.name for n in ast.walk(arbol) if isinstance(n, ast.ImportFrom) for a in n.names}

    assert "read_enabled_mods" not in nombres | importados
