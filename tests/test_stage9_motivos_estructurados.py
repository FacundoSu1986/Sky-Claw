"""P1-C / Etapa 9: el estado de cada dependencia sale de MOTIVOS TIPADOS, nunca del texto.

La propiedad, dicha como mecanismo: *el estado publicado de una dependencia de la etapa 9 se
deriva de los códigos de motivo que la nombran; la redacción en español es presentación y
cambiarla no puede reclasificar nada*. Antes, las superficies recibían la tupla ``faltantes``
y reconstruían el estado buscando ``"etapa N"`` y marcadores como ``"STALE"`` en el texto: un
motivo sin marcador degradaba ``STALE`` a ``MISSING`` (el caso real: raíces presentes, recibo
vigente y Bashed Patch deshabilitado).

Anclas por enumeración, no por muestreo:

* la tabla código → (dependencias, estados admitidos) está congelada por igualdad literal;
* cada código del enum tiene su escenario REAL (perfil montado en ``tmp_path``) y el conjunto
  de escenarios es igual al enum: un código nuevo sin escenario rompe el test;
* reescribir los textos de los motivos deja los estados intactos;
* por AST, ningún módulo de la etapa 9 compara un literal de texto con ``in`` y las primitivas
  que deducían desde texto no existen más en ``sky_claw/``.
"""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import inspect
import pathlib
from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.local.tools import stage_readiness
from sky_claw.local.tools.etapa6_testigos import AlmacenJSON, clave_de_testigo
from sky_claw.local.tools.stage_readiness import StageReadinessState
from sky_claw.local.tools.wrye_bash_asistida import TestigoPrevio, huella_de_contexto
from sky_claw.local.tools.wrye_bash_service import _verificar_con_almacen
from sky_claw.local.validators import etapas_previas_lods
from sky_claw.local.validators.etapas_previas_lods import (
    CLASIFICACION_DE_MOTIVOS,
    DEPENDENCIA_ETAPA_6,
    DEPENDENCIA_ETAPA_7,
    DEPENDENCIA_ETAPA_8,
    DEPENDENCIAS_ETAPA_9,
    CodigoDeMotivo,
    EvidenciaDeEtapasPrevias,
    MotivoDeEtapaPrevia,
    _plugins_habilitados_de_bytes,
    _plugins_habilitados_ordenados,
    evidencia_de_etapas_previas,
    evidencia_desde_motivos,
    verificar_etapas_previas_de_lods,
)
from tests._perfil_mo2_sintetico import sembrar_synthesis

RAIZ = pathlib.Path(__file__).resolve().parents[1]
FRESH = StageReadinessState.COMMITTED_FRESH
STALE = StageReadinessState.STALE
MISSING = StageReadinessState.MISSING
BASHED = "Bashed Patch, 0.esp"


# ---------------------------------------------------------------------------
# 1. La tabla de motivos, congelada por igualdad literal
# ---------------------------------------------------------------------------


def test_la_clasificacion_de_motivos_esta_congelada() -> None:
    """Agregar un código, o cambiarle una dependencia o un estado, es una decisión explícita."""
    assert {
        codigo.value: (tuple(sorted(clase.dependencias)), tuple(sorted(e.value for e in clase.estados)))
        for codigo, clase in CLASIFICACION_DE_MOTIVOS.items()
    } == {
        "PLUGINS_TXT_ILEGIBLE": (("6", "7"), ("STALE",)),
        "CAPTURA_DE_PERFIL_FALLIDA": (("6", "7", "8"), ("STALE",)),
        "BASHED_PATCH_NO_HABILITADO": (("6",), ("MISSING", "STALE")),
        "ETAPA6_SIN_FRESCURA": (("6",), ("MISSING", "STALE")),
        "SYNTHESIS_NO_HABILITADO": (("7",), ("MISSING",)),
        "SYNTHESIS_SALIDA_NO_VERIFICABLE": (("7",), ("MISSING", "STALE")),
        "SYNTHESIS_V2_NO_VERIFICABLE": (("7",), ("STALE",)),
        "SPLITS_NO_CONTIGUOS": (("7",), ("STALE",)),
        "SPLITS_DESORDENADOS": (("7",), ("STALE",)),
        "ORDEN_DE_GRUPOS": (("7",), ("STALE",)),
        "MODLIST_CAPTURADA_INVALIDA": (("8",), ("STALE",)),
        "GRASS_CACHE_NO_VISIBLE": (("8",), ("MISSING",)),
        "VERIFICACION_FALLIDA": (("6", "7", "8"), ("STALE",)),
        "RAIZ_FALTANTE_ETAPA6": (("6",), ("STALE",)),
    }
    assert set(CLASIFICACION_DE_MOTIVOS) == set(CodigoDeMotivo)


@pytest.mark.parametrize(
    ("codigo", "dependencias", "estado"),
    [
        (CodigoDeMotivo.GRASS_CACHE_NO_VISIBLE, (DEPENDENCIA_ETAPA_8,), STALE),  # estado no admitido
        (CodigoDeMotivo.GRASS_CACHE_NO_VISIBLE, (DEPENDENCIA_ETAPA_6,), MISSING),  # dependencia ajena
        (CodigoDeMotivo.GRASS_CACHE_NO_VISIBLE, (), MISSING),  # sin dependencia
        (CodigoDeMotivo.GRASS_CACHE_NO_VISIBLE, (DEPENDENCIA_ETAPA_8,), FRESH),  # un motivo nunca es fresco
    ],
)
def test_un_motivo_fuera_de_su_clasificacion_no_se_puede_construir(
    codigo: CodigoDeMotivo, dependencias: tuple[str, ...], estado: StageReadinessState
) -> None:
    with pytest.raises(ValueError):
        MotivoDeEtapaPrevia(codigo=codigo, dependencias=dependencias, estado=estado, texto="x")


