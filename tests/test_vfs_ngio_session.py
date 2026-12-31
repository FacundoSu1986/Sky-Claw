"""Contrato de admisión del arranque NGIO bajo el broker."""

import dataclasses
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local.mo2 import vfs_worker
from sky_claw.local.mo2.vfs import MO2Controller
from sky_claw.local.mo2.vfs_contracts import NGIO_BROKERED_UNAVAILABLE, VfsJob, VfsProtocolError


def _job(payload, mutation_targets=()):
    return VfsJob.create(
        instance_id="instancia",
        profile="NGIO_Smoke",
        tool_id="ngio",
        payload=payload,
        timeout_seconds=60,
        expected_fingerprint="a" * 64,
        mutation_targets=mutation_targets,
    )


def test_ngio_admite_arranque_sin_una_linea_de_comandos():
    assert _job({}).tool_id == "ngio"


def test_el_interruptor_de_la_atribucion_lo_leen_solo_el_broker_y_el_worker():
    """Quien prepara o aprueba le pregunta al broker (``admite_ngio``): una copia del literal quedaría vieja al apagarlo."""
    import ast
    import pathlib

    raiz = pathlib.Path(vfs_worker.__file__).resolve().parents[2]
    lectores = {
        archivo.relative_to(raiz).as_posix()
        for archivo in raiz.rglob("*.py")
        if "ATRIBUCION_DE_SKYRIM_VERIFICADA" in (fuente := archivo.read_text(encoding="utf-8"))
        and any(
            isinstance(nodo, ast.Name) and nodo.id == "ATRIBUCION_DE_SKYRIM_VERIFICADA"
            for nodo in ast.walk(ast.parse(fuente))
        )
    }
    assert lectores == {"local/mo2/vfs_contracts.py", "local/mo2/vfs_broker.py", "local/mo2/vfs_worker.py"}


async def test_con_la_atribucion_acreditada_el_servicio_no_rechaza_por_ngio(tmp_path):
    """El positivo del corte: el mismo servicio, con el broker real, ya no responde que NGIO no está disponible."""
    from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker
    from sky_claw.local.tools.grass_cache_runner import bloqueo_ngio
    from sky_claw.local.tools.grass_cache_service import GrassCacheService

    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path)
    assert bloqueo_ngio(broker) is None
    servicio = GrassCacheService(lock_manager=Mock(), snapshot_manager=Mock(), vfs_broker=broker)
    assert servicio.rechazo_de_generacion() is None


@pytest.fixture(params=["late_assign_v1", "job_list_v1"])
async def broker_sin_atribucion_ngio(tmp_path, monkeypatch, request):
    """Admisión real y transporte simulado, con el interruptor apagado. Ni siquiera se debe preparar un launch."""
    from sky_claw.local.mo2 import vfs_broker
    from sky_claw.local.mo2.vfs_broker import VfsBrokerError, VfsExecutionBroker, job_no_remitido

    monkeypatch.setattr(vfs_broker, "ATRIBUCION_DE_SKYRIM_VERIFICADA", False)
    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path)
    monkeypatch.setattr(broker, "_server", Mock())
    monkeypatch.setattr(broker, "_bridge_launch_provider", request.param)
    preparar = AsyncMock(side_effect=AssertionError("Se intentó lanzar un worker"))
    monkeypatch.setattr(broker, "_preparar_y_registrar_job", preparar)
    job = _job({})
    challenge = SimpleNamespace(profile=job.profile, profile_fingerprint=job.expected_fingerprint)
    with pytest.raises(VfsBrokerError) as error:
        await broker.open_session(job, challenge=challenge, mo2_root=tmp_path, virtual_data_dir=tmp_path / "Data")
    assert job_no_remitido(error.value)
    assert str(error.value) == NGIO_BROKERED_UNAVAILABLE
    monkeypatch.setattr(broker, "wait_until_ready", AsyncMock())
    monkeypatch.setattr(broker, "submit", AsyncMock(wraps=broker.submit))
    monkeypatch.setattr(broker, "open_session", AsyncMock(wraps=broker.open_session))
    yield broker
    broker.wait_until_ready.assert_not_awaited()
    broker.submit.assert_not_awaited()
    broker.open_session.assert_not_awaited()
    preparar.assert_not_awaited()


