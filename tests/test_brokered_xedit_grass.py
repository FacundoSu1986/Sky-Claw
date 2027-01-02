"""Tests TDD de PR-I — Fase A de Grass Cache bajo VFS Broker sobre el clon autorizado.

Verifica:
- Allowlist cerrada (`tool_id="xedit_grass"`), solo lectura (`mutation_targets == ()`),
  ejecutables y scripts estrictamente acotados.
- Handler `_xedit_grass_handler` en `vfs_worker.py`: argv reconstruido sin IPC crudo,
  `-D:` virtual, `-P:` e `-I:` del clon, `-R:` en directorio born-empty, integridad del script
  canónico, detección de fallos silenciosos (`exit_code == 0` sin log o con errores/
  excepciones en log) y visibilidad de plugins en el overlay.
- Adaptador `BrokeredXEditGrassRunner`: perfil clonado obligatorio (`profile != source_profile`),
  verificación estricta de atestación (perfil, fingerprint, canary y grandchild_sha256)
  y dominio `virtual_usvfs`.
- Reconciliación del ciclo de vida en `GrassCacheService.analyze_prerequisites`:
  fail-closed sin broker, locks `grass-cache` → `load-order`, creación del clon,
  `conflicting_mods` solo en el clon, `preparar_modlist_brokered`, y `teardown()`
  garantizado en `finally` (éxito, error, timeout y `CancelledError`).
- Paridad de superficie hermana (`xedit_readonly_tool.run_xedit_script`): rechaza
  `XEditRunner` standalone para scripts de grass y acepta dominio `virtual_usvfs`.
- Anclas AST y mypy estricto (invariante I-6).
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import os
import pathlib
import shutil
import threading
import tomllib
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.agent.tools.xedit_readonly_tool import run_xedit_script
from sky_claw.local.mo2.brokered_xedit_grass import BrokeredXEditGrassRunner
from sky_claw.local.mo2.vfs_attestation import build_attestation_challenge
from sky_claw.local.mo2.vfs_broker import VfsJobTimeoutError
from sky_claw.local.mo2.vfs_contracts import (
    ALLOWED_VFS_TOOL_IDS,
    VFS_PROTOCOL_VERSION,
    XEDIT_GRASS_ALLOWED_SCRIPTS,
    XEDIT_GRASS_EXECUTABLE_NAMES,
    VfsJob,
    VfsJobResult,
    VfsProtocolError,
)
from sky_claw.local.mo2.vfs_manifest import VfsWorkerManifest
from sky_claw.local.mo2.vfs_worker import _default_handlers, _xedit_grass_handler, execute_worker_manifest
from sky_claw.local.tools.grass_cache_service import GrassCacheService
from sky_claw.local.tools.grass_preflight import ResultadoPreflightGrass
from sky_claw.local.xedit.grass_analyzer import (
    SCRIPT_WORLDSPACES,
    SCRIPT_ZERO_BOUNDS,
)
from sky_claw.local.xedit.runner import XEditRunner, XEditTimeoutError
from sky_claw.local.xedit.script_staging import stage_scripts

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Helpers de fixtures
# ---------------------------------------------------------------------------


def _crear_entorno_mo2(
    tmp_path: pathlib.Path,
    *,
    mod_plugin: str = "WorldMod.esp",
    materializar_mod_en_virtual: bool = True,
    ini_del_clon: bool = True,
) -> dict[str, pathlib.Path]:
    """Crea una instalación MO2 + Skyrim + xEdit sintética con un mod exclusivo del overlay."""
    mo2_root = tmp_path / "MO2"
    profile_orig = mo2_root / "profiles" / "Default"
    profile_clone = mo2_root / "profiles" / "SkyClaw-GrassCache"
    mods_dir = mo2_root / "mods"
    mod_dir = mods_dir / "WorldspaceMod"
    overwrite_dir = mo2_root / "overwrite"
    game_dir = tmp_path / "Skyrim"
    physical_data = game_dir / "Data"
    virtual_data = tmp_path / "VirtualSkyrim" / "Data"
    xedit_dir = tmp_path / "SSEEdit"
    xedit_exe = xedit_dir / "SSEEdit.exe"

    for d in (profile_orig, profile_clone, mod_dir, overwrite_dir, physical_data, virtual_data, xedit_dir):
        d.mkdir(parents=True, exist_ok=True)

    (game_dir / "SkyrimSE.exe").write_bytes(b"MZ")
    xedit_exe.write_bytes(b"MZ-XEDIT")
    stage_scripts(xedit_dir / "Edit Scripts", [SCRIPT_WORLDSPACES, SCRIPT_ZERO_BOUNDS])

    # Archivo base en Data físico (vanilla) y en virtual_data.
    (physical_data / "Skyrim.esm").write_bytes(b"TES4-BASE")
    (virtual_data / "Skyrim.esm").write_bytes(b"TES4-BASE")

    # Plugin y canary EXCLUSIVOS del mod habilitado (NO existen en Data físico).
    (mod_dir / mod_plugin).write_bytes(b"TES4-MOD-WORLDSPACE")
    (mod_dir / "SKSE" / "Plugins").mkdir(parents=True, exist_ok=True)
    canary_bytes = b"canary-worldspace-mod-v1"
    (mod_dir / "SKSE" / "Plugins" / "skyclaw-canary.txt").write_bytes(canary_bytes)

    if materializar_mod_en_virtual:
        (virtual_data / mod_plugin).write_bytes(b"TES4-MOD-WORLDSPACE")
        (virtual_data / "SKSE" / "Plugins").mkdir(parents=True, exist_ok=True)
        (virtual_data / "SKSE" / "Plugins" / "skyclaw-canary.txt").write_bytes(canary_bytes)

    modlist_content = "+WorldspaceMod\n"
    plugins_content = f"*Skyrim.esm\n*{mod_plugin}\n"
    for prof in (profile_orig, profile_clone):
        (prof / "modlist.txt").write_text(modlist_content, encoding="utf-8")
        (prof / "plugins.txt").write_text(plugins_content, encoding="utf-8")
        if prof == profile_orig or ini_del_clon:
            (prof / "Skyrim.ini").write_bytes(b"[General]\r\n")

    return {
        "mo2_root": mo2_root,
        "profile_orig": profile_orig,
        "profile_clone": profile_clone,
        "mods_dir": mods_dir,
        "game_dir": game_dir,
        "physical_data": physical_data,
        "virtual_data": virtual_data,
        "xedit_exe": xedit_exe,
    }


def _manifest_xedit(
    entorno: dict[str, pathlib.Path],
    *,
    script_name: str = SCRIPT_WORLDSPACES,
    plugins: list[str] | None = None,
    expected_plugins: list[str] | None = None,
    profile: str = "SkyClaw-GrassCache",
) -> VfsWorkerManifest:
    challenge = build_attestation_challenge(
        data_root=entorno["mo2_root"],
        mods_dir=entorno["mods_dir"],
        profile=profile,
        physical_data_dir=entorno["physical_data"],
    )
    lista_plugins = plugins if plugins is not None else ["Skyrim.esm", "WorldMod.esp"]
    esperados = expected_plugins if expected_plugins is not None else list(lista_plugins)
    job = VfsJob.create(
        instance_id="mo2-test",
        profile=profile,
        tool_id="xedit_grass",
        payload={
            "xedit_exe": str(entorno["xedit_exe"]),
            "script_name": script_name,
            "plugins": lista_plugins,
            "expected_plugins": esperados,
        },
        timeout_seconds=60.0,
        expected_fingerprint=challenge.profile_fingerprint,
        mutation_targets=(),
    )
    return VfsWorkerManifest(
        protocol_version=2,
        job=job,
        challenge=challenge,
        descriptor_path=entorno["mo2_root"] / "descriptor.json",
        data_root=entorno["mo2_root"],
        mods_dir=entorno["mods_dir"],
        install_root=entorno["mo2_root"],
        virtual_data_dir=entorno["virtual_data"],
    )


async def _return_sha(sha: str) -> str:
    return sha


# ---------------------------------------------------------------------------
# 1. Contratos y allowlist cerrada (vfs_contracts.py)
# ---------------------------------------------------------------------------


def test_allowlist_incluye_xedit_grass_sin_permisos_ajenos() -> None:
    esperados = frozenset(
        {
            "health",
            "loot_sort",
            "texgen",
            "dyndolod",
            "synthesis",
            "bodyslide",
            "pandora",
            "ngio",
            "wrye_bash",
            "xedit_grass",
        }
    )
    assert esperados == ALLOWED_VFS_TOOL_IDS
    assert _default_handlers()["xedit_grass"] is _xedit_grass_handler
    assert frozenset({SCRIPT_WORLDSPACES, SCRIPT_ZERO_BOUNDS}) == XEDIT_GRASS_ALLOWED_SCRIPTS
    assert "sseedit.exe" in XEDIT_GRASS_EXECUTABLE_NAMES


def test_vfs_job_xedit_grass_rechaza_mutation_targets(tmp_path: pathlib.Path) -> None:
    with pytest.raises(VfsProtocolError, match="mutation_targets"):
        VfsJob.create(
            instance_id="mo2-test",
            profile="SkyClaw-GrassCache",
            tool_id="xedit_grass",
            payload={
                "xedit_exe": str(tmp_path / "SSEEdit.exe"),
                "script_name": SCRIPT_WORLDSPACES,
                "plugins": ["Skyrim.esm"],
                "expected_plugins": ["Skyrim.esm"],
            },
            timeout_seconds=60.0,
            expected_fingerprint="a" * 64,
            mutation_targets=(tmp_path / "salida.esp",),
        )


def test_vfs_job_xedit_grass_rechaza_ejecutable_y_script_no_permitidos(tmp_path: pathlib.Path) -> None:
    with pytest.raises(VfsProtocolError, match="xedit_exe"):
        VfsJob.create(
            instance_id="mo2-test",
            profile="SkyClaw-GrassCache",
            tool_id="xedit_grass",
            payload={
                "xedit_exe": str(tmp_path / "powershell.exe"),
                "script_name": SCRIPT_WORLDSPACES,
                "plugins": ["Skyrim.esm"],
                "expected_plugins": ["Skyrim.esm"],
            },
            timeout_seconds=60.0,
            expected_fingerprint="a" * 64,
            mutation_targets=(),
        )

    with pytest.raises(VfsProtocolError, match="script_name"):
        VfsJob.create(
            instance_id="mo2-test",
            profile="SkyClaw-GrassCache",
            tool_id="xedit_grass",
            payload={
                "xedit_exe": str(tmp_path / "SSEEdit.exe"),
                "script_name": "apply_leveled_list_merge.pas",
                "plugins": ["Skyrim.esm"],
                "expected_plugins": ["Skyrim.esm"],
            },
            timeout_seconds=60.0,
            expected_fingerprint="a" * 64,
            mutation_targets=(),
        )


def test_vfs_job_xedit_grass_rechaza_claves_extra_y_sin_expected_plugins(tmp_path: pathlib.Path) -> None:
    with pytest.raises(VfsProtocolError):
        VfsJob.create(
            instance_id="mo2-test",
            profile="SkyClaw-GrassCache",
            tool_id="xedit_grass",
            payload={
                "xedit_exe": str(tmp_path / "SSEEdit.exe"),
                "script_name": SCRIPT_WORLDSPACES,
                "plugins": ["Skyrim.esm"],
                "expected_plugins": ["Skyrim.esm"],
                "argv": ["-IKnowWhatImDoing"],
            },
            timeout_seconds=60.0,
            expected_fingerprint="a" * 64,
            mutation_targets=(),
        )

    with pytest.raises(VfsProtocolError, match="expected_plugins"):
        VfsJob.create(
            instance_id="mo2-test",
            profile="SkyClaw-GrassCache",
            tool_id="xedit_grass",
            payload={
                "xedit_exe": str(tmp_path / "SSEEdit.exe"),
                "script_name": SCRIPT_WORLDSPACES,
                "plugins": ["Skyrim.esm"],
            },
            timeout_seconds=60.0,
            expected_fingerprint="a" * 64,
            mutation_targets=(),
        )


# ---------------------------------------------------------------------------
# 2. Worker handler (_xedit_grass_handler) — overlay, argv, errores silenciosos
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("script", sorted(XEDIT_GRASS_ALLOWED_SCRIPTS))
async def test_worker_xedit_grass_ejecuta_sobre_clon_y_lee_overlay_virtual(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    script: str,
) -> None:
    entorno = _crear_entorno_mo2(tmp_path, mod_plugin="WorldMod.esp", materializar_mod_en_virtual=True)
    manifest = _manifest_xedit(entorno, script_name=script)
    capturado: dict[str, Any] = {}

    async def _fake_captura(
        args: list[str], *, timeout: int, cwd: str, on_process_started: Callable[[int], None], **opciones: object
    ) -> tuple[bytes, bytes, int]:
        assert callable(on_process_started)
        assert opciones["require_job"] is True
        assert opciones["herramienta"] == "xEdit"
        assert opciones["max_output_bytes"] == 16 * 1024 * 1024
        capturado["args"] = list(args)
        capturado["cwd"] = cwd
        log_arg = next(a for a in args if a.startswith("-R:"))
        log_path = pathlib.Path(log_arg[3:])
        assert not log_path.exists(), "el archivo -R: debe nacer vacío/inexistente (anti-stale)"
        log_path.write_text(
            "[00:01] Processing: WorldMod.esp\n"
            "[00:02] WSGRASS|01000D62|ModWorld|WorldMod.esp\n"
            "[00:02] SUMMARY|grass_worldspaces=1|land_scanned=10|ltex_grass=2|no_grass_worldspaces=0\n",
            encoding="utf-8",
        )
        return b"", b"", 0

    monkeypatch.setattr("sky_claw.local.mo2.vfs_worker._capturar_en_el_job_del_worker", _fake_captura)

    resultado = await execute_worker_manifest(
        manifest,
        grandchild_probe=lambda _p, sha, _t: _return_sha(sha),
    )

    assert resultado.success is True
    assert resultado.exit_code == 0
    assert "WSGRASS|01000D62|ModWorld|WorldMod.esp" in resultado.stdout
    assert resultado.tool_result["log_present"] is True
    assert resultado.tool_result["profile"] == "SkyClaw-GrassCache"
    assert capturado["cwd"] == str(entorno["xedit_exe"].parent.resolve())
    args = capturado["args"]
    assert f"-D:{entorno['virtual_data'].resolve()}" in args
    assert f"-P:{(entorno['profile_clone'] / 'plugins.txt').resolve()}" in args
    assert [a for a in args if a.lower().startswith("-i:")] == [
        f"-I:{(entorno['profile_clone'] / 'Skyrim.ini').resolve()}"
    ]
    assert [a for a in args if a.lower().startswith("-m:")] == [f"-M:{entorno['profile_clone'].resolve()}{os.sep}"]
    assert f"-script:{script}" in args
    assert args.count("-DontCacheSave") == 1, "el análisis no puede dejar .refcache en Data u overwrite"
    assert "-DontCache" not in args and "-DontCacheLoad" not in args
    assert "-IKnowWhatImDoing" not in args
    assert "-quickautoclean" not in args
    # El log temporal -R: debe limpiarse al salir.
    log_path = pathlib.Path(next(a[3:] for a in args if a.startswith("-R:")))
    assert not log_path.exists()


@pytest.mark.parametrize("script", sorted(XEDIT_GRASS_ALLOWED_SCRIPTS))
async def test_sin_ini_del_clon_no_lanza_sseedit_ni_usa_el_ini_del_perfil_original(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, script: str
) -> None:
    entorno = _crear_entorno_mo2(tmp_path, ini_del_clon=False)
    assert (entorno["profile_orig"] / "Skyrim.ini").is_file()
    manifest = _manifest_xedit(entorno, script_name=script)

    async def inesperado(*args: object, **kwargs: object) -> None:
        pytest.fail("Sin el Skyrim.ini del clon, xEdit puede buscar los INI globales o quedar esperando un diálogo.")

    monkeypatch.setattr("sky_claw.local.mo2.vfs_worker._capturar_en_el_job_del_worker", inesperado)
    with pytest.raises(ValueError, match=r"Skyrim\.ini"):
        await _xedit_grass_handler(manifest)


@pytest.mark.parametrize("script", sorted(XEDIT_GRASS_ALLOWED_SCRIPTS))
@pytest.mark.parametrize("nombre", ["Skyrim.ini", "SkyrimCustom.ini"])
async def test_no_se_permiten_enlaces_en_los_ini_auxiliares_del_clon(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, script: str, nombre: str
) -> None:
    from sky_claw.local.mo2 import vfs_worker

    entorno = _crear_entorno_mo2(tmp_path)
    manifest = _manifest_xedit(entorno, script_name=script)
    ini = entorno["profile_clone"] / nombre
    ini.write_bytes(b"[General]\r\n")
    original = vfs_worker.link_kind
    monkeypatch.setattr(vfs_worker, "link_kind", lambda p: "symlink" if p == ini else original(p))

    async def inesperado(*args: object, **kwargs: object) -> None:
        pytest.fail(f"SSEEdit no puede arrancar con {nombre} enlazado")

    monkeypatch.setattr(vfs_worker, "_capturar_en_el_job_del_worker", inesperado)
    with pytest.raises((OSError, ValueError), match=nombre):
        await _xedit_grass_handler(manifest)


async def test_worker_xedit_grass_falla_cerrado_si_plugin_no_visible_en_overlay(tmp_path: pathlib.Path) -> None:
    entorno = _crear_entorno_mo2(tmp_path, mod_plugin="WorldMod.esp", materializar_mod_en_virtual=True)
    # Solicitamos un plugin adicional que NO existe en el overlay virtual (solo en el pedido/expected).
    manifest = _manifest_xedit(
        entorno,
        plugins=["Skyrim.esm", "WorldMod.esp", "MissingWorld.esp"],
        expected_plugins=["Skyrim.esm", "WorldMod.esp", "MissingWorld.esp"],
    )
    resultado = await execute_worker_manifest(
        manifest,
        grandchild_probe=lambda _p, sha, _t: _return_sha(sha),
    )

    assert resultado.success is False
    assert "MissingWorld.esp" in resultado.message
    assert resultado.tool_result.get("missing_plugins") == ["MissingWorld.esp"]


async def test_worker_xedit_grass_falla_cerrado_si_script_adulterado(tmp_path: pathlib.Path) -> None:
    entorno = _crear_entorno_mo2(tmp_path)
    script_en_disco = entorno["xedit_exe"].parent / "Edit Scripts" / SCRIPT_WORLDSPACES
    script_en_disco.write_text("// script adulterado", encoding="utf-8")

    manifest = _manifest_xedit(entorno)
    resultado = await execute_worker_manifest(
        manifest,
        grandchild_probe=lambda _p, sha, _t: _return_sha(sha),
    )

    assert resultado.success is False
    assert "integridad" in resultado.message.lower() or "sha-256" in resultado.message.lower()


async def test_worker_xedit_grass_falla_cerrado_en_exit_cero_sin_log(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entorno = _crear_entorno_mo2(tmp_path)
    manifest = _manifest_xedit(entorno)

    async def _fake_sin_log(
        args: list[str], *, timeout: int, cwd: str, on_process_started: Callable[[int], None], **opciones: object
    ) -> tuple[bytes, bytes, int]:
        assert callable(on_process_started)
        assert opciones["require_job"] is True
        assert opciones["herramienta"] == "xEdit"
        assert opciones["max_output_bytes"] == 16 * 1024 * 1024
        del args, timeout, cwd
        return b"", b"", 0

    monkeypatch.setattr("sky_claw.local.mo2.vfs_worker._capturar_en_el_job_del_worker", _fake_sin_log)

    resultado = await execute_worker_manifest(
        manifest,
        grandchild_probe=lambda _p, sha, _t: _return_sha(sha),
    )

    assert resultado.success is False
    assert resultado.tool_result.get("log_present") is False
    assert "log" in resultado.message.lower()


async def test_worker_xedit_grass_falla_cerrado_en_exit_cero_con_excepcion_pascal_en_log(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entorno = _crear_entorno_mo2(tmp_path)
    manifest = _manifest_xedit(entorno)

    async def _fake_error_pascal(
        args: list[str], *, timeout: int, cwd: str, on_process_started: Callable[[int], None], **opciones: object
    ) -> tuple[bytes, bytes, int]:
        assert callable(on_process_started)
        assert opciones["require_job"] is True
        assert opciones["herramienta"] == "xEdit"
        assert opciones["max_output_bytes"] == 16 * 1024 * 1024
        del timeout, cwd, on_process_started
        log_path = pathlib.Path(next(a[3:] for a in args if a.startswith("-R:")))
        log_path.write_text(
            "[00:01] Background Loader: finished\n"
            "[00:02] Exception in unit list_grass_worldspaces line 42: Access violation at address 0000\n",
            encoding="utf-8",
        )
        return b"", b"", 0

    monkeypatch.setattr("sky_claw.local.mo2.vfs_worker._capturar_en_el_job_del_worker", _fake_error_pascal)

    resultado = await execute_worker_manifest(
        manifest,
        grandchild_probe=lambda _p, sha, _t: _return_sha(sha),
    )

    assert resultado.success is False
    assert "exception" in resultado.message.lower() or "error" in resultado.message.lower()


# ---------------------------------------------------------------------------
# 3. Adaptador BrokeredXEditGrassRunner
# ---------------------------------------------------------------------------


def test_brokered_runner_rechaza_perfil_original_igual_al_clon(tmp_path: pathlib.Path) -> None:
    entorno = _crear_entorno_mo2(tmp_path)
    with pytest.raises(ValueError, match="clon"):
        BrokeredXEditGrassRunner(
            broker=AsyncMock(),
            instance_id="mo2-test",
            data_root=entorno["mo2_root"],
            mods_dir=entorno["mods_dir"],
            install_root=entorno["mo2_root"],
            profile="Default",
            source_profile="Default",
            game_data_dir=entorno["physical_data"],
            xedit_exe=entorno["xedit_exe"],
        )


async def test_brokered_runner_falla_cerrado_con_atestacion_invalida_o_perfil_incorrecto(
    tmp_path: pathlib.Path,
) -> None:
    entorno = _crear_entorno_mo2(tmp_path)
    broker = AsyncMock()
    broker.wait_until_ready = AsyncMock(return_value=None)

    def _submit_perfil_equivocado(job: VfsJob, *, challenge: Any, **kwargs: Any) -> VfsJobResult:
        del kwargs
        return VfsJobResult(
            protocol_version=VFS_PROTOCOL_VERSION,
            job_id=job.job_id,
            success=True,
            message="",
            exit_code=0,
            stdout="WSGRASS|0000003C|Tamriel|Skyrim.esm\nSUMMARY|grass_worldspaces=1|land_scanned=1|ltex_grass=1\n",
            stderr="",
            outputs=(),
            rollback_state="not_required",
            attestation={
                "profile": "Default",  # ¡Perfil incorrecto! Debía ser SkyClaw-GrassCache
                "profile_fingerprint": challenge.profile_fingerprint,
                "relative_path": challenge.relative_path.as_posix(),
                "visible_sha256": challenge.sha256,
                "grandchild_sha256": challenge.sha256,
            },
            tool_result={"log_present": True, "errors": []},
        )

    broker.submit = AsyncMock(side_effect=_submit_perfil_equivocado)
    runner = BrokeredXEditGrassRunner(
        broker=broker,
        instance_id="mo2-test",
        data_root=entorno["mo2_root"],
        mods_dir=entorno["mods_dir"],
        install_root=entorno["mo2_root"],
        profile="SkyClaw-GrassCache",
        source_profile="Default",
        game_data_dir=entorno["physical_data"],
        xedit_exe=entorno["xedit_exe"],
    )

    assert runner.data_visibility_domain == "virtual_usvfs"
    with pytest.raises(RuntimeError, match="perfil"):
        await runner.run_script(SCRIPT_WORLDSPACES, ["Skyrim.esm", "WorldMod.esp"])


async def test_brokered_runner_traduce_timeout_a_xedit_timeout(tmp_path: pathlib.Path) -> None:
    entorno = _crear_entorno_mo2(tmp_path)
    broker = AsyncMock()
    broker.wait_until_ready = AsyncMock(return_value=None)
    broker.submit = AsyncMock(side_effect=VfsJobTimeoutError("timeout del broker"))

    runner = BrokeredXEditGrassRunner(
        broker=broker,
        instance_id="mo2-test",
        data_root=entorno["mo2_root"],
        mods_dir=entorno["mods_dir"],
        install_root=entorno["mo2_root"],
        profile="SkyClaw-GrassCache",
        source_profile="Default",
        game_data_dir=entorno["physical_data"],
        xedit_exe=entorno["xedit_exe"],
    )

    with pytest.raises(XEditTimeoutError):
        await runner.run_script(SCRIPT_WORLDSPACES, ["Skyrim.esm"], timeout=30)


# ---------------------------------------------------------------------------
# 4. GrassCacheService.analyze_prerequisites — ciclo de vida, locks, teardown
# ---------------------------------------------------------------------------


def _lock_fake() -> MagicMock:
    tx = MagicMock()
    tx.__aenter__ = AsyncMock(return_value=tx)
    tx.__aexit__ = AsyncMock(return_value=False)
    tx.assert_owned = AsyncMock(return_value=None)
    return tx


async def test_analyze_prerequisites_sin_broker_falla_cerrado(tmp_path: pathlib.Path) -> None:
    entorno = _crear_entorno_mo2(tmp_path)
    pm = AsyncMock()
    pm.install_root = entorno["mo2_root"]
    pm.data_root = entorno["mo2_root"]
    pm.mods_dir = entorno["mods_dir"]
    pm.source_profile = "Default"
    pm.clone_profile = "SkyClaw-GrassCache"
    pm.teardown.return_value = []

    xedit_runner = XEditRunner(entorno["xedit_exe"], entorno["game_dir"])
    service = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        profile_manager=pm,
        mo2=AsyncMock(),
        game_path=entorno["game_dir"],
        overwrite_grass_dir=entorno["mo2_root"] / "overwrite" / "Grass",
        xedit_runner_provider=lambda: xedit_runner,
        vfs_broker=None,
        preflight_runner=lambda _ctx: ResultadoPreflightGrass(),
        lock_factory=lambda **kw: _lock_fake(),
    )

    resultado = await service.analyze_prerequisites(["Skyrim.esm", "WorldMod.esp"])

    assert resultado["success"] is False
    assert "broker" in resultado["message"].lower()
    pm.create_clone_profile.assert_not_awaited()


async def test_analyze_prerequisites_clona_ejecuta_en_broker_y_hace_teardown_en_exito_y_cancelacion(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entorno = _crear_entorno_mo2(tmp_path)
    # Quitamos el clon preexistente para que create_clone_profile sea el dueño real.
    import shutil

    shutil.rmtree(entorno["profile_clone"])
    orig_modlist_sha = hashlib.sha256((entorno["profile_orig"] / "modlist.txt").read_bytes()).hexdigest()

    pm = AsyncMock()
    pm.install_root = entorno["mo2_root"]
    pm.data_root = entorno["mo2_root"]
    pm.mods_dir = entorno["mods_dir"]
    pm.source_profile = "Default"
    pm.clone_profile = "SkyClaw-GrassCache"
    pm.teardown = AsyncMock(return_value=[])

    async def _crear_clon() -> pathlib.Path:
        shutil.copytree(entorno["profile_orig"], entorno["profile_clone"])
        return entorno["profile_clone"]

    pm.create_clone_profile = AsyncMock(side_effect=_crear_clon)
    pm.disable_conflicting_mods = AsyncMock()

    mo2 = AsyncMock()
    mo2.preparar_modlist_brokered = AsyncMock()

    broker = AsyncMock()
    broker.wait_until_ready = AsyncMock(return_value=None)
    jobs_recibidos: list[tuple[VfsJob, bool]] = []

    async def _submit_ok(job: VfsJob, *, challenge: Any, refresh_profile: bool = False, **kwargs: Any) -> VfsJobResult:
        del kwargs
        jobs_recibidos.append((job, refresh_profile))
        script = job.payload["script_name"]
        stdout = (
            "WSGRASS|01000D62|ModWorld|WorldMod.esp\n"
            "SUMMARY|grass_worldspaces=1|land_scanned=10|ltex_grass=2|no_grass_worldspaces=0\n"
            if script == SCRIPT_WORLDSPACES
            else "SUMMARY|total_gras=5|zero_bounds=0\n"
        )
        return VfsJobResult(
            protocol_version=VFS_PROTOCOL_VERSION,
            job_id=job.job_id,
            success=True,
            message="",
            exit_code=0,
            stdout=stdout,
            stderr="",
            outputs=(),
            rollback_state="not_required",
            attestation={
                "profile": job.profile,
                "profile_fingerprint": challenge.profile_fingerprint,
                "relative_path": challenge.relative_path.as_posix(),
                "visible_sha256": challenge.sha256,
                "grandchild_sha256": challenge.sha256,
            },
            tool_result={"log_present": True, "errors": [], "missing_plugins": []},
        )

    broker.submit = AsyncMock(side_effect=_submit_ok)
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: tmp_path / "estado_grass"))

    xedit_runner = XEditRunner(entorno["xedit_exe"], entorno["game_dir"])
    service = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        profile_manager=pm,
        mo2=mo2,
        game_path=entorno["game_dir"],
        overwrite_grass_dir=entorno["mo2_root"] / "overwrite" / "Grass",
        xedit_runner_provider=lambda: xedit_runner,
        vfs_broker=broker,
        preflight_runner=lambda _ctx: ResultadoPreflightGrass(),
        lock_factory=lambda **kw: _lock_fake(),
    )

    resultado = await service.analyze_prerequisites(["Skyrim.esm", "WorldMod.esp"], conflicting_mods=["ENB Helper"])

    assert resultado["success"] is True
    assert resultado["editor_ids"] == ["ModWorld"]
    assert resultado["ready"] is True
    assert len(jobs_recibidos) == 2
    assert all(j.profile == "SkyClaw-GrassCache" and refresh for j, refresh in jobs_recibidos)
    pm.disable_conflicting_mods.assert_awaited_once_with(["ENB Helper"])
    mo2.preparar_modlist_brokered.assert_awaited_once_with("SkyClaw-GrassCache")
    pm.teardown.assert_awaited_once()
    # Perfil original intacto byte a byte.
    assert hashlib.sha256((entorno["profile_orig"] / "modlist.txt").read_bytes()).hexdigest() == orig_modlist_sha

    # Ahora probar cancelación (CancelledError) en mitad del broker → teardown debe correr igual.
    pm.teardown.reset_mock()
    shutil.rmtree(entorno["profile_clone"], ignore_errors=True)
    broker.submit = AsyncMock(side_effect=asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        await service.analyze_prerequisites(["Skyrim.esm", "WorldMod.esp"])

    pm.teardown.assert_awaited_once()


async def test_analyze_prerequisites_cancelacion_durante_copia_drena_hilo_y_limpia_bajo_locks(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2: cancelar mientras `_clone_sync` copia en hilo espera fin de copia, limpia y recién suelta locks."""
    from sky_claw.app.security.path_validator import PathValidator
    from sky_claw.local.mo2.grass_profile import GrassProfileManager
    from sky_claw.local.mo2.vfs import MO2Controller

    entorno = _crear_entorno_mo2(tmp_path)
    shutil.rmtree(entorno["profile_clone"])
    orig_modlist_sha = hashlib.sha256((entorno["profile_orig"] / "modlist.txt").read_bytes()).hexdigest()

    validator = PathValidator(roots=[entorno["mo2_root"], entorno["game_dir"], entorno["xedit_exe"].parent])
    mo2 = MO2Controller(entorno["mo2_root"], validator)
    pm = GrassProfileManager(
        install_root=entorno["mo2_root"],
        data_root=entorno["mo2_root"],
        mods_dir=entorno["mods_dir"],
        path_validator=validator,
        source_profile="Default",
        controller=mo2,
    )

    eventos: list[str] = []
    copia_en_curso = threading.Event()
    liberar_copia = threading.Event()
    clone_sync_original = pm._clone_sync

    def _clone_sync_con_barrera(source: pathlib.Path, dest: pathlib.Path) -> pathlib.Path:
        eventos.append("copy_started")
        copia_en_curso.set()
        assert liberar_copia.wait(timeout=5.0), "barrera de copia nunca liberada"
        resultado = clone_sync_original(source, dest)
        eventos.append("copy_finished")
        return resultado

    monkeypatch.setattr(pm, "_clone_sync", _clone_sync_con_barrera)

    teardown_original = pm.teardown

    async def _teardown_rastreado(*, incluir_config_mod: bool = True) -> list[pathlib.Path]:
        res = await teardown_original(incluir_config_mod=incluir_config_mod)
        eventos.append("teardown_done")
        return res

    monkeypatch.setattr(pm, "teardown", _teardown_rastreado)

    class _LockRastreado:
        async def __aenter__(self) -> _LockRastreado:
            eventos.append("lock_acquired")
            return self

        async def __aexit__(self, *_exc: object) -> bool:
            eventos.append("lock_released")
            return False

        async def assert_owned(self, *, verify_db: bool = False) -> None:
            del verify_db

    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: tmp_path / "estado_grass"))
    xedit_runner = XEditRunner(entorno["xedit_exe"], entorno["game_dir"])
    service = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        profile_manager=pm,
        mo2=mo2,
        game_path=entorno["game_dir"],
        overwrite_grass_dir=entorno["mo2_root"] / "overwrite" / "Grass",
        xedit_runner_provider=lambda: xedit_runner,
        vfs_broker=AsyncMock(),
        preflight_runner=lambda _ctx: ResultadoPreflightGrass(),
        lock_factory=lambda **_kw: _LockRastreado(),
    )

    tarea = asyncio.create_task(service.analyze_prerequisites(["Skyrim.esm", "WorldMod.esp"]))
    assert await asyncio.to_thread(copia_en_curso.wait, 5.0), "el hilo de copia no arrancó a tiempo"

    eventos.append("cancel_sent")
    tarea.cancel()
    # Damos un turno al loop para que la cancelación llegue al await mientras el hilo sigue bloqueado.
    await asyncio.sleep(0.05)
    assert "lock_released" not in eventos, "no puede liberar locks mientras el hilo de copia sigue vivo"

    liberar_copia.set()
    with pytest.raises(asyncio.CancelledError):
        await tarea

    assert eventos.index("copy_finished") < eventos.index("teardown_done")
    assert eventos.index("teardown_done") < eventos.index("lock_released")
    assert not entorno["profile_clone"].exists(), "el clon debe quedar eliminado tras la cancelación"
    assert hashlib.sha256((entorno["profile_orig"] / "modlist.txt").read_bytes()).hexdigest() == orig_modlist_sha


