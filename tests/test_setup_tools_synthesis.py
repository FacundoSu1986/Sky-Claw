"""PR-4b2 (ADR 0019 §4): ``setup_tools(tool="synthesis")`` deja el Synthesis CLI desde el agente LLM.

Propiedades del mecanismo, cada una con su ancla:

1. *Toda superficie que instale Synthesis pasa por la misma aprobación y el mismo lock.* La aprobación
   HITL que gobierna la red (fuentes por git y restore de NuGet) y el lock cross-process de la carpeta de
   instalación viven DENTRO de ``ToolsInstaller.ensure_synthesis_cli``; una superficie solo participa si
   instala a través de ese método. Decisión de PR-4b2 (opción b): hoy la única superficie es el agente.
   La GUI no tiene «Instalar» para Synthesis: el registro no le da ``installer_method``, así que
   ``RITUAL_INSTALLER_MAP`` no lo incluye (su igualdad literal vive en
   ``tests/test_registro_de_herramientas.py``). El censo AST de abajo enumera los llamadores: una
   superficie nueva rompe el test hasta que se decida su receta.
2. *Las rutas de dotnet y git se validan con la MISMA regla que la Fase 1* (``synthesis_cableado``):
   dotnet x64 absoluto y git absoluto existente. Sin eso no se instala nada ni se abre red.
3. *Contrato de tools*: ``success: bool`` + ``message: str``, y la rama participa del aviso de
   persistencia como sus hermanas (``tests/test_setup_tools_persistencia.py``).

Limitación declarada (decisión del propietario): ``SynthesisPipelineService`` resuelve el CLI solo desde
``SYNTHESIS_EXE``. La rama lo fija en la sesión viva y guarda ``synthesis_exe`` en la config, pero la
siembra al arranque vive en ``app_context.py`` (zona D-01) y queda para un PR coordinado.
"""

from __future__ import annotations

import ast
import json
import os
import pathlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from sky_claw.app.agent.tools.external_tools import SUBCARPETA_DEL_CLI_DE_SYNTHESIS, setup_tools
from sky_claw.app.security.network_gateway import EgressPolicy, NetworkGateway
from sky_claw.local.discovery.registry import EXTERNAL_TOOL_REGISTRY, build_ritual_installer_map
from sky_claw.local.tools.synthesis_cableado import raiz_de_cache_de_synthesis
from sky_claw.local.tools.tool_result import normalize_tool_result
from sky_claw.local.tools_installer import ToolInstallError
from tests._pe_sintetico import pe_sintetico

REPO = pathlib.Path(__file__).resolve().parents[1]
PAQUETE = REPO / "sky_claw"
CLI = "Synthesis.Bethesda.CLI.exe"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def gateway() -> NetworkGateway:
    return NetworkGateway(EgressPolicy(block_private_ips=False))


@pytest.fixture
def sesion() -> Any:
    return MagicMock(spec=aiohttp.ClientSession)


