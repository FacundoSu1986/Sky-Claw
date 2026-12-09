"""«Liberar cuarentena» desde la GUI (rig MVP 2026-12-07, P12).

Cuando un Sky-Claw anterior se cerró sin limpiar, el siguiente arranque reclama su lock y deja la instancia de MO2 en
cuarentena aunque no haya ningún trabajo en curso. Antes la única salida era cerrar Sky-Claw y correr
``--mode vfs-quarantine``. Ahora el panel de la etapa 9 ofrece «Liberar cuarentena» SÓLO en ese caso (sin job y sin
trabajos activos: :attr:`VfsExecutionBroker.cuarentena_liberable_por_el_operador`) y, con la evidencia que el
operador escribe, llama a ``AppContext.liberar_cuarentena_vfs``, que vuelve a comprobarlo todo (fail-closed).

No importa NiceGUI para poder testearse en unidad.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from sky_claw.app.gui.controllers.ritual_runner import STORE_KEY_RITUAL_FEEDBACK

if TYPE_CHECKING:
    from sky_claw.app.gui.state.reactive_store import ReactiveStore

logger = logging.getLogger(__name__)

MENSAJE_LIBERADA = "Cuarentena liberada. Sky-Claw ya puede lanzar herramientas en esta instancia de MO2."
MENSAJE_FALTA_EVIDENCIA = "Escribí qué verificaste antes de liberar la cuarentena."
MENSAJE_EN_CURSO = "Ya se está liberando la cuarentena; esperá el resultado."
MENSAJE_SIN_CONTEXTO = "Sky-Claw todavía está arrancando: probá de nuevo en unos segundos."

# Single-flight de proceso (como «Habilitar orden de carga»): un doble clic no corre dos liberaciones a la vez. La GUI
# corre en un único event loop, así que comprobar y marcar antes del primer ``await`` es atómico.
_EN_CURSO: set[str] = set()
_CLAVE_EN_CURSO = "cuarentena"


async def liberar_cuarentena(evidencia: str, *, store: ReactiveStore, app_context: Any) -> bool:
    """Libera la cuarentena del lock huérfano con la evidencia del operador y lo cuenta en el feedback.

    Devuelve ``True`` si quedó liberada. Cualquier rechazo (sin evidencia, otra clase de cuarentena, error de disco)
    deja la instancia aislada y lo dice.
    """
    texto = (evidencia or "").strip()
    if not texto:
        store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_FALTA_EVIDENCIA, "type": "warning"})
        return False
    liberar = getattr(app_context, "liberar_cuarentena_vfs", None)
    if not callable(liberar):
        store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_SIN_CONTEXTO, "type": "warning"})
        return False
    if _CLAVE_EN_CURSO in _EN_CURSO:
        store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_EN_CURSO, "type": "warning"})
        return False
    _EN_CURSO.add(_CLAVE_EN_CURSO)
    try:
        await liberar(texto)
    except Exception as exc:
        logger.exception("No se pudo liberar la cuarentena desde la GUI")
        store.set(
            STORE_KEY_RITUAL_FEEDBACK,
            {"text": f"La cuarentena sigue activa: {exc}", "type": "negative"},
        )
        return False
    finally:
        _EN_CURSO.discard(_CLAVE_EN_CURSO)
    store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": MENSAJE_LIBERADA, "type": "positive"})
    return True
