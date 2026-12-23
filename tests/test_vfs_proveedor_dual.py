"""Proveedor dual sin PID (decisión del dueño, 25/11/2026).

MO2 stock no exporta ``usvfsRunWithJobV1``. Sin un segundo proveedor, RC6 dejaba sin LOOT, DynDOLOD/TexGen brokered
ni health a toda instalación normal, cosas que en main funcionaban por adopción por PID. El segundo proveedor
(``late_assign_v1``) asigna al Job POR HANDLE el proceso que devolvió ``startApplication`` y nada más: no hay censo,
adopción ni kill por PID/PPID. El worker no actúa hasta verse dentro del Job, así que un hijo nacido antes de la
asignación (bootloader onefile, trampolín) se ve FUERA y aborta.

Lo que NO se relaja:
  * Wrye Bash headless exige ``job_list_v1``, porque necesita creación dentro del Job.
  * Un JobList configurado y roto sigue fallando cerrado: no degrada a ``late_assign_v1``.
  * El ack tiene que declarar el MISMO proveedor que anunció el hello.
"""

from __future__ import annotations

import asyncio
import pathlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from sky_claw.local.mo2 import vfs_job_identity
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import protocol
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.kernel_launch import NativeJobListLauncher, NativeLaunchError
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.protocol import JOB_LIST_V1, LATE_ASSIGN_V1
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.runtime import (
    PROTOCOL_VERSION,
    BridgeLaunchController,
    BridgeTerminationError,
    HandleAssignLauncher,
)
from sky_claw.local.mo2.vfs_broker import VfsBridgeProviderError, VfsExecutionBroker
from sky_claw.local.mo2.vfs_contracts import ALLOWED_VFS_TOOL_IDS, TOOL_IDS_QUE_EXIGEN_JOB_LIST
from tests.test_vfs_supervision_fence import _NOMBRE_DEL_JOB, _JobConLinea, _OrganizerConLinea

# ---------------------------------------------------------------------------
# Anclas: el contrato cerrado por igualdad literal
# ---------------------------------------------------------------------------


def test_los_proveedores_y_las_herramientas_solo_joblist_estan_congelados() -> None:
    assert frozenset({"job_list_v1", "late_assign_v1"}) == protocol.PROVEEDORES_DE_LANZAMIENTO
    assert frozenset({"wrye_bash"}) == TOOL_IDS_QUE_EXIGEN_JOB_LIST
    assert TOOL_IDS_QUE_EXIGEN_JOB_LIST <= ALLOWED_VFS_TOOL_IDS
    assert HandleAssignLauncher.containment == LATE_ASSIGN_V1
    assert NativeJobListLauncher.containment == JOB_LIST_V1


# ---------------------------------------------------------------------------
# Lanzador por handle
# ---------------------------------------------------------------------------


class _Job:
    def __init__(self, *, falla: Exception | None = None) -> None:
        self.asignados: list[int] = []
        self.falla = falla

    def assign(self, process_handle: int) -> None:
        if self.falla is not None:
            raise self.falla
        self.asignados.append(process_handle)


def test_el_lanzador_por_handle_asigna_el_handle_que_devolvio_mo2_y_nada_mas() -> None:
    job = _Job()

    handle = HandleAssignLauncher().launch(lambda: 321, job_object=job, executable=pathlib.Path("w.exe"))

    assert handle == 321
    assert job.asignados == [321]


@pytest.mark.parametrize("invalido", [0, -1, None, True, "321", 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF])
def test_un_handle_invalido_falla_sin_asignar(invalido: object) -> None:
    job = _Job()

    with pytest.raises(NativeLaunchError, match="handle"):
        HandleAssignLauncher().launch(lambda: invalido, job_object=job, executable=pathlib.Path("w.exe"))  # type: ignore[arg-type,return-value]

    assert job.asignados == []


