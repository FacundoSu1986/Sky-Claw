"""Un solo ``LootSortingService`` para las dos superficies (GUI y agente LLM).

Propiedad del mecanismo: *el lock, el journal, los snapshots, el preflight y la
guardia VFS de LOOT solo protegen igual a la GUI y al agente si los DOS usan la
MISMA instancia del servicio*. Mientras cada superficie construía la suya, cada
argumento nuevo del constructor había que cablearlo dos veces, y la historia del
repo muestra que el segundo cable se olvida (#190, #240, #243, A3 #1176, PR-B):
la instancia de la GUI llevaba ``require_vfs=True`` y ``path_resolver``; la del
agente, construida en cada llamada dentro de ``run_loot_sort``, no.

Ahora ``AppContext`` construye la instancia UNA vez y la entrega al registry del
agente y al supervisor de la GUI. El composition root conserva una construcción
de respaldo SOLO para el supervisor standalone y los tests (mismo patrón que
``stage9_coordination``), y no puede recibir a la vez el servicio y las piezas con
las que construiría otro.

Anclas (enumeran, no muestrean):

- el censo AST congela por igualdad los únicos sitios de ``sky_claw/`` que
  construyen el servicio;
- el cableado de ``AppContext`` y del bootloader se verifica por AST sobre la
  llamada REAL (la misma variable va a las dos superficies);
- cada costura (registry, composition, supervisor) se verifica por
  comportamiento: el objeto inyectado es el que se usa.
"""

from __future__ import annotations

import ast
import inspect
import json
import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.core.models import LootExecutionParams
from sky_claw.app.orchestrator.orchestration_composition import build_orchestration_composition
from sky_claw.app.orchestrator.supervisor import SupervisorAgent
from tests._aprobacion_agente import GuardQueAprueba

RAIZ = pathlib.Path(__file__).resolve().parents[1]
PAQUETE = RAIZ / "sky_claw"

#: Únicos sitios de ``sky_claw/`` que construyen ``LootSortingService``.
#: - ``app_context.py``: la instancia PRODUCTIVA, compartida por GUI y agente.
#: - ``orchestration_composition.py``: respaldo del supervisor standalone/tests;
#:   el bootloader de la GUI siempre inyecta la de ``AppContext``.
SITIOS_QUE_CONSTRUYEN_EL_SERVICIO = {
    "sky_claw/app_context.py",
    "sky_claw/app/orchestrator/orchestration_composition.py",
}


def _parsear(ruta: pathlib.Path) -> ast.Module:
    return ast.parse(ruta.read_text(encoding="utf-8"), filename=str(ruta))


def _nombre_llamado(nodo: ast.Call) -> str | None:
    if isinstance(nodo.func, ast.Name):
        return nodo.func.id
    if isinstance(nodo.func, ast.Attribute):
        return nodo.func.attr
    return None


def _llamadas(arbol: ast.AST, nombre: str) -> list[ast.Call]:
    return [n for n in ast.walk(arbol) if isinstance(n, ast.Call) and _nombre_llamado(n) == nombre]


def _kwarg(nodo: ast.Call, nombre: str) -> ast.expr | None:
    for kw in nodo.keywords:
        if kw.arg == nombre:
            return kw.value
    return None


# ---------------------------------------------------------------------------
# Censo: dónde se construye el servicio
# ---------------------------------------------------------------------------


def test_censo_de_constructores_del_servicio_de_loot() -> None:
    """Un sitio nuevo que construya el servicio rompe acá: decidí si de verdad
    necesita una instancia propia o si recibe la de ``AppContext``."""
    sitios = {
        ruta.relative_to(RAIZ).as_posix()
        for ruta in PAQUETE.rglob("*.py")
        if _llamadas(_parsear(ruta), "LootSortingService")
    }
    assert sitios == SITIOS_QUE_CONSTRUYEN_EL_SERVICIO


def test_app_context_construye_el_servicio_una_sola_vez() -> None:
    assert len(_llamadas(_parsear(PAQUETE / "app_context.py"), "LootSortingService")) == 1


# ---------------------------------------------------------------------------
# Cableado productivo: la MISMA instancia llega a las dos superficies
# ---------------------------------------------------------------------------


def _destino_de_asignacion_del_servicio(arbol: ast.Module) -> str:
    """Nombre de la variable local que recibe ``LootSortingService(...)``."""
    for nodo in ast.walk(arbol):
        if (
            isinstance(nodo, ast.Assign)
            and isinstance(nodo.value, ast.Call)
            and _nombre_llamado(nodo.value) == "LootSortingService"
        ):
            (destino,) = nodo.targets
            assert isinstance(destino, ast.Name), "el servicio se asigna a una variable local"
            return destino.id
    raise AssertionError("app_context.py no asigna el servicio de LOOT a una variable")


