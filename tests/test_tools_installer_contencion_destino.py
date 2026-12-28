"""H04-F1 — contención FÍSICA del destino en los tres extractores de archives.

``_is_safe_path`` es LEXICAL: rechaza ``..`` y rutas absolutas, pero un junction
que ya existe DENTRO de ``dest`` no aparece en el nombre del miembro. El nombre
pasa la validación, ``resolve()`` sí sigue el reparse point y la escritura
aterriza fuera del sandbox (H04-F0, escenarios S7/S8).

Estos tests fijan el MISMO criterio para los tres caminos de extracción —``.zip``,
``py7zr`` y el ``7z`` del sistema— y verifican que una falla de SEGURIDAD no
degrada al fallback, mientras que un fallo de FORMATO (BCJ2) sí lo conserva.
"""

from __future__ import annotations

import contextlib
import os
import pathlib
import subprocess
import zipfile
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

import py7zr
import pytest

from sky_claw.app.security.path_validator import PathViolationError
from sky_claw.local.tools_installer import (
    ToolInstallError,
    _extract_7z_safe,
    _extract_7z_via_system,
    _extract_zip_safe,
    _parse_7z_listing,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _junction(enlace: pathlib.Path, destino: pathlib.Path) -> Iterator[pathlib.Path]:
    """Crea un junction NTFS *enlace* → *destino* y lo borra al salir.

    Un junction es un reparse point que ``Path.is_symlink()`` NO reporta y que
    ``resolve()`` SÍ sigue: exactamente el caso que la validación lexical no ve.
    Se borra con ``os.rmdir`` (un ``unlink`` falla con WinError 5) para que el
    teardown de ``tmp_path`` no recorra el enlace.
    """
    if os.name != "nt":
        pytest.skip("Los junctions son propios de NTFS/Windows")
    enlace.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(enlace), str(destino)],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        pytest.skip(f"El SO no permitió crear el junction: {proc.stderr!r}")
    try:
        assert enlace.exists(), "el junction no quedó utilizable"
        yield enlace
    finally:
        if os.path.lexists(enlace):
            os.rmdir(enlace)


def _escribir_zip(ruta: pathlib.Path, miembros: dict[str, str]) -> None:
    """Crea un ``.zip`` real con *miembros* (nombre → contenido)."""
    with zipfile.ZipFile(ruta, "w") as zf:
        for nombre, contenido in miembros.items():
            zf.writestr(nombre, contenido)


def _escribir_7z(ruta: pathlib.Path, miembros: dict[str, str]) -> None:
    """Crea un ``.7z`` real con *miembros* (nombre → contenido)."""
    origen = ruta.parent / "_origen_7z"
    origen.mkdir(exist_ok=True)
    with py7zr.SevenZipFile(ruta, "w") as szf:
        for indice, (nombre, contenido) in enumerate(miembros.items()):
            fuente = origen / f"m{indice}.bin"
            fuente.write_text(contenido, encoding="utf-8")
            szf.write(fuente, arcname=nombre)


def _mockear_7z_del_sistema(monkeypatch: pytest.MonkeyPatch, *, miembros: list[str]) -> MagicMock:
    """Simula el binario ``7z``: ``l -slt`` devuelve *miembros*, ``x`` no escribe."""
    listado = "7-Zip 21.07\n--\nPath = archivo.7z\nType = 7z\n\n----------\n"
    listado += "".join(f"Path = {m}\nSize = 1\n\n" for m in miembros)

    def _run(cmd: list[str], **kwargs: Any) -> MagicMock:
        resultado = MagicMock()
        resultado.stdout = listado.encode("utf-8") if cmd[1] == "l" else b""
        resultado.stderr = b""
        return resultado

    mock_run = MagicMock(side_effect=_run)
    monkeypatch.setattr("subprocess.run", mock_run)
    return mock_run


