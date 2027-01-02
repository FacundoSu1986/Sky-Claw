"""#668 N3. El arranque real comparte xEdit entre ambos diagnósticos del chat."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from sky_claw.app_context import AppContext
from sky_claw.config import Config, SystemPaths
from sky_claw.local.xedit.runner import XEditRunner, XEditValidationError


@pytest.fixture
async def sesion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest):
    """MO2 portable, juego y herramientas de prueba. Sólo se sustituye el proceso de xEdit."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SKYCLAW_ISOLATED", "1")
    monkeypatch.setenv("SKYCLAW_ISOLATED_MACHINE_ID", "prueba-xedit-chat")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    for clave in ("XEDIT_PATH", "SKYRIM_PATH", "MO2_PATH", "SKYCLAW_ALLOWED_TOOLS"):
        monkeypatch.delenv(clave, raising=False)
    mo2 = tmp_path / "MO2"
    (mo2 / "mods").mkdir(parents=True)
    perfil = mo2 / "profiles" / "Elegido"
    perfil.mkdir(parents=True)
    (perfil / "modlist.txt").write_text("+Un mod con dos plugins\n", encoding="utf-8")
    (perfil / "plugins.txt").write_bytes(b"\xef\xbb\xbf# MO2\r\n*A.esm\r\nApagado.esp\r\n*B.esl\r\n")
    (perfil / "loadorder.txt").write_text("Apagado.esp\n", encoding="utf-8")
    juego = tmp_path / "Skyrim"
    (juego / "Data").mkdir(parents=True)
    (juego / "SkyrimSE.exe").touch()
    for nombre in ("A.esm", "B.esl"):
        (juego / "Data" / nombre).touch()
    tools = tmp_path / "tools"
    tools.mkdir()
    exe = tools / "SSEEdit.exe"
    exe.touch()
    modo = getattr(request, "param", "config")
    if modo == "entorno":
        exe = tmp_path / "otra carpeta" / "SSEEdit.exe"
        exe.parent.mkdir()
        exe.touch()
        monkeypatch.setenv("XEDIT_PATH", str(exe))
    # AppContext incluye el directorio de configuración entre las raíces admitidas.
    config = tmp_path / "config" / "config.toml"
    config.parent.mkdir()
    texto = f"skyrim_path = {json.dumps(str(juego))}\ninstall_dir = {json.dumps(str(tools))}\n"
    if modo == "config":
        texto += f"xedit_exe = {json.dumps(str(exe))}\n"
    config.write_text(texto, encoding="utf-8")
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_FILE", config)
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_DIR", config.parent)
    llamadas: list[tuple[XEditRunner, list[str]]] = []

    async def proceso(self: XEditRunner, args: list[str], **kwargs: Any) -> tuple[str, str, int, bool]:
        llamadas.append((self, args))
        lineas = (
            "[00:00] Background Loader: [A.esm] File loaded (CRC32:11223344)\n"
            "[00:01] Background Loader: [B.esl] File loaded (CRC32:55667788)\n"
            "CONFLICT|00012345|Espada|WEAP|B.esl|A.esm\nSUMMARY|total_conflicts=1|critical=0|minor=1\n"
        )
        (lista,) = [Path(a[3:]) for a in args if a.startswith("-P:")]
        assert lista.parent.parent == SystemPaths.runtime_state_dir() / "xedit_chat"
        assert lista.parent.name.startswith("lectura-")
        assert lista.name == "plugins.txt"
        assert lista.read_bytes() == b"*A.esm\r\n*B.esl\r\n"
        return lineas, "", 0, True

    monkeypatch.setattr(XEditRunner, "_execute_headless", proceso)
    ctx = AppContext(
        argparse.Namespace(
            db_path=tmp_path / "test.db",
            mo2_root=mo2,
            profile="Elegido",
            loot_exe=None,
            operator_chat_id=None,
            staging_dir=None,
            provider=None,
            xedit_exe=exe if modo == "cli" else None,
            install_dir=tools,
        )
    )
    try:
        await ctx.start_minimal()
        await ctx.start_full()
        assert ctx.tool_registry is not None
        yield ctx.tool_registry, exe, llamadas
    finally:
        await ctx.stop()


