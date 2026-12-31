"""El commit de etapa 7 exige masters disponibles para cada salida, incluidos los splits."""

from pathlib import Path

import pytest

from sky_claw.app.core.event_bus import CoreEventBus
from sky_claw.app.db.journal import OperationJournal, TransactionStatus
from sky_claw.app.db.locks import DistributedLockManager
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.local.mo2 import brokered_synthesis
from sky_claw.local.tools.synthesis_service import SynthesisPipelineService
from tests.test_brokered_synthesis import (
    _construir_tes4,
    _escenario_mo2,
    _PreparadorFalso,
    _resolver_para_servicio,
    _sembrar_etapa6_synthesis,
)
from tests.test_synthesis_promocion_administrada import _SALIDA_OK, _BrokerConCli


@pytest.mark.parametrize("backend", ["standalone", "brokered"])
@pytest.mark.parametrize(
    ("master_base", "master_split", "rechazado"),
    [
        pytest.param("NoExiste.esp", "Synthesis.esp", "NoExiste.esp", id="ausente-en-base"),
        pytest.param("MiModVirtual.esp", "Inactivo.esp", "Inactivo.esp", id="inactivo-en-split"),
        pytest.param("Synthesis_2.esp", "MiModVirtual.esp", "Synthesis_2.esp", id="dependencia-posterior"),
        pytest.param("MiModVirtual.esp", "Synthesis_2.esp", "Synthesis_2.esp", id="autorreferencia"),
        pytest.param("mimodVIRTUAL.esp", "Synthesis.esp", None, id="activo-y-base-del-mismo-lote"),
        pytest.param("Update.esm", "MiModVirtual.esp", None, id="oficial-implicito"),
        pytest.param("Dawnguard.esm", "MiModVirtual.esp", "Dawnguard.esm", id="oficial-ausente"),
        pytest.param("Update.esm", "Update.esm", "Update.esm", id="master-vaciado-durante-la-corrida"),
        pytest.param("Synthesis_3.esp", "MiModVirtual.esp", "Synthesis_3.esp", id="split-retirado"),
    ],
)
async def test_solo_se_confirma_el_lote_con_masters_resolubles(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
    master_base: str,
    master_split: str,
    rechazado: str | None,
) -> None:
    rutas = _escenario_mo2(tmp_path)
    brokered = backend == "brokered"
    monkeypatch.setattr(brokered_synthesis, "_CONTENCION_SYNTHESIS_VERIFICADA", True)
    destino = rutas["output"] if brokered else rutas["mo2"] / "overwrite"
    destino.mkdir(exist_ok=True)
    if not brokered:
        (rutas["data_fisico"] / "MiModVirtual.esp").write_bytes(
            (rutas["data_virtual"] / "MiModVirtual.esp").read_bytes()
        )
    # Ambos existen en Data. Solo el oficial es implícitamente activo.
    for carpeta in (rutas["data_fisico"], rutas["data_virtual"]):
        for nombre in ("Update.esm", "Inactivo.esp"):
            (carpeta / nombre).write_bytes(_construir_tes4(["Skyrim.esm"]))
    with rutas["plugins"].open("a", encoding="utf-8") as archivo:
        archivo.write("Inactivo.esp\n")
        if master_base == "Synthesis_3.esp":
            # Aunque se encuentre activo en el perfil previo, el nuevo lote sólo genera la base y _2.
            archivo.write("*Synthesis_3.esp\n")
            (rutas["data_fisico"] / master_base).write_bytes(_construir_tes4(["Skyrim.esm"]))
            (rutas["data_virtual"] / master_base).write_bytes(_construir_tes4(["Skyrim.esm"]))
    _sembrar_etapa6_synthesis(rutas)
    previo = _construir_tes4(["Skyrim.esm", "Bashed Patch, 0.esp"])
    base = destino / "Synthesis.esp"
    split = destino / "Synthesis_2.esp"
    base.write_bytes(previo)
    nueva_base = _construir_tes4(["Skyrim.esm", master_base])
    nuevo_split = _construir_tes4(["Skyrim.esm", master_split])
    invocado = False

    async def cli(args: list[str], **_kwargs: object) -> tuple[bytes, bytes, int]:
        nonlocal invocado
        if master_base == master_split == "Update.esm":
            data = rutas["data_virtual" if brokered else "data_fisico"]
            (data / "Update.esm").write_bytes(b"")
        salida = Path(args[args.index("--OutputDirectory") + 1])
        (salida / base.name).write_bytes(nueva_base)
        (salida / split.name).write_bytes(nuevo_split)
        invocado = True
        return _SALIDA_OK, b"", 0

    if not brokered:
        monkeypatch.setattr("sky_claw.local.tools.synthesis_runner.run_capture", cli)
    locks = DistributedLockManager(tmp_path / "locks.db", default_ttl=10.0, max_retries=1)
    snapshots = FileSnapshotManager(snapshot_dir=tmp_path / "snapshots")
    journal = OperationJournal(db_path=tmp_path / "journal.db")
    eventos = CoreEventBus()
    await locks.initialize()
    await snapshots.initialize()
    await journal.open()
    await eventos.start()
    try:
        servicio = SynthesisPipelineService(
            lock_manager=locks,
            snapshot_manager=snapshots,
            journal=journal,
            path_resolver=_resolver_para_servicio(rutas),
            event_bus=eventos,
            synthesis_settings_path=rutas["settings"],
            synthesis_backend=backend,
            vfs_broker=_BrokerConCli(rutas, cli) if brokered else None,
            instance_id="portable-main",
            preparador_fase1=_PreparadorFalso(rutas["mo2"] / "fase1") if brokered else None,
        )
        resultado = await servicio.execute_pipeline(patcher_ids=["PatcherA"])
        transacciones = await journal.list_recent_transactions()
    finally:
        await eventos.stop()
        await journal.close()
        await locks.close()

    assert invocado, resultado
    assert len(transacciones) == 1
    if rechazado is not None:
        assert resultado["success"] is False, resultado
        assert rechazado.lower() in resultado["message"].lower()
        assert transacciones[0].status == TransactionStatus.ROLLED_BACK
        assert base.read_bytes() == previo
        assert not split.exists()
    else:
        assert resultado["success"] is True, resultado
        assert transacciones[0].status == TransactionStatus.COMMITTED
        assert base.read_bytes() == nueva_base
        assert split.read_bytes() == nuevo_split
