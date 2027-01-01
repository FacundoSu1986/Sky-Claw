"""Camino integrado. Sólo se sustituyen el proceso Win32 y la frontera de Qt."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import logging
import os
import shutil
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from sky_claw.app.db.journal import TransactionStatus
from sky_claw.app.db.load_order_coordination import estado_reserva, provisionar_cutover
from sky_claw.app.orchestrator.rollback_factory import create_rollback_components
from sky_claw.config import Config, SystemPaths
from sky_claw.local.mo2 import wb315_calculo_lectura as calculo
from sky_claw.local.mo2 import wb315_externo as externo
from sky_claw.local.mo2 import wb315_job as job
from sky_claw.local.mo2 import wb315_salida as salida
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import activar_wb315 as api
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_activa
from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker, vfs_instance_id
from sky_claw.local.tools import etapa6_testigos as store
from sky_claw.local.tools import stage_readiness as dag
from tests.test_wb315_activacion_puente import _drenar, organizar
from tests.test_wb315_activacion_respaldo import llenar_disco
from tests.test_wb315_inicio import ingreso as ingreso
from tests.test_wb315_orden_mo2 import JOB
from tests.test_wb315_panel_lectura import _entradas, _motor, _servicio
from tests.test_wb315_vigencia_lectura import _ordenar, _ordenar_lectura
from tests.test_wb315_vista_activa import simular
from tests.test_wb315_vista_broker import conexion

#: Lo único que MO2 2.5.2 anota en ``archives.txt`` con la copia de prueba. Lo hace en cada lectura.
BSA_DE_MO2 = b"ccQDRSSE001-SurvivalMode.bsa\r\n"


@asynccontextmanager
async def _hilo_qt(d):
    async with conexion(d.broker) as (leer, enviar, _):

        async def responder():
            while True:
                mensaje = await leer(escucha_continua=True)
                if mensaje["type"] == "health":
                    await enviar(vista_activa.responder(mensaje, d.mo, d.org))
                    continue
                eventos, cola = [], []
                api.atender(
                    mensaje,
                    d.mo,
                    d.org,
                    lambda j, p, c: (j, p) == (JOB, d.perfil),
                    lambda: True,
                    eventos.append,
                    cola.append,
                )
                _drenar(d.qt, cola)
                await enviar(eventos[0])

        tarea = asyncio.create_task(responder())
        try:
            yield
        finally:
            tarea.cancel()
            with suppress(asyncio.CancelledError):
                await tarea


@pytest.fixture
async def calculada(ingreso, tmp_path, estado_durable_real, monkeypatch):
    from sky_claw.local.mo2 import wb315_activacion as act

    invocar, acciones, raiz, carpeta, *_ = ingreso
    assert await asyncio.to_thread(invocar) == 0
    mo, juego, perfil = raiz / "MO2", raiz / "Skyrim SE", carpeta.name
    auxiliar = Path(next(iter([p.parent for p in tmp_path.rglob("SkyClawWB315LL.exe")])))
    control = raiz / "WB315/control"
    config = control / "home/.sky_claw"
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_DIR", config)
    monkeypatch.setattr(act, "_ejecutable", lambda: tmp_path / "dist/SkyClawApp.exe")
    monkeypatch.setenv("SKYCLAW_ISOLATED", "1")
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    await provisionar_cutover("Copia nueva, sin editores externos, para prueba de la activación.")
    grupo = create_rollback_components(
        SystemPaths.lock_state_dir(), snapshot_dir=control / ".skyclaw_backups/snapshots"
    )
    await grupo.journal.open()
    try:
        await grupo.lock_manager.initialize()
        try:
            iid = vfs_instance_id(mo)
            broker = VfsExecutionBroker(
                instance_id=iid,
                mo2_root=mo,
                state_dir=config / "vfs_bridge" / iid,
                descriptor_hardener=lambda _p: None,
                perfil_lectura_wb315=perfil,
            )
            await broker.start()
            try:
                inv = externo.inventario_perfil(mo, juego, perfil)
                archivos, orden = inv.respuesta["archivos"], inv.respuesta["orden"]
                org = simular(mo, juego, perfil, archivos, orden)
                qt = organizar(mo, org, archivos, orden, bsa=BSA_DE_MO2)
                d = SimpleNamespace(**locals(), trabajos=[], aprobaciones=[], consultas=[], primera_conexion=None)
                d.servicio = _servicio(d, salida=raiz / "WB315/salida")
                d.antes = _entradas(d)
                monkeypatch.setattr(job, "ejecutar", lambda *args: _motor(d, "normal", *args))
                d.activacion = act.ActivacionWB315(d.backend)

                async def construir(perfil):
                    d.aprobaciones.append(perfil)

                async with _hilo_qt(d):
                    await broker.wait_until_ready(timeout=2)
                    d.sort = await _ordenar_lectura(d)
                    broker.orden_lectura_wb315 = replace(broker.orden_lectura_wb315, job_id=JOB)
                    d.resultado = await d.servicio.ejecutar_fase_asistida(
                        profile=perfil, aprobar_construccion=construir
                    )
                    assert d.resultado["reason"] == "Stage6ActivacionPendiente", d.resultado
                    d.id = d.resultado["run_id"]
                    d.privado = Path(d.resultado["artefacto"])
                    d.tx_calculo = d.backend.lectura.ultimo.transaccion
                    d.a = store.almacen_por_defecto()
                    d.clave = salida.clave_de(carpeta, juego)
                    d.persona = SimpleNamespace(has_socket_connection=True)
                    yield d
            finally:
                await broker.close()
        finally:
            await grupo.lock_manager.close()
    finally:
        await grupo.journal.close()


async def _prever(d):
    token = calculo.verificacion_solicitada.set(d.id)
    cliente = calculo.cliente_verificador.set(d.persona)
    try:
        assert await d.servicio.ejecutar_fase_asistida(profile=d.perfil, fase="verificar") == d.resultado
    finally:
        calculo.cliente_verificador.reset(cliente)
        calculo.verificacion_solicitada.reset(token)
    return await d.activacion.prever(d.id, d.persona)


async def _cinco(d):
    return await dag.evaluar_guard_etapa5(
        journal=d.grupo.journal, agent_id="loot-sorting-service", raiz=d.carpeta, perfil=d.carpeta
    )


def _seis(d):
    return dag.evaluar_etapa6(
        perfil=d.carpeta,
        mo2=d.mo,
        game=d.juego,
        mods_dir=d.mo / "mods",
        almacen=d.a,
        captura=dag.capturar_perfil(d.carpeta),
        outputs_plugins=(),
    )


async def test_verificar_y_rechazar_no_publica_ni_deja_permisos(calculada):
    d = calculada
    with pytest.raises(ValueError):
        await d.activacion.prever(d.id, d.persona)
    ficha = await _prever(d)
    assert ficha.corrida == d.id and ficha.perfil == d.perfil and ficha.copia == d.raiz
    assert ficha.destino == d.qt.destino and ficha.sha256 == d.resultado.get("sha256", d.act.lab.digest(d.privado))
    assert (await estado_reserva()).token is None
    assert not d.broker.trabajo_en_curso
    assert await d.grupo.lock_manager.get_lock_info("load-order") is None
    assert not (await d.activacion.responder(ficha, d.persona, False))["success"]
    assert not (await d.activacion.responder(ficha, d.persona, True))["success"]
    assert _entradas(d) == d.antes and d.a.disponible_wb315(d.clave)
    assert _seis(d) is dag.StageReadinessState.MISSING
    assert (await _cinco(d)).estado is dag.StageReadinessState.COMMITTED_FRESH


async def test_doble_clic_cierra_una_sola_transaccion_y_el_mismo_sort(calculada):
    d = calculada
    ficha = await _prever(d)
    a, b = await asyncio.gather(*(d.activacion.responder(ficha, d.persona, True) for _ in range(2)))
    assert a["success"] and not b["success"], (a, b)
    assert d.trabajos == [d.id] and d.qt.pasos == [False, "activar", True]
    assert d.privado.read_bytes() == d.qt.destino.read_bytes()
    assert not (d.juego / "Data" / salida.ESP).exists() and not any((d.mo / "overwrite").iterdir())
    recibo = d.a.leer_recibo(d.clave)
    assert recibo.captura == dag.capturar_perfil(d.carpeta)
    assert recibo.sha256_salida == ficha.sha256
    assert recibo.wb315.tx_loot == d.sort and recibo.wb315.tx_calculo == d.tx_calculo
    assert recibo.wb315.tx_activacion == a["tx_id"] > d.tx_calculo
    assert (await d.grupo.journal.get_transaction(a["tx_id"])).status is TransactionStatus.COMMITTED
    manifiesto, informe = await d.grupo.journal.get_operations_by_transaction(a["tx_id"])
    assert manifiesto.metadata["rollback_plan"] and informe.metadata["transaction_status"] == "committed"
    assert informe.metadata["post_run_validation"]["respaldo"] == recibo.wb315.respaldo
    assert (await estado_reserva()).token is None
    cinco = await _cinco(d)
    assert cinco.tx_id == d.sort and cinco.estado == _seis(d) == dag.StageReadinessState.COMMITTED_FRESH
    assert await asyncio.to_thread(d.invocar, "panel") == 0


@pytest.mark.parametrize(
    "previa", [None, b"", b"Viejo.bsa\r\n", BSA_DE_MO2], ids=["no existe", "vacía", "atrasada", "al día"]
)
async def test_mo2_rehace_su_lista_de_archivos_durante_la_activacion(calculada, previa):
    """MO2 la vacía al lanzar LOOT. Si LOOT no cambia el orden, la completa recién al activar."""
    d = calculada
    archivos = d.carpeta / "archives.txt"
    if previa is not None:
        archivos.write_bytes(previa)
    ficha = await _prever(d)

    r = await d.activacion.responder(ficha, d.persona, True)

    assert r["success"], r
    assert archivos.read_bytes() == BSA_DE_MO2
    recibo = d.a.leer_recibo(d.clave).wb315
    indice = d.act.lab.read(d.raiz / "WB315/activaciones" / recibo.generacion / "antes.json")
    assert indice["antes"][str(archivos)] == (None if previa is None else hashlib.sha256(previa).hexdigest())
    assert _seis(d) == (await _cinco(d)).estado == dag.StageReadinessState.COMMITTED_FRESH


@pytest.mark.parametrize("ajena", [b"", BSA_DE_MO2 + b"Ajeno.bsa\r\n", BSA_DE_MO2 * 2, b"cambio externo"])
async def test_otra_lista_de_archivos_deja_la_activacion_pendiente(calculada, ajena):
    d = calculada
    ficha = await _prever(d)
    d.qt.lista.bsa = ajena

    r = await d.activacion.responder(ficha, d.persona, True)

    assert not r["success"] and r["recuperacion_pendiente"], r
    assert d.qt.pasos == [False, "activar", True]
    assert d.a.leer_recibo(d.clave) is None and d.a.pendiente_wb315(d.clave).tx_activacion == r["tx_id"]
    assert (await d.grupo.journal.get_transaction(r["tx_id"])).status is TransactionStatus.PENDING


@pytest.mark.parametrize(
    "caso",
    [
        "otra pestaña",
        "sin socket",
        "desconectado",
        "vencido",
        "sort idéntico",
        "perfil",
        "destino",
        "datos",
        "esp",
        "informe",
        "otro permiso",
        "sesión",
        "click implícito",
        "cancelar",
    ],
)
async def test_revalidacion_tras_la_pregunta_es_obligatoria(calculada, caso, monkeypatch):
    d = calculada
    ficha = await _prever(d)
    cliente, decision = d.persona, True
    if caso == "otra pestaña":
        cliente = object()
    elif caso == "sin socket":
        del cliente.has_socket_connection
    elif caso == "desconectado":
        cliente.has_socket_connection = False
    elif caso == "vencido":
        monkeypatch.setattr(d.act, "_ahora", lambda: ficha.vence + 1)
    elif caso == "sort idéntico":
        assert await _ordenar(d.grupo.journal, d.mo, d.perfil) > d.sort
    elif caso == "perfil":
        d.org.profileName = lambda: "otro"
    elif caso == "destino":
        d.qt.destino.parent.mkdir()
        d.qt.destino.write_bytes(b"ajeno")
    elif caso == "datos":
        (d.juego / "Data" / salida.ESP).write_bytes(d.privado.read_bytes())
    elif caso == "esp":
        d.privado.write_bytes(b"ajeno")
    elif caso == "informe":
        (d.salida / ("wb315-" + d.id) / "reports" / d.id / "report.json").write_bytes(b"{}")
    elif caso == "otro permiso":
        ficha = replace(ficha)
    elif caso == "sesión":
        d.broker._bridge_connect_count += 1
    elif caso == "click implícito":
        decision = 1
    else:
        decision = None
    previo = _entradas(d)

    respuesta = await d.activacion.responder(ficha, cliente, decision)

    assert respuesta["success"] is False
    assert previo == _entradas(d)
    assert d.a.disponible_wb315(d.clave) and not d.qt.pasos
    assert (await estado_reserva()).token is None


@pytest.mark.parametrize(
    "punto",
    [
        "snapshot",
        "manifiesto",
        "reserva",
        "carpeta",
        "archivo",
        "cancelar",
        "ajeno",
        "conexion",
        "tras qt",
        "flight",
        "commit",
        "antes de recibo",
        "despues de recibo",
        "conflicto cas",
    ],
)
async def test_cortes_por_frontera_sin_falso_exito(calculada, punto, monkeypatch, caplog):
    d = calculada
    ficha = await _prever(d)

    def cortar():
        if punto == "cancelar":
            raise asyncio.CancelledError()
        raise OSError("inyectado " + str(d.carpeta))

    if punto in {
        "reserva",
        "carpeta",
        "archivo",
        "cancelar",
        "ajeno",
        "antes de recibo",
        "despues de recibo",
        "conflicto cas",
    }:
        cls, nombre = {
            "reserva": (store.AlmacenJSON, "reservar_wb315"),
            "carpeta": (d.act.copias.Alta, "crear"),
            "archivo": (d.act.copias.Alta, "copiar"),
            "ajeno": (d.act.copias.Alta, "copiar"),
            "cancelar": (d.act.copias.Alta, "copiar"),
        }.get(punto, (store.AlmacenJSON, "confirmar_wb315"))
        original = getattr(cls, nombre)

        def inyectar(*args, **kwargs):
            if punto == "antes de recibo":
                cortar()
            if punto == "conflicto cas":
                return False
            original(*args, **kwargs)
            if punto == "ajeno":
                d.qt.destino.write_bytes(b"tercero")
            cortar()

        monkeypatch.setattr(cls, nombre, inyectar)
    else:
        obj, nombre = {
            "snapshot": (d.grupo.snapshot_manager, "create_snapshot"),
            "manifiesto": (d.grupo.journal, "persist_action_manifest"),
            "conexion": (d.broker, "cambio_wb315"),
            "tras qt": (d.broker, "cambio_wb315"),
            "flight": (d.grupo.journal, "persist_flight_report"),
            "commit": (d.grupo.journal, "commit_transaction"),
        }[punto]
        original = getattr(obj, nombre)

        async def inyectar_async(*args, **kwargs):
            if punto in ("conexion", "tras qt") and kwargs["prever"]:
                return await original(*args, **kwargs)
            if punto != "conexion":
                await original(*args, **kwargs)
            cortar()

        monkeypatch.setattr(obj, nombre, inyectar_async)

    with caplog.at_level(logging.ERROR, logger=d.act.__name__):
        if punto == "cancelar":
            with pytest.raises(asyncio.CancelledError):
                await d.activacion.responder(ficha, d.persona, True)
            resultado = {}
        else:
            resultado = await d.activacion.responder(ficha, d.persona, True)
            assert resultado["success"] is False
    incidentes = [r for r in caplog.records if r.name == d.act.__name__]
    assert len(incidentes) == 1
    incidente = incidentes[0]
    assert incidente.pipeline_stage == 6 and incidente.tx_id > d.tx_calculo
    assert str(d.carpeta) not in incidente.getMessage() and incidente.exc_info is None
    operacion = await d.grupo.journal.get_transaction(incidente.tx_id)
    if punto in ("snapshot", "manifiesto", "reserva", "carpeta", "archivo", "cancelar"):
        assert operacion.status is TransactionStatus.ROLLED_BACK
        assert _entradas(d) == d.antes and d.a.disponible_wb315(d.clave)
        assert (await estado_reserva()).token is None
        assert _seis(d) != dag.StageReadinessState.COMMITTED_FRESH
        if resultado:
            assert resultado["rollback_verified"] and not resultado["recuperacion_pendiente"]
    elif punto == "despues de recibo":
        # El CAS llegó a publicarse. Sólo es visible si el commit ya era durable.
        assert operacion.status is TransactionStatus.COMMITTED
        assert d.a.leer_recibo(d.clave).wb315.tx_activacion == incidente.tx_id
        assert _seis(d) == dag.StageReadinessState.COMMITTED_FRESH
    else:
        assert resultado["recuperacion_pendiente"] and not resultado["rollback_verified"]
        assert d.a.leer_recibo(d.clave) is None
        assert d.a.pendiente_wb315(d.clave).tx_activacion == incidente.tx_id
        assert _seis(d) != dag.StageReadinessState.COMMITTED_FRESH
        if punto == "ajeno":
            assert d.qt.destino.read_bytes() == b"tercero"
        if punto not in ("antes de recibo", "conflicto cas"):
            assert (await estado_reserva()).token is not None
        assert not (await d.activacion.responder(ficha, d.persona, True))["success"]


@pytest.mark.parametrize("etapa", ["respaldo", "reserva", "carpeta", "copia vacía", "copia cortada"])
async def test_sin_espacio_restaura_todo_avisa_y_permite_reintentar(calculada, monkeypatch, caplog, etapa):
    """El gestor de respaldos y el almacén envuelven el error. El aviso tiene que ser el mismo."""
    d = calculada
    ficha = await _prever(d)

    def lleno(*args, **kwargs):
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(d.carpeta))

    with monkeypatch.context() as m, caplog.at_level(logging.ERROR, logger=d.act.__name__):
        if etapa == "respaldo":
            m.setattr(shutil, "copy2", lleno)
        elif etapa == "reserva":
            m.setattr(store.tempfile, "mkstemp", lleno)
        elif etapa == "carpeta":
            m.setattr(d.act.copias.Alta, "crear", lleno)
        else:
            llenar_disco(m, d.qt.destino, {"copia vacía": 0, "copia cortada": 40}[etapa])
        r = await d.activacion.responder(ficha, d.persona, True)

    assert not r["success"] and r["rollback_verified"] and not r["recuperacion_pendiente"], r
    assert "espacio" in r["message"]
    assert not d.qt.destino.parent.exists() and not d.qt.pasos
    assert _entradas(d) == d.antes and d.a.disponible_wb315(d.clave)
    assert (await estado_reserva()).token is None
    assert (await d.grupo.journal.get_transaction(r["tx_id"])).status is TransactionStatus.ROLLED_BACK
    (incidente,) = [x for x in caplog.records if x.name == d.act.__name__]
    assert "OSError:ENOSPC" in incidente.getMessage()
    nueva = await d.activacion.responder(await _prever(d), d.persona, True)
    assert nueva["success"] and nueva["tx_id"] > r["tx_id"], nueva
    assert _seis(d) == dag.StageReadinessState.COMMITTED_FRESH


@pytest.mark.parametrize("origen", ["error", "cancelación"])
async def test_el_registro_no_pierde_la_causa_si_tambien_falla_la_restauracion(calculada, monkeypatch, caplog, origen):
    d = calculada
    ficha = await _prever(d)
    copiar = d.act.copias.Alta.copiar

    def copiar_y_fallar(*args):
        copiar(*args)
        d.qt.destino.write_bytes(b"tercero")
        if origen == "cancelación":
            raise asyncio.CancelledError()
        raise PermissionError(errno.EACCES, str(d.carpeta))

    monkeypatch.setattr(d.act.copias.Alta, "copiar", copiar_y_fallar)

    with caplog.at_level(logging.ERROR, logger=d.act.__name__):
        r = await d.activacion.responder(ficha, d.persona, True)

    assert r["recuperacion_pendiente"] and not r["rollback_verified"]
    assert d.qt.destino.read_bytes() == b"tercero"
    (incidente,) = [x for x in caplog.records if x.name == d.act.__name__]
    mensaje = incidente.getMessage()
    assert {"error": "OSError:EACCES", "cancelación": "CancelledError"}[origen] in mensaje
    assert "ValueError" in mensaje and str(d.carpeta) not in mensaje
    assert incidente.pipeline_stage == 6 and incidente.tx_id == r["tx_id"] and incidente.exc_info is None


@pytest.mark.parametrize("archivo", ["archives.txt", "lockedorder.txt", "settings.ini", "ajeno.ini"])
@pytest.mark.parametrize(("momento", "estado"), [("informe", "PENDING"), ("commit", "COMMITTED")])
async def test_el_resto_del_perfil_se_vuelve_a_cotejar_hasta_publicar_el_recibo(
    calculada, monkeypatch, momento, estado, archivo
):
    """Las tres listas ya se releían después del commit. Los demás archivos respaldados también."""
    d = calculada
    ficha = await _prever(d)
    nombre = {"informe": "persist_flight_report", "commit": "commit_transaction"}[momento]
    original = getattr(d.grupo.journal, nombre)

    async def intercalar(*args, **kwargs):
        await original(*args, **kwargs)
        (d.carpeta / archivo).write_bytes(b"cambio externo")

    monkeypatch.setattr(d.grupo.journal, nombre, intercalar)

    r = await d.activacion.responder(ficha, d.persona, True)

    assert not r["success"] and r["recuperacion_pendiente"], r
    assert (await d.grupo.journal.get_transaction(r["tx_id"])).status is TransactionStatus[estado]
    assert d.a.leer_recibo(d.clave) is None
    assert d.a.pendiente_wb315(d.clave).tx_activacion == r["tx_id"]
    assert (await estado_reserva()).token is not None
    assert _seis(d) != dag.StageReadinessState.COMMITTED_FRESH
    assert (d.carpeta / archivo).read_bytes() == b"cambio externo"


@pytest.mark.parametrize(
    "cambio", ["ninguno", "respaldo", "nuevo sort", "ganador", "sin cierre", "sesion", "informe", "otra base"]
)
async def test_reconciliar_solo_el_commit_cerrado_y_repetir_sin_republicar(calculada, monkeypatch, cambio):
    d = calculada
    ficha = await _prever(d)
    with monkeypatch.context() as m:
        if cambio == "sin cierre":
            original = d.grupo.journal.commit_transaction

            async def sin_cierre(tx):
                await original(tx)
                raise OSError("interrupción antes del cierre")

            m.setattr(d.grupo.journal, "commit_transaction", sin_cierre)
        else:
            m.setattr(store.AlmacenJSON, "confirmar_wb315", lambda *a: False)
        r = await d.activacion.responder(ficha, d.persona, True)
    assert r["recuperacion_pendiente"] and _seis(d) != dag.StageReadinessState.COMMITTED_FRESH
    assert await asyncio.to_thread(d.invocar, "panel") == 2
    pendiente = d.a.pendiente_wb315(d.clave)
    assert pendiente.tx_activacion == r["tx_id"]
    if cambio == "respaldo":
        (d.raiz / "WB315/activaciones" / pendiente.generacion / "antes.json").write_bytes(b"{}")
    if cambio == "nuevo sort":
        await _ordenar(d.grupo.journal, d.mo, d.perfil)
    if cambio == "ganador":
        d.qt.destino.write_bytes(b"otro")
    if cambio == "sesion":
        (d.raiz / "WB315/sesion.json").write_bytes(b"{}")
    if cambio == "informe":
        (d.backend.lectura.ultimo.trabajo.pruebas / "report.json").write_bytes(b"{}")
    capturas = _entradas(d)
    esp = d.qt.destino.read_bytes()
    diario = await d.grupo.journal.get_operations_by_transaction(r["tx_id"])

    otra = d.control / "otra-base"
    with monkeypatch.context() as m:
        if cambio == "otra base":
            m.setattr(SystemPaths, "lock_state_dir", classmethod(lambda cls: otra))
        codigo = await asyncio.to_thread(d.invocar, "reconciliar")

    assert not otra.exists()
    assert codigo == (0 if cambio == "ninguno" else 2)
    assert esp == d.qt.destino.read_bytes() and _entradas(d) == capturas
    assert await d.grupo.journal.get_operations_by_transaction(r["tx_id"]) == diario
    assert d.trabajos == [d.id] and d.qt.pasos == [False, "activar", True]
    if cambio == "ninguno":
        assert _seis(d) == (await _cinco(d)).estado == dag.StageReadinessState.COMMITTED_FRESH
        assert await asyncio.to_thread(d.invocar, "panel") == 0
        previo = d.a.ruta.read_bytes()
        assert await asyncio.to_thread(d.invocar, "reconciliar") == 0
        assert d.a.ruta.read_bytes() == previo and d.a.leer_recibo(d.clave).wb315 == pendiente
    else:
        assert d.a.pendiente_wb315(d.clave) == pendiente and d.a.leer_recibo(d.clave) is None
        if cambio == "sin cierre":
            assert (await estado_reserva()).token is not None


@pytest.mark.parametrize("alterado", ["privado", "informe"])
async def test_deriva_entre_copia_y_despacho_no_llega_a_mo2(calculada, alterado, monkeypatch):
    d = calculada
    ficha = await _prever(d)
    original = d.act.copias.Alta.copiar
    archivo = d.privado if alterado == "privado" else d.salida / ("wb315-" + d.id) / "reports" / d.id / "report.json"

    def copiar_y_alterar(*args):
        original(*args)
        archivo.write_bytes(b"externo")

    monkeypatch.setattr(d.act.copias.Alta, "copiar", copiar_y_alterar)

    resultado = await d.activacion.responder(ficha, d.persona, True)

    assert resultado["success"] is False
    assert not d.qt.pasos
    assert archivo.read_bytes() == b"externo"
    assert _seis(d) != dag.StageReadinessState.COMMITTED_FRESH


def test_reconciliar_exige_un_commit_sin_arrancar_programas(ingreso):
    invocar, acciones, raiz, *_ = ingreso
    assert invocar() == 0
    antes = list(acciones)

    codigo = invocar("reconciliar")

    assert codigo == 2 and acciones == antes
    assert not (raiz / "WB315/activaciones").exists()


async def test_barrido_no_da_por_restaurada_una_activacion_interrumpida_tras_mo2(calculada, monkeypatch):
    d = calculada
    ficha = await _prever(d)
    diario = d.grupo.journal

    async def cortar(*args, **kwargs):
        raise OSError("corte tras publicar y antes de commit")

    monkeypatch.setattr(diario, "persist_flight_report", cortar)
    respuesta = await d.activacion.responder(ficha, d.persona, True)
    ident = respuesta["tx_id"]
    assert respuesta["recuperacion_pendiente"] and d.qt.destino.read_bytes() == d.privado.read_bytes()
    assert (await diario.get_transaction(ident)).status is TransactionStatus.PENDING
    db = await diario._ensure_connected()
    await db.execute(
        "UPDATE transactions SET created_at = datetime('now', '-48 hours'), "
        "owner_pid = NULL, owner_create_time = NULL WHERE transaction_id = ?",
        (ident,),
    )
    await db.commit()

    cambios = await diario.sweep_stale_pending()

    assert (await diario.get_transaction(ident)).status is TransactionStatus.PENDING
    assert cambios == 0 and d.a.pendiente_wb315(d.clave).tx_activacion == ident
    assert d.a.leer_recibo(d.clave) is None and _seis(d) != dag.StageReadinessState.COMMITTED_FRESH


async def _reemplazar_lease_de_mods(gestor, d):
    from sky_claw.local.tools_installer import install_lock_resource_id

    recurso = install_lock_resource_id(d.mo / "mods")
    anterior = await gestor.get_lock_info(recurso)
    assert anterior is not None and not anterior.is_expired
    assert await gestor.release_lock(recurso, anterior.agent_id, acquired_at=anterior.acquired_at)
    nueva = await gestor.acquire_lock(recurso, anterior.agent_id)
    assert nueva.acquired_at != anterior.acquired_at
    return nueva


@pytest.mark.parametrize("punto", ["copia", "rollback", "commit", "cierre"])
async def test_sustituir_solo_candado_de_mods_impide_publicar_o_revertir(calculada, monkeypatch, punto):
    d = calculada
    ficha = await _prever(d)
    gestor = d.grupo.lock_manager
    original = d.act.tx.fenced_io
    nuevas = []
    cotejos = []

    async def intercalar(fn, *args, **kwargs):
        resultado = await original(fn, *args, **kwargs)
        tras_copia = getattr(fn, "__func__", None) is d.act.copias.Alta.copiar
        if set(kwargs) == {"publicada"}:
            cotejos.append(fn)
        if (
            (tras_copia and punto in ("copia", "rollback"))
            or (fn is salida.inspeccionar and punto == "commit" and not nuevas)
            or (len(cotejos) == 3 and punto == "cierre" and not nuevas)
        ):
            nuevas.append(await _reemplazar_lease_de_mods(gestor, d))
            if punto == "rollback":
                raise OSError("corte antes del envío")
        return resultado

    monkeypatch.setattr(d.act.tx, "fenced_io", intercalar)

    respuesta = await d.activacion.responder(ficha, d.persona, True)

    (vigente,) = nuevas
    assert (await gestor.get_lock_info(vigente.resource_id)).acquired_at == vigente.acquired_at
    assert not respuesta["success"] and respuesta["recuperacion_pendiente"] and not respuesta["rollback_verified"]
    assert d.a.leer_recibo(d.clave) is None
    assert d.a.pendiente_wb315(d.clave).tx_activacion == respuesta["tx_id"]
    assert d.qt.destino.read_bytes() == d.privado.read_bytes()
    if punto in ("copia", "rollback"):
        assert not d.qt.pasos
    # El último cotejo es posterior al commit. Sin el candado no se publica el recibo.
    estado = TransactionStatus.COMMITTED if punto == "cierre" else TransactionStatus.PENDING
    assert (await d.grupo.journal.get_transaction(respuesta["tx_id"])).status is estado
    assert _seis(d) != dag.StageReadinessState.COMMITTED_FRESH


async def test_reconciliar_no_hace_visible_un_recibo_si_perdio_solo_el_candado_de_mods(calculada, monkeypatch):
    from sky_claw.local.mo2 import wb315_recuperacion as recuperar

    d = calculada
    ficha = await _prever(d)
    with monkeypatch.context() as m:
        m.setattr(store.AlmacenJSON, "confirmar_wb315", lambda *a: False)
        r = await d.activacion.responder(ficha, d.persona, True)
    pendiente = d.a.pendiente_wb315(d.clave)
    assert pendiente.tx_activacion == r["tx_id"]
    crear = recuperar.create_rollback_components
    verificar = dag.exigir_mismo_sort_wb315
    gestores = []
    nuevas = []

    def registrar(*args, **kwargs):
        componentes = crear(*args, **kwargs)
        gestores.append(componentes.lock_manager)
        return componentes

    async def intercalar(*args, **kwargs):
        await verificar(*args, **kwargs)
        nuevas.append(await _reemplazar_lease_de_mods(gestores[0], d))

    monkeypatch.setattr(recuperar, "create_rollback_components", registrar)
    monkeypatch.setattr(dag, "exigir_mismo_sort_wb315", intercalar)

    codigo = await asyncio.to_thread(d.invocar, "reconciliar")

    assert len(nuevas) == 1 and codigo == 2
    assert d.a.pendiente_wb315(d.clave) == pendiente and d.a.leer_recibo(d.clave) is None
    assert _seis(d) != dag.StageReadinessState.COMMITTED_FRESH
