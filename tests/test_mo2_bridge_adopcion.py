"""Contención nativa y terminalidad del Job completo; el censo PPID fue retirado."""

from __future__ import annotations

import ast
import pathlib
import threading
from collections.abc import Callable

import pytest

from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import runtime as puente
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.runtime import (
    BridgeCommandError,
    BridgeLaunchController,
    BridgeTerminationError,
)
from tests._native_launcher import LanzadorNativoFalso
from tests.test_vfs_job_identity_bridge import NOMBRE, _escenario, _mensaje, _Organizer

RAIZ = pathlib.Path(__file__).resolve().parents[1]
RUNTIME = RAIZ / "sky_claw" / "local" / "mo2" / "plugin_bundle" / "skyclaw_bridge" / "runtime.py"

PID_RAIZ = 100
HANDLE_RAIZ = 1100
CREACION_RAIZ = 50


# --------------------------------------------------------------------------------------------------------------------
# Tabla de procesos en memoria (el borde: lo único que la adopción necesita del sistema operativo)
# --------------------------------------------------------------------------------------------------------------------


# --------------------------------------------------------------------------------------------------------------------
# Adopción
# --------------------------------------------------------------------------------------------------------------------


# Auditoría independiente, hallazgo de Codex (P1) sobre #877: el camino del ``launch`` debe distinguir entre
# «no se pudo contener PERO se terminó» (un rechazo ordinario: nada vivo) y «queda un descendiente vivo fuera del Job»
# (terminalidad desconocida, como la del monitor: el broker debe poner la instancia en cuarentena). La tabla ENUMERA
# los escenarios; un modo de fallo nuevo en ``adopt_descendants`` obliga a clasificarlo acá.


# --------------------------------------------------------------------------------------------------------------------
# El controlador: adopción antes del ack, y worker_exit solo con el Job vacío
# --------------------------------------------------------------------------------------------------------------------


class _JobFalso:
    def __init__(
        self,
        nombre: str,
        bitacora: list[str],
        *,
        activos: tuple[int, ...] = (0,),
        falla_nativa: Exception | None = None,
        falla_terminate: Exception | None = None,
        falla_consulta: Exception | None = None,
    ) -> None:
        self.nombre = nombre
        self.bitacora = bitacora
        self.activos = list(activos)
        self.falla_nativa = falla_nativa
        self.falla_terminate = falla_terminate
        self.falla_consulta = falla_consulta
        bitacora.append(f"job:{nombre}")

    def assign(self, process_handle: int) -> None:
        self.bitacora.append("assign")

    def adopt_descendants(self, process_handle: int) -> int:
        self.bitacora.append("adopt")
        if self.falla_nativa is not None:
            raise self.falla_nativa
        return 0

    def terminate(self) -> None:
        self.bitacora.append("terminate")
        if self.falla_terminate is not None:
            raise self.falla_terminate

    def active_processes(self) -> int:
        self.bitacora.append("active")
        if self.falla_consulta is not None:
            raise self.falla_consulta
        return self.activos.pop(0) if len(self.activos) > 1 else self.activos[0]

    def close(self) -> None:
        self.bitacora.append("close")


def _controlador(
    tmp_path: pathlib.Path,
    bitacora: list[str],
    eventos: list[dict[str, object]],
    *,
    waiter: Callable[[int], tuple[bool, int]] | None = None,
    **opciones_del_job: object,
) -> tuple[BridgeLaunchController, _Organizer, pathlib.Path]:
    jobs, manifiesto, worker = _escenario(tmp_path)
    organizer = _Organizer(bitacora)

    def _enviar(evento: dict[str, object]) -> None:
        bitacora.append(f"evento:{evento.get('event') or evento.get('type')}")
        eventos.append(evento)

    controlador = BridgeLaunchController(
        organizer=organizer,
        worker_executable=worker,
        worker_prefix=("--vfs-worker",),
        descriptor_path=tmp_path / "descriptor.json",
        jobs_root=jobs,
        send_event=_enviar,
        job_factory=lambda nombre: _JobFalso(nombre, bitacora, **opciones_del_job),  # type: ignore[arg-type]
        native_launcher=LanzadorNativoFalso(),
        process_waiter=waiter or (lambda handle: organizer.waitForApplication(handle, False)),
        process_handle_closer=lambda _handle: None,
        job_empty_timeout_s=0.05,
        job_empty_poll_s=0.001,
    )
    return controlador, organizer, manifiesto


def _esperar_evento(eventos: list[dict[str, object]], nombre: str, *, timeout: float = 5.0) -> dict[str, object]:
    fin = threading.Event()
    for _ in range(int(timeout / 0.01)):
        for evento in eventos:
            if evento.get("event") == nombre:
                return evento
        fin.wait(0.01)
    raise AssertionError(f"no apareció el evento {nombre!r}: {eventos}")


