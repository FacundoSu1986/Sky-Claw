"""Ancla enumerante del cableado de Wrye Bash headless: quién construye el servicio y quién construye el backend.

Propiedad del mecanismo (AGENTS.md, «dos superficies, un recurso»): el backend headless (`PreparedWryeBackend`: broker USVFS,
lock, snapshot y journal) se construye en UN solo lugar, `app_context._start_full_inner`, y TODAS las superficies (GUI,
SupervisorAgent, tool del agente LLM, modo CLI) reciben el MISMO `WryeBashPipelineService`. Los otros dos sitios que construyen
el servicio son *fallback* de contextos sin inyección: no tienen broker, no pasan `stage6_options` ni `headless_backend` (así que
quedan en el modo asistido por defecto o, si se pidiera headless, devuelven `Stage6HandlerNoDisponible`) y solo se ejecutan
bajo `if <servicio> is None`.

Un sitio nuevo que construya el servicio o el backend rompe este test hasta que alguien lo revise y lo agregue a conciencia.
"""

from __future__ import annotations

import ast
import pathlib

RAIZ = pathlib.Path(__file__).resolve().parent.parent
NOMBRES = {"WryeBashPipelineService", "PreparedWryeBackend"}

#: (archivo, función contenedora, constructor) -> kwargs que pasa. Igualdad literal: ni un sitio más, ni un kwarg de más.
#: ``journal`` en los tres sitios del servicio es el lector del guard Stage 5→6 (#1169): sólo consulta, nunca abre TX.
ESPERADO: dict[tuple[str, str, str], frozenset[str]] = {
    ("sky_claw/app_context.py", "_start_full_inner", "WryeBashPipelineService"): frozenset(
        {"headless_backend", "journal", "path_resolver", "plugin_limit_guard", "stage6_options", "testigo_store"}
    ),
    ("sky_claw/app_context.py", "_start_full_inner", "PreparedWryeBackend"): frozenset(
        {
            "audit_case",
            "broker",
            "data_root",
            "game_path",
            "install_root",
            "journal",
            "lectura",
            "lock_manager",
            "mods_dir",
            "selected_profile",
            "snapshot_manager",
        }
    ),
    (
        "sky_claw/app/orchestrator/orchestration_composition.py",
        "build_orchestration_composition",
        "WryeBashPipelineService",
    ): frozenset({"journal", "path_resolver", "plugin_limit_guard", "testigo_store"}),
    ("sky_claw/app/agent/tools/system_tools.py", "generate_bashed_patch", "WryeBashPipelineService"): frozenset(
        {"journal", "path_resolver", "plugin_limit_guard", "testigo_store"}
    ),
}
FALLBACKS = {
    ("sky_claw/app/orchestrator/orchestration_composition.py", "build_orchestration_composition"): "wrye_bash_service",
    ("sky_claw/app/agent/tools/system_tools.py", "generate_bashed_patch"): "service",
}


