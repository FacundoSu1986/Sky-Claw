"""F-04 (smoke r0_loot_1) — la entrada ``[[games]]`` gestionada fija el juego que ordena LOOT.

Evidencia upstream (loot/loot 0.29.1):

* ``loot_state.cpp:336-373`` (``overrideGamePath``): ``--game-path`` sólo modifica una
  entrada YA existente de ``settings.toml`` cuyo ``folder`` coincide con ``--game``;
  si no la hay, agrega un init error («failed to override game path») que cancela el
  auto-sort.
* ``loot_settings.cpp:885-896``: sin ``[[games]]`` la lista arranca vacía, y la
  detección (``detection/detail.cpp:438-455``) agrega la instalación de Steam del HOST
  como ese juego: en el rig LOOT ordenó ``G:\\SteamLibrary\\…`` en vez del rig.
* ``loot_settings.cpp:652-700`` (``convertGameTable``): claves ``gameId``, ``folder``,
  ``name``, ``master``, ``path``, ``local_path``; ``local_path`` + ``local_folder`` a la
  vez es un error. ``game_id.cpp:72-85``: ``toString(tes5se) == "Skyrim Special Edition"``.
"""

from __future__ import annotations

import pathlib
import tomllib

import pytest

from sky_claw.local.loot.headless_settings import (
    LootGameEntry,
    LootHeadlessSettingsAction,
    LootHeadlessSettingsError,
    ensure_loot_headless_settings,
    loot_game_entry,
)

VERSION = "0.29.1"
JUEGO = r"G:\SkyClaw_R0_Rig_G\skyrim"
PERFIL = r"G:\SkyClaw_R0_Rig_G\mo2\profiles\R0_Descartable"


def _entrada(path: str = JUEGO, local_path: str | None = PERFIL) -> LootGameEntry:
    return loot_game_entry("Skyrim Special Edition", path=path, local_path=local_path)


def _games(settings: pathlib.Path) -> list[dict[str, object]]:
    return tomllib.loads(settings.read_text(encoding="utf-8"))["games"]


def test_valores_exactos_congelados_contra_upstream() -> None:
    se = loot_game_entry("Skyrim Special Edition", path=JUEGO, local_path=PERFIL)
    vr = loot_game_entry("Skyrim VR", path=JUEGO, local_path=None)
    assert (se.game_id, se.name, se.folder, se.master) == (
        "Skyrim Special Edition",
        "TES V: Skyrim Special Edition",
        "Skyrim Special Edition",
        "Skyrim.esm",
    )
    assert (vr.game_id, vr.name, vr.folder, vr.master) == ("Skyrim VR", "TES V: Skyrim VR", "Skyrim VR", "Skyrim.esm")
    with pytest.raises(LootHeadlessSettingsError, match="juego"):
        loot_game_entry("Oblivion", path=JUEGO, local_path=None)


def test_root_nuevo_recibe_la_entrada_del_juego(tmp_path: pathlib.Path) -> None:
    assert ensure_loot_headless_settings(tmp_path, loot_version=VERSION, game=_entrada()) is (
        LootHeadlessSettingsAction.CREATED
    )
    assert _games(tmp_path / "settings.toml") == [
        {
            "gameId": "Skyrim Special Edition",
            "name": "TES V: Skyrim Special Edition",
            "folder": "Skyrim Special Edition",
            "master": "Skyrim.esm",
            "path": JUEGO,
            "local_path": PERFIL,
        }
    ]


def test_sin_local_path_la_clave_se_omite(tmp_path: pathlib.Path) -> None:
    ensure_loot_headless_settings(tmp_path, loot_version=VERSION, game=_entrada(local_path=None))
    assert "local_path" not in _games(tmp_path / "settings.toml")[0]


def test_idempotente(tmp_path: pathlib.Path) -> None:
    ensure_loot_headless_settings(tmp_path, loot_version=VERSION, game=_entrada())
    antes = (tmp_path / "settings.toml").read_bytes()
    assert ensure_loot_headless_settings(tmp_path, loot_version=VERSION, game=_entrada()) is (
        LootHeadlessSettingsAction.UNCHANGED
    )
    assert (tmp_path / "settings.toml").read_bytes() == antes


#: Lo que LOOT escribe tras una corrida que detectó el Steam del host (forma de toml++).
_ESCRITO_POR_LOOT = (
    "enableLootUpdateCheck = false\n"
    "updateMasterlist = false\n"
    "useNoSortingChangesDialog = false\n"
    "lastVersion = '0.29.1'\n"
    "\n"
    "[[games]]\n"
    "folder = 'Skyrim'\n"
    "gameId = 'Skyrim'\n"
    "local_path = ''\n"
    "master = 'Skyrim.esm'\n"
    "name = 'TES V: Skyrim'\n"
    "path = ''\n"
    "\n"
    "[[games]]\n"
    "folder = 'Skyrim Special Edition'\n"
    "gameId = 'Skyrim Special Edition'\n"
    "hiddenMessages = []\n"
    "local_path = 'C:\\Users\\Facu2\\AppData\\Local\\Skyrim Special Edition'\n"
    "master = 'Skyrim.esm'\n"
    "masterlistSource = 'https://raw.githubusercontent.com/loot/skyrimse/v0.29/masterlist.yaml'\n"
    "minimumHeaderVersion = 1.7\n"
    "name = 'TES V: Skyrim Special Edition'\n"
    "path = 'G:\\SteamLibrary\\steamapps\\common\\Skyrim Special Edition'\n"
)


