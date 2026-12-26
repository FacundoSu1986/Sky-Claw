"""Cada arranque muestra los mods que hay en MO2, responda Nexus o no.

Propiedad: *la lista de mods sale de MO2; Nexus sólo la completa*. Antes el arranque esperaba a Nexus y no guardaba los
mods que fallaban. Y como la lista sólo se leía con la base vacía, lo que se instalaba, apagaba o quitaba después en MO2
no se veía nunca.
"""

from __future__ import annotations

import argparse
import asyncio
import pathlib
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from sky_claw import app_context as app_context_mod
from sky_claw.app.agent.tools.db_tools import install_mod
from sky_claw.app.gui import _bootloader
from sky_claw.app.gui.state.reactive_store import ReactiveStore
from sky_claw.app.scraper.masterlist import MasterlistClient, MasterlistHTTPError
from sky_claw.app_context import AppContext
from sky_claw.config import Config
from sky_claw.local import auto_detect as auto_detect_mod

#: Carpeta del mod → (ID de Nexus, activo en MO2).
_MODS = {"SkyUI": (12604, True), "Static Mesh Improvement Mod": (659, True), "Un mod apagado": (3038, False)}
#: Lo que MO2 guardó en ``version``: cuatro números, un decimal y uno que no la tiene.
_VERSION_EN_MO2 = {"SkyUI": "5.2.0.0", "Static Mesh Improvement Mod": "f2.08", "Un mod apagado": ""}
_VERSIONES_INSTALADAS = {12604: "5.2", 659: "2.08", 3038: ""}
_IDENTIDAD_LOCAL = {(modid, nombre, activo) for nombre, (modid, activo) in _MODS.items()}

_FetchModInfo = Callable[..., Awaitable[dict[str, Any]]]


@pytest.fixture
def mo2_con_mods_en_otra_carpeta(tmp_path: pathlib.Path) -> pathlib.Path:
    mods_dir = tmp_path / "otro disco" / "mods"
    for nombre, (modid, _activo) in _MODS.items():
        (mods_dir / nombre).mkdir(parents=True)
        (mods_dir / nombre / "meta.ini").write_text(
            f"[General]\nmodid={modid}\nversion={_VERSION_EN_MO2[nombre]}\n", encoding="utf-8"
        )
    mo2 = tmp_path / "mo2"
    (mo2 / "profiles" / "Default").mkdir(parents=True)
    (mo2 / "ModOrganizer.ini").write_text(f"[Settings]\nmod_directory={mods_dir.as_posix()}\n", encoding="utf-8")
    (mo2 / "profiles" / "Default" / "modlist.txt").write_text(
        "".join(f"{'+' if activo else '-'}{nombre}\n" for nombre, (_modid, activo) in _MODS.items()), encoding="utf-8"
    )
    return mo2


