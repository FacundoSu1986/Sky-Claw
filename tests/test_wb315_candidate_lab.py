"""El candidato integral admite sÃ³lo recetas cerradas dentro de la VM de pruebas."""

import hashlib
import json
import os
import pathlib
import time
import typing
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2.vfs_broker import VfsBrokerError, VfsExecutionBroker, vfs_instance_id


@pytest.fixture
def frozen_dll_api(monkeypatch, tmp_path):
    setter = Mock(return_value=True)
    monkeypatch.setattr(lab.sys, "frozen", True, raising=False)
    monkeypatch.setattr(lab.sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setattr(lab.sys, "platform", "win32")
    # En POSIX ctypes no exporta WinDLL. En Windows seguimos exigiendo que exista.
    monkeypatch.setattr(
        lab.ctypes, "WinDLL", lambda *a, **k: SimpleNamespace(SetDllDirectoryW=setter), raising=os.name == "nt"
    )
    return setter, str(tmp_path)


@pytest.mark.parametrize("creation_error", [False, True])
def test_busqueda_dll_se_restaura_tambien_si_falla_creacion(frozen_dll_api, creation_error):
    setter, original = frozen_dll_api
    try:
        with lab.external_dll_search():
            assert setter.call_args_list == [call(None)]
            if creation_error:
                raise ValueError("create failed")
    except ValueError:
        assert creation_error
    assert setter.call_args_list == [call(None), call(original)]


@pytest.mark.parametrize("outcomes", [[False], [True, False]])
def test_fallo_reset_o_restauracion_dll_aborta(frozen_dll_api, outcomes):
    setter, _ = frozen_dll_api
    setter.side_effect = outcomes
    with pytest.raises(OSError, match="SetDllDirectoryW"), lab.external_dll_search():
        pass


def test_entorno_mo2_inicia_worker_independiente_sin_mutar_el_controlador(tmp_path):
    parent = {"KEEP": "value", "TEMP": "parent-temp", "PYINSTALLER_RESET_ENVIRONMENT": "0"}
    env = lab.mo2_environment(parent, tmp_path)
    assert parent == {"KEEP": "value", "TEMP": "parent-temp", "PYINSTALLER_RESET_ENVIRONMENT": "0"}
    assert env == {
        "KEEP": "value",
        "USERPROFILE": str(tmp_path / "home"),
        "HOME": str(tmp_path / "home"),
        "APPDATA": str(tmp_path / "roaming"),
        "LOCALAPPDATA": str(tmp_path / "local"),
        "TEMP": str(tmp_path / "temp"),
        "TMP": str(tmp_path / "temp"),
        "PYINSTALLER_RESET_ENVIRONMENT": "1",
    }


@pytest.mark.parametrize("exited", [False, True])
def test_lanzador_propio_se_cierra_incluso_si_health_no_lanza_worker(exited):
    launcher = Mock()
    launcher.poll.return_value = 0 if exited else None
    lab.close_launcher(launcher)
    if exited:
        launcher.terminate.assert_not_called()
    else:
        launcher.terminate.assert_called_once_with()
    launcher.wait.assert_called_once_with(timeout=10)


def test_fallo_de_cierre_del_lanzador_no_se_oculta():
    launcher = Mock()
    launcher.poll.return_value = None
    launcher.wait.side_effect = TimeoutError("vivo")
    with pytest.raises(TimeoutError, match="vivo"):
        lab.close_launcher(launcher)


def test_no_lanzado_no_se_cierra():
    lab.close_launcher(None)


@pytest.mark.parametrize("changed", [False, True])
def test_restauracion_de_drift_no_pisa_otro_cambio_del_candidato(tmp_path, changed):
    executable = tmp_path / "sidecar.exe"
    original, injected = b"original", b"fault injected"
    executable.write_bytes(injected)
    injected_sha = lab.digest(executable)
    if changed:
        executable.write_bytes(b"actualizacion concurrente")
        with pytest.raises(ValueError, match="postimagen"):
            lab.restore_injected_drift(executable, original, injected_sha)
        assert executable.read_bytes() == b"actualizacion concurrente"
    else:
        lab.restore_injected_drift(executable, original, injected_sha)
        assert executable.read_bytes() == original


@pytest.mark.parametrize("name", ["last-result.json", "candidate-preflight.json"])
def test_metadata_hardlink_no_escribe_fuera_del_laboratorio(candidate, tmp_path, name):
    root, _ = candidate
    outside = tmp_path / "foreign.json"
    outside.write_bytes(b"sentinel")
    os.link(outside, root / name)
    with pytest.raises(ValueError, match="hardlink"):
        lab.write(root / name, {"success": True})
    assert outside.read_bytes() == b"sentinel"


@pytest.mark.parametrize("failure", ["close", "residual", "rollback", "launcher-health", "empty-close", "empty-relay"])
async def test_cleanup_incompleto_siempre_deja_cuarentena_durable(candidate, monkeypatch, failure):
    root, _ = candidate

    async def incomplete(root, scenario, case, run_id, broker, report):
        await broker.close()
        report.update(
            passed=False,
            launcher_closed=True,
            remaining_processes=[],
            snapshot_complete=True,
            terminal_state="confirmed",
            rollback_verified=True,
        )
        if failure == "close":
            report.update(close_error="AccessDenied cerrando MO2", launcher_closed=False)
        elif failure in {"empty-close", "empty-relay"}:
            report["close_error" if failure == "empty-close" else "relay_close_error"] = ""
        elif failure == "residual":
            report["remaining_processes"] = [{"pid": 123, "exe": None}]
        elif failure == "rollback":
            report["rollback_verified"] = False
        else:
            report.update(
                launcher_started=True, snapshot_complete=False, terminal_state="not_started", rollback_verified=False
            )

    monkeypatch.setattr(lab, "_execute_owned", incomplete)
    assert await lab.execute(root, "merge", "build") == 2
    last = lab.read(root / "last-result.json")
    report = lab.read(pathlib.Path(last["report"]))
    assert report["quarantine_reason"]
    assert report["instance_lock_exists"] is False
    second = VfsExecutionBroker(
        instance_id=vfs_instance_id(root / "instances" / last["run_id"] / "mo2"),
        state_dir=root / "state" / last["run_id"],
    )
    try:
        await second.start()
        assert second.quarantine_reason
    finally:
        await second.close()


async def test_wrapper_mantiene_owner_durante_recuperacion_y_lo_libera_al_final(candidate, monkeypatch):
    root, _ = candidate

    async def recovery(root, scenario, case, run_id, broker, report):
        await broker.close()
        broker.assert_instance_owned()
        second = VfsExecutionBroker(
            instance_id=vfs_instance_id(root / "instances" / run_id / "mo2"), state_dir=root / "state" / run_id
        )
        try:
            with pytest.raises(VfsBrokerError):
                await second.start()
        finally:
            await second.close()
        report.update(passed=True, launcher_closed=True, remaining_processes=[])

    monkeypatch.setattr(lab, "_execute_owned", recovery)
    assert await lab.execute(root, "merge", "build") == 0
    last = lab.read(root / "last-result.json")
    assert lab.read(pathlib.Path(last["report"]))["instance_lock_exists"] is False


async def test_fallo_de_recuperacion_persiste_cuarentena_antes_de_unlock(candidate, monkeypatch):
    root, _ = candidate

    async def fail(root, scenario, case, run_id, broker, report):
        await broker.close()
        raise OSError("restauraciÃ³n parcial")

    monkeypatch.setattr(lab, "_execute_owned", fail)
    assert await lab.execute(root, "merge", "build") == 2
    last = lab.read(root / "last-result.json")
    report = lab.read(pathlib.Path(last["report"]))
    assert "restauraciÃ³n parcial" in report["quarantine_reason"]
    assert report["instance_lock_exists"] is False
    assert list((root / "state" / last["run_id"]).glob("*.quarantine"))


@pytest.mark.parametrize(
    "cambios",
    [
        {"relay_close_error": "fallo de teardown del relay"},
        {"relay_close_error": ""},
        {"bridge_events_dropped": 1},
        {"bridge_events_dropped": False},
    ],
)
async def test_error_de_cierre_del_relay_veta_cuarentena_esperada_como_pass(candidate, monkeypatch, cambios):
    from sky_claw.local.mo2 import vfs_attestation
    from sky_claw.local.mo2.vfs_contracts import VfsJob

    root, _ = candidate
    monkeypatch.setattr(vfs_attestation, "build_attestation_challenge", lambda **kwargs: None)

    async def disconnected(root, scenario, case, run_id, broker, report):
        job = VfsJob.create(
            instance_id=broker._instance_id,
            profile="WB315RC",
            tool_id="health",
            payload={},
            expected_fingerprint="a" * 64,
            timeout_seconds=30,
            mutation_targets=(),
        )
        lab.write(root / "reports" / run_id / "job.json", job.to_dict())
        await broker.close()
        broker._quarantine_instance(run_id, "pÃ©rdida real del transporte")
        report.update(
            passed=False,
            rollback_forbidden=True,
            terminal_state="unknown",
            terminality_unknown=True,
            confirmed_terminal=False,
            remaining_processes=[],
            launcher_closed=True,
            disconnect_triggered=True,
            profile_ini_inputs_unchanged=True,
            candidate_unchanged=True,
            bridge_events_dropped=0,
        )
        report.update(cambios)

    monkeypatch.setattr(lab, "_execute_owned", disconnected)
    code = await lab.execute(root, "merge", "disconnect")
    last = lab.read(root / "last-result.json")
    report = lab.read(pathlib.Path(last["report"]))
    assert not report.get("recovery_error")
    assert report["quarantine_survives_restart"] is True
    assert report["expected_quarantine"] is True
    assert code == 2
    assert report["passed"] is False


@pytest.mark.parametrize(
    "case,typ",
    [("cancel", "VfsSessionProtocolError"), ("timeout", "VfsSessionProtocolError"), ("drift", "VfsJobTimeoutError")],
)
def test_rechazo_por_otra_causa_no_acredita_el_caso(case, typ):
    proof = {"rollback_verified": True, "error_type": typ, "error": "attestation rechazada"}
    assert not lab.expected_failure(case, proof)


@pytest.mark.parametrize("name", ["last-result.json", "candidate-preflight.json"])
def test_metadata_no_escribe_mediante_reparse(candidate, monkeypatch, name):
    root, _ = candidate
    target = root / name
    original = lab.regular

    def regular(p):
        if p == target:
            raise ValueError("reparse")
        return original(p)

    monkeypatch.setattr(lab, "regular", regular)
    with pytest.raises(ValueError, match="reparse"):
        lab.write(target, {"success": True})
    assert not target.exists()


@pytest.mark.parametrize("folder", ["reports", "state", "runs", "instances"])
def test_admision_rechaza_ancestros_de_destinos_mutantes(candidate, monkeypatch, folder):
    root, exe = candidate
    original = lab.regular

    def regular(path):
        if path == root / folder:
            raise ValueError("reparse")
        return original(path)

    monkeypatch.setattr(lab, "regular", regular)
    with pytest.raises(ValueError, match="reparse"):
        lab.admit(root, frozen=True, machine="MO2-AUDIT", executable=exe)


@pytest.mark.parametrize(
    "case,typ,extras",
    [
        ("cancel", "VfsJobCancelledError", {"cancel_requested": True}),
        ("timeout", "VfsJobTimeoutError", {"requested_timeout": 0.6, "root_exit_code": 1}),
        (
            "drift",
            "VfsSessionProtocolError",
            {"drift_applied": True, "error": "WB315 rechazado: drift de bundle/inventory"},
        ),
    ],
)
def test_caso_adversarial_exige_trigger_y_error_correspondientes(case, typ, extras):
    proof = {
        "terminal_state": "confirmed",
        "confirmed_terminal": True,
        "terminality_unknown": False,
        "rollback_forbidden": False,
        "native_terminal_event": True,
        "launcher_closed": True,
        "bridge_events_dropped": 0,
        "quarantine_reason": None,
        "remaining_processes": [],
        "rollback_verified": True,
        "error_type": typ,
        **extras,
    }
    assert lab.expected_failure(case, proof)
    proof["error_type"] = "OSError"
    assert not lab.expected_failure(case, proof)


def test_cli_rechaza_recetas_y_argumentos_abiertos():
    for args in (
        ["--root", "x", "--case", "shell"],
        ["--root", "x", "--scenario", "otro"],
        ["--root", "x", "--exe", "otro.exe"],
    ):
        with pytest.raises(SystemExit):
            lab.parse_args(args)


def test_no_se_admite_ejecucion_del_modulo_de_desarrollo(tmp_path):
    with pytest.raises(ValueError, match="congelado"):
        lab.admit(tmp_path, frozen=False, machine="MO2-AUDIT", executable=tmp_path / "candidate/mit/SkyClawApp.exe")
    assert not list(tmp_path.iterdir())


def test_host_no_autorizado_no_prepara_archivos(tmp_path):
    with pytest.raises(ValueError, match="VM"):
        lab.admit(tmp_path, frozen=True, machine="HOST", executable=tmp_path / "candidate/mit/SkyClawApp.exe")
    assert not list(tmp_path.iterdir())


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    root = tmp_path / "wb315-rc-test"
    root.mkdir()
    monkeypatch.setattr(lab, "EVIDENCE", tmp_path)
    package = root / "candidate"
    exe = package / "mit/SkyClawApp.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"candidato sintetico")
    manifest = {"schema": 1, "files": {"mit/SkyClawApp.exe": hashlib.sha256(exe.read_bytes()).hexdigest()}}
    (package / "manifest.json").write_text(json.dumps(manifest))
    (root / "admission.json").write_text(
        json.dumps({"schema": 1, "candidate_manifest_sha256": lab.digest(package / "manifest.json")})
    )
    return root, exe


def test_paquete_fijado_es_admitido(candidate):
    root, exe = candidate
    assert lab.admit(root, frozen=True, machine="MO2-AUDIT", executable=exe) == root


@pytest.mark.parametrize("alteracion", ["exe", "extra", "reparse", "admission", "ruta"])
def test_drift_o_salida_del_paquete_rechazan_antes_de_mutar(candidate, alteracion):
    root, exe = candidate
    if alteracion == "exe":
        exe.write_bytes(b"drift")
    elif alteracion == "extra":
        (exe.parent / "otro.exe").write_bytes(b"extra")
    elif alteracion == "reparse":
        # La admisiÃ³n recorre ancestros, no sÃ³lo el archivo final.
        original = lab.regular
        lab.regular = Mock(side_effect=ValueError("reparse"))
    elif alteracion == "admission":
        (root / "admission.json").write_text('{"schema":true}')
    else:
        exe = root / "otro/SkyClawApp.exe"
    try:
        with pytest.raises((ValueError, OSError)):
            lab.admit(root, frozen=True, machine="MO2-AUDIT", executable=exe)
    finally:
        if alteracion == "reparse":
            lab.regular = original


def test_flag_laboratorio_se_despacha_antes_del_contexto_productivo():
    source = (pathlib.Path(__file__).parents[1] / "sky_claw/__main__.py").read_text(encoding="utf-8")
    assert source.index('sys.argv[1] == "--wb315-lab"') < source.index("from sky_claw.app_context import AppContext")


@pytest.mark.parametrize(
    "campo,valor",
    [
        ("terminal_state", "unknown"),
        ("terminal_state", "pending"),
        ("terminality_unknown", True),
        ("confirmed_terminal", False),
        ("rollback_forbidden", True),
        ("native_terminal_event", False),
        ("launcher_closed", False),
        ("bridge_events_dropped", False),
        ("bridge_events_dropped", 1),
        ("bridge_events_dropped", None),
        ("close_error", ""),
        ("relay_close_error", ""),
        ("quarantine_reason", "incierto"),
        ("remaining_processes", [123]),
    ],
)
def test_ningun_consumidor_restaura_por_evento_tardio_o_estado_ambiguo(campo, valor):
    proof = {
        "terminal_state": "confirmed",
        "confirmed_terminal": True,
        "terminality_unknown": False,
        "rollback_forbidden": False,
        "native_terminal_event": True,
        "launcher_closed": True,
        "bridge_events_dropped": 0,
        "quarantine_reason": None,
        "remaining_processes": [],
    }
    assert lab.can_restore(proof)
    proof[campo] = valor
    assert not lab.can_restore(proof)


@pytest.mark.parametrize("activo", [False, True])
def test_plugin_inactivo_listado_no_se_confunde_con_activacion(tmp_path, activo):
    plugins = tmp_path / "plugins.txt"
    plugins.write_text(("*" if activo else "") + lab.PATCH + "\n", encoding="utf-8")
    data = tmp_path / "game/Data"
    data.mkdir(parents=True)
    assert lab.patch_not_activated(plugins, data) is not activo


@pytest.mark.parametrize(
    "pid,exe,expected",
    [
        (10, "SkyClawApp.exe", False),
        (11, "SkyClawApp.exe", False),
        (12, "SkyClawApp.exe", True),
        (13, "SkyClawWB315LL.exe", True),
        (14, "otro.exe", False),
    ],
)
def test_censo_de_imagenes_no_oculta_workers_del_mismo_exe(tmp_path, pid, exe, expected):
    app = tmp_path / "SkyClawApp.exe"
    sidecar = tmp_path / "SkyClawWB315LL.exe"
    assert (
        lab.image_is_residual(pid, tmp_path / exe, current=10, bootloader=11, application=app, sidecar=sidecar)
        is expected
    )


@pytest.mark.parametrize("contenido", ['["escenario"]', "3", '"texto"', "null"])
def test_read_rechaza_documentos_que_no_son_objetos(tmp_path, contenido):
    ruta = tmp_path / "documento.json"
    ruta.write_text(contenido, encoding="utf-8")
    with pytest.raises(ValueError, match="no es un objeto"):
        lab.read(ruta)


def test_read_conserva_el_objeto_y_rechaza_claves_duplicadas(tmp_path):
    ruta = tmp_path / "documento.json"
    ruta.write_text('{"schema": 1, "escenario": "merge"}', encoding="utf-8")
    assert lab.read(ruta) == {"schema": 1, "escenario": "merge"}
    ruta.write_text('{"schema": 1, "schema": 2}', encoding="utf-8")
    with pytest.raises(ValueError, match="clave duplicada"):
        lab.read(ruta)


@pytest.mark.parametrize(
    "matriz",
    [
        {},
        {"scenarios": "merge"},
        {"scenarios": ["merge", 1]},
        {"scenarios": [{"scenario": "merge"}, None]},
    ],
)
def test_matriz_de_escenarios_rechaza_entradas_sin_forma_de_objeto(matriz):
    with pytest.raises(ValueError, match="matriz no declara|sin forma de objeto"):
        lab._scenario_recipes(matriz)


def test_matriz_de_escenarios_devuelve_solo_objetos():
    recetas = lab._scenario_recipes({"scenarios": [{"scenario": "merge"}, {"scenario": "relev"}]})
    assert recetas == [{"scenario": "merge"}, {"scenario": "relev"}]


def test_prepare_falla_cerrado_ante_matriz_alterada(tmp_path):
    fixtures = tmp_path / "candidate/fixtures/wb315_ll"
    fixtures.mkdir(parents=True)
    (fixtures / "matrix.json").write_text('{"schema": 1, "scenarios": [1]}', encoding="utf-8")
    with pytest.raises(ValueError, match="matriz"):
        lab.prepare(tmp_path, "merge", tmp_path / "runs/run", tmp_path / "instances/run/mo2")


def test_contrato_de_owner_check_exige_coroutine():
    from collections.abc import Callable, Coroutine

    pistas = typing.get_type_hints(lab.execute)
    assert pistas["owner_check"] == Callable[[], Coroutine[typing.Any, typing.Any, None]] | None


ENGINE_HEADER = (
    "from __future__ import annotations\n"
    "\n"
    "import re\n"
    "import time\n"
    "from typing import Self\n"
    "\n"
    "\n"
    "class PatchFile:\n"
    "    def scanLoadMods(self,progress):\n"
    "        pass\n"
    "\n"
    "    def buildPatch(self,log,progress):\n"
    "        pass\n"
    "\n"
    "    def set_attributes(self, *, was_split=False, split_part=0):\n"
    "        pass\n"
)


BASS_HEADER = (
    '"""Datos compartidos del motor."""\n'
    "import copy\n"
    "from typing import TYPE_CHECKING, NewType\n"
    "\n"
    "if TYPE_CHECKING:\n"
    "    from .bolt import Path\n"
    "else:\n"
    "    Path = NewType('Path', str)\n"
    "\n"
    "active_locale = None\n"
)

# Fuente real de Wrye Bash 315 en el sandbox del laboratorio (sólo existe en el equipo de la campaña).
FUENTE_WB_MOPY = pathlib.Path(
    r"C:\SkyClaw_Spike_Sandbox\spike-headless-wb\wrye-bash\.worktrees\wb315-usvfs-native\Mopy"
)


def _mopy_con_motor(tmp_path):
    mopy = tmp_path / "Mopy"
    path = mopy / "bash/patcher/patch_files.py"
    path.parent.mkdir(parents=True)
    path.write_text(ENGINE_HEADER, encoding="utf-8")
    (mopy / "bash/bass.py").write_text(BASS_HEADER, encoding="utf-8")
    (mopy / "bash/patcher/mergers.py").write_text("MERGERS", encoding="utf-8")
    return mopy, path


def test_instrumentacion_marca_fases_y_no_toca_mergers(tmp_path):
    mopy, path = _mopy_con_motor(tmp_path)
    lab.instrument_engine(mopy)
    texto = path.read_text(encoding="utf-8")
    arranque = (mopy / "bash/bass.py").read_text(encoding="utf-8")
    assert "_skyclaw_lab_phase('scan_start')" in texto
    assert "_skyclaw_lab_phase('build_start')" in texto
    assert "_skyclaw_lab_phase('build_done')" in texto
    assert "_skyclaw_lab_phase('engine_boot')" in arranque
    assert "SKYCLAW_LAB_PHASE_FILE" in texto
    assert "SKYCLAW_LAB_PHASE_FILE" in arranque
    assert (mopy / "bash/patcher/mergers.py").read_text(encoding="utf-8") == "MERGERS"
    compile(texto, "patch_files.py", "exec")
    compile(arranque, "bass.py", "exec")


def test_instrumentacion_es_idempotente_y_no_duplica_marcadores(tmp_path):
    mopy, path = _mopy_con_motor(tmp_path)
    lab.instrument_engine(mopy)
    primero = {rel: (mopy / rel).read_bytes() for rel in lab.INSTRUMENTED_FILES}
    lab.instrument_engine(mopy)
    assert {rel: (mopy / rel).read_bytes() for rel in lab.INSTRUMENTED_FILES} == primero
    texto = path.read_text(encoding="utf-8")
    assert texto.count(lab.PHASE_MARKER) == 1
    assert texto.count("_skyclaw_lab_phase('build_start')") == 1
    assert texto.count("def _skyclaw_lab_phase(_skyclaw_name):") == 1
    arranque = (mopy / "bash/bass.py").read_text(encoding="utf-8")
    assert arranque.count(lab.PHASE_MARKER) == 1
    assert arranque.count("_skyclaw_lab_phase('engine_boot')") == 1


def test_instrumentacion_es_atomica_si_el_ancla_del_segundo_archivo_falla(tmp_path):
    # Un motor a medio instrumentar dejaría la variante en un estado que ni el pin ni el clasificador entienden.
    mopy, path = _mopy_con_motor(tmp_path)
    (mopy / "bash/bass.py").write_text("import copy\n", encoding="utf-8")
    antes = path.read_bytes()
    with pytest.raises(ValueError, match="bass"):
        lab.instrument_engine(mopy)
    assert path.read_bytes() == antes
    assert (mopy / "bash/bass.py").read_text(encoding="utf-8") == "import copy\n"


def test_archivos_instrumentados_estan_congelados_y_cada_fase_tiene_exactamente_un_marcador(tmp_path):
    assert lab.INSTRUMENTED_FILES == ("bash/bass.py", "bash/patcher/patch_files.py")
    assert tuple(lab.PHASE_ORDER) == ("engine_boot", "scan_start", "build_start", "build_done")
    mopy, _ = _mopy_con_motor(tmp_path)
    lab.instrument_engine(mopy)
    todo = "".join((mopy / rel).read_text(encoding="utf-8") for rel in lab.INSTRUMENTED_FILES)
    for fase in lab.PHASE_ORDER:
        assert todo.count(f"_skyclaw_lab_phase({fase!r})") == 1, fase


# En una corrida aislada se proporcionan los dos archivos del paquete GPL de
# referencia. Declarar ese origen obliga a probarlo, incluso si falta un archivo.
_HUELLAS_MOPY_315 = {
    "bash/bass.py": "2dd5879d63816d1f3e51321dce7ee7964c449953afc4f1d7e6e525d2a577b19e",
    "bash/patcher/patch_files.py": "b23702e9ddfba742177b99bb549b9d162bef61f0f50fc7c3d414171351ed726b",
}


def _fuente_para_instrumentar(rel: str) -> bytes:
    origen = os.environ.get("WB315_TEST_MOPY")
    if origen is None:
        return (FUENTE_WB_MOPY / rel).read_bytes()
    raiz = pathlib.Path(origen)
    if not raiz.is_absolute():
        raise ValueError("WB315_TEST_MOPY requiere una ruta absoluta")
    contenido = (raiz / rel).read_bytes()
    if hashlib.sha256(contenido).hexdigest() != _HUELLAS_MOPY_315[rel]:
        raise ValueError("fuente WB315 distinta del paquete de referencia")
    return contenido


def test_fuente_explicita_ausente_o_distinta_no_salta_la_prueba(tmp_path, monkeypatch):
    rel = "bash/bass.py"
    monkeypatch.setenv("WB315_TEST_MOPY", "Mopy")
    with pytest.raises(ValueError, match="ruta absoluta"):
        _fuente_para_instrumentar(rel)
    monkeypatch.setenv("WB315_TEST_MOPY", str(tmp_path))
    with pytest.raises(FileNotFoundError):
        _fuente_para_instrumentar(rel)
    destino = tmp_path / rel
    destino.parent.mkdir()
    destino.write_bytes(b"contenido ajeno")
    with pytest.raises(ValueError, match="distinta del paquete"):
        _fuente_para_instrumentar(rel)


@pytest.mark.skipif(
    "WB315_TEST_MOPY" not in os.environ and not (FUENTE_WB_MOPY / "bash/bass.py").is_file(),
    reason="fuente de Wrye Bash 315 ausente",
)
def test_instrumentacion_funciona_sobre_la_fuente_real_de_wrye_bash(tmp_path, monkeypatch):
    # Las anclas de los tests sintéticos podrían divergir del texto upstream: se prueban contra el real.
    mopy = tmp_path / "Mopy"
    for rel in lab.INSTRUMENTED_FILES:
        destino = mopy / rel
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_bytes(_fuente_para_instrumentar(rel))
    lab.instrument_engine(mopy)
    textos = {rel: (mopy / rel).read_text(encoding="utf-8") for rel in lab.INSTRUMENTED_FILES}
    for rel, texto in textos.items():
        compile(texto, rel, "exec")
    destino = tmp_path / "engine-phase.log"
    monkeypatch.setenv("SKYCLAW_LAB_PHASE_FILE", str(destino))
    monkeypatch.setenv("SKYCLAW_LAB_PHASE_TOKEN", "tok-real")
    # bass real instrumentado: importarlo emite engine_boot (es el primer módulo de WB que importa build()).
    exec(compile(textos["bash/bass.py"], "bass.py", "exec"), {"__name__": "bash.bass"})  # noqa: S102
    eventos, ilegible = lab.read_phase_log(destino)
    assert ilegible is False
    assert [item["phase"] for item in eventos] == ["engine_boot"]
    assert eventos[0]["token"] == "tok-real"


def test_instrumentacion_rechaza_marcadores_preexistentes_desconocidos(tmp_path):
    mopy, path = _mopy_con_motor(tmp_path)
    texto = path.read_text(encoding="utf-8").replace(
        "    def buildPatch(self,log,progress):\n",
        "    def buildPatch(self,log,progress):\n        _skyclaw_lab_phase('otra')\n",
    )
    path.write_text(lab.PHASE_MARKER + "\n" + texto, encoding="utf-8")
    with pytest.raises(ValueError, match="preexistente desconocida"):
        lab.instrument_engine(mopy)


def test_variante_actualiza_manifiesto_y_registra_ambos_hashes(tmp_path, monkeypatch):
    monkeypatch.setattr(lab, "EVIDENCE", tmp_path)
    monkeypatch.setattr(lab, "admit", lambda root, **kwargs: root)
    root = tmp_path / "wb315-rc-lab"
    bundle = root / "candidate/gpl/SkyClawWB315LL/sources/Mopy"
    (bundle / "bash/patcher/patchers").mkdir(parents=True)
    (bundle / "bash/patcher/patch_files.py").write_text(ENGINE_HEADER, encoding="utf-8")
    (bundle / "bash/bass.py").write_text(BASS_HEADER, encoding="utf-8")
    (bundle / "bash/patcher/patchers/mergers.py").write_text("MERGERS", encoding="utf-8")
    (root / "candidate/manifest.json").write_text('{"schema": 1, "files": {}}', encoding="utf-8")
    (root / "admission.json").write_text('{"schema": 1, "candidate_manifest_sha256": "x"}', encoding="utf-8")
    antes = {rel: lab.digest(bundle / rel) for rel in lab.INSTRUMENTED_FILES}
    value = lab.make_lab_variant(root, frozen=True, machine="MO2-AUDIT", executable=pathlib.Path("x"))
    prefijo = "gpl/SkyClawWB315LL/sources/Mopy/"
    assert set(value["instrumented_files"]) == {prefijo + rel for rel in lab.INSTRUMENTED_FILES}
    manifest = lab.read(root / "candidate/manifest.json")
    for rel in lab.INSTRUMENTED_FILES:
        entrada = value["instrumented_files"][prefijo + rel]
        assert entrada["original_sha256"] == antes[rel]
        assert entrada["instrumented_sha256"] == lab.digest(bundle / rel)
        assert entrada["instrumented_sha256"] != antes[rel]
        assert manifest["files"][prefijo + rel] == entrada["instrumented_sha256"]
    admission = lab.read(root / "admission.json")
    assert admission["candidate_manifest_sha256"] == value["candidate_manifest_sha256"]
    with pytest.raises(ValueError, match="ya existe"):
        lab.make_lab_variant(root, frozen=True, machine="MO2-AUDIT", executable=pathlib.Path("x"))


def test_instrumentacion_rechaza_cabecera_distinta(tmp_path):
    mopy = tmp_path / "Mopy"
    path = mopy / "bash/patcher/patch_files.py"
    path.parent.mkdir(parents=True)
    path.write_text("import time\n", encoding="utf-8")
    with pytest.raises(ValueError, match="cabecera"):
        lab.instrument_engine(mopy)


async def test_watch_phases_registra_solo_cambios(tmp_path):
    import asyncio

    ruta = tmp_path / "engine-phase.log"
    trace = []
    stop = asyncio.Event()
    tarea = asyncio.create_task(lab._watch_phases(ruta, stop, trace, "tok-1"))
    for fase in ["scan_start", "scan_start", "build_start", "build_done"]:
        with ruta.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"phase": fase, "ts": 1.0, "token": "tok-1"}) + "\n")
        await asyncio.sleep(0.08)
    stop.set()
    await tarea
    assert [item["phase"] for item in trace] == ["scan_start", "build_start", "build_done"]