def test_app_context_entrega_la_misma_instancia_al_registry_y_la_publica() -> None:
    arbol = _parsear(PAQUETE / "app_context.py")
    variable = _destino_de_asignacion_del_servicio(arbol)

    (registry,) = _llamadas(arbol, "AsyncToolRegistry")
    valor = _kwarg(registry, "loot_service")
    assert isinstance(valor, ast.Name) and valor.id == variable

    publicaciones = [
        nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Assign)
        and isinstance(nodo.targets[0], ast.Attribute)
        and nodo.targets[0].attr == "loot_service"
        and isinstance(nodo.targets[0].value, ast.Name)
        and nodo.targets[0].value.id == "self"
        and isinstance(nodo.value, ast.Name)
        and nodo.value.id == variable
    ]
    assert len(publicaciones) == 1, "AppContext publica la instancia para la GUI (self.loot_service)"


@pytest.mark.parametrize("funcion", ["_sanitize_full_references", "_close_vfs_broker"])
def test_toda_funcion_que_limpia_el_runner_loot_limpia_tambien_el_servicio(funcion: str) -> None:
    """Hermano directo: el servicio retiene el runner VFS, así que muere con el
    broker en los MISMOS dos sitios que ya retiran ``vfs_loot_runner``."""
    arbol = _parsear(PAQUETE / "app_context.py")
    nodo = next(
        n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name == funcion
    )
    a_none = {
        ast.unparse(sub.targets[0])
        for sub in ast.walk(nodo)
        if isinstance(sub, ast.Assign)
        and len(sub.targets) == 1
        and isinstance(sub.value, ast.Constant)
        and sub.value.value is None
    }
    assert "self.vfs_loot_runner" in a_none, "premisa: este sitio ya limpiaba el runner LOOT"
    assert "self.loot_service" in a_none


def test_el_bootloader_inyecta_el_servicio_de_app_context_al_supervisor() -> None:
    arbol = _parsear(PAQUETE / "app" / "gui" / "_bootloader.py")
    (supervisor,) = _llamadas(arbol, "SupervisorAgent")

    valor = _kwarg(supervisor, "loot_service")
    assert isinstance(valor, ast.Attribute) and valor.attr == "loot_service"
    assert isinstance(valor.value, ast.Name) and valor.value.id == "ctx"
    # Con el servicio inyectado, pasarle además el runner sería ambiguo (la
    # composition lo rechaza en runtime; esto lo ataja antes).
    assert _kwarg(supervisor, "loot_runner") is None
    # Falla cerrado si algún día ``start_full`` no publica el servicio: el
    # respaldo de la composition exige VFS en vez de degradar a un LOOT
    # standalone (antes el bootloader pasaba ``require_vfs=True`` fijo). La
    # expresión exacta es ``ctx.loot_service is None``: con el servicio presente
    # da False (la composition no lo rechaza) y sin él da True (F8).
    exigir_vfs = _kwarg(supervisor, "require_vfs")
    assert isinstance(exigir_vfs, ast.Compare), ast.dump(exigir_vfs) if exigir_vfs else None
    assert [type(op) for op in exigir_vfs.ops] == [ast.Is]
    izquierda = exigir_vfs.left
    assert isinstance(izquierda, ast.Attribute) and izquierda.attr == "loot_service"
    assert isinstance(izquierda.value, ast.Name) and izquierda.value.id == "ctx"
    (derecha,) = exigir_vfs.comparators
    assert isinstance(derecha, ast.Constant) and derecha.value is None


# ---------------------------------------------------------------------------
# Costura del agente: el registry usa el servicio inyectado y no construye otro
# ---------------------------------------------------------------------------


def _registry(**kwargs: Any) -> AsyncToolRegistry:
    base: dict[str, Any] = {"registry": None, "mo2": None, "sync_engine": None}
    base.update(kwargs)
    return AsyncToolRegistry(**base)


def test_el_registry_no_acepta_piezas_para_construir_otro_servicio() -> None:
    """Un ``loot_runner``/``loot_exe`` aceptado e ignorado sería un asa para volver
    a construir una segunda instancia (mismo criterio que retiró ``wrye_bash_runner``)."""
    parametros = inspect.signature(AsyncToolRegistry.__init__).parameters
    assert "loot_service" in parametros
    assert "loot_runner" not in parametros
    assert "loot_exe" not in parametros


async def test_el_registry_delega_en_el_servicio_inyectado() -> None:
    """La aprobación de corrida (``aprobacion_corridas``, #1187) es de la superficie del
    agente: se pide una vez y ANTES de tocar el servicio compartido."""
    orden: list[str] = []
    guard = GuardQueAprueba()
    pedir = guard.request_approval

    async def _aprobar(**kwargs: Any) -> Any:
        orden.append("aprobacion")
        return await pedir(**kwargs)

    guard.request_approval = _aprobar  # type: ignore[method-assign]

    async def _ordenar(_params: Any) -> dict[str, Any]:
        orden.append("sort")
        return {"success": True, "message": "", "sorted_plugins": ["A.esp"]}

    servicio = MagicMock()
    servicio.sort_load_order = AsyncMock(side_effect=_ordenar)
    registry = _registry(loot_service=servicio, mo2_profile="PerfilSesion", hitl=guard)

    with patch("sky_claw.local.tools.loot_service.LootSortingService", side_effect=AssertionError("no construir")):
        payload = json.loads(await registry.execute("run_loot_sort", {}))

    assert orden == ["aprobacion", "sort"]
    assert len(guard.pedidos) == 1
    servicio.sort_load_order.assert_awaited_once()
    (params,), _ = servicio.sort_load_order.await_args
    assert params == LootExecutionParams(profile_name="PerfilSesion", update_masterlist=False)
    assert payload["success"] is True
    assert payload["profile"] == "PerfilSesion"
    assert payload["sorted_plugins"] == ["A.esp"]


