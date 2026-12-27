import asyncio
import contextlib
import dataclasses
import getpass
import hashlib
import logging
import pathlib
import queue
import re
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Protocol, TextIO, cast

from pythonjsonlogger import json
from pythonjsonlogger.defaults import unknown_default

if TYPE_CHECKING:
    from opentelemetry.context import Context as _OtelContext

from sky_claw._logging_runtime import (
    FailSafeRotatingFileHandler,
    LoggerStream,
    LoggingHealth,
    LoggingRuntime,
    NonBlockingQueueHandler,
)

logger = logging.getLogger("sky_claw")

# Correlation ID for tracking requests across components
correlation_id_var: ContextVar[str] = ContextVar("correlation_id", default="")

#: Id de la transacción del journal en curso, para correlacionar los registros de
#: una etapa del pipeline ENTRE CAPAS (SOP §5 regla 5, `sky_claw/local/AGENTS.md`).
#:
#: Existe porque un servicio y su runner describen el MISMO incidente desde dos
#: alturas distintas: el servicio sabe la transacción, el runner sabe el exit code
#: y la causa técnica que el handler del servicio nunca reconstruye. Con los dos
#: emitiendo `pipeline_stage`, `COUNT(*)` deja de contar incidentes y la métrica
#: pasa a ser `COUNT(DISTINCT tx_id) WHERE pipeline_stage=N` — que solo existe si
#: el runner puede nombrar la transacción de la que no sabe nada.
#:
#: **ContextVar y no parámetro** a propósito. `contextvars` se copia hacia
#: `asyncio.to_thread` y `asyncio.create_task`, así que alcanza el I/O que los
#: runners empujan a hilos y sus tasks de heartbeat sin hilar un argumento por
#: cada helper privado. Lo que compra de verdad es otra cosa: un registro de
#: fallo NUEVO lee la misma variable sin que nadie se acuerde de propagarla. Un
#: parámetro convierte la garantía en un recordatorio de proceso, y
#: `AGENTS.md` documenta esa diferencia como la que separa los fixes que
#: cubrieron a los dos hermanos de los que cubrieron a uno.
#:
#: **NO reemplaza a `correlation_id_var`,** que identifica la REQUEST (un mensaje
#: de Telegram, un POST a /api/chat, el arranque de la GUI) y puede durar todo el
#: proceso: correlacionar por él uniría todas las corridas de una sesión en un
#: solo balde. Este identifica la MUTACIÓN.
#:
#: `None` —el default— es un valor honesto y esperado: el runner corre sin
#: servicio en los tests y en cualquier uso directo. Es "no hay transacción acá",
#: no una clave faltante.
pipeline_tx_id_var: ContextVar[int | None] = ContextVar("pipeline_tx_id", default=None)


@contextlib.contextmanager
def correlacion_de_transaccion(tx_id: int | None) -> Iterator[None]:
    """Liga los registros emitidos en el bloque a la transacción ``tx_id``.

    Lo usa la capa que ABRE la transacción (el ``*_service.py``) alrededor de su
    interacción con el runner. Restaura el valor previo al salir, incluso si el
    bloque lanza: sin el reset, el id de una corrida se filtraría a los registros
    de la etapa siguiente, que es peor que no tener correlación — miente en vez
    de faltar.

    **El reset restaura el contexto de ESTE task, no las copias ya despachadas**,
    y eso es lo correcto, no una fuga. ``asyncio.to_thread`` y
    ``asyncio.create_task`` copian el contexto al despachar: un hilo que siga
    empaquetando cuando el bloque ya se cerró —porque cancelaron el task que lo
    esperaba, por ejemplo— emite sus registros con la transacción bajo la que fue
    despachado. Su trabajo ES de esa transacción, así que ese es el id que hace
    falta para diagnosticarlo. Lo que el reset previene es lo otro: que un
    registro de la etapa SIGUIENTE herede el id de la anterior. Una copia por
    hilo nunca es eso — lleva N, jamás N+1. Con un global mutable en vez de un
    ContextVar, el hilo leería el valor ya reseteado y perdería la atribución.
    Reportado como bug una vez (review Qodo, PR #471); anclado en
    ``test_el_trabajo_ya_despachado_a_un_hilo_conserva_su_transaccion`` para que
    la próxima lectura no lo "arregle".
    """
    token = pipeline_tx_id_var.set(tx_id)
    try:
        yield
    finally:
        pipeline_tx_id_var.reset(token)


