"""Cableado del monitor de ciclo de vida de SSEEdit en modo script (PR-I, PR 2).

Dos lanzamientos de LECTURA usan ``-script:`` y los dos cuelgan igual en el rig (modal
``TfrmModuleSelect`` + ``-autoexit`` que no cierra el modo ``SSEScript``):

- ``_xedit_grass_handler`` (``sky_claw/local/mo2/vfs_worker.py``, Fase A de Grass Cache bajo USVFS);
- ``XEditRunner.run_script`` (``sky_claw/local/xedit/runner.py``, conflictos/grass standalone y la
  tool read-only del agente LLM).

El lanzamiento de ESCRITURA (``_build_write_command`` → ``run_dynamic_script`` → ``execute_patch``)
queda FUERA a propósito: sigue fallando cerrado por timeout como hoy. ``quick_auto_clean`` no usa
``-script:``.

La regla de hermanos de ``AGENTS.md`` se ancla con un CENSO que enumera: todo argv de ``sky_claw/``
que nombre ``-script`` se detecta por AST y se congela por igualdad literal con su clasificación. Un
lanzamiento ``-script:`` nuevo rompe el ancla hasta que alguien decide si es lectura (monitor
obligatorio) o escritura (excluido con motivo).
"""

from __future__ import annotations

import ast
import asyncio
import pathlib
from collections.abc import Callable
from types import TracebackType
from typing import Any

import pytest

import sky_claw.local.xedit._script_lifecycle as lc
from sky_claw.local.mo2.vfs_worker import execute_worker_manifest
from sky_claw.local.xedit import runner as runner_mod
from sky_claw.local.xedit.patch_orchestrator import PatchPlan, PatchStrategyType
from sky_claw.local.xedit.runner import XEditRunner, XEditTimeoutError
from tests.test_brokered_xedit_grass import _crear_entorno_mo2, _manifest_xedit, _return_sha

RAIZ = pathlib.Path(__file__).resolve().parents[1]
PAQUETE = RAIZ / "sky_claw"
MODULO_DEL_MONITOR = "sky_claw/local/xedit/_script_lifecycle.py"
NOMBRE_DEL_MONITOR = "MonitorDeScriptXEdit"

PID_FALSO = 4321
RESUMEN_SINTETICO = "RESUMEN-SINTETICO-DEL-MONITOR"


# =============================================================================
# Monitor falso: registra el ciclo de vida que le impone cada lanzamiento
# =============================================================================


class _MonitorEspia:
    instancias: list[_MonitorEspia] = []

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        self.eventos: list[str] = []
        self.pids: list[object] = []
        _MonitorEspia.instancias.append(self)

    def iniciar(self, pid: object) -> None:
        self.eventos.append("iniciar")
        self.pids.append(pid)

    def detener(self) -> None:
        self.eventos.append("detener")

    def last_snapshot_summary(self) -> str:
        self.eventos.append("resumen")
        return RESUMEN_SINTETICO

    async def __aenter__(self) -> _MonitorEspia:
        self.eventos.append("entrar")
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.eventos.append("detener")


@pytest.fixture
def espia(monkeypatch: pytest.MonkeyPatch) -> type[_MonitorEspia]:
    _MonitorEspia.instancias = []
    monkeypatch.setattr(lc, NOMBRE_DEL_MONITOR, _MonitorEspia)
    return _MonitorEspia


def _run_capture_que(
    capturado: dict[str, Any],
    *,
    log: str | None = "SUMMARY|total_conflicts=0|critical=0|minor=0\n",
    error: BaseException | None = None,
) -> Callable[..., Any]:
    """``run_capture`` falso con la firma REAL: reporta el PID al hook como el helper verdadero."""

    async def fake(
        args: list[str],
        *,
        timeout: float,
        cwd: str | None = None,
        on_process_started: Callable[[int], None] | None = None,
    ) -> tuple[bytes, bytes, int]:
        capturado["args"] = list(args)
        capturado["hook"] = on_process_started
        if on_process_started is not None:
            on_process_started(PID_FALSO)
        if error is not None:
            raise error
        if log is not None:
            log_arg = next(a for a in args if a.startswith("-R:"))
            pathlib.Path(log_arg[3:]).write_text(log, encoding="utf-8")
        return b"", b"", 0

    return fake