def test_entrada_existente_del_host_se_corrige_y_nada_mas_cambia(tmp_path: pathlib.Path) -> None:
    settings = tmp_path / "settings.toml"
    settings.write_text(_ESCRITO_POR_LOOT, encoding="utf-8")
    antes = tomllib.loads(_ESCRITO_POR_LOOT)

    assert ensure_loot_headless_settings(tmp_path, loot_version=VERSION, game=_entrada()) is (
        LootHeadlessSettingsAction.UPDATED
    )

    despues = tomllib.loads(settings.read_text(encoding="utf-8"))
    assert despues["games"][0] == antes["games"][0]
    esperado = {**antes["games"][1], "path": JUEGO, "local_path": PERFIL}
    assert despues["games"][1] == esperado
    lineas_antes = _ESCRITO_POR_LOOT.splitlines()
    lineas_despues = settings.read_text(encoding="utf-8").splitlines()
    distintas = [(a, d) for a, d in zip(lineas_antes, lineas_despues, strict=True) if a != d]
    assert [a.split(" =")[0] for a, _ in distintas] == ["local_path", "path"]


def test_juego_ausente_se_agrega_al_final_sin_tocar_las_otras(tmp_path: pathlib.Path) -> None:
    settings = tmp_path / "settings.toml"
    original = _ESCRITO_POR_LOOT.split("\n[[games]]\nfolder = 'Skyrim Special Edition'")[0]
    settings.write_text(original, encoding="utf-8")

    ensure_loot_headless_settings(tmp_path, loot_version=VERSION, game=_entrada())

    texto = settings.read_text(encoding="utf-8")
    assert texto.startswith(original)
    juegos = _games(settings)
    assert [juego["folder"] for juego in juegos] == ["Skyrim", "Skyrim Special Edition"]
    assert juegos[1]["path"] == JUEGO


@pytest.mark.parametrize(
    "contenido",
    [
        _ESCRITO_POR_LOOT + "\n[[games]]\nfolder = 'Skyrim Special Edition'\ngameId = 'Skyrim Special Edition'\n",
        _ESCRITO_POR_LOOT.replace("local_path = 'C:", "local_folder = 'x'\nlocal_path = 'C:"),
        "updateMasterlist = false\ngames = [{folder = 'Skyrim Special Edition', path = 'x'}]\n",
    ],
    ids=["folder_duplicado", "local_folder", "array_inline"],
)
def test_formas_ambiguas_fallan_cerrado_sin_pisar(tmp_path: pathlib.Path, contenido: str) -> None:
    settings = tmp_path / "settings.toml"
    settings.write_text(contenido, encoding="utf-8")
    tomllib.loads(contenido)  # TOML válido: lo que se prueba es la ambigüedad, no el parseo
    with pytest.raises(LootHeadlessSettingsError):
        ensure_loot_headless_settings(tmp_path, loot_version=VERSION, game=_entrada())
    assert settings.read_text(encoding="utf-8") == contenido


@pytest.mark.parametrize("ruta", ["G:\\con'comilla", "G:\\con\nsalto"], ids=["comilla", "salto"])
def test_rutas_no_representables_fallan_cerrado(tmp_path: pathlib.Path, ruta: str) -> None:
    with pytest.raises(LootHeadlessSettingsError, match="ruta"):
        ensure_loot_headless_settings(tmp_path, loot_version=VERSION, game=_entrada(path=ruta))
    assert not (tmp_path / "settings.toml").exists()


def test_sin_juego_la_politica_previa_no_cambia(tmp_path: pathlib.Path) -> None:
    ensure_loot_headless_settings(tmp_path, loot_version=VERSION)
    assert "games" not in tomllib.loads((tmp_path / "settings.toml").read_text(encoding="utf-8"))


def test_entrada_con_gameid_o_master_ajenos_tambien_se_corrige(tmp_path: pathlib.Path) -> None:
    # PR-Agent en #1054: no basta corregir las rutas si el tipo de juego es otro.
    settings = tmp_path / "settings.toml"
    original = _ESCRITO_POR_LOOT.replace("gameId = 'Skyrim Special Edition'", "gameId = 'Skyrim'").replace(
        "master = 'Skyrim.esm'\nmasterlistSource", "master = 'Otro.esm'\nmasterlistSource"
    )
    settings.write_text(original, encoding="utf-8")

    ensure_loot_headless_settings(tmp_path, loot_version=VERSION, game=_entrada())

    juego = _games(settings)[1]
    assert (juego["gameId"], juego["master"], juego["path"]) == ("Skyrim Special Edition", "Skyrim.esm", JUEGO)
