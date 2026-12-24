"""NP-A0i: el botón «Diagnosticar parallax» de la lista de mods (cierra #817).

La tool ``diagnosticar_parallax_perfil`` ya estaba registrada en el dispatcher de la GUI y en el registro del agente (#815), pero ningún
control la llamaba. Este módulo prueba el controlador (sin NiceGUI, como el resto de las suites del controlador de rituales): despacha
por el ÚNICO camino de la GUI al dispatcher (``ritual_runner``), publica el resultado en el slot de la pestaña que lo pidió (sin pisar el
de otra), nunca propaga una excepción al loop y formatea lo que muestra la vista. Lo visual (que el botón y el panel se dibujen) NO se
prueba acá: lo cubre el smoke de la vista.
"""

from __future__ import annotations

import ast
import asyncio
import pathlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.core.path_resolver import RaicesDeInstanciaMO2
from sky_claw.app.gui.controllers import ritual_runner
from sky_claw.app.gui.controllers.ritual_runner import (
    NOMBRE_TOOL_DIAGNOSTICO_PARALLAX,
    STORE_KEY_DIAGNOSTICO_PARALLAX,
    STORE_KEY_RITUAL_FEEDBACK,
    diagnostico_parallax_de,
    limpiar_diagnostico_parallax,
    lineas_del_diagnostico_parallax,
    run_diagnostico_parallax,
)
from sky_claw.app.gui.state.reactive_store import ReactiveStore
from sky_claw.app.orchestrator.tool_dispatcher import build_orchestration_dispatcher
from sky_claw.app.orchestrator.tool_strategies.diagnosticar_perfil_parallax import DiagnosticarPerfilParallaxStrategy
from sky_claw.local.native_parallax.diagnostico_perfil import TIPO_TAPA_PARALLAX_AJENO
from sky_claw.local.native_parallax.output import NOMBRE_DEL_MOD_DE_SALIDA
from tests._orchestration_dispatcher_dependencies import crear_dependencias_dispatcher

_RAIZ_DEL_REPO = pathlib.Path(__file__).resolve().parent.parent

_OK_SIN_HALLAZGOS: dict[str, Any] = {
    "success": True,
    "message": "",
    "perfil": "Default",
    "mod": "Texturas",
    "n_habilitados": 12,
    "n_texturas": 4,
    "n_hallazgos": 0,
    "hallazgos": [],
    "truncado": False,
    "impide_medir": False,
    "alcance": "Vista estructural del modlist.txt.",
}


def _supervisor(resultado: Any = None) -> MagicMock:
    sup = MagicMock()
    sup.dispatch_tool = AsyncMock(return_value=_OK_SIN_HALLAZGOS if resultado is None else resultado)
    return sup


@pytest.fixture
def store() -> ReactiveStore:
    return ReactiveStore()


async def test_despacha_la_tool_con_el_mod_y_publica_el_resultado_en_el_slot_de_la_pestana(
    store: ReactiveStore,
) -> None:
    sup = _supervisor()

    await run_diagnostico_parallax("Texturas", supervisor=sup, store=store, tab_id="t1")

    sup.dispatch_tool.assert_awaited_once_with(NOMBRE_TOOL_DIAGNOSTICO_PARALLAX, {"mod": "Texturas"})
    assert diagnostico_parallax_de(store, "t1") == {"mod": "Texturas", "resultado": _OK_SIN_HALLAZGOS}


async def test_el_resultado_de_una_pestana_no_pisa_ni_limpia_el_de_otra(store: ReactiveStore) -> None:
    await run_diagnostico_parallax(
        "A", supervisor=_supervisor({**_OK_SIN_HALLAZGOS, "mod": "A"}), store=store, tab_id="t1"
    )
    await run_diagnostico_parallax(
        "B", supervisor=_supervisor({**_OK_SIN_HALLAZGOS, "mod": "B"}), store=store, tab_id="t2"
    )

    assert diagnostico_parallax_de(store, "t1") is not None and diagnostico_parallax_de(store, "t1")["mod"] == "A"  # type: ignore[index]
    assert diagnostico_parallax_de(store, "t2")["mod"] == "B"  # type: ignore[index]

    limpiar_diagnostico_parallax(store, "t1")

    assert diagnostico_parallax_de(store, "t1") is None
    assert diagnostico_parallax_de(store, "t2") is not None


