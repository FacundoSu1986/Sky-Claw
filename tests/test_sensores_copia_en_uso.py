"""Los sensores leen la copia del plugin que el juego carga, no la primera por orden alfabético.

El defecto: ``PluginSources.plugin_dirs`` trae todas las carpetas de ``mods/``, también las
deshabilitadas, ordenadas por nombre. Con dos copias de un plugin, masters faltantes, orden de masters
y versión de header podían leer la que el juego no usa: falso verde si la sana era la deshabilitada,
falso rojo al revés. #1243 lo corrigió para el límite de 254 plugins; estos eran los hermanos.

La propiedad: *el resultado de un sensor depende de la copia en uso, no de qué otras haya en disco*.
Por eso se cruza cada sensor (``SENSORES``) con cada forma productiva de armar las fuentes (``FUENTES``):
LOOT arma las suyas aparte, distintas dentro y fuera de MO2, y es el único que corre la validación post-run.
"""

from __future__ import annotations

import ast
import asyncio
import pathlib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from unittest.mock import MagicMock

import pytest

from sky_claw.local.mo2.plugin_sources import OFFICIAL_MASTERS, PluginSources
from sky_claw.local.tools.loot_service import LootSortingService
from sky_claw.local.validators.post_run import PostRunValidator
from sky_claw.local.validators.preflight import PreflightService
from sky_claw.local.validators.preflight_sensors import (
    build_master_order_sensor,
    build_mo2_profile_sources_resolver,
    build_modlist_sensors,
)
from tests._perfil_mo2_sintetico import PERFIL, PerfilSintetico, crear_perfil

RAIZ = pathlib.Path(__file__).resolve().parents[1]

PLUGIN, POSTERIOR = "Mod.esp", "Posterior.esp"

Resolver = Callable[[], PluginSources]


# =============================================================================
# Las formas productivas de armar las fuentes
# =============================================================================


def _fuentes_del_perfil(perfil: PerfilSintetico, _monkeypatch: pytest.MonkeyPatch) -> Resolver:
    """Wrye Bash, Synthesis y DynDOLOD: ``plugins.txt`` sale del perfil de MO2."""
    resolver = build_mo2_profile_sources_resolver(game=perfil.game, mo2=perfil.mo2, profile=PERFIL)
    assert resolver is not None
    return resolver


class _RunnerPorPerfil:
    """Runner que liga el perfil, como los que corren LOOT dentro de MO2."""

    def for_profile(self, _perfil: str) -> _RunnerPorPerfil:
        return self


def _fuentes_de_loot_en_mo2(perfil: PerfilSintetico, monkeypatch: pytest.MonkeyPatch) -> Resolver:
    """La lista sale del perfil, con su ``modlist.txt`` al lado."""
    return _fuentes_de_loot(perfil, monkeypatch, _RunnerPorPerfil())


def _fuentes_de_loot_fuera_de_mo2(perfil: PerfilSintetico, monkeypatch: pytest.MonkeyPatch) -> Resolver:
    """La lista sale de ``%LOCALAPPDATA%``, donde no hay ``modlist.txt``: hay que buscarlo en el perfil."""
    return _fuentes_de_loot(perfil, monkeypatch, MagicMock())


def _fuentes_de_loot(perfil: PerfilSintetico, monkeypatch: pytest.MonkeyPatch, runner: object) -> Resolver:
    """Servicio de LOOT con *runner* y la misma lista en ``%LOCALAPPDATA%`` y en el perfil."""
    local_app_data = perfil.raiz / "LocalAppData"
    del_juego = local_app_data / "Skyrim Special Edition"
    del_juego.mkdir(parents=True)
    for nombre in ("plugins.txt", "loadorder.txt"):
        (del_juego / nombre).write_bytes((perfil.dir_perfil / nombre).read_bytes())
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    for variable in ("MO2_PATH", "MO2_MODS_PATH"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("SKYRIM_PATH", str(perfil.game))
    servicio = LootSortingService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        path_resolver=perfil.resolver(),
        loot_runner=runner,
    )
    servicio._ensure_preflight()
    assert servicio._sources_resolver is not None
    return servicio._sources_resolver


FUENTES: dict[str, Callable[[PerfilSintetico, pytest.MonkeyPatch], Resolver]] = {
    "perfil_mo2": _fuentes_del_perfil,
    "loot_en_mo2": _fuentes_de_loot_en_mo2,
    "loot_fuera_de_mo2": _fuentes_de_loot_fuera_de_mo2,
}


# =============================================================================
# Los tres sensores, con una copia sana y una rota de cada uno
# =============================================================================


@dataclass(frozen=True)
class Copia:
    """Lo que declara el header de una copia de ``PLUGIN``."""

    masters: tuple[str, ...] = OFFICIAL_MASTERS
    form_version: int = 44


