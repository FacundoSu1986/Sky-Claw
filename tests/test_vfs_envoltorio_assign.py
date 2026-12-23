"""Anclas del envoltorio que construye el «``assign`` a tiempo» de los e2e de Windows (corren en cualquier SO).

El envoltorio en sí solo se ejerce en Windows (``tests/test_vfs_job_identity_e2e_windows.py`` y
``tests/test_vfs_fence_e2e_proceso_real.py``). Acá se fija lo que no depende de un Job real: la forma del ``argv``,
que el script compile, que espere contra el Job NOMBRADO (nunca ``IsProcessInJob(NULL)``) y qué e2e lo usan.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from tests._vfs_envoltorio_assign import PLAZO_DEL_ASSIGN_S, argv_que_espera_el_assign

_RAIZ = pathlib.Path(__file__).resolve().parents[1]
_BASE = ["--manifest", "m.json", "--job-object", "skyclaw-job-1", "--job-id", "j1"]


def test_el_argv_ejecuta_el_modulo_pedido_con_los_argumentos_intactos() -> None:
    argv = argv_que_espera_el_assign("python.exe", "sky_claw.local.mo2.vfs_worker", _BASE)

    assert argv[0] == "python.exe"
    assert argv[1] == "-c"
    assert argv[3:] == ["sky_claw.local.mo2.vfs_worker", *_BASE]


def test_el_script_compila_y_lleva_el_plazo() -> None:
    script = argv_que_espera_el_assign("python", "m", _BASE, plazo_s=7.5)[2]

    compile(script, "<envoltorio>", "exec")
    assert "7.5" in script and "PLAZO" not in script
    assert repr(PLAZO_DEL_ASSIGN_S) in argv_que_espera_el_assign("python", "m", _BASE)[2]


def test_el_script_espera_contra_el_job_nombrado_y_nunca_contra_null() -> None:
    """``IsProcessInJob(proceso, NULL)`` es TRUE para cualquier Job (también el del runner de CI): no prueba nada."""
    arbol = ast.parse(argv_que_espera_el_assign("python", "m", _BASE)[2])
    llamadas = {
        ast.unparse(n.func): n for n in ast.walk(arbol) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
    }

    abrir = llamadas["k32.OpenJobObjectW"]
    assert ast.unparse(abrir.args[0]) == "4", "solo JOB_OBJECT_QUERY (mínimo privilegio)"
    assert ast.unparse(abrir.args[2]) == "nombre"
    en_job = llamadas["k32.IsProcessInJob"]
    assert ast.unparse(en_job.args[1]) == "job", "IsProcessInJob debe consultar ESE Job, no NULL"
    assert "run_module" in {getattr(n.func, "attr", None) for n in ast.walk(arbol) if isinstance(n, ast.Call)}


def test_sin_job_object_no_hay_en_que_esperar() -> None:
    with pytest.raises(ValueError, match="--job-object"):
        argv_que_espera_el_assign("python", "m", ["--manifest", "m.json"])


def _llamadas_a_correr(archivo: str) -> dict[str, list[ast.Call]]:
    arbol = ast.parse((_RAIZ / "tests" / archivo).read_text(encoding="utf-8"))
    por_test: dict[str, list[ast.Call]] = {}
    for funcion in ast.walk(arbol):
        if isinstance(funcion, ast.AsyncFunctionDef) and funcion.name.startswith("test_"):
            por_test[funcion.name] = [
                n for n in ast.walk(funcion) if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "_correr"
            ]
    return por_test


def _kwarg(llamada: ast.Call, nombre: str) -> str | None:
    return next((ast.unparse(k.value) for k in llamada.keywords if k.arg == nombre), None)


def test_todo_e2e_de_identidad_con_el_assign_inmediato_construye_su_estado_de_partida() -> None:
    """Enumera los ``_correr`` del e2e de identidad: con el worker de desarrollo y ``assign`` inmediato, el estado
    «assign antes de verificarse» tiene que estar CONSTRUIDO (envoltorio o ``arranque_lento_s``), no apostado.

    Los de ``assign`` tardío (retardo > 0) prueban la carrera y no deben usar el envoltorio.
    El caso de salida previa construye la ausencia del Job esperando que el worker salga antes de devolver el handle.
    """
    sin_construir: list[str] = []
    tardios_con_envoltorio: list[str] = []
    for test, llamadas in _llamadas_a_correr("test_vfs_job_identity_e2e_windows.py").items():
        for llamada in llamadas:
            congelado = _kwarg(llamada, "congelado")
            retardo = float(_kwarg(llamada, "retardo_assign_s") or "0")
            espera = _kwarg(llamada, "esperar_el_assign") == "True"
            lento = _kwarg(llamada, "arranque_lento_s") not in (None, "0", "0.0")
            if congelado != "None":
                continue  # el ejecutable congelado no se puede envolver: lo cubre la auditoría §11.3
            if _kwarg(llamada, "esperar_salida_antes_assign") == "True":
                assert retardo == 0 and not espera and not lento
                continue
            if retardo == 0 and not (espera or lento):
                sin_construir.append(test)
            if retardo > 0 and espera:
                tardios_con_envoltorio.append(test)

    assert sin_construir == []
    assert tardios_con_envoltorio == []


def test_todo_e2e_de_identidad_corre_tambien_con_mo2_stock() -> None:
    """MO2 stock (``HandleAssignLauncher``) es lo que tiene instalado el usuario final y no necesita la DLL de laboratorio.

    Un e2e que sólo se ejerza con JobList se saltea en el CI de Windows: sería un verde que no probó nada.
    """
    sin_stock = {
        test
        for test, llamadas in _llamadas_a_correr("test_vfs_job_identity_e2e_windows.py").items()
        for llamada in llamadas
        if _kwarg(llamada, "mo2_stock") not in ("True", "mo2_stock")
    }

    # Propiedad exclusiva de JobList: el worker NACE contenido, sin asignación que esperar.
    assert sin_stock == {"test_joblist_acredita_worker_real_aunque_mo2_demore_el_retorno"}


def test_el_e2e_del_fence_en_windows_lanza_el_worker_con_el_envoltorio() -> None:
    texto = (_RAIZ / "tests" / "test_vfs_fence_e2e_proceso_real.py").read_text(encoding="utf-8")

    assert 'argv_que_espera_el_assign(python_directo, "sky_claw", ["--vfs-worker", *base])' in texto
