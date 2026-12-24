"""Pruebas de admisión autoanclada G58 y ciclo gestionado MO2+LOOT."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from sky_claw.local.mo2 import wb315_stock as stock
from sky_claw.local.mo2.brokered_loot import BrokeredLootRunner
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock
from sky_claw.local.mo2.vfs_broker import VfsBrokerError


def _preparar_copia_sellada(base: Path) -> tuple[Path, str]:
    ident = str(uuid4())
    raiz = base / f"wb315-{ident}"
    (raiz / "candidate").mkdir(parents=True)
    manifiesto = raiz / "candidate/manifest.json"
    manifiesto.write_text('{"schema": 1, "files": {}}\n', encoding="utf-8")
    digest = hashlib.sha256(manifiesto.read_bytes()).hexdigest()
    (raiz / "portable.json").write_text(
        json.dumps(
            {
                "edition": vista_stock.EDICION_CALCULO,
                "run_id": ident,
                "manifest_sha256": digest,
            }
        ),
        encoding="utf-8",
    )
    return raiz, ident


def test_vista_stock_admite_copia_usuario_solo_con_sello_integro(tmp_path: Path) -> None:
    ident = str(uuid4())
    sin_sello = tmp_path / f"wb315-{ident}"
    sin_sello.mkdir()
    assert not vista_stock.es_de_calculo(sin_sello)
    with vista_stock.preparacion_en_curso(sin_sello):
        assert vista_stock.es_de_calculo(sin_sello)
    assert not vista_stock.es_de_calculo(sin_sello)

    sellada, ident_s = _preparar_copia_sellada(tmp_path)
    assert vista_stock.es_de_calculo(sellada)
    vista_stock.exigir_instancia(sellada, ident_s)
    assert stock.es_copia(sellada)

    # Alterar manifest.json rompe inmediatamente la admisión.
    (sellada / "candidate/manifest.json").write_text('{"schema": 1, "files": {"x": "y"}}\n', encoding="utf-8")
    assert not vista_stock.es_de_calculo(sellada)


def test_sello_usa_auxiliar_g58_para_copia_de_usuario(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raiz, ident = _preparar_copia_sellada(tmp_path)
    mo = raiz / "instances" / ident / "mo2"
    juego = raiz / "runs" / ident / "game"
    mo.mkdir(parents=True)
    juego.mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(stock.port, "_controlador", lambda *a, **k: None)
    monkeypatch.setattr(vista_stock, "validar", lambda *a, **k: ident)
    monkeypatch.setattr(stock.lab, "hashes", lambda p: {})
    monkeypatch.setattr(stock.lab, "_pin_canonico", lambda d: stock._BINARIOS)
    capturado: dict[str, str] = {}

    def falso_paquete(r: Path, i: str, edicion: str, auxiliar: str) -> str:
        capturado["auxiliar"] = auxiliar
        return "s" * 64

    monkeypatch.setattr(stock.port, "_paquete", falso_paquete)
    stock._sello(raiz, ident)
    assert capturado["auxiliar"] == stock._AUXILIAR_G58


async def test_brokered_loot_precheck_admite_copia_stock_sin_mo2_abierto_y_respeta_cuarentena(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raiz, ident = _preparar_copia_sellada(tmp_path)
    mo = raiz / "instances" / ident / "mo2"
    (mo / "mods").mkdir(parents=True)
    game_data = raiz / "runs" / ident / "game/Data"
    game_data.mkdir(parents=True)
    loot_exe = tmp_path / "LOOT.exe"
    loot_exe.write_bytes(b"loot")

    broker = MagicMock()
    broker.quarantine_reason = None
    broker.wait_until_ready = AsyncMock(side_effect=VfsBrokerError("MO2 cerrado"))

    runner = BrokeredLootRunner(
        broker=broker,
        instance_id="sid-1",
        data_root=mo,
        mods_dir=mo / "mods",
        install_root=mo,
        profile="Bosque",
        game_data_dir=game_data,
        loot_exe=loot_exe,
        timeout=60,
        mutation_targets=lambda: (),
        loot_data_path=tmp_path / "loot_data",
        loot_data_base=tmp_path / "loot_base",
    )

    # Sin cuarentena y con copia válida, el pre-HITL permite continuar.
    monkeypatch.setattr(stock, "validar_copia_para_loot", lambda r, i, p: None)
    assert await runner.motivo_si_el_backend_no_puede_servir() is None

    # Con cuarentena activa, siempre falla cerrado.
    broker.quarantine_reason = "lock huérfano"
    motivo = await runner.motivo_si_el_backend_no_puede_servir()
    assert motivo is not None and "cuarentena" in motivo

    # Sin cuarentena y copia inválida, devuelve el motivo de error.
    broker.quarantine_reason = None

    def falla_copia(r: Path, i: str, p: str) -> None:
        raise ValueError("binario alterado")

    monkeypatch.setattr(stock, "validar_copia_para_loot", falla_copia)
    motivo_invalido = await runner.motivo_si_el_backend_no_puede_servir()
    assert motivo_invalido is not None and "binario alterado" in motivo_invalido


async def test_asentar_mo2_post_loot_verifica_orden_y_modlist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import contextlib

    raiz, ident = _preparar_copia_sellada(tmp_path)
    perfil_dir = raiz / "instances" / ident / "mo2/profiles/Bosque"
    perfil_dir.mkdir(parents=True)
    modlist = perfil_dir / "modlist.txt"
    modlist.write_text("+ModA\n", encoding="utf-8")
    orden = SimpleNamespace(orden=("Skyrim.esm",), inactivos=())

    monkeypatch.setattr(stock.perfiles, "carpeta", lambda mo, p: perfil_dir)
    monkeypatch.setattr(stock.perfiles, "leer_orden", lambda d: orden)

    @contextlib.asynccontextmanager
    async def falsa_sesion(r: Path, i: str, p: str, b: object):
        yield None

    monkeypatch.setattr(stock, "sesion_mo2_para_loot", falsa_sesion)
    await stock.asentar_mo2_post_loot(raiz, ident, "Bosque", MagicMock())

    # Si modlist.txt cambia durante el asentamiento, falla cerrado.
    @contextlib.asynccontextmanager
    async def sesion_mutante(r: Path, i: str, p: str, b: object):
        modlist.write_text("-ModA\n", encoding="utf-8")
        yield None

    monkeypatch.setattr(stock, "sesion_mo2_para_loot", sesion_mutante)
    with pytest.raises(ValueError, match="alteró"):
        await stock.asentar_mo2_post_loot(raiz, ident, "Bosque", MagicMock())


async def test_sesion_mo2_para_loot_vincula_sesion_y_escribe_en_controller_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reproduce e2e58b: ruta_de_sesion exige port.vincular(sesion) y logs fuera de reports/."""
    import contextlib

    raiz, ident = _preparar_copia_sellada(tmp_path)
    mo = raiz / "instances" / ident / "mo2"
    (mo / "plugins/skyclaw_bridge").mkdir(parents=True)
    (raiz / "controller/logs").mkdir(parents=True)
    (raiz / "preorder").mkdir(parents=True)
    lanzamiento = str(uuid4())
    ticket = vista_stock.SalidaStock(raiz, ident, lanzamiento, "Bosque")
    sesion = stock.port.Sesion(raiz, ident, ticket, "s" * 64)

    monkeypatch.setattr(stock, "admitir", lambda r, i, p, c: sesion)

    def falso_comprobar(m: Path, d: Path):
        cfg_p = m / "plugins/skyclaw_bridge/bridge_config.json"
        return cfg_p, (json.loads(cfg_p.read_text("utf-8")) if cfg_p.is_file() else {})

    monkeypatch.setattr(stock, "_comprobar_bridge", falso_comprobar)

    cerrados: list[str] = []
    lanzados: list[Path] = []
    espera_ok = {"ok": False}

    class FalsoBroker:
        quarantine_reason = None
        descriptor_path = raiz / "controller/desc.json"

        @contextlib.asynccontextmanager
        async def prestamo_etapa6(self, *, construir: bool):
            assert construir is True
            yield

        @contextlib.asynccontextmanager
        async def hold_instance_ownership(self):
            yield

        def cierre_para_recuperacion(self):
            async def cerrar():
                cerrados.append("broker")

            return cerrar

        async def wait_until_ready(self, *, timeout: float = 90.0):
            espera_ok["ok"] = True

    class FalsoProc:
        returncode = 0

        def poll(self):
            return None

    def falso_popen(argv, *, cwd, env, stdin, stdout, stderr, creationflags):
        # Debe correr con la sesión vinculada y log bajo controller/logs/.
        assert stock.port.actual() is sesion
        lanzados.append(Path(stdout.name))
        return FalsoProc()

    monkeypatch.setattr(stock.subprocess, "Popen", falso_popen)
    monkeypatch.setattr(stock.port, "cerrar_lanzador", lambda proc, tk: cerrados.append("mo2"))

    async with stock.sesion_mo2_para_loot(raiz, ident, "Bosque", FalsoBroker()) as obtenido:
        assert obtenido is ticket
        assert espera_ok["ok"] is True
        assert stock.port.actual() is sesion

    assert stock.port.actual() is None
    assert cerrados == ["broker", "mo2"]
    assert len(lanzados) == 1
    assert lanzados[0].parent == raiz / "controller" / "logs" / f"loot-mo2-{lanzamiento}"
    assert (mo / "plugins/skyclaw_bridge/bridge_config.json").is_file()