async def test_generacion_ngio_rechaza_antes_de_aprobar_o_preparar_el_perfil(broker_sin_atribucion_ngio):
    from sky_claw.app.orchestrator.tool_dispatcher import build_orchestration_dispatcher
    from sky_claw.app.orchestrator.tool_strategies.middleware import HitlGateMiddleware
    from sky_claw.app.security.hitl import Decision
    from sky_claw.local.tools.grass_cache_service import GrassCacheService
    from tests._orchestration_dispatcher_dependencies import crear_dependencias_dispatcher

    deps = Mock(return_value=None)
    runner = Mock()
    servicio = GrassCacheService(
        lock_manager=Mock(),
        snapshot_manager=Mock(),
        runtime_deps_provider=deps,
        runner_factory=runner,
        vfs_broker=broker_sin_atribucion_ngio,
    )
    guard = AsyncMock()
    guard.request_approval.return_value = Decision.APPROVED
    dispatcher = build_orchestration_dispatcher(
        crear_dependencias_dispatcher(grass_cache_service=servicio), hitl_gate=HitlGateMiddleware(guard)
    )
    payload = {"worldspaces": ["Tamriel"]}
    resultado = await dispatcher.dispatch("generate_grass_cache", payload)
    guard.request_approval.assert_not_awaited()
    for rechazo in (resultado, await servicio.generate(payload)):
        assert rechazo["success"] is False
        assert rechazo["message"] == NGIO_BROKERED_UNAVAILABLE
    deps.assert_not_called()
    runner.assert_not_called()

    # La Fase A conserva su diagnóstico independiente, aquí sin xEdit configurado.
    analisis = await dispatcher.dispatch("analyze_grass_prerequisites", {"plugins": ["Skyrim.esm"]})
    assert "xEdit" in analisis["message"]
    guard.request_approval.assert_not_awaited()


async def test_broker_sin_capacidad_ngio_explicita_falla_cerrado():
    from sky_claw.local.tools.grass_cache_service import GrassCacheService

    servicio = GrassCacheService(lock_manager=Mock(), snapshot_manager=Mock(), vfs_broker=SimpleNamespace())
    rechazo = await servicio.generate({"worldspaces": ["Tamriel"]})
    assert rechazo["success"] is False
    assert rechazo["message"] == NGIO_BROKERED_UNAVAILABLE


async def test_runner_ngio_directo_conserva_el_motivo_del_broker(tmp_path, broker_sin_atribucion_ngio):
    from sky_claw.local.tools.grass_cache_runner import GrassCacheConfig, GrassCacheRunner

    (tmp_path / "SkyrimSE.exe").touch()
    config = GrassCacheConfig(game_path=tmp_path, overwrite_grass_dir=tmp_path / "Grass")
    mo2 = AsyncMock()
    resultado = await GrassCacheRunner(config, mo2=mo2, vfs_broker=broker_sin_atribucion_ngio).run()
    assert resultado.success is False
    assert resultado.message == NGIO_BROKERED_UNAVAILABLE
    assert not (tmp_path / "PrecacheGrass.txt").exists()
    mo2.launch_game.assert_not_awaited()


async def test_modlist_brokered_quita_bom_sin_cambiar_prioridad_ni_estado(tmp_path):
    listing = tmp_path / "profiles" / "Clon" / "modlist.txt"
    listing.parent.mkdir(parents=True)
    contenido = ("# Encabezado\n+Config NGIO\n-Mod B\n+Mod A\n").replace("\n", os.linesep).encode()
    listing.write_bytes(bytes.fromhex("efbbbf") + contenido)
    controller = MO2Controller(tmp_path, PathValidator([tmp_path]))
    await controller.preparar_modlist_brokered("Clon")
    assert listing.read_bytes() == contenido


@pytest.mark.parametrize("mode", ["new", "resume", "rebuild"])
def test_ngio_admite_solo_identidad_de_precache_y_huella_del_flag(mode):
    assert _job({"run_id": "a" * 32, "mode": mode, "flag_sha256": "b" * 64}).payload["mode"] == mode


@pytest.mark.parametrize("field", ["executable", "argv", "cwd"])
def test_ngio_no_admite_elegir_comando_ni_directorio(field):
    with pytest.raises(VfsProtocolError, match="payload de ngio"):
        _job({field: "externo"})


def test_ngio_de_arranque_no_admite_destinos_de_mutacion(tmp_path):
    with pytest.raises(VfsProtocolError, match="no admite mutation_targets"):
        _job({}, (tmp_path,))


async def test_worker_ngio_sin_prueba_de_identidad_no_lanza_ni_atribuye_una_imagen(monkeypatch, tmp_path):
    (tmp_path / "SkyrimSE.exe").touch()
    (tmp_path / "skse64_loader.exe").touch()
    manifest = SimpleNamespace(virtual_data_dir=tmp_path / "Data", job=_job({}))
    launch = AsyncMock(side_effect=AssertionError("NGIO sin la prueba del worker lanzó el loader"))
    sink = SimpleNamespace(emit=AsyncMock())
    monkeypatch.setattr(vfs_worker.asyncio, "create_subprocess_exec", launch)

    with pytest.raises(ValueError, match="NGIO.*B4"):
        await vfs_worker._default_session_handlers()["ngio"](manifest, sink)
    launch.assert_not_awaited()
    sink.emit.assert_not_awaited()


