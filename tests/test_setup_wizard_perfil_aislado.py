"""P5 (rig 2026-12-07): con ``SKYCLAW_ISOLATED=1`` ninguna superficie puede guardar claves en el keyring, y lo dice.

El keyring falla A PROPÓSITO bajo el perfil aislado (``sky_claw/aislamiento.py``, AGENTS.md «Perfil aislado»): no hay un
backend de archivo que lo reemplace (lo prohíbe ``tests/test_aislamiento_perfil.py``). Las claves en texto plano del
``config.toml`` del perfil SÍ valen bajo aislamiento. Antes de este cambio:

* el asistente de primer arranque terminaba en un error genérico («No se pudo completar la configuración») y nunca
  guardaba ``first_run = false``, así que volvía a aparecer en cada arranque;
* Ajustes devolvía el mensaje crudo del backend, que sugiere instalar ``keyrings.alt`` (justo lo prohibido);
* el puente del frontend web guardaba la clave solo en memoria y respondía éxito: se perdía al reiniciar.

Las tres superficies son hermanas (mismo recurso, el keyring) y las enumera el censo de
``tests/test_aislamiento_perfil.py``; acá se prueba la conducta de cada una.
"""

from __future__ import annotations

import pathlib
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import keyring
import keyring.errors
import pytest

from sky_claw.aislamiento import ENV_PERFIL_AISLADO, mensaje_de_claves_con_perfil_aislado
from sky_claw.app.gui import setup_wizard as sw

_PLANTILLA = "r0_recertificacion_en_rig.md"


@dataclass
class _KeyringQueFalla:
    """El estado que impone el aislamiento, registrando cada intento (ninguna superficie debería intentarlo)."""

    accesos: list[tuple[str, str]] = field(default_factory=list)

    def get_password(self, _service: str, name: str) -> str | None:
        self.accesos.append(("get", name))
        raise keyring.errors.NoKeyringError("No recommended backend was available. Install keyrings.alt ...")

    def set_password(self, _service: str, name: str, _value: str) -> None:
        self.accesos.append(("set", name))
        raise keyring.errors.NoKeyringError("No recommended backend was available. Install keyrings.alt ...")

    def delete_password(self, _service: str, name: str) -> None:
        self.accesos.append(("delete", name))
        raise keyring.errors.NoKeyringError("No recommended backend was available. Install keyrings.alt ...")


@pytest.fixture
def keyring_aislado(monkeypatch: pytest.MonkeyPatch) -> _KeyringQueFalla:
    monkeypatch.setenv(ENV_PERFIL_AISLADO, "1")
    falso = _KeyringQueFalla()
    monkeypatch.setattr(keyring, "get_password", falso.get_password)
    monkeypatch.setattr(keyring, "set_password", falso.set_password)
    monkeypatch.setattr(keyring, "delete_password", falso.delete_password)
    return falso


def test_el_mensaje_remite_al_config_toml_del_perfil_y_a_la_plantilla_del_runbook() -> None:
    ruta = pathlib.Path("G:/perfil/.sky_claw/config.toml")

    mensaje = mensaje_de_claves_con_perfil_aislado("el asistente", ruta)

    assert ENV_PERFIL_AISLADO in mensaje
    assert str(ruta) in mensaje
    assert "first_run = false" in mensaje
    assert _PLANTILLA in mensaje
    assert "keyrings.alt" not in mensaje, "no puede sugerir el backend de archivo que el aislamiento prohíbe"


def test_sin_ruta_el_mensaje_igual_nombra_el_config_toml_del_perfil() -> None:
    assert "config.toml" in mensaje_de_claves_con_perfil_aislado("el frontend", None)


# ---------------------------------------------------------------------------
# El asistente de primer arranque (setup_wizard.py)
# ---------------------------------------------------------------------------


@dataclass
class _Asistente:
    wizard: sw.SetupWizardModal
    notificaciones: list[tuple[str, str | None]]
    completado: list[bool]
    store: dict[str, Any]
    overlay_borrado: list[bool]
    config_path: pathlib.Path