async def test_watch_phases_no_pierde_rafaga_de_escrituras(tmp_path):
    import asyncio

    ruta = tmp_path / "engine-phase.log"
    trace = []
    stop = asyncio.Event()
    tarea = asyncio.create_task(lab._watch_phases(ruta, stop, trace, "tok-1"))
    await asyncio.sleep(0.02)
    with ruta.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"phase": "scan_start", "ts": 1.0, "token": "tok-1"}) + "\n")
        fh.write(json.dumps({"phase": "build_start", "ts": 1.1, "token": "tok-1"}) + "\n")
        fh.write(json.dumps({"phase": "build_done", "ts": 1.2, "token": "tok-1"}) + "\n")
    await asyncio.sleep(0.15)
    stop.set()
    await tarea
    assert [item["phase"] for item in trace] == ["scan_start", "build_start", "build_done"]


async def test_watch_phases_descarta_token_ajeno(tmp_path):
    import asyncio

    ruta = tmp_path / "engine-phase.json"
    trace = []
    stop = asyncio.Event()
    tarea = asyncio.create_task(lab._watch_phases(ruta, stop, trace, "tok-1"))
    ruta.write_text(json.dumps({"phase": "build_start", "ts": 1.0, "token": "ajeno"}), encoding="utf-8")
    await asyncio.sleep(0.12)
    stop.set()
    await tarea
    assert trace == []