SCRIPT = {"script_name": "list_all_conflicts.pas", "plugins": ["A.esm", "B.esl"]}
ANALISIS = "analyze_esp_conflicts"
DIAGNOSTICO = "run_xedit_script"


@pytest.mark.parametrize("sesion", ["config", "cli", "entorno"], indirect=True)
async def test_arranque_real_comparte_un_runner_y_stagea_el_script(sesion: Any) -> None:
    chat, exe, llamadas = sesion
    assert not llamadas
    assert not (exe.parent / "Edit Scripts").exists()
    diagnostico, analisis = await asyncio.gather(
        chat.execute(DIAGNOSTICO, SCRIPT), chat.execute(ANALISIS, {"plugins": SCRIPT["plugins"]})
    )
    resultado = json.loads(diagnostico)
    assert resultado.get("success") is True, resultado
    assert resultado["summary"]["total_conflicts"] == 1
    assert json.loads(analisis)["total_conflicts"] == 1
    assert len(llamadas) == 2
    assert llamadas[0][0] is llamadas[1][0]
    for runner, args in llamadas:
        assert runner.xedit_path == exe
        assert args[0] == str(exe)
        (lista,) = [Path(a[3:]) for a in args if a.startswith("-P:")]
        assert not lista.parent.exists()
        assert "-script:list_all_conflicts.pas" in args
        assert f"-D:{exe.parents[1] / 'Skyrim' / 'Data'}" in args
    assert (exe.parent / "Edit Scripts" / "list_all_conflicts.pas").is_file()


async def test_sin_lista_usa_los_activos_del_perfil_de_la_sesion(sesion: Any) -> None:
    chat, _, llamadas = sesion
    respuesta = json.loads(await chat.execute(ANALISIS, {"profile": "Default"}))
    assert respuesta.get("total_conflicts") == 1, respuesta
    assert len(llamadas) == 1
    assert any(a.startswith("-P:") for a in llamadas[0][1])


@pytest.mark.parametrize("sesion", ["sin_configurar"], indirect=True)
async def test_instalacion_posterior_sin_reiniciar_y_sin_cachear_el_fallo(sesion: Any) -> None:
    from sky_claw.local.local_config import escribir_campo

    chat, exe, llamadas = sesion
    for nombre, args in ((ANALISIS, {}), (DIAGNOSTICO, SCRIPT)):
        assert "error" in json.loads(await chat.execute(nombre, args))
    assert not llamadas
    escribir_campo(chat._local_cfg, "xedit_exe", str(exe))
    respuesta = json.loads(await chat.execute(DIAGNOSTICO, SCRIPT))
    assert respuesta.get("success") is True, respuesta
    assert len(llamadas) == 1


async def test_denegados_no_llegan_a_xedit(sesion: Any) -> None:
    chat, exe, llamadas = sesion
    with pytest.raises(ValidationError):
        await chat.execute(DIAGNOSTICO, {**SCRIPT, "script_name": "mi_script.pas"})
    for script in ("list_grass_worldspaces.pas", "list_zero_bound_grass.pas"):
        respuesta = json.loads(await chat.execute(DIAGNOSTICO, {**SCRIPT, "script_name": script}))
        assert respuesta["success"] is False and "USVFS" in respuesta["error"]
    chat._allowed_tools = set()
    with pytest.raises(PermissionError):
        await chat.execute(ANALISIS, {})
    assert not llamadas
    assert not (exe.parent / "Edit Scripts").exists()


