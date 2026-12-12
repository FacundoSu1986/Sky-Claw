"""4c-1c (2/2) — el runner siembra BuildSelection.xml con los ganadores del plan (D-N5).

- con un plan de selección, la corrida compone el BuildSelection del operador + los ganadores, lo
  journalea como siembra y BodySlide ve ESOS bytes al spawn; al terminar se restaura el original;
- un BuildSelection del operador ilegible ⇒ PRECONDITION_FAILED sin spawn ni mutación;
- un cambio del BuildSelection entre la composición y el snapshot del journal ⇒
  CONCURRENT_MODIFICATION sin spawn (hermano del CR-8 de Config.xml);
- el manifiesto que se evalúa lleva la huella sha256 de lo sembrado.
"""

from __future__ import annotations

import hashlib
import pathlib
from unittest.mock import AsyncMock, patch

import pytest

from sky_claw.local.tools.bodyslide_headless import ManifiestoArtefactos
from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal, identidad_de_instancia
from sky_claw.local.tools.bodyslide_runner import BodySlideConfig, BodySlideRunner
from sky_claw.local.tools.bodyslide_seleccion import PlanDeSeleccion, componer_build_selection

_CONFIG = "<Config>\n  <TargetGame>4</TargetGame>\n</Config>\n"
_CLAVE = "meshes/cbbe\\body"
_ORIGINAL = (
    b'<?xml version="1.0"?>\n<BuildSelection><OutputChoice path="x\\y" choice="Viejo"/>'
    b'<ZapChoice project="P" zap="Z" choice="1"/></BuildSelection>\n'
)
_PLAN = PlanDeSeleccion(
    ganadores={_CLAVE: "CBBE Body"},
    output_choices=((_CLAVE, "CBBE Body"),),
    nif=("meshes/cbbe/body_0.nif",),
)
_MANIFIESTO = ManifiestoArtefactos(
    nif_requeridos=1,
    nif_rutas=frozenset({"meshes/cbbe/body_0.nif"}),
    verificado=True,
    procedencia="fixture",
    ganadores=((_CLAVE, "CBBE Body"),),
)


def _runner(tmp_path: pathlib.Path, build_selection: bytes | None = _ORIGINAL) -> BodySlideRunner:
    exe = tmp_path / "BodySlide" / "BodySlide.exe"
    exe.parent.mkdir(parents=True)
    (exe.parent / "Config.xml").write_text(_CONFIG, encoding="utf-8")
    if build_selection is not None:
        (exe.parent / "BuildSelection.xml").write_bytes(build_selection)
    return BodySlideRunner(
        BodySlideConfig(
            bodyslide_exe=exe,
            game_path=tmp_path / "game",
            quiet_verified=True,
            expected_target_game=4,
            almacen_de_journal=AlmacenDeJournal(tmp_path / "state" / "j", endurecer=lambda _p: None),
        )
    )


def _destino(tmp_path: pathlib.Path) -> pathlib.Path:
    destino = tmp_path / "game" / "BodySlide_Output" / "CBBE"
    destino.mkdir(parents=True)
    return destino


async def test_la_corrida_siembra_los_ganadores_y_restaura_el_original(tmp_path: pathlib.Path) -> None:
    # Arrange
    runner = _runner(tmp_path)
    exe_dir = runner.config.bodyslide_exe.parent
    destino = _destino(tmp_path)
    esperado = componer_build_selection(_PLAN, _ORIGINAL)
    visto: dict[str, bytes] = {}

    def _efecto(*_a: object, **_k: object) -> tuple[bytes, bytes, int]:
        visto["build_selection"] = (exe_dir / "BuildSelection.xml").read_bytes()
        (destino / "meshes" / "cbbe").mkdir(parents=True)
        (destino / "meshes" / "cbbe" / "body_0.nif").write_bytes(b"\x00")
        (exe_dir / "Log_BS.txt").write_text(
            "[#Log]\nCommand-line build applied saved BuildSelection for output "
            f"'{_CLAVE}': selected 'CBBE Body', skipped 1 conflicting choice(s).\n",
            encoding="utf-8",
        )
        return (b"", b"", 0)

    evaluado: list[ManifiestoArtefactos | None] = []
    from sky_claw.local.tools import bodyslide_runner as mod

    real = mod.evaluar_veredicto

    def _espiar(evidencia, manifiesto):  # type: ignore[no-untyped-def]
        evaluado.append(manifiesto)
        return real(evidencia, manifiesto)

    # Act
    with (
        patch.object(mod, "run_capture", AsyncMock(side_effect=_efecto)),
        patch.object(mod, "evaluar_veredicto", _espiar),
    ):
        resultado = await runner.run_batch(
            "CBBE", str(destino), manifest=_MANIFIESTO, preset="Zeroed", preset_verified=True, seleccion=_PLAN
        )

    # Assert
    assert resultado.success, resultado.message
    assert visto["build_selection"] == esperado
    assert (exe_dir / "BuildSelection.xml").read_bytes() == _ORIGINAL
    assert evaluado and evaluado[0] is not None
    assert evaluado[0].build_selection_sha256 == hashlib.sha256(esperado).hexdigest()


async def test_build_selection_ilegible_no_lanza_ni_muta(tmp_path: pathlib.Path) -> None:
    runner = _runner(tmp_path, build_selection=b"<Otra/>")
    run_capture = AsyncMock()
    with patch("sky_claw.local.tools.bodyslide_runner.run_capture", run_capture):
        resultado = await runner.run_batch("CBBE", str(_destino(tmp_path)), manifest=_MANIFIESTO, seleccion=_PLAN)
    assert resultado.estado == "PRECONDITION_FAILED"
    assert run_capture.await_count == 0
    assert (runner.config.bodyslide_exe.parent / "BuildSelection.xml").read_bytes() == b"<Otra/>"


