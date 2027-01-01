"""NP-A0a: el lote de carpeta plana (``lote.py``) arma la tubería completa sobre el escritor de la salida.

Qué se verifica (cada propiedad con su test; las familias se enumeran, no se muestrean):

- la tubería lee → integra → normaliza → mide → decide → exporta → escribe, y la procedencia que viaja al manifiesto es la
  de lo que de verdad corrió (huella de la normal, parámetros, encoder que devolvió el exportador, entorno);
- el gate es fail-closed: sin umbrales todo es ``REVIEW`` y NO se escribe salvo pedido explícito (``escribir_revision``);
- un archivo que falla no frena al lote, y cada estado del vocabulario cerrado tiene su caso;
- los parámetros viajan IGUALES a la integración y a las métricas (el cableado que fijara los bordes en una sola
  llamada mezclaría dos dominios en una misma medición);
- una segunda corrida idéntica es caché vigente; las salidas de corridas anteriores se conservan salvo pedido de retirarlas.

El exportador es un doble: el ``texconv`` real solo corre en Windows (su smoke vive en ``tests/test_texconv_real.py``).
"""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import hashlib
import importlib.metadata
import json
import math
import os
import pathlib
import platform
import sys
import tempfile
import threading
import weakref
import zlib
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from sky_claw.app.db.locks import LockAcquisitionError, LockError, LockLeaseLostError
from sky_claw.local.native_parallax import lote, provider
from sky_claw.local.native_parallax.decode import (
    ArchivoNormalInvalidoError,
    ConvencionNormal,
    NormalDecodeError,
    NormalDecoder,
)
from sky_claw.local.native_parallax.export import ExportError, generar_mips
from sky_claw.local.native_parallax.gates import Decision, GateError, MetricasDeCalidad, Motivo, Veredicto
from sky_claw.local.native_parallax.integrate import (
    Bordes,
    Centrado,
    FiltroDeIntegracion,
    IntegracionError,
    ModoNormalizacion,
)
from sky_claw.local.native_parallax.lote import (
    EXPORTADOR_ID,
    EstadoDeArchivo,
    InformeDelLote,
    LoteInvalidoError,
    ParametrosDelLote,
    ParametrosDelLoteInvalidosError,
    ResultadoDeArchivo,
    ResultadoDeRuta,
    procesar_lote,
)
from sky_claw.local.native_parallax.metrics import Amplitud, amplitud
from sky_claw.local.native_parallax.output import (
    NOMBRE_DEL_MOD_DE_SALIDA,
    NivelDeReproducibilidad,
    SalidaGestionadaError,
    clave_de_cache,
    leer_manifiesto,
)
from sky_claw.local.native_parallax.output_writer import (
    CoordinacionDeSalida,
    EfectoDeSalida,
    SalidaNoEscribibleError,
    SalidaOcupadaError,
    SesionDeSalida,
    construir_coordinacion_de_salida,
)

np = pytest.importorskip("numpy")
imagen = pytest.importorskip("PIL.Image")

_H_TEXCONV = hashlib.sha256(b"texconv-de-prueba").hexdigest()
_ARGUMENTOS = ("-f", "BC4_UNORM", "-m", "0", "-y", "-o")
_AUTOACEPTAR = Decision(Veredicto.AUTO_ACCEPT, (), ())


# ---------------------------------------------------------------------------
# Andamiaje
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _Normal:
    """Una entrada del lote (lo que devolverá ``provider.py``: ruta de origen, de salida y archivo)."""

    ruta_de_origen: str
    ruta_de_salida: str
    ruta_absoluta: pathlib.Path


@dataclasses.dataclass(frozen=True)
class _ResultadoDelExportador:
    datos: bytes
    texconv_version: str = "may2026"
    texconv_sha256: str = _H_TEXCONV
    argumentos: tuple[str, ...] = _ARGUMENTOS


class _Exportador:
    """Doble del ``texconv``: valida las dimensiones como el real y devuelve bytes que dependen de la altura."""

    def __init__(self) -> None:
        self.alturas: list[Any] = []

    async def __call__(self, altura: Any) -> _ResultadoDelExportador:
        self.alturas.append(altura)
        generar_mips(altura)  # lanza DimensionesNoExportablesError con lados que no son potencia de 2
        return _ResultadoDelExportador(datos=b"BC4:" + hashlib.sha256(altura.tobytes()).digest())


def _normal_sintetica(n: int, fase: float) -> Any:
    """Normal DirectX de una superficie periódica suave, codificada en 8 bits como la guarda un ``_n.dds``."""
    y, x = np.mgrid[0:n, 0:n] / n
    pendiente_x = 0.5 * np.cos(2 * np.pi * x + fase) * np.cos(2 * np.pi * y)
    pendiente_y = -0.5 * np.sin(2 * np.pi * x + fase) * np.sin(2 * np.pi * y)
    vector = np.stack((-pendiente_x, -pendiente_y, np.ones_like(x)), axis=-1)
    vector /= np.linalg.norm(vector, axis=-1, keepdims=True)
    return np.round((vector * 0.5 + 0.5) * 255).astype(np.uint8)


def _escribir_normal(ruta: pathlib.Path, *, n: int = 64, fase: float = 0.0) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    imagen.fromarray(_normal_sintetica(n, fase), mode="RGB").save(ruta, format="PNG")


class Escenario:
    def __init__(self, base: pathlib.Path) -> None:
        self.base = base
        self.entrada = base / "entrada"
        self.entrada.mkdir()
        (base / "mods").mkdir()
        self.raiz = base / "mods" / NOMBRE_DEL_MOD_DE_SALIDA
        self.coordinacion: CoordinacionDeSalida = construir_coordinacion_de_salida(base=base / "estado")
        self.exportador = _Exportador()

    def normal(self, nombre: str, *, n: int = 64, fase: float = 0.0) -> _Normal:
        carpeta = "textures/architecture/whiterun"
        ruta = self.entrada / f"{nombre}_n.png"
        _escribir_normal(ruta, n=n, fase=fase)
        return _Normal(f"{carpeta}/{nombre}_n.dds", f"{carpeta}/{nombre}_p.dds", ruta)

    def disco(self, ruta: str) -> pathlib.Path:
        return self.raiz.joinpath(*ruta.split("/"))

    def manifiesto(self) -> Any:
        archivo = self.raiz / ".skyclaw-output" / "manifest.json"
        return leer_manifiesto(archivo.read_bytes())

    async def lote(self, normales: list[_Normal], **kwargs: Any) -> InformeDelLote:
        kwargs.setdefault("parametros", ParametrosDelLote(escribir_revision=True))
        return await procesar_lote(
            normales,
            raiz_de_salida=self.raiz,
            coordinacion=self.coordinacion,
            exportador=kwargs.pop("exportador", self.exportador),
            **kwargs,
        )

    async def cerrar(self) -> None:
        await self.coordinacion.close()


@pytest.fixture
async def escenario(tmp_path: pathlib.Path) -> AsyncIterator[Escenario]:
    e = Escenario(tmp_path)
    yield e
    await e.cerrar()


def _estados(informe: InformeDelLote) -> dict[str, EstadoDeArchivo]:
    return {a.ruta_de_salida: a.estado for a in informe.archivos}


# ---------------------------------------------------------------------------
# Camino feliz y procedencia
# ---------------------------------------------------------------------------


async def test_el_lote_publica_las_salidas_y_las_describe_en_el_informe(escenario: Escenario) -> None:
    a, b = escenario.normal("muro01"), escenario.normal("muro02", fase=1.0)

    informe = await escenario.lote([a, b])

    assert _estados(informe) == {a.ruta_de_salida: EstadoDeArchivo.ESCRITA, b.ruta_de_salida: EstadoDeArchivo.ESCRITA}
    assert [r.efecto for r in informe.archivos] == [EfectoDeSalida.PUBLICADA, EfectoDeSalida.PUBLICADA]
    assert informe.completo
    for r in informe.archivos:
        assert r.veredicto is Veredicto.REVIEW and Motivo.SIN_UMBRALES.name in r.motivos
        assert r.metricas is not None and r.metricas.no_finitos == 0
        assert escenario.disco(r.ruta_de_salida).read_bytes().startswith(b"BC4:")
    assert {e.ruta for e in escenario.manifiesto().entradas} == {a.ruta_de_salida, b.ruta_de_salida}


@pytest.mark.parametrize(
    "parametros",
    [
        ParametrosDelLote(escribir_revision=True),
        ParametrosDelLote(
            normalizacion=ModoNormalizacion.PERCENTILES, percentil_bajo=5.0, percentil_alto=95.0, escribir_revision=True
        ),
    ],
    ids=["min_max", "percentiles"],
)
async def test_el_informe_declara_la_amplitud_de_la_altura_que_se_exporto(
    escenario: Escenario, parametros: ParametrosDelLote
) -> None:
    # NP-V0 (TL): que un mapa casi plano se vea en el informe antes de llegar al juego. Describe, no decide: sin umbrales,
    # con los percentiles fijos de la descripción (no los de la normalización) y sobre el MISMO arreglo que se exportó.
    a, b = escenario.normal("muro01"), escenario.normal("muro02", fase=1.0)

    informe = await escenario.lote([a, b], parametros=parametros)

    assert lote.PERCENTILES_DE_LA_AMPLITUD == (2.0, 98.0)
    for resultado, exportada in zip(informe.archivos, escenario.exportador.alturas, strict=True):
        assert resultado.amplitud == amplitud(exportada, percentil_bajo=2.0, percentil_alto=98.0)
    assert [a["amplitud"]["percentil_bajo"] for a in informe.a_diccionario()["archivos"]] == [2.0, 2.0]


async def test_la_amplitud_se_declara_aunque_la_revision_no_se_escriba(escenario: Escenario) -> None:
    informe = await escenario.lote([escenario.normal("muro01")], parametros=ParametrosDelLote())

    (resultado,) = informe.archivos
    assert resultado.estado is EstadoDeArchivo.EN_REVISION
    assert resultado.amplitud is not None and resultado.amplitud.desviacion > 0.0


async def test_la_procedencia_del_manifiesto_describe_lo_que_de_verdad_corrio(escenario: Escenario) -> None:
    normal = escenario.normal("muro01")
    huella_de_la_normal = hashlib.sha256(normal.ruta_absoluta.read_bytes()).hexdigest()
    parametros = ParametrosDelLote(bordes=Bordes.NEUMANN, escala_y=-1.0, escribir_revision=True)

    await escenario.lote([normal], parametros=parametros)

    entrada = escenario.manifiesto().entradas[0]
    procedencia = entrada.procedencia
    assert procedencia.algoritmo_id == "normal_wls_nz_neumann_v1"  # la integración ponderada del producto
    assert [(o.rol, o.sha256) for o in procedencia.origenes] == [("normal", huella_de_la_normal)]
    assert json.loads(procedencia.parametros) == parametros.a_parametros_de_procedencia()
    assert json.loads(procedencia.parametros)["bordes"] == "neumann"
    assert json.loads(procedencia.parametros)["escala_y"] == -1.0
    assert procedencia.encoder.exportador_id == EXPORTADOR_ID
    assert (procedencia.encoder.texconv_version, procedencia.encoder.texconv_sha256) == ("may2026", _H_TEXCONV)
    assert procedencia.encoder.argumentos == _ARGUMENTOS
    assert procedencia.nivel is NivelDeReproducibilidad.DETERMINISTA_MISMO_ENTORNO
    nombres = [nombre for nombre, _ in procedencia.entorno]
    assert nombres == sorted(nombres) and {"numpy", "pillow", "plataforma", "python"} <= set(nombres)
    assert entrada.clave_de_cache == clave_de_cache(procedencia)


async def test_el_exportador_recibe_la_altura_normalizada_a_0_1(escenario: Escenario) -> None:
    await escenario.lote([escenario.normal("muro01")])

    (altura,) = escenario.exportador.alturas
    assert altura.shape == (64, 64) and float(altura.min()) == 0.0 and float(altura.max()) == 1.0


