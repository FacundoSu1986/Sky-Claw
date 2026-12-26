"""«Nueva charla»: el comando y los textos que comparten todas las superficies del chat.

``LLMRouter.chat`` reconoce el comando, así que Telegram, ``/api/chat``, la consola y el gateway Node lo
tienen sin cablear nada. La ventana lo reconoce antes de enviarlo, porque además limpia lo que se ve.
"""

from __future__ import annotations

#: El que se le muestra al usuario. Telegram solo admite minúsculas, dígitos y guion bajo en un comando.
COMANDO_NUEVA_CHARLA = "/nueva"

_COMANDOS = frozenset({COMANDO_NUEVA_CHARLA, "/nueva_charla", "/nueva charla", "nueva charla"})

RESPUESTA_NUEVA_CHARLA = "✨ Empezamos una charla nueva: borré la anterior. Esto no toca tus mods."

AVISO_NO_SE_PUDO_BORRAR = (
    "⚠️ No pude empezar una charla nueva: la anterior sigue como estaba. Probá de nuevo en unos segundos."
)

AVISO_CHARLA_LLENA = (
    "⚠️ Esta charla ya es demasiado larga para seguir. Empezá otra con el botón «Nueva charla» de la ventana "
    f"o escribiendo {COMANDO_NUEVA_CHARLA}. Esto no toca tus mods."
)


def es_comando_nueva_charla(texto: str) -> bool:
    """El mensaje ENTERO es el comando. «Nueva charla sobre SkyUI» es una frase para el agente."""
    return " ".join(texto.split()).casefold() in _COMANDOS
