"""System tools for Sky-Claw agent.

Handlers for MO2 VFS, load order, conflict detection, and game control.
Extracted from tools.py as part of M-13 refactoring.

TASK-011 Tech Debt Cleanup: Removed redundant Pydantic instantiation from
all handlers.  Validation is now centralized in AsyncToolRegistry.execute()
via the tool's ``params_model``.  Handlers receive pre-validated arguments.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import pathlib
import posixpath
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from sky_claw.app.agent.tools.aprobacion_corridas import Aprobador
from sky_claw.app.comandos import ordenar_loot
from sky_claw.app.security.hitl import Decision, new_hitl_request_id
from sky_claw.app.security.sanitize import sanear_sin_alias, sanitize_for_prompt
from sky_claw.local.mo2.candado_de_mods import SIN_CANDADO, CandadoDeModsError, candado_de_mods
from sky_claw.local.mo2.grass_consumo import GCH_DLL_REL, GrassCacheHelperSinCacheError, contiene_grass_cache_helper
from sky_claw.local.mo2.papelera import resumir
from sky_claw.local.mo2.vfs import ModADesinstalar
from sky_claw.local.tools.output_targets import BODYSLIDE_MESHES_RESOURCE_ID  # noqa: F401 — re-export público
from sky_claw.local.tools.tool_result import aviso_de_historial
from sky_claw.local.tools.wrye_bash_asistida import FASE_PREPARAR

logger = logging.getLogger(__name__)

#: Claves estructuradas que ``run_loot_sort`` copia desde ``LootSortingService``
#: hacia el JSON del agente LLM. Anclada por partición completa contra
#: ``loot_service.py`` en ``tests/test_loot_tool_agente_claves.py`` (H-03).
_CLAVES_DEL_SERVICIO: tuple[str, ...] = (
    "outcome",
    "outcome_detail",
    "failure_reason",
    "rolled_back",
    "rollback_vetoed",
    "snapshots",
    "loot_log",
    "verification",
    "masterlist",
    "masterlist_telemetria",
    "cutover_requerido",
    "reserva_pendiente",
    "aviso_historial",
)


async def check_load_order(mo2: Any, *, profile: str) -> str:
    """Read the MO2 modlist for the session profile.

    ``profile`` es keyword-only y sin default, como toda la familia — ver
    :func:`toggle_mod`. La tool ya no lo expone al LLM.
    """
    from sky_claw.app.agent.router import MAX_TOOL_RESULT_CHARS

    entries: list[dict[str, Any]] = []
    idx = 0
    async for mod_name, enabled in mo2.read_modlist(profile):
        # El nombre es la clave de las acciones posteriores. Si el saneo lo cambia va marcado, para que no señale otra
        # carpeta; el resto de la lista se muestra igual.
        entries.append({"index": idx, "name": sanear_sin_alias(mod_name, max_length=256), "enabled": enabled})
        idx += 1
    payload: dict[str, Any] = {"profile": profile, "load_order": entries}
    serializado = json.dumps(payload, ensure_ascii=False)
    if len(serializado) <= MAX_TOOL_RESULT_CHARS:
        return serializado
    # SEC-10: recortar por elementos conservando JSON válido <= MAX_TOOL_RESULT_CHARS.
    total = len(entries)
    lo, hi = 0, total
    mejor: dict[str, Any] = {"profile": profile, "truncated": True, "total_mods": total, "load_order": []}
    while lo <= hi:
        mid = (lo + hi) // 2
        candidato = {"profile": profile, "truncated": True, "total_mods": total, "load_order": entries[:mid]}
        if len(json.dumps(candidato, ensure_ascii=False)) <= MAX_TOOL_RESULT_CHARS:
            mejor = candidato
            lo = mid + 1
        else:
            hi = mid - 1
    return json.dumps(mejor, ensure_ascii=False)


async def detect_conflicts(registry: Any, mo2: Any, *, profile: str) -> str:
    """Detect missing-master conflicts among active ESPs.

    ``profile`` es keyword-only y sin default, como toda la familia — ver
    :func:`toggle_mod`. La tool ya no lo expone al LLM.
    """
    enabled_mods: list[str] = []
    async for mod_name, enabled in mo2.read_modlist(profile):
        if enabled:
            enabled_mods.append(mod_name)
    conflicts = await registry.find_missing_masters_for_mods(enabled_mods)
    return json.dumps({"profile": profile, "conflicts": conflicts})


async def run_loot_sort(loot_service: Any | None, *, profile: str, aprobar: Aprobador | None = None) -> str:
    """Ordena el load order del perfil de la sesión con LOOT.

    El handler NO construye el servicio: recibe la MISMA instancia de
    ``LootSortingService`` que usa el Ritual de la GUI, construida una sola vez
    por ``AppContext``. Lock, journal (caja negra de vuelo), snapshots, preflight,
    masterlist y la guardia VFS viven en esa instancia, así que el agente y la GUI
    no pueden quedar cableados distinto (antes este handler armaba un servicio
    propio en cada llamada, sin ``require_vfs`` ni ``path_resolver``). Ancla:
    ``tests/test_loot_servicio_unico.py``.

    Sin servicio falla cerrado con el contrato ``success``/``message``: nunca
    improvisa una instancia de respaldo. Es la única precondición del handler: el
    servicio no se puede construir sin gestor de snapshots.

    ``aprobar`` (ver ``aprobacion_corridas``): el registry LLM siempre lo cablea, así que el sort del
    agente pide la aprobación del operador después de las precondiciones y antes de tomar el lock.
    Es política de ESTA superficie, no del servicio compartido: la GUI tiene su propio gate.
    ``None`` es el contrato de los callers directos (tests), sin pedido.
    """
    if loot_service is None:
        return json.dumps(
            {
                "profile": profile,
                "success": False,
                "message": "LOOT no está configurado en esta sesión: el servicio de ordenamiento no está disponible.",
            }
        )

    # update_masterlist=False preserva el comportamiento sin red del agente. Los
    # parámetros, el texto de aprobación y la atestación VFS salen de la definición
    # única del comando (``sky_claw.app.comandos.ordenar_loot``), igual que en la GUI:
    # la atestación se captura ANTES de la espera humana y se limpia siempre.
    # LootSortingService converts lock contention / LOOTNotFound / timeout to
    # dicts; catch anything else (e.g. OSError on an unexecutable binary) so
    # the tool keeps its "always return JSON" contract (the lock is still
    # released by SnapshotTransactionLock.__aexit__ before the exception).
    params = ordenar_loot.parametros_del_agente(profile)
    try:
        # H-6: si LOOT no puede correr, el motivo llega sin pedirle al operador que apruebe nada.
        sin_correr = await ordenar_loot.respuesta_si_no_puede_correr(loot_service, params)
        if sin_correr is not None:
            res = sin_correr
        else:
            res = await _ordenar_con_aprobacion(loot_service, params, aprobar)
    except Exception as exc:
        return json.dumps({"error": str(exc)})
    if isinstance(res, str):
        return res
    out: dict[str, Any] = {
        "profile": profile,
        "success": res.get("success", False),
        # Contrato success/message (AGENTS.md): el canónico del servicio,
        # vacío en éxito. Antes faltaba y el FAIL tipado llegaba sin mensaje.
        "message": res.get("message", ""),
        # H-3: antes de las listas, para que se lea primero. El bucle de abajo vuelve a escribir la misma clave y no la
        # mueve de lugar.
        **({"aviso_historial": aviso} if (aviso := aviso_de_historial(res)) is not None else {}),
        "return_code": res.get("return_code", -1),
        # SEC-10: el veredicto verificado va antes de ``sorted_plugins`` para que
        # ningún recorte o lectura parcial lo pierda.
        **({"outcome": res["outcome"]} if "outcome" in res else {}),
        **({"outcome_detail": res["outcome_detail"]} if "outcome_detail" in res else {}),
        "sorted_plugins": res.get("sorted_plugins", []),
        "warnings": res.get("warnings", []),
        "errors": res.get("errors", []),
    }
    # PR-2: el veredicto verificado cruza también esta superficie (hermana de
    # la GUI, que reenvía el dict del servicio tal cual). Sin esto el agente
    # LLM no distinguiría CHANGED de NO_CHANGE ni vería la razón tipada de un
    # FAIL. Ancla: tests/test_loot_verified_outcome.py.
    # M2/A1/A4/C1/H-03: también la evidencia de recuperación (rolled_back,
    # rollback_vetoed, snapshots), el log de LOOT, la verificación física y
    # el informe de masterlist.
    # Anclas: tests/test_loot_integridad_de_activos.py y
    # tests/test_loot_tool_agente_claves.py.
    for clave in _CLAVES_DEL_SERVICIO:
        if clave in res:
            out[clave] = res[clave]
    if not out["success"] and res.get("logs"):
        out["error"] = res["logs"]
    return json.dumps(out)


async def _ordenar_con_aprobacion(loot_service: Any, params: Any, aprobar: Aprobador | None) -> dict[str, Any] | str:
    """Atestación → aprobación → sort, en el orden de la GUI. Devuelve el JSON de rechazo tal cual."""
    async with ordenar_loot.ventana_de_aprobacion_del_agente(loot_service, params):
        if aprobar is not None:
            rechazo = await aprobar()
            if rechazo is not None:
                return rechazo
        res: dict[str, Any] = await loot_service.sort_load_order(params)
        return res


async def run_xedit_script(xedit_runner: Any, script_name: str, plugins: list[str]) -> str:
    """Run an xEdit script in headless mode.

    Args are pre-validated by AsyncToolRegistry.execute() via XEditAnalysisParams.

    SECURITY: XEditRunner uses asyncio.create_subprocess_exec() with
    argument list (shell=False equivalent). Input validation is delegated to
    XEditRunner._validate_inputs() which enforces strict regex patterns.
    No shell quoting needed - raw strings are passed safely.
    """
    if xedit_runner is None:
        return json.dumps({"error": "xEdit runner is not configured"})
    try:
        result = await xedit_runner.run_script(script_name, plugins)
    except Exception as exc:
        return json.dumps({"error": str(exc)})
    return json.dumps(
        {
            "success": result.success,
            "return_code": result.return_code,
            "processed_plugins": result.processed_plugins,
            "conflicts": [{"plugin": c.plugin, "record": c.record, "detail": c.detail} for c in result.conflicts],
            "errors": result.errors,
        }
    )


async def preview_mod_installer(fomod_installer: Any, archive_path: str) -> str:
    """Preview FOMOD options for a mod archive.

    Args are pre-validated by AsyncToolRegistry.execute() via PreviewInstallerParams.

    Contrato canónico de tools (AGENTS.md): ``success`` + ``message`` (vacío en
    éxito) más los campos estructurados del preview.
    """
    if fomod_installer is None:
        return json.dumps({"success": False, "message": "FOMOD installer is not configured."})
    try:
        preview = await fomod_installer.preview(pathlib.Path(archive_path))
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # frontera deliberada: JSON para el LLM, nunca propagar crudo
        logger.exception("preview_mod_installer falló para %s", archive_path)
        return json.dumps({"success": False, "message": sanitize_for_prompt(str(exc), max_length=256)})
    return json.dumps(
        {
            "success": True,
            "message": "",
            "mod_name": preview.mod_name,
            "has_fomod": preview.has_fomod,
            "steps": preview.steps,
        }
    )


def _carpetas_con_gch(mods_dir: pathlib.Path) -> frozenset[str] | None:
    """Carpetas de ``mods/`` (en minúscula) que traen GCH O que no se pudieron inspeccionar.

    Se inspecciona carpeta por carpeta (review #1109): un mod ajeno ilegible (antivirus, lock)
    cuenta como «desconocido» solo para sí mismo y no anula la corrección de otra carpeta.
    Desconocido se trata como «ya traía GCH»: nunca se apaga algo sin saber qué había. ``None``
    si no se pudo listar ``mods/`` en absoluto.
    """
    previos: set[str] = set()
    try:
        with os.scandir(mods_dir) as entradas:
            for e in entradas:
                try:
                    if e.is_dir() and contiene_grass_cache_helper(pathlib.Path(e.path)):
                        previos.add(e.name.lower())
                except OSError:
                    previos.add(e.name.lower())
    except FileNotFoundError:
        return frozenset()
    except OSError:
        return None
    return frozenset(previos)


def _copio_la_dll_de_gch(files_copied: Any) -> bool:
    """``True`` si la instalación copió ``SKSE/Plugins/GrassCacheHelperNG.dll`` (sin distinguir mayúsculas)."""
    buscado = "/".join(GCH_DLL_REL).lower()
    # ``files_copied`` guarda el destino tal como lo escribió el FOMOD (``./``, ``..`` contenido,
    # ``\``); el instalador lo resuelve con ``safe_join``, así que se compara normalizado
    # (review #1109). Un destino que escapa (``../``) no normaliza al buscado.
    return any(posixpath.normpath(str(f).replace("\\", "/").lstrip("/")).lower() == buscado for f in files_copied or ())


def _respuesta_registro_fallido(result: Any, exc: BaseException, *, motivo: str = "") -> str:
    """Fallo parcial: los archivos quedaron en mods/ pero el registro en modlist falló.

    Se reporta como fallo conservando los campos estructurados para diagnóstico. ``motivo``
    reemplaza el texto de la excepción cuando el handler actuó sobre la entrada del perfil, así
    el mensaje describe el estado FINAL y no el del rechazo (review #1109).
    """
    error_modlist = sanitize_for_prompt(f"modlist: {motivo or exc}", max_length=512)
    return json.dumps(
        {
            "success": False,
            "message": sanitize_for_prompt(
                f"El mod se instaló pero no se registró en modlist.txt: {motivo or exc}",
                max_length=512,
            ),
            "mod_name": result.mod_name,
            "files_copied": result.files_copied,
            "pending_decisions": result.pending_decisions,
            "errors": [error_modlist],
        }
    )


async def install_mod_from_archive(
    mo2: Any,
    fomod_installer: Any,
    hitl: Any,
    archive_path: str,
    selections: dict[str, list[str]] | None = None,
    *,
    profile: str,
    lock_manager: Any | None,
) -> str:
    """Install a mod from archive into MO2 with mandatory HITL approval.

    Args are pre-validated by AsyncToolRegistry.execute() via InstallFromArchiveParams.

    Contrato canónico de tools (AGENTS.md): ``success`` + ``message`` (vacío en
    éxito). El rechazo del operador conserva ``status="denied"`` como estado
    estructurado; el fallo parcial (archivos copiados pero modlist no
    actualizado) se reporta como fallo sin perder los campos estructurados.

    Todo el flujo mutante (extracción+copia en ``mods/`` y ``modlist.txt``)
    corre bajo :func:`candado_de_mods` — el lock solo protege si TODOS los
    mutadores participan, y LOOT también lo toma. Sin candado no se instala.
    """
    if hitl is None:
        return json.dumps({"success": False, "message": "HITL guard is not configured. Installation blocked."})
    validar_archivo = getattr(fomod_installer, "validar_archivo", None)
    if callable(validar_archivo):
        # La frontera de rutas va ANTES del HITL: no se le pide al operador aprobar algo que el
        # instalador va a rechazar después (review Codex #1150, P19).
        try:
            resuelta = validar_archivo(pathlib.Path(archive_path))
            # Se aprueba e instala la ruta CANÓNICA: un alias redirigido durante el HITL no
            # cambia qué archivo se instala (review CodeRabbit #1150).
            if isinstance(resuelta, pathlib.Path):
                archive_path = str(resuelta)
        except Exception as exc:  # frontera deliberada: JSON para el LLM, nunca propagar crudo
            return json.dumps({"success": False, "message": sanitize_for_prompt(str(exc), max_length=256)})
    request_id = new_hitl_request_id("mod-install")
    # Decision ya está importado a nivel de módulo (HOTFIX: se eliminó el import dinámico).
    try:
        decision = await hitl.request_approval(
            request_id=request_id,
            reason=f"Confirmar instalación de mod: {pathlib.Path(archive_path).name}",
            detail=f"Selecciones FOMOD detectadas: {json.dumps(selections or {})}",
            category="tool_execution",
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # frontera deliberada: JSON para el LLM, nunca propagar crudo
        logger.exception("Solicitud HITL falló para %s", archive_path)
        return json.dumps({"success": False, "message": sanitize_for_prompt(str(exc), max_length=256)})
    if decision is not Decision.APPROVED:
        return json.dumps(
            {
                "success": False,
                "status": "denied",
                "message": "Instalación rechazada por el operador.",
            }
        )
    if fomod_installer is None:
        return json.dumps({"success": False, "message": "FOMOD installer is not configured."})

    mo2_mods_dir = mo2.mods_dir
    try:
        async with candado_de_mods(lock_manager, mo2_mods_dir):
            return await _instalar_con_contrato(
                mo2,
                fomod_installer,
                archive_path,
                selections,
                mo2_mods_dir,
                profile,
            )
    except CandadoDeModsError as exc:
        return _sin_cambios(exc)


async def _instalar_con_contrato(
    mo2: Any,
    fomod_installer: Any,
    archive_path: str,
    selections: dict[str, list[str]] | None,
    mo2_mods_dir: pathlib.Path,
    profile: str,
) -> str:
    """Ejecuta la instalación FOMOD y devuelve el JSON con contrato canónico.

    TODO error que cruza al LLM pasa por ``sanitize_for_prompt`` (un nombre de
    archivo o un mensaje de excepción del sistema puede contener texto no
    confiable).
    """
    # Foto ANTES de instalar de qué carpetas ya traían GCH: la instalación solo puede deshacer lo
    # que ella causó. Un GCH que ya estaba se conserva y se avisa (decisión del propietario,
    # 06/12, review #1109). ``None`` = no se pudo mirar: entonces no se apaga nada.
    gch_previos = await asyncio.to_thread(_carpetas_con_gch, mo2_mods_dir)
    try:
        result = await fomod_installer.install(
            archive_path=pathlib.Path(archive_path),
            mo2_mods_dir=mo2_mods_dir,
            selections=selections or {},
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # frontera deliberada: JSON para el LLM, nunca propagar crudo
        logger.exception("Instalación falló para %s", archive_path)
        return json.dumps({"success": False, "message": sanitize_for_prompt(str(exc), max_length=256)})

    errores_saneados = [sanitize_for_prompt(str(e), max_length=256) for e in result.errors]

    if result.installed:
        try:
            await mo2.add_mod_to_modlist(result.mod_name, profile=profile)
        except asyncio.CancelledError:
            raise
        except GrassCacheHelperSinCacheError as exc:
            # Solo se actúa si se CONFIRMÓ que la carpeta trae GCH: una carpeta que no se pudo
            # inspeccionar no se deshabilita a ciegas (se reporta el rechazo tal cual).
            # Y solo si fue ESTA instalación la que puso GCH: copió la DLL y la carpeta no lo traía
            # antes. Un GCH que ya estaba activo se conserva aunque se haya sobrescrito su DLL.
            causado_por_esta_instalacion = (
                gch_previos is not None
                and result.mod_name.lower() not in gch_previos
                and _copio_la_dll_de_gch(result.files_copied)
            )
            if not (exc.ya_habilitado and exc.es_gch and causado_por_esta_instalacion):
                return _respuesta_registro_fallido(result, exc)
            # La entrada ya estaba habilitada: ESTA instalación fue la que puso GCH en una
            # carpeta que MO2 monta, así que el rechazo solo no alcanza (GCH quedaría activo sin
            # caché). Se deshace el efecto de la instalación deshabilitando la entrada
            # (deshabilitar siempre se permite) y se reporta tal cual (review #1109).
            try:
                await mo2.toggle_mod_in_modlist(result.mod_name, profile, False)
            except asyncio.CancelledError:
                raise
            except Exception as exc_toggle:
                logger.exception("No se pudo deshabilitar %s tras instalar GCH", result.mod_name)
                return _respuesta_registro_fallido(
                    result,
                    exc,
                    motivo=(
                        # La advertencia va ANTES de los datos variables: el límite de largo
                        # puede cortar el final, nunca el aviso (review #1109).
                        "ATENCIÓN: Grass Cache Helper NG sigue ACTIVO sin caché y Skyrim queda sin "
                        f"pasto: deshabilitá '{result.mod_name}' en MO2. Esta instalación le puso GCH a "
                        f"una entrada ya habilitada y no pude deshabilitarla ({exc_toggle})."
                    ),
                )
            return _respuesta_registro_fallido(
                result,
                exc,
                motivo=(
                    f"'{result.mod_name}' ya estaba habilitado y esta instalación le puso Grass Cache "
                    "Helper NG, que sin caché de pasto deja Skyrim sin pasto: deshabilité la entrada para "
                    "deshacer ese efecto. Los archivos quedan en mods/."
                ),
            )
        except Exception as exc:
            logger.exception("Registro en modlist falló para %s", result.mod_name)
            return _respuesta_registro_fallido(result, exc)

    return json.dumps(
        {
            "success": result.installed,
            "message": (
                ""
                if result.installed
                else "; ".join(errores_saneados) or "La instalación no copió archivos (faltan decisiones FOMOD?)."
            ),
            "mod_name": result.mod_name,
            "installed": result.installed,
            "files_copied": result.files_copied,
            "pending_decisions": result.pending_decisions,
            "errors": errores_saneados,
        }
    )


async def resolve_fomod(
    fomod_installer: Any,
    archive_path: str,
    selections: dict[str, list[str]] | None = None,
) -> str:
    """Resolve FOMOD options for a mod archive and return would-be installed files.

    Args are pre-validated by AsyncToolRegistry.execute() via ResolveFomodParams.

    Contrato canónico de tools (AGENTS.md): ``success`` + ``message`` (vacío en
    éxito) más los campos estructurados de la resolución.
    """
    if fomod_installer is None:
        return json.dumps({"success": False, "message": "FOMOD installer is not configured."})
    from sky_claw.app.core.errors import FomodParserSecurityError
    from sky_claw.local.fomod.parser import FomodParseError, parse_fomod_string
    from sky_claw.local.fomod.resolver import FomodResolver

    archive = pathlib.Path(archive_path)
    if not hasattr(fomod_installer, "read_fomod_xml"):
        return json.dumps({"success": False, "message": "FomodInstaller is missing read_fomod_xml capability."})
    try:
        # RND-03: la lectura del archive (zip/7z/rar) es I/O síncrono — fuera
        # del event loop.
        fomod_xml = await asyncio.to_thread(fomod_installer.read_fomod_xml, archive)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # frontera deliberada: JSON para el LLM, nunca propagar crudo
        logger.exception("Lectura del FOMOD falló para %s", archive_path)
        return json.dumps({"success": False, "message": sanitize_for_prompt(str(exc), max_length=256)})
    if fomod_xml is None:
        return json.dumps({"success": False, "message": "El archive no contiene fomod/ModuleConfig.xml."})
    try:
        config = parse_fomod_string(fomod_xml)
    except (FomodParseError, FomodParserSecurityError) as exc:
        # FomodParserSecurityError (XXE/entidades prohibidas) NO es subclase de
        # FomodParseError: sin este catch el XML malicioso reventaría la tool.
        return json.dumps(
            {"success": False, "message": sanitize_for_prompt(f"FOMOD Parse Error: {exc}", max_length=256)}
        )
    resolver = FomodResolver(
        config,
        # El installer conoce el proveedor de estado de plugins (fail-closed si
        # no está cableado): las fileDependency se evalúan contra la instalación.
        file_state=getattr(fomod_installer, "file_state_provider", None),
    )
    # RND-03: la resolución puede escanear mods/ (proveedor de estado) — I/O
    # síncrono fuera del event loop.
    result = await asyncio.to_thread(resolver.resolve, selections or {})
    files = [str(f.source) for f in result.files]
    return json.dumps(
        {
            "success": True,
            "message": "",
            "files_to_install": files,
            "pending_decisions": result.pending_decisions,
        }
    )


def plugins_activos_xedit(mo2: Any, profile: str) -> list[str]:
    """Lee únicamente los plugins marcados por MO2 en el perfil de la sesión."""
    from sky_claw.app.orchestrator.active_plugins import parse_active_plugins
    from sky_claw.app.security.links import exigir_contencion_fisica, link_kind_or_raise
    from sky_claw.app.security.path_validator import assert_safe_component
    from sky_claw.local.mo2.plugins_txt import texto_de_plugins

    assert_safe_component(profile, field="profile")
    raiz = mo2.data_root
    carpeta = exigir_contencion_fisica(raiz, raiz / "profiles" / profile, exigir_existencia=True)
    archivo = carpeta / "plugins.txt"
    if link_kind_or_raise(archivo) or not archivo.is_file():
        raise OSError("No hay un plugins.txt legible en el perfil.")
    return parse_active_plugins(texto_de_plugins(archivo.read_bytes()), source="plugins_txt")


async def analyze_esp_conflicts(
    mo2: Any,
    xedit_runner: Any,
    *,
    profile: str,
    plugins: list[str] | None = None,
) -> str:
    """Analyze record-level conflicts between ESP plugins.

    Args are pre-validated by AsyncToolRegistry.execute() via AnalyzeConflictsParams.
    """
    if xedit_runner is None:
        return json.dumps(
            {
                "error": "xEdit runner is not configured. Use the setup_tools tool to install SSEEdit first.",
            }
        )
    target_plugins = plugins
    if target_plugins is None:
        try:
            target_plugins = await asyncio.to_thread(plugins_activos_xedit, mo2, profile)
        except (OSError, ValueError):
            return json.dumps({"error": "No se pudo leer plugins.txt del perfil de MO2."})
    if not target_plugins:
        return json.dumps({"error": f"No plugins found for profile {profile!r}."})
    from sky_claw.local.xedit.conflict_analyzer import ConflictAnalyzer
    from sky_claw.local.xedit.runner import XEditNotFoundError, XEditValidationError

    analyzer = ConflictAnalyzer()
    try:
        report = await analyzer.analyze(target_plugins, xedit_runner)
    except XEditNotFoundError as exc:
        return json.dumps(
            {
                "error": str(exc),
                "suggestion": "Use the setup_tools tool to install SSEEdit.",
            }
        )
    except XEditValidationError as exc:
        return json.dumps({"error": str(exc)})
    except RuntimeError as exc:
        return json.dumps({"error": str(exc)})
    suggestions = analyzer.suggest_resolution(report)
    result = report.to_dict()
    result["suggestions"] = suggestions
    return json.dumps(result)


def _sin_cambios(exc: CandadoDeModsError | str) -> str:
    """Respuesta de una tool que no pudo tomar el candado de mods: no llegó a tocar nada."""
    return json.dumps({"success": False, "message": f"No se cambió nada. {exc}"})


def _fallo_de_papelera(exc: Exception) -> str:
    return json.dumps({"success": False, "message": sanitize_for_prompt(str(exc), max_length=512)})


def _mod_fuera_del_perfil(mod_name: str, profile: str) -> str:
    mensaje = f"No se cambió nada: el perfil '{profile}' no tiene ningún mod '{mod_name}'."
    return json.dumps({"success": False, "message": sanitize_for_prompt(mensaje, max_length=512)})


def _detalle_de_desinstalacion(mod: ModADesinstalar) -> str:
    """Lo que el operador lee antes de aprobar: qué usa el mod, qué riesgo tiene y que se puede deshacer."""
    lineas = [f"Activo en: {resumir(mod.activo_en)}." if mod.activo_en else "No está activo en ningún perfil."]
    if mod.deshabilitado_en:
        lineas.append(f"Deshabilitado en: {resumir(mod.deshabilitado_en)}.")
    if mod.plugins:
        lineas.append(f"Trae plugins: {resumir(mod.plugins)}. Una partida guardada con ellos puede fallar sin el mod.")
    if mod.mo2_abierto:
        lineas.append("Mod Organizer está abierto: al terminar, actualizalo con F5.")
    lineas.append("No se borra nada: va a la papelera de Sky-Claw y se puede restaurar.")
    return "\n".join(lineas)


async def uninstall_mod(
    mo2: Any,
    mod_name: str,
    *,
    lock_manager: Any | None,
    crear_aprobador_de: Callable[[str, str], Aprobador],
) -> str:
    """Aparta un mod en la papelera de Sky-Claw, con la aprobación del operador. No borra nada.

    Args are pre-validated by AsyncToolRegistry.execute() via UninstallModParams.

    No recibe ``profile``: ``mods/`` es de la instancia, así que la entrada se quita de TODOS los
    perfiles (quitarla solo del de la sesión dejaba a los demás apuntando a una carpeta inexistente).

    ``crear_aprobador_de(motivo, detalle)`` arma el aprobador: el texto depende del disco (qué
    perfiles lo usan, qué plugins trae), así que sale de la inspección y no de los argumentos del LLM.
    El orden es el de la familia: precondiciones → aprobación → candado → mutación. El candado es
    :func:`candado_de_mods`, el que LOOT toma mientras ordena; sin ``lock_manager`` se rechaza antes de preguntar.
    """
    if lock_manager is None:
        return _sin_cambios(SIN_CANDADO)
    try:
        mod = await mo2.inspeccionar_desinstalacion(mod_name)
        rechazo = await crear_aprobador_de(f"Desinstalar el mod '{mod.nombre}'", _detalle_de_desinstalacion(mod))()
        if rechazo is not None:
            return rechazo

        async with candado_de_mods(lock_manager, mo2.mods_dir):
            resultado = await mo2.desinstalar_mod(mod)
    except CandadoDeModsError as exc:
        return _sin_cambios(exc)
    except Exception as exc:  # frontera deliberada: JSON para el LLM, nunca propagar crudo
        logger.warning("No se desinstaló '%s': %s", mod_name, exc)
        return _fallo_de_papelera(exc)

    sin_actualizar = list(resultado.perfiles_sin_actualizar)
    return json.dumps(
        {
            "success": not sin_actualizar,
            "message": (
                f"El mod está a salvo en la papelera, pero no se pudo quitar de estos perfiles: "
                f"{resumir(sin_actualizar)}. Abrí Mod Organizer y actualizá con F5."
                if sin_actualizar
                else ""
            ),
            "status": "uninstalled_partial" if sin_actualizar else "uninstalled",
            "mod_name": resultado.nombre,
            "perfiles": list(resultado.perfiles),
            "perfiles_sin_actualizar": sin_actualizar,
            "papelera": str(resultado.papelera),
            "como_deshacer": f"restore_mod con mod_name='{resultado.nombre}' lo devuelve como estaba.",
            "avisos": (
                ["Mod Organizer está abierto: apretá F5 para que deje de mostrar el mod."]
                if resultado.mo2_abierto
                else []
            ),
        }
    )


async def restore_mod(mo2: Any, mod_name: str, *, lock_manager: Any | None) -> str:
    """Devuelve el último mod desinstalado con ese nombre, con su estado y prioridad en cada perfil.

    Args are pre-validated by AsyncToolRegistry.execute() via RestoreModParams.

    No pide aprobación: no borra ni pisa nada (si ya hay un mod con ese nombre, se rechaza) y deja las
    cosas como el operador las tenía. Toma el mismo candado que :func:`uninstall_mod`.
    """
    try:
        async with candado_de_mods(lock_manager, mo2.mods_dir):
            resultado = await mo2.restaurar_mod(mod_name)
    except CandadoDeModsError as exc:
        return _sin_cambios(exc)
    except Exception as exc:  # frontera deliberada: JSON para el LLM, nunca propagar crudo
        logger.warning("No se restauró '%s': %s", mod_name, exc)
        return _fallo_de_papelera(exc)

    sin_actualizar = list(resultado.perfiles_sin_actualizar)
    apagado_en = list(resultado.perfiles_deshabilitado)
    como_seguir = (
        "Guardé cómo estaba: cerrá lo que esté usando esos perfiles y volvé a pedir que lo restaure, antes de "
        "abrir Mod Organizer."
        if resultado.se_puede_completar
        else "Activalo a mano en Mod Organizer."
    )
    return json.dumps(
        {
            "success": not sin_actualizar,
            "message": (
                f"Los archivos del mod volvieron, pero no se pudo reponer en estos perfiles: "
                f"{resumir(sin_actualizar)}. {como_seguir}"
                if sin_actualizar
                else ""
            ),
            "status": "restored_partial" if sin_actualizar else "restored",
            "mod_name": resultado.nombre,
            "perfiles": list(resultado.perfiles),
            "perfiles_sin_actualizar": sin_actualizar,
            "avisos": (
                [
                    f"Volvió deshabilitado en {resumir(apagado_en)}: activarlo ahora podría dejar a Skyrim sin "
                    "pasto (Grass Cache Helper NG sin su caché)."
                ]
                if apagado_en
                else []
            ),
        }
    )


async def toggle_mod(
    mo2: Any,
    mod_name: str,
    enable: bool,
    *,
    profile: str,
    lock_manager: Any | None,
    crear_aprobador_de: Callable[[str, str], Aprobador],
) -> str:
    """Activa o desactiva un mod en el perfil de la sesión, con la aprobación del operador.

    Args are pre-validated by AsyncToolRegistry.execute() via ToggleModParams.

    ``profile`` es keyword-only y SIN default a propósito: el default silencioso ``"Default"`` hacía que
    estas tools editaran el perfil equivocado. El perfil sale de ``AsyncToolRegistry(mo2_profile=…)``; un
    caller que no lo pase falla al invocar, no en producción. ``lock_manager`` tampoco tiene default: el
    cambio va bajo :func:`candado_de_mods`, el que LOOT toma mientras ordena.

    El orden es el de :func:`uninstall_mod`: precondiciones → aprobación → candado → mutación. Si el mod no está en
    el perfil o ya está como se pide, contesta sin preguntar. El perfil se vuelve a mirar con el candado tomado,
    porque pudo cambiar durante la espera.
    """
    if lock_manager is None:
        return _sin_cambios(SIN_CANDADO)
    respuesta = {"success": True, "message": "", "status": "enabled" if enable else "disabled", "profile": profile}
    try:
        cambio = await mo2.inspeccionar_cambio_de_estado(mod_name, profile, enable)
        if cambio is None:
            return _mod_fuera_del_perfil(mod_name, profile)
        if cambio.ya_esta:
            return json.dumps({**respuesta, "mod_name": cambio.nombre, "sin_cambios": True})

        accion = "Activar" if enable else "Desactivar"
        rechazo = await crear_aprobador_de(
            f"{accion} el mod '{cambio.nombre}'",
            f"Perfil de Mod Organizer: {profile}.\nNo se borra ni se instala nada: se deshace con el cambio contrario.",
        )()
        if rechazo is not None:
            return rechazo

        async with candado_de_mods(lock_manager, mo2.mods_dir):
            ahora = await mo2.inspeccionar_cambio_de_estado(cambio.nombre, profile, enable)
            if ahora is None:
                return _mod_fuera_del_perfil(cambio.nombre, profile)
            if ahora.ya_esta:
                return json.dumps({**respuesta, "mod_name": ahora.nombre, "sin_cambios": True})
            await mo2.toggle_mod_in_modlist(cambio.nombre, profile, enable)
    except CandadoDeModsError as exc:
        return _sin_cambios(exc)
    except Exception as exc:  # frontera deliberada: JSON para el LLM, nunca propagar crudo
        logger.warning("No se cambió el estado de '%s': %s", mod_name, exc)
        return json.dumps({"success": False, "message": sanitize_for_prompt(str(exc), max_length=512)})
    return json.dumps({**respuesta, "mod_name": cambio.nombre})


async def launch_game(mo2: Any, *, profile: str) -> str:
    """Launch Skyrim Special Edition via MO2 using SKSE.

    ``profile`` es keyword-only y sin default — ver :func:`toggle_mod`. La tool ya
    no declara ``params_model``: no le queda ningún argumento que el LLM elija.
    """
    try:
        result = await mo2.launch_game(profile)
        return json.dumps(result)
    except Exception as exc:
        return json.dumps({"error": str(exc)})


async def close_game(mo2: Any) -> str:
    """Forcefully close Skyrim SE and MO2."""
    try:
        result = await mo2.close_game()
        return json.dumps(result)
    except Exception as exc:
        return json.dumps({"error": str(exc)})


# ---------------------------------------------------------------------------
# FASE 6: Direct runner handlers
# ---------------------------------------------------------------------------


async def generate_bashed_patch(
    *,
    path_resolver: Any | None = None,
    # Sin default: un perfil inventado ("Default") prepararía instrucciones para una
    # instancia que puede no existir. Vacío ⇒ `PerfilInvalido`, que es lo que el
    # operador necesita leer. El registry SIEMPRE pasa `mo2_profile`.
    profile: str = "",
    fase: str = FASE_PREPARAR,
    testigo_previo: dict[str, object] | None = None,
    service: Any | None = None,
    journal: Any | None = None,
    aprobar_construccion: Callable[[str], Awaitable[str | None]] | None = None,
) -> str:
    """Etapa 6 ASISTIDA desde la superficie del agente LLM (ADR 0016).

    **Superficie 3 de 3 del cableado.** El humano construye el Bashed Patch en la GUI de
    Wrye Bash lanzado **desde MO2**; este handler prepara (fase 1) o verifica (fase 2)
    delegando en :meth:`WryeBashPipelineService.ejecutar_fase_asistida`, el punto ÚNICO de
    enrutado que comparte con el dispatcher de la GUI y con el ``SupervisorAgent``.

    Antes del PR B este handler llamaba a ``execute_pipeline``: tomaba el lock anidado
    (el del Bashed Patch + ``load-order``), emitía el ``ActionManifest`` y abría una
    TX para que el runner fallara cerrado —``bash.py`` no expone build headless—. Ahora
    **no toma lock, no abre TX y no emite caja negra**, porque ninguna de las dos fases
    asistidas muta: la caja negra existe para lo que puede mutar (ADR 0016 §2) y una etapa que
    sólo lee y describe no debe dejar una TX ``rolled_back`` por ritual. La excepción es el
    build headless experimental (ADR 0020), que el operador habilita aparte: muta, lleva sus
    locks y su TX en el backend, y arranca sólo si ``aprobar_construccion`` lo aprueba.

    ``path_resolver`` y ``profile`` son la precondición H-1 de ADR 0016 §7: hasta el PR B
    esta superficie construía el servicio **sin** resolver y llamaba con el perfil
    literal ``"agent-tool"``, que no existe en la instancia MO2. Sin resolver no hay
    ``plugins.txt`` ni superposición del perfil, y la etapa devolvería
    ``SinRutasResolubles``; el perfil real lo aporta el registry (``mo2_profile``, fijo
    por sesión).

    **No admite un runner**: el PR C retiró el parámetro junto con el camino headless
    (``execute_pipeline``), porque las fases asistidas no lanzan ningún subproceso. Un
    llamador que todavía pase uno recibe ``TypeError`` en vez de un runner ignorado — la
    garantía deja de depender de que el cuerpo no lo use.

    Las dos claves con ruta (``artefacto``, ``plugins_txt``) atraviesan
    :func:`sanitize_for_prompt` antes de viajar al modelo: se componen con nombres de
    carpeta de mods y de perfil, que son texto de terceros. El modelo NO las usa para
    escribir nada —las fases asistidas no mutan—, así que normalizarlas no le quita
    información accionable; en cambio, sin NFKC ni el barrido de controles invisibles,
    un nombre de mod con un delimitador de ancho completo o un carácter bidi llegaba
    crudo al prompt. Es la propiedad que este handler tenía cuando devolvía el
    ``stdout``/``stderr`` del runner saneados, y que el cableado no debe perder.

    Siempre devuelve JSON serializable (contrato T11).
    """
    # Import perezoso: ``app.agent`` no depende de ``app.orchestrator`` a nivel de módulo.
    from sky_claw.app.orchestrator.plugin_limit_guard import PluginLimitGuard
    from sky_claw.local.tools.etapa6_testigos import almacen_por_defecto
    from sky_claw.local.tools.wrye_bash_service import WryeBashPipelineService

    # PR C + PR D (ADR 0016 §7): sin lock/snapshot/TX/runner (retirados con el camino
    # headless); el journal se lee solo para el guard LOOT→Wrye Bash. CON el almacén por
    # usuario de testigos, ``fase="verificar"`` demuestra frescura desde disco sin aceptar
    # un digest del modelo (A-4).
    #
    # M-04 (#866, H-2): el MISMO guard que cablean la GUI (``dispatcher_dependencies``) y el
    # ``SupervisorAgent``. Antes esta superficie pasaba ``validate_limit=False`` con el
    # comentario "se valida a nivel Supervisor", pero el agente LLM no pasa por el
    # Supervisor: con >254 plugins la GUI abortaba y Telegram / ``/api/chat`` no.
    # Un ``service`` inyectado (RC6, el de ``AppContext``) ya trae su journal; ``journal``
    # sólo alimenta al servicio construido acá.
    if service is None:
        service = WryeBashPipelineService(
            path_resolver=path_resolver,
            plugin_limit_guard=None if path_resolver is None else PluginLimitGuard(path_resolver=path_resolver).run,
            testigo_store=almacen_por_defecto(),
            journal=journal,
        )
    resultado = await service.ejecutar_fase_asistida(
        profile=profile,
        fase=fase,
        validate_limit=True,
        testigo_previo=testigo_previo,
        from_agent=True,
        aprobar_construccion=aprobar_construccion,
    )
    return json.dumps(_sanear_rutas(resultado))


#: Claves del contrato asistido que contienen una ruta del sistema de archivos. Las demás
#: son enums, un hash, un booleano o textos constantes del módulo de dominio.
_CLAVES_CON_RUTA: tuple[str, ...] = ("artefacto", "plugins_txt", "profile")


def _sanear_rutas(resultado: dict[str, Any]) -> dict[str, Any]:
    """Pasa por :func:`sanitize_for_prompt` las rutas antes de entregarlas al LLM.

    Copia y no muta: el dict del servicio puede estar referenciado por el journal o por el
    preflight adjunto (``preflight`` es el MISMO objeto que se devolvió), y sanear in situ
    alteraría lo que otro consumidor ya recibió.
    """
    saneado = dict(resultado)
    for clave in _CLAVES_CON_RUTA:
        valor = saneado.get(clave)
        if isinstance(valor, str):
            saneado[clave] = sanitize_for_prompt(valor)
    preflight = saneado.get("preflight")
    if isinstance(preflight, dict):
        saneado["preflight"] = _sanear_preflight(preflight)
    return saneado


def _sanear_preflight(reporte: dict[str, Any]) -> dict[str, Any]:
    """Copia del reporte de preflight con ``summary``/``details`` saneados.

    Los ``details`` incluyen nombres de archivo del overwrite (texto de terceros) que el
    sensor compone sin escapar; ``name`` y ``status`` son enums/constantes del dominio.
    """
    checks = reporte.get("checks")
    if not isinstance(checks, list):
        return dict(reporte)
    saneados: list[Any] = []
    for check in checks:
        if not isinstance(check, dict):
            saneados.append(check)
            continue
        copia = dict(check)
        if isinstance(copia.get("summary"), str):
            copia["summary"] = sanitize_for_prompt(copia["summary"])
        detalles = copia.get("details")
        if isinstance(detalles, list):
            copia["details"] = [sanitize_for_prompt(d) if isinstance(d, str) else d for d in detalles]
        saneados.append(copia)
    return {**reporte, "checks": saneados}


async def run_pandora(
    pandora_runner: Any,
    *,
    lock_manager: Any | None = None,
    snapshot_manager: Any | None = None,
    journal: Any | None = None,
    aprobar: Aprobador | None = None,
) -> str:
    """Execute Pandora Behavior Engine in auto mode (Skyrim SE) via PandoraRunner.

    Consolidation (obs #187): replaces the legacy AnimationHub-backed handler.
    The runner uses the unified ``_process`` helpers (timeout + kill-tree).

    Codex #213 (same P1 vector as ``run_loot_sort``/Audit #190): Pandora rewrites
    the shared behavior graphs, so every mutator delegates to
    :class:`PandoraPipelineService` and participates in the same
    ``behavior-graphs`` lock and rollback as the GUI Ritual. Callers without both
    protection managers fail closed before the runner can mutate shared output.

    T-26/T-28 (ADR 0002, review Codex #318): cuando ``journal`` está cableado (via
    ``app_context``) este path del agente TAMBIÉN emite la caja negra de vuelo —
    igual que ``run_loot_sort``. Sin cablearlo, un run de Pandora por Telegram/LLM
    mutaría los behavior graphs sin ``ActionManifest``/``FlightReport`` y T-26/T-28
    no estarían cubiertos para todos los callers de producción. Con ``journal=None``
    (callers legacy / tests) el comportamiento no cambia.

    ``aprobar``: mismo contrato que en ``run_loot_sort``; el pedido va después de las precondiciones
    y antes del lock ``behavior-graphs``.
    """
    if pandora_runner is None:
        detail = "PandoraRunner is not configured. Set pandora_exe in config or install it via setup_tools."
        return json.dumps({"success": False, "message": detail, "error": detail})

    missing_managers = [
        name
        for name, manager in (
            ("lock_manager", lock_manager),
            ("snapshot_manager", snapshot_manager),
        )
        if manager is None
    ]
    if missing_managers:
        detail = f"Pandora requiere protección; faltan: {', '.join(missing_managers)}"
        return json.dumps({"success": False, "message": detail, "error": detail})

    if aprobar is not None:
        rechazo = await aprobar()
        if rechazo is not None:
            return rechazo

    from sky_claw.local.tools.pandora_service import PandoraPipelineService

    service = PandoraPipelineService(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        pandora_runner=pandora_runner,
        journal=journal,
    )
    # The service serializes on the behavior-graphs lock and converts lock
    # contention / execution failures to a dict; map it to the tool's JSON
    # contract. A non-success carries the detail under ``logs``.
    try:
        res = await service.generate_animations()
    except Exception as exc:
        detail = sanitize_for_prompt(str(exc))
        return json.dumps({"success": False, "message": detail, "error": detail})
    raw_message = str(res.get("message", ""))
    # ``warnings`` es texto crudo de ``Engine.log`` (nombres de mods/nodos
    # controlados por el autor del mod que generó el log) — mismo origen no
    # confiable que ``message``/``stdout``/``stderr``, saneado con el mismo
    # criterio. Sin esto un mod malicioso podría inyectar instrucciones para el
    # LLM vía una línea ``WARN`` (hallazgo qodo, PR #439: el campo se agregó en
    # el mismo PR que sí saneó ``message`` y quedó afuera).
    warnings_crudos = res.get("warnings")
    out: dict[str, Any] = {
        "success": res.get("success", False),
        "message": sanitize_for_prompt(raw_message) if raw_message else "",
        # H-3: antes de ``stdout``, que en una corrida real supera los 50.000 caracteres: el router corta el JSON por
        # posición. Se sanea porque el de ``Settings.json`` trae una ruta y un error del sistema.
        **({"aviso_historial": sanitize_for_prompt(aviso)} if (aviso := aviso_de_historial(res)) is not None else {}),
        "return_code": res.get("return_code", -1),
        "stdout": sanitize_for_prompt(str(res.get("stdout", ""))) if res.get("stdout") else "",
        "stderr": sanitize_for_prompt(str(res.get("stderr", ""))) if res.get("stderr") else "",
        "duration_seconds": res.get("duration_seconds", 0.0),
        "warnings": (
            [sanitize_for_prompt(str(w)) for w in warnings_crudos] if isinstance(warnings_crudos, list) else []
        ),
    }
    if not out["success"] and res.get("logs"):
        out["error"] = sanitize_for_prompt(str(res["logs"]))
    return json.dumps(out)


def destino_de_bodyslide(mo2: Any, perfil: str) -> Any:
    """``DestinoDePublicacion`` de la instancia MO2 del registry (BodySlide 2d-2c-2c). Bloqueante.

    Vive acá, el único módulo de la capa del agente que importa el servicio (censo
    ``MODULOS_QUE_IMPORTAN_EL_SERVICIO``). Sin instancia no hay destino y el servicio falla cerrado
    (``PROTECTION_MISSING``).
    """
    if mo2 is None:
        return None
    from sky_claw.local.tools.bodyslide_service import destino_de_instancia

    return destino_de_instancia(mods_dir=mo2.mods_dir, data_root=mo2.data_root, perfil=perfil)


#: Lo que el agente hace con un preset explícito si se baja la barrera (igual que la GUI).
MOTIVO_CONSTRUCCION_NO_HABILITADA = (
    "Construir BodySlide desde Sky-Claw con un preset elegido todavía no está habilitado. "
    "No se construyó nada: guardá la elección del operador con save_bodyslide_preset."
)


async def respuesta_sin_construir_bodyslide(
    bodyslide_runner: Any,
    group: str,
    preset: str | None,
    *,
    lock_manager: Any | None = None,
    snapshot_manager: Any | None = None,
    destino: Callable[[], Any] | None = None,
    presets: Callable[[], Mapping[str, str]] | None = None,
    ganadores: Callable[[], Mapping[str, Mapping[str, str]]] | None = None,
) -> str | None:
    """El gate de ``run_bodyslide`` del agente, igual que la GUI. ``None`` = se puede construir.

    - Sin preset: no lanza nada y devuelve la elección del grupo para preguntarle al operador.
    - Con preset y la barrera baja: no construye (el servicio no lanza nada); se guarda con
      ``save_bodyslide_preset``, como el botón «Guardar elección» de la GUI.
    """
    from sky_claw.local.tools.bodyslide_service import construccion_con_preset_habilitada

    if not (isinstance(preset, str) and preset.strip()):
        # 2d-2c-2c: el destino lee la identidad de la máquina; fuera del event loop.
        publicacion = None if destino is None else await asyncio.to_thread(destino)
        return await preguntar_preset_bodyslide(
            bodyslide_runner,
            group,
            lock_manager=lock_manager,
            snapshot_manager=snapshot_manager,
            publicacion=publicacion,
            presets=presets,
            ganadores=ganadores,
        )
    if not construccion_con_preset_habilitada():
        return json.dumps(
            {"success": False, "message": MOTIVO_CONSTRUCCION_NO_HABILITADA, "group": group, "preset": preset},
            ensure_ascii=False,
        )
    return None


async def preguntar_preset_bodyslide(
    bodyslide_runner: Any,
    group: str,
    *,
    lock_manager: Any | None = None,
    snapshot_manager: Any | None = None,
    publicacion: Any | None = None,
    presets: Callable[[], Mapping[str, str]] | None = None,
    ganadores: Callable[[], Mapping[str, Mapping[str, str]]] | None = None,
) -> str:
    """``run_bodyslide`` sin preset: no lanza nada y devuelve lo necesario para preguntarle al operador.

    Misma lectura que la vista de elección de la GUI (``eleccion_de_preset`` del servicio, con la forma de
    ``eleccion_como_dict``): la lista verificada del grupo, lo guardado y la sugerencia. El preset es una
    decisión del operador; el agente pregunta, nunca elige.
    """
    from sky_claw.local.tools.bodyslide_service import (
        BodySlidePipelineService,
        construccion_con_preset_habilitada,
    )
    from sky_claw.local.tools.bodyslide_sugerencia import PresetsNoLegiblesError, eleccion_como_dict

    servicio = BodySlidePipelineService(
        runner=bodyslide_runner,
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        publicacion=publicacion,
        presets=presets,
        ganadores=ganadores,
    )
    try:
        eleccion = await servicio.eleccion_de_preset(group)
    except PresetsNoLegiblesError as exc:
        # Sin lista verificada no se ofrece una inventada.
        motivo = f"No se pudo leer la lista de presets del grupo {group!r}: {exc}. No se lanzó nada."
        return json.dumps({"success": False, "message": motivo, "group": group}, ensure_ascii=False)
    habilitada = construccion_con_preset_habilitada()
    if not eleccion.verificados:
        mensaje = (
            f"No hay presets verificados para el grupo {group!r}: revisá que el mod del preset esté activo "
            "en el perfil. No se lanzó nada."
        )
    else:
        siguiente = (
            # Review CodeRabbit #1131: ``resolver_preset`` rechaza un preset distinto del guardado, así que
            # un cambio de elección se guarda antes de construir, igual que en la GUI.
            "Si elige uno distinto del guardado, guardalo primero con save_bodyslide_preset; después llamá "
            "a run_bodyslide con ese preset."
            if habilitada
            else "Construir con un preset elegido todavía no está habilitado: guardá su respuesta con "
            "save_bodyslide_preset."
        )
        mensaje = (
            f"Falta el preset: preguntale al operador con qué preset construir el grupo {group!r}, "
            f"mostrándole los presets verificados (y la sugerencia, si hay). No elijas vos. {siguiente}"
        )
    return json.dumps(
        {
            "success": False,
            "message": mensaje,
            "necesita_preset": True,
            "construccion_habilitada": habilitada,
            **eleccion_como_dict(eleccion),
        },
        ensure_ascii=False,
    )


async def run_bodyslide_batch(
    bodyslide_runner: Any,
    group: str = "CBBE",
    output_path: str = "meshes",
    preset: str | None = None,
    build_morphs: bool = True,
    *,
    lock_manager: Any | None = None,
    snapshot_manager: Any | None = None,
    publicacion: Any | None = None,
    presets: Callable[[], Mapping[str, str]] | None = None,
    ganadores: Callable[[], Mapping[str, Mapping[str, str]]] | None = None,
) -> str:
    """Execute BodySlide in batch mode via the shared ``BodySlidePipelineService``.

    Args are pre-validated by AsyncToolRegistry.execute() via BodySlideBatchParams.

    La orquestación (lock ``bodyslide-meshes``, validación del grupo, staging y publicación
    journaleada al mod de salida) vive en
    :class:`~sky_claw.local.tools.bodyslide_service.BodySlidePipelineService`, el
    MISMO servicio que usa la GUI — el lock cross-process sólo protege si TODOS los
    mutadores participan (Codex #213). Esta tool sólo delega y serializa el dict.

    ``output_path`` se conserva en la firma por compatibilidad de contrato pero no
    determina dónde escribe BodySlide (se publica siempre al mod de salida).

    ``publicacion`` (2d-2c-2c) es el ``DestinoDePublicacion`` de la instancia MO2: lo arma el
    registry, nunca el LLM. Sin él el servicio falla cerrado.

    ``presets`` (PR 4a, D-I) lee los presets que eligió el operador; lo arma el registry. La resolución
    del preset vive en el servicio, no acá: esta tool solo reenvía el ``preset`` que pidió el LLM.
    """
    from sky_claw.local.tools.bodyslide_service import BodySlidePipelineService

    servicio = BodySlidePipelineService(
        runner=bodyslide_runner,
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        # 2d-2c-2c: el destino viene de la instancia MO2 del registry, nunca del LLM.
        publicacion=publicacion,
        # PR 4a: el lector de los presets guardados.
        presets=presets,
        ganadores=ganadores,
    )
    resultado = await servicio.ejecutar(group=group, preset=preset, build_morphs=build_morphs)
    # PR 3c (D-F): el veredicto del contrato viaja en su propio campo, separado de ``success``/``message``
    # y del ciclo de vida del trabajo (``estado`` de la tool en segundo plano).
    # El veredicto va primero: un corte del router por el final nunca se lo lleva (review #1101).
    return json.dumps({"estado_contrato": resultado.estado.value, **resultado.payload})
