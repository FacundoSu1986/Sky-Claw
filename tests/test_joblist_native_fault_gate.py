"""Una cuarentena no sustituye el retorno del proveedor ni su ownership."""

import copy

import pytest
from scripts.validation.joblist_integral.native_fault_gate import validate_native_fault


def native_close_failure():
    return {
        "mode": "native-7",
        "quarantined": True,
        "rollback_veto": True,
        "native_error_event": True,
        "original_close_count": 1,
        "original_close_attempts": 1,
        "native_fault": {
            "point": 7,
            "armed": True,
            "finished": True,
            "returned_before_quit": True,
            "observation_done": True,
            "fixture_cleanup": False,
            "ledger_code": 0,
            "take_code": 0,
            "root_present": True,
            "root_wait_ok": True,
            "job_active": 0,
            "terminal_before_fixture_cleanup": True,
            "_root_closed": True,
            "_job_closed": True,
            "ledger": {
                "size": 56,
                "version": 1,
                "fault": 7,
                "hit": 1,
                "ownedAcquired": 4,
                "ownedConsumed": 2,
                "ownedTransferred": 2,
                "closeAttempts": 2,
                "closeFailures": 1,
                "rootCreated": 1,
                "contained": 1,
                "rootWaitOk": 0,
                "jobEmpty": 0,
                "observerError": 0,
            },
            "native_answer": [
                29,
                701,
                {
                    "size": 32,
                    "version": 1,
                    "providerEntries": 1,
                    "error": 29,
                    "createError": 0,
                    "closeError": 29,
                    "terminalityUnknown": 1,
                    "containedBeforeInjection": 1,
                },
            ],
        },
    }


def test_acepta_error_real_con_prueba_de_ambos_objetos():
    validate_native_fault(native_close_failure())


@pytest.mark.parametrize("value", [None, 0, 2, True])
def test_el_cierre_del_original_exige_un_unico_intento(value):
    record = native_close_failure() | {"original_close_attempts": value}
    with pytest.raises(ValueError, match="original"):
        validate_native_fault(record)


@pytest.mark.parametrize(
    "field,value",
    [
        ("finished", False),
        ("returned_before_quit", False),
        ("fixture_cleanup", True),
        ("root_present", False),
        ("job_active", 1),
        ("_root_closed", False),
        ("_job_closed", False),
    ],
)
def test_rechaza_cierre_forzado_o_coleccion_incompleta(field, value):
    record = copy.deepcopy(native_close_failure())
    record["native_fault"][field] = value
    with pytest.raises(ValueError):
        validate_native_fault(record)
