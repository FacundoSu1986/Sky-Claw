# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec file for Sky-Claw.

Build with::

    pyinstaller sky_claw.spec --clean
"""

import os
import sys

block_cipher = None


def _resolve_version_tuple():
    """Lee la versión instalada o el literal del mismo árbol de la spec, sin importar la aplicación."""
    import ast
    import pathlib
    from importlib.metadata import PackageNotFoundError, version

    from packaging.version import InvalidVersion, Version

    try:
        value = version("sky-claw")
    except PackageNotFoundError:
        # PyInstaller define SPECPATH en vez de __file__. Un cwd diferente no debe
        # decidir qué versión termina en el recurso de Windows.
        try:
            source = pathlib.Path(SPECPATH) / "sky_claw" / "__init__.py"
            assignments = [
                node.value.value
                for node in ast.walk(ast.parse(source.read_bytes()))
                if isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "__version__"
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ]
        except (OSError, SyntaxError) as exc:
            raise ValueError("VERSIONINFO sin fuente de versión válida") from exc
        if len(assignments) != 1:
            raise ValueError("VERSIONINFO exige un único literal de versión")
        value = assignments[0]
    try:
        parsed = Version(value)
    except (InvalidVersion, TypeError) as exc:
        raise ValueError("VERSIONINFO requiere una versión válida") from exc
    if parsed.epoch or len(parsed.release) != 3 or not any(parsed.release) or max(parsed.release) > 65535:
        raise ValueError("VERSIONINFO fuera de rango o sin versión")
    return (*parsed.release, 0)


_VERSION_TUPLE = _resolve_version_tuple()


def _build_version_info():
    """Construct the Windows VS_VERSION_INFO resource PyInstaller embeds in the exe.

    PyInstaller's ``EXE`` only honours the ``version=`` argument (a
    ``VSVersionInfo`` object or a path to a version text file); a bare ``dict``
    is silently ignored. We build the structure programmatically so the embedded
    FileVersion/ProductVersion always track ``_VERSION_TUPLE`` -- no manual bump.
    """
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo,
        StringFileInfo,
        StringStruct,
        StringTable,
        VarFileInfo,
        VarStruct,
        VSVersionInfo,
    )

    version_display = ".".join(str(part) for part in _VERSION_TUPLE)
    return VSVersionInfo(
        ffi=FixedFileInfo(
            filevers=_VERSION_TUPLE,
            prodvers=_VERSION_TUPLE,
            mask=0x3F,
            flags=0x0,
            OS=0x40004,  # VOS_NT_WINDOWS32
            fileType=0x1,  # VFT_APP
            subtype=0x0,
            date=(0, 0),
        ),
        kids=[
            StringFileInfo(
                [
                    StringTable(
                        "040904B0",  # U.S. English (0x0409), Unicode codepage (0x04B0)
                        [
                            StringStruct("CompanyName", "FacundoSu1986"),
                            StringStruct("FileDescription", "Agente autónomo de modding para Skyrim"),
                            StringStruct("FileVersion", version_display),
                            StringStruct("InternalName", "SkyClawApp"),
                            StringStruct("LegalCopyright", "Copyright (C) 2025-2026 FacundoSu1986. GPL-3.0-only"),
                            StringStruct("OriginalFilename", "SkyClawApp.exe"),
                            StringStruct("ProductName", "Sky-Claw"),
                            StringStruct("ProductVersion", version_display),
                        ],
                    )
                ]
            ),
            VarFileInfo([VarStruct("Translation", [0x0409, 0x04B0])]),
        ],
    )

# Collect data files: GUI css + image assets, xEdit scripts, and
# fail-closed security policy data required at import time.
datas = [
    # GUI assets served via add_static_files in sky_claw_gui.setup_app.
    # Without these the frozen exe crashes at startup (the directory does
    # not exist inside sys._MEIPASS).
    ("sky_claw/app/gui/styles.css", "sky_claw/app/gui"),
    ("sky_claw/app/gui/assets", "sky_claw/app/gui/assets"),
    ("sky_claw/local/xedit/scripts", "sky_claw/local/xedit/scripts"),
    # PR-3b Synthesis: fuentes del shim que compila la Fase 1 (anclado en test_packaging.py).
    ("sky_claw/local/tools/synthesis_shim_fuentes", "sky_claw/local/tools/synthesis_shim_fuentes"),
    ("sky_claw/local/mo2/plugin_bundle/skyclaw_bridge", "sky_claw/local/mo2/plugin_bundle/skyclaw_bridge"),
    ("sky_claw/app/security/security_policy.yaml", "sky_claw/app/security"),
    # Carga legal (GPLv3 §4/§6): el texto de la licencia viaja con el ejecutable y lo exporta
    # --export-licenses. Cada entrada bajo sky_claw/legal está anclada por igualdad en
    # test_third_party_notices_invariant.py y en PREFIJOS_DATAS_ESPERADOS_SPEC (--check-spec-datas).
    ("LICENSE", "sky_claw/legal"),
    ("THIRD_PARTY_NOTICES.md", "sky_claw/legal"),
    ("licenses/third_party", "sky_claw/legal/licenses/third_party"),
]

# Hidden imports that PyInstaller cannot detect automatically.
hiddenimports = [
    # Async I/O
    "aiohttp",
    "aiosqlite",
    "aiofiles",
    "aiofiles.os",
    # Validation
    "pydantic",
    "pydantic_core",
    "pydantic.deprecated.decorator",
    # Retry logic
    "tenacity",
    # XML parsing
    "defusedxml",
    "defusedxml.ElementTree",
    # Archive extraction (optional, may not be installed)
    "py7zr",
    "rarfile",
    # LLM providers
    "sky_claw.app.agent.providers",
    # Web UI
    "sky_claw.app.web",
    "sky_claw.app.web.app",
    # SSL/TLS for HTTPS
    "ssl",
    "certifi",
    # SQLite
    "sqlite3",
    # All sky_claw submodules
    "sky_claw.app.agent.router",
    "sky_claw.app.agent.tools",
    "sky_claw.app.comms.telegram",
    "sky_claw.app.comms.telegram_sender",
    "sky_claw.app.db.async_registry",
    "sky_claw.app.db.registry",
    "sky_claw.local.fomod.installer",
    "sky_claw.local.fomod.parser",
    "sky_claw.local.fomod.resolver",
    "sky_claw.local.loot.cli",
    "sky_claw.local.mo2.vfs",
    "sky_claw.local.mo2.vfs_arranque",  # H-02: arranque liviano del worker (única entrada de --vfs-worker)
    "sky_claw.local.mo2.vfs_worker",
    "sky_claw.local.mo2.vfs_broker",
    "sky_claw.local.mo2.wb315_candidate_lab",
    "sky_claw.local.mo2.wrye_bash_handler",
    "sky_claw.app.orchestrator.sync_engine",
    "sky_claw.app.scraper.masterlist",
    "sky_claw.app.scraper.nexus_downloader",
    "sky_claw.app.security.hitl",
    "sky_claw.app.security.network_gateway",
    "sky_claw.app.security.path_validator",
    "sky_claw.app.security.sanitize",
    "sky_claw.local.tools_installer",
    "sky_claw.local.local_config",
    "sky_claw.local.xedit.runner",
    "sky_claw.local.xedit.output_parser",
    "sky_claw.local.xedit.conflict_analyzer",
    # New modules (added during migration audit 2026-04-22)
    "sky_claw.app.core.dlq_manager",
    "sky_claw.app.orchestrator.tool_dispatcher",
    "sky_claw.app.orchestrator.tool_strategies",
    "sky_claw.app.orchestrator.tool_strategies.base",
    "sky_claw.app.orchestrator.tool_strategies.execute_loot_sorting",
    "sky_claw.app.orchestrator.tool_strategies.execute_synthesis",
    "sky_claw.app.orchestrator.tool_strategies.generate_bashed_patch",
    "sky_claw.app.orchestrator.tool_strategies.generate_lods",
    "sky_claw.app.orchestrator.tool_strategies.middleware",
    "sky_claw.app.orchestrator.tool_strategies.query_mod_metadata",
    "sky_claw.app.orchestrator.tool_strategies.resolve_conflict_patch",
    "sky_claw.app.orchestrator.tool_strategies.scan_asset_conflicts",
    "sky_claw.app.orchestrator.tool_strategies.validate_plugin_limit",
    "sky_claw.app.security.loop_guardrail",
    "sky_claw.app.agent.xml_tool_call_parser",
    "sky_claw.app.agent.hermes_parser",  # Shim de importación legado.
    # T5-v2: backend COM UIA real — comtypes se importa perezosamente y
    # PyInstaller no lo ve en la fase de análisis. Los submódulos generados
    # (``comtypes.gen.UIAutomationClient``) y los helpers client se
    # resuelven en tiempo de ejecución; los tipos que PyInstaller ve tienen
    # que ser los que el runner importa a nivel de módulo (vía
    # ``dyndolod_uia_windows``).
    "comtypes",
    "comtypes.client",
    "comtypes.gen.UIAutomationClient",
    "sky_claw.local.tools.dyndolod_uia_windows",
    # T5-v2.1: el worker del gate corre como PROCESO aparte (`--skyclaw-uia-helper`
    # re-invoca este mismo exe). El import del helper es perezoso y condicional en
    # `__main__`, así que se declara explícito para que el bundle CONGELADO lo
    # contenga: sin esto, el helper del release moriría con ImportError y toda la
    # etapa 9 del exe quedaría fail-closed.
    "sky_claw.local.tools.dyndolod_uia_ejecutor",
    "sky_claw.local.tools.dyndolod_uia_helper",
    # #661 P3: el driver MUTANTE de la etapa 9 desatendida corre en su propio
    # worker (`--skyclaw-uia-driver-helper`), importado de forma perezosa y
    # condicional en `__main__`: sin declararlo, el bundle congelado no lo trae y
    # todo paso desatendido del release volvería SIN_RESPUESTA.
    "sky_claw.local.tools.dyndolod_uia_driver_ejecutor",
    "sky_claw.local.tools.dyndolod_uia_driver_helper",
    "sky_claw.local.tools.dyndolod_uia_driver_windows",
]

# Un entorno de desarrollo instala los extras incluso para el ensayo del ejecutable base.
_perfil_exe = os.environ.get("SKYCLAW_BUILD_PROFILE","base")
if _perfil_exe not in ("base", "native-parallax"):
    raise ValueError("Perfil de construcción desconocido")
_excluir_extra = ["numpy","PIL"] if _perfil_exe == "base" else []

a = Analysis(
    ["sky_claw/__main__.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        *_excluir_extra,
        "tests",
        "pytest",
        "_pytest",
        "hypothesis",
        "test",
        # El laboratorio ejecuta WB315 como proceso separado del PYZ de la aplicación.
        "bash",
        "ll315",
        # PR-LIC-03B (B08): impedir que herramientas exclusivas de build en el venv
        # se filtren accidentalmente al ejecutable congelado.
        "setuptools",
        "pkg_resources",
        "packaging",
        "trove_classifiers",
        "hatchling",
        "hatch_vcs",
        "editables",
        "pathspec",
        "pluggy",
        "setuptools_scm",
        "tomlkit",
        "vcs_versioning",
        "altgraph",
        # PR-LIC-04 (PKG-02C): Sky-Claw no consume Plotly; excluir módulo y assets del ejecutable.
        "nicegui.elements.plotly",
        "nicegui.elements.plotly.plotly",
    ],
    noarchive=False,
    optimize=0,
    cipher=block_cipher,
)

# Runtime externo de Microsoft. No copiarlo desde el SDK, Python ni ruedas de terceros.
# Cargar la misma regla usada por la reconciliación sin importar Sky-Claw ni registrar otro módulo.
from runpy import run_path as _run_path

_sin_runtime_windows = _run_path(os.path.join(SPECPATH, "scripts", "runtime_windows.py"))["sin_runtime_windows"]
a.binaries, a.datas = _sin_runtime_windows(a.binaries), _sin_runtime_windows(a.datas)


# H-7: el SQLite que trae Python 3.11 para Windows puede corromper una base en modo WAL (falla «WAL-reset»). Se cambia
# acá porque por esta spec pasan todos los builds; el porqué y la versión están en scripts/sqlite_fijado.py.
if sys.platform == "win32":
    import importlib.util

    # SPECPATH y no `import scripts`: la carpeta desde la que se corre PyInstaller no decide qué archivo se carga.
    _modulo = importlib.util.spec_from_file_location(
        "sqlite_fijado", os.path.join(SPECPATH, "scripts", "sqlite_fijado.py")
    )
    _sqlite_fijado = importlib.util.module_from_spec(_modulo)
    _modulo.loader.exec_module(_sqlite_fijado)
    a.binaries = _sqlite_fijado.fijar_sqlite(a.binaries, workpath)


def _es_recurso_plotly_excluido(ruta_destino: str) -> bool:
    """Devuelve True únicamente para recursos bajo el subárbol nicegui/elements/plotly/."""
    norm = str(ruta_destino).replace("\\", "/").lstrip("/").lower()
    return norm == "nicegui/elements/plotly" or norm.startswith("nicegui/elements/plotly/")


# PR-LIC-04 (PKG-02C): filtrar recursos y módulos de Plotly agregados por el hook de NiceGUI
# antes de exportar el Analysis TOC y construir el ejecutable.
a.datas = [entry for entry in a.datas if not _es_recurso_plotly_excluido(entry[0])]
a.pure = [
    entry
    for entry in a.pure
    if str(entry[0]).lower() != "nicegui.elements.plotly"
    and not str(entry[0]).lower().startswith("nicegui.elements.plotly.")
]

# PR-LIC-03B (B04/B13): exportación opt-in del Analysis TOC real entregado a PYZ y EXE.
_toc_export_path = os.environ.get("SKYCLAW_EXPORT_ANALYSIS_TOC", "").strip()
if _toc_export_path:
    import json as _json
    import pathlib as _pathlib

    _toc_dest = _pathlib.Path(_toc_export_path)
    _toc_dest.parent.mkdir(parents=True, exist_ok=True)
    _toc_payload = {
        "schema_version": 1,
        "pure": [[str(d), str(s), str(t)] for d, s, t in a.pure],
        "binaries": [[str(d), str(s), str(t)] for d, s, t in a.binaries],
        "datas": [[str(d), str(s), str(t)] for d, s, t in a.datas],
        "scripts": [[str(d), str(s), str(t)] for d, s, t in a.scripts],
    }
    _toc_tmp = _toc_dest.with_suffix(_toc_dest.suffix + ".tmp")
    _toc_tmp.write_text(_json.dumps(_toc_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(_toc_tmp, _toc_dest)

pyz = PYZ(a.pure, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="SkyClawApp",
    # El de la ventana es el mismo archivo (anclado en test_icono_de_la_app.py).
    icon="sky_claw/app/gui/assets/sky_claw.ico",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    # Comprimida cambiaría de huella y el gate de SQLite rechazaría un build bueno.
    upx_exclude=["sqlite3.dll"],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    # Embedded VS_VERSION_INFO resource. PyInstaller reads the ``version=``
    # kwarg only (a bare ``version_info`` dict is silently dropped), so the
    # version tuple is derived at build time from the package/git-tag version --
    # see ``_resolve_version_tuple``/``_build_version_info`` above.
    version=_build_version_info() if sys.platform == "win32" else None,
)
