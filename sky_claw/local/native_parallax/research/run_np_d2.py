"""NP-D2 (research-only). Entrena, congela y mide la red periódica con selección de casos confiables.

Orden del ensayo (cada paso lee lo que dejó el anterior y nada más):

1. ``adquirir``: baja los materiales CC0 del registro y verifica sus huellas.
2. ``entrenar``: cuatro redes, cada una sin un cuarto de las familias de desarrollo.
3. ``medir --grupo desarrollo``: cada material con la red que no lo vio (fuera de pliegue).
4. ``medir --grupo calibracion``: con las cuatro redes juntas.
5. ``congelar``: ajusta el selector con (3), elige el corte con (3) y (4) y fija todo por huella.
6. ``medir --grupo reserva --congelado …``: una sola vez, y solo si el candidato cumplió las dos metas en (5).

Uso, desde la raíz del repo y en un entorno con ``torch`` y ``pyarrow``::

    python -m sky_claw.local.native_parallax.research.run_np_d2 adquirir --datos D:/np-d2
    python -m sky_claw.local.native_parallax.research.run_np_d2 entrenar --datos D:/np-d2 --pesos D:/np-d2/pesos --dispositivo cuda

Los datos, los pesos y las mediciones intermedias quedan fuera del repositorio. El resultado describe una
muestra: no publica umbrales ni habilita aprobaciones (``gates.UMBRALES_VIGENTES`` sigue en ``None``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

import numpy as np

from sky_claw.local.native_parallax import gates
from sky_claw.local.native_parallax.experiments import seleccion
from sky_claw.local.native_parallax.research import np_d2_corpus as corpus
from sky_claw.local.native_parallax.research._entrenamiento import exigir_entrenamiento_local

REGISTRO = Path(__file__).resolve().parents[4] / "docs/design/research/native-parallax/np-d2-red-periodica.json"
TOLERANCIA = 0.05
VERSION_DE_LAS_ENTRADAS = "np-d2.v3"
"""Cambia con cualquier cambio en ``preparar``: unas redes entrenadas con otra versión no son comparables."""
LIMITES = seleccion.Limites(confianza=0.95, error_maximo=0.05, revision_maxima=0.15)
RASGOS_LOGARITMICOS = ("qsd", "dispersion", "disp_max", "cambio", "acuerdo_red", "acuerdo_base", "pendiente")
RASGOS_LINEALES = ("q", "media_base", "media_red", "hi", "lo")
COBERTURAS_DE_LA_REJILLA = tuple(c / 1000 for c in range(40, 1001, 10))


# --- Selector (sin torch) -----------------------------------------------------------------------------


def _error_normalizado(valor: Any) -> float:
    """El RMSE de alturas normalizadas está en [0, 1]. Un NaN nunca puede contar como acierto."""
    if isinstance(valor, bool) or not isinstance(valor, (int, float)) or not 0 <= valor <= 1:
        raise SystemExit(f"Error normalizado inválido: {valor!r}")
    return float(valor)


def _fuera_de_tolerancia(medicion: Mapping[str, Any]) -> bool:
    return _error_normalizado(medicion["red"]) > TOLERANCIA


def _matriz(mediciones: Sequence[Mapping[str, Any]]) -> np.ndarray:
    return np.array(
        [
            [math.log(max(m["rasgos"][k], 1e-6)) for k in RASGOS_LOGARITMICOS]
            + [m["rasgos"][k] for k in RASGOS_LINEALES]
            for m in mediciones
        ],
        dtype=np.float64,
    )


def ajustar_selector(x: np.ndarray, malo: np.ndarray, *, penalizacion: float = 3.0) -> dict[str, list[float]]:
    """Regresión logística con penalización cuadrática sobre variables tipificadas. Newton hasta converger."""
    exigir_entrenamiento_local()
    media, desvio = x.mean(0), x.std(0) + 1e-9
    a = np.column_stack([np.ones(len(x)), (x - media) / desvio])
    castigo = np.diag([0.0] + [penalizacion] * x.shape[1])
    w = np.zeros(a.shape[1])
    for _ in range(50):
        p = 1 / (1 + np.exp(-(a @ w)))
        paso = np.linalg.solve((a * (p * (1 - p))[:, None]).T @ a + castigo, a.T @ (p - malo) + castigo @ w)
        w -= paso
        if np.abs(paso).max() < 1e-10:
            break
    return {"media": media.tolist(), "desvio": desvio.tolist(), "pesos": w.tolist()}


def puntuar(selector: Mapping[str, Sequence[float]], x: np.ndarray) -> np.ndarray:
    """Probabilidad estimada de quedar fuera de la tolerancia. Menor es más confiable."""
    w = np.asarray(selector["pesos"])
    z = (x - np.asarray(selector["media"])) / np.asarray(selector["desvio"])
    return np.asarray(1 / (1 + np.exp(-(w[0] + z @ w[1:]))))


def _pliegue_del_selector(familia: str) -> int:
    return int(hashlib.sha256(f"selector-d2\n{familia}".encode()).hexdigest(), 16) % 5


def puntajes_fuera_de_pliegue(mediciones: Sequence[Mapping[str, Any]]) -> np.ndarray:
    x = _matriz(mediciones)
    malo = np.array([_fuera_de_tolerancia(m) for m in mediciones], dtype=np.float64)
    grupo = np.array([_pliegue_del_selector(corpus.familia(m["material"])) for m in mediciones])
    salida = np.empty(len(x))
    for k in range(5):
        salida[grupo == k] = puntuar(ajustar_selector(x[grupo != k], malo[grupo != k]), x[grupo == k])
    return salida


def _casos(mediciones: Iterable[Mapping[str, Any]], puntajes: Iterable[float]) -> list[seleccion.Caso]:
    return [
        seleccion.Caso(m["material"], float(p), _fuera_de_tolerancia(m))
        for m, p in zip(mediciones, puntajes, strict=True)
    ]


def probabilidad_de_confirmar(malos: int, aceptados: int, total: int, reserva: int) -> float:
    """Chance de que una reserva de ese tamaño confirme el corte, si se repite la proporción observada.

    Usa la media posterior con previa de Jeffreys, para no premiar un corte con cero errores por azar.
    """
    if not aceptados:
        return 0.0
    riesgo = (malos + 0.5) / (aceptados + 1)
    n = round(reserva * aceptados / total)
    if not n:
        return 0.0
    chance, k = 0.0, 0
    while k <= n and gates.cota_superior_binomial(k, n, LIMITES.confianza) <= LIMITES.error_maximo:
        chance += math.comb(n, k) * riesgo**k * (1 - riesgo) ** (n - k)
        k += 1
    return chance


def elegir_corte(casos: Sequence[seleccion.Caso], rejilla: Sequence[float], reserva: int) -> dict[str, Any]:
    """Entre los cortes que pasan la secuencia fija, el que más chance tiene de confirmarse en la reserva.

    Si alguno cumple además la meta de revisión, se elige entre esos y el candidato es apto para la reserva. Si no,
    ya se sabe que falla: la reserva no se abre y queda para otro candidato.
    """
    permisivo = seleccion.derivar_corte(casos, rejilla=rejilla, limites=LIMITES)
    recorrido = []
    for corte in rejilla:
        r = seleccion.evaluar(casos, corte=corte, limites=LIMITES)
        recorrido.append(
            {
                "corte": corte,
                "aceptados": r.aceptados,
                "malos": r.malos_aceptados,
                "cota": r.cota_superior,
                "revision": r.revision,
                "chance_de_confirmar": probabilidad_de_confirmar(r.malos_aceptados, r.aceptados, r.total, reserva),
                "aprobado": permisivo is not None and corte <= permisivo,
            }
        )
    aprobados = [r for r in recorrido if r["aprobado"]]
    completos = [r for r in aprobados if r["revision"] <= LIMITES.revision_maxima]
    elegido = max(completos or aprobados, key=lambda r: r["chance_de_confirmar"], default=None)
    return {
        "corte": None if elegido is None else elegido["corte"],
        "corte_mas_permisivo": permisivo,
        "apto_para_reserva": bool(completos),
        "recorrido": recorrido,
    }


def congelar(
    desarrollo: Sequence[Mapping[str, Any]], calibracion: Sequence[Mapping[str, Any]], tamano_de_la_reserva: int
) -> dict[str, Any]:
    """Ajusta el selector y elige el corte. No recibe ninguna medición de la reserva.

    La rejilla sale de los puntajes de desarrollo. La secuencia fija la recorre sobre la unión de desarrollo
    (fuera de pliegue) y calibración.
    """
    malo = np.array([_fuera_de_tolerancia(m) for m in desarrollo], dtype=np.float64)
    selector = ajustar_selector(_matriz(desarrollo), malo)
    propios = puntajes_fuera_de_pliegue(desarrollo)
    casos = _casos(desarrollo, propios) + _casos(calibracion, puntuar(selector, _matriz(calibracion)))
    rejilla = sorted({float(np.quantile(propios, c)) for c in COBERTURAS_DE_LA_REJILLA})
    return {
        "selector": selector | {"rasgos": [*RASGOS_LOGARITMICOS, *RASGOS_LINEALES]},
        "limites": asdict(LIMITES),
        "tolerancia": TOLERANCIA,
        **elegir_corte(casos, rejilla, tamano_de_la_reserva),
    }


# --- Red (con torch) ----------------------------------------------------------------------------------


def _reducir(campo: np.ndarray, lado: int) -> np.ndarray:
    k = campo.shape[0] // lado
    return np.asarray(campo.reshape((lado, k, lado, k) + campo.shape[2:]).mean((1, 3)))


def _minmax(h: np.ndarray) -> np.ndarray:
    if not np.isfinite(h).all():
        raise ValueError("La altura contiene valores no finitos")
    return np.asarray((h - h.min()) / np.ptp(h)) if np.ptp(h) > 0 else np.zeros_like(h)


def _rmse(h: np.ndarray, referencia: np.ndarray) -> float:
    """Criterio de NP-D0b: sin rango en cualquiera de los dos campos, el caso cuenta como error total."""
    if np.ptp(h) == 0 or np.ptp(referencia) == 0:
        return 1.0
    return float(np.sqrt(np.mean((_minmax(h) - _minmax(referencia)) ** 2)))


def preparar(
    campo_normal: np.ndarray,
    base: np.ndarray,
    color: np.ndarray,
    dino: Any,
    *,
    altura: np.ndarray | None = None,
    con_color: bool = True,
) -> Any:
    """Lote de un material: extrae rasgos a 256 y baja todo a la grilla de la red.

    ``base`` es la altura integrada a la resolución original. Integrar la normal reducida da otra superficie, peor: el
    primer candidato lo hacía y aprendió a corregir ese daño en vez del error del integrador.
    ``altura`` es la referencia y solo hace falta para entrenar.
    """
    import torch
    import torch.nn.functional as F  # noqa: N812 - alias habitual de torch

    from sky_claw.local.native_parallax.research import np_d2_red as red

    normal = _reducir(campo_normal, red.LADO_DE_ENTRADA)
    normal /= np.maximum(np.linalg.norm(normal, axis=2, keepdims=True), 1e-9)
    n = torch.from_numpy(normal).float().permute(2, 0, 1)[None]
    w = torch.from_numpy(_reducir(base, red.LADO_DE_ENTRADA)).float()[None, None]
    c = torch.from_numpy(np.round(_reducir(color.astype(np.float64), red.LADO_DE_ENTRADA)) / 255)
    c = c.float().permute(2, 0, 1)[None]
    mapa, resumen = red.rasgos(dino, c, n, con_color=con_color)
    k, h = red.LADO_DE_ENTRADA // red.LADO, None
    if altura is not None:
        h = torch.from_numpy(_minmax(_reducir(altura, red.LADO_DE_ENTRADA))).float()[None, None]
        h = F.avg_pool2d(h, k)[:, 0]
    w, c = (F.avg_pool2d(v, k) for v in (w, c))
    return red.Lote(F.normalize(F.avg_pool2d(n, k), dim=1), w[:, 0], c, mapa, resumen, h)


def reconstruir(
    normal: np.ndarray, base: np.ndarray, color: np.ndarray, redes: Sequence[Any], dino: Any, *, con_color: bool = True
) -> tuple[np.ndarray, dict[str, float]]:
    """Altura corregida por la red y rasgos del selector. No recibe la referencia."""
    from sky_claw.local.native_parallax.integrate import Bordes, gradientes_de_normal
    from sky_claw.local.native_parallax.metrics import acuerdo_normal
    from sky_claw.local.native_parallax.research import np_d2_red as red

    prediccion = red.predecir(redes, preparar(normal, base, color, dino, con_color=con_color), con_color=con_color)
    fundida = red.fundir(prediccion.altura, base)
    g = gradientes_de_normal(normal)
    reducida = _minmax(_reducir(base, red.LADO))
    rasgos = prediccion.rasgos | {
        "cambio": float(np.sqrt(np.mean((reducida - _minmax(prediccion.altura)) ** 2))),
        "acuerdo_base": acuerdo_normal(normal, base, bordes=Bordes.PERIODICOS).p95_grados,
        "acuerdo_red": acuerdo_normal(normal, fundida, bordes=Bordes.PERIODICOS).p95_grados,
        "pendiente": float(np.sqrt(np.mean(g.p**2 + g.q**2))),
        "media_base": float(_minmax(base).mean()),
        "media_red": float(_minmax(fundida).mean()),
    }
    return fundida, rasgos


def medir_material(campos: corpus.Campos, redes: Sequence[Any], dino: Any, *, con_color: bool = True) -> dict[str, Any]:
    fundida, rasgos = reconstruir(campos.normal, campos.base, campos.color, redes, dino, con_color=con_color)
    return {"base": _rmse(campos.base, campos.altura), "red": _rmse(fundida, campos.altura), "rasgos": rasgos}


def _huella_archivo(ruta: Path) -> str:
    return hashlib.sha256(ruta.read_bytes()).hexdigest()


def huella_de(valor: Any) -> str:
    crudo = json.dumps(valor, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(crudo.encode("utf-8")).hexdigest()


def _guardar_json(ruta: Path, documento: Any, **opciones: Any) -> None:
    """Escribe entero o nada: un corte no deja un archivo a medias que impida repetir la orden."""
    with tempfile.TemporaryDirectory(dir=ruta.parent) as carpeta:
        temporal = Path(carpeta) / "medicion.json"
        temporal.write_text(json.dumps(documento, allow_nan=False, **opciones), encoding="utf-8")
        # Si otra corrida publicó antes, no se reemplaza su medición ni su candidato.
        if os.name == "nt":
            temporal.rename(ruta)
        else:
            ruta.hardlink_to(temporal)


def _disponibles(registro: Path, datos: Path, grupo: str) -> list[corpus.Material]:
    todos = [m for m in corpus.leer_registro(registro) if m.grupo == grupo]
    hay = [m for m in todos if (datos / f"{m.nombre}.npz").exists()]
    if len(hay) != len(todos):
        print(f"Faltan {len(todos) - len(hay)} de {len(todos)} materiales de {grupo}")
    return hay


def _identidad_del_pliegue(ruta: Path, documento: Mapping[str, Any]) -> tuple[int, int]:
    """Qué pliegue quedó fuera al entrenar la red y cuántos había.

    Los pesos publicados son anteriores a este dato: se reconocen por su huella exacta en el registro del ensayo.
    """
    if "pliegue" in documento and "pliegues" in documento:
        return int(documento["pliegue"]), int(documento["pliegues"])
    publicados = json.loads(REGISTRO.read_text(encoding="utf-8"))["candidato"]["pesos"]
    if publicados.get(ruta.name) != _huella_archivo(ruta):
        raise SystemExit(f"{ruta.name} no declara a cuál de los pliegues pertenece: hay que volver a entrenarla")
    return int(ruta.stem.removeprefix("pliegue-")), len(publicados)


def _cargar_redes(carpeta: Path, dispositivo: str) -> tuple[list[Any], dict[str, str], bool]:
    """Las redes en el orden de su pliegue. Exige el juego completo.

    Con uno parcial, un material de desarrollo se mediría con una red que lo vio al entrenar.
    """
    import torch

    from sky_claw.local.native_parallax.research import np_d2_red as red

    rutas = sorted(carpeta.glob("pliegue-*.pt"))
    if not rutas:
        raise SystemExit(f"No hay redes en {carpeta}")
    redes: dict[int, Any] = {}
    color, cantidades = set(), set()
    for ruta in rutas:
        z = torch.load(ruta, map_location=dispositivo, weights_only=True)
        if z.get("entradas") != VERSION_DE_LAS_ENTRADAS:
            raise SystemExit(f"{ruta.name} se entrenó con otra versión de las entradas")
        propio, cantidad = _identidad_del_pliegue(ruta, z)
        if ruta.name != f"pliegue-{propio}.pt":
            raise SystemExit(f"{ruta.name} contiene la red {propio}: los pliegues están cambiados de nombre")
        modelo = red.RedPeriodica(z["receta"]["ancho"]).to(dispositivo)
        modelo.load_state_dict(z["pesos"])
        redes[propio] = modelo.eval()
        color.add(z["receta"]["con_color"])
        cantidades.add(cantidad)
    if len(cantidades) != 1 or set(redes) != set(range(max(cantidades))):
        raise SystemExit(f"Hay redes de los pliegues {sorted(redes)} y se entrenaron con {sorted(cantidades)} pliegues")
    if len(color) != 1:
        raise SystemExit("Las redes mezclan recetas con y sin color")
    return [redes[k] for k in sorted(redes)], {r.name: _huella_archivo(r) for r in rutas}, color.pop()


def _dino(datos: Path, dispositivo: str) -> Any:
    from sky_claw.local.native_parallax.research import np_d2_red as red

    ruta = datos / "dinov2-small.safetensors"
    if not ruta.exists():
        crudo, _ = corpus.pedir(red.URL_DINO)
        ruta.write_bytes(crudo)
    return red.DinoV2Small(ruta, dispositivo)


def _orden_adquirir(a: argparse.Namespace) -> None:
    pedidos = [m for m in corpus.leer_registro(a.registro) if a.grupo in (None, m.grupo)]
    materiales = corpus.repartir(pedidos, a.parte, a.partes)[: a.maximo]
    fallas = 0
    for nombre, estado in corpus.adquirir(materiales, a.datos):
        if estado not in ("ok", "ya"):
            fallas += 1
            print(f"{nombre}: {estado}", flush=True)
    print(f"{len(materiales) - fallas} de {len(materiales)} materiales listos")
    if fallas:
        raise SystemExit(1)


def _lote_de_desarrollo(a: argparse.Namespace) -> tuple[Any, list[str]]:
    """Materiales de desarrollo ya reducidos. Se guardan junto a los datos porque prepararlos tarda minutos."""
    import torch

    from sky_claw.local.native_parallax.research import np_d2_red as red

    campos_del_lote = ("normal", "wls", "color", "mapa", "resumen", "altura")
    materiales = _disponibles(a.registro, a.datos, "desarrollo")
    clave = huella_de(
        [VERSION_DE_LAS_ENTRADAS, not a.sin_color, [[m.nombre, m.huella, m.huella_4k] for m in materiales]]
    )
    guardado = a.datos / f"desarrollo-{clave[:16]}.pt"
    if not guardado.exists():
        dino, lotes, nombres = _dino(a.datos, a.dispositivo), [], []
        for m in materiales:
            campos = corpus.leer(a.datos / f"{m.nombre}.npz")
            if np.ptp(campos.altura) > 0:
                entrada = (campos.normal, campos.base, campos.color)
                lotes.append(preparar(*entrada, dino, altura=campos.altura, con_color=not a.sin_color))
                nombres.append(m.nombre)
        juntos = {c: torch.cat([getattr(x, c) for x in lotes]) for c in campos_del_lote}
        torch.save({"nombres": nombres, "campos": juntos}, guardado)
    z = torch.load(guardado, weights_only=True, mmap=True)
    return red.Lote(*(z["campos"][c] for c in campos_del_lote)), z["nombres"]


def _orden_entrenar(a: argparse.Namespace) -> None:
    exigir_entrenamiento_local()
    import torch

    from sky_claw.local.native_parallax.research import np_d2_red as red

    datos, nombres = _lote_de_desarrollo(a)
    a.pesos.mkdir(parents=True, exist_ok=True)
    for k in range(a.pliegues) if a.pliegue is None else [a.pliegue]:
        propios = [i for i, n in enumerate(nombres) if corpus.pliegue(corpus.familia(n), a.pliegues) != k]
        print(f"pliegue {k}: {len(propios)} materiales de {len(nombres)}", flush=True)
        receta = red.Receta(epocas=a.epocas, ancho=a.ancho, semilla=k, con_color=not a.sin_color)
        salida = red.entrenar(
            datos.tomar(torch.tensor(propios)),
            receta,
            dispositivo=a.dispositivo,
            avisar=lambda texto, k=k: print(f"pliegue {k}, {texto}", flush=True),  # type: ignore[misc]
        )
        identidad = {"entradas": VERSION_DE_LAS_ENTRADAS, "pliegue": k, "pliegues": a.pliegues}
        torch.save(salida | identidad, a.pesos / f"pliegue-{k}.pt")


def _abrir_reserva(registro: Path, candidato: Mapping[str, Any]) -> str:
    """Ata la reserva al primer candidato que la mide y devuelve su huella.

    La marca queda junto al registro, que está versionado: no depende del nombre de la salida ni de la carpeta de
    datos. El mismo candidato puede retomar una medición cortada, porque da los mismos números.
    """
    marca, huella = registro.with_name(f"{registro.stem}.reserva-abierta.json"), huella_de(candidato)
    try:
        with marca.open("x", encoding="utf-8") as archivo:
            json.dump({"candidato": huella, "pesos": candidato["pesos"]}, archivo, indent=1)
    except FileExistsError:
        try:
            anterior = json.loads(marca.read_text(encoding="utf-8"))["candidato"]
        except (ValueError, KeyError, TypeError) as error:
            raise SystemExit(f"{marca} es ilegible: la reserva se da por usada") from error
        if anterior != huella:
            raise SystemExit(f"La reserva ya la abrió otro candidato, según {marca}") from None
    return huella


def _exigir_apto(candidato: Mapping[str, Any]) -> None:
    if candidato.get("apto_para_reserva") is not True:
        raise SystemExit(
            "El candidato ya incumple una meta o no declara apto_para_reserva: true. La reserva no se abre"
        )


def _orden_medir(a: argparse.Namespace) -> None:
    if a.salida.exists():
        raise SystemExit(f"{a.salida} ya existe: una muestra se mide una sola vez por candidato")
    redes, huellas, color = _cargar_redes(a.pesos, a.dispositivo)
    documento: dict[str, Any] = {"entradas": VERSION_DE_LAS_ENTRADAS, "grupo": a.grupo, "pesos": huellas}
    candidato = None
    if a.grupo == "reserva":
        if a.congelado is None:
            raise SystemExit("La reserva exige --congelado")
        candidato = json.loads(a.congelado.read_text(encoding="utf-8"))
        if candidato["pesos"] != huellas:
            raise SystemExit("Las redes no son las del candidato congelado")
        _exigir_apto(candidato)
    dino, filas = _dino(a.datos, a.dispositivo), []
    materiales = _disponibles(a.registro, a.datos, a.grupo)[a.parte :: a.partes]
    if candidato is not None:
        documento["candidato"] = _abrir_reserva(a.registro, candidato)
    for m in materiales:
        propias = [redes[corpus.pliegue(corpus.familia(m.nombre), len(redes))]] if a.grupo == "desarrollo" else redes
        medida = medir_material(corpus.leer(a.datos / f"{m.nombre}.npz"), propias, dino, con_color=color)
        filas.append({"material": m.nombre, **medida})
    _guardar_json(a.salida, documento | {"filas": filas})
    dentro = sum(f["red"] <= TOLERANCIA for f in filas), sum(f["base"] <= TOLERANCIA for f in filas)
    print(f"{a.grupo}: {len(filas)} materiales. Dentro de tolerancia: red {dentro[0]}, integrador {dentro[1]}")


def _leer_mediciones(rutas: Iterable[Path], registro: Path, **esperado: Any) -> list[dict[str, Any]]:
    """Filas de un grupo completo. Exige que las hayan producido las redes y las entradas que se declaran."""
    filas: list[dict[str, Any]] = []
    esperado = {"entradas": VERSION_DE_LAS_ENTRADAS} | esperado
    for ruta in rutas:
        documento = json.loads(ruta.read_text(encoding="utf-8"))
        distintos = [k for k, v in esperado.items() if documento.get(k) != v]
        if distintos:
            raise SystemExit(f"{ruta} es de otra medición. No coincide: {', '.join(distintos)}")
        for fila in documento["filas"]:
            for campo in ("base", "red"):
                _error_normalizado(fila[campo])
            filas.append(fila)
    grupo = sorted(m.nombre for m in corpus.leer_registro(registro) if m.grupo == esperado["grupo"])
    if sorted(f["material"] for f in filas) != grupo:
        raise SystemExit(f"Hace falta una vez cada material de {esperado['grupo']}: son {len(grupo)}, hay {len(filas)}")
    return filas


def _orden_congelar(a: argparse.Namespace) -> None:
    if a.salida.exists():
        raise SystemExit(f"{a.salida} ya existe")
    _, huellas, color = _cargar_redes(a.pesos, "cpu")
    desarrollo = _leer_mediciones(a.desarrollo, a.registro, grupo="desarrollo", pesos=huellas)
    calibracion = _leer_mediciones(a.calibracion, a.registro, grupo="calibracion", pesos=huellas)
    reserva = [m for m in corpus.leer_registro(a.registro) if m.grupo == "reserva"]
    candidato = congelar(desarrollo, calibracion, len(reserva)) | {"pesos": huellas, "con_color": color}
    _guardar_json(a.salida, candidato, ensure_ascii=False, indent=1)
    print(f"corte {candidato['corte']}  huella del candidato {huella_de(candidato)}")


def _orden_evaluar(a: argparse.Namespace) -> None:
    candidato = json.loads(a.congelado.read_text(encoding="utf-8"))
    _exigir_apto(candidato)
    esperado = {"grupo": "reserva", "pesos": candidato["pesos"], "candidato": huella_de(candidato)}
    mediciones = _leer_mediciones(a.mediciones, a.registro, **esperado)
    casos = _casos(mediciones, puntuar(candidato["selector"], _matriz(mediciones)))
    resultado = seleccion.evaluar(casos, corte=candidato["corte"], limites=LIMITES)
    print(json.dumps(asdict(resultado) | {"cumple": resultado.cumple}, ensure_ascii=False, indent=1))


def _orden_comparar(a: argparse.Namespace) -> None:
    """Contra lo publicado en el registro, para saber si otra máquina da los mismos números."""
    if not math.isfinite(a.tolerancia) or a.tolerancia < 0:
        raise SystemExit("La tolerancia debe ser finita y no negativa")
    tablas = json.loads(a.registro.read_text(encoding="utf-8"))["mediciones"].values()
    publicado = {f[0]: f[1:3] for t in tablas for f in t["filas"]}
    filas = [f for r in a.mediciones for f in json.loads(r.read_text(encoding="utf-8"))["filas"]]
    comunes = [m for m in filas if m["material"] in publicado]
    if not comunes:
        raise SystemExit("Ningún material medido está en el registro")
    diferencia = max(
        abs(_error_normalizado(m[k]) - _error_normalizado(v))
        for m in comunes
        for k, v in zip(("base", "red"), publicado[m["material"]], strict=True)
    )
    print(f"{len(comunes)} materiales. Mayor diferencia: {diferencia:.6f}. Admitida: {a.tolerancia}")
    if diferencia > a.tolerancia:
        raise SystemExit(1)


def _dds_l8(altura: np.ndarray) -> bytes:
    from sky_claw.local.native_parallax import export

    return export.construir_dds_l8([export.cuantizar_a_8_bits(n) for n in export.generar_mips(_minmax(altura))])


def _orden_aplicar(a: argparse.Namespace) -> None:
    """Una textura suelta, para mirarla en el juego. Escribe las dos alturas con el mismo formato y tamaño.

    Integra a la resolución del archivo y reduce la altura a 1024 si es mayor, igual que en el ensayo.
    """
    from PIL import Image

    from sky_claw.local.native_parallax.decode import CanalesDXT5, NormalDecoder
    from sky_claw.local.native_parallax.research import np_d2_nativa as nativa

    normal = NormalDecoder(dxt5=CanalesDXT5[a.canales_dxt5.upper()]).decode(a.normal).normal
    lado = normal.shape[0]
    if normal.shape[1] != lado or lado < 256 or lado & (lado - 1):
        raise SystemExit("La normal tiene que ser cuadrada, potencia de dos y de 256 o más")
    base = nativa.integrar(normal)
    if lado > corpus.LADO:
        lado, base = corpus.LADO, _reducir(base, corpus.LADO)
        normal = _reducir(normal, lado)
        normal /= np.maximum(np.linalg.norm(normal, axis=2, keepdims=True), 1e-9)
    with Image.open(a.color) as imagen:
        color = np.asarray(imagen.convert("RGB").resize((lado, lado), Image.Resampling.BOX))
    redes, huellas, con_color = _cargar_redes(a.pesos, a.dispositivo)
    dino = _dino(a.datos, a.dispositivo)
    fundida, rasgos = reconstruir(normal, base, color, redes, dino, con_color=con_color)
    informe: dict[str, Any] = {"pesos": huellas, "rasgos": rasgos}
    if a.congelado is not None:
        candidato = json.loads(a.congelado.read_text(encoding="utf-8"))
        if candidato["pesos"] != huellas:
            raise SystemExit("Las redes no son las del candidato congelado")
        informe["riesgo_estimado"] = float(puntuar(candidato["selector"], _matriz([informe]))[0])
    a.salida.mkdir(parents=True, exist_ok=True)
    for nombre, altura in (("integrador", base), ("red", fundida)):
        (a.salida / f"{nombre}.dds").write_bytes(_dds_l8(altura))
    texto = json.dumps(informe, ensure_ascii=False, indent=1)
    (a.salida / "informe.json").write_text(texto, encoding="utf-8")
    print(texto)


def _orden_pareja(a: argparse.Namespace) -> None:
    """Integrador y referencia de un material público, para comparar en el juego si se nota la diferencia de escala."""
    from PIL import Image

    material = next((m for m in corpus.leer_registro(a.registro) if m.nombre == a.material), None)
    if material is None:
        raise SystemExit(f"{a.material} no está en el registro")
    if material.grupo == "reserva":
        raise SystemExit(f"{a.material} pertenece a la reserva: no se mira hasta medir un candidato apto")
    for _, estado in corpus.adquirir([material], a.datos):
        if estado not in ("ok", "ya"):
            raise SystemExit(estado)
    campos = corpus.leer(a.datos / f"{material.nombre}.npz")
    a.salida.mkdir(parents=True, exist_ok=True)
    for nombre, altura in (("integrador", campos.base), ("referencia", campos.altura)):
        (a.salida / f"{nombre}.dds").write_bytes(_dds_l8(altura))
    Image.fromarray(campos.color).save(a.salida / "color.png")
    # El alfa de la normal es el brillo especular en Skyrim: en cero, los reflejos no distraen del relieve.
    normal = np.zeros((*campos.normal.shape[:2], 4), dtype=np.uint8)
    normal[..., :3] = np.rint((campos.normal + 1) * 127.5)
    Image.fromarray(normal).save(a.salida / "normal.png")
    informe = {
        "material": material.nombre,
        "error": _rmse(campos.base, campos.altura),
        "correlacion": float(np.corrcoef(campos.base.ravel(), campos.altura.ravel())[0, 1]),
    }
    texto = json.dumps(informe, ensure_ascii=False, indent=1)
    (a.salida / "informe.json").write_text(texto, encoding="utf-8")
    print(texto)


def main(argumentos: Sequence[str] | None = None) -> None:
    p = argparse.ArgumentParser(description="Ensayo NP-D2")
    p.add_argument("--registro", type=Path, default=REGISTRO)
    ordenes = p.add_subparsers(required=True)

    def orden(nombre: str, funcion: Any) -> argparse.ArgumentParser:
        o = ordenes.add_parser(nombre)
        o.set_defaults(funcion=funcion)
        return o

    o = orden("adquirir", _orden_adquirir)
    o.add_argument("--datos", type=Path, required=True)
    o.add_argument("--grupo", choices=corpus.GRUPOS)
    o.add_argument("--maximo", type=int, help="bajar solo los primeros, para una prueba corta")
    o.add_argument("--parte", type=int, default=0)
    o.add_argument("--partes", type=int, default=1, help="repartir la descarga entre varias ventanas")
    o = orden("entrenar", _orden_entrenar)
    o.add_argument("--datos", type=Path, required=True)
    o.add_argument("--pesos", type=Path, required=True)
    o.add_argument("--dispositivo", default="cpu")
    o.add_argument("--epocas", type=int, default=34)
    o.add_argument("--ancho", type=int, default=16)
    o.add_argument("--pliegues", type=int, default=4)
    o.add_argument("--pliegue", type=int, help="entrenar solo este pliegue, para repartir el trabajo")
    o.add_argument("--sin-color", action="store_true")
    o = orden("medir", _orden_medir)
    o.add_argument("--datos", type=Path, required=True)
    o.add_argument("--pesos", type=Path, required=True)
    o.add_argument("--grupo", choices=corpus.GRUPOS, required=True)
    o.add_argument("--salida", type=Path, required=True)
    o.add_argument("--congelado", type=Path)
    o.add_argument("--dispositivo", default="cpu")
    o.add_argument("--parte", type=int, default=0)
    o.add_argument("--partes", type=int, default=1)
    o = orden("congelar", _orden_congelar)
    o.add_argument("--desarrollo", type=Path, nargs="+", required=True)
    o.add_argument("--calibracion", type=Path, nargs="+", required=True)
    o.add_argument("--pesos", type=Path, required=True)
    o.add_argument("--salida", type=Path, required=True)
    o = orden("evaluar", _orden_evaluar)
    o.add_argument("--mediciones", type=Path, nargs="+", required=True)
    o.add_argument("--congelado", type=Path, required=True)
    o = orden("comparar", _orden_comparar)
    o.add_argument("--mediciones", type=Path, nargs="+", required=True)
    o.add_argument("--tolerancia", type=float, default=0.001)
    o = orden("aplicar", _orden_aplicar)
    o.add_argument("--normal", type=Path, required=True)
    o.add_argument("--color", type=Path, required=True)
    o.add_argument("--datos", type=Path, required=True)
    o.add_argument("--pesos", type=Path, required=True)
    o.add_argument("--salida", type=Path, required=True)
    o.add_argument("--congelado", type=Path)
    o.add_argument("--canales-dxt5", choices=("rechazar", "rgb", "ag"), default="rechazar")
    o.add_argument("--dispositivo", default="cpu")
    o = orden("pareja", _orden_pareja)
    o.add_argument("--material", required=True)
    o.add_argument("--datos", type=Path, required=True)
    o.add_argument("--salida", type=Path, required=True)
    a = p.parse_args(argumentos)
    a.funcion(a)


if __name__ == "__main__":
    main()
