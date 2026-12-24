"""Handler experimental de sesión: el lifecycle común posee el árbol de procesos."""

from __future__ import annotations

from sky_claw.local.mo2.vfs_contracts import JsonValue
from sky_claw.local.mo2.vfs_manifest import VfsWorkerManifest
from sky_claw.local.mo2.vfs_worker import VfsProcessSpec, VfsToolExecution, VfsWorkerEventSink, run_brokered_process
from sky_claw.local.mo2.wrye_bash_contract import validate_wrye_launch, verify_wrye_result


async def wrye_bash_session_handler(manifest: VfsWorkerManifest, event_sink: VfsWorkerEventSink) -> VfsToolExecution:
    """Sólo devuelve éxito con evidencia íntegra y paridad del ESP con baseline.

    No restaura snapshots: el controller espera la salida confirmada antes de
    rollback. CancelledError atraviesa este boundary hacia la primitiva común.
    """
    outcome = None
    result: dict[str, JsonValue] = {}
    try:
        launch = validate_wrye_launch(manifest)
        outcome = await run_brokered_process(
            VfsProcessSpec(executable=launch.executable, arguments=launch.arguments, cwd=launch.cwd),
            event_sink=event_sink,
        )
        if outcome.exit_code != 0:
            raise ValueError(f"WB315 terminó con código {outcome.exit_code}")
        result = verify_wrye_result(launch, manifest)
        message = ""
        success = True
    except (OSError, ValueError, RuntimeError) as exc:
        message = f"WB315 rechazado: {exc}"
        success = False
        result = {"success": False, "message": message}
    if outcome is not None:
        result.update(stdout_truncated=outcome.stdout_truncated, stderr_truncated=outcome.stderr_truncated)
    return VfsToolExecution(
        success=success,
        message=message,
        exit_code=outcome.exit_code if outcome else None,
        stdout=outcome.stdout if outcome else "",
        stderr=outcome.stderr if outcome else "",
        outputs=manifest.job.mutation_targets,
        tool_result=result,
    )
