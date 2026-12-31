"""Guard de etapas previas de la etapa 9 (SOP §1 / §5 regla 2, #661).

La propiedad: *ningún camino nuevo de LODs arranca sin probar los artefactos de
las etapas 6 (Bashed Patch), 7 (Synthesis) y 8 (cache de grass) en el perfil que
la etapa 9 va a leer*, y "no lo pude leer" nunca es "está".

Los casos se enumeran por etapa y por fuente del artefacto (overwrite / mod
habilitado / mod deshabilitado), con el perfil MO2 montado en ``tmp_path``.
"""

from __future__ import annotations

import json
import logging
import pathlib
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.local.validators.etapas_previas_lods import (
    PLUGIN_DE_SYNTHESIS,
    PLUGIN_DE_WRYE_BASH,
    descubrir_plugins_de_synthesis,
    verificar_etapas_previas_de_lods,
)
from tests._perfil_mo2_sintetico import sembrar_synthesis


def _perfil(
    raiz: pathlib.Path,
    *,
    plugins: list[str],
    modlist: list[str] | None = None,
    grass_en_overwrite: bool = False,
    grass_en_mods: tuple[str, ...] = (),
) -> dict[str, pathlib.Path]:
    perfil = raiz / "profiles" / "Default"
    perfil.mkdir(parents=True)
    # ``write_bytes``: sin traducción de fin de línea en Windows (el perfil es ``\\n`` en todas las plataformas).
    (perfil / "plugins.txt").write_bytes(("\n".join(plugins) + "\n").encode("utf-8"))
    (perfil / "modlist.txt").write_bytes(("\n".join(modlist or []) + "\n").encode("utf-8"))
    overwrite = raiz / "overwrite"
    overwrite.mkdir()
    sembrar_synthesis(overwrite)
    if grass_en_overwrite:
        (overwrite / "Grass").mkdir()
        (overwrite / "Grass" / "Tamrielx0001y0002.cgid").write_bytes(b"cgid")
    mods = raiz / "mods"
    mods.mkdir()
    for mod in grass_en_mods:
        (mods / mod / "Grass").mkdir(parents=True)
        (mods / mod / "Grass" / "Tamrielx0001y0002.cgid").write_bytes(b"cgid")
    return {
        "plugins_txt": perfil / "plugins.txt",
        "modlist_txt": perfil / "modlist.txt",
        "mods_dir": mods,
        "overwrite_dir": overwrite,
    }


_COMPLETO = [f"*{PLUGIN_DE_WRYE_BASH}", f"*{PLUGIN_DE_SYNTHESIS}"]


def test_las_tres_etapas_presentes_son_completas(tmp_path):
    rutas = _perfil(tmp_path, plugins=_COMPLETO, grass_en_overwrite=True)
    evidencia = verificar_etapas_previas_de_lods(**rutas)
    assert evidencia.completas()
    assert evidencia.faltantes == ()


@pytest.mark.parametrize(
    ("plugins", "etapa"),
    [
        ([f"*{PLUGIN_DE_SYNTHESIS}"], "etapa 6"),
        ([f"{PLUGIN_DE_WRYE_BASH}", f"*{PLUGIN_DE_SYNTHESIS}"], "etapa 6"),  # presente pero deshabilitado
        ([f"*{PLUGIN_DE_WRYE_BASH}"], "etapa 7"),
        ([f"*{PLUGIN_DE_WRYE_BASH}", f"{PLUGIN_DE_SYNTHESIS}"], "etapa 7"),
    ],
)
def test_cada_plugin_faltante_o_deshabilitado_se_nombra(tmp_path, plugins, etapa):
    rutas = _perfil(tmp_path, plugins=plugins, grass_en_overwrite=True)
    evidencia = verificar_etapas_previas_de_lods(**rutas)
    assert not evidencia.completas()
    assert len(evidencia.faltantes) == 1
    assert evidencia.faltantes[0].startswith(etapa)


def test_los_nombres_de_plugin_se_comparan_sin_mayusculas(tmp_path):
    rutas = _perfil(tmp_path, plugins=["*bashed patch, 0.ESP", "*SYNTHESIS.esp"], grass_en_overwrite=True)
    assert verificar_etapas_previas_de_lods(**rutas).completas()


def test_el_grass_de_un_mod_habilitado_cuenta(tmp_path):
    rutas = _perfil(tmp_path, plugins=_COMPLETO, modlist=["+Grass Cache"], grass_en_mods=("Grass Cache",))
    assert verificar_etapas_previas_de_lods(**rutas).completas()


def test_el_grass_de_un_mod_deshabilitado_no_cuenta(tmp_path):
    rutas = _perfil(tmp_path, plugins=_COMPLETO, modlist=["-Grass Cache"], grass_en_mods=("Grass Cache",))
    evidencia = verificar_etapas_previas_de_lods(**rutas)
    assert len(evidencia.faltantes) == 1
    assert evidencia.faltantes[0].startswith("etapa 8")


def test_sin_cache_de_grass_falta_la_etapa_8(tmp_path):
    rutas = _perfil(tmp_path, plugins=_COMPLETO)
    evidencia = verificar_etapas_previas_de_lods(**rutas)
    assert [f.split(" ")[1] for f in evidencia.faltantes] == ["8"]


def _grass_con(raiz: pathlib.Path, crear) -> dict[str, pathlib.Path]:
    rutas = _perfil(raiz, plugins=_COMPLETO)
    grass = rutas["overwrite_dir"] / "Grass"
    grass.mkdir()
    crear(grass)
    return rutas


def _symlink_o_skip(enlace: pathlib.Path, destino: pathlib.Path) -> None:
    try:
        enlace.symlink_to(destino)
    except (OSError, NotImplementedError):
        pytest.skip("el entorno no permite crear symlinks")


@pytest.mark.parametrize(
    "crear",
    [
        pytest.param(lambda g: (g / "Tamrielx0001y0002.cgid").mkdir(), id="directorio"),
        pytest.param(lambda g: (g / "Tamrielx0001y0002.cgid").write_bytes(b""), id="vacio"),
        pytest.param(lambda g: _symlink_o_skip(g / "Tamrielx0001y0002.cgid", g / "no-existe.bin"), id="enlace_colgado"),
        pytest.param(
            lambda g: (
                (g / "real.bin").write_bytes(b"cgid"),
                _symlink_o_skip(g / "Tamrielx0001y0002.cgid", g / "real.bin"),
            ),
            id="enlace_a_archivo",
        ),
    ],
)
def test_verificar_etapas_previas_de_lods_con_cgid_no_regular_falta_la_etapa_8(tmp_path, crear):
    """Un nombre ``*.cgid`` no es un cache: un directorio, un placeholder vacío o un
    enlace no prueban que No Grass In Objects haya generado algo (review Codex, PR #740)."""
    evidencia = verificar_etapas_previas_de_lods(**_grass_con(tmp_path, crear))
    assert [f.split(" ")[1] for f in evidencia.faltantes] == ["8"]


