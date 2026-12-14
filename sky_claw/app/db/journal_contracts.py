"""Contrato compartido del journal entre servicios (lectura ↔ escritura).

El guard Stage 5→8 de ``GrassCacheService`` decide si LOOT (Stage 5) terminó un
sort exitoso leyendo la metadata de la última operación journalizada de LOOT.
Ese acuerdo LOOT↔grass estaba codificado como strings sueltos en ambos lados
(el que escribe el ``FlightReport`` y el que lo lee), un contrato frágil: si un
lado renombra una clave, el otro rompe en silencio (análisis hostil §2.2).

Este módulo es la ÚNICA fuente de verdad de esas claves/valores. Tanto el lado
de escritura (``FlightReport`` en ``orchestrator/preview/manifest.py``,
persistido por ``LootSortingService``) como el de lectura (el guard) deben
referenciar estas constantes.
"""

from __future__ import annotations

import enum
import pathlib
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sky_claw.app.db.journal import OperationStatus, TransactionStatus

if TYPE_CHECKING:
    from sky_claw.app.db.journal import JournalEntry, OperationJournal

#: Discriminador del ``FlightReport`` dentro de ``metadata`` (lo distingue del
#: ActionManifest, que viaja como metadata de otra operación en la misma TX).
FLIGHT_REPORT_KIND = "flight_report"

#: Valor de ``metadata["transaction_status"]`` que prueba un sort commiteado.
#: Se toma del enum canónico del journal para no desincronizar el string.
TX_STATUS_COMMITTED = TransactionStatus.COMMITTED.value

#: Discriminador de la operación que registra un teardown incompleto (U-09).
#: El ritual de grass puede terminar con el PRODUCTO bien (el cache generado y
#: preservado en ``overwrite/Grass``) pero el CLEANUP a medias (el clon de perfil
#: o el mod de config sin borrar). Como ``transactions`` solo admite
#: ``pending``/``committed``/``rolled_back``, ese estado mixto se expresa con una
#: operación FALLIDA dentro de una TX COMMITEADA: marcar la TX entera como
#: revertida mentiría sobre un cache que sí existe.
TEARDOWN_INCOMPLETE_KIND = "teardown_incomplete"

#: Discriminador de la operación que registra el VEREDICTO del precache de grass (P1).
#: Una TX commiteada puede afirmar «el ritual produjo un caché» y a la vez «ese caché NO se pudo
#: certificar»; como ``transactions`` no tiene metadata, ese estado se expresa con una operación
#: dentro de la TX (mismo mecanismo que ``TEARDOWN_INCOMPLETE_KIND``). La metadata NO lleva
#: ``files_touched``: sembrar evidencia de artefactos falsa rompería el oráculo de recovery.
GRASS_VERDICT_KIND = "grass_cache_verdict"


def is_grass_verdict_unverified(metadata: Mapping[str, Any] | None) -> bool:
    """True si *metadata* es un veredicto de grass que NO certificó el caché.

    El veredicto viaja igual (para auditar), pero sólo este predicado distingue «TX commiteada con
    caché certificado» de «TX commiteada con caché presente y no certificado» sin abrir el resto de
    la metadata.
    """
    if not isinstance(metadata, Mapping):
        return False
    return metadata.get("kind") == GRASS_VERDICT_KIND and metadata.get("certificado") is False


def is_flight_report_committed(metadata: Mapping[str, Any] | None) -> bool:
    """True si *metadata* es la de un ``FlightReport`` de una TX commiteada.

    Es el marcador CONFIABLE de que LOOT completó un sort exitoso: el
    ``FlightReport`` solo se emite en el path de éxito y carga el estado real de
    la transacción. Una operación COMPLETED pelada NO alcanza — el
    ActionManifest pre-sort también queda COMPLETED aunque el sort falle.
    """
    if not isinstance(metadata, Mapping):
        return False
    return metadata.get("kind") == FLIGHT_REPORT_KIND and metadata.get("transaction_status") == TX_STATUS_COMMITTED


#: Toda la actividad LOOT que cuenta como «último ritual» bajo un perfil: un
#: manifiesto STARTED (sort en curso) o ROLLED_BACK también invalida evidencia
#: anterior. La comparten la supresión de informes tardíos y los guards 5→6/5→8.
ESTADOS_ACTIVIDAD_LOOT: tuple[OperationStatus, ...] = (
    OperationStatus.STARTED,
    OperationStatus.COMPLETED,
    OperationStatus.FAILED,
    OperationStatus.ROLLED_BACK,
)


class EvidenciaLoot(enum.Enum):
    """Veredicto sobre la evidencia de LOOT bajo un perfil (ver ``evaluar_evidencia_loot``)."""

    VIGENTE = "vigente"
    SIN_ACTIVIDAD = "sin_actividad"
    SIN_INFORME_COMMITEADO = "sin_informe_commiteado"
    INFORME_DE_OTRA_TRANSACCION = "informe_de_otra_transaccion"