async def test_una_pestana_sin_identidad_no_ve_el_resultado_de_otra(store: ReactiveStore) -> None:
    await run_diagnostico_parallax("A", supervisor=_supervisor(), store=store, tab_id="t1")

    assert diagnostico_parallax_de(store, None) is None
    assert diagnostico_parallax_de(store, "otra") is None


async def test_sin_supervisor_avisa_y_no_publica(store: ReactiveStore) -> None:
    await run_diagnostico_parallax("A", supervisor=None, store=store, tab_id="t1")

    assert diagnostico_parallax_de(store, "t1") is None
    assert "daemon" in store.get(STORE_KEY_RITUAL_FEEDBACK)["text"]


@pytest.mark.parametrize("mod", ["", "   ", None, 3])
async def test_un_nombre_de_mod_invalido_no_despacha(store: ReactiveStore, mod: Any) -> None:
    sup = _supervisor()

    await run_diagnostico_parallax(mod, supervisor=sup, store=store, tab_id="t1")

    sup.dispatch_tool.assert_not_awaited()
    assert diagnostico_parallax_de(store, "t1") is None


async def test_si_el_despacho_falla_no_propaga_y_avisa(store: ReactiveStore) -> None:
    sup = MagicMock()
    sup.dispatch_tool = AsyncMock(side_effect=RuntimeError("boom"))

    await run_diagnostico_parallax("A", supervisor=sup, store=store, tab_id="t1")  # no debe levantar

    assert diagnostico_parallax_de(store, "t1") is None
    feedback = store.get(STORE_KEY_RITUAL_FEEDBACK)
    assert feedback["type"] == "negative" and "RuntimeError" in feedback["text"]


async def test_un_resultado_que_no_es_un_dict_no_se_publica_y_avisa(store: ReactiveStore) -> None:
    await run_diagnostico_parallax("A", supervisor=_supervisor(["no", "es", "un", "dict"]), store=store, tab_id="t1")

    assert diagnostico_parallax_de(store, "t1") is None
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "negative"


async def test_un_click_del_operador_rearma_el_cortacircuitos_del_agente(store: ReactiveStore) -> None:
    """Igual que un ritual: repetir el mismo click a mano no se confunde con un bucle del agente."""
    sup = _supervisor()

    await run_diagnostico_parallax("A", supervisor=sup, store=store, tab_id="t1")

    sup.reset_loop_guardrail.assert_called_once_with()


def test_las_lineas_de_un_resultado_limpio_resumen_y_dicen_el_alcance() -> None:
    lineas = lineas_del_diagnostico_parallax(_OK_SIN_HALLAZGOS)

    assert any("Texturas" in linea and "4" in linea for linea in lineas)
    limpio = next(linea for linea in lineas if "sin hallazgos" in linea.lower())
    assert "parallax" in limpio  # «limpio» incluye que la salida no le tapa el parallax a otro mod
    assert lineas[-1] == "Vista estructural del modlist.txt."


def test_las_lineas_de_un_resultado_con_hallazgos_los_listan_y_avisan_si_impiden_medir_o_se_recortaron() -> None:
    resultado = {
        **_OK_SIN_HALLAZGOS,
        "n_hallazgos": 120,
        "truncado": True,
        "impide_medir": True,
        "hallazgos": [{"tipo": "SALIDA TAPADA", "ruta": "textures/a_p.dds", "detalle": "la gana 'Control'"}],
    }

    lineas = lineas_del_diagnostico_parallax(resultado)

    assert any("SALIDA TAPADA" in linea and "textures/a_p.dds" in linea and "Control" in linea for linea in lineas)
    assert any("impide" in linea.lower() for linea in lineas)
    assert any("120" in linea and "1" in linea for linea in lineas)  # total real y cuántos se muestran