def test_si_la_asignacion_falla_el_handle_sigue_teniendo_dueno() -> None:
    """El proceso ya existe: el error transfiere su HANDLE (único dueño) para que el bridge lo cierre y no acredite
    terminalidad. ``Win32JobObject.assign`` ya intentó ``TerminateProcess`` sobre ESE handle; no hay nada por PID."""
    job = _Job(falla=RuntimeError("AssignProcessToJobObject falló: 5"))

    with pytest.raises(NativeLaunchError, match="asignación") as excinfo:
        HandleAssignLauncher().launch(lambda: 321, job_object=job, executable=pathlib.Path("w.exe"))

    assert excinfo.value.process_handle == 321


# ---------------------------------------------------------------------------
# Controlador del bridge: el ack declara el proveedor que realmente contuvo
# ---------------------------------------------------------------------------


def _controlador(tmp_path: pathlib.Path, linea: list[str], eventos: list[dict[str, object]], lanzador: Any):  # noqa: ANN202
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    (jobs / "job-1.json").write_text("{}", encoding="utf-8")
    worker = tmp_path / "SkyClawApp.exe"
    worker.write_bytes(b"exe")
    descriptor = tmp_path / "descriptor.json"
    descriptor.write_text("{}", encoding="utf-8")
    organizer = _OrganizerConLinea(linea)
    job = _JobConLinea(linea)

    def crear_job(nombre: str) -> _JobConLinea:
        linea.append("job")
        job.nombre = nombre
        return job

    def enviar(evento: dict[str, object]) -> None:
        linea.append(str(evento.get("type") or evento.get("event")))
        eventos.append(evento)

    controlador = BridgeLaunchController(
        organizer=organizer,
        worker_executable=worker,
        worker_prefix=("--vfs-worker",),
        descriptor_path=descriptor,
        jobs_root=jobs,
        send_event=enviar,
        job_factory=crear_job,
        process_waiter=lambda handle: organizer.waitForApplication(handle, False),
        process_handle_closer=lambda _h: None,
        native_launcher=lanzador,
    )
    mensaje: dict[str, object] = {
        "protocol_version": PROTOCOL_VERSION,
        "type": "launch_worker",
        "job_id": "job-1",
        "profile": "Default",
        "manifest_path": str(jobs / "job-1.json"),
        "overwrite_mod": None,
        "job_object": _NOMBRE_DEL_JOB,
    }
    return controlador, organizer, job, mensaje


def test_con_mo2_stock_el_bridge_asigna_por_handle_antes_del_ack_y_lo_declara(tmp_path: pathlib.Path) -> None:
    linea: list[str] = []
    eventos: list[dict[str, object]] = []
    controlador, organizer, job, mensaje = _controlador(tmp_path, linea, eventos, HandleAssignLauncher())

    controlador.launch(mensaje)
    organizer.liberar.set()
    controlador.wait_for_monitors(timeout=1)

    assert linea[:4] == ["job", "startApplication", "assign", "launch_ack"]
    ack = next(e for e in eventos if e.get("type") == "launch_ack")
    assert ack["containment"] == LATE_ASSIGN_V1
    assert ack["job_object"] == _NOMBRE_DEL_JOB == job.nombre


def test_si_la_asignacion_por_handle_falla_no_hay_ack_y_no_se_acredita_terminalidad(tmp_path: pathlib.Path) -> None:
    linea: list[str] = []
    eventos: list[dict[str, object]] = []

    class _JobQueFalla(_JobConLinea):
        def assign(self, process_handle: int) -> None:
            linea.append("assign")
            raise RuntimeError("AssignProcessToJobObject falló: 5")

    controlador, organizer, _job, mensaje = _controlador(tmp_path, linea, eventos, HandleAssignLauncher())
    fallido = _JobQueFalla(linea)
    controlador._job_factory = lambda _n: (linea.append("job"), fallido)[1]  # type: ignore[assignment]

    with pytest.raises(BridgeTerminationError, match="terminalidad no acreditada"):
        controlador.launch(mensaje)

    assert "launch_ack" not in linea
    assert fallido.terminado is True and fallido.cerrado is True
    assert organizer.esperas == 0


