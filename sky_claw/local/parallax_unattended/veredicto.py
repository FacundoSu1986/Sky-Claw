"""Veredicto de un lote de parallax: ¿el trabajo SIRVE, o sólo terminó?

Por qué existe este módulo
--------------------------
El informe del generador (``informe_parallax.json``) describe cada textura con DOS ejes que
no son intercambiables:

===============  ==========================================  ==============================
eje              pregunta que contesta                      valores
===============  ==========================================  ==============================
``estado``       ¿dónde terminó el archivo?                  ESCRITA / EN_REVISION / NO_* / SIN_CONFIRMAR
``veredicto``    ¿el resultado sirve?                        AUTO_ACCEPT / REVIEW
===============  ==========================================  ==============================

``conteos`` agrega el PRIMERO, y el código de salida del generador se deriva de ``completo``,
que también mira el primero. Medido en el rig real (issue #792): con ``--incluir-revision``
una textura con ``veredicto: REVIEW`` queda ``estado: ESCRITA``, ``conteos.EN_REVISION`` da
cero y el proceso sale 0. Así se publicaron tres de quince mapas planos.

Este módulo contesta la otra pregunta, y es el ÚNICO lugar que decide éxito en una corrida
desatendida. **No importa el generador**: consume el informe como artefacto con su
``version_del_lote``, para que un cambio en el generador no pueda redefinir en silencio qué
significa "listo".

Reglas, en orden de precedencia (la primera que aplica gana)
-----------------------------------------------------------
1. ``INCONSISTENTE`` — el informe no se puede creer: forma inválida (también si no dice de qué
   ``corrida`` es ni si miró un ``perfil``), ``conteos`` que no cuadran con ``archivos``, archivo
   escrito sin veredicto, o artefacto publicado sin registro del codificador. Un informe que se
   contradice no certifica nada, ni siquiera un fallo: por eso va por encima de ``FAIL``.
2. ``FAIL`` — hay trabajo perdido o en duda: ``NO_PROCESADA``, ``NO_ESCRITA``, ``SIN_CONFIRMAR`` (la escritura se cortó y no
   se sabe si quedó en el mod), una ``interrupcion`` declarada, lote vacío, o una corrida que no terminó (``EN_CURSO``: el
   generador marca el informe al empezar, y si muere a mitad eso es lo que queda).
3. ``REVIEW`` — todo se escribió, pero algo quedó en revisión. **Aunque esté en disco.** También si el
   perfil de MO2 dice que el juego no va a usar la salida, o que la va a usar en lugar del parallax que
   ya trae otro mod; y si no se miró ningún perfil, porque entonces no se sabe.
4. ``PASS`` — sólo si nada de eso pasa.

``PASS`` es el único veredicto que devuelve 0. Los otros tres devuelven códigos distintos
entre sí para que quien llama pueda distinguir "hay que mirar" de "está roto" sin parsear
texto.

Límites declarados
------------------
Este módulo NO verifica que el artefacto en disco exista ni que tenga relieve: eso es
``auditor.py``. Un ``PASS`` acá significa "el informe no se contradice y nada quedó en
revisión", no "la textura está bien".
"""

from __future__ import annotations

import enum
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final


class VeredictoDelLote(enum.StrEnum):
    """Veredicto de la corrida completa. Sólo ``PASS`` es éxito."""

    PASS = "pass"
    REVIEW = "review"
    FAIL = "fail"
    INCONSISTENTE = "inconsistente"


