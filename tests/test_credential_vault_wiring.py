"""F1 — cableado del CredentialVault al hot-swap del LLMRouter.

Auditoría Zero-Trust 2026-07-18, hallazgo F1 (ALTO, camino vivo): el router se
construía sin `vault=`, así que `reload_provider` caía siempre en su rama
temprana (`False`) y el hot-swap Zero-Trust de credenciales quedaba inerte.
Aquí se cablea el vault sourcing el master-key desde la env var
`SKYCLAW_VAULT_MASTER_KEY`, de forma backward-compatible (sin env var, el
comportamiento actual se preserva).
"""

from __future__ import annotations

import argparse
import os
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sky_claw.app.agent.router import LLMRouter
from sky_claw.app.security.credential_vault import CredentialVault
from sky_claw.app_context import AppContext

if TYPE_CHECKING:
    import pathlib

_ENV = "SKYCLAW_VAULT_MASTER_KEY"
_MASTER = "clave-maestra-de-prueba-0123456789"
_API_KEY = "sk-deepseek-test-key-0123456789"


@pytest.fixture(autouse=True)
def _sin_icacls():
    """Neutraliza el hardening de permisos del salt (icacls en Windows).

    En el runner de Windows de CI, ``restrict_to_owner`` (icacls) falla y el
    vault se niega — por diseño — a usar un salt débil (`RuntimeError`). Estos
    tests ejercitan el *cableado* del vault, no el hardening de permisos del SO;
    lo parcheamos como ya hace ``tests/test_credential_vault_sec02.py``.
    """
    with patch("sky_claw.app.security.credential_vault.restrict_to_owner"):
        yield


def _make_args(tmp_path: pathlib.Path) -> argparse.Namespace:
    """Args mínimos: AppContext.__init__ solo consume ``db_path``."""
    return argparse.Namespace(db_path=str(tmp_path / "registry.db"))


def _ctx(tmp_path: pathlib.Path) -> AppContext:
    return AppContext(_make_args(tmp_path))


# ---------------------------------------------------------------------------
# Lectura del master-key desde la env var (boundary; no os.environ profundo)
# ---------------------------------------------------------------------------


