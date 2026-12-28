"""LLM Router – conversation loop with pluggable LLM providers.

Maintains chat history in SQLite, calls the configured LLM provider
(Anthropic, DeepSeek, or Ollama), and executes tools through the
:class:`AsyncToolRegistry` until the model signals ``end_turn``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from collections import Counter
from typing import TYPE_CHECKING, Any

import aiosqlite
import pydantic

from sky_claw.app.agent.context_manager import ContextManager
from sky_claw.app.agent.historial_valido import emparejar_herramientas
from sky_claw.app.agent.nueva_charla import (
    AVISO_CHARLA_LLENA,
    AVISO_NO_SE_PUDO_BORRAR,
    RESPUESTA_NUEVA_CHARLA,
    es_comando_nueva_charla,
)
from sky_claw.app.agent.plazo_de_aprobacion import (
    HERRAMIENTAS_CON_PREFLIGHT_DEL_BACKEND_EN_EL_ROUND,
    HERRAMIENTAS_QUE_CONSTRUYEN_EL_BASHED_PATCH_EN_EL_ROUND,
    HERRAMIENTAS_QUE_ESPERAN_APROBACION_EN_EL_ROUND,
    PLAZO_APROBACION_EN_ROUND_S,
    PLAZO_CONSTRUCCION_DEL_BASHED_PATCH_EN_ROUND_S,
    PLAZO_PREFLIGHT_DEL_BACKEND_EN_ROUND_S,
)
from sky_claw.app.agent.providers import LLMProvider, create_provider
from sky_claw.app.agent.reasoning_filter import ocultar_razonamiento, quitar_bloques_de_razonamiento
from sky_claw.app.agent.semantic_router import SemanticRouter
from sky_claw.app.agent.token_budget import TokenBudgetManager
from sky_claw.app.agent.token_circuit_breaker import TokenCircuitBreaker
from sky_claw.app.agent.xml_tool_call_parser import extract_tool_calls, has_tool_calls
from sky_claw.app.core.bootstrap_lock import async_bootstrap_lock
from sky_claw.app.core.db_lifecycle import BUSY_TIMEOUT_POR_DEFECTO_MS, convertir_a_wal
from sky_claw.app.core.errors import (
    AgentOrchestrationError,
    SecurityViolationError,
    VaultStorageError,
)
from sky_claw.app.core.models import CircuitBreakerTrippedError
from sky_claw.app.core.schemas import RouteClassification
from sky_claw.app.security.agent_guardrail import detectar_inyeccion_de_prompt
from sky_claw.app.security.loop_guardrail import AgenticLoopGuardrail
from sky_claw.app.security.sanitize import sanear_preservando_identidad, sanitize_for_prompt
from sky_claw.app.security.text_inspector import TextInspector

# S5: detectores stateless (max_chars=16384 -> prefijo de 8192 alineado con
# sanitize.DEFAULT_MAX_LENGTH) compartidos a nivel módulo.
_HISTORY_INSPECTOR = TextInspector()
_TOOL_RESULT_INSPECTOR = TextInspector()
_RAG_INSPECTOR = TextInspector()

if TYPE_CHECKING:
    import aiohttp

    from sky_claw.app.agent.tools_facade import AsyncToolRegistry
    from sky_claw.app.security.agent_guardrail import AgentGuardrail
    from sky_claw.app.security.credential_vault import CredentialVault

logger = logging.getLogger(__name__)

#: Presupuesto de adquisición de la exclusión de bootstrap en el camino
#: standalone (mismo valor que los demás consumidores sin lifecycle).
_TIMEOUT_BOOTSTRAP_S: float = 30.0

_BLOCKED_TOOL_RESULT = json.dumps(
    {
        "success": False,
        "message": "Resultado bloqueado: contenido externo no confiable detectado.",
    },
    ensure_ascii=False,
)


_CLAVES_VEREDICTO_PRIORITARIAS: tuple[str, ...] = (
    "success",
    "status",
    "outcome",
    "outcome_detail",
    "message",
    "error",
    "aviso_historial",
    "profile",
    "return_code",
    "warnings",
    "errors",
    "rolled_back",
    "rollback_vetoed",
    "verification",
    "summary",
    "suggestions",
    "duration_seconds",
)


def _preparar_contexto_rag(raw_context: str) -> str:
    """Inspecciona y sanea el contexto RAG (SEC-02) antes de entregarlo como dato no confiable."""
    if not raw_context:
        return ""
    motivo = detectar_inyeccion_de_prompt(raw_context, inspector=_RAG_INSPECTOR, filename="rag_raw")
    if motivo is not None:
        logger.warning("Contexto RAG omitido por posible prompt injection: %s", motivo)
        return ""
    sanitized = sanitize_for_prompt(raw_context)
    if sanitized != raw_context:
        motivo_saneado = detectar_inyeccion_de_prompt(sanitized, inspector=_RAG_INSPECTOR, filename="rag_sanitized")
        if motivo_saneado is not None:
            logger.warning("Contexto RAG omitido tras saneo por posible prompt injection: %s", motivo_saneado)
            return ""
    return sanitized


def _inyectar_contexto_rag_en_mensajes(
    messages: list[dict[str, Any]],
    injected_context: str,
) -> list[dict[str, Any]]:
    """Adjunta el contexto RAG al último mensaje ``user`` (nunca a ``system_prompt``) sin mutar ``messages``."""
    if not injected_context:
        return messages
    copia = list(messages)
    for idx in range(len(copia) - 1, -1, -1):
        msg = copia[idx]
        if msg.get("role") == "user" and isinstance(msg.get("content"), str):
            copia[idx] = {**msg, "content": f"{injected_context}\n\n{msg['content']}"}
            return copia
    return [{"role": "user", "content": injected_context}, *copia]


def _sanear_e_inspeccionar_valor_json(
    valor: Any,
    *,
    inspector: TextInspector,
    prefijo: str,
) -> tuple[Any, bool]:
    """Recorre valores JSON decodificados: detecta inyecciones y sanea strings antes de reserializar."""
    if isinstance(valor, str):
        if detectar_inyeccion_de_prompt(valor, inspector=inspector, filename=f"{prefijo}_raw") is not None:
            return "", True
        saneado_estricto = sanitize_for_prompt(valor)
        if (
            saneado_estricto != valor
            and detectar_inyeccion_de_prompt(saneado_estricto, inspector=inspector, filename=f"{prefijo}_sanitized")
            is not None
        ):
            return "", True
        return sanear_preservando_identidad(valor), False
    if isinstance(valor, list):
        salida_lista: list[Any] = []
        for item in valor:
            limpio_item, bloqueado = _sanear_e_inspeccionar_valor_json(item, inspector=inspector, prefijo=prefijo)
            if bloqueado:
                return None, True
            salida_lista.append(limpio_item)
        return salida_lista, False
    if isinstance(valor, dict):
        salida_dict: dict[Any, Any] = {}
        for clave, val in valor.items():
            if isinstance(clave, str):
                clave_limpia, bloqueado_clave = _sanear_e_inspeccionar_valor_json(
                    clave, inspector=inspector, prefijo=prefijo
                )
                if bloqueado_clave:
                    return None, True
            else:
                clave_limpia = clave
            val_limpio, bloqueado_val = _sanear_e_inspeccionar_valor_json(val, inspector=inspector, prefijo=prefijo)
            if bloqueado_val:
                return None, True
            salida_dict[clave_limpia] = val_limpio
        return salida_dict, False
    return valor, False


def _prepare_tool_result_for_model(result: str) -> str:
    """Inspecciona y sanea output no confiable antes de reinyectarlo al LLM.

    Para JSON válido recorre strings decodificados (SEC-03), evitando que escapes
    JSON oculten delimitadores como ``\\n\\nHuman:``.
    """
    try:
        parsed = json.loads(result)
    except (json.JSONDecodeError, TypeError):
        motivo = detectar_inyeccion_de_prompt(result, inspector=_TOOL_RESULT_INSPECTOR, filename="tool_result_raw")
        if motivo is not None:
            logger.warning("Resultado de tool bloqueado por posible prompt injection: %s", motivo)
            return _BLOCKED_TOOL_RESULT
        sanitized = sanitize_for_prompt(result)
        if sanitized != result:
            motivo_saneado = detectar_inyeccion_de_prompt(
                sanitized, inspector=_TOOL_RESULT_INSPECTOR, filename="tool_result_sanitized"
            )
            if motivo_saneado is not None:
                logger.warning("Resultado de tool bloqueado tras saneo: %s", motivo_saneado)
                return _BLOCKED_TOOL_RESULT
        return sanitized

    if isinstance(parsed, (dict, list, str)):
        sanitized_obj, bloqueado = _sanear_e_inspeccionar_valor_json(
            parsed, inspector=_TOOL_RESULT_INSPECTOR, prefijo="tool_result"
        )
        if bloqueado:
            logger.warning("Resultado de tool bloqueado por posible prompt injection")
            return _BLOCKED_TOOL_RESULT
        reencoded = json.dumps(sanitized_obj, ensure_ascii=False)
        if (
            detectar_inyeccion_de_prompt(reencoded, inspector=_TOOL_RESULT_INSPECTOR, filename="tool_result_reencoded")
            is not None
        ):
            logger.warning("Resultado de tool bloqueado tras reserialización")
            return _BLOCKED_TOOL_RESULT
        return reencoded
    return result


def _recortar_valor_para_presupuesto(
    out: dict[str, Any],
    clave: str,
    valor: Any,
    presupuesto: int,
) -> None:
    """Agrega *clave* a *out* recortando strings o listas para mantener JSON válido <= *presupuesto*.

    Nunca muta *out* si ni siquiera el marcador mínimo entra en *presupuesto*: así un campo
    posterior (p. ej. ``stderr: ""`` tras un ``stdout`` que ocupó el margen) no desborda el
    dict completo ni dispara el fallback mínimo que perdería ``warnings`` o ``outcome``.
    """
    candidato = {**out, clave: valor}
    if len(json.dumps(candidato, ensure_ascii=False)) <= presupuesto:
        out[clave] = valor
        return
    if isinstance(valor, str):
        sufijo = "..."
        if len(json.dumps({**out, clave: sufijo}, ensure_ascii=False)) > presupuesto:
            return
        # Ajuste binario para cubrir escapes JSON sin salir del presupuesto.
        lo, hi = 0, len(valor)
        mejor = sufijo
        while lo <= hi:
            mid = (lo + hi) // 2
            prueba = {**out, clave: valor[:mid] + sufijo}
            if len(json.dumps(prueba, ensure_ascii=False)) <= presupuesto:
                mejor = valor[:mid] + sufijo
                lo = mid + 1
            else:
                hi = mid - 1
        out[clave] = mejor
        return
    if isinstance(valor, list):
        omitidos_clave = f"{clave}_omitidos"
        base = {**out, clave: [], omitidos_clave: len(valor)} if valor else {**out, clave: []}
        if len(json.dumps(base, ensure_ascii=False)) > presupuesto:
            return
        # Ajuste binario sobre el prefijo de la lista.
        lo, hi = 0, len(valor)
        mejor_len = 0
        while lo <= hi:
            mid = (lo + hi) // 2
            omitidos = len(valor) - mid
            prueba = {**out, clave: valor[:mid]}
            if omitidos:
                prueba[omitidos_clave] = omitidos
            if len(json.dumps(prueba, ensure_ascii=False)) <= presupuesto:
                mejor_len = mid
                lo = mid + 1
            else:
                hi = mid - 1
        omitidos = len(valor) - mejor_len
        out[clave] = valor[:mejor_len]
        if omitidos:
            out[omitidos_clave] = omitidos
        return


def _truncar_resultado_de_tool(result: str) -> str:
    """Acota el resultado de una tool a ``MAX_TOOL_RESULT_CHARS`` conservando JSON válido (SEC-10)."""
    if len(result) > MAX_TOOL_RESULT_CHARS:
        try:
            parsed = json.loads(result)
        except (json.JSONDecodeError, TypeError):
            suffix = "\n\n[... truncated ...]"
            limite = max(0, MAX_TOOL_RESULT_CHARS - len(suffix))
            return result[:limite] + suffix

        if isinstance(parsed, dict):
            out: dict[str, Any] = {"truncated": True}
            # 1. Incorporar primero las claves de veredicto prioritarias.
            for clave in _CLAVES_VEREDICTO_PRIORITARIAS:
                if clave in parsed:
                    _recortar_valor_para_presupuesto(out, clave, parsed[clave], MAX_TOOL_RESULT_CHARS)
            # 2. Incorporar las claves restantes en su orden original.
            vistas = set(_CLAVES_VEREDICTO_PRIORITARIAS)
            for clave, valor in parsed.items():
                if clave in vistas or clave == "truncated":
                    continue
                _recortar_valor_para_presupuesto(out, clave, valor, MAX_TOOL_RESULT_CHARS)
            serializado = json.dumps(out, ensure_ascii=False)
            if len(serializado) <= MAX_TOOL_RESULT_CHARS:
                return serializado
            # Respaldo mínimo si las claves prioritarias por sí solas excedieron el presupuesto.
            minimo: dict[str, Any] = {"truncated": True}
            for clave in ("success", "status", "outcome"):
                if clave in parsed:
                    minimo[clave] = parsed[clave]
            if "message" in parsed:
                minimo["message"] = str(parsed["message"])[:300]
            return json.dumps(minimo, ensure_ascii=False)

        if isinstance(parsed, list):
            lo, hi = 0, len(parsed)
            mejor_json = "[]"
            while lo <= hi:
                mid = (lo + hi) // 2
                candidato = json.dumps(parsed[:mid], ensure_ascii=False)
                if len(candidato) <= MAX_TOOL_RESULT_CHARS:
                    mejor_json = candidato
                    lo = mid + 1
                else:
                    hi = mid - 1
            return mejor_json

        suffix = "\n\n[... truncated ...]"
        limite = max(0, MAX_TOOL_RESULT_CHARS - len(suffix))
        return result[:limite] + suffix
    return result


def _preparar_y_acotar_resultado_de_tool(result: str) -> str:
    """Inspecciona y sanea el texto completo y luego recorta de forma JSON-safe (nativo y XML)."""
    preparado = _prepare_tool_result_for_model(result)
    acotado = _truncar_resultado_de_tool(preparado)
    if (
        acotado != preparado
        and detectar_inyeccion_de_prompt(acotado, inspector=_TOOL_RESULT_INSPECTOR, filename="tool_result_truncated")
        is not None
    ):
        logger.warning("Resultado de tool bloqueado tras recorte")
        return _BLOCKED_TOOL_RESULT
    return acotado


# FASE 1.5.3: Legacy constants kept for backward compatibility with tests.
# Actual budget management is delegated to TokenBudgetManager.
MAX_CONTEXT_MESSAGES = 20
MAX_TOOL_ROUNDS = 10
MAX_XML_TOOL_RETRIES = 3
# Alias legado: el nombre anterior era importable desde este módulo.
MAX_HERMES_RETRIES = MAX_XML_TOOL_RETRIES

#: Cuánto se guarda lo hablado. Al modelo solo van los últimos ``MAX_CONTEXT_MESSAGES``; el resto no lo lee
#: nadie, así que pasado este plazo se borra solo al abrir la base.
DIAS_DE_HISTORIAL = 30

#: ``turno`` de un mensaje que no se guardó porque el usuario ya empezó otra charla. Los ids arrancan en 1, así que
#: con este no se guarda nada (ver ``_save_message``).
_TURNO_SIN_GUARDAR = 0

# FASE 1.5.3: Default tool round timeout
DEFAULT_TOOL_ROUND_TIMEOUT = 120.0


def presupuesto_del_round(tool_name: str) -> float:
    """Tiempo que el round le da a una llamada de tool antes de cancelarla.

    Las tools que esperan la aprobación del operador dentro del round (LOOT, Pandora) suman el plazo de
    esa espera: así aprobar tarde no le recorta tiempo a la corrida. Las dos esperas del router (camino
    nativo y camino XML, hermanos) pasan por acá; un censo por AST lo ancla.
    """
    presupuesto = DEFAULT_TOOL_ROUND_TIMEOUT
    if tool_name in HERRAMIENTAS_QUE_ESPERAN_APROBACION_EN_EL_ROUND:
        presupuesto += PLAZO_APROBACION_EN_ROUND_S
    if tool_name in HERRAMIENTAS_CON_PREFLIGHT_DEL_BACKEND_EN_EL_ROUND:
        # H-6 (#1204): la espera del bridge de MO2 antes de preguntar tampoco le come tiempo a la corrida.
        presupuesto += PLAZO_PREFLIGHT_DEL_BACKEND_EN_ROUND_S
    if tool_name in HERRAMIENTAS_QUE_CONSTRUYEN_EL_BASHED_PATCH_EN_EL_ROUND:
        presupuesto += PLAZO_CONSTRUCCION_DEL_BASHED_PATCH_EN_ROUND_S
    return presupuesto


#: Largo máximo del resultado de una tool que vuelve al modelo. Se recorta POR POSICIÓN: una tool que
#: devuelve JSON tiene que acotarse por debajo de este límite para no llegar roto (ADR 0018).
MAX_TOOL_RESULT_CHARS = 4000

# RND-01: timeout por defecto para la llamada de chat al provider, para no
# colgar ante un provider mudo. Providers con presupuesto propio más largo
# (p. ej. OllamaProvider, inferencia local legítima >120s) lo exponen vía un
# atributo público ``timeout`` que este módulo respeta — ver
# _provider_chat_timeout().
DEFAULT_PROVIDER_CHAT_TIMEOUT = 120.0

_TOOL_LOOP_RESPONSE = (
    "⚠️ Se detectó un bucle repetitivo de herramientas y se detuvo la ejecución. "
    "Solicitá asistencia humana antes de reintentar."
)


def _check_tool_loop(
    guardrail: AgenticLoopGuardrail,
    tool_name: str,
    tool_args: dict[str, Any],
    tools: AsyncToolRegistry | None,
) -> str | None:
    """Registra una acción LLM y devuelve feedback cuando abre el circuito."""
    if tool_name == "xedit_job" and tools is not None and tools.sondeo_xedit_activo(tool_args):
        return None
    try:
        guardrail.register_and_check(tool_name, tool_args)
    except CircuitBreakerTrippedError as exc:
        logger.critical(
            "Bucle de tools LLM detectado en '%s' (%s ocurrencias); conversación detenida.",
            exc.tool_name,
            exc.occurrences,
        )
        return _TOOL_LOOP_RESPONSE
    return None


#: Lo que ve el usuario cuando el chat no tiene proveedor de IA (falta la API key
#: del proveedor configurado). Accionable a propósito: antes caía a Ollama en
#: silencio y el usuario recibía un "Error Critico" sin pista de la causa.
MENSAJE_SIN_PROVEEDOR = (
    "\u26a0\ufe0f No hay un proveedor de IA configurado: falta la API key del proveedor elegido. "
    "Cargala en Ajustes y volvé a escribir; no hace falta reiniciar."
)


def _provider_chat_timeout(provider: LLMProvider) -> float:
    """Presupuesto de tiempo para una llamada ``provider.chat(...)``.

    Usa el atributo público ``timeout`` del provider si lo expone y es mayor
    al default (p. ej. OllamaProvider para inferencia local legítima); si no,
    cae al default conservador RND-01. No se acorta nunca por debajo del
    default: un provider remoto sin timeout propio no debe volverse más lento.
    """
    provider_timeout = getattr(provider, "timeout", None)
    if isinstance(provider_timeout, (int, float)) and provider_timeout > DEFAULT_PROVIDER_CHAT_TIMEOUT:
        return float(provider_timeout)
    return DEFAULT_PROVIDER_CHAT_TIMEOUT


_XML_TOOL_INSTRUCTIONS = (
    "\n\nYou have access to the following tools. To call a tool, respond with a "
    '<tool_call> block containing a JSON object with "name" and "arguments" keys. '
    "Wait for the tool result before continuing. If no tool is needed, reply normally.\n\n"
)


def _format_validation_feedback(tool_name: str, exc: pydantic.ValidationError) -> dict[str, Any]:
    """Convert a Pydantic ValidationError into a structured feedback dict for the LLM.

    TASK-012: When the model emits a ``tool_use`` block with arguments that
    fail strict-mode validation, we surface the per-field errors so the
    model can self-correct on the next turn instead of giving up.
    """
    return {
        "error": "Invalid arguments for tool — please retry with corrected types/values.",
        "tool": tool_name,
        "validation_errors": [
            {
                "field": ".".join(str(p) for p in err.get("loc", ())) or "<root>",
                "issue": err.get("msg", ""),
                "input": err.get("input"),
            }
            for err in exc.errors()
        ],
        "instruction": (
            "Re-emit the tool_use block respecting the input_schema field types, "
            "constraints (min/max length, regex pattern, gt/lt) and required fields."
        ),
    }


# BUG-002 FIX: Función de validación de API keys
def _is_valid_api_key(key: str | None) -> bool:
    """Valida que una API key sea válida y no un placeholder.

    BUG-002 FIX: Previene el uso de API keys placeholder o inválidas.

    Args:
        key: API key a validar

    Returns:
        True si la key parece válida, False si es placeholder o inválida
    """
    if not key or not isinstance(key, str):
        return False
    stripped = key.strip()
    if not stripped or len(stripped) < 8:
        return False
    # Placeholders comunes que deben ser rechazados
    placeholders = {
        "your_api_key_here",
        "insert_your_key",
        "xxx",
        "sk-xxx",
        "sk-...",
        "your-api-key",
        "change_me",
        "api_key_here",
        "paste_your_key",
        "sk-test",
        "sk-placeholder",
        "sk-your-key-here",
    }
    if len(set(stripped)) <= 2:
        return False
    return stripped.lower() not in placeholders


_HISTORY_SCHEMA = """\
CREATE TABLE IF NOT EXISTS chat_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id     TEXT    NOT NULL,
    role        TEXT    NOT NULL,
    content     TEXT    NOT NULL,
    timestamp   REAL    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_history_chat_id
    ON chat_history (chat_id, id);