def test_un_motivo_sin_texto_no_se_puede_construir() -> None:
    with pytest.raises(ValueError):
        MotivoDeEtapaPrevia(
            codigo=CodigoDeMotivo.GRASS_CACHE_NO_VISIBLE,
            dependencias=(DEPENDENCIA_ETAPA_8,),
            estado=MISSING,
            texto="",
        )


def test_la_evidencia_no_acepta_faltantes_que_no_sean_los_textos_de_sus_motivos() -> None:
    motivo = MotivoDeEtapaPrevia(
        codigo=CodigoDeMotivo.GRASS_CACHE_NO_VISIBLE, dependencias=("8",), estado=MISSING, texto="sin grass"
    )
    with pytest.raises(ValueError):
        EvidenciaDeEtapasPrevias(faltantes=("otro texto",), motivos=(motivo,))


# ---------------------------------------------------------------------------
# 2. Un escenario REAL por código (enumeración cerrada)
# ---------------------------------------------------------------------------


def _perfil(
    tmp_path: pathlib.Path,
    *,
    plugins: bytes,
    modlist: bytes = b"+Base\n",
    grass: bool = True,
) -> dict[str, pathlib.Path]:
    mo2 = tmp_path / "MO2"
    perfil = mo2 / "profiles" / "Default"
    perfil.mkdir(parents=True)
    (perfil / "plugins.txt").write_bytes(plugins)
    (perfil / "loadorder.txt").write_bytes(b"Skyrim.esm\n")
    (perfil / "modlist.txt").write_bytes(modlist)
    overwrite = mo2 / "overwrite"
    overwrite.mkdir()
    sembrar_synthesis(overwrite)
    if grass:
        (overwrite / "Grass").mkdir()
        (overwrite / "Grass" / "Tamrielx0001y0002.cgid").write_bytes(b"cgid")
    (mo2 / "mods").mkdir()
    return {
        "perfil": perfil,
        "mo2": mo2,
        "plugins_txt": perfil / "plugins.txt",
        "modlist_txt": perfil / "modlist.txt",
        "mods_dir": mo2 / "mods",
        "overwrite_dir": overwrite,
    }


def _legado(rutas: dict[str, pathlib.Path]) -> dict[str, pathlib.Path]:
    return {k: rutas[k] for k in ("plugins_txt", "modlist_txt", "mods_dir", "overwrite_dir")}


def _sembrar_recibo(rutas: dict[str, pathlib.Path], tmp_path: pathlib.Path) -> AlmacenJSON:
    """Recibo CAS real de la etapa 6 para el ``plugins.txt`` del perfil y un parche ganador en ``Data``."""
    game = tmp_path / "game"
    (game / "Data").mkdir(parents=True)
    rutas["game"] = game
    parche = game / "Data" / BASHED
    parche.write_bytes(b"parche ganador")
    almacen = AlmacenJSON(tmp_path / "estado" / "etapa6_testigos.json")
    clave = clave_de_testigo(plugins_txt=rutas["plugins_txt"], destino_data=parche)
    almacen.guardar(
        clave, TestigoPrevio(existia=False, sha256=None), huella_contexto=huella_de_contexto(rutas["plugins_txt"])
    )
    _verificar_con_almacen(
        artefacto=parche, plugins_txt=rutas["plugins_txt"], destino_data=parche, testigo_previo=None, almacen=almacen
    )
    return almacen


_COMPLETO = b"*Skyrim.esm\n*" + BASHED.encode() + b"\n*Synthesis.esp\n"


def _con_raices(
    rutas: dict[str, pathlib.Path], tmp_path: pathlib.Path, almacen: object | None = None
) -> EvidenciaDeEtapasPrevias:
    game = rutas.get("game", tmp_path / "game")
    game.mkdir(parents=True, exist_ok=True)
    return verificar_etapas_previas_de_lods(
        **_legado(rutas),
        perfil=rutas["perfil"],
        game=game,
        mo2=rutas["mo2"],
        almacen=almacen if almacen is not None else AlmacenJSON(tmp_path / "estado" / "vacio.json"),
        plugins_de_synthesis=("Synthesis.esp",),
    )


Escenario = Callable[[pathlib.Path, pytest.MonkeyPatch], EvidenciaDeEtapasPrevias | Awaitable[EvidenciaDeEtapasPrevias]]


def _bashed_patch_deshabilitado(tmp: pathlib.Path, _mp: pytest.MonkeyPatch) -> EvidenciaDeEtapasPrevias:
    rutas = _perfil(tmp, plugins=b"*Skyrim.esm\n*Synthesis.esp\n")
    return verificar_etapas_previas_de_lods(**_legado(rutas))


def _etapa6_sin_recibo(tmp: pathlib.Path, _mp: pytest.MonkeyPatch) -> EvidenciaDeEtapasPrevias:
    return _con_raices(_perfil(tmp, plugins=_COMPLETO), tmp)


