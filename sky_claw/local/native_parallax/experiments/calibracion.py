"""NP-D0b. Ensayo reservado de los límites del generador contra pares reales de MatSynth.

La selección y los hashes de la prueba se fijan antes de integrar las normales reservadas.
El informe estima el error bajo una etiqueta técnica definida por el operador (ADR 0014, NP-X0b).
El muestreo, la procedencia de cada fila y el juicio visual requieren evidencia aparte.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import KW_ONLY, InitVar, dataclass, field, replace
from pathlib import Path

from sky_claw.local.native_parallax import gates
from sky_claw.local.native_parallax.bench import matsynth
from sky_claw.local.native_parallax.experiments import medicion, revision
from sky_claw.local.native_parallax.integrate import ALGORITMO_COHERENCIA_PERIODICO, Bordes, FiltroDeIntegracion


@dataclass(frozen=True, slots=True)
class Observacion:
    registro: matsynth.Registro
    medicion: revision.Medicion

    def __post_init__(self) -> None:
        m = self.medicion
        if (
            m.caso != self.registro.fuente.material
            or m.escenario != "matsynth_1024"
            or m.es_control_negativo
            or m.bordes is not Bordes.PERIODICOS
        ):
            raise ValueError("La medición no corresponde al material y procedimiento de NP-D0b")


def medir(
    fuente: matsynth.Fuente,
    fila: bytes,
    normal: Path,
    altura: Path,
    *,
    filtro: FiltroDeIntegracion = FiltroDeIntegracion.NINGUNO,
) -> Observacion:
    """Mide un par verificado. Dos campos planos tampoco acreditan que se haya recuperado relieve."""
    par = matsynth.preparar(fuente, fila, normal, altura)
    m = medicion.medir_textura(
        par.normal,
        caso=fuente.material,
        escenario="matsynth_1024",
        es_control_negativo=False,
        altura_verdadera=par.altura,
        bordes=Bordes.PERIODICOS,
        filtro=filtro,
    )
    # En NP-X0b el caso sintético plano tiene un error de cero si se reconstruye plano.
    # En esta prueba real se declaró de antemano que una referencia sin rango es inutilizable.
    if par.altura.min() == par.altura.max():
        m = replace(m, error_de_altura=None)
    return Observacion(par.registro, m)


@dataclass(frozen=True, slots=True)
class Resultado:
    reporte: revision.ReporteDeRevision
    cota_superior: float
    cota_ideal: float


@dataclass(frozen=True, slots=True)
class Ensayo:
    """La construcción solo recibe identidades del grupo reservado. Fija el candidato antes de medirlas."""

    derivacion: InitVar[Iterable[Observacion]]
    reservados: InitVar[Iterable[matsynth.Registro]]
    _: KW_ONLY
    cuantil: float
    tolerancia_de_altura: float
    signo_esperado: int
    confianza: float
    tasa_de_revision_maxima: float
    candidato: gates.Umbrales = field(init=False)
    huella_de_prueba: str = field(init=False)
    filtro: FiltroDeIntegracion = field(init=False)

    def __post_init__(self, derivacion: Iterable[Observacion], reservados: Iterable[matsynth.Registro]) -> None:
        tasa_de_revision_maxima = self.tasa_de_revision_maxima
        confianza = self.confianza
        for valor, nombre in ((tasa_de_revision_maxima, "tasa de revisión"), (confianza, "confianza")):
            if not isinstance(valor, (int, float)) or isinstance(valor, bool) or not 0 <= valor <= 1:
                raise ValueError(f"Probabilidad inválida para {nombre}")
        if not 0.5 <= confianza < 1:
            raise ValueError("La confianza debe estar en [0.5, 1)")
        casos = tuple(derivacion)
        registros = tuple(c.registro for c in casos)
        if any(not r.fuente.bloque.startswith("data/train-") for r in registros):
            raise ValueError("El test oficial no puede usarse para derivar límites")
        prueba = tuple(reservados)
        # Exigir unicidad sobre la unión, incluso si la reserva se tomó de otros bloques de train.
        matsynth.huella_corpus((*registros, *prueba))
        h_derivacion = matsynth.huella_corpus(registros)
        h_prueba = matsynth.huella_corpus(prueba)
        limites = revision.derivar_limites(
            (c.medicion for c in casos), cuantil=self.cuantil, tolerancia_de_altura=self.tolerancia_de_altura
        )
        # derivar_limites exige una muestra no vacía y homogénea.
        filtro = casos[0].medicion.filtro
        etiquetas = {
            FiltroDeIntegracion.NINGUNO: "NP-D0b MatSynth CC0 1024 v1",
            FiltroDeIntegracion.COHERENCIA: f"NP-D1 MatSynth CC0 1024 {ALGORITMO_COHERENCIA_PERIODICO}",
        }
        candidato = revision.candidato_desde_limites(
            limites,
            etiqueta=etiquetas[filtro],
            huella_de_derivacion=h_derivacion,
            signo_esperado=self.signo_esperado,
        )
        object.__setattr__(self, "filtro", filtro)
        object.__setattr__(self, "candidato", candidato)
        object.__setattr__(self, "huella_de_prueba", h_prueba)

    def evaluar(self, prueba: Iterable[Observacion]) -> Resultado:
        casos = tuple(prueba)
        if matsynth.huella_corpus(c.registro for c in casos) != self.huella_de_prueba:
            raise ValueError("La prueba cambió después de fijar el candidato")
        reporte = revision.simular_revision(
            (c.medicion for c in casos),
            self.candidato,
            bordes_de_los_limites=Bordes.PERIODICOS,
            filtro_de_los_limites=self.filtro,
            tolerancia_de_altura=self.tolerancia_de_altura,
        )
        t = reporte.total
        cota = (
            gates.cota_superior_binomial(t.n_aceptadas_malas, t.n_aceptadas, self.confianza) if t.n_aceptadas else 1.0
        )
        # A igual cobertura la mejor selección aparta primero las malas. Cada mala que
        # se aparta baja la cota o la mantiene. Apartar buenas solo quita evidencia.
        # Usar el cociente de enteros del gate evita redondear el presupuesto hacia abajo.
        apartar = max(
            n for n in range(min(t.n_malas, t.n_total - 1) + 1) if n / t.n_total <= self.tasa_de_revision_maxima
        )
        ideal = gates.cota_superior_binomial(t.n_malas - apartar, t.n_total - apartar, self.confianza)
        return Resultado(reporte, cota, ideal)