def _runner(tmp_path: pathlib.Path) -> tuple[XEditRunner, pathlib.Path]:
    xedit = tmp_path / "SSEEdit.exe"
    xedit.write_bytes(b"MZ")
    (tmp_path / "Edit Scripts").mkdir()
    game = tmp_path / "Skyrim"
    (game / "Data").mkdir(parents=True)
    return XEditRunner(xedit_path=xedit, game_path=game, output_dir=tmp_path / "out", timeout=30), game


# =============================================================================
# XEditRunner.run_script (lectura): monitor obligatorio
# =============================================================================


async def test_run_script_activa_el_monitor_con_el_pid_y_lo_detiene(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, espia: type[_MonitorEspia]
) -> None:
    runner, _ = _runner(tmp_path)
    capturado: dict[str, Any] = {}
    monkeypatch.setattr(runner_mod, "run_capture", _run_capture_que(capturado))

    await runner.run_script("list_all_conflicts.pas", ["Skyrim.esm"])

    assert len(espia.instancias) == 1
    monitor = espia.instancias[0]
    assert capturado["hook"] == monitor.iniciar, "el PID tiene que llegar al monitor desde run_capture"
    assert monitor.pids == [PID_FALSO]
    assert monitor.eventos[-1] == "detener"


async def test_run_script_timeout_incluye_el_resumen_del_monitor_y_lo_detiene(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, espia: type[_MonitorEspia]
) -> None:
    runner, _ = _runner(tmp_path)
    monkeypatch.setattr(runner_mod, "run_capture", _run_capture_que({}, error=TimeoutError()))

    with pytest.raises(XEditTimeoutError, match=RESUMEN_SINTETICO) as excinfo:
        await runner.run_script("list_all_conflicts.pas", ["Skyrim.esm"])

    assert "30s" in str(excinfo.value), "el mensaje original del timeout no se pierde"
    assert espia.instancias[0].eventos[-1] == "detener"


async def test_run_script_detiene_el_monitor_ante_otra_excepcion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, espia: type[_MonitorEspia]
) -> None:
    runner, _ = _runner(tmp_path)
    monkeypatch.setattr(runner_mod, "run_capture", _run_capture_que({}, error=OSError("pipe roto")))

    with pytest.raises(OSError, match="pipe roto"):
        await runner.run_script("list_all_conflicts.pas", ["Skyrim.esm"])

    assert espia.instancias[0].eventos[-1] == "detener"


async def test_run_script_detiene_el_monitor_ante_cancelacion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, espia: type[_MonitorEspia]
) -> None:
    runner, _ = _runner(tmp_path)
    arranco = asyncio.Event()

    async def colgado(
        args: list[str],
        *,
        timeout: float,
        cwd: str | None = None,
        on_process_started: Callable[[int], None] | None = None,
    ) -> tuple[bytes, bytes, int]:
        assert on_process_started is not None
        on_process_started(PID_FALSO)
        arranco.set()
        await asyncio.sleep(3600)
        raise AssertionError("inalcanzable")

    monkeypatch.setattr(runner_mod, "run_capture", colgado)
    tarea = asyncio.create_task(runner.run_script("list_all_conflicts.pas", ["Skyrim.esm"]))
    await arranco.wait()
    tarea.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tarea

    assert espia.instancias[0].eventos[-1] == "detener"


# =============================================================================
# Hermanos excluidos: escritura y QuickAutoClean NO activan el monitor
# =============================================================================


async def test_execute_patch_no_activa_el_monitor(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, espia: type[_MonitorEspia]
) -> None:
    runner, game = _runner(tmp_path)
    script = tmp_path / "fix.pas"
    script.write_text("unit fix; end.", encoding="utf-8")
    plan = PatchPlan(
        strategy_type=PatchStrategyType.EXECUTE_XEDIT_SCRIPT,
        target_plugins=["A.esp"],
        output_plugin="SkyClaw_CriticalPatch.esp",
        form_ids=["00012345"],
        estimated_records=1,
        requires_hitl=True,
        script_path=script,
    )
    salida = game / "Data" / "SkyClaw_CriticalPatch.esp"
    kwargs_vistos: list[dict[str, Any]] = []

    async def fake(args: list[str], **kwargs: Any) -> tuple[bytes, bytes, int]:
        kwargs_vistos.append(kwargs)
        salida.write_bytes(b"TES4")
        return b"", b"", 0

    monkeypatch.setattr(runner_mod, "run_capture", fake)

    await runner.execute_patch(plan)

    assert espia.instancias == []
    assert kwargs_vistos and all("on_process_started" not in kw for kw in kwargs_vistos), (
        "la llamada de escritura a run_capture queda idéntica a la previa"
    )


