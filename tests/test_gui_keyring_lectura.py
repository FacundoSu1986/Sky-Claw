"""#940: las lecturas del llavero que hace la ventana distinguen «no hay clave» de «el llavero falló».

Propiedad: *ante un fallo del llavero la ventana sigue andando, el registro dice qué pasó y el mensaje de la
excepción no llega nunca al registro*. Cubre los tres lugares de ``sky_claw_gui.py`` que leen claves: las insignias
de Ajustes, el guardado de Ajustes y «Buscar actualizaciones». El asistente inicial tiene sus casos en
``test_setup_wizard_key_search_delete_failure.py`` y el censo por AST está en ``test_keyring_lectura_segura.py``.
"""

from __future__ import annotations

import logging
import pathlib
from collections.abc import Callable
from types import SimpleNamespace

import keyring
import keyring.errors
import pytest

from sky_claw.app.gui import sky_claw_gui as gui

_CANARIO = "SECRETO-CANARIO-GUI-940"


class _Motor:
    """Lo único que «Buscar actualizaciones» le pide al motor de sincronización antes de empezar."""

    def __init__(self) -> None:
        self.claves: list[str] = []

    def set_nexus_api_key(self, api_key: str) -> None:
        self.claves.append(api_key)


def _insignias(ruta: pathlib.Path) -> None:
    estados = gui._build_settings_data(ruta)["key_status"]
    assert estados == dict.fromkeys(("nexus_api_key", "search_api_key", "telegram_bot_token", "llm_api_key"), False)


def _guardar_ajustes(ruta: pathlib.Path) -> None:
    error = gui.save_settings(ruta, {"llm_provider": "openai"}, app_state=SimpleNamespace())
    assert error == "Ingresá la API Key de openai: no hay una clave guardada para ese proveedor"


def _buscar_actualizaciones(_ruta: pathlib.Path) -> None:
    motor = _Motor()
    gui._refrescar_clave_de_nexus(motor)
    assert motor.claves == []


#: Cada lugar con las claves que lee, en orden.
_LUGARES: dict[str, tuple[Callable[[pathlib.Path], None], list[str]]] = {
    "insignias": (
        _insignias,
        ["nexus_api_key", "search_api_key", "telegram_bot_token", "llm_api_key", "openai_api_key"],
    ),
    "guardar-ajustes": (_guardar_ajustes, ["openai_api_key", "llm_api_key"]),
    "buscar-actualizaciones": (_buscar_actualizaciones, ["nexus_api_key"]),
}


@pytest.fixture
def config_sin_llavero(monkeypatch: pytest.MonkeyPatch) -> None:
    """``Config`` también lee el llavero y tiene sus propios tests: acá se mide solo lo que lee la ventana."""
    monkeypatch.setattr(gui, "Config", lambda _ruta: SimpleNamespace(_data={"llm_provider": "openai"}))


@pytest.mark.usefixtures("config_sin_llavero")
@pytest.mark.parametrize("lugar", list(_LUGARES))
@pytest.mark.parametrize(
    ("error", "nivel", "detalle"),
    [
        (None, None, ""),
        (keyring.errors.NoKeyringError(_CANARIO), logging.WARNING, "no hay backend"),
        (keyring.errors.KeyringLocked(_CANARIO), logging.WARNING, "KeyringLocked"),
        (OSError(_CANARIO), logging.WARNING, "OSError"),
        (RuntimeError(_CANARIO), logging.ERROR, "RuntimeError"),
    ],
    ids=["sin-clave", "sin-backend", "bloqueado", "os-error", "inesperado"],
)
def test_la_ventana_distingue_sin_clave_de_llavero_roto(
    lugar: str,
    error: Exception | None,
    nivel: int | None,
    detalle: str,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    usar, claves = _LUGARES[lugar]
    leidas: list[str] = []

    def leer(_servicio: str, nombre: str) -> None:
        leidas.append(nombre)
        if error is not None:
            raise error

    monkeypatch.setattr(keyring, "get_password", leer)

    with caplog.at_level(logging.DEBUG, logger=gui.logger.name):
        usar(tmp_path / "config.toml")

    assert leidas == claves
    assert _CANARIO not in caplog.text
    avisos = [r for r in caplog.records if r.name == gui.logger.name and r.levelno >= logging.WARNING]
    if nivel is None:
        assert avisos == []
        return
    assert len(avisos) == len(claves)
    for aviso, clave in zip(avisos, claves, strict=True):
        assert aviso.levelno == nivel
        assert detalle in aviso.getMessage()
        assert clave in aviso.getMessage()
        assert aviso.exc_info is None


def test_buscar_actualizaciones_usa_la_clave_recien_guardada(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(keyring, "get_password", lambda _servicio, nombre: f"valor-de-{nombre}")
    motor = _Motor()

    gui._refrescar_clave_de_nexus(motor)

    assert motor.claves == ["valor-de-nexus_api_key"]