#: Campos del log JSON. ``trace_id`` es explícito (paridad con
#: ``correlation_id``): ambos los setea CorrelationFilter, pero sin declararlo
#: aquí quedaba a merced del extra-merge de pythonjsonlogger (que solo lo emite
#: si el record ya trae el atributo). Como campo requerido, siempre aparece.
_JSON_LOG_FORMAT = (
    "%(asctime)s %(levelname)s %(correlation_id)s %(trace_id)s "
    "%(process_role)s %(process)d %(threadName)s %(task_name)s "
    "%(name)s %(message)s %(exc_text)s"
)


_USERNAME_LOOKUP_ERRORS = (OSError, KeyError, ImportError)
_NO_TRACE_ID = "0" * 32


class _SpanContext(Protocol):
    @property
    def is_valid(self) -> bool: ...

    @property
    def trace_id(self) -> int: ...


class _Span(Protocol):
    def get_span_context(self) -> _SpanContext: ...


class _GetCurrentSpan(Protocol):
    def __call__(self, context: "_OtelContext | None" = None) -> _Span: ...


_get_current_span: _GetCurrentSpan | None
try:
    from opentelemetry.trace import get_current_span as _imported_get_current_span
except ImportError:
    _get_current_span = None
else:
    _get_current_span = _imported_get_current_span


def _resolve_current_user() -> str:
    try:
        return getpass.getuser()
    except _USERNAME_LOOKUP_ERRORS:
        return "User"


_CURRENT_USER = _resolve_current_user()

# Keys whose *values* must be redacted unconditionally regardless of value shape.
# Used by _redact_container to handle structured log extras such as
# {"aws_secret_access_key": "<value>"} where the value has no recognisable prefix.
# Each alternative is a WHOLE secret key name. A prefix is fine (nexus_client_secret), a longer word is not
# (robot_token), and neither is a suffix: bot_token_count is telemetry. A bare 'token' is deliberately excluded
# so token-budget telemetry keys (token_count, max_tokens, prompt_tokens, token_budget) keep their values.
_SENSITIVE_KEY_NAME = (
    r"(?<![A-Za-z0-9])(?:aws[_-]secret[_-]access[_-]key|client[_-]secret|(?:bot|access|refresh)[_-]token"
    r"|api[_-]?key|password)(?!\w)"
)
_SENSITIVE_KEY_RE: re.Pattern[str] = re.compile(rf"(?i){_SENSITIVE_KEY_NAME}")

_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Token de bot de Telegram. Sin \b: la API lo lleva pegado a ``bot`` (``/bot123:AA…/getUpdates``) y ahí no hay
    # límite de palabra, así que la URL entera salía cruda al registro.
    (re.compile(r"(?<![0-9])[0-9]{6,12}(?::|%3[aA])[a-zA-Z0-9_\-]{30,}"), "[REDACTED]"),
    (re.compile(r"\bsk-(?:proj|ant|live|test)?-?[a-zA-Z0-9_\-]{20,}\b"), "[REDACTED]"),
    (re.compile(r"(?i)\b(Bearer\s+)[^\s\"',;}{]{8,}"), r"\1[REDACTED]"),
    # GitHub tokens (classic ghp_/gho_/ghu_/ghs_/ghr_ are 36 chars; cap at 255 for future-compat)
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,255}\b"), "[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{82}\b"), "[REDACTED]"),
    # AWS Access Key ID
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED]"),
    # Slack tokens
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), "[REDACTED]"),
    # GitLab personal/project/group tokens
    (re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}\b"), "[REDACTED]"),
    # Raw JWT (3-segment eyJ… header.payload.signature)
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), "[REDACTED]"),
    # Google API key (AIza prefix + 35 alphanumeric/dash/underscore chars).
    # Lookahead instead of \b: \b fails when the key ends in '-' (non-word char).
    (re.compile(r"\bAIza[A-Za-z0-9_\-]{35}(?![A-Za-z0-9_\-])"), "[REDACTED]"),
    # Stripe secret/publishable keys (live and test environments)
    (re.compile(r"\b(?:sk|pk)_(?:live|test)_[A-Za-z0-9]{20,}\b"), "[REDACTED]"),
    # AWS Secret Access Key — redact the value in key=value context;
    # capture the original key token (group 1) to preserve its casing/separators.
    (
        re.compile(r"(?i)(\baws[_-]secret[_-]access[_-]key)([\"'\s:=]+)([A-Za-z0-9/+=]{40})"),
        r"\1\2[REDACTED]",
    ),
    # Credentials in URL query strings (access_token=, key=, sig=, …) — names
    # the generic key=value pattern below misses: \b fails after '_'
    # (access_token), and key/sig/session/auth are not in its alternation.
    # The value class excludes '&' so neighbouring query params survive.
    (
        re.compile(
            r"(?i)([?&](?:access[_-]?token|refresh[_-]?token|id[_-]?token"
            r"|client[_-]?secret|signature|session|auth|key|sig)=)[^\s&\"',;}{]+"
        ),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"(?i)\b(api[_-]?key|apikey|x-api-key|token|secret|password)([\"'\s:=]+)([^\s\"',;}{]{8,})"),
        r"\1\2[REDACTED]",
    ),
    # A credential field once its object is already text: Cfg(client_secret='…'), {'client_secret': '…'}. Only a QUOTED
    # value counts (what repr and JSON write), so prose like "bot_token: falta configurarlo" keeps its meaning. Text cut
    # before the closing quote is redacted up to the line end.
    (
        re.compile(
            rf"""(?imx)( {_SENSITIVE_KEY_NAME} [\\"')\]]* \s*[:=]\s* b? )
            (\\*)(["'])         # the quote, with the N backslashes of the text it is nested in
            (?: (?:\2\\){{2}}     # an escaped backslash: a quote right after it does close the value
              | \2\\\2\3        # an escaped quote
              | (?!\2\3).
            )*
            (?: \2\3 | $ )"""
        ),
        r"\1\2\3[REDACTED]\2\3",
    ),
)