async def test_quick_auto_clean_no_activa_el_monitor(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, espia: type[_MonitorEspia]
) -> None:
    runner, _ = _runner(tmp_path)
    kwargs_vistos: list[dict[str, Any]] = []

    async def fake(args: list[str], **kwargs: Any) -> tuple[bytes, bytes, int]:
        kwargs_vistos.append(kwargs)
        return b"", b"", 0

    monkeypatch.setattr(runner_mod, "run_capture", fake)

    await runner.quick_auto_clean("Update.esm")

    assert espia.instancias == []
    assert kwargs_vistos and all("on_process_started" not in kw for kw in kwargs_vistos)


# =============================================================================
# _xedit_grass_handler (lectura bajo USVFS): monitor obligatorio
# =============================================================================


def _en_el_job(simular: Callable[..., Any]) -> Callable[..., Any]:
    """En el worker la captura acotada hereda el Job. En el runner directo sigue run_capture."""

    async def capturar(
        args: list[str],
        *,
        herramienta: str,
        timeout: float,
        cwd: str,
        env: dict[str, str],
        require_job: bool,
        max_output_bytes: int,
        on_process_started: Callable[[int], None],
    ) -> tuple[bytes, bytes, int]:
        assert herramienta == "xEdit" and require_job is True
        assert max_output_bytes == 16 * 1024 * 1024 and isinstance(env, dict)
        assert callable(on_process_started)
        return await simular(args, timeout=timeout, cwd=cwd, on_process_started=on_process_started)

    return capturar


async def test_grass_handler_activa_el_monitor_con_el_pid_y_lo_detiene(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, espia: type[_MonitorEspia]
) -> None:
    entorno = _crear_entorno_mo2(tmp_path)
    capturado: dict[str, Any] = {}
    monkeypatch.setattr(
        "sky_claw.local.mo2.vfs_worker._capturar_en_el_job_del_worker",
        _en_el_job(_run_capture_que(capturado, log="[00:02] SUMMARY|grass_worldspaces=0|land_scanned=1\n")),
    )

    resultado = await execute_worker_manifest(
        _manifest_xedit(entorno), grandchild_probe=lambda _p, sha, _t: _return_sha(sha)
    )

    assert resultado.success is True, resultado.message
    monitor = espia.instancias[0]
    assert capturado["hook"] == monitor.iniciar
    assert monitor.pids == [PID_FALSO]
    assert monitor.eventos[-1] == "detener"


async def test_grass_handler_timeout_incluye_el_resumen_del_monitor_y_lo_detiene(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, espia: type[_MonitorEspia]
) -> None:
    entorno = _crear_entorno_mo2(tmp_path)
    monkeypatch.setattr(
        "sky_claw.local.mo2.vfs_worker._capturar_en_el_job_del_worker",
        _en_el_job(_run_capture_que({}, error=TimeoutError())),
    )

    resultado = await execute_worker_manifest(
        _manifest_xedit(entorno), grandchild_probe=lambda _p, sha, _t: _return_sha(sha)
    )

    assert resultado.success is False
    assert resultado.tool_result["xedit_failure_kind"] == "timeout"
    assert RESUMEN_SINTETICO in resultado.message
    assert "timeout" in resultado.message
    assert espia.instancias[0].eventos[-1] == "detener"


async def test_grass_handler_detiene_el_monitor_ante_error_de_ejecucion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, espia: type[_MonitorEspia]
) -> None:
    entorno = _crear_entorno_mo2(tmp_path)
    monkeypatch.setattr(
        "sky_claw.local.mo2.vfs_worker._capturar_en_el_job_del_worker",
        _en_el_job(_run_capture_que({}, error=OSError("acceso denegado"))),
    )

    resultado = await execute_worker_manifest(
        _manifest_xedit(entorno), grandchild_probe=lambda _p, sha, _t: _return_sha(sha)
    )

    assert resultado.success is False
    assert resultado.tool_result["xedit_failure_kind"] == "execution_error"
    assert espia.instancias[0].eventos[-1] == "detener"


