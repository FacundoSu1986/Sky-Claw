"""H-3: una herramienta que terminó bien nunca calla que el historial no la registró.

El journal es el historial de Sky-Claw. Si el commit de una corrida exitosa falla, la transacción queda
``PENDING`` y, con el dueño muerto y seis horas después, ``sweep_stale_pending`` la marca como deshecha:
el historial afirma que se revirtió algo que sigue aplicado. Antes eso sólo salía por el log.

Contrato: el commit se reintenta una vez y, si vuelve a fallar, el resultado sigue siendo un éxito
(``success=True``, ``message=""``) y lleva ``aviso_historial``, que llega al operador y al agente.

El ancla enumera por AST TODOS los commits de ``sky_claw/`` y los reparte en dos grupos: los que pasan por
``commitear_o_avisar`` y los que no, cada uno con su motivo. Un commit nuevo rompe el test hasta que se lo
clasifica, y uno que use el helper no pasa hasta que tenga acá su receta de comportamiento.
"""

from __future__ import annotations

import ast
import asyncio
import json
import pathlib
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sky_claw.app.agent.tools import synthesis_tools, system_tools
from sky_claw.app.db.journal import JournalTransactionError, OperationJournal, TransactionStatus
from sky_claw.app.db.locks import DistributedLockManager
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.app.gui.controllers.loot_resultado import extraer_resumen_loot
from sky_claw.app.gui.controllers.ritual_runner import summarize_ritual_result
from sky_claw.local.tools import cierre_historial
from sky_claw.local.tools.cierre_historial import AVISO_HISTORIAL, commitear_o_avisar
from sky_claw.local.tools.grass_cache_service import GrassCacheService
from sky_claw.local.tools.synthesis_runner import SynthesisResult, SynthesisRunner
from sky_claw.local.tools.synthesis_service import SynthesisPipelineService
from sky_claw.local.tools.tool_result import aviso_de_historial, normalize_tool_result
from tests import test_execute_synthesis_flight_report as _synthesis_promocion
from tests import test_grass_cache_service as _grass
from tests import test_loot_service as _loot
from tests import test_pandora_service as _pandora
from tests import test_synthesis_rollback_honesto as _synthesis
from tests import test_xedit_service as _xedit
from tests._loot_evidencia import sembrar_sort_loot_commiteado
from tests.test_synthesis_rollback_honesto import mock_path_resolver as resolver_de_synthesis  # noqa: F401 — fixture

_RAIZ = pathlib.Path(__file__).resolve().parents[1] / "sky_claw"
_METODOS_DE_COMMIT = frozenset({"commit_transaction", "commit_staged"})
_HELPER = "commitear_o_avisar"


# =============================================================================
# Ancla: el conjunto de commits del journal, enumerado y congelado
# =============================================================================

#: Funciones que confirman una corrida ya aplicada y por eso pasan por el helper.
_CON_AVISO: frozenset[str] = frozenset(
    {
        "local/tools/loot_service.py::LootSortingService.sort_load_order",
        "local/tools/pandora_service.py::PandoraPipelineService.generate_animations",
        "local/tools/xedit_service.py::XEditPipelineService.execute_patch",
        "local/tools/xedit_service.py::XEditPipelineService.quick_auto_clean",
        "local/tools/grass_cache_service.py::GrassCacheService._journal_close",
        "local/tools/synthesis_service.py::SynthesisPipelineService.execute_pipeline",
        "app/orchestrator/tool_strategies/execute_synthesis.py::ExecuteSynthesisPipelineStrategy.execute",
        "app/orchestrator/tool_strategies/execute_synthesis.py"
        "::ExecuteSynthesisPipelineStrategy._resolver_staged_tras_cancelacion",
    }
)

