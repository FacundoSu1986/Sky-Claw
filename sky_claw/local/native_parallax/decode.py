"""``NormalDecoder`` del generador nativo de parallax (NP-C0, ADR 0014 §2.5).

Lee un mapa de normales (PNG o DDS) y devuelve un campo de vectores unitarios en la convención DirectX
más una señal de confianza por píxel. Es PURO: no escribe, no consulta el entorno y no importa
``research`` (ADR 0014, decisión 2: lo probado en research se reimplementa y un test lo compara como
oráculo).

Contenedores y formatos (todo lo demás se RECHAZA con ``FormatoNoSoportadoError``, no se adivina):

- Solo **PNG y DDS**. JPEG, WebP, BMP y cualquier otro contenedor que Pillow sepa leer se rechazan: un
  formato con pérdida o sin verificar alimentaría normales incorrectas al resto del pipeline.
- **Camino RGB** (PNG, DDS sin comprimir —cabecera clásica o DX10—, BC1/DXT1 y BC7): ``v = rgb / 255 * 2 − 1``
  y renormalización a longitud 1. El canal alfa se ignora (en un ``_n.dds`` de Skyrim suele llevar otra
  señal). Solo RGB/RGBA de **8 bits por canal**, comprobado sobre el layout real y no solo sobre el modo
  que Pillow informa: en un PNG el ``rawmode`` del tile (``RGB;16B`` es de 16 bits y Pillow lo abre como
  ``RGB``), y en un DDS sin comprimir las máscaras de canal (565, 1555 y 4444 serían cuantizados en
  silencio, y R16G16 deja un canal en cero). Grises, paleta y 16 bits se rechazan. Desde Pillow 13.1.0 las
  máscaras BGR y BGRA llegan como ``rawmode`` y sin los bits por píxel: esos se leen de la cabecera.
- **BC5**: guarda solo X e Y. Pillow 11.3.0, 12.3.0, 13.0.0 y 13.1.0 lo devuelven como RGB con B = 0 (verificado
  ejecutando con un bloque armado a mano, NP-C0), así que Z se reconstruye como
  ``sqrt(1 − x² − y²)``. Los píxeles con ``x² + y² > 1`` quedan con Z = 0, se renormalizan y se
  cuentan en ``clamped_pixels``.
- **Lista cerrada de DDS de bloques**: ``DXT1`` (``BC1`` con cabecera DX10, el mismo formato con otro nombre: Pillow lo rotula ``BC1``), ``BC5``
  y ``BC7``. Se rechazan BC5 con signo, BC6H (HDR) y DXT3.
- **DXT5 / BC3**: solo con la distribución de canales declarada. RGB usa el camino de tres componentes.
  En DXT5nm (AG), X viene del alfa, Y del verde y se reconstruye Z como en BC5. El contenedor no los distingue.

Entrada no confiable: los archivos vienen de mods. Las advertencias de descompresión-bomba de Pillow
(entre ``MAX_IMAGE_PIXELS`` y el doble, que solo advierte) se elevan a error ANTES de reservar los arrays,
y un formato que Pillow no implementa (``NotImplementedError`` al abrir) se traduce a un error tipado. Un archivo
dañado también: Pillow solo revisa la cabecera al abrir, y lo roto más adelante aparece recién al leer los píxeles, con
excepciones que no son ``OSError`` (``SyntaxError``, ``IndexError``). El filtro de advertencias es global al proceso: no se
llama a ``decode`` concurrentemente desde hilos. No se fija un tope de memoria propio: los arrays de salida ocupan 32 bytes
por píxel (``normal`` 24 y ``confidence`` 8), más temporales; si no alcanza, sube el ``MemoryError``.

Convención: la salida es DirectX. Una fuente OpenGL se pasa a DirectX invirtiendo Y. Decidir cuál es la
convención REAL de un asset (diagnóstico por signo, EXP-005) es de NP-X0: este módulo no la adivina. NP-X0a midió que
solo hay un indicio con abstención (``experiments/convencion.py``; ADR 0014, "Actualización de NP-X0a"): la
convención la fija la fuente del archivo y quien llama la declara en ``source_convention``.

Confianza: ``confidence = clip(nz, 0, 1)`` por píxel. Es una SEÑAL, no una puerta: los umbrales de
aceptación/revisión/rechazo se derivan del benchmark y se versionan (ADR 0014 §6), nunca se fijan acá.
NO es comparable entre formatos: en RGB es ``z / ‖(x, y, z)‖`` con Z tomado del canal B (depende de los tres
canales y puede discrepar del plano XY); en BC5 Z se reconstruye de X e Y, así que ``confidence`` es función
exacta de ellos y nunca los contradice (fuera del disco unidad vale 0). Con el mismo (X, Y) = (200, 64) dio
0.655 en BC5 y 0.80, 0.60 y 0.005 en RGB con B = 255, 200 y 128: un mismo umbral no mide lo mismo en ambos
casos, y ``z_reconstructed`` dice cuál es el caso. Ancla: ``test_la_confianza_no_es_comparable_entre_bc5_y_rgb``
(``tests/test_native_parallax_decode.py``).

Dependencias: ``numpy`` y ``Pillow`` pertenecen al extra opcional ``native-parallax`` y se importan de
forma perezosa; sin ellas el uso lanza ``DependenciaNoDisponibleError``.

Límite declarado: las pruebas usan fixtures sintéticas. Que Pillow decodifique bien BC5/BC7 REALES de
Skyrim no está verificado (EXP-003). Solo se lee el primer nivel de mip.
"""