def test_las_lineas_de_un_fallo_muestran_el_motivo() -> None:
    lineas = lineas_del_diagnostico_parallax({"success": False, "message": "mod no habilitado: X", "alcance": "A."})

    assert any("mod no habilitado: X" in linea for linea in lineas)


def test_las_lineas_de_un_error_del_dispatcher_muestran_el_detalle_y_no_motivo_desconocido() -> None:
    """El dispatcher envuelve las excepciones inesperadas en ``{"status": "error", "reason", "details"}`` (ErrorWrappingMiddleware): el
    formateador pasa por ``normalize_tool_result`` (invariante de ``gui/AGENTS.md``) en vez de leer solo ``message``."""
    lineas = lineas_del_diagnostico_parallax(
        {"status": "error", "reason": "ParallaxProfileDiagnosticFailed", "details": "OSError: disco no disponible"}
    )

    assert any("OSError: disco no disponible" in linea for linea in lineas)
    assert not any("desconocido" in linea for linea in lineas)


def test_las_lineas_de_un_error_del_dispatcher_sin_detalle_muestran_el_codigo_de_motivo() -> None:
    lineas = lineas_del_diagnostico_parallax({"status": "error", "reason": "InvalidParallaxProfileDiagnosticResult"})

    assert any("InvalidParallaxProfileDiagnosticResult" in linea for linea in lineas)


@pytest.mark.parametrize("basura", [None, {}, [], "texto", {"success": True}])
def test_las_lineas_de_una_forma_inesperada_no_levantan(basura: Any) -> None:
    assert isinstance(lineas_del_diagnostico_parallax(basura), list)


# ---------------------------------------------------------------------------
# Casos de borde que la mutación encontró sin cubrir (store malformado, avisos, formas inesperadas)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("basura", ["texto", 3, ["lista"], {"por_pestana": "basura"}, {"por_pestana": ["x"]}, {}])
def test_un_store_malformado_no_rompe_ni_inventa_un_diagnostico(store: ReactiveStore, basura: Any) -> None:
    store.set(STORE_KEY_DIAGNOSTICO_PARALLAX, basura)

    assert diagnostico_parallax_de(store, "t1") is None
    limpiar_diagnostico_parallax(store, "t1")  # no debe levantar


def test_el_slot_sin_dueno_nunca_se_lee_ni_se_limpia(store: ReactiveStore) -> None:
    """Un slot bajo la clave ``None`` (no debería existir) no se le entrega ni se le quita a una pestaña sin identidad."""
    store.set(STORE_KEY_DIAGNOSTICO_PARALLAX, {"por_pestana": {None: {"mod": "X", "resultado": _OK_SIN_HALLAZGOS}}})

    assert diagnostico_parallax_de(store, None) is None
    limpiar_diagnostico_parallax(store, None)
    assert store.get(STORE_KEY_DIAGNOSTICO_PARALLAX) == {
        "por_pestana": {None: {"mod": "X", "resultado": _OK_SIN_HALLAZGOS}}
    }


async def test_un_nombre_invalido_avisa_con_un_warning(store: ReactiveStore) -> None:
    await run_diagnostico_parallax("  ", supervisor=_supervisor(), store=store, tab_id="t1")

    feedback = store.get(STORE_KEY_RITUAL_FEEDBACK)
    assert feedback["type"] == "warning" and "mod" in feedback["text"]


async def test_un_supervisor_sin_cortacircuitos_tambien_funciona(store: ReactiveStore) -> None:
    sup = SimpleNamespace(dispatch_tool=AsyncMock(return_value=_OK_SIN_HALLAZGOS))  # sin reset_loop_guardrail

    await run_diagnostico_parallax("A", supervisor=sup, store=store, tab_id="t1")

    assert diagnostico_parallax_de(store, "t1") is not None


