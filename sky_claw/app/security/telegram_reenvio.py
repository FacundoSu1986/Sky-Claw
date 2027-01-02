"""Detección canónica de señales de reenvío o canal externo en payloads de Telegram (SEC-07 / SEC-12).

Fuente única compartida por los tres verificadores Python:
- ``sky_claw.app.comms.telegram.TelegramWebhook._validate_sender``
- ``sky_claw.local.frozen_runtime.owner_consent.verificar_identidad_telegram``
- ``sky_claw.app.comms.golden_master_hitl``

Y mantenida en paridad exacta (anclada por test) con ``FORWARD_SIGNAL_KEYS`` en
``sky_claw/app/comms/telegram_gateway_node/telegram_gateway.js``.

En Bot API >= 7.0 (dic-2023) los mensajes reenviados pueden traer únicamente ``forward_origin``
(o ``external_reply`` al citar otro chat/canal) sin poblar ``forward_date`` ni ``forward_from``.
También se rechazan mensajes originados vía bots inline (``via_bot``), bots de cuenta Business
(``sender_business_bot``, ``business_connection_id``) o en nombre de un canal/grupo (``sender_chat``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

#: Claves que descalifican un mensaje de Telegram como escrito directamente por el operador en su chat privado.
CLAVES_SENALES_REENVIO_TELEGRAM: Final[tuple[str, ...]] = (
    "forward_date",
    "forward_from",
    "forward_origin",
    "forward_from_chat",
    "forward_from_message_id",
    "forward_sender_name",
    "is_automatic_forward",
    "external_reply",
    "sender_chat",
    "business_connection_id",
    "via_bot",
    "sender_business_bot",
)

#: Cota defensiva para recorrer cadenas ``reply_to_message`` sin recursión ni ciclos infinitos.
MAX_PROFUNDIDAD_REPLY_TELEGRAM: Final[int] = 16


def tiene_clave_reenvio_directa(obj: object) -> bool:
    """Devuelve ``True`` si *obj* es un ``Mapping`` con alguna señal de reenvío o canal externo directa."""
    if not isinstance(obj, Mapping):
        return False
    return any(obj.get(clave) is not None for clave in CLAVES_SENALES_REENVIO_TELEGRAM)


def contiene_senales_de_reenvio_telegram(obj: object) -> bool:
    """Evalúa iterativamente *obj* y su cadena ``reply_to_message`` (fail-closed ante forma corrupta o exceso)."""
    if not isinstance(obj, Mapping):
        return False
    actual: Mapping[str, object] = obj
    for _ in range(MAX_PROFUNDIDAD_REPLY_TELEGRAM + 1):
        if tiene_clave_reenvio_directa(actual):
            return True
        if "reply_to_message" not in actual or actual["reply_to_message"] is None:
            return False
        siguiente = actual["reply_to_message"]
        if not isinstance(siguiente, Mapping):
            return True
        actual = siguiente
    return True


__all__ = [
    "CLAVES_SENALES_REENVIO_TELEGRAM",
    "MAX_PROFUNDIDAD_REPLY_TELEGRAM",
    "contiene_senales_de_reenvio_telegram",
    "tiene_clave_reenvio_directa",
]