async def test_una_ruta_retirada_no_revive_por_la_cache_ni_por_el_valor_de_arranque(
    sesion: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sky_claw.local.local_config import escribir_campo

    chat, exe, llamadas = sesion
    assert json.loads(await chat.execute(DIAGNOSTICO, SCRIPT))["success"]
    escribir_campo(chat._local_cfg, "xedit_exe", "")
    for nombre, args in ((ANALISIS, {}), (DIAGNOSTICO, SCRIPT)):
        assert "error" in json.loads(await chat.execute(nombre, args))
    assert len(llamadas) == 1
    otro = exe.parent / "xEdit.exe"
    otro.touch()
    escribir_campo(chat._local_cfg, "xedit_exe", str(otro))
    assert json.loads(await chat.execute(ANALISIS, {}))["total_conflicts"] == 1
    assert llamadas[-1][0].xedit_path == otro
    assert llamadas[0][0] is not llamadas[-1][0]
    monkeypatch.setenv("XEDIT_PATH", str(exe.parent / "ausente" / "SSEEdit.exe"))
    assert "error" in json.loads(await chat.execute(ANALISIS, {}))
    assert len(llamadas) == 2


async def test_un_plugin_ausente_o_solo_virtual_no_da_un_informe_limpio(sesion: Any) -> None:
    chat, exe, llamadas = sesion
    for nombre in (DIAGNOSTICO, ANALISIS):
        respuesta = json.loads(await chat.execute(nombre, {**SCRIPT, "plugins": ["A.esm", "SoloVirtual.esp"]}))
        assert "Data" in respuesta["error"] and "MO2" in respuesta["error"]
        assert "total_conflicts" not in respuesta
    assert not llamadas and not (exe.parent / "Edit Scripts").exists()


async def test_sin_activos_no_usa_modlist_ni_loadorder_y_un_perfil_ilegible_falla_cerrado(sesion: Any) -> None:
    chat, exe, llamadas = sesion
    perfil = exe.parents[1] / "MO2" / "profiles" / "Elegido"
    (perfil / "modlist.txt").write_text("+B.esl\n", encoding="utf-8")
    (perfil / "loadorder.txt").write_text("A.esm\n", encoding="utf-8")
    for contenido in ("# Ninguno\nA.esm\n", "*../A.esm\n", "*-opcion.esp\n"):
        (perfil / "plugins.txt").write_text(contenido, encoding="utf-8")
        assert "error" in json.loads(await chat.execute(ANALISIS, {}))
    (perfil / "plugins.txt").unlink()
    assert "error" in json.loads(await chat.execute(ANALISIS, {}))
    assert not llamadas and not (exe.parent / "Edit Scripts").exists()


async def test_la_configuracion_no_amplia_las_raices_ni_admite_otro_binario(sesion: Any) -> None:
    from sky_claw.local.local_config import escribir_campo

    chat, exe, llamadas = sesion
    fuera = exe.parents[1] / "externo" / "SSEEdit.exe"
    fuera.parent.mkdir()
    fuera.touch()
    assert not any(fuera.is_relative_to(raiz) for raiz in chat._path_validator.roots)
    otro = exe.parent / "otro.exe"
    otro.touch()
    for invalido in (fuera, otro, exe.parent):
        escribir_campo(chat._local_cfg, "xedit_exe", str(invalido))
        respuesta = json.loads(await chat.execute(DIAGNOSTICO, SCRIPT))
        assert respuesta["success"] is False
        assert str(invalido) not in respuesta["error"]
        assert not (invalido.parent / "Edit Scripts").exists()
    assert not llamadas


@pytest.mark.parametrize("plugins", [[], ["-opcion.esp"], ["A.esm", "B.esl\n"], ["A.esm", "../B.esl"]])
async def test_la_seleccion_privada_se_valida_antes_de_buscar_el_ejecutable(tmp_path: Path, plugins: list[str]) -> None:
    runner = XEditRunner(tmp_path / "SSEEdit.exe", tmp_path, tmp_path, seleccion_privada=True)
    with pytest.raises(XEditValidationError):
        await runner.run_script("list_all_conflicts.pas", plugins)
    assert not list(tmp_path.iterdir())


async def test_la_carga_se_coteja_con_la_misma_seleccion_que_se_envio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exe = tmp_path / "SSEEdit.exe"
    exe.touch()
    runner = XEditRunner(exe, tmp_path, tmp_path, seleccion_privada=True)
    solicitados = ["A.esm", "B.esl"]

    async def proceso(args: list[str], **kwargs: Any) -> tuple[str, str, int, bool]:
        archivo = next(Path(a[3:]) for a in args if a.startswith("-P:"))
        assert archivo.read_bytes() == b"*A.esm\r\n*B.esl\r\n"
        # El llamador reutiliza su lista mientras se espera al subproceso.
        solicitados.pop()
        return (
            "[00:01] Background Loader: [A.esm] File loaded (CRC32:1A2B3C4D)\n"
            "SUMMARY|total_conflicts=0|critical=0|minor=0\n",
            "",
            0,
            True,
        )

    monkeypatch.setattr(runner, "_execute_headless", proceso)
    with pytest.raises(XEditValidationError, match="carga"):
        await runner.run_script("list_all_conflicts.pas", solicitados)
    assert solicitados == ["A.esm"]
    assert not list(tmp_path.glob("lectura-*"))


async def test_no_acepta_un_resumen_valido_si_xedit_omitio_un_plugin(
    sesion: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat, exe, _ = sesion
    listas: list[Path] = []

    async def parcial(self: XEditRunner, args: list[str], **kwargs: Any) -> tuple[str, str, int, bool]:
        listas.append(next(Path(a[3:]) for a in args if a.startswith("-P:")))
        return (
            "[00:01] Background Loader: [A.esm] File loaded (CRC32:1A2B3C4D)\n"
            "[00:01] Background Loader: [B.esl] Loading file\n"
            "SUMMARY|total_conflicts=0|critical=0|minor=0\n",
            "",
            0,
            True,
        )

    monkeypatch.setattr(XEditRunner, "_execute_headless", parcial)
    for nombre, args in ((ANALISIS, {}), (DIAGNOSTICO, SCRIPT)):
        respuesta = json.loads(await chat.execute(nombre, args))
        assert "carga" in respuesta["error"] and "total_conflicts" not in respuesta
    assert len(set(listas)) == 2 and all(not archivo.parent.exists() for archivo in listas)
    assert (exe.parents[1] / "MO2" / "profiles" / "Elegido" / "plugins.txt").read_bytes().startswith(b"\xef\xbb\xbf")


async def test_la_cancelacion_del_proveedor_se_propaga(sesion: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    chat, _, llamadas = sesion

    def cancelar(plugins: list[str]) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(chat, "_xedit_runner_provider", cancelar)
    for nombre in (DIAGNOSTICO, ANALISIS):
        with pytest.raises(asyncio.CancelledError):
            await chat.execute(nombre, SCRIPT)
    assert not llamadas


def test_toda_composicion_y_ambos_diagnosticos_usan_el_mismo_proveedor() -> None:
    """Enumerar los puntos de construcción y la familia evita un arreglo parcial del registro."""
    import ast
    import inspect
    import textwrap

    from sky_claw.app.agent.tools import AsyncToolRegistry

    raiz = Path(__file__).resolve().parents[1] / "sky_claw"
    sitios = []
    for archivo in raiz.rglob("*.py"):
        fuente = archivo.read_text(encoding="utf-8-sig")
        if "AsyncToolRegistry" not in fuente:
            continue
        for nodo in ast.walk(ast.parse(fuente)):
            if isinstance(nodo, ast.Call) and ast.unparse(nodo.func).split(".")[-1] == "AsyncToolRegistry":
                sitios.append(archivo.relative_to(raiz).as_posix())
                assert {k.arg for k in nodo.keywords} & {"xedit_runner", "xedit_runner_provider"} == {
                    "xedit_runner_provider"
                }
    assert sitios == ["app_context.py"]
    arbol = ast.parse(textwrap.dedent(inspect.getsource(AsyncToolRegistry._register_builtins)))
    familia = {
        ast.literal_eval(next(k.value for k in nodo.keywords if k.arg == "name"))
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call)
        and isinstance(nodo.func, ast.Name)
        and nodo.func.id == "ToolDescriptor"
        and any(isinstance(n, ast.Attribute) and n.attr == "_diagnostico_xedit" for n in ast.walk(nodo))
    }
    assert familia == {ANALISIS, DIAGNOSTICO}
