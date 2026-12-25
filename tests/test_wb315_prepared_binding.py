"""El binding usa la instancia seleccionada; nunca prepara otro clon a escondidas."""

import hashlib
import json
import pathlib
import shutil
import uuid
from contextlib import asynccontextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2.vfs_attestation import VfsAttestationError


@pytest.fixture
async def autoridad_etapa6(prepared, estado_durable_real, monkeypatch):
    """Las DB reales de LOOT y del journal apuntan al mismo HOME de la instancia sintética."""
    from sky_claw.app.db.load_order_coordination import provisionar_cutover
    from sky_claw.config import Config, SystemPaths

    base = prepared / "controller/home/.sky_claw"
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_DIR", base)
    assert SystemPaths.runtime_state_dir() == base / "state"
    await provisionar_cutover("HOME nuevo de esta prueba aislada, sin servicio de juego")
    return base / "state"


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    root = tmp_path / "wb315-rc-unit"
    root.mkdir()
    monkeypatch.setattr(lab, "EVIDENCE", tmp_path)
    fixtures = root / "candidate/fixtures/wb315_ll"
    shutil.copytree(pathlib.Path(__file__).parent / "fixtures/wb315_ll", fixtures)
    matrix = json.loads((fixtures / "matrix.json").read_text())
    master = b"master sintetico para preflight, no ejecutar WB"
    for scenario in matrix["scenarios"]:
        scenario["prerequisites"][0]["sha256"] = hashlib.sha256(master).hexdigest()
    (fixtures / "matrix.json").write_text(json.dumps(matrix))
    assets = root / "game-assets"
    assets.mkdir()
    for name, content in {"Skyrim.esm": master, "SkyrimSE.exe": b"MZfake", "SkyrimSELauncher.exe": b"MZfake"}.items():
        (assets / name).write_bytes(content)
    template = root / "mo2-template"
    template.mkdir()
    (template / "ModOrganizer.exe").write_bytes(b"MZ MO2 falso, no ejecutar")
    monkeypatch.setattr(lab, "MO2_AUDIT_SHA256", lab.digest(template / "ModOrganizer.exe"), raising=False)
    for name in lab.USVFS_AUDIT_SHA256:
        (template / name).write_bytes(name.encode())
    monkeypatch.setattr(
        lab, "USVFS_AUDIT_SHA256", {name: lab.digest(template / name) for name in lab.USVFS_AUDIT_SHA256}
    )
    source = root / "candidate/gpl/SkyClawWB315LL/sources"
    for folder in (source / "Mopy", source / "ll315"):
        folder.mkdir(parents=True)
        (folder / "placeholder.txt").write_text("setup sin motor")
    return root


@pytest.mark.parametrize("scenario", lab.SCENARIOS)
def test_run_preparado_se_liga_al_catalogo_y_a_su_perfil_sin_recrearlo(prepared, scenario):
    run_id = str(uuid.uuid4())
    run = prepared / "runs" / run_id
    mo2 = prepared / "instances" / run_id / "mo2"
    recipe = lab.prepare(prepared, scenario, run, mo2)
    before = lab.hashes(mo2)
    actual = lab.resolve_prepared(prepared, run_id, "WB315RC")
    assert actual == recipe
    assert lab.hashes(mo2) == before


@pytest.mark.parametrize(
    ("entries", "error"),
    [
        ("+syntheticlists\n-Disabled\n", None),
        ("+SyntheticLists\n+Extra\n", ValueError),
        ("+Other\n", ValueError),
        ("-SyntheticLists\n", ValueError),
        ("+SyntheticLists\n+syntheticlists\n", VfsAttestationError),
    ],
)
def test_admision_exige_un_solo_mod_con_la_identidad_del_fixture(prepared, entries, error):
    run_id = str(uuid.uuid4())
    run = prepared / "runs" / run_id
    mo2 = prepared / "instances" / run_id / "mo2"
    recipe = lab.prepare(prepared, "merge", run, mo2)
    (mo2 / "profiles/WB315RC/modlist.txt").write_text(entries, encoding="utf-8")
    before = lab.hashes(mo2)

    if error is None:
        assert lab.resolve_prepared(prepared, run_id, "WB315RC") == recipe
    else:
        with pytest.raises(error):
            lab.resolve_prepared(prepared, run_id, "WB315RC")
    assert lab.hashes(mo2) == before


@pytest.mark.parametrize(
    "change",
    [
        "profile",
        "game",
        "sources",
        "input",
        "order",
        "exe",
        "base_directory",
        "mod_directory",
        "profiles_directory",
        "overwrite_directory",
    ],
)
def test_drift_o_otro_perfil_aborta_preparacion_nativa(prepared, change):
    run_id = str(uuid.uuid4())
    run = prepared / "runs" / run_id
    mo2 = prepared / "instances" / run_id / "mo2"
    lab.prepare(prepared, "merge", run, mo2)
    if change in {"profile", "game"}:
        ini = mo2 / "ModOrganizer.ini"
        ini.write_text(
            ini.read_text().replace("@ByteArray(WB315RC)", "@ByteArray(OTHER)")
            if change == "profile"
            else ini.read_text().replace((run / "game").as_posix(), "C:/outside/game")
        )
    elif change == "sources":
        path = run / "manifest.json"
        config = json.loads(path.read_text())
        config["patchers"]["otro"] = {"enabled": True}
        path.write_text(json.dumps(config))
    elif change == "input":
        (mo2 / "mods/SyntheticLists/SkyClawFixtureA.esp").write_bytes(b"drift")
    elif change == "order":
        (mo2 / "profiles/WB315RC/loadorder.txt").write_text("otro.esp\n")
    elif change.endswith("_directory"):
        path = mo2 / "ModOrganizer.ini"
        path.write_text(path.read_text().replace("[Settings]\n", f"[Settings]\n{change}=C:/outside\n"))
    else:
        (mo2 / "ModOrganizer.exe").write_bytes(b"drift")
    with pytest.raises(ValueError):
        lab.resolve_prepared(prepared, run_id, "WB315RC")


def test_uuid_o_perfil_fuera_del_binding_no_se_admiten(prepared):
    for run_id, profile in [("../escape", "WB315RC"), (str(uuid.uuid4()), "OTHER")]:
        with pytest.raises(ValueError):
            lab.resolve_prepared(prepared, run_id, profile)


@pytest.mark.parametrize(
    "outcome",
    [
        "rollback",
        "invalid-terminal",
        "rollback-ajeno",
        "rollback-sin-traza",
        "build",
        "orden-cambio-antes-de-commit",
        "report-write-error",
        "rollback-report-write-error",
        "index-write-error",
        "lock-stuck",
        "release-error",
        "verify-error",
        "commit-error",
    ],
)
@pytest.mark.usefixtures("autoridad_etapa6")
async def test_backend_usa_run_seleccionado_y_finaliza_solo_con_recibo(prepared, monkeypatch, outcome):
    from sky_claw.app.db.locks import DistributedLockManager
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.local.mo2.vfs_broker import vfs_instance_id
    from sky_claw.local.mo2.wrye_bash_binding import PreparedWryeBackend

    run_id = str(uuid.uuid4())
    run, mo2 = prepared / "runs" / run_id, prepared / "instances" / run_id / "mo2"
    lab.prepare(prepared, "relev", run, mo2)
    instance_lock = prepared / "instance.lock"

    @asynccontextmanager
    async def hold_instance():
        yield
        if outcome == "lock-stuck":
            instance_lock.touch()
        if outcome == "release-error":
            raise OSError("liberación falló")

    broker = SimpleNamespace(
        _instance_id=vfs_instance_id(mo2),
        _instance_lock_path=instance_lock,
        _quarantine_instance=Mock(),
        quarantine_reason=None,
        prestamo_etapa6=lambda **kwargs: nullcontext(),
        hold_instance_ownership=hold_instance,
        _state_dir=prepared / "controller/home/.sky_claw/vfs_bridge" / vfs_instance_id(mo2),
    )
    coordination = prepared / "controller/home/.sky_claw/state/locks"
    locks = DistributedLockManager(db_path=coordination / "locks.db")
    pathlib.Path(locks._db_path).parent.mkdir(parents=True)
    await locks.initialize()
    snapshots = FileSnapshotManager(snapshot_dir=prepared / "snapshots")
    await snapshots.initialize()
    from tests._loot_evidencia import simular_loot_vigente

    journal = SimpleNamespace(
        _db_path=coordination / "journal.db",
        get_last_operation=simular_loot_vigente(AsyncMock(), perfil=mo2 / "profiles/WB315RC").get_last_operation,
        begin_transaction=AsyncMock(return_value=7),
        persist_action_manifest=AsyncMock(),
        persist_flight_report=AsyncMock(),
        # H-3: un commit fallido sale como error y retiene la reserva; no es un éxito callado.
        commit_transaction=AsyncMock(side_effect=OSError("commit falló") if outcome == "commit-error" else None),
        mark_transaction_rolled_back=AsyncMock(),
    )
    called = []

    built = outcome not in {
        "rollback",
        "invalid-terminal",
        "rollback-report-write-error",
        "rollback-ajeno",
        "rollback-sin-traza",
    }

    async def execute_owned(root, scenario, case, owned_run_id, owned_broker, report, **kwargs):
        called.append((root, scenario, case, owned_run_id, owned_broker))
        await kwargs["owner_check"]()
        if not built:
            identificacion = {"job_id": owned_run_id, "job_object": "objeto"}
            report.update(
                native_job_object="objeto",
                root_exit_code=1,
                bridge_events=[
                    {**identificacion, "type": "launch_ack", "containment": "job_list_v1"},
                    {
                        **identificacion,
                        "type": "event",
                        "event": "worker_exit",
                        "job_empty": True,
                        "wait_ok": True,
                        "exit_code": 1,
                    },
                ],
            )
            if outcome == "rollback-ajeno":
                report["bridge_events"][1]["job_object"] = "ajeno"
            if outcome == "rollback-sin-traza":
                report.pop("bridge_events")
        report.update(
            passed=built,
            success=built,
            snapshot_complete=True,
            run_inputs_unchanged=True,
            profile_ini_inputs_unchanged=True,
            overwrite_writes_expected=True,
            candidate_unchanged=True,
            rollback_verified=not built,
            terminal_state="confirmed",
            confirmed_terminal=outcome != "invalid-terminal",
            terminality_unknown=False,
            native_terminal_event=True,
            bridge_events_dropped=0,
            launcher_closed=True,
            remaining_processes=[],
        )

    write = lab.transaction.write_receipt

    def write_report(path, value):
        if (outcome, path.name) in {
            ("report-write-error", "report.json"),
            ("rollback-report-write-error", "report.json"),
            ("index-write-error", "last-result.json"),
        }:
            raise OSError("publicación falló")
        write(path, value)

    def verify_saved(_self, root, verified_run_id, profile):
        assert (root, verified_run_id, profile) == (prepared, run_id, "WB315RC")
        if outcome == "orden-cambio-antes-de-commit":
            plugins = mo2 / "profiles/WB315RC/plugins.txt"
            plugins.write_bytes(plugins.read_bytes() + b"Desconocido.esp\n")
        if outcome == "verify-error":
            raise ValueError("verificación falló")
        return {"success": True, "artifact_verified": True, "journal_transaction_id": 7}

    monkeypatch.setattr(lab, "_execute_owned", execute_owned)
    monkeypatch.setattr(lab.transaction, "write_receipt", write_report)
    monkeypatch.setattr(lab, "admit", lambda root, **kwargs: root)
    monkeypatch.setattr(PreparedWryeBackend, "verify_saved", verify_saved)
    try:
        backend = PreparedWryeBackend(
            mo2, mo2, mo2 / "mods", run / "game", "WB315RC", broker, locks, snapshots, journal
        )
        if outcome == "orden-cambio-antes-de-commit":
            with pytest.raises(ValueError, match="LOOT"):
                await backend(profile="WB315RC", fase="preparar")
        elif outcome in {
            "report-write-error",
            "rollback-report-write-error",
            "index-write-error",
            "release-error",
            "verify-error",
            "commit-error",
        }:
            with pytest.raises((ValueError, OSError), match="falló"):
                await backend(profile="WB315RC", fase="preparar")
        else:
            result = await backend(profile="WB315RC", fase="preparar")
            assert result["success"] is (outcome == "build")
        assert called == [(prepared, "relev", "build", run_id, broker)]
        from sky_claw.app.db.load_order_coordination import estado_reserva

        reserva = await estado_reserva()
        assert (reserva.token is None) is (outcome in {"build", "rollback"})
        journal.persist_action_manifest.assert_awaited_once()
        if outcome in {"invalid-terminal", "rollback-ajeno", "rollback-sin-traza"}:
            assert result["terminal_state"] == "unknown"
            assert result["confirmed_terminal"] is False
            assert result["terminality_unknown"] is True
            assert result["rollback_forbidden"] is True
        if outcome == "lock-stuck":
            assert result["rollback_forbidden"] is True
        if outcome == "release-error":
            report = lab.read(prepared / "reports" / run_id / "report.json")
            assert report["passed"] is False
            assert report["rollback_forbidden"] is True
        if outcome == "rollback":
            journal.mark_transaction_rolled_back.assert_awaited_once_with(7)
        else:
            journal.mark_transaction_rolled_back.assert_not_awaited()
        if outcome in {"build", "commit-error"}:
            journal.commit_transaction.assert_awaited_once_with(7)
        else:
            journal.commit_transaction.assert_not_awaited()
    finally:
        await locks.close()


