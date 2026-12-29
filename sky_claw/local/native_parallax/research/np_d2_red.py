"""NP-D2 (research-only). Red periódica que corrige la altura integrada y estima su propio error.

Entradas de cada material, sobre una grilla de 128×128 reducida desde 1024×1024:

- la normal y la altura WLS del integrador del producto;
- el color de la textura;
- rasgos de DINOv2 Small (Apache-2.0) del color y de la normal, en 16×16.

La red devuelve la altura corregida y el logaritmo del error que espera. La altura final toma de la red
las frecuencias bajas y del integrador el detalle fino (:func:`fundir`).

Necesita ``torch``, que no es dependencia del proyecto: instalarlo en un entorno aparte. Ningún camino
de producción importa este módulo (ADR 0014, decisión 2). Fuentes y resultados en
``docs/design/research/native-parallax/np-d2-red-periodica.md``.
"""

from __future__ import annotations

import hashlib
import json
import math
import struct
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn.functional as F  # noqa: N812 - alias habitual de torch
from torch import nn

from sky_claw.local.native_parallax.research._entrenamiento import exigir_entrenamiento_local

TOLERANCIA = 0.05
LADO = 128
LADO_DE_ENTRADA = 256
CELDAS_DINO = 16
REVISION_DINO = "ed25f3a31f01632728cabb09d1542f84ab7b0056"
SHA256_DINO = "ae1e99fcefd534ed978cdeb8326f08030c96e28b7a81ffcbc98a857c84d14be1"
URL_DINO = f"https://huggingface.co/facebook/dinov2-small/resolve/{REVISION_DINO}/model.safetensors"
SIMETRIAS = tuple((espejo, giros) for espejo in (False, True) for giros in range(4))


# --- Rasgos de DINOv2 -------------------------------------------------------------------------------


def _leer_safetensors(ruta: Path, sha256: str) -> dict[str, torch.Tensor]:
    crudo = ruta.read_bytes()
    if hashlib.sha256(crudo).hexdigest() != sha256:
        raise ValueError(f"La huella de {ruta.name} no es la fijada")
    largo = struct.unpack("<Q", crudo[:8])[0]
    cabecera = json.loads(crudo[8 : 8 + largo])
    cabecera.pop("__metadata__", None)
    salida = {}
    for nombre, campo in cabecera.items():
        if campo["dtype"] != "F32":
            raise ValueError(f"Tipo inesperado en {nombre}: {campo['dtype']}")
        n = int(np.prod(campo["shape"]))
        datos = np.frombuffer(crudo, "<f4", count=n, offset=8 + largo + campo["data_offsets"][0])
        salida[nombre] = torch.from_numpy(datos.copy()).reshape(campo["shape"])
    return salida


