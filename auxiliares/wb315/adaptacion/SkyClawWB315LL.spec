# -*- mode: python ; coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
import json
import re
from pathlib import Path

root = Path(SPECPATH)
flags = json.loads((root / "build-flags.json").read_text(encoding="utf-8"))
a = Analysis(
    [str(root / "bootstrap_portable.py")],
    pathex=[str(root)], binaries=[], datas=[], hiddenimports=flags["hidden"],
    hookspath=[], hooksconfig={}, runtime_hooks=[], excludes=flags["exclude"],
    noarchive=False, optimize=0,
)

# These run-time libraries must come from the operating system or an official
# installation of the Microsoft x64 Visual C++ Redistributable, not our archive.
ms = re.compile(r"^(?:api-ms-win-|ext-ms-win-|vcruntime|msvcp|msvcr|concrt|vcomp|vcamp|vccorlib|mfc\d|mfcm\d|ucrtbase).*\.dll$", re.I)
def external(item):
    return any(ms.match(Path(str(part)).name) for part in item[:2])

a.binaries = [entry for entry in a.binaries if not external(entry)]
a.datas = [entry for entry in a.datas if not external(entry)]
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name="SkyClawWB315LL",
    debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
    console=True, disable_windowed_traceback=False, argv_emulation=False,
    target_arch=None, codesign_identity=None, entitlements_file=None,
    version=str(root / "version.txt"),
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, upx_exclude=[], name="SkyClawWB315LL")
