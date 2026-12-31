"""La deuda de mypy es una lista explícita de módulos y códigos de error que solo se achica.

Propiedad: *ningún módulo sale entero sin type-check; lo único que un módulo puede callar son
los códigos de error que tiene nombrados en su bloque de deuda*. Todo lo demás —incluido
cualquier módulo nuevo— nace chequeado sin que nadie se acuerde de nada.

Historia: ``ignore_errors = true`` cubría comodines de paquete (``sky_claw.app.gui.*``…); en
2026-12-20 pasó a una lista explícita de módulos. Esa lista achicó la zona ciega, pero dejaba a
cada módulo listado sin NINGÚN chequeo: un nombre inexistente o una llamada con argumentos de
más en ``app_context`` o en ``network_gateway`` salía en verde. Y como nada avisaba, seis módulos
que ya estaban limpios seguían exentos. Desde 2026-12-30 cada módulo calla con
``disable_error_code`` solo los códigos que todavía tiene.

Un módulo podría volver a quedar sin type-check por cinco vías, y el ancla las enumera todas
(cerrar una sola dejaría abiertas las demás):

1. la sección global ``[tool.mypy]``: ``ignore_errors`` o ``disable_error_code``;
2. un override ``[[tool.mypy.overrides]]`` con ``ignore_errors = true``, con códigos callados
   fuera de lo congelado, o con cualquier otra opción que afloje el chequeo;
3. un patrón de ``[tool.mypy] exclude`` que tape código de producción: mypy lo compara contra
   cada archivo y contra cada carpeta que recorre (con ``/`` al final);
4. un comentario en el propio archivo: configuración ``# mypy: …`` o un ``# type: ignore``
   antes de la primera sentencia (mypy ignora el módulo entero);
5. que se apaguen los flags estrictos. ``strict = true`` en un override no es per-module: mypy
   lo aplica a todo el proyecto, y la deuda está medida con eso encendido. Los flags sueltos y
   ``disable_error_code`` sí son per-module.

Origen de los datos: mypy 2.5.0 con ``--platform win32`` y la config del repo sin los bloques de
deuda. Al crear los bloques (2026-12-30) eran 427 errores en 70 módulos, igual en py3.11 y py3.12;
los que quedan son los de ``DEUDA_DE_MYPY``. Ojo al medir: si el
mismo módulo queda con dos valores para una misma opción, mypy rechaza el ``pyproject.toml``
entero y corre con la config por defecto, así que da números falsos.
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

#: Códigos de error que cada módulo todavía tiene y por eso calla. Igualdad literal: solo debería
#: achicarse. Para pagar deuda, arreglá los errores de un código y borralo de acá y del bloque del
#: módulo en ``pyproject.toml``; si era el último, borrá la entrada y el bloque. Agregar un módulo
#: o un código es retroceder y tiene que justificarse en el PR.
DEUDA_DE_MYPY: dict[str, frozenset[str]] = {
    "sky_claw.app.agent.context_manager": frozenset({"assignment"}),
    "sky_claw.app.agent.executor": frozenset({"assignment", "no-untyped-call", "no-untyped-def"}),
    "sky_claw.app.agent.providers": frozenset({"no-untyped-def", "untyped-decorator"}),
    "sky_claw.app.agent.router": frozenset({"arg-type", "no-untyped-call", "no-untyped-def", "type-arg", "union-attr"}),
    "sky_claw.app.agent.semantic_router": frozenset(
        {"arg-type", "call-arg", "no-untyped-call", "no-untyped-def", "var-annotated"}
    ),
    "sky_claw.app.agent.tools": frozenset({"misc", "no-any-return"}),
    "sky_claw.app.agent.tools.nexus_tools": frozenset({"type-arg"}),
    "sky_claw.app.agent.tools.schemas": frozenset({"no-any-return"}),
    "sky_claw.app.agent.tools.system_tools": frozenset({"arg-type", "assignment"}),
    "sky_claw.app.comms.frontend_bridge": frozenset({"arg-type", "assignment", "attr-defined"}),
    "sky_claw.app.comms.interface": frozenset(
        {"attr-defined", "no-untyped-call", "no-untyped-def", "type-arg", "var-annotated"}
    ),
    "sky_claw.app.comms.telegram": frozenset({"union-attr"}),
    "sky_claw.app.comms.ws_daemon": frozenset(
        {"assignment", "attr-defined", "no-any-return", "no-untyped-call", "no-untyped-def", "type-arg"}
    ),
    "sky_claw.app.core.bootstrap_lock": frozenset({"type-arg"}),
    "sky_claw.app.core.database": frozenset({"type-arg"}),
    "sky_claw.app.core.event_bus": frozenset({"no-untyped-def", "type-arg"}),
    "sky_claw.app.db.async_registry": frozenset(
        {"assignment", "no-any-return", "no-untyped-call", "no-untyped-def", "type-arg"}
    ),
    "sky_claw.app.db.handoffs": frozenset({"arg-type", "call-overload", "no-any-return", "var-annotated"}),
    "sky_claw.app.db.journal": frozenset({"arg-type", "misc", "no-any-return", "no-untyped-def", "override"}),
    "sky_claw.app.db.load_order_coordination": frozenset({"override"}),
    "sky_claw.app.db.locks": frozenset({"arg-type", "no-any-return", "no-redef", "no-untyped-def"}),
    "sky_claw.app.db.registry": frozenset({"return-value"}),
    "sky_claw.app.db.snapshot_manager": frozenset({"no-any-return"}),
    "sky_claw.app.gui._bootloader": frozenset({"arg-type", "attr-defined", "no-untyped-def", "union-attr"}),
    "sky_claw.app.gui.agent_communication": frozenset({"assignment", "no-untyped-def", "type-arg"}),
    "sky_claw.app.gui.controllers.chat_controller": frozenset({"type-arg"}),
    "sky_claw.app.gui.controllers.ritual_runner": frozenset({"arg-type", "assignment", "attr-defined", "dict-item"}),
    "sky_claw.app.gui.gui_event_adapter": frozenset(
        {"assignment", "has-type", "no-untyped-call", "no-untyped-def", "type-arg"}
    ),
    "sky_claw.app.gui.gui_helpers": frozenset({"attr-defined"}),
    "sky_claw.app.gui.setup_wizard": frozenset({"assignment", "type-arg", "union-attr"}),
    "sky_claw.app.gui.sky_claw_gui": frozenset({"arg-type", "no-any-return", "union-attr"}),
    "sky_claw.app.gui.views.components.buttons": frozenset({"type-arg"}),
    "sky_claw.app.gui.views.forge_dashboard": frozenset(
        {"arg-type", "assignment", "attr-defined", "func-returns-value", "no-untyped-def", "type-arg", "union-attr"}
    ),
    "sky_claw.app.gui.views.mod_list": frozenset({"arg-type"}),
    "sky_claw.app.gui.views.pages.dashboard_page": frozenset({"type-arg"}),
    "sky_claw.app.gui.views.sections.preview_manifest_panel": frozenset({"arg-type"}),
    "sky_claw.app.modes.gui_mode": frozenset({"no-untyped-def"}),
    "sky_claw.app.modes.telegram_mode": frozenset({"arg-type"}),
    "sky_claw.app.modes.web_mode": frozenset({"no-untyped-def"}),
    "sky_claw.app.orchestrator.rollback_factory": frozenset({"no-untyped-def"}),
    "sky_claw.app.orchestrator.supervisor": frozenset({"arg-type", "assignment", "no-untyped-call", "no-untyped-def"}),
    "sky_claw.app.orchestrator.telemetry_daemon": frozenset({"type-arg"}),
    "sky_claw.app.orchestrator.tool_strategies.middleware": frozenset({"union-attr"}),
    "sky_claw.app.scraper.nexus_downloader": frozenset({"no-untyped-def"}),
    "sky_claw.app.scraper.reddit_client": frozenset({"arg-type", "return-value"}),
    "sky_claw.app.scraper.scraper_agent": frozenset({"arg-type"}),
    "sky_claw.app_context": frozenset(
        {
            "arg-type",
            "assignment",
            "attr-defined",
            "no-untyped-call",
            "no-untyped-def",
            "operator",
            "type-arg",
            "union-attr",
        }
    ),
    "sky_claw.config": frozenset({"misc", "override"}),
    "sky_claw.local.local_config": frozenset({"call-overload"}),
    "sky_claw.local.mo2.plugin_bundle.skyclaw_bridge": frozenset({"no-untyped-def"}),
    "sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.plugin": frozenset(
        {"arg-type", "misc", "no-untyped-def", "untyped-decorator"}
    ),
    "sky_claw.local.tools._dir_rollback": frozenset({"no-any-return"}),
    "sky_claw.local.tools.bodyslide_config": frozenset({"no-any-return"}),
    "sky_claw.local.tools.dyndolod_runner": frozenset({"arg-type", "assignment", "return-value", "var-annotated"}),
    "sky_claw.local.tools.dyndolod_service": frozenset(
        {"attr-defined", "func-returns-value", "no-redef", "union-attr"}
    ),
    "sky_claw.local.tools.loot_service": frozenset(
        {"assignment", "comparison-overlap", "no-any-return", "no-redef", "no-untyped-def", "operator", "return-value"}
    ),
    "sky_claw.local.tools.stage_readiness": frozenset({"arg-type"}),
    "sky_claw.local.tools.synthesis_service": frozenset({"no-untyped-def"}),
    "sky_claw.local.tools.vramr_service": frozenset({"assignment"}),
    "sky_claw.local.tools.xedit_service": frozenset({"arg-type", "assignment", "no-redef", "no-untyped-def"}),
    "sky_claw.local.validators.vfs_health": frozenset({"attr-defined"}),
}

#: Opciones de override que solo endurecen, con el único valor admitido. Cualquier otra (o el valor
#: opuesto) afloja el chequeo de un módulo sin pasar por ``DEUDA_DE_MYPY``.
_OPCIONES_QUE_ENDURECEN: dict[str, bool] = {
    "check_untyped_defs": True,
    "disallow_any_generics": True,
    "disallow_incomplete_defs": True,
    "disallow_subclassing_any": True,
    "disallow_untyped_calls": True,
    "disallow_untyped_decorators": True,
    "disallow_untyped_defs": True,
    "extra_checks": True,
    "ignore_errors": False,
    "implicit_optional": False,
    "implicit_reexport": False,
    "strict": True,
    "strict_equality": True,
    "warn_no_return": True,
    "warn_return_any": True,
    "warn_unused_ignores": True,
}

#: Lo que mypy lee como configuración embebida: una línea que EMPIEZA con ``# mypy: ``
#: (``mypy.util.get_mypy_comments``). Un ``# mypy: …`` al final de una línea de código es prosa.
_CONFIG_EMBEBIDA = re.compile(r"^# mypy: ", flags=re.MULTILINE)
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


def _bloques_de_deuda() -> list[tuple[list[str], list[str]]]:
    """(módulos, códigos callados) de cada override que calla algún código."""
    bloques = []
    for override in _overrides():
        if "disable_error_code" in override:
            codigos = override["disable_error_code"]
            bloques.append((_modulos_de(override), [codigos] if isinstance(codigos, str) else list(codigos)))
    return bloques


def _aflojan(overrides: list[dict[str, object]]) -> list[str]:
    """Opciones de override que aflojan el chequeo sin ser un bloque de deuda."""
    return [
        f"{opcion} = {valor!r} en {_modulos_de(override)}"
        for override in overrides
        for opcion, valor in override.items()
        if opcion not in ("module", "disable_error_code") and _OPCIONES_QUE_ENDURECEN.get(opcion) is not valor
    ]


def _opciones_globales_que_callan(config: dict[str, object]) -> list[str]:
    """Opciones de ``[tool.mypy]`` que callan errores en todo el proyecto.

    ``ignore_errors`` se admite ausente o ``false``, nada más: mypy convierte también los strings,
    así que ``ignore_errors = "true"`` calla todo sin ser el booleano ``True``.
    """
    callan = []
    if config.get("ignore_errors", False) is not False:
        callan.append(f"ignore_errors = {config['ignore_errors']!r}")
    if config.get("disable_error_code"):
        callan.append(f"disable_error_code = {config['disable_error_code']!r}")
    return callan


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


def _se_configura_solo(fuente: str) -> bool:
    """True si el archivo cambia su propio chequeo sin pasar por ``pyproject.toml``."""
    if _CONFIG_EMBEBIDA.search(fuente):
        return True
    # Un ``# type: ignore`` antes de la primera sentencia ignora el módulo entero.
    for token in tokenize.generate_tokens(io.StringIO(fuente).readline):
        if token.type == tokenize.COMMENT:
            if _TYPE_IGNORE.match(token.string):
                return True
        elif token.type not in (tokenize.NL, tokenize.NEWLINE, tokenize.ENCODING):
            return False
    return False


def test_la_config_global_no_calla_errores() -> None:
    """Primera vía: en ``[tool.mypy]`` estas opciones aflojan TODO el proyecto de una vez."""
    callan = _opciones_globales_que_callan(_config_mypy())
    assert not callan, f"[tool.mypy] calla errores en todo el proyecto: {callan}"


def test_ningun_override_afloja_el_chequeo_fuera_de_la_deuda() -> None:
    """Segunda vía: ``ignore_errors = true`` deja a un módulo sin ningún chequeo."""
    aflojan = _aflojan(_overrides())
    assert not aflojan, f"overrides que aflojan mypy sin declararlo como deuda: {aflojan}"


def test_la_deuda_es_exactamente_la_congelada() -> None:
    actual = {modulo: frozenset(codigos) for modulos, codigos in _bloques_de_deuda() for modulo in modulos}
    pares = {(modulo, codigo) for modulo, codigos in actual.items() for codigo in codigos}
    congelados = {(modulo, codigo) for modulo, codigos in DEUDA_DE_MYPY.items() for codigo in codigos}
    sobran = sorted(pares - congelados)
    faltan = sorted(congelados - pares)
    assert not sobran, f"deuda nueva de mypy (es retroceder, justificalo en el PR): {sobran}"
    assert not faltan, f"deuda pagada: borrala también de DEUDA_DE_MYPY: {faltan}"
    assert actual == DEUDA_DE_MYPY, "hay módulos con el bloque de deuda vacío: borralos"


def test_cada_bloque_de_deuda_nombra_un_solo_modulo_sin_comodines() -> None:
    """Un comodín callaría de antemano a los módulos que todavía no existen.

    Y un módulo en dos bloques con códigos distintos hace que mypy rechace el ``pyproject.toml``
    entero: el gate correría con la config por defecto.
    """
    modulos = [modulo for bloque, _ in _bloques_de_deuda() for modulo in bloque]
    assert all(len(bloque) == 1 for bloque, _ in _bloques_de_deuda()), "un bloque de deuda por módulo"
    comodines = [modulo for modulo in modulos if "*" in modulo]
    assert not comodines, f"la deuda no puede usar comodines: {comodines}"
    repetidos = sorted({modulo for modulo in modulos if modulos.count(modulo) > 1})
    assert not repetidos, f"módulos con más de un bloque de deuda: {repetidos}"


def test_cada_modulo_con_deuda_existe() -> None:
    """Una entrada que no corresponde a ningún archivo es basura que hace parecer más larga la deuda."""
    inexistentes = sorted(modulo for modulo in DEUDA_DE_MYPY if _archivo_del_modulo(modulo) is None)
    assert not inexistentes, f"módulos con deuda sin archivo: {inexistentes}"


def test_los_flags_estrictos_siguen_encendidos() -> None:
    """Quinta vía: sin ``strict`` el gate sigue verde y deja de exigir anotaciones en todo el proyecto."""
    assert any(seccion.get("strict") is True for seccion in (_config_mypy(), *_overrides())), (
        "ninguna sección de mypy enciende strict: la deuda congelada está medida con los flags estrictos"
    )


def test_exclude_no_tapa_codigo_de_produccion() -> None:
    """Tercera vía: un ``exclude`` que matchee código que CI le pasa a mypy."""
    patrones = _config_mypy().get("exclude", [])
    patrones = [patrones] if isinstance(patrones, str) else list(patrones)
    rutas = _rutas_que_mypy_compara()
    assert "sky_claw/" in rutas and "scripts/" in rutas, "no encontré código bajo sky_claw/ ni scripts/"
    tapados = _tapados_por_exclude(patrones, rutas)
    assert not tapados, f"[tool.mypy] exclude saca de mypy código de producción: {tapados}"


def test_ningun_archivo_se_configura_con_un_comentario() -> None:
    """Cuarta vía: configuración ``# mypy: …`` embebida o ``# type: ignore`` al tope del archivo."""
    autoconfigurados = [
        _ruta_relativa(ruta) for ruta in _archivos_chequeados() if _se_configura_solo(ruta.read_text(encoding="utf-8"))
    ]
    assert not autoconfigurados, f"archivos que cambian su chequeo de mypy con un comentario: {autoconfigurados}"