# ---------------------------------------------------------------------------
# Broker: admisión por herramienta y ack coherente con el hello
# ---------------------------------------------------------------------------


@pytest.fixture
async def broker(tmp_path: pathlib.Path):  # noqa: ANN201
    b = VfsExecutionBroker(
        instance_id="portable-main", state_dir=tmp_path / "state", descriptor_hardener=lambda _p: None
    )
    await b.start()
    try:
        yield b
    finally:
        await b.close()


@pytest.mark.parametrize("herramienta", sorted(ALLOWED_VFS_TOOL_IDS))
@pytest.mark.parametrize("proveedor", [JOB_LIST_V1, LATE_ASSIGN_V1])
async def test_cada_herramienta_se_admite_solo_con_el_proveedor_que_su_contencion_exige(
    broker: VfsExecutionBroker, herramienta: str, proveedor: str
) -> None:
    """Enumera TODAS las herramientas admitidas por el contrato: una nueva entra a este test sola."""
    broker._bridge_launch_provider = proveedor
    job = SimpleNamespace(tool_id=herramienta)

    if herramienta in TOOL_IDS_QUE_EXIGEN_JOB_LIST and proveedor != JOB_LIST_V1:
        with pytest.raises(VfsBridgeProviderError, match="JobList"):
            broker._exigir_proveedor(job)
    else:
        broker._exigir_proveedor(job)


@pytest.mark.parametrize("proveedor", ["unconfigured", "incompatible", "altered", "job_list_v2", None, ""])
async def test_un_proveedor_fuera_del_contrato_sigue_fallando_cerrado(
    broker: VfsExecutionBroker, proveedor: Any
) -> None:
    broker._bridge_launch_provider = proveedor

    with pytest.raises(VfsBridgeProviderError):
        broker._exigir_proveedor(SimpleNamespace(tool_id="health"))


async def _ack(
    broker: VfsExecutionBroker, *, herramienta: str, proveedor: str, containment: object
) -> tuple[bool, list]:
    loop = asyncio.get_running_loop()
    broker._bridge_launch_provider = proveedor
    broker._pending["job-1"] = loop.create_future()
    broker._pending_context["job-1"] = (SimpleNamespace(tool_id=herramienta), None)  # type: ignore[assignment]
    broker._job_objects["job-1"] = _NOMBRE_DEL_JOB
    denegados: list[str] = []
    broker._denegar_supervision = denegados.append  # type: ignore[method-assign]

    async def _sin_autorizar(_job_id: str) -> None:
        return None

    broker._autorizar_worker_si_corresponde = _sin_autorizar  # type: ignore[method-assign]
    await broker._registrar_launch_ack("job-1", _NOMBRE_DEL_JOB, containment=containment)
    return "job-1" in broker._launch_acked, denegados


@pytest.mark.parametrize(
    ("herramienta", "proveedor", "containment", "aceptado"),
    [
        pytest.param("loot_sort", LATE_ASSIGN_V1, LATE_ASSIGN_V1, True, id="stock_coherente"),
        pytest.param("loot_sort", JOB_LIST_V1, JOB_LIST_V1, True, id="joblist_coherente"),
        pytest.param("loot_sort", LATE_ASSIGN_V1, JOB_LIST_V1, False, id="ack_dice_mas_que_el_hello"),
        pytest.param("loot_sort", JOB_LIST_V1, LATE_ASSIGN_V1, False, id="ack_dice_menos_que_el_hello"),
        pytest.param("wrye_bash", JOB_LIST_V1, JOB_LIST_V1, True, id="wb_joblist"),
        pytest.param("wrye_bash", LATE_ASSIGN_V1, LATE_ASSIGN_V1, False, id="wb_por_handle"),
        pytest.param("loot_sort", LATE_ASSIGN_V1, None, False, id="sin_contencion"),
        pytest.param("loot_sort", LATE_ASSIGN_V1, "adoption", False, id="contencion_desconocida"),
    ],
)
async def test_el_ack_solo_autoriza_con_la_contencion_anunciada_y_suficiente_para_la_herramienta(
    broker: VfsExecutionBroker, herramienta: str, proveedor: str, containment: object, aceptado: bool
) -> None:
    confirmado, denegados = await _ack(broker, herramienta=herramienta, proveedor=proveedor, containment=containment)

    assert confirmado is aceptado
    assert denegados == ([] if aceptado else ["job-1"])


