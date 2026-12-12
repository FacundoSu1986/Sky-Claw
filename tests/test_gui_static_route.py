"""H-01: la GUI NO debe servir el árbol source del paquete gui/ sobre HTTP.

Regresión: ``app.add_static_files("/static", _CSS_PATH.parent)`` exponía todo el
directorio del paquete (``sky_claw_gui.py``, ``_bootloader.py``,
``controllers/…``) sin filtro de extensión y nunca se referenciaba desde el
cliente (el CSS se inyecta inline vía ``_load_css`` y los fonts van por
``/assets``). Este test falla si alguien reintroduce esa ruta.
"""

from __future__ import annotations

import pathlib


def test_setup_app_no_sirve_el_paquete_gui_por_static() -> None:
    src = pathlib.Path("sky_claw/app/gui/sky_claw_gui.py").read_text(encoding="utf-8")
    # No debe registrarse una ruta /static apuntando al directorio del paquete gui/.
    assert 'add_static_files("/static"' not in src, (
        "H-01: no reintroducir add_static_files('/static', ...) — expone el árbol source de gui/."
    )


def test_assets_route_sigue_presente() -> None:
    """/assets (fonts offline) debe seguir sirviéndose."""
    src = pathlib.Path("sky_claw/app/gui/sky_claw_gui.py").read_text(encoding="utf-8")
    assert 'add_static_files("/assets"' in src


# ── MIME estricto de /assets ──────────────────────────────────────────────────
# Propiedad: todo archivo que sirve /assets tiene un Content-Type estricto, sin
# depender de /etc/mime.types ni del registro de Windows. Starlette adivina el tipo
# con ``mimetypes.guess_type`` (estricto) y si no lo encuentra cae a
# ``application/octet-stream``. En Python 3.11, ``.webp`` y ``.woff2`` no están en la
# tabla estricta de la stdlib. Se enumera el directorio real: un asset nuevo con una
# extensión desconocida rompe el test hasta que se registra su tipo.


def _mimetypes_sin_tablas_del_sistema(monkeypatch) -> None:
    import mimetypes

    monkeypatch.setattr(mimetypes, "_db", mimetypes.MimeTypes(filenames=()))
    monkeypatch.setattr(mimetypes, "inited", True)


def test_todo_asset_tiene_mime_estricto_sin_tablas_del_sistema(monkeypatch) -> None:
    import mimetypes

    from sky_claw.app.gui.sky_claw_gui import _ASSETS_PATH, _registrar_mime_de_assets

    _mimetypes_sin_tablas_del_sistema(monkeypatch)
    _registrar_mime_de_assets()

    archivos = [p for p in _ASSETS_PATH.rglob("*") if p.is_file()]
    assert archivos, "el directorio de assets no puede estar vacío"
    sin_tipo = sorted(
        str(p.relative_to(_ASSETS_PATH)) for p in archivos if mimetypes.guess_type(p.name, strict=True)[0] is None
    )
    assert sin_tipo == []
    assert mimetypes.guess_type("emblema_draconato.webp", strict=True)[0] == "image/webp"


def test_setup_app_registra_los_mime_antes_de_montar_assets() -> None:
    import ast

    src = pathlib.Path("sky_claw/app/gui/sky_claw_gui.py").read_text(encoding="utf-8")
    setup = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef) and n.name == "setup_app")
    llamadas = [
        ast.unparse(n.func)
        for n in ast.walk(setup)
        if isinstance(n, ast.Call) and ast.unparse(n.func) in {"_registrar_mime_de_assets", "app.add_static_files"}
    ]
    assert llamadas == ["_registrar_mime_de_assets", "app.add_static_files"]
