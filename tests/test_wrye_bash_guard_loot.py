"""Guard Stage 5→6: Wrye Bash (etapa 6) exige LOOT (etapa 5) commiteado.

El SOP (§1) dice que Wrye Bash va DESPUÉS de LOOT: el merge de Leveled Lists
consume el load order ya estabilizado, y un master que carga después de su
dependiente es CTD. Hasta este guard, la arista 5→6 no tenía enforcement en
runtime (solo 5→8 en grass y 6/7/8→9 en etapa 9). El marcador confiable es el
FlightReport commiteado de LOOT (``is_flight_report_committed``): un
ActionManifest pre-sort queda COMPLETED aunque el sort falle (review Codex
#291), así que una operación COMPLETED pelada NO alcanza.

El guard vive en el SERVICIO (``WryeBashPipelineService``), no en la strategy:
las tres superficies (dispatcher GUI, SupervisorAgent, tool del agente LLM)
convergen en ``ejecutar_fase_asistida``, y el defecto dominante del repo es
cablear una y dejar las gemelas. El journal puede inyectarse en tests; en producción, si no se inyecta, se
resuelve desde ``SystemPaths.runtime_state_dir()/locks/journal.db`` sin crear
la base cuando todavía no existe. Un FlightReport auténtico lo emite
``LootSortingService`` en el test de integración de este guard.
"""

from __future__ import annotations

import ast
import inspect
import json
import logging
import os
import pathlib
import subprocess
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.agent.tools.schemas import GenerateBashedPatchParams
from sky_claw.app.agent.tools.system_tools import generate_bashed_patch
from sky_claw.app.db.journal import OperationJournal, OperationStatus, OperationType
from sky_claw.app.orchestrator.preview.action_manifest import build_action_manifest
from sky_claw.config import SystemPaths
from sky_claw.local.tools.loot_service import LootSortingService
from sky_claw.local.tools.wrye_bash_service import WryeBashPipelineService
from tests._loot_evidencia import simular_loot_vigente, simular_loot_vigente_sin_frescura

_RAIZ = pathlib.Path(__file__).resolve().parents[1]
_PAQUETE = _RAIZ / "sky_claw"


def _resolver(game: pathlib.Path, mo2: pathlib.Path) -> MagicMock:
    resolver = MagicMock()
    resolver.get_skyrim_path.return_value = game
    resolver.get_mo2_instance_data_root.return_value = mo2
    resolver.get_mo2_mods_path_best_effort.return_value = mo2 / "mods"
    return resolver


def _journal_sin_loot() -> AsyncMock:
    """Journal fake donde LOOT nunca journalizó nada (``get_last_operation`` → None)."""
    journal = AsyncMock()
    journal.get_last_operation.return_value = None
    return journal


def _journal_con_manifiesto() -> AsyncMock:
    """Journal fake con la última op de LOOT COMPLETED pero SIN FlightReport.

    Es el ActionManifest pre-sort: queda COMPLETED aunque el sort falle, así que
    NO prueba un sort exitoso (review Codex #291).
    """
    journal = AsyncMock()
    journal.get_last_operation.return_value = MagicMock(
        status=OperationStatus.COMPLETED,
        metadata={"ritual_id": "loot-sort-99", "tool": "LOOT"},  # manifiesto, sin kind
    )
    return journal


def _journal_con_flight_no_commiteado() -> AsyncMock:
    """Journal fake con FlightReport cuya TX no commiteó (commit best-effort fallido)."""
    journal = AsyncMock()
    journal.get_last_operation.return_value = MagicMock(
        status=OperationStatus.COMPLETED,
        metadata={"kind": "flight_report", "transaction_status": "pending"},
    )
    return journal


def _journal_con_flight_commiteado() -> AsyncMock:
    """Journal fake donde Stage 5 (LOOT) consta como completado Y commiteado."""
    journal = AsyncMock()
    simular_loot_vigente(journal)
    return journal


def _servicio(tmp_path: pathlib.Path, journal: Any) -> WryeBashPipelineService:
    game = tmp_path / "Skyrim"
    return WryeBashPipelineService(
        path_resolver=_resolver(game, tmp_path),
        journal=journal,
    )