class MotivoDelLote(enum.StrEnum):
    """Por qué el lote no es ``PASS``. Vocabulario cerrado: agregar uno exige revisar la tabla."""

    FORMA_INVALIDA = "forma_invalida"
    LOTE_VACIO = "lote_vacio"
    CONTEO_DIVERGENTE = "conteo_divergente"
    ENCODER_NO_REGISTRADO = "encoder_no_registrado"
    ENCODER_NO_VERIFICADO = "encoder_no_verificado"
    SALIDA_SIN_HUELLA = "salida_sin_huella"
    ARCHIVO_SIN_VEREDICTO = "archivo_sin_veredicto"
    VEREDICTO_INCOHERENTE = "veredicto_incoherente"
    ARTEFACTO_INVALIDO = "artefacto_invalido"
    ARTEFACTO_NO_CONFIABLE = "artefacto_no_confiable"
    ARCHIVO_NO_PROCESADO = "archivo_no_procesado"
    ARCHIVO_NO_ESCRITO = "archivo_no_escrito"
    ARCHIVO_SIN_CONFIRMAR = "archivo_sin_confirmar"
    LOTE_INTERRUMPIDO = "lote_interrumpido"
    CORRIDA_SIN_TERMINAR = "corrida_sin_terminar"
    ARCHIVO_EN_REVISION = "archivo_en_revision"
    RUTAS_OMITIDAS = "rutas_omitidas"
    AVISOS_DEL_PERFIL = "avisos_del_perfil"
    PERFIL_SIN_MIRAR = "perfil_sin_mirar"


#: Motivos que hacen que el informe no se pueda creer (precedencia 1).
MOTIVOS_DE_INCONSISTENCIA: Final[frozenset[MotivoDelLote]] = frozenset(
    {
        MotivoDelLote.FORMA_INVALIDA,
        MotivoDelLote.CONTEO_DIVERGENTE,
        MotivoDelLote.ENCODER_NO_REGISTRADO,
        MotivoDelLote.ARCHIVO_SIN_VEREDICTO,
        MotivoDelLote.VEREDICTO_INCOHERENTE,
    }
)

#: Motivos de trabajo perdido o artefacto corrupto/ausente en disco (precedencia 2).
MOTIVOS_DE_FALLA: Final[frozenset[MotivoDelLote]] = frozenset(
    {
        MotivoDelLote.LOTE_VACIO,
        MotivoDelLote.ARCHIVO_NO_PROCESADO,
        MotivoDelLote.ARCHIVO_NO_ESCRITO,
        MotivoDelLote.ARCHIVO_SIN_CONFIRMAR,
        MotivoDelLote.LOTE_INTERRUMPIDO,
        MotivoDelLote.CORRIDA_SIN_TERMINAR,
        MotivoDelLote.ARTEFACTO_INVALIDO,
    }
)

#: Motivos que dejan el lote en revisión (precedencia 3). ``ARTEFACTO_NO_CONFIABLE`` lo pone
#: ``composicion.combinar`` cuando el post-check del artefacto encontró altura plana o un formato
#: no medible: un mapa plano es indistinguible de una superficie lisa mirando sólo el archivo,
#: así que no puede ser ``FAIL``.
MOTIVOS_DE_REVISION: Final[frozenset[MotivoDelLote]] = frozenset(
    {
        MotivoDelLote.ARCHIVO_EN_REVISION,
        MotivoDelLote.ENCODER_NO_VERIFICADO,
        MotivoDelLote.SALIDA_SIN_HUELLA,
        MotivoDelLote.ARTEFACTO_NO_CONFIABLE,
        MotivoDelLote.RUTAS_OMITIDAS,
        MotivoDelLote.AVISOS_DEL_PERFIL,
        MotivoDelLote.PERFIL_SIN_MIRAR,
    }
)

#: Versiones del contrato del informe que esta capa sabe interpretar (``lote.VERSION_DEL_LOTE``).
VERSIONES_DEL_LOTE_CONOCIDAS: Final[frozenset[str]] = frozenset({"np-a0a.v1"})

# La capa es independiente del generador. El test de paridad obliga a revisar las dos partes al cambiar de binario.
_ENCODER_VERIFICADO: Final = ("may2026", "dcfdec10244e02cf5037fba089c55fb7e1326b1c8181742d77d15fa5cb5eef06")

#: Estados que declara el generador. Vocabulario cerrado (``lote.EstadoDeArchivo``).
ESTADOS_CONOCIDOS: Final[frozenset[str]] = frozenset(
    {"ESCRITA", "EN_REVISION", "NO_PROCESADA", "NO_ESCRITA", "SIN_CONFIRMAR"}
)

#: Si la corrida que escribió el informe terminó. Vocabulario cerrado (``cli.EstadoDeLaCorrida``).
ESTADOS_DE_CORRIDA_CONOCIDOS: Final[frozenset[str]] = frozenset({"EN_CURSO", "TERMINADA"})

