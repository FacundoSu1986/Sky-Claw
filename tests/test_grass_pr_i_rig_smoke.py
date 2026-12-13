"""Tests unitarios para ``scripts/qa/grass_pr_i_rig_smoke.py``."""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
from typing import Any

import pytest
from scripts.qa import grass_pr_i_rig_smoke

from sky_claw.__main__ import _install_vfs_bridge
from sky_claw.config import Config
from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker, vfs_instance_id


def _crear_entorno_rig_minimo(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    """Crea la estructura mínima de directorios requerida por ``_ejecutar_smoke``."""
    mo2_root = tmp_path / "MO2"
    profile_dir = mo2_root / "profiles" / "NGIO_Descartable"
    profile_dir.mkdir(parents=True)
    (profile_dir / "plugins.txt").write_text("*Skyrim.esm\n", encoding="utf-8")
    (mo2_root / "mods").mkdir(parents=True)
    (mo2_root / "ModOrganizer.exe").write_bytes(b"MZ")

    game_path = tmp_path / "skyrim"
    (game_path / "Data").mkdir(parents=True)
    (game_path / "Data" / "Skyrim.esm").write_bytes(b"TES4")

    xedit_dir = tmp_path / "SSEEdit"
    xedit_dir.mkdir(parents=True)
    xedit_exe = xedit_dir / "SSEEdit.exe"
    xedit_exe.write_bytes(b"MZ")

    evidence_dir = tmp_path / "evidencia"
    return {
        "mo2_root": mo2_root,
        "game_path": game_path,
        "xedit_exe": xedit_exe,
        "evidence_dir": evidence_dir,
    }


def _instalar_dobles_smoke(
    monkeypatch: pytest.MonkeyPatch,
    mo2_root: pathlib.Path,
    captura_broker: dict[str, Any],
) -> None:
    """Inyecta dobles mínimos para ejercitar ``_ejecutar_smoke`` sin MO2 ni xEdit reales."""

    class _FakeBroker:
        def __init__(
            self,
            *,
            instance_id: str,
            state_dir: pathlib.Path,
            mo2_root: pathlib.Path | None = None,
        ) -> None:
            captura_broker["instance_id"] = instance_id
            captura_broker["state_dir"] = state_dir
            captura_broker["mo2_root"] = mo2_root

        async def start(self) -> None:
            captura_broker["started"] = True

        async def close(self) -> None:
            captura_broker["closed"] = True

    class _FakeMO2Controller:
        def __init__(self, root: pathlib.Path, validator: Any) -> None:
            self.root = root
            self.validator = validator

        async def preparar_modlist_brokered(self, profile: str) -> None:
            captura_broker["modlist_profile"] = profile

    class _FakeGrassProfileManager:
        def __init__(
            self,
            *,
            install_root: pathlib.Path,
            data_root: pathlib.Path,
            mods_dir: pathlib.Path,
            path_validator: Any,
            source_profile: str,
            controller: Any,
        ) -> None:
            self.install_root = install_root
            self.data_root = data_root
            self.mods_dir = mods_dir
            self.source_profile = source_profile
            self.clone_profile = f"{source_profile}_GrassClone"
            self._clone_dir = mo2_root / "profiles" / self.clone_profile

        async def create_clone_profile(self) -> pathlib.Path:
            self._clone_dir.mkdir(parents=True, exist_ok=True)
            return self._clone_dir

        async def teardown(self, *, incluir_config_mod: bool = False) -> list[pathlib.Path]:
            if self._clone_dir.exists():
                self._clone_dir.rmdir()
            return []

    class _FakeVfsResult:
        attestation = {"canary_ok": True, "profile": "NGIO_Descartable_GrassClone"}

    class _FakeRunner:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            self.last_vfs_result = _FakeVfsResult()

    class _FakeWorldspaceReport:
        editor_ids = ["Tamriel", "ModSoloOverlayWorld"]

        def to_dict(self) -> dict[str, Any]:
            return {"editor_ids": list(self.editor_ids)}

    class _FakeZeroBoundReport:
        def to_dict(self) -> dict[str, Any]:
            return {"zero_bound_count": 0}

    class _FakeGrassAnalyzer:
        async def list_grass_worldspaces(self, plugins: list[str], runner: Any, timeout: int) -> _FakeWorldspaceReport:
            return _FakeWorldspaceReport()

        async def detect_zero_bound_grass(self, plugins: list[str], runner: Any, timeout: int) -> _FakeZeroBoundReport:
            return _FakeZeroBoundReport()

    monkeypatch.setattr(grass_pr_i_rig_smoke, "VfsExecutionBroker", _FakeBroker)
    monkeypatch.setattr(grass_pr_i_rig_smoke, "MO2Controller", _FakeMO2Controller)
    monkeypatch.setattr(grass_pr_i_rig_smoke, "GrassProfileManager", _FakeGrassProfileManager)
    monkeypatch.setattr(grass_pr_i_rig_smoke, "BrokeredXEditGrassRunner", _FakeRunner)
    monkeypatch.setattr(grass_pr_i_rig_smoke, "GrassAnalyzer", _FakeGrassAnalyzer)


def test_resolver_vfs_state_dir_por_defecto_usa_directorio_canonico(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sin override, el helper devuelve ``Config.DEFAULT_CONFIG_DIR / 'vfs_bridge' / instance_id``."""
    config_dir = tmp_path / "rig_home" / ".sky_claw"
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_DIR", config_dir)

    resuelto = grass_pr_i_rig_smoke._resolver_vfs_state_dir("inst-abc123", None)

    assert resuelto == (config_dir / "vfs_bridge" / "inst-abc123").resolve()


def test_resolver_vfs_state_dir_con_override_explicito_resuelve_ruta(tmp_path: pathlib.Path) -> None:
    """Con override explícito, el helper resuelve y devuelve exactamente esa ruta."""
    custom = tmp_path / "estado_personalizado" / ".." / "estado_final"

    resuelto = grass_pr_i_rig_smoke._resolver_vfs_state_dir("inst-abc123", custom)

    assert resuelto == (tmp_path / "estado_final").resolve()


async def test_descriptor_por_defecto_coincide_con_el_instalador_del_bridge(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El descriptor resultante del guion coincide exactamente con ``--mode install-vfs-bridge``."""
    entorno = _crear_entorno_rig_minimo(tmp_path)
    mo2_root = entorno["mo2_root"]
    config_dir = tmp_path / "rig_home" / ".sky_claw"

    monkeypatch.setattr(Config, "DEFAULT_CONFIG_DIR", config_dir)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("SKYCLAW_ALLOW_DEV_WORKER", "1")

    installed_dir = await _install_vfs_bridge(argparse.Namespace(mo2_root=str(mo2_root)))
    bridge_config = json.loads((installed_dir / "bridge_config.json").read_text(encoding="utf-8"))
    descriptor_instalado = pathlib.Path(bridge_config["descriptor_path"]).resolve()

    instance_id = vfs_instance_id(mo2_root.resolve())
    state_dir = grass_pr_i_rig_smoke._resolver_vfs_state_dir(instance_id, None)
    descriptor_guion = (state_dir / f"{instance_id}.json").resolve()

    assert descriptor_guion == descriptor_instalado

    broker = VfsExecutionBroker(
        instance_id=instance_id,
        state_dir=state_dir,
        mo2_root=mo2_root,
    )
    broker._comparar_el_descriptor_del_bridge_instalado()
    assert broker._bridge_rechazado is None


async def test_ejecutar_smoke_por_defecto_pasa_state_dir_canonico_y_no_evidence_vfs_state(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sin ``--vfs-state-dir``, ``_ejecutar_smoke`` usa la ruta canónica y NO ``evidence_dir / 'vfs_state'``."""
    entorno = _crear_entorno_rig_minimo(tmp_path)
    config_dir = tmp_path / "rig_home" / ".sky_claw"
    captura_broker: dict[str, Any] = {}

    monkeypatch.setenv("SKYCLAW_ISOLATED", "1")
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_DIR", config_dir)
    _instalar_dobles_smoke(monkeypatch, entorno["mo2_root"], captura_broker)

    args = argparse.Namespace(
        mo2_root=str(entorno["mo2_root"]),
        game_path=str(entorno["game_path"]),
        xedit_exe=str(entorno["xedit_exe"]),
        profile="NGIO_Descartable",
        overlay_plugin="ModSoloOverlay.esp",
        expected_worldspace="ModSoloOverlayWorld",
        evidence_dir=str(entorno["evidence_dir"]),
        timeout=120,
        vfs_state_dir=None,
    )

    evidencia = await grass_pr_i_rig_smoke._ejecutar_smoke(args)

    instance_id = vfs_instance_id(entorno["mo2_root"].resolve())
    esperado = (config_dir / "vfs_bridge" / instance_id).resolve()
    prohibido = (entorno["evidence_dir"] / "vfs_state").resolve()

    assert captura_broker["state_dir"] == esperado
    assert captura_broker["state_dir"] != prohibido
    assert evidencia["pass"] is True
    assert evidencia["vfs_state_dir"] == str(esperado)

    reporte = json.loads((entorno["evidence_dir"] / "pr_i_rig_smoke_report.json").read_text(encoding="utf-8"))
    assert reporte["vfs_state_dir"] == str(esperado)
    assert reporte["instance_id"] == instance_id
    assert reporte["pass"] is True
    assert "token" not in reporte
    assert "secret" not in reporte


async def test_ejecutar_smoke_con_vfs_state_dir_explicito_pasa_esa_ruta_al_broker(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con ``--vfs-state-dir``, ``_ejecutar_smoke`` pasa exactamente esa ruta al ``VfsExecutionBroker``."""
    entorno = _crear_entorno_rig_minimo(tmp_path)
    override_dir = tmp_path / "vfs_state_override"
    captura_broker: dict[str, Any] = {}

    monkeypatch.setenv("SKYCLAW_ISOLATED", "1")
    _instalar_dobles_smoke(monkeypatch, entorno["mo2_root"], captura_broker)

    args = argparse.Namespace(
        mo2_root=str(entorno["mo2_root"]),
        game_path=str(entorno["game_path"]),
        xedit_exe=str(entorno["xedit_exe"]),
        profile="NGIO_Descartable",
        overlay_plugin="ModSoloOverlay.esp",
        expected_worldspace="ModSoloOverlayWorld",
        evidence_dir=str(entorno["evidence_dir"]),
        timeout=120,
        vfs_state_dir=override_dir,
    )

    evidencia = await grass_pr_i_rig_smoke._ejecutar_smoke(args)

    assert captura_broker["state_dir"] == override_dir.resolve()
    assert evidencia["vfs_state_dir"] == str(override_dir.resolve())
    assert evidencia["pass"] is True


def test_parseo_cli_flags_completos_del_rig_y_vfs_state_dir_opcional() -> None:
    """El parser CLI acepta todos los flags del rig con y sin ``--vfs-state-dir``."""
    parser = grass_pr_i_rig_smoke._build_parser()
    base_argv = [
        "--mo2-root",
        r"G:\SkyClaw_R0_Rig_G\MO2",
        "--game-path",
        r"G:\SkyClaw_R0_Rig_G\skyrim",
        "--xedit-exe",
        r"G:\Tools\SSEEdit\SSEEdit.exe",
        "--profile",
        "NGIO_Descartable",
        "--overlay-plugin",
        "ModSoloOverlay.esp",
        "--expected-worldspace",
        "ModSoloOverlayWorld",
        "--evidence-dir",
        r"G:\Tests_Agentes\pr-i-rig-smoke",
    ]

    args_default = parser.parse_args(base_argv)
    assert args_default.mo2_root == r"G:\SkyClaw_R0_Rig_G\MO2"
    assert args_default.game_path == r"G:\SkyClaw_R0_Rig_G\skyrim"
    assert args_default.xedit_exe == r"G:\Tools\SSEEdit\SSEEdit.exe"
    assert args_default.profile == "NGIO_Descartable"
    assert args_default.overlay_plugin == "ModSoloOverlay.esp"
    assert args_default.expected_worldspace == "ModSoloOverlayWorld"
    assert args_default.evidence_dir == r"G:\Tests_Agentes\pr-i-rig-smoke"
    assert args_default.timeout == 300
    assert args_default.vfs_state_dir is None

    args_override = parser.parse_args(
        [
            *base_argv,
            "--timeout",
            "420",
            "--vfs-state-dir",
            r"G:\SkyClaw_R0_Rig_G\home\.sky_claw\vfs_bridge\inst-1",
        ]
    )
    assert args_override.timeout == 420
    assert args_override.vfs_state_dir == pathlib.Path(r"G:\SkyClaw_R0_Rig_G\home\.sky_claw\vfs_bridge\inst-1")