def test_el_faltante_de_la_etapa_8_describe_la_cache_que_exige(tmp_path):
    """Review #1125: con solo cachés estacionales a la vista, el operador ve ``*.cgid`` en disco;
    el mensaje tiene que decir que se exige una caché NORMAL con nombre de celda y no vacía."""
    rutas = _grass_con(tmp_path, lambda g: (g / "Tamrielx0001y0002.WIN.cgid").write_bytes(b"cgid"))
    (faltante,) = verificar_etapas_previas_de_lods(**rutas).faltantes
    assert faltante.startswith("etapa 8 ")
    for pieza in ("normal", "celda", "vac", "estacional"):
        assert pieza in faltante


def test_verificar_etapas_previas_de_lods_con_extension_en_mayusculas_cuenta_el_cache(tmp_path):
    rutas = _grass_con(tmp_path, lambda g: (g / "TamrielX0001Y0002.CGID").write_bytes(b"cgid"))
    assert verificar_etapas_previas_de_lods(**rutas).completas()


def test_un_modlist_malformado_no_inventa_grass(tmp_path):
    """Una línea inválida en ``modlist.txt`` hace fallar cerrado a ``read_enabled_mods``:
    la etapa 8 sólo puede probarse por el overwrite."""
    rutas = _perfil(tmp_path, plugins=_COMPLETO, modlist=["Grass Cache"], grass_en_mods=("Grass Cache",))
    evidencia = verificar_etapas_previas_de_lods(**rutas)
    assert [f.split(" ")[1] for f in evidencia.faltantes] == ["8"]


def test_sin_perfil_no_hay_forma_de_probar_las_etapas_6_y_7(tmp_path):
    rutas = _perfil(tmp_path, plugins=_COMPLETO, grass_en_overwrite=True)
    evidencia = verificar_etapas_previas_de_lods(**{**rutas, "plugins_txt": None})
    assert len(evidencia.faltantes) == 1
    assert "plugins.txt" in evidencia.faltantes[0]


def test_un_plugins_txt_ilegible_es_faltante_no_vacio(tmp_path):
    rutas = _perfil(tmp_path, plugins=_COMPLETO, grass_en_overwrite=True)
    rutas["plugins_txt"].write_bytes(b"*Bashed Patch, 0.esp\n\xff\xfe*Synthesis.esp\n")
    evidencia = verificar_etapas_previas_de_lods(**rutas)
    assert len(evidencia.faltantes) == 1
    assert "plugins.txt" in evidencia.faltantes[0]


def test_nada_resoluble_son_todas_faltantes():
    evidencia = verificar_etapas_previas_de_lods(plugins_txt=None, modlist_txt=None, mods_dir=None, overwrite_dir=None)
    assert len(evidencia.faltantes) == 2  # load order ilegible + etapa 8


# =============================================================================
# El servicio lee el MISMO perfil que alimenta el -p:
# =============================================================================


def _servicio(resolver: MagicMock):
    from sky_claw.app.core.event_bus import CoreEventBus
    from sky_claw.app.db.locks import DistributedLockManager, LockInfo
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.local.tools.dyndolod_service import DynDOLODPipelineService

    locks = AsyncMock(spec=DistributedLockManager)
    info = LockInfo(
        resource_id="dyndolod-pipeline",
        agent_id="dyndolod-pipeline-service",
        acquired_at=time.time(),
        expires_at=time.time() + 3600.0,
    )
    locks.acquire_lock = AsyncMock(return_value=info)
    return DynDOLODPipelineService(
        lock_manager=locks,
        snapshot_manager=AsyncMock(spec=FileSnapshotManager),
        journal=AsyncMock(),
        path_resolver=resolver,
        event_bus=AsyncMock(spec=CoreEventBus),
        mo2_profile="Default",
    )


def _resolver(raiz: pathlib.Path) -> MagicMock:
    resolver = MagicMock()
    resolver.get_mo2_instance_data_root_estricto = MagicMock(return_value=raiz)
    resolver.get_active_profile = MagicMock(return_value="Default")
    resolver.get_mo2_mods_path = MagicMock(return_value=raiz / "mods")
    return resolver


def _skyrim_con_recibo(raiz: pathlib.Path, resolver: MagicMock) -> None:
    """Ruta de Skyrim en el resolver + recibo CAS vigente de la etapa 6 en el almacén por defecto."""
    from sky_claw.local.tools.etapa6_testigos import almacen_por_defecto, clave_de_testigo
    from sky_claw.local.tools.wrye_bash_asistida import TestigoPrevio, huella_de_contexto
    from sky_claw.local.tools.wrye_bash_service import _verificar_con_almacen

    game = raiz / "game"
    (game / "Data").mkdir(parents=True)
    parche = game / "Data" / PLUGIN_DE_WRYE_BASH
    parche.write_bytes(b"parche ganador")
    plugins_txt = raiz / "profiles" / "Default" / "plugins.txt"
    almacen = almacen_por_defecto()
    almacen.guardar(
        clave_de_testigo(plugins_txt=plugins_txt, destino_data=parche),
        TestigoPrevio(existia=False, sha256=None),
        huella_contexto=huella_de_contexto(plugins_txt),
    )
    _verificar_con_almacen(
        artefacto=parche, plugins_txt=plugins_txt, destino_data=parche, testigo_previo=None, almacen=almacen
    )
    resolver.get_skyrim_path = MagicMock(return_value=game)


def test_el_servicio_verifica_el_perfil_activo_de_la_instancia(tmp_path):
    _perfil(tmp_path, plugins=_COMPLETO, grass_en_overwrite=True)
    resolver = _resolver(tmp_path)
    _skyrim_con_recibo(tmp_path, resolver)
    assert _servicio(resolver).verificar_etapas_previas().completas()


