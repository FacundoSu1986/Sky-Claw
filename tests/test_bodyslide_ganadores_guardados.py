"""BodySlide PR 4c-1 (D-N3) — el ganador de cada choque de salida, guardado por ``(grupo, clave)``.

Brief: ``docs/design/specs/2026-12-09-bodyslide-pr4c-brief.md`` §3 D-N3.

Propiedad del mecanismo: *guardar el ganador de una clave nunca borra el de otra clave ni el de otro
grupo*. Misma receta que los presets (D-H): una sola función relee el disco bajo el lock de escritura y
cambia una entrada; un censo por AST congela quién conoce el nombre del campo.
"""

from __future__ import annotations

import ast
import asyncio
import pathlib
import tomllib
from typing import Any

import pytest

from sky_claw.config import Config
from sky_claw.local.local_config import escribir_campo, guardar_config
from sky_claw.local.tools.bodyslide_presets import (
    CAMPO_DE_GANADORES,
    GanadoresIlegiblesError,
    GanadorNoGuardableError,
    ganadores_de,
    guardar_ganador_de_clave,
    guardar_ganador_de_clave_bloqueante,
    leer_ganadores,
)

_RAIZ = pathlib.Path(__file__).resolve().parents[1]
_CLAVE = "meshes\\actors\\character\\character assets\\femalebody_0"


@pytest.fixture
def config_path(tmp_path: pathlib.Path) -> pathlib.Path:
    ruta = tmp_path / "config.toml"
    ruta.write_text('mo2_root = "D:/Modding/MO2"\n', encoding="utf-8")
    return ruta


def _en_disco(ruta: pathlib.Path) -> dict[str, Any]:
    return tomllib.loads(ruta.read_text(encoding="utf-8"))


def test_el_nombre_del_campo_esta_congelado() -> None:
    assert CAMPO_DE_GANADORES == "bodyslide_ganadores"


def test_el_campo_nace_vacio_en_los_defaults(config_path: pathlib.Path) -> None:
    assert Config(config_path).bodyslide_ganadores == {}


def test_guardar_persiste_la_clave_en_minusculas(config_path: pathlib.Path) -> None:
    # Arrange: la grafía exacta depende del orden de carga; upstream agrupa sin mayúsculas.
    clave = "Meshes\\Actors\\Character\\Character Assets\\FemaleBody_0"
    # Act
    guardar_ganador_de_clave(config_path, "CBBE", clave, "CBBE Body")
    # Assert
    assert _en_disco(config_path)["bodyslide_ganadores"] == {"CBBE": {_CLAVE: "CBBE Body"}}
    assert leer_ganadores(config_path) == {"CBBE": {_CLAVE: "CBBE Body"}}


def test_guardar_otra_clave_del_mismo_grupo_conserva_la_primera(config_path: pathlib.Path) -> None:
    guardar_ganador_de_clave(config_path, "CBBE", _CLAVE, "CBBE Body")
    guardar_ganador_de_clave(config_path, "CBBE", "meshes\\x\\femalehands_0", "CBBE Hands")
    guardar_ganador_de_clave(config_path, "UNP", _CLAVE, "UNP Body")
    assert leer_ganadores(config_path) == {
        "CBBE": {_CLAVE: "CBBE Body", "meshes\\x\\femalehands_0": "CBBE Hands"},
        "UNP": {_CLAVE: "UNP Body"},
    }


def test_volver_a_guardar_la_misma_clave_reemplaza_el_ganador(config_path: pathlib.Path) -> None:
    guardar_ganador_de_clave(config_path, "CBBE", _CLAVE, "CBBE Body")
    guardar_ganador_de_clave(config_path, "CBBE", _CLAVE.upper(), "CBBE Body Physics")
    assert leer_ganadores(config_path) == {"CBBE": {_CLAVE: "CBBE Body Physics"}}


@pytest.mark.parametrize(
    "valor",
    [["no", "mapa"], {"CBBE": "texto"}, {"CBBE": {_CLAVE: 3}}, {"CBBE": {5: "x"}}],
)
def test_un_mapa_ilegible_no_se_interpreta(valor: object) -> None:
    class _Cfg:
        bodyslide_ganadores = valor

    with pytest.raises(GanadoresIlegiblesError):
        ganadores_de(_Cfg())


def test_un_mapa_ilegible_en_disco_no_se_sobrescribe(config_path: pathlib.Path) -> None:
    config_path.write_text('bodyslide_ganadores = "roto"\n', encoding="utf-8")
    with pytest.raises(GanadoresIlegiblesError):
        guardar_ganador_de_clave(config_path, "CBBE", _CLAVE, "CBBE Body")
    assert config_path.read_text(encoding="utf-8") == 'bodyslide_ganadores = "roto"\n'


@pytest.mark.parametrize(
    ("grupo", "clave", "outfit"),
    [("", _CLAVE, "CBBE Body"), ("CBBE", "", "CBBE Body"), ("CBBE", _CLAVE, ""), ("CBBE", "a\x00b", "x")],
)
def test_valores_vacios_o_con_control_no_se_guardan(
    config_path: pathlib.Path, grupo: str, clave: str, outfit: str
) -> None:
    with pytest.raises(GanadorNoGuardableError):
        guardar_ganador_de_clave(config_path, grupo, clave, outfit)
    assert "bodyslide_ganadores" not in _en_disco(config_path)


def test_sin_archivo_no_hay_ganadores(tmp_path: pathlib.Path) -> None:
    assert leer_ganadores(tmp_path / "no-existe.toml") == {}


async def test_una_instancia_vieja_no_borra_lo_que_guardo_otra(config_path: pathlib.Path) -> None:
    # Arrange: el agente construye su Config con el mapa todavía vacío.
    viejo = Config(config_path)
    # Act
    await guardar_ganador_de_clave_bloqueante(config_path, "CBBE", _CLAVE, "CBBE Body")
    escribir_campo(viejo, "loot_exe", "D:/Tools/LOOT/LOOT.exe")
    guardar_config(viejo, config_path)
    # Assert
    assert _en_disco(config_path)["bodyslide_ganadores"] == {"CBBE": {_CLAVE: "CBBE Body"}}


async def test_guardados_concurrentes_por_clave_conservan_todas_las_entradas(config_path: pathlib.Path) -> None:
    await asyncio.gather(
        guardar_ganador_de_clave_bloqueante(config_path, "CBBE", "a\\b", "Uno"),
        guardar_ganador_de_clave_bloqueante(config_path, "CBBE", "a\\c", "Dos"),
        guardar_ganador_de_clave_bloqueante(config_path, "UNP", "a\\b", "Tres"),
    )
    assert leer_ganadores(config_path) == {"CBBE": {"a\\b": "Uno", "a\\c": "Dos"}, "UNP": {"a\\b": "Tres"}}


def test_solo_el_dueno_conoce_el_nombre_del_campo() -> None:
    """Censo por igualdad: defaults, el lector JSON legacy y el módulo dueño."""
    encontrados: set[str] = set()
    for archivo in sorted((_RAIZ / "sky_claw").rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        if any(isinstance(n, ast.Constant) and n.value == "bodyslide_ganadores" for n in ast.walk(arbol)):
            encontrados.add(archivo.relative_to(_RAIZ).as_posix())
    assert encontrados == {
        "sky_claw/config.py",
        "sky_claw/local/local_config.py",
        "sky_claw/local/tools/bodyslide_presets.py",
    }