async def _emitir_flight_report_real_loot(db_path: pathlib.Path, target: pathlib.Path) -> tuple[str, dict[str, Any]]:
    """Emite y persiste el FlightReport usando el camino real de LootSortingService."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    journal = OperationJournal(db_path)
    await journal.open()
    try:
        tx_id = await journal.begin_transaction(description="loot_sort", agent_id=LootSortingService.AGENT_ID)
        manifest = build_action_manifest(
            ritual_id=f"loot-sort-{tx_id}",
            tool="LOOT",
            tool_version="test",
            target_files=[str(target)],
            snapshots=[],
            summary="Ordenar orden de carga con LOOT.",
        )
        await journal.persist_action_manifest(
            manifest,
            agent_id=LootSortingService.AGENT_ID,
            transaction_id=tx_id,
        )
        await journal.commit_transaction(tx_id)
        service = LootSortingService(snapshot_manager=MagicMock(), journal=journal)
        # P0-C: el informe real de LOOT porta la captura autenticada del perfil
        # observada dentro del lock; sin ella el guard debe fallar cerrado.
        evidencia = service._capturar_evidencia_frescura([target])
        assert evidencia is not None
        await service._emit_flight_report(tx_id, evidencia_frescura=evidencia)
        entry = await journal.get_last_operation(
            LootSortingService.AGENT_ID,
            statuses=[OperationStatus.COMPLETED],
            bajo_raiz=target.parent,
        )
        assert entry is not None
        metadata = entry.metadata
        assert metadata["kind"] == "flight_report"
        assert metadata["transaction_status"] == "committed"
        assert metadata["files_touched"] == [str(target)]
        assert metadata["evidencia_frescura"]["esquema"] == "skyclaw/dag/perfil/v1"
        assert entry.target_path == str(target)
    finally:
        await journal.close()
    return entry.target_path, metadata


@pytest.fixture()
def sin_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    """Aísla los sensores de preflight (tienen su propia suite): acá se mide el guard."""
    monkeypatch.setattr(WryeBashPipelineService, "_ensure_preflight", lambda self, **kwargs: None)


# ---------------------------------------------------------------------------
# Ancla AST: los sitios de producción pasan journal= (paridad por enumeración)
# ---------------------------------------------------------------------------


def test_el_guard_vive_en_servicio_y_no_en_strategy() -> None:
    """AST: la regla de etapa es responsabilidad del servicio compartido, no dispatcher."""
    servicio = ast.parse((_PAQUETE / "local" / "tools" / "wrye_bash_service.py").read_text(encoding="utf-8"))
    estrategia = ast.parse(
        (_PAQUETE / "app" / "orchestrator" / "tool_strategies" / "generate_bashed_patch.py").read_text(encoding="utf-8")
    )
    assert any(
        isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)) and nodo.name == "_stage_guard"
        for nodo in ast.walk(servicio)
    ), "WryeBashPipelineService no define el guard"
    enrutador = next(
        nodo
        for nodo in ast.walk(servicio)
        if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)) and nodo.name == "ejecutar_fase_asistida"
    )
    # Los rechazos previos viven en un método propio para que el enrutado tenga una sola salida (la que registra):
    # tiene que ser lo PRIMERO que hace, y es ese método el que corre el guard.
    rechazos = "_rechazo_o_construccion_headless"
    primera = next(nodo for nodo in enrutador.body if isinstance(nodo, ast.Assign))
    assert f"self.{rechazos}(" in ast.unparse(primera.value)
    enrutador = next(
        nodo for nodo in ast.walk(servicio) if isinstance(nodo, ast.AsyncFunctionDef) and nodo.name == rechazos
    )
    assert any(
        isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute) and nodo.func.attr == "_stage_guard"
        for nodo in ast.walk(enrutador)
    ), "el punto común de enrutado no ejecuta el guard del servicio"
    assert not any(
        isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute) and nodo.func.attr == "_stage_guard"
        for nodo in ast.walk(estrategia)
    ), "la strategy está implementando el guard en lugar de delegar al servicio"
    assert not any(
        isinstance(nodo, ast.Name) and nodo.id == "is_flight_report_committed" for nodo in ast.walk(estrategia)
    ), "la strategy conoce la regla del FlightReport; debe ser responsabilidad del servicio"


def test_los_sitios_de_produccion_pasan_journal_al_servicio() -> None:
    """Enumera TODAS las construcciones de ``WryeBashPipelineService`` en el paquete.

    El guard falla cerrado con ``journal=None``; el ancla congela que cada construcción
    de producción pase ``journal=`` para que la paridad GUI/agente no dependa de que cada
    sitio "se acuerde". Un sitio nuevo sin journal rompe acá hasta que se decide su receta.
    """
    construcciones: list[tuple[str, int, bool]] = []
    for ruta in sorted(_PAQUETE.rglob("*.py")):
        arbol = ast.parse(ruta.read_text(encoding="utf-8"), filename=str(ruta))
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.Call):
                continue
            func = nodo.func
            nombre = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            if nombre != "WryeBashPipelineService":
                continue
            tiene_journal = any(kw.arg == "journal" for kw in nodo.keywords)
            construcciones.append((str(ruta.relative_to(_RAIZ)), nodo.lineno, tiene_journal))

    assert construcciones, "el ancla no vio ninguna construcción: el detector está ciego"
    sin_journal = [f"{ruta}:{linea}" for ruta, linea, tiene in construcciones if not tiene]
    assert not sin_journal, f"sitios de producción sin journal=: {sin_journal}"


def test_el_registry_del_agente_pasa_journal_a_generate_bashed_patch() -> None:
    """El lambda del registry debe pasar ``journal=self._journal`` a la tool.

    ``system_tools.generate_bashed_patch`` acepta journal, pero si el registry no lo
    pasa la superficie del agente queda sin guard (el defecto hermano dominante).
    Se busca por AST la llamada concreta a ``generate_bashed_patch`` (no basta con
    que el string exista para otras tools como ``run_loot_sort``).
    """
    ruta = _PAQUETE / "app" / "agent" / "tools" / "__init__.py"
    arbol = ast.parse(ruta.read_text(encoding="utf-8"), filename=str(ruta))
    llamadas = [
        nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id == "generate_bashed_patch"
    ]
    assert llamadas, "el ancla no vio la llamada a generate_bashed_patch: el detector está ciego"
    assert any(any(kw.arg == "journal" for kw in nodo.keywords) for nodo in llamadas), (
        "el registry no pasa journal= a generate_bashed_patch"
    )
    assert all(kw.arg != "force_stage_guard" for nodo in llamadas for kw in nodo.keywords), (
        "el registry ofrece un bypass libre del guard"
    )
    assert all(
        "force_stage_guard" not in {arg.arg for arg in nodo.args.args}
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Lambda)
    ), "el lambda del registry expone un parámetro libre para saltarse el guard"


# ---------------------------------------------------------------------------
# Conductual: el guard rechaza sin LOOT commiteado y pasa con él
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sin_loot_en_el_journal_rechaza_la_preparacion(tmp_path: pathlib.Path, sin_preflight: None) -> None:
    servicio = _servicio(tmp_path, _journal_sin_loot())

    resultado = await servicio.ejecutar_fase_asistida(profile="P")

    assert resultado["success"] is False
    assert resultado["reason"] == "EtapaPreviaFaltante"
    assert "LOOT" in resultado["message"]


@pytest.mark.asyncio
async def test_sin_loot_en_el_journal_rechaza_la_verificacion(tmp_path: pathlib.Path, sin_preflight: None) -> None:
    """La fase 2 también exige LOOT: un artefacto construido sobre un load order
    inestable es basura aunque exista en disco."""
    servicio = _servicio(tmp_path, _journal_sin_loot())

    resultado = await servicio.ejecutar_fase_asistida(profile="P", fase="verificar")

    assert resultado["success"] is False
    assert resultado["reason"] == "EtapaPreviaFaltante"


@pytest.mark.asyncio
async def test_manifiesto_sin_flight_report_rechaza(tmp_path: pathlib.Path, sin_preflight: None) -> None:
    """Un ActionManifest pre-sort COMPLETED no prueba un sort exitoso (Codex #291)."""
    servicio = _servicio(tmp_path, _journal_con_manifiesto())

    resultado = await servicio.ejecutar_fase_asistida(profile="P")

    assert resultado["success"] is False
    assert resultado["reason"] == "EtapaPreviaFaltante"


@pytest.mark.asyncio
async def test_flight_report_no_commiteado_rechaza(tmp_path: pathlib.Path, sin_preflight: None) -> None:
    """Un FlightReport con TX no commiteada no alcanza: fail-closed, re-correr LOOT es barato."""
    servicio = _servicio(tmp_path, _journal_con_flight_no_commiteado())

    resultado = await servicio.ejecutar_fase_asistida(profile="P")

    assert resultado["success"] is False
    assert resultado["reason"] == "EtapaPreviaFaltante"


@pytest.mark.asyncio
async def test_informe_legado_commiteado_de_la_misma_tx_no_libera_la_etapa(
    tmp_path: pathlib.Path, sin_preflight: None
) -> None:
    """P0-C: un FlightReport COMMITTED de la MISMA TX sin ``evidencia_frescura``
    es legado. Ausencia ⇒ MISSING, nunca ``COMMITTED_FRESH`` (fail-closed)."""
    journal = AsyncMock()
    simular_loot_vigente_sin_frescura(journal)
    servicio = _servicio(tmp_path, journal)

    resultado = await servicio.ejecutar_fase_asistida(profile="P")

    assert resultado["reason"] == "EtapaPreviaFaltante"
    assert "MISSING" in resultado["message"]
    assert "no porta la huella" in resultado["message"]


@pytest.mark.asyncio
async def test_flight_report_commiteado_pasa_el_guard(tmp_path: pathlib.Path, sin_preflight: None) -> None:
    """Con LOOT commiteado el guard pasa y la fase delega (acá cae en
    ``SinRutasResolubles`` porque el tmp no tiene artefacto: lo que se prueba es
    que NO es el rechazo del guard)."""
    servicio = _servicio(tmp_path, _journal_con_flight_commiteado())

    resultado = await servicio.ejecutar_fase_asistida(profile="P")

    assert resultado.get("reason") != "EtapaPreviaFaltante", resultado


@pytest.mark.asyncio
async def test_sin_di_y_sin_sqlite_el_guard_falla_sin_crear_archivos(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, sin_preflight: None
) -> None:
    """El default canónico no crea directorios ni SQLite para una consulta de solo lectura."""
    state_root = tmp_path / "runtime-state"
    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: state_root))
    servicio = _servicio(tmp_path, None)

    resultado = await servicio.ejecutar_fase_asistida(profile="P")

    assert resultado["reason"] == "EtapaPreviaFaltante"
    assert not state_root.exists()
    assert not (state_root / "locks" / "journal.db").exists()


