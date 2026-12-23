"""H1 (rig D-01 R3b): la carpeta de cada ejecutable declarado suma al sandbox.

``PathResolutionService`` valida ``LOOT_EXE``, ``XEDIT_PATH``, ``PANDORA_EXE``… contra las raíces de
CRIT-003. Ninguna raíz cubría la carpeta de una herramienta instalada fuera de MO2/Skyrim: en el rig,
``G:\\…\\LOOT\\LOOT.exe`` quedó «fuera de todas las raíces» y la GUI marcó el preflight de LOOT en
amarillo, mientras el agente (que recibe ``loot_exe`` por otro camino) lo veía bien.

La propiedad es del mecanismo: *una variable de ejecutable que el resolver valida contra el sandbox
sólo resuelve si su carpeta es raíz*. Por eso la familia se enumera por AST sobre el resolver y se
congela por igualdad: una variable nueva rompe el ancla hasta que se decide si es ejecutable (suma su
carpeta) o raíz propia.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from sky_claw.app.security.path_validator import PathValidator
from sky_claw.app_context import _VARIABLES_DE_EJECUTABLES, _construir_raices_sandbox

RAIZ_REPO = pathlib.Path(__file__).resolve().parents[1]

#: Variables que el resolver valida y que NO son ejecutables: son raíces por sí mismas.
_VARIABLES_DE_RAIZ = frozenset(
    {"SKYRIM_PATH", "MO2_PATH", "MO2_MODS_PATH", "mo2_install_dir", "XEDIT_BRIDGE_ROOT", "Skyrim seleccionado"}
)


def _raices(tmp_path: pathlib.Path) -> list[pathlib.Path]:
    mo2 = tmp_path / "MO2"
    mo2.mkdir(exist_ok=True)
    return _construir_raices_sandbox(mo2_root=mo2, install_dir=None, skyrim_path=None)


def _limpiar(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (*_VARIABLES_DE_EJECUTABLES, "XEDIT_BRIDGE_ROOT"):
        monkeypatch.delenv(var, raising=False)


def _exe(tmp_path: pathlib.Path, var: str) -> pathlib.Path:
    exe = tmp_path / "otra_unidad" / var / "herramienta.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    return exe


def test_familia_de_ejecutables_congelada() -> None:
    assert _VARIABLES_DE_EJECUTABLES == (
        "LOOT_EXE",
        "XEDIT_PATH",
        "PANDORA_EXE",
        "WRYE_BASH_PATH",
        "SYNTHESIS_EXE",
        "DYNDLOD_EXE",
        "TEXGEN_EXE",
    )


def test_toda_variable_que_el_resolver_valida_esta_clasificada() -> None:
    """Enumera por AST el ``var_name`` (literal) de cada ``validate_env_path(...)`` del resolver."""
    fuente = (RAIZ_REPO / "sky_claw" / "app" / "core" / "path_resolver.py").read_text(encoding="utf-8")
    vistas: set[str] = set()
    for nodo in ast.walk(ast.parse(fuente)):
        func = nodo.func if isinstance(nodo, ast.Call) else None
        # Método (``self.validate_env_path``) o función suelta importada: las dos cuentan (PR-Agent #1070).
        nombre_func = getattr(func, "attr", None) or getattr(func, "id", None)
        if nombre_func == "validate_env_path":
            nombre = nodo.args[1] if len(nodo.args) > 1 else None
            assert isinstance(nombre, ast.Constant), f"línea {nodo.lineno}: var_name no literal"
            vistas.add(nombre.value)
    assert vistas == set(_VARIABLES_DE_EJECUTABLES) | _VARIABLES_DE_RAIZ


@pytest.mark.parametrize("var", _VARIABLES_DE_EJECUTABLES)
def test_cada_ejecutable_declarado_valida_contra_el_sandbox(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, var: str
) -> None:
    _limpiar(monkeypatch)
    exe = _exe(tmp_path, var)
    validador = PathValidator(roots=_raices(tmp_path))
    with pytest.raises(Exception):  # noqa: B017 -- sin la variable, la carpeta está fuera
        validador.validate(exe)

    monkeypatch.setenv(var, str(exe))
    validador = PathValidator(roots=_raices(tmp_path))

    assert validador.validate(exe).resolve() == exe.resolve()
    with pytest.raises(Exception):  # noqa: B017 -- la carpeta hermana sigue fuera
        validador.validate(exe.parent.parent / "secretos.txt")


@pytest.mark.parametrize("valor", ["", "   ", "relativa/LOOT.exe", "NO_EXISTE", "DIRECTORIO", "RAIZ_DE_UNIDAD"])
def test_valores_no_validos_no_agregan_nada(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, valor: str
) -> None:
    _limpiar(monkeypatch)
    sin_variable = _raices(tmp_path)
    if valor == "NO_EXISTE":
        valor = str(tmp_path / "no_existe" / "LOOT.exe")
    elif valor == "DIRECTORIO":
        valor = str(tmp_path)
    elif valor == "RAIZ_DE_UNIDAD":
        # Un ejecutable directo en la raíz de la unidad abriría la unidad entera: aunque el
        # archivo exista (se simula), su carpeta no se suma.
        valor = str(pathlib.Path(tmp_path.anchor) / "LOOT.exe")
        monkeypatch.setattr(pathlib.Path, "is_file", lambda self: True)
    monkeypatch.setenv("LOOT_EXE", valor)

    assert _raices(tmp_path) == sin_variable


def test_una_ruta_irresoluble_no_impide_el_arranque(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Codex #1070: un symlink en bucle hacía lanzar ``resolve()`` y tumbaba ``start_minimal``."""
    _limpiar(monkeypatch)
    sin_variable = _raices(tmp_path)
    exe = _exe(tmp_path, "LOOT_EXE")
    monkeypatch.setenv("LOOT_EXE", str(exe))
    resolver_real = pathlib.Path.resolve

    def resolver(self: pathlib.Path, strict: bool = False) -> pathlib.Path:
        if self.name == exe.name:
            raise RuntimeError("Symlink loop from " + str(self))
        return resolver_real(self, strict=strict)

    monkeypatch.setattr(pathlib.Path, "resolve", resolver)

    assert _raices(tmp_path) == sin_variable
