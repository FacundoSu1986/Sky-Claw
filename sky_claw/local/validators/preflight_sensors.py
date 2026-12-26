"""Builders compartidos de sensores de preflight (T-16d).

Extrae la costura de sensores que ``loot_service``, ``xedit_service`` y
``synthesis_service`` duplicaban en sus ``_ensure_preflight``:

* ``build_vfs_sensor`` — construye el :class:`VfsHealthChecker` sobre las rutas
  CRUDAS con el guard de "al menos una raíz", coaccionando no-``Path`` a ``None``.
* ``build_modlist_sensors`` — arma los closures de masters/límites con gate de
  honestidad y re-resolución por llamada (freshness, review Codex #252).
* ``build_overwrite_sensor`` — arma el closure del sensor de overwrite sucio.
* ``build_vfs_visibility_sensor`` — arma el closure del sensor de visibilidad de
  mods (U-01): ¿el modlist del perfil se ve donde el tool lee?

Los sensores que difieren por ritual NO se extraen: los **permisos de
escritura** se prueban sobre rutas distintas según lo que cada Ritual reescribe
(LOOT → dirs del load order; xEdit → ``Data`` + masters oficiales; Synthesis →
el output), así que cada servicio arma su propio closure.

Anti-ciclo: este módulo alcanza ``tools._process`` a través de los checkers →
``validators.preflight`` → ``loot.version``. Debe importarse **de forma
perezosa** desde ``sky_claw/local/tools/`` (dentro de métodos), igual que el
resto de los imports de preflight en los servicios; por eso los checkers se
importan perezosamente dentro de cada builder.
"""

from __future__ import annotations

import logging
import pathlib
from typing import TYPE_CHECKING

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from collections.abc import Callable

    from sky_claw.local.mo2.plugin_sources import PluginSources
    from sky_claw.local.validators.master_order import OrderIssue
    from sky_claw.local.validators.missing_masters import MasterIssue
    from sky_claw.local.validators.overwrite_health import OverwriteScan
    from sky_claw.local.validators.plugin_limits import LoadOrderLimits
    from sky_claw.local.validators.preflight import (
        LimitsCheck,
        MastersCheck,
        OrderCheck,
        OverwriteCheck,
        VisibilityCheck,
    )
    from sky_claw.local.validators.vfs_health import VfsHealthChecker
    from sky_claw.local.validators.vfs_visibility import VisibilityScan


def build_vfs_sensor(
    *,
    raw_game: pathlib.Path | None,
    raw_mo2: pathlib.Path | None,
    scan_mods_dir: bool,
    mods_dir: pathlib.Path | object | None = None,
) -> VfsHealthChecker | None:
    """Construye el ``VfsHealthChecker`` sobre rutas CRUDAS.

    Las rutas resueltas ya siguieron los symlinks/junctions que este sensor
    debe inspeccionar, así que el caller pasa las crudas. Coacciona a ``None``
    cualquier valor que no sea ``pathlib.Path`` (defiende de ``path_resolver``
    mockeados que devuelven no-``Path``). Sin ninguna raíz utilizable → ``None``.

    ``mods_dir`` (de ``get_mo2_mods_path_best_effort``) separa el MODS_DIR
    declarado de la raíz de datos: con ``mod_directory`` custom, el scan de
    primer nivel recorre ÉL. ``None`` conserva el default ``<raíz>/mods``.
    Si es ``MODS_DIR_UNAVAILABLE``, se omite el escaneo de mods.
    """
    game = raw_game if isinstance(raw_game, pathlib.Path) else None
    mo2 = raw_mo2 if isinstance(raw_mo2, pathlib.Path) else None
    from sky_claw.app.core.path_resolver import MODS_DIR_UNAVAILABLE

    mods: object
    if mods_dir is MODS_DIR_UNAVAILABLE:
        mods = MODS_DIR_UNAVAILABLE
    elif isinstance(mods_dir, pathlib.Path):
        mods = mods_dir
    else:
        mods = None
    if game is None and mo2 is None:
        return None
    from sky_claw.local.validators.vfs_health import VfsHealthChecker

    return VfsHealthChecker(game_path=game, mo2_root=mo2, scan_mods_dir=scan_mods_dir, mods_dir=mods)


