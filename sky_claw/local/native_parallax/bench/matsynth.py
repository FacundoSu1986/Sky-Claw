"""Pares reales para NP-D0b (ADR 0014). No descarga archivos, elige límites ni habilita la aceptación.

El operador fija las huellas a partir de la fila de la revisión pública y de sus dos imágenes.
La ficha de esa revisión declara normales OpenGL. Se mide el mapa original de altura de 16 bits
(``height``), no el desplazamiento escalado del conjunto. Cada fila y cada imagen solo se cuentan
una vez, también entre particiones. La procedencia de las huellas requiere un registro externo
de adquisición y las variantes de un material requieren revisión antes de contar casos independientes.
"""

from __future__ import annotations

import hashlib
import json
import re
import stat
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from sky_claw.local.native_parallax._extra import importar_numpy
from sky_claw.local.native_parallax.decode import ConvencionNormal, NormalDecodeError, NormalDecoder
from sky_claw.local.native_parallax.export import generar_mips
from sky_claw.local.native_parallax.output import TAMANO_MAXIMO_DEL_ARCHIVO
from sky_claw.local.native_parallax.provider import huella_acotada

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

# Ficha de https://huggingface.co/datasets/gvecchio/MatSynth, consulta del 27 de diciembre de 2026.
REVISION = "5d5c84bbaf19fbdf64c617073a719e97082f6202"
SHA256_FICHA = "aa1b488bc8e4891a5db50fda7e912fbedec18924dd021a6af79de7841d05eea4"
VERSION_REDUCCION = "np-d0b.v1"
_LADO_ORIGINAL = 4096
_BLOQUE = re.compile(r"data/(train|test)-([0-9]{5})-of-([0-9]{5})\.parquet")
_CANTIDADES = {"train": 431, "test": 8}
_ORIGENES = frozenset({"ambientcg", "cgbookcase", "sharetextures", "texturecan", "textures_heaven"})


class MuestraInvalidaError(ValueError):
    """El par no se puede incluir en esta medición."""


def _exigir_huella(huella: str) -> None:
    if not isinstance(huella, str) or not re.fullmatch("[0-9a-f]{64}", huella):
        raise MuestraInvalidaError("La huella debe ser un SHA-256 hexadecimal en minúscula")


@dataclass(frozen=True, slots=True)
class Fuente:
    """Identidad fijada antes de medir. El índice de fila empieza en cero."""

    revision: str
    bloque: str
    indice: int
    material: str
    sha256_fila: str
    sha256_normal: str
    sha256_altura: str

    def __post_init__(self) -> None:
        if self.revision != REVISION:
            raise MuestraInvalidaError("La revisión no corresponde a la ficha de MatSynth comprobada")
        m = _BLOQUE.fullmatch(self.bloque) if isinstance(self.bloque, str) else None
        if not m or int(m[3]) != _CANTIDADES[m[1]] or int(m[2]) >= int(m[3]):
            raise MuestraInvalidaError("Bloque ajeno a la revisión de MatSynth")
        if not isinstance(self.indice, int) or isinstance(self.indice, bool) or self.indice < 0:
            raise MuestraInvalidaError("Índice de fila inválido")
        if not isinstance(self.material, str) or not self.material.strip():
            raise MuestraInvalidaError("Identificador de material vacío")
        for huella in (self.sha256_fila, self.sha256_normal, self.sha256_altura):
            _exigir_huella(huella)


@dataclass(frozen=True, slots=True)
class Registro:
    """Huellas de los dos campos efectivamente medidos, en float64 little-endian por filas."""

    fuente: Fuente
    sha256_normal_reducida: str
    sha256_altura_reducida: str

    def __post_init__(self) -> None:
        if not isinstance(self.fuente, Fuente):
            raise MuestraInvalidaError("Falta la fuente de la muestra")
        _exigir_huella(self.sha256_normal_reducida)
        _exigir_huella(self.sha256_altura_reducida)


@dataclass(frozen=True, slots=True, eq=False)
class Muestra:
    registro: Registro
    normal: NDArray[np.float64]
    altura: NDArray[np.float64]


def _sin_repeticiones(pares: list[tuple[str, object]]) -> dict[str, object]:
    datos = dict(pares)
    if len(datos) != len(pares):
        raise MuestraInvalidaError("Clave repetida en la fila de metadatos")
    return datos


def _rechazar_constante(texto: str) -> None:
    raise MuestraInvalidaError(f"Valor no finito en la fila de metadatos: {texto}")