@pytest.mark.usefixtures("estado_durable_real")
@pytest.mark.parametrize("carrera", [False, True], ids=["vigente", "nuevo-manifiesto-antes-del-lock"])
@pytest.mark.usefixtures("autoridad_etapa6")
async def test_stage6_comparte_la_lease_y_el_journal_d01_con_la_gui(prepared, monkeypatch, carrera):
    from sky_claw.app.db.journal import OperationJournal, OperationType
    from sky_claw.app.db.locks import DistributedLockManager, LockAcquisitionError, SnapshotTransactionLock
    from sky_claw.app.orchestrator.rollback_factory import create_rollback_components
    from sky_claw.config import Config, SystemPaths
    from sky_claw.local.mo2.vfs_broker import vfs_instance_id
    from sky_claw.local.mo2.wrye_bash_binding import PreparedWryeBackend

    run_id = str(uuid.uuid4())
    run = prepared / "runs" / run_id
    mo2 = prepared / "instances" / run_id / "mo2"
    lab.prepare(prepared, "merge", run, mo2)
    controller = prepared / "controller"
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_DIR", controller / "home/.sky_claw")
    coordination = SystemPaths.lock_state_dir()
    gui = create_rollback_components(coordination, snapshot_dir=controller / "snapshots")
    locks = DistributedLockManager(db_path=coordination / "locks.db", max_retries=1)
    journal = OperationJournal(db_path=coordination / "journal.db")
    held = False

    @asynccontextmanager
    async def hold_instance():
        nonlocal held
        held = True
        try:
            yield
        finally:
            held = False

    async def execute_owned(_root, _scenario, _case, _run_id, _broker, report, *, prepared, owner_check, order_check):
        assert prepared and held
        await owner_check()
        await order_check()
        report.update(
            passed=True,
            success=True,
            terminal_state="confirmed",
            confirmed_terminal=True,
            terminality_unknown=False,
            native_terminal_event=True,
            bridge_events_dropped=0,
            launcher_closed=True,
            remaining_processes=[],
        )

    broker = SimpleNamespace(
        _instance_id=vfs_instance_id(mo2),
        _instance_lock_path=controller / "fake-instance.lock",
        _state_dir=Config.DEFAULT_CONFIG_DIR / "vfs_bridge" / vfs_instance_id(mo2),
        quarantine_reason=None,
        prestamo_etapa6=lambda **kwargs: nullcontext(),
        hold_instance_ownership=hold_instance,
    )
    worker = AsyncMock(side_effect=execute_owned)
    monkeypatch.setattr(lab, "_execute_owned", worker)
    monkeypatch.setattr(lab, "admit", lambda root, **kwargs: root)

    def verificar(_backend, root, uid, _profile):
        tx_id = lab.read(root / "reports" / uid / "report.json")["journal_transaction_id"]
        return {"success": True, "journal_transaction_id": tx_id}

    monkeypatch.setattr(PreparedWryeBackend, "verify_saved", verificar)
    await gui.lock_manager.initialize()
    await gui.journal.open()
    await locks.initialize()
    await journal.open()
    try:
        await gui.snapshot_manager.initialize()
        backend = PreparedWryeBackend(
            mo2, mo2, mo2 / "mods", run / "game", "WB315RC", broker, locks, gui.snapshot_manager, journal
        )
        async with SnapshotTransactionLock(
            lock_manager=gui.lock_manager,
            snapshot_manager=gui.snapshot_manager,
            resource_id="load-order",
            agent_id="gui-test",
            target_files=[],
        ):
            with pytest.raises(LockAcquisitionError):
                await backend(profile="WB315RC", fase="preparar")
            worker.assert_not_awaited()
            assert not (prepared / "reports" / run_id).exists()
            connection = await gui.journal._ensure_connected()
            async with connection.execute("SELECT COUNT(*) FROM transactions") as cursor:
                assert (await cursor.fetchone())[0] == 0

        from sky_claw.local.tools.loot_service import LootSortingService
        from sky_claw.local.tools.wrye_bash_service import WryeBashPipelineService
        from tests.test_wrye_bash_guard_loot import _emitir_flight_report_real_loot

        perfil = mo2 / "profiles/WB315RC"
        plugins = perfil / "plugins.txt"
        await _emitir_flight_report_real_loot(coordination / "journal.db", plugins)
        if carrera:
            # El guard de superficie ya autorizó la fase. Antes de adquirir la lease, otra
            # sesión persiste un manifiesto de LOOT sin informe. Mantiene los mismos bytes.
            adquirir = SnapshotTransactionLock.__aenter__
            intercalados = []

            async def intercalar(lease):
                if lease._lock_manager is not locks:
                    return await adquirir(lease)
                tx_id = await gui.journal.begin_transaction(
                    description="loot_sort", agent_id=LootSortingService.AGENT_ID
                )
                await gui.journal.begin_operation(
                    LootSortingService.AGENT_ID,
                    OperationType.FILE_MODIFY,
                    str(plugins),
                    transaction_id=tx_id,
                    metadata={"kind": "action_manifest", "ritual_id": f"loot-sort-{tx_id}"},
                )
                intercalados.append(tx_id)
                return await adquirir(lease)

            monkeypatch.setattr(SnapshotTransactionLock, "__aenter__", intercalar)
            resolver = Mock()
            resolver.get_mo2_instance_data_root.return_value = mo2
            servicio = WryeBashPipelineService(
                path_resolver=resolver,
                stage6_options={"mode": "headless_experimental", "operator_opt_in": True, "profile": "WB315RC"},
                headless_backend=backend,
                journal=journal,
            )
            respuesta = await servicio.ejecutar_fase_asistida(
                profile="WB315RC", aprobar_construccion=AsyncMock(return_value=None)
            )
            assert len(intercalados) == 1, respuesta
            worker.assert_not_awaited()
            assert respuesta["success"] is False and respuesta["reason"] == "EtapaPreviaFaltante"
            assert respuesta["terminal_state"] == "not_started" and respuesta["confirmed_terminal"] is False
            assert not (prepared / "reports" / run_id).exists()
            async with connection.execute("SELECT COUNT(*) FROM transactions") as cursor:
                assert (await cursor.fetchone())[0] == 2  # sólo LOOT
            return

        assert await backend(profile="WB315RC", fase="preparar") == {"success": True}
        worker.assert_awaited_once()
        receipt = lab.read(prepared / "reports" / run_id / "report.json")
        tx = await gui.journal.get_transaction(receipt["journal_transaction_id"])
        assert tx is not None and tx.status.value == "committed"
        assert pathlib.Path(locks._db_path).samefile(gui.lock_manager._db_path)
        assert journal._db_path.samefile(gui.journal._db_path)
        assert not (controller / ".skyclaw_backups/locks.db").exists()
    finally:
        await journal.close()
        await locks.close()
        await gui.journal.close()
        await gui.lock_manager.close()


@pytest.mark.parametrize("wrong", [None, "broker", "lease", "journal"])
async def test_binding_rechaza_coordinacion_en_otra_base_aunque_el_instance_id_coincida(prepared, monkeypatch, wrong):
    from sky_claw.local.mo2.vfs_broker import vfs_instance_id
    from sky_claw.local.mo2.wrye_bash_binding import PreparedWryeBackend

    run_id = str(uuid.uuid4())
    mo2 = prepared / "instances" / run_id / "mo2"
    lab.prepare(prepared, "merge", prepared / "runs" / run_id, mo2)
    canonical = prepared / "controller"
    broker = SimpleNamespace(
        _instance_id=vfs_instance_id(mo2),
        quarantine_reason=None,
        _state_dir=canonical / "home/.sky_claw/vfs_bridge" / vfs_instance_id(mo2),
    )
    coordination = canonical / "home/.sky_claw/state/locks"
    locks = SimpleNamespace(_db_path=coordination / "locks.db")
    journal = SimpleNamespace(_db_path=coordination / "journal.db")
    if wrong == "broker":
        broker._state_dir = prepared / "other-home"
    elif wrong == "lease":
        locks._db_path = canonical / ".skyclaw_backups/locks.db"
    elif wrong == "journal":
        journal._db_path = prepared / "other-cwd/journal.db"
    monkeypatch.setattr(lab, "admit", lambda root, **kwargs: root)
    backend = PreparedWryeBackend(
        mo2, mo2, mo2 / "mods", prepared / "runs" / run_id / "game", "WB315RC", broker, locks, None, journal
    )
    if wrong is None:
        assert await backend.scope("WB315RC") == (prepared, run_id)
    else:
        with pytest.raises(ValueError, match="coordinación"):
            await backend.scope("WB315RC")


@pytest.mark.usefixtures("autoridad_etapa6")
async def test_verificar_relee_y_veta_cuarentena_al_adquirir_owner(prepared, monkeypatch):
    from contextlib import asynccontextmanager

    from sky_claw.app.db.locks import DistributedLockManager
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.local.mo2.vfs_broker import VfsInstanceQuarantinedError, vfs_instance_id
    from sky_claw.local.mo2.wrye_bash_binding import PreparedWryeBackend

    run_id = str(uuid.uuid4())
    mo2 = prepared / "instances" / run_id / "mo2"
    lab.prepare(prepared, "merge", prepared / "runs" / run_id, mo2)
    controller = prepared / "controller"
    coordination = controller / "home/.sky_claw/state/locks"
    coordination.mkdir(parents=True)
    locks = DistributedLockManager(db_path=coordination / "locks.db")
    await locks.initialize()
    snapshots = FileSnapshotManager(snapshot_dir=controller / "snapshots")
    await snapshots.initialize()
    broker = SimpleNamespace(
        _instance_id=vfs_instance_id(mo2),
        quarantine_reason=None,
        _state_dir=controller / "home/.sky_claw/vfs_bridge" / vfs_instance_id(mo2),
    )

    @asynccontextmanager
    async def hold():
        broker.quarantine_reason = "marcador durable recién leído"
        yield

    broker.prestamo_etapa6 = lambda **kwargs: nullcontext()
    broker.hold_instance_ownership = hold
    monkeypatch.setattr(lab, "admit", lambda root, **kwargs: root)
    verify = Mock(return_value={"success": True, "message": ""})
    monkeypatch.setattr(PreparedWryeBackend, "verify_saved", verify)
    backend = PreparedWryeBackend(
        mo2,
        mo2,
        mo2 / "mods",
        prepared / "runs" / run_id / "game",
        "WB315RC",
        broker,
        locks,
        snapshots,
        SimpleNamespace(_db_path=coordination / "journal.db"),
    )
    try:
        with pytest.raises(VfsInstanceQuarantinedError):
            await backend(profile="WB315RC", fase="verificar")
        verify.assert_not_called()
    finally:
        await locks.close()


