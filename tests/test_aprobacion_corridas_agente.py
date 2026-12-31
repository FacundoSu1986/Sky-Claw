"""El agente LLM pide la aprobación del operador antes de correr LOOT, Pandora, BodySlide y el build headless, y de
activar, desactivar o desinstalar un mod.

Propiedad: *una corrida que el agente lanza sobre el juego solo arranca con ``APPROVED``*. Sin guard,
rechazada, vencida o con el canal caído, no corre nada (fail-closed). El pedido va después de las
precondiciones de la tool y antes de tomar el lock.

Ancla que enumera, no que muestrea: ``HERRAMIENTAS_CON_APROBACION_DE_CORRIDA`` se congela por igualdad
literal y cada tool del conjunto tiene su receta; sumar una tool sin receta rompe el test, y la receta
la mete en todos los casos de comportamiento.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import json
import pathlib
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sky_claw.app.agent.plazo_de_aprobacion import (
    HERRAMIENTAS_CON_PREFLIGHT_DEL_BACKEND_EN_EL_ROUND,
    HERRAMIENTAS_QUE_CONSTRUYEN_EL_BASHED_PATCH_EN_EL_ROUND,
    HERRAMIENTAS_QUE_ESPERAN_APROBACION_EN_EL_ROUND,
    PLAZO_CONSTRUCCION_DEL_BASHED_PATCH_EN_ROUND_S,
    PLAZO_PREFLIGHT_DEL_BACKEND_EN_ROUND_S,
)
from sky_claw.app.agent.router import DEFAULT_TOOL_ROUND_TIMEOUT, presupuesto_del_round
from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.agent.tools.aprobacion_corridas import (
    HERRAMIENTAS_CON_APROBACION_DE_CORRIDA,
    HERRAMIENTAS_QUE_PREGUNTAN_SIEMPRE,
    PLAZO_APROBACION_EN_ROUND_S,
    crear_aprobador,
)
from sky_claw.app.agent.tools.bodyslide_tools import GestorDeTrabajosDeBodySlide
from sky_claw.app.agent.tools.lod_tools import GestorDeTrabajosDeLods
from sky_claw.app.security.hitl import Decision, HITLGuard
from sky_claw.app.security.modo_local_del_pedido import modo_local_del_pedido
from sky_claw.local.mo2.papelera import PapeleraError
from sky_claw.local.mo2.vfs import CambioDeEstado, ModADesinstalar, ModDesinstalado
from sky_claw.local.tools.bodyslide_runner import BodySlideConfig, BodySlideRunner
from sky_claw.local.tools.dyndolod_runner import PreflightDeBackend
from sky_claw.local.tools.wrye_bash_service import WryeBashPipelineService
from sky_claw.local.validators.etapas_previas_lods import EvidenciaDeEtapasPrevias


class _Guard:
    """Doble del ``HITLGuard``: anota cada pedido y contesta con la decisión fija (o lanza)."""

    def __init__(self, decision: Decision | None = None, *, error: Exception | None = None) -> None:
        self.decision = decision
        self.error = error
        self.pedidos: list[dict[str, Any]] = []

    async def request_approval(self, **kwargs: Any) -> Decision:
        self.pedidos.append(kwargs)
        if self.error is not None:
            raise self.error
        assert self.decision is not None
        return self.decision


class _Avisos:
    async def __call__(self, mensaje: str) -> None:
        return None


@dataclass
class _Corrida:
    """Lo que una receta devuelve: el resultado que ve el agente y si la corrida llegó a lanzarse."""

    resultado: dict[str, Any]
    corrio: bool


Receta = Callable[..., Awaitable[_Corrida]]

#: Las protecciones que cada servicio exige y que el registry comprueba ANTES de preguntar: si falta
#: una, la corrida falla igual, así que el operador no tiene nada que aprobar (review CodeRabbit #1187).
#: LOOT recibe el servicio único que arma ``AppContext`` (``tests/test_loot_servicio_unico.py``): su
#: precondición es que ese servicio exista, y el servicio no se construye sin gestor de snapshots.
PROTECCIONES_PREVIAS: dict[str, tuple[str, ...]] = {
    "run_loot_sort": ("loot_service",),
    "run_pandora": ("lock_manager", "snapshot_manager"),
    "run_bodyslide": ("lock_manager", "snapshot_manager"),
    "toggle_mod": ("lock_manager",),
    "uninstall_mod": ("lock_manager",),
    # El lock y los snapshots son del backend headless, que cuelga del servicio de la etapa 6.
    "generate_bashed_patch": ("wrye_bash_service",),
    # Sin el gestor publicado no hay etapa 9 remota: la tool corta antes de preguntar.
    "generate_lods": ("lod_jobs",),
    # SEC-08: activar en modlist.txt exige el gestor de candados (y tools_installer en precondiciones).
    "setup_tools": ("lock_manager",),
}


def _registry(tmp_path: pathlib.Path, hitl: Any, *, quitar: tuple[str, ...] = (), **kwargs: Any) -> AsyncToolRegistry:
    mo2 = MagicMock()
    mo2.root = tmp_path
    mo2.data_root = tmp_path
    kwargs.setdefault("lock_manager", MagicMock())
    kwargs.update(dict.fromkeys(quitar))
    return AsyncToolRegistry(
        registry=MagicMock(),
        mo2=mo2,
        sync_engine=MagicMock(),
        hitl=hitl,
        **kwargs,
    )


async def _receta_loot(
    tmp_path: pathlib.Path, hitl: Any, precondiciones: bool, quitar: tuple[str, ...] = ()
) -> _Corrida:
    # Servicio único: el registry no construye otro, así que «corrió» es que se le pidió el sort.
    servicio = MagicMock()
    servicio.sort_load_order = AsyncMock(return_value={"success": True, "message": ""})
    reg = _registry(
        tmp_path,
        hitl,
        quitar=quitar,
        # Sin servicio, LOOT falla cerrado ANTES de pedir aprobación.
        loot_service=servicio if precondiciones else None,
    )
    resultado = json.loads(await reg.execute("run_loot_sort", {}))
    return _Corrida(resultado, servicio.sort_load_order.called)


async def _receta_pandora(
    tmp_path: pathlib.Path, hitl: Any, precondiciones: bool, quitar: tuple[str, ...] = ()
) -> _Corrida:
    servicio = MagicMock()
    servicio.return_value.generate_animations = AsyncMock(return_value={"success": True, "message": ""})
    reg = _registry(
        tmp_path,
        hitl,
        quitar=quitar,
        # Sin runner, Pandora responde "not configured" ANTES de pedir aprobación.
        pandora_runner=MagicMock() if precondiciones else None,
        snapshot_manager=MagicMock(),
    )
    with (
        patch.object(AsyncToolRegistry, "_resolve_pandora_runner", lambda self: self._pandora_runner),
        patch("sky_claw.local.tools.pandora_service.PandoraPipelineService", servicio),
    ):
        resultado = json.loads(await reg.execute("run_pandora", {}))
    return _Corrida(resultado, servicio.called)


async def _receta_bodyslide(
    tmp_path: pathlib.Path, hitl: Any, precondiciones: bool, quitar: tuple[str, ...] = ()
) -> _Corrida:
    runner = MagicMock(spec=BodySlideRunner)
    runner.config = BodySlideConfig(bodyslide_exe=tmp_path / "BodySlide.exe", game_path=tmp_path / "game")
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    corrida = AsyncMock(return_value=json.dumps({"success": True, "message": ""}))
    reg = _registry(
        tmp_path,
        hitl,
        quitar=quitar,
        bodyslide_runner=runner,
        snapshot_manager=MagicMock(),
        # Sin gestor, run_bodyslide falla cerrado ANTES de lanzar el trabajo (y de pedir aprobación).
        bodyslide_jobs=gestor if precondiciones else None,
    )
    # El gate que pregunta el preset (test_bodyslide_agente_pide_preset) se deja pasar: acá se prueba
    # la aprobación de la corrida, no la elección del preset.
    with (
        patch("sky_claw.app.agent.tools.respuesta_sin_construir_bodyslide", new=AsyncMock(return_value=None)),
        patch("sky_claw.app.agent.tools.bodyslide_tools.run_bodyslide_batch", corrida),
    ):
        respuesta = json.loads(await reg.execute("run_bodyslide", {"group": "CBBE", "preset": "Curvas"}))
        trabajo = gestor.actual
        if trabajo is None:
            return _Corrida(respuesta, corrida.called)
        assert trabajo.tarea is not None
        await asyncio.wait_for(trabajo.tarea, timeout=5)
    # La tool respondió enseguida con el trabajo; lo que decidió el operador es el resultado del trabajo.
    assert respuesta["success"] is True
    return _Corrida(trabajo.resultado or {}, corrida.called)


async def _receta_desinstalar(
    tmp_path: pathlib.Path, hitl: Any, precondiciones: bool, quitar: tuple[str, ...] = ()
) -> _Corrida:
    # Acá solo se prueba la aprobación: el disco lo cubre ``test_desinstalar_mod_papelera.py``.
    reg = _registry(tmp_path, hitl, quitar=quitar)
    mo2 = reg._mo2
    mo2.mods_dir = tmp_path / "mods"
    mo2.inspeccionar_desinstalacion = AsyncMock(
        return_value=ModADesinstalar(
            nombre="SkyUI",
            activo_en=("Default",),
            deshabilitado_en=(),
            plugins=("SkyUI_SE.esp",),
            huella_de_plugins=(("SkyUI_SE.esp", 4, 1),),
            identidad=(1, 1),
            mo2_abierto=False,
        ),
        # Un mod que no existe se rechaza ANTES de pedir aprobación.
        side_effect=None if precondiciones else PapeleraError("No encontré ningún mod 'SkyUI'."),
    )
    mo2.desinstalar_mod = AsyncMock(
        return_value=ModDesinstalado(
            nombre="SkyUI",
            papelera=tmp_path / ".skyclaw" / "papelera" / "x",
            perfiles=("Default",),
            perfiles_sin_actualizar=(),
            mo2_abierto=False,
        )
    )

    @contextlib.asynccontextmanager
    async def _candado(*_args: Any, **_kwargs: Any) -> AsyncIterator[None]:
        yield

    with patch("sky_claw.local.tools_installer.bajo_lock_de_instalacion", _candado):
        resultado = json.loads(await reg.execute("uninstall_mod", {"mod_name": "SkyUI"}))
    return _Corrida(resultado, mo2.desinstalar_mod.called)


async def _receta_toggle(
    tmp_path: pathlib.Path, hitl: Any, precondiciones: bool, quitar: tuple[str, ...] = ()
) -> _Corrida:
    reg = _registry(tmp_path, hitl, quitar=quitar)
    mo2 = reg._mo2
    # Un mod que no está en el perfil se rechaza ANTES de pedir aprobación.
    mo2.inspeccionar_cambio_de_estado = AsyncMock(
        return_value=CambioDeEstado(nombre="SkyUI", ya_esta=False) if precondiciones else None
    )
    mo2.toggle_mod_in_modlist = AsyncMock()

    @contextlib.asynccontextmanager
    async def _candado(*_args: Any, **_kwargs: Any) -> AsyncIterator[None]:
        yield

    with patch("sky_claw.local.tools_installer.bajo_lock_de_instalacion", _candado):
        resultado = json.loads(await reg.execute("toggle_mod", {"mod_name": "SkyUI", "enable": False}))
    return _Corrida(resultado, mo2.toggle_mod_in_modlist.called)


async def _receta_bashed_patch(
    tmp_path: pathlib.Path, hitl: Any, precondiciones: bool, quitar: tuple[str, ...] = ()
) -> _Corrida:
    """Build headless habilitado por el operador: la única vía de esta tool que muta."""
    backend = AsyncMock(
        return_value={
            "success": True,
            "message": "",
            "confirmed_terminal": True,
            "terminality_unknown": False,
            "terminal_state": "confirmed",
            "rollback_forbidden": False,
            "artifact_verified": True,
            "patch_inactive": True,
        }
    )
    servicio = WryeBashPipelineService(
        stage6_options={
            "mode": "headless_experimental",
            "operator_opt_in": True,
            "agent_opt_in": True,
            "profile": "LAB",
        },
        headless_backend=backend if precondiciones else None,
    )
    reg = _registry(tmp_path, hitl, quitar=quitar, wrye_bash_service=servicio, mo2_profile="LAB")
    # El guard LOOT → Wrye Bash tiene su suite (test_wrye_bash_guard_loot).
    with patch.object(WryeBashPipelineService, "_stage_guard", AsyncMock(return_value=None)):
        resultado = json.loads(await reg.execute("generate_bashed_patch", {"fase": "preparar"}))
    # Un build bueno queda pendiente de activación: su éxito viaja en ``build_success``.
    resultado["success"] = resultado["success"] or resultado.get("build_success") is True
    return _Corrida(resultado, backend.called)


class _ServicioDeEtapa9:
    """Servicio de etapa 9 mínimo: lo que el gestor consulta antes de lanzar, y ``execute``.

    ``verificar_checklist`` y ``rechazo_si_hay_corrida_en_curso`` no existen a propósito: las dos
    consultas tempranas son best-effort (``dyndolod_guia``), así que su ausencia no bloquea y el caso
    queda en el camino que importa acá, que es la autorización.
    """

    def __init__(self) -> None:
        self.llamadas: list[dict[str, Any]] = []

    def verificar_etapas_previas(self) -> EvidenciaDeEtapasPrevias:
        return EvidenciaDeEtapasPrevias(faltantes=())

    async def verificar_backend_listo(self) -> PreflightDeBackend:
        # H-6/B-3: la compuerta del gestor prueba el backend antes de preguntar. Acá está listo: los cortes
        # por backend viven en ``tests/test_etapa9_pide_aprobacion.py`` y en ``test_dyndolod_preflight_del_backend``.
        return PreflightDeBackend.ok()

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        self.llamadas.append(kwargs)
        return {"success": True, "message": ""}


async def _receta_generate_lods(
    tmp_path: pathlib.Path, hitl: Any, precondiciones: bool, quitar: tuple[str, ...] = ()
) -> _Corrida:
    """Etapa 9 en modo ``asistido``: el único modo en el que esta capa es la última palabra."""
    servicio = _ServicioDeEtapa9()
    reg = _registry(
        tmp_path,
        hitl,
        quitar=quitar,
        # Sin gestor la tool responde "no disponible" ANTES de pedir aprobación.
        lod_jobs=GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: servicio) if precondiciones else None,
    )
    resultado = json.loads(await reg.execute("generate_lods", {"interaction_mode": "asistido"}))
    gestor = reg._lod_jobs
    if gestor is not None and gestor.actual is not None and gestor.actual.tarea is not None:
        # El trabajo corre en segundo plano: se espera para que «corrió» sea determinista.
        await asyncio.wait_for(gestor.actual.tarea, timeout=5)
    return _Corrida(resultado, bool(servicio.llamadas))


async def _receta_setup_tools(
    tmp_path: pathlib.Path, hitl: Any, precondiciones: bool, quitar: tuple[str, ...] = ()
) -> _Corrida:
    """Activación de NGIO ya instalado desde ``setup_tools`` (SEC-08)."""
    from sky_claw.local.discovery.scanner import SkyrimEdition
    from sky_claw.local.local_config import LocalConfig
    from sky_claw.local.tools_installer import ModInstallResult
    from tests._candado_libre import GestorQueConcede

    mods_dir = tmp_path / "mods"
    mods_dir.mkdir(parents=True, exist_ok=True)
    skyrim = tmp_path / "game"
    skyrim.mkdir(parents=True, exist_ok=True)
    (skyrim / "SkyrimSE.exe").write_bytes(b"MZ")
    mo2 = MagicMock()
    mo2.root = tmp_path
    mo2.data_root = tmp_path
    mo2.mods_dir = mods_dir
    mo2.inspeccionar_cambio_de_estado = AsyncMock(return_value=None)  # el perfil todavía no lo nombra
    mo2.add_mod_to_modlist = AsyncMock()
    instalador = MagicMock()
    instalador.ensure_ngio = AsyncMock(
        return_value=[
            ModInstallResult(
                mod_name="No Grass In Objects NG",
                mod_dir=mods_dir / "No Grass In Objects NG",
                version="1.0",
                already_existed=True,
            )
        ]
    )
    kwargs: dict[str, Any] = {
        "tools_installer": instalador if precondiciones else None,
        "install_dir": tmp_path / "tools",
        "local_cfg": LocalConfig(mo2_root=str(tmp_path), skyrim_path=str(skyrim)),
        "config_path": tmp_path / "config.json",
        "downloader": MagicMock(),
        "gateway": MagicMock(),
        "mo2_profile": "Default",
        "lock_manager": GestorQueConcede(),
    }
    kwargs.update(dict.fromkeys(quitar))
    reg = AsyncToolRegistry(registry=MagicMock(), mo2=mo2, sync_engine=MagicMock(), hitl=hitl, **kwargs)

    async def _guardar_noop(*_a: Any, **_k: Any) -> None:
        return None

    with (
        patch("sky_claw.app.agent.tools.external_tools.aiohttp.ClientSession", return_value=MagicMock(closed=True)),
        patch("sky_claw.local.discovery.scanner.detect_skyrim_edition", return_value=SkyrimEdition.SE),
        patch("sky_claw.local.local_config.guardar_config_bloqueante", _guardar_noop),
    ):
        crudo = json.loads(await reg.execute("setup_tools", {"tools": ["ngio"]}))
    resultado = crudo.get("ngio", crudo)
    return _Corrida(resultado, mo2.add_mod_to_modlist.called)


RECETAS: dict[str, Receta] = {
    "run_loot_sort": _receta_loot,
    "run_pandora": _receta_pandora,
    "run_bodyslide": _receta_bodyslide,
    "toggle_mod": _receta_toggle,
    "uninstall_mod": _receta_desinstalar,
    "generate_bashed_patch": _receta_bashed_patch,
    "generate_lods": _receta_generate_lods,
    "setup_tools": _receta_setup_tools,
}

#: Plazo que cada tool pasa al guard: las que corren dentro del round vencen antes que él.
PLAZOS_ESPERADOS: dict[str, float | None] = {
    "run_loot_sort": PLAZO_APROBACION_EN_ROUND_S,
    "run_pandora": PLAZO_APROBACION_EN_ROUND_S,
    "run_bodyslide": None,
    "toggle_mod": PLAZO_APROBACION_EN_ROUND_S,
    "uninstall_mod": PLAZO_APROBACION_EN_ROUND_S,
    "generate_bashed_patch": PLAZO_APROBACION_EN_ROUND_S,
    # SEC-01: la etapa 9 asistida pregunta DENTRO del round, antes de lanzar el trabajo.
    "generate_lods": PLAZO_APROBACION_EN_ROUND_S,
    # SEC-08: la activación en modlist.txt de setup_tools pregunta dentro del round.
    "setup_tools": PLAZO_APROBACION_EN_ROUND_S,
}

#: Partición exhaustiva de las tools del registro (SEC-09). Agregar una tool nueva sin
#: clasificarla en una de estas clases (o en ``HERRAMIENTAS_CON_APROBACION_DE_CORRIDA``) rompe el ancla.
#: Mapea cada tool a ``(ruta_modulo, nombre_funcion_o_clase)`` para verificar ``.request_approval(...)``
#: dentro del ámbito exacto (evita que un hermano sano tape a un hermano sin aprobación).
HERRAMIENTAS_CON_HITL_DIRECTO: dict[str, tuple[str, str]] = {
    "download_mod": ("sky_claw/app/agent/tools/nexus_tools.py", "download_mod"),
    "install_mod_from_archive": ("sky_claw/app/agent/tools/system_tools.py", "install_mod_from_archive"),
    "admitir_plugin_nativo": ("sky_claw/app/agent/tools/xedit_bridge_tools.py", "_pedir_aprobacion_de_admision"),
    "save_bodyslide_preset": ("sky_claw/app/agent/tools/bodyslide_tools.py", "guardar_preset_bodyslide"),
    "save_bodyslide_winner": ("sky_claw/app/agent/tools/bodyslide_tools.py", "guardar_ganador_bodyslide"),
    "fijar_preset_synthesis": ("sky_claw/local/tools/synthesis_fuentes_git.py", "resolver_refs_remotos"),
    # Las tres mutaciones comparten el gate del dispatcher, también cuando las inicia el agente.
    "generate_grass_cache": ("sky_claw/app/orchestrator/tool_strategies/middleware.py", "HitlGateMiddleware"),
    "activate_grass_cache": ("sky_claw/app/orchestrator/tool_strategies/middleware.py", "HitlGateMiddleware"),
    "deactivate_grass_cache": ("sky_claw/app/orchestrator/tool_strategies/middleware.py", "HitlGateMiddleware"),
    # ``operar_xedit`` envuelve las cuatro operaciones de ``CON_APROBACION`` con ``HitlGateMiddleware(hitl)``.
    "xedit_patch_create": ("sky_claw/app/orchestrator/tool_strategies/middleware.py", "HitlGateMiddleware"),
    "xedit_patch_commit": ("sky_claw/app/orchestrator/tool_strategies/middleware.py", "HitlGateMiddleware"),
    "xedit_refresh": ("sky_claw/app/orchestrator/tool_strategies/middleware.py", "HitlGateMiddleware"),
    "xedit_admit_snapshot": ("sky_claw/app/orchestrator/tool_strategies/middleware.py", "HitlGateMiddleware"),
}


def _verificar_request_approval_en_objetivo(arbol: ast.AST, objetivo: str) -> bool:
    """Devuelve True si el ``def``/``async def``/``class`` llamado ``objetivo`` invoca ``.request_approval(...)``."""
    nodos_objetivo = [
        nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and nodo.name == objetivo
    ]
    if not nodos_objetivo:
        return False
    return any(
        isinstance(hijo, ast.Call) and isinstance(hijo.func, ast.Attribute) and hijo.func.attr == "request_approval"
        for nodo_objetivo in nodos_objetivo
        for hijo in ast.walk(nodo_objetivo)
    )


HERRAMIENTAS_SOLO_LECTURA: frozenset[str] = frozenset(
    {
        "search_mod",
        "search_nexus",
        "check_load_order",
        "detect_conflicts",
        "run_xedit_script",
        "auditar_plugin_nativo",
        "preview_mod_installer",
        "resolve_fomod",
        "analyze_esp_conflicts",
        "bodyslide_status",
        "synthesis_status",
        "grass_status",
        "analyze_grass_prerequisites",
        "lods_status",
        "diagnosticar_crash",
        "diagnosticar_parallax_perfil",
        "evaluar_parallax_elegibilidad",
        # Operaciones de solo lectura / vista previa de ``xedit_bridge_catalogo.CATALOGO``.
        "xedit_status",
        "xedit_job",
        "xedit_capabilities",
        "xedit_resolve",
        "xedit_schema",
        "xedit_scan",
        "xedit_batch_read",
        "xedit_compare",
        "xedit_dependencies",
        "xedit_snapshot_diff",
        "xedit_list_cycles",
        "xedit_plugins",
        "xedit_plugin_contents",
        "xedit_query",
        "xedit_record",
        "xedit_element",
        "xedit_references",
        "xedit_check",
        "xedit_conflict",
        "xedit_conflicts",
        "xedit_snapshot",
        "xedit_proposal",
        "xedit_patch_preview",
        "xedit_merge",
        "xedit_redirect",
        "xedit_translate",
        "xedit_leveled_list",
        "xedit_recipe",
        "xedit_verify_patch",
    }
)

#: Tools mutantes fuera de HITL en esta capa, con motivo explícito.
HERRAMIENTAS_MUTANTES_EXENTAS: dict[str, str] = {
    "install_mod": "Solo registra metadata del mod en DB vía SyncEngine; no escribe mods/ ni ejecuta binarios.",
    "restore_mod": "Solo deshace un uninstall_mod ya aprobado devolviendo el mod desde la papelera.",
    "launch_game": "Política base lock-only (#217): inicia Skyrim vía MO2 sin mutar el perfil.",
    "close_game": "Política base lock-only (#217): cierra el árbol MO2/Skyrim lanzado por esta instancia.",
    "run_synthesis": (
        "Standalone pide HITL post-run en sandbox_promotion y Fase 1 pide HITL de egress; "
        "brokered sin HITL es límite declarado en ADR 0019."
    ),
}


def _validar_particion_del_registry(tools_registradas: set[str]) -> None:
    """Exige que las 4 clases sean disjuntas por pares y cubran exactamente ``tools_registradas``."""
    clases = {
        "aprobacion_de_corrida": set(HERRAMIENTAS_CON_APROBACION_DE_CORRIDA),
        "hitl_directo": set(HERRAMIENTAS_CON_HITL_DIRECTO),
        "solo_lectura": set(HERRAMIENTAS_SOLO_LECTURA),
        "mutantes_exentas": set(HERRAMIENTAS_MUTANTES_EXENTAS),
    }
    nombres = list(clases)
    for i, nombre_a in enumerate(nombres):
        for nombre_b in nombres[i + 1 :]:
            solapamiento = sorted(clases[nombre_a] & clases[nombre_b])
            assert not solapamiento, f"tools duplicadas entre {nombre_a} y {nombre_b}: {solapamiento}"
    union = set().union(*clases.values())
    sin_clasificar = sorted(tools_registradas - union)
    inexistentes = sorted(union - tools_registradas)
    assert not sin_clasificar, f"tools del registry sin clasificar en la política HITL: {sin_clasificar}"
    assert not inexistentes, f"tools clasificadas que ya no están en el registry: {inexistentes}"


HERRAMIENTAS = sorted(HERRAMIENTAS_CON_APROBACION_DE_CORRIDA)
#: Las que «Modo local» libera: todas menos las que preguntan siempre.
LIBERADAS_POR_MODO_LOCAL = sorted(HERRAMIENTAS_CON_APROBACION_DE_CORRIDA - HERRAMIENTAS_QUE_PREGUNTAN_SIEMPRE)


# ---------------------------------------------------------------------------
# Anclas
# ---------------------------------------------------------------------------


def test_el_conjunto_de_tools_con_aprobacion_esta_congelado() -> None:
    assert (
        frozenset(
            {
                "run_loot_sort",
                "run_pandora",
                "run_bodyslide",
                "generate_bashed_patch",
                "toggle_mod",
                "uninstall_mod",
                # SEC-01: paridad de autorización con la GUI (``HitlGateMiddleware``).
                "generate_lods",
                # SEC-08: activar mods en ``modlist.txt`` exige aprobación humana.
                "setup_tools",
            }
        )
        == HERRAMIENTAS_CON_APROBACION_DE_CORRIDA
    )


def test_las_que_preguntan_siempre_estan_congeladas() -> None:
    """Sacar, activar o apagar un mod cambia lo que el operador armó a mano: «Modo local» no lo libera."""
    assert frozenset({"toggle_mod", "uninstall_mod", "setup_tools"}) == HERRAMIENTAS_QUE_PREGUNTAN_SIEMPRE
    assert HERRAMIENTAS_QUE_PREGUNTAN_SIEMPRE <= HERRAMIENTAS_CON_APROBACION_DE_CORRIDA


def test_cada_tool_con_aprobacion_tiene_su_receta() -> None:
    assert set(RECETAS) == set(HERRAMIENTAS_CON_APROBACION_DE_CORRIDA)
    assert set(PLAZOS_ESPERADOS) == set(HERRAMIENTAS_CON_APROBACION_DE_CORRIDA)


def test_las_tools_con_aprobacion_estan_registradas() -> None:
    reg = _registry(pathlib.Path("."), None)
    assert set(reg.tools) >= HERRAMIENTAS_CON_APROBACION_DE_CORRIDA


def test_todas_las_tools_del_registry_estan_clasificadas_en_la_politica_hitl() -> None:
    """SEC-09: una tool nueva en ``AsyncToolRegistry`` rompe este ancla hasta clasificarla."""
    reg = _registry(pathlib.Path("."), None)
    _validar_particion_del_registry(set(reg.tools))
    with pytest.raises(AssertionError, match="mutante_sin_clasificar"):
        _validar_particion_del_registry(set(reg.tools) | {"mutante_sin_clasificar"})


def test_cada_tool_con_hitl_directo_invoca_request_approval_en_su_modulo() -> None:
    """SEC-09: cada ámbito listado en ``HERRAMIENTAS_CON_HITL_DIRECTO`` invoca ``.request_approval(...)``."""
    from sky_claw.local.tools.xedit_bridge_catalogo import CON_APROBACION

    raiz = pathlib.Path(__file__).resolve().parent.parent
    for tool, (ruta_rel, objetivo) in HERRAMIENTAS_CON_HITL_DIRECTO.items():
        ruta = raiz / ruta_rel
        assert ruta.is_file(), f"{tool}: no existe {ruta_rel}"
        arbol = ast.parse(ruta.read_text(encoding="utf-8"), filename=str(ruta))
        assert _verificar_request_approval_en_objetivo(arbol, objetivo), (
            f"{tool}: {ruta_rel}:{objetivo} no invoca request_approval"
        )

    # Ancla de hermanos para xEdit Bridge: quitar una operación de CON_APROBACION o el gate de operar_xedit rompe esto.
    xedit_en_directo = {t for t in HERRAMIENTAS_CON_HITL_DIRECTO if t.startswith("xedit_")}
    assert (
        frozenset({"xedit_patch_create", "xedit_patch_commit", "xedit_refresh", "xedit_admit_snapshot"})
        == CON_APROBACION
    )
    assert xedit_en_directo == CON_APROBACION

    ruta_op = raiz / "sky_claw/app/agent/tools/xedit_operaciones.py"
    arbol_op = ast.parse(ruta_op.read_text(encoding="utf-8"), filename=str(ruta_op))
    [fn_operar] = [n for n in ast.walk(arbol_op) if isinstance(n, ast.AsyncFunctionDef) and n.name == "operar_xedit"]
    usa_con_aprobacion = any(
        isinstance(n, ast.Compare)
        and any(isinstance(op, ast.In) for op in n.ops)
        and any(isinstance(c, ast.Name) and c.id == "CON_APROBACION" for c in n.comparators)
        for n in ast.walk(fn_operar)
    )
    usa_middleware = any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "HitlGateMiddleware"
        for n in ast.walk(fn_operar)
    )
    assert usa_con_aprobacion, "operar_xedit no verifica CON_APROBACION"
    assert usa_middleware, "operar_xedit no envuelve CON_APROBACION con HitlGateMiddleware"


def test_el_plazo_en_el_round_vence_antes_que_el_round_y_deja_margen_a_la_corrida() -> None:
    assert PLAZO_APROBACION_EN_ROUND_S > 0
    assert PLAZO_APROBACION_EN_ROUND_S + 30 <= DEFAULT_TOOL_ROUND_TIMEOUT


def test_las_tools_que_esperan_en_el_round_son_las_de_plazo_propio() -> None:
    assert (
        frozenset(
            {
                "run_loot_sort",
                "run_pandora",
                "generate_bashed_patch",
                "toggle_mod",
                "uninstall_mod",
                "generate_lods",
                "setup_tools",
            }
        )
        == HERRAMIENTAS_QUE_ESPERAN_APROBACION_EN_EL_ROUND
    )
    # Enumera desde las recetas: una tool nueva que pida con plazo propio tiene que sumarse al presupuesto.
    assert {h for h, plazo in PLAZOS_ESPERADOS.items() if plazo is not None} == set(
        HERRAMIENTAS_QUE_ESPERAN_APROBACION_EN_EL_ROUND
    )


#: Tools que, ANTES de preguntar y dentro del round, esperan a que el backend pueda servir (H-6, #1204):
#: LOOT y la etapa 9 asistida esperan al bridge de MO2 con el plazo corto del broker.
PREFLIGHT_EN_EL_ROUND: dict[str, float] = {
    "run_loot_sort": PLAZO_PREFLIGHT_DEL_BACKEND_EN_ROUND_S,
    "generate_lods": PLAZO_PREFLIGHT_DEL_BACKEND_EN_ROUND_S,
}

#: Tools cuya corrida dura más que el round de siempre: el build del Bashed Patch tiene su propio límite.
CONSTRUCCION_EN_EL_ROUND: dict[str, float] = {"generate_bashed_patch": PLAZO_CONSTRUCCION_DEL_BASHED_PATCH_EN_ROUND_S}


@pytest.mark.parametrize("herramienta", HERRAMIENTAS)
def test_la_espera_de_la_aprobacion_no_le_recorta_tiempo_a_la_corrida(herramienta: str) -> None:
    """CANDIDATE-01 / CodeRabbit: aprobar tarde no puede dejar a LOOT con menos que su runner (120 s).

    #1204: tampoco la espera del bridge previa a la aprobación (un MO2 que reconecta tarde).
    """
    plazo = PLAZOS_ESPERADOS[herramienta]
    esperado = DEFAULT_TOOL_ROUND_TIMEOUT + (plazo or 0.0) + PREFLIGHT_EN_EL_ROUND.get(herramienta, 0.0)
    esperado += CONSTRUCCION_EN_EL_ROUND.get(herramienta, 0.0)
    assert presupuesto_del_round(herramienta) == esperado


def test_el_round_le_da_al_build_del_bashed_patch_el_limite_que_exige_su_backend() -> None:
    """Con los 120 s de siempre, el router cancelaba un build sano que el backend deja correr 240 s."""
    from sky_claw.local.mo2 import wrye_bash_binding

    assert frozenset(CONSTRUCCION_EN_EL_ROUND) == HERRAMIENTAS_QUE_CONSTRUYEN_EL_BASHED_PATCH_EN_EL_ROUND
    fuente = pathlib.Path(wrye_bash_binding.__file__).read_text(encoding="utf-8")
    limites = [
        comparado.value
        for nodo in ast.walk(ast.parse(fuente))
        if isinstance(nodo, ast.Compare) and "timeout_seconds" in ast.unparse(nodo.left)
        for comparado in nodo.comparators
        if isinstance(comparado, ast.Constant)
    ]
    assert limites == [PLAZO_CONSTRUCCION_DEL_BASHED_PATCH_EN_ROUND_S]


def test_el_preflight_en_el_round_es_el_de_las_tools_que_lo_hacen_y_dura_lo_que_espera_el_broker() -> None:
    from sky_claw.local.mo2.vfs_broker import _BRIDGE_CONNECT_TIMEOUT

    assert frozenset(PREFLIGHT_EN_EL_ROUND) == HERRAMIENTAS_CON_PREFLIGHT_DEL_BACKEND_EN_EL_ROUND
    # El plazo que se reserva es el MISMO con el que ``wait_until_ready`` espera al bridge.
    assert _BRIDGE_CONNECT_TIMEOUT == PLAZO_PREFLIGHT_DEL_BACKEND_EN_ROUND_S


def test_las_demas_tools_conservan_el_round_de_siempre() -> None:
    assert presupuesto_del_round("search_mod") == DEFAULT_TOOL_ROUND_TIMEOUT
    assert presupuesto_del_round("install_mod_from_archive") == DEFAULT_TOOL_ROUND_TIMEOUT


def test_las_dos_esperas_del_router_usan_el_presupuesto_por_tool() -> None:
    """Camino nativo y camino XML son hermanos: los DOS ``wait_for`` sobre ``self._tools.execute`` pasan
    por ``presupuesto_del_round`` con el mismo nombre de tool que ejecutan."""
    ruta = pathlib.Path(__file__).resolve().parent.parent / "sky_claw/app/agent/router.py"
    arbol = ast.parse(ruta.read_text(encoding="utf-8"))
    esperas = []
    for nodo in ast.walk(arbol):
        if not (isinstance(nodo, ast.Call) and ast.unparse(nodo.func) == "asyncio.wait_for" and nodo.args):
            continue
        objetivo = nodo.args[0]
        if isinstance(objetivo, ast.Call) and ast.unparse(objetivo.func) == "self._tools.execute":
            esperas.append(nodo)
    assert len(esperas) == 2
    for espera in esperas:
        [timeout] = [k.value for k in espera.keywords if k.arg == "timeout"]
        assert isinstance(timeout, ast.Call)
        assert ast.unparse(timeout.func) == "presupuesto_del_round"
        assert ast.unparse(timeout.args[0]) == ast.unparse(espera.args[0].args[0])


# ---------------------------------------------------------------------------
# Comportamiento, para cada tool del conjunto
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("herramienta", HERRAMIENTAS)
async def test_sin_guard_no_corre(tmp_path: pathlib.Path, herramienta: str) -> None:
    corrida = await RECETAS[herramienta](tmp_path, None, True)

    assert corrida.corrio is False
    assert corrida.resultado["success"] is False
    assert corrida.resultado["status"] == "denied"
    assert "aprobación" in corrida.resultado["message"]


@pytest.mark.parametrize("decision", [Decision.DENIED, Decision.TIMEOUT], ids=["rechazada", "vencida"])
@pytest.mark.parametrize("herramienta", HERRAMIENTAS)
async def test_sin_aprobacion_no_corre(tmp_path: pathlib.Path, herramienta: str, decision: Decision) -> None:
    guard = _Guard(decision)

    corrida = await RECETAS[herramienta](tmp_path, guard, True)

    assert corrida.corrio is False
    assert corrida.resultado["success"] is False
    assert corrida.resultado["status"] == "denied"
    assert len(guard.pedidos) == 1
    if decision is Decision.TIMEOUT:
        assert "a tiempo" in corrida.resultado["message"]


@pytest.mark.parametrize("herramienta", HERRAMIENTAS)
async def test_con_aprobacion_corre_y_el_pedido_es_legible(tmp_path: pathlib.Path, herramienta: str) -> None:
    guard = _Guard(Decision.APPROVED)

    corrida = await RECETAS[herramienta](tmp_path, guard, True)

    assert corrida.corrio is True
    assert corrida.resultado["success"] is True
    [pedido] = guard.pedidos
    # Misma categoría que la instalación de mods: modal en la GUI, Telegram sin GUI.
    assert pedido["category"] == "tool_execution"
    assert pedido["request_id"].startswith("agente-corrida-")
    assert herramienta.split("_")[1] in pedido["reason"].lower()
    assert pedido["reason"].strip()
    assert pedido["detail"].strip()
    assert pedido["timeout"] == PLAZOS_ESPERADOS[herramienta]


@pytest.mark.parametrize("herramienta", HERRAMIENTAS)
async def test_un_canal_de_aprobacion_que_falla_no_deja_correr(tmp_path: pathlib.Path, herramienta: str) -> None:
    guard = _Guard(error=RuntimeError("canal caído"))

    corrida = await RECETAS[herramienta](tmp_path, guard, True)

    assert corrida.corrio is False
    assert corrida.resultado["success"] is False
    assert corrida.resultado["status"] == "denied"


@pytest.mark.parametrize("herramienta", HERRAMIENTAS)
async def test_sin_precondiciones_no_se_le_pregunta_al_operador(tmp_path: pathlib.Path, herramienta: str) -> None:
    guard = _Guard(Decision.APPROVED)

    corrida = await RECETAS[herramienta](tmp_path, guard, False)

    assert corrida.corrio is False
    assert corrida.resultado["success"] is False
    assert guard.pedidos == []


def test_cada_tool_con_aprobacion_declara_sus_protecciones_previas() -> None:
    assert set(PROTECCIONES_PREVIAS) == HERRAMIENTAS_CON_APROBACION_DE_CORRIDA


@pytest.mark.parametrize(
    ("herramienta", "proteccion"),
    [
        (herramienta, proteccion)
        for herramienta, protecciones in PROTECCIONES_PREVIAS.items()
        for proteccion in protecciones
    ],
)
async def test_sin_una_proteccion_no_se_le_pregunta_al_operador(
    tmp_path: pathlib.Path, herramienta: str, proteccion: str
) -> None:
    guard = _Guard(Decision.APPROVED)

    corrida = await RECETAS[herramienta](tmp_path, guard, True, quitar=(proteccion,))

    assert corrida.corrio is False
    assert corrida.resultado["success"] is False
    assert guard.pedidos == []


@pytest.mark.parametrize("herramienta", HERRAMIENTAS)
async def test_con_el_hitl_guard_real_la_decision_del_operador_manda(tmp_path: pathlib.Path, herramienta: str) -> None:
    """El contrato del doble coincide con el del guard real (incluido el plazo por solicitud)."""
    pedidos: list[Any] = []
    guard: HITLGuard

    async def _notificar(req: Any) -> None:
        pedidos.append(req)
        asyncio.get_running_loop().call_soon(lambda: asyncio.ensure_future(guard.respond(req.request_id, False)))

    guard = HITLGuard(notify_fn=_notificar, timeout=5)

    corrida = await RECETAS[herramienta](tmp_path, guard, True)

    assert corrida.corrio is False
    assert corrida.resultado["status"] == "denied"
    assert [p.category for p in pedidos] == ["tool_execution"]


class _GuardQueEspera:
    """Doble del ``HITLGuard`` que deja el pedido abierto: el operador todavía no contestó."""

    def __init__(self) -> None:
        self.pedido = asyncio.Event()

    async def request_approval(self, **_kwargs: Any) -> Decision:
        self.pedido.set()
        await asyncio.Event().wait()  # nunca contesta: solo sale por cancelación
        raise AssertionError("inalcanzable")


@pytest.mark.parametrize("herramienta", ["run_loot_sort", "run_pandora"])
async def test_cancelar_con_la_aprobacion_pendiente_propaga_y_no_corre(
    tmp_path: pathlib.Path, herramienta: str
) -> None:
    """Una cancelación (el round del router, el apagado) mientras se espera al operador sale como
    cancelación: no se convierte en un rechazo legible ni deja correr la herramienta."""
    guard = _GuardQueEspera()
    servicio = MagicMock()
    servicio.return_value.sort_load_order = AsyncMock(return_value={"success": True, "message": ""})
    servicio.return_value.generate_animations = AsyncMock(return_value={"success": True, "message": ""})
    reg = _registry(
        tmp_path,
        guard,
        # LOOT usa el servicio único inyectado; Pandora sigue construyendo el suyo (parcheado).
        loot_service=servicio.return_value,
        pandora_runner=MagicMock(),
        snapshot_manager=MagicMock(),
    )
    with (
        patch.object(AsyncToolRegistry, "_resolve_pandora_runner", lambda self: self._pandora_runner),
        patch("sky_claw.local.tools.pandora_service.PandoraPipelineService", servicio),
    ):
        tarea = asyncio.create_task(reg.execute(herramienta, {}))
        await asyncio.wait_for(guard.pedido.wait(), timeout=5)
        tarea.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tarea

    assert servicio.called is False
    assert servicio.return_value.sort_load_order.called is False


async def test_un_aviso_lento_no_estira_el_plazo_de_la_aprobacion() -> None:
    """El plazo cubre TODA la fase de aprobación: el envío del aviso (``notify_fn``) y la espera.

    El guard real arranca su plazo recién cuando ``notify_fn`` vuelve; si el plazo no cubriera el
    envío, un Telegram lento le comería tiempo a la corrida dentro del round (review CodeRabbit #1187).
    """
    soltar_aviso = asyncio.Event()
    pedidos: list[Any] = []

    async def _aviso_colgado(req: Any) -> None:
        pedidos.append(req)
        await soltar_aviso.wait()  # el envío no termina: solo sale por cancelación

    guard = HITLGuard(notify_fn=_aviso_colgado, timeout=5)
    plazo = 0.2
    aprobar = crear_aprobador(guard, herramienta="run_loot_sort", motivo="m", detalle="d", plazo=plazo)

    loop = asyncio.get_running_loop()
    inicio = loop.time()
    rechazo = await asyncio.wait_for(aprobar(), timeout=3)
    demora = loop.time() - inicio

    assert rechazo is not None
    resultado = json.loads(rechazo)
    assert resultado["success"] is False
    assert resultado["status"] == "denied"
    assert "a tiempo" in resultado["message"]
    assert demora < plazo + 1.0  # sin la cota total esperaría el envío (colgado) y después 5 s más
    assert len(pedidos) == 1
    # El pedido no queda huérfano en el guard: un respond tardío no encuentra nada que aprobar.
    assert guard._pending == {}


async def test_sin_plazo_propio_el_aviso_y_la_espera_quedan_en_manos_del_guard() -> None:
    """BodySlide (``plazo=None``) corre fuera del round: no se le agrega una cota propia."""
    aprobado = asyncio.Event()

    async def _aviso_que_aprueba(req: Any) -> None:
        await asyncio.sleep(0.05)
        asyncio.get_running_loop().call_soon(lambda: asyncio.ensure_future(guard.respond(req.request_id, True)))
        aprobado.set()

    guard = HITLGuard(notify_fn=_aviso_que_aprueba, timeout=5)
    aprobar = crear_aprobador(guard, herramienta="run_bodyslide", motivo="m", detalle="d", plazo=None)

    assert await asyncio.wait_for(aprobar(), timeout=3) is None
    assert aprobado.is_set()


async def test_cancelar_bodyslide_con_la_aprobacion_pendiente_cierra_el_trabajo_cancelado(
    tmp_path: pathlib.Path,
) -> None:
    guard = _GuardQueEspera()
    runner = MagicMock(spec=BodySlideRunner)
    runner.config = BodySlideConfig(bodyslide_exe=tmp_path / "BodySlide.exe", game_path=tmp_path / "game")
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    corrida = AsyncMock(return_value=json.dumps({"success": True, "message": ""}))
    reg = _registry(tmp_path, guard, bodyslide_runner=runner, snapshot_manager=MagicMock(), bodyslide_jobs=gestor)
    with (
        patch("sky_claw.app.agent.tools.respuesta_sin_construir_bodyslide", new=AsyncMock(return_value=None)),
        patch("sky_claw.app.agent.tools.bodyslide_tools.run_bodyslide_batch", corrida),
    ):
        respuesta = json.loads(await reg.execute("run_bodyslide", {"group": "CBBE", "preset": "Curvas"}))
        trabajo = gestor.actual
        assert respuesta["success"] is True
        assert trabajo is not None and trabajo.tarea is not None
        await asyncio.wait_for(guard.pedido.wait(), timeout=5)
        trabajo.tarea.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(trabajo.tarea, timeout=5)

    assert trabajo.estado == "cancelado"
    assert corrida.called is False


# ---------------------------------------------------------------------------
# «Modo local», solo en la PC: los tres casos que pidió el operador
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("herramienta", sorted(HERRAMIENTAS_QUE_PREGUNTAN_SIEMPRE))
async def test_modo_local_prendido_no_libera_a_las_que_preguntan_siempre(
    tmp_path: pathlib.Path, herramienta: str
) -> None:
    guard = _Guard(Decision.DENIED)

    with modo_local_del_pedido(True):
        corrida = await RECETAS[herramienta](tmp_path, guard, True)

    assert corrida.corrio is False
    assert corrida.resultado["status"] == "denied"
    assert len(guard.pedidos) == 1


@pytest.mark.parametrize("herramienta", LIBERADAS_POR_MODO_LOCAL)
async def test_modo_local_prendido_desde_la_pc_corre_sin_preguntar(tmp_path: pathlib.Path, herramienta: str) -> None:
    guard = _Guard(Decision.DENIED)

    with modo_local_del_pedido(True):
        corrida = await RECETAS[herramienta](tmp_path, guard, True)

    assert corrida.corrio is True
    assert corrida.resultado["success"] is True
    assert guard.pedidos == []


@pytest.mark.parametrize("herramienta", HERRAMIENTAS)
async def test_telegram_pregunta_aunque_la_pc_tenga_modo_local_prendido(
    tmp_path: pathlib.Path, herramienta: str
) -> None:
    """Un turno del chat de la GUI está armado y en curso; el pedido de Telegram corre en OTRA task."""
    guard = _Guard(Decision.DENIED)
    armado = asyncio.Event()
    liberar = asyncio.Event()

    async def _turno_de_la_gui() -> None:
        with modo_local_del_pedido(True):
            armado.set()
            await liberar.wait()

    turno = asyncio.create_task(_turno_de_la_gui())
    await armado.wait()
    try:
        # La task de Telegram nace fuera del turno de la GUI: un flag global la auto-aprobaría.
        corrida = await asyncio.create_task(RECETAS[herramienta](tmp_path, guard, True))
    finally:
        liberar.set()
        await turno

    assert corrida.corrio is False
    assert corrida.resultado["status"] == "denied"
    assert len(guard.pedidos) == 1


@pytest.mark.parametrize("valor", [False, None, "true", 1], ids=["apagado", "ausente", "string", "numero"])
@pytest.mark.parametrize("herramienta", HERRAMIENTAS)
async def test_modo_local_apagado_o_dudoso_pregunta_siempre(
    tmp_path: pathlib.Path, herramienta: str, valor: object
) -> None:
    guard = _Guard(Decision.DENIED)

    with modo_local_del_pedido(valor):
        corrida = await RECETAS[herramienta](tmp_path, guard, True)

    assert corrida.corrio is False
    assert len(guard.pedidos) == 1


@pytest.mark.parametrize("herramienta", HERRAMIENTAS)
async def test_modo_local_no_reemplaza_el_fail_closed_sin_guard(tmp_path: pathlib.Path, herramienta: str) -> None:
    with modo_local_del_pedido(True):
        corrida = await RECETAS[herramienta](tmp_path, None, True)

    assert corrida.corrio is False
    assert corrida.resultado["status"] == "denied"
