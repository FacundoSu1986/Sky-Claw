"""Observa el ABI experimental GPL por objetos duplicados; no abre PID/TID."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import threading
import time
from ctypes import wintypes as w
from pathlib import Path
from typing import Any

FIELDS = (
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
)


class Ledger(ctypes.Structure):
    _fields_ = [(name, w.DWORD) for name in FIELDS]


class Accounting(ctypes.Structure):
    _fields_ = [(name, ctypes.c_longlong) for name in ("user", "kernel", "period_user", "period_kernel")] + [
        (name, w.DWORD) for name in ("page_faults", "total", "active", "terminated")
    ]


def bind(library: Any, name: str, arguments: list[Any], result: Any) -> Any:
    function = getattr(library, name)
    function.argtypes, function.restype = arguments, result
    return function


class NativeFaultProbe:
    def __init__(self, directory: Path, point: int, provider: Path, pin: str) -> None:
        root = Path("C:/SkyClaw_Spike_Sandbox/mo2-joblist-20261113-01/chain-integral-20261114-01")
        if os.environ.get("COMPUTERNAME") != "MO2-AUDIT" or not directory.resolve().is_relative_to(root):
            raise RuntimeError("ABI de fallos exclusivo de la VM")
        if type(point) is not int or not 1 <= point <= 12 or hashlib.sha256(provider.read_bytes()).hexdigest() != pin:
            raise RuntimeError("punto o pin de ensayo inválidos")
        self.directory, self.point, self.provider = directory, point, provider.resolve()
        self.state: dict[str, Any] = {"point": point, "armed": False, "finished": False, "fixture_cleanup": False}
        self._job: int | None = None
        self._root: int | None = None
        self._deadline = 0.0
        self.done = threading.Event()
        self._lock = threading.RLock()
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.current = bind(self.kernel, "GetCurrentProcess", [], w.HANDLE)
        self.duplicate = bind(
            self.kernel,
            "DuplicateHandle",
            [w.HANDLE, w.HANDLE, w.HANDLE, ctypes.POINTER(w.HANDLE), w.DWORD, w.BOOL, w.DWORD],
            w.BOOL,
        )
        self.wait = bind(self.kernel, "WaitForSingleObject", [w.HANDLE, w.DWORD], w.DWORD)
        self.close = bind(self.kernel, "CloseHandle", [w.HANDLE], w.BOOL)
        self.terminate = bind(self.kernel, "TerminateJobObject", [w.HANDLE, w.UINT], w.BOOL)
        self.query = bind(
            self.kernel,
            "QueryInformationJobObject",
            [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p],
            w.BOOL,
        )
        module = bind(self.kernel, "GetModuleHandleW", [w.LPCWSTR], w.HMODULE)("usvfs_x64.dll")
        buffer = ctypes.create_unicode_buffer(32768)
        length = (
            bind(self.kernel, "GetModuleFileNameW", [w.HMODULE, w.LPWSTR, w.DWORD], w.DWORD)(
                module, buffer, len(buffer)
            )
            if module
            else 0
        )
        if not length or length >= len(buffer) or Path(buffer.value).resolve() != self.provider:
            raise RuntimeError("módulo de fallos distinto del fijado")
        self.dll = ctypes.WinDLL(str(self.provider), handle=module, use_last_error=True)
        self.select = bind(self.dll, "usvfsTestSetJobFaultV1", [w.DWORD], w.DWORD)
        self.ledger = bind(self.dll, "usvfsTestGetJobLedgerV1", [ctypes.POINTER(Ledger)], w.DWORD)
        self.take = bind(self.dll, "usvfsTestTakeRootV1", [ctypes.POINTER(w.HANDLE)], w.DWORD)

    def write(self) -> None:
        with self._lock:
            temporary = self.directory / "native-fault.writing"
            temporary.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
            os.replace(temporary, self.directory / "native-fault.json")

    def arm(self, job: int) -> None:
        if self.state["armed"]:
            raise RuntimeError("el arnés intentó armar dos lanzamientos")
        duplicate = w.HANDLE()
        if not self.duplicate(self.current(), job, self.current(), ctypes.byref(duplicate), 0, False, 2):
            raise OSError(ctypes.get_last_error(), "DuplicateHandle del Job original")
        if not duplicate.value:
            raise OSError(6, "DuplicateHandle devolvió un duplicado inválido")
        self._job = int(duplicate.value)
        code = self.select(self.point)
        if code:
            raise OSError(code, "selector nativo de fallos")
        self.state.update(armed=True, arm_time=time.monotonic())
        self.write()

    def active(self) -> int:
        info = Accounting()
        if self._job is None or not self.query(self._job, 1, ctypes.byref(info), ctypes.sizeof(info), None):
            raise OSError(ctypes.get_last_error(), "contabilidad del Job original duplicado")
        return int(info.active)

    def finish(self, answer: Any) -> None:
        if not self.state["armed"] or self.state["finished"]:
            raise RuntimeError("retorno nativo inesperado")
        ledger = Ledger()
        ledger.size = ctypes.sizeof(ledger)
        code = self.ledger(ctypes.byref(ledger))
        root = w.HANDLE()
        take_code = self.take(ctypes.byref(root))
        self._root = int(root.value) if root.value else None
        self.state.update(
            finished=True,
            returned_time=time.monotonic(),
            returned_before_quit=not (self.directory / "quit.request").exists(),
            ledger_code=int(code),
            take_code=int(take_code),
            ledger={name: int(getattr(ledger, name)) for name in FIELDS},
            root_present=self._root is not None,
            native_answer=answer,
        )
        self.write()
        if self.done.is_set():
            self.state["late_finish"] = True
            self._close_owned()
            return
        self._deadline = time.monotonic() + 10
        self.poll()

    def _close_owned(self) -> None:
        for name in ("_root", "_job"):
            handle = getattr(self, name)
            setattr(self, name, None)
            if handle is None:
                self.state.setdefault(name + "_closed", True)
                continue
            try:
                self.state[name + "_closed"] = bool(self.close(handle))
            except (OSError, RuntimeError) as error:
                self.state[name + "_closed"] = False
                self.state[name + "_close_error"] = str(error)
        self.state["observation_done"] = True
        try:
            self.write()
        finally:
            self.done.set()

    def abort(self, reason: str) -> None:
        if self.done.is_set():
            return
        self.state.update(fixture_cleanup=True, observation_error=reason)
        try:
            if self._job is not None:
                self.state["fixture_terminate_ok"] = bool(self.terminate(self._job, 72))
            if self._root is not None:
                self.state["fixture_wait_ok"] = self.wait(self._root, 5000) == 0
        finally:
            self._close_owned()

    def poll(self) -> None:
        if self.done.is_set() or not self.state["finished"]:
            return
        try:
            root_terminal = self._root is None or self.wait(self._root, 0) == 0
            active = self.active()
            terminal = root_terminal and active == 0
            self.state.update(root_wait_ok=root_terminal, job_active=active, terminal_before_fixture_cleanup=terminal)
            if terminal:
                self._close_owned()
            elif time.monotonic() >= self._deadline:
                self.abort("el runtime no drenó el árbol antes del deadline del observador")
        except (OSError, RuntimeError) as error:
            self.abort(str(error))
