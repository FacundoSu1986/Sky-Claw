"""PR-4b3 (ADR 0019 §2.6 «Modo dual»): el ``SynthesisPreset`` por perfil, de punta a punta.

Propiedades del mecanismo, cada una con su ancla:

1. *El preset es de UN (settings, perfil).* Vive en
   ``runtime_state_dir()/synthesis_presets/<sha256(settings, perfil)>.json``: el nombre es un hash, así
   que ningún perfil escapa del directorio, y no depende del ``cwd``. El perfil viaja DENTRO del preset
   y se verifica al cargarlo: un preset de otro perfil falla cerrado.
2. *La Fase 1 lo lee en la corrida, no en el arranque.* ``PreparadorFase1.preparar`` carga el preset del
   ``settings_path`` y el perfil EXACTOS de esa corrida (el perfil recién se conoce ahí). Sin preset, los
   pins quedan vacíos y un tag/rama dinámico falla con el error de siempre («fijá el SynthesisPreset»);
   un preset corrupto o ajeno falla cerrado sin crear nada.
3. *Fijar y correr resuelven el mismo perfil.* Servicio y tool del agente comparten
   ``resolver_perfil_de_synthesis``: dos reglas distintas fijarían un preset que la corrida no encuentra.
4. *Una sola superficie fija presets: el agente.* ``fijar_preset_synthesis`` es un tercer tipo de trabajo
   en el MISMO gestor de ``run_synthesis`` (``git ls-remote`` + HITL superan el round de 120 s del
   router), y el censo AST de llamadores de ``fijar_preset``/``guardar_preset`` lo congela.
"""

from __future__ import annotations

import ast
import asyncio
import json
import pathlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.agent.tools.synthesis_tools import (
    AVISO_PRESET_SIN_EFECTO_EN_STANDALONE,
    MOTIVO_SIN_GESTOR,
    GestorDeTrabajosDeSynthesis,
    iniciar_fijar_preset_synthesis,
    iniciar_run_synthesis,
    synthesis_status,
)
from sky_claw.app.security.hitl import Decision
from sky_claw.config import SystemPaths
from sky_claw.local.tools import synthesis_fase1 as f1
from sky_claw.local.tools import synthesis_fuentes_git as sg
from sky_claw.local.tools import synthesis_presets as sp
from sky_claw.local.tools.synthesis_cableado import raiz_de_presets_de_synthesis, resolver_cableado_de_synthesis
from sky_claw.local.tools.synthesis_runner import SynthesisExecutionError
from sky_claw.local.tools.synthesis_service import PerfilDeSynthesis, resolver_perfil_de_synthesis
from tests._pe_sintetico import pe_sintetico
from tests.test_synthesis_fase1 import _Fakes, _perfil
from tests.test_synthesis_presets import _SHA_B, _git_patcher, _Hitl, _LsRemote

REPO = pathlib.Path(__file__).resolve().parents[1]
PAQUETE = REPO / "sky_claw"

_PIN = {sg.ref_remoto("https://github.com/autor/repo", "tag", "v1"): _SHA_B}


def _guardar(
    directorio: pathlib.Path, settings: pathlib.Path, perfil: str, *, perfil_interno: str | None = None
) -> None:
    destino = sp.ruta_del_preset(directorio, settings, perfil)
    sp.guardar_preset(destino, sp.SynthesisPreset(perfil=perfil_interno or perfil, pins=dict(_PIN)))


# ---------------------------------------------------------------------------
# 1. Ubicación: hash de (settings, perfil), sin traversal ni cwd
# ---------------------------------------------------------------------------


def test_los_presets_viven_en_el_estado_durable_por_usuario() -> None:
    assert raiz_de_presets_de_synthesis() == SystemPaths.runtime_state_dir() / "synthesis_presets"