def test_launch_nace_en_job_antes_del_ack_sin_adopcion(tmp_path: pathlib.Path) -> None:
    bitacora: list[str] = []
    eventos: list[dict[str, object]] = []
    controlador, organizer, manifiesto = _controlador(tmp_path, bitacora, eventos)

    controlador.launch(_mensaje(manifiesto))

    assert bitacora[:4] == [f"job:{NOMBRE}", "job_list", "startApplication", "evento:launch_ack"]
    organizer.liberar.set()
    controlador.wait_for_monitors(timeout=2)


def test_si_el_proveedor_nativo_falla_no_hay_ack_y_el_job_se_termina_y_se_cierra(tmp_path: pathlib.Path) -> None:
    bitacora: list[str] = []
    eventos: list[dict[str, object]] = []
    controlador, organizer, manifiesto = _controlador(
        tmp_path, bitacora, eventos, falla_nativa=BridgeCommandError("no se pudo adoptar a 101")
    )
    organizer.liberar.set()  # que ``waitForApplication`` del camino de error no espere el plazo completo

    with pytest.raises(BridgeCommandError, match="101"):
        controlador.launch(_mensaje(manifiesto))

    assert "evento:launch_ack" not in bitacora, "sin contención completa el broker no autoriza al worker"
    assert eventos == []
    assert "terminate" in bitacora
    assert bitacora[-1] == "close"
    assert controlador._jobs == {}, "no queda registrado un worker que no se pudo contener"


def _monitor_directo(controlador: BridgeLaunchController, manifiesto: pathlib.Path) -> None:
    """Registra el job como lo haría ``launch`` y corre ``_monitor`` en el hilo del test (determinista)."""
    request = puente.validate_launch_request(_mensaje(manifiesto), jobs_root=controlador._jobs_root)
    job = controlador._job_factory(request.job_object)
    running = puente._RunningJob(request=request, process_handle=7, job_object=job)
    controlador._jobs[request.job_id] = running
    controlador._monitor(running)


def test_worker_exit_se_emite_solo_tras_confirmar_el_job_vacio(tmp_path: pathlib.Path) -> None:
    bitacora: list[str] = []
    eventos: list[dict[str, object]] = []
    controlador, _o, manifiesto = _controlador(
        tmp_path, bitacora, eventos, waiter=lambda handle: (True, 0), activos=(2, 1, 0)
    )

    _monitor_directo(controlador, manifiesto)

    esperado = [f"job:{NOMBRE}", "active", "terminate", "active", "active", "close", "evento:worker_exit"]
    assert bitacora == esperado
    assert eventos[-1]["event"] == "worker_exit"
    assert eventos[-1]["job_empty_without_termination"] is False
    assert controlador._jobs == {}


def test_si_el_job_ya_esta_vacio_no_se_termina_nada(tmp_path: pathlib.Path) -> None:
    """Salida natural: el Job vacío solo se cierra (el ciclo de vida de siempre), no se le manda ``Terminate``."""
    bitacora: list[str] = []
    eventos: list[dict[str, object]] = []
    controlador, _o, manifiesto = _controlador(tmp_path, bitacora, eventos, waiter=lambda handle: (True, 0))

    _monitor_directo(controlador, manifiesto)

    assert bitacora == [f"job:{NOMBRE}", "active", "close", "evento:worker_exit"]
    assert eventos[-1]["job_empty_without_termination"] is True


def test_si_el_job_conserva_procesos_no_hay_worker_exit_sino_bridge_error_de_terminacion(
    tmp_path: pathlib.Path,
) -> None:
    """El broker libera la cuarentena con CUALQUIER ``worker_exit``: emitirlo con procesos vivos sería mentir."""
    bitacora: list[str] = []
    eventos: list[dict[str, object]] = []
    controlador, _o, manifiesto = _controlador(
        tmp_path, bitacora, eventos, waiter=lambda handle: (True, 0), activos=(1,)
    )

    _monitor_directo(controlador, manifiesto)

    assert [e.get("event") for e in eventos] == ["bridge_error"]
    error = eventos[0]
    assert error["command"] == "terminate"
    assert error["kind"] == "termination_failed"
    assert error["job_id"] == "job-1"
    assert "activos=1" in str(error["message"])
    assert "close" in bitacora, "el handle se cierra igual: kill-on-close es la última red"
    assert controlador._jobs == {}