#: Lo que el generador avisa de la SALIDA en el perfil de MO2. Vocabulario cerrado (``diagnostico_perfil.TIPO_*``).
AVISOS_DEL_PERFIL_CONOCIDOS: Final[frozenset[str]] = frozenset(
    {"SALIDA NO HABILITADA", "SALIDA TAPADA", "TAPA EL PARALLAX DE OTRO MOD"}
)

#: Veredictos que declara el generador. Vocabulario cerrado (``gates.Veredicto``).
VEREDICTOS_CONOCIDOS: Final[frozenset[str]] = frozenset({"AUTO_ACCEPT", "REVIEW"})

#: Efectos que declara el escritor (``output_writer.EfectoDeSalida``). Vocabulario cerrado.
EFECTOS_CONOCIDOS: Final[frozenset[str]] = frozenset(
    {"PUBLICADA", "REEMPLAZADA", "OMITIDA", "RETIRADA", "PRESERVADA", "SOLTADA", "CONFLICTO", "FALLIDA"}
)

#: Efectos del escritor que dejan un archivo en la salida (``output_writer.EfectoDeSalida``).
#: ``OMITIDA`` cuenta: la caché vigente dejó el archivo de una corrida anterior.
EFECTOS_QUE_DEJAN_ARCHIVO: Final[frozenset[str]] = frozenset({"PUBLICADA", "REEMPLAZADA", "OMITIDA"})

#: Efectos del escritor que reportan fallo al aplicar sobre la salida.
EFECTOS_FALLIDOS: Final[frozenset[str]] = frozenset({"CONFLICTO", "FALLIDA"})

_PATRON_SHA256_HEX: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}\Z")

#: Códigos de salida. Distintos a propósito: ``PASS`` es el único 0.
CODIGOS_DE_SALIDA: Final[Mapping[VeredictoDelLote, int]] = MappingProxyType(
    {
        VeredictoDelLote.PASS: 0,
        VeredictoDelLote.FAIL: 1,
        VeredictoDelLote.INCONSISTENTE: 2,
        VeredictoDelLote.REVIEW: 3,
    }
)


class InformeInvalidoError(ValueError):
    """El informe no tiene la forma del contrato: no se adivina, se rechaza."""


@dataclass(frozen=True, slots=True)
class _Archivo:
    """Lo que este módulo necesita de cada entrada de ``archivos``. El resto se ignora."""

    ruta: str
    estado: str
    efecto: str | None
    veredicto: str | None
    sha256_salida: str | None


@dataclass(frozen=True, slots=True)
class _OtraRuta:
    """Entrada de ``otras_rutas``: salidas previas conservadas, retiradas o con conflicto."""

    ruta: str
    efecto: str
    sha256_salida: str | None


@dataclass(frozen=True, slots=True)
class CorridaDelInforme:
    """Qué corrida escribió el informe, como la declaró el generador. ``fin`` es ``None`` si no terminó.

    Las fechas son texto y no se comparan (el reloj de la máquina puede cambiar): están para que el operador reconozca un
    informe viejo.
    """

    id: str
    inicio: str
    fin: str | None


@dataclass(frozen=True, slots=True)
class DecisionDelLote:
    """Veredicto + todo lo que lo sostiene, para que el operador no tenga que re-derivarlo."""

    veredicto: VeredictoDelLote
    motivos: tuple[MotivoDelLote, ...]
    rutas: tuple[str, ...]
    conteos: Mapping[str, int]
    detalle: str = ""
    corrida: CorridaDelInforme | None = None  # ``None`` si el informe no se pudo leer

    @property
    def es_exito(self) -> bool:
        return self.veredicto is VeredictoDelLote.PASS


def _texto(valor: object, campo: str) -> str:
    if not isinstance(valor, str) or not valor:
        raise InformeInvalidoError(f"{campo} debe ser un texto no vacío, no {valor!r}")
    return valor


def _opcional(valor: object, campo: str) -> str | None:
    if valor is None:
        return None
    return _texto(valor, campo)