def _ritual_id(metadata: Mapping[str, Any] | None) -> str | None:
    if not isinstance(metadata, Mapping):
        return None
    ritual = metadata.get("ritual_id")
    return ritual if isinstance(ritual, str) and ritual else None


async def ultimo_manifiesto_loot(
    journal: OperationJournal, *, agent_id: str, raiz: pathlib.Path
) -> JournalEntry | None:
    """Última operación LOOT bajo *raiz* que NO es un informe de vuelo.

    Es el manifiesto del ritual más nuevo que tocó la raíz, en cualquier estado
    de ``ESTADOS_ACTIVIDAD_LOOT``. Escritor (supresión de informes tardíos) y
    lectores (guards) eligen el «ritual vigente» con esta MISMA primitiva.
    """
    return await journal.get_last_operation(
        agent_id,
        statuses=list(ESTADOS_ACTIVIDAD_LOOT),
        bajo_raiz=raiz,
        excluir_kind=FLIGHT_REPORT_KIND,
    )


async def evaluar_evidencia_loot_con_informe(
    journal: OperationJournal, *, agent_id: str, raiz: pathlib.Path
) -> tuple[EvidenciaLoot, JournalEntry | None]:
    """ÚNICA fuente de la regla de misma TX (#1177); devuelve además el informe.

    La capa compartida de frescura (``stage_readiness.evaluar_guard_etapa5``)
    necesita la metadata del ``FlightReport`` vigente para leer su huella, pero
    NO puede consultar el journal por su cuenta: hacerlo reintroduciría la
    lectura «última op = informe» sin comparar la transacción. Por eso el
    veredicto y el informe salen juntos de esta primitiva.
    """
    ultima = await journal.get_last_operation(agent_id, statuses=list(ESTADOS_ACTIVIDAD_LOOT), bajo_raiz=raiz)
    if ultima is None:
        return EvidenciaLoot.SIN_ACTIVIDAD, None
    if not is_flight_report_committed(ultima.metadata):
        return EvidenciaLoot.SIN_INFORME_COMMITEADO, None
    manifiesto = await ultimo_manifiesto_loot(journal, agent_id=agent_id, raiz=raiz)
    ritual_informe = _ritual_id(ultima.metadata)
    if manifiesto is None or ritual_informe is None or _ritual_id(manifiesto.metadata) != ritual_informe:
        return EvidenciaLoot.INFORME_DE_OTRA_TRANSACCION, None
    return EvidenciaLoot.VIGENTE, ultima


async def evaluar_evidencia_loot(journal: OperationJournal, *, agent_id: str, raiz: pathlib.Path) -> EvidenciaLoot:
    """¿Prueba el journal que LOOT ordenó *raiz* y que nada lo está reordenando?

    Propiedad: *un FlightReport commiteado sólo libera la etapa si el último
    manifiesto LOOT bajo la raíz pertenece a la MISMA transacción que el informe*.

    El informe se persiste post-lock (Codex #249): entre la supresión de tardíos
    y ``persist_flight_report`` otro sort —la otra superficie, GUI vs agente LLM—
    puede journalizar su manifiesto STARTED, y el informe viejo queda con id
    MAYOR como «última op». Mirar sólo esa op liberaría la etapa con el sort
    nuevo corriendo. La identidad de la transacción es el ``ritual_id``
    (``loot-sort-<tx>``) que manifiesto e informe copian del mismo origen; un
    informe sin ``ritual_id`` o sin manifiesto bajo la raíz falla cerrado.
    """
    veredicto, _informe = await evaluar_evidencia_loot_con_informe(journal, agent_id=agent_id, raiz=raiz)
    return veredicto


def is_teardown_incomplete(metadata: Mapping[str, Any] | None) -> bool:
    """True si *metadata* marca un teardown que dejó residuos en disco (U-09).

    Identifica la operación que el ritual de grass registra cuando el cache se
    generó bien pero el clon/mod no se pudieron borrar. Leerlo permite distinguir
    "TX commiteada y FS limpio" de "TX commiteada con cleanup pendiente" sin
    inspeccionar los paths uno por uno.
    """
    if not isinstance(metadata, Mapping):
        return False
    return metadata.get("kind") == TEARDOWN_INCOMPLETE_KIND


__all__ = [
    "ESTADOS_ACTIVIDAD_LOOT",
    "FLIGHT_REPORT_KIND",
    "TEARDOWN_INCOMPLETE_KIND",
    "TX_STATUS_COMMITTED",
    "EvidenciaLoot",
    "evaluar_evidencia_loot",
    "evaluar_evidencia_loot_con_informe",
    "is_flight_report_committed",
    "is_teardown_incomplete",
    "ultimo_manifiesto_loot",
]
