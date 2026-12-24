"""La exención de mypy es una lista explícita de módulos que solo se achica.

Propiedad: *un módulo solo sale sin type-check si se lo nombra en la lista de exentos*.
Todo lo demás —incluido cualquier módulo nuevo— nace chequeado sin que nadie se acuerde de
nada.

Antes, ``ignore_errors = true`` cubría comodines de paquete (``sky_claw.app.gui.*``,
``sky_claw.local.tools.*``, ``sky_claw.app.agent.*``…): un módulo nuevo bajo esos paquetes
salía a producción sin type-check salvo que su autor lo agregara a mano a un override
estricto. Es "arreglar un hermano y no al otro" llevado a la configuración: cada PR que lo
recordó dejó en ``pyproject.toml`` un comentario «nace estricto: el opt-in es obligatorio»,
y el que lo olvidaba no rompía ningún gate.

La exención tiene cuatro vías, y el ancla las enumera todas (cerrar una sola dejaría abiertas
las demás):

1. ``ignore_errors = true`` en la sección global ``[tool.mypy]``;
2. un override ``[[tool.mypy.overrides]]`` con ``ignore_errors = true``;
3. un patrón de ``[tool.mypy] exclude`` que tape código de producción: mypy lo compara contra
   cada archivo y contra cada carpeta que recorre (con ``/`` al final);
4. un comentario en el propio archivo: ``# mypy: ignore-errors`` o un ``# type: ignore``
   antes de la primera sentencia (mypy ignora el módulo entero).

Salir de la lista es quedar bajo los flags ESTRICTOS, no bajo los de por defecto:
``strict = true`` en un override no es per-module y mypy lo aplica a todo el proyecto.

Origen de la lista (2026-12-20), medido con ``--platform win32`` y la config del repo sin el
bloque de exención. Ojo al medir: si el mismo módulo queda con dos valores de
``ignore_errors``, mypy rechaza el ``pyproject.toml`` entero y corre con la config por
defecto, así que da números falsos. Con mypy 2.5.0 (la versión fijada; ancla:
``tests/test_gates_version_fijada.py``) quedan 425 errores en 77 módulos, igual en py3.11 y
py3.12. La lista nació con 78 porque CI y ``uv.lock`` usaban versiones distintas y
``sky_claw.app.security.sanitize`` solo fallaba con 1.20.2; salió al fijar 2.5.0. Los otros
142 módulos que tapaban los comodines ya pasaban.
"""

from __future__ import annotations

import io
import pathlib
import re
import tokenize
import tomllib

_RAIZ = pathlib.Path(__file__).resolve().parent.parent
_PYPROJECT = _RAIZ / "pyproject.toml"

#: Raíces que el job de CI le pasa a mypy (``python -m mypy sky_claw/ scripts/``).
_RAICES_CHEQUEADAS = ("sky_claw", "scripts")

#: Módulos que todavía tienen errores de mypy y por eso siguen exentos. Igualdad literal: la
#: lista solo debería achicarse. Para sacar un módulo, arreglá sus errores y borralo de acá y
#: de ``pyproject.toml``. Agregar uno es retroceder y tiene que justificarse en el PR.
MODULOS_EXENTOS: frozenset[str] = frozenset(
    {
        "sky_claw.app.agent.context_manager",
        "sky_claw.app.agent.executor",
        "sky_claw.app.agent.providers",
        "sky_claw.app.agent.purple_security_agent",
        "sky_claw.app.agent.router",
        "sky_claw.app.agent.semantic_router",
        "sky_claw.app.agent.tools",
        "sky_claw.app.agent.tools.descriptor",
        "sky_claw.app.agent.tools.nexus_tools",
        "sky_claw.app.agent.tools.schemas",
        "sky_claw.app.agent.tools.system_tools",
        "sky_claw.app.comms.frontend_bridge",
        "sky_claw.app.comms.interface",
        "sky_claw.app.comms.telegram",
        "sky_claw.app.comms.ws_daemon",
        "sky_claw.app.core.bootstrap_lock",
        "sky_claw.app.core.database",
        "sky_claw.app.core.event_bus",
        "sky_claw.app.core.validators.ssrf",
        "sky_claw.app.db.async_registry",
        "sky_claw.app.db.handoffs",
        "sky_claw.app.db.journal",
        "sky_claw.app.db.load_order_coordination",
        "sky_claw.app.db.locks",
        "sky_claw.app.db.registry",
        "sky_claw.app.db.snapshot_manager",
        "sky_claw.app.gui._bootloader",
        "sky_claw.app.gui.agent_communication",
        "sky_claw.app.gui.controllers.chat_controller",
        "sky_claw.app.gui.controllers.ritual_runner",
        "sky_claw.app.gui.gui_event_adapter",
        "sky_claw.app.gui.gui_helpers",
        "sky_claw.app.gui.setup_wizard",
        "sky_claw.app.gui.sky_claw_gui",
        "sky_claw.app.gui.views.components.buttons",
        "sky_claw.app.gui.views.forge_dashboard",
        "sky_claw.app.gui.views.mod_list",
        "sky_claw.app.gui.views.pages.dashboard_page",
        "sky_claw.app.gui.views.sections.preview_manifest_panel",
        "sky_claw.app.modes.gui_mode",
        "sky_claw.app.modes.telegram_mode",
        "sky_claw.app.modes.web_mode",
        "sky_claw.app.orchestrator.preview.chain_preview_service",
        "sky_claw.app.orchestrator.rollback_factory",
        "sky_claw.app.orchestrator.supervisor",
        "sky_claw.app.orchestrator.telemetry_daemon",
        "sky_claw.app.orchestrator.tool_strategies.middleware",
        "sky_claw.app.scraper.nexus_downloader",
        "sky_claw.app.scraper.reddit_client",
        "sky_claw.app.scraper.scraper_agent",
        "sky_claw.app.security.auth_token_manager",
        "sky_claw.app.security.credential_vault",
        "sky_claw.app.security.file_permissions",
        "sky_claw.app.security.governance",
        "sky_claw.app.security.metacognitive_logic",
        "sky_claw.app.security.network_gateway",
        "sky_claw.app.security.path_validator",
        "sky_claw.app.security.purple_scanner",
        "sky_claw.app_context",
        "sky_claw.config",
        "sky_claw.local.auto_detect",
        "sky_claw.local.discovery.scanner",
        "sky_claw.local.local_config",
        "sky_claw.local.mo2.plugin_bundle.skyclaw_bridge",
        "sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.plugin",
        "sky_claw.local.tools._dir_rollback",
        "sky_claw.local.tools._process",
        "sky_claw.local.tools.bodyslide_config",
        "sky_claw.local.tools.dyndolod_runner",
        "sky_claw.local.tools.dyndolod_service",
        "sky_claw.local.tools.loot_service",
        "sky_claw.local.tools.stage_readiness",
        "sky_claw.local.tools.synthesis_service",
        "sky_claw.local.tools.vramr_service",
        "sky_claw.local.tools.xedit_service",
        "sky_claw.local.tools_installer",
        "sky_claw.local.validators.vfs_health",
    }
)

