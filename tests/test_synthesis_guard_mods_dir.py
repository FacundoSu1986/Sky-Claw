"""P0-C / #1170: paridad de ``mods_dir`` esperado vs re-resuelto BAJO el lock.

El runner resuelve el destino con ``get_mo2_mods_path_para_destino``; el guard
de la etapa 6 no puede re-resolver con ``best_effort`` y comparar semánticas
distintas (falso ``STALE``). Ambos lados usan el MISMO accessor y la MISMA
normalización; un cambio real entre la construcción del runner y el lock es
``STALE`` fail-closed, y una ruta equivalente (``..``, ``.``) sigue verde.

A1 (auditoría #1183): ``mods_dir`` se resuelve SÓLO en la rama que lo usa como
destino (sin ``overwrite`` o con la raíz administrada), igual que en ``main``.
Con el ``overwrite`` presente el destino no depende de ``mods_dir``: ni el
arranque del runner ni el guard bajo lock pueden consultarlo, porque un
``mod_directory`` declarado e irresoluble bloqueaba un Synthesis que antes
corría (regresión) y la re-resolución bajo lock lo dejaba ``STALE`` para siempre.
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


def _overwrite(servicio: SynthesisPipelineService) -> pathlib.Path:
    return servicio._path_resolver.get_mo2_instance_data_root.return_value / "overwrite"  # type: ignore[attr-defined]


@pytest.fixture
def servicio(synthesis_service: SynthesisPipelineService) -> SynthesisPipelineService:  # noqa: F811
    """Rama ``mods``: sin ``overwrite`` el destino SÍ cuelga de ``mods_dir``."""
    overwrite = _overwrite(synthesis_service)
    if overwrite.is_dir():
        overwrite.rmdir()
    return synthesis_service


@pytest.fixture
def servicio_con_overwrite(synthesis_service: SynthesisPipelineService) -> SynthesisPipelineService:  # noqa: F811
    """Rama ``overwrite`` (la habitual en MO2): el destino NO depende de ``mods_dir``."""
    _overwrite(synthesis_service).mkdir(parents=True, exist_ok=True)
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
    """Un ``mods_dir`` PROPIO que deja de resolverse cae al default ``<MO2>/mods``: otra raíz ⇒ STALE."""
    mods = tmp_path / "MO2" / "MisMods"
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
    (llamada,) = [
        n for n in ast.walk(ejecutar) if isinstance(n, ast.Call) and ast.unparse(n.func) == "self._entrada_bajo_bloqueo"
    ]
    assert {k.arg: ast.unparse(k.value) for k in llamada.keywords} == {
        "mods_dir_esperado": "self._mods_dir_esperado",
        "resolver": "self._resolver_mods_dir_para_destino",
    }
    ejecutar = next(
        n for n in ast.walk(arbol) if isinstance(n, ast.AsyncFunctionDef) and n.name == "_entrada_bajo_bloqueo"
    )
    # La misma llamada compartida lleva la resolución original a to_thread.
    referencias = [n for n in ast.walk(ejecutar) if isinstance(n, ast.Attribute) and n.attr == "_readiness_etapa6"]
    assert len(referencias) == 1
    contenedores = [
        n for n in ast.walk(ejecutar) if isinstance(n, ast.Call) and any(arg is referencias[0] for arg in n.args)
    ]
    assert len(contenedores) == 1
    assert ast.unparse(contenedores[0].func) == "asyncio.to_thread"
    assert any(
        kw.arg == "mods_dir_esperado" and ast.unparse(kw.value) == "mods_dir_esperado"
        for kw in contenedores[0].keywords
    )


# ---------------------------------------------------------------------------
# A1: rama ``overwrite`` — ``mods_dir`` no se consulta ni al arrancar ni bajo lock
# ---------------------------------------------------------------------------


def test_con_overwrite_un_mod_directory_irresoluble_no_impide_arrancar_el_runner(
    servicio_con_overwrite: SynthesisPipelineService, resolver: object
) -> None:
    """Paridad con ``main``: el resolver de destino ni siquiera se invoca."""
    resolver.get_mo2_mods_path_para_destino.side_effect = RuntimeError(  # type: ignore[attr-defined]
        "El directorio de mods declarado 'Z:\\Inexistente' no existe."
    )
    runner = servicio_con_overwrite._ensure_synthesis_runner()

    assert runner is not None
    assert runner._config.output_path == _overwrite(servicio_con_overwrite)
    resolver.get_mo2_mods_path_para_destino.assert_not_called()  # type: ignore[attr-defined]


def test_con_overwrite_el_guard_bajo_lock_no_consulta_mods_dir(
    servicio_con_overwrite: SynthesisPipelineService, resolver: object, tmp_path: pathlib.Path
) -> None:
    """Sin dependencia de ``mods_dir`` no hay paridad que comparar: nunca ``STALE`` por eso."""
    resolver.get_mo2_mods_path_para_destino.side_effect = RuntimeError("mod_directory irresoluble")  # type: ignore[attr-defined]
    servicio_con_overwrite._ensure_synthesis_runner()

    assert _llamar(servicio_con_overwrite, tmp_path, servicio_con_overwrite._mods_dir_esperado) == "COMMITTED_FRESH"
    resolver.get_mo2_mods_path_para_destino.assert_not_called()  # type: ignore[attr-defined]


def test_con_overwrite_cambiar_mods_dir_no_es_falso_stale(
    servicio_con_overwrite: SynthesisPipelineService, resolver: object, tmp_path: pathlib.Path
) -> None:
    mods = tmp_path / "MO2" / "mods"
    mods.mkdir(parents=True, exist_ok=True)
    otro = tmp_path / "OTRO" / "mods"
    otro.mkdir(parents=True, exist_ok=True)
    resolver.get_mo2_mods_path_para_destino.return_value = mods  # type: ignore[attr-defined]
    servicio_con_overwrite._ensure_synthesis_runner()

    resolver.get_mo2_mods_path_para_destino.return_value = otro  # type: ignore[attr-defined]
    assert _llamar(servicio_con_overwrite, tmp_path, servicio_con_overwrite._mods_dir_esperado) == "COMMITTED_FRESH"


def test_sin_overwrite_el_resolver_de_destino_se_consulta_y_se_registra(
    servicio: SynthesisPipelineService, resolver: object, tmp_path: pathlib.Path
) -> None:
    """Rama ``mods``: el valor que fija el destino es el MISMO que compara el guard."""
    mods = tmp_path / "MO2" / "mods"
    mods.mkdir(parents=True, exist_ok=True)
    resolver.get_mo2_mods_path_para_destino.return_value = mods  # type: ignore[attr-defined]
    runner = servicio._ensure_synthesis_runner()

    assert servicio._mods_dir_esperado == mods
    assert runner._config.output_path.parent == mods
    resolver.get_mo2_mods_path_para_destino.assert_called()  # type: ignore[attr-defined]


def test_sin_overwrite_un_mod_directory_irresoluble_sigue_fallando_cerrado(
    servicio: SynthesisPipelineService, resolver: object
) -> None:
    """La rama que SÍ depende de ``mods_dir`` conserva el fail-closed de siempre."""
    resolver.get_mo2_mods_path_para_destino.side_effect = RuntimeError("mod_directory irresoluble")  # type: ignore[attr-defined]
    with pytest.raises(RuntimeError, match="irresoluble"):
        servicio._ensure_synthesis_runner()


# ---------------------------------------------------------------------------
# CodeRabbit #1183: en brokered el destino y el valor esperado son UNA observación
# ---------------------------------------------------------------------------


def test_brokered_usa_una_sola_observacion_de_mods_dir(resolver: object, tmp_path: pathlib.Path) -> None:
    """Brokered pide ``mods_dir`` para el destino administrado y para el runner. Si
    entre ambas consultas el ``mod_directory`` cambiaba (A → B), el destino quedaba
    bajo A y el valor esperado era B: el guard bajo lock comparaba B con B y no veía
    nada. La primera observación es la que arma el destino y es la que se compara."""
    from unittest.mock import MagicMock

    a = tmp_path / "A" / "mods"
    b = tmp_path / "B" / "mods"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    resolver.get_mo2_mods_path_para_destino.side_effect = [a, b, b]  # type: ignore[attr-defined]
    exe = tmp_path / "cli" / "Synthesis.Bethesda.CLI.exe"  # brokered exige la CLI, no la GUI WPF
    exe.parent.mkdir()
    exe.write_bytes(b"MZ")
    resolver.get_synthesis_exe.return_value = exe  # type: ignore[attr-defined]
    servicio = SynthesisPipelineService(
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        journal=MagicMock(),
        path_resolver=resolver,
        event_bus=MagicMock(),
        vfs_broker=MagicMock(),
        instance_id="portable-main",
        synthesis_backend="brokered",
    )

    runner = servicio._ensure_synthesis_runner()

    assert servicio._mods_dir_esperado == a
    assert runner._config.output_path.parent == a
    assert resolver.get_mo2_mods_path_para_destino.call_count == 1  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Raíz EFECTIVA (CodeRabbit #1183): sin ``mods_dir`` el runner escribe bajo
# ``<MO2>/mods``; los dos lados se comparan con ese mismo fallback.
# ---------------------------------------------------------------------------


def test_default_implicito_y_explicito_de_la_misma_carpeta_no_es_falso_stale(
    servicio: SynthesisPipelineService, resolver: object, tmp_path: pathlib.Path
) -> None:
    """Al construir no había ``mods_dir`` (default ``<MO2>/mods``); bajo el lock se declara ESA carpeta."""
    resolver.get_mo2_mods_path_para_destino.return_value = None  # type: ignore[attr-defined]
    servicio._ensure_synthesis_runner()
    esperado = servicio._mods_dir_esperado
    assert esperado is None

    mods = tmp_path / "MO2" / "mods"
    mods.mkdir(parents=True, exist_ok=True)
    resolver.get_mo2_mods_path_para_destino.return_value = mods  # type: ignore[attr-defined]
    assert _llamar(servicio, tmp_path, esperado) == "COMMITTED_FRESH"


def test_default_implicito_y_otra_carpeta_explicita_es_stale(
    servicio: SynthesisPipelineService, resolver: object, tmp_path: pathlib.Path
) -> None:
    resolver.get_mo2_mods_path_para_destino.return_value = None  # type: ignore[attr-defined]
    servicio._ensure_synthesis_runner()
    esperado = servicio._mods_dir_esperado

    otra = tmp_path / "MO2" / "MisMods"
    otra.mkdir(parents=True, exist_ok=True)
    resolver.get_mo2_mods_path_para_destino.return_value = otra  # type: ignore[attr-defined]
    assert _llamar(servicio, tmp_path, esperado) == "STALE"