class TestReadMasterKey:
    def test_devuelve_valor_de_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(_ENV, _MASTER)
        assert AppContext._read_vault_master_key() == _MASTER

    def test_strip_whitespace(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(_ENV, f"  {_MASTER}  ")
        assert AppContext._read_vault_master_key() == _MASTER

    def test_ausente_devuelve_vacio(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv(_ENV, raising=False)
        assert AppContext._read_vault_master_key() == ""

    def test_solo_whitespace_es_ausente(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(_ENV, "   ")
        assert AppContext._read_vault_master_key() == ""


# ---------------------------------------------------------------------------
# Construcción del vault
# ---------------------------------------------------------------------------


class TestBuildVault:
    async def test_build_e_inicializa_con_roundtrip(self, tmp_path: pathlib.Path) -> None:
        ctx = _ctx(tmp_path)
        db_path = str(tmp_path / "reg_vault.db")
        vault = await ctx._build_credential_vault(_MASTER, db_path)
        try:
            assert isinstance(vault, CredentialVault)
            await vault.set_secret("deepseek_api_key", _API_KEY)
            assert await vault.get_secret("deepseek_api_key") == _API_KEY
        finally:
            await vault.close()

    async def test_artefactos_bajo_path_aislado(self, tmp_path: pathlib.Path) -> None:
        """El DB y el salt del vault viven bajo el path dado, no en ~/.sky_claw."""
        ctx = _ctx(tmp_path)
        db_path = str(tmp_path / "reg_vault.db")
        vault = await ctx._build_credential_vault(_MASTER, db_path)
        try:
            await vault.initialize()
            assert (tmp_path / "reg_vault.db").exists()
            assert (tmp_path / "vault_salt" / "vault_salt.bin").exists()
        finally:
            await vault.close()


# ---------------------------------------------------------------------------
# Provisión (env-var-gated): construir + sembrar + registrar cleanup
# ---------------------------------------------------------------------------


class TestProvisionVault:
    async def test_con_env_var_devuelve_vault_sembrado(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(_ENV, _MASTER)
        ctx = _ctx(tmp_path)
        db_path = str(tmp_path / "reg_vault.db")
        vault = await ctx._provision_credential_vault("deepseek", _API_KEY, db_path)
        try:
            assert isinstance(vault, CredentialVault)
            assert ctx.credential_vault is vault
            # La clave del provider activo quedó sembrada → hot-swap funcional.
            assert await vault.get_secret("deepseek_api_key") == _API_KEY
        finally:
            await vault.close()

    async def test_sin_env_var_devuelve_none(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv(_ENV, raising=False)
        ctx = _ctx(tmp_path)
        db_path = str(tmp_path / "reg_vault.db")
        vault = await ctx._provision_credential_vault("deepseek", _API_KEY, db_path)
        assert vault is None
        assert ctx.credential_vault is None

    async def test_close_vault_nulea_referencia(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(_ENV, _MASTER)
        ctx = _ctx(tmp_path)
        db_path = str(tmp_path / "reg_vault.db")
        vault = await ctx._provision_credential_vault("deepseek", _API_KEY, db_path)
        assert ctx.credential_vault is vault
        await ctx._close_vault(vault)
        assert ctx.credential_vault is None

    async def test_initialize_fallido_deja_el_vault_registrado_para_cierre(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """X-2: si ``initialize()`` falla tras abrir la conexión del pool, el vault
        ya debe estar registrado en el exit stack para que el rollback de startup
        lo cierre (invariante de #338: registrar la compensación ANTES del primer
        await de adquisición). Antes del fix, el cleanup se registraba DESPUÉS de
        ``initialize`` → la conexión quedaba filtrada ante un init parcial."""
        monkeypatch.setenv(_ENV, _MASTER)
        ctx = _ctx(tmp_path)
        db_path = str(tmp_path / "reg_vault.db")
        with (
            patch.object(CredentialVault, "initialize", AsyncMock(side_effect=RuntimeError("init boom"))),
            patch.object(CredentialVault, "close", AsyncMock()) as mock_close,
        ):
            with pytest.raises(RuntimeError, match="init boom"):
                await ctx._provision_credential_vault("deepseek", _API_KEY, db_path)
            # El rollback de startup drena el exit stack: el vault DEBE estar
            # registrado para que su cierre corra pese al init fallido.
            await ctx._exit_stack.aclose()
        mock_close.assert_awaited_once()

    async def test_no_re_siembra_si_la_boveda_ya_tiene_la_clave(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Hallazgo A: la bóveda es la fuente de verdad del secreto vivo. Si ya
        tiene ``{provider}_api_key`` (p. ej. tras una rotación en caliente), la
        provisión NO debe llamar ``set_secret`` (seed-if-absent), así no pisa la
        credencial rotada — antes el ``set_secret`` incondicional (INSERT OR
        REPLACE) la clobbeaba, pudiendo re-inyectar incluso una revocada.

        Se mockea el vault para ejercitar la rama de decisión de forma
        determinista: sin depender del cifrado/salt reales cruzando instancias
        (frágil en el runner de Windows)."""
        monkeypatch.setenv(_ENV, _MASTER)
        ctx = _ctx(tmp_path)

        vault = MagicMock()
        vault.initialize = AsyncMock()
        # La bóveda ya tiene la clave (rotación en caliente previa).
        vault.get_secret = AsyncMock(return_value="sk-deepseek-ROTADA-en-caliente-9999")
        vault.set_secret = AsyncMock()
        vault.close = AsyncMock()

        with patch.object(ctx, "_construct_credential_vault", return_value=vault):
            result = await ctx._provision_credential_vault("deepseek", _API_KEY, str(tmp_path / "reg_vault.db"))

        assert result is vault
        vault.get_secret.assert_awaited_once_with("deepseek_api_key")
        # seed-if-absent: al existir ya la clave, NO se re-siembra desde Config.
        vault.set_secret.assert_not_awaited()

    async def test_siembra_si_la_boveda_no_tiene_la_clave(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Complemento seed-if-absent: si la bóveda NO tiene la clave (arranque
        limpio), se siembra la de Config exactamente una vez."""
        monkeypatch.setenv(_ENV, _MASTER)
        ctx = _ctx(tmp_path)

        vault = MagicMock()
        vault.initialize = AsyncMock()
        vault.get_secret = AsyncMock(return_value=None)  # bóveda vacía
        vault.set_secret = AsyncMock()
        vault.close = AsyncMock()

        with patch.object(ctx, "_construct_credential_vault", return_value=vault):
            await ctx._provision_credential_vault("deepseek", _API_KEY, str(tmp_path / "reg_vault.db"))

        vault.set_secret.assert_awaited_once_with("deepseek_api_key", _API_KEY)


# ---------------------------------------------------------------------------
# End-to-end: el hot-swap del router funciona con el vault cableado
# ---------------------------------------------------------------------------


class TestReloadProviderConVault:
    async def test_reload_provider_true_con_vault_sembrado(self, tmp_path: pathlib.Path) -> None:
        ctx = _ctx(tmp_path)
        db_path = str(tmp_path / "reg_vault.db")
        vault = await ctx._build_credential_vault(_MASTER, db_path)
        try:
            await vault.set_secret("deepseek_api_key", _API_KEY)
            router = LLMRouter(vault=vault)
            # El router también debe preservar el entorno después de llamar a la fábrica.
            with patch.dict(os.environ), patch("os.putenv") as escribir, patch("os.unsetenv") as borrar:
                assert await router.reload_provider("deepseek") is True
                assert not escribir.called
                assert not borrar.called
        finally:
            await vault.close()

    async def test_reload_provider_false_sin_vault(self) -> None:
        """Backward-compat: sin vault, reload_provider devuelve False sin crashear."""
        router = LLMRouter(provider=MagicMock())
        assert await router.reload_provider("deepseek") is False