async def test_sin_build_selection_previo_se_siembra_desde_cero(tmp_path: pathlib.Path) -> None:
    runner = _runner(tmp_path, build_selection=None)
    exe_dir = runner.config.bodyslide_exe.parent
    visto: dict[str, bytes] = {}

    def _efecto(*_a: object, **_k: object) -> tuple[bytes, bytes, int]:
        visto["bs"] = (exe_dir / "BuildSelection.xml").read_bytes()
        return (b"", b"", 0)

    with patch("sky_claw.local.tools.bodyslide_runner.run_capture", AsyncMock(side_effect=_efecto)):
        await runner.run_batch("CBBE", str(_destino(tmp_path)), manifest=_MANIFIESTO, seleccion=_PLAN)
    assert visto["bs"] == componer_build_selection(_PLAN, None)
    assert not (exe_dir / "BuildSelection.xml").exists()


async def test_build_selection_cambiado_antes_del_snapshot_no_siembra(tmp_path: pathlib.Path) -> None:
    from sky_claw.local.tools import bodyslide_runner as mod

    runner = _runner(tmp_path)
    exe_dir = runner.config.bodyslide_exe.parent
    real = mod.componer_build_selection
    llamadas = [0]

    def _con_edicion(plan, original):  # type: ignore[no-untyped-def]
        compuesto = real(plan, original)
        llamadas[0] += 1
        if llamadas[0] == 1:
            (exe_dir / "BuildSelection.xml").write_bytes(_ORIGINAL.replace(b'choice="1"', b'choice="0"'))
        return compuesto

    run_capture = AsyncMock()
    with patch.object(mod, "componer_build_selection", _con_edicion), patch.object(mod, "run_capture", run_capture):
        resultado = await runner.run_batch("CBBE", str(_destino(tmp_path)), manifest=_MANIFIESTO, seleccion=_PLAN)
    assert resultado.estado == "CONCURRENT_MODIFICATION"
    assert run_capture.await_count == 0
    # El operador tocó un zap (que la composición copia): su edición sobrevive y no se siembra.
    assert b'choice="0"' in (exe_dir / "BuildSelection.xml").read_bytes()


async def test_cancelar_la_recomposicion_cierra_el_journal_sin_mutar(tmp_path: pathlib.Path) -> None:
    # Review CodeRabbit #1161: una cancelación tras el snapshot no deja el journal PREPARADO.
    import asyncio

    from sky_claw.local.tools import bodyslide_runner as mod

    runner = _runner(tmp_path)
    real = mod._componer_seleccion
    llamadas = [0]

    def _cancela_la_segunda(exe_dir, plan):  # type: ignore[no-untyped-def]
        llamadas[0] += 1
        if llamadas[0] == 2:
            raise asyncio.CancelledError
        return real(exe_dir, plan)

    run_capture = AsyncMock()
    with (
        patch.object(mod, "_componer_seleccion", _cancela_la_segunda),
        patch.object(mod, "run_capture", run_capture),
        pytest.raises(asyncio.CancelledError),
    ):
        await runner.run_batch("CBBE", str(_destino(tmp_path)), manifest=_MANIFIESTO, seleccion=_PLAN)
    assert run_capture.await_count == 0
    assert (runner.config.bodyslide_exe.parent / "BuildSelection.xml").read_bytes() == _ORIGINAL
    almacen = runner.config.almacen_de_journal
    assert almacen is not None
    assert not almacen.ruta_de(identidad_de_instancia(runner.config.bodyslide_exe.parent)).exists()


@pytest.mark.parametrize("archivo", ["BuildSelection.xml", "Config.xml"])
async def test_un_cambio_tras_el_snapshot_no_bloquea_la_proxima_corrida(tmp_path: pathlib.Path, archivo: str) -> None:
    # Review CodeRabbit #1161: se aborta sin sembrar, la edición ajena queda y el journal se cierra.
    from sky_claw.local.tools import bodyslide_runner as mod

    runner = _runner(tmp_path)
    exe_dir = runner.config.bodyslide_exe.parent
    ajeno = (
        _ORIGINAL.replace(b'choice="1"', b'choice="0"')
        if archivo == "BuildSelection.xml"
        else _CONFIG.replace("</Config>", "  <Ajeno>1</Ajeno>\n</Config>").encode()
    )
    real = mod.iniciar_transaccion

    def _editar_tras_el_snapshot(**kwargs):  # type: ignore[no-untyped-def]
        tx = real(**kwargs)
        (exe_dir / archivo).write_bytes(ajeno)
        return tx

    run_capture = AsyncMock()
    with (
        patch.object(mod, "iniciar_transaccion", _editar_tras_el_snapshot),
        patch.object(mod, "run_capture", run_capture),
    ):
        resultado = await runner.run_batch("CBBE", str(_destino(tmp_path)), manifest=_MANIFIESTO, seleccion=_PLAN)

    assert resultado.estado == "CONCURRENT_MODIFICATION"
    assert run_capture.await_count == 0
    assert (exe_dir / archivo).read_bytes() == ajeno
    almacen = runner.config.almacen_de_journal
    assert almacen is not None
    assert not almacen.ruta_de(identidad_de_instancia(exe_dir)).exists()