def test_el_servicio_ve_la_etapa_que_falta_en_el_perfil_activo(tmp_path):
    _perfil(tmp_path, plugins=[f"*{PLUGIN_DE_WRYE_BASH}"], grass_en_overwrite=True)
    resolver = _resolver(tmp_path)
    _skyrim_con_recibo(tmp_path, resolver)
    evidencia = _servicio(resolver).verificar_etapas_previas()
    assert [f.split(" ")[1] for f in evidencia.faltantes] == ["7"]


@pytest.mark.parametrize(
    "ruta_de_skyrim",
    [
        pytest.param(MagicMock(return_value=None), id="sin_ruta"),
        pytest.param(MagicMock(side_effect=RuntimeError("SKYRIM_PATH vacío")), id="el_resolver_falla"),
        pytest.param(MagicMock(return_value="C:/Skyrim"), id="no_es_una_ruta"),
    ],
)
def test_con_el_perfil_legible_y_sin_ruta_de_skyrim_la_etapa6_es_stale(tmp_path, ruta_de_skyrim):
    """P1-C L5: el perfil activo se lee bien pero falta la carpeta de Skyrim. Antes la etapa 6 se
    conformaba con ver el Bashed Patch habilitado (chequeo legado) y salía completa."""
    from sky_claw.local.tools.stage_readiness import StageReadinessState
    from sky_claw.local.validators.etapas_previas_lods import CodigoDeMotivo

    _perfil(tmp_path, plugins=_COMPLETO, grass_en_overwrite=True)
    resolver = _resolver(tmp_path)
    resolver.get_skyrim_path = ruta_de_skyrim

    evidencia = _servicio(resolver).verificar_etapas_previas()

    assert not evidencia.completas()
    assert evidencia.estados["6"] is StageReadinessState.STALE
    assert [m.codigo for m in evidencia.motivos] == [CodigoDeMotivo.RAIZ_FALTANTE_ETAPA6]
    assert "Skyrim" in evidencia.faltantes[0]


@pytest.mark.parametrize("bashed_habilitado", [True, False], ids=["habilitado", "deshabilitado"])
def test_skyrim_inexistente_admitido_por_el_sandbox_es_una_raiz_faltante(tmp_path, monkeypatch, bashed_habilitado):
    from sky_claw.app.core.path_resolver import PathResolutionService
    from sky_claw.app.security.path_validator import PathValidator
    from sky_claw.app_context import _construir_raices_sandbox
    from sky_claw.local.tools.stage_readiness import StageReadinessState
    from sky_claw.local.validators.etapas_previas_lods import CodigoDeMotivo

    mo2 = tmp_path / "MO2"
    skyrim = tmp_path / "Skyrim_no_existe"
    plugins = _COMPLETO if bashed_habilitado else [PLUGIN_DE_WRYE_BASH, f"*{PLUGIN_DE_SYNTHESIS}"]
    _perfil(mo2, plugins=plugins, grass_en_overwrite=True)
    monkeypatch.setenv("MO2_PATH", str(mo2))
    monkeypatch.setenv("MO2_MODS_PATH", str(mo2 / "mods"))
    monkeypatch.setenv("SKYRIM_PATH", str(skyrim))
    monkeypatch.delenv("SYNTHESIS_PROFILE_IDENTIFIER", raising=False)
    raices = _construir_raices_sandbox(mo2_root=mo2, install_dir=mo2, skyrim_path=skyrim)
    resolver = PathResolutionService(PathValidator(raices), profile_name="Default", mo2_install_dir=mo2)

    assert skyrim in raices and not skyrim.exists()
    assert resolver.get_skyrim_path() == skyrim.resolve()
    evidencia = _servicio(resolver).verificar_etapas_previas()

    assert evidencia.estados["6"] is StageReadinessState.STALE
    assert evidencia.estados["7"] is StageReadinessState.COMMITTED_FRESH
    assert evidencia.estados["8"] is StageReadinessState.COMMITTED_FRESH
    esperados = {CodigoDeMotivo.RAIZ_FALTANTE_ETAPA6}
    if not bashed_habilitado:
        esperados.add(CodigoDeMotivo.BASHED_PATCH_NO_HABILITADO)
    assert {motivo.codigo for motivo in evidencia.motivos} == esperados
    motivo = next(motivo for motivo in evidencia.motivos if motivo.codigo is CodigoDeMotivo.RAIZ_FALTANTE_ETAPA6)
    assert "falta la carpeta de Skyrim" in motivo.texto
    assert "revisala en la configuración de Sky-Claw" in motivo.texto


@pytest.mark.parametrize(("clave", "nombre"), [("game", "Skyrim"), ("mo2", "la instancia de MO2")])
@pytest.mark.parametrize("tipo", ["ausente", "archivo", "enlace_roto", "ilegible"])
def test_etapa6_trata_cada_directorio_inutilizable_como_raiz_faltante(tmp_path, monkeypatch, clave, nombre, tipo):
    from sky_claw.local.tools.stage_readiness import StageReadinessState
    from sky_claw.local.validators.etapas_previas_lods import CodigoDeMotivo

    rutas = _perfil(tmp_path / "perfil_montado", plugins=_COMPLETO, grass_en_overwrite=True)
    raices = {nombre: tmp_path / nombre for nombre in ("game", "mo2")}
    ruta = raices[clave]
    raices["mo2" if clave == "game" else "game"].mkdir()
    if tipo == "archivo":
        ruta.write_bytes(b"archivo")
    elif tipo == "enlace_roto":
        _symlink_o_skip(ruta, tmp_path / "sin_destino")
    elif tipo == "ilegible":
        ruta.mkdir()
        is_dir = pathlib.Path.is_dir

        def consultar_directorio(path):
            if path == ruta:
                raise PermissionError("sin acceso")
            return is_dir(path)

        monkeypatch.setattr(pathlib.Path, "is_dir", consultar_directorio)

    evidencia = verificar_etapas_previas_de_lods(**rutas, perfil=rutas["plugins_txt"].parent, **raices)

    assert evidencia.estados["6"] is StageReadinessState.STALE
    (motivo,) = evidencia.motivos
    assert motivo.codigo is CodigoDeMotivo.RAIZ_FALTANTE_ETAPA6
    assert f"falta la carpeta de {nombre}" in motivo.texto


