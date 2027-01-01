"""Un proceso que ya terminó no cuenta como dueño vivo, aunque Windows todavía lo liste.

Windows conserva el PID de un proceso terminado mientras alguien retenga un handle suyo, y ``psutil`` lo sigue
describiendo como si corriera. Un candado que sólo le pregunta a ``psutil`` responde «ocupado» por un proceso que ya
no existe (CI de #1377). ``golden_mutation_lock.is_owner_alive`` ya lo resolvía mirando si Windows señaló el fin del
proceso; acá se exige lo mismo de los demás.
"""

from __future__ import annotations

import ast
import functools
import pathlib
import subprocess
import sys
from collections.abc import Callable, Iterator

import psutil
import pytest

from sky_claw.app.core import vida_de_proceso
from sky_claw.local.frozen_runtime import root_lock
from sky_claw.local.tools import grass_cache_fence

_RAIZ = pathlib.Path(__file__).resolve().parents[1]
_solo_windows = pytest.mark.skipif(
    sys.platform != "win32", reason="el fin de un proceso lo señala el kernel de Windows"
)


def _fence(pid: int, creado: float) -> grass_cache_fence.FenceProceso:
    return grass_cache_fence.FenceProceso(
        run_id="a" * 32,
        intento=1,
        lanzamiento="atribuido",
        pid=pid,
        create_time=creado,
        modo="desatendido",
        game_path="C:/juego",
        overwrite_grass_dir="C:/mo2/overwrite/Grass",
        creado="2027-01-01T00:00:00+00:00",
    )


#: Quién decide si el dueño de un candado o de una marca sigue vivo. Cada uno responde «¿está vivo?».
FAMILIA: dict[str, Callable[[int, float], bool]] = {
    "app/core/vida_de_proceso.py::proceso_dueno_sigue_vivo": vida_de_proceso.proceso_dueno_sigue_vivo,
    "local/frozen_runtime/root_lock.py::_check_process_liveness": lambda pid, creado: (
        root_lock._check_process_liveness(pid, creado) is not root_lock.OwnerLiveness.DEAD
    ),
    "local/tools/grass_cache_fence.py::estado_del_proceso": lambda pid, creado: (
        grass_cache_fence.estado_del_proceso(_fence(pid, creado)) != "terminado"
    ),
}

#: El resto de las funciones que le preguntan a ``psutil`` por un PID, y por qué no deciden si un dueño murió.
FUERA_DE_LA_FAMILIA: dict[str, str] = {
    "app/core/vida_de_proceso.py::identidad_del_proceso_actual": "el proceso propio",
    "app/orchestrator/telemetry_daemon.py::_sample": "el proceso propio",
    "app/orchestrator/telemetry_daemon.py::_telemetry_loop": "el proceso propio",
    "local/frozen_runtime/root_lock.py::_is_current_process_owner": "el proceso propio",
    "local/frozen_runtime/root_lock.py::_validate_handle_ownership": "el proceso propio",
    "local/frozen_runtime/root_lock.py::acquire_frozen_runtime_root_lock": "el proceso propio",
    "local/mo2/vfs_broker.py::_create_time_propio": "el proceso propio",
    "local/mo2/vfs_broker.py::assert_instance_owned": "el proceso propio",
    "local/tools/bodyslide_journal.py::actual": "el proceso propio",
    "local/mo2/vfs.py::launch_game": "anota la identidad de un hijo recién lanzado",
    "local/mo2/vfs.py::_verify_pid_alive": "espera a que un hijo recién lanzado aparezca",
    "local/mo2/vfs.py::_kill_process_tree": "termina un árbol: repetirlo sobre un muerto no hace nada",
    "local/mo2/wb315_candidate_lab.py::_execute_owned": "compara el ejecutable de un proceso en marcha",
    "local/mo2/wb315_candidate_lab.py::cleanup": "compara el ejecutable de un proceso en marcha",
    "local/tools/grass_cache_runner.py::_scan_for_game_sync": "busca el juego recién lanzado",
    "local/tools/grass_cache_runner.py::_es_proceso_del_juego": "compara identidad antes de terminarlo",
    "local/tools/grass_cache_runner.py::_kill_game_tree_sync": "termina un árbol: repetirlo sobre un muerto no hace nada",
    "local/tools/grass_cache_runner.py::_pid_alive": "se repite en cada vuelta hasta que el juego cierra",
    "local/tools/grass_cache_runner.py::_clasificar_terminalidad": "se repite en cada vuelta hasta que el juego cierra",
    "local/tools/grass_cache_runner.py::_buscar_proceso_del_intento": "sin confirmación conserva la marca, no la suelta",
}


