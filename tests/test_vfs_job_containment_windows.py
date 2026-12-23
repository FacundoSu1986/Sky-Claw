"""Contención de componentes: proveedor USVFS real, JobList y objetos originales.

No reemplaza la prueba del ProcessRunner real de MO2. Los seis módulos históricos
se conservan por SHA en la evidencia; no se reintroduce adopción para aprobarlos.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.runtime import (
    BridgeLaunchController,
    verify_mo2_breakaway_allowed,
)
from sky_claw.local.mo2.vfs_job_identity import generar_nombre_de_job
from tests._usvfs_native_fixture import UsvfsNativeFixture

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Kernel real de Windows")
REPO = Path(__file__).resolve().parents[1]
PYTHON_DIRECTO = getattr(sys, "_base_executable", sys.executable)


def environment():
    return {**os.environ, "PYTHONPATH": os.pathsep.join([str(REPO), *(p for p in sys.path if p)])}


@pytest.fixture
def native():
    fixture = UsvfsNativeFixture()
    try:
        yield fixture
    finally:
        fixture.cleanup()


TREE = r"""
import json,os,pathlib,subprocess,sys,time
from sky_claw.local.mo2.vfs_job_identity import verificar_identidad_del_job
level=int(sys.argv[1]); directory=pathlib.Path(sys.argv[2]); code=sys.argv[3]
proof=verificar_identidad_del_job(os.environ['TEST_JOB_NAME'])
(directory/('level-'+str(level)+'.json')).write_text(json.dumps({'name':proof.nombre,'active':proof.procesos_activos,'pid':os.getpid()}))
if level: child=subprocess.Popen([sys.executable,'-c',code,str(level-1),str(directory),code])
while True:time.sleep(.05)
"""


def wait_file(path):
    deadline = time.monotonic() + 15
    last_error = None
    while time.monotonic() < deadline:
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError) as error:
            last_error = error
        time.sleep(0.02)
    raise AssertionError(f"No se produjo un recibo completo: {path.name}") from last_error


def tree(native, tmp_path, *, depth=2):
    name = generar_nombre_de_job()
    job = native.job(name)
    env = {**environment(), "TEST_JOB_NAME": name}
    process = native.launch([PYTHON_DIRECTO, "-c", TREE, str(depth), str(tmp_path), TREE], job=job, cwd=REPO, env=env)
    reports = [wait_file(tmp_path / ("level-" + str(n) + ".json")) for n in range(depth + 1)]
    assert all(r["name"] == name and r["active"] >= 1 for r in reports)
    return job, process, reports


def wait_empty(job):
    deadline = time.monotonic() + 10
    while job.active_processes() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert job.active_processes() == 0


def test_raiz_hijo_y_nieto_pertenecen_desde_su_primera_instruccion(native, tmp_path):
    job, process, reports = tree(native, tmp_path)
    assert len(reports) == 3
    assert job.active_processes() == 3
    job.terminate()
    assert process.wait(timeout=10) == 1
    wait_empty(job)


def test_job_close_termina_todo_el_arbol_sin_retener_handles_query(native, tmp_path):
    job, process, _ = tree(native, tmp_path)
    job.close()
    assert process.wait(timeout=10) is not None


def test_job_list_no_toca_un_proceso_ajeno_creado_por_el_test(native, tmp_path):
    with subprocess.Popen([PYTHON_DIRECTO, "-c", "import time;time.sleep(60)"]) as foreign:  # noqa: S603
        try:
            job, process, _ = tree(native, tmp_path, depth=1)
            job.terminate()
            process.wait(timeout=10)
            wait_empty(job)
            assert foreign.poll() is None
        finally:
            foreign.kill()
            foreign.wait(timeout=10)


def test_un_descendiente_no_puede_hacer_breakaway(native, tmp_path):
    name = generar_nombre_de_job()
    job = native.job(name)
    report = tmp_path / "breakaway.json"
    code = """import json,pathlib,subprocess,sys
try:
 p=subprocess.Popen([sys.executable,'-c','pass'],creationflags=0x01000000)
 p.wait();result={'escaped':True}
except OSError as e:result={'escaped':False,'winerror':e.winerror}
pathlib.Path(sys.argv[1]).write_text(json.dumps(result))
"""
    process = native.launch([PYTHON_DIRECTO, "-c", code, str(report)], job=job, cwd=REPO, env=environment())
    assert process.wait(timeout=15) == 0
    assert wait_file(report) == {"escaped": False, "winerror": 5}
    wait_empty(job)


class OrganizerComponent:
    """API de componente; startApplication atraviesa usvfsCreateProcessHooked."""

    def __init__(self, native, argv, *, delay=0, ready=None):
        self.native, self.argv, self.delay = native, argv, delay
        self.ready = ready
        self.process = None

    def startApplication(self, *_args):  # noqa: N802
        self.process = self.native.spawn(self.argv, cwd=REPO, env=environment())
        if self.ready is not None:
            wait_file(self.ready)
        if self.delay:
            time.sleep(self.delay)
        return self.native.duplicate_original(self.process.handle)


def test_controller_demora_retorno_sin_ventana_de_asignacion(native, tmp_path):
    name = generar_nombre_de_job()
    job = native.job(name)
    env = environment()
    env["TEST_JOB_NAME"] = name
    report = tmp_path / "inside.json"
    code = "import pathlib,sys;from sky_claw.local.mo2.vfs_job_identity import verificar_identidad_del_job;verificar_identidad_del_job(sys.argv[1]);pathlib.Path(sys.argv[2]).write_text('true');import time;time.sleep(60)"
    organizer = OrganizerComponent(native, [PYTHON_DIRECTO, "-c", code, name, str(report)], delay=0.2, ready=report)
    manifest = tmp_path / "job.json"
    manifest.write_text("{}")
    events = []
    controller = BridgeLaunchController(
        organizer=organizer,
        worker_executable=Path(PYTHON_DIRECTO),
        worker_prefix=("--component",),
        descriptor_path=tmp_path / "descriptor.json",
        jobs_root=tmp_path,
        send_event=events.append,
        job_factory=lambda _name: job,
        native_launcher=native.launcher,
        breakaway_checker=verify_mo2_breakaway_allowed,
    )
    try:
        controller.launch(
            dict(
                protocol_version=1,
                type="launch_worker",
                job_id="job",
                profile="component",
                manifest_path=str(manifest),
                overwrite_mod=None,
                job_object=name,
            )
        )
        assert report.read_text() == "true"  # la verificación precedió al retorno del callback
        controller.cancel(dict(protocol_version=1, type="cancel", job_id="job", job_object=name))
        assert controller.wait_for_monitors(timeout=15)
        assert events[0]["containment"] == "job_list_v1"
        assert events[-1]["job_empty"] is True
    finally:
        controller.stop()
        assert controller.wait_for_monitors(timeout=15)