def test_el_detector_de_la_config_global_ve_cada_forma_de_callar() -> None:
    """El detector de la primera vía no puede ser un no-op: se prueba contra casos sintéticos."""
    assert _opciones_globales_que_callan({"ignore_errors": True})
    assert _opciones_globales_que_callan({"ignore_errors": "true"})
    assert _opciones_globales_que_callan({"disable_error_code": ["arg-type"]})
    assert _opciones_globales_que_callan({"disable_error_code": "arg-type"})
    assert not _opciones_globales_que_callan({})
    assert not _opciones_globales_que_callan({"ignore_errors": False, "disable_error_code": []})


def test_el_detector_de_overrides_ve_cada_forma_de_aflojar() -> None:
    """El detector de la segunda vía no puede ser un no-op: se prueba contra casos sintéticos."""
    assert _aflojan([{"module": ["a"], "ignore_errors": True}])
    assert _aflojan([{"module": ["a"], "ignore_errors": "true"}])
    assert _aflojan([{"module": "a", "disallow_untyped_defs": False}])
    assert _aflojan([{"module": ["a"], "follow_imports": "skip"}])
    assert _aflojan([{"module": ["a"], "allow_untyped_globals": True}])
    assert not _aflojan([{"module": ["a"], "strict": True, "ignore_errors": False}])
    assert not _aflojan([{"module": ["a"], "disable_error_code": ["arg-type"]}])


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


def test_el_detector_de_comentarios_reconoce_cada_forma() -> None:
    """El detector de la cuarta vía no puede ser un no-op: se prueba contra casos sintéticos."""
    assert _se_configura_solo("# mypy: ignore-errors\nimport os\n")
    assert _se_configura_solo('# mypy: disable-error-code="arg-type"\nimport os\n')
    assert _se_configura_solo("#!/usr/bin/env python\n# type: ignore\nimport os\n")
    assert _se_configura_solo('"""doc"""\nx = 1\n# mypy: ignore-errors\n')
    # Un ``# type: ignore`` después de la primera sentencia afecta solo a su línea.
    assert not _se_configura_solo('"""doc"""\nimport os  # type: ignore[import]\n')
    assert not _se_configura_solo("import os\n# type: ignore\n")
    # Prosa al final de una línea de código: mypy no la lee como configuración.
    assert not _se_configura_solo("if x:  # mypy: fuera de Windows no se analiza\n    pass\n")
