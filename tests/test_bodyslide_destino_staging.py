"""BodySlide 2d-2c-2a: el destino de la corrida es el staging de 2d-1.

Propiedad del mecanismo: *el destino de BodySlide solo queda confinado si TODOS los caminos que lo
validan aceptan el MISMO staging, derivado de la misma fuente*. Hay dos validadores del destino: el
runner (camino standalone, y el que siembra ``OutputDataPath``) y el worker VFS (camino brokered,
que reconstruye el argv sin confiar en rutas del IPC). Si solo uno aceptara el staging, el otro
seguiría escribiendo en la carpeta legacy o fallaría siempre.

- El staging se deriva en UN solo lugar (``bodyslide_staging.salida_de_corrida``): lo usan
  ``crear_staging`` y el worker. El worker la recalcula con el ``mods_dir`` de su manifiesto y el
  ``run_id`` del payload (decisión del propietario, 2026-12-03): nunca acepta la ruta recibida.
- Sin staging, el runner aislado conserva el destino legacy; el servicio siempre lo pasa.
- El censo de validadores del destino se congela por AST: uno nuevo rompe el ancla hasta tener su
  receta acá.

Diseño: ``docs/design/specs/2026-11-23-bodyslide-pr2-concepts-brief.md`` §13.7.
"""

from __future__ import annotations

import ast
import hashlib
import pathlib
from typing import Any
from unittest.mock import patch

import pytest

from sky_claw.local.mo2.brokered_bodyslide import BrokeredBodySlideLanzador
from sky_claw.local.mo2.vfs_attestation import build_attestation_challenge
from sky_claw.local.mo2.vfs_contracts import VFS_PROTOCOL_VERSION, VfsJob, VfsJobResult
from sky_claw.local.mo2.vfs_manifest import VfsWorkerManifest
from sky_claw.local.mo2.vfs_worker import _bodyslide_handler
from sky_claw.local.tools.bodyslide_headless import ManifiestoArtefactos, construir_argv
from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal
from sky_claw.local.tools.bodyslide_lanzador import PedidoDeLanzamiento, SalidaDelLanzamiento
from sky_claw.local.tools.bodyslide_runner import BodySlideConfig, BodySlideRunner
from sky_claw.local.tools.bodyslide_staging import (
    StagingNoAdmitidoError,
    crear_staging,
    salida_de_corrida,
)
from sky_claw.local.tools.output_targets import bodyslide_output_target

RAIZ = pathlib.Path(__file__).resolve().parents[1]
RUN_ID = "0123456789abcdef0123456789abcdef"
OTRO_RUN_ID = "fedcba9876543210fedcba9876543210"
EXE_BYTES = b"MZ BodySlide de prueba"
_CONFIG = "<Config>\n  <TargetGame>4</TargetGame>\n  <ProjectPath>/mis/proyectos</ProjectPath>\n</Config>\n"
_APP = "<BodySlideConfig><SelectedPreset>Viejo</SelectedPreset></BodySlideConfig>\n"
_MANIFIESTO = ManifiestoArtefactos(
    nif_requeridos=1, nif_rutas=frozenset({"meshes/cuerpo.nif"}), verificado=True, procedencia="fixture"
)