async def test_un_fallo_del_despacho_queda_en_el_log(store: ReactiveStore, caplog: pytest.LogCaptureFixture) -> None:
    sup = MagicMock()
    sup.dispatch_tool = AsyncMock(side_effect=RuntimeError("boom"))

    with caplog.at_level("ERROR"):
        await run_diagnostico_parallax("A", supervisor=sup, store=store, tab_id="t1")

    assert any("Diagnóstico de parallax" in r.getMessage() for r in caplog.records)


async def test_sin_identidad_de_pestana_no_hay_slot_y_se_avisa_sin_perder_el_motivo(store: ReactiveStore) -> None:
    await run_diagnostico_parallax("A", supervisor=_supervisor(), store=store, tab_id=None)

    assert store.get(STORE_KEY_DIAGNOSTICO_PARALLAX) is None
    feedback = store.get(STORE_KEY_RITUAL_FEEDBACK)
    assert feedback["type"] == "warning" and "No pude identificar esta ventana" in feedback["text"]


async def test_la_identidad_de_pestana_no_se_filtra_al_contexto_del_llamador(store: ReactiveStore) -> None:
    """El dueño se arma POR TASK y se restaura: un click no puede dejar la identidad armada para lo que corra después."""
    antes = ritual_runner.ritual_tab_id()

    await run_diagnostico_parallax("A", supervisor=_supervisor(), store=store, tab_id="t1")

    assert ritual_runner.ritual_tab_id() == antes
    assert ritual_runner._gui_pending_request_id.get() is None


async def test_restaura_el_valor_previo_del_seguimiento_de_aprobacion(store: ReactiveStore) -> None:
    """Restaurar es devolver lo que había, no dejarlo en el valor por defecto."""
    token = ritual_runner._gui_pending_request_id.set("previa")
    try:
        await run_diagnostico_parallax("A", supervisor=_supervisor(), store=store, tab_id="t1")

        assert ritual_runner._gui_pending_request_id.get() == "previa"
    finally:
        ritual_runner._gui_pending_request_id.reset(token)


async def test_no_limpia_una_aprobacion_pendiente_que_no_parkeo(store: ReactiveStore) -> None:
    """Esta tool no pide aprobación: lo que ya estaba pendiente (aun con el mismo dueño) no es suyo y no se toca."""
    ajena = {"request_id": "req-x", ritual_runner.HITL_OWNER_TAB: "t1"}
    store.set(ritual_runner.STORE_KEY_PENDING_HITL, dict(ajena))

    await run_diagnostico_parallax("A", supervisor=_supervisor(), store=store, tab_id="t1")

    assert store.get(ritual_runner.STORE_KEY_PENDING_HITL) == ajena


def test_un_resultado_sin_n_texturas_dice_cero_textura() -> None:
    lineas = lineas_del_diagnostico_parallax({"success": True, "mod": "M", "perfil": "P", "n_hallazgos": 0})

    assert any("0 textura" in linea for linea in lineas)


def test_las_lineas_no_afirman_lo_que_el_resultado_no_dice() -> None:
    """Sin ``impide_medir``, sin ``truncado`` y sin ``alcance`` no aparecen esos avisos ni una línea vacía final."""
    resultado = {
        "success": True,
        "mod": "M",
        "perfil": "P",
        "n_texturas": 2,
        "n_hallazgos": 1,
        "truncado": False,
        "impide_medir": False,
        "hallazgos": [{"tipo": "SALIDA TAPADA", "ruta": "r", "detalle": "d"}],
    }

    lineas = lineas_del_diagnostico_parallax(resultado)

    assert not any("impide" in linea.lower() for linea in lineas)
    assert not any("en total" in linea for linea in lineas)
    assert lineas[-1] != "" and all(isinstance(linea, str) and linea for linea in lineas)


