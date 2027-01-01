"""El operador debe poder leer todos los cambios de activación de una misma corrida de Synthesis."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pydantic
import pytest

from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.agent.tools.synthesis_tools import (
    PRESUPUESTO_RESULTADO_LLM,
    GestorDeTrabajosDeSynthesis,
    _estado_serializado,
    synthesis_status,
)


async def _corrida_pendiente(cambios: list[str], *, saturada: bool = False) -> GestorDeTrabajosDeSynthesis:
    resultado: dict[str, Any] = {
        "success": True,
        "message": "",
        "activacion": {"disponible": True, "perfil_listo": False, "cambios_requeridos": cambios.copy()},
    }
    parametros = {}
    if saturada:
        # Las rutas y los parámetros también compiten por el presupuesto del JSON completo.
        carpeta = "C:\\" + "Carpeta larga\\" * 15
        resultado["output_esps"] = [f"{carpeta}Grupo{i}.esp" for i in range(50)]
        parametros["patcher_ids"] = [f"{i:02d}" + "p" * 126 for i in range(64)]
    entrada = AsyncMock(return_value=resultado)
    gestor = GestorDeTrabajosDeSynthesis(proveedor_de_entrada=lambda: entrada)
    gestor.iniciar(parametros=parametros)
    assert gestor.actual is not None and gestor.actual.tarea is not None
    await gestor.actual.tarea
    return gestor


def _registry(tmp_path: Path, gestor: GestorDeTrabajosDeSynthesis) -> AsyncToolRegistry:
    return AsyncToolRegistry(
        registry=MagicMock(), mo2=MagicMock(), sync_engine=MagicMock(), install_dir=tmp_path, synthesis_jobs=gestor
    )


@pytest.mark.parametrize("via", ["directa", "registry"])
@pytest.mark.parametrize("saturada", [False, True], ids=["once_cambios", "textos_y_listas_largos"])
async def test_estado_recupera_todos_los_cambios_completos_y_en_orden(tmp_path: Path, via: str, saturada: bool) -> None:
    cambios = [f"Activar Grupo{i}.esp en plugins.txt." for i in range(11)]
    if saturada:
        grupos = [f"Grupo{i} de vegetación y paisajes" for i in range(50)]
        cambios = [f"Agregar y activar {g}.esp en plugins.txt antes de los plugins de LOD." for g in grupos]
        cambios.insert(0, "Ordenar los grupos en plugins.txt según PipelineSettings.json: " + ", ".join(grupos))
    gestor = await _corrida_pendiente(cambios, saturada=saturada)
    registro = _registry(tmp_path, gestor) if via == "registry" else None
    assert gestor.actual is not None
    trabajo_id = gestor.actual.id

    argumentos: dict[str, Any] = {}
    recuperados: list[str] = []
    while len(recuperados) < len(cambios):
        if registro is not None:
            crudo = await registro.execute("synthesis_status", argumentos)
        else:
            crudo = await synthesis_status(gestor, **argumentos)

        assert len(crudo) <= PRESUPUESTO_RESULTADO_LLM
        estado = json.loads(crudo)
        assert estado["success"] is True
        trabajo = estado["trabajo"]
        assert trabajo["trabajo_id"] == trabajo_id
        assert trabajo["estado"] == "pendiente_activacion"
        assert trabajo["resultado"]["perfil_listo"] is False
        activacion = trabajo["resultado"]["activacion"]
        pagina = activacion["cambios_requeridos"]
        assert pagina, "La consulta debe avanzar cuando el próximo cambio cabe en la respuesta"
        recuperados.extend(pagina)
        assert recuperados == cambios[: len(recuperados)]
        assert activacion["cambios_requeridos_total"] == len(cambios)
        siguiente = activacion["siguiente_cambio"]
        if len(recuperados) == len(cambios):
            assert siguiente is None
        else:
            assert siguiente == len(recuperados)
            argumentos = {"trabajo_id": trabajo_id, "desde_cambio": siguiente}

    assert recuperados == cambios


async def test_el_registry_ofrece_continuar_sin_mezclar_dos_corridas(tmp_path: Path) -> None:
    gestor = await _corrida_pendiente([f"Activar Grupo{i}.esp en plugins.txt." for i in range(15)])
    registro = _registry(tmp_path, gestor)
    esquema = next(t["input_schema"] for t in registro.tool_schemas() if t["name"] == "synthesis_status")
    assert {"trabajo_id", "desde_cambio"} <= set(esquema["properties"])
    anterior = json.loads(await registro.execute("synthesis_status", {}))["trabajo"]["trabajo_id"]

    gestor.iniciar(parametros={})
    assert gestor.actual is not None and gestor.actual.tarea is not None
    await gestor.actual.tarea
    respuesta = await registro.execute("synthesis_status", {"trabajo_id": anterior, "desde_cambio": 10})

    assert json.loads(respuesta)["success"] is False


async def test_el_veredicto_minimo_indica_cuantos_cambios_quedan_y_desde_donde_recuperarlos() -> None:
    cambios = [f"Activar Grupo{i}.esp en plugins.txt." for i in range(20)]
    gestor = await _corrida_pendiente(cambios, saturada=True)
    crudo = _estado_serializado(gestor.actual, limite=250)
    assert len(crudo) <= 250
    trabajo = json.loads(crudo)["trabajo"]
    assert trabajo["resultado"]["perfil_listo"] is False
    activacion = trabajo["resultado"]["activacion"]
    visibles = activacion.get("cambios_requeridos", [])
    assert visibles == cambios[: len(visibles)]
    assert activacion["cambios_requeridos_total"] == len(cambios)
    assert activacion["siguiente_cambio"] == len(visibles)


@pytest.mark.parametrize("limite", [250, PRESUPUESTO_RESULTADO_LLM])
async def test_estado_pendiente_sin_veredicto_de_perfil_no_pierde_el_cursor(limite: int) -> None:
    # El dispatcher también puede devolver un pendiente sin el campo opcional perfil_listo.
    entrada = AsyncMock(
        return_value={
            "success": False,
            "pendiente": True,
            "activacion": {"cambios_requeridos": ["Activar " + "x" * 5000]},
            # Los caracteres de control ocupan seis posiciones cada uno en el JSON.
            "aviso_historial": "Aviso " + "\x00" * 600 if limite == PRESUPUESTO_RESULTADO_LLM else "",
        }
    )
    gestor = GestorDeTrabajosDeSynthesis(proveedor_de_entrada=lambda: entrada)
    gestor.iniciar(parametros={})
    assert gestor.actual is not None and gestor.actual.tarea is not None
    await gestor.actual.tarea
    crudo = (
        await synthesis_status(gestor)
        if limite == PRESUPUESTO_RESULTADO_LLM
        else _estado_serializado(gestor.actual, limite)
    )
    assert len(crudo) <= limite
    trabajo = json.loads(crudo)["trabajo"]
    assert trabajo["estado"] == "pendiente_activacion"
    resultado = trabajo["resultado"]
    assert resultado["success"] is False
    assert resultado.get("perfil_listo") is not True
    pagina = resultado["activacion"]
    assert pagina["cambios_requeridos_total"] == 1
    assert pagina["siguiente_cambio"] == 0
    if limite == PRESUPUESTO_RESULTADO_LLM:
        assert resultado["aviso_historial"].startswith("Aviso")
        assert pagina["siguiente_caracter"] == len(pagina["fragmento_cambio"]) > 0


async def test_un_orden_mayor_que_el_presupuesto_se_puede_leer_completo(tmp_path: Path) -> None:
    orden = "Ordenar los grupos según PipelineSettings.json " + ", ".join(
        f'Grupo "{i}" con acentos y barra \\' for i in range(250)
    )
    gestor = await _corrida_pendiente([orden, "Activar el último grupo."], saturada=True)
    registro = _registry(tmp_path, gestor)
    argumentos: dict[str, Any] = {}
    leido = ""
    for _ in range(30):
        crudo = await registro.execute("synthesis_status", argumentos)
        assert len(crudo) <= PRESUPUESTO_RESULTADO_LLM
        trabajo = json.loads(crudo)["trabajo"]
        pagina = trabajo["resultado"]["activacion"]
        assert pagina["cambios_requeridos_total"] == 2
        assert trabajo["resultado"]["perfil_listo"] is False
        if pagina["siguiente_cambio"] is None:
            assert pagina["cambios_requeridos"] == ["Activar el último grupo."]
            break
        assert pagina["cambios_requeridos"] == [] and pagina["fragmento_cambio"]
        leido += pagina["fragmento_cambio"]
        assert orden.startswith(leido)
        argumentos = {"trabajo_id": trabajo["trabajo_id"], "desde_cambio": pagina["siguiente_cambio"]}
        if len(leido) < len(orden):
            assert pagina["siguiente_cambio"] == 0
            assert pagina["siguiente_caracter"] == len(leido)
            argumentos["desde_caracter"] = pagina["siguiente_caracter"]
        else:
            assert pagina["siguiente_cambio"] == 1
    else:
        pytest.fail("La paginación no terminó")
    assert leido == orden


@pytest.mark.parametrize(
    "argumentos",
    [
        {"desde_cambio": 1},
        {"desde_caracter": 1},
        {"desde_cambio": 2, "trabajo_id": "actual"},
        {"desde_caracter": 5000, "trabajo_id": "actual"},
        {"trabajo_id": "desconocido"},
    ],
)
async def test_no_se_acepta_un_cursor_invalido(tmp_path: Path, argumentos: dict[str, Any]) -> None:
    gestor = await _corrida_pendiente(["Primero", "Segundo"])
    assert gestor.actual is not None
    if argumentos.get("trabajo_id") == "actual":
        argumentos["trabajo_id"] = gestor.actual.id
    registro = _registry(tmp_path, gestor)
    assert json.loads(await registro.execute("synthesis_status", argumentos))["success"] is False


@pytest.mark.parametrize("indice", [-1, True, "1"])
async def test_el_esquema_solo_admite_indices_enteros_no_negativos(tmp_path: Path, indice: object) -> None:
    gestor = await _corrida_pendiente(["Primero", "Segundo"])
    registro = _registry(tmp_path, gestor)
    for campo in ("desde_cambio", "desde_caracter"):
        with pytest.raises(pydantic.ValidationError):
            await registro.execute("synthesis_status", {campo: indice})
