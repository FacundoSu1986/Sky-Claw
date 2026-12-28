"""Los guards que consumen la evidencia de LOOT exigen informe y manifiesto de la MISMA TX.

``LootSortingService._emit_flight_report`` decide con ``_informe_fue_superado`` y
DESPUÉS persiste el informe (post-lock, diseño deliberado de Codex #249). En esa
ventana otro sort —la otra superficie: GUI vs agente LLM— puede journalizar su
manifiesto STARTED; el informe viejo aterriza con id MAYOR y queda como «última
operación LOOT» del perfil. Un guard que sólo mira esa última op libera la etapa
mientras el sort nuevo corre: falso verde transitorio.

La propiedad que se sostiene del lado LECTOR: *un FlightReport commiteado sólo
libera la etapa si el último manifiesto LOOT bajo el perfil pertenece a la MISMA
transacción que el informe*. Vale para TODO consumidor de esa evidencia, así que
los casos se parametrizan sobre la familia entera y un censo AST congela quién la
consume: un guard nuevo que lea el informe de LOOT por su cuenta rompe el ancla.
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Awaitable, Callable
from unittest.mock import MagicMock

import pytest

from sky_claw.app.db.journal import OperationJournal, OperationStatus, OperationType
from sky_claw.app.orchestrator.preview.action_manifest import build_action_manifest
from sky_claw.app.orchestrator.preview.flight_report import compose_flight_report_from_journal
from sky_claw.local.mo2.wrye_bash_binding import _guard_orden_bajo_lease
from sky_claw.local.tools.grass_cache_service import GrassCacheService
from sky_claw.local.tools.loot_service import LootSortingService
from sky_claw.local.tools.stage_readiness import capturar_perfil, construir_evidencia_frescura
from sky_claw.local.tools.wrye_bash_service import WryeBashPipelineService

_RAIZ = pathlib.Path(__file__).resolve().parents[1]
_PAQUETE = _RAIZ / "sky_claw"
_AGENTE = LootSortingService.AGENT_ID

#: Un guard es una función ``(journal, instancia_mo2, perfil) -> motivo | None``.
_Guard = Callable[[OperationJournal, pathlib.Path, str], Awaitable[str | None]]


async def _guard_wrye_bash(journal: OperationJournal, instancia: pathlib.Path, perfil: str) -> str | None:
    resolver = MagicMock()
    resolver.get_skyrim_path.return_value = instancia.parent / "Skyrim"
    resolver.get_mo2_instance_data_root.return_value = instancia
    servicio = WryeBashPipelineService(path_resolver=resolver, journal=journal)
    return await servicio._stage_guard(profile=perfil)


async def _guard_grass(journal: OperationJournal, instancia: pathlib.Path, perfil: str) -> str | None:
    servicio = GrassCacheService(lock_manager=MagicMock(), snapshot_manager=MagicMock(), journal=journal)
    return await servicio._stage_guard(force=False, perfil=instancia / "profiles" / perfil)


#: La familia de guards que consumen el informe de LOOT, por ``archivo:Clase.método``.
#: El censo AST de abajo debe coincidir con estas claves por igualdad literal.
_GUARDS: dict[str, _Guard] = {
    "sky_claw/local/mo2/wrye_bash_binding.py:_guard_orden_bajo_lease": _guard_orden_bajo_lease,
    "sky_claw/local/tools/wrye_bash_service.py:WryeBashPipelineService._stage_guard": _guard_wrye_bash,
    "sky_claw/local/tools/grass_cache_service.py:GrassCacheService._stage_guard": _guard_grass,
}


async def _manifiesto(journal: OperationJournal, target: pathlib.Path, *, completar: bool) -> int:
    """Abre una TX de sort LOOT y persiste su manifiesto como lo hace el servicio real."""
    tx_id = await journal.begin_transaction(description="loot_sort", agent_id=_AGENTE)
    manifiesto = build_action_manifest(
        ritual_id=f"loot-sort-{tx_id}",
        tool="LOOT",
        tool_version="test",
        target_files=[str(target)],
        snapshots=[],
        summary="Ordenar orden de carga con LOOT.",
    )
    if completar:
        await journal.persist_action_manifest(manifiesto, agent_id=_AGENTE, transaction_id=tx_id)
    else:
        # Sort en curso: el manifiesto quedó STARTED (begin sin complete).
        await journal.begin_operation(
            _AGENTE,
            OperationType.FILE_MODIFY,
            str(target),
            transaction_id=tx_id,
            metadata=manifiesto.model_dump(mode="json"),
        )
    return tx_id


async def _informe(journal: OperationJournal, tx_id: int) -> None:
    """Persiste el informe de ``tx_id`` SIN pasar por la supresión de tardíos.

    Es exactamente lo que ocurre en la ventana TOCTOU: ``_informe_fue_superado``
    ya contestó «no» y el otro sort manifestó antes de ``persist_flight_report``.
    """
    informe = await compose_flight_report_from_journal(journal, transaction_id=tx_id)
    # P0-C: los guards positivos exigen la captura autenticada del perfil, tal
    # como la emite el LootSortingService real dentro del lock del sort.
    perfil = pathlib.Path(informe.files_touched[0]).parent
    informe = informe.model_copy(update={"evidencia_frescura": construir_evidencia_frescura(capturar_perfil(perfil))})
    await journal.persist_flight_report(informe, agent_id=_AGENTE, transaction_id=tx_id)


@pytest.fixture
def instancia(tmp_path: pathlib.Path) -> pathlib.Path:
    raiz = tmp_path / "mo2"
    plugins = raiz / "profiles" / "P" / "plugins.txt"
    plugins.parent.mkdir(parents=True)
    plugins.write_bytes(b"*Skyrim.esm\n")
    (plugins.parent / "loadorder.txt").write_bytes(b"Skyrim.esm\n")
    (plugins.parent / "modlist.txt").write_bytes(b"+Base\n")
    return raiz.resolve()


@pytest.mark.parametrize("clave", sorted(_GUARDS))
async def test_informe_tardio_con_manifiesto_de_otra_tx_no_libera_la_etapa(
    clave: str, instancia: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    """Estado del journal tras la ventana: manifiesto B (STARTED) con id MENOR que
    el informe A commiteado. El último manifiesto bajo el perfil es de B ≠ A."""
    target = instancia / "profiles" / "P" / "plugins.txt"
    journal = OperationJournal(tmp_path / "journal.db")
    await journal.open()
    try:
        tx_a = await _manifiesto(journal, target, completar=True)
        await journal.commit_transaction(tx_a)
        await _manifiesto(journal, target, completar=False)  # sort B en curso
        await _informe(journal, tx_a)  # el informe de A aterriza tarde

        # Precondición: sin esta propiedad el guard vería el informe como último.
        ultima = await journal.get_last_operation(
            _AGENTE,
            statuses=[OperationStatus.STARTED, OperationStatus.COMPLETED],
            bajo_raiz=instancia / "profiles" / "P",
        )
        assert ultima is not None and (ultima.metadata or {}).get("kind") == "flight_report"

        veredicto = await _GUARDS[clave](journal, instancia, "P")
    finally:
        await journal.close()

    assert veredicto is not None, f"{clave} liberó la etapa con un sort LOOT de otra TX en curso"


@pytest.mark.parametrize("clave", sorted(_GUARDS))
async def test_informe_de_la_misma_tx_que_el_ultimo_manifiesto_libera(
    clave: str, instancia: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    """Control: el informe de la TX dueña del último manifiesto sí libera la etapa
    (la propiedad no debe convertir el camino feliz en un falso rojo)."""
    target = instancia / "profiles" / "P" / "plugins.txt"
    journal = OperationJournal(tmp_path / "journal.db")
    await journal.open()
    try:
        tx_viejo = await _manifiesto(journal, target, completar=True)
        await journal.commit_transaction(tx_viejo)
        await _informe(journal, tx_viejo)
        tx_a = await _manifiesto(journal, target, completar=True)
        await journal.commit_transaction(tx_a)
        await _informe(journal, tx_a)

        veredicto = await _GUARDS[clave](journal, instancia, "P")
    finally:
        await journal.close()

    assert veredicto is None, f"{clave} rechazó un informe vigente: {veredicto}"


@pytest.mark.parametrize("clave", sorted(_GUARDS))
async def test_informe_sin_manifiesto_bajo_el_perfil_falla_cerrado(
    clave: str, instancia: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    """Un informe commiteado sin ningún manifiesto bajo el perfil no prueba qué
    transacción ordenó el load order: no hay contra qué comparar → fail-closed."""
    target = instancia / "profiles" / "P" / "plugins.txt"
    journal = OperationJournal(tmp_path / "journal.db")
    await journal.open()
    try:
        tx_id = await journal.begin_transaction(description="loot_sort", agent_id=_AGENTE)
        op_id = await journal.begin_operation(
            _AGENTE,
            OperationType.FILE_MODIFY,
            str(target),
            transaction_id=tx_id,
            metadata={
                "kind": "flight_report",
                "ritual_id": f"loot-sort-{tx_id}",
                "transaction_status": "committed",
                "files_touched": [str(target)],
            },
        )
        await journal.complete_operation(op_id)
        await journal.commit_transaction(tx_id)

        veredicto = await _GUARDS[clave](journal, instancia, "P")
    finally:
        await journal.close()

    assert veredicto is not None


def _funciones_que_nombran(nombre: str) -> set[str]:
    """``archivo:Clase.método`` de cada función de producción que nombra ``nombre``."""
    encontradas: set[str] = set()
    for archivo in sorted(_PAQUETE.rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"), filename=str(archivo))
        relativo = archivo.relative_to(_RAIZ).as_posix()

        def _visitar(nodo: ast.AST, prefijo: str, relativo: str = relativo) -> None:
            for hijo in ast.iter_child_nodes(nodo):
                if isinstance(hijo, ast.ClassDef):
                    _visitar(hijo, f"{prefijo}{hijo.name}.")
                elif isinstance(hijo, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if any(isinstance(n, ast.Name) and n.id == nombre for n in ast.walk(hijo)):
                        encontradas.add(f"{relativo}:{prefijo}{hijo.name}")
                else:
                    _visitar(hijo, prefijo)

        _visitar(arbol, "")
    return encontradas


# ---------------------------------------------------------------------------
# RC6 suma la revalidación dentro del bloqueo de orden de carga del backend WB315.
# Se somete a los mismos casos con journal real que los dos guards de entrada.
# Re-pin P0-C (§11.4): los 3 censos siguen siendo IGUALDAD LITERAL, sin
# ``<=``/``issubset`` ni conteos tolerantes. Racional: la primitiva ÚNICA
# ``evaluar_evidencia_loot_con_informe`` devuelve ``(EvidenciaLoot, entrada)``;
# los guards NO la consultan por su cuenta sino a través de la capa compartida
# ``stage_readiness.evaluar_guard_etapa5``, que además valida la frescura del
# perfil. El wrapper de conveniencia ``evaluar_evidencia_loot`` delega en ella
# (no duplica la regla) y la supresión de informes tardíos conserva su propio
# acceso a ``ultimo_manifiesto_loot``. Un cuarto consumidor, una llamada directa
# a ``is_flight_report_committed`` o un guard nuevo sin parametrizar ROMPEN acá.
# ---------------------------------------------------------------------------


def test_la_familia_de_guards_consumidores_esta_congelada() -> None:
    """Censo 1/3: exactamente los tres guards de ``_GUARDS`` usan la capa compartida."""
    assert _funciones_que_nombran("evaluar_guard_etapa5") == {
        "sky_claw/local/mo2/wrye_bash_binding.py:_guard_orden_bajo_lease",
        "sky_claw/local/tools/wrye_bash_service.py:WryeBashPipelineService._stage_guard",
        "sky_claw/local/tools/grass_cache_service.py:GrassCacheService._stage_guard",
    }
    assert _funciones_que_nombran("evaluar_guard_etapa5") == set(_GUARDS)
    # Y la primitiva única tiene exactamente DOS consumidores: el wrapper del
    # contrato y la capa compartida (ningún servicio la llama a escondidas).
    assert _funciones_que_nombran("evaluar_evidencia_loot_con_informe") == {
        "sky_claw/app/db/journal_contracts.py:evaluar_evidencia_loot",
        "sky_claw/local/tools/stage_readiness.py:_orden_confirmado",
    }
    # La transición 5→6 confirma el mismo sort antes de publicar el recibo.
    # El segundo consumidor no emite un veredicto de frescura.
    assert _funciones_que_nombran("_orden_confirmado") == {
        "sky_claw/local/tools/stage_readiness.py:evaluar_guard_etapa5",
        "sky_claw/local/tools/stage_readiness.py:exigir_mismo_sort_wb315",
    }


def test_nadie_lee_el_informe_de_loot_salteando_la_regla_compartida() -> None:
    """Censo 2/3: ``is_flight_report_committed`` vive SÓLO en la primitiva única."""
    assert _funciones_que_nombran("is_flight_report_committed") == {
        "sky_claw/app/db/journal_contracts.py:evaluar_evidencia_loot_con_informe",
    }


def test_el_escritor_usa_el_mismo_manifiesto_que_los_lectores() -> None:
    """Censo 3/3: la supresión de tardíos y la primitiva única comparten el mismo
    ``ultimo_manifiesto_loot``: si divergen, uno suprime lo que el otro libera."""
    assert _funciones_que_nombran("ultimo_manifiesto_loot") == {
        "sky_claw/app/db/journal_contracts.py:evaluar_evidencia_loot_con_informe",
        "sky_claw/local/tools/loot_service.py:LootSortingService._informe_fue_superado",
    }


@pytest.mark.parametrize("perfil_cambiado", [False, True], ids=["fresco", "stale"])
async def test_el_veredicto_lleva_el_tx_id_del_sort_con_un_journal_real(
    instancia: pathlib.Path, tmp_path: pathlib.Path, perfil_cambiado: bool
) -> None:
    """CodeRabbit #1183: ``JournalEntry`` no expone ``transaction_id``, así que leerlo
    de la entrada daba ``None`` siempre en producción (los dobles lo traían y lo
    tapaban). La identidad sale del ``ritual_id`` canónico ``loot-sort-<tx>``."""
    from sky_claw.local.tools.stage_readiness import StageReadinessState, evaluar_guard_etapa5

    perfil = instancia / "profiles" / "P"
    journal = OperationJournal(tmp_path / "journal.db")
    await journal.open()
    try:
        tx = await _manifiesto(journal, perfil / "plugins.txt", completar=True)
        await journal.commit_transaction(tx)
        await _informe(journal, tx)
        if perfil_cambiado:
            (perfil / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Nuevo.esp\n")
        veredicto = await evaluar_guard_etapa5(journal=journal, agent_id=_AGENTE, raiz=perfil, perfil=perfil)
    finally:
        await journal.close()

    esperado = StageReadinessState.STALE if perfil_cambiado else StageReadinessState.COMMITTED_FRESH
    assert veredicto.estado is esperado
    assert veredicto.tx_id == tx
