"""External tools installer for Sky-Claw agent.

Handler for downloading and installing modding tools (LOOT, xEdit, Pandora, BodySlide).
Extracted from tools.py as part of M-13 refactoring.

TASK-011 Tech Debt Cleanup: Removed redundant Pydantic instantiation.
Validation is now centralized in AsyncToolRegistry.execute().
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import pathlib
from typing import Any

import aiohttp

from sky_claw.app.agent.tools.aprobacion_corridas import PLAZO_APROBACION_EN_ROUND_S, crear_aprobador
from sky_claw.app.security.network_gateway import GatewayTCPConnector, NetworkGateway
from sky_claw.app.security.sanitize import sanitize_for_prompt
from sky_claw.local.mo2.candado_de_mods import SIN_CANDADO, CandadoDeModsError, candado_de_mods
from sky_claw.local.tools.synthesis_cableado import SUBCARPETA_DEL_CLI_DE_SYNTHESIS

logger = logging.getLogger(__name__)


def _error_result(message: str) -> dict[str, Any]:
    """Construye el resultado de error canónico."""
    return {"success": False, "message": message}


# Aviso de operación parcial: la tool quedó en disco pero el campo que la hace
# utilizable no se pudo guardar. Corto a propósito — `LLMRouter` trunca el
# resultado a 4000 chars y un JSON de seis tools con `mod_dirs`/`versions` ya es
# voluminoso: un JSON cortado a la mitad le sirve al LLM menos que el defecto que
# este aviso vino a cerrar.
# Dice sólo lo que se verificó: que el guardado no se aplicó. NO afirma que la
# config quede sin el valor — los dos `save` escriben atómicamente (temporal +
# `os.replace`), así que un fallo deja intacto lo que ya estaba, y una tool con
# `already_existed=True` cuyo campo ya se había persistido en una corrida previa
# sigue teniéndolo. Desde acá no se puede distinguir ese caso del genuino sin
# releer el archivo, así que el aviso no promete cuál de los dos es (review Qodo
# #455). Ancla del save atómico: `test_guardar_config_no_trunca_el_archivo_si_la
# _escritura_falla` en `tests/test_local_config_persistencia.py`.
# Tampoco promete que reintentar lo arregle: si el guardado falla por una causa
# persistente —disco lleno, permisos— el reintento vuelve a fallar igual, y
# "reintentar es seguro" leído como remedio manda al agente a un bucle. Dice las
# dos cosas por separado: dónde está el motivo, y que reinstalar no rompe nada
# (evita que un `success: false` empuje a desinstalar o re-descargar).
_AVISO_PERSISTENCIA = (
    "Instalado en disco, pero no se pudo guardar la configuración: lo que esta operación "
    "escribió no quedó aplicado. El motivo está en el log; reinstalar es seguro pero no lo arregla."
)

# Fallos de persistencia CONOCIDOS, los que la capa de config documenta como
# suyos: `OSError` (disco lleno, permisos, archivo tomado), `ValueError` (config
# ilegible — `tomllib.TOMLDecodeError` y `json.JSONDecodeError` heredan de él, y
# el lector es fail-closed a propósito) y `TypeError` (`guardar_config` rechaza
# explícitamente un objeto que no sabe persistirse). Ante cualquiera de ellos la
# operación es parcial y se avisa.
#
# Lo que NO esté acá es un defecto de programación —un `AttributeError` de una
# implementación de config rota, por ejemplo—: se loguea y se relanza, porque
# disfrazarlo de "no pude guardar en disco" reporta un estado que nadie verificó.
# `.github/coding_conventions.md` §2.5 lo pide explícitamente, y §3 prohíbe el
# `except Exception` desnudo; el gate no lo ataja porque `BLE001` está exento en
# todo `sky_claw/app/**` (review #455).
_FALLOS_DE_PERSISTENCIA = (OSError, ValueError, TypeError)

_AVISO_SYNTHESIS_EXE = (
    "Se guardó la ruta del CLI de Synthesis. Al reiniciar se verifica la instalación. "
    "Si configurás SYNTHESIS_EXE, esa ruta tiene prioridad."
)


#: Con qué empieza el ``message`` de una activación que no se completó. Los mods quedaron en ``mods/``.
_SIN_ACTIVAR = "Instalado en disco pero no activado en el perfil"


async def _activar_en_modlist(
    mods: list[Any],
    mo2: Any | None,
    profile: str | None,
    herramienta: str,
    *,
    lock_manager: Any | None,
    hitl: Any | None = None,
) -> dict[str, Any]:
    """Activa ``mods`` en el ``modlist.txt`` del perfil y devuelve los campos del contrato.

    Instalar en ``mods/`` no activa: sin ``+Nombre`` en el modlist USVFS no monta el mod.
    Es el ÚNICO sitio que decide la activación de las ramas de ``setup_tools`` que instalan
    bajo ``mods/`` (NGIO y Community Shaders): repartir el bloque en cada rama fue
    exactamente el defecto que dejó a NGIO reportando éxito sin activar.

    ``activacion`` ∈ ``ok|parcial|fallo|no_disponible|vacio|denegada``; ``success`` es exactamente
    ``activacion == "ok"`` y ``message`` es vacío sólo en éxito. ``vacio`` impide que
    ``0 == 0`` se lea como «todo activado» (ningún instalador actual devuelve ``[]``).

    SEC-08: antes de tomar :func:`candado_de_mods` y mutar ``modlist.txt`` exige aprobación
    humana vía :func:`crear_aprobador` (``setup_tools`` pregunta siempre, sin atajo de «Modo
    local»). Las precondiciones (``mods``, ``mo2``/``profile``, ``lock_manager``) se validan
    antes de preguntar. Igual que ``toggle_mod``, lo que ya está activo en el perfil no se pregunta
    ni se toca: el pedido nombra solo lo que va a cambiar y, si no falta nada, no hay pedido. La
    activación va entera bajo :func:`candado_de_mods`: mientras LOOT ordena no se activa nada y el
    ``message`` dice por qué.
    """
    activados: list[str] = []
    activacion = "no_disponible"
    error: str | None = None
    if not mods:
        activacion = "vacio"
        error = "el instalador no devolvió componentes"
    elif mo2 is None or not profile:
        error = "no hay MO2 o perfil en el contexto de esta sesión"
    elif lock_manager is None:
        activacion = "fallo"
        error = SIN_CANDADO
    else:
        try:
            faltan: list[Any] = []
            for m in mods:
                cambio = await mo2.inspeccionar_cambio_de_estado(m.mod_name, profile, True)
                if cambio is not None and cambio.ya_esta:
                    activados.append(m.mod_name)
                else:
                    faltan.append(m)
            if faltan:
                perfil_sano = sanitize_for_prompt(str(profile), max_length=128)
                nombres = ", ".join(sanitize_for_prompt(str(m.mod_name), max_length=128) for m in faltan)
                rechazo_json = await crear_aprobador(
                    hitl,
                    herramienta="setup_tools",
                    motivo=f"Activar {herramienta} en el perfil {perfil_sano} (setup_tools)",
                    detalle=f"Activar en modlist.txt del perfil '{perfil_sano}' los mods de {herramienta}: {nombres}.",
                    plazo=PLAZO_APROBACION_EN_ROUND_S,
                    que_no_paso=f"{_SIN_ACTIVAR} (denegada)",
                )()
                if rechazo_json is not None:
                    # ``status``/``success``/``message`` son los del rechazo, el mismo contrato que las demás tools.
                    return {**json.loads(rechazo_json), "activados": activados, "activacion": "denegada"}
                async with candado_de_mods(lock_manager, mo2.mods_dir):
                    for m in faltan:
                        await mo2.add_mod_to_modlist(m.mod_name, profile=profile)
                        activados.append(m.mod_name)
            activacion = "ok" if len(activados) == len(mods) else "parcial"
        except CandadoDeModsError as exc:
            logger.warning("%s quedó sin activar: %s", herramienta, exc)
            activacion = "fallo"
            error = str(exc)
        except Exception as exc:  # noqa: BLE001 — degradar a fallo parcial, no perder el resultado
            logger.exception("Activación en modlist falló para %s", herramienta)
            activacion = "parcial" if activados else "fallo"
            error = str(exc)
    return {
        "activados": activados,
        "activacion": activacion,
        "success": activacion == "ok",
        "message": "" if activacion == "ok" else (f"{_SIN_ACTIVAR} ({activacion})" + (f": {error}" if error else "")),
    }


def _marcar_grass_cache_helper(mods: list[Any]) -> list[bool]:
    """Por cada componente instalado: ¿es Grass Cache Helper NG CONFIRMADO? (por contenido).

    GCH habilitado sin caché de pasto deja Skyrim sin pasto y sin error, así que la rama
    ``ngio`` lo instala pero NO lo activa. Una carpeta que no se pudo inspeccionar NO se marca:
    sigue a la activación, donde el embudo de ``MO2Controller`` la rechaza (fail-closed) y el
    resultado sale ``parcial``/``fallo``. Marcarla acá la sacaría de la cuenta y dejaría un
    ``success: true`` con un componente sin activar (falso verde).
    """
    from sky_claw.local.mo2.grass_consumo import contiene_grass_cache_helper

    marcas: list[bool] = []
    for m in mods:
        try:
            marcas.append(contiene_grass_cache_helper(pathlib.Path(m.mod_dir)))
        except OSError:
            logger.warning("No pude inspeccionar %s: decide el embudo del modlist", m.mod_dir)
            marcas.append(False)
    return marcas


def _estado_de_consumo_de_pasto(mo2: Any | None, profile: str | None) -> tuple[bool | None, list[str]]:
    """Participación efectiva de Grass Cache Helper NG (mods o DLL física) y advertencias.

    ``None`` si el perfil no se pudo leer. Avisa si GCH YA está habilitado sin caché de pasto
    visible. Solo lectura: no lo deshabilita (decidirlo es del operador). Cubre los perfiles que
    quedaron así antes del guard del embudo, cuando ``setup_tools`` activaba GCH en AE.
    """
    from sky_claw.local.mo2.grass_consumo import mods_habilitados_con_gch
    from sky_claw.local.mo2.grass_overlay import capas_gch_fisicas, hay_cache_de_pasto_visible

    data_root = getattr(mo2, "data_root", None)
    mods_dir = getattr(mo2, "mods_dir", None)
    if not profile or not isinstance(data_root, pathlib.Path) or not isinstance(mods_dir, pathlib.Path):
        return None, []
    modlist = data_root / "profiles" / profile / "modlist.txt"
    try:
        juego = getattr(mo2, "game_path", None)
        fisicas = capas_gch_fisicas(data_root, juego if isinstance(juego, pathlib.Path) else None)
        try:
            lineas = modlist.read_text(encoding="utf-8-sig").splitlines()
        except FileNotFoundError:
            lineas = []
        con_gch = mods_habilitados_con_gch(lineas, mods_dir)
    except (OSError, UnicodeError) as exc:
        return None, [f"No pude verificar si Grass Cache Helper NG está habilitado sin caché en '{profile}': {exc}"]
    if fisicas:
        aviso = f"Grass Cache Helper NG está en {', '.join(fisicas)}. El modlist no apaga esa DLL."
        if not hay_cache_de_pasto_visible(
            modlist_txt=modlist, mods_dir=mods_dir, overwrite_dir=data_root / "overwrite"
        ):
            aviso += " No hay caché de pasto (*.cgid) visible."
        return True, [aviso]
    if not con_gch or hay_cache_de_pasto_visible(
        modlist_txt=modlist, mods_dir=mods_dir, overwrite_dir=data_root / "overwrite"
    ):
        return bool(con_gch), []
    return bool(con_gch), [
        f"Grass Cache Helper NG está habilitado en el perfil '{profile}' ({', '.join(con_gch)}) y no hay "
        "caché de pasto (*.cgid) visible: Skyrim va a quedar sin pasto. Deshabilitalo en MO2 hasta "
        "generar la caché."
    ]


def _estado_de_gch_en_el_perfil(gch_habilitados: bool | None) -> str:
    """Estado EFECTIVO de Grass Cache Helper NG en el perfil, para el campo ``gch`` del resultado.

    Nunca «inactivo» si el perfil ya tenía un GCH habilitado (con cualquier nombre de carpeta:
    se detecta por contenido, así que no hace falta comparar nombres). ``no_verificado`` si el
    perfil no se pudo leer.
    """
    if gch_habilitados is None:
        return "no_verificado"
    return "habilitado_previamente" if gch_habilitados else "instalado_inactivo"


async def _instalar_synthesis(
    tools_installer: Any,
    install_dir: pathlib.Path,
    local_cfg: Any | None,
    config_path: pathlib.Path | None,
    *,
    dotnet: pathlib.Path,
    git: pathlib.Path,
) -> dict[str, Any]:
    """El trabajo de instalación del Synthesis CLI (PR-4b2), fuera del round del router.

    Instala por ``ensure_synthesis_cli`` (HITL de egress + lock de la carpeta), escribe
    ``synthesis_exe``, fija ``SYNTHESIS_EXE`` en la sesión viva y persiste la config. Mismo
    contrato que las ramas hermanas de ``setup_tools``: instalado en disco pero sin guardar es
    ``success: False`` con :data:`_AVISO_PERSISTENCIA`. Un ``ToolInstallError`` vuelve como
    resultado; cualquier otra excepción la convierte en fallo la frontera del gestor.
    """
    from sky_claw.local.local_config import escribir_campo, guardar_config_bloqueante
    from sky_claw.local.tools.synthesis_cableado import raiz_de_cache_de_synthesis
    from sky_claw.local.tools_installer import ToolInstallError

    try:
        resultado = await tools_installer.ensure_synthesis_cli(
            install_dir / SUBCARPETA_DEL_CLI_DE_SYNTHESIS,
            dotnet=dotnet,
            git=git,
            cache_raiz=raiz_de_cache_de_synthesis(),
        )
    except ToolInstallError as exc:
        return _error_result(str(exc))
    exe = str(resultado.exe_path)
    if local_cfg:
        escribir_campo(local_cfg, "synthesis_exe", exe)
    # La sesión viva usa SYNTHESIS_EXE. Se pisa (como
    # `run_ritual_install` de la GUI): la instalación recién verificada manda sobre un valor
    # previo. `install_dir` ya es raíz del sandbox, así que el exe es alcanzable en esta sesión.
    os.environ["SYNTHESIS_EXE"] = exe
    entrada: dict[str, Any] = {
        "status": "already_installed" if resultado.already_existed else "installed",
        "exe_path": exe,
        "version": resultado.version,
        "success": True,
        "message": "",
    }
    # El trabajo termina DESPUÉS del guardado de `setup_tools`: persiste él mismo. Sin config o
    # sin ruta no hay dónde guardar, el mismo desenlace parcial que fallar al guardar.
    if not (local_cfg and config_path):
        persistencia_ok = False
    else:
        try:
            await guardar_config_bloqueante(local_cfg, config_path)
            persistencia_ok = True
        except _FALLOS_DE_PERSISTENCIA:
            logger.exception("No se pudo persistir synthesis_exe en %s", config_path)
            persistencia_ok = False
    if not persistencia_ok:
        entrada["success"] = False
        entrada["message"] = _AVISO_PERSISTENCIA
    else:
        entrada["aviso"] = _AVISO_SYNTHESIS_EXE
    return entrada


async def setup_tools(
    tools_installer: Any,
    install_dir: pathlib.Path,
    local_cfg: Any | None,
    config_path: pathlib.Path | None,
    downloader: Any | None,
    tools: list[str] | None = None,
    *,
    gateway: NetworkGateway | None = None,
    session: aiohttp.ClientSession | None = None,
    mods_dir: pathlib.Path | None = None,
    mo2: Any | None = None,
    profile: str | None = None,
    lock_manager: Any | None = None,
    synthesis_jobs: Any | None = None,
    hitl: Any | None = None,
) -> str:
    """Download and install tools (loot, xedit, pandora, bodyslide, ngio, community_shaders, synthesis).

    Args are pre-validated by AsyncToolRegistry.execute() via SetupToolsParams.

    Consolidation (obs #187): the ``animation_hub`` parameter was removed.
    Installed tool paths are persisted in ``local_cfg``, which the
    AsyncToolRegistry resolvers read at call time — updating an attribute
    on a hub instance was a no-op (the hub read from a frozen config). The
    ``loot_exe_ref`` list parameter was removed for the same reason: callers
    passed a fresh list per invocation, so the post-install mutation never
    propagated; LOOT now follows the same call-time ``local_cfg`` resolution.

    Args:
        tools_installer: ToolsInstaller instance.
        install_dir: Installation directory for tools.
        local_cfg: Config (TOML, lo que inyecta AppContext) o LocalConfig
            (JSON legacy); puede ser None. Los campos se escriben con
            ``escribir_campo`` y se persisten con ``guardar_config`` porque las
            dos clases guardan su estado en lugares distintos: un ``setattr``
            crudo sobre ``Config`` crea un atributo que ningún ``save`` mira.
        config_path: Path to local config file.
        downloader: NexusDownloader instance (may be None).
        tools: List of tools to install. Defaults to all.
        lock_manager: Gestor del candado de mods (``ngio`` y ``community_shaders`` activan mods).
            Sin él se instalan pero no se activan.
        synthesis_jobs: ``GestorDeTrabajosDeSynthesis`` de ``run_synthesis``. ``synthesis`` se
            instala como trabajo en segundo plano ahí; sin gestor esa rama falla cerrada.

    Returns:
        JSON string con una entrada por tool. Una tool que quedó instalada en
        disco pero cuyo campo de config no se pudo guardar se devuelve con
        ``success: False`` y :data:`_AVISO_PERSISTENCIA`, conservando sus campos
        estructurados (``status``, ``exe_path``, ``mods``): la operación fue
        parcial, no exitosa, y reportarla como éxito total es el "éxito visual"
        que la review del PR #445 le hizo corregir al gemelo de la GUI. Un fallo
        de persistencia CONOCIDO (:data:`_FALLOS_DE_PERSISTENCIA`) ya no se
        propaga como excepción — eso perdía el resultado entero. Uno desconocido
        sí, tras loggearlo: disfrazar un bug de la capa de config de "no pude
        guardar en disco" afirma un estado que nadie verificó. Por la misma
        razón el aviso dice que el guardado no se aplicó y no que la clave falte
        en el archivo: eso último no se puede saber sin releerlo.
    """
    from sky_claw.local.local_config import escribir_campo, guardar_config_bloqueante
    from sky_claw.local.tools_installer import ToolInstallError

    if tools_installer is None:
        return json.dumps(_error_result("Tools installer is not configured"))

    results: dict[str, Any] = {}
    # Tools cuyo desenlace depende de que la config se persista: si el guardado
    # no ocurre, el path o el registro que acaban de escribir no sobreviven al
    # reinicio y la operación fue parcial, no exitosa. Se registra DESPUÉS de
    # publicar el resultado de la iteración (así la invariante "clave registrada ⟺
    # la entrada es el dict de esa iteración" se sostiene sola) y con
    # independencia de que `local_cfg` exista: no tener dónde escribir es el
    # mismo desenlace parcial que fallar al escribir. La entrada puede nacer ya
    # con `success: False` (ngio / community_shaders: activación fallida o no
    # disponible) y aun así registrarse, porque escribió `*_mods` en la config.
    requieren_persistencia: list[str] = []
    # Ramas ya instaladas cuya activación fue denegada por HITL: no escriben `*_mods`, así que
    # no corresponde anexarles `_AVISO_PERSISTENCIA` si no hay dónde persistir o falla el guardado.
    # `requieren_persistencia.append(...)` se mantiene incondicional por el ancla AST de
    # `tests/test_setup_tools_persistencia.py`.
    omitieron_escritura_config: set[str] = set()

    # TASK-013 P1: Zero-Trust egress policy — a missing NetworkGateway means
    # the integration layer is misconfigured. Abort immediately rather than
    # degrade to an unprotected session that bypasses SSRF/allow-list defences.
    # NOTE: This check is unconditional — even an injected `session` is rejected
    # when gateway=None, preventing a false-success path where the installer
    # runs with an unvetted session that bypasses SSRF/allow-list enforcement.
    if gateway is None:
        logger.error("setup_tools called without NetworkGateway — aborting (Zero-Trust policy)")
        return json.dumps(
            _error_result("NetworkGateway is required for all egress. Configure the gateway before calling this tool.")
        )

    own_session = False
    if session is None:
        session = aiohttp.ClientSession(
            connector=GatewayTCPConnector(gateway, limit=10),
        )
        own_session = True

    try:
        for tool_name in tools or ["loot", "xedit", "pandora", "bodyslide", "ngio"]:
            tool_name_lower = tool_name.lower()
            try:
                if tool_name_lower == "loot":
                    result = await tools_installer.ensure_loot(install_dir, session)
                    if local_cfg:
                        escribir_campo(local_cfg, "loot_exe", str(result.exe_path))
                    results["loot"] = {
                        "status": "already_installed" if result.already_existed else "installed",
                        "exe_path": str(result.exe_path),
                        "version": result.version,
                        "success": True,
                        "message": "",
                    }
                    requieren_persistencia.append("loot")
                elif tool_name_lower == "xedit":
                    result = await tools_installer.ensure_xedit(install_dir, session)
                    # Escribe SIEMPRE, como sus cinco hermanos. Antes lo hacía sólo
                    # con `not already_existed`, y eso dejaba un agujero: con SSEEdit
                    # ya presente en `install_dir` y `xedit_exe` ausente de la config,
                    # la tool devolvía éxito y el path nunca se registraba — el agente
                    # no podía resolver xEdit tras reiniciar. `ensure_xedit` devuelve
                    # el exe que encontró DENTRO de `install_dir`, así que registrarlo
                    # es exactamente lo que hacen loot/pandora/bodyslide (review #455).
                    if local_cfg:
                        escribir_campo(local_cfg, "xedit_exe", str(result.exe_path))
                    results["xedit"] = {
                        "status": "already_installed" if result.already_existed else "installed",
                        "exe_path": str(result.exe_path),
                        "version": result.version,
                        "success": True,
                        "message": "",
                    }
                    requieren_persistencia.append("xedit")
                elif tool_name_lower == "pandora":
                    result = await tools_installer.ensure_pandora(install_dir, session)
                    if local_cfg:
                        escribir_campo(local_cfg, "pandora_exe", str(result.exe_path))
                    results["pandora"] = {
                        "status": "already_installed" if result.already_existed else "installed",
                        "exe_path": str(result.exe_path),
                        "version": result.version,
                        "success": True,
                        "message": "",
                    }
                    requieren_persistencia.append("pandora")
                elif tool_name_lower == "bodyslide":
                    result = await tools_installer.ensure_bodyslide(install_dir, session, downloader)
                    if local_cfg:
                        escribir_campo(local_cfg, "bodyslide_exe", str(result.exe_path))
                    results["bodyslide"] = {
                        "status": "already_installed" if result.already_existed else "installed",
                        "exe_path": str(result.exe_path),
                        "version": result.version,
                        "success": True,
                        "message": "",
                    }
                    requieren_persistencia.append("bodyslide")
                elif tool_name_lower == "ngio":
                    # Dependencias del precache de grass (Stage 8): se instalan
                    # como mods de MO2 (no tienen exe) y la selección SE/AE la
                    # decide la edición real del ejecutable del juego.
                    from sky_claw.local.discovery.scanner import detect_skyrim_edition

                    mo2_root = getattr(local_cfg, "mo2_root", None) if local_cfg else None
                    target_mods_dir = mods_dir or (pathlib.Path(mo2_root) / "mods" if mo2_root else None)
                    skyrim_str = getattr(local_cfg, "skyrim_path", None) if local_cfg else None
                    if not target_mods_dir:
                        results["ngio"] = _error_result("mo2_root no configurado: corré el escaneo de entorno primero.")
                        continue
                    if not skyrim_str:
                        results["ngio"] = _error_result(
                            "skyrim_path no configurado: no puedo detectar SE vs AE para NGIO."
                        )
                        continue
                    skyrim_exe = pathlib.Path(skyrim_str) / "SkyrimSE.exe"
                    if not skyrim_exe.is_file():
                        detail = (
                            f"No encontré SkyrimSE.exe en {skyrim_str}: NGIO-NG requiere "
                            "Skyrim SE/AE (revisá skyrim_path)."
                        )
                        results["ngio"] = _error_result(detail)
                        continue
                    # pefile hace I/O síncrono de PE: fuera del event loop.
                    edition = await asyncio.to_thread(detect_skyrim_edition, skyrim_exe)
                    mods = await tools_installer.ensure_ngio(
                        target_mods_dir,
                        session,
                        downloader,
                        edition=edition,
                    )
                    # Grass Cache Helper NG se instala pero NO se activa: sin caché de pasto
                    # deja Skyrim sin pasto y sin error. Se filtra por contenido (su DLL).
                    marcas_gch = await asyncio.to_thread(_marcar_grass_cache_helper, mods)
                    gch_inactivos = [m.mod_name for m, es in zip(mods, marcas_gch, strict=True) if es]
                    activables = [m for m, es in zip(mods, marcas_gch, strict=True) if not es]
                    activacion_campos = await _activar_en_modlist(
                        activables, mo2, profile, "NGIO", lock_manager=lock_manager, hitl=hitl
                    )
                    ya_instalados = all(m.already_existed for m in mods)
                    if local_cfg and (not ya_instalados or activacion_campos.get("activacion") != "denegada"):
                        escribir_campo(local_cfg, "ngio_mods", [m.mod_name for m in mods])
                    elif ya_instalados and activacion_campos.get("activacion") == "denegada":
                        omitieron_escritura_config.add("ngio")
                    gch_habilitados, advertencias = await asyncio.to_thread(_estado_de_consumo_de_pasto, mo2, profile)
                    results["ngio"] = {
                        "status": ("already_installed" if ya_instalados else "installed"),
                        "edition": edition.value,
                        "mods": [m.mod_name for m in mods],
                        "mod_dirs": [str(m.mod_dir) for m in mods],
                        "versions": {m.mod_name: m.version for m in mods},
                        **(
                            {"gch": _estado_de_gch_en_el_perfil(gch_habilitados), "gch_mods": gch_inactivos}
                            if gch_inactivos
                            else {}
                        ),
                        **({"advertencias": advertencias} if advertencias else {}),
                        **activacion_campos,
                    }
                    requieren_persistencia.append("ngio")
                elif tool_name_lower == "community_shaders":
                    # Autoinstalador de Community Shaders (blueprint 1786043077717):
                    # mods de MO2 (misma clase que NGIO, NO la de SKSE) cuyos gates
                    # de host — versión del juego, SKSE, ENB, preloader de Engine
                    # Fixes — consultan la raíz del juego, no la intención del
                    # caller. Opt-in deliberado: NO está en la lista default.
                    from sky_claw.local.discovery.scanner import detect_skyrim_edition, read_skyrim_version

                    mo2_root = getattr(local_cfg, "mo2_root", None) if local_cfg else None
                    target_mods_dir = mods_dir or (pathlib.Path(mo2_root) / "mods" if mo2_root else None)
                    skyrim_str = getattr(local_cfg, "skyrim_path", None) if local_cfg else None
                    if not target_mods_dir:
                        results["community_shaders"] = _error_result(
                            "mo2_root no configurado: corré el escaneo de entorno primero."
                        )
                        continue
                    if not skyrim_str:
                        results["community_shaders"] = _error_result(
                            "skyrim_path no configurado: no puedo detectar versión/edición para Community Shaders."
                        )
                        continue
                    skyrim_exe = pathlib.Path(skyrim_str) / "SkyrimSE.exe"
                    if not skyrim_exe.is_file():
                        detail = (
                            f"No encontré SkyrimSE.exe en {skyrim_str}: Community Shaders "
                            "requiere Skyrim SE/AE (revisá skyrim_path)."
                        )
                        results["community_shaders"] = _error_result(detail)
                        continue
                    # pefile hace I/O síncrono de PE: fuera del event loop.
                    edition = await asyncio.to_thread(detect_skyrim_edition, skyrim_exe)
                    game_version = await asyncio.to_thread(read_skyrim_version, skyrim_exe)
                    mods = await tools_installer.ensure_community_shaders(
                        target_mods_dir,
                        session,
                        downloader,
                        edition=edition,
                        game_version=game_version,
                        game_dir=pathlib.Path(skyrim_str),
                    )
                    # Sin `+Nombre` en modlist.txt, USVFS no monta los mods y el juego
                    # nunca ve CommunityShaders.dll: misma activación que NGIO.
                    activacion_campos = await _activar_en_modlist(
                        mods, mo2, profile, "Community Shaders", lock_manager=lock_manager, hitl=hitl
                    )
                    ya_instalados = all(m.already_existed for m in mods)
                    if local_cfg and (not ya_instalados or activacion_campos.get("activacion") != "denegada"):
                        escribir_campo(local_cfg, "community_shaders_mods", [m.mod_name for m in mods])
                    elif ya_instalados and activacion_campos.get("activacion") == "denegada":
                        omitieron_escritura_config.add("community_shaders")
                    results["community_shaders"] = {
                        "status": ("already_installed" if ya_instalados else "installed"),
                        "edition": edition.value,
                        "game_version": game_version,
                        "mods": [m.mod_name for m in mods],
                        "mod_dirs": [str(m.mod_dir) for m in mods],
                        "versions": {m.mod_name: m.version for m in mods},
                        **activacion_campos,
                    }
                    # El registro de persistencia es incondicional (ancla AST de
                    # test_setup_tools_persistencia): el campo se guarda siempre;
                    # el éxito visual lo decide `activacion` (vía `activacion_campos`).
                    requieren_persistencia.append("community_shaders")
                elif tool_name_lower == "synthesis":
                    # PR-4b2 (ADR 0019 §4). Opt-in deliberado, como Community Shaders: compila
                    # el CLI con red (git + NuGet) y cada egress pide aprobación HITL. La
                    # aprobación y el lock de la carpeta viven DENTRO de `ensure_synthesis_cli`:
                    # toda superficie que instale Synthesis pasa por ahí (censo AST en
                    # tests/test_setup_tools_synthesis.py). La GUI no instala Synthesis.
                    #
                    # Corre como TRABAJO en el gestor de `run_synthesis`: la primera instalación
                    # espera aprobaciones humanas y compila, y el router cancela cada tool a los
                    # 120 s (review Codex #1079). El trabajo escribe y persiste `synthesis_exe`
                    # él mismo (`_instalar_synthesis`): esta rama no escribe config.
                    from sky_claw.app.agent.tools.synthesis_tools import MOTIVO_SIN_GESTOR
                    from sky_claw.local.tools.synthesis_cableado import validar_rutas_de_synthesis

                    if synthesis_jobs is None:
                        results["synthesis"] = _error_result(MOTIVO_SIN_GESTOR)
                        continue
                    # Misma regla de admisión que la Fase 1 del arranque, ANTES de ocupar la
                    # ranura: una toolchain inválida no lanza nada. pefile hace I/O síncrono.
                    rutas, motivo = await asyncio.to_thread(
                        validar_rutas_de_synthesis,
                        dotnet=getattr(local_cfg, "synthesis_dotnet_path", None) if local_cfg else None,
                        git=getattr(local_cfg, "synthesis_git_path", None) if local_cfg else None,
                    )
                    if rutas is None:
                        results["synthesis"] = _error_result(f"{motivo} (configurá la toolchain de Synthesis)")
                        continue
                    dotnet, git = rutas
                    results["synthesis"] = synthesis_jobs.iniciar_instalacion(
                        parametros={"dotnet": str(dotnet), "git": str(git)},
                        instalar=functools.partial(
                            _instalar_synthesis,
                            tools_installer,
                            install_dir,
                            local_cfg,
                            config_path,
                            dotnet=dotnet,
                            git=git,
                        ),
                    )
                else:
                    detail = (
                        f"Unknown tool: {tool_name!r}. Supported: loot, xedit, pandora, "
                        "bodyslide, ngio, community_shaders, synthesis"
                    )
                    results[tool_name] = _error_result(detail)
            except ToolInstallError as exc:
                results[tool_name_lower] = _error_result(str(exc))
            except Exception as exc:
                logger.error("Failed to install %s: %s", tool_name, exc)
                results[tool_name_lower] = _error_result(str(exc))

    finally:
        if own_session and session and not session.closed:
            await session.close()

    # Persist configuration if tools were installed
    # RND-02: Delegar I/O síncrono a thread pool para no bloquear el event loop.
    # `_bloqueante` serializa además con `run_ritual_install` de la GUI (mismo
    # config.toml, mismo proceso) — ver el comentario de módulo en
    # local_config.py sobre por qué hace falta (review PR #444).
    #
    # El guardado NO se condiciona a que alguien se haya registrado: `Config.save()`
    # persiste por generaciones sucias, no por diff de valores (merge-on-save F1),
    # así que saltearlo dejaría colgados los cambios pendientes que otro camino dejó
    # sobre el objeto `Config` compartido.
    pendientes_de_guardar = [c for c in dict.fromkeys(requieren_persistencia) if c not in omitieron_escritura_config]
    persistencia_ok = True
    if local_cfg and config_path:
        try:
            await guardar_config_bloqueante(local_cfg, config_path)
        except _FALLOS_DE_PERSISTENCIA:
            # Sin esto la excepción se propagaba y se llevaba puesto `results`
            # entero: el caller no se enteraba de que la instalación SÍ había
            # ocurrido. La GUI ya degradaba en vez de romper (`run_ritual_install`).
            logger.exception("No se pudo persistir la configuración en %s", config_path)
            persistencia_ok = False
        except Exception:
            # Desconocida: se loguea con traza y se relanza. Perder `results` es
            # malo, pero devolver "instalado, sólo falló el guardado" ante un bug
            # de la capa de config afirma algo que no se verificó — y deja el
            # defecto invisible para quien tenga que arreglarlo.
            logger.exception("Fallo inesperado al persistir la configuración en %s", config_path)
            raise
    elif pendientes_de_guardar:
        # Sin config o sin su ruta el guardado no puede correr: mismo desenlace
        # parcial que si hubiera lanzado. Cubrir sólo la excepción dejaba vivo el
        # éxito visual — es la corrección que la review adversarial del PR #445 le
        # hizo al gemelo de la GUI (`persistencia_ok = config_path is not None`).
        persistencia_ok = False

    if not persistencia_ok:
        # Sólo se degrada lo que dependía del guardado. Una entrada que sigue siendo el
        # dict de éxito pasa a `success: False` con el aviso; una que YA estaba fallida
        # (p. ej. activación en modlist fallida, o un error de una segunda vuelta del
        # bucle: `tools` es una lista sin dedupe) conserva su `success` y su motivo y
        # recibe el aviso ANEXADO — pisarlo perdería el motivo real, y no anexarlo
        # ocultaba el segundo fallo (el guardado) detrás del primero.
        for clave in pendientes_de_guardar:
            entrada = results.get(clave)
            if not isinstance(entrada, dict):
                continue
            if entrada.get("success") is True:
                entrada["success"] = False
                entrada["message"] = _AVISO_PERSISTENCIA
            elif _AVISO_PERSISTENCIA not in str(entrada.get("message", "")):
                previo = str(entrada.get("message", ""))
                entrada["message"] = f"{previo} | {_AVISO_PERSISTENCIA}" if previo else _AVISO_PERSISTENCIA
        # Si nadie se registró, el fallo queda sólo en el log: ninguna tool de
        # este resultado escribió un campo, así que no hay nada que degradar.

    return json.dumps(results)
