"""El recorte del resultado de una tool acorta lo grande y nunca se lleva lo chico (SEC-10, revisión de #1317).

Propiedad: *mientras un campo sea corto, llega entero al modelo; lo que falta queda contado*. El recorte anterior le
daba el presupuesto a la primera clave larga y descartaba las demás en silencio: un log de LOOT se llevaba
``rollback_vetoed`` y un preflight largo se llevaba el ``aviso_historial`` de los LODs.
"""

from __future__ import annotations

import json
import random
from typing import Any

import pytest

from sky_claw.app.agent.router import MAX_TOOL_RESULT_CHARS, _preparar_y_acotar_resultado_de_tool
from sky_claw.app.agent.tools import lod_tools
from sky_claw.app.agent.tools.system_tools import _CLAVES_DEL_SERVICIO, run_loot_sort, run_pandora
from sky_claw.local.tools.cierre_historial import AVISO_HISTORIAL
from sky_claw.local.validators.preflight import PreflightCheck, PreflightReport, PreflightStatus
from sky_claw.local.xedit.conflict_analyzer import ConflictReport, PluginConflictPair, RecordConflict

#: Alcanza para que un campo cuente como corto en estos tests: un número, un booleano, un código o una frase.
_CORTO = 60


def _entregar(crudo: Any) -> Any:
    texto = crudo if isinstance(crudo, str) else json.dumps(crudo)
    assert len(texto) > MAX_TOOL_RESULT_CHARS, "el caso no ejercita el recorte"
    entregado = _preparar_y_acotar_resultado_de_tool(texto)
    assert len(entregado) <= MAX_TOOL_RESULT_CHARS
    return json.loads(entregado)


class _Loot:
    def __init__(self, **resultado: Any) -> None:
        self._resultado = resultado

    async def prepare_vfs_attestation(self, params: object) -> None:
        return None

    def clear_vfs_attestation(self, params: object) -> None:
        return None

    async def sort_load_order(self, params: object) -> dict[str, Any]:
        return dict(self._resultado)


# --- Las tools reales que perdían el veredicto ---------------------------------------------------------------------


async def test_un_loot_fallido_con_log_largo_conserva_todas_las_claves_del_servicio() -> None:
    """Se enumeran las claves que ``run_loot_sort`` reenvía: una nueva queda cubierta sin tocar este test."""
    servicio = {clave: f"valor de {clave}" for clave in _CLAVES_DEL_SERVICIO if clave != "logs"}
    servicio |= {"rolled_back": False, "rollback_vetoed": True}
    crudo = await run_loot_sort(
        _Loot(
            **servicio,
            success=False,
            message="LOOT falló",
            return_code=1,
            sorted_plugins=[],
            warnings=["w1"],
            errors=["e1"],
            logs="línea de log\n" * 600,
        ),
        profile="Default",
    )
    esperado = {k: v for k, v in json.loads(crudo).items() if len(json.dumps(v)) <= _CORTO}
    assert {"rolled_back", "rollback_vetoed", "return_code", "errors", "warnings"} <= set(esperado)

    datos = _entregar(crudo)
    assert datos["truncated"] is True
    assert {k: datos.get(k) for k in esperado} == esperado
    assert datos["error"].startswith("línea de log")


@pytest.mark.parametrize("campo", ["message", "error"])
@pytest.mark.parametrize("largo", [1500, 2400, 3930, 3940, 20_000])
async def test_pandora_conserva_el_codigo_de_salida_con_un_texto_largo(
    monkeypatch: pytest.MonkeyPatch, campo: str, largo: int
) -> None:
    """El HOLD abierto en la revisión de #1317: ``return_code`` desaparecía detrás de ``message`` o ``error``."""
    import sky_claw.local.tools.pandora_service as ps

    class _Pandora:
        def __init__(self, **kwargs: object) -> None:
            pass

        async def generate_animations(self) -> dict[str, Any]:
            origen = "message" if campo == "message" else "logs"
            return {"success": False, "message": "falló", "return_code": 1, "stdout": "s" * 9000, origen: "x" * largo}

    monkeypatch.setattr(ps, "PandoraPipelineService", _Pandora)
    datos = _entregar(await run_pandora(object(), lock_manager=object(), snapshot_manager=object(), aprobar=None))
    assert (datos["success"], datos["return_code"]) == (False, 1)
    assert datos[campo].startswith("x")