def _synthesis_deshabilitado(tmp: pathlib.Path, _mp: pytest.MonkeyPatch) -> EvidenciaDeEtapasPrevias:
    rutas = _perfil(tmp, plugins=b"*Skyrim.esm\n*" + BASHED.encode() + b"\n")
    return verificar_etapas_previas_de_lods(**_legado(rutas))


def _v2_no_verificable(tmp: pathlib.Path, _mp: pytest.MonkeyPatch) -> EvidenciaDeEtapasPrevias:
    rutas = _perfil(tmp, plugins=_COMPLETO)
    return verificar_etapas_previas_de_lods(**_legado(rutas), plugins_de_synthesis=())


def _splits_no_contiguos(tmp: pathlib.Path, _mp: pytest.MonkeyPatch) -> EvidenciaDeEtapasPrevias:
    rutas = _perfil(tmp, plugins=b"*" + BASHED.encode() + b"\n*Synthesis.esp\n*Otro.esp\n*Synthesis_2.esp\n")
    return verificar_etapas_previas_de_lods(**_legado(rutas), plugins_de_synthesis=("Synthesis.esp", "Synthesis_2.esp"))


def _splits_desordenados(tmp: pathlib.Path, _mp: pytest.MonkeyPatch) -> EvidenciaDeEtapasPrevias:
    rutas = _perfil(tmp, plugins=b"*" + BASHED.encode() + b"\n*Synthesis_2.esp\n*Synthesis.esp\n")
    return verificar_etapas_previas_de_lods(**_legado(rutas), plugins_de_synthesis=("Synthesis.esp", "Synthesis_2.esp"))


def _orden_de_grupos(tmp: pathlib.Path, _mp: pytest.MonkeyPatch) -> EvidenciaDeEtapasPrevias:
    rutas = _perfil(tmp, plugins=b"*" + BASHED.encode() + b"\n*GroupB.esp\n*GroupA.esp\n")
    return verificar_etapas_previas_de_lods(**_legado(rutas), plugins_de_synthesis=("GroupA.esp", "GroupB.esp"))


def _plugins_ilegible(tmp: pathlib.Path, _mp: pytest.MonkeyPatch) -> EvidenciaDeEtapasPrevias:
    rutas = _perfil(tmp, plugins=b"*" + BASHED.encode() + b"\n\x81\x28\n*Synthesis.esp\n")
    return verificar_etapas_previas_de_lods(**_legado(rutas))


def _captura_fallida(tmp: pathlib.Path, mp: pytest.MonkeyPatch) -> EvidenciaDeEtapasPrevias:
    rutas = _perfil(tmp, plugins=_COMPLETO)

    def fallar(_perfil: pathlib.Path) -> dict[str, bytes | None]:
        raise OSError("disco no disponible")

    mp.setattr(stage_readiness, "capturar_perfil", fallar)
    return _con_raices(rutas, tmp)


def _synthesis_sin_archivo(tmp: pathlib.Path, _mp: pytest.MonkeyPatch) -> EvidenciaDeEtapasPrevias:
    rutas = _perfil(tmp, plugins=_COMPLETO)
    almacen = _sembrar_recibo(rutas, tmp)
    (rutas["overwrite_dir"] / "Synthesis.esp").unlink()
    return _con_raices(rutas, tmp, almacen)


def _modlist_capturada_invalida(tmp: pathlib.Path, _mp: pytest.MonkeyPatch) -> EvidenciaDeEtapasPrevias:
    rutas = _perfil(tmp, plugins=_COMPLETO, modlist=b"linea-sin-prefijo\n")
    return _con_raices(rutas, tmp)


def _sin_grass(tmp: pathlib.Path, _mp: pytest.MonkeyPatch) -> EvidenciaDeEtapasPrevias:
    rutas = _perfil(tmp, plugins=_COMPLETO, grass=False)
    return verificar_etapas_previas_de_lods(**_legado(rutas))


def _raiz_faltante(tmp: pathlib.Path, _mp: pytest.MonkeyPatch) -> EvidenciaDeEtapasPrevias:
    rutas = _perfil(tmp, plugins=_COMPLETO)
    return verificar_etapas_previas_de_lods(
        **_legado(rutas), perfil=rutas["perfil"], mo2=rutas["mo2"], plugins_de_synthesis=("Synthesis.esp",)
    )


async def _verificacion_fallida(_tmp: pathlib.Path, _mp: pytest.MonkeyPatch) -> EvidenciaDeEtapasPrevias:
    def explota() -> EvidenciaDeEtapasPrevias:
        raise RuntimeError("metadata rota")

    return await evidencia_de_etapas_previas(explota)