#: Commits directos, cada uno con el motivo por el que un fallo NO queda callado.
_COMMITS_DIRECTOS: dict[str, str] = {
    "local/tools/cierre_historial.py::commitear_o_avisar": "es el helper",
    "app/orchestrator/tool_strategies/execute_synthesis.py::ExecuteSynthesisPipelineStrategy.execute": (
        "le pasa ``commit_staged`` al helper"
    ),
    "app/orchestrator/tool_strategies/execute_synthesis.py"
    "::ExecuteSynthesisPipelineStrategy._resolver_staged_tras_cancelacion": "le pasa ``commit_staged`` al helper",
    "app/db/journal.py::OperationJournal.transaction": "context manager: el fallo propaga al caller",
    "app/db/journal.py::OperationJournal.log_operation": "marca rolled_back y propaga",
    "app/db/journal.py::StagingJournal.commit_transaction": "delega en el journal real",
    "app/db/journal.py::StagingJournal.commit_staged": "delega en el journal real; lo llama el helper",
    "app/db/rollback_manager.py::RollbackManager.commit_transaction": "delega en el journal",
    "app/orchestrator/sync_engine.py::SyncEngine.execute_file_operation": "el fallo revierte el archivo y propaga",
    "app/orchestrator/sync_engine.py::SyncEngine._check_and_update_mod": (
        "propaga; producción construye SyncEngine sin rollback_manager (ver el test de abajo)"
    ),
    "local/mo2/wrye_bash_binding.py::PreparedWryeBackend._bajo_reserva": (
        "propaga y retiene la reserva: la etapa exige la transacción COMMITTED"
        " (test_wb315_prepared_binding.py, caso ``commit-error``)"
    ),
    "local/tools/dyndolod_service.py::DynDOLODPipelineService.execute": (
        "commitea antes de confirmar los move-aside: el fallo revierte la salida"
        " (test_dyndolod_service.py::test_fallo_de_commit_restaura_la_salida_previa)"
    ),
    "local/tools/vramr_service.py::VRAMrPipelineService.execute_pipeline": (
        "el fallo limpia la salida y marca rolled_back; producción no la construye (ver el test de abajo)"
    ),
}