async def test_sin_servicio_el_agente_falla_cerrado_sin_construir_uno() -> None:
    registry = _registry(mo2_profile="PerfilSesion")

    with patch("sky_claw.local.tools.loot_service.LootSortingService", side_effect=AssertionError("no construir")):
        payload = json.loads(await registry.execute("run_loot_sort", {}))

    assert payload["success"] is False
    assert payload["message"]
    assert payload["profile"] == "PerfilSesion"


# ---------------------------------------------------------------------------
# Costura de la GUI: composition y supervisor usan el servicio inyectado
# ---------------------------------------------------------------------------


def _componer(**kwargs: Any) -> Any:
    base: dict[str, Any] = {
        "scraper": MagicMock(),
        "lock_manager": MagicMock(),
        "snapshot_manager": MagicMock(),
        "journal": MagicMock(),
        "path_resolver": MagicMock(),
        "path_validator": MagicMock(),
        "event_bus": MagicMock(),
        "profile_name": "PerfilSesion",
        "hitl_guard": MagicMock(),
        "loot_runner": None,
        "require_vfs": False,
        "patch_advisor_llm": None,
        "grass_runtime_deps_provider": MagicMock(),
        "plugin_limit_guard": MagicMock(),
        "scan_asset_conflicts": MagicMock(),
        "scan_asset_conflicts_json": MagicMock(),
    }
    base.update(kwargs)
    return build_orchestration_composition(**base)


def test_la_composicion_usa_el_servicio_inyectado_en_el_ritual_de_la_gui() -> None:
    servicio = MagicMock()
    with patch(
        "sky_claw.app.orchestrator.orchestration_composition.LootSortingService",
        side_effect=AssertionError("no construir"),
    ):
        composicion = _componer(loot_service=servicio)

    assert composicion.loot_service is servicio
    assert composicion.dispatcher_dependencies.loot_service is servicio
    estrategia = composicion.tool_dispatcher._strategies["execute_loot_sorting"]
    assert estrategia.service is servicio


@pytest.mark.parametrize(
    "piezas",
    [{"loot_runner": MagicMock()}, {"require_vfs": True}],
    ids=["loot_runner", "require_vfs"],
)
def test_la_composicion_rechaza_servicio_y_piezas_a_la_vez(piezas: dict[str, Any]) -> None:
    """Recibir el servicio Y las piezas para construir otro es ambiguo: ¿cuál
    manda? Falla cerrado en vez de ignorar en silencio una de las dos."""
    with pytest.raises(ValueError, match="loot_service"):
        _componer(loot_service=MagicMock(), **piezas)


@pytest.mark.parametrize("exigir_vfs", [False, True], ids=["standalone", "exige_vfs"])
def test_sin_servicio_inyectado_la_composicion_construye_su_respaldo(exigir_vfs: bool) -> None:
    """El respaldo respeta ``require_vfs``: es lo que deja fallar cerrado a la GUI
    si el servicio de ``AppContext`` faltara (el bootloader lo pide en ese caso)."""
    composicion = _componer(require_vfs=exigir_vfs)
    from sky_claw.local.tools.loot_service import LootSortingService

    assert isinstance(composicion.loot_service, LootSortingService)
    assert composicion.loot_service._require_vfs is exigir_vfs
    # El respaldo hereda el perfil de la sesión, igual que el servicio de ``AppContext``:
    # sin él el resolver del load order caía a "Default" (A3, #1176; revisión PR #1192).
    assert composicion.loot_service._profile == "PerfilSesion"


@pytest.fixture
def _mo2_descartable(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """Layout MO2 descartable con cwd en tmp (los SQLite del rollback caen ahí)."""
    monkeypatch.chdir(tmp_path)
    mo2 = tmp_path / "MO2"
    (mo2 / "profiles" / "Default").mkdir(parents=True)
    monkeypatch.setenv("MO2_PATH", str(mo2))
    return mo2


def test_el_supervisor_enhebra_el_servicio_inyectado(_mo2_descartable: pathlib.Path) -> None:
    from sky_claw.app.security.path_validator import PathValidator

    servicio = MagicMock()
    supervisor = SupervisorAgent(path_validator=PathValidator(roots=[_mo2_descartable]), loot_service=servicio)

    assert supervisor._loot_service is servicio
    assert supervisor._dispatcher_dependencies.loot_service is servicio