def _problemas_de_masters(fuentes: Resolver) -> int:
    masters, _limites = build_modlist_sensors(fuentes)
    assert masters is not None
    return len(masters())


def _problemas_de_orden(fuentes: Resolver) -> int:
    orden = build_master_order_sensor(fuentes)
    assert orden is not None
    return len(orden())


def _problemas_de_header(fuentes: Resolver) -> int:
    informe = asyncio.run(PostRunValidator(preflight=PreflightService(), plugin_sources=fuentes).run())
    assert informe.headers_checked is True
    return len(informe.header_issues)


SANA = Copia()
SENSORES: dict[str, tuple[Callable[[Resolver], int], Copia]] = {
    "masters_faltantes": (_problemas_de_masters, Copia(masters=("NoInstalado.esm",))),
    "orden_de_masters": (_problemas_de_orden, Copia(masters=(POSTERIOR,))),
    "version_de_header": (_problemas_de_header, Copia(form_version=43)),
}

cada_sensor = pytest.mark.parametrize("sensor", SENSORES)
cada_fuente = pytest.mark.parametrize("fuentes", FUENTES)


def _perfil_con(tmp_path: pathlib.Path, *copias: tuple[str, Copia, bool]) -> PerfilSintetico:
    """Perfil con ``PLUGIN`` y ``POSTERIOR`` activos; *copias* de menor a mayor prioridad."""
    perfil = crear_perfil(tmp_path / "perfil", sin_plugin=1)
    perfil.agregar_mod("Base", (POSTERIOR,), habilitado=True)
    for carpeta, copia, habilitado in copias:
        perfil.agregar_mod(
            carpeta, (PLUGIN,), habilitado=habilitado, masters=copia.masters, form_version=copia.form_version
        )
    perfil.reescribir_plugins_txt((PLUGIN, POSTERIOR))
    return perfil


@cada_fuente
@cada_sensor
@pytest.mark.parametrize("en_uso", ["sana", "rota"])
def test_una_copia_deshabilitada_no_cambia_el_resultado(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, sensor: str, fuentes: str, en_uso: str
) -> None:
    """Con la rota en uso, el falso verde; con la sana en uso, el falso rojo.

    ``AAA`` pone a la deshabilitada primera en orden alfabético, que era como se elegía la copia.
    """
    contar, rota = SENSORES[sensor]
    usada, sin_usar = (SANA, rota) if en_uso == "sana" else (rota, SANA)
    perfil = _perfil_con(tmp_path, ("En uso", usada, True), ("AAA sin usar", sin_usar, False))

    assert contar(FUENTES[fuentes](perfil, monkeypatch)) == (0 if en_uso == "sana" else 1)


@cada_fuente
@cada_sensor
@pytest.mark.parametrize("en_uso", ["sana", "rota"])
@pytest.mark.parametrize(("pierde", "gana"), [("AAA", "zzz"), ("zzz", "AAA")])
def test_entre_dos_copias_habilitadas_manda_la_de_mayor_prioridad(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    sensor: str,
    fuentes: str,
    en_uso: str,
    pierde: str,
    gana: str,
) -> None:
    contar, rota = SENSORES[sensor]
    usada, tapada = (SANA, rota) if en_uso == "sana" else (rota, SANA)
    perfil = _perfil_con(tmp_path, (pierde, tapada, True), (gana, usada, True))

    assert contar(FUENTES[fuentes](perfil, monkeypatch)) == (0 if en_uso == "sana" else 1)


@cada_fuente
def test_toda_fuente_conoce_las_mismas_capas(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, fuentes: str
) -> None:
    """Cubre también a los sensores que ya leían las capas (el límite de #1243): en LOOT quedaban en ``None``."""
    perfil = _perfil_con(tmp_path, ("En uso", SANA, True), ("AAA sin usar", SANA, False))

    assert FUENTES[fuentes](perfil, monkeypatch)().capas_del_perfil == (
        perfil.mo2 / "overwrite",
        perfil.mods / "En uso",
        perfil.mods / "Base",
        perfil.mods / "Assets 0000",
        perfil.game / "Data",
    )


@cada_sensor
def test_sin_modlist_los_sensores_siguen_avisando(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, sensor: str
) -> None:
    """Sin ``modlist.txt`` no se sabe qué copia gana, pero callar taparía los problemas que sí se ven.

    Se busca en todas las carpetas, como antes: con una sola copia (lo común) el resultado es exacto.
    """
    contar, rota = SENSORES[sensor]
    perfil = _perfil_con(tmp_path, ("En uso", rota, True))
    (perfil.dir_perfil / "modlist.txt").unlink()
    fuentes = _fuentes_del_perfil(perfil, monkeypatch)

    assert fuentes().capas_del_perfil is None
    assert contar(fuentes) == 1


# =============================================================================
# Lo que lee el usuario
# =============================================================================