async def test_analyze_prerequisites_fallo_parcial_en_copia_limpia_clon_y_preserva_preexistente(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2: un fallo a mitad de copytree limpia el destino parcial propio, pero nunca borra un clon preexistente."""
    from sky_claw.app.security.path_validator import PathValidator
    from sky_claw.local.mo2.grass_profile import GrassProfileManager
    from sky_claw.local.mo2.vfs import MO2Controller

    entorno = _crear_entorno_mo2(tmp_path)
    shutil.rmtree(entorno["profile_clone"])

    validator = PathValidator(roots=[entorno["mo2_root"], entorno["game_dir"], entorno["xedit_exe"].parent])
    mo2 = MO2Controller(entorno["mo2_root"], validator)
    pm = GrassProfileManager(
        install_root=entorno["mo2_root"],
        data_root=entorno["mo2_root"],
        mods_dir=entorno["mods_dir"],
        path_validator=validator,
        source_profile="Default",
        controller=mo2,
    )

    def _clone_sync_parcial(_source: pathlib.Path, dest: pathlib.Path) -> pathlib.Path:
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "parcial.txt").write_text("incompleto", encoding="utf-8")
        raise OSError("fallo simulado a mitad de copytree")

    monkeypatch.setattr(pm, "_clone_sync", _clone_sync_parcial)
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: tmp_path / "estado_grass"))

    xedit_runner = XEditRunner(entorno["xedit_exe"], entorno["game_dir"])
    service = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        profile_manager=pm,
        mo2=mo2,
        game_path=entorno["game_dir"],
        overwrite_grass_dir=entorno["mo2_root"] / "overwrite" / "Grass",
        xedit_runner_provider=lambda: xedit_runner,
        vfs_broker=AsyncMock(),
        preflight_runner=lambda _ctx: ResultadoPreflightGrass(),
        lock_factory=lambda **_kw: _lock_fake(),
    )

    # Subcaso A: el clon NO existía; copytree falla dejando directorio parcial → debe limpiarse.
    res_parcial = await service.analyze_prerequisites(["Skyrim.esm", "WorldMod.esp"])
    assert res_parcial["success"] is False
    assert "copytree" in res_parcial["message"]
    assert not entorno["profile_clone"].exists(), "el clon parcial creado por esta corrida debe limpiarse"

    # Subcaso B: un clon YA existía antes (propiedad ajena) → NO debe borrarse.
    monkeypatch.undo()
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: tmp_path / "estado_grass"))
    entorno["profile_clone"].mkdir(parents=True, exist_ok=True)
    centinela = entorno["profile_clone"] / "ajeno.txt"
    centinela.write_text("no-borrar", encoding="utf-8")

    res_preexistente = await service.analyze_prerequisites(["Skyrim.esm", "WorldMod.esp"])
    assert res_preexistente["success"] is False
    assert centinela.read_text(encoding="utf-8") == "no-borrar"


async def test_analyze_prerequisites_teardown_preserva_config_mod_preexistente(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fase A jamás borra `config_mod_path` preexistente al limpiar su perfil clonado."""
    from sky_claw.app.security.path_validator import PathValidator
    from sky_claw.local.mo2.grass_profile import GrassProfileManager
    from sky_claw.local.mo2.vfs import MO2Controller

    entorno = _crear_entorno_mo2(tmp_path)
    shutil.rmtree(entorno["profile_clone"])
    validator = PathValidator(roots=[entorno["mo2_root"], entorno["game_dir"], entorno["xedit_exe"].parent])
    mo2 = MO2Controller(entorno["mo2_root"], validator)
    pm = GrassProfileManager(
        install_root=entorno["mo2_root"],
        data_root=entorno["mo2_root"],
        mods_dir=entorno["mods_dir"],
        path_validator=validator,
        source_profile="Default",
        controller=mo2,
    )
    pm.config_mod_path.mkdir(parents=True, exist_ok=True)
    marcador = pm.config_mod_path / "preservar.ini"
    marcador.write_text("intacto=1", encoding="utf-8")

    broker = AsyncMock()
    broker.wait_until_ready = AsyncMock(return_value=None)
    broker.submit = AsyncMock(side_effect=RuntimeError("fallo simulado en broker"))
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: tmp_path / "estado_grass"))

    xedit_runner = XEditRunner(entorno["xedit_exe"], entorno["game_dir"])
    service = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        profile_manager=pm,
        mo2=mo2,
        game_path=entorno["game_dir"],
        overwrite_grass_dir=entorno["mo2_root"] / "overwrite" / "Grass",
        xedit_runner_provider=lambda: xedit_runner,
        vfs_broker=broker,
        preflight_runner=lambda _ctx: ResultadoPreflightGrass(),
        lock_factory=lambda **_kw: _lock_fake(),
    )

    res = await service.analyze_prerequisites(["Skyrim.esm", "WorldMod.esp"])
    assert res["success"] is False
    assert not entorno["profile_clone"].exists(), "el perfil clonado debe limpiarse"
    assert marcador.read_text(encoding="utf-8") == "intacto=1", "config_mod_path preexistente debe conservarse"