def _asistente(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> _Asistente:
    notificaciones: list[tuple[str, str | None]] = []
    completado: list[bool] = []
    store: dict[str, Any] = {}
    overlay_borrado: list[bool] = []

    def notify(mensaje: str, type: str | None = None, **_opciones: object) -> None:  # noqa: A002 -- firma de ui.notify
        notificaciones.append((mensaje, type))

    async def on_complete() -> None:
        completado.append(True)

    tienda = MagicMock()
    tienda.set.side_effect = store.__setitem__
    monkeypatch.setattr(sw.ui, "notify", notify)
    monkeypatch.setattr(sw.ui, "run_javascript", AsyncMock(return_value=""))
    monkeypatch.setattr(sw, "get_store", lambda: tienda)
    config_path = tmp_path / ".sky_claw" / "config.toml"
    wizard = sw.SetupWizardModal(config_path, on_complete)
    overlay = MagicMock()
    overlay.delete.side_effect = lambda: overlay_borrado.append(True)
    wizard._overlay_el = overlay
    wizard._lore_timer = MagicMock()
    return _Asistente(wizard, notificaciones, completado, store, overlay_borrado, config_path)


@pytest.mark.parametrize(
    ("provider", "api_key", "search_key"),
    [("deepseek", "sk-deepseek", ""), ("deepseek", "sk-deepseek", "search-1"), ("ollama", "", "")],
    ids=["clave_llm", "clave_llm_y_busqueda", "sin_claves"],
)
async def test_con_el_perfil_aislado_el_asistente_avisa_a_donde_van_las_claves_y_no_toca_nada(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    keyring_aislado: _KeyringQueFalla,
    provider: str,
    api_key: str,
    search_key: str,
) -> None:
    """Aun sin claves el asistente no puede terminar: siempre desactiva la búsqueda y genera ``ws_auth_token`` en el
    keyring. Por eso el aviso va primero y no se intenta nada."""
    asistente = _asistente(tmp_path, monkeypatch)

    await asistente.wizard._validate_and_save(provider, api_key, "", search_key, "", "")

    assert keyring_aislado.accesos == [], "no se intenta el keyring: se sabe de antemano que falla"
    assert len(asistente.notificaciones) == 1
    mensaje, tipo = asistente.notificaciones[0]
    assert tipo == "negative"
    assert ENV_PERFIL_AISLADO in mensaje and str(asistente.config_path) in mensaje and "first_run = false" in mensaje
    assert "No se pudo completar la configuración" not in mensaje, "no es el error genérico de antes"
    # No se guardó nada y el asistente sigue abierto: el operador edita el TOML y reinicia.
    assert not asistente.config_path.exists()
    assert asistente.store == {} and asistente.completado == [] and asistente.overlay_borrado == []


async def test_sin_el_perfil_aislado_el_asistente_sigue_guardando_en_el_keyring_control(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_PERFIL_AISLADO, raising=False)
    guardadas: dict[str, str] = {}
    monkeypatch.setattr(keyring, "set_password", lambda _s, k, v: guardadas.__setitem__(k, v))
    monkeypatch.setattr(keyring, "get_password", lambda _s, k: guardadas.get(k))
    monkeypatch.setattr(keyring, "delete_password", lambda _s, k: guardadas.pop(k, None))
    asistente = _asistente(tmp_path, monkeypatch)

    await asistente.wizard._validate_and_save("deepseek", "sk-deepseek", "", "search-1", "", "")

    assert guardadas["deepseek_api_key"] == "sk-deepseek"
    assert asistente.store.get("first_run") is False


# ---------------------------------------------------------------------------
# Ajustes (sky_claw_gui.save_settings): hermano en la misma GUI
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "campo", ["llm_api_key", "nexus_api_key", "search_api_key", "telegram_bot_token"], ids=lambda c: c
)
def test_con_el_perfil_aislado_ajustes_no_intenta_guardar_una_clave_y_lo_dice(
    tmp_path: pathlib.Path, keyring_aislado: _KeyringQueFalla, campo: str
) -> None:
    from sky_claw.app.gui.models.app_state import AppState
    from sky_claw.app.gui.sky_claw_gui import save_settings

    valores = {"telegram_bot_token": "123:abc"}
    cfg_path = tmp_path / "config.toml"

    error = save_settings(
        cfg_path,
        {"llm_provider": "ollama", campo: valores.get(campo, "clave-tipeada")},
        app_state=AppState(config_path=cfg_path),
    )

    assert error is not None
    assert ENV_PERFIL_AISLADO in error and str(cfg_path) in error
    assert "keyrings.alt" not in error, "antes devolvía el mensaje crudo del backend"
    assert [a for a in keyring_aislado.accesos if a[0] == "set"] == []
    assert not cfg_path.exists(), "no se guarda la mitad: ni el TOML"


