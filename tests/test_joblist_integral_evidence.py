"""La evidencia integral exige la cadena, no sólo un exit code."""

import copy
from contextlib import suppress

import pytest
from scripts.validation.joblist_integral import evidence
from scripts.validation.joblist_integral.evidence import summarize_campaign, validate_case


def good():
    return {
        "mode": "normal",
        "mo2_exit": 0,
        "ui_ready": True,
        "bridge_hello": True,
        "worker_hello": True,
        "trigger_after_worker_hello": True,
        "worker_source_verified": True,
        "plugin_init_ok": True,
        "preflight_calls": 1,
        "result_success": True,
        "attestation_matches": True,
        "root_wait_ok": True,
        "job_empty": True,
        "quarantined": False,
        "foreign_unchanged": True,
        "outbox_root_wait_ok": True,
        "outbox_job_empty": True,
        "original_close_count": 1,
        "original_close_attempts": 1,
    }


@pytest.mark.parametrize(
    "field",
    [
        "ui_ready",
        "bridge_hello",
        "worker_hello",
        "attestation_matches",
        "root_wait_ok",
        "job_empty",
        "foreign_unchanged",
        "worker_source_verified",
        "plugin_init_ok",
    ],
)
def test_no_acepta_falso_positivo_por_exit_cero(field):
    record = good()
    record[field] = False
    with pytest.raises(ValueError):
        validate_case(record)


def test_exige_preflight_real_observado():
    record = good()
    record["preflight_calls"] = 0
    with pytest.raises(ValueError, match="preflight"):
        validate_case(record)


@pytest.mark.parametrize("field,value", [("preflight_calls", True), ("mo2_exit", False)])
def test_no_confunde_booleanos_con_contadores_o_exit_codes(field, value):
    record = good() | {field: value}
    with pytest.raises(ValueError):
        validate_case(record)


def test_timeout_no_puede_sustituirse_por_cancelacion():
    record = good() | {"mode": "deadline", "error_type": "CancelledError"}
    with pytest.raises(ValueError, match="deadline"):
        validate_case(record)


def test_socket_loss_exige_corte_real_y_cuarentena_durable():
    record = good() | {"mode": "socket-loss", "tcp_cut": True, "rollback_veto": True}
    with pytest.raises(ValueError, match="cuarentena"):
        validate_case(record)
    record["quarantined"] = True
    validate_case(copy.deepcopy(record))


def test_coleccion_parcial_no_declara_campania_completa():
    report = summarize_campaign([good() | {"label": "profile-A", "success": True}])
    assert report["cases_pass"] is True
    assert report["campaign_complete"] is False
    assert report["success"] is False


def test_el_cierre_integral_enumera_los_seis_casos_y_los_doce_fallos():
    labels = ["profile-A", "profile-B", "identity", "cancel", "deadline", "socket-loss"]
    core = [good() | {"label": label, "success": True} for label in labels]
    assert summarize_campaign(core)["campaign_complete"] is False
    faults = [good() | {"label": f"native-{point}", "success": True} for point in range(1, 13)]
    full = core + faults
    assert summarize_campaign(full)["success"] is True
    for index in range(len(full)):
        partial = full[:index] + full[index + 1 :]
        assert summarize_campaign(partial)["success"] is False
        assert summarize_campaign(partial + [partial[0]])["success"] is False


def close_events():
    return [
        {"phase": "call", "function": "close_process_handle", "job_id": "job", "close_error": None},
        {"phase": "return", "function": "close_process_handle", "job_id": "job", "returned": None, "close_error": None},
        {
            "phase": "return",
            "function": "BridgeLaunchController._close_process_handle",
            "job_id": "job",
            "returned": None,
            "close_error": None,
            "returned_normally": True,
        },
    ]