def _mockear_py7zr_bcj2(monkeypatch: pytest.MonkeyPatch, *, miembros: list[str]) -> None:
    """py7zr lista bien y revienta al DESCOMPRIMIR, como con un filtro BCJ2.

    Verificado empíricamente contra py7zr 1.1.3 y un ``.7z`` real con filtro
    BCJ2 (``0x0303011B``, el que usa xEdit): ``list()`` funciona y es
    ``extractall()`` la que lanza ``UnsupportedCompressionMethodError``.
    """
    szf = MagicMock()
    szf.list.return_value = [
        MagicMock(filename=nombre, is_symlink=False, is_directory=False, uncompressed=1) for nombre in miembros
    ]
    szf.__enter__ = MagicMock(return_value=szf)
    szf.__exit__ = MagicMock(return_value=False)
    szf.extractall.side_effect = py7zr.exceptions.UnsupportedCompressionMethodError(
        b"\x03\x03\x01\x1b",
        "BCJ2 filter is not supported by py7zr.",
    )
    monkeypatch.setattr("py7zr.SevenZipFile", MagicMock(return_value=szf))


def _extraer(extractor: str, archivo: pathlib.Path, dest: pathlib.Path) -> None:
    """Despacha al extractor bajo prueba. Un nombre desconocido es un test roto."""
    if extractor == "zip":
        _extract_zip_safe(archivo, dest)
    elif extractor == "py7zr":
        _extract_7z_safe(archivo, dest)
    elif extractor == "sistema":
        _extract_7z_via_system(archivo, dest)
    else:  # pragma: no cover - salvaguarda de la parametrización
        raise AssertionError(f"extractor desconocido: {extractor!r}")


