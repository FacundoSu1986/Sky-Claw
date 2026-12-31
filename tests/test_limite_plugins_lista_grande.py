"""El límite de 254 plugins sobre listas grandes: tres consumidores, un solo veredicto.

El defecto: ``PluginLimitGuard`` (gate M-04 de la etapa 6) contaba por **extensión**, así que cada
``.esp`` con flag light (ESPFE) ocupaba un slot full que en el juego no ocupa. Una lista moderna válida
se bloqueaba con «límite excedido» justo después de que el preflight, que sí lee los headers, la diera
por buena. El preview ya se había corregido en T-18; el guard era el hermano que faltaba.

La propiedad: *el veredicto del límite depende del perfil, no de quién lo pregunta*. Por eso los tests
recorren TODOS los consumidores sobre el mismo árbol (``CONSUMIDORES``) y el ancla por AST enumera los
sitios que llaman al validador: uno nuevo que cuente por extensión rompe la suite.
"""

from __future__ import annotations

import ast
import json
import os
import pathlib
from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.core.path_resolver import PathResolutionService
from sky_claw.app.orchestrator.plugin_limit_guard import PluginLimitGuard
from sky_claw.app.orchestrator.preview.chain_preview_service import ChainPreviewService
from sky_claw.app.security.path_validator import PathValidator, PathViolationError
from sky_claw.local.mo2.plugin_sources import OFFICIAL_MASTERS, fuentes_de_plugins_del_entorno
from sky_claw.local.validators import plugin_limits
from sky_claw.local.validators.plugin_header import PluginHeader, read_plugin_header
from sky_claw.local.validators.preflight_sensors import build_mo2_profile_sources_resolver, build_modlist_sensors
from sky_claw.local.xedit.conflict_analyzer import ConflictAnalyzer
from tests._loot_evidencia import simular_loot_vigente
from tests._perfil_mo2_sintetico import NOMBRES_RAROS, PERFIL, PerfilSintetico, crear_perfil, escribir_plugin

RAIZ = pathlib.Path(__file__).resolve().parents[1]

#: 2000 mods; 240 plugins full (245 con los oficiales) y 1360 light, de los cuales 1300 son ``.esp``.
FULL, ESPFE, ESL, SIN_PLUGIN = 240, 1300, 60, 400


@pytest.fixture(scope="module")
def lista_grande(tmp_path_factory: pytest.TempPathFactory) -> PerfilSintetico:
    """Una sola lista grande para todo el módulo: ningún test la modifica."""
    return crear_perfil(
        tmp_path_factory.mktemp("lista_grande"),
        full=FULL,
        espfe=ESPFE,
        esl=ESL,
        sin_plugin=SIN_PLUGIN,
        con_nombres_raros=True,
    )


@pytest.fixture
def usar(monkeypatch: pytest.MonkeyPatch) -> Callable[[PerfilSintetico], PerfilSintetico]:
    """Apunta el entorno al perfil: el resolver de producción lee ``SKYRIM_PATH`` en cada llamada."""

    def _usar(perfil: PerfilSintetico) -> PerfilSintetico:
        for variable in ("MO2_PATH", "MO2_MODS_PATH"):
            monkeypatch.delenv(variable, raising=False)
        monkeypatch.setenv("SKYRIM_PATH", str(perfil.game))
        return perfil

    return _usar


# =============================================================================
# Los tres consumidores del límite
# =============================================================================


async def _segun_guard(perfil: PerfilSintetico) -> bool:
    return bool((await PluginLimitGuard(path_resolver=perfil.resolver()).run(PERFIL))["valid"])


async def _segun_preview(perfil: PerfilSintetico) -> bool:
    servicio = ChainPreviewService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        journal=AsyncMock(),
        path_resolver=perfil.resolver(),
        path_validator=PathValidator(roots=[perfil.raiz]),
        event_bus=AsyncMock(),
        xedit_runner=MagicMock(),
        conflict_analyzer=ConflictAnalyzer(),
    )
    _, orden = await servicio._read_plugin_order(perfil.dir_perfil / "plugins.txt")
    return await servicio._plugin_limit_warnings(orden, modlist_file=perfil.dir_perfil / "modlist.txt") == []


