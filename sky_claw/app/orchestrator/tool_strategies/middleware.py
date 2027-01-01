"""Cross-cutting middleware for OrchestrationToolDispatcher.

Today there are SIX middlewares:

1. **ErrorWrappingMiddleware** — catches uncaught exceptions → error dict.
2. **DictResultGuardMiddleware** — verifies inner chain returned a dict.
3. **HitlGateMiddleware** (FASE 1.5.1) — requires human approval before
   executing destructive tools.
4. **IdempotencyMiddleware** (FASE 1.5.4) — rejects duplicate concurrent
   executions of the same tool+payload via IdempotencyGuard.
5. **ProgressMiddleware** (FASE 1.5.4) — publishes granular tool lifecycle
   events (started/completed/failed) to CoreEventBus.
6. **LoopGuardrailMiddleware** (F1a, informe #319) — cortacircuitos cognitivo
   global: corta bucles de acción del agente (A,A,A y ciclos oscilantes)
   antes de invocar la tool.

Note on HITL: HitlGateMiddleware is the SINGLE approval point for
destructive tools (PR #173 review: the strategy-internal gateway HITL was
removed to avoid double-gating). Strategies may opt into pre-prompt payload
validation (``validate_for_approval``) and operator-facing summaries
(``describe_for_approval``) via the optional protocols in ``base.py``.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextvars import ContextVar
from typing import Any

from sky_claw.app.ambito_de_pedido import pedido_actual
from sky_claw.app.core.models import CircuitBreakerTrippedError
from sky_claw.app.orchestrator.tool_strategies.base import (
    ApprovalPayloadDescriber,
    ApprovalPayloadValidator,
    ApprovalPreparationCleaner,
    ApprovalPreparer,
    NextCall,
    ResultadoAntesDeAprobarError,
    ToolStrategy,
)
from sky_claw.app.security.hitl import CATEGORIA_GRASS_CACHE, Decision, HITLGuard
from sky_claw.app.security.loop_guardrail import AgenticLoopGuardrail
from sky_claw.app.xedit_trabajos import TrabajosBridge
from sky_claw.local.tools.tool_result import es_etapa_pendiente
from sky_claw.local.tools.xedit_bridge_catalogo import CATEGORIA_ESCRITURA_XEDIT, CON_APROBACION

logger = logging.getLogger(__name__)

MAX_APPROVAL_DETAIL_LENGTH = 800
_MAX_APPROVAL_DETAIL_LENGTH = MAX_APPROVAL_DETAIL_LENGTH
_MAX_APPROVAL_VALUE_LENGTH = 120
_SENSITIVE_KEY_PARTS = frozenset({"api_key", "auth", "credential", "password", "secret", "token"})

#: Estado efímero aislado por invocación del gate HITL (evita colisiones concurrentes entre solicitudes).
_hitl_invocation_state: ContextVar[dict[str, Any] | None] = ContextVar("_hitl_invocation_state", default=None)


def hitl_invocation_state() -> dict[str, Any] | None:
    """Devuelve el diccionario aislado de la invocación HITL activa en la tarea actual, o ``None``."""
    return _hitl_invocation_state.get()


# ---------------------------------------------------------------------------
# FASE 1.5.1: Tools that require mandatory human approval before execution.
# ---------------------------------------------------------------------------
CAMBIOS_GRASS = frozenset({"generate_grass_cache", "activate_grass_cache", "deactivate_grass_cache"})
DESTRUCTIVE_TOOL_PATTERNS: frozenset[str] = frozenset(
    {
        "execute_loot_sorting",
        "generate_lods",
        # Follow-up A: Pandora reescribe los grafos de comportamiento del juego.
        "generate_animations",
        # Follow-up B: QuickAutoClean reescribe los plugins oficiales en disco.
        "quick_auto_clean",
        # PR-5 grass cache: el precache muta el árbol MO2 (clon + mod de
        # config) y lanza el juego en crash-loop durante horas.
        *CAMBIOS_GRASS,
        # ADR 0018: la admisión copia el plugin y sus masters al laboratorio del
        # xEdit Bridge. MO2 no se toca, pero se escriben archivos: requiere aprobación.
        "admitir_plugin_nativo",
        *CON_APROBACION,
        # Nombre real de la strategy (resolve_conflict_patch.py define
        # name="resolve_conflict_with_patch"); el alias viejo sin "_with"
        # nunca matcheó y dejaba la tool de xEdit SIN gate HITL.
        "resolve_conflict_with_patch",
        # PR 4b2a (D-L): BodySlide reconstruye las mallas del grupo y, con la contención activa, publica el
        # mod de salida. La lectura de la elección y el guardado del preset NO están acá (no mutan el juego).
        "run_bodyslide",
        # Nota (ADR 0016 §7): ``generate_bashed_patch`` salió de este conjunto tras
        # retirar ``execute_pipeline`` (#862): tanto ``preparar`` como ``verificar``
        # son no destructivas (capturan/contrastan testigo durable sin escribir sobre
        # el parche, el perfil ni ``plugins.txt``) y la construcción manual en Wrye Bash
        # GUI ya requiere acción explícita del operador. El build headless experimental (ADR 0020)
        # SÍ muta: su aprobación la exige ``ejecutar_fase_asistida``, no este gate, para no abrir
        # un modal en la vía asistida.
    }
)


class ErrorWrappingMiddleware:
    """Catches uncaught Exception from the inner chain and returns the legacy
    {"status": "error", "reason": <reason_code>, "details": <str(exc)>} dict.

    Intentionally catches `Exception` only — not `BaseException`. This
    preserves the standard escape hatches (KeyboardInterrupt, SystemExit,
    asyncio.CancelledError) so cancellation and shutdown signals propagate.
    """

    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code

    async def __call__(
        self,
        strategy: ToolStrategy,
        payload_dict: dict[str, Any],
        next_call: NextCall,
    ) -> dict[str, Any]:
        try:
            return await next_call()
        except Exception as exc:
            logger.exception(
                "RCA: Falló %s; se convierte la excepción a error dict.",
                strategy.name,
            )
            return {
                "status": "error",
                "reason": self.reason_code,
                "details": str(exc),
            }


class DictResultGuardMiddleware:
    """Verifies the inner chain returned a `dict`. Otherwise returns the legacy
    {"status": "error", "reason": <reason_code>} dict.

    Mirrors the `isinstance(result, dict)` guard at supervisor.py:281-289 and
    310-318. Place this INSIDE ErrorWrappingMiddleware (so wrapping catches
    its own logic exceptions) or alongside it as a sibling — outermost in
    either case wins for the final result shape.
    """

    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code

    async def __call__(
        self,
        strategy: ToolStrategy,
        payload_dict: dict[str, Any],
        next_call: NextCall,
    ) -> dict[str, Any]:
        result = await next_call()
        if not isinstance(result, dict):
            logger.error(
                "RCA: %s devolvió un tipo inválido: %s",
                strategy.name,
                type(result).__name__,
            )
            return {"status": "error", "reason": self.reason_code}
        return result


# ---------------------------------------------------------------------------
# F1a (auditoría 2026-07-18): Cortacircuitos cognitivo en el dispatcher
# ---------------------------------------------------------------------------


class LoopGuardrailMiddleware:
    """Cortacircuitos cognitivo del camino REAL de ejecución (F1a, informe #319).

    El :class:`AgenticLoopGuardrail` vivía solo en los callbacks del StateGraph,
    que nada en producción ejecuta: un agente en bucle podía repetir la misma
    tool (o alternar dos) sin freno. Este middleware lo corre como capa GLOBAL
    del :class:`OrchestrationToolDispatcher` — outermost, todas las tools,
    también las read-only: un loop de queries sigue siendo un loop.

    Ante un trip devuelve el error dict canónico (``reason:
    "CircuitBreakerTripped"``) SIN invocar la cadena; el middleware mantiene
    el circuito abierto hasta que una intervención humana lo rearma explícitamente.

    Args:
        guardrail: Instancia a compartir; ``None`` crea una con los mismos
            parámetros que usaba el grafo (max_repeats=3, window_size=6:
            detecta A,A,A y ciclos oscilantes de período 2 y 3).
    """

    def __init__(self, guardrail: AgenticLoopGuardrail | None = None) -> None:
        self._guardrail = guardrail if guardrail is not None else AgenticLoopGuardrail(max_repeats=3, window_size=6)
        self._open_details: str | None = None

    async def __call__(
        self,
        strategy: ToolStrategy,
        payload_dict: dict[str, Any],
        next_call: NextCall,
    ) -> dict[str, Any]:
        if self._open_details is not None:
            return {
                "status": "error",
                "reason": "CircuitBreakerTripped",
                "details": self._open_details,
            }

        # Esperar al motor no es repetir una acción. Nunca rearmar un circuito
        # abierto ni borrar el historial de las demás herramientas.
        if strategy.name == "xedit_job":
            trabajos = getattr(strategy, "trabajos", None)
            if isinstance(trabajos, TrabajosBridge) and trabajos.es_sondeo_activo(payload_dict):
                return await next_call()

        firma = payload_dict
        if strategy.name == "execute_synthesis_pipeline":
            # Cada turno conserva su propia identidad incluso al crear varias tareas.
            # El modelo no elige el turno. No borrar el historial de otras herramientas
            # ni modificar los argumentos que recibe la estrategia.
            firma = {
                "pedido": pedido_actual(),
                "patcher_ids": payload_dict.get("patcher_ids"),
                "create_snapshot": payload_dict.get("create_snapshot", True),
            }
        try:
            self._guardrail.register_and_check(strategy.name, firma)
        except CircuitBreakerTrippedError as exc:
            logger.critical(
                "LoopGuardrailMiddleware: bucle detectado en '%s' (%d ocurrencias) — dispatch DENEGADO.",
                exc.tool_name,
                exc.occurrences,
            )
            self._open_details = str(exc)
            return {
                "status": "error",
                "reason": "CircuitBreakerTripped",
                "details": self._open_details,
            }
        return await next_call()

    def reset(self) -> None:
        """Rearme manual del historial (p. ej. tras intervención humana)."""
        self._open_details = None
        self._guardrail.reset()


# ---------------------------------------------------------------------------
# FASE 1.5.1: HITL Gate Middleware
# ---------------------------------------------------------------------------


class HitlGateMiddleware:
    """Requires human approval before executing destructive tools.

    Backed by :class:`~sky_claw.app.security.hitl.HITLGuard` — the
    project's single approval backbone. The guard delivers the prompt to
    the operator (Telegram inline buttons / ``/approve <id>`` commands)
    and this middleware blocks until the human approves, denies, or the
    guard's timeout expires (fail-secure auto-deny).

    Fail-closed: without a guard, destructive tools are DENIED with
    ``HITLGateUnavailable``. The only bypass is ``allow_unattended=True``
    (explicit opt-in for tests / headless automation; CRITICAL-logged).

    Before prompting, the gate runs the strategy's ``validate_for_approval``
    (if implemented) so malformed payloads fail without bothering the
    operator, and builds the prompt detail from ``describe_for_approval``
    or a redacted/truncated key=value dump of the payload.

    Args:
        hitl_guard: Shared ``HITLGuard`` used to request operator approval.
            Except for explicit xEdit writes with their own manual category,
            requests are tagged ``category="tool_execution"`` so notify
            closures can distinguish them from download/scope approvals.
        destructive_tools: Set of tool names that require approval. Defaults
            to ``DESTRUCTIVE_TOOL_PATTERNS``.
        allow_unattended: When True and no guard is configured, destructive
            tools proceed without approval (CRITICAL-logged). Never enable
            in production.
    """

    def __init__(
        self,
        hitl_guard: HITLGuard | None = None,
        *,
        destructive_tools: frozenset[str] | None = None,
        allow_unattended: bool = False,
    ) -> None:
        self._guard = hitl_guard
        self._destructive_tools = DESTRUCTIVE_TOOL_PATTERNS if destructive_tools is None else destructive_tools
        self._allow_unattended = allow_unattended

    async def __call__(
        self,
        strategy: ToolStrategy,
        payload_dict: dict[str, Any],
        next_call: NextCall,
    ) -> dict[str, Any]:
        """Check if tool requires approval; if so, wait for the human decision."""
        if strategy.name not in self._destructive_tools:
            return await next_call()

        if self._guard is None:
            if self._allow_unattended:
                logger.critical(
                    "HitlGateMiddleware: allow_unattended=True — executing "
                    "destructive tool '%s' WITHOUT human approval.",
                    strategy.name,
                )
                return await next_call()
            logger.critical(
                "HitlGateMiddleware: no HITLGuard configured — DENYING "
                "destructive tool '%s' (fail-closed). Inject AppContext.hitl "
                "to enable operator approval.",
                strategy.name,
            )
            return {
                "status": "error",
                "reason": "HITLGateUnavailable",
                "details": (
                    f"No HITL guard configured; destructive tool '{strategy.name}' denied by fail-closed policy."
                ),
            }

        # request_id único para evitar colisiones cuando dos invocaciones
        # concurrentes de la MISMA tool destructiva con payloads distintos
        # llegan al gate (FASE 1.5.4 hardening: HITL key collision fix).
        request_id = f"tool-{strategy.name}-{uuid.uuid4().hex[:12]}"
        scope_token = _hitl_invocation_state.set({"request_id": request_id})
        try:
            _validate_for_approval(strategy, payload_dict)
            try:
                await _prepare_for_approval(strategy, payload_dict)
            except ResultadoAntesDeAprobarError as anticipado:
                # La preparación ya sabe el resultado (p. ej. H-6: el backend no puede servir): no se pregunta.
                logger.info(
                    "HitlGateMiddleware: tool '%s' resuelta antes de pedir aprobación (request_id=%s).",
                    strategy.name,
                    request_id,
                )
                return anticipado.resultado
            try:
                detail = _describe_for_approval(strategy, payload_dict)

                logger.info(
                    "HitlGateMiddleware: tool '%s' requires human approval (request_id=%s).",
                    strategy.name,
                    request_id,
                )

                categoria = "tool_execution"
                if strategy.name in CON_APROBACION:
                    categoria = CATEGORIA_ESCRITURA_XEDIT
                elif strategy.name in CAMBIOS_GRASS:
                    categoria = CATEGORIA_GRASS_CACHE
                decision = await self._guard.request_approval(
                    request_id=request_id,
                    reason="Caché de pasto"
                    if strategy.name in CAMBIOS_GRASS
                    else f"Tool '{strategy.name}' requires human approval before execution.",
                    detail=detail,
                    category=categoria,
                )

                if decision is not Decision.APPROVED:
                    logger.warning(
                        "HitlGateMiddleware: tool '%s' NOT approved (decision=%s, request_id=%s).",
                        strategy.name,
                        decision.value,
                        request_id,
                    )
                    return {
                        "status": "error",
                        "reason": "HITLApprovalDenied",
                        "details": (
                            f"Human approval for '{strategy.name}' resolved as '{decision.value}' "
                            f"(request_id={request_id})."
                        ),
                    }

                logger.info(
                    "HitlGateMiddleware: tool '%s' APPROVED by human operator.",
                    strategy.name,
                )
                return await next_call()
            finally:
                _clear_approval_preparation(strategy, payload_dict)
        finally:
            _hitl_invocation_state.reset(scope_token)


def _validate_for_approval(strategy: ToolStrategy, payload_dict: dict[str, Any]) -> None:
    if isinstance(strategy, ApprovalPayloadValidator):
        strategy.validate_for_approval(payload_dict)


async def _prepare_for_approval(strategy: ToolStrategy, payload_dict: dict[str, Any]) -> None:
    if isinstance(strategy, ApprovalPreparer):
        await strategy.prepare_for_approval(payload_dict)


def _clear_approval_preparation(strategy: ToolStrategy, payload_dict: dict[str, Any]) -> None:
    if isinstance(strategy, ApprovalPreparationCleaner):
        strategy.clear_approval_preparation(payload_dict)


def _describe_for_approval(strategy: ToolStrategy, payload_dict: dict[str, Any]) -> str:
    if isinstance(strategy, ApprovalPayloadDescriber):
        return _truncate_approval_detail(strategy.describe_for_approval(payload_dict))
    return _format_payload_values(payload_dict)


def _format_payload_values(payload_dict: dict[str, Any]) -> str:
    if not payload_dict:
        return "payload: <empty>"
    parts = [f"{key}={_format_payload_value(key, value)}" for key, value in sorted(payload_dict.items())]
    return _truncate_approval_detail("payload: " + ", ".join(parts))


def _format_payload_value(key: str, value: Any) -> str:
    if _is_sensitive_key(key):
        return "<redacted>"
    if isinstance(value, str):
        return repr(_truncate_value(value))
    if isinstance(value, bool | int | float | type(None)):
        return repr(value)
    if isinstance(value, dict):
        visible_keys = ", ".join(sorted(str(item) for item in value)[:5])
        suffix = ", ..." if len(value) > 5 else ""
        return f"{{{len(value)} keys: {visible_keys}{suffix}}}"
    if isinstance(value, list | tuple | set | frozenset):
        return f"{type(value).__name__}({len(value)} items)"
    return repr(_truncate_value(str(value)))


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def _truncate_value(value: str) -> str:
    if len(value) <= _MAX_APPROVAL_VALUE_LENGTH:
        return value
    return value[: _MAX_APPROVAL_VALUE_LENGTH - 3] + "..."


def _truncate_approval_detail(detail: str) -> str:
    if len(detail) <= _MAX_APPROVAL_DETAIL_LENGTH:
        return detail
    return detail[: _MAX_APPROVAL_DETAIL_LENGTH - 3] + "..."


# ---------------------------------------------------------------------------
# FASE 1.5.4: Idempotency + Progress Middlewares
# ---------------------------------------------------------------------------


def _duplicate_execution_result(tool_name: str) -> dict[str, Any]:
    """Resultado canónico de un duplicado rechazado (pre-check y acquire fallido)."""
    return {
        "status": "error",
        "reason": "DuplicateExecution",
        "details": (
            f"Tool '{tool_name}' is already executing with the same "
            f"arguments. Wait for the current execution to finish."
        ),
    }


class IdempotencyMiddleware:
    """Rejects duplicate concurrent executions of the same tool+payload.

    Uses ``ToolStateMachine`` and its ``IdempotencyGuard`` to ensure that
    two concurrent calls with identical tool_name + payload are rejected.

    The idempotency key is derived from ``sha256(tool_name + sorted_payload)``,
    so ``{"b": 1, "a": 2}`` and ``{"a": 2, "b": 1}`` produce the same key.

    Args:
        state_machine: Shared ``ToolStateMachine`` instance.
    """

    def __init__(self, state_machine: Any) -> None:
        self._sm = state_machine

    async def __call__(
        self,
        strategy: ToolStrategy,
        payload_dict: dict[str, Any],
        next_call: NextCall,
    ) -> dict[str, Any]:
        # Pre-check idempotency BEFORE creating a task record.
        # This avoids creating a PENDING task that can't transition to FAILED.
        key = self._sm.guard.make_key(strategy.name, payload_dict)
        if self._sm.guard.is_active(key):
            return _duplicate_execution_result(strategy.name)

        task = self._sm.create_task(strategy.name, payload_dict)
        # #575 §1: el pre-check de arriba no es atómico con este acquire (hoy no hay
        # ``await`` entre ambos, pero una reentrancia, un hilo o un ``await`` futuro
        # abren la ventana). Si la key ya tiene otro dueño, NO se ejecuta el tool: y la
        # task PENDING se descarta porque ``PENDING → FAILED`` no es transición válida.
        if not self._sm.acquire_idempotency(task.task_id):
            self._sm.discard_pending(task.task_id)
            return _duplicate_execution_result(strategy.name)
        self._sm.transition(task.task_id, "RUNNING")
        try:
            result = await next_call()
        except asyncio.CancelledError:
            # F4 (auditoría 2026-07-18): CancelledError NO hereda de Exception,
            # así que el `except Exception` de abajo lo dejaba pasar sin
            # liberar la key — quedaba "activa" hasta su TTL de 1h ante
            # cualquier cancelación (timeout de cliente, shutdown parcial).
            self._sm.transition(
                task.task_id,
                "FAILED",
                error_message="cancelled",
            )
            raise
        except Exception as exc:
            self._sm.transition(
                task.task_id,
                "FAILED",
                error_message=str(exc),
            )
            raise

        if es_etapa_pendiente(result):
            # ADR 0016: una etapa ASISTIDA no falló ni terminó. ``success=False`` es
            # deliberado —no se construyó nada—, así que sin esta rama la etapa se
            # registraría como FAILED y el panel diría que el ritual falló cuando en
            # realidad está esperando al operador.
            self._sm.transition(task.task_id, "AWAITING_OPERATOR", result=result)
        elif _is_error_result(result):
            self._sm.transition(
                task.task_id,
                "FAILED",
                error_message=_extract_error_message(result),
                result=result if isinstance(result, dict) else None,
            )
        else:
            self._sm.transition(task.task_id, "COMPLETED", result=result)
        return result


def _is_error_result(result: Any) -> bool:
    """Determina si el resultado devuelto por la cadena representa un error."""
    if not isinstance(result, dict):
        return True
    if result.get("status") == "error":
        return True
    return result.get("success") is False


def _extract_error_message(result: Any) -> str:
    """Extrae un mensaje descriptivo de error desde el resultado."""
    if not isinstance(result, dict):
        return f"Invalid result type: {type(result).__name__}"
    for key in ("message", "details", "error", "reason"):
        val = result.get(key)
        if val:
            return str(val)
    errors = result.get("errors")
    if errors and isinstance(errors, (list, tuple)):
        return "; ".join(str(e) for e in errors)
    return "Tool execution failed"


class ProgressMiddleware:
    """Publishes granular tool lifecycle events to CoreEventBus.

    Emits events with topics:
    - ``ops.tool.started``    — before strategy execution
    - ``ops.tool.completed``  — after successful execution
    - ``ops.tool.failed``     — after failed execution

    Args:
        event_bus: ``CoreEventBus`` instance for publishing events.
            If None, the middleware is a no-op pass-through (safe default
            for environments without an event bus).
    """

    def __init__(self, event_bus: Any | None = None) -> None:
        self._bus = event_bus

    async def __call__(
        self,
        strategy: ToolStrategy,
        payload_dict: dict[str, Any],
        next_call: NextCall,
    ) -> dict[str, Any]:
        if self._bus is None:
            return await next_call()

        # Emit started event
        await self._publish(
            "ops.tool.started",
            {
                "tool": strategy.name,
                "payload_keys": list(payload_dict.keys()),
            },
        )

        try:
            result = await next_call()
        except Exception as exc:
            # Emit failed event
            await self._publish(
                "ops.tool.failed",
                {
                    "tool": strategy.name,
                    "error": str(exc),
                    "error_type": type(exc).__name__,
                },
            )
            raise

        # Emit completed event
        status = result.get("status", "unknown") if isinstance(result, dict) else "unknown"
        await self._publish(
            "ops.tool.completed",
            {
                "tool": strategy.name,
                "status": status,
            },
        )

        return result

    async def _publish(self, topic: str, payload: dict[str, Any]) -> None:
        """Safely publish an event, swallowing errors to avoid disrupting tool execution."""
        bus = self._bus
        if bus is None:
            return
        try:
            from sky_claw.app.core.event_bus import Event

            await bus.publish(Event(topic=topic, payload=payload, source="ProgressMiddleware"))
        except Exception:
            logger.debug(
                "ProgressMiddleware: failed to publish %s (bus may not be started)",
                topic,
                exc_info=True,
            )


__all__ = [
    "DESTRUCTIVE_TOOL_PATTERNS",
    "DictResultGuardMiddleware",
    "ErrorWrappingMiddleware",
    "HitlGateMiddleware",
    "IdempotencyMiddleware",
    "LoopGuardrailMiddleware",
    "ProgressMiddleware",
    "hitl_invocation_state",
]
