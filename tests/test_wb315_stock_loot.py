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
        bridge_events_dropped = 0
        descriptor_path = raiz / "controller/desc.json"

        def __init__(self) -> None:
            import asyncio

            self._events: asyncio.Queue[dict[str, object]] = asyncio.Queue()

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


async def test_sesion_mo2_para_loot_drena_eventos_en_cierre_limpio_y_no_en_cuarentena(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reproduce e2e58e: en sesión única, LOOT limpio no debe ensuciar el health posterior de WB315."""
    import asyncio
    import contextlib

    def preparar_caso(sub: str, *, cuarentena: str | None = None, descartados: int = 0):
        base = tmp_path / sub
        base.mkdir()
        raiz, ident = _preparar_copia_sellada(base)
        mo = raiz / "instances" / ident / "mo2"
        (mo / "plugins/skyclaw_bridge").mkdir(parents=True)
        (raiz / "controller/logs").mkdir(parents=True)
        (raiz / "preorder").mkdir(parents=True)
        lanzamiento = str(uuid4())
        ticket = vista_stock.SalidaStock(raiz, ident, lanzamiento, "Bosque")
        sesion = stock.port.Sesion(raiz, ident, ticket, "s" * 64)

        class FalsoBroker:
            def __init__(self) -> None:
                self.quarantine_reason: str | None = None
                self.bridge_events_dropped = descartados
                self.descriptor_path = raiz / "controller/desc.json"
                self._events: asyncio.Queue[dict[str, object]] = asyncio.Queue()

            @contextlib.asynccontextmanager
            async def prestamo_etapa6(self, *, construir: bool):
                yield

            @contextlib.asynccontextmanager
            async def hold_instance_ownership(self):
                yield

            def cierre_para_recuperacion(self):
                async def cerrar():
                    if cuarentena is not None:
                        self.quarantine_reason = cuarentena

                return cerrar

            async def wait_until_ready(self, *, timeout: float = 90.0):
                return None

        return raiz, ident, lanzamiento, sesion, FalsoBroker()

    class FalsoProc:
        returncode = 0

        def poll(self):
            return None

    def falso_comprobar(m: Path, d: Path):
        cfg_p = m / "plugins/skyclaw_bridge/bridge_config.json"
        return cfg_p, (json.loads(cfg_p.read_text("utf-8")) if cfg_p.is_file() else {})

    monkeypatch.setattr(stock, "_comprobar_bridge", falso_comprobar)
    monkeypatch.setattr(stock.subprocess, "Popen", lambda *a, **k: FalsoProc())
    monkeypatch.setattr(stock.port, "cerrar_lanzador", lambda proc, tk: None)

    # Caso 1: cierre limpio -> archiva y drena los eventos del job de LOOT.
    raiz1, ident1, launch1, sesion1, broker1 = preparar_caso("limpio")
    monkeypatch.setattr(stock, "admitir", lambda r, i, p, c: sesion1)
    async with stock.sesion_mo2_para_loot(raiz1, ident1, "Bosque", broker1):
        broker1._events.put_nowait({"type": "launch_ack", "job_id": "loot-1"})
        broker1._events.put_nowait({"type": "event", "event": "worker_exit", "job_id": "loot-1"})
    assert broker1._events.empty()
    archivo = raiz1 / "controller" / "logs" / f"loot-mo2-{launch1}" / "bridge-events.json"
    assert archivo.is_file()
    datos = json.loads(archivo.read_text("utf-8"))
    assert datos == {
        "events": [
            {"type": "launch_ack", "job_id": "loot-1"},
            {"type": "event", "event": "worker_exit", "job_id": "loot-1"},
        ],
        "dropped": 0,
    }

    # Caso 2: eventos descartados > 0 -> NO drena ni oculta el estado sucio.
    raiz2, ident2, launch2, sesion2, broker2 = preparar_caso("descartados", descartados=1)
    monkeypatch.setattr(stock, "admitir", lambda r, i, p, c: sesion2)
    async with stock.sesion_mo2_para_loot(raiz2, ident2, "Bosque", broker2):
        broker2._events.put_nowait({"type": "launch_ack", "job_id": "loot-2"})
    assert not broker2._events.empty()
    assert not (raiz2 / "controller" / "logs" / f"loot-mo2-{launch2}" / "bridge-events.json").exists()

    # Caso 3: cuarentena activa al cerrar -> falla cerrado y NO drena ni oculta el estado sucio.
    raiz3, ident3, launch3, sesion3, broker3 = preparar_caso("cuarentena", cuarentena="worker vivo")
    monkeypatch.setattr(stock, "admitir", lambda r, i, p, c: sesion3)
    with pytest.raises(RuntimeError, match="cuarentena"):
        async with stock.sesion_mo2_para_loot(raiz3, ident3, "Bosque", broker3):
            broker3._events.put_nowait({"type": "launch_ack", "job_id": "loot-3"})
    assert not broker3._events.empty()
    assert not (raiz3 / "controller" / "logs" / f"loot-mo2-{launch3}" / "bridge-events.json").exists()


@pytest.mark.parametrize("fase", ["lanzar", "cerrar", "salida_previa"])
async def test_sesion_gestionada_no_pierde_la_propiedad_de_mo2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fase: str
) -> None:
    """Sólo dobles. Una cancelación durante el lanzamiento o drenaje no debe dejar MO2 sin dueño."""
    import asyncio
    import contextlib

    raiz, ident = _preparar_copia_sellada(tmp_path)
    (raiz / "controller/logs").mkdir(parents=True)
    ticket = vista_stock.SalidaStock(raiz, ident, str(uuid4()), "Bosque")
    sesion = stock.port.Sesion(raiz, ident, ticket, "s" * 64)
    monkeypatch.setattr(stock, "admitir", lambda *args: sesion)
    orden: list[str] = []
    propietario = asyncio.current_task()
    assert propietario is not None
    bucle = asyncio.get_running_loop()
    proc = MagicMock()
    proc.poll.return_value = None

    def lanzar(*args, **kwargs):
        orden.append("lanzar")
        if fase == "lanzar":
            bucle.call_soon_threadsafe(propietario.cancel)
        return proc

    async def cerrar() -> None:
        orden.append("cerrar")
        if fase == "cerrar":
            propietario.cancel()
            await asyncio.sleep(0)

    def solicitar_salida(p, t):
        assert p is proc and t is ticket
        orden.append("salida")

    monkeypatch.setattr(stock, "_lanzar_mo2_stock", lanzar)
    monkeypatch.setattr(stock.port, "cerrar_lanzador", solicitar_salida)
    broker = MagicMock(quarantine_reason=None, bridge_events_dropped=0)
    broker.prestamo_etapa6.return_value = contextlib.nullcontext()
    broker.hold_instance_ownership.return_value = contextlib.nullcontext()
    broker.cierre_para_recuperacion.return_value = cerrar
    broker.wait_until_ready = AsyncMock()
    with pytest.raises(RuntimeError if fase == "salida_previa" else asyncio.CancelledError):
        async with stock.sesion_mo2_para_loot(raiz, ident, "Bosque", broker):
            if fase == "salida_previa":
                proc.poll.return_value = 1
    assert orden == (["lanzar", "cerrar"] if fase == "salida_previa" else ["lanzar", "cerrar", "salida"])
    assert stock.port.actual() is None


async def test_solo_el_asentamiento_confirmado_autoriza_la_reescritura(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raiz, ident = _preparar_copia_sellada(tmp_path)
    mo = raiz / "instances" / ident / "mo2"
    mo.mkdir(parents=True)
    broker = MagicMock()
    runner = BrokeredLootRunner(
        broker=broker,
        instance_id=ident,
        mo2_root=mo,
        profile="Bosque",
        game_data_dir=tmp_path / "game/Data",
        loot_exe=tmp_path / "LOOT.exe",
        timeout=60,
        mutation_targets=lambda: (),
    )
    asentar = AsyncMock()
    monkeypatch.setattr(stock, "asentar_mo2_post_loot", asentar)
    assert await runner.asentar_tras_sort() is False
    asentar.assert_not_awaited()
    runner._uso_mo2_gestionado.set(True)
    assert await runner.asentar_tras_sort() is True
    asentar.assert_awaited_once_with(raiz, ident, "Bosque", broker)
    assert await runner.asentar_tras_sort() is False
    runner._uso_mo2_gestionado.set(True)
    monkeypatch.setattr(runner, "_copia_stock", lambda: None)
    with pytest.raises(ValueError, match="acreditar la copia"):
        await runner.asentar_tras_sort()
    assert not runner.gestiono_mo2_stock
    asentar.assert_awaited_once()