async def _segun_preflight(perfil: PerfilSintetico) -> bool:
    fuentes = build_mo2_profile_sources_resolver(game=perfil.game, mo2=perfil.mo2, profile=PERFIL)
    assert fuentes is not None
    _masters, limites = build_modlist_sensors(fuentes)
    assert limites is not None
    return not any(issue.severity == "critical" for issue in limites().issues)


CONSUMIDORES: dict[str, Callable[[PerfilSintetico], Awaitable[bool]]] = {
    "guard_m04": _segun_guard,
    "preview": _segun_preview,
    "preflight": _segun_preflight,
}


@pytest.mark.parametrize("consumidor", CONSUMIDORES)
async def test_una_lista_grande_valida_no_se_bloquea(
    lista_grande: PerfilSintetico, usar: Callable[[PerfilSintetico], PerfilSintetico], consumidor: str
) -> None:
    assert await CONSUMIDORES[consumidor](usar(lista_grande)) is True


@pytest.mark.parametrize("consumidor", CONSUMIDORES)
@pytest.mark.parametrize(("full", "entra"), [(249, True), (250, False)])
async def test_el_borde_cuenta_los_masters_oficiales(
    tmp_path: pathlib.Path,
    usar: Callable[[PerfilSintetico], PerfilSintetico],
    consumidor: str,
    full: int,
    entra: bool,
) -> None:
    """249 + 5 oficiales = 254 arranca; 250 + 5 = 255 no.

    MO2 no marca los oficiales en ``plugins.txt`` pero ocupan slot igual. Mientras los ESPFE inflaban la
    cuenta, esa omisión quedaba tapada; contando bien los ESPFE y mal los oficiales, una lista que no
    arranca pasaría en verde.
    """
    perfil = usar(crear_perfil(tmp_path, full=full, espfe=20))

    assert await CONSUMIDORES[consumidor](perfil) is entra


@pytest.mark.parametrize("consumidor", CONSUMIDORES)
@pytest.mark.parametrize(("full", "entra"), [(247, True), (248, False)])
async def test_el_borde_cuenta_el_contenido_de_creation_club(
    tmp_path: pathlib.Path,
    usar: Callable[[PerfilSintetico], PerfilSintetico],
    consumidor: str,
    full: int,
    entra: bool,
) -> None:
    """247 + 5 oficiales + 2 de ``Skyrim.ccc`` = 254 arranca; con 248 ya no.

    Tampoco figuran en ``plugins.txt``: el motor los carga porque la instalación los declara.
    """
    perfil = usar(crear_perfil(tmp_path, full=full, espfe=20))
    declarados = ("ccBGSSSE001-Fish.esm", "ccBGSSSE025-AdvDSGS.esm")
    for nombre in declarados:
        escribir_plugin(perfil.game / "Data" / nombre, master=True)
    (perfil.game / "Skyrim.ccc").write_text("\n".join(declarados), encoding="utf-8")

    assert await CONSUMIDORES[consumidor](perfil) is entra


@pytest.mark.parametrize("consumidor", CONSUMIDORES)
async def test_un_plugin_sin_archivo_no_devuelve_toda_la_lista_al_conteo_por_extension(
    tmp_path: pathlib.Path, usar: Callable[[PerfilSintetico], PerfilSintetico], consumidor: str
) -> None:
    """Una entrada vieja en ``plugins.txt`` es una advertencia del preflight, no un motivo para dejar de
    leer los headers de los otros 300."""
    perfil = usar(crear_perfil(tmp_path, full=10, espfe=300))
    perfil.reescribir_plugins_txt((*perfil.plugins, "Mod Desinstalado.esp"))

    assert await CONSUMIDORES[consumidor](perfil) is True


@pytest.mark.parametrize("consumidor", CONSUMIDORES)
async def test_una_copia_light_deshabilitada_no_aprueba_una_lista_excedida(
    tmp_path: pathlib.Path, usar: Callable[[PerfilSintetico], PerfilSintetico], consumidor: str
) -> None:
    """Tener las dos versiones de un mod y usar la full es normal (review Codex #1243).

    El flag que vale es el de la copia que el juego carga. El nombre ``AAA`` la pone primera en orden
    alfabético, que era como se elegía la copia.
    """
    perfil = usar(crear_perfil(tmp_path, full=255))
    perfil.agregar_mod("AAA version ESPFE", perfil.plugins, light=True, habilitado=False)

    assert await CONSUMIDORES[consumidor](perfil) is False


