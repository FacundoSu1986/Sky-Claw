"""Gate nativo USVFS: sin configurar se SALTEA (host/CI sin proveedor JobList); configurado y roto, FALLA cerrado.

El proveedor JobList (``usvfsRunWithJobV1``) sólo existe en la DLL de laboratorio, así que el CI de Windows no puede
correr estos tests: si el gate fallara sin configuración, el shard quedaría rojo para siempre. Lo que NO se relaja es
el pin: con la variable presente, una DLL ausente, vacía o con otro SHA-256 sigue siendo un error, nunca un salto ni un
doble. La VM (``guest_native_tests.py``) fija las dos variables y rechaza cualquier salto con ``MOTIVO_SIN_GATE``.
"""

from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path

import pytest

from tests import _usvfs_native_fixture as gate

TESTS = Path(__file__).parent


def test_sin_variable_configurada_el_gate_saltea_con_motivo_explicito(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SKYCLAW_TEST_USVFS_DLL", raising=False)
    monkeypatch.delenv("SKYCLAW_TEST_USVFS_SHA256", raising=False)

    with pytest.raises(pytest.skip.Exception, match=re.escape(gate.MOTIVO_SIN_GATE)):
        gate.UsvfsNativeFixture()


@pytest.mark.parametrize(
    ("dll", "pin"),
    [
        pytest.param("", "0" * 64, id="variable_vacia"),
        pytest.param("no-existe.dll", "0" * 64, id="dll_ausente"),
        pytest.param("usvfs.dll", "0" * 64, id="sha_distinto"),
        pytest.param("usvfs.dll", "", id="sin_pin"),
        pytest.param("usvfs.dll", None, id="pin_no_definido"),
    ],
)
def test_con_variable_configurada_un_proveedor_no_verificado_falla_cerrado(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dll: str, pin: str | None
) -> None:
    (tmp_path / "usvfs.dll").write_bytes(b"no es la DLL pineada")
    monkeypatch.setenv("SKYCLAW_TEST_USVFS_DLL", str(tmp_path / dll) if dll else "")
    if pin is None:
        monkeypatch.delenv("SKYCLAW_TEST_USVFS_SHA256", raising=False)
    else:
        monkeypatch.setenv("SKYCLAW_TEST_USVFS_SHA256", pin)

    with pytest.raises(RuntimeError, match="sin fallback"):
        gate.UsvfsNativeFixture()


def test_el_pin_correcto_no_se_confunde_con_un_salto(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Con DLL y pin coincidentes el gate pasa la verificación (no saltea): lo que siga ya es la carga real."""
    dll = tmp_path / "usvfs.dll"
    dll.write_bytes(b"contenido arbitrario")
    monkeypatch.setenv("SKYCLAW_TEST_USVFS_DLL", str(dll))
    monkeypatch.setenv("SKYCLAW_TEST_USVFS_SHA256", hashlib.sha256(dll.read_bytes()).hexdigest())

    with pytest.raises(OSError):  # WinDLL / ctypes rechaza un archivo que no es un PE: ni salto ni RuntimeError
        gate.UsvfsNativeFixture()


def _importa(modulo: Path) -> set[str]:
    """Últimos componentes de los módulos importados. Traer sólo constantes (``NOMBRE_EN_MAYUSCULAS``) no ejecuta el
    gate, así que no cuenta: sí cuenta importar el módulo entero o cualquier otro nombre (fixture, clase, función)."""
    nombres: set[str] = set()
    for nodo in ast.walk(ast.parse(modulo.read_text(encoding="utf-8"))):
        if isinstance(nodo, ast.ImportFrom) and nodo.module:
            if not all(a.name.isupper() for a in nodo.names):
                nombres.add(nodo.module.split(".")[-1])
            nombres.update(a.name for a in nodo.names if not a.name.isupper())
        elif isinstance(nodo, ast.Import):
            nombres.update(a.name.split(".")[-1] for a in nodo.names)
    return nombres


def test_los_modulos_que_alcanzan_el_gate_nativo_estan_congelados() -> None:
    """Todo módulo que llega al gate (directo o importando a otro que llega) saltea en CI, así que tiene que figurar en
    ``MODULOS_CON_GATE_USVFS``: es la lista que corre la VM. Uno nuevo rompe este ancla hasta que se lo agrega."""
    imports = {p.name: _importa(p) for p in TESTS.glob("test_*.py")}
    alcanzan = {"_usvfs_native_fixture"}
    while True:
        nuevos = {nombre.removesuffix(".py") for nombre, mods in imports.items() if mods & alcanzan} - alcanzan
        if not nuevos:
            break
        alcanzan |= nuevos
    alcanzan.discard("_usvfs_native_fixture")
    alcanzan.discard("test_usvfs_native_gate")

    assert {f"tests/{m}.py" for m in alcanzan} == set(gate.MODULOS_CON_GATE_USVFS)