@pytest.mark.parametrize("flag", ["PrecacheGrass.txt", "PrecacheGrass.txt.txt"])
async def test_ngio_smoke_rechaza_flags_antes_del_spawn(monkeypatch, tmp_path, flag):
    monkeypatch.setattr(vfs_worker.sys, "platform", "win32")
    (tmp_path / flag).touch()
    manifest = SimpleNamespace(virtual_data_dir=tmp_path / "Data", job=SimpleNamespace(payload={}))

    with pytest.raises(ValueError, match="ausencia de flags"):
        vfs_worker._validar_flag_ngio(manifest)


def test_precache_requiere_fence_propio_y_flag_intacto(monkeypatch, tmp_path):
    import hashlib

    from sky_claw.config import SystemPaths
    from sky_claw.local.tools.grass_cache_fence import FenceScope, adquirir_fence

    game = tmp_path / "game"
    data_root = tmp_path / "mo2"
    mods_dir = data_root / "mods"
    (game / "Data").mkdir(parents=True)
    flag = game / "PrecacheGrass.txt"
    flag.write_bytes(b"progreso")
    state = tmp_path / "state"
    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda _cls: state))
    manifest = SimpleNamespace(
        virtual_data_dir=game / "Data",
        data_root=data_root,
        install_root=data_root,
        mods_dir=mods_dir,
        job=_job({"run_id": "a" * 32, "mode": "resume", "flag_sha256": hashlib.sha256(b"progreso").hexdigest()}),
    )
    with pytest.raises(ValueError, match="fence solicitado"):
        vfs_worker._validar_flag_ngio(manifest)
    scope = FenceScope.desde_config(
        game_path=game,
        overwrite_grass_dir=data_root / "overwrite" / "Grass",
        rutas_mo2=(data_root, data_root / "profiles", mods_dir),
    )
    assert adquirir_fence(
        state / "grass_cache",
        scope,
        run_id="a" * 32,
        intento=0,
        lanzamiento="solicitado",
        pid=None,
        create_time=None,
        modo="resume",
        creado="2026-12-01T00:00:00-0300",
    ).ok
    vfs_worker._validar_flag_ngio(manifest)
    flag.write_bytes(b"otro")
    with pytest.raises(ValueError, match="contenido autorizado"):
        vfs_worker._validar_flag_ngio(manifest)


def test_broker_mensaje_de_launch_solo_incluye_refresh_profile_si_se_solicita(tmp_path):
    from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker

    broker = VfsExecutionBroker(instance_id="instancia", state_dir=tmp_path)
    job = _job({})
    broker._job_objects[job.job_id] = "Local\\SkyClawVfs-" + "ab" * 16
    manifest = tmp_path / "m.json"

    sin_refresh = broker._mensaje_de_launch(job, manifest, None)
    assert "refresh_profile" not in sin_refresh

    con_refresh = broker._mensaje_de_launch(job, manifest, None, refresh_profile=True)
    assert con_refresh["refresh_profile"] is True


async def test_runner_brokered_distingue_rechazo_y_atribucion_en_terminalidad(tmp_path):
    import asyncio

    from sky_claw.local.tools.grass_cache_runner import GrassCacheConfig, GrassCacheRunner, _GamePid

    game = tmp_path / "game"
    cache = tmp_path / "overwrite" / "Grass"
    game.mkdir(parents=True)
    (game / "SkyrimSE.exe").write_bytes(b"exe")
    cache.mkdir(parents=True)
    cfg = GrassCacheConfig(game_path=game, overwrite_grass_dir=cache, profile="NGIO_Automatizado", mode="new")
    runner = GrassCacheRunner(cfg, mo2=SimpleNamespace(), vfs_broker=SimpleNamespace())
    runner._intento_actual = 0
    runner._spawn_solicitado[0] = True
    cancel = asyncio.Event()

    # Caso 1: falló antes de open_session (p. ej. attestation rechazada) -> rechazado / sin_proceso
    runner._apertura_ngio_cerrada = True
    runner._sesion_ngio = None
    assert await runner._verificar_terminalidad(None, cancel) == "sin_proceso"
    assert runner.lanzamiento == "rechazado"
    assert runner.terminalidad_integral is True

    # Caso 2: Skyrim atribuido y sesión terminal (aun con exit_code=1 de TerminateJobObject) -> atribuido / terminado
    runner._apertura_ngio_cerrada = False
    runner._sesion_ngio = SimpleNamespace(confirmed_terminal=True)
    pid = _GamePid(pid=21844, create_time=100.0)
    assert await runner._verificar_terminalidad(pid, cancel) == "terminado"
    assert runner.lanzamiento == "atribuido"
    assert runner.terminalidad_integral is True

    # Caso 3: Skyrim atribuido pero sesión sin cierre confirmado -> atribuido / indeterminado
    runner._sesion_ngio = SimpleNamespace(confirmed_terminal=False)
    assert await runner._verificar_terminalidad(pid, cancel) == "indeterminado"
    assert runner.lanzamiento == "atribuido"
    assert runner.terminalidad_integral is False