@pytest.fixture
def saved_receipt(prepared):
    """Recibo sintético para probar el lector; el artefacto es una copia del baseline, sin ejecutar WB."""
    from sky_claw.local.mo2 import wb315_transaction as tx
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.protocol import JOB_LIST_V1
    from sky_claw.local.mo2.vfs_attestation import build_attestation_challenge
    from sky_claw.local.mo2.vfs_broker import vfs_instance_id
    from sky_claw.local.mo2.vfs_contracts import VFS_PROTOCOL_VERSION
    from sky_claw.local.mo2.vfs_job_identity import generar_nombre_de_job
    from sky_claw.local.mo2.wrye_bash_binding import PreparedWryeBackend
    from sky_claw.local.mo2.wrye_bash_contract import MERGER_SHA256, SIDECAR_VERSION, wrye_mutation_targets

    run_id = str(uuid.uuid4())
    run, mo2, proof = prepared / "runs" / run_id, prepared / "instances" / run_id / "mo2", prepared / "reports" / run_id
    recipe = lab.prepare(prepared, "merge", run, mo2)
    challenge = build_attestation_challenge(
        data_root=mo2, mods_dir=mo2 / "mods", profile="WB315RC", physical_data_dir=run / "game/Data"
    )
    request = {
        "schema": 1,
        "run_id": run_id,
        "profile": "WB315RC",
        "profile_fingerprint": challenge.profile_fingerprint,
        "output_root": str(mo2 / "overwrite"),
        "manifest_sha256": lab.digest(run / "manifest.json"),
        "load_order": recipe["order"],
        "inputs_sha256": {**recipe["expected_inputs"], "Skyrim.esm": lab.digest(run / "game/Data/Skyrim.esm")},
    }
    lab.write(run / "bridge-request.json", request)
    tx.capture(run=run, data=mo2, profile="WB315RC", proof=proof, assert_owned=lambda: None)
    artifact = mo2 / "overwrite" / lab.PATCH
    shutil.copy2(prepared / "candidate/fixtures/wb315_ll" / recipe["baseline"]["path"], artifact)
    job = {
        "protocol_version": VFS_PROTOCOL_VERSION,
        "timeout_seconds": 240.0,
        "payload": {
            "run_root": str(run),
            "request_sha256": lab.digest(run / "bridge-request.json"),
            "expected_plugins": recipe["order"],
        },
        "job_id": run_id,
        "tool_id": "wrye_bash",
        "instance_id": vfs_instance_id(mo2),
        "profile": "WB315RC",
        "expected_fingerprint": challenge.profile_fingerprint,
        "mutation_targets": [str(p) for p in wrye_mutation_targets(run, mo2, "WB315RC")],
    }
    sidecar = {
        "success": True,
        "engine": "v315",
        "sidecar_version": SIDECAR_VERSION,
        "merger_sha256": MERGER_SHA256,
        "patchers": ["LeveledListsPatcher"],
        "run_id": run_id,
        "profile": "WB315RC",
        "profile_fingerprint": challenge.profile_fingerprint,
        "request_sha256": lab.digest(run / "bridge-request.json"),
        "load_order": request["load_order"],
        "inputs_sha256": request["inputs_sha256"],
        "artifact": {"physical_path": str(artifact), "sha256": lab.digest(artifact)},
    }
    attestation = {**challenge.to_dict(), "visible_sha256": challenge.sha256, "grandchild_sha256": challenge.sha256}
    attestation = {
        k: attestation[k]
        for k in (
            "profile",
            "source_mod",
            "relative_path",
            "profile_fingerprint",
            "visible_sha256",
            "grandchild_sha256",
        )
    }
    report = {
        k: True
        for k in (
            "passed",
            "success",
            "confirmed_terminal",
            "native_terminal_event",
            "candidate_unchanged",
            "launcher_closed",
            "profile_ini_inputs_unchanged",
        )
    }
    job_object = generar_nombre_de_job()
    health_id = str(uuid.uuid4())
    health_job = generar_nombre_de_job()
    event_identity = {"job_id": run_id, "job_object": job_object, "protocol_version": VFS_PROTOCOL_VERSION}
    report.update(
        run_id=run_id,
        terminal_state="confirmed",
        terminality_unknown=False,
        rollback_forbidden=False,
        quarantine_reason=None,
        remaining_processes=[],
        instance_lock_exists=False,
        application_sha256=lab.digest(pathlib.Path(lab.sys.executable)),
        scenario="merge",
        health_preflight=[{"job_id": health_id, "success": True, "exit_code": 0}],
        native_job_object=job_object,
        bridge_events_dropped=0,
        root_exit_code=0,
        bridge_events=[
            {
                "type": "launch_ack",
                "job_id": health_id,
                "job_object": health_job,
                "containment": JOB_LIST_V1,
                "protocol_version": VFS_PROTOCOL_VERSION,
            },
            {
                "type": "event",
                "event": "worker_exit",
                "job_id": health_id,
                "job_object": health_job,
                "protocol_version": VFS_PROTOCOL_VERSION,
                "job_empty": True,
                "wait_ok": True,
                "exit_code": 0,
            },
            {**event_identity, "type": "launch_ack", "containment": JOB_LIST_V1},
            {
                **event_identity,
                "type": "event",
                "event": "worker_exit",
                "job_empty": True,
                "wait_ok": True,
                "exit_code": 0,
            },
        ],
        result={
            "success": True,
            "job_id": run_id,
            "exit_code": 0,
            "outputs": job["mutation_targets"],
            "attestation": attestation,
            "tool_result": {"success": True, "message": "", "semantic_comparison": "PASS", "sidecar": sidecar},
        },
    )
    audit = {"events_count": 3, "violations": [], "path": str(run / "audit.json")}
    sidecar.update(
        schema=1,
        message="",
        audit=audit,
        imports_path=str(run / "imports.json"),
        config={
            "ListsMerger": {
                "sources": {f["plugin"]: sorted(f["tags"]) for f in recipe["sources"]},
                "remove_empty_sublists": False,
            }
        },
    )
    sidecar["artifact"].update(size=artifact.stat().st_size, virtual_path=str(run / "game/Data" / lab.PATCH))
    lab.write(run / "result.json", sidecar)
    lab.write(run / "imports.json", ["bash"])
    lab.write(run / "audit.json", audit)
    lab.write(proof / "after.json", {str(p): tx.inventory(p) for p in wrye_mutation_targets(run, mo2, "WB315RC")})
    report.update(
        case="build",
        variant=None,
        snapshot_complete=True,
        inputs_unchanged=True,
        run_inputs_unchanged=True,
        overwrite_writes_expected=True,
        semantic_equal=True,
        virtual_plugins_physical_absent=True,
        patch_not_activated=True,
    )
    lab.write(proof / "job.json", job)
    lab.write(proof / "report.json", report)
    backend = PreparedWryeBackend(
        mo2, mo2, mo2 / "mods", run / "game", "WB315RC", SimpleNamespace(assert_instance_owned=Mock()), None, None, None
    )
    return backend, prepared, run_id, report


def test_lector_acredita_esp_baseline_con_recibo_y_contexto_consistentes(saved_receipt):
    backend, root, run_id, _ = saved_receipt
    assert backend.verify_saved(root, run_id, "WB315RC")["artifact_verified"] is True


@pytest.mark.parametrize("drift", ["master", "artifact", "attestation", "outputs", "event", "exit-bool"])
def test_lector_no_acredita_drift_ni_evidencia_falsa(saved_receipt, drift):
    backend, root, run_id, report = saved_receipt
    if drift == "master":
        (root / "runs" / run_id / "game/Data/Skyrim.esm").write_bytes(b"cambio ajeno")
    elif drift == "artifact":
        (backend.data_root / "overwrite" / lab.PATCH).write_bytes(b"ESP parcial")
    elif drift == "attestation":
        report["result"]["attestation"]["grandchild_sha256"] = "0" * 64
    elif drift == "outputs":
        report["result"]["outputs"] = []
    elif drift == "event":
        report["bridge_events"][-1]["job_empty"] = False
    else:
        report["result"]["exit_code"] = False
    lab.write(root / "reports" / run_id / "report.json", report)
    with pytest.raises(ValueError):
        backend.verify_saved(root, run_id, "WB315RC")


@pytest.mark.parametrize(
    "drift",
    [
        "missing-job",
        "missing-launch",
        "different-exit-job",
        "different-ack-job",
        "replayed-pair",
        "nonzero-exit",
        "boolean-exit",
        "boolean-root-exit",
        "conflicting-exit",
        "exit-before-launch",
        "wrong-provider",
        "wrong-run",
    ],
)
def test_lector_exige_salida_del_job_nativo_elegido_por_el_broker(saved_receipt, drift):
    from sky_claw.local.mo2.vfs_job_identity import generar_nombre_de_job

    backend, root, run_id, report = saved_receipt
    events = report["bridge_events"]
    ack, exit_event = events[-2:]
    if drift == "missing-job":
        report.pop("native_job_object")
    elif drift == "missing-launch":
        events.remove(ack)
    elif drift == "different-exit-job":
        exit_event["job_object"] = generar_nombre_de_job()
    elif drift == "different-ack-job":
        ack["job_object"] = generar_nombre_de_job()
    elif drift == "replayed-pair":
        ack["job_object"] = exit_event["job_object"] = generar_nombre_de_job()
    elif drift == "nonzero-exit":
        exit_event["exit_code"] = 1
    elif drift == "boolean-exit":
        exit_event["exit_code"] = False
    elif drift == "boolean-root-exit":
        report["root_exit_code"] = False
    elif drift == "conflicting-exit":
        events.append({**exit_event, "exit_code": 1})
    elif drift == "exit-before-launch":
        events[-2:] = [exit_event, ack]
    elif drift == "wrong-provider":
        ack["containment"] = "unsupported"
    else:
        report["run_id"] = str(uuid.uuid4())
    lab.write(root / "reports" / run_id / "report.json", report)

    with pytest.raises(ValueError, match="Job"):
        backend.verify_saved(root, run_id, "WB315RC")


@pytest.mark.parametrize("escenario", lab.LAB_SCENARIOS)
def test_los_ini_locales_del_perfil_evitan_el_aviso_modal_de_mo2(prepared, escenario):
    run_id = str(uuid.uuid4())
    mo2 = prepared / "instances" / run_id / "mo2"
    lab.prepare(prepared, escenario, prepared / "runs" / run_id, mo2)
    perfil = mo2 / "profiles/WB315RC"
    assert "LocalSettings=true" in (perfil / "settings.ini").read_text().splitlines()
    for nombre in ("Skyrim.ini", "SkyrimPrefs.ini", "SkyrimCustom.ini"):
        assert (perfil / nombre).is_file(), nombre
    assert (perfil / "SkyrimCustom.ini").read_text().splitlines() == ["[General]"]


@pytest.mark.parametrize("faltante", ["Skyrim.ini", "SkyrimPrefs.ini", "SkyrimCustom.ini"])
def test_los_ini_locales_incompletos_se_rechazan_sin_reparar_el_perfil(prepared, faltante):
    run_id = str(uuid.uuid4())
    plantilla = prepared / "ejemplo/mo2"
    lab.prepare(prepared, "merge", prepared / "runs" / run_id, plantilla)
    mo2 = prepared / "instances" / run_id / "mo2"
    shutil.copytree(plantilla, mo2, ignore=shutil.ignore_patterns(faltante))
    antes = lab.hashes(mo2)
    with pytest.raises(ValueError, match="INI local ausente"):
        lab.resolve_prepared(prepared, run_id, "WB315RC")
    assert lab.hashes(mo2) == antes


@pytest.mark.parametrize("perdidos", [None, 1, False, "0", -1])
def test_lector_no_valida_una_cola_incompleta_o_sin_contador(saved_receipt, perdidos):
    backend, root, run_id, report = saved_receipt
    if perdidos is None:
        report.pop("bridge_events_dropped")
    else:
        report["bridge_events_dropped"] = perdidos
    lab.write(root / "reports" / run_id / "report.json", report)
    with pytest.raises(ValueError, match="Job"):
        backend.verify_saved(root, run_id, "WB315RC")


@pytest.mark.parametrize("campo", ["close_error", "relay_close_error"])
def test_recibo_con_error_de_cierre_no_acredita_el_parche(saved_receipt, campo):
    backend, root, run_id, report = saved_receipt
    report[campo] = ""
    lab.write(root / "reports" / run_id / "report.json", report)
    with pytest.raises(ValueError):
        backend.verify_saved(root, run_id, "WB315RC")