def build_modlist_sensors(
    sources_resolver: Callable[[], PluginSources],
) -> tuple[MastersCheck | None, LimitsCheck | None]:
    """Closures de los sensores de masters/límites (T-30w, extraído en T-16d).

    Gate de honestidad al construir: solo cablea si HOY hay fuentes utilizables;
    si no, ``(None, None)`` → el semáforo reporta "no configurado" en vez de
    mentir verde (lección #250). Los closures re-resuelven ``sources_resolver()``
    en cada llamada (freshness, review Codex #252): si el usuario instala/activa
    plugins entre corridas, la siguiente los ve.

    El sensor de **orden** de masters se construye aparte con
    :func:`build_master_order_sensor` (mismo feed, misma condición de gate) para
    no romper la aridad de esta tupla en los tres servicios que ya la
    desempaquetan.

    Los dos closures razonan sobre ``effective_enabled_plugins`` (explícitos
    MO2 + oficiales implícitos instalados), no sobre los ``*`` de
    ``plugins.txt``: un master oficial instalado que el motor carga siempre no
    es un plugin deshabilitado (fix de #585).
    """
    from sky_claw.local.validators.missing_masters import MissingMastersChecker
    from sky_claw.local.validators.plugin_limits import PluginLimitsChecker

    initial = sources_resolver()
    if initial.activation_source_status == "unreadable":
        # Fuente de activación esperada pero ilegible → activación DESCONOCIDA.
        # Los oficiales implícitos no pueden volver el snapshot "configurado":
        # sin saber qué mods están activos no se afirma masters ni límites.
        logger.warning("plugins.txt del perfil ilegible: sensores de masters/límites no cableados (fail-closed).")
        return None, None
    if not initial.plugin_dirs or not initial.effective_enabled_plugins:
        return None, None

    def _masters() -> list[MasterIssue]:
        sources = sources_resolver()
        return MissingMastersChecker(plugin_dirs=sources.dirs_para_flags).check(sources.effective_enabled_plugins)

    def _limits() -> LoadOrderLimits:
        sources = sources_resolver()
        return PluginLimitsChecker(plugin_dirs=sources.dirs_para_flags).check(sources.effective_enabled_plugins)

    return _masters, _limits


def build_master_order_sensor(
    sources_resolver: Callable[[], PluginSources],
) -> OrderCheck | None:
    """Closure del sensor de orden de masters.

    Mismo feed y mismo gate de honestidad que :func:`build_modlist_sensors`: un
    master que carga *después* de su dependiente es CTD, pero afirmarlo sin
    fuentes utilizables sería mentir verde. Se re-resuelve por llamada, igual
    que sus hermanos, para no envejecer entre corridas.

    El checker recibe ``effective_enabled_plugins``, que preserva el orden del
    perfil e incorpora los oficiales implícitos: la comparación de posiciones
    se hace sobre ese orden efectivo, no sobre los ``*`` de ``plugins.txt``.
    """
    from sky_claw.local.validators.master_order import MasterOrderChecker

    initial = sources_resolver()
    if initial.activation_source_status == "unreadable":
        # Mismo criterio que masters/límites: activación desconocida → sin orden.
        logger.warning("plugins.txt del perfil ilegible: sensor de orden no cableado (fail-closed).")
        return None
    if not initial.plugin_dirs or not initial.effective_enabled_plugins:
        return None

    def _order() -> list[OrderIssue]:
        sources = sources_resolver()
        return MasterOrderChecker(plugin_dirs=sources.dirs_para_flags).check(sources.effective_enabled_plugins)

    return _order


def build_mo2_profile_sources_resolver(
    *,
    game: pathlib.Path,
    mo2: pathlib.Path,
    profile: str | None,
    mods_dir: pathlib.Path | object | None = None,
) -> Callable[[], PluginSources] | None:
    """Resolver de fuentes de plugins desde el **perfil MO2 activo** (T-16c·2/3).

    Lee ``profiles/<perfil>/plugins.txt`` (activación con ``*``) y
    ``profiles/<perfil>/loadorder.txt`` (orden) — NO el ``%LOCALAPPDATA%``
    global que reescribe LOOT fuera del VFS. Los dos archivos aportan
    información distinta y se pasan por separado al snapshot: ``plugins.txt``
    solo no alcanza para saber qué carga de verdad (masters oficiales
    implícitos, #585). Los rituales que procesan TODO el modlist (Synthesis,
    DynDOLOD) deben validar el modlist REAL que corre MO2, no un load order
    global/stale que ``LoadOrderFileResolver`` prioriza en su unión (review
    Codex #306). Valida el nombre del perfil contra path traversal
    (``assert_safe_component``). La existencia de cada archivo se re-comprueba
    por llamada (vigencia): un ``loadorder.txt`` que aparece después de
    construir el preflight cacheado entra al snapshot en la corrida siguiente.
    Devuelve ``None`` si el perfil no es resoluble o no hay ningún archivo de
    load order → el caller reporta "no configurado", no miente verde (lección
    #250). El feed de ``build_modlist_sensors``.

    ``mo2`` es la raíz de DATOS (de ella cuelgan ``profiles/`` y
    ``overwrite/``); ``mods_dir`` es el MODS_DIR declarado
    (``get_mo2_mods_path_best_effort``) — con ``mod_directory`` custom son
    árboles distintos y enumerar el default sería un scan ciego. ``None``
    conserva el default histórico ``<mo2>/mods`` (portable).
    """
    if not isinstance(profile, str):
        return None
    from sky_claw.app.security.path_validator import PathViolationError, assert_safe_component
    from sky_claw.local.mo2.plugin_sources import resolve_plugin_sources

    try:
        assert_safe_component(profile, field="profile")  # guard de path-traversal (patrón T-05)
    except PathViolationError:
        return None
    profile_dir = mo2 / "profiles" / profile
    plugins_file = profile_dir / "plugins.txt"
    order_file = profile_dir / "loadorder.txt"
    if not plugins_file.is_file() and not order_file.is_file():
        return None
    game_data_dir = game / "Data"
    from sky_claw.app.core.path_resolver import MODS_DIR_UNAVAILABLE

    if mods_dir is MODS_DIR_UNAVAILABLE:
        mo2_mods_dir = None
    elif isinstance(mods_dir, pathlib.Path):
        mo2_mods_dir = mods_dir
    else:
        mo2_mods_dir = mo2 / "mods"
    mo2_overwrite_dir = mo2 / "overwrite"

    def _resolve() -> PluginSources:
        # La EXISTENCIA se re-comprueba por llamada (vigencia): un
        # ``loadorder.txt`` que aparece después de construir el preflight
        # cacheado debe entrar al snapshot en la corrida siguiente.
        return resolve_plugin_sources(
            game_data_dir=game_data_dir,
            mo2_mods_dir=mo2_mods_dir,
            mo2_overwrite_dir=mo2_overwrite_dir,
            plugins_file=plugins_file if plugins_file.is_file() else None,
            order_file=order_file if order_file.is_file() else None,
        )

    return _resolve