@pytest.mark.asyncio
async def test_resuelve_journal_canonico_y_acepta_flight_report_real_de_loot(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, sin_preflight: None
) -> None:
    """Lee el DB canónico y acepta el FlightReport persistido por ``LootSortingService``.

    La entrada usa ``target_path=profiles/Activo/plugins.txt`` y metadata generada por
    ``_emit_flight_report`` (incluye ``kind``, ``files_touched`` y TX committed), no un
    mock genérico de la estructura.
    """
    state_root = tmp_path / "runtime-state"
    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: state_root))
    instance_root = tmp_path / "mo2"
    target = instance_root / "profiles" / "Activo" / "plugins.txt"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"*Skyrim.esm\n")
    (target.parent / "loadorder.txt").write_bytes(b"Skyrim.esm\n")
    (target.parent / "modlist.txt").write_bytes(b"+Base\n")
    db_path = state_root / "locks" / "journal.db"
    target_path, metadata = await _emitir_flight_report_real_loot(db_path, target)
    assert target_path == str(target)
    assert metadata["files_touched"] == [str(target)]
    servicio = WryeBashPipelineService(path_resolver=_resolver(tmp_path / "Skyrim", instance_root))

    resultado = await servicio.ejecutar_fase_asistida(profile="Activo")

    assert resultado.get("reason") != "EtapaPreviaFaltante", resultado