def _validar_amplitud(valor: object, campo: str) -> None:
    if valor is None:
        return
    if not isinstance(valor, Mapping):
        raise InformeInvalidoError(f"{campo} debe ser un objeto o None")
    desviacion = valor.get("desviacion")
    if isinstance(desviacion, bool) or not isinstance(desviacion, (int, float)) or not (0 <= desviacion <= 1):
        raise InformeInvalidoError(f"{campo}.desviacion = {desviacion!r} debe ser un número finito en [0, 1]")


def _huella_de_salida(entrada: Mapping[str, object], efecto: str | None) -> str | None:
    """Los informes anteriores siguen siendo legibles. No certifican la identidad de lo que queda en disco."""
    huella = entrada.get("sha256_salida")
    if huella is None:
        return None
    if (
        efecto not in EFECTOS_QUE_DEJAN_ARCHIVO
        or not isinstance(huella, str)
        or not _PATRON_SHA256_HEX.fullmatch(huella)
    ):
        raise InformeInvalidoError("sha256_salida inválida o declarada para un efecto que no deja archivo")
    return huella


def _leer_salida_anterior(
    entrada: Mapping[str, object], ruta: str, estado: str, efecto: str | None
) -> _OtraRuta | None:
    """La salida anterior solo puede ser la caché de esa misma ruta cuando no se publicó la medición nueva."""
    if "salida_anterior" not in entrada:
        return None
    previa = entrada["salida_anterior"]
    if estado not in ("EN_REVISION", "NO_PROCESADA") or efecto is not None or not isinstance(previa, Mapping):
        raise InformeInvalidoError("salida_anterior incompatible con el estado o el efecto de la entrada")
    anterior = _texto(previa.get("ruta"), "salida_anterior.ruta")
    if anterior.casefold() != ruta.casefold() or previa.get("efecto") != "OMITIDA":
        raise InformeInvalidoError("salida_anterior debe ser una salida OMITIDA de la misma ruta")
    huella = _huella_de_salida(previa, "OMITIDA")
    if huella is None:
        raise InformeInvalidoError("salida_anterior sin sha256_salida")
    return _OtraRuta(ruta=anterior, efecto="OMITIDA", sha256_salida=huella)


def _leer_archivos(informe: Mapping[str, object], vistas: set[str]) -> tuple[_Archivo, ...]:
    # La ausencia de filtro identifica la reconstrucción original. El filtro experimental
    # todavía no tiene política validada. Un AUTO_ACCEPT suyo contradice al generador.
    parametros = informe.get("parametros", {})
    if not isinstance(parametros, Mapping):
        raise InformeInvalidoError("'parametros' debe ser un objeto")
    filtro = _texto(parametros.get("filtro", "ninguno"), "parametros.filtro")
    if filtro not in {"ninguno", "coherencia"}:
        raise InformeInvalidoError(f"filtro de integración desconocido: {filtro!r}")
    crudo = informe.get("archivos")
    if not isinstance(crudo, list):
        raise InformeInvalidoError("falta 'archivos' o no es una lista")

    archivos: list[_Archivo] = []
    for posicion, entrada in enumerate(crudo):
        if not isinstance(entrada, Mapping):
            raise InformeInvalidoError(f"archivos[{posicion}] no es un objeto")
        ruta = _texto(entrada.get("ruta_de_salida"), f"archivos[{posicion}].ruta_de_salida")
        clave = ruta.casefold()
        if clave in vistas:
            raise InformeInvalidoError(f"archivos[{posicion}].ruta_de_salida = {ruta!r} está duplicada")
        vistas.add(clave)
        estado = _texto(entrada.get("estado"), f"archivos[{posicion}].estado")
        if estado not in ESTADOS_CONOCIDOS:
            raise InformeInvalidoError(
                f"archivos[{posicion}].estado = {estado!r} no está en {sorted(ESTADOS_CONOCIDOS)}"
            )
        efecto = _opcional(entrada.get("efecto"), f"archivos[{posicion}].efecto")
        if efecto is not None and efecto not in EFECTOS_CONOCIDOS:
            raise InformeInvalidoError(
                f"archivos[{posicion}].efecto = {efecto!r} no está en {sorted(EFECTOS_CONOCIDOS)}"
            )
        veredicto = _opcional(entrada.get("veredicto"), f"archivos[{posicion}].veredicto")
        if veredicto is not None and veredicto not in VEREDICTOS_CONOCIDOS:
            raise InformeInvalidoError(
                f"archivos[{posicion}].veredicto = {veredicto!r} no está en {sorted(VEREDICTOS_CONOCIDOS)}"
            )
        if veredicto == "AUTO_ACCEPT" and filtro != "ninguno":
            raise InformeInvalidoError(f"archivos[{posicion}] declara AUTO_ACCEPT para un filtro experimental")
        if veredicto == "AUTO_ACCEPT" and entrada.get("motivos") != []:
            raise InformeInvalidoError(f"archivos[{posicion}] declara AUTO_ACCEPT sin una lista vacía de motivos")
        _validar_amplitud(entrada.get("amplitud"), f"archivos[{posicion}].amplitud")
        # Se comprueba la identidad de la caché retenida por separado. No implica una exportación en esta corrida.
        _leer_salida_anterior(entrada, ruta, estado, efecto)
        archivos.append(
            _Archivo(
                ruta=ruta,
                estado=estado,
                efecto=efecto,
                veredicto=veredicto,
                sha256_salida=_huella_de_salida(entrada, efecto),
            )
        )
    return tuple(archivos)


