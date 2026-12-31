"""Operación Qt acotada a una salida. El health sigue siendo de sólo lectura."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from types import SimpleNamespace

import pytest

from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_activa as viva
from sky_claw.local.mo2.vfs_broker import VfsBrokerError
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME
from tests.test_wb315_orden_mo2 import JOB
from tests.test_wb315_vista_activa import ID, PERFIL, RUTAS, simular
from tests.test_wb315_vista_broker import instancia


def organizar(mo, org, archivos, orden, modo="normal", bsa=None):
    """Doble determinista del comportamiento público de MO2 2.5.2. ``bsa`` es la lista que anota al releer."""
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import activar_wb315 as api

    eventos, avisos, pasos = [], [], []
    carpeta = mo / "profiles" / org.profileName()
    destino = mo / "mods" / api.MOD / BASHED_PATCH_NAME
    lista = SimpleNamespace(conocido=False, activo=False, bsa=bsa)

    def activar(nombre, valor):
        assert nombre == api.MOD and valor is True
        pasos.append("activar")
        lista.activo = True
        if modo == "rechazo":
            return False
        archivos[BASHED_PATCH_NAME.lower()] = str(destino if modo != "sombra" else mo / "overwrite" / BASHED_PATCH_NAME)
        orden[BASHED_PATCH_NAME.lower()] = sum(n >= 0 for n in orden.values()) if modo != "inactivo" else -1
        for nombre in ("plugins.txt", "loadorder.txt"):
            p = carpeta / nombre
            p.write_bytes(
                p.read_bytes() + (("*" if nombre == "plugins.txt" else "") + BASHED_PATCH_NAME + "\r\n").encode()
            )
        return True

    def recargar(guardar):
        pasos.append(guardar)
        lista.conocido = True
        p = carpeta / "modlist.txt"
        if not guardar:
            p.write_bytes(("-" + api.MOD + "\r\n").encode() + p.read_bytes())
        else:
            p.write_bytes(p.read_bytes().replace(("-" + api.MOD).encode(), ("+" + api.MOD).encode()))
        if lista.bsa is not None:
            (carpeta / "archives.txt").write_bytes(lista.bsa)
        avisos.append(eventos.pop())

    lista.allMods = lambda: [api.MOD] if lista.conocido else []
    lista.setActive = activar
    lista.state = lambda nombre: 3 if lista.activo else 1
    org.modList = lambda: lista
    org.onNextRefresh = lambda f, inmediato: eventos.append(f) is None
    org.refresh = recargar
    return SimpleNamespace(**locals())


def _caso(raiz, modo):
    from sky_claw.local.mo2 import wb315_salida as salida
    from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import activar_wb315 as api

    assert (api.MOD, BASHED_PATCH_NAME) == (salida.MOD, salida.ESP)
    mo = raiz / "MO2"
    juego = raiz / "Skyrim SE"
    wb = raiz / "WB315"
    wb.mkdir()
    sesion = json.dumps({"version": 1, "perfil": PERFIL, "plugin_wb315": BASHED_PATCH_NAME}).encode()
    (wb / "sesion.json").write_bytes(sesion)
    carpeta = mo / "profiles" / PERFIL
    carpeta.mkdir(parents=True)
    (mo / "mods").mkdir()
    foto = {
        "modlist.txt": b"+Uno\r\n",
        "plugins.txt": b"*Datos.esp\r\nInactivo.esp\r\n",
        "loadorder.txt": b"Datos.esp\r\nInactivo.esp\r\n",
    }
    for n, b in foto.items():
        (carpeta / n).write_bytes(b)
    archivos = {n.lower(): str(mo / "mods/Uno" / n) for n in RUTAS}
    orden = {"datos.esp": 0, "inactivo.esp": -1}
    org = simular(mo, juego, PERFIL, archivos, orden)
    qt = organizar(mo, org, archivos, orden, modo)
    antes = viva.huella(mo, juego, {"perfil": PERFIL, "archivos": archivos, "orden": orden})
    despues = viva.huella(
        mo,
        juego,
        {
            "perfil": PERFIL,
            "archivos": {**archivos, BASHED_PATCH_NAME.lower(): str(qt.destino)},
            "orden": {**orden, BASHED_PATCH_NAME.lower(): 1},
        },
    )
    cambio = api.Cambio(
        JOB,
        antes,
        despues,
        hashlib.sha256(b"privado").hexdigest(),
        api.huella_listas(foto),
        hashlib.sha256(sesion).hexdigest(),
    )
    return SimpleNamespace(**locals())


def _drenar(qt, cola):
    while qt.avisos or cola:
        if qt.avisos:
            f = qt.avisos.pop(0)
            f()
            f()
        else:
            cola.pop(0)()


@pytest.mark.parametrize(
    "caso",
    [
        "normal",
        "prever",
        "ocupado",
        "otro perfil",
        "sin capacidad",
        "lista",
        "vencido",
        "otra ruta",
        "hash",
        "desconexion",
        "rechazo",
        "sombra",
        "inactivo",
        "falta sesion",
        "sesion sustituida",
        "sesion durante recarga",
        "antes de activar",
    ],
)
def test_cambio_unico_de_mo2_sin_escritores_de_listas_en_el_puente(tmp_path, caso):
    d = _caso(tmp_path, caso)
    eventos, cola, permisos = [], [], []
    conectado = True

    def autorizacion(job, perfil, consumir):
        permisos.append(consumir)
        return (job, perfil) == (JOB, PERFIL) and caso != "ocupado"

    mensaje = d.api.solicitud(
        ID, PERFIL, RUTAS, d.cambio, nombre_salida=BASHED_PATCH_NAME, prever=caso == "prever", plazo=10.0
    )
    if caso != "prever":
        d.qt.destino.parent.mkdir()
        d.qt.destino.write_bytes(b"cambio" if caso == "hash" else b"privado")
    if caso == "vencido":
        mensaje["vence_ns"] = time.monotonic_ns() - 1
    if caso == "otra ruta":
        mensaje["mod"] = "Otro"
    if caso == "sin capacidad":
        d.org.modList = None
    if caso == "lista":
        (d.carpeta / "plugins.txt").write_bytes(b"")
    assert BASHED_PATCH_NAME not in json.dumps(mensaje) and str(d.mo) not in json.dumps(mensaje)
    assert mensaje["cambio"]["sesion"] == hashlib.sha256(d.sesion).hexdigest()
    if caso == "sesion sustituida":
        (d.wb / "sesion.json").write_bytes(d.sesion + b" ")
    if caso == "falta sesion":
        (d.wb / "sesion.json").unlink()
    d.api.atender(mensaje, d.mo, d.org, autorizacion, lambda: conectado, eventos.append, cola.append)
    if caso == "otro perfil":
        d.org.profileName = lambda: "otro"
    if caso == "desconexion":
        conectado = False
    if caso == "sesion durante recarga":
        (d.wb / "sesion.json").write_bytes(d.sesion.replace(BASHED_PATCH_NAME.encode(), b"Otro.esp"))
    if caso == "antes de activar":
        d.qt.destino.write_bytes(b"no el aprobado")
    _drenar(d.qt, cola)

    assert len(eventos) == 1
    assert eventos[0]["wb315"]["huella"] == {"normal": d.despues, "prever": d.antes}.get(caso)
    assert permisos.count(True) <= 1
    if caso == "normal":
        assert d.qt.pasos == [False, "activar", True] and permisos.count(True) == 1
    elif caso not in ("rechazo", "sombra", "inactivo"):
        assert "activar" not in d.qt.pasos
    if caso == "prever":
        assert permisos == [False] and not d.qt.pasos and not d.qt.destino.exists()


@pytest.mark.parametrize("nombre", ["../Ajeno.esp", "Otro.esm", "CON.esp", "", None])
def test_el_puente_no_deriva_rutas_de_una_sesion_invalida(tmp_path, nombre):
    d = _caso(tmp_path, "normal")
    sesion = json.dumps({"version": 1, "perfil": PERFIL, "plugin_wb315": nombre}).encode()
    (d.wb / "sesion.json").write_bytes(sesion)

    with pytest.raises(ValueError):
        d.api.nombre_acreditado(d.mo, PERFIL, hashlib.sha256(sesion).hexdigest())


async def test_canales_de_lectura_y_escritura_distintos_y_ligados_al_turno(tmp_path):
    d = _caso(tmp_path, "normal")
    async with instancia(tmp_path, d.mo) as (broker, (leer, enviar, _)):
        broker.perfil_lectura_wb315 = PERFIL

        async def pedir(turno, prever):
            await broker.cambio_wb315(d.mo, PERFIL, RUTAS, turno, d.cambio, prever=prever)

        with pytest.raises(VfsBrokerError):
            await pedir(1, True)
        async with broker.prestamo_etapa6(construir=False):
            with pytest.raises(VfsBrokerError):
                await pedir(2, False)
            for prever in (True, False):
                if not prever:
                    d.qt.destino.parent.mkdir()
                    d.qt.destino.write_bytes(b"privado")

                async def resolver(es_lectura):
                    cola, eventos = [], []
                    solicitud = await leer()
                    assert solicitud["type"] == ("prever_wb315" if es_lectura else "activar_wb315")
                    d.api.atender(solicitud, d.mo, d.org, lambda *args: True, lambda: True, eventos.append, cola.append)
                    _drenar(d.qt, cola)
                    await enviar(eventos[0])

                tarea = asyncio.create_task(resolver(prever))
                await pedir(1, prever)
                await tarea
        assert d.qt.pasos == [False, "activar", True]