# ---------------------------------------------------------------------------
# Paridad: los tres extractores rechazan un destino que resuelve fuera de dest
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("extractor", ["zip", "py7zr", "sistema"])
def test_ningun_extractor_escribe_a_traves_de_un_junction_que_escapa(
    extractor: str, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    """``enlace/evil.txt`` con ``dest/enlace`` → junction afuera: no se escribe.

    El nombre del miembro es relativo y limpio: ``_is_safe_path`` lo acepta. Lo
    que lo delata es el destino RESUELTO. Si el extractor sólo valida el nombre,
    el payload aterriza fuera de ``dest`` sin que nada falle.
    """
    dest = tmp_path / "dest"
    dest.mkdir()
    fuera = tmp_path / "fuera"
    fuera.mkdir()
    archivo = tmp_path / ("archivo.zip" if extractor == "zip" else "archivo.7z")

    # El junction se crea ANTES de mockear subprocess: `mklink` es un subproceso real.
    with _junction(dest / "enlace", fuera):
        if extractor == "sistema":
            _mockear_7z_del_sistema(monkeypatch, miembros=["enlace/evil.txt"])
        elif extractor == "zip":
            _escribir_zip(archivo, {"enlace/evil.txt": "payload"})
        else:
            _escribir_7z(archivo, {"enlace/evil.txt": "payload"})

        with pytest.raises(PathViolationError, match="resolved path escapes sandbox"):
            _extraer(extractor, archivo, dest)

    assert not (fuera / "evil.txt").exists(), "el payload se escribió fuera de dest"


# ---------------------------------------------------------------------------
# La falla de seguridad NO degrada al fallback
# ---------------------------------------------------------------------------


def test_py7zr_no_delega_en_el_7z_del_sistema_tras_una_violacion_de_destino(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    """``PathViolationError`` se propaga tal cual: el fallback no se invoca.

    Degradar a otro extractor después de detectar una violación de contención es
    el bypass del sandbox: el archive terminaría extraído por un binario que
    aplica el mismo criterio lexical. ``subprocess.run`` no debe llamarse NI UNA
    VEZ — ni siquiera para listar.
    """
    dest = tmp_path / "dest"
    dest.mkdir()
    fuera = tmp_path / "fuera"
    fuera.mkdir()
    archivo = tmp_path / "archivo.7z"
    _escribir_7z(archivo, {"enlace/evil.txt": "payload"})

    with _junction(dest / "enlace", fuera):
        mock_run = MagicMock(
            side_effect=AssertionError("el fallback no debe invocarse tras una violación de contención")
        )
        monkeypatch.setattr("subprocess.run", mock_run)

        with pytest.raises(PathViolationError, match="resolved path escapes sandbox"):
            _extract_7z_safe(archivo, dest)

        mock_run.assert_not_called()

    assert not (fuera / "evil.txt").exists()


# ---------------------------------------------------------------------------
# El fallback legítimo (BCJ2) sigue intacto
# ---------------------------------------------------------------------------


def test_un_filtro_no_soportado_como_bcj2_sigue_cayendo_al_7z_del_sistema(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    """Un fallo de FORMATO sí degrada al binario del sistema.

    ``UnsupportedCompressionMethodError`` hereda de ``ArchiveError``: si el
    ``except`` del fallback se ampliara a esa clase, xEdit (empaquetado con
    BCJ2) dejaría de instalarse. El filtro de re-lanzado tiene que ser
    ``PathViolationError`` y nada más.
    """
    _mockear_py7zr_bcj2(monkeypatch, miembros=["SSEEdit.exe", "Edit Scripts/algo.pas"])
    mock_run = _mockear_7z_del_sistema(monkeypatch, miembros=["SSEEdit.exe", "Edit Scripts/algo.pas"])

    _extract_7z_safe(tmp_path / "dummy.7z", tmp_path / "out")

    assert [c.args[0][:2] for c in mock_run.call_args_list] == [["7z", "l"], ["7z", "x"]]


# ---------------------------------------------------------------------------
# Sin regresión: extracción legítima y junction INTERNO
# ---------------------------------------------------------------------------


def test_py7zr_extrae_un_archive_legitimo(tmp_path: pathlib.Path) -> None:
    """Un ``.7z`` real y limpio se extrae completo (no hay sobre-endurecimiento)."""
    archivo = tmp_path / "legitimo.7z"
    _escribir_7z(archivo, {"SSEEdit.exe": "binario", "Edit Scripts/algo.pas": "script"})
    dest = tmp_path / "out"

    _extract_7z_safe(archivo, dest)

    assert (dest / "SSEEdit.exe").read_text(encoding="utf-8") == "binario"
    assert (dest / "Edit Scripts" / "algo.pas").read_text(encoding="utf-8") == "script"


@pytest.mark.parametrize("extractor", ["zip", "py7zr"])
def test_un_junction_interno_no_se_rechaza(extractor: str, tmp_path: pathlib.Path) -> None:
    """``dest/enlace`` → ``dest/real``: el destino resuelto sigue DENTRO de dest.

    Un fix que rechazara todo reparse point (en vez de comparar el destino
    resuelto) rompería instalaciones válidas. Este test es el que distingue
    contención física de prohibición de junctions.
    """
    dest = tmp_path / "dest"
    dest.mkdir()
    real = dest / "real"
    real.mkdir()
    archivo = tmp_path / ("archivo.zip" if extractor == "zip" else "archivo.7z")
    if extractor == "zip":
        _escribir_zip(archivo, {"enlace/ok.txt": "contenido"})
    else:
        _escribir_7z(archivo, {"enlace/ok.txt": "contenido"})

    with _junction(dest / "enlace", real):
        _extraer(extractor, archivo, dest)

    assert (real / "ok.txt").read_text(encoding="utf-8") == "contenido"


# ---------------------------------------------------------------------------
# El nombre validado del listado es el que 7z extrae
# ---------------------------------------------------------------------------


def test_el_listado_preserva_el_nombre_crudo_del_miembro() -> None:
    """Un nombre con espacio inicial se valida TAL CUAL lo escribe ``7z x``.

    Medido con 7z 25.01: la línea es ``Path =  lead.txt`` (un espacio separador
    más uno del propio nombre) y el binario extrae `` lead.txt``. Con
    ``.strip()`` se validaba ``lead.txt`` — un nombre distinto del que aterriza
    en disco.
    """
    salida = "7-Zip\n--\nPath = a.7z\n\n----------\nPath =  lead.txt\nSize = 1\n"

    assert _parse_7z_listing(salida) == [" lead.txt"]


def test_rechaza_un_caracter_de_control_en_el_borde_del_nombre() -> None:
    """El chequeo de control chars corre sobre el nombre CRUDO, no sobre el limpio.

    ``strip()`` borraba el ``\\t`` final ANTES del chequeo, así que un nombre
    con un carácter de control en el borde pasaba la validación y se extraía
    igual.
    """
    salida = "7-Zip\n--\nPath = a.7z\n\n----------\nPath = evil.txt\t\nSize = 1\n"

    with pytest.raises(ToolInstallError, match="caracteres de control"):
        _parse_7z_listing(salida)
