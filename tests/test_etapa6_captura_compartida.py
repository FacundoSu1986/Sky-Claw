"""D4: la etapa 6 se evalúa sobre la MISMA foto del perfil que el llamador ya tomó.

La propiedad, dicha como mecanismo: *la frescura de la etapa 6 sólo es coherente con la de las
etapas que la acompañan si TODOS los llamadores de ``evaluar_etapa6`` le pasan la captura con la
que evaluaron lo demás*. Antes, ``evaluar_etapa6`` leía el perfil por su cuenta: el verificador de
la etapa 9 evaluaba 7 y 8 sobre una foto y la 6 sobre otra, y ``_readiness_etapa6`` de Synthesis
derivaba los nombres de salida de una lectura y evaluaba el recibo con otra. Un cambio del perfil
entre ambas lecturas no se detectaba.

Ahora ``captura`` es obligatoria: es la única foto con la que se evalúa la etapa 6, y la relectura
final de estabilidad la compara contra el disco. Un perfil que cambió desde que el llamador sacó la
foto da ``STALE``.

Anclas por enumeración, no por muestreo:

* por AST, el conjunto de llamadores productivos está congelado por igualdad y cada uno pasa
  ``captura=`` como una variable ya capturada (nunca ``capturar_perfil(...)`` en línea);
* el escenario TOCTOU real (perfil A al capturar, B coincidente con el recibo después) se corre
  para CADA llamador del censo.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from sky_claw.local.tools import stage_readiness
from sky_claw.local.tools.etapa6_testigos import AlmacenJSON, clave_de_testigo
from sky_claw.local.tools.stage_readiness import StageReadinessState, capturar_perfil, evaluar_etapa6
from sky_claw.local.tools.synthesis_service import SynthesisPipelineService
from sky_claw.local.tools.wrye_bash_asistida import TestigoPrevio, huella_de_contexto
from sky_claw.local.tools.wrye_bash_service import _verificar_con_almacen
from sky_claw.local.validators.etapas_previas_lods import DEPENDENCIA_ETAPA_6, verificar_etapas_previas_de_lods

# Fixtures del servicio de Synthesis (mismo journal y recibo real que su suite).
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

RAIZ = pathlib.Path(__file__).resolve().parents[1]
BASHED = "Bashed Patch, 0.esp"
FRESH = StageReadinessState.COMMITTED_FRESH
STALE = StageReadinessState.STALE

#: Estado B del perfil: el que coincide con el recibo de la etapa 6.
_PLUGINS_DEL_RECIBO = b"*Skyrim.esm\n*" + BASHED.encode() + b"\n"
#: Estado A: un mod más. Es lo que el llamador fotografió antes del cambio.
_PLUGINS_CON_OTRO_MOD = _PLUGINS_DEL_RECIBO + b"*Otro.esp\n"


def _mutar_tras_la_primera_captura(
    monkeypatch: pytest.MonkeyPatch, plugins: pathlib.Path, nuevo: bytes
) -> list[pathlib.Path]:
    """Primera captura: la foto del llamador (A). Justo después el perfil pasa a B."""
    real = stage_readiness.capturar_perfil
    llamadas: list[pathlib.Path] = []

    def capturar(perfil: pathlib.Path) -> dict[str, bytes | None]:
        llamadas.append(perfil)
        foto = real(perfil)
        if len(llamadas) == 1:
            plugins.write_bytes(nuevo)
        return foto

    monkeypatch.setattr(stage_readiness, "capturar_perfil", capturar)
    return llamadas


# ---------------------------------------------------------------------------
# 1. Censo AST de los llamadores productivos
# ---------------------------------------------------------------------------


def _llamadores_productivos() -> dict[tuple[str, str], list[ast.Call]]:
    llamadores: dict[tuple[str, str], list[ast.Call]] = {}
    for archivo in sorted((RAIZ / "sky_claw").rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for funcion in ast.walk(arbol):
            if not isinstance(funcion, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for nodo in ast.walk(funcion):
                if not isinstance(nodo, ast.Call):
                    continue
                nombre = (
                    nodo.func.id
                    if isinstance(nodo.func, ast.Name)
                    else nodo.func.attr
                    if isinstance(nodo.func, ast.Attribute)
                    else None
                )
                if nombre == "evaluar_etapa6":
                    llamadores.setdefault((archivo.stem, funcion.name), []).append(nodo)
    return llamadores


def test_el_censo_de_llamadores_de_evaluar_etapa6_esta_congelado() -> None:
    """Un llamador nuevo rompe el ancla hasta que se decide de dónde saca su captura."""
    assert set(_llamadores_productivos()) == {
        ("etapas_previas_lods", "verificar_etapas_previas_de_lods"),
        ("synthesis_service", "_readiness_etapa6"),
    }


@pytest.mark.parametrize(
    "llamador",
    [
        ("etapas_previas_lods", "verificar_etapas_previas_de_lods"),
        ("synthesis_service", "_readiness_etapa6"),
    ],
    ids=lambda llamador: llamador[0],
)
def test_cada_llamador_pasa_la_captura_ya_tomada(llamador: tuple[str, str]) -> None:
    llamadas = _llamadores_productivos()[llamador]
    assert len(llamadas) == 1
    argumentos = {kw.arg: kw.value for kw in llamadas[0].keywords}
    assert "captura" in argumentos, f"{llamador} no pasa captura= a evaluar_etapa6"
    assert isinstance(argumentos["captura"], ast.Name), (
        "la captura tiene que ser la foto ya tomada, no una lectura nueva"
    )


def test_toda_referencia_a_evaluar_etapa6_es_una_llamada_directa() -> None:
    """El censo cuenta llamadas: un ``partial``/``to_thread``/alias o una llamada a nivel de módulo lo esquivaría.

    Por eso se exige que CADA aparición de ``evaluar_etapa6`` en ``sky_claw/`` (salvo su ``def`` y los
    imports) sea el ``func`` de una llamada dentro de una función: así no hay un tercer camino sin censar.
    """
    fugas: list[str] = []
    for archivo in sorted((RAIZ / "sky_claw").rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        llamadas_en_funciones = {
            id(nodo.func)
            for funcion in ast.walk(arbol)
            if isinstance(funcion, (ast.FunctionDef, ast.AsyncFunctionDef))
            for nodo in ast.walk(funcion)
            if isinstance(nodo, ast.Call)
        }
        for nodo in ast.walk(arbol):
            es_referencia = (isinstance(nodo, ast.Name) and nodo.id == "evaluar_etapa6") or (
                isinstance(nodo, ast.Attribute) and nodo.attr == "evaluar_etapa6"
            )
            if es_referencia and id(nodo) not in llamadas_en_funciones:
                fugas.append(f"{archivo.relative_to(RAIZ).as_posix()}:{nodo.lineno}")
    assert not fugas, f"referencias a evaluar_etapa6 que el censo no ve: {fugas}"


def test_la_captura_es_obligatoria_y_solo_por_nombre() -> None:
    import inspect

    parametro = inspect.signature(evaluar_etapa6).parameters["captura"]
    assert parametro.kind is inspect.Parameter.KEYWORD_ONLY
    assert parametro.default is inspect.Parameter.empty


# ---------------------------------------------------------------------------
# 2. Escenario TOCTOU, para cada llamador del censo
# ---------------------------------------------------------------------------


def _perfil_de_lods(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    """Perfil MO2 real con recibo CAS vigente para ``_PLUGINS_DEL_RECIBO``."""
    mo2 = tmp_path / "MO2"
    perfil = mo2 / "profiles" / "Default"
    perfil.mkdir(parents=True)
    (perfil / "plugins.txt").write_bytes(_PLUGINS_DEL_RECIBO)
    (perfil / "loadorder.txt").write_bytes(b"Skyrim.esm\n")
    (perfil / "modlist.txt").write_bytes(b"+Base\n")
    (mo2 / "overwrite").mkdir()
    (mo2 / "mods").mkdir()
    game = tmp_path / "game"
    (game / "Data").mkdir(parents=True)
    parche = game / "Data" / BASHED
    parche.write_bytes(b"parche ganador")
    almacen = AlmacenJSON(tmp_path / "estado" / "etapa6_testigos.json")
    plugins = perfil / "plugins.txt"
    clave = clave_de_testigo(plugins_txt=plugins, destino_data=parche)
    almacen.guardar(clave, TestigoPrevio(existia=False, sha256=None), huella_contexto=huella_de_contexto(plugins))
    _verificar_con_almacen(
        artefacto=parche, plugins_txt=plugins, destino_data=parche, testigo_previo=None, almacen=almacen
    )
    return {"perfil": perfil, "mo2": mo2, "game": game, "plugins": plugins, "almacen": almacen.ruta}


def _estado6_de_lods(rutas: dict[str, pathlib.Path]) -> StageReadinessState:
    mo2 = rutas["mo2"]
    evidencia = verificar_etapas_previas_de_lods(
        plugins_txt=rutas["plugins"],
        modlist_txt=rutas["perfil"] / "modlist.txt",
        mods_dir=mo2 / "mods",
        overwrite_dir=mo2 / "overwrite",
        perfil=rutas["perfil"],
        game=rutas["game"],
        mo2=mo2,
        almacen=AlmacenJSON(rutas["almacen"]),
        plugins_de_synthesis=("Synthesis.esp",),
    )
    return evidencia.estado_de(DEPENDENCIA_ETAPA_6)


def test_lods_sin_cambios_la_etapa6_es_fresca(tmp_path: pathlib.Path) -> None:
    """Línea de base: sin mutación, el escenario acredita la etapa 6."""
    assert _estado6_de_lods(_perfil_de_lods(tmp_path)) is FRESH


def test_lods_perfil_cambiado_tras_la_captura_deja_la_etapa6_stale(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Las etapas 7 y 8 se evaluaron sobre A; la 6 no puede acreditarse sobre B."""
    rutas = _perfil_de_lods(tmp_path)
    rutas["plugins"].write_bytes(_PLUGINS_CON_OTRO_MOD)
    llamadas = _mutar_tras_la_primera_captura(monkeypatch, rutas["plugins"], _PLUGINS_DEL_RECIBO)

    assert _estado6_de_lods(rutas) is STALE
    assert llamadas, "el escenario no capturó el perfil"


