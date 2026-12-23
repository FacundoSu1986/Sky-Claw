"""La frontera nativa rechaza DLLs incompatibles y rutas relativas ambiguas."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import kernel_launch as native


@pytest.fixture
def rig(tmp_path, monkeypatch):
    import ctypes
    import hashlib

    root = tmp_path / "lab"
    mo2 = root / "mo2"
    mo2.mkdir(parents=True)
    game = root / "game"
    game.mkdir()
    library = mo2 / "usvfs_x64.dll"
    library.write_bytes(b"provider")
    (mo2 / "ModOrganizer.exe").write_bytes(b"mo2")
    worker = root / "worker.exe"
    worker.write_bytes(b"worker")
    config = dict(
        provider_path=str(library),
        sandbox_root=str(root),
        game_path=str(game),
        provider_sha256=hashlib.sha256(b"provider").hexdigest(),
        mo2_sha256=hashlib.sha256(b"mo2").hexdigest(),
    )
    monkeypatch.setattr(native, "_LAB_PARENT", tmp_path, raising=False)
    monkeypatch.setattr(native.sys, "platform", "win32")
    monkeypatch.setenv("COMPUTERNAME", "MO2-AUDIT")
    monkeypatch.setattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, raising=False)

    def module_name(_module, buffer, _size):
        buffer.value = str(library)
        return len(buffer.value)

    kernel = SimpleNamespace(GetModuleHandleW=Mock(return_value=801), GetModuleFileNameW=Mock(side_effect=module_name))
    dll = SimpleNamespace()
    load = Mock(side_effect=lambda name, **_kw: kernel if name == "kernel32" else dll)
    monkeypatch.setattr(ctypes, "WinDLL", load, raising=False)
    return SimpleNamespace(
        root=root, mo2=mo2, game=game, worker=worker, config=config, kernel=kernel, dll=dll, load=load
    )


def test_export_ausente_se_normaliza_antes_de_iniciar_el_plugin(rig):
    with pytest.raises(native.NativeLaunchError, match="usvfsRunWithJobV1") as result:
        native.load_lab_launcher(rig.config, mo2_root=rig.mo2, game_directory=lambda: rig.game)
    assert isinstance(result.value.__cause__, AttributeError)


def test_modulo_ausente_falla_cerrado_sin_cargar_otra_dll(rig):
    rig.kernel.GetModuleHandleW.return_value = 0
    with pytest.raises(native.NativeLaunchError, match="cargado"):
        native.load_lab_launcher(rig.config, mo2_root=rig.mo2, game_directory=lambda: rig.game)
    rig.kernel.GetModuleFileNameW.assert_not_called()
    assert rig.load.call_count == 1


def test_drift_del_proveedor_observado_impide_el_callback(rig):
    rig.dll.usvfsRunWithJobV1 = Mock()
    launcher = native.load_lab_launcher(rig.config, mo2_root=rig.mo2, game_directory=lambda: rig.game)
    (rig.mo2 / "usvfs_x64.dll").write_bytes(b"otro")
    start = Mock(return_value=701)

    with pytest.raises(native.NativeLaunchError, match="drift"):
        launcher.launch(start, job_object=SimpleNamespace(handle_for_native_launch=801), executable=rig.worker)

    start.assert_not_called()
    rig.dll.usvfsRunWithJobV1.assert_not_called()


def test_init_no_exige_managed_game_antes_de_que_mo2_lo_seleccione(rig):
    rig.dll.usvfsRunWithJobV1 = Mock()
    game_directory = Mock(return_value=None)
    launcher = native.load_lab_launcher(rig.config, mo2_root=rig.mo2, game_directory=game_directory)
    game_directory.assert_not_called()
    start = Mock(return_value=701)
    with pytest.raises(native.NativeLaunchError, match="juego efectivo"):
        launcher.launch(start, job_object=SimpleNamespace(handle_for_native_launch=801), executable=rig.worker)
    start.assert_not_called()
    rig.dll.usvfsRunWithJobV1.assert_not_called()


def test_mo2_relativo_no_permite_worker_dentro_de_mods(rig, monkeypatch):

    def scope(_job, _exe, callback, _context, output, receipt):
        output._obj.value = callback(None)
        for key, value in dict(
            size=32,
            version=1,
            providerEntries=1,
            error=0,
            createError=0,
            closeError=0,
            terminalityUnknown=0,
            containedBeforeInjection=1,
        ).items():
            setattr(receipt._obj, key, value)
        return 0

    rig.dll.usvfsRunWithJobV1 = Mock(side_effect=scope)
    monkeypatch.chdir(rig.root)
    launcher = native.load_lab_launcher(rig.config, mo2_root=Path("mo2"), game_directory=lambda: rig.game)
    worker = rig.mo2 / "mods" / "worker.exe"
    worker.parent.mkdir()
    worker.write_bytes(b"fixture")
    start = Mock(return_value=701)
    with pytest.raises(native.NativeLaunchError, match="adjustForVirtualized"):
        launcher.launch(start, job_object=SimpleNamespace(handle_for_native_launch=801), executable=worker)
    start.assert_not_called()
    rig.dll.usvfsRunWithJobV1.assert_not_called()


def test_regular_confined_inspecciona_la_cadena_absoluta(tmp_path, monkeypatch):
    target = tmp_path / "file.exe"
    target.write_bytes(b"fixture")
    monkeypatch.chdir(tmp_path)
    original = Path.lstat
    inspected = []

    def inspect(path, *args, **kwargs):
        inspected.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", inspect)
    assert native._regular_confined(Path("file.exe"), tmp_path.resolve()) == target.resolve()
    assert inspected and all(path.is_absolute() for path in inspected)
    assert tmp_path in inspected