@pytest.fixture(autouse=True)
def _sin_synthesis_exe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cada test arranca sin ``SYNTHESIS_EXE``; monkeypatch restaura el valor original al terminar."""
    monkeypatch.delenv("SYNTHESIS_EXE", raising=False)


@pytest.fixture(autouse=True)
def _guardado_espia(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, Any]]:
    llamadas: list[tuple[Any, Any]] = []

    async def _espia(cfg: Any, ruta: Any) -> None:
        llamadas.append((cfg, ruta))

    monkeypatch.setattr("sky_claw.local.local_config.guardar_config_bloqueante", _espia)
    return llamadas


def _dotnet(tmp_path: pathlib.Path, *, maquina: int = 0x8664) -> pathlib.Path:
    dotnet = tmp_path / "dotnet" / "dotnet.exe"
    dotnet.parent.mkdir(parents=True, exist_ok=True)
    dotnet.write_bytes(pe_sintetico(maquina=maquina))
    return dotnet


def _git(tmp_path: pathlib.Path) -> pathlib.Path:
    git = tmp_path / "git" / "cmd" / "git.exe"
    git.parent.mkdir(parents=True, exist_ok=True)
    git.write_bytes(b"git")
    return git


def _config(tmp_path: pathlib.Path, **cambios: Any) -> SimpleNamespace:
    campos: dict[str, Any] = {
        "synthesis_dotnet_path": str(_dotnet(tmp_path)),
        "synthesis_git_path": str(_git(tmp_path)),
    }
    campos.update(cambios)
    return SimpleNamespace(**campos)


def _instalador(tmp_path: pathlib.Path, *, already_existed: bool = False, side_effect: Any = None) -> MagicMock:
    inst = MagicMock()
    exe = tmp_path / "tools" / SUBCARPETA_DEL_CLI_DE_SYNTHESIS / CLI
    resultado = SimpleNamespace(exe_path=exe, version="0.36.6", already_existed=already_existed)
    inst.ensure_synthesis_cli = AsyncMock(return_value=resultado, side_effect=side_effect)
    return inst


async def _correr(
    tmp_path: pathlib.Path, inst: Any, cfg: Any, gateway: NetworkGateway, sesion: Any, **kwargs: Any
) -> dict[str, Any]:
    crudo = await setup_tools(
        inst,
        tmp_path / "tools",
        cfg,
        tmp_path / "config.toml",
        None,
        kwargs.pop("tools", ["synthesis"]),
        gateway=gateway,
        session=sesion,
        **kwargs,
    )
    return json.loads(crudo)


# ---------------------------------------------------------------------------
# 1. Instalación feliz: mismo método, rutas validadas, sesión viva y config
# ---------------------------------------------------------------------------


async def test_instala_con_el_metodo_del_installer_y_las_rutas_validadas(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any, _guardado_espia: list[Any]
) -> None:
    # Arrange
    inst = _instalador(tmp_path)
    cfg = _config(tmp_path)

    # Act
    resultado = await _correr(tmp_path, inst, cfg, gateway, sesion)

    # Assert: un único llamado, con la carpeta propia del CLI y la caché durable de la Fase 1.
    inst.ensure_synthesis_cli.assert_awaited_once()
    args, kwargs = inst.ensure_synthesis_cli.await_args
    assert args == (tmp_path / "tools" / SUBCARPETA_DEL_CLI_DE_SYNTHESIS,)
    assert kwargs == {
        "dotnet": pathlib.Path(cfg.synthesis_dotnet_path),
        "git": pathlib.Path(cfg.synthesis_git_path),
        "cache_raiz": raiz_de_cache_de_synthesis(),
    }
    entrada = resultado["synthesis"]
    assert entrada["success"] is True
    assert entrada["message"] == ""
    assert entrada["status"] == "installed"
    assert entrada["version"] == "0.36.6"
    assert entrada["exe_path"].endswith(CLI)
    assert _guardado_espia, "la rama escribe config: el guardado tiene que correr"


async def test_fija_synthesis_exe_en_la_sesion_y_lo_guarda_en_la_config(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any
) -> None:
    inst = _instalador(tmp_path)
    cfg = _config(tmp_path)

    resultado = await _correr(tmp_path, inst, cfg, gateway, sesion)

    exe = resultado["synthesis"]["exe_path"]
    assert os.environ["SYNTHESIS_EXE"] == exe, "el servicio resuelve el CLI SOLO desde SYNTHESIS_EXE"
    assert cfg.synthesis_exe == exe
    # La limitación viaja en el resultado: el LLM puede decirle al operador qué pasa al reiniciar.
    assert "SYNTHESIS_EXE" in resultado["synthesis"]["aviso"]


async def test_un_cli_ya_instalado_se_reporta_y_vuelve_a_fijar_la_sesion(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any
) -> None:
    """Tras reiniciar, correr de nuevo la tool es la vía declarada: idempotente, sin red."""
    inst = _instalador(tmp_path, already_existed=True)

    resultado = await _correr(tmp_path, inst, _config(tmp_path), gateway, sesion)

    assert resultado["synthesis"]["status"] == "already_installed"
    assert resultado["synthesis"]["success"] is True
    assert os.environ["SYNTHESIS_EXE"] == resultado["synthesis"]["exe_path"]


# ---------------------------------------------------------------------------
# 2. Rutas inválidas: no se instala nada ni se toca la sesión (misma regla que la Fase 1)
# ---------------------------------------------------------------------------


def _casos_invalidos(tmp_path: pathlib.Path) -> dict[str, dict[str, Any]]:
    return {
        "dotnet vacío": {"synthesis_dotnet_path": ""},
        "dotnet relativo": {"synthesis_dotnet_path": "dotnet/dotnet.exe"},
        "dotnet x86": {"synthesis_dotnet_path": str(_dotnet(tmp_path / "x86", maquina=0x14C))},
        "dotnet inexistente": {"synthesis_dotnet_path": str(tmp_path / "no" / "dotnet.exe")},
        "git vacío": {"synthesis_git_path": ""},
        "git relativo": {"synthesis_git_path": "git.exe"},
        "git inexistente": {"synthesis_git_path": str(tmp_path / "no" / "git.exe")},
    }


@pytest.mark.parametrize(
    "caso",
    [
        "dotnet vacío",
        "dotnet relativo",
        "dotnet x86",
        "dotnet inexistente",
        "git vacío",
        "git relativo",
        "git inexistente",
    ],
)
async def test_rutas_invalidas_fallan_cerrado_sin_instalar(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any, caso: str
) -> None:
    inst = _instalador(tmp_path)
    cfg = _config(tmp_path, **_casos_invalidos(tmp_path)[caso])

    resultado = await _correr(tmp_path, inst, cfg, gateway, sesion)

    entrada = resultado["synthesis"]
    inst.ensure_synthesis_cli.assert_not_awaited()
    assert entrada["success"] is False
    assert "synthesis_" in entrada["message"], "el mensaje nombra la clave de config a corregir"
    assert "SYNTHESIS_EXE" not in os.environ
    assert not hasattr(cfg, "synthesis_exe")


async def test_sin_config_falla_cerrado_sin_instalar(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any
) -> None:
    inst = _instalador(tmp_path)

    resultado = await _correr(tmp_path, inst, None, gateway, sesion)

    inst.ensure_synthesis_cli.assert_not_awaited()
    assert resultado["synthesis"]["success"] is False
    assert "SYNTHESIS_EXE" not in os.environ


async def test_un_fallo_del_installer_se_reporta_con_el_contrato_y_no_fija_la_sesion(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any
) -> None:
    inst = _instalador(tmp_path, side_effect=ToolInstallError("HITL denegado: synthesis-git-fetch"))
    cfg = _config(tmp_path)

    resultado = await _correr(tmp_path, inst, cfg, gateway, sesion)

    entrada = resultado["synthesis"]
    assert entrada["success"] is False
    assert "HITL denegado" in entrada["message"]
    assert normalize_tool_result(entrada)["message"] != "error desconocido"
    assert "SYNTHESIS_EXE" not in os.environ
    assert not hasattr(cfg, "synthesis_exe")


async def test_synthesis_no_esta_en_el_default(tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any) -> None:
    """Opt-in como Community Shaders: compila con red y aprobación, se pide por nombre."""
    inst = _instalador(tmp_path)
    for metodo in ("ensure_loot", "ensure_xedit", "ensure_pandora", "ensure_bodyslide", "ensure_ngio"):
        setattr(inst, metodo, AsyncMock(side_effect=ToolInstallError("no viene al caso")))

    await setup_tools(inst, tmp_path / "tools", None, None, None, None, gateway=gateway, session=sesion)

    inst.ensure_synthesis_cli.assert_not_awaited()


# ---------------------------------------------------------------------------
# 3. Una sola superficie instala Synthesis: la misma aprobación y el mismo lock
# ---------------------------------------------------------------------------


def _llamadores_de(metodo: str) -> set[str]:
    llamadores: set[str] = set()
    for archivo in sorted(PAQUETE.rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"), filename=str(archivo))
        for nodo in ast.walk(arbol):
            llamado = isinstance(nodo, ast.Attribute) and nodo.attr == metodo and isinstance(nodo.ctx, ast.Load)
            # Un string con el nombre es un despacho dinámico (``getattr(installer, ...)``): también cuenta.
            nombrado = isinstance(nodo, ast.Constant) and nodo.value == metodo
            if llamado or nombrado:
                llamadores.add(archivo.relative_to(REPO).as_posix())
    return llamadores


def test_el_unico_llamador_de_ensure_synthesis_cli_es_setup_tools_del_agente() -> None:
    """Toda superficie que instale Synthesis pasa por la misma aprobación y el mismo lock.

    Ambos viven dentro de ``ensure_synthesis_cli``. Una superficie nueva (por ejemplo, un «Instalar» de
    la GUI) aparece acá y rompe el test hasta que se decida su receta y su test de comportamiento.
    """
    # La definición (``async def ensure_synthesis_cli``) no es un ``Attribute`` ni un string: no cuenta.
    assert _llamadores_de("ensure_synthesis_cli") == {"sky_claw/app/agent/tools/external_tools.py"}


def test_la_gui_no_tiene_instalador_de_synthesis() -> None:
    """Decisión (b) de PR-4b2: solo el agente instala Synthesis; el registro no le da ``installer_method``."""
    assert "ensure_synthesis_cli" not in build_ritual_installer_map().values()
    assert all(spec.installer_method != "ensure_synthesis_cli" for spec in EXTERNAL_TOOL_REGISTRY.values())