def test_secuencia_de_fases_rechaza_inversiones_y_duplicados():
    completa = [{"phase": fase} for fase in ("engine_boot", "scan_start", "build_start", "build_done")]
    assert lab._phase_sequence_ok(completa)
    assert not lab._phase_sequence_ok(completa[::-1])
    assert not lab._phase_sequence_ok([{"phase": "engine_boot"}, {"phase": "engine_boot"}])
    assert not lab._phase_sequence_ok([{"phase": "engine_boot"}])
    assert lab._phase_sequence_ok([{"phase": "scan_start"}, {"phase": "build_start"}, {"phase": "build_done"}])
    assert lab._phase_sequence_ok([{"phase": "build_start"}, {"phase": "build_done"}])
    assert not lab._phase_sequence_ok([{"phase": "build_done"}, {"phase": "build_start"}])
    assert not lab._phase_sequence_ok([{"phase": "build_start"}, {"phase": "build_start"}])
    assert not lab._phase_sequence_ok([{"phase": "scan_start"}])


def _arbol_run(tmp_path):
    from sky_claw.local.mo2 import wb315_transaction as transaction

    run = tmp_path / "run"
    (run / "temp").mkdir(parents=True)
    (run / "Mopy").mkdir()
    (run / "game/Data").mkdir(parents=True)
    (run / "adapter/ll315").mkdir(parents=True)
    for rel, body in {
        "manifest.json": "{}",
        "bridge-request.json": "{}",
        "Mopy/bash.py": "MOPY",
        "game/Data/Skyrim.esm": "ESM",
        "adapter/ll315/build.py": "ADAPTER",
        "temp/scratch.txt": "SCRATCH",
    }.items():
        path = run / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return transaction, run


