"""Ejecuta el plugin instalado y broker reales, exclusivamente en la VM."""

from __future__ import annotations

import argparse
import asyncio
import configparser
import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from scripts.validation.joblist_integral.evidence import original_close_evidence, summarize_campaign, validate_case
from scripts.validation.joblist_integral.relay import TcpRelay
from scripts.validation.joblist_integral.supervision import cleanup_step, stop_owned_process
from sky_claw.app.db.rollback_veto import exception_forbids_rollback
from sky_claw.app.security.file_permissions import restrict_to_owner
from sky_claw.local.mo2.bridge_installer import MO2BridgeInstaller
from sky_claw.local.mo2.vfs_attestation import VfsAttestationChallenge, build_attestation_challenge
from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker
from sky_claw.local.mo2.vfs_contracts import VfsJob, VfsJobResult

ROOT = Path("C:/SkyClaw_Spike_Sandbox/mo2-joblist-20261113-01/chain-integral-20261114-01")
LAB = ROOT.parent


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def original_handle(process: subprocess.Popen[bytes]) -> int:
    # La API de tipos es multiplataforma; el atributo existe sólo en Windows.
    owner: Any = process
    return int(owner._handle)


def write_json(path: Path, value: object) -> None:
    temporary = path.with_suffix(".writing")
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def require_vm(root: Path) -> None:
    if os.environ.get("COMPUTERNAME") != "MO2-AUDIT" or root.resolve() != ROOT:
        raise RuntimeError("ensayo reservado a VM y raíz aisladas")
    for path in (root, *root.parents):
        if getattr(path.lstat(), "st_file_attributes", 0) & 0x400:
            raise RuntimeError("la raíz no admite reparse points")
    manifest = json.loads((root / "source-manifest.json").read_text(encoding="utf-8"))
    runtime = json.loads((root / "runtime-manifest.json").read_text(encoding="utf-8"))
    for base, entries in ((root, manifest["files"]), (root / "python", runtime)):
        for name, digest in entries.items():
            path = base / name
            if not path.resolve().is_relative_to(base) or sha(path) != digest:
                raise RuntimeError("drift en cápsula congelada: " + name)
    for name, module in sys.modules.copy().items():
        if name == "sky_claw" or name.startswith("sky_claw."):
            origin = getattr(module, "__file__", None)
            if origin is None or not Path(origin).resolve().is_relative_to(root / "source"):
                raise RuntimeError("módulo del broker fuera de la cápsula: " + name)


class EvidenceBroker(VfsExecutionBroker):
    """Observa los métodos originales; no reemplaza decisiones ni transporte."""

    def __init__(self, *, mode: str, **kwargs: Any):
        super().__init__(**kwargs)
        self.mode = mode
        self.history: list[dict[str, Any]] = []
        self.ack = asyncio.Event()
        self.worker_seen = asyncio.Event()
        self.relay: TcpRelay | None = None
        self.foreign_job: int | None = None
        self.foreign_control: subprocess.Popen[bytes] | None = None

    def _validate_hello(self, message: Mapping[str, object]) -> tuple[str, str | None]:
        answer = super()._validate_hello(message)
        self.history.append({"time": time.monotonic(), "kind": "hello", "message": dict(message)})
        if answer[0] == "worker":
            self.worker_seen.set()
        return answer

    async def _request_termination_and_wait(self, job_id: str) -> None:
        # El deadline/cancel reales del broker liberan la barrera de transporte
        # y ejecutan íntegra su implementación productiva, sin disparo manual.
        if self.relay is not None:
            self.history.append(
                {"time": time.monotonic(), "kind": "termination_request", "message": {"job_id": job_id}}
            )
            self.relay.resume_downstream()
        await super()._request_termination_and_wait(job_id)

    def _handle_bridge_message(self, message: Mapping[str, object]) -> None:
        super()._handle_bridge_message(message)
        self.history.append({"time": time.monotonic(), "kind": "bridge", "message": dict(message)})
        if message.get("type") == "launch_ack":
            self.ack.set()

    def _handle_worker_message(self, message: Mapping[str, object], *, expected_job_id: str) -> bool:
        answer = super()._handle_worker_message(message, expected_job_id=expected_job_id)
        self.history.append({"time": time.monotonic(), "kind": "worker", "message": dict(message)})
        return answer

    def _registrar_job(
        self, job: VfsJob, challenge: VfsAttestationChallenge
    ) -> tuple[asyncio.Future[VfsJobResult], asyncio.Future[int | None]]:
        answer = super()._registrar_job(job, challenge)
        if self.mode == "identity":
            from scripts import windows_job_probe

            self.foreign_job = windows_job_probe.crear_job(nombre=self._job_objects[job.job_id], kill_on_close=False)
            if windows_job_probe.limit_flags_del_job(self.foreign_job) != 0:
                raise RuntimeError("control de Job ajeno no comenzó sin límites")
            if self.foreign_control is None:
                raise RuntimeError("falta proceso ajeno original del control")
            # _handle es el objeto original retenido por Popen; nunca OpenProcess(pid).
            windows_job_probe.asignar_a_job(self.foreign_job, original_handle(self.foreign_control))
        return answer


