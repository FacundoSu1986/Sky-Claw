"""Sondeo C4 de BodySlide (brief §13.2): dónde quedan físicamente sus archivos bajo USVFS.

El script corre en el rig, con MO2 cerrado, antes y después de cada corrida de BodySlide. No
escribe nada salvo su JSON de salida: toma hashes de los cuatro archivos de BodySlide en cada
capa candidata (el mod de BodySlide, el overwrite global, el scratch y cualquier otro mod que
los aporte) y cuenta las mallas que aparecieron en el overwrite y el scratch.
"""

from __future__ import annotations

import ast
import hashlib
import json
import pathlib
import sys

import pytest

RAIZ = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "scripts"))

import bodyslide_sondeo_c4 as sondeo  # noqa: E402

MOD_BS = "BodySlide and Outfit Studio"
MOD_SCRATCH = "Sky-Claw BodySlide Scratch"


def _sha(contenido: bytes) -> str:
    return hashlib.sha256(contenido).hexdigest()


@pytest.fixture
def mo2(tmp_path: pathlib.Path) -> pathlib.Path:
    raiz = tmp_path / "MO2"
    carpeta = raiz / "mods" / MOD_BS / "CalienteTools" / "BodySlide"
    carpeta.mkdir(parents=True)
    (carpeta / "Config.xml").write_bytes(b"<Config/>")
    (carpeta / "BodySlide.xml").write_bytes(b"<BodySlideConfig/>")
    (raiz / "mods" / MOD_SCRATCH).mkdir(parents=True)
    (raiz / "overwrite").mkdir()
    return raiz


def _capturar(mo2: pathlib.Path) -> dict[str, object]:
    return sondeo.capturar(mo2, mod_bodyslide=MOD_BS, mod_scratch=MOD_SCRATCH)


def test_la_captura_registra_cada_archivo_en_cada_capa(mo2: pathlib.Path) -> None:
    captura = _capturar(mo2)

    assert captura["archivos"] == list(sondeo.ARCHIVOS)
    capas = captura["capas"]
    assert isinstance(capas, dict)
    assert set(capas) == {"mod_bodyslide", "overwrite", "scratch"}
    bodyslide = capas["mod_bodyslide"]
    assert bodyslide["Config.xml"] == {"existe": True, "sha256": _sha(b"<Config/>"), "bytes": 9}
    assert bodyslide["BuildSelection.xml"] == {"existe": False, "sha256": None, "bytes": None}
    assert capas["overwrite"]["Config.xml"]["existe"] is False
    assert captura["otros_mods"] == {}
    assert captura["mallas"] == {"overwrite": [], "scratch": []}


def test_la_captura_encuentra_otros_mods_que_aportan_los_archivos(mo2: pathlib.Path) -> None:
    ajeno = mo2 / "mods" / "Otro Preset Pack" / "CalienteTools" / "BodySlide"
    ajeno.mkdir(parents=True)
    (ajeno / "Config.xml").write_bytes(b"<otro/>")

    captura = _capturar(mo2)

    assert captura["otros_mods"] == {"Otro Preset Pack": {"Config.xml": _sha(b"<otro/>")}}


def test_comparar_clasifica_cada_cambio_por_archivo_y_capa(mo2: pathlib.Path) -> None:
    antes = _capturar(mo2)
    carpeta = mo2 / "mods" / MOD_BS / "CalienteTools" / "BodySlide"
    (carpeta / "Config.xml").write_bytes(b"<Config cambiado/>")
    (carpeta / "BodySlide.xml").unlink()
    nuevo = mo2 / "overwrite" / "CalienteTools" / "BodySlide"
    nuevo.mkdir(parents=True)
    (nuevo / "BuildSelection.xml").write_bytes(b"<sel/>")
    malla = mo2 / "mods" / MOD_SCRATCH / "meshes" / "actors" / "character" / "character assets"
    malla.mkdir(parents=True)
    (malla / "femalebody_0.nif").write_bytes(b"nif")
    despues = _capturar(mo2)

    cambios = sondeo.comparar(antes, despues)

    assert cambios["archivos"] == {
        "mod_bodyslide": {"Config.xml": "modificado", "BodySlide.xml": "borrado"},
        "overwrite": {"BuildSelection.xml": "creado"},
    }
    assert cambios["mallas_nuevas"] == {
        "overwrite": [],
        "scratch": ["meshes/actors/character/character assets/femalebody_0.nif"],
    }