def test_run_inputs_unchanged_permite_marcador_en_temp(tmp_path):
    transaction, run = _arbol_run(tmp_path)
    before = transaction.inventory(run)
    (run / "temp/engine-phase.log").write_text('{"phase": "scan_start"}\n', encoding="utf-8")
    assert transaction.run_inputs_unchanged(before, transaction.inventory(run))


def test_run_inputs_unchanged_rechaza_marcador_en_raiz(tmp_path):
    transaction, run = _arbol_run(tmp_path)
    before = transaction.inventory(run)
    (run / "engine-phase.log").write_text('{"phase": "scan_start"}\n', encoding="utf-8")
    assert not transaction.run_inputs_unchanged(before, transaction.inventory(run))


def test_run_inputs_unchanged_rechaza_cambio_de_mopy(tmp_path):
    transaction, run = _arbol_run(tmp_path)
    before = transaction.inventory(run)
    (run / "Mopy/bash.py").write_text("CAMBIADO", encoding="utf-8")
    assert not transaction.run_inputs_unchanged(before, transaction.inventory(run))


def _prueba_fase(caso, **extra):
    """Prueba mínima de un caso con fase; el veredicto lo fija el clasificador, no un dict a mano."""
    proof = {
        "terminal_state": "confirmed",
        "confirmed_terminal": True,
        "terminality_unknown": False,
        "rollback_forbidden": False,
        "native_terminal_event": True,
        "launcher_closed": True,
        "bridge_events_dropped": 0,
        "quarantine_reason": None,
        "remaining_processes": [],
        "rollback_verified": True,
        "phase_marker_precondition": "absent",
        "phase_verdict": "ATTESTED_SCAN",
    }
    if caso == "timeout-active":
        proof.update(error_type="VfsJobTimeoutError", requested_timeout=12.0, deadline_requested=12.0, root_exit_code=1)
    elif caso == "cancel-active":
        proof.update(error_type="VfsJobCancelledError", cancel_requested=True)
    proof.update(extra)
    return proof