def _runner_ngio_brokered(tmp_path, broker, *, spawn_window_s=120.0, mode="new"):
    from sky_claw.local.tools.grass_cache_runner import GrassCacheConfig, GrassCacheRunner

    mo2_root = tmp_path / "mo2"
    game = tmp_path / "game"
    (game / "Data").mkdir(parents=True)
    (game / "SkyrimSE.exe").write_bytes(b"exe")
    (mo2_root / "overwrite" / "Grass").mkdir(parents=True)
    profile_dir = mo2_root / "profiles" / "NGIO_Automatizado"
    profile_dir.mkdir(parents=True)
    (profile_dir / "modlist.txt").write_text("# header\n+NGIO Automatizado Config\n", encoding="utf-8")
    (profile_dir / "plugins.txt").write_text("*Skyrim.esm\n", encoding="utf-8")
    mod_ini = mo2_root / "mods" / "NGIO Automatizado Config" / "SKSE" / "Plugins" / "GrassControl.ini"
    mod_ini.parent.mkdir(parents=True)
    mod_ini.write_text("[GrassConfig]\nUse-grass-cache = True\n", encoding="utf-8")

    class _ReservaFalsa:
        async def assert_owned(self, *, verify_db: bool = True) -> None:
            return None

    cfg = GrassCacheConfig(
        game_path=game,
        overwrite_grass_dir=mo2_root / "overwrite" / "Grass",
        profile="NGIO_Automatizado",
        mode=mode,
        vfs_config_mod="NGIO Automatizado Config",
        reserva_operacional=_ReservaFalsa(),
        spawn_window_s=spawn_window_s,
    )
    mo2 = SimpleNamespace(install_root=mo2_root, data_root=mo2_root, mods_dir=mo2_root / "mods")
    runner = GrassCacheRunner(cfg, mo2=mo2, vfs_broker=broker)
    runner._plan = SimpleNamespace(contenido=b"", respaldo=None)
    runner._flag_autorizado = b""
    # El presupuesto global se mide desde el arranque real de la corrida: con el
    # 0.0 del constructor, un host con más de max_runtime_s de uptime vería el
    # deadline ya vencido.
    runner._start_mono = time.monotonic()
    return runner, game


class _BrokerNgioFalso:
    def __init__(self) -> None:
        self.submits: list[dict[str, object]] = []
        self.aperturas: list[VfsJob] = []
        self.al_submit = None

    async def wait_until_ready(self, *, timeout: float) -> None:
        return None

    async def submit(self, job, **kwargs):
        self.submits.append({"tool_id": job.tool_id, "refresh_profile": kwargs.get("refresh_profile")})
        if self.al_submit is not None:
            self.al_submit()
        return SimpleNamespace(success=True, message="")

    async def open_session(self, job, **kwargs):
        self.aperturas.append(job)
        assert "refresh_profile" not in kwargs
        return SimpleNamespace(pid=4321, create_time=123.0, confirmed_terminal=False)


async def test_runner_ngio_brokered_pide_refresh_solo_en_probe_health(tmp_path):
    broker = _BrokerNgioFalso()
    runner, _ = _runner_ngio_brokered(tmp_path, broker)

    pid = await runner._lanzar_ngio_brokered()
    assert pid == 4321
    assert broker.submits == [{"tool_id": "health", "refresh_profile": True}]
    assert [job.tool_id for job in broker.aperturas] == ["ngio"]


async def test_relanzamiento_brokered_firma_el_progreso_que_autorizo_el_intento(tmp_path):
    """Codex P1 (#1087): tras un crash productivo el job firma el flag VIVO autorizado, no el del plan.

    El worker (`_validar_flag_ngio`) hashea el `PrecacheGrass.txt` actual; firmar los
    bytes del plan (vacío en NEW) hacía que rechazara todo relanzamiento automático.
    """
    import hashlib

    broker = _BrokerNgioFalso()
    runner, game = _runner_ngio_brokered(tmp_path, broker, mode="new")
    progreso = b"Tamriel\nSovngarde\n"
    (game / "PrecacheGrass.txt").write_bytes(progreso)
    runner._intento_actual = 1

    assert runner._inspeccionar_antes_de_lanzar(intento=1, plan=runner._plan) is None
    await runner._lanzar_ngio_brokered()

    firmado = broker.aperturas[0].payload["flag_sha256"]
    with (game / "PrecacheGrass.txt").open("rb") as stream:
        assert firmado == hashlib.file_digest(stream, "sha256").hexdigest()
    assert firmado != hashlib.sha256(b"").hexdigest()