def _readiness_de_synthesis(servicio: SynthesisPipelineService, tmp_path: pathlib.Path) -> str:
    return servicio._readiness_etapa6(
        ("Synthesis.esp",), ("Synthesis",), "Default", tmp_path / "MO2", tmp_path / "Skyrim"
    )


def test_synthesis_sin_cambios_la_etapa6_es_fresca(
    synthesis_service: SynthesisPipelineService,  # noqa: F811
    tmp_path: pathlib.Path,
) -> None:
    assert _readiness_de_synthesis(synthesis_service, tmp_path) == FRESH.value


def test_synthesis_perfil_cambiado_tras_la_captura_deja_la_etapa6_stale(
    synthesis_service: SynthesisPipelineService,  # noqa: F811
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Los nombres de salida salieron de A; el recibo no puede acreditarse sobre B."""
    plugins = tmp_path / "MO2" / "profiles" / "Default" / "plugins.txt"
    original = plugins.read_bytes()
    plugins.write_bytes(original + b"*Otro.esp\n")
    llamadas = _mutar_tras_la_primera_captura(monkeypatch, plugins, original)

    assert _readiness_de_synthesis(synthesis_service, tmp_path) == STALE.value
    assert llamadas, "el escenario no capturó el perfil"


@pytest.mark.parametrize("error", [OSError("enlace inseguro"), ValueError("captura incompleta")])
def test_synthesis_falla_cerrado_si_su_captura_falla(
    synthesis_service: SynthesisPipelineService,  # noqa: F811
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    """La única lectura de Synthesis vive dentro del ``try``: una foto imposible es ``STALE``."""

    def fallar(_perfil: pathlib.Path) -> dict[str, bytes | None]:
        raise error

    monkeypatch.setattr(stage_readiness, "capturar_perfil", fallar)
    assert _readiness_de_synthesis(synthesis_service, tmp_path) == STALE.value


# ---------------------------------------------------------------------------
# 3. ``evaluar_etapa6`` lee el perfil una sola vez y no acepta una foto inválida
# ---------------------------------------------------------------------------


def _evaluar(rutas: dict[str, pathlib.Path], captura: object) -> StageReadinessState:
    return evaluar_etapa6(
        perfil=rutas["perfil"],
        game=rutas["game"],
        mo2=rutas["mo2"],
        mods_dir=rutas["mo2"] / "mods",
        outputs_plugins=("Synthesis.esp",),
        almacen=AlmacenJSON(rutas["almacen"]),
        captura=captura,  # type: ignore[arg-type]
    )


def test_evaluar_etapa6_solo_relee_el_perfil_para_la_estabilidad(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rutas = _perfil_de_lods(tmp_path)
    captura = capturar_perfil(rutas["perfil"])
    real = stage_readiness.capturar_perfil
    llamadas: list[pathlib.Path] = []

    def contar(perfil: pathlib.Path) -> dict[str, bytes | None]:
        llamadas.append(perfil)
        return real(perfil)

    monkeypatch.setattr(stage_readiness, "capturar_perfil", contar)
    assert _evaluar(rutas, captura) is FRESH
    assert llamadas == [rutas["perfil"]]


def _captura_de_otro_perfil(rutas: dict[str, pathlib.Path]) -> dict[str, bytes | None]:
    otro = rutas["perfil"].parent / "Otro"
    otro.mkdir()
    (otro / "plugins.txt").write_bytes(_PLUGINS_CON_OTRO_MOD)
    (otro / "modlist.txt").write_bytes(b"+Base\n")
    return capturar_perfil(otro)


@pytest.mark.parametrize(
    "construir",
    [
        pytest.param(lambda _rutas: {}, id="vacia"),
        pytest.param(
            lambda _rutas: {"plugins.txt": None, "loadorder.txt": None, "modlist.txt": None}, id="plugins_ausente"
        ),
        pytest.param(lambda _rutas: {"plugins.txt": _PLUGINS_DEL_RECIBO}, id="incompleta"),
        pytest.param(lambda _rutas: None, id="no_es_captura"),
        pytest.param(_captura_de_otro_perfil, id="de_otro_perfil"),
    ],
)
def test_una_captura_invalida_o_ajena_es_stale(tmp_path: pathlib.Path, construir) -> None:
    rutas = _perfil_de_lods(tmp_path)
    assert _evaluar(rutas, construir(rutas)) is STALE


def test_la_captura_del_llamador_no_se_muta(tmp_path: pathlib.Path) -> None:
    """El llamador sigue usando su foto para las otras etapas: evaluar la 6 no puede alterarla."""
    rutas = _perfil_de_lods(tmp_path)
    captura = capturar_perfil(rutas["perfil"])
    copia = dict(captura)
    assert _evaluar(rutas, captura) is FRESH
    assert captura == copia