async def test_grass_handler_detiene_el_monitor_ante_cancelacion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, espia: type[_MonitorEspia]
) -> None:
    from sky_claw.local.mo2.vfs_worker import _xedit_grass_handler

    entorno = _crear_entorno_mo2(tmp_path)
    arranco = asyncio.Event()

    async def colgado(
        args: list[str],
        *,
        timeout: float,
        cwd: str | None = None,
        on_process_started: Callable[[int], None] | None = None,
    ) -> tuple[bytes, bytes, int]:
        assert on_process_started is not None
        on_process_started(PID_FALSO)
        arranco.set()
        await asyncio.sleep(3600)
        raise AssertionError("inalcanzable")

    monkeypatch.setattr("sky_claw.local.mo2.vfs_worker._capturar_en_el_job_del_worker", _en_el_job(colgado))
    tarea = asyncio.create_task(_xedit_grass_handler(_manifest_xedit(entorno)))
    try:
        await asyncio.wait_for(arranco.wait(), timeout=2.0)
    finally:
        tarea.cancel()
        await asyncio.gather(tarea, return_exceptions=True)
    with pytest.raises(asyncio.CancelledError):
        await tarea

    assert espia.instancias[0].eventos[-1] == "detener"


# =============================================================================
# Censo por AST: todo argv con -script en sky_claw/ (ancla que enumera)
# =============================================================================

#: Clasificación CONGELADA de cada función de ``sky_claw/`` que arma un argv con ``-script``.
#: Igualdad literal: un lanzamiento nuevo rompe el ancla hasta que se lo clasifica acá.
CENSO_DE_LANZAMIENTOS_SCRIPT: dict[tuple[str, str], str] = {
    ("sky_claw/local/mo2/vfs_worker.py", "_xedit_grass_handler"): "lectura",
    ("sky_claw/local/xedit/runner.py", "XEditRunner.run_script"): "lectura",
    ("sky_claw/local/xedit/runner.py", "XEditRunner._build_write_command"): "escritura",
}

#: Motivo de cada exclusión. Escribirlo no verifica nada: lo que verifica es
#: ``test_execute_patch_no_activa_el_monitor`` (comportamiento) y el censo inverso de abajo.
MOTIVOS_DE_EXCLUSION: dict[tuple[str, str], str] = {
    ("sky_claw/local/xedit/runner.py", "XEditRunner._build_write_command"): (
        "escritura (run_dynamic_script / execute_patch, -IKnowWhatImDoing): fuera del alcance del PR 2 "
        "por decisión del propietario; sigue fallando cerrado por timeout. Cerrar un xEdit que escribe "
        "exige verificar el guardado antes del WM_CLOSE, y eso no está medido en el rig."
    ),
}


def _es_switch_de_script(valor: str) -> bool:
    """``-script:...`` o ``/script:...`` (Delphi acepta ambos prefijos), sin importar mayúsculas."""
    limpio = valor.lstrip().casefold()
    return limpio.startswith(("-script", "/script"))


def _ids_de_docstrings(arbol: ast.AST) -> set[int]:
    ids: set[int] = set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            cuerpo = nodo.body
            if cuerpo and isinstance(cuerpo[0], ast.Expr) and isinstance(cuerpo[0].value, ast.Constant):
                ids.add(id(cuerpo[0].value))
    return ids


def _funciones_con_calificador(arbol: ast.Module) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """(qualname, nodo) de toda función, anidada en clases (``Clase.metodo``) o no."""
    encontradas: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []

    def _visitar(nodo: ast.AST, prefijo: str) -> None:
        for hijo in ast.iter_child_nodes(nodo):
            if isinstance(hijo, ast.ClassDef):
                _visitar(hijo, f"{prefijo}{hijo.name}.")
            elif isinstance(hijo, ast.FunctionDef | ast.AsyncFunctionDef):
                encontradas.append((f"{prefijo}{hijo.name}", hijo))
                _visitar(hijo, f"{prefijo}{hijo.name}.")

    _visitar(arbol, "")
    return encontradas


