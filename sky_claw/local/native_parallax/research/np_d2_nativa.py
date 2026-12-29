"""NP-D2 (research-only). Integra la normal original de 4096×4096 y entrega la altura reducida a 1024×1024.

Reducir la normal antes de integrar cambia la superficie: promediar direcciones no es promediar pendientes, y los
píxeles casi verticales dejan de pesar menos que sus vecinos. Acá se integra primero y se reduce la altura.

Resuelve el mismo sistema que ``integrate`` con bordes periódicos y peso ``nz``. Usa precisión simple y una tolerancia
de 1e-3 porque en 4096² el integrador del producto tarda cerca de un minuto por material. Un test los compara.
"""

from __future__ import annotations

import io

import numpy as np

from sky_claw.local.native_parallax.integrate import NZ_PISO_NUMERICO

TOLERANCIA_RELATIVA = 1e-3
MAX_ITERACIONES = 60


class SinConvergenciaError(RuntimeError):
    """El gradiente conjugado no llegó a la tolerancia."""


def integrar(normal: np.ndarray, *, tolerancia: float = TOLERANCIA_RELATIVA) -> np.ndarray:
    """Altura de media cero en unidades de textura. ``normal``: cuadrada, unitaria y en convención DirectX."""
    n = normal.shape[0]
    nz = normal[..., 2]
    definido = nz >= NZ_PISO_NUMERICO
    if not definido.any():
        return np.zeros((n, n))
    peso = np.where(definido, nz, nz[definido].mean()).astype(np.float32)
    tx = np.where(definido, -normal[..., 0], 0).astype(np.float32)
    ty = np.where(definido, -normal[..., 1], 0).astype(np.float32)
    wy = (2j * np.pi * np.fft.fftfreq(n, d=1.0 / n)).astype(np.complex64)[:, None]
    wx = (2j * np.pi * np.fft.rfftfreq(n, d=1.0 / n)).astype(np.complex64)[None, :]
    wy[n // 2], wx[0, -1] = 0, 0
    laplaciano = float(peso.mean()) * (np.abs(wx) ** 2 + np.abs(wy) ** 2)
    inverso = np.zeros_like(laplaciano)
    np.divide(1.0, laplaciano, out=inverso, where=laplaciano > 0)
    parejas = np.full(n // 2 + 1, 2.0)  # el espectro real guarda una sola de cada pareja conjugada
    parejas[[0, -1]] = 1.0

    def punto(a: np.ndarray, b: np.ndarray) -> float:
        return float(((a.real * b.real + a.imag * b.imag).sum(0, dtype=np.float64) * parejas).sum())

    def adjunto(u: np.ndarray, v: np.ndarray) -> np.ndarray:
        salida = -wx * np.fft.rfft2(u)
        salida -= wy * np.fft.rfft2(v)
        return salida

    def operador(s: np.ndarray) -> np.ndarray:
        return adjunto(np.fft.irfft2(wx * s, s=(n, n)) * peso, np.fft.irfft2(wy * s, s=(n, n)) * peso)

    residuo = adjunto(tx, ty)
    x = np.zeros_like(residuo)
    meta = tolerancia * punto(residuo, residuo) ** 0.5
    z = inverso * residuo
    d = z.copy()
    rz = punto(residuo, z)
    for _ in range(MAX_ITERACIONES):
        if punto(residuo, residuo) ** 0.5 <= meta:
            break
        a = operador(d)
        paso = np.float32(rz / punto(d, a))
        x += paso * d
        residuo -= paso * a
        z = inverso * residuo
        siguiente = punto(residuo, z)
        d = z + np.float32(siguiente / rz) * d
        rz = siguiente
    else:
        if punto(residuo, residuo) ** 0.5 > meta:
            raise SinConvergenciaError(f"No convergió en {MAX_ITERACIONES} iteraciones")
    return np.asarray(np.fft.irfft2(x, s=(n, n)), dtype=np.float64)


def decodificar_opengl(png: bytes) -> np.ndarray:
    """Normal de un PNG OpenGL de 8 bits, pasada a DirectX. Precisión simple: 4096² ocupa 200 MB."""
    from PIL import Image

    with Image.open(io.BytesIO(png), formats=["PNG"]) as imagen:
        v = np.asarray(imagen.convert("RGB")).astype(np.float32) / np.float32(127.5) - 1
    v[..., 1] *= -1
    v /= np.maximum(np.sqrt((v * v).sum(2, keepdims=True)), np.float32(1e-9))
    return v


def reducir(campo: np.ndarray, lado: int) -> np.ndarray:
    k = campo.shape[0] // lado
    return np.asarray(campo.reshape(lado, k, lado, k).mean((1, 3)))


def altura_desde_original(png: bytes, lado: int) -> np.ndarray:
    normal = decodificar_opengl(png)
    n = normal.shape[0]
    if normal.shape[1] != n or n < lado or n & (n - 1):
        raise ValueError(f"Se esperaba una normal cuadrada, potencia de dos y de {lado} o más: {normal.shape[:2]}")
    return reducir(integrar(normal), lado)