def _funciones_que(usan: Callable[[ast.AST], bool]) -> set[str]:
    """``ruta::Clase.funcion`` de cada función de ``sky_claw/`` que contiene un nodo que cumple ``usan``."""
    encontradas: set[str] = set()

    def _visitar(nodo: ast.AST, ruta: str, nombres: tuple[str, ...]) -> None:
        for hijo in ast.iter_child_nodes(nodo):
            if usan(hijo):
                encontradas.add(f"{ruta}::{'.'.join(nombres[:2])}")
            es_ambito = isinstance(hijo, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            _visitar(hijo, ruta, (*nombres, hijo.name) if es_ambito else nombres)  # type: ignore[attr-defined]

    for archivo in sorted(_RAIZ.rglob("*.py")):
        _visitar(ast.parse(archivo.read_text(encoding="utf-8")), archivo.relative_to(_RAIZ).as_posix(), ())
    return encontradas


def test_todo_commit_del_journal_esta_clasificado() -> None:
    """Un commit nuevo rompe acá hasta decidir si avisa o por qué su fallo no queda callado."""
    # Referencia, no llamada: ``commit=journal.commit_staged`` también confirma.
    encontrados = _funciones_que(lambda n: isinstance(n, ast.Attribute) and n.attr in _METODOS_DE_COMMIT)
    assert encontrados == set(_COMMITS_DIRECTOS)


def test_las_corridas_ya_aplicadas_pasan_por_el_helper() -> None:
    usuarios = _funciones_que(
        lambda n: isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == _HELPER
    )
    assert usuarios == _CON_AVISO


def _construye(nodo: ast.AST, clase: str) -> bool:
    return isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id == clase


def test_los_commits_excluidos_por_no_correr_siguen_sin_correr() -> None:
    """Si producción empieza a usarlos, la exclusión de arriba deja de valer y hay que pasarlos por el helper."""
    assert _funciones_que(lambda n: _construye(n, "VRAMrPipelineService")) == set()
    assert _funciones_que(lambda n: _construye(n, "SyncEngine")) != set()
    con_journal = _funciones_que(
        lambda n: (
            _construye(n, "SyncEngine") and any(k.arg in {"rollback_manager", None} for k in n.keywords)  # type: ignore[attr-defined]
        )
    )
    assert con_journal == set()


# =============================================================================
# El helper
# =============================================================================


@pytest.fixture(autouse=True)
def _sin_pausa(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(cierre_historial, "PAUSA_ANTES_DE_REINTENTAR_S", 0.0)
    yield


@pytest.fixture
async def journal(tmp_path: pathlib.Path) -> AsyncIterator[OperationJournal]:
    j = OperationJournal(tmp_path / "historial.db")
    await j.open()
    yield j
    await j.close()


async def _estado(journal: OperationJournal, tx_id: int) -> TransactionStatus:
    tx = await journal.get_transaction(tx_id)
    assert tx is not None
    return tx.status


async def test_helper_commitea_a_la_primera_sin_reintentar(journal: OperationJournal) -> None:
    tx_id = await journal.begin_transaction("prueba")
    with patch.object(journal, "commit_transaction", wraps=journal.commit_transaction) as commit:
        assert await commitear_o_avisar(journal, tx_id, herramienta="LOOT") is None
    assert commit.await_count == 1
    assert await _estado(journal, tx_id) is TransactionStatus.COMMITTED


async def test_helper_no_avisa_si_el_primer_commit_si_habia_llegado_a_la_base(journal: OperationJournal) -> None:
    """El commit entró pero la llamada falló: el reintento dice «not pending» y no es un fallo de historial."""
    tx_id = await journal.begin_transaction("prueba")
    real = journal.commit_transaction

    async def _entra_y_falla(transaction_id: int) -> None:
        await real(transaction_id)
        raise JournalTransactionError("se cortó después de escribir", transaction_id=transaction_id)

    with patch.object(journal, "commit_transaction", side_effect=_entra_y_falla) as commit:
        assert await commitear_o_avisar(journal, tx_id, herramienta="LOOT") is None
    assert commit.await_count == 2
    assert await _estado(journal, tx_id) is TransactionStatus.COMMITTED


async def test_helper_avisa_aunque_tampoco_pueda_leer_el_historial() -> None:
    roto = MagicMock()
    roto.commit_transaction = AsyncMock(side_effect=OSError("disco lleno"))
    roto.get_transaction = AsyncMock(side_effect=OSError("disco lleno"))
    assert await commitear_o_avisar(roto, 7, herramienta="LOOT") == AVISO_HISTORIAL


@pytest.mark.parametrize("en_que_intento", [1, 2])
async def test_helper_no_se_traga_una_cancelacion(en_que_intento: int) -> None:
    fallos: list[BaseException] = [OSError("ocupada")] * (en_que_intento - 1) + [asyncio.CancelledError()]
    roto = MagicMock()
    roto.commit_transaction = AsyncMock(side_effect=fallos)
    with pytest.raises(asyncio.CancelledError):
        await commitear_o_avisar(roto, 7, herramienta="LOOT")
    assert roto.commit_transaction.await_count == en_que_intento


# =============================================================================
# Las herramientas: una receta por cada usuario del helper
# =============================================================================


@dataclass
class _Entorno:
    tmp_path: pathlib.Path
    journal: OperationJournal
    locks: DistributedLockManager
    snapshots: FileSnapshotManager
    #: Los fixtures ajenos se piden por receta: el de Synthesis arma un árbol que las demás no esperan.
    pedir_fixture: Callable[[str], Any]


@pytest.fixture
async def entorno(
    tmp_path: pathlib.Path, journal: OperationJournal, request: pytest.FixtureRequest
) -> AsyncIterator[_Entorno]:
    locks = DistributedLockManager(
        tmp_path / "locks.db", default_ttl=5.0, max_retries=2, backoff_base=0.05, backoff_max=0.2
    )
    await locks.initialize()
    carpeta = tmp_path / "snapshots"
    carpeta.mkdir()
    snapshots = FileSnapshotManager(snapshot_dir=carpeta)
    await snapshots.initialize()
    yield _Entorno(tmp_path, journal, locks, snapshots, request.getfixturevalue)
    await locks.close()


#: Prepara la herramienta y devuelve la corrida lista para lanzar (el commit se rompe entre las dos cosas).
_Corrida = Callable[[], Awaitable[dict[str, Any]]]


async def _receta_loot(e: _Entorno) -> _Corrida:
    resolver, _plugins = _loot._preparar_load_order(e.tmp_path)
    servicio = _loot._make_service_con_journal(
        e.locks, e.snapshots, _loot._runner_exitoso_atribuible(), e.journal, resolver
    )
    return servicio.sort_load_order


async def _receta_pandora(e: _Entorno) -> _Corrida:
    juego = _pandora._crear_game(e.tmp_path)
    servicio = _pandora._svc_with_journal(
        e.locks,
        e.snapshots,
        _pandora._runner_returning(juego),
        e.journal,  # type: ignore[arg-type]
        juego,
    )
    return servicio.generate_animations


def _servicio_xedit(e: _Entorno) -> tuple[Any, MagicMock]:
    resolver = MagicMock()
    exe = e.tmp_path / "xEdit.exe"
    exe.touch()
    juego = e.tmp_path / "Skyrim"
    juego.mkdir()
    resolver.get_xedit_path = MagicMock(return_value=exe)
    resolver.get_skyrim_path = MagicMock(return_value=juego)
    servicio = _xedit._service_real_journal(
        e.locks, e.snapshots, e.journal, resolver, AsyncMock(), preflight=_xedit._preflight_verde()
    )
    return servicio, resolver


async def _receta_xedit_patch(e: _Entorno) -> _Corrida:
    servicio, _resolver = _servicio_xedit(e)
    plugin = e.tmp_path / "TestMod.esp"
    plugin.write_bytes(b"TES4")
    servicio._ensure_patch_orchestrator = MagicMock(return_value=_xedit._orchestrator_exitoso(plugin))
    reporte = MagicMock(total_conflicts=2, critical_conflicts=0, plugin_pairs=[])
    return lambda: servicio.execute_patch(reporte, plugin)


async def _receta_quick_auto_clean(e: _Entorno) -> _Corrida:
    servicio, resolver = _servicio_xedit(e)
    _xedit._preparar_dirty_masters(resolver)
    servicio._ensure_xedit_runner = MagicMock(return_value=_xedit._runner_clean(success=True))
    return servicio.quick_auto_clean


async def _receta_grass(e: _Entorno) -> _Corrida:
    await sembrar_sort_loot_commiteado(
        e.journal,
        e.tmp_path / "mo2" / "profiles" / "Default" / "loadorder.txt",
        agent_id=GrassCacheService.LOOT_AGENT_ID,
    )
    servicio, _colab = _grass._servicio(e.tmp_path, journal=e.journal)
    return lambda: servicio.generate(_grass._PAYLOAD)


async def _receta_synthesis_directa(e: _Entorno) -> _Corrida:
    """La ruta sin clon: el servicio commitea en el journal real con la salida ya en su lugar."""
    servicio = SynthesisPipelineService(
        lock_manager=e.locks,
        snapshot_manager=e.snapshots,
        journal=e.journal,
        path_resolver=e.pedir_fixture("resolver_de_synthesis"),
        event_bus=AsyncMock(),
        pipeline_config_path=e.tmp_path / "nonexistent_pipeline.json",
        synthesis_settings_path=e.tmp_path / "PipelineSettings.json",
    )
    esp = e.tmp_path / "MO2" / "overwrite" / "Synthesis.esp"
    esp.touch()
    resultado = SynthesisResult(
        success=True,
        output_esp=esp,
        return_code=0,
        stdout="OK",
        stderr="",
        patchers_executed=["patcher_a"],
        errors=[],
    )

    async def _correr() -> dict[str, Any]:
        with (
            patch.object(SynthesisRunner, "run_pipeline", new_callable=AsyncMock, return_value=resultado),
            patch.object(SynthesisRunner, "validate_synthesis_esp", new_callable=AsyncMock, return_value=True),
            patch.dict("os.environ", _synthesis._env_de_tools(e.tmp_path)),
        ):
            return await servicio.execute_pipeline(patcher_ids=["patcher_a"])

    return _correr


async def _receta_synthesis_promovida(e: _Entorno) -> _Corrida:
    """El clon ya se promovió al perfil real cuando se confirma la transacción diferida."""
    clon = _synthesis_promocion._fake_clone(e.tmp_path)
    estrategia = _synthesis_promocion._strategy(e.journal, clon, promoted=True)
    return lambda: estrategia.execute({"patcher_ids": ["a"]})


_RECETAS: dict[str, Callable[[_Entorno], Awaitable[_Corrida]]] = {
    "local/tools/loot_service.py::LootSortingService.sort_load_order": _receta_loot,
    "local/tools/pandora_service.py::PandoraPipelineService.generate_animations": _receta_pandora,
    "local/tools/xedit_service.py::XEditPipelineService.execute_patch": _receta_xedit_patch,
    "local/tools/xedit_service.py::XEditPipelineService.quick_auto_clean": _receta_quick_auto_clean,
    "local/tools/grass_cache_service.py::GrassCacheService._journal_close": _receta_grass,
    "local/tools/synthesis_service.py::SynthesisPipelineService.execute_pipeline": _receta_synthesis_directa,
    "app/orchestrator/tool_strategies/execute_synthesis.py::ExecuteSynthesisPipelineStrategy.execute": (
        _receta_synthesis_promovida
    ),
}

#: Usa el helper pero corre en una cancelación: no hay resultado que devolver. Su test es el de abajo.
_SIN_RESULTADO = (
    "app/orchestrator/tool_strategies/execute_synthesis.py"
    "::ExecuteSynthesisPipelineStrategy._resolver_staged_tras_cancelacion"
)


def test_cada_usuario_del_helper_tiene_su_receta() -> None:
    assert set(_RECETAS) | {_SIN_RESULTADO} == _CON_AVISO


def _romper_commits(journal: OperationJournal, *, cuantos: int) -> Any:
    """Los primeros ``cuantos`` commits fallan; los siguientes llegan a la base."""
    real = journal.commit_transaction
    llamados = 0

    async def _commit(transaction_id: int) -> None:
        nonlocal llamados
        llamados += 1
        if llamados <= cuantos:
            raise JournalTransactionError("database or disk is full", transaction_id=transaction_id)
        await real(transaction_id)

    return patch.object(journal, "commit_transaction", side_effect=_commit)


async def _correr_con_commits_rotos(
    receta: Callable[[_Entorno], Awaitable[_Corrida]], entorno: _Entorno, *, cuantos: int
) -> tuple[dict[str, Any], int, TransactionStatus]:
    corrida = await receta(entorno)
    previas = {tx.transaction_id for tx in await entorno.journal.list_recent_transactions(limit=50)}
    with _romper_commits(entorno.journal, cuantos=cuantos) as commit:
        resultado = await corrida()
    (nueva,) = [
        tx for tx in await entorno.journal.list_recent_transactions(limit=50) if tx.transaction_id not in previas
    ]
    return resultado, commit.await_count, nueva.status


@pytest.mark.parametrize("herramienta", sorted(_RECETAS))
async def test_un_fallo_suelto_del_historial_se_reintenta_y_no_molesta(herramienta: str, entorno: _Entorno) -> None:
    resultado, intentos, estado = await _correr_con_commits_rotos(_RECETAS[herramienta], entorno, cuantos=1)

    assert resultado["success"] is True, resultado
    assert "aviso_historial" not in resultado
    assert intentos == 2
    assert estado is TransactionStatus.COMMITTED


@pytest.mark.parametrize("herramienta", sorted(_RECETAS))
async def test_si_el_historial_falla_dos_veces_el_resultado_lo_dice(herramienta: str, entorno: _Entorno) -> None:
    resultado, intentos, estado = await _correr_con_commits_rotos(_RECETAS[herramienta], entorno, cuantos=99)

    assert resultado["success"] is True, resultado  # los cambios quedaron aplicados: no es un fallo
    assert resultado["message"] == ""
    assert resultado["aviso_historial"] == AVISO_HISTORIAL
    assert intentos == 2
    assert estado is TransactionStatus.PENDING  # y no una reversión que nunca ocurrió


@pytest.mark.parametrize("herramienta", sorted(_RECETAS))
async def test_sin_fallos_el_resultado_no_trae_aviso(herramienta: str, entorno: _Entorno) -> None:
    resultado, intentos, estado = await _correr_con_commits_rotos(_RECETAS[herramienta], entorno, cuantos=0)

    assert resultado["success"] is True, resultado
    assert "aviso_historial" not in resultado
    assert intentos == 1
    assert estado is TransactionStatus.COMMITTED


@pytest.mark.parametrize(("fallos", "queda_critico"), [(1, False), (99, True)])
async def test_synthesis_cancelada_tras_promover_reintenta_y_si_no_alerta(
    fallos: int, queda_critico: bool, entorno: _Entorno, caplog: pytest.LogCaptureFixture
) -> None:
    """Cancelada con los cambios ya en el perfil real: no hay resultado, queda el CRITICAL con la TX."""
    from tests import test_execute_synthesis_cancelacion as cancelacion

    clon = cancelacion._fake_clone(entorno.tmp_path)
    flujo = cancelacion._FlowCanceladoEnPromote(clon, desenlace="aplicada")
    estrategia = cancelacion._strategy(entorno.journal, flujo)  # type: ignore[arg-type]

    with _romper_commits(entorno.journal, cuantos=fallos) as commit, pytest.raises(asyncio.CancelledError):
        await estrategia.execute({})

    assert commit.await_count == 2
    (tx,) = await entorno.journal.list_recent_transactions(limit=5)
    assert tx.status is (TransactionStatus.PENDING if queda_critico else TransactionStatus.COMMITTED)
    criticos = [r for r in caplog.records if r.levelname == "CRITICAL" and str(tx.transaction_id) in r.getMessage()]
    assert bool(criticos) is queda_critico


# =============================================================================
# El aviso llega a quien tiene que leerlo
# =============================================================================


def test_aviso_de_historial_solo_acepta_texto() -> None:
    assert aviso_de_historial({"aviso_historial": f" {AVISO_HISTORIAL} "}) == AVISO_HISTORIAL
    for raro in ({}, {"aviso_historial": None}, {"aviso_historial": "  "}, {"aviso_historial": True}, None, "texto"):
        assert aviso_de_historial(raro) is None


def test_el_aviso_no_convierte_el_exito_en_fallo() -> None:
    normalizado = normalize_tool_result({"success": True, "message": "", "aviso_historial": AVISO_HISTORIAL})
    assert normalizado["success"] is True
    assert normalizado["message"] == ""


def test_el_cartel_de_la_gui_muestra_el_aviso() -> None:
    texto, tipo = summarize_ritual_result(
        "pandora", {"success": True, "message": "", "aviso_historial": AVISO_HISTORIAL}
    )
    assert tipo == "warning"
    assert "completado" in texto
    assert AVISO_HISTORIAL in texto


def test_el_panel_de_loot_muestra_el_aviso_y_no_queda_en_verde() -> None:
    base = {"success": True, "outcome": "changed"}
    limpio = extraer_resumen_loot(base)
    con_aviso = extraer_resumen_loot({**base, "aviso_historial": AVISO_HISTORIAL})
    assert limpio is not None and con_aviso is not None
    assert (limpio.tono, limpio.aviso_historial) == ("positive", None)
    assert (con_aviso.tono, con_aviso.aviso_historial) == ("warning", AVISO_HISTORIAL)


async def test_el_agente_recibe_el_aviso_de_loot() -> None:
    servicio = MagicMock()
    servicio.sort_load_order = AsyncMock(return_value={"success": True, "aviso_historial": AVISO_HISTORIAL})
    salida = json.loads(await system_tools.run_loot_sort(servicio, profile="Default"))
    assert salida["success"] is True
    assert salida["aviso_historial"] == AVISO_HISTORIAL


@pytest.mark.parametrize("aviso", [None, AVISO_HISTORIAL])
async def test_el_agente_recibe_el_aviso_de_pandora(aviso: str | None) -> None:
    from sky_claw.local.tools.pandora_service import PandoraPipelineService

    crudo: dict[str, Any] = {"success": True, "message": "", "return_code": 0}
    if aviso is not None:
        crudo["aviso_historial"] = aviso
    with patch.object(PandoraPipelineService, "generate_animations", AsyncMock(return_value=crudo)):
        salida = json.loads(
            await system_tools.run_pandora(MagicMock(), lock_manager=MagicMock(), snapshot_manager=MagicMock())
        )
    assert salida["success"] is True
    assert salida.get("aviso_historial") == aviso


def test_el_agente_y_el_chat_reciben_el_aviso_de_synthesis() -> None:
    trabajo = synthesis_tools.TrabajoDeSynthesis(id="t1", parametros={}, iniciado_en=0.0, estado="exitoso")
    trabajo.resultado = {"success": True, "message": "", "aviso_historial": AVISO_HISTORIAL}
    trabajo.terminado_en = 60.0
    assert trabajo.resumen()["resultado"]["aviso_historial"] == AVISO_HISTORIAL
    assert AVISO_HISTORIAL in synthesis_tools._aviso_de_fin(trabajo)

    trabajo.resultado = {"success": True, "message": ""}
    assert AVISO_HISTORIAL not in synthesis_tools._aviso_de_fin(trabajo)