@pytest.mark.parametrize(
    "cambio",
    [
        None,
        "sin-selector",
        "otra-receta",
        "ajeno",
        "falta",
        "hash",
        "orden",
        "no-activo",
        "otro-mod",
        "selector",
        "sin-orden",
        "duplicado",
        "sin-maestros",
        "catalogo",
    ],
)
def test_lista_con_maestros_conserva_el_mismo_perfil_que_ordeno_loot(prepared, monkeypatch, cambio):
    """Mismo único mod, misma lista LL y sin dar de baja los maestros al cerrar LOOT."""
    from sky_claw.local.tools.stage_readiness import (
        StageReadinessState,
        capturar_perfil,
        construir_evidencia_frescura,
        evaluar_frescura_de_informe,
    )

    run_id = str(uuid.uuid4())
    run, mo = prepared / "runs" / run_id, prepared / "instances" / run_id / "mo2"
    recipe = lab.prepare(prepared, "relev" if cambio == "otra-receta" else "merge", run, mo)
    perfil = mo / "profiles/WB315RC"
    mod = mo / "mods/SyntheticLists"
    entries = {
        p: hashlib.sha256(p.encode("ascii")).hexdigest()
        for p in ("Update.esm", "Dawnguard.esm", "HearthFires.esm", "Dragonborn.esm")
    }
    for name in entries:
        if cambio != "sin-maestros" and not (cambio == "falta" and name == "HearthFires.esm"):
            (mod / name).write_bytes(name.encode("ascii"))
    # Ningún master privado viaja en tests. Sustituir sólo los pins por los de estos datos sintéticos.
    monkeypatch.setattr(lab, "_MAESTROS_OFICIALES", entries, raising=False)
    synthetic = lab.read(prepared / "candidate/fixtures/wb315_ll/matrix.json")["scenarios"][0]
    monkeypatch.setattr(
        lab,
        "_MERGE_CANONICO",
        hashlib.sha256(json.dumps(synthetic, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest(),
        raising=False,
    )
    if cambio != "sin-selector":
        opcion = prepared / "candidate/fixtures/wb315-primary.json"
        lab.write(opcion, {"variant": "otro" if cambio == "selector" else "merge-primary-v1"})
    if cambio == "ajeno":
        (mod / "extra.esp").write_bytes(b"ajeno")
    if cambio == "hash":
        (mod / "Dragonborn.esm").write_bytes(b"hash")
    if cambio == "otro-mod":
        (perfil / "modlist.txt").write_bytes(b"+SyntheticLists\n+Otro\n")
    if cambio == "catalogo":
        path = prepared / "candidate/fixtures/wb315_ll/matrix.json"
        data = lab.read(path)
        data["scenarios"][0]["baseline"]["sha256"] = "f" * 64
        lab.write(path, data)
    activos = recipe["order"][1:]
    orden = ["Skyrim.esm", *entries, *activos]
    real = list(orden)
    if cambio == "orden":
        real[1], real[2] = real[2], real[1]
    if cambio == "duplicado":
        real.insert(2, "Update.esm")
    if cambio in {"sin-orden", "sin-maestros"}:
        real = recipe["order"]
    (perfil / "loadorder.txt").write_text("\n".join(real) + "\n", encoding="utf-8")
    (perfil / "plugins.txt").write_text(
        "".join("*" + n + "\n" for n in (activos[1:] if cambio == "no-activo" else activos)), encoding="utf-8"
    )
    pre = lab.hashes(mo)
    evidencia = construir_evidencia_frescura(capturar_perfil(perfil))
    if cambio is not None:
        with pytest.raises(ValueError):
            lab.resolve_prepared(prepared, run_id, "WB315RC")
    else:
        actual = lab.resolve_prepared(prepared, run_id, "WB315RC")
        assert actual["order"] == orden
        assert actual["expected_inputs"] == {**entries, **recipe["expected_inputs"]}
        assert actual["baseline"] == recipe["baseline"] and actual["sources"] == recipe["sources"]
        assert evaluar_frescura_de_informe(evidencia, perfil=perfil) is StageReadinessState.COMMITTED_FRESH
    assert lab.hashes(mo) == pre


def test_la_receta_con_maestros_esta_pineada_al_catalogo_real():
    fila = lab.read(pathlib.Path(__file__).parent / "fixtures/wb315_ll/matrix.json")["scenarios"][0]
    digest = hashlib.sha256(json.dumps(fila, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()
    assert digest == lab._MERGE_CANONICO
    assert list(lab._MAESTROS_OFICIALES) == ["Update.esm", "Dawnguard.esm", "HearthFires.esm", "Dragonborn.esm"]
    assert all(len(bytes.fromhex(v)) == 32 for v in lab._MAESTROS_OFICIALES.values())


@pytest.mark.parametrize("campo", ["inputs_sha256", "load_order"])
def test_lector_veta_recibo_de_otra_lista_sin_tocar_el_perfil(saved_receipt, campo):
    backend, root, run_id, report = saved_receipt
    perfil = backend.data_root / "profiles/WB315RC"
    pre = lab.hashes(perfil)
    report["result"]["tool_result"]["sidecar"][campo] = [] if campo == "load_order" else {}
    lab.write(root / "reports" / run_id / "report.json", report)
    with pytest.raises(ValueError):
        backend.verify_saved(root, run_id, "WB315RC")
    assert lab.hashes(perfil) == pre


@pytest.mark.parametrize(
    "cambio", ["ausente", "rechazado", "id", "no-vacio", "salida", "mismo-job", "tardio", "sin-acuse"]
)
def test_el_lector_no_confunde_un_health_incompleto_con_el_job_de_la_construccion(saved_receipt, cambio):
    backend, root, run_id, report = saved_receipt
    events = report["bridge_events"]
    if cambio == "ausente":
        report.pop("health_preflight")
    elif cambio == "rechazado":
        report["health_preflight"][0]["success"] = False
    elif cambio == "id":
        report["health_preflight"][0]["job_id"] = run_id
    elif cambio == "no-vacio":
        events[1]["job_empty"] = False
    elif cambio == "salida":
        events[1]["exit_code"] = 1
    elif cambio == "mismo-job":
        events[0]["job_object"] = events[1]["job_object"] = report["native_job_object"]
    elif cambio == "tardio":
        report["bridge_events"] = events[2:] + events[:2]
    else:
        events.pop(0)
    lab.write(root / "reports" / run_id / "report.json", report)
    with pytest.raises(ValueError, match="Job"):
        backend.verify_saved(root, run_id, "WB315RC")


@pytest.mark.parametrize(
    "estado",
    [
        "confirmado",
        "antes-del-informe",
        "antes-del-commit",
        "revertido",
        "otro-run",
        "otro-destino",
        "otro-agente",
        "sin-informe",
        "informe-duplicado",
        "informe-contradictorio",
        "id-ausente",
        "id-bool",
        "id-ajeno",
        "tipo-ambiguo",
        "tx-ajena",
        "informe-degradado",
    ],
)
@pytest.mark.usefixtures("autoridad_etapa6")
async def test_verificar_exige_el_commit_del_mismo_run_aunque_el_esp_sea_valido(saved_receipt, monkeypatch, estado):
    """El controlador puede faltar entre publicar report.json y confirmar su transacción."""
    from dataclasses import replace

    from sky_claw.app.db.journal import OperationJournal
    from sky_claw.app.db.locks import DistributedLockManager
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.app.orchestrator.preview.action_manifest import build_action_manifest
    from sky_claw.app.orchestrator.preview.flight_report import build_flight_report
    from sky_claw.local.mo2.vfs_broker import vfs_instance_id

    modelo, root, run_id, receipt = saved_receipt
    controller = root / "controller"
    coordination = controller / "home/.sky_claw/state/locks"
    coordination.mkdir(parents=True)
    locks = DistributedLockManager(db_path=coordination / "locks.db")
    snapshots = FileSnapshotManager(snapshot_dir=controller / "snapshots")
    journal = OperationJournal(db_path=coordination / "journal.db")
    mo2 = modelo.data_root
    ident = vfs_instance_id(mo2)

    @asynccontextmanager
    async def hold():
        yield

    broker = SimpleNamespace(
        assert_instance_owned=Mock(),
        _instance_id=ident,
        _state_dir=controller / "home/.sky_claw/vfs_bridge" / ident,
        quarantine_reason=None,
        prestamo_etapa6=lambda **kwargs: nullcontext(),
        hold_instance_ownership=hold,
    )
    monkeypatch.setattr(lab, "admit", lambda root, **kwargs: root)
    backend = replace(modelo, broker=broker, lock_manager=locks, snapshot_manager=snapshots, journal=journal)
    await locks.initialize()
    try:
        await snapshots.initialize()
        await journal.open()
        from tests.test_wrye_bash_guard_loot import _emitir_flight_report_real_loot

        await _emitir_flight_report_real_loot(coordination / "journal.db", mo2 / "profiles/WB315RC/plugins.txt")
        agente = "wb315-native-stage6"
        tx = await journal.begin_transaction(description="otro" if estado == "tx-ajena" else agente, agent_id=agente)
        if estado != "id-ausente":
            receipt["journal_transaction_id"] = {"id-bool": True, "id-ajeno": tx + 10}.get(estado, tx)
        lab.write(root / "reports" / run_id / "report.json", receipt)
        destinos = receipt["result"]["outputs"][:]
        if estado == "otro-destino":
            destinos[0] = str(root / "runs" / str(uuid.uuid4()))
        manifest = build_action_manifest(
            ritual_id="wb315-" + (str(uuid.uuid4()) if estado == "otro-run" else run_id),
            tool="Wrye Bash",
            tool_version="315",
            target_files=destinos,
            snapshots=[],
            summary="Corrida experimental WB315",
        )
        await journal.persist_action_manifest(manifest, agent_id=agente, transaction_id=tx)
        flight = build_flight_report(
            manifest=manifest,
            transaction_status="committed",
            post_run_validation={
                "success": 1 if estado == "tipo-ambiguo" else estado != "informe-contradictorio",
                "terminal_state": "confirmed",
                "quarantine": False,
                "rollback_verified": False,
            },
        )
        if estado == "informe-degradado":
            flight = flight.model_copy(update={"degraded": True})
        if estado not in {"antes-del-informe", "sin-informe"}:
            for _ in range(2 if estado == "informe-duplicado" else 1):
                await journal.persist_flight_report(
                    flight, agent_id="ajeno" if estado == "otro-agente" else agente, transaction_id=tx
                )
        if estado == "revertido":
            await journal.mark_transaction_rolled_back(tx)
        elif estado not in {"antes-del-informe", "antes-del-commit"}:
            await journal.commit_transaction(tx)

        # Una conexión nueva representa la relectura posterior al cierre del controlador.
        await journal.close()
        journal = OperationJournal(db_path=coordination / "journal.db")
        await journal.open()
        backend = replace(backend, journal=journal)
        previo = await journal.get_transaction(tx)
        entradas = await journal.get_operations_by_transaction(tx)
        sello = lab.hashes(mo2)
        assert backend.verify_saved(root, run_id, "WB315RC")["artifact_verified"] is True
        if estado == "confirmado":
            respuesta = await backend(profile="WB315RC", fase="verificar")
            assert respuesta["success"] is True and respuesta["patch_inactive"] is True
        else:
            with pytest.raises(ValueError, match="transacción"):
                await backend(profile="WB315RC", fase="verificar")
        assert await journal.get_transaction(tx) == previo
        assert await journal.get_operations_by_transaction(tx) == entradas
        assert lab.hashes(mo2) == sello
    finally:
        await journal.close()
        await locks.close()


@pytest.mark.parametrize(
    "cambio",
    [
        "infraccion",
        "contador-bool",
        "contador-distinto",
        "contador-vacio",
        "imports-gui",
        "imports-incompletos",
        "motor-diferente",
        "hash-desvinculado",
        "postimagen-ajena",
        "config-diferente",
        "otra-ruta",
        "tamano-bool",
        "schema-bool",
        "contador-cruzado",
        "cuarentena-vacia",
        "faltan-inputs",
        "modo-distinto",
    ],
)
def test_verificar_revalida_la_auditoria_de_motor_y_su_postimagen(saved_receipt, cambio):
    """Una copia exitosa en report.json no puede tapar evidencia perdida o contradictoria."""
    from sky_claw.local.mo2 import wb315_transaction as tx

    backend, root, run_id, report = saved_receipt
    run, proof = root / "runs" / run_id, root / "reports" / run_id
    artifact = backend.data_root / "overwrite" / lab.PATCH
    previo = lab.digest(artifact)
    copia = report["result"]["tool_result"]["sidecar"]
    audit = copia["audit"]
    if cambio in {"infraccion", "contador-bool", "contador-vacio"}:
        if cambio == "infraccion":
            audit["violations"].append("open")
        else:
            audit["events_count"] = True if cambio == "contador-bool" else 0
        lab.write(run / "audit.json", audit)
        lab.write(run / "result.json", copia)
    elif cambio == "contador-cruzado":
        audit["events_count"] = True
        lab.write(run / "audit.json", {**audit, "events_count": 1})
        lab.write(run / "result.json", copia)
    elif cambio in {"config-diferente", "otra-ruta", "tamano-bool", "schema-bool"}:
        if cambio == "config-diferente":
            copia["config"]["ListsMerger"]["remove_empty_sublists"] = 0
        elif cambio == "otra-ruta":
            copia["artifact"]["virtual_path"] = str(run / "extra.esp")
        elif cambio == "tamano-bool":
            copia["artifact"]["size"] = True
        else:
            copia["schema"] = True
        lab.write(run / "result.json", copia)
    elif cambio == "contador-distinto":
        lab.write(run / "audit.json", {**audit, "events_count": audit["events_count"] + 1})
    elif cambio in {"imports-gui", "imports-incompletos"}:
        lab.write(run / "imports.json", ["bash.gui"] if cambio == "imports-gui" else [])
    elif cambio == "motor-diferente":
        lab.write(run / "result.json", {**copia, "engine": "otro"})
    elif cambio == "hash-desvinculado":
        # Incluso una lista permitida y no vacía debe estar ligada a la postimagen.
        lab.write(run / "imports.json", ["bash.otra_lista"])
    elif cambio == "cuarentena-vacia":
        report["quarantine_reason"] = ""
    elif cambio == "faltan-inputs":
        report.pop("run_inputs_unchanged")
    elif cambio == "modo-distinto":
        report["case"] = "disconnect"
    if cambio != "hash-desvinculado":
        post = lab.read(proof / "after.json")
        post[str(run)] = tx.inventory(run)
        if cambio == "postimagen-ajena":
            post[str(run)]["audit.json"] = "a" * 64
        lab.write(proof / "after.json", post)
    lab.write(proof / "report.json", report)
    with pytest.raises(ValueError):
        backend.verify_saved(root, run_id, "WB315RC")
    assert lab.digest(artifact) == previo


@pytest.mark.parametrize("fase", ["preparar", "verificar"])
@pytest.mark.parametrize("bloqueo", ["sin-cutover", "reservado", "ocupado", "cierre-incierto", "loot-obsoleto"])
async def test_ambas_fases_obedecen_a_la_autoridad_durable_del_orden(
    prepared, estado_durable_real, monkeypatch, fase, bloqueo
):
    """No confundir una lease de D-01 con la reserva no expirable de LOOT y Grass."""
    import asyncio
    from contextlib import nullcontext

    from sky_claw.app.db.journal import OperationJournal
    from sky_claw.app.db.load_order_coordination import (
        CutoverNoProvisionadoError,
        LoadOrderCoordination,
        ReservaPendienteError,
        estado_reserva,
        provisionar_cutover,
    )
    from sky_claw.app.db.locks import DistributedLockManager
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.config import Config, SystemPaths
    from sky_claw.local.mo2.vfs_broker import vfs_instance_id
    from sky_claw.local.mo2.wrye_bash_binding import PreparedWryeBackend
    from tests.test_wrye_bash_guard_loot import _emitir_flight_report_real_loot

    run_id = str(uuid.uuid4())
    mo2 = prepared / "instances" / run_id / "mo2"
    run = prepared / "runs" / run_id
    lab.prepare(prepared, "merge", run, mo2)
    controller = prepared / "controller"
    base = controller / "home/.sky_claw"
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_DIR", base)
    state = SystemPaths.runtime_state_dir()
    assert state == base / "state"
    if bloqueo != "sin-cutover":
        await provisionar_cutover("Fixture de laboratorio nuevo y exclusivo")
    lockdir = state / "locks"
    lockdir.mkdir(parents=True)
    locks = DistributedLockManager(db_path=lockdir / "locks.db")
    snapshots = FileSnapshotManager(snapshot_dir=controller / "snapshots")
    plugins = mo2 / "profiles/WB315RC/plugins.txt"
    await _emitir_flight_report_real_loot(lockdir / "journal.db", plugins)
    if bloqueo == "loot-obsoleto":
        # Un comentario no altera la huella de LOOT. Un complemento nuevo e
        # inactivo sí la altera sin modificar el orden activo de la receta.
        from sky_claw.local.tools.stage_readiness import huella_perfil

        huella = huella_perfil(plugins.parent, outputs_plugins=())
        plugins.write_bytes(plugins.read_bytes() + b"OtroModInactivo.esp\n")
        assert huella_perfil(plugins.parent, outputs_plugins=()) != huella
        assert lab.resolve_prepared(prepared, run_id, "WB315RC")["scenario"] == "merge"
    journal = OperationJournal(db_path=lockdir / "journal.db")
    ident = vfs_instance_id(mo2)
    broker = SimpleNamespace(
        _instance_id=ident,
        _state_dir=base / "vfs_bridge" / ident,
        quarantine_reason=None,
        hold_instance_ownership=nullcontext,
        prestamo_etapa6=lambda **kw: nullcontext(),
    )
    backend = PreparedWryeBackend(mo2, mo2, mo2 / "mods", run / "game", "WB315RC", broker, locks, snapshots, journal)
    monkeypatch.setattr(lab, "admit", lambda root, **kw: root)
    llamadas = []

    async def interrumpir(*args, **kw):
        llamadas.append("preparar")
        await kw["owner_check"]()
        if bloqueo != "cierre-incierto":
            raise AssertionError("construcción sin exclusión")
        raise asyncio.CancelledError()

    def verificar(*args):
        llamadas.append("verificar")
        if bloqueo != "cierre-incierto":
            raise AssertionError("verificación sin exclusión")
        raise asyncio.CancelledError()

    monkeypatch.setattr(lab, "execute", interrumpir)
    monkeypatch.setattr(PreparedWryeBackend, "verify_saved", verificar)
    await locks.initialize()
    try:
        await snapshots.initialize()
        await journal.open()
        if bloqueo == "cierre-incierto":
            with pytest.raises(asyncio.CancelledError):
                await backend(profile="WB315RC", fase=fase)
            assert llamadas == [fase]
            pendiente = await estado_reserva()
            # Verificar sólo lee. Crear el proceso sí requiere evidencia de cierre.
            assert not pendiente.lease_vigente
            if fase == "preparar":
                assert pendiente.token and pendiente.agente == "wb315-native-stage6"
                with pytest.raises(ReservaPendienteError):
                    await backend(profile="WB315RC", fase="verificar")
            else:
                assert pendiente.token is None
            return
        if bloqueo == "sin-cutover":
            with pytest.raises(CutoverNoProvisionadoError):
                await backend(profile="WB315RC", fase=fase)
            assert not (state / "load_order").exists()
        elif bloqueo == "loot-obsoleto":
            respuesta = await backend(profile="WB315RC", fase=fase)
            assert respuesta["reason"] == "EtapaPreviaFaltante"
            assert (await estado_reserva()).token is None
        else:
            async with LoadOrderCoordination() as otra:
                assert otra.db_path == state / "load_order/locks.db"
                tx = otra.transaccion(agent_id="grass-cache", snapshot_manager=snapshots)
                if bloqueo == "reservado":
                    with pytest.raises(RuntimeError, match="interrupción"):
                        async with tx:
                            tx.iniciar_mutacion()
                            raise RuntimeError("interrupción")
                    original = await estado_reserva()
                    assert original.token and not original.lease_vigente
                    with pytest.raises(ReservaPendienteError):
                        await backend(profile="WB315RC", fase=fase)
                    assert await estado_reserva() == original
                else:
                    async with tx:
                        tx.acreditar_cierre()
                        with pytest.raises(ReservaPendienteError):
                            await backend(profile="WB315RC", fase=fase)
                        await tx.assert_owned()
        assert not llamadas
        assert not (prepared / "reports" / run_id).exists()
    finally:
        await journal.close()
        await locks.close()


@pytest.mark.parametrize(
    "cambio",
    [
        "payload",
        "sin-payload",
        "duplicado",
        "resultado-interno",
        "contador-interno",
        "previo",
        "faltante",
        "sobre-escritura",
    ],
)
def test_recibo_liga_el_payload_la_postimagen_y_el_motor(saved_receipt, cambio):
    backend, root, uid, doc = saved_receipt
    proof = root / "reports" / uid
    job = lab.read(proof / "job.json")
    if cambio == "payload":
        job["payload"]["request_sha256"] = "e" * 64
    elif cambio == "sin-payload":
        job.pop("payload")
    elif cambio == "duplicado":
        job["mutation_targets"].append(job["mutation_targets"][0])
    elif cambio in {"resultado-interno", "contador-interno"}:
        sidecar = doc["result"]["tool_result"]["sidecar"]
        if cambio == "contador-interno":
            sidecar["audit"]["events_count"] = 3.0
        else:
            sidecar["config"]["ListsMerger"]["remove_empty_sublists"] = 0
        lab.write(proof / "report.json", doc)
    elif cambio == "previo":
        snap = lab.read(proof / "snapshot.json")
        snap[str(backend.data_root / "overwrite")]["before"][lab.PATCH] = "0" * 64
        lab.write(proof / "snapshot.json", snap)
    elif cambio == "faltante":
        (root / "runs" / uid / "audit.json").rename(proof / "ausente.json")
    else:
        post = lab.read(proof / "after.json")
        post[str(backend.data_root / "overwrite")][lab.PATCH] = "1" * 64
        lab.write(proof / "after.json", post)
    lab.write(proof / "job.json", job)
    with pytest.raises((ValueError, FileNotFoundError)):
        backend.verify_saved(root, uid, "WB315RC")


def test_la_lectura_de_coordinacion_no_provisiona_una_base_ni_el_orden(tmp_path):
    from sky_claw.local.mo2.wrye_bash_contract import stage6_coordination_databases

    controller = tmp_path / "controller"
    locks = controller / "home/.sky_claw/state/locks"
    assert stage6_coordination_databases(controller) == (locks / "locks.db", locks / "journal.db")
    assert not controller.exists()


@pytest.mark.parametrize("recurso", ["marca_de_prueba", "locks.db", "locks.db-wal", "locks.db-shm", "locks.db-journal"])
def test_stage6_rechaza_el_alias_del_recurso_elegido_por_coordinacion(tmp_path, monkeypatch, recurso):
    """Cambiar el nombre en la autoridad no debe saltarse el veto de hardlinks."""
    from sky_claw.app.db import load_order_coordination as orden
    from sky_claw.local.mo2.wrye_bash_contract import stage6_coordination_databases

    monkeypatch.setattr(orden, "_NOMBRE_MARCA", "marca_de_prueba")
    controller = tmp_path / "controller"
    order = controller / "home/.sky_claw/state/load_order"
    order.mkdir(parents=True)
    otro = tmp_path / "testigo"
    otro.write_bytes(b"ajeno")
    p = order / recurso
    p.hardlink_to(otro)
    assert p.samefile(otro)
    with pytest.raises(ValueError, match="hardlink"):
        stage6_coordination_databases(controller)
    assert p.samefile(otro) and otro.read_bytes() == b"ajeno"
    assert list(order.iterdir()) == [p] and not (order.parent / "locks").exists()


def test_stage6_veta_un_reparse_desconocido_en_la_marca_sin_resolverlo(tmp_path, monkeypatch):
    from sky_claw.app.db import load_order_coordination as orden
    from sky_claw.local.mo2.wrye_bash_contract import stage6_coordination_databases

    monkeypatch.setattr(orden, "_NOMBRE_MARCA", "marca_de_prueba")
    controller = tmp_path / "controller"
    marca = controller / "home/.sky_claw/state/load_order/marca_de_prueba"
    marca.parent.mkdir(parents=True)
    marca.write_bytes(b"intacto")
    original = pathlib.Path.lstat

    def con_reparse(path, *args, **kwargs):
        value = original(path, *args, **kwargs)
        if path == marca:
            return SimpleNamespace(
                st_mode=value.st_mode, st_nlink=1, st_file_attributes=0x400, st_reparse_tag=0x9000001A
            )
        return value

    with monkeypatch.context() as m:
        m.setattr(pathlib.Path, "lstat", con_reparse)
        with pytest.raises(ValueError, match="reparse"):
            stage6_coordination_databases(controller)
    assert marca.read_bytes() == b"intacto" and not (marca.parent.parent / "locks").exists()


@pytest.mark.parametrize("autoridad", ["D-01", "B4"])
@pytest.mark.parametrize("despues", ["apertura", "manifiesto", "ejecucion", "informe"])
async def test_cada_emision_de_wb315_se_detiene_si_cae_una_autoridad(
    prepared, autoridad_etapa6, monkeypatch, autoridad, despues
):
    """La DB sigue en el laboratorio. Sólo la consulta de titularidad pierde su fila."""
    from contextlib import AsyncExitStack

    from sky_claw.app.db.journal import OperationJournal, TransactionStatus
    from sky_claw.app.db.load_order_coordination import estado_reserva
    from sky_claw.app.db.locks import DistributedLockManager, LockLeaseLostError
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.local.mo2.vfs_broker import vfs_instance_id
    from sky_claw.local.mo2.wrye_bash_binding import PreparedWryeBackend
    from tests.test_wrye_bash_guard_loot import _emitir_flight_report_real_loot

    uid = str(uuid.uuid4())
    run, mo = prepared / "runs" / uid, prepared / "instances" / uid / "mo2"
    lab.prepare(prepared, "merge", run, mo)
    state = autoridad_etapa6
    locks = state / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    await _emitir_flight_report_real_loot(locks / "journal.db", mo / "profiles/WB315RC/plugins.txt")
    ident = vfs_instance_id(mo)
    broker = SimpleNamespace(
        _instance_id=ident,
        _state_dir=state.parent / "vfs_bridge" / ident,
        quarantine_reason=None,
        prestamo_etapa6=lambda **kw: nullcontext(),
        hold_instance_ownership=nullcontext,
    )
    d01 = DistributedLockManager(db_path=locks / "locks.db")
    snapshots = FileSnapshotManager(snapshot_dir=prepared / "controller/snapshots")
    journal = OperationJournal(db_path=locks / "journal.db")
    backend = PreparedWryeBackend(mo, mo, mo / "mods", run / "game", "WB315RC", broker, d01, snapshots, journal)
    eventos = []
    txs = []
    perdidas = []
    db = (locks if autoridad == "D-01" else state / "load_order") / "locks.db"
    consultar = DistributedLockManager.get_lock_info

    async def perder(self, resource_id):
        actual = await consultar(self, resource_id)
        if resource_id == "load-order" and pathlib.Path(self._db_path) == db and despues in eventos:
            assert actual is not None and actual.agent_id == "wb315-native-stage6"
            perdidas.append(autoridad)
            return None
        return actual

    def observar(fn, evento):
        async def registrar(*a, **kw):
            resultado = await fn(*a, **kw)
            if evento == "apertura":
                txs.append(resultado)
            eventos.append(evento)
            return resultado

        return registrar

    async def ejecutar(*args, **kw):
        assert kw["journal_transaction_id"] == txs[0]
        recibo = prepared / "reports" / uid / "report.json"
        recibo.parent.mkdir(parents=True)
        lab.write(
            recibo,
            dict(
                run_id=uid,
                journal_transaction_id=txs[0],
                terminal_state="unknown",
                confirmed_terminal=False,
                terminality_unknown=True,
                instance_lock_exists=True,
            ),
        )
        eventos.append("ejecucion")

    monkeypatch.setattr(lab, "admit", lambda root, **kw: root)
    monkeypatch.setattr(lab, "execute", ejecutar)
    monkeypatch.setattr(DistributedLockManager, "get_lock_info", perder)
    for nombre, evento in [
        ("begin_transaction", "apertura"),
        ("persist_action_manifest", "manifiesto"),
        ("persist_flight_report", "informe"),
    ]:
        monkeypatch.setattr(journal, nombre, observar(getattr(journal, nombre), evento))

    async with AsyncExitStack() as fin:
        fin.push_async_callback(d01.close)
        fin.push_async_callback(journal.close)
        await d01.initialize()
        await snapshots.initialize()
        await journal.open()
        with pytest.raises(LockLeaseLostError):
            await backend(profile="WB315RC", fase="preparar")
        assert perdidas and len(txs) == 1
        esperados = ["apertura", "manifiesto", "ejecucion", "informe"]
        assert eventos == esperados[: esperados.index(despues) + 1]
        await journal.close()
        await journal.open()
        tx = await journal.get_transaction(txs[0])
        assert tx is not None and tx.status == TransactionStatus.PENDING
        filas = await journal.get_operations_by_transaction(txs[0])
        assert len(filas) == int("manifiesto" in eventos) + int("informe" in eventos)
        reserva = await estado_reserva(state_root=state)
        assert reserva.agente == "wb315-native-stage6" and reserva.token and not reserva.lease_vigente
        assert not any((mo / "overwrite").iterdir()) and lab.patch_not_activated(
            mo / "profiles/WB315RC/plugins.txt", run / "game/Data"
        )


# La lista es enteramente sintética. No se necesitan assets de Bethesda.
def _lineas_g36(entradas):
    return "".join(n + "\r\n" for n in entradas).encode("ascii")


def _ampliada_g36():
    base = ("Skyrim.esm", "Update.esm", "Dawnguard.esm", "HearthFires.esm", "Dragonborn.esm")
    cc = (
        "ccBGSSSE001-Fish.esm",
        "ccQDRSSE001-SurvivalMode.esl",
        "ccBGSSSE037-Curios.esl",
        "ccBGSSSE025-AdvDSGS.esm",
        "_ResourcePack.esl",
    )
    originales = ("SkyClawListBase.esp", "SkyClawFixtureA.esp", "SkyClawFixtureB.esp")
    lotes = tuple(f"RC6Batch{i:02d}_{k}.esp" for i in range(1, 21) for k in ("Base", "A", "B"))
    testigo = "G36TestigoInactivo.esp"
    return (*base, *cc, "SnowOverSkyrim.esp", *originales, *lotes), testigo


def _perfil_reabierto_por_mo2(perfil, cambio):
    """Reproduce las tres listas que guardó MO2 sobre los 65 proveedores de esta receta."""
    cabecera = "# This file was automatically generated by Mod Organizer."
    anexos = [
        "*Creation Club: _ResourcePack",
        "*Creation Club: ccBGSSSE001-Fish",
        "*Creation Club: ccBGSSSE025-AdvDSGS",
        "*Creation Club: ccBGSSSE037-Curios",
        "*Creation Club: ccQDRSSE001-SurvivalMode",
        "*DLC: Dawnguard",
        "*DLC: Dragonborn",
        "*DLC: HearthFires",
    ]
    huellas = {
        "modlist": "e02c04031f4f61dadfa6cb02630a0349c436b56fb183711e37a2d2d075688add",
        "plugins": "046d116330b2b1fc6673da2a533e89c1b1b108b8a2b01f379d13f06c4c867dd5",
        "loadorder": "4db2e210c4686203ce5168c2b613947b016f3fbdae8dd94422bee82009a12e6d",
    }
    for nombre, huella in huellas.items():
        ruta = perfil / f"{nombre}.txt"
        filas = [cabecera, *ruta.read_text(encoding="ascii").splitlines()]
        if nombre == "modlist":
            filas.extend(anexos)
        assert hashlib.sha256(_lineas_g36(filas)).hexdigest() == huella
        if nombre == "modlist":
            if cambio == "mo2-falta-dlc":
                filas.pop()
            if cambio == "mo2-duplicado":
                filas.append(filas[-1])
            if cambio == "mo2-extra":
                filas.append("*DLC: Otro")
            if cambio == "mo2-prioridad":
                filas[1], filas[2] = filas[2], filas[1]
            if cambio == "mo2-desorden":
                filas[-1], filas[-2] = filas[-2], filas[-1]
            if cambio == "mo2-desplazado":
                filas.insert(1, filas.pop(-8))
            if cambio == "mo2-falso":
                filas[-1] = "*Ajeno"
            if cambio == "mo2-activado":
                filas[-1] = "+DLC: HearthFires"
            if cambio == "mo2-deshabilitado":
                filas[-1] = "-DLC: HearthFires"
            if cambio == "mo2-espacio":
                filas[-1] += " "
            if cambio == "mo2-diferente":
                filas[-1] = filas[-1].swapcase()
        if cambio == "mo2-testigo" and nombre == "plugins":
            filas[-1] = "*" + filas[-1]
        ruta.write_bytes(_lineas_g36(filas))


@pytest.mark.parametrize(
    "cambio",
    [
        None,
        "completo",
        "hash",
        "capa",
        "sin-testigo",
        "control-activo",
        "orden",
        "prioridad",
        "captura-unica",
        "grafia-duplicada",
        "deshabilitado-ajeno",
        "mo2-oficial",
        "mo2-falta-dlc",
        "mo2-duplicado",
        "mo2-extra",
        "mo2-prioridad",
        "mo2-desorden",
        "mo2-desplazado",
        "mo2-falso",
        "mo2-activado",
        "mo2-deshabilitado",
        "mo2-espacio",
        "mo2-diferente",
        "mo2-testigo",
        "modlist-ilegible",
        "sin-destino-previo",
        "sin-destino-relectura",
        "ruta-mods-ajena",
        "cc",
        "selector",
        "baseline",
        "oculto",
        "fuentes",
        "primario-previo",
        "proveedor-previo",
        "primario",
        "intruso",
        "oficial-virtual",
        "catalogo",
        "ajeno",
    ],
)
def test_lista_g36_verifica_la_instancia_completa_sin_mutarla(prepared, monkeypatch, cambio):
    uid = str(uuid.uuid4())
    run, mo = prepared / "runs" / uid, prepared / "instances" / uid / "mo2"
    directorio = prepared / "candidate/fixtures"
    row = lab.read(directorio / "wb315_ll/matrix.json")["scenarios"][0]
    activos, testigo = _ampliada_g36()
    origen = prepared / "game-assets/g36"
    data = origen / "Data"
    data.mkdir(parents=True)
    for plugin in activos[1:10]:
        (data / plugin).write_bytes(plugin.encode("ascii"))
    nombres = {
        "Seasons - solo ESP": activos[10],
        **{p[:-4]: p for p in activos[11:]},
        "Testigo de orden inactivo": testigo,
    }
    for mod, plugin in nombres.items():
        carpeta = origen / "mods" / mod
        carpeta.mkdir(parents=True)
        cuerpo = (
            (directorio / "wb315_ll/merge" / plugin).read_bytes()
            if plugin in activos[11:14]
            else plugin.encode("ascii")
        )
        (carpeta / plugin).write_bytes(cuerpo)

    def pin(datos):
        return hashlib.sha256(json.dumps(datos, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()

    # Sólo se reemplazan los pines de los datos privados por los de este caso.
    monkeypatch.setattr(lab, "_MERGE_CANONICO", pin(row))
    monkeypatch.setattr(lab, "_G36_PROVEEDORES", pin(lab.hashes(origen / "mods")), raising=False)
    monkeypatch.setattr(lab, "_G36_PRIMARIOS", pin(lab.hashes(data)), raising=False)
    ref = directorio / "wb315_ll/g36.esp"
    ref.write_bytes(b"baseline unitario")
    monkeypatch.setattr(lab, "_G36_REFERENCIA", lab.digest(ref), raising=False)
    selector = directorio / "wb315-primary.json"
    lab.write(selector, {"variant": "merge-g36-v2"})
    if cambio in {"primario-previo", "proveedor-previo"}:
        ruta = data / "Update.esm" if cambio == "primario-previo" else origen / "mods/RC6Batch01_A/RC6Batch01_A.esp"
        ruta.write_bytes(b"modificado")
        with pytest.raises(ValueError):
            lab.prepare(prepared, "merge", run, mo)
        return
    if cambio == "sin-destino-previo":
        destino = Mock(side_effect=ValueError("destino WB no disponible"))
        monkeypatch.setattr(lab, "wrye_mutation_targets", destino)
        with pytest.raises(ValueError, match="destino WB no disponible"):
            lab.prepare(prepared, "merge", run, mo)
        destino.assert_called_once_with(run, mo, "WB315RC")
        assert not (mo / "mods").exists()
        return
    lab.prepare(prepared, "merge", run, mo)
    if cambio == "ruta-mods-ajena":
        ini = mo / "ModOrganizer.ini"
        texto = ini.read_text(encoding="utf-8")
        destino_ajeno = (prepared / "otra-instancia").as_posix()
        ini.write_text(texto.replace("[Settings]\n", f"[Settings]\nmod_directory={destino_ajeno}\n"), encoding="utf-8")
    mods = mo / "mods"
    perfil = mo / "profiles/WB315RC"
    assert lab.hashes(mods) == lab.hashes(origen / "mods")
    assert lab.hashes(run / "game/Data") == {"Skyrim.esm": row["prerequisites"][0]["sha256"], **lab.hashes(data)}
    if cambio == "selector":
        lab.write(selector, {"variant": "merge-g36-v1"})
    if cambio == "cc":
        (run / "game/Skyrim.ccc").write_bytes(b"")
    if cambio == "primario":
        (run / "game/Data/Update.esm").write_bytes(b"divergente")
    if cambio == "intruso":
        (run / "game/Data/SnowOverSkyrim.esp").write_bytes(b"sombra")
    if cambio == "oficial-virtual":
        (mods / "Seasons - solo ESP/Update.esm").write_bytes((data / "Update.esm").read_bytes())
    fuentes = [{"plugin": p, "tags": []} for p in activos[11:] if "Base" not in p]
    manifest = lab.read(run / "manifest.json")
    assert manifest["patchers"]["Leveled Lists"]["sources"] == fuentes
    if cambio in (None, "completo", "mo2-oficial"):
        assert lab.resolve_prepared(prepared, uid, "WB315RC")["order"] == list(activos)
    if cambio == "fuentes":
        manifest["patchers"]["Leveled Lists"]["sources"] = fuentes[:-1]
        lab.write(run / "manifest.json", manifest)
    proveedores = ["+" + mod for mod in reversed(nombres)]
    if cambio == "prioridad":
        proveedores.reverse()
    if cambio == "grafia-duplicada":
        proveedores.append(proveedores[0].swapcase())
    if cambio == "deshabilitado-ajeno":
        proveedores.append("-Ajeno")
    modlist = perfil / "modlist.txt"
    modlist.write_bytes(b"\xff" if cambio == "modlist-ilegible" else _lineas_g36(proveedores))
    orden = [*activos, testigo]
    if cambio == "orden":
        orden[-2], orden[-3] = orden[-3], orden[-2]
    (perfil / "loadorder.txt").write_bytes(_lineas_g36(orden))
    estrellas = ["*" + p for p in (activos if cambio == "completo" else activos[10:])]
    if cambio != "sin-testigo":
        estrellas.append(("*" if cambio == "control-activo" else "") + testigo)
    (perfil / "plugins.txt").write_bytes(_lineas_g36(estrellas))
    if cambio and cambio.startswith("mo2-"):
        _perfil_reabierto_por_mo2(perfil, cambio)
    if cambio == "hash":
        (mods / "RC6Batch20_B/RC6Batch20_B.esp").write_bytes(b"otro")
    if cambio == "oculto":
        (mods / "Testigo de orden inactivo" / testigo).write_bytes(b"cambio")
    if cambio == "capa":
        (mods / "RC6Batch01_Base" / activos[10]).write_bytes(activos[10].encode("ascii"))
    if cambio == "ajeno":
        (mods / "Otro").mkdir()
    if cambio == "catalogo":
        archivo = directorio / "wb315_ll/matrix.json"
        data = lab.read(archivo)
        data["scenarios"][0]["baseline"]["sha256"] = "f" * 64
        lab.write(archivo, data)
    if cambio == "baseline":
        ref.write_bytes(b"baseline modificado")
    antes = lab.hashes(prepared)
    if cambio in (None, "completo", "mo2-oficial"):
        receta = lab.resolve_prepared(prepared, uid, "WB315RC")
        assert receta == lab.receta_del_perfil(prepared, mo, row)
        assert receta["order"] == list(activos) and len(activos) == 74
        assert receta["sources"] == fuentes and len(fuentes) == 42
        assert receta["baseline"]["sha256"] == lab.digest(ref)
        assert receta["baseline"]["path"] == "g36.esp"
        assert set(receta["expected_inputs"]) == set(activos[1:])
    elif cambio == "sin-destino-relectura":
        destino = Mock(side_effect=ValueError("destino WB no disponible"))
        monkeypatch.setattr(lab, "wrye_mutation_targets", destino)
        with pytest.raises(ValueError, match="destino WB no disponible"):
            lab.receta_del_perfil(prepared, mo, row)
        destino.assert_called_once_with(run, mo, "WB315RC")
    elif cambio == "captura-unica":
        # La prioridad efectiva y las filas admitidas deben describir la misma versión.
        aperturas = []
        abrir = pathlib.Path.open

        def registrar(ruta, *args, **kwargs):
            if ruta == modlist:
                aperturas.append(ruta)
            return abrir(ruta, *args, **kwargs)

        with monkeypatch.context() as parche:
            parche.setattr(pathlib.Path, "open", registrar)
            assert lab.receta_del_perfil(prepared, mo, row)["order"] == list(activos)
        assert aperturas == [modlist]
    elif cambio in ("grafia-duplicada", "modlist-ilegible"):
        motivo = "repite el mod" if cambio == "grafia-duplicada" else "no se pudo leer el modlist"
        with pytest.raises(VfsAttestationError, match=motivo):
            lab.resolve_prepared(prepared, uid, "WB315RC")
    else:
        with pytest.raises(ValueError):
            lab.resolve_prepared(prepared, uid, "WB315RC")
    assert antes == lab.hashes(prepared)


@pytest.mark.parametrize(
    "cambio",
    [None, "pre", "sin-backup", "inactivo", "orden", "parche", "omitir", "parcial", "ajeno", "cc", "duplicado"],
)
def test_lista_g36_acepta_solo_reescritura_local_exacta_del_motor(tmp_path, cambio):
    from sky_claw.local.mo2 import wb315_transaction as tx

    activos, inactivo = _ampliada_g36()
    local = tmp_path / "local/Skyrim Special Edition"
    local.mkdir(parents=True)
    (tmp_path / "game").mkdir()
    (tmp_path / "game/Skyrim.ccc").write_bytes(_lineas_g36(activos[5:10]) if cambio != "cc" else b"otro")
    (local / "loadorder.txt").write_bytes(_lineas_g36((*activos, inactivo)))
    previo = _lineas_g36(["*" + p for p in activos] + [inactivo])
    plugins = local / "plugins.txt"
    plugins.write_bytes(previo if cambio != "pre" else previo + b"otro")
    antes = tx.inventory(tmp_path)
    if cambio != "sin-backup":
        (local / "plugins.txt.bak").write_bytes(plugins.read_bytes())
    salida = ["*" + p for p in activos[10:]]
    if cambio == "orden":
        salida.reverse()
    if cambio == "ajeno":
        salida[-1] = "*Otro.esp"
    if cambio == "parcial":
        salida.insert(0, "*_ResourcePack.esl")
    if cambio != "omitir":
        salida.append(("*" if cambio == "inactivo" else "") + inactivo)
    if cambio == "duplicado":
        salida.append(inactivo)
    salida.append(("*" if cambio == "parche" else "") + "Bashed Patch, 0.esp")
    plugins.write_bytes(_lineas_g36(salida))
    assert tx.run_inputs_unchanged(antes, tx.inventory(tmp_path), original=tmp_path) is (cambio is None)


@pytest.fixture
def lista_privada_ordenada(prepared, monkeypatch):
    """Doble de archivos privados. Conserva el validador, los maestros y el perfil MO2 reales."""
    root = prepared
    fixtures = root / "candidate/fixtures"
    origen = root / "game-assets/representativa"
    data = origen / "Data"
    data.mkdir(parents=True)
    maestros = list(lab.ampliada.PRIMARIOS)
    for nombre in maestros[1:]:
        (data / nombre).write_bytes(nombre.encode("ascii"))
    mods = ["Prueba A", "Con malla", "Prueba C", "Sin activar"]
    orden = [*maestros, "A.esp", "Control.esp", "C.esp", "B.esp"]
    for proveedor, nombre in zip(mods, ["A.esp", "B.esp", "C.esp", "Control.esp"], strict=True):
        carpeta = origen / "mods" / proveedor
        carpeta.mkdir(parents=True)
        (carpeta / nombre).write_bytes(nombre.encode("ascii"))
    malla = origen / "mods/Con malla/Meshes/Plants/prueba.nif"
    malla.parent.mkdir(parents=True)
    malla.write_bytes(b"malla de prueba")
    baseline = fixtures / "wb315_ll/representativa.esp"
    baseline.write_bytes(b"referencia no ejecutable")
    registro = fixtures / "wb315_ll/representativa.json"
    datos = {
        "schema": 1,
        "mods": mods,
        "order": orden,
        "inactive": "Control.esp",
        "sources": [
            {"plugin": "A.esp", "tags": []},
            {"plugin": "B.esp", "tags": ["Delev", "Relev"]},
            {"plugin": "C.esp", "tags": []},
        ],
        "inventory_sha256": lab._pin_canonico(lab.transaction.inventory(origen / "mods")),
        "reference_sha256": lab.digest(baseline),
    }
    lab.write(registro, datos)
    lab.write(fixtures / "wb315-primary.json", {"variant": "merge-representativa-v1"})
    base = lab.scenario_recipe(lab.read(fixtures / "wb315_ll/matrix.json"), "merge")
    filas = ["*" + n if n != "Control.esp" else n for n in orden]
    previo = _lineas_g36(filas)
    # Los pines de esta prueba reemplazan sólo los del material que no se distribuye.
    monkeypatch.setattr(lab, "_MERGE_CANONICO", lab._pin_canonico(base))
    monkeypatch.setattr(lab, "_G36_PRIMARIOS", lab._pin_canonico(lab.hashes(data)))
    monkeypatch.setattr(lab, "_CATALOGO_REPRESENTATIVO", lab._pin_canonico(datos), raising=False)
    monkeypatch.setattr(lab.transaction, "_PLUGINS_REPRESENTATIVA", hashlib.sha256(previo).hexdigest(), raising=False)
    uid = str(uuid.uuid4())
    return SimpleNamespace(
        root=root,
        uid=uid,
        run=root / "runs" / uid,
        mo=root / "instances" / uid / "mo2",
        origen=origen,
        control="Control.esp",
        orden=orden,
        filas=filas,
        registro=registro,
        datos=datos,
        ref=baseline,
        base=base,
    )


@pytest.mark.parametrize("reabierto", [False, True])
def test_lista_representativa_usa_el_orden_completo_y_solo_envia_activos(lista_privada_ordenada, reabierto):
    c = lista_privada_ordenada
    creada = lab.prepare(c.root, "merge", c.run, c.mo)
    perfil = c.mo / "profiles/WB315RC"
    if reabierto:
        # MO2 deja los primarios implícitos y agrega la enumeración del contenido oficial.
        (perfil / "plugins.txt").write_bytes(_lineas_g36(["# MO2", *c.filas[10:]]))
        nombres = ["+" + n for n in reversed(c.datos["mods"])]
        (perfil / "modlist.txt").write_bytes(_lineas_g36([*nombres, *lab.ampliada._INTEGRADOS_MO2]))
    antes = lab.transaction.inventory(c.root)
    actual = lab.resolve_prepared(c.root, c.uid, "WB315RC")
    assert creada == actual == lab.receta_del_perfil(c.root, c.mo, c.base)
    assert actual["order"] == [n for n in c.orden if n != c.control]
    assert actual["sources"] == c.datos["sources"]
    assert actual["baseline"] == {"path": "representativa.esp", "sha256": lab.digest(c.ref)}
    assert set(actual["expected_inputs"]) == set(actual["order"]) - {"Skyrim.esm"}
    assert actual["expected_inputs"]["B.esp"] == lab.digest(c.mo / "mods/Con malla/B.esp")
    assert lab.transaction.inventory(c.mo / "mods") == lab.transaction.inventory(c.origen / "mods")
    assert not (c.run / "game/Data/B.esp").exists()
    assert lab.transaction.inventory(c.root) == antes


@pytest.mark.parametrize(
    "cambio",
    [
        "selector",
        "catalogo",
        "referencia",
        "orden",
        "prioridad",
        "malla",
        "carpeta",
        "extra",
        "master",
        "espejo",
        "control",
        "parche",
        "activo",
        "fuentes",
        "override",
        "ccc",
        "extra-control",
    ],
)
def test_lista_representativa_no_repara_deriva_ni_admite_otro_orden(lista_privada_ordenada, cambio):
    c = lista_privada_ordenada
    lab.prepare(c.root, "merge", c.run, c.mo)
    assert lab.resolve_prepared(c.root, c.uid, "WB315RC")["sources"] == c.datos["sources"]
    p = c.mo / "profiles/WB315RC"
    destinos = {
        "referencia": c.ref,
        "malla": c.mo / "mods/Con malla/Meshes/Plants/prueba.nif",
        "master": c.run / "game/Data/Update.esm",
        "espejo": c.run / "game/Data/B.esp",
        "extra": c.mo / "mods/Prueba A/Invisible.esp",
        "control": c.mo / "mods/Sin activar/Control.esp",
        "override": c.mo / "mods/Con malla/B.esp",
        "ccc": c.run / "game/Skyrim.ccc",
    }
    if cambio in destinos:
        destinos[cambio].write_bytes(b"ajeno")
    elif cambio == "selector":
        lab.write(c.root / "candidate/fixtures/wb315-primary.json", {"variant": "merge-representativa-v2"})
    elif cambio == "catalogo":
        lab.write(c.registro, {**c.datos, "reference_sha256": "f" * 64})
    elif cambio == "orden":
        (p / "loadorder.txt").write_bytes(_lineas_g36([*c.orden[:-2], *reversed(c.orden[-2:])]))
        (p / "plugins.txt").write_bytes(_lineas_g36([*c.filas[:-2], *reversed(c.filas[-2:])]))
    elif cambio == "prioridad":
        (p / "modlist.txt").write_bytes(_lineas_g36(["+" + n for n in c.datos["mods"]]))
    elif cambio == "carpeta":
        (c.mo / "mods/Con malla/Meshes/Extra").mkdir()
    elif cambio == "fuentes":
        manifest = lab.read(c.run / "manifest.json")
        manifest["patchers"]["Leveled Lists"]["sources"][1]["tags"] = []
        lab.write(c.run / "manifest.json", manifest)
    else:
        variantes = {
            "activo": ["*" + n for n in c.orden],
            "extra-control": [*c.filas, c.control],
            "parche": [*c.filas, "*" + lab.PATCH],
        }
        (p / "plugins.txt").write_bytes(_lineas_g36(variantes[cambio]))
    antes = lab.transaction.inventory(c.root)
    with pytest.raises(ValueError):
        lab.resolve_prepared(c.root, c.uid, "WB315RC")
    assert lab.transaction.inventory(c.root) == antes


@pytest.mark.parametrize("cambio", ["receta", "instrumentado", "archivo", "referencia", "material", "fuente"])
def test_lista_representativa_exige_material_pineado_antes_de_copiar_mods(lista_privada_ordenada, cambio):
    c = lista_privada_ordenada
    if cambio == "receta":
        matriz = c.registro.parent / "matrix.json"
        valor = lab.read(matriz)
        valor["scenarios"][0]["campo"] = 1
        lab.write(matriz, valor)
    if cambio == "archivo":
        lab.write(c.registro, {**c.datos, "campo": True})
    if cambio == "referencia":
        c.ref.write_bytes(b"esp cambiado")
    if cambio == "material":
        (c.origen / "mods/Prueba A/A.esp").write_bytes(b"otro")
    if cambio == "fuente":
        (c.origen / "Data/Update.esm").write_bytes(b"otro")
    with pytest.raises(ValueError):
        lab.prepare(c.root, "merge", c.run, c.mo, instrumented=cambio == "instrumentado")
    assert not (c.mo / "mods").exists()


@pytest.mark.parametrize(
    "cambio", [None, "activar", "perder", "mover", "físicos", "backup", "orden", "sin-ccc", "previo", "otro", "copia"]
)
def test_lista_representativa_solo_admite_reescritura_exacta_del_motor(lista_privada_ordenada, cambio):
    c = lista_privada_ordenada
    tx = lab.transaction
    local = c.run / "local/Skyrim Special Edition"
    local.mkdir(parents=True)
    (c.run / "game").mkdir()
    if cambio != "sin-ccc":
        (c.run / "game/Skyrim.ccc").write_bytes(_lineas_g36(lab.ampliada.CONTENIDO))
    (local / "loadorder.txt").write_bytes(_lineas_g36(c.orden if cambio != "orden" else c.orden[:-1]))
    plugins = local / "plugins.txt"
    previo = _lineas_g36(c.filas)
    plugins.write_bytes(previo if cambio != "previo" else previo + b"Otro.esp\r\n")
    antes = tx.inventory(c.run)
    copia = shutil.copytree(c.run, c.root / "respaldo")
    if cambio == "copia":
        (copia / "local/Skyrim Special Edition/plugins.txt").write_bytes(b"cambio")
    (local / "plugins.txt.bak").write_bytes(plugins.read_bytes() if cambio != "backup" else b"mal")
    salida = [*c.filas[10:], lab.PATCH]
    if cambio == "activar":
        salida[-1] = "*" + lab.PATCH
    if cambio == "perder":
        salida.remove(c.control)
    if cambio == "mover":
        salida[0], salida[1] = salida[1], salida[0]
    if cambio == "físicos":
        salida.insert(0, c.filas[0])
    if cambio == "otro":
        salida[2] = "*Otro.esp"
    plugins.write_bytes(_lineas_g36(salida))
    assert tx.run_inputs_unchanged(antes, tx.inventory(c.run), original=copia) is (cambio is None)


@pytest.mark.parametrize(
    "selector",
    [
        {},
        {"variant": "merge-representativa-v2"},
        {"variant": "merge-g36-v1"},
        {"variant": "merge-representativa-v1", "extra": True},
        {"variant": "merge-primary-v1", "extra": True},
        {"variant": "merge-g36-v2", "extra": True},
    ],
)
def test_lista_representativa_rechaza_selector_antes_de_crear_la_instancia(lista_privada_ordenada, selector):
    c = lista_privada_ordenada
    lab.write(c.root / "candidate/fixtures/wb315-primary.json", selector)
    antes = lab.transaction.inventory(c.root)
    with pytest.raises(ValueError, match="selección de maestros"):
        lab.prepare(c.root, "merge", c.run, c.mo)
    assert lab.transaction.inventory(c.root) == antes
    assert not c.run.exists() and not c.mo.exists()


def _tambien_preparar_g36(c, monkeypatch):
    """El segundo catálogo usa el trío original y los mismos maestros físicos."""
    origen = c.root / "game-assets/g36"
    shutil.copytree(c.origen / "Data", origen / "Data")
    directorio = c.root / "candidate/fixtures"
    for mod, plugin in zip(lab.ampliada.MODS, lab.ampliada.ORDEN[len(lab.ampliada.PRIMARIOS) :], strict=True):
        carpeta = origen / "mods" / mod
        carpeta.mkdir(parents=True)
        entrada = directorio / "wb315_ll/merge" / plugin
        (carpeta / plugin).write_bytes(entrada.read_bytes() if entrada.is_file() else plugin.encode("ascii"))
    ref = directorio / "wb315_ll/g36.esp"
    ref.write_bytes(b"referencia g36 de prueba")
    monkeypatch.setattr(lab, "_G36_PROVEEDORES", lab._pin_canonico(lab.hashes(origen / "mods")))
    monkeypatch.setattr(lab, "_G36_REFERENCIA", lab.digest(ref))
    lab.write(directorio / "wb315-primary.json", {"variant": lab.ampliada.VARIANTE})


@pytest.mark.parametrize("g36", [False, True])
@pytest.mark.parametrize("cambio", ["ambas", "orden", "plugins", "respaldo", "activar_testigo"])
def test_lista_representativa_vincula_la_copia_local_al_perfil(lista_privada_ordenada, monkeypatch, g36, cambio):
    c = lista_privada_ordenada
    if g36:
        _tambien_preparar_g36(c, monkeypatch)
    receta = lab.prepare(c.root, "merge", c.run, c.mo)
    assert lab.resolve_prepared(c.root, c.uid, "WB315RC") == receta
    orden, plugins = (c.orden, c.filas) if g36 else (lab.ampliada.ORDEN, lab.ampliada.plugins(True))
    local = c.run / "local/Skyrim Special Edition"
    if cambio in {"ambas", "orden"}:
        (local / "loadorder.txt").write_bytes(_lineas_g36(orden))
    if cambio in {"ambas", "plugins"}:
        (local / "plugins.txt").write_bytes(_lineas_g36(plugins))
    if cambio == "respaldo":
        shutil.copyfile(local / "plugins.txt", local / "plugins.txt.bak")
    if cambio == "activar_testigo":
        nombre = (lab.ampliada.CONTROL if g36 else c.control).encode("ascii")
        previo = (local / "plugins.txt").read_bytes()
        (local / "plugins.txt").write_bytes(previo.replace(nombre, b"*" + nombre))
    antes = lab.transaction.inventory(c.root)
    with pytest.raises(ValueError, match="copia local"):
        lab.resolve_prepared(c.root, c.uid, "WB315RC")
    assert lab.transaction.inventory(c.root) == antes


@pytest.mark.parametrize("g36", [False, True])
@pytest.mark.parametrize("cruzada", [True, False])
def test_lista_representativa_comprueba_el_original_del_recibo(lista_privada_ordenada, monkeypatch, g36, cruzada):
    c = lista_privada_ordenada
    if g36:
        _tambien_preparar_g36(c, monkeypatch)
    receta = lab.prepare(c.root, "merge", c.run, c.mo)
    local = c.run / "local/Skyrim Special Edition"
    orden, plugins = (lab.ampliada.ORDEN, lab.ampliada.plugins(True)) if g36 != cruzada else (c.orden, c.filas)
    (local / "loadorder.txt").write_bytes(_lineas_g36(orden))
    (local / "plugins.txt").write_bytes(_lineas_g36(plugins))
    tx = lab.transaction
    antes = tx.inventory(c.run)
    copia = shutil.copytree(c.run, c.root / "respaldo")
    shutil.copyfile(local / "plugins.txt", local / "plugins.txt.bak")
    (local / "plugins.txt").write_bytes(_lineas_g36([*plugins[len(lab.ampliada.PRIMARIOS) :], lab.PATCH]))
    # La transición es exacta en ambas listas. La receta debe ligarla a la seleccionada.
    assert tx.run_inputs_unchanged(antes, tx.inventory(c.run), original=copia)
    inventario = tx.inventory(c.root)
    if cruzada:
        with pytest.raises(ValueError, match="copia local"):
            lab.receta_del_perfil(c.root, c.mo, c.base, copia_inicial=copia)
    else:
        assert lab.receta_del_perfil(c.root, c.mo, c.base, copia_inicial=copia) == receta
    assert tx.inventory(c.root) == inventario


@pytest.mark.asyncio
@pytest.mark.parametrize("cambio", ["primarios", "integrados", "orden", "cabecera"])
async def test_health_de_mo2_no_invalida_a_escondidas_el_sort_de_loot(
    lista_privada_ordenada, autoridad_etapa6, monkeypatch, cambio
):
    """Atravesar el binding, el health y la captura reales. No abrir procesos ni un motor."""
    import asyncio

    import psutil

    from sky_claw.app.db.journal import OperationJournal
    from sky_claw.app.db.load_order_coordination import estado_reserva
    from sky_claw.app.db.locks import DistributedLockManager
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.local.mo2 import vfs_attestation
    from sky_claw.local.mo2.vfs_broker import vfs_instance_id
    from sky_claw.local.mo2.wrye_bash_binding import PreparedWryeBackend
    from tests.test_wrye_bash_guard_loot import _emitir_flight_report_real_loot

    c = lista_privada_ordenada
    receta = lab.prepare(c.root, "merge", c.run, c.mo)
    perfil = c.mo / "profiles/WB315RC"
    plugins = perfil / "plugins.txt"
    (c.mo / "plugins/skyclaw_bridge").mkdir(parents=True, exist_ok=True)
    directorio = autoridad_etapa6 / "locks"
    await _emitir_flight_report_real_loot(directorio / "journal.db", plugins)
    journal = OperationJournal(directorio / "journal.db")
    locks = DistributedLockManager(db_path=directorio / "locks.db")
    snapshots = FileSnapshotManager(snapshot_dir=c.root / "controller/snapshots")

    async def health(job, **kwargs):
        assert job.tool_id == "health"
        if cambio == "primarios":
            plugins.write_bytes(_lineas_g36(["# MO2", *c.filas[10:]]))
        elif cambio == "integrados":
            nombres = ["+" + n for n in reversed(c.datos["mods"])]
            (perfil / "modlist.txt").write_bytes(_lineas_g36([*nombres, *lab.ampliada._INTEGRADOS_MO2]))
        elif cambio == "orden":
            (perfil / "loadorder.txt").write_bytes(_lineas_g36([*c.orden[:-2], *reversed(c.orden[-2:])]))
        else:
            plugins.write_bytes(_lineas_g36(["# MO2", *c.filas]))
        if cambio != "orden":
            assert lab.resolve_prepared(c.root, c.uid, "WB315RC") == receta
        return SimpleNamespace(success=True, to_dict=lambda: {"job_id": job.job_id, "success": True, "exit_code": 0})

    ident = vfs_instance_id(c.mo)
    broker = SimpleNamespace(
        _instance_id=ident,
        _state_dir=autoridad_etapa6.parent / "vfs_bridge" / ident,
        _instance_lock_path=c.root / "sin-lock",
        _events=asyncio.Queue(),
        _quarantine_instance=Mock(),
        quarantine_reason=None,
        bridge_events_dropped=0,
        hold_instance_ownership=nullcontext,
        prestamo_etapa6=lambda **kw: nullcontext(),
        cierre_para_recuperacion=lambda: AsyncMock(),
        assert_instance_owned=Mock(),
        start=AsyncMock(),
        wait_until_ready=AsyncMock(),
        submit=AsyncMock(side_effect=health),
        open_session=AsyncMock(side_effect=ValueError("límite de la simulación")),
    )
    monkeypatch.setattr(lab, "admit", lambda root, **kw: root)
    monkeypatch.setattr(lab, "install_native_bridge", Mock())
    monkeypatch.setattr(lab, "external_dll_search", nullcontext)
    monkeypatch.setattr(lab, "close_launcher", Mock())
    monkeypatch.setattr(lab.subprocess, "Popen", Mock())
    monkeypatch.setattr(psutil, "process_iter", lambda *_: ())
    monkeypatch.setattr(
        vfs_attestation, "build_attestation_challenge", lambda **kw: SimpleNamespace(profile_fingerprint="b" * 64)
    )
    restaurar = Mock()
    monkeypatch.setattr(lab.transaction, "restore", restaurar)
    await locks.initialize()
    try:
        await snapshots.initialize()
        await journal.open()
        backend = PreparedWryeBackend(
            c.mo, c.mo, c.mo / "mods", c.run / "game", "WB315RC", broker, locks, snapshots, journal
        )
        resultado = await backend(profile="WB315RC", fase="preparar")
        informe = lab.read(c.root / "reports" / c.uid / "report.json")
        broker.submit.assert_awaited_once()
        assert informe.get("snapshot_complete"), informe.get("error")
        assert not resultado["success"] and resultado["rollback_forbidden"]
        assert (await estado_reserva()).token
        restaurar.assert_not_called()
        if cambio == "cabecera":
            broker.open_session.assert_awaited_once()
            assert informe["error"] == "límite de la simulación"
        else:
            broker.open_session.assert_not_awaited()
            assert informe["terminal_state"] == "not_started"
            if cambio != "orden":
                assert "LOOT" in informe["error"]
    finally:
        await journal.close()
        await locks.close()