@pytest.fixture
def arrancar(tmp_path: pathlib.Path, mo2_con_mods_en_otra_carpeta: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    """Arranca un ``AppContext`` real; ``fetch`` hace de Nexus."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata_vacio"))
    monkeypatch.setattr(auto_detect_mod, "default_storage_root", lambda: tmp_path / "frozen-runtime")
    config_toml = tmp_path / "config.toml"
    config_toml.write_text("")
    args = argparse.Namespace(
        db_path=tmp_path / "test.db",
        mo2_root=mo2_con_mods_en_otra_carpeta,
        loot_exe=pathlib.Path("loot.exe"),
        operator_chat_id=None,
        staging_dir=tmp_path / "descargas",
        provider=None,
        xedit_exe=None,
        install_dir=tmp_path / "tools",
    )

    @asynccontextmanager
    async def _arrancar(fetch: _FetchModInfo, *, nexus_api_key: str | None = "clave") -> AsyncIterator[AppContext]:
        with (
            patch.object(Config, "DEFAULT_CONFIG_FILE", config_toml),
            patch.object(app_context_mod.AutoDetector, "find_skyrim", AsyncMock(return_value=None)),
            patch.object(MasterlistClient, "fetch_mod_info", side_effect=fetch),
            patch("keyring.get_password", side_effect=lambda _svc, key: {"nexus_api_key": nexus_api_key}.get(key)),
            patch("keyring.set_password"),
        ):
            ctx = AppContext(args)
            await ctx.start_minimal()
            try:
                await ctx.start_full()
                yield ctx
            finally:
                await ctx.stop()

    return _arrancar


async def _registrados(ctx: AppContext) -> set[tuple[int, str, bool]]:
    return {(m["nexus_id"], m["name"], m["enabled_in_vfs"]) for m in await ctx.registry.search_mods("")}


async def _versiones(ctx: AppContext) -> dict[int, str]:
    return {m["nexus_id"]: m["version"] for m in await ctx.registry.search_mods("")}


def _en_nexus(mod_id: int) -> dict[str, Any]:
    return {
        "mod_id": mod_id,
        "name": f"Título en Nexus {mod_id}",
        "version": "9.9",
        "author": "autor",
        "category_id": 42,
    }


async def _completados(ctx: AppContext) -> set[int]:
    """Los mods que ya tienen los datos de Nexus."""
    ids = {modid for modid, _activo in _MODS.values()}
    return {i for i in ids if (fila := await ctx.registry.get_mod(i)) is not None and fila["author"] == "autor"}


async def _esperar_a_nexus(ctx: AppContext) -> None:
    pendientes = [t for t in ctx._background_tasks if t.get_name() == "completar-mods-con-nexus"]
    assert len(pendientes) == 1
    await asyncio.wait_for(asyncio.gather(*pendientes, return_exceptions=True), timeout=30)


async def test_el_arranque_no_espera_a_nexus_y_despues_completa_los_datos(arrancar) -> None:
    nexus_responde = asyncio.Event()

    async def fetch(mod_id: int, _session: object, **_: object) -> dict[str, Any]:
        await nexus_responde.wait()
        return _en_nexus(mod_id)

    async with arrancar(fetch) as ctx:
        assert await _registrados(ctx) == _IDENTIDAD_LOCAL
        assert ctx.completando_mods
        assert await _completados(ctx) == set()

        nexus_responde.set()
        await _esperar_a_nexus(ctx)
        assert not ctx.completando_mods

        # Los nombres siguen siendo los de las carpetas: con ellos actúan los botones del panel y el agente.
        assert await _registrados(ctx) == _IDENTIDAD_LOCAL
        assert await _completados(ctx) == {12604, 659, 3038}
        # La versión es la instalada: con la última de Nexus, un mod viejo pasaba por actualizado.
        assert await _versiones(ctx) == _VERSIONES_INSTALADAS


@pytest.mark.parametrize("responde", [{12604}, set()], ids=["a-medias", "caido-del-todo"])
async def test_los_mods_que_nexus_no_devuelve_siguen_en_la_lista(arrancar, responde: set[int]) -> None:
    async def fetch(mod_id: int, _session: object, **_: object) -> dict[str, Any]:
        if mod_id in responde:
            return _en_nexus(mod_id)
        raise MasterlistHTTPError(status=404, mod_id=mod_id, body="no está")

    async with arrancar(fetch) as ctx:
        await _esperar_a_nexus(ctx)

        assert await _registrados(ctx) == _IDENTIDAD_LOCAL
        assert await _completados(ctx) == responde
        assert await _versiones(ctx) == _VERSIONES_INSTALADAS


async def test_nexus_no_pisa_la_version_que_registro_el_agente(arrancar) -> None:
    """Completar los datos tarda minutos, y mientras tanto el chat ya funciona."""
    nexus_responde = asyncio.Event()

    async def fetch(mod_id: int, _session: object, **_: object) -> dict[str, Any]:
        await nexus_responde.wait()
        return _en_nexus(mod_id)

    async with arrancar(fetch) as ctx:
        await install_mod(ctx.registry, 12604, "1.2.3")
        await install_mod(ctx.registry, 3038, "0.5")
        nexus_responde.set()
        await _esperar_a_nexus(ctx)
        assert await _versiones(ctx) == {12604: "1.2.3", 659: "2.08", 3038: "0.5"}

    async with arrancar(fetch) as ctx:
        # Lo que está instalado lo dice MO2; donde no lo sabe, queda lo registrado.
        assert await _versiones(ctx) == {12604: "5.2", 659: "2.08", 3038: "0.5"}


async def test_cerrar_mientras_nexus_responde_no_cuelga_y_el_proximo_arranque_completa_lo_que_falta(arrancar) -> None:
    pidiendo = asyncio.Event()

    async def fetch(mod_id: int, _session: object, **_: object) -> dict[str, Any]:
        pidiendo.set()
        await asyncio.Event().wait()
        raise AssertionError("Nexus no llega a responder")

    async with arrancar(fetch) as ctx:
        await asyncio.wait_for(pidiendo.wait(), timeout=30)
        await ctx.registry.upsert_mods_batch([(12604, "SkyUI", "5.2", "autor", "42", "", True, True)])

    pedidos: list[int] = []

    async def nexus_vuelve(mod_id: int, _session: object, **_: object) -> dict[str, Any]:
        pedidos.append(mod_id)
        return _en_nexus(mod_id)

    async with arrancar(nexus_vuelve) as ctx:
        await _esperar_a_nexus(ctx)
        assert await _registrados(ctx) == _IDENTIDAD_LOCAL
        assert await _completados(ctx) == {12604, 659, 3038}
    # Sólo los que quedaron sin datos: volver a pedir la lista entera gastaría el cupo de Nexus en cada arranque.
    assert sorted(pedidos) == [659, 3038]

    async with arrancar(nexus_vuelve) as ctx:
        assert not [t for t in ctx._background_tasks if t.get_name() == "completar-mods-con-nexus"]


async def test_cada_arranque_pone_la_lista_al_dia_con_mo2(
    arrancar, mo2_con_mods_en_otra_carpeta: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    pedidos: list[int] = []

    async def fetch(mod_id: int, _session: object, **_: object) -> dict[str, Any]:
        pedidos.append(mod_id)
        return _en_nexus(mod_id)

    async with arrancar(fetch) as ctx:
        await _esperar_a_nexus(ctx)
    pedidos.clear()

    mods_dir = tmp_path / "otro disco" / "mods"
    (mods_dir / "Nuevo").mkdir()
    (mods_dir / "Nuevo" / "meta.ini").write_text("[General]\nmodid=200\nversion=1.4.0.0\n", encoding="utf-8")
    (mods_dir / "SkyUI" / "meta.ini").write_text("[General]\nmodid=12604\nversion=5.3.0.0\n", encoding="utf-8")
    (mo2_con_mods_en_otra_carpeta / "profiles" / "Default" / "modlist.txt").write_text(
        "+Nuevo\n+Mis texturas\n-ARMADURAS_separator\n-SkyUI\n+Un mod apagado\n", encoding="utf-8"
    )

    async with arrancar(fetch) as ctx:
        await _esperar_a_nexus(ctx)
        en_mo2 = [m for m in await ctx.registry.search_mods("") if m["installed"]]

    assert {(m["nexus_id"], m["name"], m["enabled_in_vfs"], m["version"]) for m in en_mo2} == {
        (200, "Nuevo", True, "1.4"),
        (None, "Mis texturas", True, ""),
        (12604, "SkyUI", False, "5.3"),
        (3038, "Un mod apagado", True, ""),
    }
    # Ni por los que ya tienen datos, ni por el que no es de Nexus, ni por el que ya no está.
    assert pedidos == [200]


async def test_una_base_que_tenia_la_version_de_nexus_pasa_a_la_instalada(arrancar) -> None:
    """Las versiones anteriores guardaban la última de Nexus, y «Buscar actualizaciones» decía que no había nada."""

    async def fetch(mod_id: int, _session: object, **_: object) -> dict[str, Any]:
        return _en_nexus(mod_id)

    async with arrancar(fetch) as ctx:
        await _esperar_a_nexus(ctx)
        await ctx.registry.upsert_mod(nexus_id=12604, name="SkyUI", version="9.9", author="autor", category="42")

    async with arrancar(fetch) as ctx:
        assert (await _versiones(ctx))[12604] == "5.2"
        pendientes = await ctx.sync_engine.detect_pending_updates(ctx.network.session)

    assert {(u["name"], u["local_version"], u["nexus_version"]) for u in pendientes.updates} == {
        ("SkyUI", "5.2", "9.9"),
        ("Static Mesh Improvement Mod", "2.08", "9.9"),
    }
    assert pendientes.unknown == ["Un mod apagado"]


async def test_si_no_se_puede_leer_la_lista_queda_la_que_habia(
    arrancar, mo2_con_mods_en_otra_carpeta: pathlib.Path
) -> None:
    async def fetch(mod_id: int, _session: object, **_: object) -> dict[str, Any]:
        return _en_nexus(mod_id)

    async with arrancar(fetch) as ctx:
        await _esperar_a_nexus(ctx)
    (mo2_con_mods_en_otra_carpeta / "profiles" / "Default" / "modlist.txt").unlink()

    async with arrancar(fetch) as ctx:
        assert await _registrados(ctx) == _IDENTIDAD_LOCAL
        assert all(m["installed"] for m in await ctx.registry.search_mods(""))


async def test_sin_clave_de_nexus_no_se_consulta_nada(arrancar) -> None:
    async def fetch(mod_id: int, _session: object, **_: object) -> dict[str, Any]:
        raise AssertionError("sin clave no se consulta a Nexus")

    async with arrancar(fetch, nexus_api_key=None) as ctx:
        assert await _registrados(ctx) == _IDENTIDAD_LOCAL
        assert not [t for t in ctx._background_tasks if t.get_name() == "completar-mods-con-nexus"]


class _ActiveMods:
    def __init__(self) -> None:
        self.valores: list[int] = []

    def set(self, valor: int) -> None:
        self.valores.append(valor)


async def _publicar(
    monkeypatch: pytest.MonkeyPatch, lecturas: list[tuple[bool, list[dict[str, Any]]]]
) -> tuple[list[int], list[list[dict[str, Any]]]]:
    """Corre el ciclo que alimenta al panel, una vuelta por lectura: (¿Nexus sigue completando?, lo que hay en la base).

    Devuelve los valores de «MODS ACTIVOS» y las listas que redibujaron la página.
    """
    ctx = SimpleNamespace(registry=AsyncMock(search_mods=AsyncMock(side_effect=[mods for _, mods in lecturas])))
    completando = iter([completa for completa, _ in lecturas])
    store = ReactiveStore()
    redibujadas: list[list[dict[str, Any]]] = []
    store.subscribe("mods_list", lambda: redibujadas.append(store.get("mods_list")))
    activos = _ActiveMods()
    vueltas = iter(range(len(lecturas) - 1))
    ctx.completando_mods = next(completando)

    async def _pausa(_segundos: float) -> None:
        if next(vueltas, None) is None:
            raise asyncio.CancelledError
        ctx.completando_mods = next(completando)

    monkeypatch.setattr(_bootloader, "get_state", lambda: SimpleNamespace(active_mods=activos))
    monkeypatch.setattr("sky_claw.app.gui.state.get_store", lambda: store)
    monkeypatch.setattr(_bootloader.asyncio, "sleep", _pausa)
    await _bootloader._gui_mod_update_loop(ctx)  # type: ignore[arg-type]
    return activos.valores, redibujadas


def _en_la_base(**versiones: str) -> list[dict[str, Any]]:
    return [
        {
            "name": nombre,
            "nexus_id": modid,
            "installed": True,
            "enabled_in_vfs": activo,
            "version": versiones.get(nombre, ""),
        }
        for nombre, (modid, activo) in _MODS.items()
    ]


async def test_mods_activos_no_cuenta_los_apagados(monkeypatch: pytest.MonkeyPatch) -> None:
    """La placa dice «MODS ACTIVOS»: los apagados están en la lista, no en ese número."""
    activos, listas = await _publicar(monkeypatch, [(False, _en_la_base())])

    assert activos == [2]
    assert listas == [_en_la_base()]


async def test_el_panel_no_muestra_los_que_ya_no_estan_en_mo2(monkeypatch: pytest.MonkeyPatch) -> None:
    """La base los recuerda por si vuelven, pero en MO2 no hay nada que prender ni apagar."""
    quitado = {"name": "Quitado", "nexus_id": 1, "installed": False, "enabled_in_vfs": False, "version": "1.0"}

    activos, listas = await _publicar(monkeypatch, [(False, [*_en_la_base(), quitado])])

    assert activos == [2]
    assert listas == [_en_la_base()]


async def test_mientras_nexus_completa_datos_no_se_redibuja_la_pagina(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cada lista nueva redibuja la página entera y borra lo que el usuario está escribiendo.

    Los datos de Nexus llegan de a tandas durante minutos: se muestran juntos al terminar.
    """
    a_medias = _en_la_base(SkyUI="5.2")
    completa = _en_la_base(SkyUI="5.2", **{"Un mod apagado": "1.1"})

    _, listas = await _publicar(monkeypatch, [(True, _en_la_base()), (True, a_medias), (False, completa)])

    assert listas == [_en_la_base(), completa]


async def test_un_mod_que_cambia_se_ve_aunque_nexus_siga_completando(monkeypatch: pytest.MonkeyPatch) -> None:
    sin_uno = _en_la_base()[1:]

    _, listas = await _publicar(monkeypatch, [(True, _en_la_base()), (True, sin_uno)])

    assert listas == [_en_la_base(), sin_uno]