@pytest.mark.parametrize("metodo", ["get_mo2_instance_data_root_estricto", "get_mo2_mods_path"])
def test_una_metadata_de_instancia_rota_no_lanza_y_falla_cerrado(tmp_path, metodo):
    _perfil(tmp_path, plugins=_COMPLETO, modlist=["+Grass Cache"], grass_en_mods=("Grass Cache",))
    resolver = _resolver(tmp_path)
    setattr(resolver, metodo, MagicMock(side_effect=RuntimeError("ModOrganizer.ini corrupto")))
    evidencia = _servicio(resolver).verificar_etapas_previas()
    assert not evidencia.completas()


def test_sin_instancia_mo2_el_servicio_no_afirma_etapas(tmp_path):
    resolver = _resolver(tmp_path)
    resolver.get_mo2_instance_data_root_estricto = MagicMock(return_value=None)
    resolver.get_mo2_mods_path = MagicMock(side_effect=RuntimeError("sin instancia"))
    evidencia = _servicio(resolver).verificar_etapas_previas()
    assert len(evidencia.faltantes) == 2


# =============================================================================
# Toda superficie que puede pedir la etapa 9 DESATENDIDA pasa el guard
# (review Codex P1, PR #740)
# =============================================================================
#
# La propiedad: *una corrida desatendida nunca arranca sin probar las etapas 6–8
# o sin la aprobación explícita del operador, por cualquier superficie*. El camino
# remoto (``GestorDeTrabajosDeLods``) tiene el override HITL; el dispatcher
# (``GenerateLodsStrategy``) no tiene canal remoto, así que en DESATENDIDO corta.
# La corrida ASISTIDA desde la GUI también verifica (D-3, decisión del owner del
# 2026-11-11, que revirtió la exclusión anterior de SOP §5.2): si faltan etapas
# previas pide la confirmación del operador por su propio canal (modal de la GUI)
# y sin su confirmación no arranca.

import ast  # noqa: E402

from sky_claw.app.orchestrator.tool_strategies.generate_lods import GenerateLodsStrategy  # noqa: E402
from sky_claw.local.tools.dyndolod_runner import PreflightDeBackend  # noqa: E402
from sky_claw.local.tools.dyndolod_uia_gate import ResultadoConfirmacion  # noqa: E402
from sky_claw.local.validators.etapas_previas_lods import EvidenciaDeEtapasPrevias  # noqa: E402

RAIZ = pathlib.Path(__file__).resolve().parents[1]


def _servicio_con_evidencia(evidencia: EvidenciaDeEtapasPrevias | Exception) -> MagicMock:
    servicio = MagicMock()
    servicio.execute = AsyncMock(return_value={"success": True, "message": ""})
    # B-3: el backend está listo salvo que el caso diga lo contrario (los casos de backend no listo viven en
    # ``test_dyndolod_preflight_del_backend.py``); sin esto el guard asistido esperaría un MagicMock.
    servicio.verificar_backend_listo = AsyncMock(return_value=PreflightDeBackend.ok())
    if isinstance(evidencia, Exception):
        servicio.verificar_etapas_previas = MagicMock(side_effect=evidencia)
    else:
        servicio.verificar_etapas_previas = MagicMock(return_value=evidencia)
    return servicio


@pytest.mark.parametrize(
    "evidencia",
    [EvidenciaDeEtapasPrevias(faltantes=("etapa 7 (Synthesis): falta",)), RuntimeError("metadata rota")],
    ids=["falta_una_etapa", "no_se_pudo_verificar"],
)
async def test_el_dispatcher_no_lanza_una_corrida_desatendida_sin_etapas_previas(evidencia):
    servicio = _servicio_con_evidencia(evidencia)
    resultado = await GenerateLodsStrategy(servicio).execute({"preset": "Medium", "interaction_mode": "desatendido"})
    servicio.execute.assert_not_awaited()
    assert resultado["success"] is False
    assert resultado["message"]
    assert resultado["etapas_faltantes"]
    assert resultado["interaction_mode"] == "desatendido"
    assert resultado["assisted"] is False


async def test_el_dispatcher_lanza_la_corrida_desatendida_con_las_etapas_completas():
    servicio = _servicio_con_evidencia(EvidenciaDeEtapasPrevias(faltantes=()))
    await GenerateLodsStrategy(servicio).execute({"preset": "Medium", "interaction_mode": "desatendido"})
    servicio.execute.assert_awaited_once_with(preset="Medium", interaction_mode="desatendido")


_FALTA_UNA_ETAPA = EvidenciaDeEtapasPrevias(faltantes=("etapa 6: falta",))
#: «Continuar DynDOLOD» (``run_texgen=False``) entra por el MISMO dispatcher y la MISMA strategy que la corrida
#: completa: el guard no mira ``run_texgen``. Va en la enumeración (no en un caso aparte) para que cada contrato
#: de abajo —denegado, sin canal, aprobado, etapas completas— valga también para el resume.
_PAYLOADS_ASISTIDOS = [
    {"preset": "Medium"},
    {"preset": "Medium", "interaction_mode": "asistido"},
    {"run_texgen": False},
    {"preset": "Medium", "run_texgen": False, "interaction_mode": "asistido"},
]
_IDS_ASISTIDOS = ["sin_modo", "asistido_explicito", "continuar_sin_modo", "continuar_asistido_explicito"]


class _Aprobador:
    """El canal humano de la GUI, doble: responde ``decision`` y recuerda qué se le preguntó."""

    def __init__(self, decision: ResultadoConfirmacion | BaseException) -> None:
        self.decision = decision
        self.llamadas: list[tuple[str, ...]] = []

    async def __call__(self, faltantes: tuple[str, ...]) -> ResultadoConfirmacion:
        self.llamadas.append(faltantes)
        if isinstance(self.decision, BaseException):  # incluye CancelledError, que NO es Exception
            raise self.decision
        return self.decision


@pytest.mark.parametrize("payload", _PAYLOADS_ASISTIDOS, ids=_IDS_ASISTIDOS)
@pytest.mark.parametrize(
    "decision",
    [ResultadoConfirmacion.DENEGADA, ResultadoConfirmacion.TIMEOUT, ResultadoConfirmacion.CANAL_NO_DISPONIBLE],
)
async def test_la_corrida_asistida_no_arranca_si_el_operador_no_confirma(payload, decision):
    servicio = _servicio_con_evidencia(_FALTA_UNA_ETAPA)
    aprobador = _Aprobador(decision)

    resultado = await GenerateLodsStrategy(servicio, aprobar_sin_etapas_previas=aprobador).execute(payload)

    servicio.execute.assert_not_awaited()
    assert aprobador.llamadas == [("etapa 6: falta",)], "se le pregunta al operador, con cada etapa faltante nombrada"
    assert resultado["success"] is False
    assert "etapas previas" in resultado["message"] and "etapa 6: falta" in resultado["message"]
    assert resultado["etapas_faltantes"] == ["etapa 6: falta"]
    assert resultado["assisted"] is True
    assert resultado["interaction_mode"] == "asistido"