@pytest.mark.parametrize("caso", lab.PHASE_CASES)
def test_casos_con_fase_exigen_un_veredicto_atestiguado(caso):
    assert lab.expected_failure(caso, _prueba_fase(caso))
    assert lab.expected_failure(caso, _prueba_fase(caso, phase_verdict="ATTESTED_BUILD"))
    assert lab.expected_failure(caso, _prueba_fase(caso, phase_verdict="ATTESTED_BOOT"))
    for campo, valor in (
        ("phase_verdict", "INCONCLUSIVE"),
        ("phase_verdict", "NOT_APPLICABLE"),
        ("phase_verdict", None),
        ("phase_marker_precondition", "present"),
        ("rollback_verified", False),
        ("terminal_state", "unknown"),
    ):
        assert not lab.expected_failure(caso, _prueba_fase(caso, **{campo: valor}))


def test_timeout_active_conserva_sus_condiciones_propias():
    assert not lab.expected_failure("timeout-active", _prueba_fase("timeout-active", error_type="VfsJobCancelledError"))
    assert not lab.expected_failure("timeout-active", _prueba_fase("timeout-active", requested_timeout=13.0))
    assert not lab.expected_failure("timeout-active", _prueba_fase("timeout-active", root_exit_code=0))


@pytest.mark.parametrize("caso", ["timeout", "timeout-active"])
def test_exit_dos_exige_confirmacion_cooperativa_del_mismo_job_y_conserva_fences(caso):
    launch = {"type": "launch_ack", "job_id": "propio", "job_object": "job-propio"}
    evento = {
        "event": "worker_exit",
        "job_id": "propio",
        "job_object": "job-propio",
        "wait_ok": True,
        "job_empty": True,
        "job_empty_without_termination": True,
        "exit_code": 2,
        "cooperative_cancel_confirmed": True,
    }
    prueba = _prueba_fase(
        "timeout-active",
        root_exit_code=2,
        run_id="propio",
        bridge_events=[launch, evento],
        run_inputs_unchanged=True,
        profile_ini_inputs_unchanged=True,
    )
    if caso == "timeout":
        prueba["requested_timeout"] = 0.6
    assert lab.expected_failure(caso, prueba)
    assert not lab.expected_failure(caso, {**prueba, "bridge_events": []})
    assert not lab.expected_failure(caso, {**prueba, "bridge_events": None})
    for key, value in (
        ("job_id", "ajeno"),
        ("job_object", "job-ajeno"),
        ("cooperative_cancel_confirmed", False),
        ("job_empty", False),
        ("job_empty_without_termination", False),
        ("wait_ok", False),
        ("exit_code", 1),
    ):
        assert not lab.expected_failure(caso, {**prueba, "bridge_events": [launch, {**evento, key: value}]})
    for key, value in (
        ("rollback_verified", False),
        ("run_inputs_unchanged", False),
        ("profile_ini_inputs_unchanged", False),
        ("remaining_processes", ["residual"]),
    ):
        assert not lab.expected_failure(caso, {**prueba, key: value})


def test_despacho_congelado_del_lab_traduce_el_rechazo_de_variante(tmp_path, monkeypatch, capsys):
    import runpy
    import sys

    def rechazar(*_args, **_kwargs):
        raise lab.CandidateVariantMismatchError("variante de laboratorio no admitida como release normal")

    monkeypatch.setattr(lab, "admit", rechazar)
    monkeypatch.setattr(sys, "argv", ["SkyClawApp.exe", "--wb315-lab", "--root", str(tmp_path), "--case", "preflight"])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path("sky_claw/__main__.py", run_name="__main__")
    assert exit_info.value.code == 2
    assert "variante de laboratorio no admitida" in capsys.readouterr().err


def test_cancel_active_conserva_sus_condiciones_propias():
    assert not lab.expected_failure("cancel-active", _prueba_fase("cancel-active", error_type="VfsJobTimeoutError"))
    assert not lab.expected_failure("cancel-active", _prueba_fase("cancel-active", cancel_requested=False))


# --- Criterio de fase: monotonía + lectura final con el Job vacío -------------------------------


def _ev(phase, ts, token="tok", **extra):
    return {"phase": phase, "ts": ts, "token": token, **extra}


def _clasificar(eventos, *, piso=100.5, terminal=True, ilegible=False, token="tok", observado=None, **extra):
    return lab.classify_phase_at_deadline(
        eventos,
        token=token,
        floor_wall=piso,
        terminal_confirmed=terminal,
        unreadable=ilegible,
        observed_phase=observado,
        **extra,
    )


def _arranque(ts=99.0, **extra):
    return _ev("engine_boot", ts, **extra)


def test_clasificador_atestigua_arranque_si_el_sidecar_ya_estaba_vivo_y_no_llego_al_scan():
    # H3: ≈96 % de la vida del sidecar es arranque/imports, antes de scan_start; es la ventana larga.
    veredicto = _clasificar([_arranque(100.0)])
    assert veredicto["verdict"] == "ATTESTED_BOOT"
    assert veredicto["phase"] == "engine_boot"


def test_clasificador_atestigua_scan_con_el_prefijo_completo_y_sin_build():
    veredicto = _clasificar([_arranque(), _ev("scan_start", 100.0)])
    assert veredicto["verdict"] == "ATTESTED_SCAN"
    assert veredicto["phase"] == "scan_start"


def test_clasificador_atestigua_build_con_el_prefijo_completo_y_sin_build_done():
    veredicto = _clasificar([_arranque(), _ev("scan_start", 100.0), _ev("build_start", 101.0)], piso=102.0)
    assert veredicto["verdict"] == "ATTESTED_BUILD"
    assert veredicto["phase"] == "build_start"


def test_clasificador_acepta_empate_de_tick_porque_el_orden_es_el_del_archivo():
    # time.time() de Windows resuelve 15,6 ms: fases consecutivas pueden compartir ts.
    eventos = [_arranque(100.0), _ev("scan_start", 100.0), _ev("build_start", 100.0)]
    assert _clasificar(eventos, piso=101.0)["verdict"] == "ATTESTED_BUILD"


def test_clasificador_ignora_eventos_de_token_ajeno_pero_no_los_toma_como_propios():
    mezcla = [_ev("build_done", 100.9, token="ajeno"), _arranque()]
    assert _clasificar(mezcla)["verdict"] == "ATTESTED_BOOT"


def test_clasificador_el_margen_es_inclusivo_en_el_borde():
    assert _clasificar([_arranque(100.0)], piso=100.25, margin=0.25)["verdict"] == "ATTESTED_BOOT"
    assert _clasificar([_arranque(100.0)], piso=100.24, margin=0.25)["verdict"] == "INCONCLUSIVE"


# --- Piso causal (cancel-active): el cancel se dispara DESPUÉS de leer el evento, no por reloj ---------
# Corrida nativa 20/11 (VM RC6-Audit): engine_boot ts=1795196067.1742408 y piso del cancel=1795196067.2210157
# (46,8 ms después: sondeo de 50 ms + espera de 20 ms). El clasificador exigía 50 ms de margen y dio INCONCLUSIVE
# aunque el motor estaba vivo en su arranque, la terminalidad era confirmada y el Job quedó vacío.


def test_clasificador_piso_causal_atestigua_el_arranque_con_la_latencia_real_de_la_corrida_nativa():
    veredicto = _clasificar([_arranque(1795196067.1742408)], piso=1795196067.2210157, observado="engine_boot")
    assert veredicto["verdict"] == "ATTESTED_BOOT"
    assert veredicto["phase"] == "engine_boot"


@pytest.mark.parametrize("latencia", [0.0, 0.001, 0.0467749, 0.0499, 0.05, 0.07, 0.5, 5.0])
def test_clasificador_piso_causal_no_depende_de_la_latencia_de_deteccion(latencia):
    # La causalidad (leído en el log -> recién entonces se toma el piso) ya ordena los eventos: la latencia del
    # sondeo no puede decidir el veredicto.
    veredicto = _clasificar([_arranque(100.0)], piso=100.0 + latencia, observado="engine_boot")
    assert veredicto["verdict"] == "ATTESTED_BOOT", veredicto


def test_clasificador_sin_piso_causal_sigue_exigiendo_el_margen_para_un_vencimiento_por_reloj():
    # timeout-active: el piso NO sale de observar el evento; el margen sigue siendo la única defensa.
    assert _clasificar([_arranque(1795196067.1742408)], piso=1795196067.2210157)["verdict"] == "INCONCLUSIVE"


def test_clasificador_piso_causal_rechaza_un_evento_posterior_al_piso():
    # Reloj de pared que retrocede entre el sidecar y el laboratorio: la causalidad no se puede sostener.
    assert _clasificar([_arranque(100.1)], piso=100.0, observado="engine_boot")["verdict"] == "INCONCLUSIVE"