def _nodo_nombra_script(nodo: ast.AST, docstrings: set[int]) -> bool:
    """Un literal de código (no docstring) que es un switch ``-script``.

    Los f-strings no necesitan rama propia: sus tramos de texto son nodos ``ast.Constant`` hijos del
    ``JoinedStr`` y el recorrido los visita uno por uno, así que ``f"{exe} -script:{n}"`` se detecta
    por el tramo ``" -script:"`` aunque no sea el primero (review PR-Agent #1198; casos en el autotest).
    """
    return (
        isinstance(nodo, ast.Constant)
        and isinstance(nodo.value, str)
        and id(nodo) not in docstrings
        and _es_switch_de_script(nodo.value)
    )


def _censar_fuente(fuente: str) -> set[str]:
    """Qualnames de las funciones INTERNAS que nombran ``-script`` en código (no en docstrings)."""
    arbol = ast.parse(fuente)
    docstrings = _ids_de_docstrings(arbol)
    resultado: set[str] = set()
    funciones = _funciones_con_calificador(arbol)
    todas = {id(f) for _q, f in funciones}
    for qualname, funcion in funciones:
        # El recorrido se corta en TODA otra def: las anidadas se censan por su cuenta.
        for sub in _caminar_sin_anidadas(funcion, todas - {id(funcion)}):
            if _nodo_nombra_script(sub, docstrings):
                resultado.add(qualname)
                break
    # Un -script a nivel de módulo (fuera de toda función) también es un lanzamiento a clasificar.
    for nodo in _caminar_sin_anidadas(arbol, todas):
        if _nodo_nombra_script(nodo, docstrings):
            resultado.add("<modulo>")
    return resultado


def _caminar_sin_anidadas(raiz: ast.AST, excluidas: set[int]) -> list[ast.AST]:
    nodos: list[ast.AST] = []
    pendientes = list(ast.iter_child_nodes(raiz))
    while pendientes:
        nodo = pendientes.pop()
        if id(nodo) in excluidas:
            continue
        nodos.append(nodo)
        pendientes.extend(ast.iter_child_nodes(nodo))
    return nodos


def _censo_del_paquete() -> set[tuple[str, str]]:
    encontrados: set[tuple[str, str]] = set()
    for archivo in sorted(PAQUETE.rglob("*.py")):
        relativo = archivo.relative_to(RAIZ).as_posix()
        for qualname in _censar_fuente(archivo.read_text(encoding="utf-8")):
            encontrados.add((relativo, qualname))
    return encontrados