def test_un_hallazgo_que_no_es_un_dict_se_ignora_sin_romper_el_resto() -> None:
    resultado = {
        "success": True,
        "mod": "M",
        "perfil": "P",
        "n_texturas": 1,
        "n_hallazgos": 2,
        "hallazgos": ["texto suelto", {"tipo": "ENTRADA TAPADA", "ruta": "r", "detalle": "d"}],
    }

    lineas = lineas_del_diagnostico_parallax(resultado)

    assert any("[ENTRADA TAPADA] r: d" in linea for linea in lineas)
    assert not any("texto suelto" in linea for linea in lineas)


# ---------------------------------------------------------------------------
# De punta a punta: controlador -> dispatcher REAL -> estrategia REAL -> disco real
# ---------------------------------------------------------------------------


def _instancia_en_disco(raiz: pathlib.Path, *, gana_la_salida: bool = False) -> RaicesDeInstanciaMO2:
    """Una instancia MO2 mínima donde un mod de control tapa la salida del generador (el caso H12 de #792), o al revés."""
    carpeta = "textures/architecture/whiterun"

    def archivo(mod: str, ruta: str) -> None:
        destino = raiz / "mods" / mod / ruta
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_bytes(b"x" + mod.encode())

    archivo("Texturas", f"{carpeta}/muro01_n.dds")
    archivo(NOMBRE_DEL_MOD_DE_SALIDA, "textures/.vacio")
    archivo("Control", f"{carpeta}/muro01_p.dds")
    modlist = raiz / "profiles" / "Default" / "modlist.txt"
    modlist.parent.mkdir(parents=True)
    orden = [NOMBRE_DEL_MOD_DE_SALIDA, "Control"] if gana_la_salida else ["Control", NOMBRE_DEL_MOD_DE_SALIDA]
    modlist.write_text("".join(f"+{mod}\n" for mod in (*orden, "Texturas")), encoding="utf-8")
    return RaicesDeInstanciaMO2(install_root=raiz, data_root=raiz, mods_dir=raiz / "mods")


def _supervisor_con_el_dispatcher_real(raices_provider: Any) -> SimpleNamespace:
    dispatcher = build_orchestration_dispatcher(
        crear_dependencias_dispatcher(raices_mo2_provider=raices_provider, default_profile_getter=lambda: "Default")
    )
    return SimpleNamespace(dispatch_tool=dispatcher.dispatch)


async def test_de_punta_a_punta_el_boton_publica_lo_que_el_dispatcher_real_contesta(
    store: ReactiveStore, tmp_path: pathlib.Path
) -> None:
    raices = _instancia_en_disco(tmp_path)
    supervisor = _supervisor_con_el_dispatcher_real(lambda: raices)

    await run_diagnostico_parallax("Texturas", supervisor=supervisor, store=store, tab_id="t1")

    entrada = diagnostico_parallax_de(store, "t1")
    assert entrada is not None and entrada["resultado"]["success"] is True
    assert [(h["tipo"]) for h in entrada["resultado"]["hallazgos"]] == ["SALIDA TAPADA"]
    lineas = lineas_del_diagnostico_parallax(entrada["resultado"])
    assert any("SALIDA TAPADA" in linea and "Control" in linea for linea in lineas)


async def test_de_punta_a_punta_el_panel_dice_a_que_mod_le_taparia_el_parallax(
    store: ReactiveStore, tmp_path: pathlib.Path
) -> None:
    raices = _instancia_en_disco(tmp_path, gana_la_salida=True)
    supervisor = _supervisor_con_el_dispatcher_real(lambda: raices)

    await run_diagnostico_parallax("Texturas", supervisor=supervisor, store=store, tab_id="t1")

    entrada = diagnostico_parallax_de(store, "t1")
    assert entrada is not None
    lineas = lineas_del_diagnostico_parallax(entrada["resultado"])
    assert any(TIPO_TAPA_PARALLAX_AJENO in linea and "Control" in linea for linea in lineas)
    assert not any("sin hallazgos" in linea.lower() for linea in lineas)


