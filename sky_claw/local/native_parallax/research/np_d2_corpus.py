"""NP-D2 (research-only). Materiales CC0 del ensayo: partición por familia, descarga verificada y reducción.

La lista de materiales, su grupo y sus huellas están en ``np-d2-red-periodica.json``. Este módulo vuelve a
bajar cada par desde su fuente oficial, comprueba las huellas y guarda los campos de 1024×1024 **fuera del
repositorio**. Fuentes: MatSynth (revisión fijada) y ambientCG, ambas CC0.

De la normal original de 4096×4096 sale ``base``, la altura integrada y después reducida (``np_d2_nativa``). La normal
reducida se guarda solo para que la red reconozca el material.

MatSynth se lee por columnas dentro de cada bloque Parquet y necesita ``pyarrow``, que no es dependencia
del proyecto. Convención de salida: normal DirectX unitaria, altura en [0, 1] y color RGB de 8 bits.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import tempfile
import time
import urllib.request
import zipfile
import zlib
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

import numpy as np

from sky_claw.local.native_parallax.bench import matsynth
from sky_claw.local.native_parallax.research import np_d2_nativa as nativa

GRUPOS = ("reserva", "calibracion", "desarrollo")
BLOQUES = 431
LADO = 1024
MAXIMO_POR_MAPA = 128 * 1024 * 1024
"""Un PNG de 4096² con 16 bits por canal ocupa 96 MiB sin comprimir."""
_URL_MATSYNTH = f"https://huggingface.co/datasets/gvecchio/MatSynth/resolve/{matsynth.REVISION}/"
_URL_AMBIENTCG = "https://ambientcg.com/get?file={material}_{lado}-PNG.zip"
_AGENTE = {"User-Agent": "skyclaw-np-d2-research/1.0"}


class DescargaError(RuntimeError):
    """La fuente no entregó los bytes. El mensaje nombra el servidor y nunca una URL firmada."""


class HuellaDistintaError(RuntimeError):
    """La fuente entregó algo distinto de lo que se midió."""


# --- Partición ----------------------------------------------------------------------------------------


def _ordenar(sal: str, nombres: Iterable[str]) -> list[str]:
    return sorted(nombres, key=lambda n: hashlib.sha256(f"{sal}\n{n}".encode()).digest())


def bloques_por_grupo() -> dict[str, list[str]]:
    """Bloques de MatSynth. Los examinados en NP-D0b y NP-D1 quedan en ``examinados``: solo sirven para desarrollo."""
    todos = [f"data/train-{i:05d}-of-{BLOQUES:05d}.parquet" for i in range(BLOQUES)]
    sin_d0b = _ordenar("Sky-Claw-MatSynth-d0b-v1", todos)[26:]
    d1 = set(_ordenar("Sky-Claw-MatSynth-d1-v1", sin_d0b)[:32])
    libres = _ordenar("Sky-Claw-MatSynth-d2-v1", (b for b in sin_d0b if b not in d1))
    return {
        "reserva": libres[:60],
        "calibracion": libres[60:120],
        "entrenamiento": libres[120:],
        "examinados": [b for b in todos if b not in set(libres)],
    }


def familia(material: str) -> str:
    """Une variantes de un mismo material. En otros autores también une números y tamaños, por precaución."""
    propio = re.fullmatch(r"([A-Za-z]+?)(\d+)([A-Z]*)", material)
    if propio:  # identificador de ambientCG: PavingStones070B
        return "acg:" + re.sub(r"(?<!^)(?=[A-Z])", "_", propio[1]).lower() + "_" + propio[2]
    nombre = material.casefold()
    if nombre.startswith("acg_"):
        return "acg:" + re.sub(r"_[a-z]$", "", nombre[4:])
    return "ms:" + re.sub(r"(_(large|medium|small|big|\d+k|[a-z]|\d+))+$", "", nombre)


def pliegue(nombre_de_la_familia: str, cantidad: int = 4) -> int:
    """Asigna familias enteras a un pliegue. Un material nunca se predice con la red que lo vio."""
    return int(hashlib.sha256(f"pliegue-d2\n{nombre_de_la_familia}".encode()).hexdigest(), 16) % cantidad


def producto(material: str) -> str:
    """El mismo material en otro color, corte o tamaño. Es más fino que ``familia``: conserva el número del autor."""
    base = familia(material)
    if base.startswith("acg:"):
        return base
    nombre = re.sub(r"(_(large|medium|small|big|\d+k|[a-z]))+$", "", material.casefold())
    return "ms:" + re.sub(r"(_\d+)_\d+$", r"\1", nombre)


# --- Registro -----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Material:
    nombre: str
    grupo: str
    bloque: int
    """Número de bloque de MatSynth, o -1 si viene de ambientCG."""
    indice: int
    huella: str
    huella_4k: str = ""
    """Solo ambientCG: normal y altura del paquete de 4K. MatSynth ya publica los originales de 4096."""


def leer_registro(ruta: Path) -> tuple[Material, ...]:
    datos = json.loads(ruta.read_text(encoding="utf-8"))["materiales"]
    if datos["columnas"] != ["nombre", "grupo", "bloque", "indice", "huella", "huella_4k"]:
        raise ValueError("Columnas inesperadas en el registro de NP-D2")
    return tuple(Material(*fila) for fila in datos["filas"])


def huella_combinada(partes: Mapping[str, str]) -> str:
    """Una sola huella para el par completo: fila (o zip), normal, altura y color originales."""
    crudo = json.dumps(dict(partes), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(crudo.encode("ascii")).hexdigest()


def _sha256(datos: bytes) -> str:
    return hashlib.sha256(datos).hexdigest()


# --- Red ----------------------------------------------------------------------------------------------


def pedir(url: str, cabeceras: Mapping[str, str] | None = None) -> tuple[bytes, Mapping[str, str]]:
    partes = urlsplit(url)
    if partes.scheme != "https" or partes.username is not None:
        raise DescargaError("Solo se admiten direcciones https sin credenciales")
    motivo = "sin respuesta"
    for intento in range(5):
        pedido = urllib.request.Request(url, headers={**_AGENTE, **(cabeceras or {})})
        try:
            with urllib.request.urlopen(pedido, timeout=120) as r:  # nosec B310 - esquema https comprobado arriba
                return r.read(), dict(r.headers)
        except HTTPError as exc:
            motivo = f"HTTP {exc.code}"
            if exc.code not in (429, 500, 502, 503, 504):
                break
        except (URLError, TimeoutError, OSError) as exc:
            motivo = type(exc).__name__
        time.sleep(2**intento)
    raise DescargaError(f"{partes.hostname}: {motivo}")


class _ArchivoRemoto(io.RawIOBase):
    """Lectura por rangos: un bloque de MatSynth pesa varios GB y se usan tres columnas."""

    def __init__(self, url: str) -> None:
        super().__init__()
        self._url, self._pos = url, 0
        _, cabeceras = pedir(url, {"Range": "bytes=0-0"})
        rango = {k.casefold(): v for k, v in cabeceras.items()}.get("content-range", "")
        if "/" not in rango:
            raise DescargaError("El servidor no admite lectura por rangos")
        self._largo = int(rango.rsplit("/", 1)[1])

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, desplazamiento: int, origen: int = 0) -> int:
        self._pos = desplazamiento + (0, self._pos, self._largo)[origen]
        return self._pos

    def readinto(self, destino: Any) -> int:
        n = min(len(destino), self._largo - self._pos)
        if n <= 0:
            return 0
        datos, _ = pedir(self._url, {"Range": f"bytes={self._pos}-{self._pos + n - 1}"})
        if len(datos) != n:
            raise DescargaError("Rango incompleto")
        destino[:n] = datos
        self._pos += n
        return n


# --- Adquisición --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Campos:
    normal: np.ndarray
    altura: np.ndarray
    color: np.ndarray
    base: np.ndarray
    """Altura integrada a la resolución original y reducida después."""


def guardar(ruta: Path, campos: Campos) -> None:
    with tempfile.TemporaryDirectory(dir=ruta.parent) as carpeta:
        temporal = Path(carpeta) / "material.npz"
        np.savez(
            temporal,
            normal=campos.normal.astype(np.float32),
            altura=campos.altura.astype(np.float32),
            color=campos.color,
            base=campos.base.astype(np.float32),
        )
        temporal.replace(ruta)


def leer(ruta: Path) -> Campos:
    try:
        with ruta.open("rb") as archivo, np.load(archivo) as z:
            normal, altura, color, base = (z[c] for c in ("normal", "altura", "color", "base"))
    except (zipfile.BadZipFile, zlib.error, ValueError, KeyError, EOFError) as exc:
        raise DescargaError(f"{ruta} está dañado: borralo y repetí adquirir") from exc
    normal = normal.astype(np.float64)
    normal /= np.maximum(np.linalg.norm(normal, axis=2, keepdims=True), 1e-9)
    return Campos(normal, altura.astype(np.float64), color, base.astype(np.float64))


def _color(datos: bytes) -> np.ndarray:
    from PIL import Image

    with Image.open(io.BytesIO(datos), formats=["PNG", "JPEG"]) as imagen:
        rgb = imagen.convert("RGB")
        if rgb.size != (LADO, LADO):
            rgb = rgb.resize((LADO, LADO), Image.Resampling.BOX)
        return np.asarray(rgb, dtype=np.uint8)


def _sin_nan(valor: Any) -> Any:
    """Los valores ausentes van como ``null``, igual que en NP-D0b y NP-D1."""
    if isinstance(valor, dict):
        return {k: _sin_nan(v) for k, v in valor.items()}
    if isinstance(valor, list):
        return [_sin_nan(v) for v in valor]
    return None if isinstance(valor, float) and valor != valor else valor


def _paquete_de_ambientcg(material: str, lado: str, mapas: Iterable[str], huella: str) -> dict[str, bytes]:
    paquete, _ = pedir(_URL_AMBIENTCG.format(material=material, lado=lado))
    crudos = {}
    with zipfile.ZipFile(io.BytesIO(paquete)) as z:
        for mapa in mapas:
            nombre = next((n for n in z.namelist() if n.endswith(f"_{mapa}.png")), None)
            if nombre is None:
                raise HuellaDistintaError(f"{material}: falta {mapa}")
            if z.getinfo(nombre).file_size > MAXIMO_POR_MAPA:
                raise DescargaError(f"{material}: {mapa} supera el tamaño máximo")
            crudos[mapa] = z.read(nombre)
    if huella_combinada({k: _sha256(v) for k, v in crudos.items()}) != huella:
        raise HuellaDistintaError(material)
    return crudos


def adquirir_ambientcg(material: Material) -> Campos:
    """El paquete de 1K da la normal y el color que ve la red. El de 4K da la altura de referencia y la integrada."""
    from PIL import Image

    chico = _paquete_de_ambientcg(material.nombre, "1K", ("NormalGL", "Displacement", "Color"), material.huella)
    grande = _paquete_de_ambientcg(material.nombre, "4K", ("NormalGL", "Displacement"), material.huella_4k)
    normal = np.asarray(Image.open(io.BytesIO(chico["NormalGL"])).convert("RGB"), dtype=np.float64) / 127.5 - 1.0
    normal[..., 1] *= -1.0  # OpenGL → DirectX
    normal /= np.maximum(np.linalg.norm(normal, axis=2, keepdims=True), 1e-9)
    altura = np.asarray(Image.open(io.BytesIO(grande["Displacement"])), dtype=np.float64) / 65535.0
    base = nativa.altura_desde_original(grande["NormalGL"], LADO)
    return Campos(normal, nativa.reducir(altura, LADO), _color(chico["Color"]), base)


def adquirir_matsynth(bloque: int, materiales: Iterable[Material]) -> Iterator[tuple[Material, Campos | Exception]]:
    """Todos los materiales pedidos de un bloque. Lee de a una columna: la tabla entera supera 600 MB.

    Entrega la falla de un material en su lugar y sigue con los demás. Una falla de descarga corta el bloque.
    """
    import pyarrow.parquet as pq

    pedidos = {m.indice: m for m in materiales}
    nombre = f"data/train-{bloque:05d}-of-{BLOQUES:05d}.parquet"
    archivo = pq.ParquetFile(io.BufferedReader(_ArchivoRemoto(_URL_MATSYNTH + nombre), 1 << 20))
    inicio = 0
    for g in range(archivo.num_row_groups):
        cantidad = archivo.metadata.row_group(g).num_rows
        locales = {i: m for i, m in pedidos.items() if inicio <= i < inicio + cantidad}
        if locales:
            filas = archivo.read_row_group(g, columns=["name", "metadata", "category"]).to_pylist()
            mapas: dict[str, dict[int, bytes]] = {}
            for columna in ("normal", "height", "basecolor"):
                tabla = archivo.read_row_group(g, columns=[columna])
                mapas[columna] = {i: tabla[columna][i - inicio].as_py()["bytes"] for i in locales}
            for i, material in locales.items():
                propios = [mapas[c].pop(i) for c in mapas]
                resultado: Campos | Exception
                try:
                    resultado = _preparar_matsynth(nombre, material, _sin_nan(filas[i - inicio]), *propios)
                except (
                    HuellaDistintaError,
                    nativa.SinConvergenciaError,
                    matsynth.MuestraInvalidaError,
                    OSError,
                ) as exc:
                    resultado = exc
                yield material, resultado
        inicio += cantidad


def _preparar_matsynth(
    bloque: str, material: Material, fila: dict[str, Any], normal: bytes, altura: bytes, color: bytes
) -> Campos:
    cruda = json.dumps(fila, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()
    huellas = {"fila": _sha256(cruda), "normal": _sha256(normal), "altura": _sha256(altura), "color": _sha256(color)}
    if fila["name"] != material.nombre or huella_combinada(huellas) != material.huella:
        raise HuellaDistintaError(material.nombre)
    fuente = matsynth.Fuente(
        matsynth.REVISION,
        bloque,
        material.indice,
        material.nombre,
        huellas["fila"],
        huellas["normal"],
        huellas["altura"],
    )
    with tempfile.TemporaryDirectory() as carpeta:
        rn, rh = Path(carpeta) / "normal.png", Path(carpeta) / "altura.png"
        rn.write_bytes(normal)
        rh.write_bytes(altura)
        muestra = matsynth.preparar(fuente, cruda, rn, rh)
    return Campos(muestra.normal, muestra.altura, _color(color), nativa.altura_desde_original(normal, LADO))


def repartir(materiales: Iterable[Material], parte: int, partes: int) -> list[Material]:
    """Una porción para bajar en paralelo. Un bloque de MatSynth nunca se divide: leerlo dos veces es lo que más tarda."""
    if not 0 <= parte < partes:
        raise ValueError("La parte va de 0 a partes - 1")

    def turno(m: Material) -> int:
        clave = m.nombre if m.bloque < 0 else str(m.bloque)
        return int(hashlib.sha256(f"np-d2-reparto\n{clave}".encode()).hexdigest(), 16) % partes

    return [m for m in materiales if turno(m) == parte]


def adquirir(materiales: Iterable[Material], carpeta: Path) -> Iterator[tuple[str, str]]:
    """Baja lo que falte y sigue ante una falla. Entrega (material, ``ok`` | ``ya`` | motivo)."""
    carpeta.mkdir(parents=True, exist_ok=True)
    por_bloque: dict[int, list[Material]] = {}
    for m in materiales:
        if (carpeta / f"{m.nombre}.npz").exists():
            yield m.nombre, "ya"
        else:
            por_bloque.setdefault(m.bloque, []).append(m)
    for m in por_bloque.pop(-1, []):
        try:
            guardar(carpeta / f"{m.nombre}.npz", adquirir_ambientcg(m))
            yield m.nombre, "ok"
        except (DescargaError, HuellaDistintaError, nativa.SinConvergenciaError, OSError, zipfile.BadZipFile) as exc:
            yield m.nombre, f"{type(exc).__name__}: {exc}"
    for bloque, lista in sorted(por_bloque.items()):
        faltan = {m.nombre for m in lista}
        try:
            for m, campos in adquirir_matsynth(bloque, lista):
                if not isinstance(campos, Exception):
                    guardar(carpeta / f"{m.nombre}.npz", campos)
                faltan.discard(m.nombre)
                yield m.nombre, f"{type(campos).__name__}: {campos}" if isinstance(campos, Exception) else "ok"
        except (DescargaError, OSError) as exc:
            for nombre in sorted(faltan):
                yield nombre, f"{type(exc).__name__}: {exc}"
