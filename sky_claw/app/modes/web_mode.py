"""Web mode entry point — headless NiceGUI server with configurable port."""

from __future__ import annotations

import argparse

from sky_claw.app.gui._bootloader import run_nicegui

__all__ = ["run_web_mode"]


def run_web_mode(args: argparse.Namespace) -> None:
    run_nicegui(args, port=getattr(args, "port", 8081), title="Sky-Claw Web", show=False)