_LOG_RECORD_RESERVED_ATTRS = frozenset(
    logging.LogRecord(
        name="",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg="",
        args=(),
        exc_info=None,
    ).__dict__
) | {"asctime", "correlation_id", "message"}


#: El codificador que usa ``_json_formatter()``. El filtro convierte los extras con él para que lo que revisa sea lo mismo
#: que se escribiría: ``str(obj)`` no alcanza, porque el JSON vuelca los ``bytes`` en base64 y los campos ``repr=False``.
_JSON_ENCODER = json.JsonEncoder()


def _nombra_un_secreto(key: object) -> bool:
    """Si ``key`` identifica una credencial. Puede no ser texto: una ruta, un ``bytes`` o un enum también son claves."""
    if isinstance(key, str):
        return _SENSITIVE_KEY_RE.search(key) is not None
    textos = [unknown_default(key)]
    with contextlib.suppress(Exception):
        textos.append(repr(key))  # el de un enum muestra también su valor
    return any(_SENSITIVE_KEY_RE.search(texto) for texto in textos)


def _campos_del_dataclass(value: object) -> dict[str, Any]:
    """Los campos de un dataclass sin copiarlos, que es lo que hace fallar a ``dataclasses.asdict``."""
    campos: dict[str, Any] = {}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        for campo in dataclasses.fields(value):
            with contextlib.suppress(Exception):
                campos[campo.name] = getattr(value, campo.name)
    return campos