from __future__ import annotations

import enum
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray
    from PIL import ImageFile

__all__ = [
    "ArchivoNormalInvalidoError",
    "CanalesDXT5",
    "ConvencionNormal",
    "DecodedNormal",
    "DependenciaNoDisponibleError",
    "FormatoNoSoportadoError",
    "NormalDecodeError",
    "NormalDecoder",
    "exigir_dependencias",
]

_MENSAJE_EXTRA = (
    "NormalDecoder necesita numpy y Pillow, que pertenecen al extra opcional: instalá "
    "'sky-claw[native-parallax]' (o pip install --require-hashes -r requirements-native-parallax.lock)."
)

# Evita dividir por cero con un vector de longitud nula. Mismo valor que el oráculo de research; con
# 8 bits por canal ninguna combinación RGB da exactamente cero (255 / 2 no es entero).
_LONGITUD_MINIMA = 1e-12

_MODOS_ADMITIDOS = ("RGB", "RGBA")


class NormalDecodeError(Exception):
    """Base de los errores del decodificador de normales."""


class DependenciaNoDisponibleError(NormalDecodeError):
    """Falta numpy o Pillow: se instalan con el extra ``native-parallax``."""


class FormatoNoSoportadoError(NormalDecodeError):
    """El archivo se leyó pero su formato no está verificado (BC5S, modos no RGB, DDS sin formato)."""


class ArchivoNormalInvalidoError(NormalDecodeError):
    """No existe, no es una imagen legible o excede los límites de tamaño de Pillow."""


class ConvencionNormal(enum.Enum):
    """Convención del eje Y de la fuente: DirectX es la de Skyrim; OpenGL invierte Y."""

    DIRECTX = "directx"
    OPENGL = "opengl"


class CanalesDXT5(enum.Enum):
    """Solo la fuente puede confirmar si el alfa representa X u otro dato del material."""

    RECHAZAR = "rechazar"
    RGB = "rgb"
    AG = "ag"