def _leer_otras_rutas(informe: Mapping[str, object], vistas: set[str]) -> tuple[_OtraRuta, ...]:
    crudo = informe.get("otras_rutas")
    if not isinstance(crudo, list):
        raise InformeInvalidoError("'otras_rutas' debe ser una lista")
    otras: list[_OtraRuta] = []
    for posicion, entrada in enumerate(crudo):
        if not isinstance(entrada, Mapping):
            raise InformeInvalidoError(f"otras_rutas[{posicion}] no es un objeto")
        ruta = _texto(entrada.get("ruta"), f"otras_rutas[{posicion}].ruta")
        clave = ruta.casefold()
        if clave in vistas:
            raise InformeInvalidoError(f"otras_rutas[{posicion}].ruta = {ruta!r} colisiona con otra ruta del informe")
        vistas.add(clave)
        efecto = _texto(entrada.get("efecto"), f"otras_rutas[{posicion}].efecto")
        if efecto not in EFECTOS_CONOCIDOS or efecto in ("PUBLICADA", "REEMPLAZADA"):
            raise InformeInvalidoError(f"otras_rutas[{posicion}].efecto = {efecto!r} no es válido para una ruta previa")
        otras.append(_OtraRuta(ruta=ruta, efecto=efecto, sha256_salida=_huella_de_salida(entrada, efecto)))
    return tuple(otras)


def _leer_omitidas(informe: Mapping[str, object]) -> tuple[str, ...]:
    """Censo de lo que la enumeración dejó afuera. Obligatorio: sin él no se prueba que no se omitió nada."""

    crudo = informe.get("omitidas_al_enumerar")
    if not isinstance(crudo, list) or not all(isinstance(m, str) for m in crudo):
        raise InformeInvalidoError("falta 'omitidas_al_enumerar' o no es una lista de textos")
    return tuple(crudo)


def _leer_interrupcion(informe: Mapping[str, object]) -> str | None:
    """Por qué se cortó la escritura, o ``None``. Obligatorio como ``omitidas_al_enumerar``: sin la clave no se prueba que no hubo corte."""

    if "interrupcion" not in informe:
        raise InformeInvalidoError("falta 'interrupcion' (null si el lote llegó hasta el final)")
    return _opcional(informe.get("interrupcion"), "interrupcion")