class CaseConfig(configparser.ConfigParser):
    def optionxform(self, optionstr: str) -> str:
        return optionstr


def prepare_case(root: Path, directory: Path, *, fault: bool = False) -> tuple[Path, Path]:
    mo2 = directory / "mo2"
    template = Path("C:/SkyClaw_Spike_Sandbox/spike-headless-wb/evidence/wb315-rc-20261112-04/mo2-template")
    if shutil.disk_usage(root).free < 2 * 1024**3:
        raise RuntimeError("espacio insuficiente para copia aislada")
    shutil.copytree(template, mo2)
    # Toda copia se inspecciona antes de usarla; ninguna apunta a producción.
    for path in [mo2, *mo2.rglob("*")]:
        if getattr(path.lstat(), "st_file_attributes", 0) & 0x400:
            raise RuntimeError("enlace en copia MO2")
    game = root / "game"
    cfg = CaseConfig(interpolation=None, strict=False)
    cfg.read(LAB / "mo2-integration-01/mo2/ModOrganizer.ini", encoding="utf-8-sig")
    cfg["General"]["gamePath"] = "@ByteArray(" + str(game).replace("\\", "\\\\") + ")"
    cfg["General"]["selected_profile"] = "@ByteArray(ChainA)"
    for key, sub in {
        "base_directory": "",
        "mod_directory": "mods",
        "profiles_directory": "profiles",
        "overwrite_directory": "overwrite",
        "download_directory": "downloads",
        "cache_directory": "cache",
    }.items():
        target = mo2 / sub
        target.mkdir(exist_ok=True)
        cfg["Settings"][key] = str(target).replace("\\", "/")
    for suffix in ("A", "B"):
        mod = mo2 / "mods" / ("ChainCanary" + suffix)
        mod.mkdir(exist_ok=False)
        (mod / "meta.ini").write_text("[General]\nmodid=0\nversion=1.0\n", encoding="utf-8")
        (mod / "joblist-chain-canary.txt").write_text("CHAIN_" + suffix, encoding="ascii")
        profile = mo2 / "profiles" / ("Chain" + suffix)
        shutil.copytree(LAB / "mo2-integration-01/mo2/profiles/JobProfileA", profile)
        (profile / "modlist.txt").write_text(
            "# Perfil sintético sin BOM\n+ChainCanary" + suffix + "\n", encoding="utf-8"
        )
    with (mo2 / "ModOrganizer.ini").open("w", encoding="utf-8") as stream:
        cfg.write(stream, space_around_delimiters=False)
    (mo2 / "portable.txt").touch(exist_ok=True)
    pins = json.loads(
        (root / ("provider-fi-build.json" if fault else "provider-build.json")).read_text(encoding="utf-8")
    )
    if pins["gpl_commit"] != "2d77ca77964b14eede3c68067e245090e70e9592":
        raise RuntimeError("proveedor GPL de revisión inesperada")
    if sha(mo2 / "ModOrganizer.exe") != "442b354a8f34754da0048654c44d27f51628feba54ce46c3187cf58d6c43e622":
        raise RuntimeError("copia de MO2 distinta de 2.5.2 fijada")
    if sha(root / "mo2-build.json") != "993042918118877e9b38d0859aae1203a81988b241ced26b40c302d9fe2b3880":
        raise RuntimeError("manifiesto del candidato MO2 distinto del build congelado")
    candidate = json.loads((root / "mo2-build.json").read_text(encoding="utf-8"))
    verified = {}
    for name, expected in candidate["artifacts"].items():
        source = root / "mo2-lab" / name
        if Path(name).name != name or not source.resolve().is_relative_to(root / "mo2-lab"):
            raise RuntimeError("artefacto MO2 fuera de su raíz")
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise RuntimeError("drift del ejecutable MO2 o de su CRT privado")
        verified[name] = data
    for name, data in verified.items():
        (mo2 / name).write_bytes(data)
    for name, expected in pins["artifacts"].items():
        source = root / ("provider-fi" if fault else "provider") / name
        if Path(name).name != name or sha(source) != expected:
            raise RuntimeError("drift del build GPL congelado")
        shutil.copyfile(source, mo2 / name)
    return mo2, game