_COMENTARIO_IGNORA_MODULO = re.compile(r"#\s*mypy:.*\bignore[-_]errors\b")
_TYPE_IGNORE = re.compile(r"#\s*type:\s*ignore\b")


def _config_mypy() -> dict[str, object]:
    with _PYPROJECT.open("rb") as archivo:
        return tomllib.load(archivo)["tool"]["mypy"]


def _overrides() -> list[dict[str, object]]:
    overrides = _config_mypy().get("overrides", [])
    assert isinstance(overrides, list)
    return overrides


def _modulos_de(override: dict[str, object]) -> list[str]:
    modulos = override.get("module", [])
    return [modulos] if isinstance(modulos, str) else list(modulos)


def _bloques_exentos() -> list[list[str]]:
    return [_modulos_de(override) for override in _overrides() if override.get("ignore_errors") is True]


def _archivos_chequeados() -> list[pathlib.Path]:
    return sorted(ruta for raiz in _RAICES_CHEQUEADAS for ruta in (_RAIZ / raiz).rglob("*.py"))


def _ruta_relativa(ruta: pathlib.Path) -> str:
    return ruta.relative_to(_RAIZ).as_posix()


def _rutas_que_mypy_compara() -> list[str]:
    """Rutas que mypy compara contra ``exclude`` al recorrer ``sky_claw/`` y ``scripts/``.

    Cada archivo ``.py`` y cada carpeta que lo contiene, con ``/`` al final como hace
    ``modulefinder.matches_exclude`` (mypy 1.20.2 y 2.5.0).
    """
    rutas: set[str] = set()
    for archivo in _archivos_chequeados():
        relativa = archivo.relative_to(_RAIZ)
        rutas.add(relativa.as_posix())
        rutas.update(f"{carpeta.as_posix()}/" for carpeta in relativa.parents if carpeta != pathlib.Path("."))
    return sorted(rutas)


def _tapados_por_exclude(patrones: list[str], rutas: list[str]) -> list[str]:
    return sorted({ruta for patron in patrones for ruta in rutas if re.search(patron, ruta)})


def _archivo_del_modulo(modulo: str) -> pathlib.Path | None:
    base = _RAIZ.joinpath(*modulo.split("."))
    for candidato in (base.with_suffix(".py"), base / "__init__.py"):
        if candidato.is_file():
            return candidato
    return None


def _ignora_el_modulo_entero(fuente: str) -> bool:
    """True si el archivo se exime solo, sin pasar por ``pyproject.toml``."""
    if any(_COMENTARIO_IGNORA_MODULO.search(linea) for linea in fuente.splitlines()):
        return True
    # Un ``# type: ignore`` antes de la primera sentencia ignora el módulo entero.
    for token in tokenize.generate_tokens(io.StringIO(fuente).readline):
        if token.type == tokenize.COMMENT:
            if _TYPE_IGNORE.match(token.string):
                return True
        elif token.type not in (tokenize.NL, tokenize.NEWLINE, tokenize.ENCODING):
            return False
    return False