def _leer_corrida(informe: Mapping[str, object]) -> CorridaDelInforme:
    """De qué corrida es el informe. Obligatorio como ``interrupcion``: sin la clave no se prueba que esa corrida haya terminado."""

    crudo = informe.get("corrida")
    if not isinstance(crudo, Mapping):
        raise InformeInvalidoError(
            "falta 'corrida' o no es un objeto: no se sabe si la corrida terminó. Si el informe es de una versión anterior del "
            "generador, volvé a correr el lote"
        )
    faltan = {"id", "estado", "inicio", "fin"} - set(crudo)
    if faltan:
        raise InformeInvalidoError(f"a 'corrida' le falta {sorted(faltan)}")
    estado = _texto(crudo["estado"], "corrida.estado")
    if estado not in ESTADOS_DE_CORRIDA_CONOCIDOS:
        raise InformeInvalidoError(f"corrida.estado = {estado!r} no está en {sorted(ESTADOS_DE_CORRIDA_CONOCIDOS)}")
    fin = _opcional(crudo["fin"], "corrida.fin")
    if (fin is None) is not (estado == "EN_CURSO"):
        raise InformeInvalidoError(f"corrida.estado = {estado!r} se contradice con corrida.fin = {fin!r}")
    return CorridaDelInforme(
        id=_texto(crudo["id"], "corrida.id"), inicio=_texto(crudo["inicio"], "corrida.inicio"), fin=fin
    )


def _leer_perfil(informe: Mapping[str, object]) -> tuple[str, ...] | None:
    """El tipo de cada aviso del perfil de MO2, o ``None`` si no se miró ninguno. Obligatorio como ``corrida``: ausente no es ``null``."""

    if "perfil" not in informe:
        raise InformeInvalidoError(
            "falta 'perfil' (null si no se miró ninguno): no se sabe si el juego va a usar la salida. Si el informe es de una versión "
            "anterior del generador, volvé a correr el lote"
        )
    crudo = informe["perfil"]
    if crudo is None:
        return None
    if not isinstance(crudo, Mapping):
        raise InformeInvalidoError("'perfil' debe ser un objeto o null")
    for campo in ("nombre", "mod"):
        _texto(crudo.get(campo), f"perfil.{campo}")
    avisos = crudo.get("avisos")
    if not isinstance(avisos, list):
        raise InformeInvalidoError("falta 'perfil.avisos' o no es una lista")
    tipos: list[str] = []
    for posicion, aviso in enumerate(avisos):
        if not isinstance(aviso, Mapping):
            raise InformeInvalidoError(f"perfil.avisos[{posicion}] no es un objeto")
        for campo in ("ruta", "detalle"):
            _texto(aviso.get(campo), f"perfil.avisos[{posicion}].{campo}")
        tipo = _texto(aviso.get("tipo"), f"perfil.avisos[{posicion}].tipo")
        if tipo not in AVISOS_DEL_PERFIL_CONOCIDOS:
            raise InformeInvalidoError(
                f"perfil.avisos[{posicion}].tipo = {tipo!r} no está en {sorted(AVISOS_DEL_PERFIL_CONOCIDOS)}"
            )
        tipos.append(tipo)
    return tuple(tipos)


def _leer_conteos(informe: Mapping[str, object]) -> Mapping[str, int]:
    crudo = informe.get("conteos")
    if not isinstance(crudo, Mapping):
        raise InformeInvalidoError("falta 'conteos' o no es un objeto")
    conteos: dict[str, int] = {}
    for clave, valor in crudo.items():
        if not isinstance(clave, str) or not isinstance(valor, int) or isinstance(valor, bool):
            raise InformeInvalidoError(f"conteos[{clave!r}] = {valor!r} no es un entero")
        conteos[clave] = valor
    return conteos


def _contar(archivos: Sequence[_Archivo]) -> dict[str, int]:
    """Recuenta desde ``archivos``. ``conteos`` del informe NUNCA se usa como fuente de verdad."""

    conteos = {estado: 0 for estado in sorted(ESTADOS_CONOCIDOS)}
    for archivo in archivos:
        conteos[archivo.estado] += 1
    return conteos


def _encoder_registrado(informe: Mapping[str, object]) -> bool:
    """Un artefacto sin registro de qué binario lo codificó no es auditable."""

    crudo = informe.get("encoder")
    if not isinstance(crudo, Mapping):
        return False
    version = crudo.get("texconv_version")
    huella = crudo.get("texconv_sha256")
    return (
        isinstance(version, str)
        and bool(version.strip())
        and isinstance(huella, str)
        and _PATRON_SHA256_HEX.fullmatch(huella) is not None
    )


def _agregar(motivos: list[MotivoDelLote], motivo: MotivoDelLote) -> None:
    if motivo not in motivos:
        motivos.append(motivo)


