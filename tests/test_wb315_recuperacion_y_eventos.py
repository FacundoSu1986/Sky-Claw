"""Simulaciones locales (no destructivas) de interrupción, recuperación y pérdida de eventos."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from sky_claw.local.mo2 import wb315_sesion as sesion
from sky_claw.local.mo2 import wb315_stock as stock
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock
from sky_claw.local.tools.wrye_bash_service import Stage6Mode, WryeBashPipelineService


def _preparar_copia_sellada(base: Path) -> tuple[Path, str]:
    ident = str(uuid4())
    raiz = base / f"wb315-{ident}"
    for rel in (
        "candidate/mit",
        "candidate/fixtures",
        "controller/home/.sky_claw",
        "controller/roaming",
        "controller/local",
        "controller/temp",
        "controller/logs",
        f"instances/{ident}/mo2/plugins/skyclaw_bridge",
        f"runs/{ident}/game/Data",
        "stage6-app/tools",
        "stage6-app/staging",
    ):
        (raiz / rel).mkdir(parents=True, exist_ok=True)
    (raiz / "candidate/mit/SkyClawApp.exe").write_bytes(b"exe")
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
    loot = raiz / "controller/loot-private/sid/LOOT.exe"
    loot.parent.mkdir(parents=True, exist_ok=True)
    loot.write_bytes(b"loot")
    (raiz / "controller/home/.sky_claw/config.toml").write_text(
        f'loot_exe = {json.dumps(str(loot))}\nloot_local_only = true\n\n[stage6]\nprofile = "Bosque Ñire"\n',
        encoding="utf-8",
    )
    return raiz, ident


def test_traspaso_interrumpido_padre_vivo_o_puerto_ocupado_falla_cerrado(monkeypatch: pytest.MonkeyPatch) -> None:
    def padre_no_sale(pid: int, restante_ms: int) -> None:
        raise RuntimeError(f"El proceso padre ({pid}) no cerró dentro del plazo esperado.")

    monkeypatch.setattr(sesion, "_esperar_pid_windows", padre_no_sale)
    with pytest.raises(RuntimeError, match="no cerró"):
        sesion.esperar_salida_padre(999998, puertos=(8080, 8765), timeout=1.0)

    monkeypatch.setattr(sesion, "_esperar_pid_windows", lambda pid, ms: None)
    monkeypatch.setattr(sesion.ventana, "puerto_libre", lambda p: False)
    with pytest.raises(RuntimeError, match="siguen ocupados"):
        sesion.esperar_salida_padre(999998, puertos=(8080, 8765), timeout=0.2)


def test_copia_truncada_o_manifiesto_alterado_no_se_admite_al_arrancar(tmp_path: Path) -> None:
    raiz, _ = _preparar_copia_sellada(tmp_path)
    (raiz / "portable.json").unlink()
    with pytest.raises(ValueError):
        sesion.verificar_copia_lanzable(raiz)

    raiz2, _ = _preparar_copia_sellada(tmp_path / "alt")
    (raiz2 / "candidate/manifest.json").write_text('{"schema": 1, "tampered": true}\n', encoding="utf-8")
    with pytest.raises(ValueError):
        sesion.verificar_copia_lanzable(raiz2)


async def test_cierre_prematuro_de_mo2_antes_del_bridge_falla_cerrado() -> None:
    class ProcMuerto:
        returncode = 42

        def poll(self) -> int:
            return 42

    broker = MagicMock()

    async def nunca_conecta(*, timeout: float = 90.0) -> None:
        await asyncio.sleep(timeout)

    broker.wait_until_ready = nunca_conecta
    with pytest.raises(RuntimeError, match="terminó antes de conectar el bridge.*42"):
        await stock._esperar_bridge_o_salida(broker, ProcMuerto(), timeout=5.0)  # type: ignore[arg-type]


async def test_deriva_en_asentar_mo2_post_loot_falla_cerrado(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raiz, ident = _preparar_copia_sellada(tmp_path)
    pf = raiz / "instances" / ident / "mo2/profiles/Bosque"
    pf.mkdir(parents=True)
    (pf / "modlist.txt").write_text("+ModA\n", encoding="utf-8")
    ordenes = [
        SimpleNamespace(orden=("Skyrim.esm", "A.esp", "B.esp"), inactivos=()),
        SimpleNamespace(orden=("Skyrim.esm", "B.esp", "A.esp"), inactivos=()),
    ]
    monkeypatch.setattr(stock.perfiles, "carpeta", lambda mo, p: pf)
    monkeypatch.setattr(stock.perfiles, "leer_orden", lambda d: ordenes.pop(0))

    @contextlib.asynccontextmanager
    async def falsa_sesion(r: Path, i: str, p: str, b: object):
        yield None

    monkeypatch.setattr(stock, "sesion_mo2_para_loot", falsa_sesion)
    with pytest.raises(ValueError, match="alteró el orden"):
        await stock.asentar_mo2_post_loot(raiz, ident, "Bosque", MagicMock())


async def test_perdida_de_eventos_y_copia_de_un_solo_uso_escriben_failure_sin_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raiz, ident = _preparar_copia_sellada(tmp_path)
    mo = raiz / "instances" / ident / "mo2"
    run = raiz / "runs" / ident
    proof = raiz / "reports" / ident
    ticket = vista_stock.SalidaStock(raiz, ident, str(uuid4()), "Bosque")
    s = stock.port.Sesion(raiz, ident, ticket, "s" * 64)

    class BrokerConPerdida:
        def __init__(self) -> None:
            self._events: asyncio.Queue[dict[str, object]] = asyncio.Queue()
            self.bridge_events_dropped = 1
            self.quarantine_reason = None
            self.descriptor_path = raiz / "controller/desc.json"

        def assert_instance_owned(self) -> None:
            return None

        def cierre_para_recuperacion(self):
            return AsyncMock()

    plan = SimpleNamespace(perfil="Bosque")
    seleccion = SimpleNamespace(plan=plan)
    monkeypatch.setattr(stock, "_revalidar", lambda r, i: None)
    monkeypatch.setattr(stock, "seleccionar", lambda r, i, p: seleccion)
    monkeypatch.setattr(stock, "receta", lambda r, i, p: plan)
    monkeypatch.setattr(stock, "wrye_mutation_targets", lambda r, m, p: (r, mo / "overwrite", mo / "mods", m, r))
    monkeypatch.setattr(stock.tx, "inventory", lambda p: {})

    with stock.port.vincular(s):
        with pytest.raises(ValueError, match="broker limpio"):
            await stock.ejecutar(
                raiz,
                ident,
                BrokerConPerdida(),  # type: ignore[arg-type]
                1,
                AsyncMock(),
                AsyncMock(),
                seleccion=seleccion,  # type: ignore[arg-type]
            )

    fallo = json.loads((proof / "failure.json").read_text("utf-8"))
    assert fallo["stage"] == "consulta"
    assert fallo["rollback_forbidden"] is True
    assert not (proof / "report.json").exists()
    assert not (raiz / "last-result.json").exists()

    # Reintentar sobre la misma copia con snapshot preexistente falla cerrado por un solo uso.
    (run / "snapshot").mkdir(parents=True)
    with stock.port.vincular(s):
        with pytest.raises(ValueError, match="un solo uso"):
            await stock.ejecutar(
                raiz,
                ident,
                BrokerConPerdida(),  # type: ignore[arg-type]
                2,
                AsyncMock(),
                AsyncMock(),
                seleccion=seleccion,  # type: ignore[arg-type]
            )
    assert (proof / "failure.json").is_file()


def test_modo_asistido_sigue_disponible_sin_dependencia_de_wb315_stock() -> None:
    svc = WryeBashPipelineService(stage6_options={"mode": "assisted"})
    assert svc._stage6_invalid is False
    assert svc._stage6_options.mode is Stage6Mode.ASSISTED