"""


class LLMRouter:
    """Conversation router backed by a pluggable LLM provider.

    Args:
        provider: LLM provider instance (Anthropic, DeepSeek, Ollama).
        tool_registry: Async tool registry for tool execution.
        db_path: Path to the SQLite database for chat history.
        model: Model identifier override (provider-specific).
        system_prompt: Optional system prompt prepended to every request.
        max_context: Maximum messages sent per API request (sliding window).
        api_key: Deprecated — use ``provider`` instead.  Kept for
            backwards compatibility with existing call-sites.
    """

    _conexion_en_custodia: aiosqlite.Connection | None = None

    def __init__(
        self,
        provider: LLMProvider | None = None,
        tool_registry: AsyncToolRegistry | None = None,
        db_path: str = "",
        model: str = "",
        system_prompt: str = "",
        max_context: int = MAX_CONTEXT_MESSAGES,
        *,
        # Legacy parameter — ignored when ``provider`` is given.
        api_key: str = "",
        registry_db: str = "mod_registry.db",
        mo2_profile: str = "",
        vault: CredentialVault | None = None,
        gateway: Any | None = None,
        guardrail: AgentGuardrail | None = None,
        lifecycle=None,  # DatabaseLifecycleManager | None — evita import circular en runtime
        xml_tool_calling: bool | None = None,
        hermes_mode: bool | None = None,
        arrancar_sin_proveedor: bool = False,
    ) -> None:
        # arrancar_sin_proveedor: el arranque de la app (AppContext) prefiere un
        # router vivo sin proveedor —el chat avisa que falta la API key y el
        # hot-swap lo recupera— antes que caer a un proveedor que el usuario no
        # eligió o tumbar el arranque. Solo con api_key vacía: una key inválida
        # sigue siendo un error (BUG-002).
        if provider is None and not vault and not (arrancar_sin_proveedor and not api_key):
            # BUG-002 FIX: Validar API key antes de instanciar provider
            if not _is_valid_api_key(api_key):
                raise ValueError(
                    "Se requiere provider, vault, o api_key válido para inicializar LLMRouter. "
                    "Complete la configuración inicial. "
                    "La API key proporcionada está vacía, es muy corta, o es un placeholder."
                )
            # Legacy fallback pattern, removed 'os.environ' dependency per SRE directives.
            from sky_claw.app.agent.providers import DeepSeekProvider

            # Instantiating locally if api_key passed directly, otherwise vault is required
            provider = DeepSeekProvider(api_key)

        self._provider = provider
        self._vault = vault
        self._provider_lock = asyncio.Lock()
        self._tools = tool_registry
        self._db_path = db_path
        self._model = model
        self._system_prompt = system_prompt
        self._max_context = max_context
        self._lifecycle = lifecycle  # DatabaseLifecycleManager | None (M-01.1 DI)
        self._owns_conn: bool = False  # True when we opened the connection directly (no lifecycle)
        self._conn: aiosqlite.Connection | None = None
        self._conexion_en_custodia: aiosqlite.Connection | None = None
        # R-2: serializa el acceso a la conexión de historial. Sin él, un close()
        # en shutdown podía nular self._conn entre el execute() y el commit() de
        # _save_message (o cerrar la conexión durante un _load_context en vuelo),
        # produciendo AttributeError / uso de conexión cerrada.
        self._conn_lock: asyncio.Lock = asyncio.Lock()

        # Standard 2026 Orchestration Layers
        self._semantic_router = SemanticRouter()
        self._context_manager = ContextManager(registry_db, mo2_profile)
        self._gateway = gateway
        self._guardrail = guardrail
        if hermes_mode is not None:
            if xml_tool_calling is not None and xml_tool_calling != hermes_mode:
                raise ValueError("xml_tool_calling and hermes_mode cannot disagree")
            xml_tool_calling = hermes_mode
        if xml_tool_calling is None:
            xml_tool_calling = False
        self._xml_tool_calling = xml_tool_calling
        if xml_tool_calling and tool_registry is None:
            raise ValueError("xml_tool_calling=True requires a tool_registry")

        # FASE 1.5.3: Token budget management and circuit breaker
        self._token_budget = TokenBudgetManager()
        self._circuit_breaker = TokenCircuitBreaker()

        # PR-F (RUF006): mantener referencias fuertes a las tasks de
        # progress_callback fire-and-forget. Sin esto, asyncio.create_task
        # puede ser GC-recolectado mientras esta pendiente ("Task was
        # destroyed but it is pending") y las excepciones del callback
        # desaparecen silenciosamente — mismo patron del bug T1-01 en
        # ws_daemon que arreglamos.
        self._pending_telemetry: set[asyncio.Task[None]] = set()
        #: Pedidos de charla nueva, numerados por charla, y el último que de verdad borró. Un mensaje es de la
        #: charla anterior si se borró por un pedido posterior a él; un borrado que falló no cambia nada.
        self._charlas_pedidas: Counter[str] = Counter()
        self._charlas_borradas: Counter[str] = Counter()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def _spawn_telemetry_task(self, coro: Any) -> None:
        """Fire-and-forget helper que mantiene referencia fuerte a la task.

        PR-F (RUF006 enforcement): los progress_callbacks son telemetry
        async; no queremos await-earlos en el hot path del LLM. Pero
        ``asyncio.create_task`` sin guardar referencia permite GC silencioso
        de la task pendiente. Este helper:
          1. Agrega la task al set ``_pending_telemetry``.
          2. ``add_done_callback`` la quita del set y loggea excepciones.

        Mismo patron que ``ws_daemon._pending_dispatch`` (T1-01 fix).
        """
        task = asyncio.create_task(coro, name="telemetry-progress")
        self._pending_telemetry.add(task)

        def _on_done(t: asyncio.Task[Any]) -> None:
            self._pending_telemetry.discard(t)
            if t.cancelled():
                return
            exc = t.exception()
            if exc is not None:
                logger.error("Telemetry callback failed: %s", exc, exc_info=(type(exc), exc, exc.__traceback__))

        task.add_done_callback(_on_done)

    async def open(self) -> None:
        """Open the history database and ensure schema exists.

        M-01.1: If a DatabaseLifecycleManager was injected, the connection is
        requested from it (WAL recovery + hardened pragmas already applied).
        Otherwise falls back to a direct ``aiosqlite.connect`` (pre-M-01).

        PR-1b2a: con lifecycle, el ``executescript`` del schema corre DENTRO de
        ``operation()`` (admisión + lock del path + conexión vigente): un
        ``shutdown_all()`` concurrente espera a que el DDL termine en vez de
        cerrar la conexión debajo de él. Orden de locks de la familia:
        ``_conn_lock`` → boundary del path (nunca al revés). Fix #473
        (sentinel): ``self._conn`` se asigna DESPUÉS del DDL exitoso (dentro
        del boundary): un fallo del schema no deja un sentinel de apertura que
        convierta el reintento en no-op. #474: la rama standalone sigue la misma
        regla (local + cierre ante ``BaseException``).
        """
        async with self._conn_lock:
            if self._conexion_en_custodia is not None:
                raise RuntimeError(
                    f"LLMRouter({self._db_path}) conserva una conexión propia sin cierre "
                    "confirmado bajo custodia; ejecutar close() antes de reabrir"
                )
            if self._conn is not None:
                return
            if self._lifecycle is not None:
                # D2: el ``executescript`` del schema es DDL y compite
                # CROSS-PROCESS. ``operation()`` sólo serializa dentro de este
                # intérprete (``asyncio.Lock`` por path), así que dos procesos
                # podían ejecutar el DDL a la vez y dejar el schema a medias.
                # ``bootstrap_operation`` añade la exclusión de bootstrap por
                # recurso, con el MISMO orden ya declarado:
                #   _conn_lock → path (write lock) → bootstrap
                # No se envuelve en un ``async_bootstrap_lock`` propio: sería una
                # adquisición anidada sobre el mismo recurso (deadlock, no espera).
                #
                # D-R1-01: la publicación va FUERA del cuerpo y las dos
                # asignaciones juntas. Publicar como última línea del cuerpo —con
                # ``_owns_conn`` escrito ANTES del bloque— dejaba, ante una
                # liberación fallida, ``_conn`` publicado y ``_owns_conn``
                # decidido en otro instante del ciclo: ``close()`` tenía que
                # inferir si debía cerrar una conexión del lifecycle. Juntas y
                # después del cuerpo: publicado ⇒ ``_owns_conn is False`` en el
                # mismo acto, y un cuerpo fallido no publica nada.
                async with self._lifecycle.bootstrap_operation(self._db_path) as conn:
                    await conn.executescript(_HISTORY_SCHEMA)
                self._conn = conn
                self._owns_conn = False
            else:
                # #474 / D-R1-03 / F01: rama standalone con conexión propia.
                # La exclusión cubre connect + WAL + schema; un fallo interno
                # cierra antes de soltar la exclusión y un fallo al salir
                # (``__aexit__``) cierra en el manejador exterior. Si el cierre
                # no se confirma, se retiene custodia recuperable y se falla
                # cerrado.
                conn_standalone: aiosqlite.Connection | None = None
                cierre_interno_intentado = False
                try:
                    async with async_bootstrap_lock(self._db_path, timeout=_TIMEOUT_BOOTSTRAP_S):
                        conn_standalone = await aiosqlite.connect(self._db_path)
                        try:
                            await convertir_a_wal(conn_standalone, busy_timeout_ms=BUSY_TIMEOUT_POR_DEFECTO_MS)
                            await conn_standalone.executescript(_HISTORY_SCHEMA)
                        except BaseException as interno:
                            cierre_interno_intentado = True
                            conexion_fallida, conn_standalone = conn_standalone, None
                            await self._descartar_conexion_propia(conexion_fallida, interno)
                            raise
                except BaseException as exc:
                    if conn_standalone is not None and not cierre_interno_intentado:
                        conexion_fallida, conn_standalone = conn_standalone, None
                        await self._descartar_conexion_propia(conexion_fallida, exc)
                    raise
                assert conn_standalone is not None
                self._owns_conn = True
                self._conn = conn_standalone

        await self._borrar_historial_vencido()

    async def _descartar_conexion_propia(
        self,
        conn: aiosqlite.Connection,
        primaria: BaseException,
    ) -> None:
        """Cierra la conexión propia bajo blindaje y retiene custodia si el cierre falla."""
        tarea = asyncio.ensure_future(conn.close())
        cancelacion_externa: asyncio.CancelledError | None = None
        actual = asyncio.current_task()

        while not tarea.done():
            try:
                await asyncio.shield(tarea)
            except asyncio.CancelledError as err:
                if cancelacion_externa is None and actual is not None and actual.cancelling() > 0:
                    cancelacion_externa = err
            except BaseException:
                if tarea.done():
                    break
                raise

        error_cierre = tarea.exception() if not tarea.cancelled() else asyncio.CancelledError()
        if error_cierre is not None:
            self._conexion_en_custodia = conn
            nota = (
                "limpieza incompleta: el cierre de la conexión propia falló con "
                f"{type(error_cierre).__name__}: {error_cierre}"
            )
            logger.error("LLMRouter: %s", nota, exc_info=error_cierre)
            with contextlib.suppress(BaseException):
                primaria.add_note(nota)

        if cancelacion_externa is not None and not isinstance(primaria, asyncio.CancelledError):
            raise cancelacion_externa from primaria

    async def close(self) -> None:
        """Close the history database (lifecycle-owned connections stay open)."""
        # R-2: bajo el lock, para no cerrar la conexión mientras _save_message /
        # _load_context la están usando.
        async with self._conn_lock:
            if self._conn is not None:
                if self._owns_conn:
                    conn = self._conn
                    self._conn = None
                    self._owns_conn = False
                    try:
                        await conn.close()
                    except BaseException:
                        self._conexion_en_custodia = conn
                        raise
                else:
                    # Si el lifecycle es externo, el propietario cierra en shutdown_all().
                    self._conn = None
            if self._conexion_en_custodia is not None:
                pendiente = self._conexion_en_custodia
                await pendiente.close()
                self._conexion_en_custodia = None

    # ------------------------------------------------------------------
    # LLM Hot-Swapping Factory Pattern (SRE Phase 1)
    # ------------------------------------------------------------------

    async def set_provider(self, provider: Any) -> None:
        """Intercambia el provider ya construido en caliente, bajo lock.

        Seam público del hot-swap: quien arma el provider (``AppContext``,
        vault, tests) hace el intercambio atómico sin tocar ``_provider``
        directamente. ``chat`` toma un *snapshot* de ``_provider`` bajo el mismo
        lock y hace la llamada HTTP fuera de él: una query en vuelo termina
        contra su snapshot (el provider anterior no se cierra) y el swap solo
        afecta a las consultas siguientes — sin serializar las llamadas LLM.
        """
        async with self._provider_lock:
            self._provider = provider

    async def complete_simple(
        self,
        system_prompt: str,
        user_prompt: str,
        session: aiohttp.ClientSession,
    ) -> str:
        """Completion one-shot: sin historial, sin tools, sin persistencia.

        Seam para consumidores que necesitan UNA respuesta de texto del
        provider activo (p. ej. el ``PatchAdvisorLLM`` de Fase 1 AI-assisted)
        sin arrastrar el loop de tool-use ni la historia de chat. Respeta la
        misma disciplina que ``chat``: snapshot del provider bajo lock
        (hot-swap seguro), llamada HTTP fuera del lock, timeout provider-aware
        (RND-01).

        Raises:
            RuntimeError: Si no hay provider activo — el caller decide su
                fail-closed (el advisor degrada a manual_only).
            TimeoutError: Si el provider no responde dentro del presupuesto.
        """
        async with self._provider_lock:
            provider_snapshot = self._provider
        if provider_snapshot is None:
            raise RuntimeError("SISTEMA: LLM Provider nulo. Iniciar Hot-Swap o configurar API Key primaria.")

        chat_kwargs: dict[str, Any] = {
            "messages": [{"role": "user", "content": user_prompt}],
            "tools": [],
            "session": session,
            "gateway": self._gateway,
            "system_prompt": system_prompt,
        }
        if self._model:
            chat_kwargs["model"] = self._model
        response_data = await asyncio.wait_for(
            provider_snapshot.chat(**chat_kwargs),
            timeout=_provider_chat_timeout(provider_snapshot),
        )
        if not isinstance(response_data, dict):
            raise RuntimeError("El proveedor de IA no devolvió datos.")
        blocks = response_data.get("content", [])
        texts = [
            str(block.get("text", "")) for block in blocks if isinstance(block, dict) and block.get("type") == "text"
        ]
        return "\n".join(text for text in texts if text)

    async def reload_provider(self, new_provider_name: str) -> bool:
        """Cambia el LLM subyacente en caliente extrayendo llaves Zero-Trust del Vault."""
        logger.info(f"🔄 Iniciando secuencia de Hot-Swap hacia [{new_provider_name}]...")
        if not self._vault:
            logger.error("RCA: Bóveda criptográfica (Vault) no asginada. Fallo de Hot-Swap.")
            return False

        # Las llaves deben guardarse en la Bóveda como '{provider}_api_key'
        try:
            api_key = await self._vault.get_secret(f"{new_provider_name}_api_key")
        except VaultStorageError:
            logger.exception(
                "RCA: Vault storage failure during Hot-Swap for %s. Transient fault — retry recommended.",
                new_provider_name,
            )
            return False
        if not api_key:
            logger.error(f"RCA: Clave maestra no hallada en SQLite WAL para {new_provider_name}.")
            return False

        async with self._provider_lock:
            # Fábrica estática instanciada de providers.py - Inyección de dependencia
            try:
                self._provider = create_provider(provider_name=new_provider_name, api_key=api_key)
                logger.info(f"🚀 Hot-Swap finalizado: LLM Router ahora utilizando {type(self._provider).__name__}.")
                return True
            except Exception as e:
                logger.error(f"RCA Crítico: El patrón de fábrica devolvió un Provider defectuoso: {e}")
                return False

    # ------------------------------------------------------------------
    # Public entry-point
    # ------------------------------------------------------------------

    async def chat(
        self,
        user_message: str,
        session: aiohttp.ClientSession,
        chat_id: str | None = None,
        *,
        metadata: dict | None = None,
        progress_callback: Any | None = None,
    ) -> str:
        """Send a user message and return the final assistant text.

        Handles the full tool-use loop: call the provider, execute any
        requested tools, re-send with ``tool_result``, repeat until
        the model returns ``stop_reason == "end_turn"``.

        Args:
            user_message: The user's input text.
            session: An ``aiohttp.ClientSession`` for HTTP calls.
            chat_id: Optional conversation identifier.

        Returns:
            The assistant's final text response.
        """
        if not chat_id:
            raise ValueError(
                "Strict session handling enforced. chat_id cannot be null. "
                "The integration layer must explicitly initialize the session context."
            )

        # Antes que nada: no necesita proveedor ni modelo, y tiene que andar justo cuando la charla no puede seguir.
        if es_comando_nueva_charla(user_message):
            try:
                await self.nueva_charla(chat_id)
            except aiosqlite.Error:
                logger.exception("No se pudo borrar la charla anterior")
                return AVISO_NO_SE_PUDO_BORRAR
            return RESPUESTA_NUEVA_CHARLA
        charla = self._charlas_pedidas[chat_id]

        # Sin proveedor (falta la API key) no hay nada que hacer: avisar claro y
        # NO guardar el mensaje, para que el historial no quede con turnos sin
        # respuesta. El hot-swap (set_provider) lo recupera sin reiniciar.
        # complete_simple conserva su RuntimeError: el advisor degrada con él.
        async with self._provider_lock:
            sin_proveedor = self._provider is None
        if sin_proveedor:
            return MENSAJE_SIN_PROVEEDOR

        # 1. Semantic Routing con RouteClassification (LCEL Integration)
        routing_data = {"payload": {"text": user_message}, "metadata": metadata or {}}
        routed = self._semantic_router.route(routing_data)

        # Convertir a RouteClassification schema para validación
        route_classification = RouteClassification(
            intent=routed.get("intent", "CHAT_GENERAL"),
            confidence=routed.get("confidence", 0.7),
            target_agent=routed.get("target_agent"),
            tool_name=routed.get("tool_name"),
            parameters=routed.get("parameters", {}),
            requires_context=routed.get("intent") in ["CONSULTA_MODDING", "RAG_CONSULTA"],
            metadata=metadata or {},
        )

        logger.info(
            f"🎯 RouteClassification: intent={route_classification.intent}, confidence={route_classification.confidence}"
        )

        # Branch: Contextual Modding Query (RAG) usando LCEL
        injected_context = ""
        if route_classification.intent == "CONSULTA_MODDING":
            if progress_callback:
                self._spawn_telemetry_task(progress_callback("searching_registry", 20))
            injected_context = await self._context_manager.build_prompt_context(user_message)
            # SEC-02: inspeccionar y sanear RAG con el detector unificado; se inyecta en
            # el turno user (nunca en system_prompt) para respetar PromptArmor.
            injected_context = _preparar_contexto_rag(injected_context)

        # Input gate — guardrail (Titan v7.0) or legacy sanitize_for_prompt
        if self._guardrail:
            try:
                user_message = await self._guardrail.before_model_callback(user_message)
            except SecurityViolationError as exc:
                logger.warning("Guardrail blocked input: %s", exc)
                return (
                    "\u26a0\ufe0f Tu mensaje fue bloqueado por una pol\u00edtica de seguridad. Por favor reformulalo."
                )
            except AgentOrchestrationError as exc:
                logger.error("Orchestration error on input: %s", exc)
                return "\u26a0\ufe0f Error de orquestaci\u00f3n en la entrada."
        else:
            user_message = sanitize_for_prompt(user_message)

        turno = await self._save_message(chat_id, "user", user_message, charla=charla)
        messages = await self._load_context(chat_id)
        # El usuario empezó otra charla mientras este mensaje se preparaba, se guardaba o se leía el contexto: se le
        # contesta solo por lo que preguntó y no se guarda nada en la nueva.
        if self._charlas_borradas[chat_id] > charla:
            turno = _TURNO_SIN_GUARDAR
            messages = self._a_mensajes([("user", user_message)], chat_id)

        tool_schemas = self._tools.tool_schemas() if self._tools else []
        # F1a: el historial pertenece a ESTA ejecución de chat. Mantenerlo local
        # evita mezclar conversaciones concurrentes y rearma el circuito cuando
        # un nuevo mensaje humano inicia otra ejecución.
        tool_loop_guardrail = AgenticLoopGuardrail(max_repeats=3, window_size=6)
        consecutive_errors = 0
        # TASK-012: separate counters so a stream of malformed XML from the
        # model does not exhaust the budget reserved for legitimate execution
        # retries (and vice versa).
        xml_tool_parse_error_count = 0
        xml_tool_exec_error_count = 0

        for _round in range(MAX_TOOL_ROUNDS):
            try:
                # ── FASE 1.5.3: Pre-call budget check ──────────────────────
                # Handles context growth from accumulated tool results.
                budget_verdict = self._token_budget.check_budget(messages)
                if budget_verdict.action == "reject":
                    logger.warning(
                        "TokenBudget: context rejected at %.1f%% utilization (%d/%d tokens)",
                        budget_verdict.utilization_pct,
                        budget_verdict.current_tokens,
                        budget_verdict.max_tokens,
                    )
                    return AVISO_CHARLA_LLENA
                if budget_verdict.action == "truncate":
                    messages = self._token_budget.truncate_older_messages(messages)
                    logger.info("TokenBudget: truncated context to fit budget")
                elif budget_verdict.action == "summarize":
                    messages = self._token_budget.summarize_older_messages(messages)
                    logger.info("TokenBudget: summarized older context")

                # Último paso que toca ``messages`` antes de enviar: cualquier recorte de
                # arriba (carga, ventana, presupuesto) pudo separar una llamada de su resultado.
                messages = emparejar_herramientas(messages)

                # Re-estimate after potential summarization/truncation.
                # SEC-02: el contexto RAG viaja en request_messages (rol user), nunca en
                # system_prompt. El circuit-breaker cuenta ambos para evitar bypass de presupuesto.
                effective_system = self._system_prompt
                request_messages = _inyectar_contexto_rag_en_mensajes(messages, injected_context)
                effective_tools = tool_schemas
                if self._xml_tool_calling and self._tools:
                    effective_system = effective_system + _XML_TOOL_INSTRUCTIONS + self._tools.xml_tool_prompt_block()
                    effective_tools = []

                system_tokens = self._token_budget.estimate_tokens(effective_system)
                pre_call_tokens = self._token_budget._estimate_messages_tokens(request_messages) + system_tokens

                # Validar integridad y tomar snapshot del provider ANTES de check_request:
                # así ni un rechazo de integridad ni provider=None consumen la sonda HALF_OPEN.
                if self._guardrail:
                    try:
                        await self._guardrail.validate_messages_integrity(
                            [{"role": "system", "content": effective_system}, *request_messages]
                        )
                    except SecurityViolationError as exc:
                        logger.warning("Guardrail blocked prompt integrity violation: %s", exc)
                        return "\u26a0\ufe0f La solicitud fue bloqueada por una pol\u00edtica de seguridad."

                # C1: snapshot del provider bajo lock (hot-swap seguro) + llamada
                # HTTP FUERA del lock. Retener el lock durante los 120s de la
                # llamada serializaba TODAS las consultas LLM concurrentes y
                # bloqueaba cualquier hot-swap en vuelo. Como ni set_provider ni
                # reload_provider cierran el provider anterior, una query en vuelo
                # termina de forma segura contra su snapshot aunque ocurra un swap
                # en paralelo (el swap solo afecta a las consultas siguientes).
                # RND-01: timeout para no colgar ante un provider mudo. Provider-
                # aware (ver _provider_chat_timeout): un provider con presupuesto
                # propio mayor al default (p. ej. OllamaProvider, inferencia
                # local legítima >120s) no queda cortado artificialmente acá.
                async with self._provider_lock:
                    provider_snapshot = self._provider
                if provider_snapshot is None:
                    raise RuntimeError("SISTEMA: LLM Provider nulo. Iniciar Hot-Swap o configurar API Key primaria.")

                # ── FASE 1.5.3: Circuit breaker pre-check ──────────────────
                if not self._circuit_breaker.check_request(pre_call_tokens):
                    logger.warning(
                        "TokenCircuitBreaker: request rejected (state=%s, est=%d tokens incl. system)",
                        self._circuit_breaker.state,
                        pre_call_tokens,
                    )
                    return (
                        "\u26a0\ufe0f Circuit breaker activado \u2014 consumo de tokens excesivo. Espera y reintenta."
                    )

                chat_kwargs = {
                    "messages": request_messages,
                    "tools": effective_tools,
                    "session": session,
                    "gateway": self._gateway,
                    "system_prompt": effective_system,
                }
                if self._model:
                    chat_kwargs["model"] = self._model
                try:
                    response_data = await asyncio.wait_for(
                        provider_snapshot.chat(**chat_kwargs),
                        timeout=_provider_chat_timeout(provider_snapshot),
                    )
                except BaseException:
                    # H-3: la llamada consumió el probe de HALF_OPEN (check_request
                    # arriba). Si falla (TimeoutError u otra excepción), record_response
                    # nunca corre y el breaker quedaría atascado en HALF_OPEN rechazando
                    # todo. record_failure lo devuelve a OPEN para re-armar el recovery.
                    self._circuit_breaker.record_failure()
                    raise

                if response_data is None or not isinstance(response_data, dict):
                    return "Error: El proveedor de IA no devolvió datos."

                stop_reason = response_data.get("stop_reason", "end_turn")
                content_blocks: list[dict[str, Any]] = response_data.get("content", [])

                # Una llamada sin id se ejecuta igual (L-2): se le pone uno antes de guardarla
                # para que su resultado se pueda emparejar y el modelo no la repita.
                for block in content_blocks:
                    if block.get("type") == "tool_use" and not block.get("id"):
                        block["id"] = uuid.uuid4().hex

                # ── FASE 1.5.3: Record token usage after LLM response ──────
                response_tokens = self._token_budget.estimate_tokens(json.dumps(content_blocks, default=str))
                self._token_budget.record_usage(pre_call_tokens + response_tokens)
                self._circuit_breaker.record_response(pre_call_tokens + response_tokens)

                await self._save_message(chat_id, "assistant", json.dumps(content_blocks), turno=turno)
                messages.append({"role": "assistant", "content": content_blocks})

                # ── Modo de tool calling XML: detectar etiquetas <tool_call> en texto ─
                if self._xml_tool_calling:
                    full_text = "\n".join(
                        block.get("text", "") for block in content_blocks if block.get("type") == "text"
                    )
                    # Una <tool_call> escrita dentro del razonamiento no es una orden: el parser solo ve el
                    # texto visible (fail-closed). El guardrail de salida y la respuesta siguen usando ``full_text``.
                    texto_visible = quitar_bloques_de_razonamiento(full_text)
                    if has_tool_calls(texto_visible):
                        try:
                            calls = extract_tool_calls(texto_visible)
                        except ValueError as exc:
                            xml_tool_parse_error_count += 1
                            if xml_tool_parse_error_count >= MAX_XML_TOOL_RETRIES:
                                return "Error: max self-healing retries exceeded (parse error)."
                            # role="user" — XML mode has no native tool_call_id contract
                            messages.append(
                                {
                                    "role": "user",
                                    "content": sanitize_for_prompt(f"[Tool Error] Error parsing tool call: {exc}"),
                                }
                            )
                            continue
                        # Successful parse resets the parse-error budget so the
                        # next malformed block gets a fresh allowance.
                        xml_tool_parse_error_count = 0
                        for call in calls:
                            tool_name_h = call["name"]
                            tool_args_h = call["arguments"]
                            loop_response = _check_tool_loop(tool_loop_guardrail, tool_name_h, tool_args_h, self._tools)
                            if loop_response is not None:
                                return loop_response
                            try:
                                result_str_h = await asyncio.wait_for(
                                    self._tools.execute(tool_name_h, tool_args_h),
                                    timeout=presupuesto_del_round(tool_name_h),
                                )
                                xml_tool_exec_error_count = 0
                            except (asyncio.CancelledError, KeyboardInterrupt):
                                raise
                            except pydantic.ValidationError as ve:
                                xml_tool_exec_error_count += 1
                                if xml_tool_exec_error_count >= MAX_XML_TOOL_RETRIES:
                                    return "Error: max self-healing retries exceeded (execution error)."
                                feedback = _format_validation_feedback(tool_name_h, ve)
                                error_content = sanitize_for_prompt(
                                    f"[Tool Error] {json.dumps(feedback, ensure_ascii=False, default=str)}"
                                )
                                await self._save_message(chat_id, "user", error_content, turno=turno)
                                messages.append({"role": "user", "content": error_content})
                                continue
                            except (KeyError, ValueError, TypeError, RuntimeError, OSError) as exc:
                                xml_tool_exec_error_count += 1
                                if xml_tool_exec_error_count >= MAX_XML_TOOL_RETRIES:
                                    return "Error: max self-healing retries exceeded (execution error)."
                                error_content = sanitize_for_prompt(
                                    f"[Tool Error] Error executing {tool_name_h}: {exc}"
                                )
                                await self._save_message(chat_id, "user", error_content, turno=turno)
                                messages.append({"role": "user", "content": error_content})
                                continue  # give every call its own error response; don't drop the rest
                            tool_content = f"[Tool Result] {_preparar_y_acotar_resultado_de_tool(result_str_h)}"
                            await self._save_message(chat_id, "user", tool_content, turno=turno)
                            messages.append({"role": "user", "content": tool_content})
                        messages = messages[-self._max_context :]
                        continue
                    else:
                        xml_tool_parse_error_count = 0
                        xml_tool_exec_error_count = 0
                        # Puerta de salida: aplicar el mismo guardrail que en la ruta nativa.
                        # Inspecciona el texto crudo; el recorte va sobre el texto visible
                        # (ver la ruta nativa). El historial ya guardó la salida original.
                        if self._guardrail:
                            try:
                                await self._guardrail.after_model_callback(full_text)
                            except SecurityViolationError as exc:
                                logger.warning("Guardrail blocked XML tool-calling output: %s", exc)
                                return "\u26a0\ufe0f La respuesta fue bloqueada por una pol\u00edtica de seguridad."
                            except AgentOrchestrationError as exc:
                                logger.error("Schema violation in XML tool-calling output: %s", exc)
                                return "\u26a0\ufe0f La respuesta del modelo no cumple el esquema esperado."
                        return self._texto_para_mostrar(full_text)
                # ── end XML tool-calling branch ─────────────────────────────────────

                if stop_reason != "tool_use":
                    text_parts = [block.get("text", "") for block in content_blocks if block.get("type") == "text"]
                    final_text = "\n".join(text_parts)

                    # Output gate — guardrail (Titan v7.0). Inspecciona el texto crudo:
                    # el razonamiento no se le puede esconder a la puerta de seguridad.
                    # El recorte a ``max_output_length`` va sobre el texto visible, ya sin
                    # razonamiento; recortar el crudo dejaría un bloque abierto y un
                    # razonamiento largo se comería la respuesta. El historial ya guardó
                    # la salida original del modelo.
                    if self._guardrail:
                        try:
                            await self._guardrail.after_model_callback(final_text)
                        except SecurityViolationError as exc:
                            logger.warning("Guardrail blocked output: %s", exc)
                            return "\u26a0\ufe0f La respuesta fue bloqueada por una pol\u00edtica de seguridad."
                        except AgentOrchestrationError as exc:
                            logger.error("Schema violation in output: %s", exc)
                            return "\u26a0\ufe0f La respuesta del modelo no cumple el esquema esperado."

                    return self._texto_para_mostrar(final_text)

                # Execute requested tools con integración LCEL.
                tool_results: list[dict[str, Any]] = []
                for block in content_blocks:
                    if block.get("type") != "tool_use":
                        continue
                    # L-2: acceso defensivo. Antes block["id"]/block["name"] con
                    # subscript FUERA del try lanzaba KeyError ante un tool_use
                    # malformado (response truncada/bug de API/MITM), que caía al
                    # except externo y abortaba el round de chat ENTERO (otros
                    # tool_use válidos nunca se ejecutaban). Ahora se aísla por bloque.
                    tool_id: str = block.get("id") or uuid.uuid4().hex
                    tool_name = block.get("name", "")
                    tool_input: dict[str, Any] = block.get("input", {})
                    if not tool_name:
                        logger.warning("tool_use block sin 'name' (id=%s); se ignora ese bloque", tool_id)
                        tool_results.append(
                            {
                                "type": "tool_result",
                                "tool_use_id": tool_id,
                                "content": sanitize_for_prompt("[Tool Error] tool_use block sin 'name'."),
                            }
                        )
                        continue

                    loop_response = _check_tool_loop(tool_loop_guardrail, tool_name, tool_input, self._tools)
                    if loop_response is not None:
                        return loop_response

                    try:
                        # Ejecutar herramienta con compatibilidad AsyncToolRegistry
                        result_str = await asyncio.wait_for(
                            self._tools.execute(tool_name, tool_input),
                            timeout=presupuesto_del_round(tool_name),
                        )
                        consecutive_errors = 0
                        if progress_callback:
                            self._spawn_telemetry_task(progress_callback(f"executed_{tool_name}", 100))
                    except pydantic.ValidationError as ve:
                        # TASK-012: hallucinated arguments — return structured
                        # feedback so the model can self-correct on the next round.
                        # MUST come before the ValueError branch since
                        # ``pydantic.ValidationError`` subclasses ``ValueError``.
                        consecutive_errors += 1
                        backoff = min(2**consecutive_errors, 16)
                        logger.warning(
                            "Tool argument validation failed for %s (%d errors, attempt %d). Backing off %ds...",
                            tool_name,
                            len(ve.errors()),
                            consecutive_errors,
                            backoff,
                        )
                        await asyncio.sleep(backoff)
                        feedback = _format_validation_feedback(tool_name, ve)
                        result_str = json.dumps(feedback, ensure_ascii=False, default=str)
                    except (
                        KeyError,
                        ValueError,
                        TypeError,
                        RuntimeError,
                        OSError,
                    ) as exc:
                        # Broadened exception handling for system/runtime errors (xEdit/LOOT zombies)
                        consecutive_errors += 1
                        backoff = min(2**consecutive_errors, 16)
                        logger.warning(
                            "Tool execution error (%s): %s (attempt %d). Backing off %ds...",
                            type(exc).__name__,
                            exc,
                            consecutive_errors,
                            backoff,
                        )
                        await asyncio.sleep(backoff)

                        feedback = {
                            "error": "Critical tool execution failure.",
                            "exception_type": type(exc).__name__,
                            "details": sanitize_for_prompt(str(exc)),
                            "instruction": "Verify that requirements are met and that external processes (LOOT/xEdit) are not blocked.",
                        }
                        result_str = json.dumps(feedback)

                    # TASK-013 P0 / SEC-03 / SEC-10: inspeccionar, sanear (JSON
                    # decodificado) y acotar de forma JSON-safe antes de devolver al LLM.
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": tool_id,
                            "content": _preparar_y_acotar_resultado_de_tool(result_str),
                        }
                    )

                await self._save_message(chat_id, "user", json.dumps(tool_results), turno=turno)
                messages.append({"role": "user", "content": tool_results})
                messages = messages[-self._max_context :]
            except (asyncio.CancelledError, KeyboardInterrupt):
                raise
            except (MemoryError, SystemError, RecursionError, AttributeError, ImportError, SyntaxError) as fatal:
                logger.critical("Fatal router error, cannot continue: %s", fatal, exc_info=True)
                raise
            except Exception as outer_exc:
                logger.exception("System-level router failure: %s", outer_exc)
                return "Error Critico: El ciclo de herramientas fallo por una excepcion interna. Consulta los logs del servidor."
        else:
            raise RuntimeError(f"Agent exceeded {MAX_TOOL_ROUNDS} tool rounds")

    # ------------------------------------------------------------------
    # History persistence
    # ------------------------------------------------------------------

    def _texto_para_mostrar(self, texto_crudo: str) -> str:
        """Lo que ``chat`` le devuelve al usuario a partir de la salida del modelo.

        Primero quita el razonamiento y después recorta a ``max_output_length``: en el
        orden inverso, un razonamiento más largo que el límite dejaría un bloque abierto
        y ``ocultar_razonamiento`` se comería la respuesta. La inspección de seguridad
        (``after_model_callback``) ya corrió sobre el texto crudo.
        """
        visible = ocultar_razonamiento(texto_crudo)
        return self._guardrail.limitar_salida(visible) if self._guardrail else visible

    async def _escribir_historial(
        self, sql: str, parametros: tuple[Any, ...], *, charla: tuple[str, int] | None = None
    ) -> int:
        """Única puerta de escritura de ``chat_history``. Devuelve el id de la última fila insertada.

        Con ``charla`` (el chat y el número que tenía al llegar el mensaje) no escribe si ya se borró por un pedido
        posterior. Se mira con el lock tomado: antes, un borrado que lo espera todavía no se sabe si va a andar.
        """
        # R-2: bajo el lock, para que un close() concurrente no nule self._conn
        # entre el execute() y el commit().
        #
        # PR-1b2a: con lifecycle, la unidad SQL corre bajo ``transaction()``
        # (admisión + lock del path + commit/rollback del wrapper) sobre la
        # conexión yielded — nunca sobre ``self._conn``. Orden de locks:
        # ``_conn_lock`` → boundary del path.
        async with self._conn_lock:
            if self._conn is None:
                raise RuntimeError("Router database is not open")
            if charla is not None and self._charlas_borradas[charla[0]] > charla[1]:
                return _TURNO_SIN_GUARDAR
            if self._lifecycle is not None:
                async with self._lifecycle.transaction(self._db_path) as conn:
                    cursor = await conn.execute(sql, parametros)
                    return int(cursor.lastrowid or 0)
            cursor = await self._conn.execute(sql, parametros)
            await self._conn.commit()
            return int(cursor.lastrowid or 0)

    async def _save_message(
        self, chat_id: str, role: str, content: str, *, turno: int | None = None, charla: int | None = None
    ) -> int:
        """Persist a message to the history database immediately.

        ``turno`` es el id del mensaje del usuario que abrió el turno (lo que devuelve esta misma función al
        guardarlo). Con él, la fila entra solo si ese mensaje sigue guardado: si el usuario empezó una charla
        nueva a mitad de la respuesta, lo que falta de la anterior ya no se guarda. ``AUTOINCREMENT`` no
        reutiliza ids, así que un turno borrado nunca coincide con uno nuevo.

        ``charla`` es para el mensaje que abre el turno, que todavía no tiene id (ver ``_escribir_historial``).
        """
        fila = (chat_id, role, content, time.time())
        if turno is None:
            return await self._escribir_historial(
                "INSERT INTO chat_history (chat_id, role, content, timestamp) VALUES (?, ?, ?, ?)",
                fila,
                charla=None if charla is None else (chat_id, charla),
            )
        return await self._escribir_historial(
            "INSERT INTO chat_history (chat_id, role, content, timestamp) "
            "SELECT ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM chat_history WHERE id = ?)",
            (*fila, turno),
        )

    async def nueva_charla(self, chat_id: str) -> None:
        """Borra lo guardado de ``chat_id``: el próximo mensaje empieza de cero.

        No corta un turno en curso, porque puede estar corriendo una herramienta: ese turno termina y le
        contesta al usuario, pero deja de guardarse (ver ``turno`` en ``_save_message``).
        """
        # El número se toma antes de esperar: lo que el usuario mande desde acá ya es de la charla nueva. Se anota
        # como borrada recién si el DELETE anduvo, y sin ningún ``await`` después de soltar el lock, así que el
        # próximo que lo tome ya lo ve.
        self._charlas_pedidas[chat_id] += 1
        pedido = self._charlas_pedidas[chat_id]
        await self._escribir_historial("DELETE FROM chat_history WHERE chat_id = ?", (chat_id,))
        self._charlas_borradas[chat_id] = pedido
        logger.info("Charla nueva: se borró el historial guardado de la anterior")

    async def _borrar_historial_vencido(self) -> None:
        """Borra lo que pasó ``DIAS_DE_HISTORIAL``. Si falla se reintenta en el próximo arranque: no impide chatear."""
        limite = time.time() - DIAS_DE_HISTORIAL * 24 * 3600
        try:
            await self._escribir_historial("DELETE FROM chat_history WHERE timestamp < ?", (limite,))
        except Exception:
            logger.warning("No se pudo borrar el historial de chat vencido", exc_info=True)

    async def _load_context(self, chat_id: str) -> list[dict[str, Any]]:
        # R-2: la lectura de filas va bajo el lock (la conexión no se cierra a
        # mitad de query); el parseo posterior no lo necesita.
        #
        # PR-1b2a: con lifecycle, el fetch corre bajo ``operation()`` (admisión +
        # lock del path + conexión vigente). El parseo JSON / sanitización /
        # TextInspector queda FUERA del boundary: no toca SQLite.
        async with self._conn_lock:
            if self._conn is None:
                raise RuntimeError("Router database is not open")
            if self._lifecycle is not None:
                async with (
                    self._lifecycle.operation(self._db_path) as conn,
                    conn.execute(
                        "SELECT role, content FROM chat_history WHERE chat_id = ? ORDER BY id DESC LIMIT ?",
                        (chat_id, self._max_context),
                    ) as cur,
                ):
                    rows = await cur.fetchall()
            else:
                async with self._conn.execute(
                    "SELECT role, content FROM chat_history WHERE chat_id = ? ORDER BY id DESC LIMIT ?",
                    (chat_id, self._max_context),
                ) as cur:
                    rows = await cur.fetchall()
        return self._a_mensajes([(row[0], row[1]) for row in reversed(list(rows))], chat_id)

    @staticmethod
    def _a_mensajes(filas: list[tuple[Any, Any]], chat_id: str) -> list[dict[str, Any]]:
        """Filas ``(role, content)`` del historial, de la más vieja a la más nueva, listas para el modelo."""
        messages: list[dict[str, Any]] = []
        for row in filas:
            role = str(row[0])
            raw_content = str(row[1])
            try:
                parsed = json.loads(raw_content)
                if isinstance(parsed, list):
                    if role == "user":
                        # SEC-11: las filas 'user' en formato JSON-list también pasan S5.
                        bloques_seguros: list[Any] = []
                        for bloque in parsed:
                            if isinstance(bloque, dict) and bloque.get("type") == "tool_result":
                                contenido_bloque = bloque.get("content")
                                if isinstance(contenido_bloque, str):
                                    contenido_seguro: Any = _prepare_tool_result_for_model(contenido_bloque)
                                else:
                                    limpio_b, bloqueado_b = _sanear_e_inspeccionar_valor_json(
                                        contenido_bloque,
                                        inspector=_HISTORY_INSPECTOR,
                                        prefijo="history_tool_result",
                                    )
                                    contenido_seguro = _BLOCKED_TOOL_RESULT if bloqueado_b else limpio_b
                                nuevo_bloque = dict(bloque)
                                nuevo_bloque["content"] = contenido_seguro
                                bloques_seguros.append(nuevo_bloque)
                            else:
                                limpio_item, bloqueado_item = _sanear_e_inspeccionar_valor_json(
                                    bloque,
                                    inspector=_HISTORY_INSPECTOR,
                                    prefijo="history_user_block",
                                )
                                if bloqueado_item:
                                    logger.warning(
                                        "S5: bloque JSON-list de historial 'user' descartado (chat_id=%s)",
                                        chat_id,
                                    )
                                    continue
                                bloques_seguros.append(limpio_item)
                        if not bloques_seguros:
                            continue
                        messages.append({"role": role, "content": bloques_seguros})
                        continue
                    messages.append({"role": role, "content": parsed})
                    continue
            except (json.JSONDecodeError, TypeError):
                pass
            # S5 (Zero-Trust): la DB chat_history es data en reposo; si fuera
            # manipulada (ej. mod maliciosa con acceso al sandbox escribe una
            # inyección en un user row), se re-inyectaría al LLM sin filtrar.
            # - Filas 'user': usa el detector unificado (TextInspector + patrones
            #   suplementarios) antes y después de sanear.
            # - sanitize_for_prompt es idempotente → no-op para data ya limpia.
            if role == "user":
                motivo = detectar_inyeccion_de_prompt(
                    raw_content, inspector=_HISTORY_INSPECTOR, filename="history_user_raw"
                )
                if motivo is not None:
                    logger.warning(
                        "S5: fila de historial 'user' descartada por inyección detectada (%s, chat_id=%s)",
                        motivo,
                        chat_id,
                    )
                    continue
                sanitized = sanitize_for_prompt(raw_content)
                if sanitized != raw_content:
                    motivo_saneado = detectar_inyeccion_de_prompt(
                        sanitized, inspector=_HISTORY_INSPECTOR, filename="history_user_sanitized"
                    )
                    if motivo_saneado is not None:
                        logger.warning(
                            "S5: fila de historial 'user' descartada tras saneo (%s, chat_id=%s)",
                            motivo_saneado,
                            chat_id,
                        )
                        continue
                # El resultado XML se guarda como texto de usuario. Tras inspeccionar
                # tanto el original como su forma estricta, conservar los identificadores
                # que sólo difieren por NFKC, igual que en la entrega inicial.
                if raw_content.startswith("[Tool Result] "):
                    sanitized = sanear_preservando_identidad(raw_content)
                messages.append({"role": role, "content": sanitized})
                continue
            messages.append({"role": role, "content": sanitize_for_prompt(raw_content)})
        return messages
