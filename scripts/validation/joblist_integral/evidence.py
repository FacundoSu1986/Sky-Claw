"""Veredicto del ensayo; no autoriza rollback ni modifica estado productivo."""

from collections.abc import Mapping

from .native_fault_gate import validate_native_fault

REQUIRED_CASES = frozenset({"profile-A", "profile-B", "identity", "cancel", "deadline", "socket-loss"}) | frozenset(
    f"native-{point}" for point in range(1, 13)
)


def original_close_evidence(events: list[dict[str, object]], job_id: object) -> tuple[int, int]:
    own = [item for item in events if item.get("job_id") == job_id]
    attempts = [
        index
        for index, item in enumerate(own)
        if item.get("phase") == "call" and item.get("function") == "close_process_handle"
    ]
    completed = False
    failed = False
    for index, item in enumerate(own):
        if item.get("phase") != "return" or item.get("function") != "BridgeLaunchController._close_process_handle":
            continue
        valid = (
            "returned" in item
            and item["returned"] is None
            and "close_error" in item
            and item["close_error"] is None
            and item.get("returned_normally") is True
        )
        failed = failed or not valid
        completed = completed or (valid and len(attempts) == 1 and index > attempts[0])
    return len(attempts), int(completed and not failed and len(attempts) == 1)


def summarize_campaign(cases: list[dict[str, object]]) -> dict[str, object]:
    labels = [case.get("label") for case in cases]
    complete = len(labels) == len(REQUIRED_CASES) and set(labels) == REQUIRED_CASES
    passed = bool(cases) and all(case.get("success") is True for case in cases)
    return {"cases": cases, "cases_pass": passed, "campaign_complete": complete, "success": complete and passed}


def validate_case(record: Mapping[str, object]) -> None:
    required = ("ui_ready", "bridge_hello", "foreign_unchanged", "plugin_init_ok")
    mo2_exit = record.get("mo2_exit")
    if any(record.get(name) is not True for name in required) or type(mo2_exit) is not int or mo2_exit != 0:
        raise ValueError("cadena de inicialización o control ajeno incompleta")
    preflight_calls = record.get("preflight_calls")
    if type(preflight_calls) is not int or preflight_calls < 1:
        raise ValueError("falta observación del preflight real")
    mode = record.get("mode")
    if isinstance(mode, str) and mode.startswith("native-"):
        validate_native_fault(record)
        return
    expected_closes = int(mode != "identity")
    for key in ("original_close_attempts", "original_close_count"):
        value = record.get(key)
        if type(value) is not int or value != expected_closes:
            raise ValueError("cierre del original y del árbol no confirmado")
    if mode in {"cancel", "deadline", "socket-loss"} and any(
        record.get(key) is not True for key in ("worker_hello", "worker_source_verified", "trigger_after_worker_hello")
    ):
        raise ValueError("falta worker real conectado antes del disparador")
    if mode == "socket-loss":
        if record.get("tcp_cut") is not True:
            raise ValueError("falta corte TCP real")
        if record.get("quarantined") is not True or record.get("rollback_veto") is not True:
            raise ValueError("falta cuarentena durable y veto de rollback")
        if (
            record.get("outbox_root_wait_ok") is not True
            or record.get("outbox_job_empty") is not True
            or record.get("original_close_count") != 1
        ):
            raise ValueError("falta cierre observado del árbol y del original")
        return
    if mode == "identity":
        if (
            record.get("error_type") != "VfsBridgeLaunchError"
            or record.get("worker_hello") is True
            or record.get("collision_rejected") is not True
            or record.get("foreign_control_alive") is not True
            or record.get("foreign_control_member") is not True
        ):
            raise ValueError("la colisión de identidad no rechazó con control ajeno intacto")
        return
    if record.get("root_wait_ok") is not True or record.get("job_empty") is not True:
        raise ValueError("terminación del árbol no confirmada")
    if record.get("quarantined") is not False:
        raise ValueError("cuarentena inesperada")
    if mode == "normal":
        if any(
            record.get(key) is not True
            for key in ("worker_hello", "result_success", "attestation_matches", "worker_source_verified")
        ):
            raise ValueError("resultado/identidad/attestation incompletos")
    elif mode == "deadline":
        if record.get("error_type") != "VfsJobTimeoutError":
            raise ValueError("no se ejecutó el deadline del broker")
    elif mode == "cancel":
        if record.get("error_type") != "CancelledError":
            raise ValueError("no se ejecutó cancelación del broker")
    else:
        raise ValueError("modo de ensayo desconocido")