def _funcion(relativo: str, qualname: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    arbol = ast.parse((RAIZ / relativo).read_text(encoding="utf-8"))
    for nombre, nodo in _funciones_con_calificador(arbol):
        if nombre == qualname:
            return nodo
    raise AssertionError(f"no existe {qualname} en {relativo}")


def _construye_el_monitor(nodo: ast.AST) -> bool:
    for sub in ast.walk(nodo):
        if isinstance(sub, ast.Call):
            func = sub.func
            nombre = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
            if nombre == NOMBRE_DEL_MONITOR:
                return True
    return False


def _pasa_el_hook_del_monitor(nodo: ast.AST) -> bool:
    """Algún call pasa ``<monitor>.iniciar`` como keyword (``on_process_started=`` o el de la capa)."""
    for sub in ast.walk(nodo):
        if isinstance(sub, ast.Call):
            for kw in sub.keywords:
                if isinstance(kw.value, ast.Attribute) and kw.value.attr == "iniciar":
                    return True
    return False


# --- el detector se prueba a sí mismo: el ancla no puede pasar por no ver nada ---


@pytest.mark.parametrize(
    ("fuente", "esperado"),
    [
        ('def f(n):\n    return ["x.exe", f"-script:{n}"]\n', {"f"}),
        ('def f():\n    return ["x.exe", "-script:a.pas"]\n', {"f"}),
        ('def f(n):\n    return ["x.exe", f"-Script:{n}"]\n', {"f"}),
        ('def f(n):\n    return ["x.exe", f"/script:{n}"]\n', {"f"}),
        ('class C:\n    def m(self, n):\n        return [f"-script:{n}"]\n', {"C.m"}),
        ('async def f(n):\n    args = ["x"]\n    args.append(f"-script:{n}")\n', {"f"}),
        ('ARGV = ["x.exe", "-script:a.pas"]\n', {"<modulo>"}),
        ('def f():\n    """Pasa -script:<nombre> a xEdit."""\n    return []\n', set()),
        ('def f():\n    log("Running -script: x")\n', set()),
        ("def f():\n    return 1  # -script:x en un comentario\n", set()),
        ('def f():\n    def g(n):\n        return [f"-script:{n}"]\n    return g\n', {"f.g"}),
        # El switch no es el primer tramo del f-string (review PR-Agent #1198).
        ('def f(x, s):\n    return [f"{x} -script:{s}"]\n', {"f"}),
        ('def f(a, b, s):\n    return [f"{a}{b}-script:{s}"]\n', {"f"}),
        ('def f(x, s):\n    return [f"{x} /Script:{s}"]\n', {"f"}),
    ],
)
def test_el_detector_de_lanzamientos_script(fuente: str, esperado: set[str]) -> None:
    assert _censar_fuente(fuente) == esperado


def test_el_censo_de_lanzamientos_script_esta_congelado() -> None:
    detectado = _censo_del_paquete()
    assert detectado, "el detector no encontró ningún lanzamiento: el ancla no puede pasar por no ver nada"
    assert detectado == set(CENSO_DE_LANZAMIENTOS_SCRIPT), (
        "apareció (o desapareció) un argv con -script en sky_claw/: clasificalo como 'lectura' "
        "(cableá MonitorDeScriptXEdit) o 'escritura' (motivo en MOTIVOS_DE_EXCLUSION)"
    )


@pytest.mark.parametrize("clave", sorted(CENSO_DE_LANZAMIENTOS_SCRIPT))
def test_todo_script_inhibe_el_guardado_de_referencias(clave: tuple[str, str]) -> None:
    """El censo incluye también los scripts de escritura. Sólo el parche es una salida pedida."""
    flags = [
        nodo
        for nodo in ast.walk(_funcion(*clave))
        if isinstance(nodo, ast.Attribute) and nodo.attr == "SIN_GUARDAR_REFERENCIAS"
    ]
    assert len(flags) == 1, f"{clave} debe evitar archivos .refcache en Data y overwrite"


def test_las_clases_del_censo_son_cerradas() -> None:
    assert set(CENSO_DE_LANZAMIENTOS_SCRIPT.values()) <= {"lectura", "escritura"}
    excluidos = {clave for clave, clase in CENSO_DE_LANZAMIENTOS_SCRIPT.items() if clase == "escritura"}
    assert set(MOTIVOS_DE_EXCLUSION) == excluidos
    assert all(motivo.strip() for motivo in MOTIVOS_DE_EXCLUSION.values())


@pytest.mark.parametrize(
    "clave", sorted(clave for clave, clase in CENSO_DE_LANZAMIENTOS_SCRIPT.items() if clase == "lectura")
)
def test_todo_lanzamiento_script_de_lectura_cablea_el_monitor(clave: tuple[str, str]) -> None:
    funcion = _funcion(*clave)
    assert _construye_el_monitor(funcion), f"{clave} lanza -script en lectura sin construir {NOMBRE_DEL_MONITOR}"
    assert _pasa_el_hook_del_monitor(funcion), f"{clave} construye el monitor pero no le pasa el PID (iniciar)"


def test_solo_los_lanzamientos_de_lectura_construyen_el_monitor() -> None:
    """Censo inverso: cablear el monitor en un camino nuevo (p. ej. escritura) también es una decisión."""
    constructores: set[tuple[str, str]] = set()
    for archivo in sorted(PAQUETE.rglob("*.py")):
        relativo = archivo.relative_to(RAIZ).as_posix()
        if relativo == MODULO_DEL_MONITOR:
            continue
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        funciones = _funciones_con_calificador(arbol)
        todas = {id(f) for _q, f in funciones}
        for qualname, funcion in funciones:
            if any(
                isinstance(sub, ast.Call) and _construye_el_monitor(sub)
                for sub in _caminar_sin_anidadas(funcion, todas - {id(funcion)})
            ):
                constructores.add((relativo, qualname))

    lectura = {clave for clave, clase in CENSO_DE_LANZAMIENTOS_SCRIPT.items() if clase == "lectura"}
    assert constructores == lectura