@pytest.mark.asyncio
async def test_flight_report_real_de_otro_perfil_no_habilita_wrye_bash(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, sin_preflight: None
) -> None:
    """La misma entrada real del FlightReport no habilita otro perfil MO2."""
    state_root = tmp_path / "runtime-state"
    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: state_root))
    instance_root = tmp_path / "mo2"
    target = instance_root / "profiles" / "Activo" / "plugins.txt"
    target.parent.mkdir(parents=True)
    target.write_text("*Skyrim.esm\n", encoding="utf-8")
    await _emitir_flight_report_real_loot(state_root / "locks" / "journal.db", target)
    servicio = WryeBashPipelineService(path_resolver=_resolver(tmp_path / "Skyrim", instance_root))

    resultado = await servicio.ejecutar_fase_asistida(profile="Otro")

    assert resultado["reason"] == "EtapaPreviaFaltante"
    assert "Otro" in resultado["message"]


def test_schema_llm_no_expone_bypass_de_guard() -> None:
    """Ni el schema ni la API del servicio publican un bypass del prerequisito LOOT."""
    assert "force_stage_guard" not in GenerateBashedPatchParams.model_fields
    assert "force_stage_guard" not in inspect.signature(WryeBashPipelineService.ejecutar_fase_asistida).parameters


