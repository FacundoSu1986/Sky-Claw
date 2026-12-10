"""PR-4a (ADR 0019 §3.2): el backend de Synthesis se elige desde la config y llega a la composición.

Cierra los dos desvíos que PR-2b3 dejó declarados: el ``PreparadorFase1`` se construye con rutas reales
(``synthesis_dotnet_path``, ``synthesis_git_path``, caché durable por usuario) y la cadena productiva
``AppContext → bootloader → SupervisorAgent → composición`` deja de estar fija en ``standalone``.

Propiedades del mecanismo, cada una con su ancla:

1. *El backend sale SOLO de la clave explícita*: la presencia del broker no lo elige; ``standalone`` no
   recibe broker, ``instance_id`` ni Fase 1 aunque existan.
2. *Pedir brokered y no poder cumplirlo no degrada*: sin dotnet/git/HITL válidos el cableado queda sin
   preparador (el servicio falla cerrado) y un selector inválido nunca se convierte en ``standalone``.
3. *La cadena está completa y es una sola*: un eslabón ausente o un ``SupervisorAgent`` de producción
   que no reciba el cableado rompen los censos AST de abajo.
4. *El cableado retiene el broker, así que muere con él*: cerrar el broker y sanear el contexto lo
   retiran, igual que la strategy de DynDOLOD.
"""

from __future__ import annotations

import ast
import pathlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.config import Config, SystemPaths
from sky_claw.local.tools.synthesis_cableado import (
    CableadoDeSynthesis,
    raiz_de_cache_de_synthesis,
    resolver_cableado_de_synthesis,
)
from sky_claw.local.tools.synthesis_fase1 import PreparadorFase1
from tests._pe_sintetico import pe_sintetico

REPO = pathlib.Path(__file__).resolve().parents[1]
PAQUETE = REPO / "sky_claw"


def _dotnet(tmp_path: pathlib.Path, *, maquina: int = 0x8664, nombre: str = "dotnet.exe") -> pathlib.Path:
    dotnet = tmp_path / "dotnet" / nombre
    dotnet.parent.mkdir(parents=True, exist_ok=True)
    dotnet.write_bytes(pe_sintetico(maquina=maquina))
    return dotnet


def _git(tmp_path: pathlib.Path) -> pathlib.Path:
    git = tmp_path / "git" / "cmd" / "git.exe"
    git.parent.mkdir(parents=True, exist_ok=True)
    git.write_bytes(b"git")
    return git


def _resolver(tmp_path: pathlib.Path, **cambios: Any) -> CableadoDeSynthesis:
    kwargs: dict[str, Any] = {
        "backend": "brokered",
        "broker": MagicMock(name="broker"),
        "instance_id": "instancia-1",
        "dotnet": str(_dotnet(tmp_path)),
        "git": str(_git(tmp_path)),
        "cache_raiz": tmp_path / "cache",
        "hitl": MagicMock(name="hitl"),
    }
    kwargs.update(cambios)
    return resolver_cableado_de_synthesis(**kwargs)


# ---------------------------------------------------------------------------
# 1. El backend sale solo de la clave explícita
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("valor", ["standalone", " Standalone ", "STANDALONE"])
def test_standalone_no_recibe_broker_ni_fase1_aunque_existan(tmp_path: pathlib.Path, valor: str) -> None:
    # Arrange / Act
    cableado = _resolver(tmp_path, backend=valor)

    # Assert: la presencia del broker no elige el backend (ADR 0019 §2.1).
    assert cableado.backend == valor
    assert cableado.vfs_broker is None
    assert cableado.instance_id is None
    assert cableado.preparador_fase1 is None
    assert cableado.motivo is None


def test_brokered_completo_construye_la_fase1_con_rutas_reales(tmp_path: pathlib.Path) -> None:
    # Arrange
    broker = MagicMock(name="broker")
    hitl = MagicMock(name="hitl")
    dotnet = _dotnet(tmp_path)
    git = _git(tmp_path)

    # Act
    cableado = _resolver(tmp_path, broker=broker, hitl=hitl, dotnet=str(dotnet), git=str(git))

    # Assert
    assert cableado.backend == "brokered"
    assert cableado.vfs_broker is broker
    assert cableado.instance_id == "instancia-1"
    assert cableado.motivo is None
    preparador = cableado.preparador_fase1
    assert isinstance(preparador, PreparadorFase1)
    assert (preparador.dotnet, preparador.git, preparador.hitl) == (dotnet, git, hitl)
    assert preparador.cache_raiz == tmp_path / "cache"