class SecurityRedactionFilter(logging.Filter):
    """Filter that redacts sensitive credentials and PII from log messages.

    La propiedad que sostiene al filtro: *cuando termina, no queda en el registro ningún objeto por convertir a texto*.
    Una excepción, una URL o un número que sigan siendo objetos los convierte después el formateador, y ese texto ya
    nadie lo revisa. Por eso no hay una lista de tipos peligrosos: el mensaje sale armado y los extras, volcados.
    Ancla: ``tests/test_log_redaccion_tipos_de_argumento.py``.
    """

    _MAX_DEPTH: int = 64  # Guard against pathologically deep (non-cyclic) structures.

    def __init__(
        self,
        *,
        telegram_chat_id: str = "",
        chat_id_provider: Callable[[], str] | None = None,
    ) -> None:
        super().__init__()
        self._telegram_chat_id = telegram_chat_id
        self._chat_id_provider = chat_id_provider

    def _redact(self, text: str) -> str:
        if not isinstance(text, str):
            return text

        # Mask Telegram Chat ID if configured
        chat_id = self._chat_id_provider() if self._chat_id_provider is not None else self._telegram_chat_id
        if chat_id and len(chat_id) > 5:
            text = text.replace(chat_id, "[REDACTED]")

        # Mask Windows User Paths (C:\Users\Admin -> C:\Users\***)
        # Con ``+``: el texto de un OSError lleva la ruta con repr, o sea con las barras dobles.
        text = re.sub(rf"(?i)(Users[\\/]+){re.escape(_CURRENT_USER)}", r"\1***", text)

        # Mask API Keys and Tokens
        for pattern, replacement in _REDACTION_PATTERNS:
            text = pattern.sub(replacement, text)

        return text

    def _redact_value(
        self,
        value: Any,
        seen: set[int] | None = None,
        depth: int = 0,
        *,
        volcar: bool = False,
    ) -> Any:
        """Tacha ``value`` recorriendo sus contenedores.

        Con ``volcar`` también convierte lo que no sea texto ni contenedor, y el resultado solo tiene tipos nativos de
        JSON. Sin él esas hojas quedan crudas: sirve únicamente si después se tacha el texto armado con ellas.
        """
        if depth >= self._MAX_DEPTH:
            return "[REDACTED:DEPTH]"
        if isinstance(value, str):
            return self._redact(value)
        # Un set se vuelca entero: el formateador lo escribe como texto y sus elementos volcados pueden no ser hasheables.
        es_contenedor = isinstance(value, (Mapping, tuple, list)) or (isinstance(value, set) and not volcar)
        if not es_contenedor and not volcar:
            return value
        if seen is None:
            seen = set()

        value_id = id(value)
        if value_id in seen:
            return "[REDACTED:CYCLE]"

        seen.add(value_id)
        try:
            if not es_contenedor:
                return self._volcar_hoja(value, seen, depth)
            return self._redact_container(value, seen, depth + 1, volcar=volcar)
        finally:
            seen.remove(value_id)

    def _redact_container(self, value: Any, seen: set[int], depth: int, *, volcar: bool) -> Any:
        if isinstance(value, Mapping):
            result = {}
            for key, item in value.items():
                redacted_key = self._redact_key(key, volcar=volcar)
                # Key-aware redaction: when the key identifies a credential type
                # whose value has no recognisable prefix (e.g. AWS Secret Access Key),
                # redact the value directly instead of relying on pattern matching.
                if _nombra_un_secreto(key):
                    result[redacted_key] = "[REDACTED]"
                else:
                    result[redacted_key] = self._redact_value(item, seen, depth, volcar=volcar)
            return result
        if isinstance(value, tuple):
            # Una namedtuple se escribe como lista: acá es donde todavía se sabe cómo se llamaba cada valor.
            nombres = dict(enumerate(getattr(value, "_fields", ())))
            return tuple(
                "[REDACTED]"
                if _nombra_un_secreto(nombres.get(i, ""))
                else self._redact_value(item, seen, depth, volcar=volcar)
                for i, item in enumerate(value)
            )
        if isinstance(value, list):
            return [self._redact_value(item, seen, depth, volcar=volcar) for item in value]
        if isinstance(value, set):
            return {self._redact_value(item, seen, depth, volcar=volcar) for item in value}
        return value

    def _redact_key(self, key: Any, *, volcar: bool) -> Any:
        """Una clave volcada tiene que ser de un tipo que JSON acepte como clave; si no, se perdía el registro entero."""
        if isinstance(key, str):
            return self._redact(key)
        if not volcar:
            return key
        if key is None or isinstance(key, (int, float)):
            return self._redact_number(key)
        return self._redact(unknown_default(key))

    def _redact_number(self, value: Any) -> Any:
        """Conserva el número (o ``None``) salvo que escrito revele algo: el chat id se configura como texto."""
        text = repr(value)
        redacted = self._redact(text)
        return value if redacted == text else redacted

    def _volcar_hoja(self, value: Any, seen: set[int], depth: int) -> Any:
        """Convierte un valor suelto en lo que el formateador JSON escribiría por él, ya tachado."""
        if value is None or isinstance(value, (int, float)):
            return self._redact_number(value)
        if isinstance(value, (bytes, bytearray)):
            # El formateador los escribe en base64, donde ningún patrón reconoce un secreto que igual se puede leer.
            text = value.decode("utf-8", errors="backslashreplace")
            redacted = self._redact(text)
            if redacted != text:
                return redacted
        try:
            volcado = _JSON_ENCODER.default(value)
        except Exception:
            # Por ejemplo, un dataclass con un campo que no se puede copiar o una excepción cuyo __str__ falla. El
            # dataclass se recorre campo por campo: ya hecho texto, tachar por nombre de campo depende de cómo se escribió.
            volcado = _campos_del_dataclass(value) or unknown_default(value)
        return self._redact_value(volcado, seen, depth + 1, volcar=True)

    def _redact_message(self, record: logging.LogRecord) -> None:
        """Arma el mensaje final, lo tacha y vacía ``args``: tachar los argumentos por separado depende de su tipo."""
        # El formateador JSON escribe un ``msg`` dict como campos, no como texto: se trata igual que un extra.
        if not isinstance(record.msg, Mapping):
            # Primero la estructura: en el texto ya no se distingue qué era la clave de un secreto sin forma. La
            # plantilla de texto no se toca acá, porque un patrón puede comerse un ``%(nombre)s`` y perder el dato.
            if not isinstance(record.msg, str):
                record.msg = self._redact_value(record.msg)
            if record.args:
                record.args = self._redact_value(record.args)
            message: str | None = None
            with contextlib.suppress(Exception):
                message = record.getMessage()
            if message is not None:
                record.msg = self._redact(message)
                record.args = ()
                return

        # Sin texto final (un ``%`` mal armado, un __str__ que falla) no puede quedar nada crudo para que lo reintente
        # el formateador. Un formato mal armado sigue fallando ahí, que es donde se cuenta como registro suprimido.
        record.msg = self._redact_value(record.msg, volcar=True)
        record.args = self._redact_value(record.args, volcar=True)

    def filter(self, record: logging.LogRecord) -> bool:
        self._redact_message(record)

        for key, value in list(record.__dict__.items()):
            if key in _LOG_RECORD_RESERVED_ATTRS:
                continue
            # `extra={"client_secret": v}` lands here as a top-level attribute,
            # not inside a Mapping — so apply the same key-aware redaction that
            # _redact_container does, otherwise shapeless secrets leak.
            if isinstance(key, str) and _SENSITIVE_KEY_RE.search(key):
                setattr(record, key, "[REDACTED]")
            else:
                setattr(record, key, self._redact_value(value, volcar=True))

        # Redact secrets that may surface in exception tracebacks. Render the
        # traceback to text once and scrub it, so each handler's formatter reuses
        # the redacted ``exc_text`` instead of re-rendering the raw frames (which
        # would bypass redaction and leak tokens/passwords from exception text).
        if record.exc_info:
            if not record.exc_text:
                record.exc_text = logging.Formatter().formatException(record.exc_info)
            record.exc_text = self._redact(record.exc_text)

        # A diferencia de exc_info, stack_info (logger.warning(..., stack_info=True))
        # ya llega renderizado como texto por la stdlib: no hay paso de formateo
        # que interceptar, así que sin esta rama viaja sin redactar. Vector real:
        # NiceGUI llama logging.getLogger("nicegui").warning(..., stack_info=True)
        # en Client.check_existence(), y ese logger propaga al root sin
        # propagate=False.
        if record.stack_info:
            record.stack_info = self._redact(record.stack_info)

        return True