def test_una_falla_de_log_info_no_se_traga_el_error_de_terminacion_si_el_job_conserva_procesos(
    tmp_path: pathlib.Path,
) -> None:
    """Combinación de #871 (la telemetría no corta el flujo) y #877 (el Job que no se vacía avisa al broker).

    El log de la salida se emite ANTES de decidir entre ``worker_exit`` y ``bridge_error``: si su falla escapara, el
    broker no recibiría ninguno de los dos y esperaría el plazo completo con un Job que sigue vivo.
    """
    bitacora: list[str] = []
    eventos: list[dict[str, object]] = []
    controlador, _o, manifiesto = _controlador(
        tmp_path, bitacora, eventos, waiter=lambda handle: (True, 0), activos=(1,)
    )

    def _log_roto(_mensaje: str) -> None:
        raise RuntimeError("qInfo no disponible")

    controlador._log_info = _log_roto

    _monitor_directo(controlador, manifiesto)

    assert [e.get("event") for e in eventos] == ["bridge_error"]
    assert eventos[0]["kind"] == "termination_failed"
    assert controlador._jobs == {}


@pytest.mark.parametrize(
    ("opciones_del_job", "esperado"),
    [({"activos": (1,)}, "job_empty=False"), ({}, "job_empty=True")],
    ids=["job_con_procesos", "job_vacio"],
)
def test_el_log_de_salida_informa_si_el_job_quedo_vacio(
    tmp_path: pathlib.Path, opciones_del_job: dict[str, object], esperado: str
) -> None:
    bitacora: list[str] = []
    eventos: list[dict[str, object]] = []
    controlador, _o, manifiesto = _controlador(
        tmp_path, bitacora, eventos, waiter=lambda handle: (True, 0), **opciones_del_job
    )
    logs: list[str] = []
    controlador._log_info = logs.append

    _monitor_directo(controlador, manifiesto)

    salida = [linea for linea in logs if "worker_exit confirmed" in linea]
    assert len(salida) == 1
    assert esperado in salida[0]


def test_si_no_se_puede_consultar_el_job_tampoco_se_confirma_la_salida(tmp_path: pathlib.Path) -> None:
    bitacora: list[str] = []
    eventos: list[dict[str, object]] = []
    controlador, _o, manifiesto = _controlador(
        tmp_path,
        bitacora,
        eventos,
        waiter=lambda handle: (True, 0),
        falla_consulta=BridgeCommandError("QueryInformationJobObject falló: 6"),
    )

    _monitor_directo(controlador, manifiesto)

    assert [e.get("event") for e in eventos] == ["bridge_error"]
    assert "QueryInformationJobObject" in str(eventos[0]["message"])
    assert "close" in bitacora


def test_si_terminate_falla_pero_el_job_ya_esta_vacio_se_confirma_igual(tmp_path: pathlib.Path) -> None:
    """Lo que decide es lo que sigue vivo, no si el kernel aceptó terminar un Job que ya no tenía nada."""
    bitacora: list[str] = []
    eventos: list[dict[str, object]] = []
    controlador, _o, manifiesto = _controlador(
        tmp_path,
        bitacora,
        eventos,
        waiter=lambda handle: (True, 0),
        activos=(1, 0),  # había un proceso, el kernel rechazó el Terminate, pero cuando se vuelve a mirar ya no está
        falla_terminate=BridgeTerminationError("TerminateJobObject falló: 5"),
    )

    _monitor_directo(controlador, manifiesto)

    assert [e.get("event") for e in eventos] == ["worker_exit"]


def test_un_fallo_del_waiter_conserva_terminalidad_desconocida_aunque_el_job_este_vacio(
    tmp_path: pathlib.Path,
) -> None:
    def _waiter_roto(handle: int) -> tuple[bool, int]:
        raise OSError("WaitForSingleObject")

    bitacora: list[str] = []
    eventos: list[dict[str, object]] = []
    controlador, _o, manifiesto = _controlador(tmp_path, bitacora, eventos, waiter=_waiter_roto)

    _monitor_directo(controlador, manifiesto)

    assert eventos[-1]["event"] == "bridge_error"
    assert eventos[-1]["kind"] == "termination_failed"
    assert "WaitForSingleObject" in str(eventos[-1]["message"])


def test_el_flujo_completo_con_hilo_de_monitor_emite_ack_y_luego_worker_exit(tmp_path: pathlib.Path) -> None:
    bitacora: list[str] = []
    eventos: list[dict[str, object]] = []
    controlador, organizer, manifiesto = _controlador(tmp_path, bitacora, eventos)

    controlador.launch(_mensaje(manifiesto))
    organizer.liberar.set()
    _esperar_evento(eventos, "worker_exit")

    assert [e.get("type") for e in eventos] == ["launch_ack", "event"]


# --------------------------------------------------------------------------------------------------------------------
# Anclas por AST (enumeran la familia)
# --------------------------------------------------------------------------------------------------------------------


def _metodo(clase: str, nombre: str) -> ast.FunctionDef:
    arbol = ast.parse(RUNTIME.read_text(encoding="utf-8"))
    cls = next(n for n in arbol.body if isinstance(n, ast.ClassDef) and n.name == clase)
    return next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == nombre)


