"""Productor USVFS real para COMPONENTES Windows; no representa IOrganizer/MO2.

Requiere DLL GPL externa y pin explícito. Sin la variable configurada (host/CI) el
setup SALTEA con ``MOTIVO_SIN_GATE``; con la variable presente y el proveedor sin
verificar, FALLA: nunca recurre a asignación tardía ni a un doble. MO2 completo se
acredita por separado. Todos los procesos se adquieren del creador; los PID sólo
sirven de diagnóstico.
"""

from __future__ import annotations

import ctypes as c
import hashlib
import os
import subprocess
import time
import uuid
from ctypes import wintypes as w
from pathlib import Path

import pytest

from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.kernel_launch import NativeJobListLauncher

#: Motivo del salto sin configuración. La VM rechaza cualquier salto con este texto: allí el gate DEBE correr.
MOTIVO_SIN_GATE = "gate nativo USVFS no configurado (SKYCLAW_TEST_USVFS_DLL): corre en la VM con el proveedor JobList"

#: Módulos que alcanzan este gate (congelado por ``tests/test_usvfs_native_gate.py``); es la lista que corre la VM.
MODULOS_CON_GATE_USVFS = (
    "tests/test_mo2_bridge_adopcion_windows.py",
    "tests/test_native_fixture_receipts.py",
    "tests/test_vfs_fence_e2e_proceso_real.py",
    "tests/test_vfs_job_containment_windows.py",
    "tests/test_vfs_job_identity_e2e_windows.py",
)


class Startup(c.Structure):
    _fields_ = [
        ("cb", w.DWORD),
        ("reserved", w.LPWSTR),
        ("desktop", w.LPWSTR),
        ("title", w.LPWSTR),
        ("x", w.DWORD),
        ("y", w.DWORD),
        ("xs", w.DWORD),
        ("ys", w.DWORD),
        ("xc", w.DWORD),
        ("yc", w.DWORD),
        ("fill", w.DWORD),
        ("flags", w.DWORD),
        ("show", w.WORD),
        ("reserved_length", w.WORD),
        ("reserved_data", c.c_void_p),
        ("stdin", w.HANDLE),
        ("stdout", w.HANDLE),
        ("stderr", w.HANDLE),
    ]