def test_la_exencion_esta_en_un_solo_bloque_y_sin_comodines() -> None:
    """Un comodín exime de antemano a los módulos que todavía no existen."""
    bloques = _bloques_exentos()
    assert len(bloques) == 1, f"la exención tiene que vivir en un solo override, hay {len(bloques)}"
    comodines = [modulo for modulo in bloques[0] if "*" in modulo]
    assert not comodines, f"ignore_errors = true no puede usar comodines: {comodines}"


def test_la_exencion_es_exactamente_la_congelada() -> None:
    exentos = [modulo for bloque in _bloques_exentos() for modulo in bloque]
    assert len(exentos) == len(set(exentos)), "hay módulos repetidos en la exención"
    sobran = sorted(set(exentos) - MODULOS_EXENTOS)
    faltan = sorted(MODULOS_EXENTOS - set(exentos))
    assert not sobran, f"módulos nuevos en la exención (es retroceder, justificalo en el PR): {sobran}"
    assert not faltan, f"módulos que salieron de la exención: borralos también de MODULOS_EXENTOS: {faltan}"


def test_cada_modulo_exento_existe() -> None:
    """Una entrada que no corresponde a ningún archivo es basura que hace parecer más larga la deuda."""
    inexistentes = sorted(modulo for modulo in MODULOS_EXENTOS if _archivo_del_modulo(modulo) is None)
    assert not inexistentes, f"módulos exentos sin archivo: {inexistentes}"


def test_ningun_modulo_exento_figura_ademas_en_un_override_que_lo_chequea() -> None:
    """Estar en las dos listas es contradictorio: quien lo pasa a estricto tiene que sacarlo de acá."""
    chequeados = {
        modulo
        for override in _overrides()
        if override.get("ignore_errors") is False
        for modulo in _modulos_de(override)
    }
    contradictorios = sorted(MODULOS_EXENTOS & chequeados)
    assert not contradictorios, f"exentos y chequeados a la vez: {contradictorios}"


def test_exclude_no_tapa_codigo_de_produccion() -> None:
    """Tercera vía de exención: un ``exclude`` que matchee código que CI le pasa a mypy."""
    patrones = _config_mypy().get("exclude", [])
    patrones = [patrones] if isinstance(patrones, str) else list(patrones)
    rutas = _rutas_que_mypy_compara()
    assert "sky_claw/" in rutas and "scripts/" in rutas, "no encontré código bajo sky_claw/ ni scripts/"
    tapados = _tapados_por_exclude(patrones, rutas)
    assert not tapados, f"[tool.mypy] exclude saca de mypy código de producción: {tapados}"


def test_ningun_archivo_se_exime_con_un_comentario() -> None:
    """Cuarta vía de exención: ``# mypy: ignore-errors`` o ``# type: ignore`` al tope del archivo."""
    autoeximidos = [
        _ruta_relativa(ruta)
        for ruta in _archivos_chequeados()
        if _ignora_el_modulo_entero(ruta.read_text(encoding="utf-8"))
    ]
    assert not autoeximidos, f"archivos que se eximen de mypy con un comentario: {autoeximidos}"


def test_la_config_global_no_ignora_errores() -> None:
    """Primera vía: ``ignore_errors = true`` en ``[tool.mypy]`` exime TODO el proyecto de una vez."""
    assert _config_mypy().get("ignore_errors") is not True, "[tool.mypy] ignore_errors = true exime a todo el proyecto"


def test_el_detector_de_exclude_ve_carpetas() -> None:
    """mypy compara también cada carpeta que recorre, con ``/`` al final (``modulefinder.matches_exclude``).

    Un patrón como ``^sky_claw/app/gui/$`` no matchea ningún archivo ``.py`` pero saca de mypy la
    carpeta entera: si el detector solo mirara archivos, el ancla pasaría con la GUI exenta.
    """
    rutas = _rutas_que_mypy_compara()
    assert _tapados_por_exclude(["^sky_claw/app/gui/$"], rutas) == ["sky_claw/app/gui/"]
    assert _tapados_por_exclude(["^scripts/$"], rutas) == ["scripts/"]
    # Los patrones vigentes del repo excluyen solo cosas fuera de producción.
    assert _tapados_por_exclude(["^tests/", "^scratch/", r"^\.venv/"], rutas) == []


def test_el_detector_de_comentarios_reconoce_las_dos_formas() -> None:
    """El detector de la cuarta vía no puede ser un no-op: se prueba contra casos sintéticos."""
    assert _ignora_el_modulo_entero("# mypy: ignore-errors\nimport os\n")
    assert _ignora_el_modulo_entero("#!/usr/bin/env python\n# type: ignore\nimport os\n")
    assert _ignora_el_modulo_entero('"""doc"""\nx = 1\n# mypy: ignore-errors\n')
    # Un ``# type: ignore`` después de la primera sentencia afecta solo a su línea.
    assert not _ignora_el_modulo_entero('"""doc"""\nimport os  # type: ignore[import]\n')
    assert not _ignora_el_modulo_entero("import os\n# type: ignore\n")
    assert not _ignora_el_modulo_entero("# mypy: disallow-untyped-defs\nimport os\n")