@dataclass(frozen=True, slots=True)
class DecodedNormal:
    """Resultado inmutable de ``NormalDecoder.decode`` (los arrays son de solo lectura).

    ``normal``: (alto, ancho, 3) float64, vectores unitarios en convención DirectX.
    ``confidence``: (alto, ancho) float64 en [0, 1], ``clip(nz, 0, 1)``. Señal, no puerta, y no comparable
    entre BC5 (``z_reconstructed``: función exacta de X e Y) y RGB (Z del canal B renormalizado con los tres
    canales): ver el docstring del módulo.
    ``source_format``: formato del contenedor según Pillow (``PNG``, ``DDS``...).
    ``dds_pixel_format``: formato de píxel del DDS (``BC5``, ``BC7``, ``DXT1``...), ``None`` si no es DDS.
    ``z_reconstructed``: ``True`` si Z se reconstruyó (BC5 o DXT5nm).
    ``clamped_pixels``: píxeles con ``x² + y² > 1`` cuyo Z reconstruido se fijó en 0.
    ``neutra_uniforme``: toda la dirección codifica la normal frontal, salvo el redondeo del formato.
    """

    normal: NDArray[np.float64]
    confidence: NDArray[np.float64]
    source_format: str
    dds_pixel_format: str | None
    z_reconstructed: bool
    clamped_pixels: int
    neutra_uniforme: bool = False


def exigir_dependencias() -> None:
    """Comprueba los extras antes de que la CLI reserve un informe o permita retirar una salida."""
    try:
        import numpy  # noqa: F401
        from PIL import Image  # noqa: F401
    except ImportError as exc:
        raise DependenciaNoDisponibleError(_MENSAJE_EXTRA) from exc


# Contenedores admitidos. Pillow lee muchos más (JPEG, WebP, BMP...) y los entrega como RGB, pero no están
# verificados para normales (los formatos con pérdida las deforman).
_CONTENEDORES_ADMITIDOS = ("PNG", "DDS")

# Códecs del plugin DDS de Pillow (11.3.0, 12.3.0, 13.0.0 y 13.1.0, verificado ejecutando): ``dds_rgb`` (DDS sin
# comprimir con máscaras de la cabecera clásica) y ``raw`` (sin comprimir con cabecera DX10 y, desde 13.1.0, también
# la clásica con máscaras BGR o BGRA), ambos SIN pixel_format; ``bcn`` para los de bloques, con pixel_format.
# Cualquier otro se rechaza: no está verificado.
_CODECS_DDS_SIN_COMPRIMIR = frozenset({"dds_rgb", "raw"})
_CODEC_DDS_BLOQUES = "bcn"
# Formatos de bloques con prueba en tests/test_native_parallax_decode.py (bloques sintéticos armados a mano). ``BC1`` es ``DXT1`` con
# cabecera DX10 (DXGI 70/71): mismo códec de bloques, y el test lo compara contra el FourCC clásico píxel a píxel.
_FORMATOS_DDS_DE_BLOQUES_VERIFICADOS = frozenset({"DXT1", "BC1", "BC5", "BC7"})
_FORMATOS_DXT5 = frozenset({"DXT5", "BC3"})


# Layouts de 8 bits por canal que Pillow entrega como RGB/RGBA (verificado ejecutando, Pillow 12.3.0, 13.0.0 y 13.1.0): el
# ``rawmode`` del tile de un PNG y de un DDS DX10 sin comprimir, y las máscaras de un DDS sin comprimir de
# cabecera clásica (el códec ``dds_rgb`` acepta CUALQUIER máscara y reescala cada canal a 8 bits sin avisar).
_RAWMODES_DE_8_BITS = frozenset({"RGB", "RGBA"})
_MASCARAS_DE_8_BITS = frozenset({0xFF, 0xFF00, 0xFF0000, 0xFF000000})
_CODEC_DDS_RAW = "raw"
_CODECS_CON_RAWMODE = frozenset({"zip", _CODEC_DDS_RAW})  # ``zip``: PNG; ``raw``: DDS sin comprimir
_CODEC_DDS_MASCARAS = "dds_rgb"
# Pillow 13.1.0 elige ``BGR`` o ``BGRA`` mirando SOLO las máscaras de la cabecera clásica: un X8R8G8B8 (32 bits, el cuarto
# byte es relleno) lo lee de a 3 bytes y corre todos los colores sin ningún error (verificado ejecutando). Por eso el par
# se completa con los bits por píxel de la cabecera; el valor es el ``rawmode`` con el que se lee bien. Otro par se rechaza.
_RAWMODE_CORRECTO_POR_BITS = {("BGR", 24): "BGR", ("BGR", 32): "BGRX", ("BGRA", 32): "BGRA"}
# ``dwRGBBitCount`` en un DDS: 4 bytes de firma, 72 hasta ``DDS_PIXELFORMAT`` y 12 dentro de ella.
_DESPLAZAMIENTO_BITS_POR_PIXEL_DDS = 88