def test_con_el_perfil_aislado_ajustes_sin_claves_sigue_guardando_lo_que_no_es_secreto(
    tmp_path: pathlib.Path, keyring_aislado: _KeyringQueFalla
) -> None:
    from sky_claw.app.gui.models.app_state import AppState
    from sky_claw.app.gui.sky_claw_gui import save_settings
    from sky_claw.config import Config

    cfg_path = tmp_path / "config.toml"

    error = save_settings(
        cfg_path,
        {"llm_provider": "ollama", "telegram_chat_id": "123456", "user_display_name": "Ada"},
        app_state=AppState(config_path=cfg_path),
    )

    assert error is None
    assert Config(cfg_path)._data["telegram_chat_id"] == "123456"
    assert [a for a in keyring_aislado.accesos if a[0] == "set"] == []


# ---------------------------------------------------------------------------
# Puente del frontend web (frontend_bridge._handle_update_config): hermano en otra superficie
# ---------------------------------------------------------------------------


def _puente() -> tuple[Any, MagicMock, AsyncMock]:
    from sky_claw.app.comms.frontend_bridge import FrontendBridge

    cliente = MagicMock()
    config = MagicMock()
    puente = FrontendBridge(
        router=MagicMock(), session=MagicMock(), config=config, app_context=MagicMock(), keyring_client=cliente
    )
    resultado = AsyncMock()
    puente._send_config_result = resultado
    return puente, config, resultado


@pytest.mark.parametrize(
    ("campo", "valor"),
    [
        ("llm_api_key", "sk-deepseek"),
        ("nexus_api_key", "nexus-1"),
        ("search_api_key", "search-1"),
        ("telegram_bot_token", "123:abc"),
    ],
    ids=lambda v: str(v),
)
async def test_con_el_perfil_aislado_el_frontend_rechaza_guardar_una_clave_en_vez_de_dar_un_falso_exito(
    monkeypatch: pytest.MonkeyPatch, campo: str, valor: str
) -> None:
    monkeypatch.setenv(ENV_PERFIL_AISLADO, "1")
    puente, config, resultado = _puente()

    await puente._handle_update_config({"id": "m-1", "content": {"llm_provider": "deepseek", campo: valor}})

    resultado.assert_awaited_once()
    msg_id, exito, mensaje = resultado.await_args.args
    assert (msg_id, exito) == ("m-1", False)
    assert ENV_PERFIL_AISLADO in mensaje
    puente._keyring_client.set_password.assert_not_called()
    config.save.assert_not_called()


async def test_con_el_perfil_aislado_el_frontend_sin_claves_guarda_lo_que_no_es_secreto(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV_PERFIL_AISLADO, "1")
    puente, config, _resultado = _puente()

    await puente._handle_update_config({"id": "m-2", "content": {"telegram_chat_id": "123456"}})

    config.save.assert_called_once()
    puente._keyring_client.set_password.assert_not_called()


# ---------------------------------------------------------------------------
# La plantilla del runbook (regla 7) es el camino que el aviso le indica al operador: tiene que ser TOML válido
# ---------------------------------------------------------------------------


def _plantilla_del_runbook() -> str:
    runbook = (pathlib.Path(__file__).resolve().parents[1] / "docs" / "operations" / _PLANTILLA).read_text(
        encoding="utf-8"
    )
    _antes, _marca, resto = runbook.partition("Plantilla para `<HOME aislado>")
    assert _marca, "la plantilla del perfil aislado desapareció de la regla 7"
    bloque = resto.split("```toml", 1)[1].split("```", 1)[0]
    return "\n".join(linea.strip() for linea in bloque.splitlines())


def test_la_plantilla_del_runbook_es_toml_valido_y_trae_lo_que_el_perfil_aislado_necesita() -> None:
    import tomllib

    from sky_claw.config import _CLAVES_SENSIBLES, Config

    texto = _plantilla_del_runbook()
    activas = tomllib.loads(texto)
    # Las opcionales están comentadas: descomentadas también tienen que ser TOML válido.
    descomentadas = tomllib.loads(
        "\n".join(linea.removeprefix("# ") if " = " in linea else linea for linea in texto.splitlines())
    )

    assert activas["first_run"] is False
    assert {"llm_provider", "skyrim_path", "mo2_root"} <= set(activas)
    assert f"{activas['llm_provider']}_api_key" in activas
    assert "\\" in activas["skyrim_path"], "las rutas de Windows sobreviven a TOML (comillas simples)"
    conocidas = set(Config.__new__(Config)._load_defaults()) | set(_CLAVES_SENSIBLES)
    assert set(descomentadas) <= conocidas, f"claves que Config no conoce: {set(descomentadas) - conocidas}"
    assert set(descomentadas) - set(activas) <= set(_CLAVES_SENSIBLES) | {"telegram_chat_id"}
