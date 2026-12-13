"""P0-C / #1170: paridad de ``mods_dir`` esperado vs re-resuelto BAJO el lock.

El runner resuelve el destino con ``get_mo2_mods_path_para_destino``; el guard
de la etapa 6 no puede re-resolver con ``best_effort`` y comparar semánticas
distintas (falso ``STALE``). Ambos lados usan el MISMO accessor y la MISMA
normalización; un cambio real entre la construcción del runner y el lock es
``STALE`` fail-closed, y una ruta equivalente (``..``, ``.``) sigue verde.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

# Fixtures del subsistema (mismo journal/recibo real que la suite de Synthesis).
from sky_claw.local.tools.synthesis_service import SynthesisPipelineService
from tests.test_synthesis_service import (  # noqa: F401
    event_bus,
    lock_manager,
    mock_journal,
    mock_path_resolver,
    snapshot_dir,
    snapshot_manager,
    synthesis_service,
    tmp_lock_db,
)

_RAIZ = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture
def servicio(synthesis_service: SynthesisPipelineService) -> SynthesisPipelineService:  # noqa: F811
    return synthesis_service


@pytest.fixture
def resolver(mock_path_resolver: object) -> object:  # noqa: F811
    return mock_path_resolver


def _llamar(servicio: SynthesisPipelineService, tmp_path: pathlib.Path, mods_dir_esperado: pathlib.Path | None) -> str:
    return servicio._readiness_etapa6(
        ("Synthesis.esp",),
        ("Synthesis",),
        "Default",
        tmp_path / "MO2",
        tmp_path / "Skyrim",
        mods_dir_esperado,
    )


def test_mods_dir_estable_es_verde(
    servicio: SynthesisPipelineService, resolver: object, tmp_path: pathlib.Path
) -> None:
    mods = tmp_path / "MO2" / "mods"
    mods.mkdir(parents=True, exist_ok=True)
    resolver.get_mo2_mods_path_para_destino.return_value = mods  # type: ignore[attr-defined]
    servicio._ensure_synthesis_runner()
    esperado = servicio._mods_dir_esperado
    assert esperado == mods

    assert _llamar(servicio, tmp_path, esperado) == "COMMITTED_FRESH"


def test_mods_dir_equivalente_tras_normalizar_no_es_falso_stale(
    servicio: SynthesisPipelineService, resolver: object, tmp_path: pathlib.Path
) -> None:
    """``<mods>/../mods`` es el MISMO directorio: la normalización es idéntica."""
    mods = tmp_path / "MO2" / "mods"
    mods.mkdir(parents=True, exist_ok=True)
    # El ``..`` debe resolverse sobre un componente REAL (Windows también):
    # sin el subdirectorio, algunos resolvedores no normalizan de la misma forma.
    (mods / "subdir").mkdir(exist_ok=True)
    resolver.get_mo2_mods_path_para_destino.return_value = mods  # type: ignore[attr-defined]
    servicio._ensure_synthesis_runner()
    esperado = servicio._mods_dir_esperado

    resolver.get_mo2_mods_path_para_destino.return_value = (  # type: ignore[attr-defined]
        mods / "subdir" / ".."
    )
    assert _llamar(servicio, tmp_path, esperado) == "COMMITTED_FRESH"


def test_cambio_de_mods_dir_bajo_lock_es_stale(
    servicio: SynthesisPipelineService, resolver: object, tmp_path: pathlib.Path
) -> None:
    mods = tmp_path / "MO2" / "mods"
    mods.mkdir(parents=True, exist_ok=True)
    otro = tmp_path / "OTRO" / "mods"
    otro.mkdir(parents=True, exist_ok=True)
    resolver.get_mo2_mods_path_para_destino.return_value = mods  # type: ignore[attr-defined]
    servicio._ensure_synthesis_runner()
    esperado = servicio._mods_dir_esperado

    # TOCTOU: el ``mod_directory`` cambió mientras se esperaba el lock.
    resolver.get_mo2_mods_path_para_destino.return_value = otro  # type: ignore[attr-defined]
    assert _llamar(servicio, tmp_path, esperado) == "STALE"


def test_mods_dir_que_deja_de_resolverse_es_stale(
    servicio: SynthesisPipelineService, resolver: object, tmp_path: pathlib.Path
) -> None:
    mods = tmp_path / "MO2" / "mods"
    mods.mkdir(parents=True, exist_ok=True)
    resolver.get_mo2_mods_path_para_destino.return_value = mods  # type: ignore[attr-defined]
    servicio._ensure_synthesis_runner()
    esperado = servicio._mods_dir_esperado

    resolver.get_mo2_mods_path_para_destino.return_value = None  # type: ignore[attr-defined]
    assert _llamar(servicio, tmp_path, esperado) == "STALE"


def test_execute_pipeline_pasa_mods_dir_esperado_al_guard() -> None:
    """Ancla AST: el punto único de producción NO puede olvidar el parámetro."""
    archivo = _RAIZ / "sky_claw" / "local" / "tools" / "synthesis_service.py"
    arbol = ast.parse(archivo.read_text(encoding="utf-8"), filename=str(archivo))
    ejecutar = next(
        n
        for n in ast.walk(arbol)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "execute_pipeline"
    )
    # ``_readiness_etapa6`` viaja como callable a ``asyncio.to_thread``; el
    # ancla debe mirar la LLAMADA a to_thread, no un Call directo al método.
    referencias = [n for n in ast.walk(ejecutar) if isinstance(n, ast.Attribute) and n.attr == "_readiness_etapa6"]
    assert len(referencias) == 1
    contenedores = [
        n for n in ast.walk(ejecutar) if isinstance(n, ast.Call) and any(arg is referencias[0] for arg in n.args)
    ]
    assert len(contenedores) == 1
    assert any(kw.arg == "mods_dir_esperado" for kw in contenedores[0].keywords)
