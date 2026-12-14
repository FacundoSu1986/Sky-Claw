"""P0-C: helper ÚNICO de denegaciones del DAG y anclas de códigos canónicos.

Las denegaciones conservan el código que ya parsean tests, GUI y logs, y le
suman estado tipado, ACCIÓN concreta y correlación estructurada. El ancla AST
cierra la regla «todo ``logger.*`` con ``pipeline_stage`` lleva ``tx_id``»
sobre los módulos del write-set P0-C (sin tocar cuarentena ni módulos ajenos).
"""

from __future__ import annotations

import ast
import logging
import pathlib

from sky_claw.local.tools.stage_guard_messages import (
    ACCION_POR_ETAPA,
    formatear_denegacion,
    registrar_denegacion,
)
from sky_claw.local.tools.stage_readiness import StageReadinessState

_RAIZ = pathlib.Path(__file__).resolve().parents[1]


def test_formato_conserva_el_codigo_y_agrega_estado_detalle_y_accion() -> None:
    mensaje = formatear_denegacion(
        codigo="Guard Stage 5→6",
        estado=StageReadinessState.STALE,
        detalle="el perfil cambió",
        accion=ACCION_POR_ETAPA[5],
    )
    assert mensaje.startswith("Guard Stage 5→6: STALE — ")
    assert "el perfil cambió" in mensaje
    assert "Acción: " in mensaje
    assert "execute_loot_sorting" in mensaje


def test_registrar_denegacion_emite_un_solo_log_con_correlacion(caplog: object) -> None:
    logger = logging.getLogger("sky_claw.tests.stage_guard_messages")
    with caplog.at_level(logging.WARNING, logger=logger.name):  # type: ignore[attr-defined]
        mensaje = registrar_denegacion(
            logger,
            codigo="Guard Stage 5→8",
            estado=StageReadinessState.MISSING,
            detalle="sin informe",
            accion=ACCION_POR_ETAPA[5],
            pipeline_stage=8,
            tx_id=42,
        )
    registros = [r for r in caplog.records if "Guard Stage 5→8" in r.getMessage()]  # type: ignore[attr-defined]
    assert len(registros) == 1
    assert getattr(registros[0], "pipeline_stage", None) == 8
    assert getattr(registros[0], "tx_id", None) == 42
    assert mensaje in registros[0].getMessage()


def test_todas_las_etapas_tienen_accion_concreta_en_espanol() -> None:
    assert set(ACCION_POR_ETAPA) == {5, 6, 7, 8, 9}
    for etapa, accion in ACCION_POR_ETAPA.items():
        assert accion.endswith("."), f"etapa {etapa}: la acción debe ser una instrucción completa"
        assert len(accion) > 30


def test_codigos_canonicos_siguen_en_el_codigo_de_produccion() -> None:
    fuentes = {
        "sky_claw/local/tools/stage_guard_messages.py": (),
        "sky_claw/local/tools/wrye_bash_service.py": ("Guard Stage 5→6",),
        "sky_claw/local/tools/grass_cache_service.py": (
            "Guard Stage 5→8",
            "Stage 5 (LOOT) no consta como completado",
        ),
        "sky_claw/local/tools/synthesis_service.py": ("Stage 6 readiness",),
        "sky_claw/app/orchestrator/tool_strategies/generate_lods.py": (
            "la etapa 9",
            "faltan etapas previas (SOP §5.2)",
        ),
    }
    for ruta, codigos in fuentes.items():
        texto = (_RAIZ / ruta).read_text(encoding="utf-8")
        for codigo in codigos:
            assert codigo in texto, f"{ruta}: se perdió el código canónico {codigo!r}"


def test_todo_log_con_pipeline_stage_lleva_tx_id() -> None:
    """Ancla AST por enumeración sobre el write-set P0-C (cero relajación)."""
    rutas = (
        "sky_claw/local/tools/stage_guard_messages.py",
        "sky_claw/local/tools/stage_readiness.py",
        "sky_claw/local/tools/wrye_bash_service.py",
        "sky_claw/local/tools/grass_cache_service.py",
        "sky_claw/local/tools/synthesis_service.py",
        "sky_claw/local/validators/etapas_previas_lods.py",
        "sky_claw/local/tools/dyndolod_service.py",
        # Autorizado por el orquestador en la auditoría final: los 4 registros
        # PREEXISTENTES del workspace también quedan bajo el mismo ancla, sin
        # relajar la enumeración ni permitir un `tx_id` ausente.
        "sky_claw/local/tools/dyndolod_workspace.py",
        "sky_claw/app/orchestrator/tool_strategies/generate_lods.py",
        "sky_claw/app/agent/tools/lod_tools.py",
    )
    vistos = 0
    for ruta in rutas:
        archivo = _RAIZ / ruta
        arbol = ast.parse(archivo.read_text(encoding="utf-8"), filename=str(archivo))
        literales = {
            n.targets[0].id: n.value
            for n in arbol.body
            if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and isinstance(n.value, ast.Dict)
        }

        def claves(valor: ast.expr, _literales: dict[str, ast.Dict] = literales) -> set[str]:
            if isinstance(valor, ast.Name):
                valor = _literales.get(valor.id, ast.Dict(keys=[], values=[]))
            if not isinstance(valor, ast.Dict):
                return set()
            return {k.value for k in valor.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}

        for nodo in ast.walk(arbol):
            if not (isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute)):
                continue
            if not (isinstance(nodo.func.value, ast.Name) and nodo.func.value.id == "logger"):
                continue
            for kw in nodo.keywords:
                if kw.arg != "extra":
                    continue
                campos = claves(kw.value)
                if "pipeline_stage" not in campos:
                    continue
                vistos += 1
                assert "tx_id" in campos, f"{ruta}:{nodo.lineno}: registro con pipeline_stage sin tx_id"
    assert vistos, "el ancla no vio ningún registro con etapa: el detector está ciego"