async def until(predicate: Callable[[], bool], *, timeout: float = 45) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise TimeoutError("barrera real del ensayo no alcanzada")


async def run_case(root: Path, label: str, mode: str, profile: str, *, campaign: str) -> dict[str, Any]:
    directory = root / "campaigns" / campaign / "cases" / label
    directory.mkdir(parents=True, exist_ok=False)
    for key, sub in {
        "HOME": "home",
        "USERPROFILE": "home",
        "APPDATA": "roaming",
        "LOCALAPPDATA": "local",
        "TEMP": "temp",
        "TMP": "temp",
    }.items():
        path = directory / "private" / sub
        path.mkdir(parents=True, exist_ok=True)
        os.environ[key] = str(path)
    native_point = int(mode.removeprefix("native-")) if mode.startswith("native-") else None
    mo2, game = prepare_case(root, directory, fault=native_point is not None)
    record: dict[str, Any] = {"label": label, "mode": mode, "profile": profile, "success": False}
    instance = "chain-" + label
    broker = EvidenceBroker(
        mode=mode,
        instance_id=instance,
        state_dir=directory / "broker",
        fence_grace_seconds=2,
        connected_worker_exit_deadline_seconds=8,
        bridge_reconnect_replay_grace_seconds=1,
    )
    relay = None
    process = None
    task = None
    error = None
    result = None
    log = None
    sentinel = root / "foreign.txt"
    before = sha(sentinel)
    try:
        broker.foreign_control = subprocess.Popen(
            [str(root / "python/python.exe"), "-B", "-c", "import time; time.sleep(180)"],
            cwd=directory,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )  # noqa: S603
        await broker.start()
        descriptor = json.loads(broker.descriptor_path.read_text(encoding="utf-8"))
        relay = TcpRelay("127.0.0.1", descriptor["port"])
        await relay.start()
        broker.relay = relay
        # Sólo se cambia el endpoint al relay byte-transparente; el broker real
        # crea descriptor, secretos, sesión, locks y validaciones originales.
        broker._write_descriptor(relay.port)
        bundle = MO2BridgeInstaller().install(
            mo2_root=mo2,
            worker_executable=root / "python/python.exe",
            worker_prefix=("-B", "-m", "sky_claw", "--vfs-worker"),
            descriptor_path=broker.descriptor_path,
            instance_id=instance,
        )
        config_path = bundle / "bridge_config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["native_launch"] = {
            "provider_path": str(mo2 / "usvfs_x64.dll"),
            "provider_sha256": sha(mo2 / "usvfs_x64.dll"),
            "mo2_sha256": sha(mo2 / "ModOrganizer.exe"),
            "sandbox_root": str(root),
            "game_path": str(game),
        }
        write_json(config_path, config)
        restrict_to_owner(config_path)
        write_json(directory / "effective-bridge-config.json", config)
        observer_dir = mo2 / "plugins/JobListObserver"
        observer_dir.mkdir()
        (observer_dir / "__init__.py").write_text("from .observer import createPlugin\n", encoding="utf-8")
        for name in ("observer.py", "native_fault.py", "return_evidence.py"):
            shutil.copyfile(Path(__file__).with_name(name), observer_dir / name)
        write_json(
            observer_dir / "joblist_observer.json",
            {
                "case_root": str(directory),
                "native_point": native_point,
                "provider_sha256": sha(mo2 / "usvfs_x64.dll"),
            },
        )
        log = (directory / "mo2-console.log").open("xb")
        process = subprocess.Popen(
            [str(mo2 / "ModOrganizer.exe"), "--multiple", "-p", profile], cwd=mo2, stdout=log, stderr=subprocess.STDOUT
        )  # noqa: S603
        await until(lambda: (directory / "ui-ready.json").exists() or process.poll() is not None)
        record["ui_ready"] = (directory / "ui-ready.json").exists()
        if not record["ui_ready"]:
            raise RuntimeError("MO2 salió antes de UI ready")
        await broker.wait_until_ready(timeout=20)
        if mode in ("cancel", "deadline", "socket-loss"):
            relay.pause_new_downstream()
            record["barrier_armed_time"] = time.monotonic()
        challenge = build_attestation_challenge(mo2_root=mo2, profile=profile, physical_data_dir=game / "Data")
        job = VfsJob.create(
            instance_id=instance,
            profile=profile,
            tool_id="health",
            payload={},
            timeout_seconds=8 if mode == "deadline" else 20,
            expected_fingerprint=challenge.profile_fingerprint,
            mutation_targets=(),
        )
        record["job_id"] = job.job_id
        record["challenge"] = challenge.to_dict()
        record["timeout_seconds"] = job.timeout_seconds
        task = asyncio.create_task(
            broker.submit(job, challenge=challenge, mo2_root=mo2, virtual_data_dir=game / "Data")
        )
        if mode in ("cancel", "deadline", "socket-loss"):
            await asyncio.wait_for(broker.ack.wait(), timeout=20)
            await asyncio.wait_for(broker.worker_seen.wait(), timeout=10)
            if task.done():
                raise RuntimeError("el worker ya había terminado antes del disparador")
            record["trigger_after_worker_hello"] = True
            record["trigger_time"] = time.monotonic()
            if mode == "cancel":
                task.cancel()  # API de cancelación del caller; nunca controller.cancel manual.
            elif mode == "socket-loss":
                await relay.cut()
                record["tcp_cut"] = True
        try:
            result = await asyncio.wait_for(asyncio.shield(task), timeout=45)
        except (Exception, asyncio.CancelledError) as exc:
            error = exc
        record["result"] = result.to_dict() if result is not None else None
        record["result_time"] = time.monotonic()
        record["error_type"] = type(error).__name__ if error is not None else None
        record["error"] = str(error) if error is not None else None
        record["rollback_veto"] = exception_forbids_rollback(error)
        record["quarantined"] = broker.quarantine_reason is not None and broker._quarantine_path.exists()
        if broker.foreign_job is not None:
            from scripts import windows_job_probe

            record["foreign_job_flags_after"] = windows_job_probe.limit_flags_del_job(broker.foreign_job)
            control = broker.foreign_control
            record["foreign_control_member"] = control is not None and windows_job_probe.proceso_en_job(
                original_handle(control), broker.foreign_job
            )
            record["collision_rejected"] = error is not None and "no se adopta (squatting o nombre reutilizado)" in str(
                error
            )
            if record["foreign_job_flags_after"] != 0:
                raise RuntimeError("el Job ajeno fue mutado")
        record["foreign_control_alive"] = broker.foreign_control is not None and broker.foreign_control.poll() is None
    except (Exception, asyncio.CancelledError) as exc:
        record["runner_failure"] = traceback.format_exc()
        error = exc
    finally:
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await task
        (directory / "quit.request").write_text("stop", encoding="ascii")
        if process is not None:
            record["mo2_exit"], record["mo2_termination_unknown"] = await stop_owned_process(process)
            if record["mo2_termination_unknown"]:
                write_json(directory / "supervisor.quarantine", {"reason": "MO2 terminalidad no acreditada"})
        if log is not None:
            with cleanup_step(record, "log"):
                log.close()
        with cleanup_step(record, "broker"):
            await broker.close()
        if relay is not None:
            with cleanup_step(record, "relay"):
                await relay.close()
        if broker.foreign_job is not None:
            from scripts import windows_job_probe

            with cleanup_step(record, "foreign_job"):
                windows_job_probe.cerrar_handle(broker.foreign_job)
        if broker.foreign_control is not None:
            with cleanup_step(record, "foreign_control"):
                if broker.foreign_control.poll() is None:
                    broker.foreign_control.terminate()
                await asyncio.to_thread(broker.foreign_control.wait, timeout=10)
        write_json(directory / "protocol-history.json", broker.history)
    messages = [entry["message"] for entry in broker.history]
    record["bridge_hello"] = any(m.get("role") == "bridge" for m in messages)
    record["worker_hello"] = any(m.get("role") == "worker" for m in messages)
    imports: list[dict[str, Any]] = []
    for metadata_path in (root / "import-audit").glob("*.json"):
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        argv = metadata["argv"]
        if "--vfs-worker" not in argv or not any(record.get("job_id", "NEVER") in arg for arg in argv):
            continue
        path = metadata_path.with_suffix(".jsonl")
        if path.exists():
            imports.extend(json.loads(line) for line in path.read_text(encoding="utf-8").splitlines())
    record["worker_imports"] = imports
    source_manifest = json.loads((root / "source-manifest.json").read_text(encoding="utf-8"))
    record["worker_source_verified"] = (
        bool(imports)
        and all(
            source_manifest["files"].get(Path(entry["path"]).relative_to(root).as_posix()) == entry["sha256"]
            for entry in imports
        )
        and any(Path(entry["path"]) == root / "source/sky_claw/local/mo2/vfs_worker.py" for entry in imports)
    )
    exits = [m for m in messages if m.get("event") == "worker_exit" and m.get("job_id") == record.get("job_id")]
    record["root_wait_ok"] = bool(exits) and exits[-1].get("wait_ok") is True
    record["job_empty"] = bool(exits) and exits[-1].get("job_empty") is True
    record["native_error_event"] = any(
        m.get("event") == "bridge_error"
        and m.get("job_id") == record.get("job_id")
        and m.get("command") == ("launch_worker" if native_point == 12 else "terminate")
        for m in messages
    )
    native_file = directory / "native-fault.json"
    if native_point is not None and native_file.exists():
        record["native_fault"] = json.loads(native_file.read_text(encoding="utf-8"))
    observed = directory / "mo2-observed.jsonl"
    observations = (
        [json.loads(line) for line in observed.read_text(encoding="utf-8").splitlines()] if observed.exists() else []
    )
    record["preflight_calls"] = sum(
        x.get("phase") == "call" and x.get("function") == "verify_mo2_breakaway_allowed" for x in observations
    )
    record["plugin_init_ok"] = any(
        x.get("phase") == "return" and x.get("function") == "SkyClawBridgePlugin.init" and x.get("returned") is True
        for x in observations
    )
    local_exits = [
        x["message"]
        for x in observations
        if x.get("event") == "bridge_outbox"
        and x.get("message", {}).get("event") == "worker_exit"
        and x["message"].get("job_id") == record.get("job_id")
    ]
    record["outbox_root_wait_ok"] = bool(local_exits) and local_exits[-1].get("wait_ok") is True
    record["outbox_job_empty"] = bool(local_exits) and local_exits[-1].get("job_empty") is True
    record["original_close_attempts"], record["original_close_count"] = original_close_evidence(
        observations, record.get("job_id")
    )
    record["foreign_unchanged"] = (
        sha(sentinel) == before
        and record.get("foreign_job_flags_after", 0) == 0
        and record.get("foreign_control_alive") is True
    )
    record["result_success"] = result is not None and result.success
    record["attestation_matches"] = (
        result is not None
        and result.attestation is not None
        and (
            result.attestation.get("visible_sha256") == record.get("challenge", {}).get("sha256")
            and result.attestation.get("profile_fingerprint") == record.get("challenge", {}).get("profile_fingerprint")
        )
    )
    try:
        if "runner_failure" in record or any(key.startswith("cleanup_failure_") for key in record):
            raise ValueError("el arnés no terminó normalmente")
        validate_case(record)
        record["success"] = True
    except ValueError as exc:
        record["verdict_error"] = str(exc)
    write_json(directory / "report.json", record)
    return record


