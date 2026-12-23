"""IPlugin observador: perfila llamadas reales, sin reemplazar el bridge."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
import time
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING, Any

import mobase
from PyQt6.QtCore import QCoreApplication, QTimer

from .native_fault import NativeFaultProbe
from .return_evidence import completed_python_return

if TYPE_CHECKING:
    _PluginBase = object
else:
    _PluginBase = mobase.IPlugin


class Observer(_PluginBase):
    def name(self) -> str:
        return "JobList Evidence Observer"

    def author(self) -> str:
        return "Sky-Claw laboratorio"

    def description(self) -> str:
        return "Observa init, preflight y cierres; no modifica sus resultados."

    def version(self) -> Any:
        return mobase.VersionInfo(1, 0, 0)

    def settings(self) -> list[Any]:
        return []

    def init(self, organizer: Any) -> bool:
        if os.environ.get("COMPUTERNAME") != "MO2-AUDIT":
            raise RuntimeError("observador exclusivo de VM")
        self.organizer = organizer
        cfg = json.loads(Path(__file__).with_name("joblist_observer.json").read_text(encoding="utf-8"))
        self.directory = Path(cfg["case_root"]).resolve()
        root = Path("C:/SkyClaw_Spike_Sandbox/mo2-joblist-20261113-01/chain-integral-20261114-01")
        if not self.directory.is_relative_to(root) or not self.directory.is_dir():
            raise RuntimeError("directorio de evidencia no admitido")
        self.lock = threading.RLock()
        bridge = Path(__file__).parent.parent / "skyclaw_bridge"
        self.files = {
            str(bridge / p).replace("\\", "/").lower() for p in ("runtime.py", "plugin.py", "kernel_launch.py")
        }
        self.fault: NativeFaultProbe | None = None
        if cfg.get("native_point") is not None:
            self.fault = NativeFaultProbe(
                self.directory, cfg["native_point"], bridge.parent.parent / "usvfs_x64.dll", cfg["provider_sha256"]
            )
        if sys.getprofile() is not None or threading.getprofile() is not None:
            raise RuntimeError("observador no puede desplazar otro profiler")
        sys.setprofile(self.profile)
        threading.setprofile(self.profile)
        organizer.onAboutToRun(self.before_run)
        organizer.onUserInterfaceInitialized(self.ui_ready)
        self.timer = QTimer()
        self.timer.timeout.connect(self.poll)
        self.timer.start(100)
        self.record({"event": "observer_init", "python": sys.version, "implementation": sys.implementation.name})
        return True

    def record(self, data: dict[str, Any]) -> None:
        with self.lock, (self.directory / "mo2-observed.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"time": time.monotonic(), **data}) + "\n")

    def profile(self, frame: FrameType, event: str, arg: Any) -> None:
        # El profiler no altera argumentos, retornos, funciones ni excepciones.
        code = frame.f_code
        filename = code.co_filename.replace("\\", "/").lower()
        if self.fault is not None and filename in self.files and code.co_name == "execute":
            try:
                if event == "call":
                    self.fault.arm(frame.f_locals["job"])
                elif event == "return":
                    self.fault.finish(arg)
            except (OSError, RuntimeError, ValueError, TypeError) as error:
                self.fault.abort(str(error))
                raise
        container = frame.f_locals.get("self")
        if (
            event == "call"
            and code.co_name == "put"
            and type(container).__name__ == "BridgeEventOutbox"
            and type(container).__module__ == "skyclaw_bridge.runtime"
        ):
            item = frame.f_locals.get("item")
            if isinstance(item, dict) and (
                item.get("type") == "launch_ack" or item.get("event") in {"worker_exit", "bridge_error"}
            ):
                with contextlib.suppress(OSError):
                    self.record({"event": "bridge_outbox", "message": dict(item)})
        names = {
            "init",
            "verify_mo2_breakaway_allowed",
            "wait_for_process_handle",
            "close_process_handle",
            "_close_process_handle",
            "_terminate_and_confirm_empty",
            "close",
        }
        if event not in {"call", "return"} or filename not in self.files or code.co_name not in names:
            return
        data: dict[str, Any] = {
            "event": "python_profile",
            "phase": event,
            "function": code.co_qualname,
            "module": filename,
            "thread": threading.get_ident(),
        }
        if event == "return" and isinstance(arg, (bool, int, str, tuple, type(None))):
            data["returned"] = arg
            data["returned_normally"] = completed_python_return(frame)
        running = frame.f_locals.get("running")
        if running is None and frame.f_back is not None and frame.f_back.f_code.co_name == "_close_process_handle":
            running = frame.f_back.f_locals.get("running")
        if running is not None:
            data["job_id"] = running.request.job_id
            data["close_error"] = running.process_handle_close_error
        with contextlib.suppress(OSError):
            self.record(data)

    def before_run(self, *args: Any) -> bool:
        self.record(
            {"event": "beforeRun", "args": [str(x) for x in args], "current_profile": self.organizer.profile().name()}
        )
        return True

    def ui_ready(self, _window: Any) -> None:
        self.record({"event": "ui_ready", "profile": self.organizer.profile().name()})
        (self.directory / "ui-ready.json").write_text(json.dumps({"ready": True}), encoding="utf-8")

    def poll(self) -> None:
        if self.fault is not None:
            self.fault.poll()
        if (self.directory / "quit.request").exists():
            if self.fault is not None and not self.fault.done.is_set():
                if self.fault.state["finished"]:
                    return
                self.fault.abort("quit solicitado antes del retorno del proveedor")
            self.timer.stop()
            self.record({"event": "quit_requested"})
            QCoreApplication.instance().quit()


def createPlugin() -> Observer:  # noqa: N802 - API de MO2
    return Observer()