def _sha(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


# --------------------------------------------------------------------- derivación única


def test_crear_staging_y_la_derivacion_pura_coinciden(tmp_path: pathlib.Path) -> None:
    mods = tmp_path / "MO2" / "mods"
    mods.mkdir(parents=True)

    staging = crear_staging(mods, RUN_ID, endurecer=lambda _p: None)

    assert staging.salida == salida_de_corrida(mods, RUN_ID)
    assert staging.corrida == salida_de_corrida(mods, RUN_ID).parent


@pytest.mark.parametrize("run_id", ["", "abc", RUN_ID.upper(), RUN_ID + "0", "../" + RUN_ID[3:], 7])
def test_la_derivacion_rechaza_un_run_id_mal_formado(tmp_path: pathlib.Path, run_id: Any) -> None:
    with pytest.raises(StagingNoAdmitidoError):
        salida_de_corrida(tmp_path / "mods", run_id)


def test_la_derivacion_rechaza_traversal_en_mods_dir(tmp_path: pathlib.Path) -> None:
    with pytest.raises(StagingNoAdmitidoError):
        salida_de_corrida(tmp_path / "alias" / ".." / "mods", RUN_ID)


# --------------------------------------------------------------------- runner


class _LanzadorQueEscribe:
    """Lanzador de prueba: deja una malla en el destino pedido y termina bien."""

    def __init__(self, exe: pathlib.Path) -> None:
        self.exe = exe
        self.pedidos: list[PedidoDeLanzamiento] = []
        self.config_durante: str = ""

    def rutas_del_log(self, exe: pathlib.Path) -> tuple[pathlib.Path, ...]:
        # Contrato del lanzador: este falso escribe el log al lado del exe, como el standalone.
        return (exe.parent / "Log_BS.txt",)

    async def lanzar(self, pedido: PedidoDeLanzamiento) -> SalidaDelLanzamiento:
        self.pedidos.append(pedido)
        self.config_durante = (self.exe.parent / "Config.xml").read_text(encoding="utf-8")
        malla = pathlib.Path(pedido.target) / "meshes" / "cuerpo.nif"
        malla.parent.mkdir(parents=True, exist_ok=True)
        malla.write_bytes(b"\x00")
        (self.exe.parent / "Log_BS.txt").write_text("[#Log]\nAll sets processed successfully!\n", encoding="utf-8")
        return SalidaDelLanzamiento(stdout=b"", stderr=b"", return_code=0)


def _runner(tmp_path: pathlib.Path) -> tuple[BodySlideRunner, _LanzadorQueEscribe]:
    exe = tmp_path / "BodySlide" / "BodySlide.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    (exe.parent / "Config.xml").write_text(_CONFIG, encoding="utf-8")
    (exe.parent / "BodySlide.xml").write_text(_APP, encoding="utf-8")
    (tmp_path / "game" / "Data").mkdir(parents=True, exist_ok=True)
    lanzador = _LanzadorQueEscribe(exe)
    runner = BodySlideRunner(
        BodySlideConfig(
            bodyslide_exe=exe,
            game_path=tmp_path / "game",
            quiet_verified=True,
            expected_target_game=4,
            almacen_de_journal=AlmacenDeJournal(tmp_path / "state" / "bodyslide_journal", endurecer=lambda _p: None),
            lanzador=lanzador,
        )
    )
    return runner, lanzador


def _staging(tmp_path: pathlib.Path, run_id: str = RUN_ID) -> Any:
    mods = tmp_path / "MO2" / "mods"
    mods.mkdir(parents=True, exist_ok=True)
    return crear_staging(mods, run_id, endurecer=lambda _p: None)


async def test_con_staging_el_runner_escribe_en_el_staging_y_siembra_su_ruta(tmp_path: pathlib.Path) -> None:
    # Arrange
    runner, lanzador = _runner(tmp_path)
    staging = _staging(tmp_path)

    # Act
    with patch("sky_claw.local.tools.bodyslide_journal.identidad_de_maquina", return_value="maquina-de-prueba"):
        resultado = await runner.run_batch(
            "CBBE", str(staging.salida), manifest=_MANIFIESTO, preset="Zeroed", preset_verified=True, staging=staging
        )

    # Assert
    assert resultado.estado == "SUCCESS", resultado.message
    (pedido,) = lanzador.pedidos
    assert pedido.target == str(staging.salida)
    assert pedido.run_id == RUN_ID
    assert pedido.argv == tuple(
        construir_argv(
            str(runner.config.bodyslide_exe),
            "CBBE",
            str(staging.salida),
            preset="Zeroed",
            preset_verified=True,
            build_morphs=True,
            quiet_verified=True,
            stage_root=str(staging.salida),
        )
    )
    assert str(staging.salida) in lanzador.config_durante, "OutputDataPath tiene que apuntar al staging"
    assert (staging.salida / "meshes" / "cuerpo.nif").is_file()
    legacy = bodyslide_output_target(game=tmp_path / "game", group="CBBE")
    assert legacy is not None and not legacy.exists(), "con staging la carpeta legacy no se toca"


@pytest.mark.parametrize(
    "destino",
    [
        pytest.param("legacy", id="carpeta-legacy-del-grupo"),
        pytest.param("otra-corrida", id="staging-de-otra-corrida"),
        pytest.param("subcarpeta", id="subcarpeta-del-staging"),
        pytest.param("corrida", id="carpeta-de-la-corrida"),
    ],
)
async def test_con_staging_un_destino_que_no_es_su_salida_no_lanza(tmp_path: pathlib.Path, destino: str) -> None:
    runner, lanzador = _runner(tmp_path)
    staging = _staging(tmp_path)
    rutas = {
        "legacy": bodyslide_output_target(game=tmp_path / "game", group="CBBE"),
        "otra-corrida": salida_de_corrida(tmp_path / "MO2" / "mods", OTRO_RUN_ID),
        "subcarpeta": staging.salida / "meshes",
        "corrida": staging.corrida,
    }

    resultado = await runner.run_batch(
        "CBBE", str(rutas[destino]), manifest=_MANIFIESTO, preset="Zeroed", preset_verified=True, staging=staging
    )

    assert resultado.estado == "ARGS_INVALID"
    assert lanzador.pedidos == []
    assert (runner.config.bodyslide_exe.parent / "Config.xml").read_text(encoding="utf-8") == _CONFIG


async def test_sin_staging_el_destino_legacy_no_cambia(tmp_path: pathlib.Path) -> None:
    runner, lanzador = _runner(tmp_path)
    legacy = bodyslide_output_target(game=tmp_path / "game", group="CBBE")
    assert legacy is not None
    legacy.mkdir(parents=True)

    with patch("sky_claw.local.tools.bodyslide_journal.identidad_de_maquina", return_value="maquina-de-prueba"):
        resultado = await runner.run_batch(
            "CBBE", str(legacy), manifest=_MANIFIESTO, preset="Zeroed", preset_verified=True
        )

    assert resultado.estado == "SUCCESS", resultado.message
    (pedido,) = lanzador.pedidos
    assert pedido.target == str(legacy)
    assert pedido.run_id is None


# --------------------------------------------------------------------- worker VFS


def _escenario(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    mo2 = tmp_path / "MO2"
    perfil = mo2 / "profiles" / "Default"
    mod = mo2 / "mods" / "CanaryMod"
    juego = tmp_path / "Skyrim"
    data_fisico = juego / "Data"
    for carpeta in (perfil, mod, data_fisico):
        carpeta.mkdir(parents=True)
    (perfil / "modlist.txt").write_text("+CanaryMod\n", encoding="utf-8-sig")
    (perfil / "plugins.txt").write_text("", encoding="utf-8")
    (mod / "canary.txt").write_bytes(b"canary-bodyslide")
    exe = data_fisico / "CalienteTools" / "BodySlide" / "BodySlide x64.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(EXE_BYTES)
    return {"mo2": mo2, "mods": mo2 / "mods", "juego": juego, "data": data_fisico, "exe": exe}


def _manifiesto(rutas: dict[str, pathlib.Path], *, target: pathlib.Path, run_id: Any = RUN_ID) -> VfsWorkerManifest:
    payload: dict[str, Any] = {
        "bodyslide_exe": str(rutas["exe"]),
        "exe_sha256": _sha(EXE_BYTES),
        "group": "CBBE",
        "target": str(target),
        "run_id": run_id,
        "preset": "Zeroed Sliders",
        "preset_verified": True,
        "build_morphs": True,
        "quiet_verified": True,
        "expected_plugins": [],
    }
    challenge = build_attestation_challenge(mo2_root=rutas["mo2"], profile="Default", physical_data_dir=rutas["data"])
    job = VfsJob.create(
        instance_id="portable-main",
        profile="Default",
        tool_id="bodyslide",
        payload=payload,
        timeout_seconds=60.0,
        expected_fingerprint=challenge.profile_fingerprint,
        mutation_targets=(target,),
    )
    return VfsWorkerManifest(
        protocol_version=VFS_PROTOCOL_VERSION,
        job=job,
        challenge=challenge,
        mo2_root=rutas["mo2"],
        virtual_data_dir=rutas["data"],
        descriptor_path=rutas["mo2"] / "descriptor.json",
    )


class _RunCaptureFalso:
    def __init__(self) -> None:
        self.llamadas: list[list[str]] = []

    async def __call__(self, argv: list[str], **_kwargs: Any) -> tuple[bytes, bytes, int]:
        self.llamadas.append(argv)
        return (b"", b"", 0)


async def test_el_worker_acepta_el_staging_que_deriva_el_mismo(tmp_path: pathlib.Path) -> None:
    rutas = _escenario(tmp_path)
    esperado = salida_de_corrida(rutas["mods"], RUN_ID)
    falso = _RunCaptureFalso()

    with patch("sky_claw.local.mo2.vfs_worker._capturar_en_el_job_del_worker", falso):
        ejecucion = await _bodyslide_handler(_manifiesto(rutas, target=esperado))

    assert ejecucion.success is True, ejecucion.message
    (argv,) = falso.llamadas
    assert argv == construir_argv(
        str(rutas["exe"]),
        "CBBE",
        str(esperado),
        preset="Zeroed Sliders",
        preset_verified=True,
        build_morphs=True,
        quiet_verified=True,
        stage_root=str(esperado),
    )


@pytest.mark.parametrize(
    "destino",
    [
        pytest.param("legacy", id="carpeta-legacy-del-grupo"),
        pytest.param("otra-corrida", id="staging-de-otra-corrida"),
        pytest.param("subcarpeta", id="subcarpeta-del-staging"),
        pytest.param("otro-mods", id="staging-de-otro-mods-dir"),
    ],
)
async def test_el_worker_no_lanza_un_destino_que_no_derivo(tmp_path: pathlib.Path, destino: str) -> None:
    """La ruta coincide con mutation_targets, pero no es la que el worker deriva: no se lanza."""
    rutas = _escenario(tmp_path)
    objetivos = {
        "legacy": bodyslide_output_target(game=rutas["juego"], group="CBBE"),
        "otra-corrida": salida_de_corrida(rutas["mods"], OTRO_RUN_ID),
        "subcarpeta": salida_de_corrida(rutas["mods"], RUN_ID) / "meshes",
        "otro-mods": salida_de_corrida(tmp_path / "otro" / "mods", RUN_ID),
    }
    objetivo = objetivos[destino]
    assert objetivo is not None
    falso = _RunCaptureFalso()

    with patch("sky_claw.local.mo2.vfs_worker._capturar_en_el_job_del_worker", falso):
        ejecucion = await _bodyslide_handler(_manifiesto(rutas, target=objetivo))

    assert ejecucion.success is False
    assert ejecucion.tool_result == {"bodyslide_failure_kind": "args_invalid"}
    assert falso.llamadas == []


async def test_el_worker_no_lanza_si_el_staging_atraviesa_un_enlace(tmp_path: pathlib.Path) -> None:
    """Review PR-Agent #1065: la ruta derivada coincide léxicamente, pero ``.skyclaw`` es un enlace que
    desvía la salida a otra carpeta. Hermano del exe: el worker no confía en el IPC y rechaza el destino
    que atraviesa un enlace, igual que ya hacía con el ejecutable."""
    rutas = _escenario(tmp_path)
    afuera = tmp_path / "afuera"
    afuera.mkdir()
    try:
        (rutas["mo2"] / ".skyclaw").symlink_to(afuera, target_is_directory=True)
    except OSError:
        pytest.skip("la plataforma no permite crear enlaces simbólicos")
    falso = _RunCaptureFalso()

    with (
        patch("sky_claw.local.mo2.vfs_worker._capturar_en_el_job_del_worker", falso),
        pytest.raises(ValueError, match="enlace|link"),
    ):
        await _bodyslide_handler(_manifiesto(rutas, target=salida_de_corrida(rutas["mods"], RUN_ID)))

    assert falso.llamadas == []


@pytest.mark.parametrize("run_id", ["", "abc", RUN_ID.upper(), None, 3])
async def test_el_worker_rechaza_un_run_id_mal_formado(tmp_path: pathlib.Path, run_id: Any) -> None:
    rutas = _escenario(tmp_path)
    falso = _RunCaptureFalso()

    with patch("sky_claw.local.mo2.vfs_worker._capturar_en_el_job_del_worker", falso), pytest.raises(ValueError):
        await _bodyslide_handler(_manifiesto(rutas, target=salida_de_corrida(rutas["mods"], RUN_ID), run_id=run_id))

    assert falso.llamadas == []


# --------------------------------------------------------------------- lanzador brokered


class _BrokerFalso:
    def __init__(self) -> None:
        self.jobs: list[VfsJob] = []

    async def submit(self, job: VfsJob, **_kwargs: Any) -> VfsJobResult:
        self.jobs.append(job)
        return VfsJobResult(
            protocol_version=VFS_PROTOCOL_VERSION,
            job_id="job-1",
            success=True,
            message="",
            exit_code=0,
            stdout="",
            stderr="",
            outputs=(),
            rollback_state="not_required",
            attestation=None,
            tool_result={"return_code": 0},
        )


def _lanzador_brokered(rutas: dict[str, pathlib.Path], broker: _BrokerFalso) -> BrokeredBodySlideLanzador:
    return BrokeredBodySlideLanzador(
        broker=broker,
        instance_id="portable-main",
        profile="Default",
        data_root=rutas["mo2"],
        mods_dir=rutas["mods"],
        install_root=rutas["mo2"],
        virtual_data_dir=rutas["data"],
    )


def _pedido(rutas: dict[str, pathlib.Path], *, target: pathlib.Path, run_id: str | None) -> PedidoDeLanzamiento:
    return PedidoDeLanzamiento(
        argv=("BodySlide x64.exe",),
        exe=rutas["exe"],
        cwd=rutas["juego"],
        timeout=60.0,
        group="CBBE",
        target=str(target),
        preset=None,
        preset_verified=False,
        build_morphs=True,
        quiet_verified=True,
        run_id=run_id,
    )


async def test_el_lanzador_brokered_manda_el_run_id_del_staging(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sky_claw.local.mo2.brokered_bodyslide.es_hash_atestiguado", lambda _sha: True)
    rutas = _escenario(tmp_path)
    broker = _BrokerFalso()
    salida = salida_de_corrida(rutas["mods"], RUN_ID)

    await _lanzador_brokered(rutas, broker).lanzar(_pedido(rutas, target=salida, run_id=RUN_ID))

    (job,) = broker.jobs
    assert job.payload["run_id"] == RUN_ID
    assert job.payload["target"] == str(salida)


async def test_el_lanzador_brokered_sin_staging_no_llega_al_broker(tmp_path: pathlib.Path) -> None:
    """Brokered solo existe con la barrera alta, y con la barrera alta el destino es el staging."""
    rutas = _escenario(tmp_path)
    broker = _BrokerFalso()
    legacy = bodyslide_output_target(game=rutas["juego"], group="CBBE")
    assert legacy is not None

    with pytest.raises(RuntimeError, match="staging"):
        await _lanzador_brokered(rutas, broker).lanzar(_pedido(rutas, target=legacy, run_id=None))

    assert broker.jobs == []


# --------------------------------------------------------------------- censo de validadores


def _modulos_que_llaman(funcion: str) -> set[str]:
    encontrados: set[str] = set()
    for ruta in sorted((RAIZ / "sky_claw").rglob("*.py")):
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.Call):
                llamado = nodo.func
                nombre = llamado.attr if isinstance(llamado, ast.Attribute) else getattr(llamado, "id", None)
                if nombre == funcion:
                    encontrados.add(ruta.relative_to(RAIZ).as_posix())
    return encontrados


#: Validador del destino → test de comportamiento en modo staging. Igualdad literal con el censo.
RECETAS_DE_VALIDADORES: dict[str, str] = {
    "sky_claw/local/tools/bodyslide_runner.py": "test_con_staging_un_destino_que_no_es_su_salida_no_lanza",
    "sky_claw/local/mo2/vfs_worker.py": "test_el_worker_no_lanza_un_destino_que_no_derivo",
}


def test_todo_validador_del_destino_tiene_su_receta_en_modo_staging() -> None:
    assert _modulos_que_llaman("exigir_destino_canonico") == set(RECETAS_DE_VALIDADORES)
    for receta in RECETAS_DE_VALIDADORES.values():
        assert receta in globals(), receta


def test_la_salida_del_staging_se_deriva_en_un_solo_lugar() -> None:
    """Quien arma la ruta del staging pasa por ``salida_de_corrida`` (crear_staging y el worker)."""
    assert _modulos_que_llaman("salida_de_corrida") == {
        "sky_claw/local/tools/bodyslide_staging.py",
        "sky_claw/local/mo2/vfs_worker.py",
    }