@pytest.mark.parametrize("payload", _PAYLOADS_ASISTIDOS, ids=_IDS_ASISTIDOS)
async def test_la_corrida_asistida_sin_canal_de_confirmacion_corta_fail_closed(payload):
    """Sin aprobador cableado no hay a quién preguntarle: se corta, no se sigue en silencio."""
    servicio = _servicio_con_evidencia(_FALTA_UNA_ETAPA)

    resultado = await GenerateLodsStrategy(servicio).execute(payload)

    servicio.execute.assert_not_awaited()
    assert resultado["success"] is False and resultado["etapas_faltantes"] == ["etapa 6: falta"]


@pytest.mark.parametrize("payload", _PAYLOADS_ASISTIDOS, ids=_IDS_ASISTIDOS)
async def test_la_corrida_asistida_arranca_si_el_operador_confirma_y_queda_registrado(payload, caplog):
    servicio = _servicio_con_evidencia(_FALTA_UNA_ETAPA)
    aprobador = _Aprobador(ResultadoConfirmacion.APROBADA)

    with caplog.at_level(logging.WARNING):
        await GenerateLodsStrategy(servicio, aprobar_sin_etapas_previas=aprobador).execute(payload)

    servicio.execute.assert_awaited_once_with(**payload)
    assert aprobador.llamadas == [("etapa 6: falta",)]
    override = [r for r in caplog.records if "etapa 6: falta" in r.getMessage() and r.levelno >= logging.WARNING]
    assert override, "el override del operador deja evidencia en el log"
    assert all(getattr(r, "pipeline_stage", None) == 9 for r in override)


@pytest.mark.parametrize("payload", _PAYLOADS_ASISTIDOS, ids=_IDS_ASISTIDOS)
async def test_con_las_etapas_completas_el_asistido_no_le_pregunta_nada_al_operador(payload):
    servicio = _servicio_con_evidencia(EvidenciaDeEtapasPrevias(faltantes=()))
    aprobador = _Aprobador(ResultadoConfirmacion.DENEGADA)

    await GenerateLodsStrategy(servicio, aprobar_sin_etapas_previas=aprobador).execute(payload)

    assert aprobador.llamadas == []
    servicio.execute.assert_awaited_once_with(**payload)


async def test_si_no_se_pudo_verificar_el_asistido_tambien_le_pregunta_al_operador():
    """El gate es fail-closed: una metadata rota cuenta como etapa faltante, y la decide el operador."""
    servicio = _servicio_con_evidencia(RuntimeError("metadata rota"))
    aprobador = _Aprobador(ResultadoConfirmacion.DENEGADA)

    resultado = await GenerateLodsStrategy(servicio, aprobar_sin_etapas_previas=aprobador).execute({"preset": "Medium"})

    assert len(aprobador.llamadas) == 1 and aprobador.llamadas[0]
    servicio.execute.assert_not_awaited()
    assert resultado["success"] is False


async def test_un_aprobador_que_lanza_no_deja_arrancar_la_corrida_asistida():
    """Fail-closed ante un canal humano roto: cualquier falla del aprobador es «no disponible»."""
    servicio = _servicio_con_evidencia(_FALTA_UNA_ETAPA)

    resultado = await GenerateLodsStrategy(
        servicio, aprobar_sin_etapas_previas=_Aprobador(RuntimeError("el canal explotó"))
    ).execute({"preset": "Medium"})

    servicio.execute.assert_not_awaited()
    assert resultado["success"] is False and resultado["etapas_faltantes"]


async def test_la_cancelacion_del_aprobador_se_propaga_y_no_se_traga():
    import asyncio  # noqa: PLC0415

    servicio = _servicio_con_evidencia(_FALTA_UNA_ETAPA)
    estrategia = GenerateLodsStrategy(servicio, aprobar_sin_etapas_previas=_Aprobador(asyncio.CancelledError()))

    with pytest.raises(asyncio.CancelledError):
        await estrategia.execute({"preset": "Medium"})

    servicio.execute.assert_not_awaited()


def _registros_de_la_etapa(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= logging.WARNING and getattr(r, "pipeline_stage", None) == 9]


@pytest.mark.parametrize(
    ("construir", "payload"),
    [
        pytest.param(
            lambda s: GenerateLodsStrategy(s, aprobar_sin_etapas_previas=_Aprobador(ResultadoConfirmacion.DENEGADA)),
            {},
            id="asistido-denegado",
        ),
        pytest.param(lambda s: GenerateLodsStrategy(s), {}, id="asistido-sin-canal"),
        pytest.param(
            lambda s: GenerateLodsStrategy(s, aprobar_sin_etapas_previas=_Aprobador(RuntimeError("el canal explotó"))),
            {},
            id="asistido-canal-roto",
        ),
        pytest.param(lambda s: GenerateLodsStrategy(s), {"interaction_mode": "desatendido"}, id="desatendido"),
    ],
)
async def test_un_intento_bloqueado_deja_un_solo_registro_de_fallo_de_la_etapa_con_tx_id(construir, payload, caplog):
    """SOP §5 regla 5: se loguea UNA vez, donde se decide el desenlace, y con ``tx_id`` (``None``: no hay TX aún).

    Un canal que explota no suma un segundo registro de la etapa: su traceback viaja en el registro del desenlace.
    """
    servicio = _servicio_con_evidencia(_FALTA_UNA_ETAPA)

    with caplog.at_level(logging.WARNING):
        resultado = await construir(servicio).execute(payload)

    assert resultado["success"] is False
    registros = _registros_de_la_etapa(caplog)
    assert len(registros) == 1, [r.getMessage() for r in registros]
    assert "tx_id" in vars(registros[0]) and registros[0].tx_id is None


async def test_el_traceback_del_canal_roto_no_se_pierde_al_loguear_una_sola_vez(caplog):
    servicio = _servicio_con_evidencia(_FALTA_UNA_ETAPA)
    estrategia = GenerateLodsStrategy(servicio, aprobar_sin_etapas_previas=_Aprobador(RuntimeError("el canal explotó")))

    with caplog.at_level(logging.WARNING):
        await estrategia.execute({})

    (registro,) = _registros_de_la_etapa(caplog)
    assert registro.exc_info is not None and isinstance(registro.exc_info[1], RuntimeError)