# ---------------------------------------------------------------------------
# 2. Pedir brokered y no poder cumplirlo no degrada
# ---------------------------------------------------------------------------


def _caso_dotnet_x86(tmp_path: pathlib.Path) -> dict[str, Any]:
    # Otra carpeta: `_resolver` escribe su dotnet x64 por defecto en `tmp_path/dotnet` y lo pisaría.
    return {"dotnet": str(_dotnet(tmp_path / "x86", maquina=0x14C))}


def _caso_dotnet_otro_nombre(tmp_path: pathlib.Path) -> dict[str, Any]:
    return {"dotnet": str(_dotnet(tmp_path, nombre="dotnet2.exe"))}


_FALTANTES = {
    "dotnet vacío": (lambda _t: {"dotnet": ""}, "synthesis_dotnet_path"),
    "dotnet ausente": (lambda _t: {"dotnet": None}, "synthesis_dotnet_path"),
    "dotnet relativo": (lambda _t: {"dotnet": "dotnet/dotnet.exe"}, "synthesis_dotnet_path"),
    "dotnet x86": (_caso_dotnet_x86, "synthesis_dotnet_path"),
    "dotnet con otro nombre": (_caso_dotnet_otro_nombre, "synthesis_dotnet_path"),
    "git vacío": (lambda _t: {"git": ""}, "synthesis_git_path"),
    "git relativo": (lambda _t: {"git": "git.exe"}, "synthesis_git_path"),
    "git inexistente": (lambda t: {"git": str(t / "no" / "git.exe")}, "synthesis_git_path"),
    "sin HITL": (lambda _t: {"hitl": None}, "HITL"),
}


@pytest.mark.parametrize("caso", sorted(_FALTANTES))
def test_brokered_incompleto_queda_sin_fase1_y_nombra_lo_que_falta(tmp_path: pathlib.Path, caso: str) -> None:
    # Arrange
    armar, nombre = _FALTANTES[caso]
    broker = MagicMock(name="broker")

    # Act: nunca lanza; deja que el servicio falle cerrado sin preparador.
    cableado = _resolver(tmp_path, broker=broker, **armar(tmp_path))

    # Assert
    assert cableado.backend == "brokered", "pedir brokered nunca degrada a standalone"
    assert cableado.vfs_broker is broker
    assert cableado.preparador_fase1 is None
    assert cableado.motivo is not None and nombre in cableado.motivo


@pytest.mark.parametrize("valor", ["otro", "", "mo2_broker", 1, None])
def test_un_selector_invalido_nunca_se_convierte_en_standalone(tmp_path: pathlib.Path, valor: object) -> None:
    cableado = _resolver(tmp_path, backend=valor)

    assert cableado.backend != "standalone"
    assert isinstance(cableado.backend, str)
    from sky_claw.local.mo2.brokered_synthesis import dominio_de_visibilidad_del_backend

    assert dominio_de_visibilidad_del_backend(cableado.backend) == "virtual_usvfs"


