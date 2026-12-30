"""Tests for ChainPreviewService — the dry-run of the LOOT->xEdit->DynDOLOD chain.

La garantía principal es que el preview **no escribe el orden de carga**: ni al
terminar, ni si una etapa falla, ni si lo cancelan. MO2 no participa de la reserva
de load-order, así que el usuario puede guardar un orden nuevo a mitad del escaneo;
ese cambio se conserva y el manifiesto avisa que quedó desactualizado.

A3: la etapa LOOT no se ejecuta (era un LOOT a ciegas, sin broker ni data root
aislado, desde una tool sin aprobación). Era la única que reescribía el archivo, y
la restauración que la cubría pisaba los cambios ajenos.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import pathlib
from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.core.event_bus import CoreEventBus
from sky_claw.app.db.load_order_coordination import LoadOrderCoordination
from sky_claw.app.db.locks import DistributedLockManager
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.app.orchestrator.preview import chain_preview_service as chain_preview_module
from sky_claw.app.orchestrator.preview.chain_preview_service import ChainPreviewService
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local.tools.loot_service import LOAD_ORDER_RESOURCE_ID
from sky_claw.local.xedit.conflict_analyzer import (
    ConflictReport,
    PluginConflictPair,
    RecordConflict,
)
from sky_claw.local.xedit.flag_rules import FlagAlert

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resolver_without_paths() -> MagicMock:
    """Path resolver with no configured tool paths (services' dry_run needs no binary)."""
    resolver = MagicMock()
    for getter in (
        "get_skyrim_path",
        "get_mo2_path",
        "get_mo2_instance_data_root",
        "get_mo2_mods_path",
        "get_dyndolod_exe",
        "get_texgen_exe",
        "get_xedit_path",
    ):
        setattr(resolver, getter, MagicMock(return_value=None))
    # Sin hint por defecto: el fallback a detect_mo2_path sigue permitido.
    resolver.has_explicit_mo2_install_selection = MagicMock(return_value=False)
    return resolver


def _critical_report() -> ConflictReport:
    return ConflictReport(
        total_conflicts=1,
        critical_conflicts=1,
        plugin_pairs=[
            PluginConflictPair(
                plugin_a="A.esm",
                plugin_b="B.esp",
                conflicts=[
                    RecordConflict(
                        form_id="00000001",
                        editor_id="NpcX",
                        record_type="NPC_",
                        winner="A.esm",
                        losers=["B.esp"],
                        severity="critical",
                    ),
                ],
            ),
        ],
    )


async def _build_service(
    tmp_path: pathlib.Path,
    *,
    analyze: Callable[..., Awaitable[ConflictReport]],
    event_bus: AsyncMock,
) -> tuple[ChainPreviewService, DistributedLockManager]:
    lock_mgr = DistributedLockManager(tmp_path / "locks.db", default_ttl=10.0)
    await lock_mgr.initialize()
    snap_mgr = FileSnapshotManager(snapshot_dir=tmp_path / "snaps")
    await snap_mgr.initialize()

    analyzer = MagicMock()
    analyzer.validate_load_order_limit = MagicMock(return_value=None)
    analyzer.analyze = AsyncMock(side_effect=analyze)

    journal = AsyncMock()

    service = ChainPreviewService(
        lock_manager=lock_mgr,
        snapshot_manager=snap_mgr,
        journal=journal,
        path_resolver=_resolver_without_paths(),
        path_validator=PathValidator(roots=[tmp_path]),
        event_bus=event_bus,
        xedit_runner=MagicMock(),
        conflict_analyzer=analyzer,
    )
    return service, lock_mgr


async def _exigir_reserva_libre(tmp_path: pathlib.Path) -> None:
    """Otro mutador (LOOT, Grass) puede tomar la reserva durable después del preview."""
    async with (
        LoadOrderCoordination() as coordinacion,
        coordinacion.transaccion(agent_id="siguiente", snapshot_manager=FileSnapshotManager(tmp_path / "snaps")) as tx,
    ):
        tx.acreditar_cierre()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_preview_chain_no_mutation_and_full_manifest(tmp_path: pathlib.Path) -> None:
    """El preview no reescribe el orden de carga y el manifiesto está completo.

    LOOT no se ejecuta (A3): su etapa usa el orden actual y lo declara.
    """
    plugins_txt = tmp_path / "plugins.txt"
    plugins_txt.write_text("*B.esp\n*A.esm\n", encoding="utf-8")
    original_bytes = plugins_txt.read_bytes()
    escrito_en = plugins_txt.stat().st_mtime_ns
    vistos: list[list[str]] = []

    async def analyze(plugins: list[str], _runner: object) -> ConflictReport:
        vistos.append(list(plugins))
        return _critical_report()

    event_bus = AsyncMock(spec=CoreEventBus)
    event_bus.publish = AsyncMock()

    service, lock_mgr = await _build_service(tmp_path, analyze=analyze, event_bus=event_bus)
    try:
        manifest = await service.preview_chain(
            workflow_id="wf-1",
            load_order_file=plugins_txt,
            target_plugin=pathlib.Path("SkyClaw_Patch.esp"),
            dyndolod_preset="High",
            run_texgen=True,
        )

        # Ni una escritura, tampoco una que repita los mismos bytes.
        assert plugins_txt.read_bytes() == original_bytes
        assert plugins_txt.stat().st_mtime_ns == escrito_en
        assert not list((tmp_path / "snaps").rglob("*plugins*"))
        assert not [a for a in manifest.warnings if "cambió" in a]

        # --- Manifest captured the full chain. ---
        assert manifest.workflow_id == "wf-1"
        assert manifest.stage_names() == ["loot", "xedit", "dyndolod"]

        loot_stage = manifest.stages[0]
        assert loot_stage.executed_for_real is False
        assert loot_stage.files_touched == []
        assert loot_stage.load_order_diff is not None
        assert loot_stage.load_order_diff.before == ["B.esp", "A.esm"]
        assert loot_stage.load_order_diff.after == ["B.esp", "A.esm"]
        assert any("no se simula" in aviso for aviso in loot_stage.warnings)
        # xEdit escanea el orden ACTUAL (no un orden que LOOT habría producido).
        assert vistos == [["B.esp", "A.esm"]]

        xedit_stage = manifest.stages[1]
        assert xedit_stage.executed_for_real is False
        assert xedit_stage.conflicts is not None
        assert xedit_stage.conflicts.critical == 1
        # T-20·2: proposed_resolution se reconcilia con la recomendación del
        # asistente (NPC_ crítico -> xedit_manual), no el coarse "execute_xedit_script".
        assert xedit_stage.conflicts.proposed_resolution == "xedit_manual"

        dyndolod_stage = manifest.stages[2]
        assert dyndolod_stage.executed_for_real is False
        assert dyndolod_stage.lod_plan is not None
        assert dyndolod_stage.lod_plan.preset == "High"

        # Lock released, manifest published for the Operations Hub.
        assert await lock_mgr.get_lock_info(LOAD_ORDER_RESOURCE_ID) is None
        event_bus.publish.assert_awaited()
    finally:
        await lock_mgr.close()


async def test_el_preview_usa_la_captura_inicial_aunque_mo2_guarde_y_vuelva_al_original(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plugins_txt = tmp_path / "plugins.txt"
    original = b"# Perfil\r\n*A.esm\r\n*B.esp\r\n"
    plugins_txt.write_bytes(original)
    leer = pathlib.Path.read_bytes
    lecturas = 0

    def leer_y_guardar(path: pathlib.Path) -> bytes:
        nonlocal lecturas
        datos = leer(path)
        if path == plugins_txt:
            lecturas += 1
            if lecturas == 1:
                plugins_txt.write_bytes(b"*Intermedio.esp\n")
        return datos

    monkeypatch.setattr(pathlib.Path, "read_bytes", leer_y_guardar)
    escaneados: list[str] = []

    async def analyze(plugins: list[str], _runner: object) -> ConflictReport:
        escaneados.extend(plugins)
        plugins_txt.write_bytes(original)
        return _critical_report()

    service, lock_mgr = await _build_service(tmp_path, analyze=analyze, event_bus=AsyncMock(spec=CoreEventBus))
    try:
        manifest = await service.preview_chain(workflow_id="wf-captura", load_order_file=plugins_txt)
    finally:
        await lock_mgr.close()

    assert manifest.load_order_diff is not None
    assert manifest.load_order_diff.before == manifest.load_order_diff.after == escaneados == ["A.esm", "B.esp"]
    assert lecturas == 2
    assert not any("cambió" in aviso for aviso in manifest.warnings)


async def test_si_fallan_las_lecturas_de_bytes_el_preview_no_usa_una_lectura_intermedia(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Las dos comparaciones fallarían, pero leer como texto todavía funcionaría."""
    plugins_txt = tmp_path / "plugins.txt"
    plugins_txt.write_bytes(b"*A.esm\n")
    leer = pathlib.Path.read_bytes

    def fallar_al_leer(path: pathlib.Path) -> bytes:
        if path == plugins_txt:
            raise PermissionError("captura denegada")
        return leer(path)

    monkeypatch.setattr(pathlib.Path, "read_bytes", fallar_al_leer)
    assert plugins_txt.read_text(encoding="utf-8") == "*A.esm\n"
    bus = AsyncMock(spec=CoreEventBus)
    analizar = AsyncMock(return_value=_critical_report())
    service, lock_mgr = await _build_service(tmp_path, analyze=analizar, event_bus=bus)
    try:
        with pytest.raises(PermissionError, match="captura denegada"):
            await service.preview_chain(workflow_id="wf-error", load_order_file=plugins_txt)
    finally:
        await lock_mgr.close()

    analizar.assert_not_awaited()
    bus.publish.assert_not_awaited()
    await _exigir_reserva_libre(tmp_path)


async def test_un_cambio_hecho_en_mo2_durante_el_preview_se_conserva_y_se_avisa(tmp_path: pathlib.Path) -> None:
    """El usuario guarda en MO2 mientras xEdit escanea: su orden queda y el manifiesto lo dice."""
    plugins_txt = tmp_path / "plugins.txt"
    plugins_txt.write_text("*B.esp\n*A.esm\n", encoding="utf-8")
    nuevo = "*A.esm\n*B.esp\n*DelUsuario.esp\n"

    async def analyze(_plugins: list[str], _runner: object) -> ConflictReport:
        plugins_txt.write_text(nuevo, encoding="utf-8")
        return _critical_report()

    service, lock_mgr = await _build_service(tmp_path, analyze=analyze, event_bus=AsyncMock(spec=CoreEventBus))
    try:
        manifest = await service.preview_chain(workflow_id="wf-mo2", load_order_file=plugins_txt)
    finally:
        await lock_mgr.close()

    assert plugins_txt.read_text(encoding="utf-8") == nuevo
    assert [a for a in manifest.warnings if "cambió" in a and "volvé a pedirlo" in a]
    await _exigir_reserva_libre(tmp_path)


async def test_si_el_orden_desaparece_durante_el_preview_no_se_recrea_y_se_avisa(tmp_path: pathlib.Path) -> None:
    """No poder releerlo al final cuenta como cambio: no se afirma que siga igual."""
    plugins_txt = tmp_path / "plugins.txt"
    plugins_txt.write_text("*A.esm\n", encoding="utf-8")

    async def analyze(_plugins: list[str], _runner: object) -> ConflictReport:
        plugins_txt.unlink()
        return _critical_report()

    service, lock_mgr = await _build_service(tmp_path, analyze=analyze, event_bus=AsyncMock(spec=CoreEventBus))
    try:
        manifest = await service.preview_chain(workflow_id="wf-borrado", load_order_file=plugins_txt)
    finally:
        await lock_mgr.close()

    assert not plugins_txt.exists()
    assert [a for a in manifest.warnings if "cambió" in a]


@pytest.mark.asyncio
async def test_preview_chain_conserva_el_cambio_ajeno_si_una_etapa_falla(tmp_path: pathlib.Path) -> None:
    """El camino de excepción tampoco restaura: el preview no escribió nada que deshacer."""
    plugins_txt = tmp_path / "plugins.txt"
    plugins_txt.write_text("*B.esp\n*A.esm\n", encoding="utf-8")
    nuevo = "*A.esm\n*B.esp\n"

    async def analyze(_plugins: list[str], _runner: object) -> ConflictReport:
        plugins_txt.write_text(nuevo, encoding="utf-8")
        raise RuntimeError("xEdit scan exploded")

    service, lock_mgr = await _build_service(tmp_path, analyze=analyze, event_bus=AsyncMock(spec=CoreEventBus))
    try:
        with pytest.raises(RuntimeError, match="xEdit scan exploded"):
            await service.preview_chain(workflow_id="wf-2", load_order_file=plugins_txt)
    finally:
        await lock_mgr.close()

    assert plugins_txt.read_text(encoding="utf-8") == nuevo
    await _exigir_reserva_libre(tmp_path)


@pytest.mark.asyncio
async def test_preview_chain_cancelado_conserva_el_cambio_ajeno_y_suelta_la_reserva(tmp_path: pathlib.Path) -> None:
    """Cancelar a mitad del escaneo no restaura nada ni deja la reserva tomada.

    La cancelación se dispara sobre el **desenlace observado** —el escaneo de xEdit
    ya entró y el archivo ya cambió— y no sobre una ventana de reloj (#402, #406).
    """
    plugins_txt = tmp_path / "plugins.txt"
    plugins_txt.write_text("*B.esp\n*A.esm\n", encoding="utf-8")
    nuevo = "*A.esm\n*B.esp\n"
    escaneo_iniciado = asyncio.Event()

    async def analyze(_plugins: list[str], _runner: object) -> ConflictReport:
        plugins_txt.write_text(nuevo, encoding="utf-8")
        escaneo_iniciado.set()
        # Bloquea indefinidamente: el desenlace de este test es la cancelación.
        await asyncio.Event().wait()
        return _critical_report()

    service, lock_mgr = await _build_service(tmp_path, analyze=analyze, event_bus=AsyncMock(spec=CoreEventBus))
    try:
        task = asyncio.create_task(service.preview_chain(workflow_id="wf-3", load_order_file=plugins_txt))

        # Esperar el scan Y el preview a la vez. Si el preview termina SIN entrar
        # al scan —regresión en la validación de rutas, en el lock o en la etapa
        # LOOT— el evento no se prende nunca y esperarlo solo a él colgaría hasta
        # el `--timeout` global, sepultando la excepción causal en un volcado de
        # hilos (review Copilot/Codex). Un timeout local corto tampoco sirve:
        # reintroduce exactamente la ventana de reloj que este cambio elimina.
        espera_scan = asyncio.ensure_future(escaneo_iniciado.wait())
        try:
            await asyncio.wait({task, espera_scan}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            espera_scan.cancel()
            await asyncio.gather(espera_scan, return_exceptions=True)

        if not escaneo_iniciado.is_set():
            task.result()  # relanza la causa real si preview_chain falló
            raise AssertionError("preview_chain terminó sin entrar al scan de xEdit")

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        await lock_mgr.close()

    assert plugins_txt.read_text(encoding="utf-8") == nuevo
    await _exigir_reserva_libre(tmp_path)


@pytest.mark.asyncio
async def test_preview_chain_fails_fast_when_load_order_missing(tmp_path: pathlib.Path) -> None:
    """Sin el archivo del orden no hay nada que previsualizar: falla antes de empezar."""
    missing = tmp_path / "does_not_exist.txt"

    async def analyze(_plugins: list[str], _runner: object) -> ConflictReport:
        return _critical_report()

    event_bus = AsyncMock(spec=CoreEventBus)
    event_bus.publish = AsyncMock()

    service, lock_mgr = await _build_service(tmp_path, analyze=analyze, event_bus=event_bus)
    try:
        with pytest.raises(FileNotFoundError):
            await service.preview_chain(workflow_id="wf-missing", load_order_file=missing)

        # Nothing ran: no event, no orphan lock.
        event_bus.publish.assert_not_awaited()
        assert await lock_mgr.get_lock_info(LOAD_ORDER_RESOURCE_ID) is None
    finally:
        await lock_mgr.close()


@pytest.mark.asyncio
async def test_preview_chain_event_payload_has_id(tmp_path: pathlib.Path) -> None:
    """The published ops.hitl.preview event must carry an `id` so the Operations
    Hub router enqueues it (it drops HITL events lacking id/conflict_id)."""
    plugins_txt = tmp_path / "plugins.txt"
    plugins_txt.write_text("*A.esm\n", encoding="utf-8")

    async def analyze(_plugins: list[str], _runner: object) -> ConflictReport:
        return _critical_report()

    event_bus = AsyncMock(spec=CoreEventBus)
    event_bus.publish = AsyncMock()

    service, lock_mgr = await _build_service(tmp_path, analyze=analyze, event_bus=event_bus)
    try:
        await service.preview_chain(workflow_id="wf-id", load_order_file=plugins_txt)

        event_bus.publish.assert_awaited()
        published = event_bus.publish.await_args.args[0]
        assert published.payload.get("id") == "wf-id"
        assert published.payload.get("workflow_id") == "wf-id"
    finally:
        await lock_mgr.close()


# ---------------------------------------------------------------------------
# T-18: el check de límites del preview usa flags reales cuando hay rutas
# ---------------------------------------------------------------------------


class TestLimitesConFlagsReales:
    def _service(self, tmp_path: pathlib.Path, resolver: MagicMock, analyzer: MagicMock) -> ChainPreviewService:
        return ChainPreviewService(
            lock_manager=MagicMock(),
            snapshot_manager=MagicMock(),
            journal=AsyncMock(),
            path_resolver=resolver,
            path_validator=PathValidator(roots=[tmp_path]),
            event_bus=AsyncMock(),
            xedit_runner=MagicMock(),
            conflict_analyzer=analyzer,
        )

    async def test_con_rutas_resolubles_pasa_plugin_dirs(self, tmp_path: pathlib.Path) -> None:
        """T-18: con Skyrim/MO2 resolubles, el validador recibe los dirs y
        cuenta con flags reales (un ESPFE deja de inflar el pool full)."""
        skyrim = tmp_path / "Skyrim"
        (skyrim / "Data").mkdir(parents=True)
        mo2 = tmp_path / "MO2"
        (mo2 / "mods" / "ModA").mkdir(parents=True)
        resolver = _resolver_without_paths()
        resolver.get_skyrim_path = MagicMock(return_value=skyrim)
        resolver.get_mo2_instance_data_root = MagicMock(return_value=mo2)
        analyzer = MagicMock()
        analyzer.validate_load_order_limit = MagicMock(return_value=None)

        svc = self._service(tmp_path, resolver, analyzer)
        avisos = await svc._plugin_limit_warnings(["A.esp"], modlist_file=None)

        assert avisos == []
        kwargs = analyzer.validate_load_order_limit.call_args.kwargs
        dirs = {d.name for d in kwargs["plugin_dirs"]}
        assert "Data" in dirs
        assert "ModA" in dirs

    async def test_mo2_autodetectado_no_degrada(self, tmp_path: pathlib.Path) -> None:
        """review Codex #267: sin MO2_PATH pero con MO2 auto-detectable, se
        siguen leyendo headers reales (no se cae a la heurística)."""
        skyrim = tmp_path / "Skyrim"
        (skyrim / "Data").mkdir(parents=True)
        mo2 = tmp_path / "MO2"
        (mo2 / "mods" / "ModDetectado").mkdir(parents=True)
        resolver = _resolver_without_paths()
        resolver.get_skyrim_path = MagicMock(return_value=skyrim)
        resolver.get_mo2_instance_data_root = MagicMock(return_value=None)  # sin datos
        # Sin selección explícita (default del helper): el fallback a detect
        # sigue permitido.
        resolver.detect_mo2_path = MagicMock(return_value=mo2)  # pero detectable
        analyzer = MagicMock()
        analyzer.validate_load_order_limit = MagicMock(return_value=None)

        svc = self._service(tmp_path, resolver, analyzer)
        await svc._plugin_limit_warnings(["A.esp"], modlist_file=None)

        dirs = {d.name for d in analyzer.validate_load_order_limit.call_args.kwargs["plugin_dirs"]}
        assert "ModDetectado" in dirs  # se leyó del MO2 auto-detectado

    async def test_sin_rutas_degrada_a_none(self, tmp_path: pathlib.Path) -> None:
        """Sin entorno resoluble, el validador recibe plugin_dirs=None y
        degrada solo a la heurística (con su warning honesto)."""
        resolver = _resolver_without_paths()
        resolver.detect_mo2_path = MagicMock(return_value=None)  # tampoco auto-detectable
        analyzer = MagicMock()
        analyzer.validate_load_order_limit = MagicMock(return_value=None)

        svc = self._service(tmp_path, resolver, analyzer)
        await svc._plugin_limit_warnings(["A.esp"], modlist_file=None)

        assert analyzer.validate_load_order_limit.call_args.kwargs["plugin_dirs"] is None

    def test_dir_fuera_del_sandbox_se_descarta(self, tmp_path: pathlib.Path) -> None:
        """review Copilot #267: zero-trust — un dir de plugins que cae fuera
        del sandbox del PathValidator se descarta (no se lee ahí), best-effort."""
        sandbox = tmp_path / "sandbox"
        (sandbox / "Skyrim" / "Data").mkdir(parents=True)
        # MO2 vive FUERA del sandbox → sus mods deben descartarse.
        afuera = tmp_path / "afuera"
        (afuera / "mods" / "ModX").mkdir(parents=True)
        resolver = _resolver_without_paths()
        resolver.get_skyrim_path = MagicMock(return_value=sandbox / "Skyrim")
        resolver.get_mo2_instance_data_root = MagicMock(return_value=afuera)
        analyzer = MagicMock()
        analyzer.validate_load_order_limit = MagicMock(return_value=None)

        svc = ChainPreviewService(
            lock_manager=MagicMock(),
            snapshot_manager=MagicMock(),
            journal=AsyncMock(),
            path_resolver=resolver,
            path_validator=PathValidator(roots=[sandbox]),  # solo sandbox/ es válido
            event_bus=AsyncMock(),
            xedit_runner=MagicMock(),
            conflict_analyzer=analyzer,
        )

        dirs = svc._fuentes_de_plugins().plugin_dirs
        nombres = {d.name for d in dirs}
        assert "Data" in nombres  # dentro del sandbox: OK
        assert "ModX" not in nombres  # fuera: descartado


# ---------------------------------------------------------------------------
# T-20·2: el asistente de parcheo (recommend()) viaja al operador vía el preview
# ---------------------------------------------------------------------------


def _report_con_recomendaciones() -> ConflictReport:
    """Report con una lista nivelada (dedup entre dos losers) y un SPEL cuyo
    ganador pierde un flag crítico (escala a xedit_manual, T-19b)."""
    lvli = RecordConflict(
        form_id="00000010",
        editor_id="LListX",
        record_type="LVLI",
        winner="A.esm",
        losers=["B.esp"],
        severity="warning",
    )
    # Mismo record LVLI perdido por OTRO loser: al aplanar plugin_pairs aparece
    # dos veces — recommend() debe deduplicarlo y contarlo UNA sola vez.
    lvli_dup = RecordConflict(
        form_id="00000010",
        editor_id="LListX",
        record_type="LVLI",
        winner="A.esm",
        losers=["C.esp"],
        severity="warning",
    )
    spel = RecordConflict(
        form_id="00000020",
        editor_id="SpellX",
        record_type="SPEL",
        winner="A.esm",
        losers=["B.esp"],
        severity="critical",
        flag_alerts=(
            FlagAlert(
                form_id="00000020",
                editor_id="SpellX",
                record_type="SPEL",
                flag="Persistent",
                winner="A.esm",
                defined_by=("B.esp",),
                explanation="el ganador no preserva el flag",
                severity="critical",
            ),
        ),
    )
    return ConflictReport(
        total_conflicts=2,
        critical_conflicts=1,
        plugin_pairs=[
            PluginConflictPair(plugin_a="A.esm", plugin_b="B.esp", conflicts=[lvli, spel]),
            PluginConflictPair(plugin_a="A.esm", plugin_b="C.esp", conflicts=[lvli_dup]),
        ],
    )


@pytest.mark.asyncio
async def test_preview_xedit_adjunta_recomendaciones(tmp_path: pathlib.Path) -> None:
    """La etapa xEdit del manifiesto lleva las recomendaciones del asistente:
    LVLI→bashed_patch (deduplicado), SPEL→xedit_manual (escalada por flag), con
    FormIDs y alertas trazadas — el asistente ya no queda huérfano."""
    plugins_txt = tmp_path / "plugins.txt"
    plugins_txt.write_text("*A.esm\n", encoding="utf-8")

    async def analyze(_plugins: list[str], _runner: object) -> ConflictReport:
        return _report_con_recomendaciones()

    event_bus = AsyncMock(spec=CoreEventBus)
    event_bus.publish = AsyncMock()

    service, lock_mgr = await _build_service(tmp_path, analyze=analyze, event_bus=event_bus)
    try:
        manifest = await service.preview_chain(workflow_id="wf-rec", load_order_file=plugins_txt)

        xedit_stage = manifest.stages[1]
        assert xedit_stage.conflicts is not None
        por_tipo = {r.record_type: r for r in xedit_stage.conflicts.recommendations}
        assert set(por_tipo) == {"LVLI", "SPEL"}

        lvli = por_tipo["LVLI"]
        assert lvli.approach == "bashed_patch"
        assert lvli.conflict_count == 1  # dedup end-to-end: dos plugin_pairs, un record
        assert lvli.form_ids == ["00000010"]

        spel = por_tipo["SPEL"]
        assert spel.approach == "xedit_manual"  # escalada por flag crítico perdido
        assert "00000020" in spel.form_ids
        assert len(spel.flag_alerts) == 1
        assert spel.flag_alerts[0]["flag"] == "Persistent"

        # proposed_resolution se reconcilia con las recomendaciones (enfoques
        # distintos en orden de severidad: crítico SPEL primero, luego LVLI).
        assert xedit_stage.conflicts.proposed_resolution == "xedit_manual, bashed_patch"
    finally:
        await lock_mgr.close()


@pytest.mark.asyncio
async def test_preview_xedit_reconcilia_proposed_resolution_listas_niveladas(tmp_path: pathlib.Path) -> None:
    """review Codex #272: un report con solo listas niveladas no-críticas ya no
    propone create_merged_patch (rechazado por ADR 0001) contradiciendo la
    recomendación bashed_patch — proposed_resolution deriva de las recomendaciones."""
    plugins_txt = tmp_path / "plugins.txt"
    plugins_txt.write_text("*A.esm\n", encoding="utf-8")

    async def analyze(_plugins: list[str], _runner: object) -> ConflictReport:
        lvli = RecordConflict(
            form_id="00000010",
            editor_id="LListX",
            record_type="LVLI",
            winner="A.esm",
            losers=["B.esp"],
            severity="warning",
        )
        return ConflictReport(
            total_conflicts=1,
            critical_conflicts=0,  # no crítico: xedit_service propondría create_merged_patch
            plugin_pairs=[PluginConflictPair(plugin_a="A.esm", plugin_b="B.esp", conflicts=[lvli])],
        )

    event_bus = AsyncMock(spec=CoreEventBus)
    event_bus.publish = AsyncMock()

    service, lock_mgr = await _build_service(tmp_path, analyze=analyze, event_bus=event_bus)
    try:
        manifest = await service.preview_chain(workflow_id="wf-lvli", load_order_file=plugins_txt)

        conflicts = manifest.stages[1].conflicts
        assert conflicts is not None
        assert conflicts.proposed_resolution == "bashed_patch"  # NO "create_merged_patch"
        assert [r.approach for r in conflicts.recommendations] == ["bashed_patch"]
    finally:
        await lock_mgr.close()


@pytest.mark.asyncio
async def test_preview_xedit_sin_conflictos_recomendaciones_vacias(tmp_path: pathlib.Path) -> None:
    """Sin conflictos no hay recomendaciones — el manifiesto es honesto (lista
    vacía), no inventa un enfoque."""
    plugins_txt = tmp_path / "plugins.txt"
    plugins_txt.write_text("*A.esm\n", encoding="utf-8")

    async def analyze(_plugins: list[str], _runner: object) -> ConflictReport:
        return ConflictReport(total_conflicts=0, critical_conflicts=0, plugin_pairs=[])

    event_bus = AsyncMock(spec=CoreEventBus)
    event_bus.publish = AsyncMock()

    service, lock_mgr = await _build_service(tmp_path, analyze=analyze, event_bus=event_bus)
    try:
        manifest = await service.preview_chain(workflow_id="wf-sin", load_order_file=plugins_txt)

        xedit_stage = manifest.stages[1]
        assert xedit_stage.conflicts is not None
        assert xedit_stage.conflicts.recommendations == []
    finally:
        await lock_mgr.close()


# ---------------------------------------------------------------------------
# A3: el preview no puede lanzar LOOT
# ---------------------------------------------------------------------------


def test_el_preview_no_tiene_runner_de_loot() -> None:
    """Ni parámetro ni referencia: el preview no puede construir ni llamar un LOOT."""
    assert "loot_runner" not in inspect.signature(ChainPreviewService.__init__).parameters
    arbol = ast.parse(pathlib.Path(chain_preview_module.__file__).read_text(encoding="utf-8"))
    nombres = {n.id for n in ast.walk(arbol) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(arbol) if isinstance(n, ast.Attribute)
    }
    assert not nombres & {"LOOTRunner", "LOOTConfig", "_loot_runner", "BrokeredLootRunner"}
    importados = {
        alias.name
        for n in ast.walk(arbol)
        if isinstance(n, ast.ImportFrom) and n.module and "loot" in n.module
        for alias in n.names
    }
    assert importados <= {"LOAD_ORDER_RESOURCE_ID"}


def test_ancla_el_preview_no_puede_escribir_el_orden_de_carga() -> None:
    """Sin red de restauración, lo que garantiza «no escribe» es que toda etapa sea de lectura.

    Congela las dos mitades: la reserva se toma sin archivos que restaurar, y cada
    servicio que podría mutar corre con ``dry_run=True``. Una etapa nueva que use uno
    de esos servicios sin el flag, o que vuelva a pedir una restauración, rompe acá.
    """
    arbol = ast.parse(pathlib.Path(chain_preview_module.__file__).read_text(encoding="utf-8"))
    llamadas = [n for n in ast.walk(arbol) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]

    transacciones = [{kw.arg for kw in n.keywords} for n in llamadas if n.func.attr == "transaccion"]
    assert transacciones == [{"snapshot_manager", "agent_id", "metadata"}]

    etapas = {
        ast.unparse(n.func): {kw.arg: ast.unparse(kw.value) for kw in n.keywords}.get("dry_run")
        for n in llamadas
        if ast.unparse(n.func.value) in {"self._xedit_service", "self._dyndolod_service", "self._xedit_runner"}
    }
    assert etapas == {"self._xedit_service.execute_patch": "True", "self._dyndolod_service.execute": "True"}

    escritores = {"write_text", "write_bytes", "open", "replace", "rename", "unlink", "restore_snapshot"}
    assert not {n.func.attr for n in llamadas} & escritores


def test_el_provider_del_preview_no_construye_un_loot() -> None:
    from sky_claw.app.orchestrator import dispatcher_dependencies

    arbol = ast.parse(pathlib.Path(dispatcher_dependencies.__file__).read_text(encoding="utf-8"))
    nombres = {n.id for n in ast.walk(arbol) if isinstance(n, ast.Name)}
    assert "LOOTRunner" not in nombres