@pytest.mark.parametrize("consumidor", CONSUMIDORES)
@pytest.mark.parametrize("nombre", ["AAA reemplazo", "zzz reemplazo"])
async def test_entre_dos_copias_habilitadas_manda_la_de_mayor_prioridad(
    tmp_path: pathlib.Path,
    usar: Callable[[PerfilSintetico], PerfilSintetico],
    consumidor: str,
    nombre: str,
) -> None:
    """El reemplazo ESPFE gana en MO2: la lista arranca, se llame como se llame la carpeta."""
    perfil = usar(crear_perfil(tmp_path, full=255))
    perfil.agregar_mod(nombre, perfil.plugins, light=True, habilitado=True)

    assert await CONSUMIDORES[consumidor](perfil) is True


@pytest.mark.parametrize("modlist", [None, b"esto no es un modlist\n", b"+Mod 0000\n+mod 0000\n"])
async def test_sin_un_modlist_confiable_el_gate_cuenta_por_extension(
    tmp_path: pathlib.Path, usar: Callable[[PerfilSintetico], PerfilSintetico], modlist: bytes | None
) -> None:
    """Sin saber qué copia gana no se puede creer en ningún flag: el gate falla cerrado."""
    perfil = usar(crear_perfil(tmp_path, full=255))
    perfil.agregar_mod("AAA version ESPFE", perfil.plugins, light=True, habilitado=False)
    if modlist is None:
        (perfil.dir_perfil / "modlist.txt").unlink()
    else:
        (perfil.dir_perfil / "modlist.txt").write_bytes(modlist)

    assert await _segun_guard(perfil) is False