class DinoV2Small:
    """ViT-S/14 mínimo. Devuelve el resumen global y los rasgos por celda de cada imagen RGB en [0, 1].

    Calcula en su propio dispositivo y devuelve en el de las imágenes.
    """

    ANCHO, CAPAS, CABEZAS, CELDA = 384, 12, 6, 14

    def __init__(self, pesos: Path, dispositivo: str = "cpu") -> None:
        self.p = {k: v.to(dispositivo) for k, v in _leer_safetensors(pesos, SHA256_DINO).items()}
        posicion = self.p["embeddings.position_embeddings"]
        lado = int((posicion.shape[1] - 1) ** 0.5)
        grilla = posicion[:, 1:].reshape(1, lado, lado, -1).permute(0, 3, 1, 2)
        grilla = F.interpolate(grilla, size=(CELDAS_DINO,) * 2, mode="bicubic", align_corners=False)
        self.posicion = torch.cat([posicion[:, :1], grilla.flatten(2).transpose(1, 2)], 1)
        self.media = torch.tensor([0.485, 0.456, 0.406], device=dispositivo)[None, :, None, None]
        self.desvio = torch.tensor([0.229, 0.224, 0.225], device=dispositivo)[None, :, None, None]

    def _lineal(self, x: torch.Tensor, clave: str) -> torch.Tensor:
        return F.linear(x, self.p[clave + ".weight"], self.p[clave + ".bias"])

    def _norma(self, x: torch.Tensor, clave: str) -> torch.Tensor:
        return F.layer_norm(x, (self.ANCHO,), self.p[clave + ".weight"], self.p[clave + ".bias"], 1e-6)

    @torch.no_grad()  # type: ignore[untyped-decorator]
    def __call__(self, imagenes: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        lado = CELDAS_DINO * self.CELDA
        x = F.interpolate(imagenes.to(self.media.device), size=(lado, lado), mode="bilinear", antialias=True)
        x = (x - self.media) / self.desvio
        base = "embeddings.patch_embeddings.projection"
        x = F.conv2d(x, self.p[base + ".weight"], self.p[base + ".bias"], stride=self.CELDA).flatten(2).transpose(1, 2)
        x = torch.cat([self.p["embeddings.cls_token"].expand(len(x), -1, -1), x], 1) + self.posicion
        b, n, _ = x.shape
        for i in range(self.CAPAS):
            capa = f"encoder.layer.{i}."
            y = self._norma(x, capa + "norm1")
            q, k, v = (
                self._lineal(y, f"{capa}attention.attention.{t}").reshape(b, n, self.CABEZAS, -1).transpose(1, 2)
                for t in ("query", "key", "value")
            )
            y = F.scaled_dot_product_attention(q, k, v).transpose(1, 2).reshape(b, n, self.ANCHO)
            x = x + self._lineal(y, capa + "attention.output.dense") * self.p[capa + "layer_scale1.lambda1"]
            y = F.gelu(self._lineal(self._norma(x, capa + "norm2"), capa + "mlp.fc1"))
            x = x + self._lineal(y, capa + "mlp.fc2") * self.p[capa + "layer_scale2.lambda1"]
        x = self._norma(x, "layernorm").to(imagenes.device)
        return x[:, 0], x[:, 1:].reshape(b, CELDAS_DINO, CELDAS_DINO, self.ANCHO)


def rasgos(
    dino: DinoV2Small, color: torch.Tensor, normal: torch.Tensor, *, con_color: bool = True
) -> tuple[torch.Tensor, torch.Tensor]:
    """(mapa de 768×16×16, resumen de 768) por material. El color ocupa la primera mitad de los canales."""
    n = len(color)
    global_, celdas = dino(torch.cat([color, normal * 0.5 + 0.5]))
    mapa = torch.cat([celdas[:n], celdas[n:]], 3).permute(0, 3, 1, 2) / 2.0
    resumen = torch.cat([global_[:n], global_[n:]], 1) / 2.0
    if not con_color:
        mapa[:, : dino.ANCHO] = 0
        resumen[:, : dino.ANCHO] = 0
    return mapa, resumen


# --- Red --------------------------------------------------------------------------------------------


class ConvToroidal(nn.Conv2d):  # type: ignore[misc]
    """Convolución 3×3 con bordes periódicos: la salida se desplaza igual que la entrada."""

    def __init__(self, entra: int, sale: int) -> None:
        super().__init__(entra, sale, 3)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = torch.cat([x[:, :, -1:], x, x[:, :, :1]], 2)
        return super().forward(torch.cat([x[..., -1:], x, x[..., :1]], 3))


class _Bloque(nn.Module):  # type: ignore[misc]
    def __init__(self, entra: int, sale: int) -> None:
        super().__init__()
        self.c1, self.g1 = ConvToroidal(entra, sale), nn.GroupNorm(8, sale)
        self.c2, self.g2 = ConvToroidal(sale, sale), nn.GroupNorm(8, sale)
        self.r = nn.Conv2d(entra, sale, 1) if entra != sale else nn.Identity()

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return F.gelu(self.g2(self.c2(F.gelu(self.g1(self.c1(x))))) + self.r(x))


class RedPeriodica(nn.Module):  # type: ignore[misc]
    """U-Net. Los rasgos de DINOv2 entran en el nivel de 16×16 y en la estimación del error."""

    CANALES_DE_ENTRADA = 9
    NIVELES = (1, 2, 3, 4, 6, 8)
    NIVEL_DINO = 3

    def __init__(self, ancho: int = 16, ancho_dino: int = 48, descarte: float = 0.4) -> None:
        super().__init__()
        ch = [ancho * m for m in self.NIVELES]
        self.descarte = descarte
        self.e = nn.ModuleList(_Bloque(a, b) for a, b in zip([self.CANALES_DE_ENTRADA, *ch], ch, strict=False))
        self.d = nn.ModuleList(_Bloque(ch[i] + ch[i - 1], ch[i - 1]) for i in range(len(ch) - 1, 0, -1))
        self.o = nn.Conv2d(ch[0], 1, 1)
        nn.init.zeros_(self.o.weight)
        nn.init.zeros_(self.o.bias)
        previo = ch[self.NIVEL_DINO - 1]
        self.pf, self.pg = nn.Conv2d(2 * DinoV2Small.ANCHO, ancho_dino, 1), nn.Linear(2 * DinoV2Small.ANCHO, ancho_dino)
        self.mez = nn.Conv2d(previo + 2 * ancho_dino, previo, 1)
        self.q = nn.Sequential(nn.Linear(ch[-1] + ancho_dino, 64), nn.GELU(), nn.Linear(64, 1))

    def forward(
        self, x: torch.Tensor, base: torch.Tensor, mapa: torch.Tensor, resumen: torch.Tensor
    ) -> tuple[torch.Tensor, torch.Tensor]:
        g = F.gelu(self.pg(F.dropout(resumen, self.descarte, self.training)))
        f = F.gelu(self.pf(F.dropout2d(mapa, self.descarte, self.training)))
        saltos = []
        for i, bloque in enumerate(self.e):
            if i:
                x = F.avg_pool2d(x, 2)
            if i == self.NIVEL_DINO:
                x = x + self.mez(torch.cat([x, f, g[..., None, None].expand(-1, -1, *x.shape[2:])], 1))
            x = bloque(x)
            saltos.append(x)
        error = self.q(torch.cat([x.mean((2, 3)), g], 1))[:, 0]
        for j, bloque in enumerate(self.d):
            x = bloque(torch.cat([F.interpolate(x, scale_factor=2, mode="nearest"), saltos[-2 - j]], 1))
        return base + self.o(x)[:, 0].float(), error.float()


# --- Datos de un lote -------------------------------------------------------------------------------


@dataclass(slots=True)
class Lote:
    """Tensores (B, C, N, N) o (B, N, N). ``altura`` es la referencia min-max y falta al predecir."""

    normal: torch.Tensor
    wls: torch.Tensor
    color: torch.Tensor
    mapa: torch.Tensor
    resumen: torch.Tensor
    altura: torch.Tensor | None = None

    def tomar(self, i: Any) -> Lote:
        return self._aplicar(lambda campo: campo[i])

    def a(self, dispositivo: str) -> Lote:
        return self._aplicar(lambda campo: campo.to(dispositivo))

    def _aplicar(self, f: Callable[[torch.Tensor], torch.Tensor]) -> Lote:
        altura = None if self.altura is None else f(self.altura)
        return Lote(f(self.normal), f(self.wls), f(self.color), f(self.mapa), f(self.resumen), altura)


def minmax(x: torch.Tensor) -> torch.Tensor:
    bajo = x.amin((-2, -1), keepdim=True)
    return (x - bajo) / (x.amax((-2, -1), keepdim=True) - bajo).clamp_min(1e-8)


def error_rms(a: torch.Tensor, b: torch.Tensor) -> torch.Tensor:
    return (a - b).pow(2).mean((-2, -1)).clamp_min(1e-12).sqrt()


def entradas(lote: Lote, *, con_color: bool = True) -> tuple[torch.Tensor, torch.Tensor]:
    """Canales sin escala propia, salvo el logaritmo de la inclinación media. También la altura base min-max."""
    pendiente = -lote.normal[:, :2] / lote.normal[:, 2:].clamp_min(0.05)
    media = pendiente.pow(2).mean((1, 2, 3), True).sqrt().clamp_min(1e-5)
    centrada = lote.wls - lote.wls.mean((1, 2), True)
    centrada = centrada / centrada.pow(2).mean((1, 2), True).sqrt().clamp_min(1e-9)
    base = minmax(lote.wls)
    color = (lote.color - lote.color.mean((2, 3), True)) / 0.15
    luz = lote.color.mean(1, True)
    luz = luz - luz.mean((2, 3), True)
    luz = luz / luz.pow(2).mean((2, 3), True).sqrt().clamp_min(1e-3)
    if not con_color:
        color, luz = color * 0, luz * 0
    canales = [
        (pendiente / media).clamp(-8, 8),
        centrada[:, None].clamp(-8, 8),
        base[:, None] * 2 - 1,
        color,
        luz.clamp(-8, 8),
        ((media.log() + 3) / 1.5).expand(-1, 1, *lote.wls.shape[1:]),
    ]
    return torch.cat(canales, 1), base


def transformar(lote: Lote, espejo: bool, giros: int, corrimiento: tuple[int, int] = (0, 0)) -> Lote:
    """Simetría del cuadrado y traslación sobre el toro. La normal gira junto con la grilla.

    ``corrimiento`` va en celdas de DINOv2 para mover los rasgos y los mapas la misma distancia.
    """
    n, c, m = lote.normal, lote.color, lote.mapa
    campos = [lote.wls] + ([] if lote.altura is None else [lote.altura])
    if espejo:
        n = n.flip(3) * n.new_tensor([-1, 1, 1])[None, :, None, None]
        c, m, campos = c.flip(3), m.flip(3), [h.flip(2) for h in campos]
    for _ in range(giros % 4):
        n = torch.rot90(n, 1, (2, 3))
        n = torch.stack([n[:, 1], -n[:, 0], n[:, 2]], 1)
        c, m, campos = torch.rot90(c, 1, (2, 3)), torch.rot90(m, 1, (2, 3)), [torch.rot90(h, 1, (1, 2)) for h in campos]
    if corrimiento != (0, 0):
        celda = n.shape[-1] // m.shape[-1]
        paso = (corrimiento[0] * celda, corrimiento[1] * celda)
        n, c, m = n.roll(paso, (2, 3)), c.roll(paso, (2, 3)), m.roll(corrimiento, (2, 3))
        campos = [h.roll(paso, (1, 2)) for h in campos]
    return Lote(n, campos[0], c, m, lote.resumen, campos[1] if len(campos) > 1 else None)


def deshacer(altura: torch.Tensor, espejo: bool, giros: int) -> torch.Tensor:
    altura = torch.rot90(altura, -giros, (1, 2))
    return altura.flip(2) if espejo else altura


def _mosaico(x: torch.Tensor) -> torch.Tensor:
    plano = x[:, None] if x.ndim == 3 else x
    plano = F.avg_pool2d(plano, 2).repeat(1, 1, 2, 2)
    return plano[:, 0] if x.ndim == 3 else plano


def aumentar(lote: Lote, azar: np.random.Generator) -> Lote:
    """Simetrías, traslación, mosaico 2×2 a media resolución y cambios de color."""
    assert lote.altura is not None
    corrimiento = (int(azar.integers(CELDAS_DINO)), int(azar.integers(CELDAS_DINO)))
    lote = transformar(lote, bool(azar.integers(2)), int(azar.integers(4)), corrimiento)
    assert lote.altura is not None
    if azar.random() < 0.25:
        normal = F.normalize(_mosaico(lote.normal), dim=1)
        altura = minmax(_mosaico(lote.altura))
        lote = Lote(normal, _mosaico(lote.wls), _mosaico(lote.color), _mosaico(lote.mapa), lote.resumen, altura)
    n = len(lote.normal)
    escala = torch.as_tensor(azar.uniform(0.7, 1.3, (n, 3, 1, 1)), dtype=torch.float32, device=lote.color.device)
    brillo = torch.as_tensor(azar.uniform(-0.1, 0.1, (n, 1, 1, 1)), dtype=torch.float32, device=lote.color.device)
    lote.color = (lote.color * escala + brillo).clamp(0, 1)
    return lote


# --- Entrenamiento ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Receta:
    epocas: int = 34
    ancho: int = 16
    tamano_de_lote: int = 16
    paso: float = 2e-3
    semilla: int = 0
    con_color: bool = True


def perdida(cruda: torch.Tensor, previsto: torch.Tensor, altura: torch.Tensor) -> torch.Tensor:
    """Satura los errores grandes: importa entrar en la tolerancia, no repartir mejoras donde ya es inviable."""
    directo, medido = error_rms(cruda, altura), error_rms(minmax(cruda), altura)
    ajuste = directo / (directo + TOLERANCIA) + medido / (medido + TOLERANCIA)
    return ajuste.mean() + 0.05 * (previsto - medido.detach().log()).pow(2).mean()


def entrenar(
    datos: Lote, receta: Receta, *, dispositivo: str = "cpu", avisar: Callable[[str], None] = print
) -> dict[str, Any]:
    """Entrena una red y devuelve el promedio móvil de sus pesos junto con la receta."""
    exigir_entrenamiento_local()
    if datos.altura is None:
        raise ValueError("Entrenar exige la altura de referencia")
    if len(datos.normal) < receta.tamano_de_lote:
        raise ValueError(f"Hacen falta al menos {receta.tamano_de_lote} materiales y hay {len(datos.normal)}")
    torch.manual_seed(receta.semilla)
    azar = np.random.default_rng(receta.semilla)
    red = RedPeriodica(receta.ancho).to(dispositivo)
    optimizador = torch.optim.AdamW(red.parameters(), receta.paso, weight_decay=1e-2)
    promedio = {k: v.detach().clone() for k, v in red.state_dict().items()}
    n = len(datos.normal)
    pasos = max(1, receta.epocas * (n // receta.tamano_de_lote))
    hecho = 0
    for epoca in range(1, receta.epocas + 1):
        orden, total = azar.permutation(n), 0.0
        for i in range(0, n - receta.tamano_de_lote + 1, receta.tamano_de_lote):
            avance = hecho / pasos
            hecho += 1
            for grupo in optimizador.param_groups:
                coseno = 0.5 * (1 + math.cos(math.pi * avance))
                grupo["lr"] = receta.paso * min(1.0, 20 * avance + 0.02) * coseno
            indices = torch.from_numpy(orden[i : i + receta.tamano_de_lote])
            lote = aumentar(datos.tomar(indices).a(dispositivo), azar)
            x, base = entradas(lote, con_color=receta.con_color)
            corrimiento = azar.uniform(-0.4, 0.4, (len(x), 1, 1))
            x[:, 8] += torch.as_tensor(corrimiento, dtype=torch.float32, device=x.device)
            with torch.autocast(dispositivo.split(":")[0], torch.bfloat16):
                cruda, previsto = red(x, base, lote.mapa, lote.resumen)
            assert lote.altura is not None
            valor = perdida(cruda, previsto, lote.altura)
            optimizador.zero_grad()
            valor.backward()
            nn.utils.clip_grad_norm_(red.parameters(), 1.0)
            optimizador.step()
            total += float(valor.detach())
            decae = min(0.995, (1 + hecho) / (10 + hecho))
            for k, v in red.state_dict().items():
                promedio[k].mul_(decae).add_(v, alpha=1 - decae)
        avisar(f"época {epoca}/{receta.epocas}: pérdida {total / max(1, n // receta.tamano_de_lote):.4f}")
    return {"pesos": {k: v.cpu() for k, v in promedio.items()}, "receta": asdict(receta)}


# --- Predicción -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Prediccion:
    altura: np.ndarray
    """Promedio de las alturas min-max de todas las redes y simetrías, en la grilla reducida."""
    error_previsto: float
    """Promedio del logaritmo del error esperado."""
    rasgos: dict[str, float]


def dispositivo_de(red: RedPeriodica) -> torch.device:
    return next(red.parameters()).device


@torch.no_grad()  # type: ignore[untyped-decorator]
def predecir(redes: Sequence[RedPeriodica], lote: Lote, *, con_color: bool = True) -> Prediccion:
    """Un material (B = 1). Promedia las ocho simetrías de cada red, en el dispositivo de las redes."""
    crudas, previstos = [], []
    dispositivo = dispositivo_de(redes[0])
    lote = lote.a(str(dispositivo))
    for red in redes:
        red.eval()
        for espejo, giros in SIMETRIAS:
            girado = transformar(lote, espejo, giros)
            x, base = entradas(girado, con_color=con_color)
            with torch.autocast(dispositivo.type, torch.bfloat16):
                altura, previsto = red(x, base, girado.mapa, girado.resumen)
            crudas.append(deshacer(altura, espejo, giros)[0].double().cpu().numpy())
            previstos.append(float(previsto))
    pila = np.stack(crudas)
    rango = np.ptp(pila, axis=(1, 2), keepdims=True)
    normalizadas = np.divide(pila - pila.min((1, 2), keepdims=True), rango, out=np.zeros_like(pila), where=rango > 0)
    media = normalizadas.mean(0)
    desvios = ((normalizadas - media) ** 2).mean((1, 2))
    return Prediccion(
        altura=media,
        error_previsto=float(np.mean(previstos)),
        rasgos={
            "q": float(np.mean(previstos)),
            "qsd": float(np.std(previstos)),
            "dispersion": float(np.sqrt(desvios.mean())),
            "disp_max": float(np.sqrt(desvios.max())),
            "hi": float(pila.mean(0).max()),
            "lo": float(pila.mean(0).min()),
        },
    )


def _radio(n: int) -> np.ndarray:
    y, x = np.abs(np.fft.fftfreq(n, d=1.0 / n))[:, None], np.fft.rfftfreq(n, d=1.0 / n)[None, :]
    return np.asarray(np.hypot(y, x))


def _subir(campo: np.ndarray, n: int) -> np.ndarray:
    """Inversa espectral del promedio por bloques: deshace su atenuación y su medio píxel. Descarta Nyquist."""
    s = campo.shape[0]
    mitad = s // 2
    destino, origen = np.r_[0:mitad, n - mitad + 1 : n], np.r_[0:mitad, s - mitad + 1 : s]
    ampliado = np.zeros((n, n), complex)
    ampliado[np.ix_(destino, destino)] = np.fft.fft2(campo)[np.ix_(origen, origen)]
    k, f = n // s, np.fft.fftfreq(n, d=1.0 / n)
    promedio = np.ones(n)
    promedio[destino[1:]] = np.sin(np.pi * f[destino[1:]] * k / n) / (k * np.sin(np.pi * f[destino[1:]] / n))
    fase = np.exp(-1j * np.pi * f * (k - 1) / n) / promedio
    return np.asarray(np.fft.ifft2(ampliado * fase[:, None] * fase[None, :]).real * (n / s) ** 2)


def fundir(baja: np.ndarray, integrada: np.ndarray) -> np.ndarray:
    """Frecuencias bajas de la red y altas del integrador, con la escala ajustada en la banda común."""
    n, s = integrada.shape[0], baja.shape[0]
    radio = _radio(n)
    a, b = np.fft.rfft2(_subir(baja, n)), np.fft.rfft2(integrada)
    comun = (radio >= s / 16) & (radio <= s / 4)
    escala = float((b[comun].conj() * a[comun]).real.sum() / max(float((abs(b[comun]) ** 2).sum()), 1e-30))
    paso = np.clip((radio - s / 4) / (0.45 * s - s / 4), 0, 1)
    peso = 0.5 * (1 + np.cos(np.pi * paso))
    return np.asarray(np.fft.irfft2(peso * a + (1 - peso) * max(0.0, escala) * b, s=(n, n)))