async def test_primer_lanzamiento_brokered_firma_los_bytes_del_plan(tmp_path):
    import hashlib

    broker = _BrokerNgioFalso()
    runner, game = _runner_ngio_brokered(tmp_path, broker, mode="new")
    runner._flag_autorizado = None
    runner._plan = SimpleNamespace(contenido=b"", respaldo=None, modo="new")
    (game / "PrecacheGrass.txt").write_bytes(b"")
    runner._config = dataclasses.replace(runner._config, ack_usvfs_no_verificado=True)

    assert runner._inspeccionar_antes_de_lanzar(intento=0, plan=runner._plan) is None
    await runner._lanzar_ngio_brokered()

    assert broker.aperturas[0].payload["flag_sha256"] == hashlib.sha256(b"").hexdigest()


async def test_cancelacion_durante_el_probe_no_abre_la_sesion_ngio(tmp_path):
    import asyncio

    broker = _BrokerNgioFalso()
    runner, _ = _runner_ngio_brokered(tmp_path, broker)
    cancel = asyncio.Event()
    runner._cancel_evento = cancel
    broker.al_submit = cancel.set

    with pytest.raises(OSError, match="cancelado"):
        await runner._lanzar_ngio_brokered()
    assert broker.aperturas == []
    assert runner._apertura_ngio_cerrada is True


@pytest.mark.parametrize("desenlace", ["confirmado", "no_remitido", "incierto", "vetado"])
async def test_probe_fallido_con_cierre_demostrado_cierra_la_apertura(tmp_path, desenlace):
    """Un health probe que falla con cierre demostrado no deja la apertura NGIO como incierta.

    Sin la traducción, el ``VfsWorkerDisconnectedError`` confirmado del probe salía tal cual y el
    servicio retenía perfil, fence y reserva B4 aunque no se hubiera abierto ninguna sesión NGIO.
    Un fallo sin cierre demostrado (o vetado) conserva la reserva.
    """
    from sky_claw.app.db.rollback_veto import mark_confirmed_terminality, mark_unknown_terminality
    from sky_claw.local.mo2.vfs_broker import VfsWorkerDisconnectedError, marcar_job_no_remitido

    broker = _BrokerNgioFalso()
    runner, _ = _runner_ngio_brokered(tmp_path, broker)
    error = VfsWorkerDisconnectedError("el worker del probe salió sin resultado")
    if desenlace == "confirmado":
        mark_confirmed_terminality(error)
    elif desenlace == "no_remitido":
        marcar_job_no_remitido(error)
    elif desenlace == "vetado":
        mark_confirmed_terminality(error)
        mark_unknown_terminality(error, teardown_error=RuntimeError("teardown"))

    def _falla() -> None:
        raise error

    broker.al_submit = _falla
    if desenlace in ("confirmado", "no_remitido"):
        with pytest.raises(OSError, match="salió sin resultado"):
            await runner._lanzar_ngio_brokered()
        assert runner._apertura_ngio_cerrada is True
    else:
        with pytest.raises(VfsWorkerDisconnectedError):
            await runner._lanzar_ngio_brokered()
        assert runner._apertura_ngio_cerrada is False
    assert broker.aperturas == []


async def test_rebuild_brokered_reverifica_el_respaldo_antes_de_abrir_la_sesion(tmp_path, monkeypatch):
    from sky_claw.local.tools import grass_cache_runner
    from sky_claw.local.tools.grass_cache_safety import GrassCacheSafetyError

    broker = _BrokerNgioFalso()
    runner, _ = _runner_ngio_brokered(tmp_path, broker, mode="rebuild")
    runner._plan = SimpleNamespace(contenido=b"", respaldo=object())
    verificaciones: list[object] = []

    def _cache_cambiado(*, grass_dir, respaldo):
        verificaciones.append(respaldo)
        raise GrassCacheSafetyError("respaldo_desactualizado", "el caché cambió después del respaldo")

    monkeypatch.setattr(grass_cache_runner, "verificar_respaldo_para_borrado", _cache_cambiado)

    with pytest.raises(OSError, match="cambió después del respaldo"):
        await runner._lanzar_ngio_brokered()
    assert verificaciones == [runner._plan.respaldo]
    assert broker.aperturas == []
    assert runner._apertura_ngio_cerrada is True


async def test_deadline_agotado_por_el_probe_cierra_la_apertura_sin_remitir_ngio(tmp_path):
    """Si el probe consume el presupuesto, no hubo job NGIO: la apertura queda cerrada."""
    broker = _BrokerNgioFalso()
    runner, _ = _runner_ngio_brokered(tmp_path, broker)

    def _agotar_presupuesto() -> None:
        runner._start_mono -= runner._config.max_runtime_s + 1

    broker.al_submit = _agotar_presupuesto
    import time

    runner._start_mono = time.monotonic()

    with pytest.raises(TimeoutError, match="deadline del ritual"):
        await runner._lanzar_ngio_brokered()
    assert broker.aperturas == []
    assert runner._apertura_ngio_cerrada is True