@pytest.mark.parametrize("perfil", ["Default", "../../fuera", "a/b", "C:\\x", "con espacios", "Ñandú"])
def test_la_ruta_del_preset_es_un_hash_directo_bajo_el_directorio(tmp_path: pathlib.Path, perfil: str) -> None:
    ruta = sp.ruta_del_preset(tmp_path / "presets", tmp_path / "PipelineSettings.json", perfil)

    assert ruta.parent == tmp_path / "presets"
    assert len(ruta.stem) == 64 and all(c in "0123456789abcdef" for c in ruta.stem)
    assert ruta.suffix == ".json"


def test_la_clave_distingue_perfil_y_settings_y_normaliza_la_ruta(tmp_path: pathlib.Path) -> None:
    directorio = tmp_path / "presets"
    (tmp_path / "sub").mkdir()
    settings = tmp_path / "PipelineSettings.json"

    base = sp.ruta_del_preset(directorio, settings, "Default")

    assert sp.ruta_del_preset(directorio, settings, "Otro") != base
    assert sp.ruta_del_preset(directorio, tmp_path / "Otra.json", "Default") != base
    assert sp.ruta_del_preset(directorio, tmp_path / "sub" / ".." / "PipelineSettings.json", "Default") == base


def test_la_clave_no_depende_del_cwd(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    settings = tmp_path / "PipelineSettings.json"
    monkeypatch.chdir(tmp_path / "a")
    desde_a = sp.ruta_del_preset(tmp_path / "presets", settings, "Default")
    monkeypatch.chdir(tmp_path / "b")
    assert sp.ruta_del_preset(tmp_path / "presets", settings, "Default") == desde_a


@pytest.mark.parametrize("perfil", ["", "   "])
def test_un_perfil_vacio_no_tiene_preset(tmp_path: pathlib.Path, perfil: str) -> None:
    with pytest.raises(sp.PresetError):
        sp.ruta_del_preset(tmp_path, tmp_path / "s.json", perfil)


# ---------------------------------------------------------------------------
# 2. Carga por perfil: ausente → None; ajeno o corrupto → fail-closed
# ---------------------------------------------------------------------------


def test_sin_preset_la_carga_devuelve_none(tmp_path: pathlib.Path) -> None:
    assert sp.cargar_preset_del_perfil(tmp_path / "presets", tmp_path / "s.json", "Default") is None


def test_el_preset_del_perfil_se_carga_tal_cual(tmp_path: pathlib.Path) -> None:
    _guardar(tmp_path / "presets", tmp_path / "s.json", "Default")

    preset = sp.cargar_preset_del_perfil(tmp_path / "presets", tmp_path / "s.json", "Default")

    assert preset == sp.SynthesisPreset(perfil="Default", pins=_PIN)


def test_un_preset_de_otro_perfil_en_la_ruta_falla_cerrado(tmp_path: pathlib.Path) -> None:
    _guardar(tmp_path / "presets", tmp_path / "s.json", "Default", perfil_interno="Otro")

    with pytest.raises(sp.PresetError, match="Otro"):
        sp.cargar_preset_del_perfil(tmp_path / "presets", tmp_path / "s.json", "Default")


def test_un_preset_corrupto_falla_cerrado(tmp_path: pathlib.Path) -> None:
    destino = sp.ruta_del_preset(tmp_path / "presets", tmp_path / "s.json", "Default")
    destino.parent.mkdir(parents=True)
    destino.write_text("{no es json", encoding="utf-8")

    with pytest.raises(sp.PresetError):
        sp.cargar_preset_del_perfil(tmp_path / "presets", tmp_path / "s.json", "Default")


# ---------------------------------------------------------------------------
# 3. La Fase 1 carga el preset de la corrida
# ---------------------------------------------------------------------------


def _preparador(tmp_path: pathlib.Path, **cambios: Any) -> f1.PreparadorFase1:
    (tmp_path / "raiz").mkdir(exist_ok=True)
    kwargs: dict[str, Any] = {
        "dotnet": tmp_path / "d.exe",
        "git": tmp_path / "g.exe",
        "cache_raiz": tmp_path / "c",
        "hitl": object(),
        "raiz_shims": tmp_path / "raiz",
        "directorio_de_presets": tmp_path / "presets",
    }
    kwargs.update(cambios)
    return f1.PreparadorFase1(**kwargs)


def _capturar_fase1(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    capturas: list[dict[str, Any]] = []

    async def _falso(*args: Any, **kw: Any) -> f1.ResultadoFase1:
        capturas.append({"args": args, **kw})
        exe = kw["directorio_shims"] / "00-g" / "SkyClawSynthesisShim.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"MZ")
        return f1.ResultadoFase1(ejecutables={"g": exe})

    monkeypatch.setattr(f1, "preparar_fase1", _falso)
    return capturas


async def test_la_corrida_usa_los_pins_del_preset_de_su_settings_y_perfil(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capturas = _capturar_fase1(monkeypatch)
    _guardar(tmp_path / "presets", tmp_path / "s.json", "Default")
    otro = {sg.ref_remoto("https://github.com/autor/otro", "tag", "v9"): "c" * 40}
    sp.guardar_preset(
        sp.ruta_del_preset(tmp_path / "presets", tmp_path / "s.json", "Otro"), sp.SynthesisPreset("Otro", otro)
    )

    await _preparador(tmp_path).preparar(tmp_path / "s.json", "Default", ["g"])
    await _preparador(tmp_path).preparar(tmp_path / "s.json", "Otro", ["g"])

    assert [c["pins"] for c in capturas] == [_PIN, otro]


async def test_sin_preset_la_corrida_va_sin_pins(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    capturas = _capturar_fase1(monkeypatch)

    await _preparador(tmp_path).preparar(tmp_path / "s.json", "Default", ["g"])

    assert capturas[0]["pins"] == {}


async def test_sin_preset_un_tag_dinamico_falla_con_el_error_de_siempre(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _perfil(tmp_path, [_git_patcher(PatcherVersioning="Tag", TargetTag="v1")])
    fakes = _Fakes(tmp_path)
    monkeypatch.setattr(f1, "obtener_fuentes_git", fakes.bajar)
    monkeypatch.setattr(f1, "compilar_patcher_local", fakes.compilar)

    with pytest.raises(f1.Fase1Error, match="fijá el SynthesisPreset"):
        await _preparador(tmp_path).preparar(settings, "Default", ["g"])
    assert fakes.descargas == []


@pytest.mark.parametrize("caso", ["otro_perfil", "corrupto"])
async def test_un_preset_ajeno_o_corrupto_falla_cerrado_sin_crear_la_corrida(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, caso: str
) -> None:
    capturas = _capturar_fase1(monkeypatch)
    if caso == "otro_perfil":
        _guardar(tmp_path / "presets", tmp_path / "s.json", "Default", perfil_interno="Otro")
    else:
        destino = sp.ruta_del_preset(tmp_path / "presets", tmp_path / "s.json", "Default")
        destino.parent.mkdir(parents=True)
        destino.write_text("[]", encoding="utf-8")
    prep = _preparador(tmp_path)

    with pytest.raises(f1.Fase1Error, match="SynthesisPreset"):
        await prep.preparar(tmp_path / "s.json", "Default", ["g"])

    assert capturas == []
    assert list((tmp_path / "raiz").iterdir()) == []


def test_pins_fijos_y_directorio_de_presets_son_excluyentes(tmp_path: pathlib.Path) -> None:
    with pytest.raises(ValueError):
        _preparador(tmp_path, pins=dict(_PIN))


def test_el_cableado_del_arranque_le_da_a_la_fase1_el_directorio_de_presets(tmp_path: pathlib.Path) -> None:
    dotnet = tmp_path / "dotnet" / "dotnet.exe"
    dotnet.parent.mkdir(parents=True)
    dotnet.write_bytes(pe_sintetico(maquina=0x8664))
    git = tmp_path / "git.exe"
    git.write_bytes(b"git")

    cableado = resolver_cableado_de_synthesis(
        backend="brokered",
        broker=MagicMock(),
        instance_id="i",
        dotnet=str(dotnet),
        git=str(git),
        cache_raiz=tmp_path / "cache",
        hitl=MagicMock(),
    )

    assert isinstance(cableado.preparador_fase1, f1.PreparadorFase1)
    assert cableado.preparador_fase1.directorio_de_presets == raiz_de_presets_de_synthesis()
    assert cableado.preparador_fase1.pins is None


# ---------------------------------------------------------------------------
# 4. Un solo resolvedor de (settings, perfil) para la corrida y para fijar
# ---------------------------------------------------------------------------


def _resolutor(perfil: object = "Default") -> Any:
    return SimpleNamespace(get_active_profile=lambda: perfil)


@pytest.fixture
def _sin_env_de_synthesis(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SYNTHESIS_PROFILE_IDENTIFIER", raising=False)
    monkeypatch.delenv("SYNTHESIS_PIPELINE_SETTINGS", raising=False)


@pytest.mark.usefixtures("_sin_env_de_synthesis")
def test_sin_overrides_usa_el_perfil_de_mo2_y_el_settings_del_cwd(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    assert resolver_perfil_de_synthesis(_resolutor(" Default ")) == PerfilDeSynthesis(
        mo2_profile="Default", synthesis_profile="Default", settings_path=tmp_path / "PipelineSettings.json"
    )


@pytest.mark.usefixtures("_sin_env_de_synthesis")
def test_el_entorno_manda_sobre_mo2_y_el_override_sobre_el_entorno(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SYNTHESIS_PROFILE_IDENTIFIER", " Env ")
    monkeypatch.setenv("SYNTHESIS_PIPELINE_SETTINGS", str(tmp_path / "env.json"))

    por_env = resolver_perfil_de_synthesis(_resolutor())
    por_override = resolver_perfil_de_synthesis(
        _resolutor(), synthesis_profile_identifier="Ov", synthesis_settings_path=tmp_path / "ov.json"
    )

    assert (por_env.synthesis_profile, por_env.settings_path) == ("Env", tmp_path / "env.json")
    assert (por_override.synthesis_profile, por_override.settings_path) == ("Ov", tmp_path / "ov.json")
    assert por_env.mo2_profile == por_override.mo2_profile == "Default"


@pytest.mark.usefixtures("_sin_env_de_synthesis")
@pytest.mark.parametrize("perfil_mo2", ["", "  ", None, "../x", "a/b"])
def test_un_perfil_de_mo2_inseguro_o_vacio_falla_cerrado(perfil_mo2: object) -> None:
    with pytest.raises(SynthesisExecutionError):
        resolver_perfil_de_synthesis(_resolutor(perfil_mo2))


@pytest.mark.usefixtures("_sin_env_de_synthesis")
def test_un_identificador_de_synthesis_vacio_falla_cerrado(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYNTHESIS_PROFILE_IDENTIFIER", "  ")
    with pytest.raises(SynthesisExecutionError, match="SYNTHESIS_PROFILE_IDENTIFIER"):
        resolver_perfil_de_synthesis(_resolutor())


def _funciones_que_nombran(ruta: pathlib.Path, texto: str) -> set[str]:
    """Funciones de nivel módulo o método cuyo cuerpo contiene el literal *texto*."""
    arbol = ast.parse(ruta.read_text(encoding="utf-8"))
    duenas: set[str] = set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for hijo in ast.walk(nodo):
                if isinstance(hijo, ast.Constant) and hijo.value == texto:
                    duenas.add(nodo.name)
    return duenas


@pytest.mark.parametrize("variable", ["SYNTHESIS_PROFILE_IDENTIFIER", "SYNTHESIS_PIPELINE_SETTINGS"])
def test_el_servicio_lee_settings_y_perfil_solo_desde_el_resolvedor_compartido(variable: str) -> None:
    """Si el servicio vuelve a leer el entorno por su cuenta, fijar y correr pueden divergir."""
    ruta = PAQUETE / "local" / "tools" / "synthesis_service.py"
    assert _funciones_que_nombran(ruta, variable) == {"resolver_perfil_de_synthesis"}


def _llamadores(nombre: str) -> set[str]:
    """Archivos de ``sky_claw/`` que referencian *nombre* (llamada, import o atributo); la definición no cuenta."""
    archivos: set[str] = set()
    for ruta in sorted(PAQUETE.rglob("*.py")):
        arbol = ast.parse(ruta.read_text(encoding="utf-8"), filename=str(ruta))
        for nodo in ast.walk(arbol):
            usado = (isinstance(nodo, ast.Name) and nodo.id == nombre and isinstance(nodo.ctx, ast.Load)) or (
                isinstance(nodo, ast.Attribute) and nodo.attr == nombre and isinstance(nodo.ctx, ast.Load)
            )
            importado = isinstance(nodo, ast.ImportFrom) and any(a.name == nombre for a in nodo.names)
            if usado or importado:
                archivos.add(ruta.relative_to(REPO).as_posix())
    return archivos


def test_corrida_y_fijacion_son_los_unicos_llamadores_del_resolvedor() -> None:
    assert _llamadores("resolver_perfil_de_synthesis") == {
        "sky_claw/local/tools/synthesis_service.py",
        "sky_claw/app/agent/tools/synthesis_tools.py",
    }


# ---------------------------------------------------------------------------
# 5. Una sola superficie fija presets: el agente
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("nombre", ["fijar_preset", "guardar_preset"])
def test_el_unico_llamador_de_fijar_y_guardar_preset_es_el_agente(nombre: str) -> None:
    """Una superficie nueva (p. ej. un «Fijar preset» en la GUI) rompe el ancla hasta tener su receta."""
    assert _llamadores(nombre) == {"sky_claw/app/agent/tools/synthesis_tools.py"}


# ---------------------------------------------------------------------------
# 6. Tool del agente: tercer tipo de trabajo del gestor
# ---------------------------------------------------------------------------


@pytest.fixture
def estado(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """El estado durable por usuario apunta a ``tmp_path``; settings y perfil salen del entorno."""
    raiz = tmp_path / "estado"
    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: raiz))
    monkeypatch.delenv("SYNTHESIS_PROFILE_IDENTIFIER", raising=False)
    settings = _perfil(tmp_path, [_git_patcher(PatcherVersioning="Tag", TargetTag="v1")])
    monkeypatch.setenv("SYNTHESIS_PIPELINE_SETTINGS", str(settings))
    monkeypatch.setattr(sg, "run_capture", _LsRemote({"https://github.com/autor/repo refs/tags/v1": _SHA_B}))
    return settings


@pytest.fixture
async def gestor() -> Any:
    gestor = GestorDeTrabajosDeSynthesis(proveedor_de_entrada=lambda: AsyncMock(), notificar=AsyncMock())
    yield gestor
    await gestor.cerrar()


def _cfg(tmp_path: pathlib.Path, **cambios: Any) -> SimpleNamespace:
    dotnet = tmp_path / "dotnet" / "dotnet.exe"
    dotnet.parent.mkdir(parents=True, exist_ok=True)
    dotnet.write_bytes(pe_sintetico(maquina=0x8664))
    git = tmp_path / "git" / "git.exe"
    git.parent.mkdir(parents=True, exist_ok=True)
    git.write_bytes(b"git")
    campos: dict[str, Any] = {"synthesis_dotnet_path": str(dotnet), "synthesis_git_path": str(git)}
    campos.update(cambios)
    return SimpleNamespace(**campos)


async def _fijar(gestor: Any, tmp_path: pathlib.Path, **cambios: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"path_resolver": _resolutor(), "hitl": _Hitl(), "local_cfg": _cfg(tmp_path)}
    kwargs.update(cambios)
    return json.loads(await iniciar_fijar_preset_synthesis(gestor, **kwargs))


async def _terminar(gestor: GestorDeTrabajosDeSynthesis) -> Any:
    trabajo = gestor.actual
    assert trabajo is not None and trabajo.tarea is not None
    await trabajo.tarea
    return trabajo


async def test_fijar_responde_con_un_trabajo_de_tipo_preset(
    tmp_path: pathlib.Path, estado: pathlib.Path, gestor: Any
) -> None:
    respuesta = await _fijar(gestor, tmp_path)

    assert respuesta["success"] is True and respuesta["message"] == ""
    assert respuesta["trabajo_id"] == gestor.actual.id
    assert gestor.actual.tipo == "preset"
    assert "synthesis_status" in respuesta["instrucciones"]


async def test_el_trabajo_guarda_el_preset_que_la_corrida_despues_encuentra(
    tmp_path: pathlib.Path, estado: pathlib.Path, gestor: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _fijar(gestor, tmp_path)
    trabajo = await _terminar(gestor)

    assert trabajo.estado == "exitoso", trabajo.resultado
    assert trabajo.resultado["success"] is True
    assert trabajo.resultado["perfil"] == "Default"
    preset = sp.cargar_preset_del_perfil(raiz_de_presets_de_synthesis(), estado, "Default")
    assert preset is not None and preset.pins == _PIN

    # La corrida, con el settings y el perfil que resuelve el servicio, lee ESE preset.
    capturas = _capturar_fase1(monkeypatch)
    perfil = resolver_perfil_de_synthesis(_resolutor())
    await _preparador(tmp_path, directorio_de_presets=raiz_de_presets_de_synthesis()).preparar(
        perfil.settings_path, perfil.synthesis_profile, ["g"]
    )
    assert capturas[0]["pins"] == _PIN


async def test_el_estado_reporta_el_preset_fijado(tmp_path: pathlib.Path, estado: pathlib.Path, gestor: Any) -> None:
    await _fijar(gestor, tmp_path)
    await _terminar(gestor)

    trabajo = json.loads(await synthesis_status(gestor))["trabajo"]

    assert trabajo["tipo"] == "preset"
    assert trabajo["resultado"]["perfil"] == "Default"
    assert trabajo["resultado"]["pins"] == 1


@pytest.mark.parametrize(
    ("backend", "con_aviso"),
    [(None, True), ("standalone", True), (" Standalone ", True), ("brokered", False)],
    ids=["default", "standalone", "standalone_normalizado", "brokered"],
)
async def test_en_standalone_el_resultado_avisa_que_el_preset_no_se_aplica(
    tmp_path: pathlib.Path, estado: pathlib.Path, gestor: Any, backend: str | None, con_aviso: bool
) -> None:
    """Review Codex #1086: solo la Fase 1 (brokered) consume el preset; prometerlo en standalone es falso."""
    cfg = _cfg(tmp_path) if backend is None else _cfg(tmp_path, synthesis_backend=backend)
    await _fijar(gestor, tmp_path, local_cfg=cfg)
    trabajo = await _terminar(gestor)

    assert trabajo.estado == "exitoso"
    if con_aviso:
        assert trabajo.resultado["aviso"] == AVISO_PRESET_SIN_EFECTO_EN_STANDALONE
        estado_llm = json.loads(await synthesis_status(gestor))["trabajo"]["resultado"]
        assert estado_llm["aviso"] == AVISO_PRESET_SIN_EFECTO_EN_STANDALONE
    else:
        assert "aviso" not in trabajo.resultado


async def test_sin_aprobacion_el_trabajo_falla_y_no_escribe_preset(
    tmp_path: pathlib.Path, estado: pathlib.Path, gestor: Any
) -> None:
    await _fijar(gestor, tmp_path, hitl=_Hitl(Decision.DENIED))
    trabajo = await _terminar(gestor)

    assert trabajo.estado == "fallido"
    assert trabajo.resultado["success"] is False and "aprob" in trabajo.resultado["message"]
    assert not raiz_de_presets_de_synthesis().exists() or not any(raiz_de_presets_de_synthesis().iterdir())


async def test_un_perfil_de_mo2_inseguro_deja_el_trabajo_fallido(
    tmp_path: pathlib.Path, estado: pathlib.Path, gestor: Any
) -> None:
    await _fijar(gestor, tmp_path, path_resolver=_resolutor("../x"))
    trabajo = await _terminar(gestor)

    assert trabajo.estado == "fallido"
    assert trabajo.resultado["success"] is False


async def test_sin_gestor_falla_cerrado(tmp_path: pathlib.Path) -> None:
    respuesta = await _fijar(None, tmp_path)
    assert respuesta == {"success": False, "message": MOTIVO_SIN_GESTOR}


@pytest.mark.parametrize("faltante", ["path_resolver", "hitl", "local_cfg"])
async def test_sin_dependencias_falla_cerrado_sin_lanzar(
    tmp_path: pathlib.Path, estado: pathlib.Path, gestor: Any, faltante: str
) -> None:
    respuesta = await _fijar(gestor, tmp_path, **{faltante: None})

    assert respuesta["success"] is False and respuesta["message"]
    assert gestor.actual is None


async def test_una_toolchain_invalida_falla_cerrado_sin_lanzar(
    tmp_path: pathlib.Path, estado: pathlib.Path, gestor: Any
) -> None:
    respuesta = await _fijar(gestor, tmp_path, local_cfg=_cfg(tmp_path, synthesis_git_path="relativo/git.exe"))

    assert respuesta["success"] is False and "synthesis_git_path" in respuesta["message"]
    assert gestor.actual is None


async def test_fijar_y_correr_comparten_la_ranura(tmp_path: pathlib.Path, estado: pathlib.Path) -> None:
    liberar = asyncio.Event()

    async def entrada(_payload: dict[str, Any]) -> dict[str, Any]:
        await liberar.wait()
        return {"success": True, "message": ""}

    gestor = GestorDeTrabajosDeSynthesis(proveedor_de_entrada=lambda: entrada)
    try:
        corrida = json.loads(await iniciar_run_synthesis(gestor, patcher_ids=None, create_snapshot=True))
        assert corrida["success"] is True

        rechazo = await _fijar(gestor, tmp_path)
        assert rechazo["success"] is False and rechazo["trabajo_id"] == corrida["trabajo_id"]

        liberar.set()
        await _terminar(gestor)
        fijacion = await _fijar(gestor, tmp_path)
        assert fijacion["success"] is True
        rechazo_de_corrida = json.loads(await iniciar_run_synthesis(gestor, patcher_ids=None, create_snapshot=True))
        assert rechazo_de_corrida["success"] is False and "preset" in rechazo_de_corrida["message"]
    finally:
        await gestor.cerrar()


# ---------------------------------------------------------------------------
# 7. Registry LLM
# ---------------------------------------------------------------------------


def test_el_registry_expone_fijar_preset_synthesis_sin_parametros() -> None:
    from sky_claw.app.agent.tools import AsyncToolRegistry

    registry = AsyncToolRegistry(registry=MagicMock(), mo2=MagicMock(), sync_engine=MagicMock())

    descriptor = registry.tools["fijar_preset_synthesis"]
    assert descriptor.params_model is None
    assert "synthesis_status" in descriptor.description
    # Review Codex #1086: la descripción no promete que toda corrida use el preset.
    assert "brokered" in descriptor.description and "standalone" in descriptor.description


def test_el_registry_le_pasa_al_preset_el_mismo_gestor_resolutor_hitl_y_config() -> None:
    fuente = (PAQUETE / "app" / "agent" / "tools" / "__init__.py").read_text(encoding="utf-8")
    llamadas = [
        nodo
        for nodo in ast.walk(ast.parse(fuente))
        if isinstance(nodo, ast.Call)
        and isinstance(nodo.func, ast.Name)
        and nodo.func.id == "iniciar_fijar_preset_synthesis"
    ]
    assert len(llamadas) == 1
    assert ast.unparse(llamadas[0].args[0]) == "self._synthesis_jobs"
    assert {kw.arg: ast.unparse(kw.value) for kw in llamadas[0].keywords} == {
        "path_resolver": "self._path_resolver",
        "hitl": "self._hitl",
        "local_cfg": "self._local_cfg",
    }
