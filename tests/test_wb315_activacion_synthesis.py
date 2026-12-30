"""La aceptación de la entrada es una consulta bloqueada, nunca una corrida de etapa 7."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from sky_claw.app.core.event_bus import CoreEventBus
from sky_claw.app.core.path_resolver import PathResolutionService
from sky_claw.app.db.journal import StagingJournal
from sky_claw.app.db.locks import SnapshotTransactionLock
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local.tools import synthesis_service as servicio
from tests.test_wb315_activacion_transaccion import _prever
from tests.test_wb315_activacion_transaccion import calculada as calculada
from tests.test_wb315_activacion_transaccion import ingreso as ingreso
from tests.test_wb315_vigencia_lectura import _ordenar


def _grupo(nombre):
    return {
        "On": True,
        "Name": nombre,
        "Patchers": [
            {
                "$type": "Synthesis.Bethesda.Execution.Settings.GithubPatcherSettings, Synthesis.Bethesda.Execution",
                "ID": "id-" + nombre,
                "Nickname": "lector-" + nombre,
                "On": True,
                "RemoteRepoPath": "https://example.invalid/" + nombre,
            }
        ],
    }


@pytest.fixture
def entrada(calculada, monkeypatch):
    d = calculada
    for clave in ("SYNTHESIS_EXE", "SYNTHESIS_PIPELINE_SETTINGS", "SYNTHESIS_PROFILE_IDENTIFIER", "MO2_PROFILE"):
        monkeypatch.delenv(clave, raising=False)
    d.settings = d.control / "PipelineSettings.json"
    d.settings.write_text(
        json.dumps(
            {
                "Version": 2,
                "Profiles": [
                    {
                        "Nickname": d.perfil,
                        "ID": "perfil-pruebas",
                        "TargetRelease": "SkyrimSE",
                        "Groups": [_grupo("Synthesis"), _grupo("Otro grupo")],
                        "SplitIfMaxMastersExceeded": True,
                        "UpdateLoadOrderAfterRun": True,
                    }
                ],
                "WorkingDirectory": str(d.control),
            }
        ),
        encoding="utf-8",
    )

    def abrir(journal=d.grupo.journal, **opciones):
        resolver = PathResolutionService(
            PathValidator(roots=[d.raiz]), d.perfil, mo2_install_dir=d.mo, skyrim_install_dir=d.juego
        )
        return servicio.SynthesisPipelineService(
            lock_manager=d.grupo.lock_manager,
            snapshot_manager=d.grupo.snapshot_manager,
            journal=journal,
            path_resolver=resolver,
            event_bus=CoreEventBus(),
            synthesis_settings_path=d.settings,
            pipeline_config_path=d.control / "sin-pipeline-interno.json",
            **opciones,
        )

    d.abrir = abrir
    d.septima = abrir()
    return d


async def test_antes_rechazo_despues_y_reapertura_sin_ningun_runner(entrada):
    d = entrada
    ficha = await _prever(d)
    assert not (await d.activacion.responder(ficha, d.persona, False))["success"]
    negado = await d.septima.consultar_entrada_etapa6()
    assert not negado["success"] and negado["etapa6"] == "MISSING", negado
    ficha = await _prever(d)
    r = await d.activacion.responder(ficha, d.persona, True)
    assert r["success"]
    antes = d.a.ruta.read_bytes()

    for s in (d.septima, d.abrir()):
        lectura = await s.consultar_entrada_etapa6()

        assert lectura["success"] and lectura["etapa6"] == "COMMITTED_FRESH", lectura
        assert lectura["perfil"] == d.perfil and lectura["grupos"] == ["Synthesis", "Otro grupo"]
        assert lectura["sha256"] == ficha.sha256 and lectura["tx_activacion"] == r["tx_id"]
        assert lectura["tx_loot"] == d.sort and lectura["tx_calculo"] == d.tx_calculo
        assert lectura["ejecutable_disponible"] is False and lectura["motor_ejecutado"] is False
        assert s._synthesis_runner is None and not (d.control / "sin-pipeline-interno.json").exists()
        assert await d.grupo.lock_manager.get_lock_info(s.RESOURCE_ID) is None
        assert d.a.ruta.read_bytes() == antes and d.trabajos == [d.id]


async def test_el_sandbox_acredita_el_recibo_en_el_journal_real(entrada, tmp_path):
    """La vía predeterminada difiere su propio commit. Las tres operaciones previas ya son durables."""
    d = entrada
    r = await d.activacion.responder(await _prever(d), d.persona, True)
    assert r["success"]
    clon = tmp_path / "clon/overwrite"
    clon.mkdir(parents=True)
    s = d.abrir(StagingJournal(d.grupo.journal), output_path=clon)

    lectura = await s.consultar_entrada_etapa6()

    assert lectura["success"] and lectura["etapa6"] == "COMMITTED_FRESH", lectura
    assert lectura["tx_activacion"] == r["tx_id"] and lectura["tx_loot"] == d.sort
    assert lectura["tx_calculo"] == d.tx_calculo
    # Un sort nuevo se ve a través del mismo journal diferido y deja de acreditar la salida.
    await _ordenar(d.grupo.journal, d.mo, d.perfil)
    vencida = await s.consultar_entrada_etapa6()
    assert (vencida["success"], vencida["etapa6"]) == (False, "STALE"), vencida


@pytest.mark.parametrize(
    "motivo",
    [
        "sort",
        "recibo",
        "perfil",
        "settings",
        "salida",
        "desorden",
        "desactivar",
        "rollback de cálculo",
        "rollback de activación",
    ],
)
async def test_la_consulta_observa_cambios_bajo_el_lock_real(entrada, motivo, monkeypatch):
    d = entrada
    r = await d.activacion.responder(await _prever(d), d.persona, True)
    assert r["success"]
    s = d.septima
    original = SnapshotTransactionLock.__aenter__
    visto = []

    async def cambiar(self):
        lock = await original(self)
        await lock.assert_owned()
        recurso = await d.grupo.lock_manager.get_lock_info(s.RESOURCE_ID)
        visto.append(recurso.agent_id)
        if motivo == "sort":
            await _ordenar(d.grupo.journal, d.mo, d.perfil)
        elif motivo == "recibo":
            d.a.ruta.write_bytes(b"{}")
        elif motivo == "perfil":
            s._path_resolver._profile_name = "Otro"
        elif motivo == "settings":
            d.settings.write_text("{}", encoding="utf8")
        elif motivo == "salida":
            d.qt.destino.write_bytes(b"otro")
        elif motivo == "desorden":
            p = d.carpeta / "loadorder.txt"
            filas = p.read_bytes().splitlines(keepends=True)
            p.write_bytes(filas[-1] + b"".join(filas[:-1]))
        elif motivo == "desactivar":
            p = d.carpeta / "plugins.txt"
            p.write_bytes(p.read_bytes().replace(b"*Bashed", b"Bashed"))
        else:
            await d.grupo.journal.mark_transaction_rolled_back(
                d.tx_calculo if motivo == "rollback de cálculo" else r["tx_id"]
            )
        return lock

    monkeypatch.setattr(SnapshotTransactionLock, "__aenter__", cambiar)

    resultado = await s.consultar_entrada_etapa6()

    assert visto == [s.AGENT_ID] and resultado["etapa6"] != "COMMITTED_FRESH", resultado
    assert not resultado["success"] and resultado["motor_ejecutado"] is False
    assert await d.grupo.lock_manager.get_lock_info(s.RESOURCE_ID) is None


def test_produccion_y_consulta_pasan_por_el_mismo_guard_sin_ejecutar_pipeline():
    raiz = ast.parse(Path(servicio.__file__).read_text(encoding="utf-8"))
    for nombre in ("execute_pipeline", "consultar_entrada_etapa6"):
        funcion = next(n for n in ast.walk(raiz) if isinstance(n, ast.AsyncFunctionDef) and n.name == nombre)
        (bloque,) = [
            n
            for n in ast.walk(funcion)
            if isinstance(n, ast.AsyncWith)
            and any(ast.unparse(i.context_expr).startswith("SnapshotTransactionLock(") for i in n.items)
        ]
        (llamada,) = [
            n
            for n in ast.walk(bloque)
            if isinstance(n, ast.Call) and ast.unparse(n.func) == "self._entrada_bajo_bloqueo"
        ]
        assert ast.unparse(llamada.args[0]) == ast.unparse(bloque.items[0].optional_vars)
        assert any(kw.arg == "mods_dir_esperado" for kw in llamada.keywords)
        if nombre == "consultar_entrada_etapa6":
            for n in ast.walk(funcion):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
                    assert n.func.attr not in {
                        "execute_pipeline",
                        "run",
                        "begin_transaction",
                        "create_snapshot",
                        "_ensure_synthesis_runner",
                    }


def _seleccionar_grupo(d, nombre):
    contenido = json.loads(d.settings.read_text(encoding="utf8"))
    contenido["Profiles"][0]["Groups"][1] = _grupo(nombre)
    d.settings.write_text(json.dumps(contenido), encoding="utf8")


@pytest.mark.parametrize("cambio", ["Norte", "Bashed Patch, 0", "overwrite"])
async def test_entrada_real_rechaza_una_sombra_o_un_grupo_de_salida_en_conflicto(entrada, cambio):
    d = entrada
    assert (await d.activacion.responder(await _prever(d), d.persona, True))["success"]
    assert (await d.septima.consultar_entrada_etapa6())["etapa6"] == "COMMITTED_FRESH"
    previa = d.a.ruta.read_bytes()
    if cambio == "overwrite":
        (d.mo / "overwrite/Norte.esp").write_bytes(b"otro proveedor")
    else:
        _seleccionar_grupo(d, cambio)

    observado = await d.abrir().consultar_entrada_etapa6()

    assert (observado["success"], observado["etapa6"]) == (False, "STALE"), observado
    assert not observado["motor_ejecutado"] and previa == d.a.ruta.read_bytes()


@pytest.mark.parametrize("cambio", ["Norte", "Bashed Patch, 0"])
async def test_previa_y_permiso_no_admiten_la_colision_de_un_grupo(entrada, cambio):
    d = entrada
    ficha = await _prever(d)
    _seleccionar_grupo(d, cambio)

    rechazado = await d.activacion.responder(ficha, d.persona, True)

    assert not rechazado["success"] and rechazado["tx_id"] is None
    with pytest.raises(ValueError, match="posterior"):
        await _prever(d)
    assert not d.qt.destino.exists() and d.a.disponible_wb315(d.clave)
    assert d.trabajos == [d.id] and d.septima._synthesis_runner is None


async def test_cambiar_los_grupos_de_la_previa_exige_otra_pregunta(entrada):
    d = entrada
    ficha = await _prever(d)
    _seleccionar_grupo(d, "Grupo nuevo")

    respuesta = await d.activacion.responder(ficha, d.persona, True)

    assert not respuesta["success"] and respuesta["tx_id"] is None
    assert not d.qt.destino.exists() and d.a.disponible_wb315(d.clave)
    assert not (await d.activacion.responder(ficha, d.persona, True))["success"]
    comprobada = await _prever(d)
    assert comprobada is not ficha and comprobada.sha256 == ficha.sha256