@pytest.mark.parametrize("evento", ["cancelacion", "deadline"])
async def test_espera_de_la_verificacion_del_respaldo_no_abre_la_sesion_tarde(tmp_path, monkeypatch, evento):
    """La cancelación o el deadline que llegan DURANTE la preparación final también cierran la apertura."""
    import asyncio
    import time

    from sky_claw.local.tools import grass_cache_runner

    broker = _BrokerNgioFalso()
    runner, _ = _runner_ngio_brokered(tmp_path, broker, mode="rebuild")
    runner._plan = SimpleNamespace(contenido=b"", respaldo=object())
    runner._start_mono = time.monotonic()
    cancel = asyncio.Event()
    runner._cancel_evento = cancel

    def _verificacion_lenta(*, grass_dir, respaldo):
        if evento == "cancelacion":
            cancel.set()
        else:
            runner._start_mono -= runner._config.max_runtime_s + 1

    monkeypatch.setattr(grass_cache_runner, "verificar_respaldo_para_borrado", _verificacion_lenta)

    with pytest.raises(OSError, match="cancelado" if evento == "cancelacion" else "deadline del ritual"):
        await runner._lanzar_ngio_brokered()
    assert broker.aperturas == []
    assert runner._apertura_ngio_cerrada is True


@pytest.mark.parametrize("confirmada", [True, False], ids=["cierre_confirmado", "cierre_incierto"])
async def test_apertura_sin_tool_started_vence_en_la_ventana_de_arranque(tmp_path, confirmada):
    """Codex P1 (#1087): el arranque tiene su propio plazo, separado de la vida del job.

    Sin él, `open_session` esperaba `tool_started` con el presupuesto restante del
    ritual y el drenaje B4 vencía primero, dejando la apertura huérfana con la
    reserva y los fences retenidos.
    """
    import asyncio
    import time

    from sky_claw.app.db.rollback_veto import exception_forbids_rollback, mark_confirmed_terminality

    class _BrokerSinArranque(_BrokerNgioFalso):
        async def open_session(self, job, **kwargs):
            self.aperturas.append(job)
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError as exc:
                # Como el broker real: teardown observado ⇒ terminalidad confirmada.
                if confirmada:
                    mark_confirmed_terminality(exc)
                raise
            raise AssertionError("inalcanzable")

    broker = _BrokerSinArranque()
    runner, _ = _runner_ngio_brokered(tmp_path, broker, spawn_window_s=0.2)
    # El job conserva el presupuesto del ritual: el plazo de arranque es otro.
    assert runner._config.max_runtime_s > 1

    inicio = time.monotonic()
    with pytest.raises(OSError, match="NGIO no") as excinfo:
        await runner._lanzar_ngio_brokered()
    assert time.monotonic() - inicio < 10
    assert broker.aperturas[0].timeout_seconds > runner._config.spawn_window_s
    assert runner._apertura_ngio_cerrada is confirmada
    assert exception_forbids_rollback(excinfo.value) is (not confirmada)


async def test_drenaje_del_lanzamiento_brokered_cubre_bridge_probe_y_arranque(tmp_path):
    from sky_claw.local.mo2 import vfs_broker
    from sky_claw.local.tools import grass_cache_runner

    assert grass_cache_runner._PLAZO_TEARDOWN_BROKER_S == vfs_broker._CONNECTED_WORKER_EXIT_DEADLINE_SECONDS
    plazos: list[float | None] = []

    class _ReservaQueMidePlazos:
        async def drenar_mutacion(self, trabajo, *, plazo=None):
            plazos.append(plazo)
            return await trabajo

    runner, _ = _runner_ngio_brokered(tmp_path, _BrokerNgioFalso(), spawn_window_s=120.0)
    runner._config = dataclasses.replace(runner._config, reserva_operacional=_ReservaQueMidePlazos())

    async def _nada() -> None:
        return None

    await runner._drenar_mutacion(_nada(), descripcion="lanzar_mo2_grass")
    await runner._drenar_mutacion(_nada(), descripcion="persistir_fence_grass")
    assert plazos[0] is not None and plazos[0] >= 3 * 120.0 + 2 * vfs_broker._CONNECTED_WORKER_EXIT_DEADLINE_SECONDS
    assert plazos[1] is None


