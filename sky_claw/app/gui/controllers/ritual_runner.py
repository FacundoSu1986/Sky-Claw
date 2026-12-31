"""Fase 2 — wire the Panel's Rituales to the real destructive-tool dispatcher.

The Ritual cards (Ordenar Mods / Crear Parche / Optimizar Gráficos) dispatch the
matching tool through :meth:`SupervisorAgent.dispatch_tool`, reusing the existing
HITL gate, load-order locks and sandbox. Approval is routed to the GUI via
:func:`make_gui_hitl_notify`: a "Modo local" toggle auto-approves
``tool_execution`` requests when the operator is at the PC, otherwise the bridge
parks the request in the store so the page can show an Aprobar/Denegar modal.

This module deliberately imports no NiceGUI so the logic stays unit-testable; the
view/bootloader own the actual element wiring and the store keys.
"""

from __future__ import annotations

import contextvars
import logging
import os
import pathlib
import re
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from sky_claw.app.orchestrator.sync_engine import CambiosDeModsCerradosError, cambiar_y_releer_mods
from sky_claw.app.security.hitl import (
    CATEGORIA_DYNDOLOD_CONFIGURACION_LISTA,
    CATEGORIA_DYNDOLOD_ETAPAS_PREVIAS_ASISTIDO,
    CATEGORIA_GRASS_CACHE,
)
from sky_claw.app.security.modo_local_del_pedido import pedido_del_chat_gui
from sky_claw.config import GUI_MAX_PENDING_HITL
from sky_claw.local.discovery.registry import (
    build_ritual_install_env,
    build_ritual_installer_map,
    build_ritual_tool_map,
    get_tool_spec,
)
from sky_claw.local.mo2.candado_de_mods import CandadoDeModsError, candado_de_mods
from sky_claw.local.tools.dyndolod_uia_contrato import ModoDeInteraccion
from sky_claw.local.tools.tool_result import aviso_de_historial, es_etapa_pendiente, normalize_tool_result
from sky_claw.local.tools.wrye_bash_asistida import (
    BASHED_PATCH_NAME,
    FASE_VERIFICAR,
    parsear_testigo_de_payload,
)
from sky_claw.local.tools.xedit_bridge_catalogo import CATEGORIA_ESCRITURA_XEDIT
from sky_claw.local.tools_installer import InstallVerification

if TYPE_CHECKING:
    from sky_claw.app.agent.tools.grass_tools import GestorDeTrabajosDeGrass
    from sky_claw.app.gui.state.reactive_store import ReactiveStore

logger = logging.getLogger(__name__)

#: M-9: auto-approve armado SÓLO para el árbol de tasks del dispatch en curso.
#: Un ContextVar (no un flag global del store) garantiza que la aprobación
#: automática quede scoped a exactamente la task de ``run_ritual`` que lo armó:
#: ``HITLGuard.request_approval`` invoca ``notify_fn`` inline dentro de esa misma
#: task, mientras que un ``tool_execution`` concurrente de Telegram/LLM/API corre
#: en OTRA task cuya copia de contexto tiene el default ``False`` → nunca se
#: auto-aprueba. Antes esto era un bool global del store, armado por toda la
#: duración del dispatch del GUI, que auto-aprobaba cualquier tool_execution de
#: cualquier source concurrente (bypass del gate HITL).
_ritual_auto_approve: contextvars.ContextVar[bool] = contextvars.ContextVar("ritual_auto_approve", default=False)


#: Mismo mecanismo que ``_ritual_auto_approve``, para la categoría ``download``:
#: lo arma sólo ``run_ritual_install`` cuando el operador eligió en Ajustes no
#: confirmar las descargas que él inicia. Es un ContextVar APARTE a propósito —
#: «Modo local» no enciende el egress— y scoped a la task: una descarga pedida
#: por el agente LLM/Telegram corre en otra task (default ``False``) y sigue
#: parkeando su aprobación.
#:
#: Herencia: ``asyncio.create_task`` copia el contexto de quien lo crea, así que una
#: task hija creada DENTRO de ``ensure_*`` (el trabajo del propio instalador) hereda el
#: armado, y una creada fuera —el agente, Telegram, otro click— no lo ve. Eso es lo
#: pretendido: el permiso es del árbol de tasks de ESA instalación. Anclado por
#: ``test_las_tasks_hijas_del_instalador_heredan_el_armado_y_las_ajenas_no``.
_ritual_auto_approve_descargas: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "ritual_auto_approve_descargas", default=False
)


def ritual_auto_approve_descargas_armed() -> bool:
    """True si la task actual es un ``run_ritual_install`` con descargas auto-aprobadas."""
    return _ritual_auto_approve_descargas.get()


def ritual_auto_approve_armed() -> bool:
    """True si el dispatch de la task actual armó auto-approve (Modo local).

    Getter que el bootloader pasa a :func:`make_gui_hitl_notify`; lee el
    ContextVar scoped a la task, no un flag global.
    """
    return _ritual_auto_approve.get()


#: P1-7: identidad del cliente que lanzó el Ritual en curso. Mismo mecanismo y
#: mismo motivo que ``_ritual_auto_approve``: la aprobación de una operación
#: DESTRUCTIVA se parkeaba en una única clave del store, y ``get_store()`` es un
#: singleton de proceso — con dos pestañas (o un F5 sin cerrar la anterior) el
#: modal se renderizaba y era accionable en AMBAS, así que cualquier sesión podía
#: aprobar un Ritual que no inició. El ContextVar lleva el dueño hasta el bridge
#: HITL, que corre inline dentro de la misma task del dispatch.
_ritual_tab_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("ritual_tab_id", default=None)
# Identidad exacta de la última solicitud estacionada por el runner actual. Se
# usa solo para que su ``finally`` retire su propia entrada, nunca por posición.
_gui_pending_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "gui_pending_request_id", default=None
)


def ritual_tab_id() -> str | None:
    """Id del cliente que lanzó el dispatch de la task actual, o ``None``.

    ``None`` significa que la solicitud no vino de un Ritual del GUI (agente
    LLM, Telegram, backend): no tiene dueño al que scopearla.
    """
    return _ritual_tab_id.get()


# Store key the bridge parks a pending tool_execution approval under, and the key
# the run flow publishes its result feedback under (both consumed by refreshable
# panels in forge_dashboard so the chat input is never reset).
STORE_KEY_PENDING_HITL = "pending_hitl"
STORE_KEY_RITUAL_FEEDBACK = "ritual_feedback"
# F-001 (post-D2): el RESULTADO estructural del último dispatch de Ritual
# (dict crudo con ``needs_deployment``/``texgen_mod_path``) para que el panel
# ofrezca la acción de Resume sin parsear el texto del feedback. R-004/R-005:
# viaja en ENVELOPE — dueño (``owner_tab``) + ``tool_key`` real de la corrida +
# dict — para que una acción destructiva no migre entre pestañas ni se derive
# con un literal de tool desde la vista.
#
# PATCH 0010 (CROSS_TAB_RITUAL_RESULT_EVICTION): la clave sigue siendo UNA —
# los subscribers de ``ReactiveStore`` son estrictamente por clave y la página
# refresca el panel sobre cambios del valor — pero el valor ahora es un
# CONTENEDOR multi-owner: un envelope POR ``owner_tab``. Cada pestaña sustituye
# o limpia SÓLO su slot; dos pestañas pueden conservar resultados pendientes
# simultáneamente. El single-flight global (``STORE_KEY_RITUAL_IN_FLIGHT``)
# serializa la EJECUCIÓN y no se toca: el estado POST-run es el multi-owner.
STORE_KEY_RITUAL_LAST_RESULT = "ritual_last_result"

#: Claves del envelope publicado bajo ``STORE_KEY_RITUAL_LAST_RESULT``.
RITUAL_RESULT_OWNER_TAB = "owner_tab"
RITUAL_RESULT_TOOL_KEY = "tool_key"
RITUAL_RESULT_PAYLOAD_KEY = "result"
#: Clave INTERNA del contenedor multi-owner (PATCH 0010): mapea ``owner_tab``
#: (o ``None`` para el resultado sin dueño) → envelope. Nunca se manipula desde
#: la vista; todo read/write/delete pasa por los helpers de este módulo.
RITUAL_RESULTS_BY_OWNER = "results_by_owner"


#: Dueño de una aprobación pendiente: el ``tab_id`` de la pestaña que lanzó el
#: Ritual, o ``None`` si no la originó una pestaña (agente LLM, Telegram,
#: backend). Viaja DENTRO del payload y no como parte de la clave: los
#: subscribers de ``ReactiveStore`` son estrictamente por clave, así que una
#: clave derivada por pestaña no dispararía el refresh que la página registra
#: sobre ``STORE_KEY_PENDING_HITL`` — el modal no aparecería nunca.
HITL_OWNER_TAB = "owner_tab"

#: Shape interna del estado multi-pending. La root key observable no cambia.
PENDING_HITL_ENTRIES = "entries"
PENDING_HITL_ORDER = "order"
#: Límite centralizado en ``config.py``; llegar al límite falla cerrado sin
#: desalojar solicitudes activas.


class PendingHitlStateError(RuntimeError):
    """Estado HITL GUI inválido o una operación que no puede parkearse."""


class DuplicatePendingHitlError(PendingHitlStateError):
    """El ``request_id`` ya ocupa una entrada activa y no puede sobrescribirse."""


class PendingHitlCapacityError(PendingHitlStateError):
    """El contenedor está lleno y no puede desalojar una solicitud activa."""


class MalformedPendingHitlError(PendingHitlStateError):
    """La shape persistida no permite identificar solicitudes de forma segura."""


def stamp_hitl_owner(payload: dict[str, Any], tab_id: str | None) -> dict[str, Any]:
    """Marca la solicitud con la pestaña dueña, sin mutar el payload original."""
    return {**payload, HITL_OWNER_TAB: tab_id}


def _valid_pending_envelope(raw: Any, expected_request_id: str | None = None) -> dict[str, Any]:
    """Valida y copia una entrada sin reparar identidades malformadas."""
    if not isinstance(raw, dict):
        raise MalformedPendingHitlError("pending HITL envelope must be a dict")
    request_id = raw.get("request_id")
    if not isinstance(request_id, str) or not request_id:
        raise MalformedPendingHitlError("pending HITL request_id must be a non-empty string")
    if expected_request_id is not None and request_id != expected_request_id:
        raise MalformedPendingHitlError("pending HITL entry key does not match request_id")
    owner = raw.get(HITL_OWNER_TAB)
    if owner is not None and not isinstance(owner, str):
        raise MalformedPendingHitlError("pending HITL owner_tab must be a string or None")
    return dict(raw)


