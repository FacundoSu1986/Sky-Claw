"""JobList sustituye la adopción: estos tests usan el proveedor nativo real."""

from __future__ import annotations

import sys

import pytest

from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.runtime import BridgeCommandError
from tests import test_vfs_job_containment_windows as component

native = component.native
tree = component.tree
wait_empty = component.wait_empty

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Kernel real de Windows")


def test_un_job_recien_creado_no_tiene_procesos_activos(native):
    job = native.job()
    assert job.active_processes() == 0


def test_hijo_y_nieto_ya_estan_contenidos_al_observarlos(native, tmp_path):
    job, root, reports = tree(native, tmp_path, depth=2)
    assert len(reports) == 3 and job.active_processes() == 3
    job.terminate()
    root.wait(timeout=10)
    wait_empty(job)


def test_no_hay_operacion_de_adopcion_ni_si_el_job_esta_cerrado(native):
    job = native.job()
    job.close()
    assert not hasattr(job, "adopt_descendants")
    with pytest.raises(BridgeCommandError, match="cerrado"):
        job.active_processes()


def test_el_hijo_hereda_sin_otra_asignacion_o_censo(native, tmp_path):
    job, root, reports = tree(native, tmp_path, depth=1)
    assert len(reports) == 2 and job.active_processes() == 2
    job.terminate()
    root.wait(timeout=10)
    wait_empty(job)