# ---------------------------------------------------------------------------
# Worker: espera a verse dentro del Job antes de actuar
# ---------------------------------------------------------------------------


class _ApiQueTardaEnAsignar:
    """Doble de la API de Jobs: el proceso entra al Job recién en la consulta número ``entra_en``."""

    def __init__(self, entra_en: int | None) -> None:
        self.entra_en = entra_en
        self.consultas = 0
        self.cerrados = 0

    def abrir_job(self, nombre: str) -> int:
        return 77

    def proceso_actual_en_job(self, handle: int) -> bool:
        self.consultas += 1
        return self.entra_en is not None and self.consultas >= self.entra_en

    def banderas_de_limite(self, handle: int) -> int:
        return vfs_job_identity._LIMITE_KILL_ON_JOB_CLOSE

    def contabilidad(self, handle: int) -> tuple[int, int]:
        return 1, 1

    def cerrar(self, handle: int) -> None:
        self.cerrados += 1


def test_el_worker_espera_la_asignacion_tardia_por_handle_y_luego_se_verifica() -> None:
    api = _ApiQueTardaEnAsignar(entra_en=3)

    prueba = vfs_job_identity.verificar_identidad_del_job(_NOMBRE_DEL_JOB, api=api, espera_s=1.0, sondeo_s=0.001)

    assert prueba.nombre == _NOMBRE_DEL_JOB
    assert api.consultas == 3  # la tercera ya ve la pertenencia; la comprobación no vuelve a preguntar
    assert api.cerrados == 1


def test_si_nunca_entra_al_job_el_worker_falla_cerrado_al_vencer_la_espera() -> None:
    """También el caso del hijo de un bootloader: el asignado fue el padre y este proceso nunca entra."""
    api = _ApiQueTardaEnAsignar(entra_en=None)

    with pytest.raises(vfs_job_identity.JobIdentityError, match="no pertenece al Job"):
        vfs_job_identity.verificar_identidad_del_job(_NOMBRE_DEL_JOB, api=api, espera_s=0.05, sondeo_s=0.001)

    assert api.consultas >= 2
    assert api.cerrados == 1


# ---------------------------------------------------------------------------
# Plugin: sin configuración nativa, MO2 stock; con JobList roto, NO hay degradación
# ---------------------------------------------------------------------------


def _configurar_proveedor_real(load_lab_launcher: Any):  # noqa: ANN202
    """Ejecuta el ``_configurar_proveedor`` REAL del plugin sin importar mobase ni Qt (mismo método que el repo)."""
    import ast

    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import kernel_launch, runtime

    plugin_path = pathlib.Path(runtime.__file__).with_name("plugin.py")
    tree = ast.parse(plugin_path.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "SkyClawBridgePlugin")
    metodo = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "_configurar_proveedor")
    entorno: dict[str, Any] = {
        "__file__": str(plugin_path),
        "pathlib": pathlib,
        "mobase": SimpleNamespace(IOrganizer=object),
        "HandleAssignLauncher": HandleAssignLauncher,
        "LATE_ASSIGN_V1": LATE_ASSIGN_V1,
        "JOB_LIST_V1": JOB_LIST_V1,
        "NativeLaunchError": NativeLaunchError,
        "NativeProviderIntegrityError": kernel_launch.NativeProviderIntegrityError,
        "load_lab_launcher": load_lab_launcher,
        "_qt_warning": lambda _m: None,
    }
    exec(compile(ast.Module(body=[metodo], type_ignores=[]), str(plugin_path), "exec"), entorno)
    plugin = SimpleNamespace(_native_launcher="sin-tocar")
    return plugin, entorno["_configurar_proveedor"]