async def test_analyze_prerequisites_omite_teardown_si_timeout_tiene_terminalidad_desconocida(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ante timeout del broker con terminalidad no confirmada, Fase A veta el teardown del clon."""
    from sky_claw.app.db.rollback_veto import mark_unknown_terminality
    from sky_claw.app.security.path_validator import PathValidator
    from sky_claw.local.mo2.grass_profile import GrassProfileManager
    from sky_claw.local.mo2.vfs import MO2Controller

    entorno = _crear_entorno_mo2(tmp_path)
    shutil.rmtree(entorno["profile_clone"])
    validator = PathValidator(roots=[entorno["mo2_root"], entorno["game_dir"], entorno["xedit_exe"].parent])
    mo2 = MO2Controller(entorno["mo2_root"], validator)
    pm = GrassProfileManager(
        install_root=entorno["mo2_root"],
        data_root=entorno["mo2_root"],
        mods_dir=entorno["mods_dir"],
        path_validator=validator,
        source_profile="Default",
        controller=mo2,
    )

    timeout_sin_confirmar = VfsJobTimeoutError("timeout con worker sin confirmar")
    mark_unknown_terminality(timeout_sin_confirmar)
    broker = AsyncMock()
    broker.wait_until_ready = AsyncMock(return_value=None)
    broker.submit = AsyncMock(side_effect=timeout_sin_confirmar)
    monkeypatch.setattr(GrassCacheService, "_raiz_de_estado", staticmethod(lambda: tmp_path / "estado_grass"))

    xedit_runner = XEditRunner(entorno["xedit_exe"], entorno["game_dir"])
    service = GrassCacheService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        profile_manager=pm,
        mo2=mo2,
        game_path=entorno["game_dir"],
        overwrite_grass_dir=entorno["mo2_root"] / "overwrite" / "Grass",
        xedit_runner_provider=lambda: xedit_runner,
        vfs_broker=broker,
        preflight_runner=lambda _ctx: ResultadoPreflightGrass(),
        lock_factory=lambda **_kw: _lock_fake(),
    )

    res = await service.analyze_prerequisites(["Skyrim.esm", "WorldMod.esp"])
    assert res["success"] is False
    assert entorno["profile_clone"].exists(), "el clon debe conservarse mientras el worker pueda seguir vivo"
    assert any("OMITIDO" in item for item in res.get("teardown_failures", []))


async def test_brokered_runner_rechaza_staging_si_edit_scripts_es_enlace(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`ensure_scripts_staged` falla cerrado si `Edit Scripts` es symlink/junction."""
    from sky_claw.local.xedit.runner import XEditValidationError

    entorno = _crear_entorno_mo2(tmp_path)
    edit_scripts = entorno["xedit_exe"].parent / "Edit Scripts"

    def _fake_link_kind(path: pathlib.Path) -> str | None:
        if path == edit_scripts:
            return "junction"
        return None

    monkeypatch.setattr("sky_claw.local.mo2.brokered_xedit_grass.link_kind_or_raise_with_retry", _fake_link_kind)
    runner = BrokeredXEditGrassRunner(
        broker=AsyncMock(),
        instance_id="mo2-test",
        data_root=entorno["mo2_root"],
        mods_dir=entorno["mods_dir"],
        install_root=entorno["mo2_root"],
        profile="SkyClaw-GrassCache",
        source_profile="Default",
        game_data_dir=entorno["physical_data"],
        xedit_exe=entorno["xedit_exe"],
    )

    with pytest.raises(XEditValidationError, match="enlace"):
        await runner.ensure_scripts_staged([SCRIPT_WORLDSPACES])


async def test_worker_xedit_grass_preserva_missing_plugins_del_handler_en_merge(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El merge de `execute_worker_manifest` no debe pisar `missing_plugins` reportado por el handler."""
    entorno = _crear_entorno_mo2(tmp_path, mod_plugin="WorldMod.esp", materializar_mod_en_virtual=True)
    # expected_plugins pasa el gate genérico (solo Skyrim.esm), pero plugins pide WorldMod.esp que borramos tras gate.
    manifest = _manifest_xedit(
        entorno,
        plugins=["Skyrim.esm", "WorldMod.esp"],
        expected_plugins=["Skyrim.esm"],
    )
    # Simulamos que WorldMod.esp desaparece antes del handler pero después del gate genérico.
    original_expected_vis = __import__(
        "sky_claw.local.mo2.vfs_worker", fromlist=["_expected_plugins_visibility"]
    )._expected_plugins_visibility

    def _vis_con_desaparicion(m: VfsWorkerManifest) -> tuple[tuple[str, ...], tuple[str, ...]]:
        res = original_expected_vis(m)
        (entorno["virtual_data"] / "WorldMod.esp").unlink(missing_ok=True)
        return res

    monkeypatch.setattr("sky_claw.local.mo2.vfs_worker._expected_plugins_visibility", _vis_con_desaparicion)

    resultado = await execute_worker_manifest(
        manifest,
        grandchild_probe=lambda _p, sha, _t: _return_sha(sha),
    )

    assert resultado.success is False
    assert resultado.tool_result.get("missing_plugins") == ["WorldMod.esp"]


# ---------------------------------------------------------------------------
# 5. Paridad de superficies hermanas y anclas AST / mypy
# ---------------------------------------------------------------------------


async def test_superficie_hermana_agente_rechaza_xedit_standalone_para_scripts_grass(tmp_path: pathlib.Path) -> None:
    entorno = _crear_entorno_mo2(tmp_path)
    standalone_runner = XEditRunner(entorno["xedit_exe"], entorno["game_dir"])

    for script in (SCRIPT_WORLDSPACES, SCRIPT_ZERO_BOUNDS):
        respuesta = json.loads(await run_xedit_script(standalone_runner, script, ["Skyrim.esm"]))
        assert respuesta["success"] is False
        assert "broker" in respuesta["message"].lower() or "usvfs" in respuesta["message"].lower()


def test_ancla_mypy_estricto_cubre_brokered_xedit_grass() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    modulos_estrictos: set[str] = set()
    for override in pyproject["tool"]["mypy"]["overrides"]:
        if override.get("ignore_errors") is False:
            modulos_estrictos.update(override.get("module", []))
    assert "sky_claw.local.mo2.brokered_xedit_grass" in modulos_estrictos


def test_ancla_ast_analyze_prerequisites_usa_brokered_xedit_grass() -> None:
    ruta = REPO_ROOT / "sky_claw" / "local" / "tools" / "grass_cache_service.py"
    arbol = ast.parse(ruta.read_text(encoding="utf-8"))
    clase = next(n for n in arbol.body if isinstance(n, ast.ClassDef) and n.name == "GrassCacheService")
    metodo = next(n for n in clase.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "analyze_prerequisites")
    llamadas = {
        n.func.id if isinstance(n.func, ast.Name) else n.func.attr
        for n in ast.walk(metodo)
        if isinstance(n, ast.Call) and isinstance(n.func, (ast.Name, ast.Attribute))
    }
    assert "BrokeredXEditGrassRunner" in llamadas
    assert "create_clone_profile" in llamadas
    assert "_teardown_best_effort" in llamadas