def _tiles(imagen: object) -> tuple[tuple[str, object], ...]:
    """Pares ``(códec, args)`` de ``imagen.tile``. Se lee ANTES de ``load()``, que vacía la lista.

    Un elemento sin nombre de códec legible cuenta como ``"?"``: así un cambio en Pillow falla cerrado.
    """
    tile = getattr(imagen, "tile", None)
    if not isinstance(tile, list):
        return (("?", None),)
    pares: list[tuple[str, object]] = []
    for elemento in tile:
        nombre = getattr(elemento, "codec_name", None)
        pares.append((nombre if isinstance(nombre, str) else "?", getattr(elemento, "args", None)))
    return tuple(pares)


def _bits_por_pixel_dds(imagen: ImageFile.ImageFile) -> int | None:
    """Bits por píxel que declara la cabecera del DDS abierto, sin mover la posición de lectura de Pillow.

    Se lee del MISMO archivo abierto y no de la ruta: así la cabecera comprobada es la de los píxeles que se decodifican.
    ``None`` si no se puede leer: el que llama rechaza el archivo.
    """
    archivo = imagen.fp
    if archivo is None:
        return None
    posicion = archivo.tell()
    try:
        archivo.seek(_DESPLAZAMIENTO_BITS_POR_PIXEL_DDS)
        crudo = archivo.read(4)
    finally:
        archivo.seek(posicion)
    return int.from_bytes(crudo, "little") if len(crudo) == 4 else None


def _mascaras_de_8_bits(args: object) -> bool:
    """``args`` del códec ``dds_rgb``: ``(bits por píxel, máscaras)`` con un byte entero por canal."""
    if not isinstance(args, tuple) or len(args) != 2:
        return False
    bits, mascaras = args
    if bits not in (24, 32) or not isinstance(mascaras, tuple) or len(mascaras) not in (3, 4):
        return False
    # Pillow lee ``bits // 8`` bytes por píxel: una máscara por encima de ese ancho deja su canal en 0, siempre.
    ancho_del_pixel = 1 << bits
    un_byte_por_canal = all(isinstance(m, int) and m in _MASCARAS_DE_8_BITS and m < ancho_del_pixel for m in mascaras)
    return un_byte_por_canal and len(set(mascaras)) == len(mascaras)


def _ocho_bits_por_canal(tiles: tuple[tuple[str, object], ...], bits_dds: int | None = None) -> bool:
    """``True`` si TODOS los tiles son de 8 bits por canal. Lo que no se reconoce cuenta como que no lo es.

    ``bits_dds``: bits por píxel de la cabecera, solo para un DDS. Sin ellos ``BGR`` y ``BGRA`` no se aceptan.
    """
    if not tiles:
        return False
    for codec, args in tiles:
        if codec in _CODECS_CON_RAWMODE:
            verificado = isinstance(args, str) and (
                args in _RAWMODES_DE_8_BITS
                or (codec == _CODEC_DDS_RAW and (args, bits_dds) in _RAWMODE_CORRECTO_POR_BITS)
            )
        elif codec == _CODEC_DDS_MASCARAS:
            verificado = _mascaras_de_8_bits(args)
        else:
            # Los DDS de bloques salen de Pillow a 8 bits; qué formato de bloques vale lo decide ``_dds_verificado``.
            verificado = codec == _CODEC_DDS_BLOQUES
        if not verificado:
            return False
    return True