@pytest.mark.asyncio
async def test_la_tool_del_agente_aplica_el_guard(tmp_path: pathlib.Path, sin_preflight: None) -> None:
    """La superficie del agente LLM (``system_tools.generate_bashed_patch``) también
    rechaza sin LOOT commiteado: la paridad no es solo de la GUI."""
    game = tmp_path / "Skyrim"

    salida = await generate_bashed_patch(
        path_resolver=_resolver(game, tmp_path),
        profile="P",
        journal=_journal_sin_loot(),
    )

    resultado = json.loads(salida)
    assert resultado["success"] is False
    assert resultado["reason"] == "EtapaPreviaFaltante"


def _enlazar_directorio(origen: pathlib.Path, enlace: pathlib.Path) -> None:
    """Crea un enlace a directorio (junction en Windows, symlink en POSIX).

    Salta con motivo explícito si el entorno no permite crearlos. Si el
    enlace no diverge ``resolve()``, también salta: si no, el test pasaría
    en verde sin probar nada.
    """
    if os.name == "nt":
        rc = subprocess.run(f'mklink /J "{enlace}" "{origen}"', shell=True, capture_output=True).returncode
        if rc != 0:
            pytest.skip("mklink /J no disponible en este entorno Windows")
    else:
        try:
            os.symlink(origen, enlace, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"symlink a directorio no disponible: {exc}")
    if enlace.resolve() == enlace:
        pytest.skip("el enlace no diverge resolve(): el entorno lo neutraliza")


@pytest.mark.asyncio
async def test_guard_acepta_informe_con_perfil_bajo_enlace(tmp_path: pathlib.Path, sin_preflight: None) -> None:
    """LOOT brokered journaliza targets RESUELTOS (``mutation_targets``); si la
    instancia MO2 vive bajo un junction/symlink, el guard debe resolver su raíz
    igual o rechaza un sort válido (falso rojo persistente)."""
    fisico = tmp_path / "fisico"
    plugins = fisico / "profiles" / "P" / "plugins.txt"
    plugins.parent.mkdir(parents=True)
    plugins.write_bytes(b"*Skyrim.esm\n")
    (plugins.parent / "loadorder.txt").write_bytes(b"Skyrim.esm\n")
    (plugins.parent / "modlist.txt").write_bytes(b"+Base\n")
    logico = tmp_path / "logico"
    _enlazar_directorio(fisico, logico)

    db_path = tmp_path / "journal.db"
    await _emitir_flight_report_real_loot(db_path, plugins.resolve())

    journal = OperationJournal(db_path)
    await journal.open()
    try:
        servicio = WryeBashPipelineService(
            path_resolver=_resolver(tmp_path / "Skyrim", logico),
            journal=journal,
        )
        resultado = await servicio.ejecutar_fase_asistida(profile="P")
    finally:
        await journal.close()

    assert resultado.get("reason") != "EtapaPreviaFaltante"


