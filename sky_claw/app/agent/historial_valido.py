"""Empareja llamadas a herramientas y resultados antes de enviar el historial al LLM.

Las APIs rechazan con 400 un ``tool_result`` sin el ``tool_use`` inmediatamente anterior,
y un ``tool_use`` sin su ``tool_result`` inmediatamente posterior. El historial puede
llegar roto por varios caminos: el ``LIMIT`` de la carga, la ventana del loop, el
presupuesto de tokens, o un turno que murió con la herramienta a medio correr. Como la
fila rota queda en la base, el chat seguía fallando en los mensajes siguientes.

En vez de cuidar cada recorte por separado, el router pasa por acá justo antes de
enviar: un recorte nuevo queda cubierto sin tocarlo.
"""

from __future__ import annotations

from typing import Any

#: Resultado de reemplazo para una llamada que quedó sin respuesta. No dice "falló": la
#: herramienta pudo haber llegado a modificar algo antes de la interrupción.
RESULTADO_NO_REGISTRADO = (
    "[Sin resultado registrado] La ejecución se interrumpió y no se sabe si llegó a "
    "completarse. Verificá el estado actual antes de repetirla."
)

#: En modo XML el router devuelve el resultado de la herramienta como texto de usuario.
_PREFIJOS_DE_HERRAMIENTA_XML = ("[Tool Result]", "[Tool Error]")


def _es_tipo(bloque: Any, tipo: str) -> bool:
    return isinstance(bloque, dict) and bloque.get("type") == tipo


def _es_pregunta(mensaje: dict[str, Any]) -> bool:
    """Mensaje de usuario que no es (solo) la respuesta de una herramienta."""
    contenido = mensaje["content"]
    if mensaje["role"] != "user":
        return False
    if isinstance(contenido, str):
        return not contenido.startswith(_PREFIJOS_DE_HERRAMIENTA_XML)
    return not any(_es_tipo(b, "tool_result") for b in contenido)


def _desde_la_primera_pregunta(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Descarta el turno cortado del inicio; si no hay ninguna pregunta, no toca nada."""
    inicio = next((i for i, m in enumerate(messages) if _es_pregunta(m)), 0)
    return [m for m in messages[:inicio] if m["role"] == "system"] + messages[inicio:]


def emparejar_herramientas(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Devuelve una copia de ``messages`` que las APIs aceptan; no muta la entrada.

    - Un turno cortado al inicio de la ventana se descarta hasta la primera pregunta.
    - Un ``tool_result`` sin su llamada se quita.
    - Una llamada sin resultado recibe :data:`RESULTADO_NO_REGISTRADO`.
    - Una llamada sin ``id`` o sin ``name`` se quita: no hay forma de emparejarla.
    """
    salida: list[dict[str, Any]] = []
    pendientes: list[str] = []

    def completar(resultados: list[dict[str, Any]]) -> list[dict[str, Any]]:
        respondidos = {b["tool_use_id"] for b in resultados}
        return resultados + [
            {"type": "tool_result", "tool_use_id": i, "content": RESULTADO_NO_REGISTRADO}
            for i in pendientes
            if i not in respondidos
        ]

    for mensaje in _desde_la_primera_pregunta(messages):
        contenido = mensaje["content"]
        bloques = contenido if isinstance(contenido, list) else None
        resultados = [b for b in bloques or [] if _es_tipo(b, "tool_result") and b.get("tool_use_id") in pendientes]
        if pendientes:
            completos = completar(resultados)
            pendientes = []
            if bloques is None or not resultados:
                salida.append({"role": "user", "content": completos})
                resultados = []
            else:
                resultados = completos

        if bloques is None:
            salida.append(mensaje)
            continue

        otros = [
            b
            for b in bloques
            if not _es_tipo(b, "tool_result") and not (_es_tipo(b, "tool_use") and not (b.get("id") and b.get("name")))
        ]
        # La API exige que los resultados encabecen el mensaje.
        if resultados or otros:
            salida.append({**mensaje, "content": resultados + otros})
        pendientes = [b["id"] for b in otros if _es_tipo(b, "tool_use")]

    if pendientes:
        salida.append({"role": "user", "content": completar([])})
    return salida