def _respetar_bits_por_pixel(imagen: ImageFile.ImageFile, bits_dds: int) -> None:
    """Hace que Pillow avance los bytes que declara la cabecera (ver ``_RAWMODE_CORRECTO_POR_BITS``). Va antes de ``load()``."""
    tiles = []
    for tile in imagen.tile:
        if tile.codec_name == _CODEC_DDS_RAW and isinstance(tile.args, str):
            tile = tile._replace(args=_RAWMODE_CORRECTO_POR_BITS.get((tile.args, bits_dds), tile.args))
        tiles.append(tile)
    imagen.tile = tiles


def _formato_de_pixel_dds(imagen: object) -> str | None:
    """``pixel_format`` que el plugin DDS de Pillow deja en las imágenes COMPRIMIDAS (``BC5``, ``BC7``...).

    Es un atributo del plugin y no una API documentada: si falta en un DDS de bloques el llamador FALLA
    cerrado, porque sin saber que es BC5 se leería B = 0 como un vector inclinado. Los DDS sin comprimir
    no lo tienen (verificado ejecutando).
    """
    valor = getattr(imagen, "pixel_format", None)
    return valor if isinstance(valor, str) else None


def _dds_verificado(codecs: frozenset[str], formato_dds: str | None) -> bool:
    """DDS sin comprimir (sin formato de píxel), o de bloques con un formato de la lista verificada."""
    if formato_dds is None:
        return len(codecs) == 1 and codecs <= _CODECS_DDS_SIN_COMPRIMIR
    return codecs == {_CODEC_DDS_BLOQUES} and formato_dds in _FORMATOS_DDS_DE_BLOQUES_VERIFICADOS


def _exigir_formato_verificado(
    nombre: str,
    formato: str,
    modo: str,
    tiles: tuple[tuple[str, object], ...],
    formato_dds: str | None,
    dxt5: CanalesDXT5,
    bits_dds: int | None,
) -> None:
    """Rechaza lo no verificado ANTES de decodificar los píxeles (``load()`` es lo caro y lo riesgoso)."""
    if formato not in _CONTENEDORES_ADMITIDOS:
        raise FormatoNoSoportadoError(f"{nombre}: contenedor '{formato}' no soportado (solo PNG y DDS)")
    if modo not in _MODOS_ADMITIDOS:
        raise FormatoNoSoportadoError(f"{nombre}: modo '{modo}' no soportado (se espera RGB o RGBA de 8 bits)")
    if not _ocho_bits_por_canal(tiles, bits_dds):
        bits = "" if bits_dds is None else f", {bits_dds} bits por píxel"
        raise FormatoNoSoportadoError(
            f"{nombre}: {formato} con canales que no son de 8 bits ({list(tiles)!r}{bits}); "
            "se espera RGB o RGBA de 8 bits"
        )
    codecs = frozenset(codec for codec, _ in tiles)
    if formato == "DDS" and formato_dds in _FORMATOS_DXT5 and codecs == {_CODEC_DDS_BLOQUES} and modo == "RGBA":
        if dxt5 is CanalesDXT5.RGB or dxt5 is CanalesDXT5.AG:
            return
        raise FormatoNoSoportadoError(
            f"{nombre}: {formato_dds} no verificado. Solo si conocés los canales de todas las normales DXT5 del lote, "
            "usá --dxt5 rgb (XYZ en RGB) o --dxt5 ag (DXT5nm, XY en alfa y verde)"
        )
    if formato == "DDS" and not _dds_verificado(codecs, formato_dds):
        raise FormatoNoSoportadoError(
            f"{nombre}: DDS con códec {sorted(codecs)} y formato de píxel {formato_dds!r} no verificado"
        )


