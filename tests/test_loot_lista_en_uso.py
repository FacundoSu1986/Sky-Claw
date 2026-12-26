"""LOOT revisa los plugins de la lista que la corrida ordena, no los de otra que encontró antes.

El defecto: el resolver de load order devuelve la UNIÓN de orígenes con ``%LOCALAPPDATA%`` antes que el
perfil de MO2 (así el snapshot cubre todo lo que se podría reescribir). El preflight y la validación post-run
tomaban «el primer ``plugins.txt``» de esa unión: en cualquier PC donde Skyrim se abrió alguna vez fuera de
MO2 juzgaban esa lista vieja mientras LOOT ordenaba la del perfil. Un master faltante del perfil salía verde.

La propiedad: *la lista que se juzga la decide el modo de lanzamiento de la corrida; la unión es sólo para
cubrir (snapshot, rollback, permisos)*.

========================  =======================================================================
Cómo corre LOOT           Lista que se juzga
========================  =======================================================================
Dentro de MO2 (broker)    ``profiles/<perfil de la corrida>``. ``explicit_dir`` y el host no aplican:
                          el worker le pasa a LOOT el perfil como ``local_path``.
Standalone                ``explicit_dir`` si se declaró; si no, ``%LOCALAPPDATA%``; el perfil, sólo si
                          no hay otra.
========================  =======================================================================

``test_quien_consulta_la_union_esta_enumerado`` congela los consumidores: uno nuevo tiene que decidir si
necesita cubrir o juzgar.
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from sky_claw.app.core.models import LootExecutionParams
from sky_claw.app.db.journal import OperationJournal
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.local.loot.parser import LOOTResult
from sky_claw.local.mo2.brokered_loot import BrokeredLootRunner, VfsRequiredLootRunner
from sky_claw.local.mo2.load_order import LoadOrderFileResolver
from sky_claw.local.mo2.plugin_sources import OFFICIAL_MASTERS, PluginSources
from sky_claw.local.tools import loot_service
from sky_claw.local.tools.loot_service import LootSortingService
from sky_claw.local.validators.post_run import PostRunValidator
from sky_claw.local.validators.preflight import PreflightService
from sky_claw.local.validators.preflight_sensors import build_master_order_sensor, build_modlist_sensors
from tests._loot_witness import TESTIGO_FRESCO
from tests._perfil_mo2_sintetico import PERFIL, PerfilSintetico, crear_perfil, escribir_plugin

Fuentes = Callable[[], PluginSources]

#: Plugin sano que sólo figura en la lista del host.
VIEJO = "Viejo.esp"


@pytest.fixture
def host(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """``%LOCALAPPDATA%\\Skyrim Special Edition`` con un ``plugins.txt`` viejo (y sin ``loadorder.txt``)."""
    base = tmp_path / "LocalAppData"
    carpeta = base / "Skyrim Special Edition"
    carpeta.mkdir(parents=True)
    (carpeta / "plugins.txt").write_text(f"*{VIEJO}\n", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(base))
    return carpeta


@pytest.fixture
def armar(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, host: pathlib.Path
) -> Callable[..., PerfilSintetico]:
    """Perfil de MO2 y host con listas distintas; las dos sanas hasta que el test siembra un defecto."""

    def _armar(full: int = 3) -> PerfilSintetico:
        perfil = crear_perfil(tmp_path, full=full)
        # En disco pero en un mod apagado: la lista del host, juzgada, daría todo verde.
        perfil.agregar_mod("Mod viejo", (VIEJO,), light=False, habilitado=False)
        for variable in ("MO2_PATH", "MO2_MODS_PATH", "MO2_PROFILE"):
            monkeypatch.delenv(variable, raising=False)
        monkeypatch.setenv("SKYRIM_PATH", str(perfil.game))
        return perfil

    return _armar


# =============================================================================
# Modos de lanzamiento y sensores
# =============================================================================


def _brokered(perfil: PerfilSintetico) -> BrokeredLootRunner:
    return BrokeredLootRunner(
        broker=MagicMock(),
        instance_id="instancia-prueba",
        install_root=perfil.mo2,
        data_root=perfil.mo2,
        profile=PERFIL,
        game_data_dir=perfil.game / "Data",
        loot_exe=perfil.raiz / "LOOT" / "LOOT.exe",
        timeout=5,
        mutation_targets=lambda: (),
    )


#: Las tres formas de llegar a un LOOT dentro de MO2.
MODOS_VFS: dict[str, Callable[[PerfilSintetico], dict[str, Any]]] = {
    "runner_brokered": lambda perfil: {"loot_runner": _brokered(perfil)},
    "guardia_rearmable": lambda perfil: {
        "loot_runner": VfsRequiredLootRunner("Falta LOOT").rearmable(lambda _p: _brokered(perfil), perfil=PERFIL)
    },
    "broker_del_servicio": lambda _perfil: {"vfs_broker": MagicMock()},
}


def _servicio(perfil: PerfilSintetico, **modo: Any) -> LootSortingService:
    modo.setdefault("snapshot_manager", MagicMock())
    return LootSortingService(path_resolver=perfil.resolver(), **modo)


def _fuentes(servicio: LootSortingService) -> Fuentes:
    servicio._ensure_preflight()
    fuentes = servicio._sources_resolver
    assert fuentes is not None
    return fuentes


def _sembrar(perfil: PerfilSintetico, indice: int, **defecto: Any) -> None:
    escribir_plugin(perfil.mods / f"Mod {indice:04d}" / perfil.plugins[indice], **defecto)


async def _ve_masters(fuentes: Fuentes) -> bool:
    masters, _limites = build_modlist_sensors(fuentes)
    assert masters is not None
    return bool(masters())


async def _ve_limite(fuentes: Fuentes) -> bool:
    _masters, limites = build_modlist_sensors(fuentes)
    assert limites is not None
    return any(issue.severity == "critical" for issue in limites().issues)


async def _ve_orden(fuentes: Fuentes) -> bool:
    orden = build_master_order_sensor(fuentes)
    assert orden is not None
    return bool(orden())


async def _ve_header(fuentes: Fuentes) -> bool:
    return bool((await PostRunValidator(preflight=PreflightService(), plugin_sources=fuentes).run()).header_issues)


#: sensor -> (plugins full del perfil, defecto a sembrar, quién lo ve).
SENSORES: dict[str, tuple[int, Callable[[PerfilSintetico], None], Callable[[Fuentes], Awaitable[bool]]]] = {
    "masters": (3, lambda p: _sembrar(p, 0, masters=(*OFFICIAL_MASTERS, "NoInstalado.esm")), _ve_masters),
    "orden": (3, lambda p: _sembrar(p, 0, masters=(*OFFICIAL_MASTERS, p.plugins[2])), _ve_orden),
    "limite": (250, lambda _p: None, _ve_limite),
    "header": (3, lambda p: _sembrar(p, 0, form_version=43), _ve_header),
}


@pytest.mark.parametrize("modo", MODOS_VFS)
@pytest.mark.parametrize("sensor", SENSORES)
async def test_dentro_de_mo2_cada_sensor_ve_el_defecto_del_perfil(
    armar: Callable[..., PerfilSintetico], modo: str, sensor: str
) -> None:
    """El falso verde: el defecto está en el perfil y la lista del host está sana."""
    full, sembrar, ve_el_defecto = SENSORES[sensor]
    perfil = armar(full)
    sembrar(perfil)

    assert await ve_el_defecto(_fuentes(_servicio(perfil, **MODOS_VFS[modo](perfil))))


@pytest.mark.parametrize("modo", MODOS_VFS)
def test_dentro_de_mo2_los_activos_son_los_del_perfil(armar: Callable[..., PerfilSintetico], modo: str) -> None:
    perfil = armar()

    fuentes = _fuentes(_servicio(perfil, **MODOS_VFS[modo](perfil)))()

    assert fuentes.explicit_enabled_plugins == perfil.plugins
    assert VIEJO not in fuentes.ordered_plugins


def test_dentro_de_mo2_un_perfil_sin_lista_no_se_reemplaza_por_la_del_host(
    armar: Callable[..., PerfilSintetico],
) -> None:
    """Sin la lista del perfil no se da por buena la de otro."""
    perfil = armar()
    for nombre in ("plugins.txt", "loadorder.txt"):
        (perfil.dir_perfil / nombre).unlink()

    assert _fuentes(_servicio(perfil, loot_runner=_brokered(perfil)))().explicit_enabled_plugins == ()


def test_un_perfil_con_nombre_de_ruta_no_lee_nada(armar: Callable[..., PerfilSintetico]) -> None:
    perfil = armar()
    servicio = _servicio(perfil, loot_runner=_brokered(perfil), profile="../../LocalAppData")

    with patch.object(LootSortingService, "_build_permissions_check", return_value=None):
        assert _fuentes(servicio)().explicit_enabled_plugins == ()


# =============================================================================
# Standalone y ``explicit_dir``
# =============================================================================


def test_standalone_juzga_la_lista_del_host_que_loot_va_a_leer(armar: Callable[..., PerfilSintetico]) -> None:
    """Fuera de MO2 LOOT lee ``%LOCALAPPDATA%``, y el orden también sale de ahí.

    El host no tiene ``loadorder.txt``: antes se completaba con el del perfil y quedaba una pareja mezclada.
    """
    fuentes = _fuentes(_servicio(armar(), loot_runner=MagicMock()))()

    assert fuentes.explicit_enabled_plugins == (VIEJO,)
    assert fuentes.ordered_plugins == (VIEJO,)


@pytest.mark.parametrize("queda_el_orden", [False, True])
def test_standalone_sin_lista_en_el_host_cae_al_perfil(
    armar: Callable[..., PerfilSintetico], host: pathlib.Path, queda_el_orden: bool
) -> None:
    """Un ``loadorder.txt`` suelto en el host no alcanza: no dice qué está activo."""
    perfil = armar()
    (host / "plugins.txt").unlink()
    if queda_el_orden:
        (host / "loadorder.txt").write_text(f"{VIEJO}\n", encoding="utf-8")

    assert _fuentes(_servicio(perfil, loot_runner=MagicMock()))().explicit_enabled_plugins == perfil.plugins


@pytest.mark.parametrize("dentro_de_mo2", [True, False])
def test_explicit_dir_manda_solo_fuera_de_mo2(
    armar: Callable[..., PerfilSintetico], tmp_path: pathlib.Path, dentro_de_mo2: bool
) -> None:
    perfil = armar()
    declarado = tmp_path / "declarado"
    declarado.mkdir()
    (declarado / "plugins.txt").write_text("*Declarado.esp\n", encoding="utf-8")

    servicio = _servicio(
        perfil,
        loot_runner=_brokered(perfil) if dentro_de_mo2 else MagicMock(),
        load_order_resolver=LoadOrderFileResolver(explicit_dir=declarado, mo2_root=perfil.mo2, profile=PERFIL),
    )

    esperado = perfil.plugins if dentro_de_mo2 else ("Declarado.esp",)
    assert _fuentes(servicio)().explicit_enabled_plugins == esperado


# =============================================================================
# La corrida entera
# =============================================================================


class _LootEnMo2:
    """Runner del perfil: sólo sustituye al proceso de LOOT. ``for_profile`` lo declara dentro de MO2."""

    def __init__(self, perfil: PerfilSintetico, nombre: str = PERFIL, corridas: list[str] | None = None) -> None:
        self.perfil, self.nombre = perfil, nombre
        self.corridas: list[str] = [] if corridas is None else corridas
        self.game_data_dir = perfil.game / "Data"

    def for_profile(self, profile: str) -> _LootEnMo2:
        return _LootEnMo2(self.perfil, profile, self.corridas)

    def mutation_targets(self) -> tuple[pathlib.Path, ...]:
        return LoadOrderFileResolver(mo2_root=self.perfil.mo2, profile=self.nombre, solo_perfil=True).resolve().files

    async def sort(self, *, update_masterlist: bool = False) -> LOOTResult:
        self.corridas.append(self.nombre)
        return LOOTResult(return_code=0, execution_witness=TESTIGO_FRESCO)


def _otro_perfil(perfil: PerfilSintetico, nombre: str, plugins: tuple[str, ...]) -> None:
    """Segundo perfil de la MISMA instancia, con sus propios activos."""
    carpeta = perfil.mo2 / "profiles" / nombre
    carpeta.mkdir()
    carpeta.joinpath("modlist.txt").write_bytes((perfil.dir_perfil / "modlist.txt").read_bytes())
    carpeta.joinpath("plugins.txt").write_text("".join(f"*{p}\n" for p in plugins), encoding="utf-8")


async def _ordenar(perfil: PerfilSintetico, runner: Any, tmp_path: pathlib.Path, **params: Any) -> dict[str, Any]:
    snapshots = FileSnapshotManager(snapshot_dir=tmp_path / "snapshots")
    await snapshots.initialize()
    servicio = _servicio(perfil, loot_runner=runner, snapshot_manager=snapshots, profile=PERFIL)
    return await servicio.sort_load_order(LootExecutionParams(update_masterlist=False, **params))


async def test_un_master_faltante_del_perfil_bloquea_la_corrida(
    armar: Callable[..., PerfilSintetico], tmp_path: pathlib.Path
) -> None:
    perfil = armar()
    _sembrar(perfil, 0, masters=(*OFFICIAL_MASTERS, "NoInstalado.esm"))
    runner = _LootEnMo2(perfil)

    resultado = await _ordenar(perfil, runner, tmp_path)

    assert resultado["outcome"] == "fail", resultado
    masters = next(c for c in resultado["preflight"]["checks"] if c["name"] == "masters")
    assert masters["status"] == "red"
    assert any("NoInstalado.esm" in detalle for detalle in masters["details"])
    assert runner.corridas == []


async def test_sin_la_lista_del_perfil_loot_no_arranca(
    armar: Callable[..., PerfilSintetico], tmp_path: pathlib.Path
) -> None:
    """Sin ella los sensores sólo ven los masters oficiales y dan verde: lo que protege es el rechazo."""
    perfil = armar()
    for nombre in ("plugins.txt", "loadorder.txt"):
        (perfil.dir_perfil / nombre).unlink()
    runner = _LootEnMo2(perfil)

    resultado = await _ordenar(perfil, runner, tmp_path)

    assert resultado["outcome"] == "fail" and "plugins.txt" in resultado["message"], resultado
    assert VIEJO not in str(resultado)
    assert runner.corridas == []


async def test_una_lista_rota_del_host_no_bloquea_ni_ensucia_el_informe(
    armar: Callable[..., PerfilSintetico], host: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    """El falso rojo, la otra cara: el host lista un plugin que ya no existe."""
    perfil = armar()
    (host / "plugins.txt").write_text("*Desinstalado.esp\n", encoding="utf-8")
    runner = _LootEnMo2(perfil)

    resultado = await _ordenar(perfil, runner, tmp_path)

    assert resultado["success"], resultado
    assert runner.corridas == [PERFIL]
    assert "Desinstalado.esp" not in str(resultado)


async def test_el_post_run_revisa_los_headers_del_perfil(
    armar: Callable[..., PerfilSintetico], tmp_path: pathlib.Path
) -> None:
    perfil = armar()
    _sembrar(perfil, 1, form_version=43)

    resultado = await _ordenar(perfil, _LootEnMo2(perfil), tmp_path)

    assert resultado["success"], resultado
    assert [issue["plugin"] for issue in resultado["post_run"]["header_issues"]] == [perfil.plugins[1]]


async def test_se_juzga_el_perfil_de_la_corrida_y_no_el_de_la_sesion(
    armar: Callable[..., PerfilSintetico], tmp_path: pathlib.Path
) -> None:
    """El pedido puede nombrar otro perfil: el runner ordena ese, y ese es el que se revisa antes y después."""
    perfil = armar()
    _otro_perfil(perfil, "Otro", ("Con43.esp",))
    escribir_plugin(perfil.mods / "Mod 0000" / "Con43.esp", form_version=43)
    _otro_perfil(perfil, "Roto", ("Roto.esp",))
    escribir_plugin(perfil.mods / "Mod 0000" / "Roto.esp", masters=(*OFFICIAL_MASTERS, "NoInstalado.esm"))
    runner = _LootEnMo2(perfil)

    otro = await _ordenar(perfil, runner, tmp_path, profile_name="Otro")
    roto = await _ordenar(perfil, runner, tmp_path, profile_name="Roto")

    assert otro["success"], otro
    assert [issue["plugin"] for issue in otro["post_run"]["header_issues"]] == ["Con43.esp"]
    assert roto["outcome"] == "fail" and "NoInstalado.esm" in str(roto["preflight"])
    assert runner.corridas == ["Otro"]
    assert loot_service._PERFIL_DE_LA_CORRIDA.get() is None  # no le queda puesto al que venga después


async def test_un_perfil_pedido_sin_revisar_en_la_primera_corrida_se_revisa_igual(
    armar: Callable[..., PerfilSintetico], tmp_path: pathlib.Path
) -> None:
    """El preflight se arma una vez y decide ahí si hay fuentes: tiene que mirar el perfil del pedido."""
    perfil = armar()
    _otro_perfil(perfil, "Roto", ("Roto.esp",))
    escribir_plugin(perfil.mods / "Mod 0000" / "Roto.esp", masters=(*OFFICIAL_MASTERS, "NoInstalado.esm"))
    for nombre in ("plugins.txt", "loadorder.txt"):
        (perfil.dir_perfil / nombre).unlink()
    for oficial in (perfil.game / "Data").iterdir():
        oficial.unlink()
    runner = _LootEnMo2(perfil)

    resultado = await _ordenar(perfil, runner, tmp_path, profile_name="Roto")

    assert resultado["outcome"] == "fail" and "NoInstalado.esm" in str(resultado["preflight"])
    assert runner.corridas == []


async def test_standalone_el_diff_del_informe_sale_del_archivo_que_loot_reescribe(
    armar: Callable[..., PerfilSintetico], host: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    """``loadorder.txt`` tiene prioridad, pero el del perfil no es de esta corrida: el diff salía vacío."""
    perfil = armar()
    antes, despues = (VIEJO, perfil.plugins[0]), (perfil.plugins[0], VIEJO)
    (host / "plugins.txt").write_text("".join(f"*{p}\n" for p in antes), encoding="utf-8")

    async def ordenar_el_host(**_kwargs: Any) -> LOOTResult:
        (host / "plugins.txt").write_text("".join(f"*{p}\n" for p in despues), encoding="utf-8")
        return LOOTResult(return_code=0, execution_witness=TESTIGO_FRESCO)

    snapshots = FileSnapshotManager(snapshot_dir=tmp_path / "snapshots")
    await snapshots.initialize()
    journal = OperationJournal(tmp_path / "journal.db")
    await journal.open()
    try:
        servicio = _servicio(
            perfil, loot_runner=MagicMock(sort=ordenar_el_host), snapshot_manager=snapshots, journal=journal
        )
        with patch.object(servicio, "_ensure_preflight", return_value=None):
            resultado = await servicio.sort_load_order(update_masterlist=False)
        (tx,) = await journal.list_recent_transactions(limit=1)
        informes = [
            op.metadata
            for op in await journal.get_operations_by_transaction(tx.transaction_id)
            if op.metadata and op.metadata.get("kind") == "flight_report"
        ]
    finally:
        await journal.close()

    assert resultado["outcome"] == "changed", resultado
    assert informes[0]["load_order_diff"]["before"] == list(antes)
    assert informes[0]["load_order_diff"]["after"] == list(despues)


# =============================================================================
# La unión sigue cubriendo todo
# =============================================================================


def test_el_sensor_de_permisos_sigue_probando_el_host_y_el_perfil(
    armar: Callable[..., PerfilSintetico], host: pathlib.Path
) -> None:
    perfil = armar()
    servicio = _servicio(perfil, loot_runner=_brokered(perfil))

    with patch("sky_claw.local.validators.write_permissions.WritePermissionsChecker") as checker:
        permisos = servicio._build_permissions_check()
        assert permisos is not None
        permisos()

    assert set(checker.call_args.kwargs["targets"]) == {host.resolve(), perfil.dir_perfil.resolve()}


async def test_el_snapshot_de_un_loot_standalone_sigue_cubriendo_los_dos(
    armar: Callable[..., PerfilSintetico], host: pathlib.Path
) -> None:
    perfil = armar()
    runner = MagicMock()

    rutas = await _servicio(perfil, loot_runner=runner)._resolve_load_order_for_runner(runner)

    assert rutas.sources == ("localappdata", "mo2_profile")
    assert {ruta.parent for ruta in rutas.files} == {host.resolve(), perfil.dir_perfil.resolve()}


def test_quien_consulta_la_union_esta_enumerado() -> None:
    """Un consumidor nuevo de la unión decide acá si necesita CUBRIR o JUZGAR la lista en uso."""
    arbol = ast.parse(pathlib.Path(loot_service.__file__).read_text(encoding="utf-8"))
    consumidores = {
        metodo.name
        for clase in arbol.body
        if isinstance(clase, ast.ClassDef)
        for metodo in clase.body
        if isinstance(metodo, ast.FunctionDef | ast.AsyncFunctionDef)
        for nodo in ast.walk(metodo)
        if isinstance(nodo, ast.Attribute) and nodo.attr == "_ensure_load_order_resolver"
    }

    assert consumidores == {
        "_build_permissions_check",  # cubre: prueba escritura en todo lo que se podría reescribir
        "_resolve_load_order_for_runner",  # cubre: snapshot y rollback de un runner sin perfil propio
        "_load_order_en_uso",  # juzga: elige una sola carpeta, y sólo fuera de MO2
    }