def _lineas_de_llamadas(funcion: ast.FunctionDef) -> dict[str, int]:
    lineas: dict[str, int] = {}
    for nodo in ast.walk(funcion):
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute):
            lineas.setdefault(nodo.func.attr, nodo.lineno)
    return lineas


def test_launch_nativo_precede_la_confirmacion() -> None:
    """Orden sobre el árbol de ``_launch``: assign → adopt_descendants → _send_event(launch_ack)."""
    lineas = _lineas_de_llamadas(_metodo("BridgeLaunchController", "_launch"))
    assert lineas["launch"] < lineas["_send_event"]
    assert "assign" not in lineas and "adopt_descendants" not in lineas


def test_el_monitor_confirma_el_job_vacio_antes_de_emitir_cualquier_evento() -> None:
    monitor = _metodo("BridgeLaunchController", "_monitor")
    lineas = _lineas_de_llamadas(monitor)
    assert lineas["_terminate_and_confirm_empty"] < lineas["_send_event"]
    # Los dos eventos posibles del monitor salen de ``_send_event`` DESPUÉS de la confirmación, y solo uno por
    # cada resultado: un tercer ``_send_event`` sin revisar rompe este ancla.
    emisiones = [
        n for n in ast.walk(monitor) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "_send_event"
    ]
    assert len(emisiones) == 2


def test_la_unica_implementacion_de_produccion_del_job_cumple_el_contrato_completo() -> None:
    """``JobObject`` (Protocol) y ``Win32JobObject`` exponen EXACTAMENTE los mismos métodos públicos."""
    arbol = ast.parse(RUNTIME.read_text(encoding="utf-8"))

    def publicos(clase: str) -> set[str]:
        cls = next(n for n in arbol.body if isinstance(n, ast.ClassDef) and n.name == clase)
        return {n.name for n in cls.body if isinstance(n, ast.FunctionDef) and not n.name.startswith("_")}

    contrato = {"assign", "handle_for_native_launch", "terminate", "active_processes", "close"}
    assert publicos("JobObject") == contrato
    assert publicos("Win32JobObject") == contrato


def test_el_controlador_conserva_el_tipo_de_terminacion_al_rechazar_el_launch(tmp_path: pathlib.Path) -> None:
    """El ``launch`` limpia el Job y reenvía: no puede degradar el error de terminación a uno ordinario."""
    bitacora: list[str] = []
    eventos: list[dict[str, object]] = []
    controlador, organizer, manifiesto = _controlador(
        tmp_path, bitacora, eventos, falla_nativa=BridgeTerminationError("quedan vivos fuera del Job: [101]")
    )
    organizer.liberar.set()

    with pytest.raises(BridgeTerminationError, match="101"):
        controlador.launch(_mensaje(manifiesto))

    assert "evento:launch_ack" not in bitacora
    assert controlador._jobs == {}


@pytest.mark.parametrize(
    ("tipo", "excepcion", "comando", "kind"),
    [
        pytest.param(
            "launch_worker", BridgeTerminationError("vivos"), "terminate", "termination_failed", id="launch_con_vivos"
        ),
        pytest.param("launch_worker", BridgeCommandError("no"), "launch_worker", "rejected", id="launch_rechazado"),
        pytest.param("launch_worker", OSError("disco"), "launch_worker", "rejected", id="launch_oserror"),
        pytest.param("cancel", BridgeTerminationError("vivos"), "cancel", "termination_failed", id="cancel_con_vivos"),
        pytest.param("cancel", BridgeCommandError("no"), "cancel", "rejected", id="cancel_rechazado"),
    ],
)
def test_el_evento_de_error_clasifica_los_vivos_del_launch_como_terminacion(
    tipo: str, excepcion: Exception, comando: str, kind: str
) -> None:
    """El broker pone en cuarentena solo ante ``cancel``/``terminate``: un launch con vivos se reporta como ``terminate``."""
    evento = puente.bridge_error_event_for_command({"type": tipo, "job_id": "job-1"}, excepcion)

    assert evento["command"] == comando
    assert evento["kind"] == kind
    assert evento["job_id"] == "job-1"
    assert evento["event"] == "bridge_error"


def test_el_plugin_reporta_los_errores_solo_por_la_funcion_que_clasifica() -> None:
    """Ancla: un tercer sitio que arme ``bridge_error`` con ``command=message.get('type')`` saltearía la clasificación."""
    plugin = RUNTIME.parent / "plugin.py"
    arbol = ast.parse(plugin.read_text(encoding="utf-8"))
    llamadas = [
        nodo.func.id
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call)
        and isinstance(nodo.func, ast.Name)
        and nodo.func.id.startswith("bridge_error_event")
    ]

    assert llamadas == ["bridge_error_event_for_command"]
