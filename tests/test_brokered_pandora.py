"""T-27: Pandora bajo MO2/USVFS.

Propiedades del mecanismo, cada una con su ancla:

1. *Un argv armado nunca cruza el IPC*: el payload es cerrado y el worker arma el argv con la MISMA función
   que el camino standalone. La salida la deriva de SU manifiesto; la del payload solo se acepta si coincide.
2. *Pandora lee el ``Settings.json`` que Sky-Claw preparó o no se lanza*: el worker lo compara desde adentro
   de la vista de MO2, que es la que va a ver Pandora.
3. *Nada se deshace mientras Pandora pueda seguir viva*: con terminalidad desconocida no se restaura
   ``Settings.json`` ni la salida, y la transacción queda pendiente.
4. *Pedir ``brokered`` sin poder cumplirlo no lanza ni muta nada*, y jamás cae a standalone.
5. *Las dos superficies (GUI y agente LLM) reciben el MISMO lanzador*: lo resuelve ``AppContext`` una vez.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import functools
import hashlib
import inspect
import json
import pathlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sky_claw.app.db.rollback_veto import mark_unknown_terminality
from sky_claw.config import Config
from sky_claw.local.discovery.scanner import PANDORA_EXE_NAMES
from sky_claw.local.mo2 import brokered_pandora
from sky_claw.local.mo2.brokered_pandora import (
    BrokeredPandoraLanzador,
    VfsRequiredPandoraLanzador,
    resolve_pandora_lanzador,
)
from sky_claw.local.mo2.vfs_attestation import build_attestation_challenge
from sky_claw.local.mo2.vfs_broker import (
    VfsBridgeLaunchError,
    VfsBridgeLostTeardownError,
    VfsExecutionBroker,
    VfsInstanceQuarantinedError,
    VfsJobTimeoutError,
    VfsTeardownError,
)
from sky_claw.local.mo2.vfs_contracts import (
    ALLOWED_VFS_TOOL_IDS,
    PANDORA_EXECUTABLE_NAMES,
    VFS_PROTOCOL_VERSION,
    VfsJob,
    VfsJobResult,
)
from sky_claw.local.mo2.vfs_ipc import read_authenticated_message, write_authenticated_message
from sky_claw.local.mo2.vfs_manifest import VfsWorkerManifest
from sky_claw.local.mo2.vfs_worker import PANDORA_PAYLOAD_KEYS, _default_handlers, _pandora_handler
from sky_claw.local.tools.pandora_lanzador import PedidoDePandora, argv_de_pandora
from sky_claw.local.tools.pandora_runner import (
    PandoraConfig,
    PandoraExecutionError,
    PandoraRunner,
    PandoraTimeoutError,
)
from sky_claw.local.tools.pandora_service import PandoraPipelineService
from tests.test_vfs_broker import _conectar_bridge, _reportar_como_worker, _reportar_salida_bridge

RAIZ = pathlib.Path(__file__).resolve().parents[1]
PAQUETE = RAIZ / "sky_claw"
EXE_BYTES = b"MZ Pandora de prueba"
SETTINGS_BYTES = b'{"games": {}}'
CAPTURA = "sky_claw.local.mo2.vfs_worker._capturar_en_el_job_del_worker"


def _sha(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


# ---------------------------------------------------------------------------
# Escenario MO2 mínimo (el canario solo existe en un mod)
# ---------------------------------------------------------------------------


def _escenario(tmp_path: pathlib.Path) -> SimpleNamespace:
    mo2 = tmp_path / "MO2"
    perfil = mo2 / "profiles" / "Default"
    mod = mo2 / "mods" / "CanaryMod"
    juego = tmp_path / "Skyrim"
    herramienta = tmp_path / "Pandora"
    for carpeta in (perfil, mod, juego / "Data", juego / "Pandora_Output", herramienta):
        carpeta.mkdir(parents=True)
    (perfil / "modlist.txt").write_text("+CanaryMod\n", encoding="utf-8-sig")
    (perfil / "plugins.txt").write_text("*MiMod.esp\nApagado.esp\n", encoding="utf-8")
    (mod / "canary.txt").write_bytes(b"canary-pandora")
    exe = herramienta / "Pandora Behaviour Engine+.exe"
    exe.write_bytes(EXE_BYTES)
    settings = herramienta / "Settings.json"
    settings.write_bytes(SETTINGS_BYTES)
    return SimpleNamespace(
        mo2=mo2, juego=juego, data=juego / "Data", salida=juego / "Pandora_Output", exe=exe, settings=settings
    )


def _payload(esc: SimpleNamespace, **cambios: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "pandora_exe": str(esc.exe),
        "exe_sha256": _sha(EXE_BYTES),
        "settings_sha256": _sha(SETTINGS_BYTES),
        "output_path": str(esc.salida),
        "expected_plugins": ["Skyrim.esm"],
    }
    payload.update(cambios)
    return payload


def _manifiesto(
    esc: SimpleNamespace, payload: dict[str, Any], *, destinos: tuple[pathlib.Path, ...] | None = None
) -> VfsWorkerManifest:
    challenge = build_attestation_challenge(mo2_root=esc.mo2, profile="Default", physical_data_dir=esc.data)
    job = VfsJob.create(
        instance_id="portable-main",
        profile="Default",
        tool_id="pandora",
        payload=payload,
        timeout_seconds=60.0,
        expected_fingerprint=challenge.profile_fingerprint,
        mutation_targets=(esc.salida,) if destinos is None else destinos,
    )
    return VfsWorkerManifest(
        protocol_version=VFS_PROTOCOL_VERSION,
        job=job,
        challenge=challenge,
        mo2_root=esc.mo2,
        virtual_data_dir=esc.data,
        descriptor_path=esc.mo2 / "descriptor.json",
    )


# ---------------------------------------------------------------------------
# 1 y 2. Contrato y worker
# ---------------------------------------------------------------------------


def test_pandora_esta_en_el_protocolo_y_con_handler() -> None:
    assert "pandora" in ALLOWED_VFS_TOOL_IDS
    assert _default_handlers()["pandora"] is _pandora_handler
    # Los mismos nombres que sabe encontrar e instalar Sky-Claw: ni uno más, ni uno menos.
    assert {nombre.casefold() for nombre in PANDORA_EXE_NAMES} == PANDORA_EXECUTABLE_NAMES


def test_el_payload_cerrado_esta_congelado() -> None:
    assert (
        frozenset({"pandora_exe", "exe_sha256", "settings_sha256", "output_path", "expected_plugins"})
        == PANDORA_PAYLOAD_KEYS
    )


async def test_el_worker_arma_el_mismo_argv_que_el_camino_standalone(tmp_path: pathlib.Path) -> None:
    esc = _escenario(tmp_path)
    captura = AsyncMock(return_value=(b"stdout", b"", 0))

    with patch(CAPTURA, captura):
        ejecucion = await _pandora_handler(_manifiesto(esc, _payload(esc)))

    assert (ejecucion.success, ejecucion.exit_code, ejecucion.stdout) == (True, 0, "stdout")
    captura.assert_awaited_once()
    assert captura.await_args.args[0] == argv_de_pandora(esc.exe, esc.juego.resolve(), esc.salida)
    assert captura.await_args.kwargs["cwd"] == str(esc.juego.resolve())
    assert captura.await_args.kwargs["require_job"] is True


def _otra_salida(esc: SimpleNamespace) -> dict[str, Any]:
    otra = esc.juego / "Otra"
    otra.mkdir()
    return {"output_path": str(otra)}


def _otro_exe(esc: SimpleNamespace) -> dict[str, Any]:
    otro = esc.exe.with_name("cmd.exe")
    otro.write_bytes(EXE_BYTES)
    return {"pandora_exe": str(otro)}


#: Payload fuera de contrato → fragmento del motivo. Ninguno puede llegar a lanzar.
_RECHAZOS: dict[str, tuple[Any, str]] = {
    "argv armado": (lambda _e: {"argv": ["cmd.exe"]}, "contrato"),
    "campo extra": (lambda _e: {"extra": 1}, "contrato"),
    "otro ejecutable": (_otro_exe, "incompatible"),
    "otra salida": (_otra_salida, "Pandora_Output"),
    "salida relativa": (lambda _e: {"output_path": "Pandora_Output"}, "absoluta"),
    "plugins null": (lambda _e: {"expected_plugins": None}, "expected_plugins"),
    "plugin vacío": (lambda _e: {"expected_plugins": [""]}, "expected_plugins"),
}


@pytest.mark.parametrize("caso", sorted(_RECHAZOS))
async def test_un_payload_fuera_de_contrato_no_lanza(tmp_path: pathlib.Path, caso: str) -> None:
    esc = _escenario(tmp_path)
    armar, motivo = _RECHAZOS[caso]
    captura = AsyncMock()

    with patch(CAPTURA, captura), pytest.raises(ValueError, match=motivo):
        await _pandora_handler(_manifiesto(esc, _payload(esc, **armar(esc))))

    captura.assert_not_awaited()


@pytest.mark.parametrize("faltante", sorted(PANDORA_PAYLOAD_KEYS))
async def test_cada_campo_faltante_se_rechaza(tmp_path: pathlib.Path, faltante: str) -> None:
    esc = _escenario(tmp_path)
    payload = _payload(esc)
    del payload[faltante]
    captura = AsyncMock()

    with patch(CAPTURA, captura), pytest.raises(ValueError, match="contrato"):
        await _pandora_handler(_manifiesto(esc, payload))

    captura.assert_not_awaited()


async def test_un_destino_declarado_distinto_de_la_salida_se_rechaza(tmp_path: pathlib.Path) -> None:
    esc = _escenario(tmp_path)
    captura = AsyncMock()

    with patch(CAPTURA, captura), pytest.raises(ValueError, match="mutation_targets"):
        await _pandora_handler(_manifiesto(esc, _payload(esc), destinos=(esc.juego / "Otra",)))

    captura.assert_not_awaited()


async def test_sin_la_carpeta_de_salida_no_lanza(tmp_path: pathlib.Path) -> None:
    """Medido en el rig del 15/12/2026: sin ella Pandora escribe en ``Data``, que bajo MO2 son los mods."""
    esc = _escenario(tmp_path)
    manifiesto = _manifiesto(esc, _payload(esc))
    esc.salida.rmdir()
    captura = AsyncMock()

    with patch(CAPTURA, captura), pytest.raises(ValueError, match="no existe"):
        await _pandora_handler(manifiesto)

    captura.assert_not_awaited()


@pytest.mark.parametrize("contenido", [b'{"games": {"otro": 1}}', None])
async def test_un_settings_que_no_es_el_preparado_no_lanza_y_dice_que_hacer(
    tmp_path: pathlib.Path, contenido: bytes | None
) -> None:
    esc = _escenario(tmp_path)
    manifiesto = _manifiesto(esc, _payload(esc))
    if contenido is None:
        esc.settings.unlink()
    else:
        esc.settings.write_bytes(contenido)
    captura = AsyncMock()

    with patch(CAPTURA, captura):
        ejecucion = await _pandora_handler(manifiesto)

    captura.assert_not_awaited()
    assert ejecucion.tool_result == {"pandora_failure_kind": "settings_tapado"}
    assert "Settings.json" in ejecucion.message and "Overwrite" in ejecucion.message


async def test_un_exe_con_otro_hash_no_se_ejecuta(tmp_path: pathlib.Path) -> None:
    esc = _escenario(tmp_path)
    captura = AsyncMock()

    with patch(CAPTURA, captura):
        ejecucion = await _pandora_handler(_manifiesto(esc, _payload(esc, exe_sha256=_sha(b"otro"))))

    captura.assert_not_awaited()
    assert ejecucion.tool_result == {"pandora_failure_kind": "exe_mismatch"}


@pytest.mark.parametrize(
    ("error", "tipo"), [(TimeoutError(), "timeout"), (OSError("no se pudo crear"), "execution_error")]
)
async def test_los_fallos_del_spawn_son_tipados(tmp_path: pathlib.Path, error: BaseException, tipo: str) -> None:
    esc = _escenario(tmp_path)

    with patch(CAPTURA, AsyncMock(side_effect=error)):
        ejecucion = await _pandora_handler(_manifiesto(esc, _payload(esc)))

    assert ejecucion.success is False
    assert ejecucion.tool_result == {"pandora_failure_kind": tipo}
    assert ejecucion.outputs == (esc.salida,)


# ---------------------------------------------------------------------------
# Lanzador del daemon
# ---------------------------------------------------------------------------


class _BrokerFalso:
    def __init__(self, efecto: VfsJobResult | BaseException) -> None:
        self.efecto = efecto
        self.jobs: list[VfsJob] = []
        self.kwargs: list[dict[str, Any]] = []
        self.al_recibir: Any = None

    async def submit(self, job: VfsJob, **kwargs: Any) -> VfsJobResult:
        self.jobs.append(job)
        self.kwargs.append(kwargs)
        if self.al_recibir is not None:
            self.al_recibir()
        if isinstance(self.efecto, BaseException):
            raise self.efecto
        return self.efecto


def _resultado(**cambios: Any) -> VfsJobResult:
    datos: dict[str, Any] = {
        "protocol_version": VFS_PROTOCOL_VERSION,
        "job_id": "job-1",
        "success": True,
        "message": "",
        "exit_code": 0,
        "stdout": "salida",
        "stderr": "",
        "outputs": (),
        "rollback_state": "not_required",
        "attestation": None,
        "tool_result": {},
    }
    datos.update(cambios)
    return VfsJobResult(**datos)


def _lanzador(esc: SimpleNamespace, broker: Any) -> BrokeredPandoraLanzador:
    return BrokeredPandoraLanzador(
        broker=broker,
        instance_id="portable-main",
        profile="Default",
        data_root=esc.mo2,
        mods_dir=esc.mo2 / "mods",
        install_root=esc.mo2,
        virtual_data_dir=esc.data,
    )


def _pedido(esc: SimpleNamespace, **cambios: Any) -> PedidoDePandora:
    campos: dict[str, Any] = {"exe": esc.exe, "game_path": esc.juego, "salida": esc.salida, "timeout": 60.0}
    campos.update(cambios)
    return PedidoDePandora(**campos)


async def test_el_job_lleva_los_hashes_los_plugins_y_un_unico_destino(tmp_path: pathlib.Path) -> None:
    esc = _escenario(tmp_path)
    broker = _BrokerFalso(_resultado())

    salida = await _lanzador(esc, broker).lanzar(_pedido(esc))

    assert salida == (b"salida", b"", 0)
    (job,) = broker.jobs
    assert job.tool_id == "pandora"
    assert set(job.payload) == PANDORA_PAYLOAD_KEYS
    assert job.payload["exe_sha256"] == _sha(EXE_BYTES)
    assert job.payload["settings_sha256"] == _sha(SETTINGS_BYTES)
    assert job.mutation_targets == (esc.salida,)
    plugins = job.payload["expected_plugins"]
    assert isinstance(plugins, list)
    assert "mimod.esp" in plugins and "skyrim.esm" in plugins and "apagado.esp" not in plugins
    # Sin mod forzado: el usuario no tiene que crear ni habilitar nada para que Pandora corra.
    assert broker.kwargs[0].get("overwrite_mod") is None


def _con_veto(exc: BaseException) -> BaseException:
    mark_unknown_terminality(exc)
    return exc


#: Desenlace del broker → qué ve el runner. Congelado por igualdad literal.
TABLA_DEL_BROKER: dict[str, tuple[Any, str]] = {
    "resultado": (lambda: _resultado(), "tuple"),
    "timeout con terminalidad": (lambda: VfsJobTimeoutError("venció"), "TimeoutError"),
    "timeout sin terminalidad": (lambda: _con_veto(VfsJobTimeoutError("venció")), "TimeoutError"),
    "teardown fallido": (lambda: VfsTeardownError("el Job no quedó vacío"), "VfsTeardownError"),
    "bridge perdido": (lambda: VfsBridgeLostTeardownError("no volvió"), "VfsBridgeLostTeardownError"),
    "instancia en cuarentena": (lambda: VfsInstanceQuarantinedError("aislada"), "VfsInstanceQuarantinedError"),
    "bridge no lanzó": (lambda: VfsBridgeLaunchError("falló"), "VfsBridgeLaunchError"),
    "fallo tipado timeout": (
        lambda: _resultado(success=False, exit_code=None, tool_result={"pandora_failure_kind": "timeout"}),
        "TimeoutError",
    ),
    "fallo tipado": (
        lambda: _resultado(success=False, exit_code=None, tool_result={"pandora_failure_kind": "exe_mismatch"}),
        "RuntimeError",
    ),
}


@pytest.mark.parametrize("desenlace", sorted(TABLA_DEL_BROKER))
async def test_la_tabla_del_broker(tmp_path: pathlib.Path, desenlace: str) -> None:
    esc = _escenario(tmp_path)
    armar, esperado = TABLA_DEL_BROKER[desenlace]

    try:
        observado = type(await _lanzador(esc, _BrokerFalso(armar())).lanzar(_pedido(esc))).__name__
    except Exception as exc:  # noqa: BLE001 -- la tabla registra el tipo
        observado = type(exc).__name__

    assert observado == esperado


async def test_el_motivo_del_worker_llega_entero(tmp_path: pathlib.Path) -> None:
    """Un rechazo previo al handler (p. ej. la atestación) no trae tipo: su motivo no se puede perder."""
    esc = _escenario(tmp_path)
    motivo = "load order incompleto bajo USVFS: faltan plugin(s) activos en el Data virtual: MiMod.esp"
    broker = _BrokerFalso(_resultado(success=False, exit_code=None, message=motivo))

    with pytest.raises(RuntimeError, match="MiMod.esp"):
        await _lanzador(esc, broker).lanzar(_pedido(esc))


async def test_un_pedido_que_no_es_de_esta_instancia_no_llega_al_broker(tmp_path: pathlib.Path) -> None:
    esc = _escenario(tmp_path)
    otro_juego = tmp_path / "OtroSkyrim"
    (otro_juego / "Data").mkdir(parents=True)
    ajeno = esc.exe.with_name("cmd.exe")
    ajeno.write_bytes(EXE_BYTES)
    broker = _BrokerFalso(_resultado())

    for pedido in (
        _pedido(esc, game_path=otro_juego),
        _pedido(esc, exe=ajeno),
        _pedido(esc, exe=esc.exe.with_name("Pandora.exe")),
    ):
        with pytest.raises(RuntimeError):
            await _lanzador(esc, broker).lanzar(pedido)

    assert broker.jobs == []


async def test_sin_plugins_txt_legible_el_job_no_se_arma(tmp_path: pathlib.Path) -> None:
    esc = _escenario(tmp_path)
    plugins_txt = esc.mo2 / "profiles" / "Default" / "plugins.txt"
    plugins_txt.unlink()
    plugins_txt.mkdir()
    broker = _BrokerFalso(_resultado())

    with pytest.raises(RuntimeError, match="plugins"):
        await _lanzador(esc, broker).lanzar(_pedido(esc))

    assert broker.jobs == []


# ---------------------------------------------------------------------------
# 4. Resolvedor y barrera
# ---------------------------------------------------------------------------

BARRERA = "_CONTENCION_PANDORA_VERIFICADA"
CAMPOS_BROKER = tuple(n for n in inspect.signature(resolve_pandora_lanzador).parameters if n != "backend")


@pytest.fixture
def barrera_baja(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(brokered_pandora, BARRERA, False)


def _resolver(backend: object, **cambios: Any) -> object:
    kwargs: dict[str, Any] = {
        "backend": backend,
        "broker": MagicMock(name="broker"),
        "instance_id": "portable-main",
        "profile": "Default",
        "data_root": pathlib.Path("/mo2"),
        "mods_dir": pathlib.Path("/mo2/mods"),
        "install_root": pathlib.Path("/mo2"),
        "virtual_data_dir": pathlib.Path("/juego/Data"),
    }
    kwargs.update(cambios)
    return resolve_pandora_lanzador(**kwargs)


def test_la_barrera_es_un_unico_literal_true_tras_el_rig() -> None:
    """M0–M5 permiten elegir el broker. La configuración no puede levantar la barrera por su cuenta."""
    arbol = ast.parse((PAQUETE / "local/mo2/brokered_pandora.py").read_text(encoding="utf-8"))
    valores = [
        nodo.value
        for nodo in arbol.body
        if isinstance(nodo, ast.Assign) and any(ast.unparse(t) == BARRERA for t in nodo.targets)
    ]
    assert len(valores) == 1
    assert ast.literal_eval(valores[0]) is True


@pytest.mark.parametrize("valor", ["standalone", " Standalone "])
def test_standalone_no_devuelve_lanzador(valor: str) -> None:
    assert _resolver(valor) is None


@pytest.mark.parametrize("valor", ["brokered", "BROKERED", "otro", "", None, 3])
@pytest.mark.usefixtures("barrera_baja")
def test_con_la_barrera_baja_todo_pedido_no_standalone_falla_cerrado(valor: object) -> None:
    assert isinstance(_resolver(valor), VfsRequiredPandoraLanzador)


def test_solo_brokered_completo_construye_el_lanzador_sin_forzar_la_barrera() -> None:
    assert isinstance(_resolver("brokered"), BrokeredPandoraLanzador)
    assert isinstance(_resolver("otro"), VfsRequiredPandoraLanzador)
    for faltante in CAMPOS_BROKER:
        assert isinstance(_resolver("brokered", **{faltante: None}), VfsRequiredPandoraLanzador), faltante


# ---------------------------------------------------------------------------
# 3. Runner: nada se deshace mientras Pandora pueda seguir viva
# ---------------------------------------------------------------------------


def _runner(esc: SimpleNamespace, broker: Any) -> PandoraRunner:
    return PandoraRunner(PandoraConfig(pandora_exe=esc.exe, game_path=esc.juego, lanzador=_lanzador(esc, broker)))


async def test_el_runner_lanza_por_el_broker_con_settings_ya_fijado(tmp_path: pathlib.Path) -> None:
    esc = _escenario(tmp_path)
    broker = _BrokerFalso(_resultado())
    visto: dict[str, Any] = {}

    def _mirar() -> None:
        visto["settings"] = json.loads(esc.settings.read_text(encoding="utf-8"))["games"]["SkyrimSE"]
        visto["sha"] = _sha(esc.settings.read_bytes())

    broker.al_recibir = _mirar

    with patch("sky_claw.local.tools.pandora_runner.run_capture", AsyncMock()) as local:
        resultado = await _runner(esc, broker).run_pandora()

    assert resultado.success is True
    local.assert_not_awaited()
    assert visto["settings"] == {"gameDataPath": str(esc.data), "outputPath": str(esc.salida)}
    assert broker.jobs[0].payload["settings_sha256"] == visto["sha"], "se compara el archivo YA fijado"
    assert esc.settings.read_bytes() == SETTINGS_BYTES


@pytest.mark.parametrize(("linea", "exito"), [("INFO : listo", True), ("ERROR : nodo inválido", False)])
async def test_el_veredicto_sale_del_engine_log_de_la_corrida_bajo_mo2(
    tmp_path: pathlib.Path, linea: str, exito: bool
) -> None:
    """El registro cae en la salida, fuera de ``Data``: MO2 no lo redirige y el daemon lee el mismo archivo."""
    esc = _escenario(tmp_path)
    assert not esc.salida.is_relative_to(esc.data)
    broker = _BrokerFalso(_resultado())
    broker.al_recibir = lambda: (esc.salida / "Engine.log").write_text(f"{linea}\n", encoding="utf-8")

    resultado = await _runner(esc, broker).run_pandora()

    assert resultado.success is exito


@pytest.mark.parametrize(
    ("efecto", "esperada", "restaura"),
    [
        (lambda: VfsJobTimeoutError("venció; terminó"), PandoraTimeoutError, True),
        (lambda: _con_veto(VfsJobTimeoutError("venció; sin worker_exit")), PandoraTimeoutError, False),
        (lambda: VfsTeardownError("el Job no quedó vacío"), PandoraExecutionError, False),
        (lambda: VfsBridgeLaunchError("no lanzó"), PandoraExecutionError, True),
        (lambda: asyncio.CancelledError(), asyncio.CancelledError, True),
        (lambda: _con_veto(asyncio.CancelledError()), asyncio.CancelledError, False),
    ],
    ids=["timeout", "timeout-sin-fin", "teardown", "no-lanzó", "cancelada", "cancelada-sin-fin"],
)
async def test_settings_solo_vuelve_si_el_proceso_termino(
    tmp_path: pathlib.Path, efecto: Any, esperada: type[BaseException], restaura: bool
) -> None:
    esc = _escenario(tmp_path)
    runner = _runner(esc, _BrokerFalso(efecto()))

    with pytest.raises(esperada):
        await runner.run_pandora()

    copia = esc.settings.with_name("Settings.json.antes-de-sky-claw")
    if restaura:
        assert esc.settings.read_bytes() == SETTINGS_BYTES
        assert runner.aviso_de_settings is None
    else:
        assert json.loads(esc.settings.read_text(encoding="utf-8"))["games"]["SkyrimSE"]["outputPath"] == str(
            esc.salida
        )
        assert copia.read_bytes() == SETTINGS_BYTES
        assert runner.aviso_de_settings is not None and str(copia) in runner.aviso_de_settings


@pytest.mark.parametrize("job_vacio", [True, False], ids=["job-vacío", "job-sin-confirmar"])
async def test_el_timeout_del_worker_no_devuelve_settings_hasta_probar_el_final(
    tmp_path: pathlib.Path, job_vacio: bool
) -> None:
    """Con el broker REAL: el worker puede informar ``timeout`` sin haber podido matar a Pandora.

    Ese resultado no alcanza para restaurar nada: ``submit`` lo retiene hasta que el bridge prueba que el Job
    quedó vacío y, si no puede probarlo, lo cambia por un fallo con veto.
    """
    esc = _escenario(tmp_path)
    broker = VfsExecutionBroker(
        instance_id="portable-main",
        state_dir=tmp_path / "state",
        secret=b"x" * 32,
        descriptor_hardener=lambda _ruta: None,
    )
    await broker.start()
    reader, writer, secreto = await _conectar_bridge(broker)
    runner = _runner(esc, broker)
    try:
        corrida = asyncio.create_task(runner.run_pandora())
        launch = await asyncio.wait_for(read_authenticated_message(reader, secreto), timeout=5)
        job_id = launch["job_id"]
        fallo: dict[str, object] = {
            "protocol_version": VFS_PROTOCOL_VERSION,
            "job_id": job_id,
            "success": False,
            "message": "Pandora no terminó en 60s",
            "exit_code": None,
            "stdout": "",
            "stderr": "",
            "outputs": [],
            "rollback_state": "pending",
            "attestation": None,
            "tool_result": {"pandora_failure_kind": "timeout"},
        }
        await _reportar_como_worker(broker, job_id=job_id, result=fallo)
        listo, _ = await asyncio.wait({corrida}, timeout=0.2)
        assert not listo, "el resultado del worker no prueba que Pandora haya terminado"
        assert esc.settings.read_bytes() != SETTINGS_BYTES

        if job_vacio:
            await _reportar_salida_bridge(writer, secreto, broker=broker, job_id=job_id, exit_code=1)
        else:
            # Lo que manda el bridge si el Job sigue con procesos después de intentar terminarlo.
            await write_authenticated_message(
                writer,
                {
                    "protocol_version": VFS_PROTOCOL_VERSION,
                    "type": "event",
                    "event": "bridge_error",
                    "command": "terminate",
                    "job_id": job_id,
                    "job_object": broker._job_objects[job_id],
                    "message": "el Job conserva 1 proceso",
                    "kind": "termination_failed",
                },
                secreto,
            )
        with pytest.raises(PandoraTimeoutError if job_vacio else PandoraExecutionError):
            await asyncio.wait_for(corrida, timeout=5)
    finally:
        writer.close()
        with contextlib.suppress(VfsTeardownError):  # la instancia queda en cuarentena y el cierre lo repite
            await broker.close()

    assert (esc.settings.read_bytes() == SETTINGS_BYTES) is job_vacio
    assert (runner.aviso_de_settings is None) is job_vacio


# ---------------------------------------------------------------------------
# Servicio: salida, transacción y preflight
# ---------------------------------------------------------------------------


@pytest.fixture
async def gestores(tmp_path: pathlib.Path) -> Any:
    from sky_claw.app.db.locks import DistributedLockManager
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager

    locks = DistributedLockManager(tmp_path / "locks.db", default_ttl=5.0, max_retries=2, backoff_base=0.05)
    await locks.initialize()
    snapshots = FileSnapshotManager(snapshot_dir=tmp_path / "snapshots")
    await snapshots.initialize()
    yield {"lock_manager": locks, "snapshot_manager": snapshots}
    await locks.close()


def _journal() -> AsyncMock:
    journal = AsyncMock()
    journal.begin_transaction = AsyncMock(return_value=7)
    return journal


def _generacion_anterior(esc: SimpleNamespace) -> None:
    (esc.salida / "meshes").mkdir()
    (esc.salida / "meshes" / "0_master.hkx").write_bytes(b"anterior")


@pytest.mark.parametrize("terminado", [True, False])
async def test_la_salida_anterior_solo_vuelve_si_pandora_termino(
    tmp_path: pathlib.Path, gestores: dict[str, Any], terminado: bool
) -> None:
    esc = _escenario(tmp_path)
    _generacion_anterior(esc)
    exc = VfsJobTimeoutError("venció")
    broker = _BrokerFalso(exc if terminado else _con_veto(exc))
    broker.al_recibir = lambda: (esc.salida / "parcial.hkx").write_bytes(b"parcial")
    journal = _journal()
    servicio = PandoraPipelineService(**gestores, pandora_runner=_runner(esc, broker), journal=journal)

    resultado = await servicio.generate_animations()

    assert resultado["success"] is False
    respaldos = list(esc.juego.glob("Pandora_Output.rollback-*"))
    if terminado:
        assert (esc.salida / "meshes" / "0_master.hkx").read_bytes() == b"anterior"
        assert not (esc.salida / "parcial.hkx").exists()
        journal.mark_transaction_rolled_back.assert_awaited_once()
    else:
        assert (esc.salida / "parcial.hkx").exists(), "Pandora puede seguir escribiendo: no se toca"
        (respaldo,) = respaldos
        assert (respaldo / "meshes" / "0_master.hkx").read_bytes() == b"anterior"
        journal.mark_transaction_rolled_back.assert_not_awaited()
        journal.commit_transaction.assert_not_awaited()


@pytest.mark.parametrize("faltante", [None, *CAMPOS_BROKER])
async def test_pedir_brokered_sin_poder_cumplirlo_no_muta_nada(
    tmp_path: pathlib.Path,
    gestores: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    faltante: str | None,
) -> None:
    esc = _escenario(tmp_path)
    _generacion_anterior(esc)
    if faltante is None:
        monkeypatch.setattr(brokered_pandora, BARRERA, False)
        guardia = _resolver("brokered")
    else:
        guardia = _resolver("brokered", **{faltante: None})
    assert isinstance(guardia, VfsRequiredPandoraLanzador)
    runner = PandoraRunner(PandoraConfig(pandora_exe=esc.exe, game_path=esc.juego, lanzador=guardia))
    journal = _journal()
    antes = sorted(p.as_posix() for p in tmp_path.rglob("*") if "locks.db" not in p.name)

    with patch("sky_claw.local.tools.pandora_runner.run_capture", AsyncMock()) as local:
        resultado = await PandoraPipelineService(
            **gestores, pandora_runner=runner, journal=journal
        ).generate_animations()

    assert resultado["success"] is False
    if faltante is None:
        assert BARRERA in resultado["message"] and "standalone" in resultado["message"]
    else:
        assert "Pandora no se lanza fuera de MO2" in resultado["message"]
    con_etapa = [vars(r) for r in caplog.records if hasattr(r, "pipeline_stage")]
    assert con_etapa and all(r.get("tx_id", "ausente") is None for r in con_etapa), "sin transacción, tx_id va en None"
    local.assert_not_awaited()
    journal.begin_transaction.assert_not_awaited()
    assert sorted(p.as_posix() for p in tmp_path.rglob("*") if "locks.db" not in p.name) == antes


# ---------------------------------------------------------------------------
# 5. Una sola resolución para las dos superficies
# ---------------------------------------------------------------------------


def test_la_config_declara_el_backend_en_standalone(tmp_path: pathlib.Path) -> None:
    assert Config(tmp_path / "config.toml").pandora_backend == "standalone"


def _mo2(esc: SimpleNamespace) -> SimpleNamespace:
    return SimpleNamespace(data_root=esc.mo2, mods_dir=esc.mo2 / "mods", install_root=esc.mo2, root=esc.mo2)


def test_app_context_resuelve_el_lanzador_desde_la_clave_de_la_config(tmp_path: pathlib.Path) -> None:
    from sky_claw.app_context import AppContext

    esc = _escenario(tmp_path)
    comunes: dict[str, Any] = {
        "broker": MagicMock(),
        "instance_id": "inst",
        "active_profile": "Default",
        "mo2": _mo2(esc),
        "game": esc.juego,
    }

    lanzador = AppContext._resolver_lanzador_de_pandora(
        local_cfg=SimpleNamespace(pandora_backend="brokered"), **comunes
    )

    assert isinstance(lanzador, BrokeredPandoraLanzador)
    assert lanzador.motivo_para_no_lanzar(esc.exe, esc.juego) is None
    # Una config anterior, sin la clave, no cambia nada aunque haya broker.
    assert AppContext._resolver_lanzador_de_pandora(local_cfg=SimpleNamespace(), **comunes) is None


async def test_cerrar_el_broker_retira_el_lanzador() -> None:
    from sky_claw.app_context import AppContext

    ctx = object.__new__(AppContext)
    broker = MagicMock()
    broker.close = AsyncMock()
    ctx.vfs_broker = broker
    ctx.pandora_lanzador = MagicMock()

    await ctx._close_vfs_broker(broker)

    assert ctx.pandora_lanzador is None


def test_el_agente_usa_el_lanzador_inyectado(tmp_path: pathlib.Path) -> None:
    from sky_claw.app.agent.tools import AsyncToolRegistry

    esc = _escenario(tmp_path)
    lanzador = _lanzador(esc, MagicMock())
    registry = AsyncToolRegistry(
        registry=MagicMock(),
        mo2=_mo2(esc),  # type: ignore[arg-type]
        sync_engine=MagicMock(),
        local_cfg=SimpleNamespace(pandora_exe=str(esc.exe), skyrim_path=str(esc.juego)),
        pandora_lanzador=lanzador,
    )

    assert registry._resolve_pandora_runner().config.lanzador is lanzador


def test_el_servicio_de_la_gui_usa_el_lanzador_inyectado(tmp_path: pathlib.Path) -> None:
    esc = _escenario(tmp_path)
    lanzador = _lanzador(esc, MagicMock())
    resolver = MagicMock()
    resolver.get_skyrim_path = MagicMock(return_value=esc.juego)
    resolver.get_pandora_exe = MagicMock(return_value=esc.exe)
    servicio = PandoraPipelineService(
        lock_manager=MagicMock(), snapshot_manager=MagicMock(), path_resolver=resolver, lanzador=lanzador
    )

    assert servicio._ensure_runner().config.lanzador is lanzador


#: Los nombres que censan los tests de abajo; el paquete se parsea una sola vez.
_CENSADOS = frozenset(
    {
        "PandoraConfig",
        "PandoraPipelineService",
        "BrokeredPandoraLanzador",
        "resolve_pandora_lanzador",
        "AsyncToolRegistry",
        "SupervisorAgent",
        "build_orchestration_composition",
    }
)


@functools.cache
def _censo() -> dict[str, dict[str, list[ast.Call]]]:
    encontradas: dict[str, dict[str, list[ast.Call]]] = {nombre: {} for nombre in _CENSADOS}
    for archivo in sorted(PAQUETE.rglob("*.py")):
        fuente = archivo.read_text(encoding="utf-8")
        if not any(nombre in fuente for nombre in _CENSADOS):
            continue
        for nodo in ast.walk(ast.parse(fuente)):
            if isinstance(nodo, ast.Call):
                llamado = nodo.func.id if isinstance(nodo.func, ast.Name) else getattr(nodo.func, "attr", "")
                if llamado in _CENSADOS:
                    encontradas[llamado].setdefault(archivo.relative_to(PAQUETE).as_posix(), []).append(nodo)
    return encontradas


def _llamadas(nombre: str) -> dict[str, list[ast.Call]]:
    return _censo()[nombre]


def _kwarg(llamada: ast.Call, nombre: str) -> str | None:
    return next((ast.unparse(kw.value) for kw in llamada.keywords if kw.arg == nombre), None)


def test_toda_construccion_productiva_de_pandora_recibe_el_lanzador() -> None:
    """Censo de la familia: un ``PandoraConfig`` nuevo sin ``lanzador`` correría fuera de MO2 en silencio."""
    configs = _llamadas("PandoraConfig")
    assert set(configs) == {"app/agent/tools/__init__.py", "local/tools/pandora_service.py"}
    assert all(_kwarg(llamada, "lanzador") for llamadas in configs.values() for llamada in llamadas)

    # Los servicios reciben el lanzador directo (GUI) o ya puesto en el runner del registry (agente).
    servicios = _llamadas("PandoraPipelineService")
    assert set(servicios) == {"app/agent/tools/system_tools.py", "app/orchestrator/orchestration_composition.py"}
    (gui,) = servicios["app/orchestrator/orchestration_composition.py"]
    (agente,) = servicios["app/agent/tools/system_tools.py"]
    assert _kwarg(gui, "lanzador") == "pandora_lanzador"
    assert _kwarg(agente, "pandora_runner") == "pandora_runner"


def test_la_cadena_productiva_esta_completa_y_se_resuelve_una_vez() -> None:
    assert set(_llamadas("resolve_pandora_lanzador")) == {"app_context.py"}
    assert set(_llamadas("BrokeredPandoraLanzador")) == {"local/mo2/brokered_pandora.py"}
    (registry,) = _llamadas("AsyncToolRegistry")["app_context.py"]
    assert _kwarg(registry, "pandora_lanzador") == "self.pandora_lanzador"
    (gui,) = _llamadas("SupervisorAgent")["app/gui/_bootloader.py"]
    assert _kwarg(gui, "pandora_lanzador") == "ctx.pandora_lanzador"
    (composicion,) = _llamadas("build_orchestration_composition")["app/orchestrator/supervisor.py"]
    assert _kwarg(composicion, "pandora_lanzador") == "pandora_lanzador"


def test_sanear_el_contexto_retira_el_lanzador() -> None:
    """Hermano de ``_close_vfs_broker``: toda referencia que retiene el broker se limpia en los dos."""
    arbol = ast.parse((PAQUETE / "app_context.py").read_text(encoding="utf-8"))
    funcion = next(
        n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef) and n.name == "_sanitize_full_references"
    )
    asignados = {ast.unparse(t) for n in ast.walk(funcion) if isinstance(n, ast.Assign) for t in n.targets}
    assert "self.pandora_lanzador" in asignados