def _romper_resolve_del_perfil(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hace que ``Path.resolve`` falle SOLO para rutas bajo ``profiles/``.

    Quirúrgico: el resto del mundo (tmp, runtime-state, stdlib) resuelve
    normal, así el test solo mide el boundary del guard.
    """
    resolve_orig = pathlib.Path.resolve

    def _resolve_quirurgico(self: pathlib.Path, strict: bool = False) -> pathlib.Path:
        if "profiles" in self.parts:
            raise OSError("resolve simulado roto")
        return resolve_orig(self, strict=strict)

    monkeypatch.setattr(pathlib.Path, "resolve", _resolve_quirurgico)


@pytest.mark.asyncio
async def test_manifiesto_started_posterior_al_informe_rechaza(tmp_path: pathlib.Path, sin_preflight: None) -> None:
    """Un sort posterior en curso (manifiesto STARTED sin completar) invalida el
    informe anterior: el guard consulta TODA la actividad LOOT, no solo COMPLETED."""
    instance_root = tmp_path / "mo2"
    target = instance_root / "profiles" / "P" / "plugins.txt"
    target.parent.mkdir(parents=True)
    target.write_text("*Skyrim.esm\n", encoding="utf-8")
    db_path = tmp_path / "journal.db"
    await _emitir_flight_report_real_loot(db_path, target)
    journal = OperationJournal(db_path)
    await journal.open()
    try:
        tx_nueva = await journal.begin_transaction(description="loot_sort", agent_id=LootSortingService.AGENT_ID)
        await journal.begin_operation(
            LootSortingService.AGENT_ID,
            OperationType.FILE_MODIFY,
            str(target),
            transaction_id=tx_nueva,
            metadata={"kind": "action_manifest", "ritual_id": f"loot-sort-{tx_nueva}"},
        )
        # Sin complete_operation: el manifiesto queda STARTED (sort en curso).
        servicio = WryeBashPipelineService(
            path_resolver=_resolver(tmp_path / "Skyrim", instance_root),
            journal=journal,
        )
        resultado = await servicio.ejecutar_fase_asistida(profile="P")
    finally:
        await journal.close()

    assert resultado["success"] is False
    assert resultado["reason"] == "EtapaPreviaFaltante"


@pytest.mark.asyncio
async def test_manifiesto_revertido_posterior_al_informe_rechaza(tmp_path: pathlib.Path, sin_preflight: None) -> None:
    """Un manifiesto posterior marcado ROLLED_BACK también invalida el informe
    anterior: la última actividad LOOT bajo el perfil no fue un éxito."""
    instance_root = tmp_path / "mo2"
    target = instance_root / "profiles" / "P" / "plugins.txt"
    target.parent.mkdir(parents=True)
    target.write_text("*Skyrim.esm\n", encoding="utf-8")
    db_path = tmp_path / "journal.db"
    await _emitir_flight_report_real_loot(db_path, target)
    journal = OperationJournal(db_path)
    await journal.open()
    try:
        tx_fallida = await journal.begin_transaction(description="loot_sort", agent_id=LootSortingService.AGENT_ID)
        op_id = await journal.begin_operation(
            LootSortingService.AGENT_ID,
            OperationType.FILE_MODIFY,
            str(target),
            transaction_id=tx_fallida,
            metadata={"kind": "action_manifest", "ritual_id": f"loot-sort-{tx_fallida}"},
        )
        await journal.mark_rolled_back(op_id)
        servicio = WryeBashPipelineService(
            path_resolver=_resolver(tmp_path / "Skyrim", instance_root),
            journal=journal,
        )
        resultado = await servicio.ejecutar_fase_asistida(profile="P")
    finally:
        await journal.close()

    assert resultado["success"] is False
    assert resultado["reason"] == "EtapaPreviaFaltante"


@pytest.mark.asyncio
async def test_resolve_del_perfil_que_falla_no_propaga_y_falla_cerrado(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, sin_preflight: None
) -> None:
    """Si ``Path.resolve()`` falla, el guard falla cerrado con dict (no propaga
    la excepción al caller): la resolución vive dentro del boundary try/finally."""
    _romper_resolve_del_perfil(monkeypatch)
    journal = _journal_con_flight_commiteado()
    servicio = _servicio(tmp_path, journal)

    resultado = await servicio.ejecutar_fase_asistida(profile="P")

    assert resultado["success"] is False
    assert resultado["reason"] == "EtapaPreviaFaltante"
    journal.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_resolve_que_falla_cierra_el_journal_canonico(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, sin_preflight: None
) -> None:
    """Rama canónica: si la resolución falla DESPUÉS de abrir, el journal que el
    guard abrió igual se cierra (el resolve vive dentro del try/finally)."""
    _romper_resolve_del_perfil(monkeypatch)
    state_root = tmp_path / "runtime-state"
    db_path = state_root / "locks" / "journal.db"
    db_path.parent.mkdir(parents=True)
    db_path.write_bytes(b"")
    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: state_root))
    journal = AsyncMock()
    journal.get_last_operation.return_value = None
    monkeypatch.setattr(
        "sky_claw.local.tools.wrye_bash_service.OperationJournal",
        MagicMock(return_value=journal),
    )
    servicio = _servicio(tmp_path, None)

    resultado = await servicio.ejecutar_fase_asistida(profile="P")

    assert resultado["success"] is False
    assert resultado["reason"] == "EtapaPreviaFaltante"
    journal.open.assert_awaited_once()
    journal.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_guard_no_cierra_el_journal_inyectado(tmp_path: pathlib.Path, sin_preflight: None) -> None:
    """El journal inyectado es la conexión compartida de AppContext: el guard
    la consulta y no la cierra ni la abre (solo gestiona la que abre él)."""
    journal = _journal_con_flight_commiteado()
    servicio = _servicio(tmp_path, journal)

    resultado = await servicio.ejecutar_fase_asistida(profile="P")

    assert resultado.get("reason") != "EtapaPreviaFaltante"
    journal.open.assert_not_awaited()
    journal.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_guard_cierra_el_journal_canonico_que_abre(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, sin_preflight: None
) -> None:
    """Rama canónica: el journal que el guard abre él sí se cierra (sin fugas
    de conexiones/handles en Windows)."""
    state_root = tmp_path / "runtime-state"
    db_path = state_root / "locks" / "journal.db"
    db_path.parent.mkdir(parents=True)
    db_path.write_bytes(b"")
    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: state_root))
    journal = AsyncMock()
    journal.get_last_operation.return_value = None
    monkeypatch.setattr(
        "sky_claw.local.tools.wrye_bash_service.OperationJournal",
        MagicMock(return_value=journal),
    )
    servicio = _servicio(tmp_path, None)

    resultado = await servicio.ejecutar_fase_asistida(profile="P")

    assert resultado["reason"] == "EtapaPreviaFaltante"
    journal.open.assert_awaited_once()
    journal.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_rechazo_del_guard_deja_registro_estructurado(
    tmp_path: pathlib.Path, sin_preflight: None, caplog: pytest.LogCaptureFixture
) -> None:
    """El rechazo por falta de LOOT deja UN registro de denegación accionable y
    UNO de auditoría, ambos con ``pipeline_stage=6`` y ``tx_id`` explícito."""
    servicio = _servicio(tmp_path, _journal_sin_loot())
    with caplog.at_level(logging.INFO, logger="sky_claw.local.tools.wrye_bash_service"):
        resultado = await servicio.ejecutar_fase_asistida(profile="P")

    assert resultado["reason"] == "EtapaPreviaFaltante"
    registros = [r for r in caplog.records if getattr(r, "pipeline_stage", None) == 6]
    assert len(registros) == 2
    assert all("tx_id" in vars(r) for r in registros), "todo registro con etapa lleva tx_id"
    denegaciones = [r for r in registros if "Guard Stage 5→6" in r.getMessage()]
    assert len(denegaciones) == 1
    assert "Acción:" in denegaciones[0].getMessage()
    (auditoria,) = [r for r in registros if hasattr(r, "resultado_asistido")]
    assert auditoria.resultado_asistido["reason"] == "EtapaPreviaFaltante"
