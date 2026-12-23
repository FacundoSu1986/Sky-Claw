"""Contrato de evidencia del ABI de fallos: hechos de prueba, sin motor GPL."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# raíz, contención, adquiridos, consumidos, transferidos, causa Win32 primaria
EXPECTED = {
    1: (0, 0, 1, 1, 0, 8),
    2: (0, 0, 1, 1, 0, 87),
    3: (1, 0, 4, 4, 0, 13),
    4: (1, 1, 4, 4, 0, 13),
    5: (1, 1, 4, 4, 0, 31),
    6: (1, 1, 4, 2, 2, 13),
    7: (1, 1, 4, 2, 2, 29),
    8: (1, 1, 4, 2, 2, 29),
    9: (1, 1, 4, 4, 0, 1114),
    10: (1, 1, 4, 4, 0, 1114),
    11: (1, 0, 3, 3, 0, 8),
    12: (0, 0, 0, 0, 0, 8),
}


def validate_native_fault(record: Mapping[str, Any]) -> None:
    native = record.get("native_fault")
    if not isinstance(native, dict):
        raise ValueError("falta evidencia nativa del proveedor")
    point = native.get("point")
    if type(point) is not int or point not in EXPECTED or record.get("mode") != f"native-{point}":
        raise ValueError("punto nativo incoherente")
    required = (
        "armed",
        "finished",
        "returned_before_quit",
        "observation_done",
        "root_wait_ok",
        "terminal_before_fixture_cleanup",
        "_root_closed",
        "_job_closed",
    )
    if any(native.get(name) is not True for name in required) or native.get("fixture_cleanup") is not False:
        raise ValueError("el retorno o cierre nativo dependió del teardown del arnés")
    if type(native.get("job_active")) is not int or native["job_active"] != 0:
        raise ValueError("el Job observado no está vacío")
    if any(type(native.get(name)) is not int or native[name] != 0 for name in ("ledger_code", "take_code")):
        raise ValueError("falló el ABI de evidencia")
    created, contained, acquired, consumed, transferred, primary = EXPECTED[point]
    close_failure = point in {7, 8, 9, 10}
    terminated = int(bool(created) and point not in {7, 8})
    expected_ledger = dict(
        zip(
            (
                "size",
                "version",
                "fault",
                "hit",
                "ownedAcquired",
                "ownedConsumed",
                "ownedTransferred",
                "closeAttempts",
                "closeFailures",
                "rootCreated",
                "contained",
                "rootWaitOk",
                "jobEmpty",
                "observerError",
            ),
            (
                56,
                1,
                point,
                1,
                acquired,
                consumed,
                transferred,
                consumed,
                int(close_failure),
                created,
                contained,
                terminated,
                terminated,
                0,
            ),
            strict=True,
        )
    )
    ledger = native.get("ledger")
    if (
        not isinstance(ledger, dict)
        or ledger != expected_ledger
        or any(type(value) is not int for value in ledger.values())
    ):
        raise ValueError("fase o ledger de ownership incorrectos")
    answer = native.get("native_answer")
    if not isinstance(answer, (list, tuple)) or len(answer) != 3 or type(answer[0]) is not int or answer[0] != primary:
        raise ValueError("resultado del proveedor incorrecto")
    expected_receipt = dict(
        zip(
            (
                "size",
                "version",
                "providerEntries",
                "error",
                "createError",
                "closeError",
                "terminalityUnknown",
                "containedBeforeInjection",
            ),
            (
                32,
                1,
                int(point != 12),
                primary,
                8 if point == 1 else 0,
                29 if close_failure else 0,
                int(close_failure),
                contained,
            ),
            strict=True,
        )
    )
    if (
        not isinstance(answer[2], dict)
        or answer[2] != expected_receipt
        or any(type(v) is not int for v in answer[2].values())
    ):
        raise ValueError("causas primarias/secundarias o terminalidad inconsistentes")
    if native.get("root_present") is not bool(created):
        raise ValueError("falta original independiente de la raíz esperada")
    if record.get("native_error_event") is not True:
        raise ValueError("el error no atravesó el socket real del plugin")
    unknown = point != 12
    if record.get("quarantined") is not unknown or record.get("rollback_veto") is not unknown:
        raise ValueError("el consumidor no conservó la incertidumbre del intento de spawn")
    for key in ("original_close_attempts", "original_close_count"):
        count = record.get(key)
        if type(count) is not int or count != int(bool(transferred)):
            raise ValueError("cierre incorrecto del original transferido al bridge")
