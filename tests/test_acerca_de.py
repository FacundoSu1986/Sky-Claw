"""«Acerca de Sky-Claw»: el usuario llega a la licencia desde cada superficie interactiva (GPLv3 §0 y §5(d), P1-E).

Propiedad: *toda superficie interactiva muestra el MISMO aviso* — derechos, ausencia de garantía, permiso para
redistribuir y cómo leer la licencia —, que sale de ``sky_claw.avisos_legales`` y nunca de una copia.
"""

from __future__ import annotations

import ast
import logging
import pathlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from sky_claw import __main__ as cli
from sky_claw import avisos_legales as avisos

_RAIZ = pathlib.Path(__file__).resolve().parents[1]


def test_el_aviso_cubre_lo_que_pide_la_gpl() -> None:
    texto = " ".join(avisos.AVISO_LEGAL)
    for parte in ("Copyright", "SIN NINGUNA GARANTÍA", "GPL", "versión 3", "compartirlo y modificarlo"):
        assert parte in texto


def test_los_documentos_visibles_estan_congelados_y_viajan_en_el_ejecutable() -> None:
    assert avisos.DOCUMENTOS_VISIBLES == {
        "LICENSE": "Licencia GPL versión 3",
        "THIRD_PARTY_NOTICES.md": "Componentes de terceros",
    }
    assert set(avisos.DOCUMENTOS_VISIBLES) <= cli._DOCUMENTOS_LEGALES_OBLIGATORIOS


@pytest.mark.parametrize("documento", sorted(avisos.DOCUMENTOS_VISIBLES))
def test_lee_el_documento_del_arbol_fuente(documento: str) -> None:
    assert avisos.leer_documento(documento) == (_RAIZ / documento).read_text(encoding="utf-8")


def test_en_el_ejecutable_gana_la_carga_legal_propia(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Otro paquete puede dejar su LICENSE en la raíz del bundle: nunca se muestra como la de Sky-Claw."""
    (tmp_path / "LICENSE").write_text("ajena", encoding="utf-8")
    propia = tmp_path / "sky_claw" / "legal"
    propia.mkdir(parents=True)
    (propia / "LICENSE").write_text("propia", encoding="utf-8")
    monkeypatch.setattr("sys._MEIPASS", str(tmp_path), raising=False)
    assert avisos.leer_documento("LICENSE") == "propia"


@pytest.mark.parametrize("empaquetado", ["ejecutable", "wheel"])
@pytest.mark.parametrize("documento", sorted(avisos.DOCUMENTOS_VISIBLES))
def test_si_falta_el_documento_propio_no_se_muestra_el_de_otro_paquete(
    documento: str, empaquetado: str, tmp_path: pathlib.Path, monkeypatch
) -> None:
    """Instalación dañada: sin el documento propio, uno suelto en la raíz compartida es de otro paquete.

    La raíz ajena trae también su ``pyproject.toml``: hay paquetes que lo dejan suelto en ``site-packages``.
    """
    (tmp_path / documento).write_text("ajeno", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    if empaquetado == "ejecutable":
        monkeypatch.setattr("sys._MEIPASS", str(tmp_path), raising=False)
    else:
        monkeypatch.setattr(avisos, "__file__", str(tmp_path / "sky_claw" / "avisos_legales.py"))
    assert avisos.leer_documento(documento) is None


def test_un_documento_ausente_o_ajeno_no_se_muestra(tmp_path: pathlib.Path, monkeypatch) -> None:
    monkeypatch.setattr("sys._MEIPASS", str(tmp_path), raising=False)
    assert avisos.leer_documento("LICENSE") is None
    with pytest.raises(ValueError, match="pyproject.toml"):
        avisos.leer_documento("pyproject.toml")


def test_el_help_dice_la_licencia_y_como_exportar_los_textos(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as salida:
        cli._build_parser().parse_args(["--help"])
    assert salida.value.code == 0
    ayuda = " ".join(capsys.readouterr().out.split())
    for parte in ("GPL", "ABSOLUTELY NO WARRANTY", avisos.COPYRIGHT, cli._FLAG_EXPORTAR_LICENCIAS, avisos.URL_CODIGO):
        assert parte in ayuda


async def test_la_consola_interactiva_muestra_el_aviso(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    from sky_claw.app.modes import cli_mode

    monkeypatch.setattr("builtins.input", lambda _="": "salir")
    with caplog.at_level(logging.INFO, logger=cli_mode.__name__):
        await cli_mode._run_cli(SimpleNamespace(router=object(), session=object()))
    mensajes = [r.getMessage() for r in caplog.records]
    assert all(linea in mensajes for linea in avisos.AVISO_LEGAL)
    assert any(cli._FLAG_EXPORTAR_LICENCIAS in m for m in mensajes)


# ── Tarjeta de Ajustes ───────────────────────────────────────────────────────


@pytest.fixture
def ui_falsa(monkeypatch):
    from sky_claw.app.gui.views.sections import acerca_de

    ui = MagicMock()
    botones = {}

    def boton(texto, *, on_click):
        botones[texto] = on_click
        return MagicMock()

    ui.button.side_effect = boton
    monkeypatch.setattr(acerca_de, "ui", ui)
    return ui, botones


def test_la_tarjeta_muestra_version_aviso_y_enlace_al_codigo(ui_falsa) -> None:
    from sky_claw import __version__
    from sky_claw.app.gui.views.sections.acerca_de import crear_tarjeta_acerca_de

    ui, _ = ui_falsa
    crear_tarjeta_acerca_de(MagicMock())
    etiquetas = [llamada.args[0] for llamada in ui.label.call_args_list]
    assert f"Versión {__version__}" in etiquetas
    assert set(avisos.AVISO_LEGAL) <= set(etiquetas)
    assert ui.link.call_args.args[1] == avisos.URL_CODIGO


def test_cada_documento_tiene_su_boton_y_abre_el_suyo(ui_falsa) -> None:
    from sky_claw.app.gui.views.sections.acerca_de import crear_tarjeta_acerca_de

    _, botones = ui_falsa
    abrir = MagicMock()
    crear_tarjeta_acerca_de(abrir)
    assert set(botones) == set(avisos.DOCUMENTOS_VISIBLES.values())
    for documento, titulo in avisos.DOCUMENTOS_VISIBLES.items():
        botones[titulo]()
        abrir.assert_called_with(documento)


def test_un_documento_que_falta_avisa_en_vez_de_abrir_un_modal_vacio(monkeypatch) -> None:
    from sky_claw.app.gui.views import forge_dashboard as forja

    ui = MagicMock()
    monkeypatch.setattr(forja, "ui", ui)
    monkeypatch.setattr(forja, "leer_documento", lambda _doc: None)
    forja._open_documento_legal_dialog("LICENSE")
    assert avisos.URL_CODIGO in ui.notify.call_args.args[0]
    ui.dialog.assert_not_called()


def test_la_pantalla_de_ajustes_incluye_la_tarjeta() -> None:
    fuente = (_RAIZ / "sky_claw/app/gui/views/forge_dashboard.py").read_text(encoding="utf-8")
    ajustes = next(
        n for n in ast.walk(ast.parse(fuente)) if isinstance(n, ast.FunctionDef) and n.name == "_settings_screen"
    )
    assert "crear_tarjeta_acerca_de(_open_documento_legal_dialog)" in ast.unparse(ajustes)