def test_lods_status_no_calla_el_aviso_de_historial_por_un_preflight_largo() -> None:
    """Contrato de AGENTS.md: una corrida exitosa nunca calla que el journal no la registró. Acá viaja anidado."""
    detalles = tuple(f"Plugin{i:03d}.esp: master opcional ausente (Unofficial Patch.esp)" for i in range(200))
    preflight = PreflightReport(
        status=PreflightStatus.YELLOW,
        checks=(PreflightCheck(name="masters", status=PreflightStatus.YELLOW, summary="avisos", details=detalles),),
    )
    trabajo = lod_tools.TrabajoDeLods(id="t1", parametros={}, iniciado_en=0.0, estado="exitoso")
    trabajo.terminado_en = 60.0
    trabajo.resultado = {
        "success": True,
        "message": "",
        "aviso_historial": AVISO_HISTORIAL,
        "dyndolod_mod_path": "D:/MO2/mods/DynDOLOD Output",
        "preflight": preflight.to_dict(),
    }
    datos = _entregar({"success": True, "message": "", **trabajo.resumen()})
    assert datos["resultado"]["aviso_historial"] == AVISO_HISTORIAL
    assert datos["resultado"]["dyndolod_mod_path"] == "D:/MO2/mods/DynDOLOD Output"
    chequeo = datos["resultado"]["preflight"]["checks"][0]
    assert chequeo["details"] and len(chequeo["details"]) + chequeo["details_omitidos"] == len(detalles)


def test_un_par_con_muchos_conflictos_llega_con_los_que_entran() -> None:
    conflictos = [
        RecordConflict(
            form_id=f"{i:08X}",
            editor_id=f"Armor{i}",
            record_type="ARMO",
            winner="B.esp",
            losers=["A.esp"],
            severity="critical",
        )
        for i in range(60)
    ]
    informe = ConflictReport(
        total_conflicts=60,
        critical_conflicts=60,
        plugin_pairs=[PluginConflictPair(plugin_a="A.esp", plugin_b="B.esp", conflicts=conflictos)],
        summary="60 conflictos",
    )
    (par,) = _entregar(informe.to_dict())["plugin_pairs"]
    assert (par["plugin_a"], par["plugin_b"]) == ("A.esp", "B.esp")
    assert par["conflicts"][0]["form_id"] == "00000000"
    assert len(par["conflicts"]) >= 15
    assert len(par["conflicts"]) + par["conflicts_omitidos"] == 60


async def test_el_aviso_de_historial_llega_entero_aunque_todo_lo_demas_sea_enorme() -> None:
    """Contrato de AGENTS.md, en el peor caso: cada otra clave que ``run_loot_sort`` reenvía ocupa miles de caracteres."""
    enorme: dict[str, Any] = {clave: "x" * 5000 for clave in _CLAVES_DEL_SERVICIO}
    enorme |= {clave: ["y" * 200] * 60 for clave in ("sorted_plugins", "warnings", "errors")}
    crudo = await run_loot_sort(
        _Loot(**{**enorme, "success": True, "message": "", "return_code": 0, "aviso_historial": AVISO_HISTORIAL}),
        profile="Default",
    )
    datos = _entregar(crudo)
    assert datos["aviso_historial"] == AVISO_HISTORIAL
    assert set(json.loads(crudo)) <= set(datos), "cada campo largo llega acortado, ninguno desaparece"


# --- La propiedad, sobre formas arbitrarias ------------------------------------------------------------------------


def _cortos(valor: Any, ruta: tuple[str, ...] = ()) -> dict[tuple[str, ...], Any]:
    """Cada campo corto alcanzable solo por diccionarios, con su ruta."""
    if not isinstance(valor, dict):
        return {ruta: valor} if len(json.dumps(valor, ensure_ascii=False)) <= _CORTO else {}
    hallados: dict[tuple[str, ...], Any] = {}
    for clave, interno in valor.items():
        hallados |= _cortos(interno, (*ruta, clave))
    return hallados


def _leer(datos: Any, ruta: tuple[str, ...]) -> Any:
    for clave in ruta:
        assert isinstance(datos, dict) and clave in datos, f"se perdió {'.'.join(ruta)}"
        datos = datos[clave]
    return datos