def build_overwrite_sensor(overwrite_dir: pathlib.Path | None) -> OverwriteCheck | None:
    """Closure del sensor de overwrite sucio (T-30·3, extraído en T-16d).

    ``overwrite_dir`` es ``<mo2>/overwrite`` (fuera del árbol del perfil). Sin un
    dir ``pathlib.Path`` → ``None`` → "no configurado". El closure re-escanea en
    cada run (freshness, patrón #252): el ``PreflightService`` se cachea, así que
    la salida de una herramienta corrida entre preflight y preflight debe verse.
    """
    if not isinstance(overwrite_dir, pathlib.Path):
        return None
    from sky_claw.local.validators.overwrite_health import OverwriteHealthChecker

    resolved = overwrite_dir

    def _overwrite() -> OverwriteScan:
        return OverwriteHealthChecker(overwrite_dir=resolved).check()

    return _overwrite


def build_vfs_visibility_sensor(
    *,
    game: pathlib.Path | None,
    sources_resolver: Callable[[], PluginSources] | None,
) -> VisibilityCheck | None:
    """Closure del sensor de visibilidad de mods (U-01).

    Responde la pregunta que ningún sensor previo hacía: ¿los plugins que el
    perfil MO2 habilita son visibles en el ``Data`` que el tool va a leer? Sin
    ella, un run standalone (sin heredar la USVFS de MO2) procesa el juego base
    y reporta verde — el falso verde de U-01.

    **Precondición del llamador (PR-586F):** este sensor mide el ``Data``
    FÍSICO — sólo cablearlo cuando el backend que ejecutará la corrida consume
    ese namespace (dominio ``physical``). Los backends brokered MO2/USVFS leen
    el overlay del perfil y demuestran visibilidad con su contrato VFS
    específico; medir el Data físico ahí es un rojo falso. La decisión vive en
    cada servicio según la capability ``data_visibility_domain`` de su backend.

    ``sources_resolver`` es el mismo closure que alimenta a
    ``build_modlist_sensors``: se reusa para no volver a parsear el load order
    del perfil. Sin ``game``, sin resolver o con la fuente de activación
    ilegible → ``None`` → "no configurado", nunca un verde inventado (lección
    #250): sin estado de activación conocido no hay universo de mods que medir.

    Re-resuelve en cada run (actualización por corrida, patrón #252): el
    ``PreflightService`` se cachea, pero el perfil activo y el contenido de
    ``Data`` pueden cambiar entre Rituales.
    """
    if not isinstance(game, pathlib.Path) or sources_resolver is None:
        return None
    from sky_claw.local.validators.vfs_visibility import VfsVisibilityChecker, VisibilityScan

    data_dir = game / "Data"
    resolver = sources_resolver
    if resolver().activation_source_status == "unreadable":
        logger.warning("plugins.txt del perfil ilegible: sensor de visibilidad no cableado (fail-closed).")
        return None

    def _visibility() -> VisibilityScan:
        sources = resolver()
        if sources.activation_source_status == "unreadable":
            # La fuente pudo volverse ilegible después de construir el sensor:
            # sin activación conocida el scan se declara no configurado en vez
            # de medir visibilidad sobre los oficiales (fail-closed, #250).
            return VisibilityScan(configured=False, mod_plugins=(), visible=())
        return VfsVisibilityChecker(
            game_data_dir=data_dir,
            enabled_plugins=sources.effective_enabled_plugins,
        ).check()

    return _visibility
