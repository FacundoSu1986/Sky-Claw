"""Admisión de un perfil que no dispone de otro Bashed Patch para comparar."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wb315_copia as copia
from sky_claw.local.mo2 import wb315_lista_ampliada as base
from sky_claw.local.mo2 import wb315_perfil as perfiles
from sky_claw.local.mo2 import wb315_portable as port
from sky_claw.local.mo2 import wb315_prevision as modelo
from sky_claw.local.mo2 import wb315_stock as stock
from sky_claw.local.mo2 import wb315_transaction as tx
from sky_claw.local.mo2 import wrye_bash_binding as binding
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock as puente
from sky_claw.local.mo2.vfs_broker import vfs_instance_id
from sky_claw.local.mo2.wrye_bash_contract import stage6_coordination_databases
from tests.test_wb315_lectura import plugin
from tests.test_wb315_prevision import BASE, NOR, SUR, A, B, C, bloque, coincide, esperado

PERFIL = "Sendero del Ñandú"
ID = "8c3ff6aa-69a6-4a00-89c6-bbf0fd83b10f"
OTRO = "06440c5b-b718-469a-b928-732775f7a5df"
ACTIVOS = (NOR, SUR)
INACTIVO = "Descartado.esl"


def fijar(d, orden=ACTIVOS, apagados=(INACTIVO,)):
    (d / "loadorder.txt").write_bytes(base.lineas((*base.PRIMARIOS, *orden, *apagados)))
    (d / "plugins.txt").write_bytes(base.lineas((*("*" + n for n in orden), *apagados)))


def declarar(s):
    return {
        "schema": 2,
        "variant": "perfil-ll-auto-v1",
        "profile": PERFIL,
        "run_id": ID,
        "active": sorted((*base.PRIMARIOS, *ACTIVOS)),
        "inactive": [INACTIVO],
        "mods": ["Rocas", "Ríos"],
        "inventory_sha256": lab._pin_canonico(tx.inventory(s.mo / "mods")),
    }


@pytest.fixture
def caso(tmp_path, monkeypatch):
    monkeypatch.setattr(puente, "PADRE_CALCULO", tmp_path, raising=False)
    raiz = tmp_path / ("wb315-" + ID)
    mo = raiz / "instances" / ID / "mo2"
    run = raiz / "runs" / ID
    mod = mo / "mods/Ríos"
    bajo = mo / "mods/Rocas"
    data = run / "game/Data"
    p = mo / "profiles" / PERFIL
    ficha = raiz / "candidate/fixtures/wb315-primary.json"
    control = raiz / "controller"
    lock, journal = stage6_coordination_databases(control)
    state = control / "home/.sky_claw/vfs_bridge" / vfs_instance_id(mo)
    for d in (p, mod, bajo, data, (run / copia._INI).parent, ficha.parent, mo / "overwrite", state):
        d.mkdir(parents=True)
    (mo / "ModOrganizer.ini").write_text(
        f"[General]\nselected_profile={PERFIL}\ngamePath=@ByteArray({(run / 'game').as_posix()})\n[Settings]\n",
        encoding="utf8",
    )
    (run / copia._INI).write_bytes(b"idioma")
    for m in base.PRIMARIOS:
        (data / m).write_bytes(plugin(bloque((A,)) if m == BASE else b""))
    (p / "modlist.txt").write_text("+Ríos\n+Rocas\n", encoding="utf-8")
    fijar(p)
    (mod / NOR).write_bytes(plugin(bloque((B,)), (BASE,)))
    (bajo / NOR).write_bytes(b"perdedor")
    (mod / SUR).write_bytes(plugin(bloque((C,)), (BASE,), b"{{BASH:Names}}"))
    (mod / INACTIVO).write_bytes(b"inactivo")
    (mod / copia.RECURSOS["archive"]).write_bytes(b"BSA")
    monkeypatch.setattr(stock, "_JUEGO", lab._pin_canonico(lab.hashes(run / "game")))
    monkeypatch.setattr(stock, "_INI", lab.digest(run / copia._INI))
    monkeypatch.setitem(copia.RECURSOS, "sha256", lab.digest(mod / copia.RECURSOS["archive"]))
    monkeypatch.setattr(stock, "_sello", lambda *a: "b" * 64)
    monkeypatch.setattr(
        stock,
        "build_attestation_challenge",
        lambda **kw: SimpleNamespace(
            source_mod="Ríos", relative_path=mod / NOR, sha256=lab.digest(mod / NOR), profile_fingerprint="a" * 64
        ),
    )
    broker = SimpleNamespace(_instance_id=vfs_instance_id(mo), _state_dir=state, quarantine_reason=None)
    backend = binding.PreparedWryeBackend(
        install_root=mo,
        data_root=mo,
        mods_dir=mo / "mods",
        game_path=run / "game",
        selected_profile=PERFIL,
        broker=broker,
        lock_manager=SimpleNamespace(_db_path=lock),
        snapshot_manager=Mock(),
        journal=SimpleNamespace(_db_path=journal, begin_transaction=AsyncMock(return_value=2)),
    )
    s = SimpleNamespace(raiz=raiz, mo=mo, run=run, mod=mod, p=p, backend=backend, ficha=ficha)
    ficha.write_text(json.dumps(declarar(s)), encoding="utf-8")
    return s


async def test_via_real_de_aprobacion_sin_parche_preexistente(caso, tmp_path):
    s = caso
    inicio = tx.inventory(s.raiz)
    b = await s.backend.para_aprobacion(PERFIL)
    assert b.seleccion, "la copia nueva debe admitir el perfil y fijarlo antes de la aprobación"
    lista = b.seleccion.plan.lista
    assert lista.activos == (*base.PRIMARIOS, *ACTIVOS) and lista.inactivos == (INACTIVO,)
    assert lista.fuentes == [{"plugin": n, "tags": []} for n in ACTIVOS]
    assert b.seleccion.plan.fuentes[NOR.lower()].archivo == s.mod / NOR
    esp = copia.referencia(s.raiz, lista)
    assert esp.path == s.ficha and lista.referencia == modelo.huella(esp)
    assert coincide(tmp_path, esp, esperado((A, B, C)))
    assert not coincide(tmp_path, esp, esperado((A, C)))
    assert stock.destino(s.raiz, ID) == s.run / "snapshot/out" / copia.PATCH_NAME
    assert tx.inventory(s.raiz) == inicio and port.actual() is None
    b.journal.begin_transaction.assert_not_awaited()


async def test_el_cambio_de_orden_es_para_antes_de_la_pregunta(caso, monkeypatch):
    s = caso
    from sky_claw.local.mo2 import wb315_autoperfil as auto

    assert auto.preparar(s.raiz, ID, PERFIL) == declarar(s)
    fijar(s.p, (SUR, NOR))
    assert auto.preparar(s.raiz, ID, PERFIL) == declarar(s)
    b = await s.backend.para_aprobacion(PERFIL)
    assert b.seleccion.plan.lista.activos[-2:] == (SUR, NOR)
    fijar(s.p)
    lease = SimpleNamespace(assert_owned=AsyncMock())
    orden = SimpleNamespace(iniciar_mutacion=Mock(), assert_owned=AsyncMock())
    monkeypatch.setattr(binding, "_guard_orden_bajo_lease", AsyncMock(return_value=None))
    with port.vincular(stock.admitir(s.raiz, ID, PERFIL, "build")), pytest.raises(ValueError, match="autorización"):
        await b._bajo_reserva(s.raiz, ID, PERFIL, "preparar", lease, orden)
    b.journal.begin_transaction.assert_not_awaited()
    orden.iniciar_mutacion.assert_not_called()


@pytest.mark.parametrize(
    "cambio",
    [
        "activo",
        "contenido",
        "inventario",
        "orden_mods",
        "perfil",
        "otras_fuentes",
        "fuera",
        "parche",
        "oraculo",
        "modo",
        "uid",
        "tipo",
        "sello",
    ],
)
async def test_no_existe_fallback_a_otra_fuente_de_verdad(caso, cambio):
    s = caso
    datos = declarar(s)
    if cambio == "activo":
        fijar(s.p, (NOR,), (SUR, INACTIVO))
    if cambio == "contenido":
        (s.mod / SUR).write_bytes(plugin(bloque((A,)), (BASE,)))
    if cambio == "inventario":
        datos["inventory_sha256"] = "0" * 64
    if cambio == "orden_mods":
        (s.p / "modlist.txt").write_text("+Rocas\n+Ríos\n", encoding="utf8")
    if cambio == "perfil":
        datos["profile"] = "Otra"
    if cambio == "otras_fuentes":
        datos["sources"] = [{"plugin": SUR, "tags": ["Relev"]}]
    if cambio == "fuera":
        (s.mod / "BashTags").mkdir()
        (s.mod / "BashTags/Sur.txt").write_text("Delev")
        datos = declarar(s)
    if cambio == "parche":
        (s.mod / "Bashed Patch, 1.esp").write_bytes(plugin())
        datos = declarar(s)
    if cambio == "oraculo":
        (s.ficha.parent / "wb315_ll").mkdir()
        (s.ficha.parent / "wb315_ll/perfil.esp").write_bytes(esperado((A, C)))
    if cambio == "modo":
        datos["variant"] = "perfil-ll-v1"
    if cambio == "uid":
        datos["run_id"] = OTRO
    if cambio == "tipo":
        datos["schema"] = 2.0
    if cambio == "sello":
        datos["reference_sha256"] = "a" * 64
    s.ficha.write_text(json.dumps(datos))
    with pytest.raises(ValueError):
        await s.backend.para_aprobacion(PERFIL)
    s.backend.journal.begin_transaction.assert_not_awaited()


async def test_no_se_usa_el_diccionario_mutado_despues_de_predecir(caso):
    b = await caso.backend.para_aprobacion(PERFIL)
    lista = b.seleccion.plan.lista
    e = copia.referencia(caso.raiz, lista)
    e.registros.clear()
    with pytest.raises(ValueError):
        copia.referencia(caso.raiz, lista)


def test_no_se_permite_reusar_una_raiz_con_otra_instancia(caso):
    assert puente.es_de_perfiles(caso.raiz)
    with pytest.raises(ValueError):
        puente.SalidaStock(caso.raiz, OTRO, ID, PERFIL)
    with pytest.raises(ValueError):
        stock.destino(caso.raiz, OTRO)
    for hija in ("wb315-" + ID.upper(), "wb315-" + ID + "x", "wb315-g55-01", "wb315-" + ID.replace("-4", "-1")):
        assert not puente.es_de_perfiles(caso.raiz.parent / hija)


def test_la_edicion_nueva_no_reemplaza_la_referencia_anterior(caso):
    s = caso
    with pytest.raises(ValueError):
        perfiles.admitir_lista(
            declarar(s), ID, PERFIL, perfiles.leer_orden(s.p), ("Rocas", "Ríos"), declarar(s)["inventory_sha256"]
        )


@pytest.mark.parametrize(
    "fallo,etapa",
    [
        ("desconexion", "consulta"),
        ("cancelacion", "consulta"),
        ("perdida", "consulta"),
        ("ajeno", "captura"),
        ("permiso", "copia"),
        ("timeout", "motor"),
        ("sin_cierre", "motor"),
        ("tardio", "validacion"),
    ],
)
async def test_un_corte_no_habilita_commit_ni_restauracion_automatica(caso, monkeypatch, fallo, etapa):
    """Doble de MO2 y del proceso. La selección, la captura y el rechazo se ejecutan de verdad."""
    import asyncio
    from contextlib import nullcontext

    s = caso
    b = await s.backend.para_aprobacion(PERFIL)
    orden = SimpleNamespace(assert_owned=AsyncMock(), iniciar_mutacion=Mock(), acreditar_cierre=Mock())
    lease = SimpleNamespace(assert_owned=AsyncMock())
    b.broker.hold_instance_ownership = nullcontext
    b.broker.assert_instance_owned = Mock()
    for k in ("persist_action_manifest", "mark_transaction_rolled_back", "commit_transaction", "persist_flight_report"):
        setattr(b.journal, k, AsyncMock())
    monkeypatch.setattr(binding, "_guard_orden_bajo_lease", AsyncMock(return_value=None))
    ajeno = s.mod / "otro.txt"

    async def consultar(*args):
        if fallo == "desconexion":
            raise ConnectionError("bridge desconectado")
        if fallo == "cancelacion":
            raise asyncio.CancelledError
        if fallo == "perdida":
            stock.exigir_health({}, [{}, {}], 1, {}, ID)
        if fallo == "ajeno":
            ajeno.write_bytes(b"contenido externo")
        return {}

    monkeypatch.setattr(stock, "_consultar", consultar)

    def simular_copia(*args):
        if fallo == "permiso":
            raise PermissionError("copia denegada")
        return {}

    monkeypatch.setattr(copia, "preparar", simular_copia)

    def motor(*args):
        if fallo == "timeout":
            raise TimeoutError("sin respuesta")
        if fallo == "sin_cierre":
            stock.motor.exigir_salida({"activos": 1}, ID)
        if fallo == "tardio":
            ajeno.write_bytes(b"contenido externo")
        return {}

    arranque = Mock(side_effect=motor)
    monkeypatch.setattr(stock.motor, "ejecutar", arranque)
    restaurar = Mock(side_effect=AssertionError("no se debe restaurar"))
    monkeypatch.setattr(tx, "restore", restaurar)
    with (
        port.vincular(stock.admitir(s.raiz, ID, PERFIL, "build")),
        pytest.raises((ValueError, OSError, asyncio.CancelledError)),
    ):
        await b._bajo_reserva(s.raiz, ID, PERFIL, "preparar", lease, orden)
    proof = s.raiz / "reports" / ID
    incidente = lab.read(proof / "failure.json")
    assert incidente["rollback_forbidden"] is True and incidente["stage"] == etapa
    assert incidente["type"] == {
        "cancelacion": "CancelledError",
        "desconexion": "ConnectionError",
        "permiso": "PermissionError",
        "timeout": "TimeoutError",
    }.get(fallo, "ValueError")
    assert arranque.call_count == int(etapa in ("motor", "validacion"))
    if fallo in ("ajeno", "tardio"):
        assert ajeno.read_bytes() == b"contenido externo"
    assert not (proof / "report.json").exists() and not (s.raiz / "last-result.json").exists()
    assert not tx.inventory(s.mo / "overwrite")
    orden.iniciar_mutacion.assert_called_once()
    orden.acreditar_cierre.assert_not_called()
    b.journal.persist_action_manifest.assert_awaited_once()
    b.journal.commit_transaction.assert_not_awaited()
    b.journal.mark_transaction_rolled_back.assert_not_awaited()
    restaurar.assert_not_called()
    with pytest.raises(ValueError, match="ya contiene"):
        await s.backend.para_aprobacion(PERFIL)


async def test_el_recibo_no_suple_el_commit_del_journal(caso, monkeypatch):
    from contextlib import nullcontext

    s = caso
    b = await s.backend.para_aprobacion(PERFIL)
    b.broker.hold_instance_ownership = nullcontext
    b.broker.assert_instance_owned = Mock()
    b.journal.get_transaction = AsyncMock(return_value=None)
    b.journal.get_operations_by_transaction = AsyncMock()
    monkeypatch.setattr(binding, "_guard_orden_bajo_lease", AsyncMock(return_value=None))
    monkeypatch.setattr(stock, "verificar", lambda *_: {"success": True, "journal_transaction_id": 2})
    orden = SimpleNamespace(assert_owned=AsyncMock())
    with port.vincular(stock.admitir(s.raiz, ID, PERFIL, "build")), pytest.raises(ValueError, match="sin confirmar"):
        await b._bajo_reserva(s.raiz, ID, PERFIL, "verificar", SimpleNamespace(assert_owned=AsyncMock()), orden)
    b.journal.get_transaction.assert_awaited_once_with(2)
    b.journal.get_operations_by_transaction.assert_not_awaited()
