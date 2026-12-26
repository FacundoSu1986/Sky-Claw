"""La admisión WB se agrega como familia independiente de TexGen/DynDOLOD."""

from types import SimpleNamespace

import pytest

from sky_claw.local.mo2.vfs_contracts import (
    ALLOWED_VFS_SESSION_TOOL_IDS,
    ALLOWED_VFS_TOOL_IDS,
    VFS_TOOL_EXECUTABLE_NAMES,
    VfsJob,
    VfsProtocolError,
)
from sky_claw.local.mo2.vfs_worker import _default_session_handlers, _validate_session_launch
from sky_claw.local.mo2.wrye_bash_handler import wrye_bash_session_handler


def _crear(tmp_path, payload):
    return VfsJob.create(
        instance_id="laboratorio",
        profile="Prueba",
        tool_id="wrye_bash",
        payload=payload,
        timeout_seconds=30,
        expected_fingerprint="a" * 64,
        mutation_targets=(),
    )


def test_familias_y_handler_wb_estan_enumerados_sin_cambiar_los_gui():
    assert {
        "health",
        "loot_sort",
        "texgen",
        "dyndolod",
        "synthesis",
        "bodyslide",
        "pandora",
        "ngio",
        "wrye_bash",
        "xedit_grass",
    } == ALLOWED_VFS_TOOL_IDS
    assert {"texgen", "dyndolod", "ngio", "wrye_bash"} == ALLOWED_VFS_SESSION_TOOL_IDS
    assert VFS_TOOL_EXECUTABLE_NAMES == {"texgen": "texgenx64.exe", "dyndolod": "dyndolodx64.exe"}
    handlers = _default_session_handlers()
    assert set(handlers) == ALLOWED_VFS_SESSION_TOOL_IDS
    assert handlers["wrye_bash"] is wrye_bash_session_handler


def test_payload_wb_cerrado_cruza_ipc_y_se_revalida_en_worker(tmp_path):
    payload = {"run_root": str(tmp_path), "request_sha256": "b" * 64, "expected_plugins": ["Skyrim.esm"]}
    assert _crear(tmp_path, payload).payload == payload


@pytest.mark.parametrize("extra", [{"argv": []}, {"shell": True}, {"executable": "otro.exe"}, {"env": {}}])
def test_wb_no_admite_campos_de_launcher_arbitrario(tmp_path, extra):
    payload = {"run_root": str(tmp_path), "request_sha256": "b" * 64, "expected_plugins": ["Skyrim.esm"], **extra}
    with pytest.raises(VfsProtocolError):
        _crear(tmp_path, payload)


def test_wb_no_entra_al_validador_de_argumentos_dyndolod():
    with pytest.raises(ValueError, match="tool_id"):
        _validate_session_launch(SimpleNamespace(job=SimpleNamespace(tool_id="wrye_bash", payload={})))
