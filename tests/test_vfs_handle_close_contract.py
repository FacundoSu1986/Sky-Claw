"""N3: cada handle propio tiene un intento de cierre y un fallo observable."""

from __future__ import annotations

import ast
import ctypes
import pathlib
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sky_claw.local.mo2 import vfs_job_identity as identity
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import runtime


@pytest.mark.parametrize("phase", ["self", "flags", "accounting"])
@pytest.mark.parametrize("close_raw", [False, True], ids=["cierre-tipado", "cierre-inesperado"])
@pytest.mark.parametrize("primary_raw", [False, True], ids=["causa-identidad", "causa-inesperada"])
def test_el_job_query_conserva_causa_y_cierre_en_todas_las_consultas(phase, close_raw, primary_raw):
    primary = OSError("consulta-primaria") if primary_raw else identity.JobIdentityError("consulta-primaria")
    cierre = OSError("CloseHandle-801") if close_raw else identity.JobHandleCloseError("CloseHandle-801")
    api = SimpleNamespace(
        abrir_job=Mock(return_value=801),
        proceso_actual_en_job=Mock(return_value=True),
        banderas_de_limite=Mock(return_value=8192),
        contabilidad=Mock(return_value=(2, 2)),
        cerrar=Mock(side_effect=cierre),
    )
    getattr(
        api, {"self": "proceso_actual_en_job", "flags": "banderas_de_limite", "accounting": "contabilidad"}[phase]
    ).side_effect = primary

    with pytest.raises(identity.JobIdentityError) as result:
        identity.verificar_identidad_del_job("Local\\SkyClawVfs-" + "ab" * 16, api=api)

    api.cerrar.assert_called_once_with(801)
    assert "consulta-primaria" in str(result.value)
    assert "CloseHandle-801" in str(result.value)


def test_la_familia_del_verificador_solo_posee_api_del_job_propio():
    tree = ast.parse(pathlib.Path(identity.__file__).read_text(encoding="utf-8"))
    protocol = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ApiDeJobs")
    assert {n.name for n in protocol.body if isinstance(n, ast.FunctionDef)} == {
        "abrir_job",
        "proceso_actual_en_job",
        "banderas_de_limite",
        "contabilidad",
        "cerrar",
    }
    bindings = {
        n.value.attr
        for n in ast.walk(tree)
        if isinstance(n, ast.Attribute) and n.attr in {"argtypes", "restype"} and isinstance(n.value, ast.Attribute)
    }
    assert bindings == {
        "OpenJobObjectW",
        "IsProcessInJob",
        "QueryInformationJobObject",
        "GetCurrentProcess",
        "CloseHandle",
    }


@pytest.mark.skipif(sys.platform != "win32", reason="ctypes Win32, sin procesos reales")
def test_fallo_de_cierre_del_job_no_permite_un_segundo_intento_sobre_valor_reciclable():
    job = runtime.Win32JobObject.__new__(runtime.Win32JobObject)
    job._handle = 901
    job._kernel32 = SimpleNamespace(CloseHandle=Mock(return_value=False))
    for _ in range(2):
        with pytest.raises(runtime.BridgeTerminationError, match="CloseHandle"):
            job.close()
    job._kernel32.CloseHandle.assert_called_once_with(901)
    assert job._handle == 901
    for operation in (
        lambda: job.assign(99),
        lambda: job.handle_for_native_launch,
        job.active_processes,
        job.terminate,
    ):
        with pytest.raises(runtime.BridgeTerminationError, match="CloseHandle"):
            operation()
    job._kernel32.CloseHandle.assert_called_once_with(901)


@pytest.mark.skipif(sys.platform != "win32", reason="ctypes Win32, sin procesos reales")
def test_handle_del_job_preexistente_se_cierra_sin_ocultar_fallo_ni_terminar_al_ajeno(monkeypatch):
    def create(*args):
        ctypes.set_last_error(183)
        return 902

    convert = Mock(return_value=True)
    monkeypatch.setattr(
        runtime.ctypes,
        "WinDLL",
        Mock(return_value=SimpleNamespace(ConvertStringSecurityDescriptorToSecurityDescriptorW=convert)),
    )
    job = runtime.Win32JobObject.__new__(runtime.Win32JobObject)
    job._kernel32 = SimpleNamespace(CreateJobObjectW=create, LocalFree=Mock(), CloseHandle=Mock(return_value=False))
    with pytest.raises(runtime.BridgeTerminationError, match="CloseHandle"):
        job._crear_con_nombre_y_dacl("Local\\SkyClawVfs-" + "ab" * 16)
    job._kernel32.CloseHandle.assert_called_once_with(902)


