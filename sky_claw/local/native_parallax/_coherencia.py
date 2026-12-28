"""Atenuación opcional del ruido de integración (experimento propio NP-D1).

Sobre la misma grilla del solver, la energía del gradiente de la solución estima la señal.
El residuo ponderado de las dos pendientes estima la energía incompatible con esa solución.
Se comparan por octavas, sin mirar una altura de referencia ni la identidad del material.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from types import ModuleType

    import numpy as np
    from numpy.typing import NDArray


# Parámetro de la reconstrucción, independiente de los límites de aceptación. Procedimiento y barrido
# en docs/design/research/native-parallax/np-d1-coherencia.md.
_PESO_DEL_RESIDUO = 2.0


def _energia_residual(
    _np: ModuleType,
    espectro: NDArray[np.complex128],
    eje: NDArray[np.float64],
    objetivo: NDArray[np.float64],
    datos: NDArray[np.float64],
    peso: NDArray[np.float64],
) -> NDArray[np.float64]:
    """El objetivo ya incluye la escala del eje. Bajo el piso se compara contra pendiente cero."""
    residuo = _np.fft.irfft2(1j * eje * espectro, s=objetivo.shape)
    residuo *= peso
    residuo -= datos * objetivo
    energia = _np.abs(_np.fft.rfft2(residuo))
    energia *= energia
    return cast("NDArray[np.float64]", energia)


def _por_octava(
    _np: ModuleType,
    energia: NDArray[np.float64],
    inferior: NDArray[np.intp],
    fraccion: NDArray[np.float64],
    ancho: int,
) -> NDArray[np.float64]:
    """Consume la energía de media FFT real. El conjugado omitido cuenta lo mismo que su pareja."""
    alto = energia.shape[0]
    energia[0, 0] = 0.0
    energia[:, 1:] *= 2.0
    # En Nyquist una de las dos derivadas se anula por convención. No es evidencia de ruido.
    if ancho % 2 == 0:
        energia[:, -1] = 0.0
    if alto % 2 == 0:
        energia[alto // 2] = 0.0
    # Repartir cada modo entre los mismos centros que luego interpolan su ganancia evita
    # que una octava vecina vacía apague un modo limpio justo en la frontera.
    hacia_arriba = energia * fraccion
    energia -= hacia_arriba
    lo = _np.bincount(inferior.ravel(), weights=energia.ravel())
    hi = _np.bincount(inferior.ravel(), weights=hacia_arriba.ravel())
    potencias = _np.zeros(len(lo) + 1)
    potencias[:-1] = lo
    potencias[1:] += hi
    return cast("NDArray[np.float64]", potencias)


def filtrar_por_coherencia(
    _np: ModuleType,
    altura: NDArray[np.float64],
    *,
    p: NDArray[np.float64],
    q: NDArray[np.float64],
    datos: NDArray[np.float64],
    peso: NDArray[np.float64],
    wx: NDArray[np.float64],
    wy: NDArray[np.float64],
) -> NDArray[np.float64]:
    """Calcula una ganancia entre cero y uno por octava sobre la solución convergida de WLS."""
    alto, ancho = altura.shape
    espectro = _np.fft.rfft2(altura)
    ruido = _energia_residual(_np, espectro, wx, p, datos, peso)
    ruido += _energia_residual(_np, espectro, wy, q, datos, peso)
    # En las mismas unidades que el residuo ponderado. La constante es inobservable.
    radio2 = wx * wx + wy * wy
    senal = _np.abs(espectro)
    senal *= senal
    senal *= radio2
    senal *= float(peso.mean()) ** 2

    # El paso es 2π en el toro y π en la extensión por espejo. Recuperar la posición
    # geométrica de Nyquist solo para interpolar, nunca para derivar.
    paso = float(wx[0, 1])
    radio2 /= paso * paso
    if ancho % 2 == 0:
        radio2[:, -1] += (ancho // 2) ** 2
    if alto % 2 == 0:
        radio2[alto // 2] += (alto // 2) ** 2
    radio2[0, 0] = 1.0
    _np.log2(radio2, out=radio2)
    posicion = radio2
    posicion *= 0.5
    posicion -= 0.5
    _np.maximum(posicion, 0.0, out=posicion)
    inferior = posicion.astype(_np.intp)
    fraccion = posicion - inferior
    s = _por_octava(_np, senal, inferior, fraccion, ancho)
    del senal
    r = _por_octava(_np, ruido, inferior, fraccion, ancho)
    del ruido, inferior, fraccion
    # La pérdida es cuadrática para residuos débiles. hypot evita elevar al cuadrado
    # energías enormes o diminutas antes de calcular el cociente acotado.
    total = _np.hypot(s, _PESO_DEL_RESIDUO * r)
    ganancia = _np.divide(s, total, out=_np.ones_like(s), where=total > 0.0)
    ganancia *= ganancia
    espectro *= _np.interp(posicion, _np.arange(ganancia.size), ganancia)
    del posicion
    espectro[0, 0] = 0.0
    filtrada = _np.fft.irfft2(espectro, s=altura.shape)
    return cast("NDArray[np.float64]", _np.ascontiguousarray(filtrada))
