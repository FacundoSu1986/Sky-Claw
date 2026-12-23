"""Todos los controladores de la colección nativa conservan el preflight real."""

import ast
from pathlib import Path


def test_enumera_y_cablea_los_controladores_de_las_familias_nativas():
    root = Path(__file__).parent
    families = {
        "test_mo2_bridge_adopcion_windows.py",
        "test_mo2_bridge_breakaway_job_real_windows.py",
        "test_vfs_fence_e2e_proceso_real.py",
        "test_vfs_job_containment_windows.py",
        "test_vfs_job_identity_e2e_windows.py",
        "test_vfs_job_identity_windows.py",
    }
    found = {}
    excepciones = {}
    for name in sorted(families):
        tree = ast.parse((root / name).read_text(encoding="utf-8"))
        calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "BridgeLaunchController"
        ]
        if calls:
            found[name] = len(calls)
        for call in calls:
            argument = next((kw.value for kw in call.keywords if kw.arg == "breakaway_checker"), None)
            assert argument is not None, f"{name}:{call.lineno}: preflight omitido"
            actual = argument.body if isinstance(argument, ast.IfExp) else argument
            if isinstance(argument, ast.IfExp):
                excepciones[name] = ast.unparse(argument.test)
            assert isinstance(actual, ast.Name) and actual.id == "verify_mo2_breakaway_allowed"
    assert found == {
        "test_vfs_fence_e2e_proceso_real.py": 1,
        "test_vfs_job_containment_windows.py": 1,
        "test_vfs_job_identity_e2e_windows.py": 1,
    }
    # Cuándo corre el preflight real. Las únicas excepciones son arneses donde NADIE pide ``CREATE_BREAKAWAY_FROM_JOB``:
    # fuera de Windows, y el MO2 stock falso, que lanza con un ``Popen`` común.
    assert excepciones == {
        "test_vfs_fence_e2e_proceso_real.py": "ES_WINDOWS",
        "test_vfs_job_identity_e2e_windows.py": "not mo2_stock",
    }