async def main(root: Path, labels: list[str], *, campaign: str) -> int:
    require_vm(root)
    if not campaign.isascii() or not campaign.isalnum():
        raise ValueError("campaña debe ser un componente alfanumérico")
    results = []
    modes = {
        "profile-A": ("normal", "ChainA"),
        "profile-B": ("normal", "ChainB"),
        "identity": ("identity", "ChainA"),
        "cancel": ("cancel", "ChainA"),
        "deadline": ("deadline", "ChainA"),
        "socket-loss": ("socket-loss", "ChainA"),
        **{f"native-{point}": (f"native-{point}", "ChainA") for point in range(1, 13)},
    }
    for label in labels:
        mode, profile = modes[label]
        results.append(await run_case(root, label, mode, profile, campaign=campaign))
        write_json(root / "campaigns" / campaign / "integral-report.json", summarize_campaign(results))
        if results[-1].get("mo2_termination_unknown") or (label.startswith("native-") and not results[-1]["success"]):
            break
    return 0 if all(x["success"] for x in results) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--campaign", default="02")
    parser.add_argument(
        "--cases",
        nargs="+",
        choices=["profile-A", "profile-B", "identity", "cancel", "deadline", "socket-loss"]
        + [f"native-{point}" for point in range(1, 13)],
        default=["profile-A"],
    )
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(args.root, args.cases, campaign=args.campaign)))