def test_clasificador_piso_causal_solo_exime_a_la_fase_observada():
    # El cancel se disparó al ver engine_boot; scan_start NO fue observado: sigue necesitando el margen.
    cerca = [_arranque(99.0), _ev("scan_start", 100.0)]
    assert _clasificar(cerca, piso=100.02, observado="engine_boot")["verdict"] == "INCONCLUSIVE"
    lejos = _clasificar(cerca, piso=100.5, observado="engine_boot")
    assert lejos["verdict"] == "ATTESTED_SCAN"


@pytest.mark.parametrize("observado", [None, "", "otra", "build_done", 7, True, ["engine_boot"]])
def test_clasificador_piso_causal_ignora_valores_que_no_son_una_fase_atestiguable(observado):
    assert _clasificar([_arranque(100.0)], piso=100.01, observado=observado)["verdict"] == "INCONCLUSIVE"


CASOS_INCONCLUSOS = {
    "sin_eventos": dict(eventos=[]),
    "solo_token_ajeno": dict(eventos=[_arranque(token="ajeno")]),
    # Un build_done en el log: el motor ya pasó buildPatch antes del kill; no se sabe en qué fase vencía.
    "build_done_presente": dict(
        eventos=[_arranque(), _ev("scan_start", 100.0), _ev("build_start", 101.0), _ev("build_done", 101.2)], piso=200.0
    ),
    "arranque_empezo_dentro_del_margen_del_piso": dict(eventos=[_arranque(100.49)], piso=100.5),
    # El caso que el criterio anterior atribuía mal: al vencer estaba en el arranque y el kill lo encontró en scan.
    "scan_empezo_despues_del_piso": dict(eventos=[_arranque(99.0), _ev("scan_start", 103.0)], piso=102.0),
    "build_empezo_despues_del_piso": dict(
        eventos=[_arranque(), _ev("scan_start", 100.0), _ev("build_start", 103.0)], piso=102.0
    ),
    # Prefijo incompleto: una fase vigente sin las anteriores no es un motor que arrancó como se espera.
    "falta_engine_boot": dict(eventos=[_ev("scan_start", 100.0)], piso=102.0),
    "falta_scan_start": dict(eventos=[_arranque(), _ev("build_start", 101.0)], piso=102.0),
    "fases_invertidas": dict(eventos=[_ev("build_start", 101.0), _ev("scan_start", 100.0)], piso=200.0),
    "fase_duplicada": dict(eventos=[_arranque(), _arranque(100.1)], piso=200.0),
    "fase_desconocida": dict(eventos=[_ev("otra", 100.0)], piso=200.0),
    "terminalidad_no_confirmada": dict(eventos=[_arranque()], terminal=False),
    "linea_ilegible": dict(eventos=[_arranque()], ilegible=True),
    "ts_ausente": dict(eventos=[{"phase": "engine_boot", "token": "tok"}]),
    "ts_texto": dict(eventos=[_arranque("100.0")]),
    "ts_booleano": dict(eventos=[_arranque(True)]),
    "ts_nan": dict(eventos=[_arranque(float("nan"))]),
    "ts_infinito": dict(eventos=[_arranque(float("inf"))]),
    "ts_retrocede_mas_que_el_margen": dict(eventos=[_arranque(101.0), _ev("scan_start", 100.0)], piso=200.0),
    "sin_piso": dict(eventos=[_arranque()], piso=None),
    "piso_no_finito": dict(eventos=[_arranque()], piso=float("nan")),
}


@pytest.mark.parametrize("nombre", sorted(CASOS_INCONCLUSOS))
def test_clasificador_es_inconcluso_ante_cualquier_duda(nombre):
    caso = dict(CASOS_INCONCLUSOS[nombre])
    veredicto = _clasificar(caso.pop("eventos"), **caso)
    assert veredicto["verdict"] == "INCONCLUSIVE", veredicto
    assert veredicto["reason"]
    assert veredicto["phase"] is None


def test_lectura_final_sin_archivo_no_inventa_eventos(tmp_path):
    assert lab.read_phase_log(tmp_path / "engine-phase.log") == ([], False)


def test_lectura_final_devuelve_todos_los_eventos_en_orden_de_archivo(tmp_path):
    ruta = tmp_path / "engine-phase.log"
    lineas = [_ev("scan_start", 1.0, mono_ns=5), _ev("build_start", 1.0, mono_ns=9)]
    ruta.write_text("\n".join(json.dumps(item) for item in lineas) + "\n\n", encoding="utf-8")
    eventos, ilegible = lab.read_phase_log(ruta)
    assert ilegible is False
    assert [item["phase"] for item in eventos] == ["scan_start", "build_start"]


@pytest.mark.parametrize(
    "cola",
    [b'{"phase": "build_st', b"basura", b"[1, 2]", b"42", b"\xff\xfe\x00"],
    ids=["json_truncado", "texto", "lista", "numero", "bytes_no_utf8"],
)
def test_lectura_final_marca_ilegible_lo_que_pudo_ser_una_escritura_truncada(tmp_path, cola):
    # El kill puede cortar un append a la mitad: esa fase habría estado vigente y no quedó registrada.
    ruta = tmp_path / "engine-phase.log"
    ruta.write_bytes(json.dumps(_ev("scan_start", 1.0)).encode("utf-8") + b"\n" + cola)
    eventos, ilegible = lab.read_phase_log(ruta)
    assert ilegible is True
    assert [item["phase"] for item in eventos] == ["scan_start"]


def _informe_terminal(**extra):
    informe = {
        "terminal_state": "confirmed",
        "confirmed_terminal": True,
        "terminality_unknown": False,
        "native_terminal_event": True,
        "launcher_closed": True,
        "bridge_events_dropped": 0,
        "remaining_processes": [],
        "phase_floor_wall": 102.0,
        "phase_floor_kind": "deadline",
        "phase_token_sha256": "hash-del-token",
    }
    informe.update(extra)
    return informe


@pytest.fixture
def sala(tmp_path, monkeypatch):
    """Raíz de laboratorio simulada: `write()` sólo admite destinos bajo una raíz `wb315-rc-*` de EVIDENCE."""
    monkeypatch.setattr(lab, "EVIDENCE", tmp_path)
    raiz = tmp_path / "wb315-rc-lab"
    (raiz / "reports/run-1").mkdir(parents=True)
    (raiz / "runs/run-1/temp").mkdir(parents=True)
    return raiz


def _marcador(sala, eventos, *, cola=b""):
    ruta = sala / "runs/run-1/temp/engine-phase.log"
    ruta.write_bytes(("\n".join(json.dumps(item) for item in eventos) + "\n").encode("utf-8") + cola)
    return ruta


def _evidencia(sala):
    return sala / "reports/run-1/engine-phase.json"


def test_evidencia_de_fase_se_calcula_desde_la_lectura_final_y_se_persiste(sala):
    marcador = _marcador(
        sala,
        [
            _arranque(99.0, mono_ns=0),
            _ev("scan_start", 100.0, mono_ns=500_000_000),
            _ev("build_start", 101.0, mono_ns=2_500_000_000),
        ],
    )
    evidencia = _evidencia(sala)
    informe = _informe_terminal()
    lab.finalize_phase_evidence(informe, marker_path=marcador, token="tok", evidence=evidencia, run_id="run-1")
    assert informe["phase_verdict"] == "ATTESTED_BUILD"
    assert informe["phase_evidence_path"] == str(evidencia)
    guardado = json.loads(evidencia.read_text(encoding="utf-8"))
    assert guardado["verdict"] == "ATTESTED_BUILD"
    assert guardado["run_id"] == "run-1"
    assert guardado["floor_kind"] == "deadline"
    assert guardado["token_sha256"] == "hash-del-token"
    assert [item["phase"] for item in guardado["events"]] == ["engine_boot", "scan_start", "build_start"]
    # Las ventanas salen del reloj monotónico, no del tick de 15,6 ms de time.time(); la de arranque es la larga.
    assert guardado["window_ms"] == {"engine_boot->scan_start": 500.0, "scan_start->build_start": 2000.0}


def test_evidencia_de_fase_no_confia_en_la_traza_viva_que_puede_haber_perdido_el_ultimo_evento(sala):
    # La traza viva (sondeo de 50 ms) vio sólo scan_start; el log final ya tiene build_done.
    marcador = _marcador(
        sala, [_arranque(), _ev("scan_start", 100.0), _ev("build_start", 100.5), _ev("build_done", 100.6)]
    )
    informe = _informe_terminal(phase_trace=[{"phase": "scan_start", "ts": 100.0}])
    lab.finalize_phase_evidence(informe, marker_path=marcador, token="tok", evidence=_evidencia(sala), run_id="run-1")
    assert informe["phase_verdict"] == "INCONCLUSIVE"


