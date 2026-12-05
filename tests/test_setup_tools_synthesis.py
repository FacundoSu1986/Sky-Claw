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
2. *La instalación corre fuera del round del router.* El router cancela cada tool a los 120 s
   (``DEFAULT_TOOL_ROUND_TIMEOUT``) y la primera instalación espera aprobaciones humanas, baja fuentes,
   restaura NuGet y compila (review Codex #1079). La rama lanza un TRABAJO en el MISMO
   ``GestorDeTrabajosDeSynthesis`` de ``run_synthesis``: una sola ranura, así que instalar y correr
   Synthesis nunca se pisan, y el cierre y el aviso al operador ya están cableados.
3. *Las rutas de dotnet y git se validan con la MISMA regla que la Fase 1* (``synthesis_cableado``),
   ANTES de lanzar el trabajo: sin eso no se lanza nada ni se abre red.
4. *Contrato de tools*: ``success: bool`` + ``message: str``. El trabajo escribe ``synthesis_exe`` y lo
   persiste él mismo: si el guardado no ocurre, su resultado es ``success: False`` con el aviso de
   persistencia de sus hermanas.

Limitación declarada (decisión del propietario): ``SynthesisPipelineService`` resuelve el CLI solo desde
``SYNTHESIS_EXE``. El trabajo lo fija en la sesión viva y guarda ``synthesis_exe`` en la config, pero la
siembra al arranque vive en ``app_context.py`` (zona D-01) y queda para un PR coordinado.
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import pathlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from sky_claw.app.agent.tools.external_tools import (
    _AVISO_PERSISTENCIA,
    SUBCARPETA_DEL_CLI_DE_SYNTHESIS,
    setup_tools,
)
from sky_claw.app.agent.tools.synthesis_tools import MOTIVO_SIN_GESTOR, GestorDeTrabajosDeSynthesis, synthesis_status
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


@pytest.fixture
def avisos() -> AsyncMock:
    return AsyncMock()


@pytest.fixture
async def gestor(avisos: AsyncMock) -> Any:
    # Sin entrada del dispatcher: instalar no la necesita (no corre el pipeline).
    gestor = GestorDeTrabajosDeSynthesis(proveedor_de_entrada=lambda: None, notificar=avisos)
    yield gestor
    await gestor.cerrar()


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


async def _lanzar(
    tmp_path: pathlib.Path,
    inst: Any,
    cfg: Any,
    gateway: NetworkGateway,
    sesion: Any,
    gestor: Any,
    *,
    config_path: pathlib.Path | None | str = "default",
) -> dict[str, Any]:
    """La respuesta INMEDIATA de ``setup_tools`` (la que ve el router dentro de su round)."""
    crudo = await setup_tools(
        inst,
        tmp_path / "tools",
        cfg,
        tmp_path / "config.toml" if config_path == "default" else config_path,
        None,
        ["synthesis"],
        gateway=gateway,
        session=sesion,
        synthesis_jobs=gestor,
    )
    return json.loads(crudo)["synthesis"]


async def _esperar_trabajo(gestor: GestorDeTrabajosDeSynthesis) -> Any:
    trabajo = gestor.actual
    assert trabajo is not None and trabajo.tarea is not None
    await trabajo.tarea
    return trabajo


# ---------------------------------------------------------------------------
# 1. La rama lanza un trabajo y responde enseguida (fuera del round de 120 s)
# ---------------------------------------------------------------------------


async def test_lanza_un_trabajo_de_instalacion_y_responde_sin_esperarlo(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any, gestor: Any
) -> None:
    # Arrange: una instalación que no termina hasta que el test lo decide.
    liberar = asyncio.Event()
    inst = _instalador(tmp_path)
    resultado_real = inst.ensure_synthesis_cli.return_value

    async def _lenta(*_a: Any, **_k: Any) -> Any:
        await liberar.wait()
        return resultado_real

    inst.ensure_synthesis_cli.side_effect = _lenta

    # Act
    entrada = await _lanzar(tmp_path, inst, _config(tmp_path), gateway, sesion, gestor)

    # Assert: la respuesta llega con la instalación todavía viva.
    assert entrada["success"] is True
    assert entrada["message"] == ""
    assert entrada["estado"] == "en_curso"
    assert entrada["trabajo_id"] == gestor.actual.id
    assert gestor.actual.tipo == "instalacion"
    assert "synthesis_status" in entrada["instrucciones"]
    assert "SYNTHESIS_EXE" not in os.environ
    liberar.set()
    await _esperar_trabajo(gestor)
    assert gestor.actual.estado == "exitoso"


async def test_el_trabajo_instala_con_el_metodo_del_installer_y_las_rutas_validadas(
    tmp_path: pathlib.Path,
    gateway: NetworkGateway,
    sesion: Any,
    gestor: Any,
    avisos: AsyncMock,
    _guardado_espia: list[Any],
) -> None:
    inst = _instalador(tmp_path)
    cfg = _config(tmp_path)

    await _lanzar(tmp_path, inst, cfg, gateway, sesion, gestor)
    trabajo = await _esperar_trabajo(gestor)

    # Un único llamado, con la carpeta propia del CLI y la caché durable de la Fase 1.
    inst.ensure_synthesis_cli.assert_awaited_once()
    args, kwargs = inst.ensure_synthesis_cli.await_args
    assert args == (tmp_path / "tools" / SUBCARPETA_DEL_CLI_DE_SYNTHESIS,)
    assert kwargs == {
        "dotnet": pathlib.Path(cfg.synthesis_dotnet_path),
        "git": pathlib.Path(cfg.synthesis_git_path),
        "cache_raiz": raiz_de_cache_de_synthesis(),
    }
    resultado = trabajo.resultado
    assert resultado["success"] is True
    assert resultado["message"] == ""
    assert resultado["status"] == "installed"
    assert resultado["version"] == "0.36.6"
    assert resultado["exe_path"].endswith(CLI)
    # El trabajo persiste él mismo: el guardado de la rama ya corrió antes de que terminara.
    assert _guardado_espia[-1] == (cfg, tmp_path / "config.toml")
    avisos.assert_awaited()
    assert "instalación del Synthesis CLI" in avisos.await_args.args[0]


async def test_fija_synthesis_exe_en_la_sesion_y_lo_guarda_en_la_config(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any, gestor: Any
) -> None:
    cfg = _config(tmp_path)

    await _lanzar(tmp_path, _instalador(tmp_path), cfg, gateway, sesion, gestor)
    trabajo = await _esperar_trabajo(gestor)

    exe = trabajo.resultado["exe_path"]
    assert os.environ["SYNTHESIS_EXE"] == exe, "el servicio resuelve el CLI SOLO desde SYNTHESIS_EXE"
    assert cfg.synthesis_exe == exe
    # La limitación viaja en el resultado: el LLM puede decirle al operador qué pasa al reiniciar.
    assert "SYNTHESIS_EXE" in trabajo.resultado["aviso"]


async def test_un_cli_ya_instalado_se_reporta_y_vuelve_a_fijar_la_sesion(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any, gestor: Any
) -> None:
    """Tras reiniciar, correr de nuevo la tool es la vía declarada: idempotente, sin red."""
    await _lanzar(tmp_path, _instalador(tmp_path, already_existed=True), _config(tmp_path), gateway, sesion, gestor)
    trabajo = await _esperar_trabajo(gestor)

    assert trabajo.resultado["status"] == "already_installed"
    assert trabajo.resultado["success"] is True
    assert os.environ["SYNTHESIS_EXE"] == trabajo.resultado["exe_path"]


async def test_synthesis_status_reporta_la_instalacion(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any, gestor: Any
) -> None:
    await _lanzar(tmp_path, _instalador(tmp_path), _config(tmp_path), gateway, sesion, gestor)
    await _esperar_trabajo(gestor)

    estado = json.loads(await synthesis_status(gestor))["trabajo"]

    assert estado["tipo"] == "instalacion"
    assert estado["estado"] == "exitoso"
    assert estado["resultado"]["exe_path"].endswith(CLI)
    assert estado["resultado"]["status"] == "installed"


# ---------------------------------------------------------------------------
# 2. Fallos: cerrados, sin instalar de más ni tocar la sesión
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
async def test_rutas_invalidas_fallan_cerrado_sin_lanzar_el_trabajo(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any, gestor: Any, caso: str
) -> None:
    inst = _instalador(tmp_path)
    cfg = _config(tmp_path, **_casos_invalidos(tmp_path)[caso])

    entrada = await _lanzar(tmp_path, inst, cfg, gateway, sesion, gestor)

    assert gestor.actual is None, "una toolchain inválida no ocupa la ranura ni abre red"
    inst.ensure_synthesis_cli.assert_not_awaited()
    assert entrada["success"] is False
    assert "synthesis_" in entrada["message"], "el mensaje nombra la clave de config a corregir"
    assert "SYNTHESIS_EXE" not in os.environ
    assert not hasattr(cfg, "synthesis_exe")


async def test_sin_config_falla_cerrado_sin_lanzar(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any, gestor: Any
) -> None:
    inst = _instalador(tmp_path)

    entrada = await _lanzar(tmp_path, inst, None, gateway, sesion, gestor)

    assert gestor.actual is None
    inst.ensure_synthesis_cli.assert_not_awaited()
    assert entrada["success"] is False


async def test_sin_gestor_falla_cerrado_sin_instalar(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any
) -> None:
    """Instalar dentro del round volvería a dejar la instalación a merced del corte de 120 s."""
    inst = _instalador(tmp_path)

    entrada = await _lanzar(tmp_path, inst, _config(tmp_path), gateway, sesion, None)

    inst.ensure_synthesis_cli.assert_not_awaited()
    assert entrada == {"success": False, "message": MOTIVO_SIN_GESTOR}


async def test_con_otro_trabajo_de_synthesis_en_curso_no_lanza_la_instalacion(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any, avisos: AsyncMock
) -> None:
    """Una sola ranura: instalar el CLI mientras corre el pipeline (o al revés) no se admite."""
    liberar = asyncio.Event()

    async def _corrida_lenta(_payload: dict[str, Any]) -> dict[str, Any]:
        await liberar.wait()
        return {"success": True, "message": ""}

    gestor = GestorDeTrabajosDeSynthesis(proveedor_de_entrada=lambda: _corrida_lenta, notificar=avisos)
    corrida = gestor.iniciar(parametros={"create_snapshot": True})
    inst = _instalador(tmp_path)
    try:
        entrada = await _lanzar(tmp_path, inst, _config(tmp_path), gateway, sesion, gestor)

        assert entrada["success"] is False
        assert entrada["trabajo_id"] == corrida["trabajo_id"]
        inst.ensure_synthesis_cli.assert_not_awaited()
    finally:
        liberar.set()
        await gestor.cerrar()


async def test_una_instalacion_en_curso_no_deja_lanzar_el_pipeline(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any, avisos: AsyncMock
) -> None:
    liberar = asyncio.Event()
    inst = _instalador(tmp_path)
    resultado_real = inst.ensure_synthesis_cli.return_value

    async def _lenta(*_a: Any, **_k: Any) -> Any:
        await liberar.wait()
        return resultado_real

    inst.ensure_synthesis_cli.side_effect = _lenta
    entrada_pipeline = AsyncMock(return_value={"success": True, "message": ""})
    gestor = GestorDeTrabajosDeSynthesis(proveedor_de_entrada=lambda: entrada_pipeline, notificar=avisos)
    try:
        instalacion = await _lanzar(tmp_path, inst, _config(tmp_path), gateway, sesion, gestor)

        respuesta = gestor.iniciar(parametros={"create_snapshot": True})

        assert respuesta["success"] is False
        assert respuesta["trabajo_id"] == instalacion["trabajo_id"]
        entrada_pipeline.assert_not_awaited()
    finally:
        liberar.set()
        await gestor.cerrar()


async def test_un_fallo_del_installer_deja_el_trabajo_fallido_y_no_fija_la_sesion(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any, gestor: Any, avisos: AsyncMock
) -> None:
    inst = _instalador(tmp_path, side_effect=ToolInstallError("HITL denegado: synthesis-git-fetch"))
    cfg = _config(tmp_path)

    await _lanzar(tmp_path, inst, cfg, gateway, sesion, gestor)
    trabajo = await _esperar_trabajo(gestor)

    assert trabajo.estado == "fallido"
    assert trabajo.resultado["success"] is False
    assert "HITL denegado" in trabajo.resultado["message"]
    assert normalize_tool_result(trabajo.resultado)["message"] != "error desconocido"
    assert "SYNTHESIS_EXE" not in os.environ
    assert not hasattr(cfg, "synthesis_exe")
    assert "HITL denegado" in avisos.await_args.args[0]


async def test_un_guardado_fallido_degrada_el_resultado_con_el_aviso_de_persistencia(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any, gestor: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mismo contrato que las hermanas: instalado en disco pero sin persistir NO es éxito."""
    llamadas: list[Any] = []

    async def _guardado_que_falla(cfg: Any, ruta: Any) -> None:
        llamadas.append(ruta)
        if len(llamadas) > 1:  # el primero es el de la rama; el del trabajo es el que falla
            raise OSError("disco lleno")

    monkeypatch.setattr("sky_claw.local.local_config.guardar_config_bloqueante", _guardado_que_falla)

    await _lanzar(tmp_path, _instalador(tmp_path), _config(tmp_path), gateway, sesion, gestor)
    trabajo = await _esperar_trabajo(gestor)

    assert trabajo.estado == "fallido"
    assert trabajo.resultado["success"] is False
    assert trabajo.resultado["message"] == _AVISO_PERSISTENCIA
    # El CLI sí quedó: la sesión viva lo usa, y el resultado conserva sus campos estructurados.
    assert os.environ["SYNTHESIS_EXE"] == trabajo.resultado["exe_path"]


async def test_sin_ruta_de_config_el_resultado_tambien_se_degrada(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any, gestor: Any
) -> None:
    await _lanzar(tmp_path, _instalador(tmp_path), _config(tmp_path), gateway, sesion, gestor, config_path=None)
    trabajo = await _esperar_trabajo(gestor)

    assert trabajo.resultado["success"] is False
    assert trabajo.resultado["message"] == _AVISO_PERSISTENCIA


async def test_cerrar_cancela_la_instalacion_viva(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any, avisos: AsyncMock
) -> None:
    inst = _instalador(tmp_path)

    async def _eterna(*_a: Any, **_k: Any) -> Any:
        await asyncio.Event().wait()

    inst.ensure_synthesis_cli.side_effect = _eterna
    gestor = GestorDeTrabajosDeSynthesis(proveedor_de_entrada=lambda: None, notificar=avisos)
    await _lanzar(tmp_path, inst, _config(tmp_path), gateway, sesion, gestor)
    await asyncio.sleep(0)

    await gestor.cerrar()

    assert gestor.actual.estado == "cancelado"
    assert "SYNTHESIS_EXE" not in os.environ


async def test_synthesis_no_esta_en_el_default(
    tmp_path: pathlib.Path, gateway: NetworkGateway, sesion: Any, gestor: Any
) -> None:
    """Opt-in como Community Shaders: compila con red y aprobación, se pide por nombre."""
    inst = _instalador(tmp_path)
    for metodo in ("ensure_loot", "ensure_xedit", "ensure_pandora", "ensure_bodyslide", "ensure_ngio"):
        setattr(inst, metodo, AsyncMock(side_effect=ToolInstallError("no viene al caso")))

    await setup_tools(
        inst, tmp_path / "tools", None, None, None, None, gateway=gateway, session=sesion, synthesis_jobs=gestor
    )

    assert gestor.actual is None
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


def test_el_registry_le_pasa_el_gestor_de_synthesis_a_setup_tools() -> None:
    """Sin el gestor la rama falla cerrada: el descriptor de producción tiene que pasárselo.

    Por AST sobre el ``ToolDescriptor`` de ``setup_tools`` en ``AsyncToolRegistry``: el kwarg
    ``synthesis_jobs`` es ``self._synthesis_jobs``, el MISMO gestor de ``run_synthesis``.
    """
    fuente = (PAQUETE / "app" / "agent" / "tools" / "__init__.py").read_text(encoding="utf-8")
    llamadas = [
        nodo
        for nodo in ast.walk(ast.parse(fuente))
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id == "setup_tools"
    ]
    assert len(llamadas) == 1, "un solo despacho de setup_tools en el registry"
    kwargs = {kw.arg: ast.unparse(kw.value) for kw in llamadas[0].keywords}
    assert kwargs.get("synthesis_jobs") == "self._synthesis_jobs"