@pytest.mark.parametrize("filtro", list(FiltroDeIntegracion))
async def test_una_salida_anterior_al_cambio_numerico_se_regenera_una_sola_vez(
    escenario: Escenario, monkeypatch: pytest.MonkeyPatch, filtro: FiltroDeIntegracion
) -> None:
    normal = escenario.normal("muro01")
    parametros = ParametrosDelLote(filtro=filtro, escribir_revision=True)
    entorno = lote._entorno()
    with monkeypatch.context() as anterior:
        anterior.setattr(lote, "_entorno", lambda: tuple(par for par in entorno if par[0] != "integrador"))
        await escenario.lote([normal], parametros=parametros)
    clave_anterior = escenario.manifiesto().entradas[0].clave_de_cache
    regenerada = await escenario.lote([normal], parametros=parametros)
    assert regenerada.archivos[0].efecto is EfectoDeSalida.REEMPLAZADA
    actual = escenario.manifiesto().entradas[0]
    assert actual.clave_de_cache != clave_anterior
    assert dict(actual.procedencia.entorno)["integrador"] == "pcg-rfft2-v1"
    repetida = await escenario.lote([normal], parametros=parametros)
    assert repetida.archivos[0].efecto is EfectoDeSalida.OMITIDA


async def test_los_parametros_que_cambian_los_bytes_cambian_la_clave_y_los_que_no_la_dejan(
    escenario: Escenario,
) -> None:
    normal = escenario.normal("muro01")
    await escenario.lote([normal])
    clave_base = escenario.manifiesto().entradas[0].clave_de_cache

    # ``escribir_revision`` y ``retirar_no_incluidas`` son política, no entran a los bytes: misma clave, caché vigente.
    politica = ParametrosDelLote(escribir_revision=True, retirar_no_incluidas=True)
    informe = await escenario.lote([normal], parametros=politica)
    assert informe.archivos[0].efecto is EfectoDeSalida.OMITIDA
    assert escenario.manifiesto().entradas[0].clave_de_cache == clave_base

    # ``escala_y`` sí cambia la altura: otra clave, reconstrucción.
    otra = ParametrosDelLote(escala_y=-1.0, escribir_revision=True)
    informe = await escenario.lote([normal], parametros=otra)
    assert informe.archivos[0].efecto is EfectoDeSalida.REEMPLAZADA
    assert escenario.manifiesto().entradas[0].clave_de_cache != clave_base


async def test_el_filtro_opcional_no_hereda_la_autoaceptacion_ni_la_cache_del_lote_base(escenario: Escenario) -> None:
    normal = escenario.normal("prueba")

    def aceptar(_: Any) -> Decision:
        return _AUTOACEPTAR

    # Esta decisión simulada solo tiene sentido para la integración anterior.
    opcion = FiltroDeIntegracion.COHERENCIA
    retenido = await escenario.lote([normal], parametros=ParametrosDelLote(filtro=opcion), decisor=aceptar)
    assert retenido.archivos[0].estado is EstadoDeArchivo.EN_REVISION
    assert retenido.archivos[0].veredicto is Veredicto.REVIEW
    assert retenido.archivos[0].motivos == (Motivo.SIN_UMBRALES.name,)
    assert not escenario.exportador.alturas

    await escenario.lote([normal], decisor=aceptar)
    anterior = escenario.manifiesto().entradas[0]
    assert "filtro" not in json.loads(anterior.procedencia.parametros)
    parametros = ParametrosDelLote(filtro=opcion, escribir_revision=True)
    nuevo = await escenario.lote([normal], parametros=parametros, decisor=aceptar)
    entrada = escenario.manifiesto().entradas[0]
    assert nuevo.archivos[0].veredicto is Veredicto.REVIEW
    assert nuevo.archivos[0].efecto is EfectoDeSalida.REEMPLAZADA
    assert entrada.clave_de_cache != anterior.clave_de_cache
    assert entrada.procedencia.algoritmo_id != anterior.procedencia.algoritmo_id
    assert json.loads(entrada.procedencia.parametros)["filtro"] == opcion.value
    assert not np.array_equal(*escenario.exportador.alturas)
    assert (await escenario.lote([normal], parametros=parametros)).archivos[0].efecto is EfectoDeSalida.OMITIDA
    await escenario.lote([normal])
    assert escenario.manifiesto().entradas[0].clave_de_cache == anterior.clave_de_cache


def test_el_lote_no_admite_un_filtro_sin_validar() -> None:
    with pytest.raises(ParametrosDelLoteInvalidosError, match="filtro"):
        ParametrosDelLote(filtro="coherencia")  # type: ignore[arg-type]


async def test_el_centrado_es_opt_in_cambia_la_clave_y_apagado_deja_la_procedencia_de_siempre(
    escenario: Escenario,
) -> None:
    # #834 ítem 8: encendido, la altura que se exporta tiene media 0,5; apagado, la procedencia es la de antes (misma clave).
    normal = escenario.normal("muro01")
    await escenario.lote([normal])
    clave_base = escenario.manifiesto().entradas[0].clave_de_cache

    informe = await escenario.lote(
        [normal], parametros=ParametrosDelLote(centrado=Centrado.MEDIA, escribir_revision=True)
    )

    assert informe.archivos[0].efecto is EfectoDeSalida.REEMPLAZADA
    entrada = escenario.manifiesto().entradas[0]
    assert entrada.clave_de_cache != clave_base
    assert json.loads(entrada.procedencia.parametros)["centrado"] == "media"
    altura = escenario.exportador.alturas[-1]
    assert float(altura.mean()) == pytest.approx(0.5, abs=1e-9)
    assert float(altura.min()) >= 0.0 and float(altura.max()) <= 1.0

    informe = await escenario.lote([normal], parametros=ParametrosDelLote(escribir_revision=True))
    assert informe.archivos[0].efecto is EfectoDeSalida.REEMPLAZADA  # volvió a lo de siempre
    assert escenario.manifiesto().entradas[0].clave_de_cache == clave_base
    assert "centrado" not in json.loads(escenario.manifiesto().entradas[0].procedencia.parametros)


def test_el_centrado_apagado_es_el_valor_por_defecto_y_no_entra_a_la_procedencia_ni_al_informe() -> None:
    parametros = ParametrosDelLote()

    assert parametros.centrado is Centrado.NINGUNO
    assert "centrado" not in parametros.a_parametros_de_procedencia()
    assert "centrado" not in parametros.a_diccionario()


@pytest.mark.parametrize("centrado", list(Centrado), ids=lambda c: c.name)
def test_todo_centrado_tiene_una_procedencia_definida(centrado: Centrado) -> None:
    # Enumera el vocabulario entero: un miembro nuevo sin decisión de procedencia rompe acá (apagado ⇒ ausente).
    parametros = ParametrosDelLote(centrado=centrado)

    procedencia = parametros.a_parametros_de_procedencia()
    assert ("centrado" in procedencia) == (centrado is not Centrado.NINGUNO)
    assert procedencia.get("centrado", centrado.value) == centrado.value
    assert json.loads(json.dumps(parametros.a_diccionario(), allow_nan=False))  # serializable


@pytest.mark.parametrize("malo", ["rgb", "ag", "auto", None, 1, True])
def test_los_canales_dxt5_deben_venir_del_vocabulario_cerrado(malo: object) -> None:
    with pytest.raises(ParametrosDelLoteInvalidosError, match="dxt5"):
        ParametrosDelLote(dxt5=malo)  # type: ignore[arg-type]


@pytest.mark.parametrize("malo", ["media", None, 1, True])
def test_el_centrado_debe_ser_un_miembro_de_centrado(malo: object) -> None:
    with pytest.raises(ParametrosDelLoteInvalidosError, match="centrado"):
        ParametrosDelLote(centrado=malo)  # type: ignore[arg-type]


def _llamadas_de_produccion(nombre: str) -> list[tuple[str, bool]]:
    """``(archivo, pasa centrado=)`` por cada llamada a ``nombre`` en ``sky_claw/`` y ``scripts/`` (por AST, ordenado)."""
    raiz = pathlib.Path(__file__).resolve().parents[1]
    encontradas: list[tuple[str, bool]] = []
    for carpeta in ("sky_claw", "scripts"):
        for archivo in sorted((raiz / carpeta).rglob("*.py")):
            for nodo in ast.walk(ast.parse(archivo.read_text(encoding="utf-8"))):
                if not isinstance(nodo, ast.Call):
                    continue
                f = nodo.func
                llamado = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
                if llamado == nombre:
                    pasa = any(k.arg == "centrado" for k in nodo.keywords)
                    encontradas.append((archivo.relative_to(raiz).as_posix(), pasa))
    return sorted(encontradas)


def test_los_llamadores_de_produccion_del_centrado_estan_enumerados() -> None:
    # Hermanos del interruptor (#834 ítem 8): quien arma los parámetros y quien normaliza la altura. Un llamador nuevo
    # rompe este ancla hasta que se decide si lleva ``centrado``. La generación solo existe en la línea de comandos.
    assert _llamadas_de_produccion("normalizar_altura") == [
        ("sky_claw/local/native_parallax/experiments/medicion.py", False),  # experimento de research: MIN_MAX fijo
        ("sky_claw/local/native_parallax/lote.py", True),  # la tubería del producto
    ]
    assert _llamadas_de_produccion("ParametrosDelLote") == [
        ("sky_claw/local/native_parallax/cli.py", False),  # autoprueba: sintética, con los valores por defecto
        ("sky_claw/local/native_parallax/cli.py", True),  # generar: lo que pide el operador
        ("sky_claw/local/native_parallax/lote.py", False),  # procesar_lote sin parámetros: los valores por defecto
    ]


async def test_la_huella_del_informe_es_la_del_manifiesto_y_del_dds_en_todos_los_caminos(escenario: Escenario) -> None:
    a, b = escenario.normal("muro01"), escenario.normal("muro02", fase=1.0)
    primera = await escenario.lote([a, b])
    segunda = await escenario.lote([a])
    _escribir_normal(a.ruta_absoluta, fase=0.5)
    tercera = await escenario.lote([a])
    ultima = await escenario.lote([a], parametros=ParametrosDelLote(escribir_revision=True, retirar_no_incluidas=True))
    efectos = set()
    for informe in (primera, segunda, tercera, ultima):
        datos = informe.a_diccionario()
        for entrada in [*datos["archivos"], *datos["otras_rutas"]]:
            efectos.add(entrada["efecto"])
            if entrada["efecto"] == "RETIRADA":
                assert entrada.get("sha256_salida") is None
            else:
                assert len(entrada["sha256_salida"]) == 64
    assert efectos == {"PUBLICADA", "REEMPLAZADA", "OMITIDA", "RETIRADA"}
    assert primera.archivos[0].sha256_salida == segunda.archivos[0].sha256_salida != tercera.archivos[0].sha256_salida
    assert (
        primera.archivos[1].sha256_salida
        == segunda.otras_rutas[0].sha256_salida
        == tercera.otras_rutas[0].sha256_salida
    )
    assert ultima.archivos[0].sha256_salida == escenario.manifiesto().entradas[0].sha256
    assert (
        ultima.archivos[0].sha256_salida == hashlib.sha256(escenario.disco(a.ruta_de_salida).read_bytes()).hexdigest()
    )


async def test_una_segunda_corrida_identica_es_cache_vigente_y_no_reescribe(escenario: Escenario) -> None:
    normal = escenario.normal("muro01")
    await escenario.lote([normal])
    destino = escenario.disco(normal.ruta_de_salida)
    antes = destino.stat().st_mtime_ns

    informe = await escenario.lote([normal])

    assert informe.archivos[0].estado is EstadoDeArchivo.ESCRITA
    assert informe.archivos[0].efecto is EfectoDeSalida.OMITIDA
    assert destino.stat().st_mtime_ns == antes


# ---------------------------------------------------------------------------
# El gate: fail-closed
# ---------------------------------------------------------------------------


async def test_sin_umbrales_todo_es_revision_y_no_se_escribe_nada_sin_pedirlo(escenario: Escenario) -> None:
    normal = escenario.normal("muro01")

    informe = await escenario.lote([normal], parametros=ParametrosDelLote())

    (resultado,) = informe.archivos
    assert resultado.estado is EstadoDeArchivo.EN_REVISION
    assert resultado.veredicto is Veredicto.REVIEW and resultado.efecto is None
    assert Motivo.SIN_UMBRALES.name in resultado.motivos
    assert resultado.metricas is not None  # las métricas se miden igual: son los datos para calibrar los umbrales
    assert escenario.exportador.alturas == []  # ni se exporta lo que no se va a escribir
    assert not escenario.raiz.exists()  # y no se abre la sesión ni se crea el mod de salida
    assert informe.completo  # una revisión es una decisión del gate, no un fallo
    assert informe.contar()[EstadoDeArchivo.EN_REVISION] == 1