def _codigos_neutros(
    formato_dds: str | None, alfa_verde: bool
) -> tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]]:
    # Experimento propio (2026-12-29): bloques sólidos y normales planas de 32×32 comprimidas con
    # DirectXTex may2026. Reproducción por formato en test_native_parallax_normales_fuera_de_dominio.py.
    # En UNORM de 8 bits el cero cae entre 127 y 128. Los extremos RGB565 de BC1 y BC3
    # expanden los dos códigos centrales de 5 y 6 bits a 123/132 y 125/130 respectivamente.
    rgb565 = formato_dds in {"DXT1", "BC1"} or formato_dds in _FORMATOS_DXT5
    centro_x = (123, 127, 128, 132) if rgb565 and not alfa_verde else (127, 128)
    centro_y = (125, 127, 128, 130) if rgb565 else (127, 128)
    # El bit compartido de BC7 puede dejar el extremo superior de B en 254.
    frente = (254, 255) if formato_dds == "BC7" else (255,)
    return centro_x, centro_y, frente


def _centrar_neutro(
    pixeles: NDArray[np.uint8], vector: NDArray[np.float64], formato_dds: str | None, alfa_verde: bool
) -> None:
    """En Neumann, una meseta redondeada puede inclinar toda la textura. Experimento en la guía de la beta."""
    canales = pixeles[..., 3 if alfa_verde else 0], pixeles[..., 1]
    if all(bool((c == c[0, 0]).all()) for c in canales):
        # Una dirección constante puede ser un plano inclinado. El lote ya distingue el neutro uniforme.
        return
    centro_x, centro_y, _ = _codigos_neutros(formato_dds, alfa_verde)
    for eje, (canal, codigos) in enumerate(zip(canales, (centro_x, centro_y), strict=True)):
        for codigo in codigos:
            coincide = canal == codigo
            cantidad = int(coincide.sum())
            if 2 * cantidad <= canal.size:
                continue
            # En RGB565 el centro puede representar también una inclinación apreciable. Si hay detalle
            # a ambos lados y se centra más cerca de esa inclinación que de cero, respetarla.
            if codigo not in (127, 128) and int(canal.min()) < codigo < int(canal.max()):
                centro_del_detalle = (int(canal.sum()) - codigo * cantidad) / (canal.size - cantidad)
                if abs(centro_del_detalle - codigo) < abs(centro_del_detalle - 127.5):
                    break
            # Las dos muestras simétricas pueden codificar una onda tenue. Compensar solo el exceso
            # de la mayoritaria: si aparecen 66 y 62 veces, el factor es 62/66, no cero.
            opuestos = int((canal == 255 - codigo).sum())
            # Tras reconstruir Z se mantienen el dominio del píxel y la pendiente del otro eje.
            vector[..., eje][coincide & (vector[..., 2] > 0.0)] *= opuestos / cantidad
            break


def _es_neutra_uniforme(
    pixeles: NDArray[np.uint8], formato_dds: str | None, alfa_verde: bool, reconstruye_z: bool
) -> bool:
    """Reconoce el cero cuantizado antes de normalizar, sin redondear el campo de vectores."""
    centro_x, centro_y, frente = _codigos_neutros(formato_dds, alfa_verde)

    def constante(canal: int, codigos: tuple[int, ...]) -> bool:
        valores = pixeles[..., canal]
        primero = int(valores[0, 0])
        return primero in codigos and bool((valores == primero).all())

    return (
        constante(3 if alfa_verde else 0, centro_x)
        and constante(1, centro_y)
        and (reconstruye_z or constante(2, frente))
    )