#: código → (escenario real, estado esperado por dependencia de la etapa 9).
ESCENARIOS: dict[CodigoDeMotivo, tuple[Escenario, dict[str, StageReadinessState]]] = {
    CodigoDeMotivo.BASHED_PATCH_NO_HABILITADO: (_bashed_patch_deshabilitado, {"6": MISSING, "7": FRESH, "8": FRESH}),
    CodigoDeMotivo.ETAPA6_SIN_FRESCURA: (_etapa6_sin_recibo, {"6": MISSING, "7": FRESH, "8": FRESH}),
    CodigoDeMotivo.SYNTHESIS_NO_HABILITADO: (_synthesis_deshabilitado, {"6": FRESH, "7": MISSING, "8": FRESH}),
    CodigoDeMotivo.SYNTHESIS_SALIDA_NO_VERIFICABLE: (_synthesis_sin_archivo, {"6": FRESH, "7": MISSING, "8": FRESH}),
    CodigoDeMotivo.SYNTHESIS_V2_NO_VERIFICABLE: (_v2_no_verificable, {"6": FRESH, "7": STALE, "8": FRESH}),
    CodigoDeMotivo.SPLITS_NO_CONTIGUOS: (_splits_no_contiguos, {"6": FRESH, "7": STALE, "8": FRESH}),
    CodigoDeMotivo.SPLITS_DESORDENADOS: (_splits_desordenados, {"6": FRESH, "7": STALE, "8": FRESH}),
    CodigoDeMotivo.ORDEN_DE_GRUPOS: (_orden_de_grupos, {"6": FRESH, "7": STALE, "8": FRESH}),
    CodigoDeMotivo.PLUGINS_TXT_ILEGIBLE: (_plugins_ilegible, {"6": STALE, "7": STALE, "8": FRESH}),
    CodigoDeMotivo.CAPTURA_DE_PERFIL_FALLIDA: (_captura_fallida, {"6": STALE, "7": STALE, "8": STALE}),
    CodigoDeMotivo.MODLIST_CAPTURADA_INVALIDA: (_modlist_capturada_invalida, {"6": MISSING, "7": STALE, "8": STALE}),
    CodigoDeMotivo.GRASS_CACHE_NO_VISIBLE: (_sin_grass, {"6": FRESH, "7": FRESH, "8": MISSING}),
    CodigoDeMotivo.VERIFICACION_FALLIDA: (_verificacion_fallida, {"6": STALE, "7": STALE, "8": STALE}),
    CodigoDeMotivo.RAIZ_FALTANTE_ETAPA6: (_raiz_faltante, {"6": STALE, "7": FRESH, "8": FRESH}),
}


def test_cada_codigo_de_motivo_tiene_su_escenario_real() -> None:
    """Igualdad, no muestreo: un código nuevo sin escenario rompe el ancla."""
    assert set(ESCENARIOS) == set(CodigoDeMotivo)


async def _correr(escenario: Escenario, tmp_path: pathlib.Path, mp: pytest.MonkeyPatch) -> EvidenciaDeEtapasPrevias:
    resultado = escenario(tmp_path, mp)
    if inspect.isawaitable(resultado):
        resultado = await resultado
    assert isinstance(resultado, EvidenciaDeEtapasPrevias)
    return resultado