def _read_pending_hitl_state(store: ReactiveStore) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Lee la shape C3 o adopta una única entrada legacy sin escribirla."""
    raw = store.get(STORE_KEY_PENDING_HITL)
    if raw is None:
        return {}, []
    if not isinstance(raw, dict):
        raise MalformedPendingHitlError("pending HITL state must be a dict or None")

    # Hot reload transition: un dict simple pre-C3 sigue siendo una entrada.
    if PENDING_HITL_ENTRIES not in raw and PENDING_HITL_ORDER not in raw:
        entry = _valid_pending_envelope(raw)
        request_id = entry["request_id"]
        return {request_id: entry}, [request_id]

    entries = raw.get(PENDING_HITL_ENTRIES)
    order = raw.get(PENDING_HITL_ORDER)
    if not isinstance(entries, dict) or not isinstance(order, list):
        raise MalformedPendingHitlError("pending HITL entries/order have invalid types")
    if any(not isinstance(request_id, str) for request_id in order):
        raise MalformedPendingHitlError("pending HITL order has invalid IDs")
    if len(order) != len(set(order)):
        raise MalformedPendingHitlError("pending HITL order has duplicate IDs")
    if set(entries) != set(order):
        raise MalformedPendingHitlError("pending HITL order and entries disagree")
    if len(order) > GUI_MAX_PENDING_HITL:
        raise MalformedPendingHitlError("pending HITL state exceeds its capacity")

    copied: dict[str, dict[str, Any]] = {}
    for request_id in order:
        copied[request_id] = _valid_pending_envelope(entries[request_id], request_id)
    return copied, list(order)


def _write_pending_hitl_state(
    store: ReactiveStore,
    entries: dict[str, dict[str, Any]],
    order: list[str],
) -> None:
    """ÚNICO writer productivo del root key HITL; muta el contenedor una vez."""
    if not order:
        store.set(STORE_KEY_PENDING_HITL, None)
        return
    store.set(
        STORE_KEY_PENDING_HITL,
        {
            PENDING_HITL_ENTRIES: {request_id: dict(entries[request_id]) for request_id in order},
            PENDING_HITL_ORDER: list(order),
        },
    )


def enqueue_pending_hitl(store: ReactiveStore, payload: dict[str, Any]) -> None:
    """Añade una solicitud sin sobrescribir ni desalojar las ya pendientes."""
    entry = _valid_pending_envelope(payload)
    request_id = entry["request_id"]
    entries, order = _read_pending_hitl_state(store)
    if request_id in entries:
        raise DuplicatePendingHitlError(f"pending HITL request_id already active: {request_id}")
    if len(order) >= GUI_MAX_PENDING_HITL:
        raise PendingHitlCapacityError(f"pending HITL capacity reached: {GUI_MAX_PENDING_HITL}")
    entries[request_id] = entry
    order.append(request_id)
    _write_pending_hitl_state(store, entries, order)


def _remove_pending_hitl(store: ReactiveStore, request_id: str) -> None:
    """Elimina solo ``request_id`` y no hace nada ante un click stale."""
    if not isinstance(request_id, str) or not request_id:
        return
    try:
        entries, order = _read_pending_hitl_state(store)
    except MalformedPendingHitlError:
        return
    if request_id not in entries:
        return
    del entries[request_id]
    _write_pending_hitl_state(store, entries, [rid for rid in order if rid != request_id])


def clear_answered_hitl(store: ReactiveStore, request_id: str) -> None:
    """Limpia exactamente la solicitud que acaba de resolverse."""
    _remove_pending_hitl(store, request_id)


def clear_owned_hitl(
    store: ReactiveStore,
    tab_id: str | None,
    *,
    request_id: str | None = None,
) -> None:
    """Limpia una entrada propia por identidad exacta y nunca un owner completo.

    ``request_id`` es obligatorio para el wiring productivo. El fallback sin ID
    conserva compatibilidad con callers antiguos solo cuando hay una única
    entrada de ese dueño; si hay varias, no borra ninguna (fail-closed).
    """
    try:
        entries, order = _read_pending_hitl_state(store)
    except MalformedPendingHitlError:
        return
    if request_id is not None:
        candidate = entries.get(request_id)
        if candidate is None or candidate.get(HITL_OWNER_TAB) != tab_id:
            return
        _remove_pending_hitl(store, request_id)
        return
    owned = [rid for rid in order if entries[rid].get(HITL_OWNER_TAB) == tab_id]
    if len(owned) == 1:
        _remove_pending_hitl(store, owned[0])


def resolve_visible_pending_hitl(
    store: ReactiveStore,
    tab_id: str | None,
    *,
    category: str | None = None,
) -> dict[str, Any] | None:
    """Devuelve la primera entrada visible en FIFO, o ``None`` fail-closed."""
    try:
        entries, order = _read_pending_hitl_state(store)
    except MalformedPendingHitlError:
        return None
    for request_id in order:
        entry = entries[request_id]
        owner = entry.get(HITL_OWNER_TAB)
        if owner is not None and owner != tab_id:
            continue
        if (
            category is not None
            and entry.get("category") != category
            and not (category == "download" and "url" in entry)
        ):
            # Pre-C3 download envelopes no tenían ``category``; la URL es la
            # única señal legacy suficiente para no ocultar una solicitud válida.
            continue
        return dict(entry)
    return None


def resolve_pending_hitl(store: ReactiveStore, tab_id: str | None) -> dict[str, Any] | None:
    """Compatibilidad del selector histórico: primera entrada visible por FIFO."""
    return resolve_visible_pending_hitl(store, tab_id)


def resolve_pending_hitl_request(
    store: ReactiveStore,
    tab_id: str | None,
    request_id: str,
) -> dict[str, Any] | None:
    """Devuelve una entrada concreta solo si esta pestaña puede accionarla."""
    if not isinstance(request_id, str) or not request_id:
        return None
    try:
        entries, _order = _read_pending_hitl_state(store)
    except MalformedPendingHitlError:
        return None
    entry = entries.get(request_id)
    if entry is None:
        return None
    owner = entry.get(HITL_OWNER_TAB)
    if owner is not None and owner != tab_id:
        return None
    return dict(entry)


def compose_gui_hitl_lifecycle(guard: Any, store: ReactiveStore) -> None:
    """Compone cleanup GUI exacto sobre observers existentes de HITLGuard.

    El observer original (Telegram) siempre se conserva y se ejecuta después del
    cleanup local. La composición es idempotente para no apilar callbacks si el
    wiring se evalúa más de una vez durante un reload.
    """
    if getattr(guard, "_sky_claw_gui_hitl_lifecycle_composed", False):
        return
    original_terminal = getattr(guard, "_on_terminal", None)
    original_cancel = getattr(guard, "_on_cancel", None)

    async def _on_terminal(req: Any, decision: Any) -> None:
        request_id = getattr(req, "request_id", None)
        if isinstance(request_id, str):
            clear_answered_hitl(store, request_id)
        if original_terminal is not None:
            await original_terminal(req, decision)

    async def _on_cancel(req: Any) -> None:
        request_id = getattr(req, "request_id", None)
        if isinstance(request_id, str):
            clear_answered_hitl(store, request_id)
        if original_cancel is not None:
            await original_cancel(req)

    guard._on_terminal = _on_terminal
    guard._on_cancel = _on_cancel
    guard._sky_claw_gui_hitl_lifecycle_composed = True


def _es_envelope_legacy(raw: Any) -> bool:
    """True si ``raw`` es el envelope simple pre-multi-owner (PATCH 0010).

    El store es efímero en proceso, pero un hot reload o una corrida larga
    puede dejar publicado el shape anterior ``{owner_tab, tool_key, result}``.
    El reader lo adopta en transición en vez de descartar el resultado
    accionable que ya tenía un dueño legítimo.
    """
    return isinstance(raw, dict) and RITUAL_RESULT_TOOL_KEY in raw and RITUAL_RESULT_PAYLOAD_KEY in raw


def _resultados_por_owner(store: ReactiveStore) -> dict[str | None, dict[str, Any]]:
    """Resultados vigentes por ``owner_tab`` (``None`` = sin dueño).

    Normaliza el contenedor multi-owner y adopta el envelope legacy si aparece
    (transición sin migración durable). Devuelve el dict interno SÓLO para
    lectura: quien muta hace una copia antes (``dict(...)``) y escribe por
    :func:`_escribir_resultados_de_ritual`.
    """
    raw = store.get(STORE_KEY_RITUAL_LAST_RESULT)
    if _es_envelope_legacy(raw):
        owner = raw.get(RITUAL_RESULT_OWNER_TAB)
        if owner is not None and not isinstance(owner, str):
            # Review PR #501 (CR-2): un dueño malformado no puede usarse como
            # clave ({[]: raw} lanza TypeError unhashable ANTES de cualquier
            # chequeo del reader). Fail-closed sin excepción: ningún slot,
            # ninguna acción, nada mutado. Dueño válido: ``str`` o ``None``;
            # no se repara, ni se convierte, ni se descarta el resto del store.
            return {}
        return {owner: raw}
    if isinstance(raw, dict):
        resultados = raw.get(RITUAL_RESULTS_BY_OWNER)
        if isinstance(resultados, dict):
            return resultados
    return {}


def _escribir_resultados_de_ritual(
    store: ReactiveStore,
    resultados: dict[str | None, dict[str, Any]],
) -> None:
    """ÚNICO punto de producción que escribe ``STORE_KEY_RITUAL_LAST_RESULT``.

    Escribe el contenedor completo (o ``None`` si quedó vacío) como UNA
    mutación de la clave, para conservar el mecanismo de subscriptions del
    ``ReactiveStore``. Ancla por AST en ``test_ritual_result_cross_tab``: un
    ``store.set`` directo a esta clave fuera de acá es un clear/replace global
    accidental (el bug cross-tab) y rompe el test.
    """
    if resultados:
        store.set(STORE_KEY_RITUAL_LAST_RESULT, {RITUAL_RESULTS_BY_OWNER: dict(resultados)})
    else:
        store.set(STORE_KEY_RITUAL_LAST_RESULT, None)


def publicar_resultado_de_ritual(
    store: ReactiveStore,
    *,
    tool_key: str,
    resultado: dict[str, Any],
    tab_id: str | None,
) -> None:
    """Publica el resultado estructural en el slot del dueño (R-004/R-005).

    El envelope persiste juntos el ``owner_tab``, el ``tool_key`` REAL de la
    corrida y el dict estructurado — no sólo el result. Con eso, la acción de
    Resume sólo puede resolverse/consumirse desde la pestaña dueña, y la vista
    nunca hardcodea "dyndolod": el tool sale del dato, no de un literal.

    PATCH 0010: la publicación es PER-OWNER — cada pestaña sustituye SÓLO su
    resultado anterior. Un ritual de B ya no puede reemplazar el envelope
    accionable de A (CROSS_TAB_RITUAL_RESULT_EVICTION); dos pestañas pueden
    tener resultados pendientes simultáneamente. Un dispatch sin pestaña
    lanzadora (agente LLM, Telegram, backend) ocupa el slot sin dueño
    (``None``), visible para cualquiera como siempre.
    """
    resultados = dict(_resultados_por_owner(store))
    resultados[tab_id] = {
        RITUAL_RESULT_OWNER_TAB: tab_id,
        RITUAL_RESULT_TOOL_KEY: tool_key,
        RITUAL_RESULT_PAYLOAD_KEY: resultado,
    }
    _escribir_resultados_de_ritual(store, resultados)


def _seleccionar_resultado_owned(
    resultados: dict[str | None, dict[str, Any]],
    tab_id: str | None,
) -> tuple[str | None, dict[str, Any]] | None:
    """Selección ÚNICA de ownership para los DOS hermanos que consumen un
    resultado por dueño (:func:`resolve_ritual_resume_action` y
    :func:`clear_ritual_result_owned`).

    Devuelve ``(owner_del_slot, envelope)`` o ``None`` si nada es seleccionable:

    1. Pertenencia, no valor (review PR #501): si ``tab_id`` existe como clave
       se selecciona EXACTAMENTE ese slot — aunque su valor sea ``None`` o
       basura; un slot propio presente pero inválido NUNCA cae al ownerless
       (``dict.get`` confundía ausencia con valor ``None``);
    2. sólo si el slot propio NO existe se intenta el slot sin dueño;
    3. el valor debe ser un ``dict``;
    4. el ``owner_tab`` declarado debe coincidir EXACTAMENTE con el dueño del
       slot por el que fue seleccionado (ausente ≡ ``None``, la convención con
       la que :func:`_resultados_por_owner` re-indexa envelopes legacy);
    5. cualquier otra forma → ``None``.

    Puro: no muta, no repara, no borra, no convierte tipos. Centralizar acá la
    regla evita el defecto hermano clásico del repo (resolver y limpiar con
    semánticas distintas): un cambio de política de ownership toca UN punto y
    las dos superficies lo heredan. El ancla AST de callers en
    ``test_ritual_result_cross_tab`` congela quién participa.
    """
    owner_seleccionado: str | None = tab_id
    if tab_id in resultados:
        envelope = resultados[tab_id]
    else:
        owner_seleccionado = None
        envelope = resultados.get(None)
    if not isinstance(envelope, dict):
        return None
    if envelope.get(RITUAL_RESULT_OWNER_TAB) != owner_seleccionado:
        return None
    return owner_seleccionado, envelope


def resolve_ritual_resume_action(
    store: ReactiveStore, tab_id: str | None, *, exigir_propietario: bool = False
) -> dict[str, Any] | None:
    """La acción de Resume que ESTA pestaña puede resolver/consumir, o ``None``.

    R-004: espeja :func:`resolve_pending_hitl` — una acción DESTRUCTIVA no
    migra entre pestañas. Sólo el ``owner_tab`` del envelope la ve; un
    resultado sin dueño (agente/backend, o dispatch sin contexto de pestaña)
    lo ve cualquiera, con el mismo criterio del modal HITL.

    R-005: el ``tool_key`` sale del envelope publicado por la corrida — un
    resultado de otro ritual con ``needs_deployment`` de fixture NO produce una
    acción de DynDOLOD. Seam puro, testeable sin NiceGUI.

    PATCH 0010 (precedencia multi-owner): la pestaña ve SU último resultado; si
    no tiene ninguno propio, ve el resultado sin dueño (política vigente:
    ownerless es visible para cualquiera). Nunca el de OTRA pestaña — con dos
    resultados pendientes, cada tab resuelve exactamente el suyo.

    Follow-up de PR #493 (RITUAL_RESULT_OWNER_KEY_MISMATCH), fail-closed: el
    envelope seleccionado por un slot debe declarar como ``owner_tab`` al MISMO
    dueño del slot por el que fue seleccionado (``owner_tab`` ausente ≡
    ``None``, la misma convención con la que ``_resultados_por_owner``
    re-indexa envelopes legacy). Si no coincide, el estado es internamente
    inconsistente — ningún writer productivo lo produce hoy, y el reader no
    repara, ni reubica, ni limpia nada: devuelve ``None`` sin derivar la
    acción. «Slot ausente» y «slot presente con valor inválido» siguen siendo
    cosas distintas: sólo la AUSENCIA del slot propio habilita el fallback
    ownerless; un slot presente pero inválido —incluido el valor ``None``, que
    ``dict.get`` no distingue de la ausencia— se rechaza sin caer al resultado
    sin dueño. Por eso la selección es por PERTENENCIA (``tab_id in
    resultados``) y vive en :func:`_seleccionar_resultado_owned`, la MISMA
    política —y la MISMA función— que usa :func:`clear_ritual_result_owned`
    para decidir qué borrar.
    """
    seleccion = _seleccionar_resultado_owned(_resultados_por_owner(store), tab_id)
    if seleccion is None:
        return None
    _owner_seleccionado, envelope = seleccion
    if exigir_propietario and (not tab_id or _owner_seleccionado != tab_id):
        return None
    tool_key = envelope.get(RITUAL_RESULT_TOOL_KEY)
    resultado = envelope.get(RITUAL_RESULT_PAYLOAD_KEY)
    if not isinstance(tool_key, str) or not isinstance(resultado, dict):
        return None
    return resume_action_from_result(tool_key, resultado)


def clear_ritual_result_owned(store: ReactiveStore, tab_id: str | None) -> None:
    """Limpia el resultado accionable que ESTA pestaña puede desalojar (F-004).

    Tab B no puede CONSUMIR la acción de A, y tampoco borrarla con el ``×``:
    el clear/dismiss respeta el mismo ``owner_tab`` del envelope. Un resultado
    sin dueño conserva la política ya aceptada — lo limpia cualquiera. El
    ``tab_id=None`` (sin contexto de pestaña) sólo puede limpiar resultados sin
    dueño, igual que en :func:`resolve_pending_hitl`.

    PATCH 0010 (multi-owner): borra el slot PROPIO de ``tab_id``; si la pestaña
    no tiene slot propio, cae al slot sin dueño (política vigente). NUNCA borra
    el resultado de OTRA pestaña, ni siquiera un ``tab_id=None`` de contexto.

    Review PR #501 (hermano del resolver): usa la MISMA selección validada de
    :func:`_seleccionar_resultado_owned` — un slot presente pero inválido
    (``None``, basura, dueño declarado ajeno al slot, incluido el slot ``None``
    con un envelope de otra pestaña) NO se borra NI cae al ownerless. Y un
    rechazo NO reescribe el contenedor: acá no hay ``store.set``, así que el
    store queda byte-idéntico y sin notifications (el ``×`` del panel llama a
    esta función con o sin acción de Resume pendiente).
    """
    seleccion = _seleccionar_resultado_owned(_resultados_por_owner(store), tab_id)
    if seleccion is None:
        # Rechazo: ni borrado ni reescritura idéntica del contenedor — toda
        # escritura del resultado es una mutación observable del store.
        return
    owner_seleccionado, _envelope = seleccion
    resultados = dict(_resultados_por_owner(store))
    # La validación del selector garantiza slot == owner_tab == owner_seleccionado,
    # así que borrar por dueño seleccionado borra exactamente el slot elegido.
    del resultados[owner_seleccionado]
    _escribir_resultados_de_ritual(store, resultados)


#: Per-client "Modo local" toggle, stored in ``app.storage.client`` (server-side,
#: one entry per browser connection, auto-cleared on disconnect) — NOT the global
#: store. So one window's choice never enables auto-approval for another client
#: (Codex review on #211).
CLIENT_KEY_AUTO_APPROVE = "modo_local"
#: Modo de interacción de la etapa 9 que ESTE cliente eligió en la tarjeta de DynDOLOD (H-12). Misma razón que el Modo
#: local: es de la conexión, no del store global, y se lee en el click handler (el único punto con contexto de cliente).
CLIENT_KEY_MODO_DE_INTERACCION = "modo_de_interaccion"
#: Vocabulario CERRADO del selector: exactamente el del contrato (``ModoDeInteraccion``), nunca uno propio de la GUI.
MODOS_DE_INTERACCION: tuple[str, ...] = tuple(modo.value for modo in ModoDeInteraccion)
#: El modo histórico de la GUI (payload vacío ⇒ el servicio usaba ASISTIDO). Lo desconocido cae acá, nunca a otro.
MODO_DE_INTERACCION_POR_DEFECTO = ModoDeInteraccion.ASISTIDO.value
#: Rituales cuyo botón «Generar» acepta un modo: los que despachan una strategy con ``interaction_mode`` en sus claves
#: válidas (hoy solo ``generate_lods``). Un test enumera las strategies por AST y congela esta correspondencia.
RITUALES_CON_MODO_DE_INTERACCION: frozenset[str] = frozenset({"dyndolod"})
#: Single-flight guard: a ritual is dispatching or awaiting approval right now.
STORE_KEY_RITUAL_IN_FLIGHT = "ritual_in_flight"
#: Detalle de lo que el single-flight tiene tomado: ``{"tool_key", "fase"}`` o
#: ``None``. Lo consume la grilla de rituales para pintar «Ejecutando» /
#: «Instalando» en la tarjeta que corresponde y bloquear las demás.
STORE_KEY_RITUAL_EN_CURSO = "ritual_en_curso"
FASE_EJECUTANDO = "ejecutando"
FASE_INSTALANDO = "instalando"


def _marcar_en_curso(store: ReactiveStore, tool_key: str, fase: str) -> None:
    """Toma el single-flight y publica QUÉ corre. Único escritor, junto a :func:`_liberar_en_curso`.

    El detalle va primero: quien se entera por el booleano ya lo encuentra escrito.
    """
    store.set(STORE_KEY_RITUAL_EN_CURSO, {"tool_key": tool_key, "fase": fase})
    store.set(STORE_KEY_RITUAL_IN_FLIGHT, True)


def _liberar_en_curso(store: ReactiveStore) -> None:
    """Suelta el single-flight y su detalle (siempre los dos: ancla AST en test_ritual_en_curso.py)."""
    store.set(STORE_KEY_RITUAL_IN_FLIGHT, False)
    store.set(STORE_KEY_RITUAL_EN_CURSO, None)


def tomar_single_flight_de_rituales(store: ReactiveStore, tool_key: str) -> bool:
    """Toma el single-flight de los rituales para una operación que no es un ritual (p. ej. habilitar el cutover).

    Sin ``await`` entre la comprobación y la toma: en el único event loop de la GUI es atómico. Devuelve ``False`` si
    ya hay algo corriendo; quien lo tomó lo suelta con :func:`soltar_single_flight_de_rituales` en un ``finally``.
    """
    if store.get(STORE_KEY_RITUAL_IN_FLIGHT):
        return False
    _marcar_en_curso(store, tool_key, FASE_EJECUTANDO)
    return True


def soltar_single_flight_de_rituales(store: ReactiveStore) -> None:
    """Contraparte de :func:`tomar_single_flight_de_rituales`."""
    _liberar_en_curso(store)


def ritual_en_curso(store: ReactiveStore) -> dict[str, str] | None:
    """Qué tiene tomado el single-flight, o ``None`` si no hay nada corriendo.

    El booleano manda: sin él no hay nada «en curso» aunque quede un detalle
    huérfano; con él y sin detalle bien formado devuelve claves vacías, para que
    la vista bloquee sin atribuirle la corrida a ninguna tarjeta.
    """
    if not store.get(STORE_KEY_RITUAL_IN_FLIGHT):
        return None
    detalle = store.get(STORE_KEY_RITUAL_EN_CURSO)
    if isinstance(detalle, dict) and isinstance(detalle.get("tool_key"), str) and isinstance(detalle.get("fase"), str):
        return {"tool_key": detalle["tool_key"], "fase": detalle["fase"]}
    return {"tool_key": "", "fase": ""}


#: Último reporte de preflight (``PreflightReport.to_dict()``) que un dispatch
#: adjuntó — hoy solo el sort de LOOT lo produce. El panel refrescable
#: ``_ritual_preflight_panel`` lo renderiza con ``create_preflight_panel`` (T-16b).
STORE_KEY_RITUAL_PREFLIGHT = "ritual_preflight"

# Los 5 Rituales del Panel, derivados del registry canónico de herramientas externas.
RITUAL_TOOL_MAP: dict[str, str] = build_ritual_tool_map()


def ritual_tool_name(tool_key: str) -> str | None:
    """Map a Ritual's scanner tool key to its dispatcher tool name, or ``None``."""
    return RITUAL_TOOL_MAP.get(tool_key)


def modo_de_interaccion_o_defecto(valor: object) -> str:
    """El modo de interacción de ``valor`` si es EXACTAMENTE uno del contrato; si no, el histórico (asistido).

    Solo acepta el ``str`` exacto: un alias, otra capitalización, un bool o el propio enum NO se interpretan. Adivinar
    ``desatendido`` sería hacer que la GUI mute las ventanas de TexGen/DynDOLOD sin que nadie lo haya pedido.
    """
    if isinstance(valor, str) and valor in MODOS_DE_INTERACCION:
        return valor
    return MODO_DE_INTERACCION_POR_DEFECTO


def payload_de_generar(tool_key: str, modo: object, *, solo_masterlist_local: bool = False) -> dict[str, Any] | None:
    """Payload del botón «Generar» de ``tool_key``: lleva el modo elegido, EXPLÍCITO, si el ritual lo admite.

    En LOOT, la opción local viaja en el mismo pedido que se presenta para aprobación.
    ``None`` para los demás rituales conserva el contrato histórico (payload vacío, defaults del servicio). Para los que
    admiten modo, el asistido también viaja explícito: es lo que el servicio ya asumía por omisión, pero así el payload
    dice lo que el operador eligió y no lo que se infiere de una ausencia.
    """
    if tool_key == "loot" and solo_masterlist_local:
        return {"update_masterlist": False}
    if tool_key not in RITUALES_CON_MODO_DE_INTERACCION:
        return None
    return {"interaction_mode": modo_de_interaccion_o_defecto(modo)}


# Follow-up C: Ritual tool key → ``ToolsInstaller`` method for the "Instalar" button.
# Only the GitHub-release-backed tools have an auto-installer; Wrye Bash and DynDOLOD
# are not on GitHub releases, so they stay out of the map (the card keeps its interim
# "manual install" notice).
# SKSE vive acá y NO en la superficie del agente LLM (`setup_tools`): escribe
# ejecutables en el directorio del juego, así que la aprobación tiene que ser la
# del operador frente a la GUI.
# `test_skse_es_gui_only_y_no_lo_alcanza_el_agente_llm` (tests/test_ritual_install.py)
# congela el recorte por igualdad literal.
# Community Shaders vive en AMBAS superficies (agente LLM y GUI, clase NGIO):
# la aprobación de descarga corre por el mismo modal HITL category="download".
# `test_ritual_installer_map_congela_las_tools_autoinstalables` congela la
# presencia por igualdad literal.
RITUAL_INSTALLER_MAP: dict[str, str] = build_ritual_installer_map()

#: Ritual tool key → the resolver env var seeded with the freshly installed exe path,
#: so a just-installed tool can run without waiting for the next environment scan.
#: Mirrors the var names in :class:`PathResolutionService` / ``_SNAPSHOT_TOOL_ENV``.
#: ``skse`` está deliberadamente ausente y por eso este mapa tiene una clave menos que
#: ``RITUAL_INSTALLER_MAP``: SKSE no es una tool que Sky-Claw ejecute (es un runtime que
#: carga el juego), no hay exe que resolver ni var en ``_SNAPSHOT_TOOL_ENV``.
RITUAL_INSTALL_ENV: dict[str, str] = build_ritual_install_env()


def ritual_installer_name(tool_key: str) -> str | None:
    """Map a Ritual's scanner tool key to its ``ToolsInstaller`` method, or ``None``."""
    return RITUAL_INSTALLER_MAP.get(tool_key)


def summarize_ritual_result(tool_key: str, result: dict[str, Any], *, fase: object = None) -> tuple[str, str]:
    """Build a (message, kind) pair from a dispatcher result dict.

    ``kind`` is one of NiceGUI's notify types ("positive"/"negative"/"warning").
    Denied/timed-out HITL approvals get a friendly Spanish hint instead of the
    raw reason code.

    Contrato compartido (deuda #5 cerrada): los servicios emiten ``success`` +
    ``message``; :func:`normalize_tool_result` absorbe las shapes legacy
    (``logs``/``errors``/``error``/``stderr``/``details``), así que acá ya no se
    adivina inspeccionando claves.
    """
    normalized = normalize_tool_result(result)
    if normalized["success"]:
        # H-3: salió bien, pero el historial no lo registró. Es un éxito con aviso, no un cartel verde.
        aviso = aviso_de_historial(result)
        if aviso is not None:
            return (f"Ritual «{tool_key}» completado. {aviso}", "warning")
        return (f"Ritual «{tool_key}» completado.", "positive")

    if es_etapa_pendiente(result):
        # Ambas fases devuelven el mismo comprobante. Distinguir el segundo clic
        # en la presentación sin reinterpretar un resultado parcial como éxito.
        if tool_key == "wrye_bash" and fase == FASE_VERIFICAR and es_parche_privado_verificado(result):
            return (
                "Parche verificado e inactivo, sin volver a construirlo. La activación requiere otra aprobación.",
                "warning",
            )
        # ADR 0016: la etapa ASISTIDA no falló — está esperando que el operador haga su
        # parte fuera de Sky-Claw. Sin esta rama el toast decía, literalmente,
        # «El ritual «wrye_bash» falló: Etapa 6 (Bashed Patch) requiere tu
        # intervención…»: un mensaje que se contradice solo, en ROJO, y que le dice al
        # operador que algo se rompió cuando lo único que falta es que él construya el
        # parche. Es el mismo error de lectura que el estado ``FAILED`` del
        # ``ToolStateMachine``, pero en la superficie que el humano SÍ ve.
        return (
            normalized["message"] or "Etapa asistida preparada: falta tu intervención fuera de Sky-Claw.",
            "warning",
        )

    reason = str(result.get("reason", "") or "")
    if reason in {"HITLApprovalDenied", "HITLGateUnavailable"}:
        return (
            "Ejecución no aprobada. Activá «Modo local» o aprobá la acción para continuar.",
            "negative",
        )
    # #997: si el servicio explicó el fallo en criollo, el cartel muestra eso (qué pasó + qué hacer); el técnico
    # queda en el desplegable de la tarjeta. El texto lo arma este controlador, no la vista del toast (#996).
    explicada = result.get("guia")
    if isinstance(explicada, dict) and explicada.get("titulo"):
        return (f"{explicada['titulo']} {explicada.get('arreglo') or ''}".strip(), "negative")
    return (f"El ritual «{tool_key}» falló: {normalized['message']}", "negative")


def preflight_from_result(result: Any) -> dict[str, Any] | None:
    """Extrae el reporte de preflight de un result de dispatch, o ``None``.

    Hoy solo el sort de LOOT corre preflight y adjunta
    ``result["preflight"] = PreflightReport.to_dict()`` cuando el semáforo no está
    verde o bloquea la mutación (``loot_service``). Defensivo: solo devuelve un
    dict; cualquier otra shape (sin la clave, o un valor no-dict) → ``None``.
    """
    if isinstance(result, dict):
        preflight = result.get("preflight")
        if isinstance(preflight, dict):
            return preflight
    return None


def _host_para_log(url: str) -> str:
    """Host de ``url`` para un log, o ``"?"``: nunca userinfo, ruta ni query (pueden traer secretos)."""
    try:
        return urlsplit(url).hostname or "?"
    except ValueError:
        return "?"


def make_gui_hitl_notify(
    *,
    respond: Callable[[str, bool], Awaitable[None]],
    set_pending: Callable[[dict[str, Any]], None],
    auto_approve_getter: Callable[[], bool],
    tab_id_getter: Callable[[], str | None] = ritual_tab_id,
    auto_approve_downloads_getter: Callable[[], bool] = lambda: False,
    delegate: Callable[[Any], Awaitable[None]] | None,
) -> Callable[[Any], Awaitable[None]]:
    """Build the GUI's HITL ``notify_fn`` (composes over the original closure).

    For ``category == "tool_execution"`` the GUI owns the decision:
    auto-approve when the toggle is on, otherwise park the request via
    ``set_pending`` so the page renders an Aprobar/Denegar modal.

    For ``category == "download"`` (the "Instalar" button — Follow-up C) the GUI
    also parks an Aprobar/Denegar modal, and it is **never** auto-approved by
    "Modo local": a network download is egress. It is auto-approved only when
    ``auto_approve_downloads_getter`` says so — la preferencia APARTE de Ajustes,
    armada por ContextVar sólo en la task de :func:`run_ritual_install`. El
    default del getter es ``False``: quien no lo cablea sigue confirmando a mano.
    The parked entry carries the asset ``url`` so the modal can show its origin.

    For ``category == "sandbox_promotion"`` (T-27b·2, ADR 0005) the modal is
    also parked and **never** auto-approved: es la decisión post-run de
    promover el diff de un sandbox al perfil real — revisar ese diff es el
    propósito del sandbox, así que «Modo local» no la salta.

    For ``category == CATEGORIA_DYNDOLOD_CONFIGURACION_LISTA`` (T5-v2) the modal
    is parked and **never** auto-approved: es la confirmación MID-RUN de que el
    operador terminó de configurar la GUI de TexGen/DynDOLOD, y su respuesta
    habilita el gate final sobre esa misma instancia. Reutilizar
    ``tool_execution`` —que sí se auto-aprueba— la convertiría en un trámite
    vacío.

    For ``category == CATEGORIA_DYNDOLOD_ETAPAS_PREVIAS_ASISTIDO`` (D-3) the modal
    is parked and **never** auto-approved: es la confirmación del operador de la GUI
    para lanzar la etapa 9 en modo asistido SIN las etapas previas (SOP §5.2). Si
    cayera a ``delegate`` la pregunta se iría a Telegram, y si se auto-aprobara
    «Modo local» saltearía el guard por el operador.

    Las escrituras de xEdit se confirman a mano en el canal de origen.
    Los rituales traen la pestaña y los turnos del chat llevan una marca de
    la entrada de la GUI independiente del «Modo local». Telegram y la API
    conservan el canal del operador incluso cuando la ventana está abierta.

    Every other category falls through to ``delegate`` (the original Telegram
    closure), so scope approvals keep their existing behaviour.

    P1-7: las categorías que parkean modal se scopean al cliente que lanzó el
    Ritual (``tab_id_getter``). Sin él, la aprobación de una operación
    destructiva era accionable desde CUALQUIER sesión abierta. Una solicitud sin
    cliente lanzador (agente LLM, Telegram, backend) conserva la clave global:
    no tiene dueño al que scoparla, y descartarla la dejaría colgada hasta su
    timeout fail-closed.
    """

    async def _notify(req: Any) -> None:
        category = getattr(req, "category", "")
        tab_id = tab_id_getter()
        if category == "tool_execution":
            if auto_approve_getter():
                logger.info("HITL(GUI): auto-approving %s (Modo local ON)", req.request_id)
                await respond(req.request_id, True)
            else:
                set_pending(
                    stamp_hitl_owner(
                        {
                            "request_id": req.request_id,
                            "reason": getattr(req, "reason", ""),
                            "detail": getattr(req, "detail", ""),
                            "category": category,
                        },
                        tab_id,
                    )
                )
                _gui_pending_request_id.set(req.request_id)
            return
        if (
            category in (CATEGORIA_ESCRITURA_XEDIT, CATEGORIA_GRASS_CACHE)
            and tab_id is None
            and not pedido_del_chat_gui()
        ):
            if delegate is None:
                await respond(req.request_id, False)
            else:
                await delegate(req)
            return
        if category in ("sandbox_promotion", CATEGORIA_ESCRITURA_XEDIT, CATEGORIA_GRASS_CACHE):
            # Una escritura del bridge puede reemplazar un parche o retirar copias anteriores.
            # Promoción post-run del sandbox (T-27b·2): siempre modal, nunca
            # auto-aprobada — el operador decide sobre el diff real.
            set_pending(
                stamp_hitl_owner(
                    {
                        "request_id": req.request_id,
                        "reason": getattr(req, "reason", ""),
                        "detail": getattr(req, "detail", ""),
                        "category": category,
                    },
                    tab_id,
                )
            )
            _gui_pending_request_id.set(req.request_id)
            return
        if category in (CATEGORIA_DYNDOLOD_CONFIGURACION_LISTA, CATEGORIA_DYNDOLOD_ETAPAS_PREVIAS_ASISTIDO):
            # T5-v2: confirmación MID-RUN de la configuración de TexGen/DynDOLOD.
            # Siempre modal y **nunca** auto-aprobada por «Modo local»: lo que el
            # operador declara no es "permito ejecutar una tool" (eso ya lo hizo el
            # middleware, pre-run, con `tool_execution`) sino "terminé de
            # configurar la GUI y su Output está listo para el gate final". El
            # texto contractual que viaja en `reason` es lo que hace honesta esa
            # declaración; auto-aprobarla la vaciaría.
            # D-3: la confirmación de seguir en modo ASISTIDO sin las etapas previas
            # tiene el mismo trato y por el mismo motivo: es del operador, no de «Modo local».
            set_pending(
                stamp_hitl_owner(
                    {
                        "request_id": req.request_id,
                        "reason": getattr(req, "reason", ""),
                        "detail": getattr(req, "detail", ""),
                        "category": category,
                    },
                    tab_id,
                )
            )
            _gui_pending_request_id.set(req.request_id)
            return
        if category == "download":
            # Egress: «Modo local» nunca lo auto-aprueba. Sólo la preferencia propia
            # de descargas, armada para la task del instalador de la GUI.
            if auto_approve_downloads_getter():
                # Sólo el host: la URL completa puede traer credenciales o tokens en
                # el userinfo o el query.
                logger.info(
                    "HITL(GUI): auto-approving download %s (preferencia de Ajustes) host=%s",
                    req.request_id,
                    _host_para_log(getattr(req, "url", "") or ""),
                )
                await respond(req.request_id, True)
                return
            set_pending(
                stamp_hitl_owner(
                    {
                        "request_id": req.request_id,
                        "reason": getattr(req, "reason", ""),
                        "detail": getattr(req, "detail", ""),
                        "url": getattr(req, "url", "") or "",
                        "category": category,
                    },
                    tab_id,
                )
            )
            _gui_pending_request_id.set(req.request_id)
            return

        if delegate is not None:
            await delegate(req)

    return _notify


async def run_ritual(
    tool_key: str,
    *,
    supervisor: Any,
    store: ReactiveStore,
    auto_approve: bool = False,
    tab_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Dispatch a Ritual's tool and publish a feedback message to the store.

    Returns the dispatched tool's result, or ``None`` when nothing was dispatched or it raised.

    ``auto_approve`` is the launching client's "Modo local" preference, read in
    the click handler (the only place with client context). It is armed in a
    ContextVar for this single dispatch so the HITL bridge can auto-grant *this*
    request — and disarmed afterwards — instead of consulting a process-global
    flag that would also affect other clients/agent calls.

    ``tab_id`` viaja por el mismo camino y por el mismo motivo (P1-7): la
    aprobación de esta operación destructiva se parkea bajo ESE cliente, para
    que no sea accionable desde otra pestaña que no lanzó el Ritual.

    ``payload`` (F-001, post-D2): el dict que viaja al dispatcher. ``None``
    conserva el contrato histórico —payload vacío, defaults del service—, que
    es la intención "Generar/regenerar" (``run_texgen`` default ``True``). La
    intención "Continuar" pasa por :func:`run_ritual_resume` con el MISMO
    camino y un payload explícito ``{"run_texgen": False}``: nunca se
    re-significa el botón normal en auto-resume.

    Never raises: dispatch failures and a missing supervisor are converted into
    a ``ritual_feedback`` entry so the click handler (a fire-and-forget task)
    cannot crash the loop. The HITL gate inside ``dispatch_tool`` is what asks
    for approval — see :func:`make_gui_hitl_notify`.
    """
    # Limpiar el semáforo de preflight de cualquier run anterior: cada invocación
    # arranca sin panel stale (T-16b). Se re-puebla al final si el dispatch adjunta
    # un reporte (hoy solo el sort de LOOT lo hace).
    store.set(STORE_KEY_RITUAL_PREFLIGHT, None)
    tool_name = ritual_tool_name(tool_key)
    if tool_name is None:
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": f"El ritual «{tool_key}» aún no está cableado.", "type": "info"},
        )
        return None
    if supervisor is None:
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": "El daemon todavía no está listo. Probá de nuevo en un momento.", "type": "negative"},
        )
        return None
    # Single-flight: refuse a second launch while one is dispatching or awaiting
    # approval. Otherwise a second request would overwrite the single pending_hitl
    # entry and orphan the first prompt until its fail-closed timeout (Codex #211).
    if store.get(STORE_KEY_RITUAL_IN_FLIGHT):
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": "Ya hay un ritual en curso o esperando aprobación. Esperá a que termine.", "type": "warning"},
        )
        return None
    # F-001/PATCH 0010: una generación nueva sustituye el resultado accionable
    # ANTERIOR de la MISMA pestaña — y sólo el propio. El clear global que vivía
    # acá desalojaba la acción de Resume pendiente de OTRA pestaña al arrancar
    # este run (CROSS_TAB_RITUAL_RESULT_EVICTION). Va DESPUÉS de los guards: un
    # click rechazado (single-flight / sin supervisor / ritual no cableado) no
    # consume la acción propia, porque la corrida ni siquiera empieza.
    clear_ritual_result_owned(store, tab_id)
    _marcar_en_curso(store, tool_key, FASE_EJECUTANDO)
    # F1a: un click del operador ES intervención humana — rearmar el
    # cortacircuitos cognitivo del dispatcher antes de despachar, para que
    # repetir el mismo ritual a mano no se confunda con un bucle del agente
    # (contrato reset() del AgenticLoopGuardrail). Duck-typed: supervisores
    # fake sin el método simplemente no rearman.
    reset_guardrail = getattr(supervisor, "reset_loop_guardrail", None)
    if callable(reset_guardrail):
        reset_guardrail()
    # M-9: armar auto-approve SÓLO para el árbol de tasks de ESTE dispatch, vía
    # ContextVar. No es un flag global: un tool_execution concurrente (Telegram/
    # LLM/API) corre en otra task cuya copia de contexto tiene el default False,
    # así que NUNCA se auto-aprueba por el Modo local de este ritual.
    cv_token = _ritual_auto_approve.set(bool(auto_approve))
    # P1-7: mismo scoping por task para el dueño de la aprobación.
    cid_token = _ritual_tab_id.set(tab_id)
    pending_token = _gui_pending_request_id.set(None)
    fase_solicitada = payload.get("fase") if payload else None
    esperado = None
    try:
        argumentos = dict(payload) if payload else {}
        if tool_key == "wrye_bash" and fase_solicitada == FASE_VERIFICAR and "run_id_esperado" in argumentos:
            from sky_claw.local.mo2.wb315_calculo_lectura import verificacion_solicitada

            # El identificador proviene del resultado de esta pestaña. No ampliar
            # el contrato de parámetros de la herramienta compartida con el agente.
            esperado = argumentos.pop("run_id_esperado")
            if not isinstance(esperado, str) or not esperado.strip():
                raise ValueError("Identidad de cálculo ausente.")
            solicitud = verificacion_solicitada.set(esperado)
            try:
                result = await supervisor.dispatch_tool(tool_name, argumentos)
            finally:
                verificacion_solicitada.reset(solicitud)
        else:
            result = await supervisor.dispatch_tool(tool_name, argumentos)
    except Exception as exc:  # noqa: BLE001 — fire-and-forget task must not crash the loop
        logger.exception("Ritual %s (%s) dispatch failed", tool_key, tool_name)
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": f"El ritual «{tool_key}» falló: {type(exc).__name__}", "type": "negative"},
        )
        # PATCH 0010: el clear de arranque ya desalojó el resultado PROPIO antes
        # de despachar; el fallo de ESTE run sólo publica su feedback y NUNCA
        # limpia el resultado accionable de otra pestaña — el ``store.set(KEY,
        # None)`` global que vivía acá era la segunda pata del
        # CROSS_TAB_RITUAL_RESULT_EVICTION.
        return None
    finally:
        pending_request_id = _gui_pending_request_id.get()
        _gui_pending_request_id.reset(pending_token)
        _ritual_auto_approve.reset(cv_token)  # disarm (scoped a esta task)
        _ritual_tab_id.reset(cid_token)
        _liberar_en_curso(store)
        # Sin identidad exacta no hay cleanup: nunca inferir ownership por unicidad.
        if pending_request_id is not None:
            clear_owned_hitl(store, tab_id, request_id=pending_request_id)
    resultado = result if isinstance(result, dict) else {}
    if (
        esperado is not None
        and resultado.get("run_id") != esperado
        and any(resultado.get(k) for k in ("success", "build_success", "artifact_verified", "pendiente"))
    ):
        resultado = {
            "success": False,
            "reason": "Stage6VerificacionAjena",
            "message": "La respuesta corresponde a otro cálculo o no lo identifica. No se verificó el parche solicitado.",
        }
    # F-001: el panel consume el dict ESTRUCTURAL — needs_deployment + path —
    # para ofrecer la acción de Resume. R-004/R-005: se publica en ENVELOPE
    # (dueño + tool_key real + dict), ANTES del texto del toast.
    publicar_resultado_de_ritual(store, tool_key=tool_key, resultado=resultado, tab_id=tab_id)
    text, kind = summarize_ritual_result(tool_key, resultado, fase=fase_solicitada)
    store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": text, "type": kind})
    # Surface del reporte de preflight que el dispatch adjuntó (hoy solo LOOT): el
    # panel refrescable lo renderiza con create_preflight_panel (T-16b). Rojo = el
    # gate de loot_service ya frenó el sort; el panel lo hace visible al operador.
    store.set(STORE_KEY_RITUAL_PREFLIGHT, preflight_from_result(resultado))
    return resultado


def es_parche_privado_verificado(result: dict[str, Any]) -> bool:
    return (
        es_etapa_pendiente(result)
        and result.get("success") is False
        and result.get("reason") == "Stage6ActivacionPendiente"
        and result.get("stage6_mode") == "headless_experimental"
        and result.get("build_success") is True
        and result.get("artifact_verified") is True
        and result.get("patch_inactive") is True
        and result.get("terminal_state") == "confirmed"
        and result.get("confirmed_terminal") is True
        and result.get("terminality_unknown") is False
        and result.get("rollback_forbidden") is False
    )


async def run_ritual_resume(
    tool_key: str,
    *,
    payload: dict[str, Any],
    supervisor: Any,
    store: ReactiveStore,
    auto_approve: bool = False,
    tab_id: str | None = None,
) -> dict[str, Any] | None:
    """Intención EXPLÍCITA de continuación de un ritual (F-001, ADR 0016 §6).

    Es la MISMA implementación que :func:`run_ritual` —mismo single-flight,
    mismo HITL gate del dispatcher, mismo feedback— con el payload que la acción
    de resume derivó del resultado.

    **``payload`` es obligatorio y sin default a propósito.** Antes vivía acá
    hardcodeado ``{"run_texgen": False}``, y ese hardcode era la razón por la que
    sólo DynDOLOD podía reanudar: cualquier otra etapa que necesitara una
    continuación habría tenido que meter su intención en este mismo lugar, o
    —peor— heredar la de DynDOLOD en silencio. El significado de "continuar" lo
    deriva :func:`resume_action_from_result`, que es quien lee el resultado
    estructural; acá sólo se despacha.

    La validación durable del handoff sigue siendo propiedad exclusiva de cada
    servicio (``DynDOLODPipelineService.execute`` para DynDOLOD, la fase
    ``verificar`` de la etapa 6 asistida): esta función no consulta ni duplica
    estado.

    El botón normal "Generar" NO pasa por acá: conserva su payload vacío
    histórico (``run_texgen=True`` como vía de regeneración/supersede; fase
    ``preparar`` como vía de la etapa 6).
    """
    return await run_ritual(
        tool_key,
        supervisor=supervisor,
        store=store,
        auto_approve=auto_approve,
        tab_id=tab_id,
        payload=payload,
    )


def resume_action_from_result(tool_key: str, result: dict[str, Any]) -> dict[str, Any] | None:
    """Acción de Resume derivada ESTRUCTURALMENTE del resultado (F-001).

    Cada tool declara en :data:`_ACCIONES_DE_RESUME` **su** condición y **su**
    payload; cualquier otra devuelve ``None``. La tabla existe porque la versión
    anterior tenía la condición escrita a mano (``tool_key != "dyndolod"``) y el
    payload hardcodeado en :func:`run_ritual_resume`: agregar la etapa 6 asistida
    obligaba a editar los dos lugares, y olvidar uno producía un botón que
    despachaba la intención de OTRA tool. Con la tabla, una tool nueva sin entrada
    no ofrece nada —falla cerrado— en vez de heredar una acción ajena.

    El ``payload`` es lo único que :func:`run_ritual_resume` necesita despachar; el
    ``label``/``detail`` son sólo para renderizar el botón.
    """
    constructor = _ACCIONES_DE_RESUME.get(tool_key)
    if constructor is None:
        return None
    return constructor(result)


def _accion_dyndolod(result: dict[str, Any]) -> dict[str, Any] | None:
    """Handoff de la etapa 9: materializar el árbol de TexGen o habilitar el mod.

    ``needs_deployment`` (el flag, nunca el texto del ``message``) es la señal; la
    acción CONCRETA llega estructurada en ``handoff_action`` y se refleja en el
    detalle del CTA.
    """
    if result.get("needs_deployment") is not True:
        return None
    detail = result.get("texgen_mod_path")
    accion_pendiente = result.get("handoff_action")
    texto_accion = (
        {
            "physical_deployment": "Pendiente: materializar el árbol en el Data físico",
            "profile_enablement": "Pendiente: habilitar el mod en MO2 (perfil activo)",
        }.get(accion_pendiente)
        if isinstance(accion_pendiente, str)
        else None
    )
    texto = texto_accion or ""
    if detail:
        texto = f"{texto_accion} — {detail}" if texto_accion else str(detail)
    payload: dict[str, Any] = {"run_texgen": False}
    # «Continuar» es el hermano de «Generar»: también despacha ``generate_lods``. Hereda el modo de la corrida que
    # produjo el handoff (el servicio lo fija en TODOS sus resultados) para que una corrida desatendida no siga como
    # asistida. Solo un modo exacto del contrato: sin él se conserva el payload histórico, no se inventa uno.
    modo = result.get("interaction_mode")
    if isinstance(modo, str) and modo in MODOS_DE_INTERACCION:
        payload["interaction_mode"] = modo
    return {
        "tool_key": "dyndolod",
        "label": "Continuar DynDOLOD",
        "detail": texto,
        "payload": payload,
    }


def _accion_etapa6_asistida(result: dict[str, Any]) -> dict[str, Any] | None:
    """Fase 2 de la etapa 6 desde el panel: «ya construí el parche, verificá».

    Condición: la fase 1 **se completó** (``pendiente=True``), no que haya fallado.
    Ofrecer «ya lo construí» después de un ``PreflightBlocked`` o un
    ``SinRutasResolubles`` mandaría al operador a hacer un trabajo manual que el
    sistema acaba de declarar inviable, y después a un veredicto que sólo puede
    fallar.

    El ``testigo_previo`` de la fase 1 viaja en el payload cuando es bien formado:
    es la observación confirmada en pantalla para comparar en la fase 2. Si la GUI
    se cierra entre las dos fases, el almacén durable del servicio (PR D de ADR
    0016 §7) conserva el testigo anterior al build y lo devuelve en la preparación
    en frío (o lo aporta directo en ``verificar``); sólo cuando no hubo ninguna
    observación previa la fase 2 declara ``frescura_probada=False``.
    """
    if not es_etapa_pendiente(result):
        return None
    payload: dict[str, Any] = {"fase": FASE_VERIFICAR}
    if result.get("stage6_mode") == "headless_experimental" and result.get("build_success") is True:
        if "run_id" in result:
            ident = result["run_id"]
            if not isinstance(ident, str) or not ident.strip():
                return None
            payload["run_id_esperado"] = ident
        return {
            "tool_key": "wrye_bash",
            "label": "Verificar parche inactivo",
            "detail": f"Perfil {result.get('profile', '')}: activación independiente requerida",
            "payload": payload,
        }
    testigo = _testigo_utilizable(result.get("testigo_previo"))
    if testigo is not None:
        payload["testigo_previo"] = testigo
    artefacto = result.get("artefacto")
    return {
        "tool_key": "wrye_bash",
        "label": "Ya construí el parche — verificar",
        "detail": artefacto if isinstance(artefacto, str) and artefacto else f"Verificar {BASHED_PATCH_NAME}",
        "payload": payload,
    }


def _testigo_utilizable(testigo: Any) -> dict[str, object] | None:
    """Forma canónica ``{existia: bool, sha256: str | None[, generacion: str]}``, o ``None``.

    El contrato **no se re-implementa acá**: delega en
    :func:`~sky_claw.local.tools.wrye_bash_asistida.parsear_testigo_de_payload`, la misma
    definición exacta que consume ``wrye_bash_service._testigo_desde_resultado`` (S-10).
    Así la GUI y el servicio aceptan y rechazan exactamente el mismo conjunto de payloads,
    preservando ``generacion`` para el consumo condicional CAS de la fase 2.
    """
    parseado = parsear_testigo_de_payload(testigo)
    return None if parseado is None else parseado.como_dict()


#: Tabla ÚNICA de acciones de resume. Cerrarla por igualdad es el ancla: una tool
#: nueva con ``pendiente``/``needs_deployment`` y sin entrada no ofrece botón, y
#: agregar una entrada obliga a decidir su payload acá (no en el caller).
_ACCIONES_DE_RESUME: dict[str, Callable[[dict[str, Any]], dict[str, Any] | None]] = {
    "dyndolod": _accion_dyndolod,
    "wrye_bash": _accion_etapa6_asistida,
}


async def run_ritual_install(
    tool_key: str,
    *,
    app_context: Any,
    store: ReactiveStore,
    tab_id: str | None = None,
    auto_approve_downloads: bool = False,
) -> None:
    """Install a Ritual's tool via ``ToolsInstaller`` and publish feedback to the store.

    Wired to the "Instalar" button of a Ritual card in the ``missing`` state. Reuses
    the same single-flight guard as :func:`run_ritual` so an install and a run can
    never overlap (both serialize on ``STORE_KEY_RITUAL_IN_FLIGHT``). The download's
    HITL approval is requested by the installer with ``category="download"`` and
    routed to the GUI modal by :func:`make_gui_hitl_notify` — it is never
    auto-approved by "Modo local". ``auto_approve_downloads`` (la preferencia
    propia de Ajustes, default ``False``) la auto-aprueba sólo para ESTA task.

    P1-7: ``tab_id`` arma el mismo ContextVar que :func:`run_ritual`, así que la
    aprobación de descarga queda marcada con la pestaña que apretó "Instalar".
    Sin esto quedaba sin dueño y era accionable desde cualquier pestaña — y
    justamente es egress de red, de las aprobaciones más sensibles que hay.

    Never raises: a missing installer and any download/extraction failure are turned
    into a ``ritual_feedback`` entry so the click handler (a fire-and-forget task)
    cannot crash the loop.
    """
    # Espejo del clear de ``run_ritual``: el install NO produce reporte de
    # preflight (solo el sort de LOOT lo hace), así que un panel rojo remanente
    # de un ritual previo no puede quedar asociado a esta tarjeta de instalación
    # (defecto #1 del repo: dos superficies hermanas, un reset que solo hacía una).
    store.set(STORE_KEY_RITUAL_PREFLIGHT, None)
    method_name = ritual_installer_name(tool_key)
    if method_name is None:
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": f"«{tool_key}» no tiene instalación automática; instalalo manualmente.", "type": "info"},
        )
        return
    installer = getattr(app_context, "tools_installer", None) if app_context is not None else None
    if installer is None:
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": "El daemon todavía no está listo. Probá de nuevo en un momento.", "type": "negative"},
        )
        return
    # Single-flight: an install or a ritual run is already dispatching/awaiting approval.
    if store.get(STORE_KEY_RITUAL_IN_FLIGHT):
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": "Ya hay un ritual o instalación en curso. Esperá a que termine.", "type": "warning"},
        )
        return

    cs_kwargs: dict[str, object] | None = None
    if tool_key == "skse":
        # SKSE se instala DENTRO del directorio del juego, no en el directorio
        # genérico de tools (`app_context.install_dir`, donde van LOOT/xEdit/
        # Pandora — MO2 y los tools viven aparte de Skyrim). Se lee del último
        # snapshot del scanner: la misma fuente que decidió mostrar la tarjeta
        # de "SKSE faltante" en primer lugar.
        from sky_claw.app.gui.views.forge_dashboard import STORE_KEY_ENV

        snapshot = store.get(STORE_KEY_ENV)
        skyrim = getattr(snapshot, "skyrim", None)
        install_dir = getattr(skyrim, "path", None)
        if install_dir is None:
            store.set(
                STORE_KEY_RITUAL_FEEDBACK,
                {
                    "text": "No se detectó la carpeta de Skyrim: corré el escaneo de entorno primero.",
                    "type": "negative",
                },
            )
            return
    elif tool_key == "community_shaders":
        # Conservar el motor de esta sesión incluso si stop() limpia el contexto durante la descarga.
        motor_mods = getattr(app_context, "sync_engine", None)
        if getattr(motor_mods, "cambios_cerrados", False) is True:
            store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": "La sesión se está cerrando.", "type": "warning"})
            return
        # Community Shaders se instala como mods de MO2 (clase NGIO, no SKSE):
        # requiere mo2_root + ruta/edición/versión del juego del snapshot y el
        # NexusDownloader de app_context (Address Library y Engine Fixes viven
        # en Nexus). La firma no es ensure(install_dir, session): se despacha
        # con kwargs y se maneja list[ModInstallResult].
        from sky_claw.app.gui.views.forge_dashboard import STORE_KEY_ENV

        snapshot = store.get(STORE_KEY_ENV)
        mo2 = getattr(snapshot, "mo2", None)
        mo2_root = getattr(mo2, "path", None)
        mo2_mods = getattr(mo2, "mods_dir", None)
        skyrim = getattr(snapshot, "skyrim", None)
        game_dir = getattr(skyrim, "path", None)
        if mo2_root is None:
            store.set(
                STORE_KEY_RITUAL_FEEDBACK,
                {
                    "text": "No se detectó Mod Organizer 2: corré el escaneo de entorno primero.",
                    "type": "negative",
                },
            )
            return
        if game_dir is None:
            store.set(
                STORE_KEY_RITUAL_FEEDBACK,
                {
                    "text": "No se detectó la carpeta de Skyrim: corré el escaneo de entorno primero.",
                    "type": "negative",
                },
            )
            return
        network = getattr(app_context, "network", None)
        downloader = getattr(network, "downloader", None) if network is not None else None
        # El controlador que activa en modlist.txt (`app_context.mo2`) decide la
        # instancia: el snapshot del scanner puede estar viejo, y instalar en una
        # instancia distinta de la que se activa reportaría «instalado y activado»
        # sobre un perfil sin el payload (`add_mod_to_modlist` no verifica que el mod
        # exista en su mods_dir). El agente ya es coherente por construcción: instala
        # en `self._mo2.mods_dir` y activa con ese mismo `self._mo2`.
        ctl_mods = getattr(getattr(app_context, "mo2", None), "mods_dir", None)
        if ctl_mods is not None:
            install_dir = ctl_mods
        elif mo2_mods is not None:
            install_dir = pathlib.Path(mo2_mods)
        else:
            install_dir = pathlib.Path(mo2_root) / "mods"
        cs_kwargs = {
            "edition": getattr(skyrim, "edition", None),
            "game_version": getattr(skyrim, "version", "") or "",
            "game_dir": game_dir,
        }
    else:
        install_dir = getattr(app_context, "install_dir", None)
        cs_kwargs = None
    session = getattr(app_context, "session", None)
    ensure = getattr(installer, method_name)

    _marcar_en_curso(store, tool_key, FASE_INSTALANDO)
    # Single-flight tomado desde acá hasta el FINAL de la operación: incluye la
    # persistencia y la activación en modlist.txt de Community Shaders, que corren
    # DESPUÉS de ``ensure``. Liberarlo antes dejaba pasar a otro ritual o instalación
    # mientras ésta todavía escribía el perfil de MO2. El ``finally`` cubre éxito,
    # fallo y cancelación; el cleanup de la aprobación HITL queda en el interno,
    # que es donde termina el gate.
    try:
        # P1-7: mismo scoping por task que run_ritual. El gate HITL del installer
        # corre inline en esta misma task, así que ve el ContextVar y marca la
        # aprobación de descarga con la pestaña que apretó "Instalar".
        tab_token = _ritual_tab_id.set(tab_id)
        pending_token = _gui_pending_request_id.set(None)
        descargas_token = _ritual_auto_approve_descargas.set(auto_approve_downloads is True)
        try:
            if cs_kwargs is not None:
                result = await ensure(install_dir, session, downloader, **cs_kwargs)
            else:
                result = await ensure(install_dir, session)
        except Exception as exc:  # noqa: BLE001 — fire-and-forget task must not crash the loop
            logger.exception("Ritual install %s (%s) failed", tool_key, method_name)
            store.set(
                STORE_KEY_RITUAL_FEEDBACK,
                {"text": f"No se pudo instalar «{tool_key}»: {exc}", "type": "negative"},
            )
            return
        finally:
            pending_request_id = _gui_pending_request_id.get()
            _gui_pending_request_id.reset(pending_token)
            _ritual_auto_approve_descargas.reset(descargas_token)  # disarm (scoped a esta task)
            _ritual_tab_id.reset(tab_token)
            # Sin identidad exacta no hay cleanup: nunca inferir ownership por unicidad.
            if pending_request_id is not None:
                clear_owned_hitl(store, tab_id, request_id=pending_request_id)

        # Seed the resolver env var so the just-installed tool can run immediately,
        # without waiting for the next environment scan to refresh the snapshot.
        env_name = RITUAL_INSTALL_ENV.get(tool_key)
        exe_path = getattr(result, "exe_path", None)
        if env_name and exe_path:
            os.environ[env_name] = str(exe_path)

        # P10d (rig MVP del 2026-12-07): lo que instala la GUI queda registrado en la config, igual que en el agente
        # (`setup_tools` → `escribir_campo(local_cfg, <campo>, ...)`). Sembrar solo la variable de entorno duraba lo que
        # la sesión: al reiniciar, el arranque no encontraba la herramienta y la tarjeta volvía a ofrecer instalarla.
        spec = get_tool_spec(tool_key)
        campo = spec.config_field if spec is not None else None
        if campo and exe_path:
            config_path = getattr(app_context, "config_path", None)
            motivo_sin_registro = ""
            if config_path is None:
                motivo_sin_registro = "no hay archivo de configuración en esta sesión"
            else:
                try:
                    from sky_claw.local.local_config import persistir_campo_bloqueante

                    await persistir_campo_bloqueante(config_path, campo, str(exe_path))
                except Exception as exc:  # noqa: BLE001 — la instalación ya tuvo éxito; degradar el feedback
                    logger.exception("No se pudo registrar %s en %s", campo, config_path)
                    motivo_sin_registro = str(exc) or type(exc).__name__
            if motivo_sin_registro:
                store.set(
                    STORE_KEY_RITUAL_FEEDBACK,
                    {
                        "text": (
                            f"«{tool_key}» quedó instalado en {exe_path}, pero no se pudo registrar «{campo}» en la "
                            f"configuración ({motivo_sin_registro}). Funciona en esta sesión; para que el próximo "
                            f"arranque lo encuentre, cargá esa ruta en «{campo}» del config.toml."
                        ),
                        "type": "warning",
                    },
                )
                return

        if tool_key == "community_shaders":
            if getattr(motor_mods, "cambios_cerrados", False) is True:
                store.set(
                    STORE_KEY_RITUAL_FEEDBACK,
                    {"text": "La sesión se está cerrando. No se activó Community Shaders.", "type": "warning"},
                )
                return
            # Contrato NGIO: activar en modlist.txt del perfil de sesión y persistir
            # los nombres. Sin `+Nombre` USVFS no monta los mods.
            mods = list(result) if result is not None else []
            nombres = [m.mod_name for m in mods]
            config_path = getattr(app_context, "config_path", None)
            mo2 = getattr(app_context, "mo2", None)
            profile = getattr(app_context, "mo2_profile", None)
            # Sin config_path (boot incompleto) la persistencia NO corre: la
            # operación también es parcial y se degrada igual que en el camino que
            # lanza — cubrir solo la excepción dejaba vivo el éxito visual que este
            # bloque vino a cerrar (review adversarial del PR #445).
            persistencia_ok = config_path is not None
            if config_path is not None:
                try:
                    from sky_claw.local.local_config import persistir_campo_bloqueante

                    await persistir_campo_bloqueante(config_path, "community_shaders_mods", nombres)
                except Exception:  # noqa: BLE001 — la instalación ya tuvo éxito; no romper el feedback
                    logger.exception("No se pudo persistir community_shaders_mods en %s", config_path)
                    persistencia_ok = False

            activados: list[str] = []
            activacion_ok = False
            motivo_activacion = ""
            que_hacer = "Reintentá o activá los mods a mano en MO2."

            async def _activar() -> None:
                nonlocal activacion_ok, motivo_activacion, que_hacer
                if not mods:
                    motivo_activacion = "el instalador no devolvió componentes"
                elif mo2 is not None and profile:
                    try:
                        # El mismo candado que toma el agente: mientras LOOT ordena no se activa nada.
                        # En esta rama ``install_dir`` es ``mods/``: la carpeta donde se acaba de instalar.
                        async with candado_de_mods(getattr(app_context, "lock_manager", None), install_dir):
                            for m in mods:
                                await mo2.add_mod_to_modlist(m.mod_name, profile=profile)
                                activados.append(m.mod_name)
                        activacion_ok = len(activados) == len(mods)
                        if not activacion_ok:
                            motivo_activacion = "la activación quedó parcial"
                    except CandadoDeModsError as exc:
                        # Acá NO se sugiere activarlos a mano: es lo que arruina el orden que LOOT está armando.
                        logger.warning("Community Shaders quedó sin activar: %s", exc)
                        motivo_activacion = "no se activó en el perfil"
                        que_hacer = str(exc)
                    except Exception:  # noqa: BLE001 — degradar feedback, no perder el resultado en disco
                        logger.exception("Activación en modlist falló para Community Shaders (ritual)")
                        motivo_activacion = "falló la escritura en modlist.txt"
                else:
                    motivo_activacion = "no hay MO2 o perfil en el contexto de esta sesión"

            try:
                await cambiar_y_releer_mods(_activar, motor_mods, profile)
            except CambiosDeModsCerradosError as exc:
                motivo_activacion = str(exc)

            if persistencia_ok and activacion_ok:
                store.set(
                    STORE_KEY_RITUAL_FEEDBACK,
                    {
                        "text": (f"«{tool_key}» instalado y activado en el perfil «{profile}»: {', '.join(nombres)}."),
                        "type": "positive",
                    },
                )
            else:
                partes = []
                if not persistencia_ok:
                    partes.append("no se pudo persistir la configuración")
                if not activacion_ok:
                    partes.append(motivo_activacion or "no se pudo activar en modlist.txt")
                store.set(
                    STORE_KEY_RITUAL_FEEDBACK,
                    {
                        "text": (
                            f"«{tool_key}» instalado en disco ({', '.join(nombres) or 'sin componentes'}), "
                            f"pero {'; '.join(partes)}. {que_hacer}"
                        ),
                        "type": "warning",
                    },
                )
            return

        # Presencia != compatibilidad probada. `ensure_skse` puede devolver una
        # instalación que EXISTE en disco pero cuya compatibilidad no se pudo verificar
        # porque el ejecutable de Skyrim no expone su versión exacta. Colapsar ese estado
        # en el cartel verde le afirma al operador algo que nadie probó — el mismo falso
        # positivo que el installer rechazó, una capa más arriba. Se reporta con el
        # `warning` que la rama de Community Shaders ya usa para una operación que ocurrió
        # pero no quedó garantizada. `getattr` porque el campo es opcional en
        # `InstallResult` y los demás `ensure_*` no lo llenan.
        if getattr(result, "verification", None) is InstallVerification.PRESENT_BUT_UNVERIFIED:
            # Dos situaciones distintas comparten el estado, y el cartel tiene que
            # distinguirlas: "no pude probar nada" NO implica "no toqué nada". La
            # idempotente encontró algo y no escribió; la fresca sin ejecutable descargó y
            # copió, pero no había runtime contra el cual probar el build. Un texto único
            # que afirme "no se modificó nada" le miente al operador en la segunda, y esa
            # mentira lo empuja a reintentar una instalación que ya ocurrió.
            # `already_existed` es exactamente la dimensión que las separa — por eso vive
            # aparte de `verification` y acá se leen las dos.
            if getattr(result, "already_existed", False):
                aviso = (
                    f"«{tool_key}» detectado en el directorio del juego, pero no se pudo "
                    "verificar su compatibilidad: no se pudo leer la versión exacta de "
                    "Skyrim. No se descargó ni se modificó nada. Comprobá a mano que el "
                    "build corresponda (https://skse.silverlock.org/)."
                )
            else:
                aviso = (
                    f"«{tool_key}» quedó instalado, pero su compatibilidad no se pudo "
                    "verificar: no hay un ejecutable de Skyrim en esa carpeta contra el "
                    "cual comprobar el build. Verificá a mano que corresponda "
                    "(https://skse.silverlock.org/)."
                )
            store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": aviso, "type": "warning"})
            return

        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": f"«{tool_key}» instalado correctamente.", "type": "positive"},
        )
    finally:
        _liberar_en_curso(store)


# ── Diagnóstico del perfil de MO2 para el generador nativo de parallax (NP-A0i, #817) ──
#
# Es el botón de la lista de mods que cierra el hueco de #815: la tool ya estaba registrada en el dispatcher y en el registro del agente
# LLM, pero ningún control la llamaba. SOLO LECTURA: no pide aprobación HITL ni usa el single-flight de los rituales (que serializa
# operaciones destructivas). Llega al dispatcher por el MISMO camino que los rituales —este módulo es el único llamador de
# ``dispatch_tool`` de la GUI— y no abre otro.
#
# El resultado se publica por PESTAÑA, igual que el de los rituales (PATCH 0010): la clave es UNA —los subscribers de ``ReactiveStore``
# son por clave— y el valor es un contenedor con un slot por ``tab_id``, así que lo que pide una pestaña no pisa ni limpia lo de otra.
STORE_KEY_DIAGNOSTICO_PARALLAX = "parallax_diagnostico"

#: Nombre de la tool en el dispatcher. Se congela contra la estrategia y el registro del agente en
#: ``tests/test_parallax_diagnostico_gui.py``: las tres superficies tienen que llamarla igual.
NOMBRE_TOOL_DIAGNOSTICO_PARALLAX = "diagnosticar_parallax_perfil"
NOMBRE_TOOL_ELEGIBILIDAD_PARALLAX = "evaluar_parallax_elegibilidad"

#: Clave INTERNA del contenedor por pestaña. Nunca se toca desde la vista: todo read/write/delete pasa por los helpers de abajo.
_DIAGNOSTICO_POR_PESTANA = "por_pestana"


def _diagnosticos_por_pestana(store: ReactiveStore) -> dict[str, dict[str, Any]]:
    raw = store.get(STORE_KEY_DIAGNOSTICO_PARALLAX)
    if isinstance(raw, dict):
        por_pestana = raw.get(_DIAGNOSTICO_POR_PESTANA)
        if isinstance(por_pestana, dict):
            return por_pestana
    return {}


def _escribir_diagnosticos(store: ReactiveStore, por_pestana: dict[str, dict[str, Any]]) -> None:
    """ÚNICO punto de producción que escribe ``STORE_KEY_DIAGNOSTICO_PARALLAX`` (anclado por AST)."""
    store.set(STORE_KEY_DIAGNOSTICO_PARALLAX, {_DIAGNOSTICO_POR_PESTANA: dict(por_pestana)} if por_pestana else None)


def diagnostico_parallax_de(store: ReactiveStore, tab_id: str | None) -> dict[str, Any] | None:
    """El diagnóstico vigente de ESTA pestaña (``{"mod", "resultado"}``), o ``None``.

    Una pestaña sin identidad (``tab_id`` ``None``, p. ej. antes del handshake) no ve nada: nunca se le muestra lo de otra.
    """
    if tab_id is None:
        return None
    return _diagnosticos_por_pestana(store).get(tab_id)


def limpiar_diagnostico_parallax(store: ReactiveStore, tab_id: str | None) -> None:
    """Quita el diagnóstico de ESTA pestaña sin tocar el de las demás."""
    if tab_id is None:
        return
    por_pestana = dict(_diagnosticos_por_pestana(store))
    if por_pestana.pop(tab_id, None) is not None:
        _escribir_diagnosticos(store, por_pestana)


async def run_diagnostico_parallax(
    mod_name: Any,
    *,
    supervisor: Any,
    store: ReactiveStore,
    tab_id: str | None = None,
    elegibilidad: bool = False,
) -> None:
    """Pide el diagnóstico o la elegibilidad de ``mod_name`` por el dispatcher de la GUI.

    Nunca levanta: un click es una task fire-and-forget y no puede tumbar el loop. Los fallos (sin supervisor, nombre inválido, excepción
    del dispatcher, resultado que no es un dict) salen como ``ritual_feedback``, el mismo canal de avisos de los rituales. Un
    Un resultado estructurado con ``success: false`` (p. ej. plazo agotado) se publica con su motivo en el panel.
    """
    if not isinstance(mod_name, str) or not mod_name.strip():
        store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": "Elegí un mod para diagnosticar.", "type": "warning"})
        return
    if supervisor is None:
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": "El daemon todavía no está listo. Probá de nuevo en un momento.", "type": "negative"},
        )
        return
    pendiente = None
    entrada_anterior = diagnostico_parallax_de(store, tab_id)
    if not elegibilidad and entrada_anterior and entrada_anterior.get("evaluando"):
        return  # Hay una elegibilidad en curso en esta pestaña: no competir con ella.
    if elegibilidad:
        if tab_id is None:
            store.set(
                STORE_KEY_RITUAL_FEEDBACK,
                {"text": "No pude identificar esta ventana: recargala con F5 y probá de nuevo.", "type": "warning"},
            )
            return
        if entrada_anterior and entrada_anterior.get("evaluando"):
            return
        pendiente = {"mod": mod_name, "elegibilidad": True, "evaluando": True}
        por_pestana = dict(_diagnosticos_por_pestana(store))
        por_pestana[tab_id] = pendiente
        _escribir_diagnosticos(store, por_pestana)
    nombre_tool = NOMBRE_TOOL_ELEGIBILIDAD_PARALLAX if elegibilidad else NOMBRE_TOOL_DIAGNOSTICO_PARALLAX
    resultado = None
    # Un click del operador ES intervención humana: rearmar el cortacircuitos cognitivo, para que repetir el mismo diagnóstico a mano
    # no se confunda con un bucle del agente (mismo contrato que ``run_ritual``).
    # Hoy esta tool no pide aprobación (el dispatcher la registra SIN gate HITL), pero este módulo trata a todo lanzador igual: la identidad
    # de pestaña y el seguimiento de la aprobación pendiente se arman por task, así que si algún día se la gateara, la aprobación quedaría
    # scoped a ESTA pestaña y su ``finally`` solo limpiaría la propia (P1-7; ancla en ``tests/test_hitl_client_scoping.py``).
    cid_token = _ritual_tab_id.set(tab_id)
    pending_token = _gui_pending_request_id.set(None)
    try:
        reset_guardrail = getattr(supervisor, "reset_loop_guardrail", None)
        if callable(reset_guardrail):
            reset_guardrail()
        resultado = await supervisor.dispatch_tool(nombre_tool, {"mod": mod_name})
    except Exception as exc:  # noqa: BLE001 — task fire-and-forget: no puede tumbar el loop
        logger.exception("Diagnóstico de parallax (%s) falló", mod_name)
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": f"El diagnóstico de «{mod_name}» falló: {type(exc).__name__}", "type": "negative"},
        )
        return
    finally:
        pending_request_id = _gui_pending_request_id.get()
        _gui_pending_request_id.reset(pending_token)
        _ritual_tab_id.reset(cid_token)
        # Sin identidad exacta no hay cleanup: nunca inferir ownership por unicidad.
        if pending_request_id is not None:
            clear_owned_hitl(store, tab_id, request_id=pending_request_id)
        if (
            pendiente is not None
            and not isinstance(resultado, dict)
            and diagnostico_parallax_de(store, tab_id) is pendiente
        ):
            limpiar_diagnostico_parallax(store, tab_id)
    if not isinstance(resultado, dict):
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": f"El diagnóstico de «{mod_name}» devolvió una respuesta inválida.", "type": "negative"},
        )
        return
    if tab_id is None:
        # Sin identidad de pestaña no hay slot al que publicar: se avisa en vez de dejar el resultado huérfano.
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": "No pude identificar esta ventana: recargala con F5 y probá de nuevo.", "type": "warning"},
        )
        return
    actual = diagnostico_parallax_de(store, tab_id)
    if pendiente is not None and actual is not pendiente:
        return  # Se cerró el panel o se lo reemplazó durante la evaluación.
    if not elegibilidad and actual is not entrada_anterior and actual and actual.get("elegibilidad"):
        return  # Un diagnóstico anterior no pisa una evaluación más reciente.
    if elegibilidad:
        normalizado = normalize_tool_result(resultado)
        resultado = {**resultado, "success": normalizado["success"], "message": normalizado["message"]}
    entrada = {"mod": mod_name, "resultado": resultado}
    if elegibilidad:
        entrada["elegibilidad"] = True
    por_pestana = dict(_diagnosticos_por_pestana(store))
    por_pestana[tab_id] = entrada
    _escribir_diagnosticos(store, por_pestana)


def lineas_del_diagnostico_parallax(resultado: Any) -> list[str]:
    """Las líneas de texto que muestra el panel para un resultado del diagnóstico. Puro y tolerante a formas inesperadas.

    El texto de los mods y rutas sale del disco y lo eligió un tercero: la vista lo dibuja como TEXTO (``ui.label`` escapa), nunca como
    HTML. Acá no se sanea para prompts (eso es del agente): se devuelve tal cual.
    """
    if not isinstance(resultado, dict) or not resultado:
        return ["No pude leer el resultado del diagnóstico."]
    lineas: list[str] = []
    alcance = str(resultado.get("alcance") or "")
    # ``normalize_tool_result`` es la única pieza que conoce las shapes legacy (invariante de ``gui/AGENTS.md``): el dispatcher envuelve
    # una excepción inesperada en ``{"status": "error", "reason", "details"}`` (ErrorWrappingMiddleware), que no trae ``success``/``message``.
    normalizado = normalize_tool_result(resultado)
    if not normalizado["success"]:
        lineas.append(f"No se pudo diagnosticar: {normalizado['message'] or 'motivo desconocido'}")
    else:
        mod = resultado.get("mod", "?")
        perfil = resultado.get("perfil", "?")
        n_textura = resultado.get("n_texturas", 0)
        n_total = int(resultado.get("n_hallazgos") or 0)
        hallazgos = resultado.get("hallazgos") or []
        lineas.append(f"Mod «{mod}» en el perfil «{perfil}»: {n_textura} textura(s) de entrada revisadas.")
        if n_total == 0:
            lineas.append(
                "Sin hallazgos: nada tapa lo que el generador mediría ni lo que publicaría, y en estas texturas la salida no tapa el "
                "parallax de otro mod."
            )
        else:
            if resultado.get("impide_medir"):
                lineas.append("Hay entradas tapadas o fuera del overlay: eso impide medir esas texturas.")
            for h in hallazgos:
                if isinstance(h, dict):
                    lineas.append(f"[{h.get('tipo', '?')}] {h.get('ruta', '?')}: {h.get('detalle', '')}")
            if resultado.get("truncado"):
                lineas.append(f"Hay {n_total} hallazgos en total; se muestran {len(hallazgos)}.")
    if alcance:
        lineas.append(alcance)
    return lineas


# ── BodySlide PR 4b2b: la vista de elección del preset (D-H, D-I, D-J, D-J2, D-K, D-L) ──────────────────────────────
# La tarjeta de BodySlide no despacha el payload genérico del ritual: abre esta elección. Las lecturas (grupos y elección
# de un grupo) y el guardado van al dispatcher por el MISMO camino que los rituales; la corrida es ``run_ritual`` con
# grupo y preset EXPLÍCITOS, así que el cartel de aprobación nombra el preset exacto que se construye (review Codex #1122).
#
# Propiedad del mecanismo: *el preset que se construye es el que el operador vio y confirmó*. Solo se confirma un preset
# de la lista verificada que esta pestaña leyó para ESE grupo; nada se elige por el operador.
#
# El estado es por PESTAÑA, igual que el diagnóstico de parallax: una clave, un slot por ``tab_id``.
STORE_KEY_BODYSLIDE_ELECCION = "bodyslide_eleccion"

#: Nombres de las tools en el dispatcher (``tool_strategies/bodyslide.py``).
NOMBRE_TOOL_GRUPOS_BODYSLIDE = "listar_grupos_bodyslide"
NOMBRE_TOOL_ELECCION_BODYSLIDE = "leer_eleccion_bodyslide"
NOMBRE_TOOL_GUARDAR_PRESET_BODYSLIDE = "guardar_preset_bodyslide"
NOMBRE_TOOL_GUARDAR_GANADOR_BODYSLIDE = "guardar_ganador_bodyslide"

#: Estados de una corrida que puede haber frenado por un choque sin ganador válido (D-N7).
_ESTADOS_QUE_PUEDEN_SER_UN_CHOQUE = frozenset({"CONFLICT_IN_GROUP", "PRECONDITION_FAILED"})

_ELECCION_POR_PESTANA = "por_pestana"

_NOTA_POR_ORIGEN = {
    "guardado": "Es el preset que guardaste para este grupo.",
    "mod_de_cuerpo": "Sugerido porque el perfil tiene OBody NG o AutoBody: confirmalo antes de guardar.",
    "ultimo_de_bodyslide": "Es el último preset que usaste en BodySlide: confirmalo antes de guardar.",
}


def _elecciones_por_pestana(store: ReactiveStore) -> dict[str, dict[str, Any]]:
    raw = store.get(STORE_KEY_BODYSLIDE_ELECCION)
    if not isinstance(raw, dict):
        return {}
    por_pestana = raw.get(_ELECCION_POR_PESTANA)
    return dict(por_pestana) if isinstance(por_pestana, dict) else {}


def _escribir_elecciones(store: ReactiveStore, por_pestana: dict[str, dict[str, Any]]) -> None:
    """ÚNICO punto que escribe ``STORE_KEY_BODYSLIDE_ELECCION``."""
    store.set(STORE_KEY_BODYSLIDE_ELECCION, {_ELECCION_POR_PESTANA: dict(por_pestana)} if por_pestana else None)


def eleccion_bodyslide_de(store: ReactiveStore, tab_id: str | None) -> dict[str, Any] | None:
    """La elección abierta en la pestaña ``tab_id``, o ``None``."""
    if tab_id is None:
        return None
    entrada = _elecciones_por_pestana(store).get(tab_id)
    return entrada if isinstance(entrada, dict) else None


def limpiar_eleccion_bodyslide(store: ReactiveStore, tab_id: str | None) -> None:
    """Cierra la elección de ``tab_id`` sin tocar la de otra pestaña."""
    por_pestana = _elecciones_por_pestana(store)
    if tab_id is None or tab_id not in por_pestana:
        return
    del por_pestana[tab_id]
    _escribir_elecciones(store, por_pestana)


def _guardar_eleccion(store: ReactiveStore, tab_id: str, entrada: dict[str, Any]) -> None:
    por_pestana = _elecciones_por_pestana(store)
    por_pestana[tab_id] = entrada
    _escribir_elecciones(store, por_pestana)


def construccion_bodyslide_habilitada() -> bool:
    """``True`` solo con la barrera de contención alta, el único caso en que el servicio construye.

    Con la barrera baja el servicio no lanza nada: la vista no le pide al operador una aprobación que la corrida no puede
    honrar, y solo ofrece guardar.
    """
    from sky_claw.local.tools import bodyslide_service

    return bodyslide_service.construccion_con_preset_habilitada()


def _aviso(store: ReactiveStore, texto: str, tipo: str) -> None:
    store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": texto, "type": tipo})


def _precondiciones_de_lanzamiento(supervisor: Any, store: ReactiveStore, tab_id: str | None) -> bool:
    if supervisor is None:
        _aviso(store, "El daemon todavía no está listo. Probá de nuevo en un momento.", "negative")
        return False
    if tab_id is None:
        _aviso(store, "No pude identificar esta ventana: recargala con F5 y probá de nuevo.", "warning")
        return False
    return True


async def run_grass(
    nombre: str,
    payload: dict[str, Any],
    *,
    gestor: GestorDeTrabajosDeGrass | None,
    supervisor: Any,
    store: ReactiveStore,
    tab_id: str | None,
) -> dict[str, Any]:
    """La operación sobrevive al refresco del panel. La aprobación pertenece siempre a la pestaña de origen."""
    from sky_claw.app.agent.tools.grass_tools import ENTRADAS_GRASS, ESTADO

    if gestor is None or supervisor is None or not tab_id:
        return {"success": False, "message": "Esperá a que Sky-Claw conecte esta ventana con el supervisor."}
    if nombre not in ENTRADAS_GRASS or (nombre == ESTADO and payload):
        return {"success": False, "message": "Pedido de caché de pasto inválido."}

    dueno = tab_id
    ocupado = {"success": False, "message": "Esperá a que termine el ritual que está en curso."}

    async def _entrada(tool: str, datos: dict[str, Any]) -> dict[str, Any]:
        if tool != nombre:
            return {"success": False, "message": "Cambió la operación de pasto solicitada."}
        if tool == ESTADO:
            return await _despachar_con_dueno(supervisor, store, dueno, tool, datos, de="caché de pasto")
        if not tomar_single_flight_de_rituales(store, "grass_cache"):
            return ocupado
        try:
            return await _despachar_con_dueno(supervisor, store, dueno, tool, datos, de="caché de pasto")
        finally:
            soltar_single_flight_de_rituales(store)

    if nombre == ESTADO:
        return await gestor.consultar(entrada_gui=_entrada)
    if ritual_en_curso(store) is not None:
        return ocupado
    return gestor.iniciar(nombre, payload, entrada_gui=_entrada)


async def _despachar_bodyslide(
    supervisor: Any, store: ReactiveStore, tab_id: str, nombre: str, payload: dict[str, Any]
) -> dict[str, Any]:
    return await _despachar_con_dueno(supervisor, store, tab_id, nombre, payload, de="BodySlide")


async def _despachar_con_dueno(
    supervisor: Any, store: ReactiveStore, tab_id: str, nombre: str, payload: dict[str, Any], *, de: str
) -> dict[str, Any]:
    """Despacha una tool de ``de`` con el dueño de pestaña armado; devuelve ``success``/``message``. Nunca levanta.

    Como en los demás lanzadores (P1-7), la tarea conserva la identidad de la pestaña que inició la operación.
    Si se pide una aprobación, el bloque de salida sólo limpia el pedido de esa pestaña.
    """
    cid_token = _ritual_tab_id.set(tab_id)
    pending_token = _gui_pending_request_id.set(None)
    try:
        # Un click del operador ES intervención humana (mismo contrato que ``run_ritual``).
        reset_guardrail = getattr(supervisor, "reset_loop_guardrail", None)
        if callable(reset_guardrail):
            reset_guardrail()
        resultado = await supervisor.dispatch_tool(nombre, payload)
    except Exception as exc:  # noqa: BLE001 — task fire-and-forget: no puede tumbar el loop
        logger.exception("%s: la tool %s falló", de, nombre)
        return {"success": False, "message": f"La operación de {de} falló: {type(exc).__name__}"}
    finally:
        pending_request_id = _gui_pending_request_id.get()
        _gui_pending_request_id.reset(pending_token)
        _ritual_tab_id.reset(cid_token)
        if pending_request_id is not None:
            clear_owned_hitl(store, tab_id, request_id=pending_request_id)
    if not isinstance(resultado, dict):
        return {"success": False, "message": f"{de} devolvió una respuesta inválida."}
    normalizado = normalize_tool_result(resultado)
    return {**resultado, "success": normalizado["success"], "message": normalizado["message"]}


# ── «¿Por qué se cerró Skyrim?» ──────────────────────────────────────────────────────────────────────────────────────
# Solo lectura: no pide aprobación ni usa el single-flight de los rituales. El estado es por PESTAÑA, igual que el de arriba.
STORE_KEY_DIAGNOSTICO_CRASH = "crash_diagnostico"

#: Se llama igual que en el agente (``tests/test_crash_juego_superficies_invariant.py``).
NOMBRE_TOOL_DIAGNOSTICO_CRASH = "diagnosticar_crash"


def diagnostico_crash_de(store: ReactiveStore, tab_id: str | None) -> dict[str, Any] | None:
    """``{"resultado": …}`` de esta pestaña, con ``None`` adentro mientras se está mirando. ``None`` si no pidió nada."""
    return (store.get(STORE_KEY_DIAGNOSTICO_CRASH) or {}).get(tab_id)


def _guardar_diagnostico_crash(store: ReactiveStore, tab_id: str | None, entrada: dict[str, Any] | None) -> None:
    """ÚNICO punto que escribe ``STORE_KEY_DIAGNOSTICO_CRASH``. ``None`` lo cierra."""
    de_las_demas = {
        clave: valor for clave, valor in (store.get(STORE_KEY_DIAGNOSTICO_CRASH) or {}).items() if clave != tab_id
    }
    store.set(STORE_KEY_DIAGNOSTICO_CRASH, {**de_las_demas, tab_id: entrada} if entrada else de_las_demas)


def limpiar_diagnostico_crash(store: ReactiveStore, tab_id: str | None) -> None:
    _guardar_diagnostico_crash(store, tab_id, None)


async def run_diagnostico_crash(
    crash_id: str | None = None, *, supervisor: Any, store: ReactiveStore, tab_id: str | None = None
) -> None:
    """Averigua por qué se cerró Skyrim: el último crash, o el de ``crash_id``. Nunca levanta."""
    if not _precondiciones_de_lanzamiento(supervisor, store, tab_id) or tab_id is None:
        return
    anterior = diagnostico_crash_de(store, tab_id)
    if anterior is not None and anterior["resultado"] is None:
        return  # Ya está mirando: el segundo clic no abre otra lectura.
    mirando: dict[str, Any] = {"resultado": None}
    _guardar_diagnostico_crash(store, tab_id, mirando)
    entrada = None
    try:
        entrada = {
            "resultado": await _despachar_con_dueno(
                supervisor,
                store,
                tab_id,
                NOMBRE_TOOL_DIAGNOSTICO_CRASH,
                {} if crash_id is None else {"crash_id": crash_id},
                de="Sky-Claw",
            )
        }
    finally:
        # Con ``finally``: si cancelan la tarea, la tarjeta no puede quedar «mirando» para siempre.
        _guardar_diagnostico_crash(store, tab_id, entrada)


async def run_eleccion_bodyslide(
    *,
    supervisor: Any,
    store: ReactiveStore,
    tab_id: str | None = None,
    group: str | None = None,
) -> None:
    """Abre la elección (lee los grupos) o, con ``group``, lee la lista verificada y la sugerencia de ese grupo.

    Nunca levanta. Un fallo de lectura queda en el slot de la pestaña con su motivo: la vista lo muestra en vez de
    ofrecer una lista inventada.
    """
    if not _precondiciones_de_lanzamiento(supervisor, store, tab_id) or tab_id is None:
        return
    if group is None:
        respuesta = await _despachar_bodyslide(supervisor, store, tab_id, NOMBRE_TOOL_GRUPOS_BODYSLIDE, {})
        grupos = respuesta.get("grupos")
        if respuesta["success"] and isinstance(grupos, list) and all(isinstance(g, str) for g in grupos):
            entrada = {"grupos": list(grupos), "grupo": None, "eleccion": None, "error": None}
        else:
            motivo = respuesta["message"] or "No se pudo leer la lista de grupos de BodySlide."
            entrada = {"grupos": [], "grupo": None, "eleccion": None, "error": motivo}
        _guardar_eleccion(store, tab_id, entrada)
        return
    abierta = eleccion_bodyslide_de(store, tab_id)
    grupos_vistos = abierta.get("grupos") if abierta else None
    if not isinstance(grupos_vistos, list) or group not in grupos_vistos:
        _aviso(store, "Elegí un grupo de la lista.", "warning")
        return
    # ``pedido`` marca la última lectura que el operador pidió: una respuesta tardía de un grupo abandonado no
    # puede pisar la de un pedido posterior, y mientras se lee no se confirma el grupo que todavía se muestra.
    _guardar_eleccion(store, tab_id, {**abierta, "pedido": group})
    respuesta = await _despachar_bodyslide(supervisor, store, tab_id, NOMBRE_TOOL_ELECCION_BODYSLIDE, {"group": group})
    actual = eleccion_bodyslide_de(store, tab_id)
    if actual is None:
        return  # El operador cerró la elección mientras se leía: no se reabre sola.
    if actual.get("pedido") != group:
        return  # Llegó tarde: el operador ya pidió otro grupo (o reabrió la lista).
    base = {"grupos": list(grupos_vistos), "grupo": group, "pedido": group}
    if respuesta["success"]:
        entrada = {**base, "eleccion": respuesta, "error": None}
    else:
        motivo = respuesta["message"] or "No se pudo leer la lista de presets del grupo."
        entrada = {**base, "eleccion": None, "error": motivo}
    _guardar_eleccion(store, tab_id, entrada)


async def run_construir_bodyslide(
    group: Any,
    preset: Any,
    *,
    construir: bool,
    supervisor: Any,
    store: ReactiveStore,
    tab_id: str | None = None,
    auto_approve: bool = False,
) -> None:
    """Confirma el preset elegido: lo guarda si cambió (D-H) y, con ``construir``, corre BodySlide con ESE preset.

    Solo acepta un preset de la lista verificada que esta pestaña leyó para ``group``. La corrida es ``run_ritual`` con
    grupo y preset explícitos: el cartel de aprobación los nombra y la corrida usa esos valores. Si el guardado falla,
    no se construye. Nunca levanta.
    """
    if not _precondiciones_de_lanzamiento(supervisor, store, tab_id) or tab_id is None:
        return
    abierta = eleccion_bodyslide_de(store, tab_id)
    eleccion = abierta.get("eleccion") if abierta else None
    verificados = eleccion.get("verificados") if isinstance(eleccion, dict) else None
    if (
        abierta is None
        or not isinstance(eleccion, dict)
        or not isinstance(group, str)
        or abierta.get("grupo") != group
        or abierta.get("pedido", group) != group
        or not isinstance(preset, str)
        or not isinstance(verificados, list)
        or preset not in verificados
    ):
        _aviso(store, "Elegí un preset de la lista del grupo.", "warning")
        return
    if store.get(STORE_KEY_RITUAL_IN_FLIGHT):
        _aviso(store, "Ya hay un ritual en curso o esperando aprobación. Esperá a que termine.", "warning")
        return
    if construir and not construccion_bodyslide_habilitada():
        _aviso(store, "Construir desde Sky-Claw todavía no está habilitado: podés guardar tu elección.", "warning")
        return
    if preset != eleccion.get("guardado"):
        guardado = await _despachar_bodyslide(
            supervisor, store, tab_id, NOMBRE_TOOL_GUARDAR_PRESET_BODYSLIDE, {"group": group, "preset": preset}
        )
        if not guardado["success"]:
            _aviso(store, guardado["message"] or "El preset no se guardó.", "negative")
            return
    limpiar_eleccion_bodyslide(store, tab_id)
    if not construir:
        _aviso(store, f"Guardado: el grupo «{group}» se construye con el preset «{preset}».", "positive")
        return
    resultado = await run_ritual(
        "bodyslide",
        supervisor=supervisor,
        store=store,
        auto_approve=auto_approve,
        tab_id=tab_id,
        payload={"group": group, "preset": preset},
    )
    if resultado is not None and resultado.get("estado_contrato") in _ESTADOS_QUE_PUEDEN_SER_UN_CHOQUE:
        await _reabrir_si_hay_choques(supervisor, store, tab_id, group)


async def _reabrir_si_hay_choques(supervisor: Any, store: ReactiveStore, tab_id: str, group: str) -> None:
    """D-N7: tras una corrida que frenó, reabre la elección SOLO si queda algún choque sin resolver.

    No interpreta el mensaje de la corrida: relee el grupo y mira el estado de sus choques. No pisa
    una elección que el operador haya vuelto a abrir mientras corría.
    """
    lista = await _despachar_bodyslide(supervisor, store, tab_id, NOMBRE_TOOL_GRUPOS_BODYSLIDE, {})
    eleccion = await _despachar_bodyslide(supervisor, store, tab_id, NOMBRE_TOOL_ELECCION_BODYSLIDE, {"group": group})
    grupos, ganadores = lista.get("grupos"), eleccion.get("ganadores")
    if not eleccion["success"] or not isinstance(ganadores, dict) or not isinstance(grupos, list):
        return
    sin_resolver = ganadores.get("sin_clave_comun") or any(
        c.get("estado") != "elegido" for c in ganadores.get("choques") or []
    )
    if not sin_resolver or eleccion_bodyslide_de(store, tab_id) is not None:
        return
    entrada = {"grupos": list(grupos), "grupo": group, "pedido": group, "eleccion": eleccion, "error": None}
    _guardar_eleccion(store, tab_id, entrada)


async def run_guardar_ganador_bodyslide(
    group: Any,
    key: Any,
    outfit: Any,
    *,
    supervisor: Any,
    store: ReactiveStore,
    tab_id: str | None = None,
) -> None:
    """Guarda el outfit ganador que el operador eligió para una clave en conflicto (D-N7). Nunca levanta.

    Solo acepta una clave y un outfit que esta pestaña mostró para ``group``; quien valida contra el
    catálogo vigente es la strategy. Mientras guarda no acepta otro clic, y al terminar (bien o mal)
    relee el grupo: la vista muestra lo que quedó en disco.
    """
    if not _precondiciones_de_lanzamiento(supervisor, store, tab_id) or tab_id is None:
        return
    abierta = eleccion_bodyslide_de(store, tab_id)
    eleccion = abierta.get("eleccion") if abierta else None
    ganadores = eleccion.get("ganadores") if isinstance(eleccion, dict) else None
    ofrecido = isinstance(ganadores, dict) and any(
        c.get("clave") == key and outfit in (c.get("candidatos") or []) for c in ganadores.get("choques") or []
    )
    if (
        abierta is None
        or not ofrecido
        or not isinstance(group, str)
        or abierta.get("grupo") != group
        or abierta.get("pedido", group) != group
    ):
        _aviso(store, "Elegí un outfit de la lista del choque.", "warning")
        return
    if store.get(STORE_KEY_RITUAL_IN_FLIGHT):
        _aviso(store, "Ya hay un ritual en curso o esperando aprobación. Esperá a que termine.", "warning")
        return
    if abierta.get("guardando"):
        _aviso(store, "Se está guardando tu elección anterior. Esperá un momento.", "warning")
        return
    _guardar_eleccion(store, tab_id, {**abierta, "guardando": True})
    guardado = await _despachar_bodyslide(
        supervisor,
        store,
        tab_id,
        NOMBRE_TOOL_GUARDAR_GANADOR_BODYSLIDE,
        {"group": group, "key": key, "outfit": outfit},
    )
    if guardado["success"]:
        _aviso(store, f"Guardado: en «{group}» gana «{outfit}» para «{key}».", "positive")
    else:
        _aviso(store, guardado["message"] or "El ganador no se guardó.", "negative")
    actual = eleccion_bodyslide_de(store, tab_id)
    # Si el operador cerró el panel o pidió otro grupo, esa lectura manda y no se reabre nada.
    if actual is not None and actual.get("pedido", group) == group:
        await run_eleccion_bodyslide(supervisor=supervisor, store=store, tab_id=tab_id, group=group)


def _vista_de_choques(ganadores: dict[str, Any]) -> dict[str, Any]:
    """La parte de los choques de la vista. Solo se marca un ganador guardado y vigente: no hay sugerencia (D-N1)."""
    choques = []
    for choque in ganadores.get("choques") or []:
        guardado, estado = choque.get("guardado"), choque.get("estado")
        aviso = ""
        if estado == "pendiente":
            aviso = "Falta elegir qué outfit gana."
        elif estado == "invalido":
            aviso = f"El ganador guardado («{guardado}») ya no escribe esta salida: elegí de nuevo."
        choques.append(
            {
                "clave": choque.get("clave"),
                "candidatos": list(choque.get("candidatos") or []),
                "marcado": guardado if estado == "elegido" else None,
                "aviso": aviso,
            }
        )
    return {
        "choques": choques,
        "sin_clave_comun": [
            f"{c.get('salida')}: la escriben {', '.join(c.get('outfits') or [])}"
            for c in ganadores.get("sin_clave_comun") or []
        ],
        "error_de_choques": ganadores.get("error"),
    }


def vista_de_eleccion_bodyslide(entrada: Any) -> dict[str, Any] | None:
    """Lo que dibuja la vista de elección a partir del slot de la pestaña. Puro: sin NiceGUI ni store.

    El preset marcado es la sugerencia del servicio (D-J2, D-K), y solo si está en la lista verificada (D-J).
    """
    if not isinstance(entrada, dict):
        return None
    grupos = [g for g in entrada.get("grupos") or [] if isinstance(g, str)]
    grupo = entrada.get("grupo") if isinstance(entrada.get("grupo"), str) else None
    eleccion = entrada.get("eleccion") if isinstance(entrada.get("eleccion"), dict) else None
    error = entrada.get("error") if isinstance(entrada.get("error"), str) and entrada.get("error") else None
    opciones: list[str] = []
    marcado: str | None = None
    nota = ""
    if eleccion is not None:
        opciones = [p for p in eleccion.get("verificados") or [] if isinstance(p, str)]
        sugerencia = eleccion.get("sugerencia") if isinstance(eleccion.get("sugerencia"), dict) else {}
        candidato = sugerencia.get("preset")
        marcado = candidato if isinstance(candidato, str) and candidato in opciones else None
        if not opciones:
            nota = "No hay presets verificados para este grupo: revisá que el mod del preset esté activo en el perfil."
        elif marcado is None:
            nota = "Elegí el preset con el que se construye este grupo."
        else:
            nota = _NOTA_POR_ORIGEN.get(str(sugerencia.get("origen")), "Sugerencia: confirmala antes de guardar.")
    ganadores = eleccion.get("ganadores") if eleccion is not None else None
    return {
        **_vista_de_choques(ganadores if isinstance(ganadores, dict) else {}),
        "guardando": bool(entrada.get("guardando")),
        "grupos": grupos,
        "grupo": grupo,
        "opciones": opciones,
        "marcado": marcado,
        "nota": nota,
        "error": error,
        "puede_confirmar": marcado is not None,
        "construccion_habilitada": construccion_bodyslide_habilitada(),
    }


# ── PR-10 (rig MVP 2026-12-07, P6b): pedir una descarga de Nexus por id ────────────────────────────────────────────────

#: Single-flight propio: una descarga pedida a la vez desde la GUI. No usa ``STORE_KEY_RITUAL_IN_FLIGHT`` porque pedir
#: una descarga (aprobación + encolado) no debe esperar a que termine un ritual largo como LOOT o DynDOLOD.
STORE_KEY_DESCARGA_POR_ID_EN_CURSO = "descarga_por_id_en_curso"

#: Solo Skyrim SE: un enlace de otro juego con el mismo número NO es este mod (mismo criterio que ``search_nexus``).
#: Review #1141: se compara contra la RUTA de la URL ya separada del host, nunca por búsqueda en el texto entero.
_RUTA_DE_MOD_SE = re.compile(r"^/skyrimspecialedition/mods/(\d+)(?:/|$)", re.IGNORECASE)
_HOSTS_DE_NEXUS = frozenset({"nexusmods.com", "www.nexusmods.com"})


def _entero_positivo(texto: str) -> int | None:
    limpio = texto.strip()
    if not limpio.isdigit():
        return None
    valor = int(limpio)
    return valor if valor > 0 else None


def leer_id_de_nexus(texto: str) -> int | None:
    """Id de mod de Skyrim SE desde un número o un enlace de Nexus; ``None`` si no es válido."""
    directo = _entero_positivo(texto)
    if directo is not None:
        return directo
    limpio = texto.strip()
    if "://" not in limpio:
        limpio = f"https://{limpio}"
    try:
        partes = urlsplit(limpio)
    except ValueError:
        return None
    if partes.scheme.lower() not in ("http", "https") or (partes.hostname or "").lower() not in _HOSTS_DE_NEXUS:
        return None
    coincidencia = _RUTA_DE_MOD_SE.match(partes.path)
    return _entero_positivo(coincidencia.group(1)) if coincidencia else None


def _feedback_de_descarga(resultado: dict[str, Any]) -> dict[str, str]:
    archivo = str(resultado.get("file_name") or "el archivo")
    estado = resultado.get("status")
    if estado == "enqueued":
        return {
            "text": f"Descarga aprobada: {archivo} quedó en curso. El resultado aparece en el Registro de la Puerta.",
            "type": "positive",
        }
    if estado == "denied":
        return {
            "text": f"Descarga de {archivo} no aprobada ({resultado.get('decision') or 'denegada'}).",
            "type": "warning",
        }
    # Review #1141: el motivo sale del normalizador único (claves legacy incluidas), no de una lectura propia.
    motivo = normalize_tool_result({**resultado, "success": False})["message"]
    return {"text": f"No se pudo pedir la descarga: {motivo}", "type": "negative"}


async def run_descarga_por_id(
    texto_id: str,
    texto_archivo: str,
    *,
    app_context: Any,
    store: ReactiveStore,
    tab_id: str | None = None,
) -> None:
    """Pide la descarga de un mod de Nexus por id (o enlace) con la MISMA tool que el agente.

    Llama a ``app_context.descargar_mod_por_id``, que pasa por ``AsyncToolRegistry.execute("download_mod", ...)``: la
    aprobación HITL es obligatoria y nunca se auto-aprueba desde acá (no arma ``_ritual_auto_approve_descargas``).

    P1-7: arma ``_ritual_tab_id`` como sus hermanos, así la aprobación queda a nombre de la pestaña que la pidió, y el
    ``finally`` limpia solo la propia. Nunca lanza: todo termina en ``ritual_feedback``.
    """
    nexus_id = leer_id_de_nexus(texto_id or "")
    archivo_txt = (texto_archivo or "").strip()
    file_id = _entero_positivo(archivo_txt) if archivo_txt else None
    if nexus_id is None or (archivo_txt and file_id is None):
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {
                "text": (
                    "Escribí el número del mod de Skyrim SE o su enlace de Nexus; el número de archivo es opcional "
                    "y también tiene que ser un número."
                ),
                "type": "negative",
            },
        )
        return
    descargar = getattr(app_context, "descargar_mod_por_id", None) if app_context is not None else None
    if descargar is None:
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": "Sky-Claw todavía no terminó de arrancar; probá de nuevo en un momento.", "type": "negative"},
        )
        return
    if store.get(STORE_KEY_DESCARGA_POR_ID_EN_CURSO):
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": "Ya hay una descarga esperando aprobación; respondela primero.", "type": "warning"},
        )
        return
    store.set(STORE_KEY_DESCARGA_POR_ID_EN_CURSO, True)
    tab_token = _ritual_tab_id.set(tab_id)
    pending_token = _gui_pending_request_id.set(None)
    try:
        try:
            resultado = await descargar(nexus_id, file_id)
        except Exception as exc:  # noqa: BLE001 — fire-and-forget task must not crash the loop
            logger.exception("Descarga por id %s/%s falló", nexus_id, file_id)
            resultado = {"success": False, "message": str(exc) or type(exc).__name__}
        if not isinstance(resultado, dict):
            resultado = {"success": False, "message": str(resultado)[:200]}
        store.set(STORE_KEY_RITUAL_FEEDBACK, _feedback_de_descarga(resultado))
    finally:
        pending_request_id = _gui_pending_request_id.get()
        _gui_pending_request_id.reset(pending_token)
        _ritual_tab_id.reset(tab_token)
        store.set(STORE_KEY_DESCARGA_POR_ID_EN_CURSO, False)
        # Sin identidad exacta no hay cleanup: nunca inferir ownership por unicidad.
        if pending_request_id is not None:
            clear_owned_hitl(store, tab_id, request_id=pending_request_id)