def test_evidencia_de_fase_una_escritura_truncada_por_el_kill_invalida_la_atribucion(sala):
    marcador = _marcador(sala, [_arranque(), _ev("scan_start", 100.0)], cola=b'{"phase": "build_start", "ts": 10')
    informe = _informe_terminal()
    lab.finalize_phase_evidence(informe, marker_path=marcador, token="tok", evidence=_evidencia(sala), run_id="run-1")
    assert informe["phase_verdict"] == "INCONCLUSIVE"


def test_evidencia_de_fase_sin_terminalidad_confirmada_no_atribuye(sala):
    marcador = _marcador(sala, [_arranque()])
    informe = _informe_terminal(native_terminal_event=False)
    lab.finalize_phase_evidence(informe, marker_path=marcador, token="tok", evidence=_evidencia(sala), run_id="run-1")
    assert informe["phase_verdict"] == "INCONCLUSIVE"


def test_evidencia_de_fase_conserva_la_ausencia_de_eventos_como_evidencia(sala):
    evidencia = _evidencia(sala)
    informe = _informe_terminal()
    lab.finalize_phase_evidence(
        informe, marker_path=sala / "runs/run-1/temp/no-existe.log", token="tok", evidence=evidencia, run_id="run-1"
    )
    assert informe["phase_verdict"] == "INCONCLUSIVE"
    assert json.loads(evidencia.read_text(encoding="utf-8"))["events"] == []


def test_evidencia_de_fase_sin_piso_es_no_aplicable_pero_registra_los_eventos(sala):
    marcador = _marcador(
        sala, [_arranque(), _ev("scan_start", 100.0), _ev("build_start", 100.1), _ev("build_done", 100.2)]
    )
    evidencia = _evidencia(sala)
    informe = _informe_terminal(phase_floor_wall=None, phase_floor_kind=None)
    lab.finalize_phase_evidence(informe, marker_path=marcador, token="tok", evidence=evidencia, run_id="run-1")
    assert informe["phase_verdict"] == "NOT_APPLICABLE"
    assert informe["phase_sequence_ok"] is True
    assert len(json.loads(evidencia.read_text(encoding="utf-8"))["events"]) == 4


def test_evidencia_de_fase_no_sobrescribe(sala):
    marcador = _marcador(sala, [_ev("scan_start", 100.0)])
    evidencia = _evidencia(sala)
    lab.finalize_phase_evidence(_informe_terminal(), marker_path=marcador, token="tok", evidence=evidencia, run_id="r")
    antes = evidencia.read_bytes()
    with pytest.raises(ValueError, match="preexistente"):
        lab.finalize_phase_evidence(
            _informe_terminal(), marker_path=marcador, token="tok", evidence=evidencia, run_id="r"
        )
    assert evidencia.read_bytes() == antes


def test_evidencia_de_fase_no_escribe_fuera_de_la_raiz_del_laboratorio(sala, tmp_path):
    marcador = _marcador(sala, [_ev("scan_start", 100.0)])
    with pytest.raises(ValueError, match="fuera del laboratorio"):
        lab.finalize_phase_evidence(
            _informe_terminal(), marker_path=marcador, token="tok", evidence=tmp_path / "suelto.json", run_id="r"
        )


def test_marcador_del_motor_agrega_reloj_monotonico_para_medir_ventanas_sin_el_tick_de_15_ms(tmp_path, monkeypatch):
    mopy, path = _mopy_con_motor(tmp_path)
    lab.instrument_engine(mopy)
    destino = tmp_path / "engine-phase.log"
    monkeypatch.setenv("SKYCLAW_LAB_PHASE_FILE", str(destino))
    monkeypatch.setenv("SKYCLAW_LAB_PHASE_TOKEN", "tok-9")
    espacio: dict = {"__name__": "patch_files_instrumentado"}
    exec(compile(path.read_text(encoding="utf-8"), "patch_files.py", "exec"), espacio)  # noqa: S102
    antes = time.perf_counter_ns()
    espacio["_skyclaw_lab_phase"]("scan_start")
    time.sleep(0.02)
    espacio["_skyclaw_lab_phase"]("build_start")
    despues = time.perf_counter_ns()
    eventos, ilegible = lab.read_phase_log(destino)
    assert ilegible is False
    assert [item["phase"] for item in eventos] == ["scan_start", "build_start"]
    assert all(item["token"] == "tok-9" and type(item["mono_ns"]) is int for item in eventos)
    # Reloj real, no una constante: dentro de la ventana medida y separado por lo que se durmió (≥ 10 ms de 20).
    assert all(antes <= item["mono_ns"] <= despues for item in eventos)
    assert eventos[1]["mono_ns"] - eventos[0]["mono_ns"] >= 10_000_000


def test_ambos_archivos_instrumentados_llevan_el_mismo_helper_de_marcado(tmp_path):
    # Un helper por archivo podría divergir (p. ej. uno sin mono_ns): el cuerpo es el mismo salvo el alias de time.
    mopy, path = _mopy_con_motor(tmp_path)
    lab.instrument_engine(mopy)
    assert lab._phase_helper("time") in path.read_text(encoding="utf-8")
    assert lab._phase_helper("_skyclaw_lab_time") in (mopy / "bash/bass.py").read_text(encoding="utf-8")
    assert "perf_counter_ns" in lab._phase_helper("time")


# --- Hermanos: una sola definición de los casos, y un solo clasificador -------------------------


def test_casos_con_fase_estan_congelados_y_pertenecen_al_laboratorio():
    assert lab.PHASE_CASES == ("timeout-active", "cancel-active")
    assert set(lab.PHASE_CASES) <= set(lab.CASES)


def test_todo_caso_del_laboratorio_esta_clasificado_en_exactamente_una_familia():
    assert lab.PRODUCT_AUDIT_CASES == (
        "build",
        "cancel",
        "timeout",
        "drift",
        "disconnect",
        "unexpected-write",
        "profile-drift",
    )
    familias = [set(lab.PRODUCT_AUDIT_CASES), set(lab.PHASE_CASES), {"preflight"}]
    assert set(lab.CASES) == set().union(*familias)
    assert sum(len(f) for f in familias) == len(lab.CASES)


def test_cli_de_producto_ofrece_exactamente_los_casos_de_producto():
    from sky_claw.__main__ import _build_parser

    acciones = [a for a in _build_parser()._actions if "--stage6-audit-case" in a.option_strings]
    assert len(acciones) == 1
    assert tuple(acciones[0].choices) == lab.PRODUCT_AUDIT_CASES


def test_binding_de_producto_deriva_sus_casos_del_conjunto_de_producto_y_no_de_todos_los_del_laboratorio():
    fuente = pathlib.Path(lab.__file__).with_name("wrye_bash_binding.py").read_text(encoding="utf-8")
    assert "lab.PRODUCT_AUDIT_CASES" in fuente
    assert "lab.CASES" not in fuente