@pytest.fixture
def barrera_reimpuesta(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reimpone el HOLD (``False``) sólo en este test, por string: el censo AST de la barrera no lo cuenta."""
    monkeypatch.setattr("sky_claw.local.mo2.brokered_synthesis._CONTENCION_SYNTHESIS_VERIFICADA", False)


@pytest.mark.usefixtures("barrera_reimpuesta")
async def test_brokered_cableado_sigue_bloqueado_por_el_hold(tmp_path: pathlib.Path) -> None:
    """Con el cableado completo y el HOLD reimpuesto, el servicio real falla cerrado antes del journal."""
    from sky_claw.local.tools.synthesis_service import SynthesisPipelineService

    cableado = _resolver(tmp_path)
    journal = MagicMock()
    journal.begin_transaction = AsyncMock(side_effect=AssertionError("el HOLD corta antes del journal"))
    servicio = SynthesisPipelineService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        journal=journal,
        path_resolver=MagicMock(),
        event_bus=MagicMock(),
        **cableado.como_kwargs_del_servicio(),
    )

    resultado = await servicio.execute_pipeline(patcher_ids=["a"])

    assert resultado["success"] is False
    assert "WIRING_SECURITY_HOLD" in resultado["message"]


def test_la_cache_vive_en_el_estado_durable_por_usuario() -> None:
    """ORC-005: nada relativo al cwd; la caché de la Fase 1 persiste entre arranques."""
    assert raiz_de_cache_de_synthesis() == SystemPaths.runtime_state_dir() / "synthesis_cache"


# ---------------------------------------------------------------------------
# Config: claves explícitas con defaults conservadores
# ---------------------------------------------------------------------------


def test_la_config_declara_las_claves_de_synthesis_con_defaults_conservadores(tmp_path: pathlib.Path) -> None:
    config = Config(tmp_path / "config.toml")

    assert config.synthesis_backend == "standalone"
    assert config.synthesis_dotnet_path == ""
    assert config.synthesis_git_path == ""


def test_app_context_resuelve_el_cableado_desde_las_claves_de_la_config(tmp_path: pathlib.Path) -> None:
    from sky_claw.app_context import AppContext

    dotnet = _dotnet(tmp_path)
    git = _git(tmp_path)
    local_cfg = SimpleNamespace(
        synthesis_backend="brokered", synthesis_dotnet_path=str(dotnet), synthesis_git_path=str(git)
    )
    broker, hitl = MagicMock(), MagicMock()

    cableado = AppContext._resolver_cableado_de_synthesis(
        local_cfg=local_cfg, broker=broker, instance_id="inst", hitl=hitl
    )

    assert cableado.backend == "brokered"
    assert cableado.vfs_broker is broker
    assert isinstance(cableado.preparador_fase1, PreparadorFase1)
    assert cableado.preparador_fase1.cache_raiz == raiz_de_cache_de_synthesis()


def test_una_config_anterior_sin_las_claves_queda_en_standalone() -> None:
    from sky_claw.app_context import AppContext

    cableado = AppContext._resolver_cableado_de_synthesis(
        local_cfg=SimpleNamespace(), broker=MagicMock(), instance_id="inst", hitl=MagicMock()
    )

    assert cableado.backend == "standalone"
    assert cableado.vfs_broker is None


# ---------------------------------------------------------------------------
# 4. El cableado retiene el broker: muere con él
# ---------------------------------------------------------------------------


async def test_cerrar_el_broker_retira_el_cableado_de_synthesis() -> None:
    from sky_claw.app_context import AppContext

    ctx = object.__new__(AppContext)
    broker = MagicMock()
    broker.close = AsyncMock()
    ctx.vfs_broker = broker
    ctx.vfs_instance_id = "inst"
    ctx.vfs_loot_runner = object()
    ctx.dyndolod_spawn_strategy = object()
    ctx.synthesis_cableado = CableadoDeSynthesis(
        backend="brokered", vfs_broker=broker, instance_id="inst", preparador_fase1=None, motivo=None
    )

    await ctx._close_vfs_broker(broker)

    assert ctx.synthesis_cableado is None


def test_sanear_el_contexto_retira_el_cableado_de_synthesis() -> None:
    """Hermano de ``_close_vfs_broker``: toda referencia de la generación se limpia en los dos."""
    arbol = ast.parse((PAQUETE / "app_context.py").read_text(encoding="utf-8"))
    funcion = next(
        n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef) and n.name == "_sanitize_full_references"
    )
    asignados = {
        ast.unparse(objetivo) for nodo in ast.walk(funcion) if isinstance(nodo, ast.Assign) for objetivo in nodo.targets
    }

    assert "self.synthesis_cableado" in asignados


# ---------------------------------------------------------------------------
# 3. La cadena productiva está completa (censos AST)
# ---------------------------------------------------------------------------


def _llamadas_a(archivo: str, nombre: str) -> list[ast.Call]:
    arbol = ast.parse((PAQUETE / archivo).read_text(encoding="utf-8"))
    return [
        nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call)
        and (nodo.func.id if isinstance(nodo.func, ast.Name) else getattr(nodo.func, "attr", None)) == nombre
    ]


def _kwarg(llamada: ast.Call, nombre: str) -> str | None:
    return next((ast.unparse(kw.value) for kw in llamada.keywords if kw.arg == nombre), None)


def test_la_cadena_productiva_del_cableado_esta_completa() -> None:
    """AppContext → bootloader → SupervisorAgent → composición, sin eslabón ausente."""
    asignaciones = [
        ast.unparse(n.value)
        for n in ast.walk(ast.parse((PAQUETE / "app_context.py").read_text(encoding="utf-8")))
        if isinstance(n, ast.Assign) and any(ast.unparse(t) == "self.synthesis_cableado" for t in n.targets)
    ]
    assert any("_resolver_cableado_de_synthesis" in valor for valor in asignaciones)

    (bootloader,) = _llamadas_a("app/gui/_bootloader.py", "SupervisorAgent")
    assert _kwarg(bootloader, "synthesis_cableado") == "ctx.synthesis_cableado"

    (composicion,) = _llamadas_a("app/orchestrator/supervisor.py", "build_orchestration_composition")
    for kwarg in ("synthesis_backend", "synthesis_vfs_broker", "synthesis_instance_id", "synthesis_preparador_fase1"):
        valor = _kwarg(composicion, kwarg)
        assert valor is not None and "synthesis_cableado" in valor, f"supervisor: {kwarg} no sale del cableado"


def test_el_censo_de_supervisores_de_produccion_recibe_el_cableado() -> None:
    """Todo ``SupervisorAgent(...)`` fuera de ``__main__`` pasa ``synthesis_cableado``. Igualdad literal."""
    encontrados: dict[str, bool] = {}
    for archivo in PAQUETE.rglob("*.py"):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"), filename=str(archivo))
        dentro_de_main = {
            id(sub)
            for nodo in ast.walk(arbol)
            if isinstance(nodo, ast.If) and ast.unparse(nodo.test) == "__name__ == '__main__'"
            for sub in ast.walk(nodo)
        }
        for nodo in ast.walk(arbol):
            if (
                isinstance(nodo, ast.Call)
                and getattr(nodo.func, "id", getattr(nodo.func, "attr", None)) == "SupervisorAgent"
                and id(nodo) not in dentro_de_main
            ):
                clave = archivo.relative_to(REPO).as_posix()
                encontrados[clave] = encontrados.get(clave, True) and any(
                    kw.arg == "synthesis_cableado" for kw in nodo.keywords
                )

    assert encontrados == {"sky_claw/app/gui/_bootloader.py": True}


def test_el_supervisor_lleva_el_cableado_a_los_dos_constructores_del_servicio(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sky_claw.app.orchestrator.supervisor import SupervisorAgent
    from sky_claw.app.security.path_validator import PathValidator

    monkeypatch.chdir(tmp_path)
    mo2 = tmp_path / "MO2"
    (mo2 / "profiles" / "Default").mkdir(parents=True)
    monkeypatch.setenv("MO2_PATH", str(mo2))
    cableado = _resolver(tmp_path / "esc")

    supervisor = SupervisorAgent(
        profile_name="Default",
        path_validator=PathValidator(roots=[mo2, tmp_path]),
        synthesis_cableado=cableado,
    )
    por_corrida = supervisor._dispatcher_dependencies.synthesis_service_factory(None, MagicMock())

    for servicio in (supervisor._synthesis_service, por_corrida):
        assert servicio._synthesis_backend == "brokered"
        assert servicio._vfs_broker is cableado.vfs_broker
        assert servicio._instance_id == "instancia-1"
        assert servicio._preparador_fase1 is cableado.preparador_fase1
    assert supervisor._dispatcher_dependencies.synthesis_backend == "brokered"


def test_sin_cableado_el_supervisor_conserva_standalone(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sky_claw.app.orchestrator.supervisor import SupervisorAgent
    from sky_claw.app.security.path_validator import PathValidator

    monkeypatch.chdir(tmp_path)
    mo2 = tmp_path / "MO2"
    (mo2 / "profiles" / "Default").mkdir(parents=True)
    monkeypatch.setenv("MO2_PATH", str(mo2))

    supervisor = SupervisorAgent(profile_name="Default", path_validator=PathValidator(roots=[mo2, tmp_path]))

    assert supervisor._synthesis_service._synthesis_backend == "standalone"
    assert supervisor._synthesis_service._preparador_fase1 is None