def test_el_intento_y_retorno_interno_no_acreditan_el_cierre():
    events = close_events()
    assert evidence.original_close_evidence(events[:1], "job") == (1, 0)
    assert evidence.original_close_evidence(events[:2], "job") == (1, 0)
    assert evidence.original_close_evidence(events, "job") == (1, 1)


def test_un_closehandle_fallido_no_pasa_por_tener_raiz_y_job_terminales():
    events = close_events()
    events[-1].update(returned="CloseHandle falló", close_error="CloseHandle falló")
    assert evidence.original_close_evidence(events, "job") == (1, 0)


@pytest.mark.parametrize("mode", ["normal", "cancel", "deadline", "socket-loss"])
@pytest.mark.parametrize("value", [None, 0, 2, True])
def test_todos_los_casos_con_original_exigen_un_solo_intento(mode, value):
    record = good() | {
        "mode": mode,
        "original_close_attempts": value,
        "error_type": "CancelledError" if mode == "cancel" else "VfsJobTimeoutError",
        "tcp_cut": True,
        "quarantined": mode == "socket-loss",
        "rollback_veto": mode == "socket-loss",
    }
    with pytest.raises(ValueError):
        validate_case(record)


def test_el_cierre_exige_su_retorno_posterior_y_un_solo_intento():
    events = close_events()
    assert evidence.original_close_evidence([events[-1], *events[:2]], "job") == (1, 0)
    assert evidence.original_close_evidence([events[0], *events], "job") == (2, 0)
    assert evidence.original_close_evidence([*events, events[-1]], "job") == (1, 1)
    assert evidence.original_close_evidence(events[:2] + [events[-1] | {"job_id": "ajeno"}], "job") == (1, 0)
    assert evidence.original_close_evidence(events[:2] + [events[-1] | {"returned_normally": False}], "job") == (1, 0)


@pytest.mark.parametrize("error", [None, OSError, KeyboardInterrupt, SystemExit])
def test_el_profile_distingue_return_none_de_desenrollado_por_excepcion(error):
    import sys

    from scripts.validation.joblist_integral.return_evidence import completed_python_return

    def target():
        if error is not None:
            raise error()
        return None

    observations = []

    def profile(frame, event, _arg):
        if frame.f_code is target.__code__ and event == "return":
            observations.append(completed_python_return(frame))

    previous = sys.getprofile()
    try:
        sys.setprofile(profile)
        with suppress(BaseException):
            target()
    finally:
        sys.setprofile(previous)
    assert observations == [error is None]


def test_identidad_exige_causa_de_rechazo_y_control_vivo():
    record = good() | {
        "mode": "identity",
        "worker_hello": False,
        "error_type": "VfsBridgeLaunchError",
        "original_close_attempts": 0,
        "original_close_count": 0,
    }
    with pytest.raises(ValueError, match="colisión"):
        validate_case(record)


@pytest.mark.parametrize(
    "mode,error",
    [("cancel", "CancelledError"), ("deadline", "VfsJobTimeoutError"), ("socket-loss", "VfsBridgeDisconnectedError")],
)
def test_fallos_integrales_exigen_worker_conectado_antes_del_disparador(mode, error):
    record = good() | {
        "mode": mode,
        "error_type": error,
        "tcp_cut": True,
        "quarantined": mode == "socket-loss",
        "rollback_veto": mode == "socket-loss",
        "worker_hello": False,
        "trigger_after_worker_hello": False,
    }
    with pytest.raises(ValueError, match="worker"):
        validate_case(record)


@pytest.mark.parametrize(
    "field,value",
    [
        ("outbox_root_wait_ok", False),
        ("outbox_job_empty", False),
        ("original_close_count", 0),
        ("original_close_count", 2),
    ],
)
def test_socket_loss_no_confunde_cuarentena_con_arbol_cerrado(field, value):
    record = good() | {"mode": "socket-loss", "tcp_cut": True, "quarantined": True, "rollback_veto": True, field: value}
    with pytest.raises(ValueError, match="árbol"):
        validate_case(record)