async def test_de_punta_a_punta_un_fallo_inesperado_llega_al_panel_con_su_detalle(store: ReactiveStore) -> None:
    """El ErrorWrappingMiddleware del dispatcher real convierte la excepción en ``{"status": "error", "details"}``: el panel la muestra."""

    def raices_que_explota() -> RaicesDeInstanciaMO2:
        raise OSError("disco no disponible")  # no es RuntimeError: la estrategia no la captura, el middleware sí

    supervisor = _supervisor_con_el_dispatcher_real(raices_que_explota)

    await run_diagnostico_parallax("Texturas", supervisor=supervisor, store=store, tab_id="t1")

    entrada = diagnostico_parallax_de(store, "t1")
    assert entrada is not None and entrada["resultado"]["status"] == "error"
    lineas = lineas_del_diagnostico_parallax(entrada["resultado"])
    assert any("disco no disponible" in linea for linea in lineas)


async def test_de_punta_a_punta_un_mod_inexistente_es_un_resultado_con_motivo(
    store: ReactiveStore, tmp_path: pathlib.Path
) -> None:
    raices = _instancia_en_disco(tmp_path)
    supervisor = _supervisor_con_el_dispatcher_real(lambda: raices)

    await run_diagnostico_parallax("NoExiste", supervisor=supervisor, store=store, tab_id="t1")

    entrada = diagnostico_parallax_de(store, "t1")
    assert entrada is not None and entrada["resultado"]["success"] is False and entrada["resultado"]["message"]


@pytest.mark.parametrize("termina_primero", ["A", "B"])
async def test_dos_pestanas_con_despachos_entrelazados_conservan_cada_una_su_slot(
    store: ReactiveStore, termina_primero: str
) -> None:
    """Dos despachos en vuelo a la vez, terminando en cualquier orden: al final CADA pestaña conserva su resultado.

    La lectura-modificación-escritura del store ocurre DESPUÉS del ``await`` del despacho y sin ningún ``await`` entre medio, así que la
    que termina más tarde reescribe sobre el estado fresco (con el slot de la otra adentro). Una versión que tomara la foto del store
    ANTES del ``await`` perdería el slot de la que terminó primero: este test lo detecta (el review de #818 lo pidió; ver la mutación
    manual en el mensaje del commit).
    """
    liberar = {"A": asyncio.Event(), "B": asyncio.Event()}

    class _Supervisor:
        async def dispatch_tool(self, _nombre: str, payload: dict[str, Any]) -> dict[str, Any]:
            await liberar[payload["mod"]].wait()  # cede el control: acá se entrelazan las dos corridas
            return {**_OK_SIN_HALLAZGOS, "mod": payload["mod"]}

    tarea_a = asyncio.create_task(run_diagnostico_parallax("A", supervisor=_Supervisor(), store=store, tab_id="t1"))
    tarea_b = asyncio.create_task(run_diagnostico_parallax("B", supervisor=_Supervisor(), store=store, tab_id="t2"))
    await asyncio.sleep(0)  # las dos quedan dentro del despacho

    orden = [("A", tarea_a), ("B", tarea_b)] if termina_primero == "A" else [("B", tarea_b), ("A", tarea_a)]
    for mod, tarea in orden:
        liberar[mod].set()
        await tarea

    assert diagnostico_parallax_de(store, "t1")["mod"] == "A"  # type: ignore[index]
    assert diagnostico_parallax_de(store, "t2")["mod"] == "B"  # type: ignore[index]

    limpiar_diagnostico_parallax(store, "t1")  # y cerrar un panel no toca el de la otra
    assert diagnostico_parallax_de(store, "t1") is None
    assert diagnostico_parallax_de(store, "t2")["mod"] == "B"  # type: ignore[index]


def test_el_boton_de_la_fila_tiene_nombre_accesible() -> None:
    """Es un botón solo-ícono: el tooltip no es un nombre accesible, así que lleva ``aria-label`` (lo pidió el review de #818)."""
    fuente = (_RAIZ_DEL_REPO / "sky_claw" / "app" / "gui" / "views" / "mod_list.py").read_text(encoding="utf-8")
    cadenas = [n.value for n in ast.walk(ast.parse(fuente)) if isinstance(n, ast.Constant) and isinstance(n.value, str)]

    assert 'aria-label="Diagnosticar parallax"' in cadenas


