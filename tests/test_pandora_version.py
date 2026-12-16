"""Pandora sólo corre en una versión verificada en rig.

Por qué existe: Pandora 5.0.0-beta ignora ``--tesv``/``--output`` y escribe donde
diga su ``Settings.json`` (rig del 15/12/2026). El runner fija y verifica ese
archivo, pero eso vale para la versión medida: otra versión puede guardar su
configuración en otro lado, y entonces Pandora escribiría y BORRARÍA (lo listado
en su ``PreviousOutput.txt``) en una carpeta que Sky-Claw no protege. Antes de
lanzar, la versión del binario se lee de su recurso ``VERSIONINFO`` (sin
ejecutarlo) y tiene que estar en la lista verificada.
"""

from __future__ import annotations

import pathlib
from unittest.mock import AsyncMock, patch

import pytest

from sky_claw.local.tools.pandora_runner import PandoraConfig, PandoraExecutionError, PandoraRunner
from sky_claw.local.tools.pandora_version import (
    VERSIONES_VERIFICADAS,
    PandoraVersionNoVerificadaError,
    atestiguar_version_de_pandora,
)
from tests._loot_pe import pe_con_version


def _exe(tmp_path: pathlib.Path, contenido: bytes) -> pathlib.Path:
    exe = tmp_path / "Pandora" / "Pandora Behaviour Engine+.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(contenido)
    return exe


def test_versiones_verificadas_congeladas() -> None:
    """Agregar una versión exige pasarla por el rig: el cambio rompe este test a propósito."""
    assert set(VERSIONES_VERIFICADAS) == {(5, 0, 0, 0)}


def test_la_version_verificada_se_admite(tmp_path: pathlib.Path) -> None:
    # Pandora 5.0.0-beta declara FILEVERSION 5.0.0.0 y PRODUCTVERSION 0.0.0.0 (medido).
    exe = _exe(tmp_path, pe_con_version((5, 0, 0, 0), (0, 0, 0, 0)))

    assert atestiguar_version_de_pandora(exe) == (5, 0, 0, 0)


@pytest.mark.parametrize("version", [(4, 3, 1, 0), (5, 0, 1, 0), (5, 1, 0, 0), (6, 0, 0, 0)])
def test_una_version_no_verificada_se_rechaza_y_se_nombra(
    tmp_path: pathlib.Path, version: tuple[int, int, int, int]
) -> None:
    exe = _exe(tmp_path, pe_con_version(version))

    with pytest.raises(PandoraVersionNoVerificadaError, match=".".join(map(str, version))):
        atestiguar_version_de_pandora(exe)


@pytest.mark.parametrize(
    "contenido",
    [b"", b"MZ no es un PE", pe_con_version((5, 0, 0, 0), firma=0), pe_con_version((5, 0, 0, 0), idiomas=2)],
    ids=["vacio", "no_pe", "firma_rota", "recurso_ambiguo"],
)
def test_sin_version_legible_falla_cerrado(tmp_path: pathlib.Path, contenido: bytes) -> None:
    exe = _exe(tmp_path, contenido)

    with pytest.raises(PandoraVersionNoVerificadaError):
        atestiguar_version_de_pandora(exe)


def test_exe_inexistente_falla_cerrado(tmp_path: pathlib.Path) -> None:
    with pytest.raises(PandoraVersionNoVerificadaError):
        atestiguar_version_de_pandora(tmp_path / "no_existe.exe")


async def test_el_runner_no_toca_nada_ni_lanza_con_una_version_no_verificada(tmp_path: pathlib.Path) -> None:
    """El chequeo va ANTES de fijar ``Settings.json`` y de crear la salida."""
    game = tmp_path / "Skyrim"
    game.mkdir()
    exe = _exe(tmp_path, pe_con_version((6, 0, 0, 0)))
    runner = PandoraRunner(PandoraConfig(pandora_exe=exe, game_path=game))
    run_capture = AsyncMock(return_value=(b"", b"", 0))

    with (
        patch("sky_claw.local.tools.pandora_runner.run_capture", run_capture),
        pytest.raises(PandoraExecutionError, match=r"6\.0\.0\.0"),
    ):
        await runner.run_pandora()

    run_capture.assert_not_awaited()
    assert not (exe.parent / "Settings.json").exists()
    assert not (game / "Pandora_Output").exists()


async def test_el_runner_lanza_con_la_version_verificada(tmp_path: pathlib.Path) -> None:
    game = tmp_path / "Skyrim"
    game.mkdir()
    exe = _exe(tmp_path, pe_con_version((5, 0, 0, 0), (0, 0, 0, 0)))
    runner = PandoraRunner(PandoraConfig(pandora_exe=exe, game_path=game))
    run_capture = AsyncMock(return_value=(b"", b"", 0))

    with patch("sky_claw.local.tools.pandora_runner.run_capture", run_capture):
        resultado = await runner.run_pandora()

    run_capture.assert_awaited_once()
    assert resultado.success is True