async def test_servicio_distingue_fallo_previo_al_envio_vs_cierre_incierto_post_envio(monkeypatch, tmp_path):
    """Fallo previo al envío libera fence y B4; excepción incierta en open_session conserva ambos."""
    import contextlib
    import sqlite3
    from unittest.mock import AsyncMock

    from sky_claw.app.db.load_order_coordination import _CORTE_HABILITADO, _RESERVAS_SQL
    from sky_claw.app.db.locks import DistributedLockManager
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.local.mo2.grass_profile import GrassProfileManager
    from sky_claw.local.mo2.vfs_broker import VfsBrokerError
    from sky_claw.local.tools.grass_cache_service import GrassCacheService
    from tests._loot_evidencia import simular_loot_vigente

    async def _ejecutar(*, fallo_en: str):
        base = tmp_path / fallo_en
        mo2_root = base / "mo2"
        game = base / "game"
        state = base / "state"
        (game / "Data").mkdir(parents=True)
        (game / "SkyrimSE.exe").write_bytes(b"exe")
        (mo2_root / "overwrite" / "Grass").mkdir(parents=True)
        (mo2_root / "mods").mkdir(parents=True)
        origen = mo2_root / "profiles" / "Origen"
        origen.mkdir(parents=True)
        # P0-C: bytes explícitos con LF (Windows no debe traducirlos a CRLF).
        (origen / "modlist.txt").write_bytes(b"# header\n")
        (origen / "plugins.txt").write_bytes(b"*Skyrim.esm\n")
        (origen / "loadorder.txt").write_bytes(b"Skyrim.esm\n")
        # El objetivo real del test es la sesión NGIO/VFS, NO el bypass del
        # guard. Se siembra evidencia LOOT vigente y fresca con el helper
        # compartido: ``force_stage_guard`` quedó estrictamente inerte.
        journal = simular_loot_vigente(AsyncMock(), perfil=origen)
        authority = state / "load_order"
        authority.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(authority / "locks.db")) as conn, conn:
            conn.execute(_RESERVAS_SQL)
        (authority / "cutover-v1").write_bytes(_CORTE_HABILITADO)
        monkeypatch.setattr("sky_claw.local.tools.grass_cache_service.SystemPaths.runtime_state_dir", lambda: state)

        class _BrokerFallo:
            admite_ngio = True  # Simula la apertura para ejercitar la terminalidad antes y después del envío.

            async def wait_until_ready(self, *, timeout: float) -> None:
                if fallo_en == "previo_al_envio":
                    raise VfsBrokerError("bridge no conectado antes de emitir job")

            async def submit(self, job, **kwargs):
                return SimpleNamespace(success=True, message="")

            async def open_session(self, job, **kwargs):
                # Excepción posterior al envío sin confirmación de terminalidad: cierre incierto.
                raise VfsBrokerError("conexión caída tras lanzar open_session")

        validator = PathValidator([base])
        controller = MO2Controller(mo2_root, validator)
        pm = GrassProfileManager(
            mo2_root,
            validator,
            source_profile="Origen",
            clone_profile="Clon",
            config_mod_name="Config NGIO",
            controller=controller,
        )
        locks = DistributedLockManager(db_path=state / "locks.db")
        await locks.initialize()
        try:
            from sky_claw.local.tools.grass_preflight import ResultadoPreflightGrass

            service = GrassCacheService(
                lock_manager=locks,
                snapshot_manager=FileSnapshotManager(state / "snapshots"),
                journal=journal,
                profile_manager=pm,
                mo2=controller,
                game_path=game,
                overwrite_grass_dir=mo2_root / "overwrite" / "Grass",
                vfs_broker=_BrokerFallo(),
                preflight_runner=lambda _ctx: ResultadoPreflightGrass(),
            )
            res = await service.generate(
                {
                    "worldspaces": ["Sovngarde"],
                    "mode": "new",
                    "max_runtime_s": 30,
                    "max_restarts": 1,
                    "ack_usvfs_no_verificado": True,
                }
            )
            fences = list((state / "grass_cache" / "fence").glob("*"))
            with contextlib.closing(sqlite3.connect(authority / "locks.db")) as conn:
                reservas_b4 = conn.execute("SELECT COUNT(*) FROM load_order_reservation").fetchone()[0]
            return res, fences, reservas_b4
        finally:
            await locks.close()

    # Caso A: fallo previo al envío -> cierre confirmado (sin_proceso/rechazado), fence y B4 liberados.
    res_previo, fences_previo, reservas_previo = await _ejecutar(fallo_en="previo_al_envio")
    assert res_previo["success"] is False
    assert res_previo["evidencia"]["lanzamiento"] == "rechazado"
    assert res_previo["evidencia"]["terminalidad"] == "sin_proceso"
    assert res_previo["evidencia"]["terminalidad_integral"] is True
    assert fences_previo == []
    assert reservas_previo == 0
    assert res_previo["reserva_load_order_pendiente"] is False

    # Caso B: excepción posterior al envío antes de recibir sesión (cierre incierto) -> conserva fence y reserva B4.
    res_incierto, fences_incierto, reservas_incierto = await _ejecutar(fallo_en="post_envio_incierto")
    assert res_incierto["success"] is False
    assert len(fences_incierto) > 0
    assert reservas_incierto == 1
    assert res_incierto["reserva_load_order_pendiente"] is True


