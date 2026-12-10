#!/usr/bin/env python3
"""Driver del rig del levantamiento del HOLD de Synthesis (2026-12-08).

Host = fuente del worktree en el commit C1 (verificado al arrancar). Worker = el ejecutable candidato construido
desde C1 (``exe/SkyClawApp_hold_<sha8>.exe``), lanzado por MO2 a través del bridge instalado desde ese mismo exe.
Composición productiva: ``start_full`` (AppContext) + ``SupervisorAgent`` + ``GestorDeTrabajosDeSynthesis``; la
corrida entra por ``iniciar_run_synthesis`` (la tool) y la cancelación es ``GestorDeTrabajosDeSynthesis.cerrar()``.

Fe de erratas de 07/12 y 08/12 resueltas acá:
- el log del producto va a un handler en el ROOT logger (un WinError 32 queda visible);
- los disparos de corte son por APARICIÓN del proceso, no por reloj;
- un error de la API del Job es muestra inválida (lo maneja ``hold_observador.py``), nunca «Job vacío»;
- el driver NO libera cuarentenas ni fuerza locks: con cuarentena o lease viva aborta antes de lanzar;
- cada corrida lleva un nonce; los controles se identifican por pid + create_time;
- LOCKS_DB/JOURNAL_DB salen del HOME efectivo; el journal se vuelca a texto.

Desvío declarado: ``HITLGuard.request_approval`` se reemplaza por una aprobación automática registrada (el operador
de la prueba es este driver). E3 inyecta un plazo de corrida corto parcheando el valor por defecto de
``SynthesisPipelineService(run_timeout_seconds=...)`` ANTES de componer (sin tocar el código medido).
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import gc
import hashlib
import json
import logging
import os
import pathlib
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import traceback

RIG = pathlib.Path(r"G:\SkyClaw_R0_Rig_G\synthesis_20261205")
HOME = RIG / "home"
MO2 = RIG / "mo2"
GAME = RIG / "game"
OUTPUT = MO2 / "mods" / "Sky-Claw Synthesis Output"
PERFIL = "SynthesisRig"
PACKAGE = pathlib.Path(__file__).resolve().parent.parent
CASES = PACKAGE / "cases"
LOGS = PACKAGE / "logs"
EXTRACTS = PACKAGE / "extracts"
OBSERVADOR = pathlib.Path(__file__).resolve().parent / "hold_observador.py"
LOCK_RESOURCE = "Synthesis.esp"
RELEVANTES = (
    "dotnet", "msbuild", "vbcscompiler", "csc", "synthesis", "skyclaw", "patcher", "conhost", "git",
)
NOMBRES_PATCHER = ("tofupatcher", "waterdoesdamage", "minimalpatcher")
DISPAROS = {
    "cli": lambda nombre, cmd: "synthesis.bethesda.cli" in nombre,
    "shim": lambda nombre, cmd: "skyclawsynthesisshim" in nombre or "skyclawsynthesisshim" in cmd,
    "patcher": lambda nombre, cmd: "skyclawsynthesisshim" not in nombre
    and any(n in nombre or n in cmd for n in NOMBRES_PATCHER),
    "build": lambda nombre, cmd: nombre == "dotnet.exe" and " build " in f" {cmd} " and "--no-restore" in cmd,
}
_REAL_PROFILE = os.environ.get("USERPROFILE", "")
_REAL_USER = os.environ.get("USERNAME", "")
_HOST = socket.gethostname()


def redact(texto: object) -> str:
    s = str(texto)
    if _REAL_PROFILE:
        s = s.replace(_REAL_PROFILE, r"C:\Users\<usuario>")
    s = re.sub(r"C:\\Users\\[^\\\s\"']+", r"C:\\Users\\<usuario>", s, flags=re.I)
    s = re.sub(r"C:/Users/[^/\s\"']+", "C:/Users/<usuario>", s, flags=re.I)
    if _REAL_USER:
        s = s.replace(_REAL_USER, "<usuario>")
    if _HOST:
        s = s.replace(_HOST, "<equipo>")
    return re.sub(r"DESKTOP-[A-Za-z0-9]+", "<equipo>", s)


def redact_obj(obj: object) -> object:
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, (list, tuple)):
        return [redact_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {redact(k): redact_obj(v) for k, v in obj.items()}
    return obj


def escribir_json(path: pathlib.Path, datos: object) -> None:
    path.write_text(json.dumps(redact_obj(datos), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


class RedactFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup_log(destino: pathlib.Path, producto: pathlib.Path) -> logging.Logger:
    logger = logging.getLogger("hold")
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    logger.propagate = False
    h = logging.FileHandler(destino, encoding="utf-8")
    h.setFormatter(RedactFormatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    logger.addHandler(h)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    ph = logging.FileHandler(producto, encoding="utf-8")
    ph.setFormatter(RedactFormatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))

    class _Filtro(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            return record.name.startswith(("sky_claw", "SkyClaw")) or record.levelno >= logging.WARNING

    ph.addFilter(_Filtro())
    root.addHandler(ph)
    return logger


def _sha(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def hash_tree(root: pathlib.Path) -> dict[str, str]:
    if not root.is_dir():
        return {}
    return {p.relative_to(root).as_posix(): _sha(p) for p in sorted(root.rglob("*")) if p.is_file()}


def stats(root: pathlib.Path) -> dict:
    if not root.exists():
        return {"existe": False, "archivos": 0, "bytes": 0}
    files = [p for p in root.rglob("*") if p.is_file()]
    return {"existe": True, "archivos": len(files), "bytes": sum(p.stat().st_size for p in files)}


def ahora() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="milliseconds")


def rollbacks() -> list[str]:
    base = MO2 / "mods"
    return sorted(p.name for p in base.iterdir() if p.name.startswith(OUTPUT.name + ".rollback-")) if base.is_dir() else []


def journal_rows(limit: int = 12) -> list[dict]:
    db = HOME / ".sky_claw" / "state" / "locks" / "journal.db"
    if not db.exists():
        return []
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "select transaction_id,status,description,created_at,committed_at,rolled_back_at,owner_pid "
            "from transactions order by transaction_id desc limit ?", (limit,)
        ).fetchall()[::-1]
        out = []
        for f in rows:
            entries = con.execute(
                "select id,status,operation_type,target_path,rolled_back from journal_entries "
                "where transaction_id=? order by id", (f[0],)
            ).fetchall()
            out.append({"tx": f[0], "status": f[1], "description": f[2], "created_at": f[3],
                        "committed_at": f[4], "rolled_back_at": f[5], "owner_pid": f[6],
                        "entries": [list(e) for e in entries]})
        return out
    except Exception as exc:  # noqa: BLE001
        return [{"error": f"{type(exc).__name__}: {exc}"}]
    finally:
        con.close()


def lease_synthesis() -> dict | None:
    db = HOME / ".sky_claw" / "state" / "locks" / "locks.db"
    if not db.exists():
        return None
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        row = con.execute(
            "select resource_id,agent_id,acquired_at,expires_at from resource_locks where resource_id=?",
            (LOCK_RESOURCE,),
        ).fetchone()
    finally:
        con.close()
    if row is None:
        return None
    return {"resource_id": row[0], "agent_id": row[1], "acquired_at": row[2], "expires_at": row[3],
            "vigente": time.time() < row[3], "restante_s": max(0.0, row[3] - time.time())}


def procesos_relevantes(desde: float) -> list[dict]:
    import psutil

    out = []
    for p in psutil.process_iter(["pid", "ppid", "name", "create_time", "cmdline"]):
        try:
            i = p.info
            if (i.get("create_time") or 0) < desde:
                continue
            nombre = (i.get("name") or "").lower()
            cmd = " ".join(i.get("cmdline") or []).lower()
            if any(r in nombre for r in RELEVANTES) or "--vfs-worker" in cmd:
                out.append({"pid": p.pid, "ppid": i.get("ppid"), "nombre": i.get("name"),
                            "ct": i.get("create_time"), "cmdline": " ".join(i.get("cmdline") or [])})
        except Exception:  # noqa: BLE001
            continue
    return sorted(out, key=lambda x: x["pid"])


def descendientes_del_host() -> list[dict]:
    import psutil

    out = []
    for c in psutil.Process().children(recursive=True):
        try:
            out.append({"pid": c.pid, "ppid": c.ppid(), "nombre": c.name(), "ct": c.create_time()})
        except Exception:  # noqa: BLE001
            continue
    return out


def canario(n: int = 10) -> dict:
    """Procesos testigo de vida corta: el análisis exige verlos TODOS en la traza (si no, la corrida es INCONCLUSA)."""
    t0 = time.time()
    pids = []
    for _ in range(n):
        p = subprocess.Popen(["cmd.exe", "/c", "exit", "0"], creationflags=0x08000000)
        pids.append(p.pid)
        p.wait()
    return {"pids": pids, "desde": t0, "hasta": time.time()}


def exigir_c1(wt: pathlib.Path, c1: str) -> dict:
    head = subprocess.run(["git", "-C", str(wt), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    sucio = subprocess.run(
        ["git", "-C", str(wt), "status", "--porcelain", "--", "sky_claw", "sky_claw.spec"],
        capture_output=True, text=True,
    ).stdout.strip()
    if head != c1 or sucio:
        raise SystemExit(f"el worktree no está limpio en C1: head={head} sucio={sucio!r}")
    return {"head": head, "sky_claw_limpio": True}


def exigir_exe(exe: pathlib.Path, sha: str) -> dict:
    real = _sha(exe)
    if real != sha:
        raise SystemExit(f"el exe candidato cambió: {real} != {sha}")
    return {"exe": str(exe), "sha256": real}


def exigir_bridge_al_candidato(exe: pathlib.Path) -> dict:
    cfg = json.loads((MO2 / "plugins" / "skyclaw_bridge" / "bridge_config.json").read_text(encoding="utf-8"))
    if pathlib.Path(cfg["worker_executable"]).resolve() != exe.resolve():
        raise SystemExit(f"el bridge apunta a otro worker: {cfg['worker_executable']}")
    return cfg


HITL_PARCHEADO = False


async def build_context(logger: logging.Logger, *, bridge: bool):
    global HITL_PARCHEADO
    from sky_claw.__main__ import _parse_args
    from sky_claw.app.core.cutover_admission import evaluar_admision
    from sky_claw.app.gui._bootloader import SupervisorAgent
    from sky_claw.app.security.hitl import Decision, HITLGuard
    from sky_claw.app_context import start_full
    from sky_claw.local.auto_detect import run_off_loop

    if not HITL_PARCHEADO:
        async def _aprobar(self, request_id=None, reason="", url=None, detail="", category="scope", timeout=None):
            HITLGuard._hold_eventos.append({"category": category, "reason": reason, "ts": time.time()})
            return Decision.APPROVED

        HITLGuard._hold_eventos = []
        HITLGuard.request_approval = _aprobar
        HITL_PARCHEADO = True

    ns = _parse_args(["--mode", "gui", "--mo2-root", str(MO2), "--skyrim-path", str(GAME), "--profile", PERFIL])
    ctx = await start_full(ns)
    if ctx.synthesis_jobs is None:
        raise RuntimeError("AppContext no expuso synthesis_jobs")
    if bridge:
        if ctx.vfs_broker is None:
            raise RuntimeError("vfs_broker ausente")
        await ctx.vfs_broker.start()
        reason = getattr(ctx.vfs_broker, "quarantine_reason", None)
        if reason:
            raise RuntimeError(f"CUARENTENA: broker VFS en cuarentena (el driver no la libera): {reason}")
        marcador = PACKAGE / "ABRIR_MO2_AHORA"
        marcador.write_text(ahora() + "\n", encoding="utf-8")
        print("ABRIR_MO2_AHORA", flush=True)
        logger.info("esperando bridge (ABRIR_MO2_AHORA)")
        await ctx.vfs_broker.wait_until_ready(timeout=900)
        marcador.unlink(missing_ok=True)
        print("BRIDGE_CONECTADO", flush=True)
        logger.info("bridge conectado")
    admision = await run_off_loop(evaluar_admision)
    admision.exigir()
    supervisor = SupervisorAgent(
        admision_del_cutover=admision, profile_name=ctx.mo2_profile, hitl_guard=ctx.hitl,
        lifecycle=ctx.lifecycle.manager, path_validator=ctx.sandbox_validator,
        mo2_install_dir=ctx.mo2_install_dir, gateway=ctx.network.gateway,
        stage9_coordination=ctx.stage9_coordination, dyndolod_workspace=ctx.dyndolod_workspace,
        dyndolod_spawn_strategy=ctx.dyndolod_spawn_strategy, synthesis_cableado=ctx.synthesis_cableado,
        grass_vfs_broker=ctx.vfs_broker, loot_runner=ctx.vfs_loot_runner, require_vfs=True,
        patch_advisor_llm=ctx.make_patch_advisor_llm(),
    )
    task = asyncio.create_task(supervisor.start())
    await asyncio.wait_for(supervisor.esperar_listo(), timeout=120)
    ctx.publicar_entrada_de_synthesis(supervisor)
    return ctx, supervisor, task


async def cerrar_contexto(ctx, task, datos: dict) -> None:
    if task is not None:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
    if ctx is not None:
        try:
            await asyncio.wait_for(ctx.stop(), timeout=60)
        except Exception as exc:  # noqa: BLE001
            datos["ctx_stop"] = f"{type(exc).__name__}: {exc}"


async def estado_trabajo(gestor) -> dict:
    from sky_claw.app.agent.tools.synthesis_tools import synthesis_status

    trabajo = gestor.actual
    if trabajo is None:
        return {"trabajo": None}
    return {"estado": getattr(trabajo, "estado", None), "status": json.loads(await synthesis_status(gestor))}


def lanzar_observador(salida: pathlib.Path, desde: float, *, matar: str | None = None,
                      host: tuple[int, float] | None = None) -> subprocess.Popen:
    args = [sys.executable, str(OBSERVADOR), "--salida", str(salida), "--desde", f"{desde:.3f}"]
    if matar:
        args += ["--matar", matar, "--al-ver", "patcher"]
    if host:
        args += ["--host-pid", str(host[0]), "--host-ct", f"{host[1]:.6f}"]
    # Proceso aparte, fuera del grupo del host: sobrevive a la muerte dura del host (E6).
    return subprocess.Popen(args, creationflags=0x00000008 | 0x00000200, close_fds=True)


def _en_arbol_esperado(p, tipo: str) -> bool:
    """cli/shim/patcher solo cuentan dentro del árbol del worker (Fase 2); build, dentro del árbol del host."""
    try:
        padres = p.parents()
    except Exception:  # noqa: BLE001
        return False
    if tipo == "build":
        return any(a.pid == os.getpid() for a in padres)
    for a in padres:
        try:
            if "--vfs-worker" in a.cmdline():
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


async def esperar_disparo(tipo: str, desde: float, limite_s: float = 900.0) -> dict:
    import psutil

    t0 = time.time()
    while time.time() - t0 < limite_s:
        for p in psutil.process_iter(["pid", "ppid", "name", "create_time", "cmdline"]):
            try:
                i = p.info
                if (i.get("create_time") or 0) < desde:
                    continue
                nombre = (i.get("name") or "").lower()
                cmd = " ".join(i.get("cmdline") or []).lower()
                if DISPAROS[tipo](nombre, cmd) and _en_arbol_esperado(p, tipo):
                    return {"tipo": tipo, "pid": p.pid, "ct": i.get("create_time"), "nombre": i.get("name"),
                            "cmdline": " ".join(i.get("cmdline") or []), "visto_ts": time.time()}
            except Exception:  # noqa: BLE001
                continue
        await asyncio.sleep(0.03)
    raise RuntimeError(f"no apareció el proceso de disparo {tipo!r} en {limite_s:.0f}s")


async def sobrevivientes_desde(t_ref: float, desde: float) -> list[dict]:
    snaps = []
    for etiqueta, espera in (("+0s", 0), ("+2s", 2), ("+10s", 10), ("+30s", 30)):
        while time.time() < t_ref + espera:
            await asyncio.sleep(0.05)
        snaps.append({"etiqueta": etiqueta, "ts": time.time(), "host_desc": descendientes_del_host(),
                      "relevantes": procesos_relevantes(desde)})
    return snaps


async def una_corrida(ctx, logger, *, caso: str, etiqueta: str, corte: str | None = None,
                      observar: bool = True, matar: str | None = None) -> dict:
    """Una corrida completa con su evidencia. ``corte``: None (natural) o tipo de disparo para ``cerrar()``."""
    from sky_claw.app.agent.tools.synthesis_tools import iniciar_run_synthesis

    import psutil

    nonce = secrets.token_hex(6)
    run_id = f"{caso}-{etiqueta}"
    datos: dict = {"caso": caso, "etiqueta": etiqueta, "run_id": run_id, "nonce": nonce, "inicio": ahora(),
                   "host_pid": os.getpid(), "host_ct": psutil.Process().create_time(), "corte_tipo": corte,
                   "pre_output": hash_tree(OUTPUT), "pre_rollbacks": rollbacks(),
                   "cache_antes": stats(HOME / ".sky_claw" / "state" / "synthesis_cache" / "builds"),
                   "lease_antes": lease_synthesis()}
    datos["canario"] = canario()
    desde = time.time()
    datos["desde"] = desde
    obs = None
    if observar:
        obs_path = CASES / f"{run_id}-observador.json"
        datos["observador_json"] = obs_path.name
        host = (os.getpid(), datos["host_ct"]) if matar == "host" else None
        obs = lanzar_observador(obs_path, desde, matar=matar, host=host)
        datos["observador_pid"] = obs.pid
        if matar == "host":
            # El host va a morir: lo que el análisis necesita (desde, canario, host, observador) queda escrito ANTES.
            escribir_json(CASES / f"{run_id}.json", {**datos, "nota": "estado previo a la muerte del host (E6)"})
    logger.info("CORRIDA %s nonce=%s", run_id, nonce)
    res = json.loads(await iniciar_run_synthesis(ctx.synthesis_jobs, patcher_ids=None, create_snapshot=True))
    datos["inicio_job"] = res
    trabajo = ctx.synthesis_jobs.actual
    if trabajo is None or trabajo.tarea is None:
        raise RuntimeError(f"el gestor no creó el trabajo: {res}")
    if corte is None:
        try:
            await asyncio.wait_for(asyncio.shield(trabajo.tarea), timeout=1800)
        except asyncio.CancelledError:
            datos["cancelado"] = True
        except Exception as exc:  # noqa: BLE001
            datos["excepcion_tarea"] = f"{type(exc).__name__}: {exc}"
        datos["fin_tarea_ts"] = time.time()
    else:
        datos["disparo"] = await esperar_disparo(corte, desde)
        if corte == "build":
            await asyncio.sleep(1.0)
        t_c = time.time()
        await ctx.synthesis_jobs.cerrar()
        datos["corte"] = {"via": "GestorDeTrabajosDeSynthesis.cerrar()", "t_c": t_c,
                          "duracion_s": round(time.time() - t_c, 3)}
        datos["sobrevivientes_driver"] = await sobrevivientes_desde(time.time(), desde)
    datos["estado_job"] = await estado_trabajo(ctx.synthesis_jobs)
    datos["post_output"] = hash_tree(OUTPUT)
    datos["post_rollbacks"] = rollbacks()
    datos["overwrite"] = stats(MO2 / "overwrite")
    datos["cache_despues"] = stats(HOME / ".sky_claw" / "state" / "synthesis_cache" / "builds")
    datos["lease_despues"] = lease_synthesis()
    datos["journal"] = journal_rows()
    if obs is not None:
        try:
            datos["observador_rc"] = await asyncio.to_thread(obs.wait, 300)
        except subprocess.TimeoutExpired:
            datos["observador_rc"] = "timeout"
    datos["hitl_auto"] = list(getattr(__import__("sky_claw.app.security.hitl", fromlist=["HITLGuard"]).HITLGuard,
                                      "_hold_eventos", []))
    datos["fin"] = ahora()
    escribir_json(CASES / f"{run_id}.json", datos)
    logger.info("EVIDENCIA %s estado=%s", run_id, (datos["estado_job"] or {}).get("estado"))
    return datos


async def caso_con_contexto(args, logger, cuerpo) -> int:
    ctx = task = None
    datos: dict = {"caso": args.caso, "etiqueta": args.label, "inicio": ahora()}
    rc = 0
    try:
        lease = lease_synthesis()
        if lease and lease["vigente"]:
            raise RuntimeError(f"LEASE_VIVA: {lease}")
        ctx, _sup, task = await build_context(logger, bridge=True)
        await cuerpo(ctx, datos)
    except Exception as exc:  # noqa: BLE001
        datos["error"] = f"{type(exc).__name__}: {exc}"
        datos["traceback"] = traceback.format_exc()
        logger.error("ERROR %s", datos["error"])
        rc = 1
    finally:
        await cerrar_contexto(ctx, task, datos)
        datos["fin"] = ahora()
        escribir_json(CASES / f"proceso-{args.caso}-{args.label}.json", datos)
    return rc


async def run_serie(args, logger) -> int:
    async def cuerpo(ctx, datos):
        datos["corridas"] = []
        for i in range(1, args.n + 1):
            r = await una_corrida(ctx, logger, caso="e1", etiqueta=f"{args.label}{i:02d}")
            datos["corridas"].append({"run_id": r["run_id"], "estado": (r["estado_job"] or {}).get("estado")})
    return await caso_con_contexto(args, logger, cuerpo)


async def run_corte(args, logger) -> int:
    async def cuerpo(ctx, datos):
        r = await una_corrida(ctx, logger, caso=args.caso, etiqueta=args.label, corte=args.corte,
                              observar=args.corte != "build")
        datos["corrida"] = r["run_id"]
    return await caso_con_contexto(args, logger, cuerpo)


async def run_nominal(args, logger) -> int:
    async def cuerpo(ctx, datos):
        r = await una_corrida(ctx, logger, caso=args.caso, etiqueta=args.label)
        datos["corrida"] = r["run_id"]
        datos["estado"] = (r["estado_job"] or {}).get("estado")
    return await caso_con_contexto(args, logger, cuerpo)


async def run_e3(args, logger) -> int:
    from sky_claw.local.tools import synthesis_service as ss

    kw = ss.SynthesisPipelineService.__init__.__kwdefaults__
    previo = kw["run_timeout_seconds"]
    kw["run_timeout_seconds"] = args.timeout

    async def cuerpo(ctx, datos):
        servicios = [o for o in gc.get_objects() if isinstance(o, ss.SynthesisPipelineService)]
        datos["timeout_inyectado"] = {"previo": previo, "nuevo": args.timeout,
                                      "servicios_vivos": [s._run_timeout_seconds for s in servicios]}
        r = await una_corrida(ctx, logger, caso="e3", etiqueta=args.label)
        datos["corrida"] = r["run_id"]
    return await caso_con_contexto(args, logger, cuerpo)


async def run_e4(args, logger) -> int:
    cache = HOME / ".sky_claw" / "state" / "synthesis_cache" / "builds"
    previo = stats(cache)
    if cache.exists():
        for p in list(cache.iterdir()):
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink()

    async def cuerpo(ctx, datos):
        datos["cache_borrada"] = {"antes": previo, "despues": stats(cache)}
        r = await una_corrida(ctx, logger, caso="e4", etiqueta=args.label, corte="build", observar=False)
        datos["corrida"] = r["run_id"]
    return await caso_con_contexto(args, logger, cuerpo)


async def run_muerte(args, logger) -> int:
    """E5 (worker) y E6 (host): el corte lo ejecuta el observador al ver el primer patcher."""
    async def cuerpo(ctx, datos):
        matar = "worker" if args.caso == "e5" else "host"
        r = await una_corrida(ctx, logger, caso=args.caso, etiqueta=args.label, matar=matar)
        datos["corrida"] = r["run_id"]
    return await caso_con_contexto(args, logger, cuerpo)


def run_e0(args, logger) -> int:
    """Instala el bridge DESDE el exe candidato (MO2 cerrado) y verifica digest y worker."""
    import psutil

    from sky_claw.local.mo2.bridge_bundle import RUTA_DEL_BUNDLE
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.protocol import bundle_digest

    datos: dict = {"caso": "e0", "inicio": ahora()}
    mo2_vivo = [p.pid for p in psutil.process_iter(["name"]) if (p.info.get("name") or "").lower() == "modorganizer.exe"]
    if mo2_vivo:
        raise SystemExit(f"MO2 está abierto ({mo2_vivo}); E0 instala con MO2 cerrado")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    r = subprocess.run([str(args.exe), "--mode", "install-vfs-bridge", "--mo2-root", str(MO2)],
                       capture_output=True, text=True, env=env, timeout=300)
    datos["install"] = {"rc": r.returncode, "stdout": r.stdout[-4000:], "stderr": r.stderr[-4000:]}
    cfg = json.loads((MO2 / "plugins" / "skyclaw_bridge" / "bridge_config.json").read_text(encoding="utf-8"))
    esperado = bundle_digest(RUTA_DEL_BUNDLE)
    instalado = bundle_digest(MO2 / "plugins" / "skyclaw_bridge")
    datos["bridge_config"] = cfg
    datos["digest_fuente_c1"] = esperado
    datos["digest_instalado_recalculado"] = instalado
    datos["pass"] = bool(
        r.returncode == 0 and cfg.get("bundle_digest") == esperado == instalado
        and pathlib.Path(cfg["worker_executable"]).resolve() == pathlib.Path(args.exe).resolve()
    )
    datos["fin"] = ahora()
    escribir_json(CASES / "e0.json", datos)
    logger.info("E0 pass=%s", datos["pass"])
    return 0 if datos["pass"] else 1


async def run_cierre(args, logger) -> int:
    async def cuerpo(ctx, datos):
        r = await una_corrida(ctx, logger, caso="cierre", etiqueta=args.label)
        datos["corrida"] = r["run_id"]
        esp = OUTPUT / "Synthesis.esp"
        datos["synthesis_esp_sha256"] = _sha(esp) if esp.is_file() else None
    return await caso_con_contexto(args, logger, cuerpo)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("caso", choices=["e0", "serie", "e2", "e3", "e4", "nominal", "e5", "e6", "cierre"])
    ap.add_argument("--worktree", required=True)
    ap.add_argument("--c1", required=True)
    ap.add_argument("--exe", required=True)
    ap.add_argument("--exe-sha256", required=True)
    ap.add_argument("--label", default="1")
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--corte", choices=sorted(DISPAROS), default=None)
    ap.add_argument("--timeout", type=int, default=5)
    args = ap.parse_args()
    wt = pathlib.Path(args.worktree).resolve()
    args.exe = pathlib.Path(args.exe).resolve()
    os.environ["SKYCLAW_ISOLATED"] = "1"
    for var in ("HOME", "USERPROFILE"):
        os.environ[var] = str(HOME)
    os.environ["LOCALAPPDATA"] = str(HOME / "AppData" / "Local")
    os.environ["APPDATA"] = str(HOME / "AppData" / "Roaming")
    os.environ["TEMP"] = str(MO2 / "tmp")
    os.environ["TMP"] = os.environ["TEMP"]
    (MO2 / "tmp").mkdir(parents=True, exist_ok=True)
    os.chdir(MO2)
    os.environ["PYTHONPATH"] = str(wt)
    for var in ("PYTHONUTF8", "PYTHONIOENCODING", "DOTNET_ROOT", "DOTNET_ROOT_X64"):
        os.environ.pop(var, None)
    os.environ["SKYRIM_PATH"] = str(GAME)
    os.environ["MO2_PATH"] = str(MO2)
    sys.path.insert(0, str(wt))
    CASES.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    EXTRACTS.mkdir(parents=True, exist_ok=True)
    nombre = f"{args.caso}-{args.label}"
    logger = setup_log(LOGS / f"{nombre}.log", LOGS / f"{nombre}-producto.log")
    verif = {"c1": exigir_c1(wt, args.c1), "exe": exigir_exe(args.exe, args.exe_sha256)}
    import sky_claw

    if not str(pathlib.Path(sky_claw.__file__).resolve()).lower().startswith(str(wt).lower()):
        raise SystemExit(f"sky_claw desde {sky_claw.__file__}, no desde {wt}")
    verif["sky_claw_file"] = str(pathlib.Path(sky_claw.__file__).resolve())
    from sky_claw.config import Config

    cfg = Config()
    if getattr(cfg, "synthesis_exe", ""):
        os.environ["SYNTHESIS_EXE"] = str(cfg.synthesis_exe)
    if args.caso != "e0":
        verif["bridge"] = exigir_bridge_al_candidato(args.exe)
    escribir_json(LOGS / f"{nombre}-verificacion.json", verif)
    logger.info("INICIO caso=%s label=%s c1=%s exe=%s", args.caso, args.label, args.c1, args.exe_sha256)
    try:
        if args.caso == "e0":
            return run_e0(args, logger)
        if args.caso == "serie":
            return asyncio.run(run_serie(args, logger))
        if args.caso == "e2":
            if args.corte not in {"cli", "shim", "patcher"}:
                raise SystemExit("e2 exige --corte cli|shim|patcher")
            return asyncio.run(run_corte(args, logger))
        if args.caso == "e3":
            return asyncio.run(run_e3(args, logger))
        if args.caso == "e4":
            return asyncio.run(run_e4(args, logger))
        if args.caso == "nominal":
            return asyncio.run(run_nominal(args, logger))
        if args.caso in {"e5", "e6"}:
            return asyncio.run(run_muerte(args, logger))
        if args.caso == "cierre":
            return asyncio.run(run_cierre(args, logger))
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001
        logger.exception("fallo no controlado")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