def _construcciones(base: pathlib.Path) -> dict[tuple[str, str, str], tuple[frozenset[str], str | None]]:
    """(archivo, función, constructor) -> (kwargs, nombre de la variable en `if X is None` que la guarda, si hay)."""
    encontradas: dict[tuple[str, str, str], tuple[frozenset[str], str | None]] = {}
    for ruta in sorted((base / "sky_claw").rglob("*.py")):
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        padres = {hijo: nodo for nodo in ast.walk(arbol) for hijo in ast.iter_child_nodes(nodo)}
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.Call):
                continue
            func = nodo.func
            nombre = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
            if nombre not in NOMBRES:
                continue
            funcion, guarda, actual = "<modulo>", None, nodo
            while actual in padres:
                actual = padres[actual]
                if isinstance(actual, ast.If) and guarda is None:
                    prueba = actual.test
                    if (
                        isinstance(prueba, ast.Compare)
                        and isinstance(prueba.left, ast.Name)
                        and len(prueba.ops) == 1
                        and isinstance(prueba.ops[0], ast.Is)
                        and isinstance(prueba.comparators[0], ast.Constant)
                        and prueba.comparators[0].value is None
                    ):
                        guarda = prueba.left.id
                if isinstance(actual, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    funcion = actual.name
                    break
            clave = (ruta.relative_to(base).as_posix(), funcion, nombre)
            assert clave not in encontradas or clave[0] == "sky_claw/app_context.py", f"construcción repetida: {clave}"
            encontradas[clave] = (frozenset(k.arg for k in nodo.keywords if k.arg), guarda)
    return encontradas


def test_ancla_los_sitios_que_construyen_el_servicio_y_el_backend_estan_congelados():
    reales = {clave: kwargs for clave, (kwargs, _guarda) in _construcciones(RAIZ).items()}
    assert reales == ESPERADO


def test_ancla_solo_app_context_construye_el_backend_headless_y_solo_el_inyecta():
    reales = _construcciones(RAIZ)
    backend = {clave[0] for clave in reales if clave[2] == "PreparedWryeBackend"}
    assert backend == {"sky_claw/app_context.py"}
    con_backend = {clave[0] for clave, (kwargs, _g) in reales.items() if "headless_backend" in kwargs}
    assert con_backend == {"sky_claw/app_context.py"}


def test_ancla_los_servicios_de_respaldo_solo_se_construyen_si_no_hay_uno_inyectado():
    reales = _construcciones(RAIZ)
    for (archivo, funcion), variable in FALLBACKS.items():
        _kwargs, guarda = reales[(archivo, funcion, "WryeBashPipelineService")]
        assert guarda == variable, f"{archivo}:{funcion} debe construir bajo `if {variable} is None`"


def test_ancla_lectura_solo_recibe_la_sesion_valida_del_arranque():
    """El único backend recibe la sesión del validador, incluso cuando éste elige el modo habitual (None)."""
    arbol = ast.parse((RAIZ / "sky_claw/app_context.py").read_text(encoding="utf-8"))
    [arranque] = [n for n in ast.walk(arbol) if isinstance(n, ast.AsyncFunctionDef) and n.name == "_start_full_inner"]
    [constructor] = [
        n
        for n in ast.walk(arranque)
        if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "PreparedWryeBackend"
    ]
    assert not constructor.args and all(k.arg is not None for k in constructor.keywords)
    [lectura] = [k.value for k in constructor.keywords if k.arg == "lectura"]
    assert isinstance(lectura, ast.Name) and lectura.id == "lectura_wb315"
    [asignacion] = [
        n for n in ast.walk(arranque) if isinstance(n, ast.Name) and n.id == lectura.id and isinstance(n.ctx, ast.Store)
    ]
    [origen] = [n for n in ast.walk(arranque) if isinstance(n, ast.Assign) and n.targets == [asignacion]]
    assert origen.lineno < constructor.lineno
    assert ast.unparse(origen.value) == "validate_stage6_config(local_cfg, config_path, self._args)"


def test_ancla_el_backend_headless_no_se_construye_sin_broker(tmp_path):
    """`app_context` solo lo construye con broker y juego configurados: sin eso, el servicio queda sin backend (fail-closed)."""
    arbol = ast.parse((RAIZ / "sky_claw/app_context.py").read_text(encoding="utf-8"))
    guardas = []
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.If) and any(
            isinstance(n, ast.Call) and getattr(n.func, "id", None) == "PreparedWryeBackend" for n in ast.walk(nodo)
        ):
            guardas.append(ast.unparse(nodo.test))
    assert guardas == ["broker is not None and configured_game is not None"]


def test_autoprueba_el_ancla_se_rompe_si_aparece_un_cuarto_sitio(tmp_path):
    """Demuestra que el detector ve una construcción nueva: copia mínima del árbol con un sitio extra."""
    (tmp_path / "sky_claw").mkdir()
    (tmp_path / "sky_claw/otra_superficie.py").write_text(
        "from x import WryeBashPipelineService\n\n\ndef arrancar():\n    return WryeBashPipelineService(path_resolver=None)\n",
        encoding="utf-8",
    )
    reales = {clave: kwargs for clave, (kwargs, _g) in _construcciones(tmp_path).items()}
    assert ("sky_claw/otra_superficie.py", "arrancar", "WryeBashPipelineService") in reales
    assert reales != ESPERADO
