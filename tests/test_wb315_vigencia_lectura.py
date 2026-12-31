"""La aprobación vincula la misma sesión de MO2, transacción de LOOT y cálculo de WB315."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import FrozenInstanceError, replace
from types import SimpleNamespace

import pytest

from sky_claw.app.db.load_order_coordination import estado_reserva, provisionar_cutover
from sky_claw.app.orchestrator.rollback_factory import create_rollback_components
from sky_claw.config import Config, SystemPaths
from sky_claw.local.mo2 import wb315_contrato_lectura as contrato
from sky_claw.local.mo2 import wb315_externo as externo
from sky_claw.local.mo2 import wrye_bash_binding as binding
from sky_claw.local.mo2.vfs_broker import VfsBrokerError, VfsExecutionBroker, vfs_instance_id
from tests.test_loot_evidencia_misma_transaccion import _informe, _manifiesto
from tests.test_wb315_contrato_lectura import ID
from tests.test_wb315_diagnostico_activo import componentes
from tests.test_wb315_externo import _ingles, _inventario
from tests.test_wb315_vista_activa import consultar_en_qt, simular
from tests.test_wb315_vista_broker import conexion


@pytest.fixture
async def autoridades(tmp_path, monkeypatch, estado_durable_real):
    # El esquema mínimo de conftest aún no tiene la tabla de leases antes de la primera reserva.
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_DIR", tmp_path / "preferencias")
    assert SystemPaths.runtime_state_dir() == tmp_path / "preferencias/state"
    await provisionar_cutover("Perfil sintético nuevo en el tmp_path exclusivo de esta prueba.")
    grupo = create_rollback_components(SystemPaths.lock_state_dir(), snapshot_dir=tmp_path / "snapshots")
    await grupo.journal.open()
    try:
        await grupo.lock_manager.initialize()
        try:
            yield grupo
        finally:
            await grupo.lock_manager.close()
    finally:
        await grupo.journal.close()


async def _ordenar(journal, mo, perfil):
    # Sólo persiste la evidencia de prueba con el esquema real. No se ejecuta LOOT.
    destino = mo / "profiles" / perfil / "plugins.txt"
    tx = await _manifiesto(journal, destino, completar=True)
    await journal.commit_transaction(tx)
    await _informe(journal, tx)
    return tx


async def _ordenar_lectura(d):
    """El doble de LOOT deja la misma foto que el final del sort en la conexión del escenario."""
    from sky_claw.local.mo2 import wb315_orden

    foto = wb315_orden.capturar(d.mo, d.juego, d.perfil)
    clave = await _ordenar(d.grupo.journal, d.mo, d.perfil)

    def constancia(turno):
        return wb315_orden.OrdenAsentada(clave, turno, d.mo, d.juego, d.perfil, foto)

    if d.broker._bridge_connect_count:
        d.broker.orden_lectura_wb315 = constancia(d.broker._bridge_connect_count)
    else:
        d.primera_conexion = constancia
    return clave


async def test_dos_ordenamientos_identicos_se_distinguen_por_la_transaccion(tmp_path, monkeypatch, autoridades):
    _, mo, _, perfil, _, _ = componentes(tmp_path, monkeypatch)
    diario = autoridades.journal
    a = await _ordenar(diario, mo, perfil)
    assert await binding._guard_orden_bajo_lease(diario, mo, perfil) is None
    assert await binding._guard_orden_bajo_lease(diario, mo, perfil, con_transaccion=True) == a
    b = await _ordenar(diario, mo, perfil)
    assert b != a
    assert await binding._guard_orden_bajo_lease(diario, mo, perfil, con_transaccion=True) == b


@asynccontextmanager
async def _atender(datos):
    async with conexion(datos.broker) as (leer, enviar, _):
        if datos.primera_conexion is not None:
            datos.broker.orden_lectura_wb315 = datos.primera_conexion(datos.broker._bridge_connect_count)
            datos.primera_conexion = None

        async def responder():
            while True:
                pregunta = await leer(escucha_continua=True)
                assert pregunta["type"] == "health" and "wb315" in pregunta
                reserva = await estado_reserva()
                lease = await datos.grupo.lock_manager.get_lock_info("load-order")
                assert (lease is not None) == reserva.lease_vigente
                datos.consultas.append((reserva.token is not None, reserva.lease_vigente))
                await enviar(consultar_en_qt(datos.mo, datos.org, pregunta))

        tarea = asyncio.create_task(responder())
        try:
            yield
        finally:
            tarea.cancel()
            with suppress(asyncio.CancelledError):
                await tarea


@pytest.fixture
async def escenario(tmp_path, monkeypatch, autoridades):
    auxiliar, mo, juego, perfil, archivos, orden = componentes(tmp_path, monkeypatch)
    config = Config.DEFAULT_CONFIG_DIR
    iid = vfs_instance_id(mo)
    broker = VfsExecutionBroker(
        instance_id=iid,
        mo2_root=mo,
        state_dir=config / "vfs_bridge" / iid,
        descriptor_hardener=lambda _p: None,
        perfil_lectura_wb315=perfil,
    )
    datos = SimpleNamespace(
        raiz=tmp_path / ("wb315-" + ID),
        mo=mo,
        juego=juego,
        perfil=perfil,
        auxiliar=auxiliar,
        broker=broker,
        grupo=autoridades,
        org=simular(mo, juego, perfil, archivos, orden),
        archivos=archivos,
        orden=orden,
        consultas=[],
        primera_conexion=None,
    )
    await broker.start()
    try:
        yield datos
    finally:
        await broker.close()


def _entradas(d):
    return [_inventario(p) for p in (d.mo, d.juego, d.auxiliar)]


async def _revisar(d, aprobar):
    return await contrato.revisar_seleccion(
        d.raiz,
        ID,
        mo=d.mo,
        juego=d.juego,
        perfil=d.perfil,
        auxiliar=d.auxiliar,
        broker=d.broker,
        grupo=d.grupo,
        aprobar=aprobar,
    )


async def _libre(d):
    assert not d.broker.trabajo_en_curso and not d.broker._pending
    assert not d.raiz.exists()
    assert await d.grupo.lock_manager.get_lock_info("load-order") is None
    reserva = await estado_reserva()
    assert reserva.token is None and not reserva.lease_vigente


async def test_conserva_el_mismo_trabajo_desde_la_pregunta_hasta_la_proyeccion(escenario, monkeypatch):
    d = escenario
    tx = await _ordenar_lectura(d)
    antes = _entradas(d)
    preguntas, proyecciones = [], []
    original = contrato.proyectar

    def observar(*args, **kwargs):
        salida = original(*args, **kwargs)
        proyecciones.append(salida)
        return salida

    monkeypatch.setattr(contrato, "proyectar", observar)

    async def aprobar(ficha):
        await _libre(d)
        assert ficha.tx_loot == tx and ficha.turno > 0
        assert ficha.lectura.diagnostico.perfil == d.perfil and ficha.lectura.diagnostico.fuentes > 0
        assert ficha.auxiliar == d.auxiliar and ficha.version == externo.VERSION
        assert (ficha.mo, ficha.juego, ficha.raiz, ficha.ident) == (d.mo, d.juego, d.raiz, ID)
        with pytest.raises(FrozenInstanceError):
            ficha.turno = 50
        preguntas.append(ficha)
        return ficha

    async with _atender(d):
        recibo = await _revisar(d, aprobar)
        assert recibo == preguntas[0] and len(preguntas) == 1
        assert recibo.puede_construir is False
        assert d.consultas == [(False, False)] * 2 + [(True, True)] * 2
        assert len(proyecciones) == 2 and proyecciones[0] == proyecciones[1]
        assert "bridge-request.json" in proyecciones[0].archivos
        await _libre(d)
    assert _entradas(d) == antes


async def test_un_segundo_sort_aunque_no_cambie_un_byte_invalida_la_aprobacion(escenario):
    d = escenario
    await _ordenar_lectura(d)
    antes = _entradas(d)

    async def aprobar(ficha):
        await _libre(d)
        assert await _ordenar_lectura(d) != ficha.tx_loot
        return ficha

    async with _atender(d):
        with pytest.raises(ValueError, match="LOOT"):
            await _revisar(d, aprobar)
        await _libre(d)
    assert _entradas(d) == antes


@pytest.mark.parametrize("perfil", ["../otro", "P/otro", "Inexistente"])
async def test_sin_perfil_admitido_no_se_consulta_ni_el_journal(escenario, monkeypatch, perfil):
    d = escenario
    d.perfil = perfil

    async def prohibido(*args, **kwargs):
        pytest.fail("El nombre y la carpeta del perfil deben validarse antes de buscar su evidencia.")

    monkeypatch.setattr(d.grupo.journal, "get_last_operation", prohibido)
    with pytest.raises(ValueError, match="perfil"):
        await _revisar(d, prohibido)
    await _libre(d)


async def test_no_se_admite_una_entrada_que_cambia_al_consultar_loot_por_ultima_vez(escenario, monkeypatch):
    d = escenario
    await _ordenar_lectura(d)
    original = binding._guard_orden_bajo_lease
    archivo = d.auxiliar / "_internal/biblioteca"
    cambios = []

    async def sort(*args, **kwargs):
        tx = await original(*args, **kwargs)
        if (await estado_reserva()).token is not None:
            cambios.append(tx)
            if len(cambios) == 2:
                archivo.write_bytes(b"cambio ajeno")
        return tx

    async def aprobar(ficha):
        return ficha

    monkeypatch.setattr(binding, "_guard_orden_bajo_lease", sort)
    async with _atender(d):
        with pytest.raises(ValueError, match="inventario"):
            await _revisar(d, aprobar)
        assert len(cambios) == 2 and archivo.read_bytes() == b"cambio ajeno"
        await _libre(d)


@pytest.mark.parametrize("motivo", ["sin_canal", "rechazo", "otra_pregunta", "respuesta_ambigua", "diagnostico"])
async def test_la_decision_es_solo_para_esta_pregunta(escenario, motivo):
    d = escenario
    await _ordenar_lectura(d)

    async def aprobar(ficha):
        if motivo == "otra_pregunta":
            return replace(ficha)
        if motivo == "respuesta_ambigua":
            return True
        if motivo == "diagnostico":
            return externo.Coincidencia(ficha.lectura.diagnostico, ficha.lectura.vista, ficha.lectura.disco)
        return None

    async with _atender(d):
        with pytest.raises(ValueError, match="aprobación"):
            await _revisar(d, None if motivo == "sin_canal" else aprobar)
        assert len(d.consultas) == (0 if motivo == "sin_canal" else 2)
        await _libre(d)


@pytest.mark.parametrize("motivo", ["ausente", "otro_perfil", "posterior", "desactualizado"])
async def test_sin_orden_vigente_no_llega_a_la_pregunta(escenario, motivo):
    d = escenario
    if motivo != "ausente":
        await _ordenar_lectura(d)
    if motivo == "otro_perfil":
        d.perfil = "Vecino"
        (d.mo / "profiles" / d.perfil).mkdir()
    if motivo == "posterior":
        await _manifiesto(d.grupo.journal, d.mo / "profiles" / d.perfil / "plugins.txt", completar=False)
    if motivo == "desactualizado":
        (d.mo / "profiles" / d.perfil / "modlist.txt").write_bytes(b"+Menor\n+Mayor\n")

    async def prohibido(ficha):
        pytest.fail("No se puede aprobar un perfil sin evidencia de LOOT.")

    with pytest.raises(ValueError, match="LOOT"):
        await _revisar(d, prohibido)
    assert not d.consultas
    await _libre(d)


@pytest.mark.parametrize(
    "caso",
    [
        "sesion",
        "orden",
        "activacion",
        "ganador",
        "inactivo_ausente",
        "maestro",
        "ini",
        "idioma",
        "bsa",
        "auxiliar",
        "version",
        "declaracion",
        "salida_ajena",
    ],
)
async def test_despues_de_aprobar_no_se_admite_otra_seleccion(escenario, monkeypatch, caso):
    d = escenario
    interfaz, _ = _ingles(d.mo, d.juego, d.perfil, monkeypatch)
    d.archivos[interfaz.name.lower()] = str(interfaz)
    suelta = d.mo / "mods/Mayor/Strings/Update_ENGLISH.STRINGS"
    suelta.parent.mkdir()
    suelta.write_bytes(b"tabla")
    d.archivos["strings/update_english.strings"] = str(suelta)
    await _ordenar_lectura(d)
    afectados = []

    async def aprobar(ficha):
        assert len(d.consultas) == 2
        if caso == "sesion":
            d.org.profileName = lambda: "Otro perfil"
        elif caso == "orden":
            d.orden["norte.esp"], d.orden["sur.esp"] = d.orden["sur.esp"], d.orden["norte.esp"]
        elif caso == "activacion":
            d.orden["testigo.esp"] = 12
        elif caso == "ganador":
            d.archivos["norte.esp"] = str(d.mo / "mods/Menor/Norte.esp")
        elif caso == "inactivo_ausente":
            del d.orden["testigo.esp"]
        elif caso == "maestro":
            with (d.juego / "Data/Update.esm").open("ab") as f:
                f.write(b"X")
        elif caso == "ini":
            with (d.mo / "profiles" / d.perfil / "Skyrim.ini").open("ab") as f:
                f.write(b"\n[Display]\niSize W=1024\n")
        elif caso == "idioma":
            suelta.write_bytes(b"otra tabla con el mismo ganador")
        elif caso == "bsa":
            interfaz.write_bytes(b"otra interfaz")
        elif caso == "auxiliar":
            (d.auxiliar / "_internal/biblioteca").write_bytes(b"nuevo")
        elif caso == "version":
            monkeypatch.setattr(externo, "VERSION", "edicion-distinta")
        elif caso == "declaracion":
            with (d.juego / "Skyrim.ccc").open("ab") as f:
                f.write(b"\r\n")
        elif caso == "salida_ajena":
            (d.mo / "overwrite/ajeno.txt").write_bytes(b"no restaurar")
        afectados.append(_entradas(d))
        return ficha

    async with _atender(d):
        with pytest.raises((VfsBrokerError, ValueError)):
            await _revisar(d, aprobar)
        await _libre(d)
    assert afectados == [_entradas(d)]


async def test_reconexion_de_mo2_con_el_mismo_perfil_no_hereda_la_aprobacion(escenario):
    d = escenario
    await _ordenar_lectura(d)
    async with AsyncExitStack() as pila:
        await pila.enter_async_context(_atender(d))

        async def aprobar(ficha):
            await pila.aclose()
            await pila.enter_async_context(_atender(d))
            assert d.broker._bridge_connect_count != ficha.turno
            return ficha

        with pytest.raises(VfsBrokerError, match="sesión"):
            await _revisar(d, aprobar)
        await _libre(d)
    assert len(d.consultas) == 2


@pytest.mark.parametrize("causa", ["cancelacion", "lectura_denegada", "desconexion"])
async def test_interrupcion_bajo_reserva_libera_la_lectura_y_no_arranca_nada(escenario, monkeypatch, causa):
    d = escenario
    await _ordenar_lectura(d)
    antes = _entradas(d)
    original = d.broker.consultar_vista_wb315
    errores = {
        "cancelacion": asyncio.CancelledError,
        "lectura_denegada": PermissionError,
        "desconexion": VfsBrokerError,
    }

    async def consultar(*args, **kwargs):
        resultado = await original(*args, **kwargs)
        if len(d.consultas) == 3:
            assert d.consultas[-1] == (True, True)
            raise errores[causa]("interrupción sintética")
        return resultado

    monkeypatch.setattr(d.broker, "consultar_vista_wb315", consultar)

    async def aprobar(ficha):
        return ficha

    async with _atender(d):
        with pytest.raises(errores[causa], match="interrupción sintética"):
            await _revisar(d, aprobar)
        await _libre(d)
    assert _entradas(d) == antes
    assert d.broker.quarantine_reason is None


@pytest.mark.parametrize("tx", [None, 0, -1, True, "1"])
async def test_frescura_sin_identidad_de_sort_no_acredita_esta_revision(escenario, monkeypatch, tx):
    from sky_claw.local.tools.stage_readiness import StageReadinessState, VeredictoEtapa5

    d = escenario

    async def sin_identidad(**kwargs):
        return VeredictoEtapa5(StageReadinessState.COMMITTED_FRESH, "", tx)

    async def prohibido(ficha):
        pytest.fail("La falta de identidad no admite solicitar aprobación.")

    monkeypatch.setattr(binding, "evaluar_guard_etapa5", sin_identidad)
    with pytest.raises(ValueError, match="transacción"):
        await _revisar(d, prohibido)
    await _libre(d)


async def test_cerrar_la_sesion_durante_la_pregunta_no_vuelve_a_abrir_el_broker(escenario, monkeypatch):
    d = escenario
    await _ordenar_lectura(d)
    publicaciones = []
    iniciar = d.broker._iniciar_bajo_mutex

    async def registrar():
        publicaciones.append("reapertura")
        await iniciar()

    async with AsyncExitStack() as pila:
        await pila.enter_async_context(_atender(d))

        async def aprobar(ficha):
            await pila.aclose()
            await d.broker.close()
            monkeypatch.setattr(d.broker, "_iniciar_bajo_mutex", registrar)
            return ficha

        with pytest.raises(VfsBrokerError):
            await _revisar(d, aprobar)
        assert publicaciones == []
        assert d.broker._server is None
        await _libre(d)


@pytest.mark.parametrize("campo", ["journal", "lock_manager", "broker", "raiz", "auxiliar", "juego"])
async def test_solo_revisa_datos_separados_y_la_coordinacion_del_controlador(escenario, tmp_path, campo):
    d = escenario
    await _ordenar_lectura(d)
    if campo in {"journal", "lock_manager"}:
        otro = create_rollback_components(tmp_path / "otro")
        d.grupo = replace(d.grupo, **{campo: getattr(otro, campo)})
    elif campo == "broker":
        d.mo = tmp_path / "otro-organizador"
    elif campo == "raiz":
        d.raiz = d.mo / d.raiz.name
    elif campo == "juego":
        d.juego = d.mo / "juego"
    else:
        d.auxiliar = d.juego

    async def prohibido(ficha):
        pytest.fail("La instancia y la autoridad deben comprobarse antes de la pregunta.")

    with pytest.raises(ValueError, match="coordinación|separadas"):
        await _revisar(d, prohibido)
    assert not d.consultas


@pytest.mark.parametrize(("autoridad", "persistente"), [("orden", True), ("orden", False), ("lease", True)])
async def test_perder_una_autoridad_despues_del_cotejo_no_da_un_resultado(
    escenario, monkeypatch, autoridad, persistente
):
    from sky_claw.app.db.load_order_coordination import LoadOrderTransaction
    from sky_claw.app.db.locks import SnapshotTransactionLock

    d = escenario
    await _ordenar_lectura(d)
    original = SnapshotTransactionLock.assert_owned
    fallos = []

    async def exigir(self, **kwargs):
        await original(self, **kwargs)
        if len(d.consultas) == 4 and isinstance(self, LoadOrderTransaction) == (autoridad == "orden"):
            if fallos and not persistente:
                return
            fallos.append(autoridad)
            raise RuntimeError("Titular no confirmado")

    async def aprobar(ficha):
        return ficha

    monkeypatch.setattr(SnapshotTransactionLock, "assert_owned", exigir)
    async with _atender(d):
        with pytest.raises(RuntimeError, match="Titular no confirmado"):
            await _revisar(d, aprobar)
        if autoridad == "orden" and persistente:
            # La última revisión y la comprobación de cierre fallaron. B4 conserva la reserva sin lease.
            assert fallos == ["orden", "orden"]
            reserva = await estado_reserva()
            assert reserva.token and reserva.agente == "wb315-lectura" and not reserva.lease_vigente
            assert await d.grupo.lock_manager.get_lock_info("load-order") is None
            assert not d.broker.trabajo_en_curso and not d.broker._pending and not d.raiz.exists()
        else:
            assert fallos == [autoridad]
            await _libre(d)


def test_la_prioridad_de_una_lista_larga_no_es_un_documento_del_motor(tmp_path, monkeypatch):
    from sky_claw.local.mo2 import wb315_candidate_lab as lab

    _, mo, juego, perfil, _, _ = componentes(tmp_path, monkeypatch)
    lista = mo / "profiles" / perfil / "modlist.txt"
    # Muchos mods sin plugin no aumentan el tamaño de la solicitud que se envía al motor.
    with lista.open("a", encoding="utf8") as destino:
        for i in range(1024):
            nombre = f"Texturas sin plugin del laboratorio de prueba para el perfil {i:04}"
            (mo / "mods" / nombre).mkdir()
            destino.write("+" + nombre + "\n")
    assert lista.stat().st_size > 65536
    muestra = externo._capturar(mo, juego, perfil)
    assert len(muestra.lista.mods) == 1026
    proyectar = contrato.proyectar
    prioridades = []

    def observar(raiz, ident, plan, respuesta, *, mo):
        prioridades.append(plan.prioridad)
        return proyectar(raiz, ident, plan, respuesta, mo=mo)

    monkeypatch.setattr(contrato, "proyectar", observar)
    raiz = tmp_path / ("wb315-" + ID)
    assert contrato._sellar_solicitud(raiz, ID, mo, muestra)
    assert prioridades == [lab._pin_canonico({"mods": list(muestra.lista.mods)})]
    assert not raiz.exists()


@pytest.mark.parametrize("caso", ["synthesis", "tabla", "reconexion", "sin_constancia"])
async def test_el_primer_permiso_exige_orden_exacto_de_esta_conexion(escenario, monkeypatch, caso):
    from sky_claw.local.mo2 import wb315_orden, wb315_perfil
    from tests.test_wb315_lectura import plugin
    from tests.test_wb315_prevision import BASE, SUR

    d = escenario
    carpeta = d.mo / "profiles" / d.perfil
    synthesis = "Synthesis.esp"

    def ubicar(*, delante):
        for nombre, marca in (("plugins.txt", "*"), ("loadorder.txt", "")):
            ruta = carpeta / nombre
            lineas = ruta.read_text(encoding="utf-8-sig").splitlines()
            item = marca + synthesis
            if item in lineas:
                lineas.remove(item)
            lineas.insert(lineas.index(marca + SUR) + int(not delante), item)
            ruta.write_bytes(("\r\n".join(lineas) + "\r\n").encode("utf-8"))
        orden = wb315_perfil.leer_orden(carpeta)
        d.orden.update({n.lower(): i for i, n in enumerate(orden.activos)})

    if caso == "synthesis":
        agregado = d.mo / "mods/Mayor" / synthesis
        agregado.write_bytes(plugin(b"", (BASE,)))
        d.archivos[synthesis.lower()] = str(agregado)
        ubicar(delante=True)
    elif caso == "tabla":
        interfaz, _ = _ingles(d.mo, d.juego, d.perfil, monkeypatch)
        d.archivos[interfaz.name.lower()] = str(interfaz)
        suelta = d.mo / "mods/Mayor/Strings/Update_ENGLISH.STRINGS"
        suelta.parent.mkdir()
        suelta.write_bytes(b"tabla")
        d.archivos["strings/update_english.strings"] = str(suelta)

    async def prohibido(ficha):
        pytest.fail("Se ofreció construir con una selección que LOOT no dejó en esta sesión.")

    async with AsyncExitStack() as pila:
        await pila.enter_async_context(_atender(d))
        entrega = await wb315_orden.antes(d.broker, d.mo, d.juego, d.perfil)
        tx = await _ordenar(d.grupo.journal, d.mo, d.perfil)
        if caso != "sin_constancia":
            assert not await entrega.asentar(d.broker, ID, tx_loot=tx)
            assert d.broker.orden_lectura_wb315.foto == entrega.inicial
        if caso == "synthesis":
            ubicar(delante=False)
        elif caso == "tabla":
            suelta.write_bytes(b"otra tabla con el mismo nombre")
        elif caso == "reconexion":
            await pila.aclose()
            await pila.enter_async_context(_atender(d))
            assert d.broker._bridge_connect_count != entrega.turno

        # La regla genérica para otras herramientas sigue vigente y el perfil es legible.
        assert await binding._guard_orden_bajo_lease(d.grupo.journal, d.mo, d.perfil, con_transaccion=True) == tx
        assert externo._capturar(d.mo, d.juego, d.perfil).lectura.diagnostico.perfil == d.perfil
        with pytest.raises(ValueError, match="LOOT"):
            await _revisar(d, prohibido)
        await _libre(d)


async def test_solo_el_sort_confirmado_de_la_misma_conexion_da_lugar_a_preguntar(escenario):
    from sky_claw.local.mo2 import wb315_orden

    d = escenario
    async with _atender(d):
        entrega = await wb315_orden.antes(d.broker, d.mo, d.juego, d.perfil)
        tx = await _manifiesto(d.grupo.journal, d.mo / "profiles" / d.perfil / "plugins.txt", completar=True)
        assert not await entrega.asentar(d.broker, ID, tx_loot=tx)
        preguntas = []

        async def aprobar(ficha):
            preguntas.append(ficha.tx_loot)
            return ficha

        with pytest.raises(ValueError, match="LOOT"):
            await _revisar(d, aprobar)
        await d.grupo.journal.commit_transaction(tx)
        with pytest.raises(ValueError, match="LOOT"):
            await _revisar(d, aprobar)
        assert not preguntas
        await _informe(d.grupo.journal, tx)
        assert (await _revisar(d, aprobar)).tx_loot == tx
        assert preguntas == [tx]
        await wb315_orden.antes(d.broker, d.mo, d.juego, d.perfil)
        with pytest.raises(ValueError, match="LOOT"):
            await _revisar(d, aprobar)
        assert preguntas == [tx]
        await _libre(d)