def _agregar_ruta(rutas: dict[str, None], ruta: str) -> None:
    rutas[ruta] = None


def _leer_version(informe: Mapping[str, object]) -> str:
    version = _texto(informe.get("version_del_lote"), "version_del_lote")
    if version not in VERSIONES_DEL_LOTE_CONOCIDAS:
        raise InformeInvalidoError(f"version_del_lote = {version!r} no está en {sorted(VERSIONES_DEL_LOTE_CONOCIDAS)}")
    return version


def dictar(informe: Mapping[str, object]) -> DecisionDelLote:
    """Decide si el lote sirve. Fail-closed: ante la duda, nunca ``PASS``."""

    try:
        if not isinstance(informe, Mapping):
            raise InformeInvalidoError("el informe debe ser un objeto")
        _leer_version(informe)
        vistas: set[str] = set()
        archivos = _leer_archivos(informe, vistas)
        otras_rutas = _leer_otras_rutas(informe, vistas)
        declarados = _leer_conteos(informe)
        omitidas = _leer_omitidas(informe)
        interrupcion = _leer_interrupcion(informe)
        corrida = _leer_corrida(informe)
        avisos_del_perfil = _leer_perfil(informe)
    except InformeInvalidoError as exc:
        return DecisionDelLote(
            veredicto=VeredictoDelLote.INCONSISTENTE,
            motivos=(MotivoDelLote.FORMA_INVALIDA,),
            rutas=(),
            conteos={},
            detalle=str(exc),
        )

    motivos: list[MotivoDelLote] = []
    rutas: dict[str, None] = {}
    conteos = _contar(archivos)
    detalle = ""

    if corrida.fin is None:
        # La marca del principio no trae texturas: agregar ``LOTE_VACIO`` mandaría al operador a revisar una entrada que está bien.
        _agregar(motivos, MotivoDelLote.CORRIDA_SIN_TERMINAR)
        detalle = (
            "la corrida no terminó: sigue en curso, o se cortó antes de escribir su informe final. "
            "Si no hay ninguna corriendo, volvé a correr el lote"
        )
    elif not archivos:
        _agregar(motivos, MotivoDelLote.LOTE_VACIO)
    if dict(declarados) != conteos:
        _agregar(motivos, MotivoDelLote.CONTEO_DIVERGENTE)

    hay_artefacto = any(a.efecto in EFECTOS_QUE_DEJAN_ARCHIVO for a in archivos) or any(
        o.efecto in EFECTOS_QUE_DEJAN_ARCHIVO for o in otras_rutas
    )
    if hay_artefacto and not _encoder_registrado(informe):
        _agregar(motivos, MotivoDelLote.ENCODER_NO_REGISTRADO)
    elif hay_artefacto:
        encoder = informe["encoder"]
        if (
            isinstance(encoder, Mapping)
            and (encoder.get("texconv_version"), encoder.get("texconv_sha256")) != _ENCODER_VERIFICADO
        ):
            _agregar(motivos, MotivoDelLote.ENCODER_NO_VERIFICADO)

    for archivo in archivos:
        if archivo.estado == "NO_PROCESADA":
            if archivo.efecto is not None:
                _agregar(motivos, MotivoDelLote.FORMA_INVALIDA)
            _agregar(motivos, MotivoDelLote.ARCHIVO_NO_PROCESADO)
            _agregar_ruta(rutas, archivo.ruta)
        elif archivo.estado == "NO_ESCRITA":
            if archivo.efecto in EFECTOS_QUE_DEJAN_ARCHIVO:
                _agregar(motivos, MotivoDelLote.FORMA_INVALIDA)
            _agregar(motivos, MotivoDelLote.ARCHIVO_NO_ESCRITO)
            _agregar_ruta(rutas, archivo.ruta)
        elif archivo.estado == "SIN_CONFIRMAR":
            if archivo.efecto is not None or interrupcion is None:
                # Sin confirmar no tiene efecto del escritor (no se sabe qué hizo) y solo existe dentro de una interrupción declarada.
                _agregar(motivos, MotivoDelLote.FORMA_INVALIDA)
            _agregar(motivos, MotivoDelLote.ARCHIVO_SIN_CONFIRMAR)
            _agregar_ruta(rutas, archivo.ruta)
        elif archivo.estado == "EN_REVISION":
            if archivo.efecto is not None:
                _agregar(motivos, MotivoDelLote.FORMA_INVALIDA)
            # No se escribió porque el gate la retuvo: es una decisión, pero no es éxito.
            _agregar(motivos, MotivoDelLote.ARCHIVO_EN_REVISION)
            _agregar_ruta(rutas, archivo.ruta)
            if archivo.veredicto != "REVIEW":
                # "En revisión" con veredicto AUTO_ACCEPT se contradice: o el gate lo retuvo, o pasó.
                _agregar(motivos, MotivoDelLote.VEREDICTO_INCOHERENTE)
        elif archivo.estado == "ESCRITA":
            if archivo.efecto not in EFECTOS_QUE_DEJAN_ARCHIVO:
                # Un estado de escritura con un efecto que no deja archivo es un informe que miente.
                _agregar(motivos, MotivoDelLote.FORMA_INVALIDA)
                _agregar_ruta(rutas, archivo.ruta)
                continue
            if archivo.sha256_salida is None:
                _agregar(motivos, MotivoDelLote.SALIDA_SIN_HUELLA)
                _agregar_ruta(rutas, archivo.ruta)
            if archivo.veredicto is None:
                _agregar(motivos, MotivoDelLote.ARCHIVO_SIN_VEREDICTO)
                _agregar_ruta(rutas, archivo.ruta)
            elif archivo.veredicto == "REVIEW":
                # EL CASO QUE EL CÓDIGO DE SALIDA DEL GENERADOR NO VE: escrito y en revisión.
                _agregar(motivos, MotivoDelLote.ARCHIVO_EN_REVISION)
                _agregar_ruta(rutas, archivo.ruta)

    if interrupcion is not None:
        _agregar(motivos, MotivoDelLote.LOTE_INTERRUMPIDO)

    if omitidas:
        _agregar(motivos, MotivoDelLote.RUTAS_OMITIDAS)

    if corrida.fin is not None:  # de una corrida sin terminar solo importa volver a correrla
        if avisos_del_perfil is None:
            _agregar(motivos, MotivoDelLote.PERFIL_SIN_MIRAR)
            detalle = "la corrida no miró ningún perfil de MO2: no se sabe si el juego va a usar la salida ni si tapa el parallax de otro mod"
        elif avisos_del_perfil:
            _agregar(motivos, MotivoDelLote.AVISOS_DEL_PERFIL)
            por_tipo = ", ".join(f"{n} {tipo}" for tipo, n in sorted(Counter(avisos_del_perfil).items()))
            detalle = f"avisos del perfil de MO2: {por_tipo} (uno por uno, en 'perfil' del informe)"

    for otra in otras_rutas:
        if otra.efecto in EFECTOS_QUE_DEJAN_ARCHIVO and otra.sha256_salida is None:
            _agregar(motivos, MotivoDelLote.SALIDA_SIN_HUELLA)
            _agregar_ruta(rutas, otra.ruta)
        if otra.efecto in EFECTOS_FALLIDOS:
            _agregar(motivos, MotivoDelLote.ARCHIVO_NO_ESCRITO)
            _agregar_ruta(rutas, otra.ruta)

    if any(m in MOTIVOS_DE_INCONSISTENCIA for m in motivos):
        veredicto = VeredictoDelLote.INCONSISTENTE
    elif any(m in MOTIVOS_DE_FALLA for m in motivos):
        veredicto = VeredictoDelLote.FAIL
    elif any(m in MOTIVOS_DE_REVISION for m in motivos):
        veredicto = VeredictoDelLote.REVIEW
    else:
        veredicto = VeredictoDelLote.PASS

    return DecisionDelLote(
        veredicto=veredicto,
        motivos=tuple(motivos),
        rutas=tuple(rutas),
        conteos=conteos,
        detalle=detalle,
        corrida=corrida,
    )


def codigo_de_salida(decision: DecisionDelLote) -> int:
    """Traduce el veredicto a un código de proceso. ``PASS`` es el único 0."""

    return CODIGOS_DE_SALIDA[decision.veredicto]
