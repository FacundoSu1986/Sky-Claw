"""Etapa experimental para la copia física con MO2 original.

MO2 sólo comprueba el perfil y exporta su propia resolución de archivos.
No recibe el Job de WB. Tras su cierre, el auxiliar opera en una copia nueva
bajo un Job independiente. Una ejecución incompleta conserva la reserva B4.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sky_claw.local.mo2 import wb315_autoperfil as auto
from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wb315_copia as copia
from sky_claw.local.mo2 import wb315_job as motor
from sky_claw.local.mo2 import wb315_perfil as perfiles
from sky_claw.local.mo2 import wb315_portable as port
from sky_claw.local.mo2 import wb315_transaction as tx
from sky_claw.local.mo2 import wb315_vista as vista
from sky_claw.local.mo2.bridge_bundle import RUTA_DEL_BUNDLE
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import portable, vista_stock
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.protocol import bundle_digest
from sky_claw.local.mo2.vfs_attestation import build_attestation_challenge
from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker, vfs_instance_id
from sky_claw.local.mo2.vfs_contracts import VFS_PROTOCOL_VERSION, VfsJob
from sky_claw.local.mo2.wrye_bash_contract import _path, same_json, wrye_mutation_targets
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME as PATCH_NAME
from sky_claw.sin_consola import creationflags_sin_consola

_AUXILIAR = "625df284344775003037bf033bf2766f9330f3b10e26dce464469c181e1fe4aa"
_BINARIOS = "fe37028f4cde86d1fb7d2b97d06b1fdbb8f5bf881126d27dd33a4c2261928d65"
_JUEGO = "9abf0b41361b0ba8f313c3e5d74caacfae94e8ba940abb32cb88bb75103bf581"
_MODS = "1ac9e2b09c9890e287f80d89a009e67eb47da6a0a1aa0ce3ff1707d4f53adaf7"
_INI = "db91d665c331e6c8e771ceb0ca58fafd3c4ebbf3523d60b1bc0801e1cb6f4f6e"
_CONFLICTO = "Immersive Leveled Lists.esp"
_GANADORES = {
    "original": "969dfa2f234ae7560cca263282ccbfb2c0d160cf33ae4185bca322212f616b3f",
    "prioridad": "04aad66499461063766d00d21a9ed4306a464eb7bfabfccc170f5c6648852d21",
}
_PERFIL = "WB315RC"
_EDICION_PERFILES = "wb315-perfiles-v1"
_AUXILIAR_PREPARADO = "d17c24e5a74b2aa729fbe0f72cd1696fbfadbe9450dcc0bf556204de356a0b2c"
_AUXILIAR_G58 = "d412ef9ac2cb39c73ed9cbdecd76facaedbf20c6ea26bf391566c0932603528e"
_AUXILIAR_CALCULO = "2610fb5c641e3fb29e846a4ad3f70752e029f405c813f9ddee38d14a2f744e2d"
_AUXILIAR_PERFILES = "9e12716974c30eac5c7cd2a2b29144f5fa0faaa18a4732a2b58f9deec8b1dcb9"
Control = Callable[[], Awaitable[None]]


def es_copia(raiz: Path) -> bool:
    return raiz.parent == vista_stock.PADRE or vista_stock.es_de_perfiles(raiz)


def _sello(raiz: Path, ident: str) -> str:
    vista_stock.exigir_raiz(raiz)
    portable.exigir_uuid(ident)
    port._controlador(raiz, getattr(sys, "frozen", False), Path(sys.executable))
    mo = raiz / "instances" / ident / "mo2"
    vista_stock.validar(raiz, mo, raiz / "runs" / ident / "game")
    binarios = {k: v for k, v in lab.hashes(mo).items() if k.lower().endswith((".exe", ".pyd", ".dll"))}
    if lab._pin_canonico(binarios) != _BINARIOS:
        raise ValueError("inventario de MO2 ajeno a la edición original")
    if vista_stock.es_de_calculo(raiz):
        if raiz.parent == vista_stock.PADRE_CALCULO:
            auxiliar = _AUXILIAR_CALCULO
        elif raiz.parent in vista_stock.DESTINOS_PREPARADOS:
            auxiliar = _AUXILIAR_PREPARADO
        else:
            auxiliar = _AUXILIAR_G58
        return port._paquete(raiz, ident, auto.EDICION, auxiliar)
    if vista_stock.es_de_perfiles(raiz):
        return port._paquete(raiz, ident, _EDICION_PERFILES, _AUXILIAR_PERFILES)
    return port._paquete(raiz, ident, "wb315-g54-v1", _AUXILIAR)


def admitir(raiz: Path, ident: str, perfil: str, caso: str) -> port.Sesion:
    flexible = vista_stock.es_de_perfiles(raiz)
    if caso != "build" or (not flexible and perfil != _PERFIL):
        raise ValueError("operación no admitida en MO2 original")
    sello = _sello(raiz, ident)
    if flexible:
        perfiles.carpeta(raiz / "instances" / ident / "mo2", perfil)
    return port.Sesion(raiz, ident, vista_stock.SalidaStock(raiz, ident, str(uuid.uuid4()), perfil), sello)


def _salida(raiz: Path, ident: str) -> vista_stock.SalidaStock:
    sesion = port.actual()
    if sesion is None or not isinstance(sesion.salida, vista_stock.SalidaStock):
        raise ValueError("falta la sesión de MO2 original")
    sesion.exigir_lanzamiento(raiz, ident)
    return sesion.salida


def _revalidar(raiz: Path, ident: str) -> None:
    _salida(raiz, ident)
    sesion = port.actual()
    if sesion is None or sesion.sello != _sello(raiz, ident):
        raise ValueError("la instalación de MO2 original cambió durante la ejecución")


@dataclass(frozen=True)
class Receta:
    lista: copia.Seleccion
    fuentes: dict[str, vista.Entrada]
    prioridad: str
    atestacion: dict[str, str]
    hermanos: str | None = None

    @property
    def perfil(self) -> str:
        return self.lista.perfil if isinstance(self.lista, perfiles.ListaPerfil) else _PERFIL

    @property
    def huella(self) -> str:
        return self.atestacion["profile_fingerprint"]

    def consulta(self) -> list[str]:
        return [e.ruta for _, e in sorted(self.fuentes.items())]


@dataclass(frozen=True)
class SeleccionAprobable:
    raiz: Path
    ident: str
    sello: str
    plan: Receta
    perfil_sha256: str
    ini_sha256: str


def seleccionar(raiz: Path, ident: str, perfil: str) -> SeleccionAprobable:
    """No abre transacción ni lanza MO2. Los datos se vuelven a comparar bajo la reserva de orden."""
    _salida(raiz, ident)
    sesion = port.actual()
    if not vista_stock.es_de_perfiles(raiz) or sesion is None or not sesion.sello:
        raise ValueError("falta la edición de perfiles")
    if any(
        os.path.lexists(p)
        for p in (raiz / "runs" / ident / "snapshot", raiz / "reports" / ident, raiz / "last-result.json")
    ):
        raise ValueError("la copia ya contiene una ejecución de WB315")
    mo = raiz / "instances" / ident / "mo2"
    plan = receta(raiz, ident, perfil)
    return SeleccionAprobable(
        raiz,
        ident,
        sesion.sello,
        plan,
        lab._pin_canonico(tx.inventory(perfiles.carpeta(mo, perfil))),
        lab.digest(mo / "ModOrganizer.ini"),
    )


def receta(raiz: Path, ident: str, perfil: str, *, entregado: str | None = None) -> Receta:
    if _salida(raiz, ident).perfil != perfil:
        raise ValueError("perfil distinto del ticket de esta sesión")
    run, mo = raiz / "runs" / ident, raiz / "instances" / ident / "mo2"
    flexible = vista_stock.es_de_perfiles(raiz)
    lab.exigir_ini_preparado(mo, run, perfil, desde_perfil=flexible)
    if (
        lab._pin_canonico(lab.hashes(run / "game")) != _JUEGO
        or lab.digest(_path(run / "personal/My Games/Skyrim Special Edition/Skyrim.ini")) != _INI
    ):
        raise ValueError("el juego o el idioma no coinciden con la copia admitida")
    mods = lab._pin_canonico(tx.inventory(mo / "mods"))
    lista: copia.Seleccion
    hermanos = None
    if flexible:
        directorio = perfiles.carpeta(mo, perfil)
        orden = perfiles.leer_orden(directorio)
        habilitados = vista.habilitados(mo, perfil)
        fuentes = vista.resolver(
            mo,
            run / "game/Data",
            perfil=perfil,
            solo_wb315=vista_stock.es_de_calculo(raiz),
            inis_juego=(run / copia._INI,),
        )
        if vista_stock.es_de_calculo(raiz):
            lista = auto.admitir_autoperfil(raiz, ident, perfil, orden, habilitados, mods, fuentes)
        else:
            lista = perfiles.admitir_lista(
                lab.read(raiz / "candidate/fixtures/wb315-primary.json"), ident, perfil, orden, habilitados, mods
            )
        copia.referencia(raiz, lista)
        bsa = fuentes.get(str(copia.RECURSOS["archive"]).lower())
        if bsa is None or bsa.sha256 != copia.RECURSOS["sha256"]:
            raise ValueError("falta el BSA admitido para las tablas de idioma")
        if {n.lower() for n in lista.orden} != {n for n in fuentes if n.endswith((".esp", ".esm", ".esl"))}:
            raise ValueError("la vista y el perfil difieren en los plugins presentes")
        prioridad = lab._pin_canonico({"mods": list(habilitados)})
        hermanos = sello_hermanos(mo, perfil)
    else:
        anterior = lab._lista_sellada(raiz, lab._seleccion(raiz))
        if perfil != _PERFIL or anterior is None or anterior.recurso != "representativa" or mods != _MODS:
            raise ValueError("perfil o selección distintos de la lista de G54")
        lista = anterior
        lab._referencia_sellada(raiz, lista)
        lab._exigir_copia_local(run, lista)
        prioridad = vista.prioridad(mo, lista)
        fuentes = vista.resolver(mo, run / "game/Data", entregado=entregado)
        if fuentes[_CONFLICTO.lower()].sha256 != _GANADORES[prioridad]:
            raise ValueError("ganador del conflicto divergente")
    c = build_attestation_challenge(
        data_root=mo, mods_dir=mo / "mods", profile=perfil, physical_data_dir=run / "game/Data"
    )
    plan = Receta(
        lista,
        fuentes,
        prioridad,
        {
            "profile": perfil,
            "source_mod": c.source_mod,
            "relative_path": c.relative_path.as_posix(),
            "visible_sha256": c.sha256,
            "grandchild_sha256": c.sha256,
            "profile_fingerprint": c.profile_fingerprint,
        },
        hermanos,
    )
    if vista_stock.es_de_calculo(raiz):
        vista_stock.paginas(plan.consulta())
    elif flexible:
        vista_stock.exigir_consulta(plan.consulta(), perfiles=True)
    return plan


def exigir_health(
    salud: dict[str, Any], eventos: list[dict[str, Any]], descartados: int, esperado: dict[str, str], ident: str
) -> None:
    if not isinstance(eventos, list) or len(eventos) != 2 or not all(isinstance(e, dict) for e in eventos):
        raise ValueError("se exige una sola pareja de eventos del health")
    inicio, fin = eventos
    job = salud.get("job_id")
    objeto = inicio.get("job_object")
    if (
        type(descartados) is not int
        or descartados != 0
        or not isinstance(job, str)
        or job == ident
        or str(uuid.UUID(job)) != job
        or salud.get("success") is not True
        or not same_json(salud.get("exit_code"), 0)
        or not same_json(salud.get("attestation"), esperado)
        or not isinstance(objeto, str)
        or not re.fullmatch(r"Local\\SkyClawVfs-[a-f0-9]{32}", objeto)
        or any(e.get("job_id") != job or e.get("job_object") != objeto for e in eventos)
        or inicio.get("type") != "launch_ack"
        or inicio.get("event") is not None
        or inicio.get("containment") != "late_assign_v1"
        or fin.get("type") != "event"
        or fin.get("event") != "worker_exit"
        or any(fin.get(k) is not True for k in ("job_empty", "job_empty_without_termination", "wait_ok"))
        or not same_json(fin.get("exit_code"), 0)
    ):
        raise ValueError("no se acreditó la identidad o el cierre del health con MO2 original")


def _comprobar_bridge(mo: Path, descriptor: Path) -> tuple[Path, dict[str, Any]]:
    bundle = _path(mo / "plugins/skyclaw_bridge")
    path = _path(bundle / "bridge_config.json")
    config = lab.read(path)
    esperado = {
        "protocol_version": VFS_PROTOCOL_VERSION,
        "bundle_digest": bundle_digest(RUTA_DEL_BUNDLE),
        "instance_id": vfs_instance_id(mo),
        "descriptor_path": str(descriptor),
        "worker_executable": sys.executable,
        "worker_prefix": ["--vfs-worker"],
    }
    if "stock_launch" in config:
        portable.exigir_uuid(config["stock_launch"])
        esperado["stock_launch"] = config["stock_launch"]
        if vista_stock.es_de_perfiles(mo.parent.parent.parent):
            esperado["stock_profile"] = vista_stock.validar_nombre(config.get("stock_profile"))
    if not same_json(config, esperado) or bundle_digest(bundle) != esperado["bundle_digest"]:
        raise ValueError("el bridge stock no coincide con la instalación de Sky-Claw")
    return path, config


def _entorno_mo2_aislado(env_base: Path) -> dict[str, str]:
    """Construye un entorno de MO2 stock apuntando a ``env_base`` sin ocupar ``instances/<id>/launcher``."""
    home = env_base / "home"
    env = dict(os.environ)
    env.update(
        HOMEDRIVE=home.drive,
        HOMEPATH=str(home)[len(home.drive) :],
        TMPDIR=str(env_base / "temp"),
        XDG_CACHE_HOME=str(env_base / "cache"),
        XDG_CONFIG_HOME=str(home),
        XDG_DATA_HOME=str(home),
        USERPROFILE=str(home),
        HOME=str(home),
        APPDATA=str(env_base / "roaming"),
        LOCALAPPDATA=str(env_base / "local"),
        TEMP=str(env_base / "temp"),
        TMP=str(env_base / "temp"),
        PYINSTALLER_RESET_ENVIRONMENT="1",
    )
    return env


def _lanzar_mo2_stock(
    env_base: Path,
    mo: Path,
    log_dir: Path,
    descriptor: Path,
    ticket: vista_stock.SalidaStock,
    perfil: str,
    *,
    consulta: list[str] | None,
    usar_entorno_sesion: bool,
) -> subprocess.Popen[bytes]:
    """Único lanzador de ``ModOrganizer.exe`` original para health/vista y LOOT gestionado."""
    path, config = _comprobar_bridge(mo, descriptor)
    if any(os.path.lexists(p) for p in (ticket.ruta, ticket.acuse, ticket.consulta, ticket.vista)):
        raise ValueError("señales anteriores al lanzamiento")
    if consulta is not None:
        ticket.escribir_consulta(consulta)
    config["stock_launch"] = ticket.lanzamiento
    if vista_stock.es_de_perfiles(ticket.raiz):
        if config.get("stock_profile", perfil) != perfil or ticket.perfil != perfil:
            raise ValueError("perfil del bridge distinto del admitido")
        config["stock_profile"] = perfil
    lab.write(path, config)
    if _comprobar_bridge(mo, descriptor) != (path, config):
        raise ValueError("cambió la sesión del bridge")
    env = lab.mo2_environment(os.environ, env_base) if usar_entorno_sesion else _entorno_mo2_aislado(env_base)
    with (
        (log_dir / "mo2-stdout.log").open("xb") as out,
        (log_dir / "mo2-stderr.log").open("xb") as err,
        lab.external_dll_search(),
    ):
        return subprocess.Popen(
            [str(mo / "ModOrganizer.exe")],
            cwd=mo,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            creationflags=creationflags_sin_consola(),
        )


def _lanzar(
    run: Path, mo: Path, proof: Path, descriptor: Path, ticket: vista_stock.SalidaStock, plan: Receta
) -> subprocess.Popen[bytes]:
    return _lanzar_mo2_stock(
        run,
        mo,
        proof,
        descriptor,
        ticket,
        plan.perfil,
        consulta=plan.consulta(),
        usar_entorno_sesion=True,
    )


def es_copia_de_mo2(data_root: Path) -> tuple[Path, str] | None:
    """Devuelve ``(raiz, ident)`` si ``data_root`` pertenece a una copia stock de cálculo admitida."""
    try:
        resuelto = data_root.resolve()
        if resuelto.name != "mo2" or resuelto.parent.parent.name != "instances":
            return None
        ident = resuelto.parent.name
        portable.exigir_uuid(ident)
        raiz = resuelto.parent.parent.parent
        if not es_copia(raiz) or not vista_stock.es_de_calculo(raiz):
            return None
        return raiz, ident
    except (OSError, ValueError):
        return None


def validar_copia_para_loot(raiz: Path, ident: str, perfil: str) -> None:
    """Valida que la copia stock admita una sesión gestionada de MO2 para LOOT."""
    admitir(raiz, ident, perfil, "build")


async def _esperar_bridge_o_salida(
    broker: VfsExecutionBroker, proc: subprocess.Popen[bytes], *, timeout: float = 90.0
) -> None:
    espera = asyncio.create_task(broker.wait_until_ready(timeout=timeout))
    try:
        while not espera.done():
            if proc.poll() is not None:
                espera.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await espera
                raise RuntimeError(f"MO2 original terminó antes de conectar el bridge (código {proc.returncode})")
            await asyncio.wait({espera}, timeout=0.25)
        await espera
    except BaseException:
        if not espera.done():
            espera.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await espera
        raise


@contextlib.asynccontextmanager
async def sesion_mo2_para_loot(
    raiz: Path, ident: str, perfil: str, broker: VfsExecutionBroker
) -> AsyncIterator[vista_stock.SalidaStock]:
    """Abre y cierra limpiamente MO2 original alrededor de una corrida de LOOT o asentamiento."""
    sesion = await tx.fenced_io(admitir, raiz, ident, perfil, "build")
    ticket = sesion.salida
    if not isinstance(ticket, vista_stock.SalidaStock):
        raise ValueError("falta el ticket de salida para MO2 original")
    if broker.quarantine_reason:
        raise ValueError(f"cuarentena pendiente en la instancia stock: {broker.quarantine_reason}")
    mo = raiz / "instances" / ident / "mo2"
    preorder = raiz / "preorder"
    env_base = preorder if preorder.is_dir() else raiz / "runs" / ident
    with port.vincular(sesion):
        log_dir = lab.ruta_de_sesion(raiz / "controller" / "logs" / f"loot-mo2-{ticket.lanzamiento}")
        log_dir.mkdir(parents=True, exist_ok=False)
        async with broker.prestamo_etapa6(construir=True), broker.hold_instance_ownership():
            cerrar = broker.cierre_para_recuperacion()
            if broker.quarantine_reason:
                raise ValueError(f"cuarentena pendiente en la instancia stock: {broker.quarantine_reason}")
            proc: subprocess.Popen[bytes] | None = None

            def lanzar() -> subprocess.Popen[bytes]:
                # Guardar el proceso antes de devolver el control al caller. Si
                # fenced_io drena y propaga una cancelación aún debemos cerrarlo.
                nonlocal proc
                proc = _lanzar_mo2_stock(
                    env_base,
                    mo,
                    log_dir,
                    broker.descriptor_path,
                    ticket,
                    perfil,
                    consulta=None,
                    usar_entorno_sesion=False,
                )
                return proc

            async def finalizar() -> None:
                await cerrar()
                if proc is None:
                    return
                if broker.quarantine_reason:
                    raise RuntimeError("MO2 original con cuarentena activa; requiere intervención manual")
                if proc.poll() is not None:
                    raise RuntimeError("MO2 original terminó sin confirmar la salida de la sesión gestionada")
                await tx.fenced_io(port.cerrar_lanzador, proc, ticket)
                if broker.bridge_events_dropped == 0:
                    eventos: list[dict[str, Any]] = []
                    while not broker._events.empty():
                        eventos.append(broker._events.get_nowait())
                    if eventos:
                        lab.write(log_dir / "bridge-events.json", {"events": eventos, "dropped": 0})

            try:
                lanzado = await tx.fenced_io(lanzar)
                await _esperar_bridge_o_salida(broker, lanzado, timeout=90.0)
                yield ticket
            finally:
                # Una cancelación entre el cierre del broker y la salida de MO2
                # no puede liberar el préstamo antes de drenar ambos.
                await tx.fenced_task(finalizar())


async def asentar_mo2_post_loot(raiz: Path, ident: str, perfil: str, broker: VfsExecutionBroker) -> None:
    """Una sesión limpia de MO2 original tras LOOT para asentar ``plugins.txt`` e INI sin deriva semántica."""
    mo = raiz / "instances" / ident / "mo2"
    carpeta_perfil = await tx.fenced_io(perfiles.carpeta, mo, perfil)
    orden_antes = await tx.fenced_io(perfiles.leer_orden, carpeta_perfil)
    modlist_antes = await tx.fenced_io(lab.digest, carpeta_perfil / "modlist.txt")
    async with sesion_mo2_para_loot(raiz, ident, perfil, broker):
        await asyncio.sleep(1.5)
    orden_despues = await tx.fenced_io(perfiles.leer_orden, carpeta_perfil)
    modlist_despues = await tx.fenced_io(lab.digest, carpeta_perfil / "modlist.txt")
    if orden_despues != orden_antes or modlist_despues != modlist_antes:
        raise ValueError("El asentamiento de MO2 original alteró el orden de plugins o modlist.txt")


def _vista(ticket: vista_stock.SalidaStock, plan: Receta) -> None:
    if not ticket.confirmada() or not same_json(ticket.leer_consulta(), plan.consulta()):
        raise ValueError("falta el cierre de MO2 o su consulta original")
    datos = lab.read(ticket.vista)
    if (
        set(datos) != {"launch", "instance", "view"}
        or datos["launch"] != ticket.lanzamiento
        or datos["instance"] != ticket.instancia
    ):
        raise ValueError("respuesta de otro lanzamiento de MO2")
    if ticket.perfil != plan.perfil:
        raise ValueError("ticket de otro perfil")
    inactivos = plan.lista.inactivos if isinstance(plan.lista, perfiles.ListaPerfil) else (plan.lista.testigo,)
    vista.contrastar(plan.fuentes, datos["view"], list(plan.lista.activos), inactivos, perfil=plan.perfil)


async def _consultar(
    broker: VfsExecutionBroker, raiz: Path, ident: str, plan: Receta, controlar: Control
) -> dict[str, Any]:
    mo = raiz / "instances" / ident / "mo2"
    run, proof = raiz / "runs" / ident, raiz / "reports" / ident
    ticket = _salida(raiz, ident)
    cerrar = broker.cierre_para_recuperacion()
    if not broker._events.empty() or broker.bridge_events_dropped or broker.quarantine_reason:
        raise ValueError("el control requiere un broker limpio")
    c = await tx.fenced_io(
        build_attestation_challenge,
        data_root=mo,
        mods_dir=mo / "mods",
        profile=plan.perfil,
        physical_data_dir=run / "game/Data",
    )
    if c.profile_fingerprint != plan.huella:
        raise ValueError("perfil distinto del seleccionado")
    job = VfsJob.create(
        instance_id=vfs_instance_id(mo),
        profile=plan.perfil,
        tool_id="health",
        payload={},
        timeout_seconds=90,
        expected_fingerprint=plan.huella,
        mutation_targets=(),
    )
    await controlar()
    proc = _lanzar(run, mo, proof, broker.descriptor_path, ticket, plan)
    try:
        await broker.wait_until_ready(timeout=90)
        await controlar()
        salida = await broker.submit(
            job, challenge=c, install_root=mo, data_root=mo, mods_dir=mo / "mods", virtual_data_dir=run / "game/Data"
        )
    finally:
        await tx.fenced_task(cerrar())
    salud = salida.to_dict()
    eventos = []
    while not broker._events.empty():
        eventos.append(broker._events.get_nowait())
    evidencia = {
        "health": salud,
        "events": eventos,
        "dropped": broker.bridge_events_dropped,
        "job_id": job.job_id,
        "launch": ticket.lanzamiento,
    }
    lab.write(proof / "health.json", evidencia)
    if salud.get("job_id") != job.job_id or broker.quarantine_reason:
        raise ValueError("sesión stock sin acreditar")
    exigir_health(salud, eventos, broker.bridge_events_dropped, plan.atestacion, ident)
    await controlar()
    await tx.fenced_io(port.cerrar_lanzador, proc, ticket)
    await tx.fenced_io(_vista, ticket, plan)
    return evidencia


def _comprobar_frontera(raiz: Path, ident: str, plan: Receta, entregado: str | None) -> Path:
    run, mo = raiz / "runs" / ident, raiz / "instances" / ident / "mo2"
    proof = raiz / "reports" / ident
    _revalidar(raiz, ident)
    if receta(raiz, ident, plan.perfil, entregado=entregado) != plan:
        raise ValueError("cambio de perfil o proveedores")
    targets = wrye_mutation_targets(run, mo, plan.perfil)
    copias = lab.read(proof / "snapshot.json")
    inicio = lab.read(proof / "startup-before.json")
    if set(copias) != {str(p) for p in targets} or set(inicio) != {str(p) for p in targets[2:]}:
        raise ValueError("censo de recursos incorrecto")
    for i, ruta in enumerate(targets):
        original = _path(proof / "snapshot" / str(i))
        antes = tx.inventory(original)
        if not same_json(copias[str(ruta)], {"before": antes, "copy": str(original), "mutable": i < 2}):
            raise ValueError("respaldo de entradas divergente")
        actual = tx.inventory(ruta)
        if i == 0:
            if any(k.startswith("snapshot/") for k in antes):
                raise ValueError("había una ejecución anterior")
            actual = {k: v for k, v in actual.items() if not k.startswith("snapshot/")}
        if i == 1:
            privado = isinstance(plan.lista, perfiles.ListaPerfil)
            if antes or actual != ({} if privado or entregado is None else {PATCH_NAME: entregado}):
                raise ValueError("cambio en Overwrite")
            continue
        if antes != actual or (i >= 2 and actual != inicio[str(ruta)]):
            raise ValueError("cambio en los recursos originales de la copia")
    return proof / "snapshot/0"


def _pruebas(raiz: Path, ident: str, plan: Receta, entregado: str | None) -> tuple[dict[str, Any], Path]:
    proof = raiz / "reports" / ident
    original = _comprobar_frontera(raiz, ident, plan, entregado)
    evidencia = lab.read(proof / "health.json")
    ticket = vista_stock.SalidaStock(raiz, ident, evidencia["launch"], plan.perfil)
    if evidencia["job_id"] != evidencia["health"]["job_id"]:
        raise ValueError("identificador de health ajeno")
    exigir_health(evidencia["health"], evidencia["events"], evidencia["dropped"], plan.atestacion, ident)
    _vista(ticket, plan)
    job = lab.read(proof / "job.json")
    motor.exigir_salida(job, ident)
    datos, archivo = copia.verificar(
        raiz, raiz / "runs" / ident, plan.lista, plan.fuentes, plan.huella, lab.read(proof / "inputs.json"), original
    )
    if entregado is not None and lab.digest(archivo) != entregado:
        raise ValueError("la copia y el ESP de entrega difieren")
    seleccion: dict[str, Any]
    if isinstance(plan.lista, perfiles.ListaPerfil):
        if archivo != destino(raiz, ident) or not plan.hermanos:
            raise ValueError("destino del perfil o censo de hermanos inválido")
        seleccion = {
            "edition": auto.EDICION if isinstance(plan.lista, auto.ListaCalculada) else _EDICION_PERFILES,
            "selection": {
                "profile": plan.perfil,
                "profile_fingerprint": plan.huella,
                "siblings_sha256": plan.hermanos,
                "priority_sha256": plan.prioridad,
                "reference_sha256": plan.lista.referencia,
                "scan_log_sha256": copia.exigir_escaneo(raiz / "runs" / ident / "snapshot", plan.lista),
                "mods": len(plan.lista.mods),
                "active": len(plan.lista.activos),
                "inactive": list(plan.lista.inactivos),
                "winners": {
                    str(f["plugin"]): {
                        "ruta": str(plan.fuentes[str(f["plugin"]).lower()].archivo),
                        "sha256": plan.fuentes[str(f["plugin"]).lower()].sha256,
                    }
                    for f in plan.lista.fuentes
                },
            },
        }
        if isinstance(plan.lista, auto.ListaCalculada):
            seleccion["selection"].update(
                {
                    "reference_kind": "wb315-ll-entradas-v1",
                    "sources": plan.lista.fuentes,
                    "expected_records": len(plan.lista.esperada.registros),
                }
            )
    else:
        ganador = plan.fuentes[_CONFLICTO.lower()]
        seleccion = {
            "edition": "wb315-g54-v1",
            "winner": {"ruta": str(ganador.archivo), "sha256": ganador.sha256, "prioridad": plan.prioridad},
        }
    return {
        **seleccion,
        "case": "build",
        "run_id": ident,
        "passed": True,
        "success": True,
        "terminal_state": "confirmed",
        "confirmed_terminal": True,
        "terminality_unknown": False,
        "root_exit_code": job["exit_code"],
        "job": job,
        "stock": evidencia,
        "vista_sha256": lab.digest(ticket.vista),
        "inputs_sha256": lab.digest(proof / "inputs.json"),
        "snapshot_sha256": lab.digest(proof / "snapshot.json"),
        "application_sha256": lab.digest(Path(sys.executable)),
        "manifest_sha256": lab.digest(raiz / "candidate/manifest.json"),
        "result": {"success": True, "tool_result": {"sidecar": datos, "semantic_comparison": "PASS"}},
        "launcher_closed": True,
        "semantic_equal": True,
        "patch_not_activated": True,
        "rollback_verified": False,
        "quarantine_reason": None,
    }, archivo


def destino(raiz: Path, ident: str) -> Path:
    """Overwrite es compartido. Las copias con varios perfiles sólo conservan el ESP privado."""
    vista_stock.exigir_instancia(raiz, ident)
    if vista_stock.es_de_perfiles(raiz):
        return _path(raiz / "runs" / ident / "snapshot/out" / PATCH_NAME)
    return _path(raiz / "instances" / ident / "mo2/overwrite" / PATCH_NAME)


def sello_hermanos(mo: Path, perfil: str) -> str:
    directorio = perfiles.carpeta(mo, perfil)
    inventario = tx.inventory(directorio.parent)
    return lab._pin_canonico({k: v for k, v in inventario.items() if not k.startswith(perfil + "/")})


def verificar(raiz: Path, ident: str, perfil: str) -> dict[str, Any]:
    proof = raiz / "reports" / ident
    archivo = destino(raiz, ident)
    sha = lab.digest(archivo)
    plan = receta(raiz, ident, perfil, entregado=sha)
    prueba, _ = _pruebas(raiz, ident, plan, sha)
    recibo = lab.read(proof / "report.json")
    tx_id = recibo.get("journal_transaction_id")
    if type(tx_id) is not int or tx_id < 1 or not same_json(recibo, {**prueba, "journal_transaction_id": tx_id}):
        raise ValueError("informe de MO2 original incompleto o divergente")
    if not same_json(
        lab.read(raiz / "last-result.json"), {"run_id": ident, "passed": True, "report": str(proof / "report.json")}
    ):
        raise ValueError("puntero de otra ejecución")
    return {
        "success": True,
        "message": "",
        "artifact_verified": True,
        "journal_transaction_id": tx_id,
        "patch_inactive": True,
        "artefacto": str(archivo),
        "run_id": ident,
        "terminal_state": "confirmed",
        "confirmed_terminal": True,
        "terminality_unknown": False,
        "rollback_forbidden": False,
    }


async def ejecutar(
    raiz: Path,
    ident: str,
    broker: VfsExecutionBroker,
    tx_id: int,
    propietario: Control,
    orden: Control,
    *,
    seleccion: SeleccionAprobable | None = None,
) -> dict[str, Any]:
    run, mo = raiz / "runs" / ident, raiz / "instances" / ident / "mo2"
    proof = lab.ruta_de_sesion(raiz / "reports" / ident)
    perfil = vista_stock.validar_nombre(_salida(raiz, ident).perfil)
    targets = wrye_mutation_targets(run, mo, perfil)
    loop = asyncio.get_running_loop()

    async def controlar() -> None:
        await propietario()
        broker.assert_instance_owned()
        if broker.quarantine_reason:
            raise ValueError("cuarentena pendiente en la instancia stock")

    def comprobar() -> None:
        asyncio.run_coroutine_threadsafe(controlar(), loop).result(timeout=15)

    await controlar()
    if os.path.lexists(run / "snapshot") or os.path.lexists(raiz / "last-result.json"):
        raise ValueError("la instalación de MO2 original es de un solo uso")
    if vista_stock.es_de_perfiles(raiz) and (
        seleccion is None or await tx.fenced_io(seleccionar, raiz, ident, perfil) != seleccion
    ):
        raise ValueError("cambio posterior a la autorización de esta selección")
    proof.mkdir(parents=True, exist_ok=False)
    etapa = "inicio"
    try:
        await tx.fenced_io(_revalidar, raiz, ident)
        plan = await tx.fenced_io(receta, raiz, ident, perfil)
        if seleccion is not None and seleccion.plan != plan:
            raise ValueError("cambió la selección acreditada")
        inicio = await tx.fenced_io(lambda: {str(p): tx.inventory(p) for p in targets[2:]})
        lab.write(proof / "startup-before.json", inicio)
        etapa = "consulta"
        evidencia = await _consultar(broker, raiz, ident, plan, controlar)
        etapa = "captura"
        await orden()
        await controlar()
        await tx.fenced_io(tx.capture, run=run, data=mo, profile=perfil, proof=proof, assert_owned=comprobar)
        await tx.fenced_io(_comprobar_frontera, raiz, ident, plan, None)
        etapa = "copia"
        entradas = await tx.fenced_io(copia.preparar, raiz, run, plan.lista, plan.fuentes, plan.huella)
        lab.write(proof / "inputs.json", entradas)
        sitio = run / "snapshot"
        exe = _path(raiz / "candidate/gpl/SkyClawWB315LL/SkyClawWB315LL.exe")
        await tx.fenced_io(_revalidar, raiz, ident)
        await orden()
        await controlar()
        etapa = "motor"
        job = await tx.fenced_io(
            motor.ejecutar, [str(exe), "--run-root", str(sitio)], proof, copia.entorno(sitio), ident
        )
        lab.write(proof / "job.json", job)
        etapa = "validacion"
        await controlar()
        informe, archivo = await tx.fenced_io(_pruebas, raiz, ident, plan, None)
        if (
            not same_json(evidencia, informe["stock"])
            or not same_json(job, informe["job"])
            or not same_json(entradas, lab.read(proof / "inputs.json"))
        ):
            raise ValueError("el recibo difiere de la ejecución")
        await orden()
        await controlar()
        etapa = "entrega"
        sha = informe["result"]["tool_result"]["sidecar"]["artifact"]["sha256"]
        if isinstance(plan.lista, perfiles.ListaPerfil):
            if archivo != destino(raiz, ident) or await tx.fenced_io(lab.digest, archivo) != sha:
                raise ValueError("el ESP privado cambió antes de confirmar")
        else:
            await tx.fenced_io(copia.publicar, archivo, mo / "overwrite" / PATCH_NAME, sha)
        await controlar()
        informe["journal_transaction_id"] = tx_id
        lab.write(proof / "report.json", informe)
        lab.write(raiz / "last-result.json", {"run_id": ident, "passed": True, "report": str(proof / "report.json")})
        return informe
    except BaseException as error:
        lab.write(
            proof / "failure.json",
            {
                "run_id": ident,
                "stage": etapa,
                "type": type(error).__name__,
                "message": str(error)[:1000],
                "rollback_forbidden": True,
            },
        )
        raise