class ProcessInfo(c.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


class Receipt(c.Structure):
    _fields_ = [
        (name, w.DWORD)
        for name in (
            "size",
            "version",
            "providerEntries",
            "error",
            "createError",
            "closeError",
            "terminalityUnknown",
            "containedBeforeInjection",
        )
    ]


def _bind(library, name, arguments, result):
    function = getattr(library, name)
    function.argtypes = arguments
    function.restype = result
    return function


class OwnedProcess:
    """Objeto de prueba dueño del original; el bridge recibe otro duplicado."""

    def __init__(self, fixture, handle, pid, argv):
        self.fixture, self.handle, self.pid, self.args = fixture, handle, pid, argv
        self.returncode = None

    def poll(self):
        if self.returncode is None and self.fixture.wait(self.handle, 0) == 0:
            code = w.DWORD()
            self.fixture.check(self.fixture.exit_code(self.handle, c.byref(code)), "GetExitCodeProcess")
            self.returncode = int(code.value)
        return self.returncode

    def wait(self, timeout=None):
        if self.poll() is None:
            result = self.fixture.wait(self.handle, 0xFFFFFFFF if timeout is None else int(timeout * 1000))
            if result == 258:
                raise subprocess.TimeoutExpired(self.args, timeout)
            self.fixture.check(result == 0, "WaitForSingleObject")
        return self.poll()

    def kill(self):
        if self.poll() is None:
            self.fixture.check(self.fixture.terminate(self.handle, 1), "TerminateProcess original")


class UsvfsNativeFixture:
    def __init__(self):
        if "SKYCLAW_TEST_USVFS_DLL" not in os.environ:
            # Host/CI: el proveedor JobList no existe fuera del laboratorio. Saltar NO es un fallback: nunca se corre
            # contra una DLL sin verificar; con la variable presente, cualquier defecto del pin sigue fallando abajo.
            pytest.skip(MOTIVO_SIN_GATE)
        path = Path(os.environ["SKYCLAW_TEST_USVFS_DLL"])
        pin = os.environ.get("SKYCLAW_TEST_USVFS_SHA256", "")
        if not path.is_file() or len(pin) != 64 or hashlib.sha256(path.read_bytes()).hexdigest() != pin:
            raise RuntimeError("Gate nativo requiere SKYCLAW_TEST_USVFS_DLL y SHA256 correctos; sin fallback")
        self.library = c.WinDLL(str(path.resolve()), use_last_error=True)
        self.kernel = c.WinDLL("kernel32", use_last_error=True)
        self.close = _bind(self.kernel, "CloseHandle", [w.HANDLE], w.BOOL)
        self.wait = _bind(self.kernel, "WaitForSingleObject", [w.HANDLE, w.DWORD], w.DWORD)
        self.exit_code = _bind(self.kernel, "GetExitCodeProcess", [w.HANDLE, c.POINTER(w.DWORD)], w.BOOL)
        self.terminate = _bind(self.kernel, "TerminateProcess", [w.HANDLE, w.UINT], w.BOOL)
        self.current = _bind(self.kernel, "GetCurrentProcess", [], w.HANDLE)
        self.duplicate = _bind(
            self.kernel,
            "DuplicateHandle",
            [w.HANDLE, w.HANDLE, w.HANDLE, c.POINTER(w.HANDLE), w.DWORD, w.BOOL, w.DWORD],
            w.BOOL,
        )
        self.callback_type = c.WINFUNCTYPE(w.HANDLE, c.c_void_p)
        self.scope = _bind(
            self.library,
            "usvfsRunWithJobV1",
            [w.HANDLE, w.LPCWSTR, self.callback_type, c.c_void_p, c.POINTER(w.HANDLE), c.POINTER(Receipt)],
            w.DWORD,
        )
        self.create = _bind(
            self.library,
            "usvfsCreateProcessHooked",
            [
                w.LPCWSTR,
                w.LPWSTR,
                c.c_void_p,
                c.c_void_p,
                w.BOOL,
                w.DWORD,
                c.c_void_p,
                w.LPCWSTR,
                c.POINTER(Startup),
                c.POINTER(ProcessInfo),
            ],
            w.BOOL,
        )
        self.disconnect = _bind(self.library, "usvfsDisconnectVFS", [], None)
        _bind(self.library, "usvfsInitLogging", [c.c_bool], None)(False)
        parameters = _bind(self.library, "usvfsCreateParameters", [], c.c_void_p)()
        self.check(parameters, "usvfsCreateParameters")
        try:
            _bind(self.library, "usvfsSetInstanceName", [c.c_void_p, c.c_char_p], None)(
                parameters, ("native-test-" + uuid.uuid4().hex).encode()
            )
            self.check(_bind(self.library, "usvfsCreateVFS", [c.c_void_p], w.BOOL)(parameters), "usvfsCreateVFS")
        finally:
            _bind(self.library, "usvfsFreeParameters", [c.c_void_p], None)(parameters)
        self.processes = []
        self.jobs = []
        self.launcher = NativeJobListLauncher(self.execute)

    def job(self, name=None):
        from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.runtime import Win32JobObject
        from sky_claw.local.mo2.vfs_job_identity import generar_nombre_de_job

        result = Win32JobObject(name or generar_nombre_de_job())
        self.jobs.append(result)
        return result

    @staticmethod
    def check(value, operation):
        if not value:
            raise OSError(c.get_last_error(), operation)

    def duplicate_original(self, handle):
        output = w.HANDLE()
        self.check(
            self.duplicate(self.current(), handle, self.current(), c.byref(output), 0, False, 2),
            "DuplicateHandle original",
        )
        return int(output.value)

    def execute(self, job, executable, start):
        callback = self.callback_type(lambda _context: start())
        receipt = Receipt()
        receipt.size = c.sizeof(receipt)
        output = w.HANDLE()
        code = self.scope(job, executable, callback, None, c.byref(output), c.byref(receipt))
        return (
            int(code),
            int(output.value) if output.value else None,
            {name: int(getattr(receipt, name)) for name, _ in Receipt._fields_},
        )

    def spawn(self, argv, *, cwd, env):
        info, process = Startup(), ProcessInfo()
        info.cb = c.sizeof(info)
        command = c.create_unicode_buffer(subprocess.list2cmdline(argv))
        block = c.create_unicode_buffer(
            "\0".join(f"{k}={v}" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0\0"
        )
        self.check(
            self.create(
                str(argv[0]), command, None, None, False, 0x01000400, block, str(cwd), c.byref(info), c.byref(process)
            ),
            "usvfsCreateProcessHooked",
        )
        owned = OwnedProcess(self, int(process.process), int(process.pid), argv)
        self.processes.append(owned)
        self.check(self.close(process.thread), "CloseHandle original thread")
        return owned

    def launch(self, argv, *, job, cwd, env):
        originals, transferred = [], []

        def start():
            process = self.spawn(argv, cwd=cwd, env=env)
            originals.append(process)
            duplicate = self.duplicate_original(process.handle)
            transferred.append(duplicate)
            return duplicate

        try:
            self.launcher.launch(start, job_object=job, executable=Path(argv[0]))
            return originals[0]
        finally:
            for handle in transferred:
                self.check(self.close(handle), "CloseHandle duplicado original de callback")

    def cleanup(self):
        problems = []
        try:
            for job in self.jobs:
                if job._handle is None:
                    continue
                try:
                    job.terminate()
                    deadline = time.monotonic() + 10
                    while job.active_processes() and time.monotonic() < deadline:
                        time.sleep(0.02)
                    if job.active_processes() != 0:
                        raise RuntimeError("Job del fixture no vacío; terminalidad desconocida")
                except BaseException as error:
                    problems.append(error)
                finally:
                    try:
                        job.close()
                    except BaseException as error:
                        problems.append(error)
            for process in self.processes:
                try:
                    process.kill()
                    process.wait(timeout=10)
                except BaseException as error:
                    problems.append(error)
                finally:
                    try:
                        self.check(self.close(process.handle), "CloseHandle original root")
                    except BaseException as error:
                        problems.append(error)
        finally:
            self.disconnect()
        if problems:
            raise BaseExceptionGroup("Teardown nativo incompleto", problems)