@dataclass(frozen=True, slots=True)
class NormalDecoder:
    """Decodifica mapas de normales PNG/DDS a vectores unitarios DirectX (ver el docstring del módulo)."""

    source_convention: ConvencionNormal = ConvencionNormal.DIRECTX
    dxt5: CanalesDXT5 = CanalesDXT5.RECHAZAR
    centrar_neutro: bool = False  # Solo el lote con bordes de Neumann corrige las mesetas antes de normalizar.

    def decode(self, path: Path | str) -> DecodedNormal:
        exigir_dependencias()
        import numpy as np
        from PIL import Image

        ruta = Path(path)
        try:
            with warnings.catch_warnings():
                # Entre MAX_IMAGE_PIXELS y el doble Pillow solo ADVIERTE y seguiría decodificando: se eleva a error.
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(ruta) as imagen:
                    formato = imagen.format or "DESCONOCIDO"
                    modo = imagen.mode
                    tiles = _tiles(imagen)
                    formato_dds = _formato_de_pixel_dds(imagen) if formato == "DDS" else None
                    bits_dds = _bits_por_pixel_dds(imagen) if formato == "DDS" else None
                    _exigir_formato_verificado(ruta.name, formato, modo, tiles, formato_dds, self.dxt5, bits_dds)
                    if bits_dds is not None:
                        _respetar_bits_por_pixel(imagen, bits_dds)
                    imagen.load()
                    pixeles = np.asarray(imagen)
        # Un DDS con FourCC o formato DXGI que Pillow no implementa lanza NotImplementedError al abrir.
        except NotImplementedError as exc:
            raise FormatoNoSoportadoError(f"{ruta.name}: Pillow no implementa este formato ({exc})") from exc
        # Excepciones de Pillow: OSError (FileNotFoundError, UnidentifiedImageError y los fallos de
        # decodificación, verificado ejecutando), ValueError (documentada en Image.open),
        # DecompressionBombError (NO es un OSError) y la advertencia de bomba elevada a error. SyntaxError e IndexError
        # las traduce ``Image.open`` si lo roto es la cabecera, pero ``load()`` las deja subir si está después: es la
        # familia que dieron todos los trozos de PNG que Pillow interpreta, dañados a mano (el test los enumera).
        except (
            OSError,
            ValueError,
            SyntaxError,
            IndexError,
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
        ) as exc:
            raise ArchivoNormalInvalidoError(f"{ruta.name}: no se pudo leer como imagen ({exc})") from exc

        vector = pixeles[..., :3].astype(np.float64) / 255.0 * 2.0 - 1.0
        alfa_verde = formato_dds in _FORMATOS_DXT5 and self.dxt5 is CanalesDXT5.AG
        if alfa_verde:
            vector[..., 0] = pixeles[..., 3].astype(np.float64) / 255.0 * 2.0 - 1.0
        reconstruye_z = formato_dds == "BC5" or alfa_verde
        fijados = 0
        if reconstruye_z:
            # BC5 y DXT5nm solo traen X e Y. Fuera del disco unidad Z no existe: se fija en 0.
            suma = vector[..., 0] ** 2 + vector[..., 1] ** 2
            fijados = int(np.count_nonzero(suma > 1.0))
            vector[..., 2] = np.sqrt(np.maximum(1.0 - suma, 0.0))
        if self.centrar_neutro:
            _centrar_neutro(pixeles, vector, formato_dds, alfa_verde)
        if self.source_convention is ConvencionNormal.OPENGL:
            vector[..., 1] = -vector[..., 1]

        longitud = np.maximum(np.linalg.norm(vector, axis=-1, keepdims=True), _LONGITUD_MINIMA)
        normal = np.asarray(vector / longitud, dtype=np.float64)
        confianza = np.clip(normal[..., 2], 0.0, 1.0)
        normal.flags.writeable = False
        confianza.flags.writeable = False
        return DecodedNormal(
            normal=normal,
            confidence=confianza,
            source_format=formato,
            dds_pixel_format=formato_dds,
            z_reconstructed=reconstruye_z,
            clamped_pixels=fijados,
            neutra_uniforme=_es_neutra_uniforme(pixeles, formato_dds, alfa_verde, reconstruye_z),
        )