def test_la_tool_se_llama_igual_en_las_tres_superficies() -> None:
    """GUI (este módulo), dispatcher y agente LLM: un nombre distinto por superficie las desincroniza sin que nadie lo note."""
    assert DiagnosticarPerfilParallaxStrategy.name == NOMBRE_TOOL_DIAGNOSTICO_PARALLAX
    registro = AsyncToolRegistry(registry=MagicMock(), mo2=MagicMock(), sync_engine=MagicMock())
    assert NOMBRE_TOOL_DIAGNOSTICO_PARALLAX in registro.tools


def _llamadas(nombre_atributo: str) -> set[str]:
    encontrados: set[str] = set()
    for archivo in (_RAIZ_DEL_REPO / "sky_claw").rglob("*.py"):
        for nodo in ast.walk(ast.parse(archivo.read_text(encoding="utf-8"))):
            if (
                isinstance(nodo, ast.Call)
                and isinstance(nodo.func, ast.Attribute)
                and nodo.func.attr == nombre_atributo
            ):
                encontrados.add(archivo.relative_to(_RAIZ_DEL_REPO).as_posix())
    return encontrados


def test_la_gui_llega_al_dispatcher_por_un_unico_camino() -> None:
    """``dispatch_tool`` se llama desde DOS sitios, congelados por igualdad (#817).

    * ``ritual_runner``: el único camino de la GUI; el botón nuevo no abre un segundo.
    * ``app_context``: PR-4b1 (ADR 0019 §2.6). ``run_synthesis`` del agente LLM corre la MISMA strategy del
      dispatcher de la GUI en vez de construir su propio servicio (una autoridad por recurso). Esa llamada vive
      solo en ``publicar_entrada_de_synthesis`` y solo nombra ``execute_synthesis_pipeline``: lo fija el test
      de abajo, para que el agente no gane un acceso genérico al dispatcher.
    """
    assert _llamadas("dispatch_tool") == {
        "sky_claw/app/gui/controllers/ritual_runner.py",
        "sky_claw/app_context.py",
    }


def test_el_agente_llm_llega_al_dispatcher_solo_por_la_entrada_de_synthesis() -> None:
    arbol = ast.parse((_RAIZ_DEL_REPO / "sky_claw" / "app_context.py").read_text(encoding="utf-8"))
    sitios = [
        (funcion.name, tuple(ast.unparse(a) for a in nodo.args))
        for funcion in ast.walk(arbol)
        if isinstance(funcion, (ast.FunctionDef, ast.AsyncFunctionDef))
        for nodo in ast.walk(funcion)
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute) and nodo.func.attr == "dispatch_tool"
    ]
    # El ``_entrada`` anidado aparece también dentro de su función contenedora: se dedupe por contenedor.
    assert sorted(set(sitios)) == [
        ("_entrada", ("TOOL_DEL_DISPATCHER", "payload")),
        ("publicar_entrada_de_synthesis", ("TOOL_DEL_DISPATCHER", "payload")),
    ]


def test_el_slot_del_diagnostico_se_escribe_desde_un_unico_lugar() -> None:
    """Un ``store.set`` suelto sobre esta clave haría un replace global y pisaría el resultado de otra pestaña."""
    fuente = pathlib.Path(ritual_runner.__file__).read_text(encoding="utf-8")
    escrituras = [
        nodo
        for nodo in ast.walk(ast.parse(fuente))
        if isinstance(nodo, ast.Call)
        and isinstance(nodo.func, ast.Attribute)
        and nodo.func.attr == "set"
        and nodo.args
        and isinstance(nodo.args[0], ast.Name)
        and nodo.args[0].id == "STORE_KEY_DIAGNOSTICO_PARALLAX"
    ]
    assert len(escrituras) == 1
    assert STORE_KEY_DIAGNOSTICO_PARALLAX == "parallax_diagnostico"