async def test_una_capa_que_el_sandbox_rechaza_no_cede_el_flag_a_la_de_abajo(
    tmp_path: pathlib.Path, usar: Callable[[PerfilSintetico], PerfilSintetico], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un mod enlazado a otro disco sigue ganando en MO2 aunque el gate no pueda leerlo.

    Si la capa se descartara sin más, el flag saldría de la copia light tapada y aprobaría una lista
    de 260 plugins full.
    """
    perfil = usar(crear_perfil(tmp_path, espfe=255))
    perfil.agregar_mod("Enlazado", perfil.plugins, light=False, habilitado=True)
    original = PathResolutionService.validate_env_path

    def rechazar_enlazado(self: PathResolutionService, path_str: str, var_name: str) -> pathlib.Path | None:
        return None if pathlib.Path(path_str).name == "Enlazado" else original(self, path_str, var_name)

    monkeypatch.setattr(PathResolutionService, "validate_env_path", rechazar_enlazado)

    assert await _segun_guard(perfil) is False


@pytest.mark.parametrize(("en_uso", "sin_usar"), [("Straße", "Strasse"), ("Strasse", "Straße")])
async def test_dos_mods_que_windows_distingue_no_se_confunden(
    tmp_path: pathlib.Path, usar: Callable[[PerfilSintetico], PerfilSintetico], en_uso: str, sin_usar: str
) -> None:
    """La identidad de un mod es ``lower()``: ``casefold()`` los unifica y leería la carpeta equivocada (#838)."""
    perfil = usar(crear_perfil(tmp_path, espfe=255))
    perfil.agregar_mod(sin_usar, perfil.plugins, light=True, habilitado=False)
    perfil.agregar_mod(en_uso, perfil.plugins, light=False, habilitado=True)

    assert await _segun_guard(perfil) is False


async def test_una_capa_que_no_se_puede_listar_no_cede_el_flag_a_la_de_abajo(
    tmp_path: pathlib.Path, usar: Callable[[PerfilSintetico], PerfilSintetico], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sin permiso para leer el mod que gana no se sabe si pisa la copia light (review CodeRabbit #1243)."""
    perfil = usar(crear_perfil(tmp_path, espfe=255))
    perfil.agregar_mod("Sin permiso", perfil.plugins, light=False, habilitado=True)
    for nombre in ("listdir", "scandir"):
        original = getattr(os, nombre)

        def sin_permiso(ruta: str | pathlib.Path = ".", _original: Callable[..., object] = original) -> object:
            if pathlib.Path(ruta).name == "Sin permiso":
                raise PermissionError(13, "acceso denegado", str(ruta))
            return _original(ruta)

        monkeypatch.setattr(os, nombre, sin_permiso)

    assert await _segun_guard(perfil) is False


@pytest.mark.parametrize("ausencia", ["mod_borrado", "archivo_suelto", "sin_overwrite"])
async def test_una_capa_ausente_no_bloquea_una_lista_valida(
    tmp_path: pathlib.Path, usar: Callable[[PerfilSintetico], PerfilSintetico], ausencia: str
) -> None:
    """Lo que no existe no aporta plugins: se siguen leyendo los flags de las otras capas (review CodeRabbit #1243)."""
    perfil = usar(crear_perfil(tmp_path, espfe=255))
    if ausencia == "sin_overwrite":
        (perfil.mo2 / "overwrite").rmdir()
    else:
        modlist = perfil.dir_perfil / "modlist.txt"
        modlist.write_text("+Ausente\n" + modlist.read_text(encoding="utf-8"), encoding="utf-8")
        if ausencia == "archivo_suelto":
            (perfil.mods / "Ausente").write_bytes(b"")

    assert await _segun_guard(perfil) is True


def test_un_modlist_fuera_del_sandbox_no_se_lee(
    tmp_path: pathlib.Path, usar: Callable[[PerfilSintetico], PerfilSintetico]
) -> None:
    """El preview valida ``plugins.txt``; el ``modlist.txt`` de al lado también (review CodeRabbit #1243)."""
    perfil = usar(crear_perfil(tmp_path, full=1))
    modlist = perfil.dir_perfil / "modlist.txt"

    def rechazar_modlist(ruta: pathlib.Path) -> pathlib.Path:
        if ruta == modlist:
            raise PathViolationError("fuera del sandbox")
        return ruta

    con_permiso = fuentes_de_plugins_del_entorno(perfil.resolver(), validar=lambda ruta: ruta, modlist_file=modlist)
    rechazado = fuentes_de_plugins_del_entorno(perfil.resolver(), validar=rechazar_modlist, modlist_file=modlist)

    assert con_permiso.capas_del_perfil is not None
    assert rechazado.capas_del_perfil is None
    assert rechazado.plugin_dirs == con_permiso.plugin_dirs


async def test_los_plugins_sin_archivo_cuentan_para_el_limite(
    tmp_path: pathlib.Path, usar: Callable[[PerfilSintetico], PerfilSintetico]
) -> None:
    """El otro lado (review Codex #267): si las carpetas resueltas no traen el plugin, no se puede afirmar
    que no ocupa slot. Se cuenta por extensión y el exceso se sigue viendo."""
    perfil = usar(crear_perfil(tmp_path, full=200))
    perfil.reescribir_plugins_txt((*perfil.plugins, *(f"Ausente {i:03d}.esp" for i in range(50))))

    resultado = await PluginLimitGuard(path_resolver=perfil.resolver()).run(PERFIL)

    assert resultado["valid"] is False
    assert "255/254" in resultado["error"]


# =============================================================================
# Lo que ve el usuario en la etapa 6
# =============================================================================


async def test_la_etapa_6_se_prepara_sobre_una_lista_grande(
    lista_grande: PerfilSintetico, usar: Callable[[PerfilSintetico], PerfilSintetico]
) -> None:
    """De punta a punta por la superficie del agente, con el preflight y el guard reales: antes el
    preflight salía en verde y el guard abortaba en la línea siguiente."""
    journal = AsyncMock()
    simular_loot_vigente(journal)
    registro = AsyncToolRegistry(
        registry=None,
        mo2=None,
        sync_engine=None,
        mo2_profile=PERFIL,
        path_resolver=usar(lista_grande).resolver(),
        journal=journal,
    )

    resultado = json.loads(await registro.execute("generate_bashed_patch", {"fase": "preparar"}))

    assert resultado.get("aborted_by") is None, resultado.get("message")
    assert resultado.get("reason") != "PreflightBlocked", resultado.get("message")
    assert resultado["pendiente"] is True


async def test_el_guard_informa_todos_los_plugins_activos(
    lista_grande: PerfilSintetico, usar: Callable[[PerfilSintetico], PerfilSintetico]
) -> None:
    """El contrato del resultado no cambia: ``plugin_count`` sigue siendo lo que marca ``plugins.txt``,
    incluidos los nombres legales pero raros."""
    resultado = await PluginLimitGuard(path_resolver=usar(lista_grande).resolver()).run(PERFIL)

    assert resultado == {
        "valid": True,
        "profile": PERFIL,
        "plugin_count": FULL + ESPFE + ESL,
        "limit": 254,
    }
    assert set(NOMBRES_RAROS) <= set(lista_grande.plugins)


async def test_el_guard_abre_cada_header_una_sola_vez(
    lista_grande: PerfilSintetico,
    usar: Callable[[PerfilSintetico], PerfilSintetico],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cota de OPERACIONES, no de segundos: congela que el costo crezca lineal con la lista."""
    lecturas: list[pathlib.Path] = []

    def _contar(ruta: pathlib.Path) -> PluginHeader:
        lecturas.append(ruta)
        return read_plugin_header(ruta)

    monkeypatch.setattr(plugin_limits, "read_plugin_header", _contar)

    await PluginLimitGuard(path_resolver=usar(lista_grande).resolver()).run(PERFIL)

    assert len(lecturas) == len(set(lecturas)) == len(lista_grande.plugins) + len(OFFICIAL_MASTERS)


# =============================================================================
# Ancla: ningún sitio productivo cuenta por extensión
# =============================================================================

_VALIDADOR = "validate_load_order_limit"


def _referencias_y_llamadas(arbol: ast.AST) -> tuple[int, list[ast.Call]]:
    """Cuántas veces se nombra el validador y en qué llamadas (directa o vía ``to_thread(validador, …)``)."""
    referencias = [n for n in ast.walk(arbol) if isinstance(n, ast.Attribute) and n.attr == _VALIDADOR]
    llamadas = [
        n for n in ast.walk(arbol) if isinstance(n, ast.Call) and any(r in referencias for r in (n.func, *n.args))
    ]
    return len(referencias), llamadas


def test_ancla_todo_sitio_productivo_pasa_las_carpetas_de_plugins() -> None:
    sitios: set[str] = set()
    por_extension: list[str] = []
    for py in sorted((RAIZ / "sky_claw").rglob("*.py")):
        rel = py.relative_to(RAIZ).as_posix()
        referencias, llamadas = _referencias_y_llamadas(ast.parse(py.read_text(encoding="utf-8")))
        if not referencias:
            continue
        sitios.add(rel)
        assert len(llamadas) == referencias, f"{rel}: referencia al validador fuera de una llamada (escapa al ancla)"
        for llamada in llamadas:
            dirs = {k.arg: k.value for k in llamada.keywords}.get("plugin_dirs")
            if dirs is None or isinstance(dirs, ast.Constant):
                por_extension.append(f"{rel}:{llamada.lineno}")

    assert por_extension == [], f"cuentan por extensión (un ESPFE infla el pool full): {por_extension}"
    assert sitios == {
        "sky_claw/app/orchestrator/plugin_limit_guard.py",
        "sky_claw/app/orchestrator/preview/chain_preview_service.py",
    }, "cambió el conjunto de consumidores: sumalo a CONSUMIDORES y a este ancla"


def test_ancla_quien_usa_el_contador_directamente() -> None:
    """El preflight llega al límite sin pasar por ``validate_load_order_limit`` (review PR-Agent #1243)."""
    usuarios = {
        py.relative_to(RAIZ).as_posix()
        for py in (RAIZ / "sky_claw").rglob("*.py")
        for nodo in ast.walk(ast.parse(py.read_text(encoding="utf-8")))
        if isinstance(nodo, ast.ImportFrom) and any(alias.name == "PluginLimitsChecker" for alias in nodo.names)
    }

    assert usuarios == {
        "sky_claw/local/validators/preflight_sensors.py",
        "sky_claw/local/xedit/conflict_analyzer.py",
    }, "cambió quién cuenta el límite por su cuenta: sumalo a CONSUMIDORES y a este ancla"