async def test_el_override_aprobado_tambien_lleva_tx_id(caplog):
    servicio = _servicio_con_evidencia(_FALTA_UNA_ETAPA)
    estrategia = GenerateLodsStrategy(servicio, aprobar_sin_etapas_previas=_Aprobador(ResultadoConfirmacion.APROBADA))

    with caplog.at_level(logging.WARNING):
        await estrategia.execute({})

    (registro,) = _registros_de_la_etapa(caplog)
    assert "tx_id" in vars(registro) and registro.tx_id is None


_LOGS_AJENOS_AL_CORTE_DE_ETAPA = {
    "sky_claw/app/orchestrator/tool_strategies/generate_lods.py": {
        "Dropping unexpected payload keys in %s: %s",
    },
    "sky_claw/app/agent/tools/lod_tools.py": {
        "la etapa 9 remota (%s) lanzó en vez de devolver su resultado",
        "no se pudo avisar al operador del fin de la etapa 9",
        "no se pudo leer el progreso de la etapa 9 para lods_status",
        "no se pudo leer la fase de la etapa 9 para lods_status",
        "no se pudo consultar la cuarentena del broker VFS",
        "el trabajo de etapa 9 terminó con error durante el cierre",
    },
}


@pytest.mark.parametrize("relativa", sorted(_LOGS_AJENOS_AL_CORTE_DE_ETAPA))
def test_los_registros_de_corte_y_override_llevan_etapa_y_tx_id_en_cada_superficie(relativa):
    """Los cortes y el override se registran antes de abrir una transacción.

    Las exenciones son avisos de payload, consultas, notificación, cierre y el
    error de fondo que también puede ocurrir después de entrar en execute.
    """
    arbol = ast.parse((RAIZ / relativa).read_text(encoding="utf-8"))
    literales = {
        n.targets[0].id: n.value
        for n in arbol.body
        if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and isinstance(n.value, ast.Dict)
    }
    exentos = _LOGS_AJENOS_AL_CORTE_DE_ETAPA[relativa]
    vistos = set()
    registros_de_etapa = []
    for nodo in ast.walk(arbol):
        if not (isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute)):
            continue
        if not (isinstance(nodo.func.value, ast.Name) and nodo.func.value.id == "logger"):
            continue
        valor = next((kw.value for kw in nodo.keywords if kw.arg == "extra"), None)
        if isinstance(valor, ast.Name):
            valor = literales.get(valor.id)
        campos = ast.literal_eval(valor) if isinstance(valor, ast.Dict) else {}
        if nodo.func.attr not in {"warning", "error", "critical", "exception"} and "pipeline_stage" not in campos:
            continue
        plantilla = nodo.args[0].value if nodo.args and isinstance(nodo.args[0], ast.Constant) else None
        if plantilla in exentos:
            vistos.add(plantilla)
            assert "pipeline_stage" not in campos
        else:
            registros_de_etapa.append(nodo.lineno)
            assert campos.get("pipeline_stage") == 9 and "tx_id" in campos and campos["tx_id"] is None, (
                f"{relativa}:{nodo.lineno}: falta correlación de la etapa 9 antes de TX"
            )

    assert registros_de_etapa, f"{relativa}: el ancla quedaría vacía"
    assert vistos == exentos


async def test_el_desatendido_del_dispatcher_no_usa_el_override_del_asistido():
    """El override de la GUI es del modo ASISTIDO: el desatendido sigue cortando sin preguntar (sin canal remoto)."""
    servicio = _servicio_con_evidencia(_FALTA_UNA_ETAPA)
    aprobador = _Aprobador(ResultadoConfirmacion.APROBADA)

    resultado = await GenerateLodsStrategy(servicio, aprobar_sin_etapas_previas=aprobador).execute(
        {"preset": "Medium", "interaction_mode": "desatendido"}
    )

    assert aprobador.llamadas == []
    servicio.execute.assert_not_awaited()
    assert resultado["success"] is False and resultado["interaction_mode"] == "desatendido"


async def test_un_modo_invalido_lo_rechaza_el_servicio_no_el_guard():
    servicio = _servicio_con_evidencia(EvidenciaDeEtapasPrevias(faltantes=()))
    await GenerateLodsStrategy(servicio).execute({"interaction_mode": "unattended"})
    servicio.verificar_etapas_previas.assert_not_called()
    servicio.execute.assert_awaited_once_with(interaction_mode="unattended")


#: Valores de ``interaction_mode`` que NO son un modo del contrato (``None`` explícito incluido: «ausente» es la
#: ausencia de la clave, no un ``None``). Los rechaza el servicio antes de cualquier efecto; la guard no les pregunta
#: nada al operador porque ninguna aprobación puede volver ejecutable una petición que el servicio va a rechazar.
_MODOS_INVALIDOS = [None, "unattended", "ASISTIDO", "", 1, True]


@pytest.mark.parametrize("modo", _MODOS_INVALIDOS, ids=repr)
async def test_un_modo_invalido_con_etapas_faltantes_no_le_pregunta_al_operador(modo):
    servicio = _servicio_con_evidencia(_FALTA_UNA_ETAPA)
    aprobador = _Aprobador(ResultadoConfirmacion.APROBADA)

    await GenerateLodsStrategy(servicio, aprobar_sin_etapas_previas=aprobador).execute({"interaction_mode": modo})

    assert aprobador.llamadas == []
    servicio.verificar_etapas_previas.assert_not_called()
    servicio.execute.assert_awaited_once_with(interaction_mode=modo)


async def test_sin_la_clave_el_modo_es_el_asistido_por_defecto_y_la_guard_pregunta():
    servicio = _servicio_con_evidencia(_FALTA_UNA_ETAPA)
    aprobador = _Aprobador(ResultadoConfirmacion.DENEGADA)

    await GenerateLodsStrategy(servicio, aprobar_sin_etapas_previas=aprobador).execute({"preset": "Medium"})

    assert len(aprobador.llamadas) == 1
    servicio.execute.assert_not_awaited()


