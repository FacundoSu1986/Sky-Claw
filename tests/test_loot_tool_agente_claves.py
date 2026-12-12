"""Ancla TDD para H-03: paridad de claves entre LootSortingService y la tool del agente."""

from __future__ import annotations

import ast
import json
import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from sky_claw.app.agent.tools.system_tools import _CLAVES_DEL_SERVICIO, run_loot_sort

_LOOT_SERVICE_PATH = pathlib.Path(__file__).resolve().parents[1] / "sky_claw" / "local" / "tools" / "loot_service.py"

#: Claves copiadas con default en el dict inicial ``out`` de ``run_loot_sort``.
_CLAVES_DIRECTAS_DEL_SERVICIO: frozenset[str] = frozenset(
    {
        "success",
        "message",
        "return_code",
        "sorted_plugins",
        "warnings",
        "errors",
    }
)

#: Claves del servicio que la tool transforma a otro nombre en su payload JSON.
_CLAVES_TRANSFORMADAS_POR_LA_TOOL: frozenset[str] = frozenset(
    {
        "logs",  # se remapea a out["error"] cuando not out["success"]
    }
)

#: Claves emitidas por LootSortingService excluidas explícitamente del contexto del LLM.
_CLAVES_EXCLUIDAS_DEL_AGENTE: frozenset[str] = frozenset(
    {
        "status",  # redundante con success (bool)
        "preflight",  # aviso amarillo de preflight (superficie GUI / journal)
        "post_run",  # hallazgos post-vuelo persistidos en journal
        "vfs_attestation",  # evidencia criptográfica interna del worker USVFS
    }
)


def _extraer_claves_de_dict_ast(nodo: ast.AST) -> set[str]:
    """Extrae claves string literales de dicts, asignaciones y llamadas ``update``/``setdefault``."""
    claves: set[str] = set()
    for sub in ast.walk(nodo):
        if isinstance(sub, ast.Assign):
            for target in sub.targets:
                if (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "response"
                    and isinstance(target.slice, ast.Constant)
                    and isinstance(target.slice.value, str)
                ):
                    claves.add(target.slice.value)
        elif (
            isinstance(sub, ast.AnnAssign)
            and isinstance(sub.target, ast.Name)
            and sub.target.id == "response"
            and isinstance(sub.value, ast.Dict)
        ) or (isinstance(sub, ast.Return) and isinstance(sub.value, ast.Dict)):
            for k in sub.value.keys:
                if isinstance(k, ast.Constant) and isinstance(k.value, str):
                    claves.add(k.value)
        elif (
            isinstance(sub, ast.Call)
            and isinstance(sub.func, ast.Attribute)
            and isinstance(sub.func.value, ast.Name)
            and sub.func.value.id == "response"
            and sub.args
        ):
            if sub.func.attr == "update" and isinstance(sub.args[0], ast.Dict):
                for k in sub.args[0].keys:
                    if isinstance(k, ast.Constant) and isinstance(k.value, str):
                        claves.add(k.value)
            elif (
                sub.func.attr == "setdefault"
                and isinstance(sub.args[0], ast.Constant)
                and isinstance(sub.args[0].value, str)
            ):
                claves.add(sub.args[0].value)
        elif isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == "_respuesta_de_fallo":
            # Los kwargs de la fábrica terminan en la respuesta (`response.update(extra)`): también son claves emitidas.
            # `recuperacion` es parámetro de la fábrica, no clave.
            claves.update(k.arg for k in sub.keywords if k.arg is not None and k.arg != "recuperacion")
    return claves


def _extraer_claves_emitidas_por_loot_service() -> set[str]:
    """Inspecciona por AST las funciones de ``loot_service.py`` que arman la respuesta."""
    tree = ast.parse(_LOOT_SERVICE_PATH.read_text(encoding="utf-8"))
    claves: set[str] = set()
    funciones_objetivo = {"_respuesta_de_fallo", "_campos_del_log", "_aplicar_recuperacion"}

    for nodo in tree.body:
        if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)) and nodo.name in funciones_objetivo:
            claves.update(_extraer_claves_de_dict_ast(nodo))
        elif isinstance(nodo, ast.ClassDef) and nodo.name == "LootSortingService":
            for item in nodo.body:
                if isinstance(item, ast.AsyncFunctionDef) and item.name == "sort_load_order":
                    claves.update(_extraer_claves_de_dict_ast(item))
    return claves


def test_claves_del_servicio_congeladas_por_igualdad_literal() -> None:
    """Congela la tupla importable de claves reenviadas por la tool del agente (incluye masterlist)."""
    assert _CLAVES_DEL_SERVICIO == (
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
    )