def test_comparar_reporta_los_cambios_en_otros_mods(mo2: pathlib.Path) -> None:
    """Review Codex #1051: es la condición de la regla de parada; no puede quedar fuera del informe."""
    ajeno = mo2 / "mods" / "Otro Preset Pack" / "CalienteTools" / "BodySlide"
    ajeno.mkdir(parents=True)
    (ajeno / "Config.xml").write_bytes(b"<otro/>")
    (ajeno / "BodySlide.xml").write_bytes(b"<otro2/>")
    antes = _capturar(mo2)
    (ajeno / "Config.xml").write_bytes(b"<otro cambiado/>")
    (ajeno / "BodySlide.xml").unlink()
    (ajeno / "Log_BS.txt").write_bytes(b"log")
    tercero = mo2 / "mods" / "Tercero" / "CalienteTools" / "BodySlide"
    tercero.mkdir(parents=True)
    (tercero / "BuildSelection.xml").write_bytes(b"<sel/>")
    despues = _capturar(mo2)

    cambios = sondeo.comparar(antes, despues)

    assert cambios["otros_mods"] == {
        "Otro Preset Pack": {"Config.xml": "modificado", "BodySlide.xml": "borrado", "Log_BS.txt": "creado"},
        "Tercero": {"BuildSelection.xml": "creado"},
    }


def test_el_inventario_ve_archivos_fuera_de_calientetools(mo2: pathlib.Path) -> None:
    """Review CodeRabbit #1051: BodySlide puede escribir en la raíz de la capa, no solo en su subcarpeta."""
    antes = _capturar(mo2)
    (mo2 / "overwrite" / "Log_BS.txt").write_bytes(b"log en la raiz")
    (mo2 / "mods" / MOD_SCRATCH / "SliderPresets").mkdir()
    (mo2 / "mods" / MOD_SCRATCH / "SliderPresets" / "nuevo.xml").write_bytes(b"<p/>")
    despues = _capturar(mo2)

    cambios = sondeo.comparar(antes, despues)

    assert cambios["inventario"] == {
        "overwrite": {"Log_BS.txt": "creado"},
        "scratch": {"SliderPresets/nuevo.xml": "creado"},
    }


def test_el_inventario_tambien_cubre_el_mod_de_bodyslide(mo2: pathlib.Path) -> None:
    """Review CodeRabbit #1051: H2 se refuta con un archivo creado en el mod de BodySlide, también en su raíz."""
    antes = _capturar(mo2)
    (mo2 / "mods" / MOD_BS / "Config.xml").write_bytes(b"<raiz/>")
    despues = _capturar(mo2)

    assert sondeo.comparar(antes, despues)["inventario"] == {"mod_bodyslide": {"Config.xml": "creado"}}


def test_con_staging_lista_las_mallas_que_llegaron_al_destino(mo2: pathlib.Path, tmp_path: pathlib.Path) -> None:
    """Review CodeRabbit #1051: H4 solo pasa si las mallas llegaron al ``-t``, no solo si no salieron."""
    staging = tmp_path / "c4_staging" / "c4-1"
    staging.mkdir(parents=True)
    antes = sondeo.capturar(mo2, mod_bodyslide=MOD_BS, mod_scratch=MOD_SCRATCH, staging=staging)
    carpeta = staging / "meshes" / "actors" / "character" / "character assets"
    carpeta.mkdir(parents=True)
    (carpeta / "femalebody_1.nif").write_bytes(b"nif")
    despues = sondeo.capturar(mo2, mod_bodyslide=MOD_BS, mod_scratch=MOD_SCRATCH, staging=staging)

    cambios = sondeo.comparar(antes, despues)

    assert cambios["mallas_nuevas"]["staging"] == ["meshes/actors/character/character assets/femalebody_1.nif"]


