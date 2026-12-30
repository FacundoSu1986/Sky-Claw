"""La instalación guardada debe llegar a los dos resolutores después de arrancar sin variables."""

from __future__ import annotations

import ast
import asyncio
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.agent.tools.external_tools import SUBCARPETA_DEL_CLI_DE_SYNTHESIS, _instalar_synthesis
from sky_claw.app.core.path_resolver import PathResolutionService
from sky_claw.app.orchestrator.supervisor import SupervisorAgent
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.app_context import AppContext, _construir_raices_sandbox
from sky_claw.config import Config
from sky_claw.local.local_config import escribir_campo
from sky_claw.local.tools_installer import SYNTHESIS_CLI_EXE
from tests._pe_sintetico import pe_sintetico
from tests._symlink_guard import symlink_guard


def _cli(raiz: Path) -> Path:
    destino = raiz / SUBCARPETA_DEL_CLI_DE_SYNTHESIS / SYNTHESIS_CLI_EXE
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(pe_sintetico(subsistema=3))
    return destino


@pytest.mark.parametrize("backend", ["standalone", "brokered"])
async def test_guardar_recargar_y_resolver_en_contexto_y_supervisor(tmp_path, monkeypatch, backend):
    monkeypatch.chdir(tmp_path)
    # El instalador escribe directamente en os.environ. Registrar también la ausencia inicial.
    monkeypatch.setenv("SYNTHESIS_EXE", "")
    monkeypatch.delenv("SYNTHESIS_EXE")
    mo2 = tmp_path / "MO2"
    (mo2 / "profiles" / "Default").mkdir(parents=True)
    (mo2 / "mods").mkdir()
    install = tmp_path / "tools"
    cli = _cli(install)
    archivo = tmp_path / "config.toml"
    config = Config(archivo)
    escribir_campo(config, "install_dir", str(install))
    escribir_campo(config, "synthesis_backend", backend)
    instalador = MagicMock()
    instalador.ensure_synthesis_cli = AsyncMock(
        return_value=SimpleNamespace(exe_path=cli, already_existed=True, version="existing")
    )
    resultado = await _instalar_synthesis(
        instalador, install, config, archivo, dotnet=tmp_path / "dotnet.exe", git=tmp_path / "git.exe"
    )
    assert resultado["success"], resultado
    assert "sólo en esta sesión" not in resultado.get("aviso", "")
    monkeypatch.delenv("SYNTHESIS_EXE")
    recargada = Config(archivo)
    assert recargada.synthesis_exe == str(cli)

    from sky_claw.local.tools.synthesis_cableado import resolver_cli_guardado

    validator = PathValidator(roots=_construir_raices_sandbox(mo2, install, None))
    guardado = resolver_cli_guardado(recargada.synthesis_exe, Path(recargada.install_dir), validator)
    servicio = PathResolutionService(validator, synthesis_exe=guardado)
    cableado = AppContext._resolver_cableado_de_synthesis(
        local_cfg=recargada, broker=None, instance_id=None, hitl=None, cli_guardado=guardado
    )
    supervisor = SupervisorAgent(
        profile_name="Default", path_validator=validator, mo2_install_dir=mo2, synthesis_cableado=cableado
    )
    fabrica = supervisor._dispatcher_dependencies.synthesis_service_factory
    por_corrida = fabrica(None, MagicMock())
    resolutores = (servicio, supervisor._synthesis_service._path_resolver, por_corrida._path_resolver)
    assert all(r.get_synthesis_exe() == cli for r in resolutores)
    assert "SYNTHESIS_EXE" not in os.environ
    otro = _cli(install / "otra")
    monkeypatch.setenv("SYNTHESIS_EXE", str(otro))
    assert all(r.get_synthesis_exe() == otro for r in resolutores)
    monkeypatch.setenv("SYNTHESIS_EXE", str(tmp_path / "fuera" / SYNTHESIS_CLI_EXE))
    assert all(r.get_synthesis_exe() is None for r in resolutores)
    monkeypatch.delenv("SYNTHESIS_EXE")
    cli.unlink()
    assert all(r.get_synthesis_exe() is None for r in resolutores)