@pytest.mark.parametrize("niveles", [1, 2])
@pytest.mark.parametrize("semilla", range(60))
def test_ningun_campo_corto_se_pierde_y_todo_lo_omitido_queda_contado(semilla: int, niveles: int) -> None:
    """Con un objeto anidado (la forma de ``lods_status``/``bodyslide_status``) no cae ningún campo corto.

    Con dos niveles y varios textos enormes en cada uno, la parte del más profundo puede no alcanzar: ahí se exige
    que lo que cae quede contado.
    """
    azar = random.Random(semilla)  # noqa: S311 — genera casos de prueba, no secretos

    def grande() -> Any:
        return azar.choice(
            [
                lambda: 'log "citado"\\\n' * azar.randint(100, 900),
                lambda: [f"Plugin {i}.esp" for i in range(azar.randint(200, 900))],
                lambda: [{"id": i, "detalle": "d" * azar.randint(5, 900)} for i in range(azar.randint(30, 90))],
            ]
        )()

    def objeto(nivel: int) -> dict[str, Any]:
        campos: dict[str, Any] = {
            f"corto_{nivel}_{i}": azar.choice([True, False, None, 7, -1, 2.5, "código", ["e1"], []]) for i in range(6)
        }
        campos |= {f"grande_{nivel}_{i}": grande() for i in range(azar.randint(1, 3))}
        if nivel < niveles:
            campos["resultado"] = objeto(nivel + 1)
        orden = list(campos)
        azar.shuffle(orden)
        return {clave: campos[clave] for clave in orden}

    crudo = objeto(0)
    datos = _entregar(crudo)
    assert datos["truncated"] is True
    for ruta, valor in _cortos(crudo).items() if niveles == 1 else ():
        assert _leer(datos, ruta) == valor, ".".join(ruta)

    def contar(original: Any, entregado: Any) -> None:
        faltan = [clave for clave in original if clave not in entregado]
        assert len(faltan) == entregado.get("claves_omitidas", 0)
        for clave, valor in original.items():
            if clave in faltan:
                continue
            if isinstance(valor, dict):
                contar(valor, entregado[clave])
            elif isinstance(valor, list):
                assert len(entregado[clave]) + entregado.get(f"{clave}_omitidos", 0) == len(valor), clave
            elif isinstance(valor, str) and entregado[clave] != valor:
                assert entregado[clave].endswith("..."), clave

    contar(crudo, datos)


def test_un_contador_de_omitidos_que_ya_traia_la_tool_se_suma() -> None:
    datos = _entregar({"success": True, "message": "", "hallazgos": ["h" * 90] * 200, "hallazgos_omitidos": 7})
    assert len(datos["hallazgos"]) + datos["hallazgos_omitidos"] == 207


def test_mas_claves_de_las_que_entran_conserva_el_veredicto_y_cuenta_el_resto() -> None:
    crudo = {f"mod_{i:04d}": "activo" for i in range(2000)} | {"success": False, "message": "falló"}
    datos = _entregar(crudo)
    assert (datos["success"], datos["message"]) == (False, "falló")
    presentes = set(datos) - {"truncated", "claves_omitidas"}
    assert len(presentes) > 50
    assert len(presentes) + datos["claves_omitidas"] == len(crudo)


def test_miles_de_campos_cortos_no_se_llevan_un_mensaje_largo() -> None:
    crudo = {f"mod_{i:04d}": "activo" for i in range(2000)} | {"success": False, "message": "falló: " + "x" * 900}
    datos = _entregar(crudo)
    assert datos["success"] is False
    assert datos["message"].startswith("falló: xxx")


def test_una_lista_suelta_tambien_avisa_que_fue_recortada() -> None:
    datos = _entregar(["x" * 50] * 200)
    assert datos["truncated"] is True
    assert len(datos["elementos"]) + datos["elementos_omitidos"] == 200


def test_el_recorte_aprovecha_el_presupuesto() -> None:
    """Repartir no puede ser tirar: con un solo campo grande, el resultado queda casi en el límite."""
    entregado = _preparar_y_acotar_resultado_de_tool(json.dumps({"success": True, "stdout": "s" * 50_000}))
    assert MAX_TOOL_RESULT_CHARS - 60 <= len(entregado) <= MAX_TOOL_RESULT_CHARS