class CorrelationFilter(logging.Filter):
    """Filter that adds correlation_id and trace_id from context to each record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.correlation_id = correlation_id_var.get()
        trace_id = _NO_TRACE_ID
        if _get_current_span is not None:
            try:
                span = _get_current_span()
                ctx = span.get_span_context()
                if ctx.is_valid:
                    trace_id = format(ctx.trace_id, "032x")
            except AttributeError:
                pass
        record.trace_id = trace_id
        return True


class RuntimeContextFilter(logging.Filter):
    """Captura contexto del productor antes de cruzar al hilo listener."""

    def __init__(self, process_role: str) -> None:
        super().__init__()
        self._process_role = process_role

    def filter(self, record: logging.LogRecord) -> bool:
        task_name = ""
        with contextlib.suppress(RuntimeError):
            task = asyncio.current_task()
            if task is not None:
                task_name = task.get_name()
        record.process_role = self._process_role
        if not hasattr(record, "task_name"):
            record.task_name = task_name
        if not hasattr(record, "event"):
            record.event = "log"
        return True


def install_loop_exception_handler() -> None:
    """Route otherwise-unhandled event-loop exceptions (e.g. from fire-and-forget
    tasks) to the structured logger instead of asyncio's default stderr handler,
    so they flow through the JSON log + secret-redaction pipeline for root-cause
    analysis. Best-effort: no-ops when no loop is running.

    Vive acá (y no en ``__main__``) porque cada event loop necesita su propio
    handler: ``_main`` lo instala para las rutas CLI/Telegram/oneshot, y la GUI
    (loop propio de NiceGUI) lo instala en su bootstrap — ambos comparten esta
    única implementación.
    """

    def _handler(_loop: asyncio.AbstractEventLoop, context: dict[str, object]) -> None:
        exc = context.get("exception")
        exc_info = (type(exc), exc, exc.__traceback__) if isinstance(exc, BaseException) else None
        task = context.get("task") or context.get("future")
        task_name = task.get_name() if isinstance(task, asyncio.Task) else ""
        logger.error(
            "Unhandled event-loop exception: %s",
            context.get("message", ""),
            exc_info=exc_info,
            extra={
                "event": "event_loop_exception",
                "task_name": task_name,
            },
        )

    with contextlib.suppress(RuntimeError):
        asyncio.get_running_loop().set_exception_handler(_handler)


class _LoggerPrefixFilter(logging.Filter):
    def __init__(self, prefix: str) -> None:
        super().__init__()
        self._prefix = prefix

    def filter(self, record: logging.LogRecord) -> bool:
        return record.name.startswith(self._prefix)


class _ExcludeEventFilter(logging.Filter):
    def __init__(self, event: str) -> None:
        super().__init__()
        self._event = event

    def filter(self, record: logging.LogRecord) -> bool:
        return getattr(record, "event", "") != self._event


_QUEUE_CAPACITY = 8192
_MAX_BYTES = 10 * 1024 * 1024
_BACKUP_COUNT = 5
_CONSOLE_DEFAULT = object()
_MAX_STDERR_BYTES = 64 * 1024
_runtime: LoggingRuntime | None = None
_runtime_lock = threading.Lock()
_telegram_chat_id_for_redaction = ""

#: Roles cuyo proceso nunca habla con Telegram. Resolver el chat id ahí implica
#: construir ``Config()`` —ocho lecturas del Credential Manager— en cada proceso
#: lanzado, y hacer transitar todos los secretos por su memoria, sin comprar
#: ninguna redacción a cambio. El worker VFS se lanza una vez por job.
_ROLES_SIN_REDACCION_TELEGRAM = frozenset({"vfs_worker"})


def default_log_dir() -> pathlib.Path:
    """Directorio persistente y estable para todos los modos de ejecución."""
    return pathlib.Path.home() / ".sky_claw" / "logs"


class _NoSuministrado:
    """Centinela: distingue "no pasaron el argumento" de "lo pasaron y vale ``None``".

    Existe por `subprocess_error_extra(tx_id=...)`. El resto de sus opcionales
    puede colapsar los dos casos porque para ellos ``None`` no significa nada
    ("no hay job id" y "no me interesa el job id" son lo mismo). Para ``tx_id``
    sí: ``None`` es el dato — "este registro corrió fuera de una transacción" —
    y omitir la clave lo vuelve indistinguible de un registro que no participa
    del esquema de correlación.
    """


_SIN_TX_ID = _NoSuministrado()


def subprocess_error_extra(
    *,
    operation: str,
    tool: str,
    exit_code: int | None,
    stderr: str,
    job_id: str | None = None,
    child_pid: int | None = None,
    pipeline_stage: int | None = None,
    tx_id: int | None | _NoSuministrado = _SIN_TX_ID,
) -> dict[str, object]:
    """Normaliza evidencia terminal sin permitir logs de tamaño ilimitado.

    ``tx_id`` acompaña a ``pipeline_stage`` (SOP §5 regla 5: todo registro que
    lleva la etapa lleva la transacción donde exista). Va como parámetro y no
    como lectura directa de `pipeline_tx_id_var` para que el helper siga siendo
    una función pura sobre sus argumentos: quien llama decide, y los tres módulos
    que ya usan este helper sin participar del pipeline (`loot/cli.py`,
    `xedit/runner.py`, `mo2/vfs_worker.py`) no empiezan a emitir un campo por
    sorpresa.

    **Es el único opcional que NO se omite cuando vale ``None``**, y la asimetría
    es deliberada: para los demás ``None`` no significa nada, mientras que para
    ``tx_id`` es el dato — "este registro corrió fuera de una transacción". Se
    distingue con el centinela `_SIN_TX_ID`: no pasarlo omite la clave (los tres
    módulos de arriba quedan intactos, como congela
    `test_stderr_completo_hasta_limite_y_tail_verificable`), pasarlo la emite
    aunque valga ``None``.

    La primera versión sí lo omitía en ``None``, por simetría con los demás, y
    eso rompía en runtime la invariante que `dyndolod_runner.py` promete —todo
    registro de fallo lleva la clave— justamente en dos de los diez registros que
    llevan ``pipeline_stage``, mientras los otros 23 la llevaban como ``None``
    (review Qodo, PR #471, "Correlación rota en runtime"). Era la excepción que
    un test tiene que conocer, que es exactamente lo que el PR #464 decidió no
    tallar cuando declaró el ``tx_id`` del servicio antes del preflight.
    """
    stderr_bytes = stderr.encode("utf-8", errors="replace")
    truncated = len(stderr_bytes) > _MAX_STDERR_BYTES
    if truncated:
        rendered_stderr = stderr_bytes[-_MAX_STDERR_BYTES:].decode(
            "utf-8",
            errors="replace",
        )
        while len(rendered_stderr.encode("utf-8")) > _MAX_STDERR_BYTES:
            rendered_stderr = rendered_stderr[1:]
    else:
        rendered_stderr = stderr

    extra: dict[str, object] = {
        "event": "external_process_failed",
        "operation": operation,
        "tool": tool,
        "exit_code": exit_code,
        "stderr": rendered_stderr,
        "stderr_size": len(stderr_bytes),
        "stderr_sha256": hashlib.sha256(stderr_bytes).hexdigest(),
        "stderr_truncated": truncated,
    }
    if job_id is not None:
        extra["job_id"] = job_id
    if child_pid is not None:
        extra["child_pid"] = child_pid
    if pipeline_stage is not None:
        extra["pipeline_stage"] = pipeline_stage
    if not isinstance(tx_id, _NoSuministrado):
        extra["tx_id"] = tx_id
    return extra


def _resolve_telegram_chat_id() -> str:
    """Carga lazy y fail-safe: importar logging nunca toca TOML ni keyring."""
    try:
        from sky_claw.config import Config

        return str(Config().telegram_chat_id or "")
    except Exception:
        return ""


def _current_telegram_chat_id() -> str:
    """Lectura en memoria usada por el filtro productor; nunca realiza I/O."""
    return _telegram_chat_id_for_redaction


def update_logging_redaction_context(*, telegram_chat_id: str) -> None:
    """Actualiza valores redactables tras guardar configuración, sin reiniciar."""
    global _telegram_chat_id_for_redaction
    _telegram_chat_id_for_redaction = str(telegram_chat_id or "")


def _json_formatter() -> json.JsonFormatter:
    formatter = json.JsonFormatter(
        _JSON_LOG_FORMAT,
        datefmt="%Y-%m-%dT%H:%M:%SZ",
        rename_fields={
            "asctime": "timestamp",
            "levelname": "level",
            "name": "logger",
            "process": "pid",
            "threadName": "thread",
            "exc_text": "exc_info",
        },
    )
    formatter.converter = time.gmtime
    return formatter


def _file_handler(
    path: pathlib.Path,
    *,
    health: LoggingHealth,
    formatter: logging.Formatter,
) -> FailSafeRotatingFileHandler:
    handler = FailSafeRotatingFileHandler(
        path,
        max_bytes=_MAX_BYTES,
        backup_count=_BACKUP_COUNT,
        health=health,
    )
    handler.setFormatter(formatter)
    return handler


def setup_logging(
    level: int = logging.INFO,
    log_file: str = "sky_claw.log",
    *,
    log_dir: pathlib.Path | None = None,
    process_role: str = "app",
    console_stream: TextIO | None | object = _CONSOLE_DEFAULT,
) -> LoggingRuntime:
    """Configura un único pipeline no bloqueante para el proceso actual."""
    global _runtime
    with _runtime_lock:
        if _runtime is not None:
            logging.getLogger().setLevel(level)
            return _runtime

        target_dir = default_log_dir() if log_dir is None else pathlib.Path(log_dir)
        health = LoggingHealth()
        file_ready = True
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            health.record_file_error()
            file_ready = False

        records: queue.Queue[logging.LogRecord | None] = queue.Queue(maxsize=_QUEUE_CAPACITY)
        queue_handler = NonBlockingQueueHandler(records, health)
        queue_handler.addFilter(CorrelationFilter())
        queue_handler.addFilter(RuntimeContextFilter(process_role))
        if process_role not in _ROLES_SIN_REDACCION_TELEGRAM:
            update_logging_redaction_context(telegram_chat_id=_resolve_telegram_chat_id())
        queue_handler.addFilter(SecurityRedactionFilter(chat_id_provider=_current_telegram_chat_id))

        handlers: list[logging.Handler] = []
        stream = sys.stdout if console_stream is _CONSOLE_DEFAULT else cast(TextIO | None, console_stream)
        if stream is not None and not isinstance(stream, LoggerStream):
            # Una consola Windows con codepage limitado (cp1252, no UTF-8) no
            # puede codificar buena parte de los mensajes en español del repo
            # (tildes, flechas, emojis). Sin esto, TextIOWrapper.write falla
            # completo (no parcial) con UnicodeEncodeError, StreamHandler.emit
            # lo deriva a handleError, y la stdlib imprime "--- Logging error
            # ---" en vez del mensaje real: se pierde de la consola sin dejar
            # rastro legible. getattr en vez de isinstance(io.TextIOWrapper):
            # streams inyectados en tests (io.StringIO) no tienen reconfigure()
            # y no deben romper. callable() confirma que el método existe, pero
            # no qué incompatibilidad conocida puede exponer. Esas variantes
            # son best-effort; un fallo ajeno se registra y se propaga para no
            # declarar sano un sink de consola potencialmente roto.
            reconfigure = getattr(stream, "reconfigure", None)
            if callable(reconfigure):
                try:
                    reconfigure(errors="backslashreplace")
                except (TypeError, ValueError, OSError, AttributeError, RuntimeError):
                    pass
                except Exception:
                    logger.exception("Fallo inesperado al reconfigurar el stream de consola")
                    raise
            console_handler = logging.StreamHandler(stream)
            console_handler.setFormatter(
                logging.Formatter("%(asctime)s [%(levelname)s] [%(correlation_id)s] %(name)s: %(message)s")
            )
            console_handler.addFilter(_ExcludeEventFilter("logging_initialized"))
            handlers.append(console_handler)

        if file_ready:
            formatter = _json_formatter()
            main_handler = _file_handler(
                target_dir / log_file,
                health=health,
                formatter=formatter,
            )
            handlers.append(main_handler)

            if process_role != "vfs_worker":
                crash_handler = _file_handler(
                    target_dir / "crash.log",
                    health=health,
                    formatter=formatter,
                )
                crash_handler.setLevel(logging.ERROR)
                handlers.append(crash_handler)

            if process_role == "app":
                watcher_handler = _file_handler(
                    target_dir / "watcher.log",
                    health=health,
                    formatter=formatter,
                )
                watcher_handler.addFilter(_LoggerPrefixFilter("SkyClaw.Watcher"))
                handlers.append(watcher_handler)

                security_handler = _file_handler(
                    target_dir / "watcher_security.log",
                    health=health,
                    formatter=formatter,
                )
                security_handler.addFilter(_LoggerPrefixFilter("SkyClaw.Security"))
                handlers.append(security_handler)

        root_logger = logging.getLogger()
        root_logger.setLevel(level)
        for handler in root_logger.handlers[:]:
            root_logger.removeHandler(handler)
        root_logger.addHandler(queue_handler)
        for name in ("SkyClaw.Watcher", "SkyClaw.Security"):
            specialized = logging.getLogger(name)
            specialized.handlers.clear()
            specialized.propagate = True

        runtime = LoggingRuntime(
            records=records,
            queue_handler=queue_handler,
            handlers=tuple(handlers),
            health=health,
            log_dir=target_dir,
        )
        runtime.start()
        _runtime = runtime

    logging.getLogger("sky_claw").info(
        "Logging async-safe inicializado en %s",
        target_dir,
        extra={"event": "logging_initialized"},
    )
    return runtime


def shutdown_logging(timeout_s: float = 2.0) -> bool:
    """Drena y detiene el listener fuera del event loop; es idempotente."""
    global _runtime
    with _runtime_lock:
        if _runtime is None:
            return True
        try:
            stopped = _runtime.shutdown(timeout_s=timeout_s)
        except Exception:
            _runtime.health.record_listener_error()
            return False
        if stopped:
            _runtime = None
        return stopped


def flush_logging(timeout_s: float = 1.0) -> bool:
    """Espera el drenado de la cola; en async debe llamarse con ``to_thread``."""
    with _runtime_lock:
        runtime = _runtime
    if runtime is None:
        return True
    return runtime.wait_until_idle(timeout_s=timeout_s)


def install_missing_std_stream_adapters() -> None:
    """En builds windowed, convierte salida de terceros en records estructurados."""
    if sys.stdout is None:
        sys.stdout = LoggerStream(logging.getLogger("SkyClaw.Stdout"), logging.INFO)
    if sys.stderr is None:
        # stderr es el stream normal de Uvicorn incluso para mensajes INFO; el
        # stream físico no determina por sí solo la severidad del evento.
        sys.stderr = LoggerStream(logging.getLogger("SkyClaw.Stderr"), logging.INFO)