async def test_apertura_ngio_respeta_el_presupuesto_global_vigente_al_admitir(tmp_path):
    """Con menos presupuesto global que `spawn_window_s`, el job y la espera usan el presupuesto vigente."""
    import asyncio
    import time

    from sky_claw.app.db.rollback_veto import mark_confirmed_terminality

    class _BrokerSinArranque(_BrokerNgioFalso):
        async def open_session(self, job, **kwargs):
            self.aperturas.append(job)
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError as exc:
                mark_confirmed_terminality(exc)
                raise
            raise AssertionError("inalcanzable")

    broker = _BrokerSinArranque()
    runner, _ = _runner_ngio_brokered(tmp_path, broker, spawn_window_s=120.0)
    presupuesto = 0.5
    runner._start_mono = time.monotonic() - (runner._config.max_runtime_s - presupuesto)

    inicio = time.monotonic()
    with pytest.raises(OSError, match="NGIO no produjo Skyrim"):
        await runner._lanzar_ngio_brokered()
    assert time.monotonic() - inicio < 10
    assert broker.aperturas[0].timeout_seconds <= presupuesto
    assert runner._apertura_ngio_cerrada is True


async def test_vencimiento_esperando_el_lock_de_instancia_cierra_la_apertura_sin_veto(tmp_path):
    """Si el plazo vence antes de remitir el job (lock de instancia ocupado), no hay terminalidad que dudar."""
    import asyncio

    from sky_claw.app.db.rollback_veto import exception_forbids_rollback
    from sky_claw.local.mo2.vfs_broker import marcar_job_no_remitido

    class _BrokerConInstanciaOcupada(_BrokerNgioFalso):
        async def open_session(self, job, **kwargs):
            self.aperturas.append(job)
            try:
                await asyncio.Event().wait()  # esperando el lock de instancia
            except asyncio.CancelledError as exc:
                marcar_job_no_remitido(exc)  # como el broker real: nada se remitió
                raise
            raise AssertionError("inalcanzable")

    broker = _BrokerConInstanciaOcupada()
    runner, _ = _runner_ngio_brokered(tmp_path, broker, spawn_window_s=0.2)

    with pytest.raises(OSError, match="NGIO no produjo Skyrim") as excinfo:
        await runner._lanzar_ngio_brokered()
    assert runner._apertura_ngio_cerrada is True
    assert not exception_forbids_rollback(excinfo.value)


@pytest.mark.parametrize("cierre", ["confirmado", "incierto"])
async def test_cancelacion_con_la_apertura_en_cola_drena_la_apertura(tmp_path, cierre):
    """Cancelar mientras ``open_session`` espera el lock de instancia no deja que el launch salga después.

    Antes el runner sólo miraba el evento al recibir la sesión: si la instancia se liberaba antes de
    vencer ``plazo_arranque``, el broker remitía un job ya cancelado y arrancaba Skyrim.
    """
    import asyncio

    from sky_claw.app.db.rollback_veto import exception_forbids_rollback
    from sky_claw.local.mo2.vfs_broker import marcar_job_no_remitido

    class _BrokerConInstanciaOcupada(_BrokerNgioFalso):
        async def open_session(self, job, **kwargs):
            self.aperturas.append(job)
            # La cancelación llega CON la apertura ya en cola, no por reloj: con un timer fijo de 50 ms, un runner
            # de CI lento cancelaba antes de llegar acá y el runner (correctamente) no abría nada.
            asyncio.get_running_loop().call_soon(cancel.set)
            try:
                await asyncio.Event().wait()  # esperando el lock de instancia
            except asyncio.CancelledError as exc:
                if cierre == "confirmado":
                    marcar_job_no_remitido(exc)
                raise
            raise AssertionError("inalcanzable")

    broker = _BrokerConInstanciaOcupada()
    runner, _ = _runner_ngio_brokered(tmp_path, broker, spawn_window_s=60.0)
    cancel = asyncio.Event()
    runner._cancel_evento = cancel

    with pytest.raises(OSError) as excinfo:
        await asyncio.wait_for(runner._lanzar_ngio_brokered(), timeout=5)
    assert len(broker.aperturas) == 1
    if cierre == "confirmado":
        assert "cancelado" in str(excinfo.value)
        assert runner._apertura_ngio_cerrada is True
        assert not exception_forbids_rollback(excinfo.value)
    else:
        assert runner._apertura_ngio_cerrada is False
        assert exception_forbids_rollback(excinfo.value)