@pytest.mark.parametrize(
    "caso",
    [
        "fuera",
        "sin_instalacion",
        "relativa",
        "otra_raiz",
        "otra_carpeta",
        "gui",
        "mal_nombre",
        "directorio",
        "ausente",
        "tipo",
    ],
)
def test_no_se_amplia_el_sandbox_por_una_ruta_guardada(tmp_path, caso):
    from sky_claw.local.tools.synthesis_cableado import resolver_cli_guardado

    install = tmp_path / "tools"
    otra = tmp_path / "MO2"
    otra.mkdir()
    cli = _cli(install)
    validador = PathValidator(roots=[otra, install] if caso != "fuera" else [otra])
    ruta = str(cli)
    if caso == "sin_instalacion":
        install = None
    elif caso == "relativa":
        ruta = str(cli.relative_to(tmp_path))
    elif caso == "otra_raiz":
        ruta = str(_cli(otra))
    elif caso == "otra_carpeta":
        ruta = str(_cli(install / "otro"))
    elif caso == "gui":
        cli.write_bytes(pe_sintetico(subsistema=2))
    elif caso == "mal_nombre":
        ruta = str(cli.rename(cli.with_name("Synthesis.exe")))
    elif caso == "directorio":
        cli.unlink()
        cli.mkdir()
    elif caso == "ausente":
        cli.unlink()
    elif caso == "tipo":
        ruta = ["ruta"]
    assert resolver_cli_guardado(ruta, install, validador) is None


@symlink_guard
@pytest.mark.parametrize("carpeta", [True, False])
def test_ni_siquiera_un_enlace_a_otra_raiz_admitida_es_el_cli_guardado(tmp_path, carpeta):
    from sky_claw.local.tools.synthesis_cableado import resolver_cli_guardado

    install = tmp_path / "tools"
    install.mkdir()
    otra = _cli(tmp_path / "MO2")
    cli = install / SUBCARPETA_DEL_CLI_DE_SYNTHESIS / SYNTHESIS_CLI_EXE
    if carpeta:
        cli.parent.symlink_to(otra.parent, target_is_directory=True)
    else:
        cli.parent.mkdir()
        cli.symlink_to(otra)
    assert resolver_cli_guardado(str(cli), install, PathValidator(roots=[tmp_path])) is None


def test_el_cli_guardado_puede_perder_permisos_despues_del_arranque(tmp_path, monkeypatch):
    cli = _cli(tmp_path)
    validador = MagicMock()
    validador.validate.return_value = cli
    servicio = PathResolutionService(validador, synthesis_exe=cli)
    monkeypatch.delenv("SYNTHESIS_EXE", raising=False)
    monkeypatch.setattr(Path, "is_file", MagicMock(side_effect=PermissionError("acceso denegado")))
    assert servicio.get_synthesis_exe() is None


def test_el_arranque_entrega_la_misma_ruta_al_resolutor_y_al_cableado():
    ruta = Path(__file__).resolve().parents[1] / "sky_claw" / "app_context.py"
    llamadas = [n for n in ast.walk(ast.parse(ruta.read_text(encoding="utf-8"))) if isinstance(n, ast.Call)]
    (lectura,) = [n for n in llamadas if ast.unparse(n.func) == "_leer_cli_guardado_de_synthesis"]
    assert len(lectura.args) == 3
    (resolutor,) = [n for n in llamadas if ast.unparse(n.func) == "PathResolutionService"]
    (cableado,) = [n for n in llamadas if ast.unparse(n.func) == "self._resolver_cableado_de_synthesis"]
    assert {k.arg: ast.unparse(k.value) for k in resolutor.keywords}["synthesis_exe"] == "cli_guardado"
    assert {k.arg: ast.unparse(k.value) for k in cableado.keywords}["cli_guardado"] == "cli_guardado"


async def test_el_arranque_acota_el_acceso_al_cli_en_una_unidad_bloqueada(tmp_path, monkeypatch, caplog):
    from sky_claw import app_context

    liberar = threading.Event()
    hilos = []

    def bloqueado(*_args):
        hilos.append(threading.current_thread())
        liberar.wait(timeout=5)
        return tmp_path / "no_usar.exe"

    monkeypatch.setattr(app_context, "resolver_cli_guardado", bloqueado)
    monkeypatch.setattr(app_context, "SEARCH_TIMEOUT_SECONDS", 0.1)
    try:
        lectura = app_context._leer_cli_guardado_de_synthesis("guardado.exe", tmp_path, MagicMock())
        assert await asyncio.wait_for(lectura, timeout=2) is None
        assert len(hilos) == 1 and hilos[0].daemon
        assert any(
            "CLI" in r.message and "Synthesis" in r.message and r.pipeline_stage == 7 and r.tx_id is None
            for r in caplog.records
        )
    finally:
        liberar.set()
        for hilo in hilos:
            hilo.join(timeout=1)


async def test_la_lectura_acotada_recupera_el_cli_autorizado(tmp_path):
    from sky_claw import app_context

    cli = _cli(tmp_path)
    assert await app_context._leer_cli_guardado_de_synthesis(str(cli), tmp_path, PathValidator(roots=[tmp_path])) == cli