def _superficies_que_reenvian_el_modo() -> set[str]:
    """Módulos de producción que llevan ``interaction_mode`` hasta un ``.execute(...)``.

    Detección por AST, no por lista: el literal ``"interaction_mode"`` en el módulo y
    una llamada ``.execute(`` que lo pasa por nombre o por ``**``. El servicio mismo
    sólo lo escribe en su resultado y no ejecuta a nadie con él.
    """
    encontradas: set[str] = set()
    for archivo in sorted((RAIZ / "sky_claw").rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        if not any(isinstance(n, ast.Constant) and n.value == "interaction_mode" for n in ast.walk(arbol)):
            continue
        for nodo in ast.walk(arbol):
            if (
                isinstance(nodo, ast.Call)
                and isinstance(nodo.func, ast.Attribute)
                and nodo.func.attr == "execute"
                and any(kw.arg in {"interaction_mode", None} for kw in nodo.keywords)
            ):
                encontradas.add(archivo.relative_to(RAIZ).as_posix())
                break
    return encontradas


def test_toda_superficie_que_reenvia_el_modo_pasa_por_el_guard_de_etapas_previas():
    superficies = _superficies_que_reenvian_el_modo()
    # Congelado por igualdad: una superficie nueva rompe el ancla hasta que pase el guard.
    assert superficies == {
        "sky_claw/app/agent/tools/lod_tools.py",
        "sky_claw/app/orchestrator/tool_strategies/generate_lods.py",
    }
    for relativa in superficies:
        arbol = ast.parse((RAIZ / relativa).read_text(encoding="utf-8"))
        nombres = {n.id for n in ast.walk(arbol) if isinstance(n, ast.Name)}
        assert "evidencia_de_etapas_previas" in nombres, f"{relativa} reenvía el modo sin el guard de etapas previas"


def test_verificar_etapas_previas_con_grupo_custom_synthesis(tmp_path: pathlib.Path):
    """SOP §2.7: si el grupo activo se llama 'Requiem Patch', se espera 'Requiem Patch.esp'."""
    rutas = _perfil(tmp_path, plugins=[f"*{PLUGIN_DE_WRYE_BASH}", "*Requiem Patch.esp"], grass_en_overwrite=True)
    evidencia = verificar_etapas_previas_de_lods(
        **rutas,
        plugins_de_synthesis=["Requiem Patch.esp"],
    )
    assert evidencia.completas()

    # Si falta el plugin del grupo, falla la etapa 7 nombrando el plugin correcto
    rutas_incompletas = _perfil(tmp_path / "inc", plugins=[f"*{PLUGIN_DE_WRYE_BASH}"], grass_en_overwrite=True)
    evidencia_incompleta = verificar_etapas_previas_de_lods(
        **rutas_incompletas,
        plugins_de_synthesis=["Requiem Patch.esp"],
    )
    assert not evidencia_incompleta.completas()
    assert any("Requiem Patch.esp" in f for f in evidencia_incompleta.faltantes)


def test_verificar_etapas_previas_con_splits_detecta_split_faltante(tmp_path: pathlib.Path):
    """Si Synthesis generó splits (_2.._N), TODOS deben estar habilitados (evita falso verde)."""
    # Ambos habilitados: completa
    rutas_ok = _perfil(
        tmp_path / "ok",
        plugins=[f"*{PLUGIN_DE_WRYE_BASH}", "*Synthesis.esp", "*Synthesis_2.esp"],
        grass_en_overwrite=True,
    )
    evidencia_ok = verificar_etapas_previas_de_lods(
        **rutas_ok,
        plugins_de_synthesis=["Synthesis.esp", "Synthesis_2.esp"],
    )
    assert evidencia_ok.completas()

    # Solo la base habilitada: falta Synthesis_2.esp
    rutas_split_falta = _perfil(
        tmp_path / "falta",
        plugins=[f"*{PLUGIN_DE_WRYE_BASH}", "*Synthesis.esp"],
        grass_en_overwrite=True,
    )
    evidencia_split = verificar_etapas_previas_de_lods(
        **rutas_split_falta,
        plugins_de_synthesis=["Synthesis.esp", "Synthesis_2.esp"],
    )
    assert not evidencia_split.completas()
    assert any("Synthesis_2.esp" in f for f in evidencia_split.faltantes)


def test_descubrir_plugins_de_synthesis_con_settings_y_splits(tmp_path: pathlib.Path):
    """descubrir_plugins_de_synthesis extrae los grupos de settings y los splits en disco."""
    settings = tmp_path / "PipelineSettings.json"
    settings.write_text(
        json.dumps(
            {
                "Version": 2,
                "Profiles": [
                    {
                        "Nickname": "Default",
                        "Groups": [
                            {"Name": "Combat Patch", "On": True, "Patchers": [{"ID": "p1", "On": True}]},
                            {"Name": "Inactive Group", "On": False},
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    overwrite = tmp_path / "overwrite"
    overwrite.mkdir()
    (overwrite / "Combat Patch_2.esp").write_bytes(b"")
    (overwrite / "Combat Patch_1.esp").write_bytes(b"")  # _1 no es split de Mutagen, debe ignorarse

    plugins = descubrir_plugins_de_synthesis(
        settings_path=settings,
        profile_identifier="Default",
        carpetas_de_salida=[overwrite],
    )
    assert plugins == ("Combat Patch.esp", "Combat Patch_2.esp")


def test_descubrir_plugins_ignora_grupo_on_sin_patchers_habilitados(tmp_path: pathlib.Path):
    """N1 / H-03: un grupo On sin patchers habilitados no genera output y no debe exigirse."""
    settings = tmp_path / "PipelineSettings.json"
    settings.write_text(
        json.dumps(
            {
                "Version": 2,
                "Profiles": [
                    {
                        "Nickname": "Default",
                        "Groups": [
                            {
                                "Name": "Active Group",
                                "On": True,
                                "Patchers": [{"ID": "p1", "On": True}],
                            },
                            {
                                "Name": "Empty Group",
                                "On": True,
                                "Patchers": [{"ID": "p2", "On": False}],
                            },
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    plugins = descubrir_plugins_de_synthesis(
        settings_path=settings,
        profile_identifier="Default",
    )
    assert plugins == ("Active Group.esp",)


def test_descubrir_plugins_respeta_synthesis_profile_identifier_env(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    """N2: SYNTHESIS_PROFILE_IDENTIFIER tiene precedencia sobre el perfil MO2."""
    settings = tmp_path / "PipelineSettings.json"
    settings.write_text(
        json.dumps(
            {
                "Version": 2,
                "Profiles": [
                    {
                        "Nickname": "Default",
                        "Groups": [
                            {"Name": "Default Group", "On": True, "Patchers": [{"ID": "p1", "On": True}]},
                        ],
                    },
                    {
                        "Nickname": "Requiem",
                        "Groups": [
                            {"Name": "Requiem Patch", "On": True, "Patchers": [{"ID": "p2", "On": True}]},
                        ],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("SYNTHESIS_PROFILE_IDENTIFIER", "Requiem")
    plugins = descubrir_plugins_de_synthesis(
        settings_path=settings,
        profile_identifier="Default",  # Perfil MO2
    )
    assert plugins == ("Requiem Patch.esp",)


def test_descubrir_plugins_falla_cerrado_si_perfil_solicitado_no_existe(tmp_path: pathlib.Path):
    """N2: si se solicita un perfil inexistente habiendo varios, no debe adivinar Profiles[0]."""
    settings = tmp_path / "PipelineSettings.json"
    settings.write_text(
        json.dumps(
            {
                "Version": 2,
                "Profiles": [
                    {
                        "Nickname": "Profile1",
                        "Groups": [{"Name": "P1 Group", "On": True, "Patchers": [{"ID": "p1", "On": True}]}],
                    },
                    {
                        "Nickname": "Profile2",
                        "Groups": [{"Name": "P2 Group", "On": True, "Patchers": [{"ID": "p2", "On": True}]}],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    plugins = descubrir_plugins_de_synthesis(
        settings_path=settings,
        profile_identifier="NonExistentProfile",
    )
    # H1: Si el perfil solicitado no existe, debe fallar cerrado a () para no validar con un Synthesis.esp ajeno
    assert plugins == ()


def test_descubrir_plugins_falla_cerrado_si_settings_corruptos(tmp_path: pathlib.Path):
    """H1: PipelineSettings.json corrupto o inválido debe fallar cerrado devolviendo ()."""
    settings = tmp_path / "PipelineSettings.json"
    settings.write_text("{ corrupt json: [", encoding="utf-8")
    plugins = descubrir_plugins_de_synthesis(
        settings_path=settings,
        profile_identifier="Default",
    )
    assert plugins == ()


def test_verificar_etapas_previas_rechaza_settings_invalidos_con_synthesis_historico(tmp_path: pathlib.Path):
    """H1: settings inválidos no deben dar verde por la presencia de un Synthesis.esp histórico."""
    settings = tmp_path / "PipelineSettings.json"
    settings.write_text("{ corrupt json: [", encoding="utf-8")
    rutas = _perfil(
        tmp_path,
        plugins=[f"*{PLUGIN_DE_WRYE_BASH}", "*Synthesis.esp"],
        grass_en_overwrite=True,
    )
    plugins_synthesis = descubrir_plugins_de_synthesis(
        settings_path=settings,
        profile_identifier="Default",
        carpetas_de_salida=[tmp_path / "overwrite"],
    )
    evidencia = verificar_etapas_previas_de_lods(
        **rutas,
        plugins_de_synthesis=plugins_synthesis,
    )
    assert not evidencia.completas()
    assert any("no verificable" in f for f in evidencia.faltantes)


def test_verificar_etapas_previas_detecta_splits_no_contiguos(tmp_path: pathlib.Path):
    """H-02: splits habilitados de un mismo grupo deben ser adyacentes (contiguos) en plugins.txt."""
    # Synthesis.esp y Synthesis_2.esp separados por OtroMod.esp -> debe fallar
    rutas = _perfil(
        tmp_path,
        plugins=[f"*{PLUGIN_DE_WRYE_BASH}", "*Synthesis.esp", "*OtroMod.esp", "*Synthesis_2.esp"],
        grass_en_overwrite=True,
    )
    evidencia = verificar_etapas_previas_de_lods(
        **rutas,
        plugins_de_synthesis=["Synthesis.esp", "Synthesis_2.esp"],
    )
    assert not evidencia.completas()
    assert any("contiguos" in f or "orden" in f for f in evidencia.faltantes)


def test_verificar_etapas_previas_detecta_grupos_invertidos(tmp_path: pathlib.Path):
    """H-02: el orden relativo de los grupos en plugins.txt debe coincidir con el pipeline."""
    # GrupoB antes de GrupoA en plugins.txt cuando la secuencia esperada es [GrupoA, GrupoB]
    rutas = _perfil(
        tmp_path,
        plugins=[f"*{PLUGIN_DE_WRYE_BASH}", "*GroupB.esp", "*GroupA.esp"],
        grass_en_overwrite=True,
    )
    evidencia = verificar_etapas_previas_de_lods(
        **rutas,
        plugins_de_synthesis=["GroupA.esp", "GroupB.esp"],
    )
    assert not evidencia.completas()
    assert any("orden" in f or "invertido" in f for f in evidencia.faltantes)


def test_verificar_etapas_previas_acepta_orden_y_contiguidad_correctos(tmp_path: pathlib.Path):
    """H-02: grupos y splits correctamente ordenados y contiguos pasan la validación."""
    rutas = _perfil(
        tmp_path,
        plugins=[f"*{PLUGIN_DE_WRYE_BASH}", "*GroupA.esp", "*GroupA_2.esp", "*OtroMod.esp", "*GroupB.esp"],
        grass_en_overwrite=True,
    )
    evidencia = verificar_etapas_previas_de_lods(
        **rutas,
        plugins_de_synthesis=["GroupA.esp", "GroupA_2.esp", "GroupB.esp"],
    )
    assert evidencia.completas()


def test_el_servicio_usa_los_grupos_del_settings_en_el_guard(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    """N3: el guard de DynDOLODPipelineService debe usar los grupos de SYNTHESIS_PIPELINE_SETTINGS."""
    settings = tmp_path / "PipelineSettings.json"
    settings.write_text(
        json.dumps(
            {
                "Version": 2,
                "Profiles": [
                    {
                        "Nickname": "Default",
                        "Groups": [
                            {"Name": "Requiem Patch", "On": True, "Patchers": [{"ID": "p1", "On": True}]},
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("SYNTHESIS_PIPELINE_SETTINGS", str(settings))
    _perfil(tmp_path, plugins=[f"*{PLUGIN_DE_WRYE_BASH}"], grass_en_overwrite=True)
    evidencia = _servicio(_resolver(tmp_path)).verificar_etapas_previas()
    assert not evidencia.completas()
    assert any("Requiem Patch.esp" in f for f in evidencia.faltantes)
