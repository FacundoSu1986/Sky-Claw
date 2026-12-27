from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from typing import TYPE_CHECKING

from sky_claw.app.agent.nueva_charla import COMANDO_NUEVA_CHARLA
from sky_claw.avisos_legales import AVISO_LEGAL
from sky_claw.logging_config import correlation_id_var, flush_logging

if TYPE_CHECKING:
    from sky_claw.app_context import AppContext

logger = logging.getLogger(__name__)

# P1 §3.2 — bounded LLM call. A hung provider must not freeze the CLI;
# 300 s is the documented ceiling for any single chat turn.
_CHAT_TIMEOUT_SECONDS: float = 300.0

#: Comandos que cierran el REPL. El banner se deriva de ESTA constante y el
#: matcher compara por igualdad exacta sobre el texto recortado (con ``/``
#: inicial opcional): ``exit`` sale, ``exit please`` es una frase para el agente.
_COMANDOS_DE_SALIDA: frozenset[str] = frozenset({"exit", "quit", "salir"})


def _es_comando_de_salida(texto: str) -> bool:
    normalizado = texto.strip().lower()
    if normalizado.startswith("/"):
        normalizado = normalizado[1:].strip()
    return normalizado in _COMANDOS_DE_SALIDA


async def _run_cli(ctx: AppContext) -> None:
    assert ctx.router and ctx.session
    for linea in AVISO_LEGAL:
        logger.info(linea)
    logger.info("Licencia completa y avisos de terceros: Sky-Claw con --export-licenses <CARPETA_NUEVA>")
    logger.info(
        "Sky-Claw interactive mode. Type %s (or Ctrl-D) to leave.",
        ", ".join(f"'{comando}'" for comando in sorted(_COMANDOS_DE_SALIDA)),
    )
    logger.info("Escribí '%s' para borrar esta charla y empezar otra.", COMANDO_NUEVA_CHARLA)
    chat_id = "cli-session"
    while True:
        try:
            await asyncio.to_thread(flush_logging, timeout_s=1.0)
            user_input = await asyncio.to_thread(input, "you> ")
        except (EOFError, KeyboardInterrupt):
            logger.info("Bye!")
            break
        text = user_input.strip()
        if not text:
            continue
        if _es_comando_de_salida(text):
            logger.info("Bye!")
            break
        correlation_id_var.set(str(uuid.uuid4()))
        try:
            response = await asyncio.wait_for(
                ctx.router.chat(text, ctx.session, chat_id=chat_id),
                timeout=_CHAT_TIMEOUT_SECONDS,
            )
            logger.info("sky-claw> %s", response)
        except TimeoutError:
            logger.error(
                "[error] chat timed out after %.0fs — provider may be unresponsive",
                _CHAT_TIMEOUT_SECONDS,
            )
        except RuntimeError as exc:
            logger.error("[error] %s", exc)


async def _run_oneshot(ctx: AppContext, command: str) -> None:
    assert ctx.router and ctx.session
    correlation_id_var.set(str(uuid.uuid4()))
    try:
        response = await asyncio.wait_for(
            # Un id por corrida: con uno fijo el modelo recibía lo que se preguntó la vez anterior.
            ctx.router.chat(command, ctx.session, chat_id=f"oneshot-{uuid.uuid4()}"),
            timeout=_CHAT_TIMEOUT_SECONDS,
        )
        logger.info("%s", response)
    except TimeoutError:
        logger.error(
            "[error] chat timed out after %.0fs — provider may be unresponsive",
            _CHAT_TIMEOUT_SECONDS,
        )
        sys.exit(1)
    except RuntimeError as exc:
        logger.error("[error] %s", exc)
        sys.exit(1)