async def test_un_auto_accept_se_escribe_sin_pedir_nada(escenario: Escenario) -> None:
    normal = escenario.normal("muro01")

    informe = await escenario.lote([normal], parametros=ParametrosDelLote(), decisor=lambda _metricas: _AUTOACEPTAR)

    assert informe.archivos[0].estado is EstadoDeArchivo.ESCRITA
    assert informe.archivos[0].veredicto is Veredicto.AUTO_ACCEPT and informe.archivos[0].motivos == ()
    assert escenario.disco(normal.ruta_de_salida).is_file()


# ---------------------------------------------------------------------------
# Un archivo que falla no frena al lote; cada estado del vocabulario tiene su caso
# ---------------------------------------------------------------------------


def _escribir_normal_casi_plana(ruta: pathlib.Path, *, n: int = 64) -> None:
    """Plana salvo un píxel inclinado: la altura integrada es válida y su desviación es casi nula (sin ser constante)."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    normal = np.full((n, n, 3), (128, 128, 255), dtype=np.uint8)
    normal[n // 2, n // 2] = (255, 128, 128)
    imagen.fromarray(normal, mode="RGB").save(ruta, format="PNG")


def _casi_plana(escenario: Escenario, nombre: str = "muro01") -> _Normal:
    normal = escenario.normal(nombre)
    _escribir_normal_casi_plana(normal.ruta_absoluta)
    return normal


@pytest.mark.parametrize("decisor", [None, "auto_accept"], ids=["revision", "auto_accept"])
async def test_un_mapa_sin_contenido_no_se_publica_ni_pidiendo_escribir_revisiones(
    escenario: Escenario, decisor: str | None
) -> None:
    """NP-NO-EMPTY (#792 H1/H3): 3 de 15 ``_p.dds`` del rig salieron válidos, con el peso correcto y sin desplazar un píxel."""
    plana = _casi_plana(escenario)
    kwargs: dict[str, Any] = {"parametros": ParametrosDelLote(escribir_revision=True)}
    if decisor == "auto_accept":
        kwargs["decisor"] = lambda _metricas: _AUTOACEPTAR

    informe = await escenario.lote([plana], **kwargs)

    (resultado,) = informe.archivos
    assert resultado.estado is EstadoDeArchivo.EN_REVISION and resultado.efecto is None
    assert resultado.veredicto is Veredicto.REVIEW  # ni un AUTO_ACCEPT futuro puede aprobar un mapa sin contenido
    assert lote.MOTIVO_SIN_CONTENIDO in resultado.motivos
    assert resultado.amplitud is not None and resultado.amplitud.desviacion < lote.DESVIACION_MINIMA_DE_ALTURA
    assert escenario.exportador.alturas == []  # ni se exporta
    assert not escenario.raiz.exists()  # ni se abre la salida


async def test_un_mapa_sin_contenido_no_frena_a_los_que_si_lo_tienen(escenario: Escenario) -> None:
    plana = _casi_plana(escenario, "muro01")
    buena = escenario.normal("muro02")

    informe = await escenario.lote([plana, buena], decisor=lambda _metricas: _AUTOACEPTAR)

    assert _estados(informe) == {
        plana.ruta_de_salida: EstadoDeArchivo.EN_REVISION,
        buena.ruta_de_salida: EstadoDeArchivo.ESCRITA,
    }
    assert not escenario.disco(plana.ruta_de_salida).exists()


async def test_un_mapa_sin_contenido_no_borra_la_salida_anterior_de_esa_textura(escenario: Escenario) -> None:
    normal = escenario.normal("muro01")
    await escenario.lote([normal])
    anterior = escenario.disco(normal.ruta_de_salida).read_bytes()
    _escribir_normal_casi_plana(normal.ruta_absoluta)

    informe = await escenario.lote(
        [normal], parametros=ParametrosDelLote(escribir_revision=True, retirar_no_incluidas=True)
    )

    assert informe.archivos[0].estado is EstadoDeArchivo.EN_REVISION
    assert escenario.disco(normal.ruta_de_salida).read_bytes() == anterior  # una revision no retira lo vigente


@pytest.mark.parametrize(
    ("desviacion", "tiene_contenido"),
    [
        (0.0, False),
        (lote.DESVIACION_MINIMA_DE_ALTURA / 2, False),
        (math.nextafter(lote.DESVIACION_MINIMA_DE_ALTURA, 0.0), False),
        (lote.DESVIACION_MINIMA_DE_ALTURA, True),
        (0.3, True),
        (math.nan, False),  # fail-closed: lo que no se puede medir no tiene contenido
        (math.inf, False),
        (-math.inf, False),
    ],
)
def test_el_piso_de_contenido_es_cerrado_por_abajo_y_falla_cerrado_ante_no_finitos(
    desviacion: float, tiene_contenido: bool
) -> None:
    descripcion = Amplitud(
        percentil_bajo=2.0, valor_bajo=0.0, percentil_alto=98.0, valor_alto=1.0, desviacion=desviacion
    )

    assert lote.tiene_contenido(descripcion) is tiene_contenido


def test_el_piso_de_contenido_coincide_con_el_del_auditor_de_la_capa_desatendida() -> None:
    """Dos pisos distintos para la misma pregunta son dos verdades: el generador bloquea lo que el auditor mandaría a revisión."""
    from sky_claw.local.parallax_unattended.auditor import SD_MINIMA

    assert lote.DESVIACION_MINIMA_DE_ALTURA == SD_MINIMA


def test_el_piso_de_contenido_no_entra_a_la_procedencia() -> None:
    """Decide si se escribe, no qué bytes salen: tocarlo no puede invalidar las cachés."""
    assert "desviacion" not in json.dumps(ParametrosDelLote().a_parametros_de_procedencia())


async def test_un_archivo_ilegible_no_frena_a_los_demas(escenario: Escenario) -> None:
    buena = escenario.normal("muro01")
    rota = escenario.normal("muro02")
    rota.ruta_absoluta.write_bytes(b"esto no es una imagen")

    informe = await escenario.lote([rota, buena])

    assert _estados(informe) == {
        rota.ruta_de_salida: EstadoDeArchivo.NO_PROCESADA,
        buena.ruta_de_salida: EstadoDeArchivo.ESCRITA,
    }
    assert "no se pudo leer" in informe.archivos[0].detalle
    assert not informe.completo


@pytest.mark.parametrize("convencion", list(ConvencionNormal))
@pytest.mark.parametrize("filtro", list(FiltroDeIntegracion))
async def test_neutra_uniforme_con_alfa_variable_no_tapa_una_salida_anterior(
    escenario: Escenario, convencion: ConvencionNormal, filtro: FiltroDeIntegracion
) -> None:
    previa = escenario.normal("muro01")
    await escenario.lote([previa])
    destino = escenario.disco(previa.ruta_de_salida)
    original = destino.read_bytes()
    pixeles = np.full((64, 64, 4), (128, 127, 255, 0), dtype=np.uint8)
    pixeles[1::2, :, 3] = 255  # En RGBA el alfa de otra señal no es dirección.
    imagen.fromarray(pixeles).save(previa.ruta_absoluta)
    inclinada = escenario.normal("muro02")
    pixeles[:, :, 0] = 173
    imagen.fromarray(pixeles).save(inclinada.ruta_absoluta)
    parametros = ParametrosDelLote(convencion=convencion, filtro=filtro, bordes=Bordes.NEUMANN, escribir_revision=True)
    informe = await escenario.lote([previa, inclinada], parametros=parametros)
    assert _estados(informe) == {
        previa.ruta_de_salida: EstadoDeArchivo.EN_REVISION,
        inclinada.ruta_de_salida: EstadoDeArchivo.ESCRITA,
    }
    assert informe.completo and "rango" in informe.archivos[0].detalle
    assert informe.archivos[0].motivos == (lote.MOTIVO_SIN_CONTENIDO,)
    assert informe.archivos[0].salida_anterior is not None
    assert destino.read_bytes() == original
    assert len(escenario.exportador.alturas) == 2


async def test_una_textura_plana_no_tiene_relieve_que_exportar(escenario: Escenario) -> None:
    plana = escenario.normal("muro01")
    imagen.fromarray(np.full((64, 64, 3), (128, 128, 255), dtype=np.uint8), mode="RGB").save(plana.ruta_absoluta)

    informe = await escenario.lote([plana])

    assert informe.completo and informe.archivos[0].estado is EstadoDeArchivo.EN_REVISION
    assert informe.archivos[0].motivos == (lote.MOTIVO_SIN_CONTENIDO,)
    assert "rango" in informe.archivos[0].detalle
    assert escenario.exportador.alturas == []
    assert not escenario.raiz.exists()


@pytest.mark.parametrize("bordes", list(Bordes))
@pytest.mark.parametrize("escribir", [False, True])
async def test_la_neutra_no_publica_nada_pero_permite_retirar_otras_salidas_solo_si_se_pidio(
    escenario: Escenario, bordes: Bordes, escribir: bool
) -> None:
    plana = escenario.normal("incluida")
    fuera = escenario.normal("anterior")
    await escenario.lote([plana, fuera])
    anterior = escenario.disco(plana.ruta_de_salida).read_bytes()
    escenario.exportador.alturas.clear()
    imagen.new("RGB", (64, 64), (127, 128, 255)).save(plana.ruta_absoluta)
    for retirar in (False, True):
        parametros = ParametrosDelLote(bordes=bordes, escribir_revision=escribir, retirar_no_incluidas=retirar)
        informe = await escenario.lote([plana], parametros=parametros, decisor=lambda _: _AUTOACEPTAR)
        (r,) = informe.archivos
        assert informe.completo
        assert r.estado is EstadoDeArchivo.EN_REVISION and r.veredicto is Veredicto.REVIEW
        assert r.motivos == (lote.MOTIVO_SIN_CONTENIDO,)
        assert r.metricas is None and r.amplitud is None
        assert r.efecto is None and r.sha256_salida is None
        assert not escenario.exportador.alturas
        assert escenario.disco(plana.ruta_de_salida).read_bytes() == anterior
        assert informe.retiradas == ((fuera.ruta_de_salida,) if retirar else ())
        assert escenario.disco(fuera.ruta_de_salida).exists() is not retirar
        assert "anterior" in r.detalle
        if retirar:
            assert r.salida_anterior is not None
            assert r.salida_anterior.sha256_salida == hashlib.sha256(anterior).hexdigest()
        else:
            # La corrida de solo revisión no abre el escritor ni certifica un DDS sin comprobarlo.
            assert r.salida_anterior is None and informe.conservadas == ()


async def test_una_neutra_no_oculta_otra_entrada_rota_ni_autoriza_retiros_en_ese_caso(escenario: Escenario) -> None:
    previa = escenario.normal("previa")
    await escenario.lote([previa])
    anterior = escenario.disco(previa.ruta_de_salida).read_bytes()
    neutra = escenario.normal("plana")
    imagen.new("RGB", (64, 64), (128, 127, 255)).save(neutra.ruta_absoluta)
    rota = escenario.normal("ilegible")
    rota.ruta_absoluta.write_bytes(b"roto")
    informe = await escenario.lote([neutra, rota], parametros=ParametrosDelLote(retirar_no_incluidas=True))
    assert not informe.completo and not informe.retiradas
    assert _estados(informe) == {
        neutra.ruta_de_salida: EstadoDeArchivo.EN_REVISION,
        rota.ruta_de_salida: EstadoDeArchivo.NO_PROCESADA,
    }
    assert escenario.disco(previa.ruta_de_salida).read_bytes() == anterior


@pytest.mark.parametrize("preparar", ["retiro", "otra_textura"])
async def test_una_neutra_conserva_el_aviso_si_se_interrumpe_la_escritura(escenario: Escenario, preparar: str) -> None:
    previa = escenario.normal("previa")
    await escenario.lote([previa])
    destino = escenario.disco(previa.ruta_de_salida)
    original = destino.read_bytes()
    imagen.new("RGB", (64, 64), (127, 128, 255)).save(previa.ruta_absoluta)

    def interrumpir() -> None:
        raise OSError("falló la comprobación de origen")

    entradas = [previa] if preparar == "retiro" else [previa, escenario.normal("otra")]
    informe = await escenario.lote(
        entradas,
        parametros=ParametrosDelLote(retirar_no_incluidas=preparar == "retiro", escribir_revision=True),
        antes_de_escribir=interrumpir,
    )
    assert informe.interrupcion and not informe.completo
    assert destino.read_bytes() == original
    retenida = informe.archivos[0]
    assert retenida.estado is EstadoDeArchivo.EN_REVISION and retenida.salida_anterior is None
    assert "puede seguir en uso" in retenida.detalle


async def test_la_pendiente_periodica_sin_altura_no_se_disfraza_de_neutra(escenario: Escenario) -> None:
    inclinada = escenario.normal("inclinada")
    imagen.new("RGB", (64, 64), (172, 128, 247)).save(inclinada.ruta_absoluta)
    informe = await escenario.lote([inclinada])
    assert not informe.completo and informe.archivos[0].estado is EstadoDeArchivo.NO_PROCESADA
    assert lote.MOTIVO_SIN_CONTENIDO not in informe.archivos[0].motivos


async def test_un_lado_que_no_es_potencia_de_2_falla_su_ruta_con_el_motivo_del_exportador(escenario: Escenario) -> None:
    rara = escenario.normal("muro01", n=48)
    buena = escenario.normal("muro02")

    informe = await escenario.lote([rara, buena])

    assert _estados(informe) == {
        rara.ruta_de_salida: EstadoDeArchivo.NO_PROCESADA,
        buena.ruta_de_salida: EstadoDeArchivo.ESCRITA,
    }
    assert "potencia" in informe.archivos[0].detalle.lower() or "dimension" in informe.archivos[0].detalle.lower()


async def test_un_exportador_que_falla_falla_esa_ruta_y_el_lote_sigue(escenario: Escenario) -> None:
    llamadas = 0

    async def exportador(altura: Any) -> _ResultadoDelExportador:
        nonlocal llamadas
        llamadas += 1
        if llamadas == 1:
            raise ExportError("texconv terminó con código 1")
        return await escenario.exportador(altura)

    a, b = escenario.normal("muro01"), escenario.normal("muro02", fase=1.0)

    informe = await escenario.lote([a, b], exportador=exportador)

    assert _estados(informe) == {
        a.ruta_de_salida: EstadoDeArchivo.NO_PROCESADA,
        b.ruta_de_salida: EstadoDeArchivo.ESCRITA,
    }
    assert "código 1" in informe.archivos[0].detalle


async def test_una_imagen_danada_despues_de_la_cabecera_no_frena_a_las_demas(escenario: Escenario) -> None:
    """Pillow la abre bien y recién al leer los píxeles lanza ``IndexError``: antes escapaba y se perdía el lote entero."""
    danada, buena = escenario.normal("muro01"), escenario.normal("muro02")
    crudo = danada.ruta_absoluta.read_bytes()
    trozo_vacio = b"\x00\x00\x00\x00iCCP" + zlib.crc32(b"iCCP").to_bytes(4, "big")
    danada.ruta_absoluta.write_bytes(crudo[:-12] + trozo_vacio + crudo[-12:])  # justo antes del ``IEND``, que mide 12

    informe = await escenario.lote([danada, buena])

    assert _estados(informe) == {
        danada.ruta_de_salida: EstadoDeArchivo.NO_PROCESADA,
        buena.ruta_de_salida: EstadoDeArchivo.ESCRITA,
    }
    assert informe.archivos[0].detalle.startswith("ArchivoNormalInvalidoError: ")
    assert not informe.completo


def _sin_memoria_de_numpy() -> MemoryError:
    """El error REAL de numpy al pedir más de lo que hay: una subclase privada de ``MemoryError`` que dice cuánto pidió."""
    with pytest.raises(MemoryError) as capturado:
        np.empty((1 << 50,), dtype=np.float64)  # 8 PiB: ningún sistema los da, y falla al instante sin tocar la memoria
    return capturado.value


@pytest.mark.parametrize("etapa", ["medir", "exportar"])
@pytest.mark.parametrize(
    ("fabricar", "motivo"),
    [(MemoryError, "sin más detalle"), (_sin_memoria_de_numpy, "Unable to allocate 8.00 PiB")],
    ids=["de-python", "de-numpy"],
)
async def test_quedarse_sin_memoria_con_una_textura_falla_esa_ruta_y_el_lote_sigue(
    escenario: Escenario,
    monkeypatch: pytest.MonkeyPatch,
    etapa: str,
    fabricar: Callable[[], MemoryError],
    motivo: str,
) -> None:
    """Una 4096² pide varios GiB y la siguiente puede ser de 1024²: que la grande no entre no puede llevarse a las demás.

    Se prueba en las DOS etapas que corren por textura (medir y exportar) y el detalle se entiende sin saber de Python:
    ``str(MemoryError())`` es vacío y el informe diría «MemoryError: » y nada más.
    """
    grande, buena = escenario.normal("muro01", n=128), escenario.normal("muro02", fase=1.0)
    integrar_de_verdad = lote.integrar

    def integrar(normal: Any, **kwargs: Any) -> Any:
        if etapa == "medir" and normal.shape[0] == 128:
            raise fabricar()
        return integrar_de_verdad(normal, **kwargs)

    async def exportador(altura: Any) -> _ResultadoDelExportador:
        if etapa == "exportar" and altura.shape[0] == 128:
            raise fabricar()
        return await escenario.exportador(altura)

    monkeypatch.setattr(lote, "integrar", integrar)

    informe = await escenario.lote([grande, buena], exportador=exportador)

    assert _estados(informe) == {
        grande.ruta_de_salida: EstadoDeArchivo.NO_PROCESADA,
        buena.ruta_de_salida: EstadoDeArchivo.ESCRITA,
    }
    detalle = informe.archivos[0].detalle
    assert detalle.startswith("MemoryError: no alcanzó la memoria") and motivo in detalle
    # Y qué hacer, incluida la salida para la máquina que no llega ni cerrando todo.
    assert "cerrá otros programas" in detalle and "menor resolución" in detalle
    assert escenario.disco(buena.ruta_de_salida).is_file() and not escenario.disco(grande.ruta_de_salida).exists()
    assert not informe.completo


async def test_la_confianza_del_decodificador_se_libera_antes_de_integrar(
    escenario: Escenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    # El lote solo usa la normal y el formato. Retener la confianza suma 512 MiB durante el cálculo de una 8K.
    decodificar = NormalDecoder.decode
    integrar = lote.integrar
    referencias: list[weakref.ref[Any]] = []
    retenida: list[bool] = []

    def observar_decodificacion(self: NormalDecoder, ruta: pathlib.Path) -> Any:
        resultado = decodificar(self, ruta)
        referencias.append(weakref.ref(resultado.confidence))
        return resultado

    def observar_integracion(normal: Any, **kwargs: Any) -> Any:
        retenida.append(referencias[-1]() is not None)
        return integrar(normal, **kwargs)

    monkeypatch.setattr(NormalDecoder, "decode", observar_decodificacion)
    monkeypatch.setattr(lote, "integrar", observar_integracion)
    informe = await escenario.lote([escenario.normal("muro01")])
    assert informe.completo and retenida == [False]


async def test_la_memoria_de_la_textura_que_no_entro_se_suelta_antes_de_seguir(
    escenario: Escenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contener el error no alcanza si se queda con los arrays (los retiene su traceback): la que sigue se quedaría sin memoria
    por culpa de la anterior. Se mira con referencias débiles y SIN pedirle nada al recolector.

    El hilo que midió puede tardar en soltar la excepción que le pasó al bucle de eventos (con la máquina cargada, la siguiente
    textura arrancaba antes). Acá ese peor caso es seguro y no una carrera: si el ``MemoryError`` cruza, queda retenido.
    """
    cruzaron: list[BaseException] = []
    a_un_hilo_de_verdad = asyncio.to_thread
    integrar_de_verdad = lote.integrar
    de_la_que_fallo: list[weakref.ref[Any]] = []
    seguian_vivos: list[bool] = []

    async def a_un_hilo(funcion: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return await a_un_hilo_de_verdad(funcion, *args, **kwargs)
        except MemoryError as exc:
            cruzaron.append(exc)
            raise

    def integrar(normal: Any, **kwargs: Any) -> Any:
        if not de_la_que_fallo:
            intermedio = np.zeros((256, 256))
            de_la_que_fallo.extend((weakref.ref(normal), weakref.ref(intermedio)))
            raise MemoryError
        seguian_vivos.append(any(referencia() is not None for referencia in de_la_que_fallo))
        return integrar_de_verdad(normal, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", a_un_hilo)
    monkeypatch.setattr(lote, "integrar", integrar)

    informe = await escenario.lote([escenario.normal("muro01"), escenario.normal("muro02", fase=1.0)])

    assert [x.estado for x in informe.archivos] == [EstadoDeArchivo.NO_PROCESADA, EstadoDeArchivo.ESCRITA]
    assert cruzaron == [] and seguian_vivos == [False]


@pytest.mark.parametrize("como_termina", ["escrita", "falla-al-exportar", "en-revision", "sin-contenido"])
async def test_la_altura_de_una_textura_no_sigue_viva_mientras_se_mide_la_siguiente(
    escenario: Escenario, monkeypatch: pytest.MonkeyPatch, como_termina: str
) -> None:
    """Son 128 MiB en una 4096², y se suman al pico de la que sigue. Los casos son TODAS las formas en que una textura medida
    termina la fase de cálculo: soltarla solo cuando falla dejaría a las otras tres reteniéndola.

    Se mide en el hilo del bucle a propósito: el de ``to_thread`` retiene un instante más lo que ya entregó, y con la máquina
    cargada la siguiente textura arrancaba antes de que lo soltara. Así solo puede retenerla la fase de cálculo.
    """
    medir_de_verdad = lote._medir
    anterior: list[weakref.ref[Any]] = []
    seguia_viva: list[bool] = []

    def medir(*args: Any, **kwargs: Any) -> Any:
        seguia_viva.extend(referencia() is not None for referencia in anterior)
        medida = medir_de_verdad(*args, **kwargs)
        anterior.append(weakref.ref(medida.altura))
        return medida

    async def en_este_hilo(funcion: Any, *args: Any, **kwargs: Any) -> Any:
        return funcion(*args, **kwargs)

    async def exportador(altura: Any) -> Any:  # el doble de siempre guarda las alturas, y acá se mira quién las retiene
        if como_termina == "falla-al-exportar":
            raise MemoryError
        return _ResultadoDelExportador(datos=b"BC4:" + hashlib.sha256(altura.tobytes()).digest())

    monkeypatch.setattr(asyncio, "to_thread", en_este_hilo)
    monkeypatch.setattr(lote, "_medir", medir)
    if como_termina == "sin-contenido":
        monkeypatch.setattr(lote, "tiene_contenido", lambda _amplitud: False)

    informe = await escenario.lote(
        [escenario.normal("muro01"), escenario.normal("muro02", fase=1.0)],
        exportador=exportador,
        parametros=ParametrosDelLote(escribir_revision=como_termina != "en-revision"),
    )

    esperado = {"escrita": EstadoDeArchivo.ESCRITA, "falla-al-exportar": EstadoDeArchivo.NO_PROCESADA}
    assert {x.estado for x in informe.archivos} == {esperado.get(como_termina, EstadoDeArchivo.EN_REVISION)}
    assert seguia_viva == [False]


async def test_un_archivo_ajeno_en_la_ruta_de_salida_no_se_pisa(escenario: Escenario) -> None:
    normal = escenario.normal("muro01")
    ajeno = escenario.disco(normal.ruta_de_salida)
    ajeno.parent.mkdir(parents=True)
    ajeno.write_bytes(b"AUTORAL")

    informe = await escenario.lote([normal])

    assert informe.archivos[0].estado is EstadoDeArchivo.NO_ESCRITA
    assert informe.archivos[0].efecto is EfectoDeSalida.PRESERVADA
    assert ajeno.read_bytes() == b"AUTORAL"
    assert not informe.completo  # una salida que el escritor no pudo dejar es un fallo del lote


def test_cada_estado_del_vocabulario_cerrado_tiene_un_caso_en_este_archivo() -> None:
    """Si alguien agrega un estado a ``EstadoDeArchivo`` sin un caso, este test se lo recuerda."""
    cubiertos = {
        EstadoDeArchivo.ESCRITA,  # test_el_lote_publica_las_salidas_y_las_describe_en_el_informe
        EstadoDeArchivo.EN_REVISION,  # test_sin_umbrales_todo_es_revision_y_no_se_escribe_nada_sin_pedirlo
        EstadoDeArchivo.NO_PROCESADA,  # test_un_archivo_ilegible_no_frena_a_los_demas
        EstadoDeArchivo.NO_ESCRITA,  # test_un_archivo_ajeno_en_la_ruta_de_salida_no_se_pisa
        EstadoDeArchivo.SIN_CONFIRMAR,  # test_un_corte_de_la_escritura_nunca_escapa_del_lote_y_deja_el_censo_de_lo_dudoso
    }
    assert set(EstadoDeArchivo) == cubiertos


# ---------------------------------------------------------------------------
# La frontera de la escritura (#834 ítem 2): un corte no escapa del lote
# ---------------------------------------------------------------------------


def _cortar_la_escritura(monkeypatch: pytest.MonkeyPatch, excepcion: BaseException, *, en_la_llamada: int) -> None:
    """Hace que ``SesionDeSalida._asegurar_lock`` lance *excepcion* a partir de su llamada número *en_la_llamada* (desde 1)."""
    real = SesionDeSalida._asegurar_lock
    llamadas = {"n": 0}

    async def cortada(self: Any) -> None:
        llamadas["n"] += 1
        if llamadas["n"] >= en_la_llamada:
            raise excepcion
        await real(self)

    monkeypatch.setattr(SesionDeSalida, "_asegurar_lock", cortada)


#: Llamadas a ``_asegurar_lock`` que se ejercen. ``test_los_puntos_de_corte_cubren_todas_las_llamadas_de_una_escritura_normal`` obliga a
#: ampliarlo si el escritor agrega una: un punto de corte sin caso sería un hermano sin cubrir.
_PUNTOS_DE_CORTE = range(1, 11)


async def test_los_puntos_de_corte_cubren_todas_las_llamadas_de_una_escritura_normal(
    escenario: Escenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = SesionDeSalida._asegurar_lock
    llamadas = {"n": 0}

    async def contada(self: Any) -> None:
        llamadas["n"] += 1
        await real(self)

    monkeypatch.setattr(SesionDeSalida, "_asegurar_lock", contada)

    informe = await escenario.lote([escenario.normal("muro01"), escenario.normal("muro02", fase=1.0)])

    assert informe.completo
    assert 0 < llamadas["n"] < max(_PUNTOS_DE_CORTE), (
        f"la escritura llama {llamadas['n']} veces a _asegurar_lock y los puntos de corte llegan a {max(_PUNTOS_DE_CORTE)}: ampliá el rango"
    )


def test_los_errores_de_una_textura_son_exactamente_estos() -> None:
    """Congela la familia por igualdad literal, como la de la escritura: ampliarla o recortarla es una decisión."""
    assert (
        NormalDecodeError,
        IntegracionError,
        GateError,
        ExportError,
        SalidaGestionadaError,
        lote.OrigenInvalidoError,
        OSError,
        MemoryError,
    ) == lote.ERRORES_POR_ARCHIVO
    assert "ERRORES_POR_ARCHIVO" in lote.__all__


def test_los_errores_de_la_escritura_son_exactamente_el_candado_el_disco_y_la_memoria() -> None:
    """Congela la familia por igualdad literal: ampliarla o recortarla es una decisión, no un descuido."""
    assert (LockError, OSError, MemoryError) == lote.ERRORES_DE_LA_ESCRITURA
    assert "ERRORES_DE_LA_ESCRITURA" in lote.__all__
    # Lo que el escritor levanta SIN haber tocado nada sigue siendo un error de uso: no se disfraza de «sin confirmar».
    for uso in (SalidaOcupadaError, SalidaNoEscribibleError, LoteInvalidoError):
        assert not issubclass(uso, lote.ERRORES_DE_LA_ESCRITURA), uso
    assert issubclass(LockLeaseLostError, LockError) and issubclass(LockAcquisitionError, LockError)


@pytest.mark.parametrize(
    "excepcion",
    [
        LockLeaseLostError("lease perdida (simulada)"),
        LockError("candado (simulado)"),
        OSError("disco (simulado)"),
        MemoryError("memoria (simulada)"),
    ],
    ids=lambda e: type(e).__name__,
)
@pytest.mark.parametrize("llamada", _PUNTOS_DE_CORTE)
async def test_un_corte_de_la_escritura_nunca_escapa_del_lote_y_deja_el_censo_de_lo_dudoso(
    escenario: Escenario, monkeypatch: pytest.MonkeyPatch, excepcion: BaseException, llamada: int
) -> None:
    """Se corta en CADA punto donde la sesión vuelve a pedir el lock (entrada, intención, una por acción, compromiso, limpieza)
    y con cada tipo de la familia. En todos: ni excepción ni informe a medias, y la corrida siguiente lo recupera."""
    a, b = escenario.normal("muro01"), escenario.normal("muro02", fase=1.0)
    _cortar_la_escritura(monkeypatch, excepcion, en_la_llamada=llamada)

    informe = await escenario.lote([a, b])

    if informe.interrupcion is None:  # el corte cayó después de la última llamada: el lote terminó entero
        assert informe.completo and all(x.estado is EstadoDeArchivo.ESCRITA for x in informe.archivos)
    else:
        assert informe.interrupcion.startswith(f"{type(excepcion).__name__}: ")
        assert ("no alcanzó la memoria" in informe.interrupcion) is isinstance(excepcion, MemoryError)
        assert not informe.completo
        assert {x.estado for x in informe.archivos} == {EstadoDeArchivo.SIN_CONFIRMAR}
        assert all(x.efecto is None and "volvé a correr" in x.detalle for x in informe.archivos)
        assert informe.otras_rutas == ()
        assert informe.a_diccionario()["interrupcion"] == informe.interrupcion
    if llamada == 1:
        assert informe.interrupcion is not None

    monkeypatch.undo()
    siguiente = await escenario.lote([a, b])  # la sesión nueva recupera lo que haya quedado a medias
    assert siguiente.completo and siguiente.interrupcion is None
    assert all(x.estado is EstadoDeArchivo.ESCRITA for x in siguiente.archivos)
    assert escenario.disco(a.ruta_de_salida).is_file() and escenario.disco(b.ruta_de_salida).is_file()


async def test_un_corte_en_un_lote_que_solo_retira_no_es_completo_aunque_ninguna_textura_quede_sin_confirmar(
    escenario: Escenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    vieja, nueva = escenario.normal("muro01"), escenario.normal("muro02", fase=1.0)
    await escenario.lote([vieja])
    _cortar_la_escritura(monkeypatch, LockLeaseLostError("lease perdida (simulada)"), en_la_llamada=1)

    # ``escribir_revision=False``: la textura nueva queda en revisión y no se le entrega nada al escritor, pero retirar abre la sesión.
    informe = await escenario.lote([nueva], parametros=ParametrosDelLote(retirar_no_incluidas=True))

    assert [x.estado for x in informe.archivos] == [EstadoDeArchivo.EN_REVISION]
    assert informe.interrupcion is not None and not informe.completo


@pytest.mark.parametrize(
    "uso",
    [SalidaNoEscribibleError("no admisible"), SalidaOcupadaError("otra instancia")],
    ids=lambda e: type(e).__name__,
)
async def test_un_error_de_uso_del_escritor_sigue_subiendo(
    escenario: Escenario, monkeypatch: pytest.MonkeyPatch, uso: BaseException
) -> None:
    _cortar_la_escritura(monkeypatch, uso, en_la_llamada=1)

    with pytest.raises(type(uso)):
        await escenario.lote([escenario.normal("muro01")])


# ---------------------------------------------------------------------------
# Los parámetros viajan IGUALES a la integración y a las métricas
# ---------------------------------------------------------------------------


async def test_bordes_y_escalas_son_los_mismos_en_la_integracion_y_en_cada_metrica(
    escenario: Escenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    vistos: dict[str, dict[str, Any]] = {}

    def espiar(nombre: str) -> None:
        original = getattr(lote, nombre)

        def envoltura(*args: Any, **kwargs: Any) -> Any:
            vistos[nombre] = {k: v for k, v in kwargs.items() if k in ("bordes", "escala_x", "escala_y")}
            return original(*args, **kwargs)

        monkeypatch.setattr(lote, nombre, envoltura)

    for nombre in ("integrar", "acuerdo_normal", "residuo_de_integrabilidad"):
        espiar(nombre)
    parametros = ParametrosDelLote(bordes=Bordes.NEUMANN, escala_x=2.0, escala_y=-1.0, escribir_revision=True)

    await escenario.lote([escenario.normal("muro01")], parametros=parametros)

    esperado = {"bordes": Bordes.NEUMANN, "escala_x": 2.0, "escala_y": -1.0}
    assert vistos == {
        "integrar": esperado,
        "acuerdo_normal": esperado,
        "residuo_de_integrabilidad": esperado,
    }


async def test_la_convencion_de_la_fuente_llega_al_decodificador_y_a_la_procedencia(
    escenario: Escenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    convenciones: list[ConvencionNormal] = []
    decodificar = NormalDecoder.decode

    def espiar(self: NormalDecoder, path: Any) -> Any:
        convenciones.append(self.source_convention)
        return decodificar(self, path)

    monkeypatch.setattr(NormalDecoder, "decode", espiar)
    parametros = ParametrosDelLote(convencion=ConvencionNormal.OPENGL, escribir_revision=True)

    await escenario.lote([escenario.normal("muro01")], parametros=parametros)

    assert convenciones == [ConvencionNormal.OPENGL]
    assert json.loads(escenario.manifiesto().entradas[0].procedencia.parametros)["convencion"] == "opengl"


async def test_los_percentiles_llegan_a_la_normalizacion(escenario: Escenario) -> None:
    parametros = ParametrosDelLote(
        normalizacion=ModoNormalizacion.PERCENTILES, percentil_bajo=5.0, percentil_alto=95.0, escribir_revision=True
    )

    await escenario.lote([escenario.normal("muro01")], parametros=parametros)

    entrada = escenario.manifiesto().entradas[0]
    cargados = json.loads(entrada.procedencia.parametros)
    assert (cargados["normalizacion"], cargados["percentil_bajo"], cargados["percentil_alto"]) == (
        "percentiles",
        5.0,
        95.0,
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {
            "normalizacion": ModoNormalizacion.PERCENTILES
        },  # sin percentiles: no hay valor por defecto (ADR 0014 §4 y §6)
        {"percentil_bajo": 5.0, "percentil_alto": 95.0},  # MIN_MAX no usa percentiles
        {"normalizacion": ModoNormalizacion.PERCENTILES, "percentil_bajo": 90.0, "percentil_alto": 10.0},
        {"escala_x": 0.0},
        {"escala_y": float("nan")},
        {"bordes": "periodicos"},
        {"convencion": "directx"},
        {"escribir_revision": 1},
    ],
)
def test_los_parametros_invalidos_se_rechazan_al_construirlos(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ParametrosDelLoteInvalidosError):
        ParametrosDelLote(**kwargs)


# ---------------------------------------------------------------------------
# Corridas anteriores: se conservan salvo pedido
# ---------------------------------------------------------------------------


async def test_una_salida_previa_ausente_no_se_intenta_reconstruir_sin_fuente(escenario: Escenario) -> None:
    previa = escenario.normal("vieja")
    nueva = escenario.normal("nueva", fase=1.0)
    await escenario.lote([previa])
    escenario.disco(previa.ruta_de_salida).unlink()

    informe = await escenario.lote([nueva])

    assert informe.completo
    assert [(r.ruta, r.efecto) for r in informe.otras_rutas] == [(previa.ruta_de_salida, EfectoDeSalida.SOLTADA)]
    assert [e.ruta for e in escenario.manifiesto().entradas] == [nueva.ruta_de_salida]
    assert escenario.disco(nueva.ruta_de_salida).is_file()
    assert not escenario.disco(previa.ruta_de_salida).exists()


@pytest.mark.parametrize("problema", ["sin_contenido", "neutra", "ilegible", "revision"])
async def test_la_salida_previa_de_una_entrada_retenida_no_duplica_la_ruta_en_el_informe(
    escenario: Escenario, problema: str
) -> None:
    from sky_claw.local.parallax_unattended import VeredictoDelLote, decidir_corrida, dictar
    from sky_claw.local.parallax_unattended.auditor import auditar
    from tests.test_native_parallax_export import _dds

    async def exportar(altura: Any) -> _ResultadoDelExportador:
        # Un BC4 con relieve en todos los bloques y cadena completa. El doble de Escenario solo escribe una huella.
        lado = altura.shape[0]
        plantilla = _dds(lado, lado, lado.bit_length())
        bloque = bytes.fromhex("ff 00 88 c6 fa 88 c6 fa")
        return _ResultadoDelExportador(plantilla[:128] + bloque * ((len(plantilla) - 128) // 8))

    previa = escenario.normal("muro")
    await escenario.lote([previa], exportador=exportar)
    anterior = escenario.disco(previa.ruta_de_salida).read_bytes()
    if problema == "sin_contenido":
        _escribir_normal_casi_plana(previa.ruta_absoluta)
    elif problema == "neutra":
        imagen.new("RGB", (64, 64), (128, 127, 255)).save(previa.ruta_absoluta)
    elif problema == "ilegible":
        previa.ruta_absoluta.write_bytes(b"normal rota")

    informe = await escenario.lote(
        [previa, escenario.normal("otra")],
        parametros=ParametrosDelLote(escribir_revision=problema != "revision", retirar_no_incluidas=True),
        exportador=exportar,
    )

    assert escenario.disco(previa.ruta_de_salida).read_bytes() == anterior
    assert not informe.otras_rutas
    assert "anterior" in informe.archivos[0].detalle
    datos = {
        **informe.a_diccionario(),
        "corrida": {"id": "a" * 32, "inicio": "ayer", "fin": "hoy", "estado": "TERMINADA"},
        "omitidas_al_enumerar": [],
        "perfil": None,
    }
    decision = dictar(datos)
    assert decision.veredicto is (VeredictoDelLote.FAIL if problema == "ilegible" else VeredictoDelLote.REVIEW)
    ruta = escenario.base / "informe.json"
    ruta.write_text(json.dumps(datos), encoding="utf-8")
    assert decidir_corrida(ruta, escenario.raiz).veredicto is decision.veredicto
    auditoria = auditar(datos, escenario.raiz)
    # La amplitud de la medición nueva no describe el DDS que se conservó.
    assert previa.ruta_de_salida in auditoria.verificados and not auditoria.hallazgos
    assert informe.conservadas == (previa.ruta_de_salida,)
    entrada = datos["archivos"][0]
    assert entrada["efecto"] is None and entrada["sha256_salida"] is None
    assert entrada["salida_anterior"] == {
        "ruta": previa.ruta_de_salida,
        "efecto": "OMITIDA",
        "sha256_salida": hashlib.sha256(anterior).hexdigest(),
    }
    escenario.disco(previa.ruta_de_salida).write_bytes(anterior[:-1] + bytes([anterior[-1] ^ 1]))
    alterada = decidir_corrida(ruta, escenario.raiz)
    assert alterada.veredicto is VeredictoDelLote.FAIL and "huella_divergente" in alterada.detalle


async def test_las_salidas_de_corridas_anteriores_se_conservan_por_defecto(escenario: Escenario) -> None:
    a, b = escenario.normal("muro01"), escenario.normal("muro02", fase=1.0)
    await escenario.lote([a])

    informe = await escenario.lote([b])

    assert informe.conservadas == (a.ruta_de_salida,) and informe.retiradas == ()
    assert escenario.disco(a.ruta_de_salida).is_file() and escenario.disco(b.ruta_de_salida).is_file()
    assert {e.ruta for e in escenario.manifiesto().entradas} == {a.ruta_de_salida, b.ruta_de_salida}


@pytest.mark.parametrize("parcial", [False, True])
async def test_si_falla_el_calculo_no_se_retiran_salidas_previas(escenario: Escenario, parcial: bool) -> None:
    previa = escenario.normal("vigente")
    await escenario.lote([previa])
    original = escenario.disco(previa.ruta_de_salida).read_bytes()
    rota = escenario.normal("ilegible")
    rota.ruta_absoluta.write_bytes(b"no es un mapa")
    normales = [rota, escenario.normal("buena")] if parcial else [rota]

    informe = await escenario.lote(
        normales, parametros=ParametrosDelLote(escribir_revision=True, retirar_no_incluidas=True)
    )

    assert not informe.completo and not informe.retiradas
    assert escenario.disco(previa.ruta_de_salida).read_bytes() == original
    assert "retiro" in informe.archivos[0].detalle
    if parcial:
        assert informe.archivos[1].estado is EstadoDeArchivo.ESCRITA


async def test_retirar_no_incluidas_borra_solo_lo_nuestro_que_ya_no_se_pide(escenario: Escenario) -> None:
    a, b = escenario.normal("muro01"), escenario.normal("muro02", fase=1.0)
    await escenario.lote([a])

    informe = await escenario.lote([b], parametros=ParametrosDelLote(escribir_revision=True, retirar_no_incluidas=True))

    assert informe.retiradas == (a.ruta_de_salida,) and informe.conservadas == ()
    assert not escenario.disco(a.ruta_de_salida).exists() and escenario.disco(b.ruta_de_salida).is_file()
    assert {e.ruta for e in escenario.manifiesto().entradas} == {b.ruta_de_salida}


async def test_una_revision_no_escrita_no_borra_la_salida_anterior_de_esa_textura(escenario: Escenario) -> None:
    normal = escenario.normal("muro01")
    await escenario.lote([normal])
    escenario.exportador.alturas.clear()

    informe = await escenario.lote(
        [normal], parametros=ParametrosDelLote(escala_y=-1.0)
    )  # otra clave, REVIEW, sin escribir

    assert informe.archivos[0].estado is EstadoDeArchivo.EN_REVISION
    assert informe.otras_rutas == ()  # sin nada que escribir no se abre la sesión: el manifiesto ni se mira
    assert escenario.disco(normal.ruta_de_salida).is_file()
    assert [e.ruta for e in escenario.manifiesto().entradas] == [normal.ruta_de_salida]
    assert escenario.exportador.alturas == []


# ---------------------------------------------------------------------------
# Contrato de entrada
# ---------------------------------------------------------------------------


async def test_dos_entradas_con_la_misma_ruta_de_salida_se_rechazan_antes_de_tocar_nada(escenario: Escenario) -> None:
    a = escenario.normal("muro01")
    b = dataclasses.replace(
        escenario.normal("muro02"), ruta_de_salida=a.ruta_de_salida.upper().replace("TEXTURES", "textures")
    )

    with pytest.raises(LoteInvalidoError, match="misma ruta de salida"):
        await escenario.lote([a, b])

    assert escenario.exportador.alturas == [] and not escenario.raiz.exists()


async def test_un_lote_vacio_no_abre_la_salida(escenario: Escenario) -> None:
    informe = await escenario.lote([])

    assert informe.archivos == () and informe.completo
    assert not escenario.raiz.exists()


async def test_la_huella_del_origen_es_la_de_los_bytes_que_se_decodificaron(
    escenario: Escenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    normal = escenario.normal("muro01")
    decodificar = NormalDecoder.decode

    def decodificar_y_que_un_tercero_lo_cambie(self: NormalDecoder, path: Any) -> Any:
        resultado = decodificar(self, path)
        pathlib.Path(path).write_bytes(pathlib.Path(path).read_bytes() + b"\0")  # un tercero lo cambia
        return resultado

    monkeypatch.setattr(NormalDecoder, "decode", decodificar_y_que_un_tercero_lo_cambie)

    informe = await escenario.lote([normal])

    assert informe.archivos[0].estado is EstadoDeArchivo.NO_PROCESADA
    assert "cambió" in informe.archivos[0].detalle
    assert escenario.exportador.alturas == []


async def test_un_origen_que_no_es_un_archivo_regular_no_se_procesa(
    escenario: Escenario, tmp_path: pathlib.Path
) -> None:
    normal = escenario.normal("muro01")
    carpeta = dataclasses.replace(normal, ruta_absoluta=tmp_path)  # un directorio

    informe = await escenario.lote([carpeta])

    assert informe.archivos[0].estado is EstadoDeArchivo.NO_PROCESADA
    assert "archivo regular" in informe.archivos[0].detalle


async def test_el_directorio_de_trabajo_no_deja_restos_ni_siquiera_si_algo_falla(
    escenario: Escenario, tmp_path: pathlib.Path
) -> None:
    trabajo = tmp_path / "trabajo"
    trabajo.mkdir()
    a, b = escenario.normal("muro01"), escenario.normal("muro02", fase=1.0)

    await escenario.lote([a, b], directorio_de_trabajo=trabajo)
    assert list(trabajo.iterdir()) == []

    async def explota(_altura: Any) -> _ResultadoDelExportador:
        raise RuntimeError("bug del exportador, no un fallo de texconv")

    with pytest.raises(RuntimeError, match="bug del exportador"):
        await escenario.lote([escenario.normal("muro03", fase=2.0)], exportador=explota, directorio_de_trabajo=trabajo)
    assert list(trabajo.iterdir()) == []


# ---------------------------------------------------------------------------
# El informe
# ---------------------------------------------------------------------------


async def test_el_informe_es_json_estable_y_no_filtra_rutas_absolutas(escenario: Escenario) -> None:
    informe = await escenario.lote([escenario.normal("muro01"), escenario.normal("muro02", fase=1.0)])

    texto = json.dumps(informe.a_diccionario(), sort_keys=True)

    assert json.loads(texto) == informe.a_diccionario()
    assert str(escenario.base) not in texto
    cargado = json.loads(texto)
    assert cargado["conteos"] == {
        "ESCRITA": 2,
        "EN_REVISION": 0,
        "NO_PROCESADA": 0,
        "NO_ESCRITA": 0,
        "SIN_CONFIRMAR": 0,
    }
    assert cargado["archivos"][0]["metricas"]["acuerdo_p95_grados"] >= 0.0
    assert cargado["parametros"]["bordes"] == "periodicos"


def test_un_error_de_lectura_del_decodificador_es_un_error_tipado_del_modulo() -> None:
    """El lote atrapa los errores tipados de cada etapa (no ``Exception``): el vocabulario se enumera acá."""
    atrapados = set(lote.ERRORES_POR_ARCHIVO)
    assert ArchivoNormalInvalidoError.__mro__[1] in atrapados or any(
        issubclass(ArchivoNormalInvalidoError, e) for e in atrapados
    )
    codigo = pathlib.Path(lote.__file__).read_text(encoding="utf-8")
    for nodo in ast.walk(ast.parse(codigo)):
        if isinstance(nodo, ast.ExceptHandler):
            assert nodo.type is not None, "un except desnudo escondería los bugs"
            nombres = {n.id for n in ast.walk(nodo.type) if isinstance(n, ast.Name)}
            assert "Exception" not in nombres and "BaseException" not in nombres


# ---------------------------------------------------------------------------
# Segunda pasada (mutación): contratos congelados por igualdad literal
# ---------------------------------------------------------------------------


def test_los_parametros_de_procedencia_estan_congelados_por_igualdad_literal() -> None:
    """Son la parte de la clave de caché que pone el lote: cambiar un nombre o un valor por defecto invalida las cachés."""
    assert ParametrosDelLote().a_parametros_de_procedencia() == {
        "version_del_lote": "np-a0a.v1",
        "convencion": "directx",
        "bordes": "periodicos",
        "escala_x": 1.0,
        "escala_y": 1.0,
        "normalizacion": "min_max",
        "percentil_bajo": None,
        "percentil_alto": None,
    }
    completo = ParametrosDelLote(
        convencion=ConvencionNormal.OPENGL,
        bordes=Bordes.NEUMANN,
        escala_x=2,
        escala_y=-0.5,
        normalizacion=ModoNormalizacion.PERCENTILES,
        percentil_bajo=1,
        percentil_alto=99,
        escribir_revision=True,
        retirar_no_incluidas=True,
    )
    assert completo.a_diccionario() == {
        "version_del_lote": "np-a0a.v1",
        "convencion": "opengl",
        "bordes": "neumann",
        "neutro": "balance-por-eje-v1",
        "escala_x": 2.0,
        "escala_y": -0.5,
        "normalizacion": "percentiles",
        "percentil_bajo": 1.0,
        "percentil_alto": 99.0,
        "escribir_revision": True,
        "retirar_no_incluidas": True,
    }
    assert all(
        type(completo.a_parametros_de_procedencia()[k]) is float for k in ("escala_x", "escala_y", "percentil_bajo")
    )


def test_los_valores_del_lote_son_inmutables_y_con_slots() -> None:
    informe = _informe_a_mano()
    for valor in (ParametrosDelLote(), informe, informe.archivos[0], informe.otras_rutas[0]):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(valor, dataclasses.fields(valor)[0].name, None)
        assert not hasattr(valor, "__dict__")


@pytest.mark.parametrize(
    ("kwargs", "texto"),
    [
        ({"escala_x": 0.0}, "escala_x"),
        ({"escala_y": 0.0}, "escala_y"),
        ({"escala_x": 1e155}, "escala_x"),
        ({"escala_y": -1e-170}, "escala_y"),
        ({"percentil_bajo": 5.0}, "MIN_MAX no usa percentiles"),  # uno solo de los dos, con MIN_MAX
        ({"percentil_alto": 95.0}, "MIN_MAX no usa percentiles"),
        ({"normalizacion": ModoNormalizacion.PERCENTILES, "percentil_bajo": 5.0}, "percentil"),
    ],
)
def test_el_error_de_un_parametro_nombra_cual_es(kwargs: dict[str, Any], texto: str) -> None:
    with pytest.raises(ParametrosDelLoteInvalidosError, match=texto):
        ParametrosDelLote(**kwargs)


def _informe_a_mano() -> InformeDelLote:
    metricas = MetricasDeCalidad(
        acuerdo_p95_grados=3.5, signo=1, residuo_de_integrabilidad=0.25, razon_de_costura=1.5, no_finitos=0
    )
    escrita = ResultadoDeArchivo(
        "textures/a/x_n.dds",
        "textures/a/x_p.dds",
        EstadoDeArchivo.ESCRITA,
        EfectoDeSalida.PUBLICADA,
        Veredicto.REVIEW,
        ("SIN_UMBRALES",),
        metricas,
        "",
        Amplitud(percentil_bajo=2.0, valor_bajo=0.25, percentil_alto=98.0, valor_alto=0.75, desviacion=0.125),
    )
    fallida = ResultadoDeArchivo(
        "textures/a/y_n.dds",
        "textures/a/y_p.dds",
        EstadoDeArchivo.NO_PROCESADA,
        None,
        None,
        (),
        None,
        "ArchivoNormalInvalidoError: roto",
    )
    otras = (
        ResultadoDeRuta("textures/a/z_p.dds", EfectoDeSalida.OMITIDA, ""),
        ResultadoDeRuta("textures/a/w_p.dds", EfectoDeSalida.RETIRADA, "se retiró"),
    )
    return InformeDelLote(ParametrosDelLote(escribir_revision=True), (escrita, fallida), otras, ("may2026", _H_TEXCONV))


def test_el_informe_en_json_esta_congelado_por_igualdad_literal() -> None:
    assert _informe_a_mano().a_diccionario() == {
        "version_del_lote": "np-a0a.v1",
        "parametros": {
            "version_del_lote": "np-a0a.v1",
            "convencion": "directx",
            "bordes": "periodicos",
            "escala_x": 1.0,
            "escala_y": 1.0,
            "normalizacion": "min_max",
            "percentil_bajo": None,
            "percentil_alto": None,
            "escribir_revision": True,
            "retirar_no_incluidas": False,
        },
        "encoder": {"texconv_version": "may2026", "texconv_sha256": _H_TEXCONV},
        "conteos": {"ESCRITA": 1, "EN_REVISION": 0, "NO_PROCESADA": 1, "NO_ESCRITA": 0, "SIN_CONFIRMAR": 0},
        "archivos": [
            {
                "ruta_de_origen": "textures/a/x_n.dds",
                "ruta_de_salida": "textures/a/x_p.dds",
                "sha256_salida": None,
                "estado": "ESCRITA",
                "efecto": "PUBLICADA",
                "veredicto": "REVIEW",
                "motivos": ["SIN_UMBRALES"],
                "metricas": {
                    "acuerdo_p95_grados": 3.5,
                    "signo": 1,
                    "residuo_de_integrabilidad": 0.25,
                    "razon_de_costura": 1.5,
                    "no_finitos": 0,
                },
                "amplitud": {
                    "percentil_bajo": 2.0,
                    "valor_bajo": 0.25,
                    "percentil_alto": 98.0,
                    "valor_alto": 0.75,
                    "desviacion": 0.125,
                },
                "detalle": "",
            },
            {
                "ruta_de_origen": "textures/a/y_n.dds",
                "ruta_de_salida": "textures/a/y_p.dds",
                "sha256_salida": None,
                "estado": "NO_PROCESADA",
                "efecto": None,
                "veredicto": None,
                "motivos": [],
                "metricas": None,
                "amplitud": None,
                "detalle": "ArchivoNormalInvalidoError: roto",
            },
        ],
        "otras_rutas": [
            {"ruta": "textures/a/z_p.dds", "efecto": "OMITIDA", "detalle": "", "sha256_salida": None},
            {"ruta": "textures/a/w_p.dds", "efecto": "RETIRADA", "detalle": "se retiró", "sha256_salida": None},
        ],
        "interrupcion": None,
    }


def test_un_informe_sin_encoder_y_con_metricas_no_finitas_sigue_siendo_json_valido() -> None:
    metricas = MetricasDeCalidad(
        acuerdo_p95_grados=float("inf"),
        signo=-1,
        residuo_de_integrabilidad=float("nan"),
        razon_de_costura=1.0,
        no_finitos=3,
    )
    archivo = ResultadoDeArchivo("a", "b", EstadoDeArchivo.EN_REVISION, None, Veredicto.REVIEW, ("X",), metricas, "d")
    informe = InformeDelLote(ParametrosDelLote(), (archivo,), (), None)

    cargado = json.loads(json.dumps(informe.a_diccionario(), allow_nan=False))  # allow_nan=False rechaza NaN e inf

    assert cargado["encoder"] is None
    assert cargado["archivos"][0]["metricas"] == {
        "acuerdo_p95_grados": None,
        "signo": -1,
        "residuo_de_integrabilidad": None,
        "razon_de_costura": 1.0,
        "no_finitos": 3,
    }


def test_completo_conservadas_y_retiradas_se_derivan_de_los_estados_y_los_efectos() -> None:
    def archivo(estado: EstadoDeArchivo) -> ResultadoDeArchivo:
        return ResultadoDeArchivo("o", "s", estado, None, None, (), None, "")

    def informe(*estados: EstadoDeArchivo, otras: tuple[ResultadoDeRuta, ...] = ()) -> InformeDelLote:
        return InformeDelLote(ParametrosDelLote(), tuple(archivo(e) for e in estados), otras, None)

    assert informe().completo
    assert informe(EstadoDeArchivo.ESCRITA, EstadoDeArchivo.EN_REVISION).completo
    assert not informe(EstadoDeArchivo.NO_PROCESADA).completo
    assert not informe(EstadoDeArchivo.ESCRITA, EstadoDeArchivo.NO_ESCRITA).completo
    assert not informe(EstadoDeArchivo.ESCRITA, EstadoDeArchivo.SIN_CONFIRMAR).completo
    # Una interrupción declarada no es un lote completo aunque ninguna textura figure como sin confirmar (un lote que solo retiraba).
    assert not InformeDelLote(ParametrosDelLote(), (), (), None, interrupcion="LockLeaseLostError: x").completo
    otras = (
        ResultadoDeRuta("b", EfectoDeSalida.OMITIDA, ""),
        ResultadoDeRuta("a", EfectoDeSalida.OMITIDA, ""),
        ResultadoDeRuta("c", EfectoDeSalida.RETIRADA, ""),
        ResultadoDeRuta("d", EfectoDeSalida.PRESERVADA, ""),
    )
    resumen = informe(EstadoDeArchivo.ESCRITA, otras=otras)
    assert resumen.conservadas == ("a", "b") and resumen.retiradas == ("c",)
    assert resumen.contar() == {
        EstadoDeArchivo.ESCRITA: 1,
        EstadoDeArchivo.EN_REVISION: 0,
        EstadoDeArchivo.NO_PROCESADA: 0,
        EstadoDeArchivo.NO_ESCRITA: 0,
        EstadoDeArchivo.SIN_CONFIRMAR: 0,
    }


@pytest.mark.parametrize("efecto", list(EfectoDeSalida), ids=lambda e: e.name)
def test_completo_cuenta_las_otras_rutas_que_el_escritor_no_pudo_hacer(efecto: EfectoDeSalida) -> None:
    """Una salida anterior que el escritor no pudo retirar o dejar no es un lote completo.

    El caso real: ``--retirar-no-incluidas`` falla al borrar un ``_p`` que el operador quería fuera. El archivo sigue activo en el
    juego, y ``completo`` (que solo miraba ``archivos``) lo daba por bueno: la CLI salía con 0. Se enumeran TODOS los efectos
    del escritor, no solo los dos que hoy fallan: un efecto nuevo obliga a decidir de qué lado cae.
    """

    informe = InformeDelLote(ParametrosDelLote(), (), (ResultadoDeRuta("textures/vieja_p.dds", efecto, "d"),), None)

    assert informe.completo is (efecto not in {EfectoDeSalida.CONFLICTO, EfectoDeSalida.FALLIDA})


def test_la_cli_sale_con_fallo_si_una_otra_ruta_fallo() -> None:
    """El código de salida de la CLI sale de ``completo``: una ruta fallida no puede dar 0."""

    from sky_claw.local.native_parallax.cli import CODIGO_CON_FALLOS, CODIGO_OK, _codigo

    def informe(efecto: EfectoDeSalida) -> InformeDelLote:
        return InformeDelLote(ParametrosDelLote(), (), (ResultadoDeRuta("textures/vieja_p.dds", efecto, "d"),), None)

    assert _codigo(informe(EfectoDeSalida.RETIRADA), informe_escrito=True) == CODIGO_OK
    assert _codigo(informe(EfectoDeSalida.FALLIDA), informe_escrito=True) == CODIGO_CON_FALLOS
    assert _codigo(informe(EfectoDeSalida.CONFLICTO), informe_escrito=True) == CODIGO_CON_FALLOS
    # Un lote perfecto sin su informe tampoco sale con 0: el resultado no se puede auditar.
    assert _codigo(informe(EfectoDeSalida.RETIRADA), informe_escrito=False) == CODIGO_CON_FALLOS


# ---------------------------------------------------------------------------
# El origen: huella acotada, antes y después de decodificar
# ---------------------------------------------------------------------------


@pytest.fixture
def tope_chico(monkeypatch: pytest.MonkeyPatch) -> int:
    """Un tope de 8 bytes y bloques de 3: los bordes del tope y los bloques se ejercen con archivos de unos bytes.

    El tope lo valida el lote; los bloques de lectura son de la lectura acotada, que es del proveedor (``provider.huella_acotada``)."""
    monkeypatch.setattr(lote, "TAMANO_MAXIMO_DEL_ARCHIVO", 8)
    monkeypatch.setattr(provider, "_BLOQUE", 3)
    return 8


@pytest.mark.parametrize("tamano", [1, 7, 8])
def test_la_huella_acotada_es_el_sha256_del_contenido_con_bloques_de_cualquier_tamano(
    tmp_path: pathlib.Path, tope_chico: int, tamano: int
) -> None:
    archivo = tmp_path / "a.bin"
    archivo.write_bytes(bytes(range(tamano)))

    assert lote._huella_acotada(archivo) == hashlib.sha256(bytes(range(tamano))).hexdigest()


@pytest.mark.parametrize(("tamano", "texto"), [(0, "entre 1 y 8 bytes, no 0"), (9, "entre 1 y 8 bytes, no 9")])
def test_la_huella_acotada_rechaza_lo_vacio_y_lo_que_pasa_el_tope_con_el_motivo(
    tmp_path: pathlib.Path, tope_chico: int, tamano: int, texto: str
) -> None:
    archivo = tmp_path / "a.bin"
    archivo.write_bytes(b"x" * tamano)

    with pytest.raises(lote.OrigenInvalidoError, match=texto):
        lote._huella_acotada(archivo)


def test_la_huella_acotada_no_lee_mas_que_el_tope_aunque_el_archivo_crezca(
    tmp_path: pathlib.Path, tope_chico: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    archivo = tmp_path / "a.bin"
    archivo.write_bytes(b"x" * 20)
    real = os.lstat

    def lstat_que_miente(ruta: Any) -> Any:
        info = real(ruta)
        return os.stat_result((info.st_mode, 0, 0, 0, 0, 0, 5, 0, 0, 0))  # dice 5 bytes: el archivo creció después

    monkeypatch.setattr(lote.os, "lstat", lstat_que_miente)

    with pytest.raises(lote.OrigenInvalidoError, match="creció mientras se leía"):
        lote._huella_acotada(archivo)


def test_la_huella_acotada_detecta_un_origen_que_se_achico_despues_de_medirlo(
    tmp_path: pathlib.Path, tope_chico: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Antes el lote solo cortaba lo que CRECÍA; un origen que pierde bytes entre ``lstat`` y la lectura es igual de
    sospechoso (otro proceso lo está reescribiendo) y la lectura acotada del proveedor lo rechaza."""
    archivo = tmp_path / "a.bin"
    archivo.write_bytes(b"x" * 3)
    real = os.lstat

    def lstat_que_miente(ruta: Any) -> Any:
        info = real(ruta)
        return os.stat_result((info.st_mode, 0, 0, 0, 0, 0, 7, 0, 0, 0))  # dice 7 bytes: el archivo se achicó después

    monkeypatch.setattr(lote.os, "lstat", lstat_que_miente)

    with pytest.raises(lote.OrigenInvalidoError, match="cambió mientras se leía"):
        lote._huella_acotada(archivo)


def test_la_huella_acotada_no_deja_pasar_un_origen_que_no_se_puede_inspeccionar(tmp_path: pathlib.Path) -> None:
    with pytest.raises(lote.OrigenInvalidoError, match="no se pudo inspeccionar el origen"):
        lote._huella_acotada(tmp_path / "no_existe.bin")


def test_sin_la_version_de_una_dependencia_el_entorno_no_se_inventa(monkeypatch: pytest.MonkeyPatch) -> None:
    def sin_pillow(nombre: str) -> str:
        raise importlib.metadata.PackageNotFoundError(nombre)

    monkeypatch.setattr(lote.importlib.metadata, "version", sin_pillow)

    with pytest.raises(lote.LoteError, match="versión de una dependencia"):
        lote._entorno()


def test_el_entorno_tiene_las_versiones_instaladas_ordenadas_por_nombre() -> None:
    entorno = dict(lote._entorno())

    assert list(entorno) == ["integrador", "numpy", "pillow", "plataforma", "python"]
    assert entorno["integrador"] == "pcg-rfft2-v1"
    assert entorno["numpy"] == importlib.metadata.version("numpy")
    assert entorno["pillow"] == importlib.metadata.version("pillow")
    assert entorno["plataforma"] == sys.platform and entorno["python"] == platform.python_version()


# ---------------------------------------------------------------------------
# Progreso, directorio de trabajo y revisión
# ---------------------------------------------------------------------------


async def test_el_progreso_informa_posicion_total_y_ruta_de_origen_antes_de_cada_textura(escenario: Escenario) -> None:
    a, b = escenario.normal("muro01"), escenario.normal("muro02", fase=1.0)
    vistos: list[tuple[int, int, str]] = []

    await escenario.lote([a, b], progreso=lambda i, n, ruta: vistos.append((i, n, ruta)))

    assert vistos == [(1, 2, a.ruta_de_origen), (2, 2, b.ruta_de_origen)]


async def test_el_lote_avisa_que_empieza_una_sola_vez_y_antes_de_la_primera_textura(escenario: Escenario) -> None:
    orden: list[str] = []

    await escenario.lote(
        [escenario.normal("muro01"), escenario.normal("muro02", fase=1.0)],
        al_empezar=lambda: orden.append("empieza"),
        progreso=lambda i, _n, _ruta: orden.append(f"textura {i}"),
    )

    assert orden == ["empieza", "textura 1", "textura 2"]


async def test_lo_que_se_rechaza_de_entrada_no_llega_a_empezar(escenario: Escenario) -> None:
    """``al_empezar`` es «desde acá hay una corrida»: con la entrada o la raíz inválidas no la hubo, y quien lo usa para marcar su
    informe no debe pisar el de la corrida anterior."""
    empezo: list[bool] = []
    normal = escenario.normal("muro01")

    with pytest.raises(LoteInvalidoError):
        await escenario.lote([normal, normal], al_empezar=lambda: empezo.append(True))
    with pytest.raises(SalidaNoEscribibleError):
        await procesar_lote(
            [normal],
            raiz_de_salida=escenario.base / "no_existe" / NOMBRE_DEL_MOD_DE_SALIDA,
            coordinacion=escenario.coordinacion,
            exportador=escenario.exportador,
            al_empezar=lambda: empezo.append(True),
        )

    assert empezo == []


async def test_si_no_se_puede_empezar_no_se_procesa_nada_ni_queda_el_directorio_de_trabajo(
    escenario: Escenario, tmp_path: pathlib.Path
) -> None:
    trabajo = tmp_path / "trabajo"
    trabajo.mkdir()

    def no_se_puede() -> None:
        raise ValueError("no se pudo marcar el informe (simulado)")

    with pytest.raises(ValueError, match="no se pudo marcar"):
        await escenario.lote([escenario.normal("muro01")], al_empezar=no_se_puede, directorio_de_trabajo=trabajo)

    assert escenario.exportador.alturas == [] and not escenario.raiz.exists()
    assert list(trabajo.iterdir()) == []


async def test_el_detalle_de_una_revision_no_escrita_dice_que_hay_que_pedirla(escenario: Escenario) -> None:
    informe = await escenario.lote([escenario.normal("muro01")], parametros=ParametrosDelLote())

    assert informe.archivos[0].detalle == ("el gate la mandó a revisión y no se pidió escribir las salidas en revisión")


async def test_el_directorio_de_trabajo_se_crea_con_prefijo_dentro_del_pedido_y_borrarlo_no_enmascara_el_resultado(
    escenario: Escenario, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    pedidos: list[tuple[str, Any]] = []
    mkdtemp = tempfile.mkdtemp
    borrados: list[pathlib.Path] = []

    def espiar_mkdtemp(*, prefix: str, dir: Any) -> str:
        pedidos.append((prefix, dir))
        return mkdtemp(prefix=prefix, dir=dir)

    def borrar_y_fallar(ruta: pathlib.Path) -> int:
        borrados.append(ruta)
        raise PermissionError("no se puede borrar el directorio de trabajo")

    monkeypatch.setattr(lote.tempfile, "mkdtemp", espiar_mkdtemp)
    monkeypatch.setattr(lote, "rmtree_link_aware", borrar_y_fallar)
    base = tmp_path / "base"
    base.mkdir()

    with caplog.at_level("WARNING", logger=lote.logger.name):
        informe = await escenario.lote([escenario.normal("muro01")], directorio_de_trabajo=base)

    assert pedidos == [("skyclaw-parallax-", base)]
    assert [r.parent for r in borrados] == [base]  # el que borra es el directorio que se creó dentro del pedido
    assert informe.archivos[0].estado is EstadoDeArchivo.ESCRITA  # y no poder borrarlo no cambia el resultado
    assert "no se pudo borrar por completo el directorio de trabajo" in caplog.text


async def test_sin_parametros_el_lote_usa_los_de_la_referencia_y_no_escribe_revisiones(escenario: Escenario) -> None:
    informe = await procesar_lote(
        [escenario.normal("muro01")],
        raiz_de_salida=escenario.raiz,
        coordinacion=escenario.coordinacion,
        exportador=escenario.exportador,
    )

    assert informe.parametros == ParametrosDelLote()
    assert informe.archivos[0].estado is EstadoDeArchivo.EN_REVISION


def test_la_huella_acotada_pide_como_maximo_un_byte_mas_que_lo_que_midio_aunque_el_origen_no_termine_nunca(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La propiedad es de memoria y de tiempo: un origen que crece sin parar no se lee más allá del tamaño con el que se
    validó (lo que midió ``lstat``) más un byte. Es MÁS estricta que el tope de 1 GiB con el que el lote leía antes: la lectura
    acotada es ahora la del proveedor, que se acota por el tamaño de CADA archivo."""
    monkeypatch.setattr(lote, "TAMANO_MAXIMO_DEL_ARCHIVO", 8)
    monkeypatch.setattr(provider, "_BLOQUE", 5)
    pedidos: list[int] = []

    class OrigenInfinito:
        def __enter__(self) -> OrigenInfinito:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self, cuanto: int) -> bytes:
            pedidos.append(cuanto)
            return b"x" * cuanto

    archivo = tmp_path / "a.bin"
    archivo.write_bytes(b"12345")  # lo que ve ``lstat``: 5 bytes, dentro del tope
    monkeypatch.setattr(provider, "open", lambda *_a, **_k: OrigenInfinito(), raising=False)

    with pytest.raises(lote.OrigenInvalidoError, match="creció mientras se leía"):
        lote._huella_acotada(archivo)

    assert pedidos == [5, 1] and sum(pedidos) == 5 + 1


# ---------------------------------------------------------------------------
# Revisión de #783: validar antes de gastar y no abandonar el hilo que escribe
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("raiz", ["sin_carpeta_madre", "otro_nombre", "relativa"])
async def test_una_raiz_inadmisible_se_rechaza_antes_de_procesar_ninguna_textura(
    escenario: Escenario, raiz: str
) -> None:
    """Un 4K tarda minutos y varios GiB: una configuración mala (``--mods`` que no existe) se dice antes, no después."""
    malas = {
        "sin_carpeta_madre": escenario.base / "no_existe" / NOMBRE_DEL_MOD_DE_SALIDA,
        "otro_nombre": escenario.base / "mods" / "otro_mod",
        "relativa": pathlib.Path("mods") / NOMBRE_DEL_MOD_DE_SALIDA,
    }
    normal = escenario.normal("muro01")

    with pytest.raises(SalidaNoEscribibleError):
        await procesar_lote(
            [normal],
            raiz_de_salida=malas[raiz],
            coordinacion=escenario.coordinacion,
            exportador=escenario.exportador,
            parametros=ParametrosDelLote(escribir_revision=True),
        )

    assert escenario.exportador.alturas == []
    assert not (escenario.base / "no_existe").exists()


async def test_cancelar_mientras_se_escribe_la_salida_intermedia_espera_al_hilo_antes_de_borrar_el_trabajo(
    escenario: Escenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``asyncio.to_thread`` no detiene el hilo al cancelarse: sin esperarlo, el borrado correría contra el archivo abierto
    (en Windows falla y el resto queda en el temporal)."""
    entro, liberar, termino = threading.Event(), threading.Event(), threading.Event()
    escribir_de_verdad = pathlib.Path.write_bytes

    def escribir(self: pathlib.Path, datos: Any, *args: Any, **kwargs: Any) -> int:
        if not self.name.endswith("_p.dds"):
            return escribir_de_verdad(self, datos, *args, **kwargs)
        entro.set()
        liberar.wait(10)
        resultado = escribir_de_verdad(self, datos, *args, **kwargs)
        termino.set()
        return resultado

    visto_al_borrar: list[bool] = []
    borrar_de_verdad = lote._borrar_trabajo

    def borrar(trabajo: pathlib.Path) -> None:
        visto_al_borrar.append(termino.is_set())
        borrar_de_verdad(trabajo)

    monkeypatch.setattr(pathlib.Path, "write_bytes", escribir)
    monkeypatch.setattr(lote, "_borrar_trabajo", borrar)
    normal = escenario.normal("muro01")
    tarea = asyncio.ensure_future(escenario.lote([normal]))
    try:
        assert await asyncio.to_thread(entro.wait, 10)
        tarea.cancel()
        asyncio.get_running_loop().call_later(0.2, liberar.set)
        with pytest.raises(asyncio.CancelledError):
            await tarea
    finally:
        liberar.set()

    assert visto_al_borrar == [True]