def test_sin_cambios_la_comparacion_esta_vacia(mo2: pathlib.Path) -> None:
    captura = _capturar(mo2)

    assert sondeo.comparar(captura, captura) == {
        "archivos": {},
        "otros_mods": {},
        "inventario": {},
        "mallas_nuevas": {"overwrite": [], "scratch": []},
    }


def test_un_mod_de_bodyslide_inexistente_falla_sin_escribir(mo2: pathlib.Path) -> None:
    with pytest.raises(sondeo.SondeoError, match="no existe"):
        sondeo.capturar(mo2, mod_bodyslide="No Existe", mod_scratch=MOD_SCRATCH)


def test_la_cli_escribe_captura_y_comparacion(mo2: pathlib.Path, tmp_path: pathlib.Path) -> None:
    antes = tmp_path / "antes.json"
    despues = tmp_path / "despues.json"
    informe = tmp_path / "cambios.json"
    base = ["--mo2", str(mo2), "--mod-bodyslide", MOD_BS, "--mod-scratch", MOD_SCRATCH]

    assert sondeo.main(["captura", *base, "--salida", str(antes)]) == 0
    (mo2 / "overwrite" / "Log_BS.txt").write_bytes(b"log fuera de lugar")
    (mo2 / "overwrite" / "CalienteTools" / "BodySlide").mkdir(parents=True)
    (mo2 / "overwrite" / "CalienteTools" / "BodySlide" / "Log_BS.txt").write_bytes(b"log")
    assert sondeo.main(["captura", *base, "--salida", str(despues)]) == 0
    assert sondeo.main(["comparar", str(antes), str(despues), "--salida", str(informe)]) == 0

    datos = json.loads(informe.read_text(encoding="utf-8"))
    assert datos["archivos"] == {"overwrite": {"Log_BS.txt": "creado"}}


def test_una_salida_existente_no_se_pisa(mo2: pathlib.Path, tmp_path: pathlib.Path) -> None:
    salida = tmp_path / "antes.json"
    salida.write_text("evidencia previa", encoding="utf-8")

    with pytest.raises(sondeo.SondeoError, match="ya existe"):
        sondeo.main(
            [
                "captura",
                "--mo2",
                str(mo2),
                "--mod-bodyslide",
                MOD_BS,
                "--mod-scratch",
                MOD_SCRATCH,
                "--salida",
                str(salida),
            ]
        )
    assert salida.read_text(encoding="utf-8") == "evidencia previa"


def test_el_script_solo_usa_la_biblioteca_estandar() -> None:
    """Corre en el rig con ``python -I``, sin instalar el proyecto ni importar Sky-Claw."""
    arbol = ast.parse((RAIZ / "scripts" / "bodyslide_sondeo_c4.py").read_text(encoding="utf-8"))
    modulos = set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Import):
            modulos.update(alias.name.split(".")[0] for alias in nodo.names)
        elif isinstance(nodo, ast.ImportFrom) and nodo.module:
            modulos.add(nodo.module.split(".")[0])
    assert modulos <= set(sys.stdlib_module_names) | {"__future__"}


def test_los_archivos_sondeados_son_los_del_journal_mas_el_log() -> None:
    from sky_claw.local.tools.bodyslide_journal import ARCHIVOS_JOURNALEADOS

    assert (*ARCHIVOS_JOURNALEADOS, "Log_BS.txt") == sondeo.ARCHIVOS