def test_un_master_en_un_mod_deshabilitado_falta_y_el_texto_dice_que_lo_actives(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El juego no lo ve, así que falta. Pero decir «no está instalado» mandaría a bajarlo de nuevo."""
    perfil = _perfil_con(tmp_path, ("En uso", Copia(masters=("Biblioteca.esm",)), True))
    perfil.agregar_mod("Biblioteca", ("Biblioteca.esm",), habilitado=False, masters=())
    masters, _limites = build_modlist_sensors(_fuentes_del_perfil(perfil, monkeypatch))
    assert masters is not None

    (aviso,) = masters()

    assert (aviso.plugin, aviso.master, aviso.kind, aviso.severity) == (PLUGIN, "Biblioteca.esm", "missing", "critical")
    assert "no está instalado" not in aviso.remediation
    assert "activá" in aviso.remediation and "MO2" in aviso.remediation


def test_un_plugin_que_solo_esta_en_un_mod_deshabilitado_no_se_da_por_borrado(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    perfil = _perfil_con(tmp_path, ("Sin usar", SANA, False))
    masters, _limites = build_modlist_sensors(_fuentes_del_perfil(perfil, monkeypatch))
    assert masters is not None

    (aviso,) = masters()

    assert (aviso.plugin, aviso.kind, aviso.severity) == (PLUGIN, "plugin_not_found", "warning")
    assert "no existe en disco" not in aviso.remediation
    assert "activá" in aviso.remediation and "MO2" in aviso.remediation


# =============================================================================
# Anclas: quién puede leer `plugin_dirs` y quién arma las fuentes
# =============================================================================


def _por_funcion(contar: Callable[[ast.AST], bool]) -> Counter[tuple[str, str]]:
    """``(archivo, función contenedora)`` → nodos de ``sky_claw/`` que cumplen *contar*."""
    hallados: Counter[tuple[str, str]] = Counter()

    def recorrer(nodo: ast.AST, archivo: str, dentro_de: str) -> None:
        for hijo in ast.iter_child_nodes(nodo):
            if contar(hijo):
                hallados[archivo, dentro_de] += 1
            nombre = dentro_de
            if isinstance(hijo, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                nombre = f"{dentro_de}.{hijo.name}".lstrip(".")
            recorrer(hijo, archivo, nombre)

    for py in sorted((RAIZ / "sky_claw").rglob("*.py")):
        recorrer(ast.parse(py.read_text(encoding="utf-8")), py.relative_to(RAIZ).as_posix(), "")
    return hallados


def test_ancla_quien_lee_plugin_dirs() -> None:
    """``plugin_dirs`` dice si un plugin EXISTE; qué copia usa el juego lo dice ``dirs_para_flags``.

    Ninguno de estos abre un header a partir de ``plugin_dirs``. Uno nuevo que lo haga vuelve a leer la
    copia deshabilitada: sumalo acá solo si pregunta por existencia.
    """
    lecturas = _por_funcion(lambda nodo: isinstance(nodo, ast.Attribute) and nodo.attr == "plugin_dirs")

    assert lecturas == {
        # El respaldo documentado para cuando no hay `modlist.txt` legible.
        ("sky_claw/local/mo2/plugin_sources.py", "PluginSources.dirs_para_flags"): 1,
        # Valida cada carpeta contra el sandbox.
        ("sky_claw/local/mo2/plugin_sources.py", "fuentes_de_plugins_del_entorno"): 1,
        # ¿Hay alguna carpeta de donde leer? Si no, el sensor dice «no configurado».
        ("sky_claw/local/validators/preflight_sensors.py", "build_modlist_sensors"): 1,
        ("sky_claw/local/validators/preflight_sensors.py", "build_master_order_sensor"): 1,
        # Misma pregunta: después cuenta activos, sin abrir archivos.
        ("sky_claw/local/tools/synthesis_service.py", "SynthesisPipelineService._build_master_overflow_check"): 1,
    }, "cambió quién lee `plugin_dirs`: si decide qué copia leer, va `dirs_para_flags`"


def test_ancla_quien_arma_las_fuentes() -> None:
    """Quien arma fuentes por su cuenta puede quedarse sin ``modlist.txt``, como le pasaba a LOOT."""
    llamadas = _por_funcion(
        lambda nodo: (
            isinstance(nodo, ast.Call)
            and getattr(nodo.func, "attr", getattr(nodo.func, "id", None)) == "resolve_plugin_sources"
        )
    )

    assert llamadas == {
        ("sky_claw/local/mo2/plugin_sources.py", "fuentes_de_plugins_del_entorno"): 1,
        ("sky_claw/local/tools/loot_service.py", "LootSortingService._build_sources_resolver._resolve"): 1,
        ("sky_claw/local/validators/preflight_sensors.py", "build_mo2_profile_sources_resolver._resolve"): 1,
    }, "cambió quién arma las fuentes de plugins: sumalo a FUENTES (o a CONSUMIDORES del límite) y a este ancla"