def test_particion_completa_claves_loot_service_vs_tool_agente() -> None:
    """Toda clave que emite LootSortingService debe estar clasificada en una única categoría.

    Si se agrega una clave nueva a ``LootSortingService.sort_load_order``, este
    test falla hasta decidir explícitamente si cruza al agente LLM o se excluye.
    """
    claves_servicio = _extraer_claves_emitidas_por_loot_service()
    reenviadas = set(_CLAVES_DEL_SERVICIO)

    grupos = [
        _CLAVES_DIRECTAS_DEL_SERVICIO,
        reenviadas,
        _CLAVES_TRANSFORMADAS_POR_LA_TOOL,
        _CLAVES_EXCLUIDAS_DEL_AGENTE,
    ]
    # Disjuntos dos a dos
    for i, grupo_a in enumerate(grupos):
        for grupo_b in grupos[i + 1 :]:
            assert grupo_a.isdisjoint(grupo_b), f"claves solapadas entre categorías: {grupo_a & grupo_b}"

    clasificadas = set().union(*grupos)
    assert clasificadas == claves_servicio, (
        f"Desfase entre LootSortingService y system_tools.run_loot_sort: "
        f"sin clasificar={sorted(claves_servicio - clasificadas)}, "
        f"sobrantes={sorted(clasificadas - claves_servicio)}"
    )


async def test_run_loot_sort_reenvia_masterlist_cuando_el_servicio_lo_emite() -> None:
    """H-03: el JSON de la tool del agente conserva ``masterlist`` tal cual lo devuelve el servicio."""
    respuesta_servicio: dict[str, Any] = {
        "status": "success",
        "success": True,
        "message": "",
        "outcome": "no_change",
        "outcome_detail": "El orden ya era óptimo.",
        "return_code": 0,
        "sorted_plugins": ["Skyrim.esm"],
        "warnings": [],
        "errors": [],
        "logs": "",
        "rolled_back": False,
        "rollback_vetoed": False,
        "verification": {
            "execution_witness": "fresh",
            "load_order_rewritten": False,
            "active_plugins_preserved": True,
        },
        "masterlist": {
            "acciones": {"prelude": "vigente", "masterlist": "copia_anterior"},
            "avisos": ["Sin red: se reutilizó copia previa."],
        },
        "masterlist_telemetria": {
            "plugins_analizados": 2,
            "sucios": [
                {
                    "plugin": "Update.esm",
                    "crc": "0x12345678",
                    "itm": 92,
                    "udr": 3,
                    "nav": 0,
                    "util": "SSEEdit 4.0.4",
                }
            ],
            "bash_tags": [{"plugin": "Update.esm", "tags": ["Delev"]}],
            "tags_condicionales_omitidos": 1,
            "sin_verificar_crc": 0,
            "avisos": [],
        },
    }

    fake_service = MagicMock()
    fake_service.sort_load_order = AsyncMock(return_value=respuesta_servicio)

    with patch("sky_claw.local.tools.loot_service.LootSortingService", return_value=fake_service):
        raw = await run_loot_sort(
            MagicMock(),
            MagicMock(),
            None,
            profile="R0_Descartable",
            lock_manager=MagicMock(),
            snapshot_manager=MagicMock(),
        )

    payload = json.loads(raw)
    assert payload["success"] is True
    assert payload["masterlist"] == {
        "acciones": {"prelude": "vigente", "masterlist": "copia_anterior"},
        "avisos": ["Sin red: se reutilizó copia previa."],
    }
    assert payload["masterlist_telemetria"]["sucios"][0]["plugin"] == "Update.esm"
    assert payload["masterlist_telemetria"]["bash_tags"] == [{"plugin": "Update.esm", "tags": ["Delev"]}]


async def test_run_loot_sort_no_fabrica_masterlist_cuando_el_servicio_no_lo_emite() -> None:
    """Si el servicio falla antes de provisionar masterlist, la tool no inventa la clave."""
    respuesta_servicio: dict[str, Any] = {
        "status": "error",
        "success": False,
        "message": "Masterlist de LOOT no disponible",
        "outcome": "fail",
        "failure_reason": "precondition_failed",
        "outcome_detail": "Masterlist de LOOT no disponible",
        "logs": "Masterlist de LOOT no disponible",
        "rolled_back": True,
        "rollback_vetoed": False,
    }

    fake_service = MagicMock()
    fake_service.sort_load_order = AsyncMock(return_value=respuesta_servicio)

    with patch("sky_claw.local.tools.loot_service.LootSortingService", return_value=fake_service):
        raw = await run_loot_sort(
            MagicMock(),
            MagicMock(),
            None,
            profile="R0_Descartable",
            lock_manager=MagicMock(),
            snapshot_manager=MagicMock(),
        )

    payload = json.loads(raw)
    assert payload["success"] is False
    assert payload["failure_reason"] == "precondition_failed"
    assert "masterlist" not in payload