@pytest.fixture
def hijo() -> Iterator[subprocess.Popen[bytes]]:
    proceso = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        yield proceso
    finally:
        proceso.kill()
        proceso.communicate()


@pytest.mark.parametrize("familiar", FAMILIA)
def test_un_dueno_en_marcha_sigue_contando_como_vivo(familiar: str, hijo: subprocess.Popen[bytes]) -> None:
    assert FAMILIA[familiar](hijo.pid, psutil.Process(hijo.pid).create_time()) is True


@_solo_windows
@pytest.mark.parametrize("familiar", FAMILIA)
def test_un_dueno_terminado_no_cuenta_como_vivo_aunque_psutil_lo_siga_describiendo(
    familiar: str, hijo: subprocess.Popen[bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    creado = psutil.Process(hijo.pid).create_time()
    hijo.kill()
    hijo.wait()  # terminó, y ``Popen`` retiene su handle: el PID todavía se puede abrir

    class _ComoSiCorriera:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def create_time(self) -> float:
            return creado

        def is_running(self) -> bool:
            return True

        def status(self) -> str:
            return psutil.STATUS_RUNNING

    monkeypatch.setattr(psutil, "Process", _ComoSiCorriera)
    monkeypatch.setattr(psutil, "pid_exists", lambda _pid: True)

    assert FAMILIA[familiar](hijo.pid, creado) is False


@_solo_windows
@pytest.mark.parametrize("familiar", FAMILIA)
def test_si_windows_no_deja_mirar_el_proceso_no_se_afirma_que_termino(
    familiar: str, hijo: subprocess.Popen[bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    creado = psutil.Process(hijo.pid).create_time()
    monkeypatch.setattr(vida_de_proceso._kernel32, "OpenProcess", lambda *_args: None)

    assert FAMILIA[familiar](hijo.pid, creado) is True


@functools.cache
def _funciones_que_miran_un_pid() -> dict[str, ast.AST]:
    """``archivo::función`` de cada función de ``sky_claw/`` que usa ``psutil.Process`` o ``psutil.pid_exists``."""
    paquete = _RAIZ / "sky_claw"
    return {
        f"{archivo.relative_to(paquete).as_posix()}::{funcion.name}": funcion
        for archivo in sorted(paquete.rglob("*.py"))
        for funcion in ast.walk(ast.parse(archivo.read_text(encoding="utf-8")))
        if isinstance(funcion, ast.FunctionDef | ast.AsyncFunctionDef)
        and any(
            isinstance(nodo, ast.Attribute)
            and nodo.attr in {"Process", "pid_exists"}
            and isinstance(nodo.value, ast.Name)
            and nodo.value.id == "psutil"
            for nodo in ast.walk(funcion)
        )
    }


def test_el_censo_de_quien_mira_un_pid_esta_completo() -> None:
    """Una función nueva rompe acá hasta que alguien diga si decide la muerte de un dueño."""
    assert set(_funciones_que_miran_un_pid()) == FAMILIA.keys() | FUERA_DE_LA_FAMILIA.keys()


@pytest.mark.parametrize("familiar", FAMILIA)
def test_quien_decide_la_muerte_de_un_dueno_le_pregunta_a_windows(familiar: str) -> None:
    nombres = {n.id for n in ast.walk(_funciones_que_miran_un_pid()[familiar]) if isinstance(n, ast.Name)}
    assert "proceso_ya_termino" in nombres