@pytest.mark.parametrize("caso", lab.PHASE_CASES)
async def test_binding_rechaza_un_caso_con_fase_antes_de_abrir_transaccion_o_lease(caso, tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from sky_claw.local.mo2 import wrye_bash_binding as binding

    journal = Mock(begin_transaction=AsyncMock(), persist_action_manifest=AsyncMock())
    backend = binding.PreparedWryeBackend(
        install_root=tmp_path,
        data_root=tmp_path,
        mods_dir=tmp_path,
        game_path=tmp_path,
        selected_profile="WB315RC",
        broker=Mock(),
        lock_manager=Mock(),
        snapshot_manager=Mock(),
        journal=journal,
        audit_case=caso,
    )

    async def alcance(self, profile):
        return tmp_path, "run-1"

    monkeypatch.setattr(binding.PreparedWryeBackend, "scope", alcance)
    with pytest.raises(ValueError, match="operación experimental desconocida"):
        await backend(profile="WB315RC", fase="preparar")
    journal.begin_transaction.assert_not_called()
    journal.persist_action_manifest.assert_not_called()


@pytest.mark.parametrize("caso", lab.PHASE_CASES)
async def test_execute_rechaza_un_caso_con_fase_sin_instrumentacion(caso, tmp_path):
    with pytest.raises(ValueError, match="instrument"):
        await lab.execute(tmp_path, "merge", caso, deadline=5.0)


def _funcion(nombre):
    import ast

    arbol = ast.parse(pathlib.Path(lab.__file__).read_text(encoding="utf-8"))
    return next(
        n for n in ast.walk(arbol) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == nombre
    )


def _llamadas(nodo):
    import ast

    return {
        n.func.id if isinstance(n.func, ast.Name) else n.func.attr
        for n in ast.walk(nodo)
        if isinstance(n, ast.Call) and isinstance(n.func, (ast.Name, ast.Attribute))
    }


def _referencias(nodo):
    import ast

    return {n.id for n in ast.walk(nodo) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(nodo) if isinstance(n, ast.Attribute)
    }


def test_el_veredicto_de_fase_sale_de_un_solo_clasificador_y_solo_de_la_lectura_final():
    import ast

    fuente = pathlib.Path(lab.__file__).read_text(encoding="utf-8")
    # Nadie más asigna el veredicto ni conserva el cálculo viejo basado en la traza viva.
    for obsoleto in ("phase_at_deadline", "engine_processing_attested"):
        assert f'"{obsoleto}"' not in fuente  # las claves del reporte viejo, no el nombre de la función
    asignan = []
    for nodo in ast.walk(ast.parse(fuente)):
        if isinstance(nodo, ast.FunctionDef):
            for sub in ast.walk(nodo):
                if (
                    isinstance(sub, ast.Subscript)
                    and isinstance(sub.slice, ast.Constant)
                    and sub.slice.value == "phase_verdict"
                    and isinstance(sub.ctx, ast.Store)
                ):
                    asignan.append(nodo.name)
    assert set(asignan) == {"finalize_phase_evidence"}
    assert "classify_phase_at_deadline" in _llamadas(_funcion("finalize_phase_evidence"))
    assert "read_phase_log" in _llamadas(_funcion("finalize_phase_evidence"))
    # La ejecución real lo usa (se pasa a fenced_io, no se llama directo) y el except ya no calcula nada de fase.
    assert "finalize_phase_evidence" in _referencias(_funcion("_execute_owned"))


# --- cancel-active: dispara por evento en el arranque (la ventana larga, según H3) ---------------


def test_cancel_active_dispara_en_el_arranque_porque_scan_y_build_duran_milisegundos():
    # H3: scan_start→build_done ≈ 8 ms y →safeSave ≈ 20 ms; en scan casi siempre habría un build_done antes del kill.
    import ast

    assert lab.CANCEL_ACTIVE_TRIGGER == "engine_boot"
    assert lab.CANCEL_ACTIVE_TRIGGER in lab.PHASE_ORDER
    ejecucion = _funcion("_execute_owned")
    assert "CANCEL_ACTIVE_TRIGGER" in _referencias(ejecucion)
    # El disparo sale de la constante: nadie vuelve a cablear una fase de milisegundos como literal.
    literales = {n.value for n in ast.walk(ejecucion) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert not literales & set(lab.PHASE_ORDER)


def test_evidencia_de_fase_cancel_active_usa_el_piso_causal_y_lo_persiste(sala):
    # Reproduce el informe de la corrida nativa: engine_boot 46,8 ms antes del piso del cancel.
    marcador = _marcador(sala, [_arranque(1795196067.1742408, mono_ns=0)])
    evidencia = _evidencia(sala)
    informe = _informe_terminal(
        phase_floor_wall=1795196067.2210157, phase_floor_kind="cancel", phase_floor_observed="engine_boot"
    )
    lab.finalize_phase_evidence(informe, marker_path=marcador, token="tok", evidence=evidencia, run_id="run-1")
    assert informe["phase_verdict"] == "ATTESTED_BOOT"
    guardado = json.loads(evidencia.read_text(encoding="utf-8"))
    assert guardado["floor_kind"] == "cancel"
    assert guardado["floor_observed"] == "engine_boot"


def test_evidencia_de_fase_un_vencimiento_por_reloj_no_hereda_el_piso_causal(sala):
    marcador = _marcador(sala, [_arranque(1795196067.1742408, mono_ns=0)])
    informe = _informe_terminal(phase_floor_wall=1795196067.2210157, phase_floor_kind="deadline")
    lab.finalize_phase_evidence(informe, marker_path=marcador, token="tok", evidence=_evidencia(sala), run_id="run-1")
    assert informe["phase_verdict"] == "INCONCLUSIVE"
    assert json.loads(_evidencia(sala).read_text(encoding="utf-8"))["floor_observed"] is None


def test_ancla_el_piso_causal_solo_lo_fija_cancel_active_junto_con_su_piso():
    # Enumera las claves `phase_floor_*` que escribe la ejecución: una nueva rompe el test hasta revisarla, y la
    # observada solo se asigna donde el piso se toma DESPUÉS de leer la fase (rama cancel-active).
    import ast

    ejecucion = _funcion("_execute_owned")
    claves: dict[str, int] = {}
    for nodo in ast.walk(ejecucion):
        if (
            isinstance(nodo, ast.Subscript)
            and isinstance(nodo.ctx, ast.Store)
            and isinstance(nodo.slice, ast.Constant)
            and isinstance(nodo.slice.value, str)
            and nodo.slice.value.startswith("phase_floor")
        ):
            claves[nodo.slice.value] = claves.get(nodo.slice.value, 0) + 1
    assert claves == {"phase_floor_wall": 2, "phase_floor_kind": 2, "phase_floor_observed": 1}
    rama = next(
        nodo
        for nodo in ast.walk(ejecucion)
        if isinstance(nodo, ast.If) and ast.unparse(nodo.test) == "case == 'cancel-active'"
    )
    en_rama = {
        nodo.slice.value
        for nodo in ast.walk(rama)
        if isinstance(nodo, ast.Subscript)
        and isinstance(nodo.ctx, ast.Store)
        and isinstance(nodo.slice, ast.Constant)
        and nodo.slice.value == "phase_floor_observed"
    }
    assert en_rama == {"phase_floor_observed"}
    # El valor sale de la constante del disparo, no de un literal; y se asigna después de esperar la fase.
    asignacion = next(
        nodo
        for nodo in ast.walk(rama)
        if isinstance(nodo, ast.Assign) and "phase_floor_observed" in ast.unparse(nodo.targets[0])
    )
    assert ast.unparse(asignacion.value) == "CANCEL_ACTIVE_TRIGGER"
    espera = next(
        nodo for nodo in ast.walk(rama) if isinstance(nodo, ast.Expr) and "_wait_for_phase" in ast.unparse(nodo.value)
    )
    assert espera.lineno < asignacion.lineno


async def test_esperar_fase_retorna_cuando_la_traza_viva_la_registra():
    import asyncio

    traza: list = []

    async def aparece():
        await asyncio.sleep(0.05)
        traza.append({"phase": "engine_boot"})

    tarea = asyncio.create_task(aparece())
    await lab._wait_for_phase(traza, "engine_boot", 2.0)
    await tarea
    assert traza == [{"phase": "engine_boot"}]


async def test_esperar_fase_falla_acotado_si_el_motor_nunca_llega():
    with pytest.raises(TimeoutError, match="engine_boot"):
        await lab._wait_for_phase([{"phase": "scan_start"}], "engine_boot", 0.1)


# --- identidad del Job nativo: el productor del recibo fija el Job que eligió el broker -------------------------


def test_la_corrida_toma_el_job_nativo_de_la_sesion():
    # Cada recibo queda ligado al lanzamiento que devolvió open_session, incluso si el driver ya terminó.
    import ast

    ejecucion = _funcion("_execute_owned")
    asignaciones = [
        n
        for n in ast.walk(ejecucion)
        if isinstance(n, ast.Assign)
        and any(
            isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant) and t.slice.value == "native_job_object"
            for t in n.targets
        )
    ]
    assert len(asignaciones) == 1
    assert ast.unparse(asignaciones[0].value) == "session.job_object"
    linea = asignaciones[0].lineno
    apertura = [
        n.lineno
        for n in ast.walk(ejecucion)
        if isinstance(n, ast.Call) and getattr(n.func, "attr", None) == "open_session"
    ]
    posteriores = [
        n.lineno
        for n in ast.walk(ejecucion)
        if isinstance(n, ast.Call)
        and getattr(n.func, "attr", None) in {"cancel", "result"}
        and isinstance(n.func, ast.Attribute)
        and ast.unparse(n.func.value) == "session"
    ]
    assert apertura and max(apertura) < linea
    assert posteriores and linea < min(posteriores)


def test_productor_y_lector_usan_la_misma_clave_del_job_nativo():
    from sky_claw.local.mo2 import wrye_bash_binding

    lector = pathlib.Path(wrye_bash_binding.__file__).read_text(encoding="utf-8")
    assert 'report.get("native_job_object")' in lector
    assert 'report["native_job_object"]' in pathlib.Path(lab.__file__).read_text(encoding="utf-8")


def test_identidad_de_apertura_fallida_se_registra_al_propagar_sin_simular_una_apertura():
    """El fallo mantiene su causa y nunca pasa por la rama de proceso vivo."""
    import ast

    ejecucion = _funcion("_execute_owned")
    bloques = [
        nodo
        for nodo in ast.walk(ejecucion)
        if isinstance(nodo, ast.Try)
        and any(
            isinstance(llamada, ast.Call) and getattr(llamada.func, "attr", None) == "open_session"
            for sentencia in nodo.body
            for llamada in ast.walk(sentencia)
        )
        and any("sesion_fallida_confirmada" in _referencias(h) for h in nodo.handlers)
    ]
    assert len(bloques) == 1
    bloque = bloques[0]
    assert len(bloque.handlers) == 1
    error = bloque.handlers[0]
    assert isinstance(error.body[-1], ast.Raise) and error.body[-1].exc is None
    assert "sesion_fallida_confirmada" in _referencias(error)
    assert "job.job_id" in ast.unparse(error)
    assert "bridge_events" not in ast.unparse(bloque)
    assert "tool_pid" not in ast.unparse(bloque)
    recibo = ast.unparse(ast.Module(body=bloque.finalbody, type_ignores=[]))
    assert "report['native_job_object'] = session.job_object" in recibo
    assert "session is not None" in recibo
    assert not any(isinstance(n, (ast.Return, ast.Raise, ast.Await)) for s in bloque.finalbody for n in ast.walk(s))