def _comprobar_fila(fuente: Fuente, fila: bytes) -> None:
    if not isinstance(fila, bytes) or hashlib.sha256(fila).hexdigest() != fuente.sha256_fila:
        raise MuestraInvalidaError("Cambió la fila de metadatos")
    try:
        datos = json.loads(
            fila.decode("utf-8"), object_pairs_hook=_sin_repeticiones, parse_constant=_rechazar_constante
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise MuestraInvalidaError("La fila de metadatos no es JSON UTF-8 válido") from exc
    if not isinstance(datos, dict) or datos.get("name") != fuente.material:
        raise MuestraInvalidaError("La fila corresponde a otro material")
    meta = datos.get("metadata")
    if not isinstance(meta, dict) or meta.get("license") != "CC0":
        raise MuestraInvalidaError("La licencia por material tiene que ser exactamente CC0")
    origen = meta.get("source")
    if (
        not isinstance(origen, str)
        or origen not in _ORIGENES
        or fuente.material.startswith("ms_")
        or "__" in fuente.material
    ):
        raise MuestraInvalidaError("Solo se admiten materiales originales de las fuentes revisadas, sin mezclas")
    mapas = meta.get("maps")
    if not isinstance(mapas, list) or "normal" not in mapas or "height" not in mapas:
        raise MuestraInvalidaError("La fila debe identificar las dos imágenes originales")


def _comprobar_archivo(ruta: Path, huella: str) -> None:
    info = ruta.lstat()
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= TAMANO_MAXIMO_DEL_ARCHIVO:
        raise MuestraInvalidaError(f"Archivo no regular, vacío o demasiado grande: {ruta.name}")
    if huella_acotada(ruta, info.st_size) != huella:
        raise MuestraInvalidaError(f"Cambió la imagen original: {ruta.name}")


def _reducir_normal(normal: NDArray[np.float64]) -> NDArray[np.float64]:
    """Cada píxel ya tiene longitud uno. Se promedia su dirección y se normaliza una sola vez al final."""
    _np = importar_numpy()
    lado = _LADO_ORIGINAL // 4
    promedio: NDArray[np.float64] = normal.reshape(lado, 4, lado, 4, 3).mean(axis=(1, 3), dtype=_np.float64)
    largos = _np.linalg.norm(promedio, axis=2, keepdims=True)
    # La suma de dieciséis direcciones opuestas puede dejar un residuo de redondeo.
    # Normalizarlo convertiría ese residuo en un vector de longitud uno.
    if not _np.isfinite(largos).all() or (largos <= 16 * _np.finfo(_np.float64).eps).any():
        raise MuestraInvalidaError("Un bloque de normales no tiene una dirección definida")
    promedio /= largos
    promedio.setflags(write=False)
    return promedio


def _huella_campo(campo: NDArray[np.float64]) -> str:
    return hashlib.sha256(campo.astype("<f8", copy=False).tobytes(order="C")).hexdigest()


def preparar(fuente: Fuente, fila: bytes, normal: Path, altura: Path) -> Muestra:
    """Verifica la fila y ambos PNG locales antes de reducir de 4096 a 1024. No modifica los originales."""
    _comprobar_fila(fuente, fila)
    _np = importar_numpy()
    from PIL import Image

    pares = ((normal, fuente.sha256_normal, "RGB"), (altura, fuente.sha256_altura, "I;16"))
    try:
        for ruta, huella, modo in pares:
            _comprobar_archivo(ruta, huella)
            with Image.open(ruta, formats=["PNG"]) as imagen:
                if (
                    imagen.size != (_LADO_ORIGINAL, _LADO_ORIGINAL)
                    or imagen.mode != modo
                    or getattr(imagen, "n_frames", None) != 1
                ):
                    raise MuestraInvalidaError(f"Se esperaba un único PNG {modo} de lado {_LADO_ORIGINAL}")
                imagen.verify()
        decodificador = NormalDecoder(source_convention=ConvencionNormal.OPENGL)
        reducida = _reducir_normal(decodificador.decode(normal).normal)
        with Image.open(altura, formats=["PNG"]) as imagen:
            campo = _np.asarray(imagen, dtype=_np.float64) / 65535.0
        referencia = generar_mips(campo)[2].astype(_np.float64)
        referencia.setflags(write=False)
        for ruta, huella, _ in pares:
            _comprobar_archivo(ruta, huella)
    except (OSError, NormalDecodeError, SyntaxError, Image.DecompressionBombError) as exc:
        raise MuestraInvalidaError(f"Par ilegible para {fuente.material}: {exc}") from exc
    registro = Registro(fuente, _huella_campo(reducida), _huella_campo(referencia))
    return Muestra(registro, reducida, referencia)


@dataclass(frozen=True, slots=True)
class Repeticion:
    """Primera coincidencia de una fila descartada con una de las conservadas."""

    descartada: Registro
    conservada: Registro
    campo: str


def seleccionar(registros: Iterable[Registro]) -> tuple[tuple[Registro, ...], tuple[Repeticion, ...]]:
    """Conserva la primera aparición en el orden prefijado, sin leer métricas ni errores.

    En el ensayo NP-D0b se recorre primero el test oficial, después la reserva y al final la derivación.
    No relaciona nombres de variantes. Esa agrupación requiere el catálogo de los autores.
    """
    vistos: dict[tuple[str, str], Registro] = {}
    unicas: list[Registro] = []
    repetidas: list[Repeticion] = []
    for r in registros:
        f = r.fuente
        claves = (
            ("material", f.material.casefold()),
            ("fila", f"{f.bloque}/{f.indice}"),
            ("metadatos", f.sha256_fila),
            ("normal", f.sha256_normal),
            ("altura", f.sha256_altura),
            ("normal reducida", r.sha256_normal_reducida),
            ("altura reducida", r.sha256_altura_reducida),
        )
        for clave in claves:
            if clave in vistos:
                repetidas.append(Repeticion(r, vistos[clave], clave[0]))
                break
        else:
            unicas.append(r)
            vistos.update((clave, r) for clave in claves)
    if not unicas:
        raise MuestraInvalidaError("Corpus vacío")
    return tuple(unicas), tuple(repetidas)


def huella_corpus(registros: Iterable[Registro]) -> str:
    """Usar también sobre la unión de derivación y validación para detectar fugas entre ambas."""
    filas, repetidas = seleccionar(sorted(registros, key=lambda r: r.fuente.material))
    if repetidas:
        conflicto = repetidas[0]
        raise MuestraInvalidaError(f"Repetición de {conflicto.campo} en {conflicto.descartada.fuente.material}")
    especificacion = {
        "version": VERSION_REDUCCION,
        "sha256_ficha": SHA256_FICHA,
        "licencia": "CC0",
        "convencion": ConvencionNormal.OPENGL.value,
        "lado": _LADO_ORIGINAL // 4,
        "pares": [asdict(registro) for registro in filas],
    }
    return hashlib.sha256(json.dumps(especificacion, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