@pytest.mark.parametrize("codigo", sorted(ESCENARIOS, key=lambda c: c.value), ids=lambda c: c.value)
async def test_el_escenario_emite_su_codigo_y_los_estados_salen_de_los_motivos(
    codigo: CodigoDeMotivo, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    escenario, esperado = ESCENARIOS[codigo]
    evidencia = await _correr(escenario, tmp_path, monkeypatch)

    assert codigo in {m.codigo for m in evidencia.motivos}, [m.codigo for m in evidencia.motivos]
    assert {dep: evidencia.estados[dep] for dep in DEPENDENCIAS_ETAPA_9} == esperado
    # ``faltantes`` es exactamente la presentación de los motivos, en el mismo orden.
    assert evidencia.faltantes == tuple(m.texto for m in evidencia.motivos)
    # Y el mapa es el que se deriva de los motivos: no hay un segundo camino que decida.
    assert dict(evidencia.estados) == dict(evidencia_desde_motivos(evidencia.motivos).estados)


@pytest.mark.parametrize("codigo", sorted(ESCENARIOS, key=lambda c: c.value), ids=lambda c: c.value)
async def test_reescribir_el_texto_de_los_motivos_no_reclasifica_nada(
    codigo: CodigoDeMotivo, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La redacción en español es presentación: cambiarla no mueve un solo estado."""
    escenario, _ = ESCENARIOS[codigo]
    evidencia = await _correr(escenario, tmp_path, monkeypatch)
    reescritos = [dataclasses.replace(m, texto=f"texto arbitrario {i}") for i, m in enumerate(evidencia.motivos)]

    assert dict(evidencia_desde_motivos(reescritos).estados) == dict(evidencia.estados)


# ---------------------------------------------------------------------------
# 3. El caso real que el parser textual degradaba (Fase 0)
# ---------------------------------------------------------------------------


def test_raices_recibo_vigente_y_bashed_patch_deshabilitado_es_stale_tipado(tmp_path: pathlib.Path) -> None:
    """``evaluar_etapa6`` dice STALE; el motivo visible es «no está habilitado» (sin marcador textual).

    El parser por substring lo publicaba MISSING. Con motivos tipados el estado es el del verificador.
    """
    rutas = _perfil(tmp_path, plugins=_COMPLETO)
    almacen = _sembrar_recibo(rutas, tmp_path)
    rutas["plugins_txt"].write_bytes(b"*Skyrim.esm\n" + BASHED.encode() + b"\n*Synthesis.esp\n")

    evidencia = _con_raices(rutas, tmp_path, almacen)

    (motivo,) = [m for m in evidencia.motivos if DEPENDENCIA_ETAPA_6 in m.dependencias]
    assert motivo.codigo is CodigoDeMotivo.BASHED_PATCH_NO_HABILITADO
    assert "STALE" not in motivo.texto, "el caso solo prueba algo si el texto no trae el marcador"
    assert evidencia.estados[DEPENDENCIA_ETAPA_6] is STALE


async def test_la_superficie_publica_stale_en_el_caso_real(tmp_path: pathlib.Path) -> None:
    from sky_claw.app.orchestrator.tool_strategies.generate_lods import GenerateLodsStrategy
    from sky_claw.local.tools.dyndolod_runner import PreflightDeBackend

    rutas = _perfil(tmp_path, plugins=_COMPLETO)
    almacen = _sembrar_recibo(rutas, tmp_path)
    rutas["plugins_txt"].write_bytes(b"*Skyrim.esm\n" + BASHED.encode() + b"\n*Synthesis.esp\n")
    evidencia = _con_raices(rutas, tmp_path, almacen)

    servicio = MagicMock()
    servicio.execute = AsyncMock(return_value={"success": True})
    servicio.verificar_backend_listo = AsyncMock(return_value=PreflightDeBackend.ok())
    servicio.verificar_etapas_previas = MagicMock(return_value=evidencia)

    resultado = await GenerateLodsStrategy(servicio).execute({"preset": "Medium", "interaction_mode": "desatendido"})

    assert resultado["estados_etapas_previas"][DEPENDENCIA_ETAPA_6] == "STALE"
    servicio.execute.assert_not_awaited()


# ---------------------------------------------------------------------------
# 4. La compuerta única
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "verificar",
    [
        pytest.param(MagicMock(side_effect=OSError("disco desconectado")), id="lanza"),
        pytest.param(MagicMock(return_value=None), id="devuelve_none"),
        pytest.param(MagicMock(return_value=("etapa 6: falta",)), id="devuelve_tupla_legada"),
    ],
)
async def test_la_compuerta_falla_cerrado_si_no_hay_evidencia_verificable(verificar: MagicMock) -> None:
    """«No lo pude verificar» nunca es «está»: ninguna dependencia queda fresca."""
    evidencia = await evidencia_de_etapas_previas(verificar)

    assert not evidencia.completas()
    assert [m.codigo for m in evidencia.motivos] == [CodigoDeMotivo.VERIFICACION_FALLIDA]
    assert {dep: evidencia.estados[dep] for dep in DEPENDENCIAS_ETAPA_9} == dict.fromkeys(DEPENDENCIAS_ETAPA_9, STALE)
    assert evidencia.faltantes[0].startswith("no se pudieron verificar las etapas previas")


async def test_la_compuerta_conserva_el_mensaje_de_la_excepcion() -> None:
    evidencia = await evidencia_de_etapas_previas(MagicMock(side_effect=OSError("disco desconectado")))
    assert "disco desconectado" in evidencia.faltantes[0]


async def test_la_compuerta_devuelve_la_evidencia_tipada_intacta(tmp_path: pathlib.Path) -> None:
    rutas = _perfil(tmp_path, plugins=b"*" + BASHED.encode() + b"\n")
    real = verificar_etapas_previas_de_lods(**_legado(rutas))

    assert await evidencia_de_etapas_previas(lambda: real) is real


async def test_la_compuerta_propaga_la_cancelacion() -> None:
    with pytest.raises(asyncio.CancelledError):
        await evidencia_de_etapas_previas(MagicMock(side_effect=asyncio.CancelledError()))


# ---------------------------------------------------------------------------
# 5. Anclas AST: nadie deduce estados desde el texto
# ---------------------------------------------------------------------------

#: Los módulos que producen o publican el estado de las dependencias de la etapa 9.
MODULOS_DE_LA_ETAPA9 = (
    "sky_claw/local/validators/etapas_previas_lods.py",
    "sky_claw/app/orchestrator/tool_strategies/generate_lods.py",
    "sky_claw/app/agent/tools/lod_tools.py",
)

#: Las primitivas retiradas: deducían el estado buscando texto en los motivos.
PRIMITIVAS_RETIRADAS = frozenset({"evidencia_tipada_de_faltantes", "_MARCADORES_DE_STALE", "etapas_previas_faltantes"})


@pytest.mark.parametrize("relativa", MODULOS_DE_LA_ETAPA9)
def test_ningun_modulo_de_la_etapa9_busca_un_literal_de_texto_con_in(relativa: str) -> None:
    """``"etapa 6" in motivo`` / ``"STALE" in motivo`` era la forma del defecto: queda prohibida acá."""
    arbol = ast.parse((RAIZ / relativa).read_text(encoding="utf-8"))
    ofensas = [
        f"{relativa}:{nodo.lineno}"
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Compare)
        and any(isinstance(op, ast.In | ast.NotIn) for op in nodo.ops)
        and isinstance(nodo.left, ast.Constant)
        and isinstance(nodo.left.value, str)
    ]
    assert ofensas == []


def test_las_primitivas_que_deducian_desde_texto_no_existen_en_produccion() -> None:
    usos: list[str] = []
    for ruta in sorted((RAIZ / "sky_claw").rglob("*.py")):
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            nombre = (
                nodo.id
                if isinstance(nodo, ast.Name)
                else nodo.attr
                if isinstance(nodo, ast.Attribute)
                else nodo.name
                if isinstance(nodo, ast.FunctionDef | ast.AsyncFunctionDef)
                else None
            )
            if nombre in PRIMITIVAS_RETIRADAS:
                usos.append(f"{ruta.relative_to(RAIZ).as_posix()}:{nodo.lineno}:{nombre}")
    assert usos == []


def test_las_dos_superficies_publican_con_la_misma_funcion() -> None:
    """Un hermano, no dos: el esquema de ``estados_etapas_previas`` lo arma una sola pieza."""
    for relativa in MODULOS_DE_LA_ETAPA9[1:]:
        arbol = ast.parse((RAIZ / relativa).read_text(encoding="utf-8"))
        llamadas = {
            nodo.func.id for nodo in ast.walk(arbol) if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name)
        }
        assert {"evidencia_de_etapas_previas", "estados_para_publicar"} <= llamadas, relativa


# ---------------------------------------------------------------------------
# P1-C L4: con perfil, el load order sale de los BYTES capturados (cero TOCTOU)
# ---------------------------------------------------------------------------

_SIN_SYNTHESIS = b"*Skyrim.esm\n*" + BASHED.encode() + b"\n"


def _con_perfil(rutas: dict[str, pathlib.Path], tmp_path: pathlib.Path, *, raices: bool) -> EvidenciaDeEtapasPrevias:
    """Verificación CON perfil; ``raices=False`` es un perfil legible sin ``game`` ni ``mo2``."""
    if raices:
        return _con_raices(rutas, tmp_path)
    return verificar_etapas_previas_de_lods(
        **_legado(rutas), perfil=rutas["perfil"], plugins_de_synthesis=("Synthesis.esp",)
    )


@pytest.mark.parametrize("raices", [True, False], ids=["con_raices", "sin_game_ni_mo2"])
@pytest.mark.parametrize(
    ("en_disco", "capturado", "esperado"),
    [(_SIN_SYNTHESIS, _COMPLETO, FRESH), (_COMPLETO, _SIN_SYNTHESIS, MISSING)],
    ids=["la_captura_tiene_synthesis", "la_captura_no_tiene_synthesis"],
)
def test_con_perfil_la_etapa7_es_la_de_la_captura_y_no_la_del_disco(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    raices: bool,
    en_disco: bytes,
    capturado: bytes,
    esperado: StageReadinessState,
) -> None:
    """El disco dice una cosa ANTES y DESPUÉS de la captura; la foto, otra. Manda la foto, en las dos
    direcciones: leer el ``plugins.txt`` en cualquier otro momento da el veredicto contrario."""
    rutas = _perfil(tmp_path, plugins=en_disco)
    real = stage_readiness.capturar_perfil

    def capturar_otra_cosa(perfil: pathlib.Path) -> dict[str, bytes | None]:
        plugins = perfil / "plugins.txt"
        plugins.write_bytes(capturado)
        try:
            return real(perfil)
        finally:
            plugins.write_bytes(en_disco)

    monkeypatch.setattr(stage_readiness, "capturar_perfil", capturar_otra_cosa)

    evidencia = _con_perfil(rutas, tmp_path, raices=raices)

    assert evidencia.estado_de(DEPENDENCIA_ETAPA_7) is esperado
    assert rutas["plugins_txt"].read_bytes() == en_disco


@pytest.mark.parametrize("raices", [True, False], ids=["con_raices", "sin_game_ni_mo2"])
def test_con_perfil_no_se_lee_el_plugins_txt_por_ruta(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, raices: bool
) -> None:
    """El lector por ruta es SOLO del camino legado (sin perfil)."""
    rutas = _perfil(tmp_path, plugins=_COMPLETO)

    def prohibido(_ruta: pathlib.Path) -> list[str] | None:
        raise AssertionError("con perfil, el plugins.txt no se relee por ruta")

    monkeypatch.setattr(etapas_previas_lods, "_plugins_habilitados_ordenados", prohibido)

    evidencia = _con_perfil(rutas, tmp_path, raices=raices)

    assert evidencia.estado_de(DEPENDENCIA_ETAPA_7) is FRESH


@pytest.mark.parametrize("raices", [True, False], ids=["con_raices", "sin_game_ni_mo2"])
@pytest.mark.parametrize(
    "capturado", [None, b"*Skyrim.esm\n\x81\x28\n*Synthesis.esp\n"], ids=["ausencia_probada", "ilegible"]
)
def test_plugins_capturado_ausente_o_ilegible_falla_cerrado_sin_volver_al_disco(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, raices: bool, capturado: bytes | None
) -> None:
    """El disco tiene un ``plugins.txt`` completo y legible: si la captura dice «no hay» o «no se
    puede leer», eso es lo que vale (``STALE``), sin un segundo intento por ruta."""
    rutas = _perfil(tmp_path, plugins=_COMPLETO)
    real = stage_readiness.capturar_perfil
    monkeypatch.setattr(stage_readiness, "capturar_perfil", lambda perfil: {**real(perfil), "plugins.txt": capturado})

    evidencia = _con_perfil(rutas, tmp_path, raices=raices)

    assert CodigoDeMotivo.PLUGINS_TXT_ILEGIBLE in {m.codigo for m in evidencia.motivos}
    assert evidencia.estado_de(DEPENDENCIA_ETAPA_6) is STALE
    assert evidencia.estado_de(DEPENDENCIA_ETAPA_7) is STALE


@pytest.mark.parametrize("raices", [True, False], ids=["con_raices", "sin_game_ni_mo2"])
def test_captura_fallida_deja_las_tres_etapas_stale(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, raices: bool
) -> None:
    """Sin foto del perfil no se prueba ninguna de las tres (antes la 7 salía «fresca» de una lectura suelta)."""
    rutas = _perfil(tmp_path, plugins=_COMPLETO)

    def fallar(_perfil: pathlib.Path) -> dict[str, bytes | None]:
        raise OSError("disco no disponible")

    monkeypatch.setattr(stage_readiness, "capturar_perfil", fallar)

    evidencia = _con_perfil(rutas, tmp_path, raices=raices)

    assert {dep: evidencia.estados[dep] for dep in DEPENDENCIAS_ETAPA_9} == dict.fromkeys(DEPENDENCIAS_ETAPA_9, STALE)
    assert {m.codigo for m in evidencia.motivos} == {CodigoDeMotivo.CAPTURA_DE_PERFIL_FALLIDA}


def _perfil_con_plugins_enlazado(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    """``profiles/Default/plugins.txt`` es un ENLACE a ``profiles/Other/alternate.txt`` (sin Synthesis),
    y ``profiles/Other/plugins.txt`` SÍ habilita Synthesis. Rutas armadas como el servicio: el
    resolver del ``-p:`` devuelve el destino RESUELTO y el perfil es su carpeta."""
    rutas = _perfil(tmp_path, plugins=_COMPLETO)
    otro = rutas["mo2"] / "profiles" / "Other"
    otro.mkdir()
    (otro / "plugins.txt").write_bytes(_COMPLETO)
    (otro / "modlist.txt").write_bytes(b"+Base\n")
    (otro / "alternate.txt").write_bytes(_SIN_SYNTHESIS)
    enlace = rutas["perfil"] / "plugins.txt"
    enlace.unlink()
    try:
        enlace.symlink_to(otro / "alternate.txt")
    except (OSError, NotImplementedError) as exc:  # Windows sin privilegio de symlink
        pytest.skip(f"el sistema no permite crear symlinks: {exc}")
    resuelto = enlace.resolve(strict=True)
    rutas["plugins_txt"] = resuelto
    rutas["perfil"] = resuelto.parent
    rutas["modlist_txt"] = resuelto.parent / "modlist.txt"
    return rutas


@pytest.mark.parametrize("raices", [True, False], ids=["con_raices", "sin_game_ni_mo2"])
def test_plugins_txt_enlazado_a_otro_nombre_no_verifica_otro_load_order(tmp_path: pathlib.Path, raices: bool) -> None:
    """CodeRabbit #1194: el runner lee el ``plugins_txt`` RESUELTO (``alternate.txt``, sin Synthesis);
    capturar ``perfil`` leería ``Other/plugins.txt`` (con Synthesis) y la etapa 7 saldría verde sobre
    un load order que DynDOLOD no usa. Si la captura no lee el MISMO archivo, no hay foto: las tres
    etapas ``STALE`` (fail-closed), sin un segundo intento por ruta."""
    rutas = _perfil_con_plugins_enlazado(tmp_path)
    assert rutas["plugins_txt"] != rutas["perfil"] / "plugins.txt"

    evidencia = _con_perfil(rutas, tmp_path, raices=raices)

    assert {dep: evidencia.estados[dep] for dep in DEPENDENCIAS_ETAPA_9} == dict.fromkeys(DEPENDENCIAS_ETAPA_9, STALE)
    assert {m.codigo for m in evidencia.motivos} == {CodigoDeMotivo.CAPTURA_DE_PERFIL_FALLIDA}


def test_plugins_txt_distinto_del_del_perfil_no_se_captura(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sin depender de symlinks: con ``plugins_txt`` fuera de ``perfil/plugins.txt`` ni siquiera se captura."""
    rutas = _perfil(tmp_path, plugins=_COMPLETO)
    alternativo = rutas["perfil"] / "alternate.txt"
    alternativo.write_bytes(_SIN_SYNTHESIS)
    rutas["plugins_txt"] = alternativo

    def prohibido(_perfil: pathlib.Path) -> dict[str, bytes | None]:
        raise AssertionError("no se captura un perfil que no contiene el plugins.txt del runner")

    monkeypatch.setattr(stage_readiness, "capturar_perfil", prohibido)

    evidencia = _con_raices(rutas, tmp_path)

    assert {dep: evidencia.estados[dep] for dep in DEPENDENCIAS_ETAPA_9} == dict.fromkeys(DEPENDENCIAS_ETAPA_9, STALE)
    assert {m.codigo for m in evidencia.motivos} == {CodigoDeMotivo.CAPTURA_DE_PERFIL_FALLIDA}


#: Bytes de ``plugins.txt`` que los lectores tienen que interpretar IGUAL (parser canónico, D3).
_VARIANTES_DE_PLUGINS = {
    "bom": b"\xef\xbb\xbf" + _COMPLETO,
    "crlf": _COMPLETO.replace(b"\n", b"\r\n"),
    "comentarios_y_vacias": b"# load order\n\n" + _COMPLETO,
    "ultima_linea_sin_salto": _COMPLETO.rstrip(b"\n") + b"\r",
    "synthesis_deshabilitado": b"*Skyrim.esm\n*" + BASHED.encode() + b"\nSynthesis.esp\n",
    # libloadorder corta líneas SOLO en ``\n``: un ``\x0b`` no separa entradas. ``splitlines()`` sí lo hacía y
    # veía un ``*Synthesis.esp`` habilitado que el juego no carga.
    "separador_no_canonico": b"*Skyrim.esm\n*" + BASHED.encode() + b"\n*Otro.esp\x0b*Synthesis.esp\n",
    # MO2 guarda los acentos con la codificación de Windows: no es UTF-8 y está sano.
    "acento_de_windows": "*Espada Élfica.esp\n".encode("cp1252") + _COMPLETO,
    # ``\x81`` no es nada ni en UTF-8 ni en cp1252.
    "ilegible": b"*Skyrim.esm\n\x81\x28\n*Synthesis.esp\n",
}


@pytest.mark.parametrize("variante", sorted(_VARIANTES_DE_PLUGINS))
def test_el_lector_por_ruta_y_el_de_la_captura_son_el_mismo_parser(tmp_path: pathlib.Path, variante: str) -> None:
    """D3: el camino legado lee los bytes UNA vez y los pasa por el mismo parser que la captura."""
    crudo = _VARIANTES_DE_PLUGINS[variante]
    ruta = tmp_path / "plugins.txt"
    ruta.write_bytes(crudo)

    assert _plugins_habilitados_ordenados(ruta) == _plugins_habilitados_de_bytes(crudo)


@pytest.mark.parametrize("variante", sorted(_VARIANTES_DE_PLUGINS))
def test_legado_y_perfil_dan_la_misma_etapa7_para_los_mismos_bytes(tmp_path: pathlib.Path, variante: str) -> None:
    rutas = _perfil(tmp_path, plugins=_VARIANTES_DE_PLUGINS[variante])

    legado = verificar_etapas_previas_de_lods(**_legado(rutas), plugins_de_synthesis=("Synthesis.esp",))
    con_perfil = _con_perfil(rutas, tmp_path, raices=False)

    assert legado.estado_de(DEPENDENCIA_ETAPA_7) is con_perfil.estado_de(DEPENDENCIA_ETAPA_7)
    esperado_fresco = variante in {
        "bom",
        "crlf",
        "comentarios_y_vacias",
        "ultima_linea_sin_salto",
        "acento_de_windows",
    }
    assert (legado.estado_de(DEPENDENCIA_ETAPA_7) is FRESH) is esperado_fresco


# ---------------------------------------------------------------------------
# P1-C L5: perfil legible y una raíz faltante ⇒ etapa 6 STALE (no el chequeo legado)
# ---------------------------------------------------------------------------

_RAIZ_SKYRIM = "la carpeta de Skyrim"
_RAIZ_MO2 = "la carpeta de la instancia de MO2"


@pytest.mark.parametrize("con_mo2", [True, False], ids=["mo2", "sin_mo2"])
@pytest.mark.parametrize("con_game", [True, False], ids=["game", "sin_game"])
@pytest.mark.parametrize("con_perfil", [True, False], ids=["perfil", "legado"])
def test_las_ocho_combinaciones_de_perfil_y_raices(
    tmp_path: pathlib.Path, con_perfil: bool, con_game: bool, con_mo2: bool
) -> None:
    """Enumera, no muestrea. Sin ``perfil`` es el camino legado (sólo el plugin habilitado); con
    ``perfil`` y las dos raíces decide el recibo (vigente acá ⇒ fresco); con ``perfil`` y alguna raíz
    en ``None``, la etapa 6 es ``STALE`` y el motivo nombra exactamente lo que falta."""
    rutas = _perfil(tmp_path, plugins=_COMPLETO)
    almacen = _sembrar_recibo(rutas, tmp_path)

    evidencia = verificar_etapas_previas_de_lods(
        **_legado(rutas),
        perfil=rutas["perfil"] if con_perfil else None,
        game=rutas["game"] if con_game else None,
        mo2=rutas["mo2"] if con_mo2 else None,
        almacen=almacen,
        plugins_de_synthesis=("Synthesis.esp",),
    )

    de_raiz = [m for m in evidencia.motivos if m.codigo is CodigoDeMotivo.RAIZ_FALTANTE_ETAPA6]
    if not con_perfil or (con_game and con_mo2):
        assert de_raiz == []
        assert evidencia.estado_de(DEPENDENCIA_ETAPA_6) is FRESH
    else:
        (motivo,) = de_raiz
        assert motivo.estado is STALE
        assert evidencia.estado_de(DEPENDENCIA_ETAPA_6) is STALE
        assert (_RAIZ_SKYRIM in motivo.texto) is (not con_game)
        assert (_RAIZ_MO2 in motivo.texto) is (not con_mo2)
    assert evidencia.estado_de(DEPENDENCIA_ETAPA_7) is FRESH
    assert evidencia.estado_de(DEPENDENCIA_ETAPA_8) is FRESH


def test_raiz_faltante_y_bashed_patch_deshabilitado_nombra_las_dos_cosas(tmp_path: pathlib.Path) -> None:
    """El usuario ve los dos arreglos; el estado sigue siendo STALE (no verificable domina)."""
    rutas = _perfil(tmp_path, plugins=b"*Skyrim.esm\n" + BASHED.encode() + b"\n*Synthesis.esp\n")

    evidencia = verificar_etapas_previas_de_lods(
        **_legado(rutas), perfil=rutas["perfil"], mo2=rutas["mo2"], plugins_de_synthesis=("Synthesis.esp",)
    )

    assert {m.codigo for m in evidencia.motivos} == {
        CodigoDeMotivo.RAIZ_FALTANTE_ETAPA6,
        CodigoDeMotivo.BASHED_PATCH_NO_HABILITADO,
    }
    assert evidencia.estado_de(DEPENDENCIA_ETAPA_6) is STALE