def test_sin_configuracion_nativa_el_plugin_ofrece_la_asignacion_por_handle() -> None:
    plugin, configurar = _configurar_proveedor_real(load_lab_launcher=None)

    assert configurar(plugin, {}, object()) == LATE_ASSIGN_V1
    assert isinstance(plugin._native_launcher, HandleAssignLauncher)


@pytest.mark.parametrize("invalid", [None, False, [], "job_list_v1"])
def test_configuracion_nativa_explicita_malformada_no_habilita_stock(invalid: object) -> None:
    cargar = Mock(side_effect=AssertionError("configuración malformada no llega al loader"))
    plugin, configurar = _configurar_proveedor_real(load_lab_launcher=cargar)

    assert configurar(plugin, {"native_launch": invalid}, object()) == "incompatible"
    assert plugin._native_launcher is None
    cargar.assert_not_called()


@pytest.mark.parametrize(
    ("error", "estado"),
    [
        pytest.param(NativeLaunchError("export ausente"), "incompatible", id="joblist_incompatible"),
        pytest.param("integridad", "altered", id="joblist_alterado"),
        pytest.param(OSError("dll ilegible"), "incompatible", id="joblist_ilegible"),
    ],
)
def test_un_joblist_configurado_y_roto_falla_cerrado_sin_degradar_a_handle(error: Any, estado: str) -> None:
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.kernel_launch import NativeProviderIntegrityError

    falla = NativeProviderIntegrityError("drift") if error == "integridad" else error

    def cargar(*_a: Any, **_k: Any) -> Any:
        raise falla

    plugin, configurar = _configurar_proveedor_real(load_lab_launcher=cargar)
    config = {
        "provider_path": "x",
        "provider_sha256": "0" * 64,
        "mo2_sha256": "0" * 64,
        "sandbox_root": "x",
        "game_path": "x",
    }

    assert configurar(plugin, {"native_launch": config}, SimpleNamespace(managedGame=lambda: None)) == estado
    assert plugin._native_launcher is None


async def test_un_hello_con_un_proveedor_invalido_no_se_acredita_aunque_el_ack_lo_repita(
    broker: VfsExecutionBroker,
) -> None:
    """Defensa en profundidad: la coherencia hello↔ack no basta si los dos dicen algo fuera del contrato."""
    confirmado, denegados = await _ack(
        broker, herramienta="loot_sort", proveedor="unconfigured", containment="unconfigured"
    )

    assert confirmado is False
    assert denegados == ["job-1"]


@pytest.mark.parametrize(
    ("herramienta", "envia"),
    [pytest.param("wrye_bash", False, id="wb_no_se_envia"), pytest.param("loot_sort", True, id="loot_se_envia")],
)
async def test_al_enviar_launch_worker_se_revalida_el_proveedor_de_esa_herramienta(
    broker: VfsExecutionBroker, monkeypatch: pytest.MonkeyPatch, herramienta: str, envia: bool
) -> None:
    """El hello pudo cambiar entre la admisión y el envío (reconexión): el último control antes del bridge mira el job."""
    from sky_claw.local.mo2 import vfs_broker as modulo

    enviados: list[object] = []

    async def _escribir(_writer: object, mensaje: object, _secret: object) -> None:
        enviados.append(mensaje)

    monkeypatch.setattr(modulo, "write_authenticated_message", _escribir)
    broker._bridge_writer = SimpleNamespace(is_closing=lambda: False)  # type: ignore[assignment]
    broker._bridge_launch_provider = LATE_ASSIGN_V1
    broker._pending_context["job-1"] = (SimpleNamespace(tool_id=herramienta), None)  # type: ignore[assignment]
    mensaje = {"type": "launch_worker", "job_id": "job-1"}

    try:
        if envia:
            await broker._send_bridge(mensaje)
            assert enviados == [mensaje]
        else:
            with pytest.raises(VfsBridgeProviderError, match="JobList"):
                await broker._send_bridge(mensaje)
            assert enviados == []
    finally:
        broker._bridge_writer = None  # el doble no es un StreamWriter: que el cierre del broker no lo toque
