#!/usr/bin/env python3
"""Driver del rig de contención de LOOT brokered (2026-12).

Usa la superficie del AGENTE (la misma de ``/api/chat`` y Telegram, sin LLM), como r0_loot_2/2b: arranca el
``AppContext`` productivo (``start_full``), espera al bridge y ejecuta la tool ``run_loot_sort`` del
``AsyncToolRegistry`` del ``LLMRouter``. Ese camino llega a ``BrokeredLootRunner`` → broker → worker → LOOT.exe.

Por corrida: 10 procesos canario (el análisis exige verlos en la traza), un observador aparte
(``loot_observador.py``), la corrida y el JSON de evidencia en ``cases/``. El driver NO libera cuarentenas, NO
reintenta y NO arregla nada: los cortes de L3/L4 los ejecuta el observador al ver ``LOOT.exe``.

Modos (uno por proceso):
  l0              instala el bridge desde el exe candidato con MO2 cerrado y verifica digest y worker
  serie --n N     L1: N corridas nominales en el mismo proceso
  l2              timeout: userlist cíclico en el data root de LOOT (R4); se restaura al terminar
  l3              muerte dura del worker efectivo al aparecer LOOT.exe
  l4              muerte dura de ModOrganizer.exe al aparecer LOOT.exe (R8)
  cierre          una corrida nominal después de liberar la cuarentena de L4

Entorno: el del lab (``SKYCLAW_ISOLATED=1``, HOME/APPDATA/LOCALAPPDATA/TEMP del lab, sin ``PYTHONUTF8``), cargado
por el operador antes de correr. ``LOOT_RIG_LAB`` apunta al lab; ``LOOT_RIG_PERFIL`` al perfil (R0_Descartable).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import pathlib
import secrets
import subprocess
import sys
import time

PACKAGE = pathlib.Path(__file__).resolve().parent.parent
CASES = PACKAGE / "cases"
LOGS = PACKAGE / "logs"
OBSERVADOR = pathlib.Path(__file__).resolve().parent / "loot_observador.py"
LAB = pathlib.Path(os.environ.get("LOOT_RIG_LAB", r"G:\Tests_Agentes\Claude\loot_contencion"))
MO2 = LAB / "mo2"
PERFIL = os.environ.get("LOOT_RIG_PERFIL", "R0_Descartable")
CICLO = (
    "plugins:\n"
    "  - name: 'BeardMaskFix.esp'\n    after: ['DAV_HiddenEquipment.esp']\n"
    "  - name: 'DAV_HiddenEquipment.esp'\n    after: ['BeardMaskFix.esp']\n"
)

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass


def ahora() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def escribir_json(path: pathlib.Path, datos: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(datos, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")


def setup_log(nombre: str) -> logging.Logger:
    LOGS.mkdir(parents=True, exist_ok=True)
    h = logging.FileHandler(LOGS / f"{nombre}-producto.log", encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    raiz = logging.getLogger()
    raiz.setLevel(logging.INFO)
    raiz.addHandler(h)
    return logging.getLogger("loot_driver")


def canario(n: int = 10) -> dict:
    t0 = time.time()
    pids = []
    for _ in range(n):
        p = subprocess.Popen(["cmd.exe", "/c", "exit", "0"], creationflags=0x08000000)
        pids.append(p.pid)
        p.wait()
    return {"pids": pids, "desde": t0, "hasta": time.time()}


def lanzar_observador(salida: pathlib.Path, desde: float, matar: str | None) -> subprocess.Popen:
    args = [sys.executable, str(OBSERVADOR), "--salida", str(salida), "--desde", f"{desde:.3f}"]
    if matar:
        args += ["--matar", matar, "--al-ver", "loot.exe"]
    # Proceso aparte, fuera del grupo del host.
    return subprocess.Popen(args, creationflags=0x00000008 | 0x00000200, close_fds=True)


def data_root(ctx) -> pathlib.Path:
    return pathlib.Path(os.environ["HOME"]) / ".sky_claw" / "state" / "loot" / str(ctx.vfs_instance_id) / PERFIL


async def contexto(logger: logging.Logger):
    from sky_claw.__main__ import _parse_args
    from sky_claw.app_context import start_full

    ctx = await start_full(_parse_args(["--mode", "gui"]))
    if type(ctx.vfs_loot_runner).__name__ != "BrokeredLootRunner":
        raise RuntimeError(f"el runner de LOOT no es el brokered: {type(ctx.vfs_loot_runner).__name__}")
    if ctx.vfs_broker is None:
        raise RuntimeError("vfs_broker ausente")
    razon = getattr(ctx.vfs_broker, "quarantine_reason", None)
    if razon:
        raise RuntimeError(f"CUARENTENA: el driver no la libera: {razon}")
    print("ESPERANDO_BRIDGE (abrí MO2 si no está abierto)", flush=True)
    await ctx.vfs_broker.wait_until_ready(timeout=900)
    print("BRIDGE_CONECTADO", flush=True)
    logger.info("bridge conectado; instancia=%s perfil=%s", ctx.vfs_instance_id, ctx.mo2_profile)
    return ctx


async def una_corrida(ctx, logger, *, caso: str, etiqueta: str, matar: str | None = None) -> dict:
    import psutil

    run_id = f"{caso}-{etiqueta}"
    datos: dict = {"caso": caso, "etiqueta": etiqueta, "run_id": run_id, "nonce": secrets.token_hex(6),
                   "inicio": ahora(), "host_pid": os.getpid(), "host_ct": psutil.Process().create_time(),
                   "matar": matar}
    datos["canario"] = canario()
    desde = time.time()
    datos["desde"] = desde
    obs_path = CASES / f"{run_id}-observador.json"
    datos["observador_json"] = obs_path.name
    obs = lanzar_observador(obs_path, desde, matar)
    datos["observador_pid"] = obs.pid
    logger.info("CORRIDA %s nonce=%s", run_id, datos["nonce"])
    registry = ctx.router._tools  # el AsyncToolRegistry del agente
    try:
        crudo = await asyncio.wait_for(registry.execute("run_loot_sort", {}), timeout=900)
        datos["resultado"] = json.loads(crudo) if isinstance(crudo, str) else crudo
    except Exception as exc:  # noqa: BLE001
        datos["resultado"] = {"exception": type(exc).__name__, "error": str(exc)}
    datos["fin_tarea_ts"] = time.time()
    try:
        datos["observador_rc"] = await asyncio.to_thread(obs.wait, 300)
    except subprocess.TimeoutExpired:
        datos["observador_rc"] = "timeout"
    datos["cuarentena"] = getattr(ctx.vfs_broker, "quarantine_reason", None)
    datos["fin"] = ahora()
    escribir_json(CASES / f"{run_id}.json", datos)
    r = datos["resultado"]
    logger.info("EVIDENCIA %s success=%s failure_reason=%s", run_id, r.get("success"), r.get("failure_reason"))
    print(f"{run_id}: success={r.get('success')} failure_reason={r.get('failure_reason')}", flush=True)
    return datos


async def con_contexto(nombre: str, cuerpo) -> int:
    logger = setup_log(nombre)
    ctx = await contexto(logger)
    try:
        await cuerpo(ctx, logger)
        return 0
    finally:
        try:
            await asyncio.wait_for(ctx.stop(), timeout=60)
        except Exception as exc:  # noqa: BLE001
            logger.warning("ctx.stop: %s: %s", type(exc).__name__, exc)


def run_l0(exe: pathlib.Path) -> int:
    import psutil

    from sky_claw.local.mo2.bridge_bundle import RUTA_DEL_BUNDLE
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.protocol import bundle_digest

    if any((p.info.get("name") or "").lower() == "modorganizer.exe" for p in psutil.process_iter(["name"])):
        raise SystemExit("MO2 está abierto: L0 instala con MO2 cerrado")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    r = subprocess.run([str(exe), "--mode", "install-vfs-bridge", "--mo2-root", str(MO2)],
                       capture_output=True, text=True, env=env, timeout=300)
    # Un instalador que falla deja un FAIL con evidencia, no una traza sin JSON.
    cfg: dict = {}
    instalado = None
    error = None
    try:
        cfg = json.loads((MO2 / "plugins" / "skyclaw_bridge" / "bridge_config.json").read_text(encoding="utf-8"))
        instalado = bundle_digest(MO2 / "plugins" / "skyclaw_bridge")
    except (OSError, ValueError) as exc:
        error = f"{type(exc).__name__}: {exc}"
    esperado = bundle_digest(RUTA_DEL_BUNDLE)
    worker = cfg.get("worker_executable")
    ok = bool(error is None and r.returncode == 0 and cfg.get("bundle_digest") == esperado == instalado
              and worker and pathlib.Path(worker).resolve() == exe.resolve())
    escribir_json(CASES / "l0.json", {"caso": "l0", "rc": r.returncode, "stdout": r.stdout[-4000:],
                                      "stderr": r.stderr[-4000:], "bridge_config": cfg, "digest_fuente": esperado,
                                      "digest_instalado": instalado, "error": error, "pass": ok, "fin": ahora()})
    print(f"L0 pass={ok}", flush=True)
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("modo", choices=["l0", "serie", "l2", "l3", "l4", "cierre"])
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--label", default="A01")
    ap.add_argument("--exe", type=pathlib.Path)
    a = ap.parse_args()
    CASES.mkdir(parents=True, exist_ok=True)
    if a.modo == "l0":
        if a.exe is None:
            raise SystemExit("l0 necesita --exe")
        return run_l0(a.exe)

    async def serie(ctx, logger):
        for k in range(1, a.n + 1):
            await una_corrida(ctx, logger, caso="l1", etiqueta=f"{a.label}-{k:02d}")

    async def l2(ctx, logger):
        userlist = data_root(ctx) / "userlist.yaml"
        previo = userlist.read_bytes() if userlist.exists() else None
        userlist.write_text(CICLO, encoding="utf-8")
        try:
            await una_corrida(ctx, logger, caso="l2", etiqueta=a.label)
        finally:
            if previo is None:
                userlist.unlink(missing_ok=True)
            else:
                userlist.write_bytes(previo)

    async def corte(ctx, logger):
        await una_corrida(ctx, logger, caso=a.modo, etiqueta=a.label, matar={"l3": "worker", "l4": "mo2"}[a.modo])

    async def cierre(ctx, logger):
        await una_corrida(ctx, logger, caso="cierre", etiqueta=a.label)

    cuerpo = {"serie": serie, "l2": l2, "l3": corte, "l4": corte, "cierre": cierre}[a.modo]
    return asyncio.run(con_contexto(f"{a.modo}-{a.label}", cuerpo))


if __name__ == "__main__":
    sys.exit(main())
