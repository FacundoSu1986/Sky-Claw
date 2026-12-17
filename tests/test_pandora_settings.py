"""Tests del ``Settings.json`` que Pandora 5 lee junto a su ejecutable.

Rig del 15/12/2026 (Pandora 5.0.0-beta, sha 1f26bbc2): Pandora IGNORA ``--tesv`` y
``--output`` y escribe donde dice ``<dir del exe>/Settings.json``
(``games.SkyrimSE.gameDataPath``/``outputPath``). Si ``outputPath`` no existe, cae a
``gameDataPath`` y reescribe el archivo. Sky-Claw tiene que fijar ese archivo antes
de cada corrida, verificarlo después y dejarlo como estaba.
"""

from __future__ import annotations

import json
import pathlib

import pytest

from sky_claw.local.tools.pandora_settings import (
    NOMBRE_DE_SETTINGS,
    PandoraSettingsError,
    fijar_rutas_de_pandora,
    restaurar_settings,
    salida_que_usara_pandora,
)
from tests._symlink_guard import puede_crear_symlinks


def _exe(tmp_path: pathlib.Path) -> pathlib.Path:
    dir_exe = tmp_path / "Pandora"
    dir_exe.mkdir()
    return dir_exe / "Pandora Behaviour Engine+.exe"


def _rutas(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    return tmp_path / "Skyrim" / "Data", tmp_path / "Skyrim" / "Pandora_Output"


def _leer(exe: pathlib.Path) -> dict:
    return json.loads((exe.parent / NOMBRE_DE_SETTINGS).read_text(encoding="utf-8"))


def test_sin_settings_previo_lo_crea_y_al_restaurar_lo_borra(tmp_path: pathlib.Path) -> None:
    exe = _exe(tmp_path)
    datos, salida = _rutas(tmp_path)

    previos = fijar_rutas_de_pandora(exe, datos=datos, salida=salida)

    juego = _leer(exe)["games"]["SkyrimSE"]
    assert juego == {"gameDataPath": str(datos), "outputPath": str(salida)}
    assert salida_que_usara_pandora(exe) == salida

    restaurar_settings(previos)
    assert not (exe.parent / NOMBRE_DE_SETTINGS).exists()


def test_preserva_las_demas_claves_y_restaura_los_bytes_exactos(tmp_path: pathlib.Path) -> None:
    exe = _exe(tmp_path)
    datos, salida = _rutas(tmp_path)
    original = (
        '\ufeff{\n  "app": {"theme": 1},\n  "games": {\n'
        '    "SkyrimSE": {"gameDataPath": "E:\\\\otro\\\\Data", "outputPath": "E:\\\\otro\\\\Data", "extra": 7},\n'
        '    "Fallout4": {"gameDataPath": "F:\\\\FO4"}\n  }\n}'
    ).encode()
    (exe.parent / NOMBRE_DE_SETTINGS).write_bytes(original)

    previos = fijar_rutas_de_pandora(exe, datos=datos, salida=salida)

    escrito = _leer(exe)
    assert escrito["app"] == {"theme": 1}
    assert escrito["games"]["Fallout4"] == {"gameDataPath": "F:\\FO4"}
    assert escrito["games"]["SkyrimSE"] == {"gameDataPath": str(datos), "outputPath": str(salida), "extra": 7}

    restaurar_settings(previos)
    assert (exe.parent / NOMBRE_DE_SETTINGS).read_bytes() == original


@pytest.mark.parametrize(
    "contenido",
    [b"{esto no es json", b"[1, 2]", b'{"games": []}', b'{"games": {"SkyrimSE": "x"}}', b"\xff\xfe\x00"],
    ids=["json_roto", "no_es_objeto", "games_no_es_objeto", "juego_no_es_objeto", "no_utf8"],
)
def test_settings_que_no_entiende_falla_cerrado_sin_escribir(tmp_path: pathlib.Path, contenido: bytes) -> None:
    exe = _exe(tmp_path)
    datos, salida = _rutas(tmp_path)
    (exe.parent / NOMBRE_DE_SETTINGS).write_bytes(contenido)

    with pytest.raises(PandoraSettingsError):
        fijar_rutas_de_pandora(exe, datos=datos, salida=salida)

    assert (exe.parent / NOMBRE_DE_SETTINGS).read_bytes() == contenido


def test_sin_directorio_del_exe_falla_cerrado(tmp_path: pathlib.Path) -> None:
    exe = tmp_path / "no_existe" / "Pandora Behaviour Engine+.exe"
    datos, salida = _rutas(tmp_path)

    with pytest.raises(PandoraSettingsError, match="no_existe"):
        fijar_rutas_de_pandora(exe, datos=datos, salida=salida)


@pytest.mark.skipif(not puede_crear_symlinks(), reason="este proceso no puede crear symlinks")
def test_settings_enlazado_falla_cerrado_y_no_toca_el_destino(tmp_path: pathlib.Path) -> None:
    exe = _exe(tmp_path)
    datos, salida = _rutas(tmp_path)
    ajeno = tmp_path / "ajeno.json"
    ajeno.write_text('{"app": {}}', encoding="utf-8")
    (exe.parent / NOMBRE_DE_SETTINGS).symlink_to(ajeno)

    with pytest.raises(PandoraSettingsError, match="enlace"):
        fijar_rutas_de_pandora(exe, datos=datos, salida=salida)

    assert ajeno.read_text(encoding="utf-8") == '{"app": {}}'


def test_salida_que_usara_pandora_refleja_la_reescritura_de_pandora(tmp_path: pathlib.Path) -> None:
    """Cuando ``outputPath`` no existe, Pandora 5 lo reescribe con ``gameDataPath``."""
    exe = _exe(tmp_path)
    datos, salida = _rutas(tmp_path)
    fijar_rutas_de_pandora(exe, datos=datos, salida=salida)
    settings = exe.parent / NOMBRE_DE_SETTINGS
    documento = json.loads(settings.read_text(encoding="utf-8"))
    documento["games"]["SkyrimSE"]["outputPath"] = str(datos)
    settings.write_text(json.dumps(documento), encoding="utf-8")

    assert salida_que_usara_pandora(exe) == datos


def test_salida_que_usara_pandora_es_none_si_el_archivo_no_se_entiende(tmp_path: pathlib.Path) -> None:
    exe = _exe(tmp_path)
    (exe.parent / NOMBRE_DE_SETTINGS).write_text("{roto", encoding="utf-8")

    assert salida_que_usara_pandora(exe) is None