def test_toda_la_familia_de_closehandle_exige_comprobar_el_resultado():
    # Enumera ambas superficies; un nuevo closer exige una receta propia.
    modules = {"bridge": pathlib.Path(runtime.__file__), "worker": pathlib.Path(identity.__file__)}
    actual = set()
    unchecked = []
    for module, path in modules.items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        for node in ast.walk(tree):
            if (
                not isinstance(node, ast.Call)
                or not isinstance(node.func, ast.Attribute)
                or node.func.attr != "CloseHandle"
            ):
                continue
            owner = parents[node]
            names = []
            while owner in parents:
                if isinstance(owner, (ast.ClassDef, ast.FunctionDef)):
                    names.insert(0, owner.name)
                owner = parents[owner]
            actual.add((module, ".".join(names)))
            if not isinstance(parents[node], ast.UnaryOp) or not isinstance(parents[node].op, ast.Not):
                unchecked.append((module, node.lineno))
    assert unchecked == []
    assert actual == {
        ("bridge", "close_process_handle"),
        ("bridge", "Win32JobObject._crear_con_nombre_y_dacl"),
        ("bridge", "Win32JobObject.close"),
        ("worker", "_ApiWin32.cerrar"),
    }


def test_terminar_un_job_con_cierre_fallido_no_declara_operacion_exitosa():
    job = runtime.Win32JobObject.__new__(runtime.Win32JobObject)
    job._handle = None
    job._close_error = runtime.BridgeTerminationError("CloseHandle falló")
    with pytest.raises(runtime.BridgeTerminationError, match="CloseHandle"):
        job.terminate()


@pytest.mark.skipif(sys.platform != "win32", reason="ctypes Win32, sin procesos reales")
def test_error_de_configurar_job_y_error_de_cierre_son_visibles_juntos(monkeypatch):
    def fail_set(*args):
        ctypes.set_last_error(5)
        return False

    def fail_close(*args):
        ctypes.set_last_error(6)
        return False

    kernel = SimpleNamespace(
        **{
            name: Mock()
            for name in (
                "CreateJobObjectW",
                "SetInformationJobObject",
                "AssignProcessToJobObject",
                "QueryInformationJobObject",
                "TerminateJobObject",
                "TerminateProcess",
                "CloseHandle",
                "LocalFree",
            )
        }
    )
    kernel.SetInformationJobObject.side_effect = fail_set
    kernel.CloseHandle.side_effect = fail_close
    monkeypatch.setattr(runtime.ctypes, "WinDLL", Mock(return_value=kernel))
    monkeypatch.setattr(runtime.Win32JobObject, "_crear_con_nombre_y_dacl", Mock(return_value=903))
    with pytest.raises(runtime.BridgeTerminationError, match="CloseHandle") as result:
        runtime.Win32JobObject("Local\\SkyClawVfs-" + "ab" * 16)
    assert "SetInformationJobObject" in str(result.value)
    assert "5" in str(result.value) and "6" in str(result.value)
    kernel.CloseHandle.assert_called_once_with(903)


def test_el_log_durable_del_aborto_incluye_el_cierre_fallido_antes_de_configurar_logging(monkeypatch, tmp_path):
    import logging

    from sky_claw.local.mo2 import vfs_arranque as arranque

    # Arrange: la identidad falla y también el cierre del Job query propio.
    # Un ejecutable noconsole llega aquí antes de setup_logging y sin stderr.
    api = SimpleNamespace(
        abrir_job=Mock(return_value=801),
        proceso_actual_en_job=Mock(return_value=False),
        cerrar=Mock(side_effect=identity.JobHandleCloseError("CloseHandle(801) falló: 6")),
    )
    logger_sin_configurar = identity.logger
    while logger_sin_configurar is not None:
        monkeypatch.setattr(logger_sin_configurar, "handlers", [])
        monkeypatch.setattr(logger_sin_configurar, "disabled", False)
        monkeypatch.setattr(logger_sin_configurar, "propagate", True)
        logger_sin_configurar = logger_sin_configurar.parent
    monkeypatch.setattr(sys, "stderr", None)
    assert not identity.logger.hasHandlers()
    assert logging.lastResort.stream is None
    monkeypatch.setattr(arranque, "directorio_de_logs", lambda: tmp_path)
    monkeypatch.setattr(
        arranque, "verificar_identidad_del_job", lambda nombre: identity.verificar_identidad_del_job(nombre, api=api)
    )

    # Act: el camino real de arranque configura el FileHandler sólo al abortar.
    code = arranque.arrancar_worker(
        "--vfs-worker", ["--job-object", "Local\\SkyClawVfs-" + "ab" * 16, "--job-id", "cierre-temprano"]
    )
    texto = (tmp_path / "workers" / "vfs-worker-cierre-temprano.log").read_text(encoding="utf-8")

    # Assert: el cierre no puede desaparecer entre la prueba y el log del aborto.
    assert code == 72
    api.cerrar.assert_called_once_with(801)
    assert "no pertenece" in texto
    assert "CloseHandle(801)" in texto
