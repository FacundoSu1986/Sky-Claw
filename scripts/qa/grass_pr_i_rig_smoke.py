"""Guion reproducible de validación en rig real Windows/MO2/USVFS para PR-I (Fase A bajo VFS Broker).

Demuestra los 8 criterios del contrato de PR-I sin mutar el juego original ni el perfil original:
1. Existencia del clon aislado creado por ``GrassProfileManager``.
2. Existencia de un plugin proveedor de worldspace exclusivamente en un mod habilitado (ausente en Data físico).
3. Ejecución de xEdit Fase A mediante ``VfsExecutionBroker`` (``tool_id="xedit_grass"``).
4. Visibilidad del archivo aportado por el overlay y atestación del perfil clonado (canary + nieto).
5. Correspondencia entre el resultado de Fase A (``editor_ids`` / ``alcance_w``) y el overlay esperado.
6. Ausencia de modificaciones en ``<game>/Data`` (hashes SHA-256 antes/después idénticos).
7. Ausencia de modificaciones en ``<mo2>/profiles/<perfil_origen>`` (hashes SHA-256 antes/después idénticos).
8. Limpieza de procesos, clon y recursos al terminar (``teardown()`` verificado).

Uso recomendado (desde PowerShell fuera de un Job sin breakaway, con MO2 abierto y bridge conectado):
    $env:SKYCLAW_ISOLATED = "1"
    .venv\\Scripts\\python.exe scripts/qa/grass_pr_i_rig_smoke.py ^
        --mo2-root "G:\\SkyClaw_R0_Rig_G\\MO2" ^
        --game-path "G:\\SkyClaw_R0_Rig_G\\skyrim" ^
        --xedit-exe "G:\\Tools\\SSEEdit\\SSEEdit.exe" ^
        --profile "NGIO_Descartable" ^
        --overlay-plugin "ModSoloOverlay.esp" ^
        --expected-worldspace "ModSoloOverlayWorld" ^
        --evidence-dir "G:\\Tests_Agentes\\pr-i-rig-smoke"
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import pathlib
import sys
from typing import Any

from sky_claw.app.security.path_validator import PathValidator
from sky_claw.config import Config
from sky_claw.local.mo2.brokered_xedit_grass import BrokeredXEditGrassRunner
from sky_claw.local.mo2.grass_profile import GrassProfileManager
from sky_claw.local.mo2.vfs import MO2Controller
from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker, vfs_instance_id
from sky_claw.local.xedit.grass_analyzer import GrassAnalyzer


def _snapshot_tree_sha256(root: pathlib.Path) -> dict[str, str]:
    """Calcula un mapa determinístico ruta_relativa → SHA-256 de todos los archivos regulares."""
    resultado: dict[str, str] = {}
    for archivo in sorted(root.rglob("*")):
        if archivo.is_file() and not archivo.is_symlink():
            rel = archivo.relative_to(root).as_posix()
            resultado[rel] = hashlib.sha256(archivo.read_bytes()).hexdigest()
    return resultado


def _resolver_vfs_state_dir(instance_id: str, vfs_state_dir: pathlib.Path | None) -> pathlib.Path:
    """Resuelve el directorio de estado del VFS broker.

    Si ``vfs_state_dir`` se provee explícitamente por CLI, lo normaliza y devuelve tal cual.
    Si se omite, devuelve el directorio canónico del bridge instalado por
    ``--mode install-vfs-bridge`` (``Config.DEFAULT_CONFIG_DIR / "vfs_bridge" / instance_id``),
    idéntico a ``sky_claw/__main__.py`` y ``sky_claw/app_context.py``.
    """
    if vfs_state_dir is not None:
        return vfs_state_dir.resolve()
    return (Config.DEFAULT_CONFIG_DIR / "vfs_bridge" / instance_id).resolve()


async def _ejecutar_smoke(args: argparse.Namespace) -> dict[str, Any]:
    if os.environ.get("SKYCLAW_ISOLATED") != "1":
        raise RuntimeError("Este guion exige SKYCLAW_ISOLATED=1 para no tocar estado de producción.")

    mo2_root = pathlib.Path(args.mo2_root).resolve()
    game_path = pathlib.Path(args.game_path).resolve()
    xedit_exe = pathlib.Path(args.xedit_exe).resolve()
    evidence_dir = pathlib.Path(args.evidence_dir).resolve()
    evidence_dir.mkdir(parents=True, exist_ok=True)

    physical_data = game_path / "Data"
    source_profile_dir = mo2_root / "profiles" / args.profile
    if not source_profile_dir.is_dir():
        raise RuntimeError(f"Perfil origen inexistente: {source_profile_dir}")
    if (physical_data / args.overlay_plugin).exists():
        raise RuntimeError(
            f"Precondición incumplida: {args.overlay_plugin} ya existe en Data físico ({physical_data}). "
            "Debe existir exclusivamente en un mod habilitado."
        )

    snap_profile_antes = _snapshot_tree_sha256(source_profile_dir)
    snap_data_antes = _snapshot_tree_sha256(physical_data)

    validator = PathValidator(roots=[mo2_root, game_path, xedit_exe.parent, evidence_dir])
    mo2 = MO2Controller(mo2_root, validator)
    pm = GrassProfileManager(
        install_root=mo2_root,
        data_root=mo2_root,
        mods_dir=mo2_root / "mods",
        path_validator=validator,
        source_profile=args.profile,
        controller=mo2,
    )

    instance_id = vfs_instance_id(mo2_root)
    vfs_state_dir = _resolver_vfs_state_dir(instance_id, getattr(args, "vfs_state_dir", None))
    broker = VfsExecutionBroker(
        instance_id=instance_id,
        state_dir=vfs_state_dir,
        mo2_root=mo2_root,
    )

    clone_dir_expected = mo2_root / "profiles" / pm.clone_profile
    clon_preexistente = clone_dir_expected.exists()
    clone_iniciado = False
    clone_creado = False
    error_ejecucion: str | None = None
    evidencia: dict[str, Any] = {
        "instance_id": instance_id,
        "vfs_state_dir": str(vfs_state_dir),
        "source_profile": args.profile,
        "clone_profile": pm.clone_profile,
        "overlay_plugin": args.overlay_plugin,
        "expected_worldspace": args.expected_worldspace,
    }

    await broker.start()
    try:
        clone_iniciado = True
        clone_dir = await pm.create_clone_profile()
        clone_creado = True
        evidencia["clone_exists_during_run"] = clone_dir.is_dir()
        await mo2.preparar_modlist_brokered(pm.clone_profile)

        runner = BrokeredXEditGrassRunner(
            broker=broker,
            instance_id=instance_id,
            data_root=pm.data_root,
            mods_dir=pm.mods_dir,
            install_root=pm.install_root,
            profile=pm.clone_profile,
            source_profile=pm.source_profile,
            game_data_dir=physical_data,
            xedit_exe=xedit_exe,
            timeout=int(args.timeout),
            refresh_profile=True,
            path_validator=validator,
        )
        analyzer = GrassAnalyzer()
        plugins = ["Skyrim.esm", args.overlay_plugin]
        ws_report = await analyzer.list_grass_worldspaces(plugins, runner, timeout=int(args.timeout))
        vfs_result = runner.last_vfs_result
        zb_report = await analyzer.detect_zero_bound_grass(plugins, runner, timeout=int(args.timeout))

        evidencia["worldspaces"] = ws_report.to_dict()
        evidencia["zero_bounds"] = zb_report.to_dict()
        evidencia["expected_worldspace_detected"] = args.expected_worldspace in ws_report.editor_ids
        evidencia["attestation"] = vfs_result.attestation if vfs_result is not None else None
    except Exception as exc:
        error_ejecucion = str(exc)
        evidencia["error"] = error_ejecucion
    finally:
        debe_limpiar = clone_creado or (clone_iniciado and not clon_preexistente and clone_dir_expected.exists())
        if debe_limpiar:
            teardown_failures = await pm.teardown(incluir_config_mod=False)
            evidencia["teardown_failures"] = [str(p) for p in teardown_failures]
            evidencia["clone_cleaned"] = not clone_dir_expected.exists()
        await broker.close()

    snap_profile_despues = _snapshot_tree_sha256(source_profile_dir)
    snap_data_despues = _snapshot_tree_sha256(physical_data)
    evidencia["source_profile_unchanged"] = snap_profile_antes == snap_profile_despues
    evidencia["physical_data_unchanged"] = snap_data_antes == snap_data_despues
    evidencia["pass"] = bool(
        error_ejecucion is None
        and evidencia.get("clone_exists_during_run")
        and evidencia.get("expected_worldspace_detected")
        and evidencia.get("source_profile_unchanged")
        and evidencia.get("physical_data_unchanged")
        and evidencia.get("clone_cleaned")
        and not evidencia.get("teardown_failures")
    )

    out_file = evidence_dir / "pr_i_rig_smoke_report.json"
    out_file.write_text(json.dumps(evidencia, indent=2, ensure_ascii=False), encoding="utf-8")
    return evidencia


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Smoke reproducible en rig Windows/MO2/USVFS para PR-I.")
    parser.add_argument("--mo2-root", required=True)
    parser.add_argument("--game-path", required=True)
    parser.add_argument("--xedit-exe", required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--overlay-plugin", required=True)
    parser.add_argument("--expected-worldspace", required=True)
    parser.add_argument("--evidence-dir", required=True)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument(
        "--vfs-state-dir",
        type=pathlib.Path,
        default=None,
        help=(
            "Directorio de estado del VFS broker. Cuando se omite, usa el directorio "
            "canónico del bridge (<config_dir>/vfs_bridge/<instance_id>, idéntico a "
            "sky_claw/__main__.py y sky_claw/app_context.py)."
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    evidencia = asyncio.run(_ejecutar_smoke(args))
    sys.stdout.write(json.dumps(evidencia, indent=2, ensure_ascii=False) + "\n")
    return 0 if evidencia.get("pass") else 1


if __name__ == "__main__":
    raise SystemExit(main())
