"""Autorización vinculada a la revisión del perfil, incluidos cambios durante la pregunta del panel."""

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
from sky_claw.local.mo2 import wb315_stock as stock
from sky_claw.local.mo2 import wb315_transaction as tx
from sky_claw.local.mo2 import wrye_bash_binding as binding
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock as puente
from sky_claw.local.mo2.vfs_broker import vfs_instance_id
from sky_claw.local.mo2.wrye_bash_contract import stage6_coordination_databases
from sky_claw.local.tools.wrye_bash_service import WryeBashPipelineService

PERFIL = "Extranjera Ñ"
ID = "d082ad4f-7ec3-47a0-947d-64ba08d55f37"


@pytest.fixture()
def escenario(tmp_path, monkeypatch):
    monkeypatch.setattr(puente, "PADRE_PERFILES", tmp_path)
    root = tmp_path / "wb315-g55-01"
    mo = root / "instances" / ID / "mo2"
    run = root / "runs" / ID
    controller = root / "controller"
    lock, journal = stage6_coordination_databases(controller)
    state = controller / "home/.sky_claw/vfs_bridge" / vfs_instance_id(mo)
    mod = mo / "mods/Mi mod"
    perfil = mo / "profiles" / PERFIL
    vecino = mo / "profiles/Vecino"
    data = run / "game/Data"
    for p in (
        state,
        mod,
        perfil,
        vecino,
        mo / "overwrite",
        data,
        (run / copia._INI).parent,
        root / "candidate/fixtures",
    ):
        p.mkdir(parents=True)
    (mo / "ModOrganizer.ini").write_text(
        f"[General]\nselected_profile={PERFIL}\ngamePath=@ByteArray({(run / 'game').as_posix()})\n[Settings]\n",
        encoding="utf8",
    )
    (run / copia._INI).write_bytes(b"idioma")
    for nombre in base.PRIMARIOS:
        (data / nombre).write_bytes(b"maestro")
    (mod / copia.RECURSOS["archive"]).write_bytes(b"BSA")
    (mod / "Otro.esp").write_bytes(b"ESP")
    (mod / "Uno.esl").write_bytes(b"ESL")
    (perfil / "modlist.txt").write_text("+Mi mod\n")
    (perfil / "plugins.txt").write_text("*Otro.esp\nUno.esl\n")
    (perfil / "loadorder.txt").write_bytes(base.lineas((*base.PRIMARIOS, "Otro.esp", "Uno.esl")))
    (vecino / "modlist.txt").write_text("-Mi mod\n")
    catalogo = perfiles.contrato(
        ID,
        PERFIL,
        perfiles.leer_orden(perfil),
        ("Mi mod",),
        [{"plugin": "Otro.esp", "tags": []}],
        lab._pin_canonico(tx.inventory(mo / "mods")),
        "9" * 64,
    )
    (root / "candidate/fixtures/wb315-primary.json").write_text(json.dumps(catalogo))
    monkeypatch.setattr(stock, "_JUEGO", lab._pin_canonico(lab.hashes(run / "game")))
    monkeypatch.setattr(stock, "_INI", lab.digest(run / copia._INI))
    monkeypatch.setitem(copia.RECURSOS, "sha256", lab.digest(mod / copia.RECURSOS["archive"]))
    monkeypatch.setattr(stock, "_sello", lambda *args: "b" * 64)
    monkeypatch.setattr(copia, "referencia", Mock())
    monkeypatch.setattr(
        stock,
        "build_attestation_challenge",
        lambda **kw: SimpleNamespace(
            source_mod="Mi mod", relative_path=mod / "Otro.esp", sha256="1" * 64, profile_fingerprint="a" * 64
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
    return SimpleNamespace(raiz=root, mo=mo, run=run, p=perfil, vecino=vecino, backend=backend, mod=mod)


async def test_la_instancia_elegida_es_explicita(escenario):
    s = escenario
    assert await s.backend.scope(PERFIL) == (s.raiz, ID)
    with pytest.raises(ValueError, match="perfil"):
        await s.backend.scope("WB315RC")
    previo = await s.backend.para_aprobacion(PERFIL)
    assert previo is not s.backend and previo.seleccion.plan.perfil == PERFIL
    assert previo.seleccion.plan.lista.inactivos == ("Uno.esl",)
    assert previo.seleccion.plan.lista.mods == ("Mi mod",)
    assert s.backend.seleccion is None
    assert copia.referencia.called
    assert port.actual() is None
    assert not (s.raiz / "reports").exists() and not list((s.mo / "overwrite").iterdir())


async def test_sin_pregunta_o_apertura_para_una_vista_fuera_de_limite(escenario, monkeypatch):
    s = escenario
    resolver = stock.vista.resolver

    def grande(*a, **kw):
        archivos = resolver(*a, **kw)
        anterior = next(iter(archivos.values()))
        for i in range(2049):
            n = f"archivos/{i}.txt"
            archivos[n] = stock.vista.Entrada(anterior.archivo, n, anterior.sha256)
        return archivos

    monkeypatch.setattr(stock.vista, "resolver", grande)
    with pytest.raises(ValueError, match="consulta"):
        await s.backend.para_aprobacion(PERFIL)
    s.backend.journal.begin_transaction.assert_not_awaited()


def test_no_es_posible_cambiar_la_seleccion_dentro_de_una_sesion(escenario):
    s = escenario
    sesion = stock.admitir(s.raiz, ID, "Vecino", "build")
    with port.vincular(sesion), pytest.raises(ValueError, match="perfil"):
        stock.receta(s.raiz, ID, PERFIL)


@pytest.mark.parametrize(
    "alteracion",
    ["bsa", "mod", "ficha", "perfil", "salida", "copia", "ini", "hermano", "evidencia", "paquete", "sin seleccion"],
)
async def test_toda_deriva_corta_antes_de_abrir_transaccion(escenario, monkeypatch, alteracion):
    s = escenario
    previo = await s.backend.para_aprobacion(PERFIL)
    if alteracion == "bsa":
        (s.mod / copia.RECURSOS["archive"]).write_bytes(b"otro")
    if alteracion == "mod":
        (s.mod / "Otro.esp").write_bytes(b"otro")
    if alteracion == "ficha":
        (s.raiz / "candidate/fixtures/wb315-primary.json").write_bytes(b"{}")
    if alteracion == "perfil":
        (s.p / "plugins.txt").write_bytes(b"Otro.esp\nUno.esl\n")
    if alteracion == "salida":
        (s.mo / "overwrite/ajeno.txt").write_bytes(b"ajeno")
    if alteracion == "copia":
        (s.run / "snapshot").mkdir()
    if alteracion == "ini":
        (s.mo / "ModOrganizer.ini").write_bytes(b"[General]\n")
    if alteracion == "hermano":
        (s.vecino / "modlist.txt").write_bytes(b"ajeno")
    if alteracion == "evidencia":
        (s.raiz / "reports" / ID).mkdir(parents=True)
    if alteracion == "paquete":
        monkeypatch.setattr(stock, "_sello", lambda *args: "e" * 64)
    if alteracion == "sin seleccion":
        previo = s.backend
    orden = SimpleNamespace(iniciar_mutacion=Mock(), assert_owned=AsyncMock())
    lease = SimpleNamespace(assert_owned=AsyncMock())
    monkeypatch.setattr(binding, "_guard_orden_bajo_lease", AsyncMock(return_value=None))
    with port.vincular(stock.admitir(s.raiz, ID, PERFIL, "build")), pytest.raises(ValueError):
        await previo._bajo_reserva(s.raiz, ID, PERFIL, "preparar", lease, orden)
    s.backend.journal.begin_transaction.assert_not_awaited()
    orden.iniciar_mutacion.assert_not_called()


@pytest.mark.parametrize("caso", ["correcto", "invalido", "denegado", "sin loot", "sin permiso", "agente", "verificar"])
async def test_la_aprobacion_consume_solo_la_seleccion_preparada(caso, monkeypatch):
    llamadas = []

    class Motor:
        async def para_aprobacion(self, perfil):
            llamadas.append(("pre", perfil))
            if caso == "invalido":
                raise ValueError("otra carpeta")
            return ejecutar

        async def __call__(self, *, profile, fase):
            llamadas.append(("original", profile))
            return respuesta()

    def respuesta():
        return dict(
            success=True,
            message="",
            confirmed_terminal=True,
            terminality_unknown=False,
            terminal_state="confirmed",
            rollback_forbidden=False,
            artifact_verified=True,
            patch_inactive=True,
        )

    async def ejecutar(*, profile, fase):
        llamadas.append(("construir", profile))
        return respuesta()

    async def aprobar(perfil):
        llamadas.append(("aprobar", perfil))
        return "cancelada" if caso == "denegado" else None

    service = WryeBashPipelineService(
        stage6_options={"mode": "headless_experimental", "operator_opt_in": True, "profile": PERFIL},
        headless_backend=Motor(),
    )
    monkeypatch.setattr(service, "_stage_guard", AsyncMock(return_value="falta LOOT" if caso == "sin loot" else None))
    out = await service.ejecutar_fase_asistida(
        profile=PERFIL,
        fase="verificar" if caso == "verificar" else "preparar",
        aprobar_construccion=None if caso == "sin permiso" else aprobar,
        from_agent=caso == "agente",
    )
    secuencias = {
        "correcto": ["pre", "aprobar", "construir"],
        "invalido": ["pre"],
        "denegado": ["pre", "aprobar"],
        "sin loot": [],
        "sin permiso": [],
        "agente": [],
        "verificar": ["original"],
    }
    assert llamadas == [(k, PERFIL) for k in secuencias[caso]]
    assert out.get("build_success", False) == (caso in ("correcto", "verificar"))
    if caso == "invalido":
        assert out["reason"] == "Stage6PerfilNoPreparado"
        assert out["terminal_state"] == "not_started"
