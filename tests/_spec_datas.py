"""Lectura por AST de ``datas`` de ``sky_claw.spec`` para las anclas de empaquetado legal y del SBOM.

Las dos anclas que dependen de qué viaja dentro de ``SkyClawApp.exe`` (la del paquete legal en
``test_third_party_notices_invariant.py`` y la de ``PREFIJOS_DATAS_ESPERADOS_SPEC`` en
``test_inventario_y_reconciliacion_sbom.py``) leen el spec con este único lector: si cada una
parseara por su cuenta, arreglar una y no la otra volvería a dejar un documento fuera del bundle.

El spec no se ejecuta (usa globales de PyInstaller); se lee su árbol sintáctico y se exige que
``datas`` siga siendo una única lista literal. Una mutación posterior (``datas +=``,
``datas.append``) falla cerrado en vez de quedar fuera de la enumeración.
"""

from __future__ import annotations

import ast
import shutil
from pathlib import Path, PurePosixPath


def leer_datas_del_spec(spec_path: Path) -> list[tuple[str, str]]:
    """Devuelve las tuplas ``(origen, destino)`` de la lista literal ``datas`` del spec."""
    arbol = ast.parse(spec_path.read_text(encoding="utf-8"), filename=str(spec_path))
    asignaciones = [
        nodo
        for nodo in arbol.body
        if isinstance(nodo, ast.Assign)
        and len(nodo.targets) == 1
        and isinstance(nodo.targets[0], ast.Name)
        and nodo.targets[0].id == "datas"
    ]
    assert len(asignaciones) == 1, f"se esperaba una única asignación de datas en {spec_path}, hay {len(asignaciones)}"
    mutaciones = [
        nodo
        for nodo in ast.walk(arbol)
        if (isinstance(nodo, ast.AugAssign) and isinstance(nodo.target, ast.Name) and nodo.target.id == "datas")
        or (
            isinstance(nodo, ast.Call)
            and isinstance(nodo.func, ast.Attribute)
            and isinstance(nodo.func.value, ast.Name)
            and nodo.func.value.id == "datas"
        )
    ]
    assert not mutaciones, "datas de sky_claw.spec dejó de ser una lista literal única: actualizar este lector"
    valor = ast.literal_eval(asignaciones[0].value)
    assert isinstance(valor, list), f"datas no es una lista literal: {type(valor).__name__}"
    datas: list[tuple[str, str]] = []
    for entrada in valor:
        assert isinstance(entrada, tuple) and len(entrada) == 2, (
            f"entrada de datas no es (origen, destino): {entrada!r}"
        )
        origen, destino = entrada
        assert isinstance(origen, str) and isinstance(destino, str), f"entrada de datas no literal: {entrada!r}"
        datas.append((origen, destino))
    return datas


def ruta_en_bundle(repo_root: Path, origen: str, destino: str) -> str:
    """Ruta que ocupa una entrada de ``datas`` dentro del bundle (semántica de PyInstaller).

    Un directorio se copia entero bajo ``destino``; un archivo queda como ``destino/<nombre>``.
    """
    if (repo_root / origen).is_dir():
        return destino
    return f"{destino}/{PurePosixPath(origen).name}"


def materializar_datas_en_bundle(repo_root: Path, datas: list[tuple[str, str]], raiz_bundle: Path) -> None:
    """Copia cada entrada de ``datas`` a ``raiz_bundle`` como la dejaría PyInstaller en ``sys._MEIPASS``."""
    for origen, destino in datas:
        fuente = repo_root / origen
        assert fuente.exists(), f"datas de sky_claw.spec apunta a un origen inexistente: {origen}"
        if fuente.is_dir():
            shutil.copytree(fuente, raiz_bundle / destino, dirs_exist_ok=True)
        else:
            (raiz_bundle / destino).mkdir(parents=True, exist_ok=True)
            shutil.copy2(fuente, raiz_bundle / destino / fuente.name)
