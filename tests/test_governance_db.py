"""Tests M-01 PR C: GovernanceManager con DatabaseLifecycleManager.

Verifica que:
- ``set_lifecycle()`` + happy path de update_scan_result/is_scanned_and_clean
  usan la conexión del DatabaseLifecycleManager.
- Sin lifecycle inyectado, ``is_scanned_and_clean`` falla-cerrado (False).
- ``update_scan_result`` registra la cache_db_path en ``lifecycle.managed_paths``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
import pytest_asyncio

from sky_claw.app.core.db_lifecycle import (
    DatabaseLifecycleConfig,
    DatabaseLifecycleManager,
)
from sky_claw.app.security.governance import GovernanceManager


@pytest_asyncio.fixture
async def lifecycle() -> AsyncIterator[DatabaseLifecycleManager]:
    """DatabaseLifecycleManager vacío con signal handlers desactivados (test-safe).

    El teardown (shutdown_all) corre siempre — incluso si el test falla —
    para evitar que conexiones abiertas generen locks/warnings en Windows.
    """
    mgr = DatabaseLifecycleManager(
        db_paths=[],
        config=DatabaseLifecycleConfig(enable_signal_handlers=False),
    )
    yield mgr
    await mgr.shutdown_all()


@pytest.fixture
def governance(tmp_path: Path, lifecycle: DatabaseLifecycleManager) -> Iterator[GovernanceManager]:
    """GovernanceManager con lifecycle inyectado y singleton aislado por test."""
    GovernanceManager._instance = None
    gov = GovernanceManager.get_instance(base_path=str(tmp_path))
    gov.set_lifecycle(lifecycle)
    yield gov
    GovernanceManager._instance = None


@pytest.mark.asyncio
async def test_update_then_is_scanned_returns_true(
    governance: GovernanceManager,
    lifecycle: DatabaseLifecycleManager,
    tmp_path: Path,
) -> None:
    """Happy path: update_scan_result(CLEAN) + is_scanned_and_clean -> True."""
    f = tmp_path / "sample.py"
    f.write_text("print('hi')")

    await governance.update_scan_result(str(f), results=[], status="CLEAN")
    assert await governance.is_scanned_and_clean(str(f)) is True


@pytest.mark.asyncio
async def test_is_scanned_returns_false_without_lifecycle(tmp_path: Path) -> None:
    """Fail-closed: sin lifecycle, is_scanned_and_clean retorna False sin crash."""
    GovernanceManager._instance = None
    try:
        gov = GovernanceManager.get_instance(base_path=str(tmp_path))
        # Notar: NO se llama set_lifecycle()

        f = tmp_path / "sample.py"
        f.write_text("print('hi')")
        assert await gov.is_scanned_and_clean(str(f)) is False
    finally:
        GovernanceManager._instance = None


@pytest.mark.asyncio
async def test_governance_uses_lifecycle_connection(
    governance: GovernanceManager,
    lifecycle: DatabaseLifecycleManager,
    tmp_path: Path,
) -> None:
    """update_scan_result registra la cache_db_path en lifecycle.managed_paths."""
    f = tmp_path / "sample.py"
    f.write_text("hi")

    await governance.update_scan_result(str(f), results=[], status="CLEAN")
    assert str(governance.cache_db_path) in lifecycle.managed_paths


def test_save_whitelist_propagates_persistence_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whitelist approval must not report success if persistence fails."""
    GovernanceManager._instance = None
    gov = GovernanceManager(base_path=str(tmp_path))
    gov.whitelist.add("abc123")

    def _deny_owner_restriction(_path: Path) -> None:
        raise PermissionError("acl hardening failed")

    monkeypatch.setattr(
        "sky_claw.app.security.governance.restrict_to_owner",
        _deny_owner_restriction,
    )

    with pytest.raises(PermissionError, match="acl hardening failed"):
        gov.save_whitelist()

    assert not gov.whitelist_path.with_suffix(".json.tmp").exists()
    assert not gov._hmac_sig_path.with_suffix(".hmac.tmp").exists()


def test_clave_hmac_bajo_etiqueta_low_no_se_regenera_ni_se_borra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P3 (rig 2026-12-07): una etiqueta de integridad Low no es una fuga de la clave.

    Regenerarla no arregla la etiqueta (la clave nueva hereda la misma) y sí rompe la
    cadena HMAC de la whitelist: la clave existente se conserva y el error se propaga.
    """
    from sky_claw.app.security.file_permissions import EtiquetaIntegridadInseguraError

    GovernanceManager._instance = None
    gov = GovernanceManager(base_path=str(tmp_path))
    clave = b"k" * 32
    gov._hmac_key_path.write_bytes(clave)

    def _etiqueta_low(path: Path) -> None:
        raise EtiquetaIntegridadInseguraError(path, estado="INCOMPATIBLE_LOW", detalle="simulado")

    monkeypatch.setattr("sky_claw.app.security.governance.restrict_to_owner", _etiqueta_low)

    with pytest.raises(EtiquetaIntegridadInseguraError):
        gov._get_or_create_hmac_key()

    assert gov._hmac_key_path.read_bytes() == clave
    assert not gov._hmac_key_path.with_suffix(".tmp").exists()


def test_clave_hmac_que_no_se_puede_endurecer_se_regenera(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """M-03 sigue vigente para una falla de ACL real: la clave expuesta se reemplaza."""
    GovernanceManager._instance = None
    gov = GovernanceManager(base_path=str(tmp_path))
    vieja = b"v" * 32
    gov._hmac_key_path.write_bytes(vieja)
    llamadas: list[Path] = []

    def _falla_solo_la_clave_vieja(path: Path) -> None:
        llamadas.append(path)
        if path == gov._hmac_key_path:
            raise PermissionError("DACL con ACE ajena")

    monkeypatch.setattr("sky_claw.app.security.governance.restrict_to_owner", _falla_solo_la_clave_vieja)

    nueva = gov._get_or_create_hmac_key()

    assert nueva != vieja
    assert gov._hmac_key_path.read_bytes() == nueva
    assert llamadas == [gov._hmac_key_path, gov._hmac_key_path.with_suffix(".tmp")]
