"""La traba de BodySlide en «Forjar Cuerpos»: qué quedó pendiente y el botón que lo resuelve.

Si la configuración de BodySlide cambia después de una construcción cortada, o si el corte fue con BodySlide en marcha,
Sky-Claw no pisa nada y no vuelve a construir. La salida era ``--mode bodyslide-recovery``, con Sky-Claw cerrado. Acá el
usuario confirma y ``AppContext`` hace lo mismo en el acto, con las mismas pruebas.

El botón se ofrece solo cuando puede funcionar; si no, el panel dice qué hacer. La evidencia es un texto fijo: lo que la
CLI le pide verificar al operador (que la construcción haya terminado, que BodySlide esté cerrado, que el dueño de la
corrida haya muerto) acá lo comprueba el programa. El agente del chat no tiene esta acción. Ancla:
``tests/test_bodyslide_boton_destrabar.py``.

No importa NiceGUI para poder testearse en unidad.
"""

from __future__ import annotations

import itertools
import logging
from typing import TYPE_CHECKING, Any, Final

from sky_claw.app.gui.controllers.ritual_runner import (
    STORE_KEY_RITUAL_FEEDBACK,
    soltar_single_flight_de_rituales,
    tomar_single_flight_de_rituales,
)
from sky_claw.local.tools.bodyslide_journal import TEXTO_DEL_BOTON_DE_RESTAURAR as TEXTO_DEL_BOTON
from sky_claw.local.tools.bodyslide_operador import AccionDelOperadorRechazadaError

if TYPE_CHECKING:
    from sky_claw.app.gui.state.reactive_store import ReactiveStore

logger = logging.getLogger(__name__)

#: ``{"avisos": [...], "pendientes": [...], "restaurable": bool}`` o ``None``. Es de la instalación, no de una pestaña.
STORE_KEY_BODYSLIDE_TRABA: Final[str] = "bodyslide_traba"

#: Turno de la lectura que está publicada. Las lecturas se cruzan (abrir la tarjeta, restaurar) y gana la que empezó último.
_STORE_KEY_TURNO: Final[str] = "bodyslide_traba_turno"
_turnos = itertools.count(1)

#: Lo que queda en el registro ``CRITICAL``: quién lo pidió y desde dónde, sin atribuirle nada que no haya comprobado.
EVIDENCIA_DE_LA_VENTANA: Final[str] = f"el usuario confirmó «{TEXTO_DEL_BOTON}» en la ventana de Sky-Claw"

MENSAJE_SIN_CONTEXTO = "Sky-Claw todavía está arrancando: probá de nuevo en unos segundos."
MENSAJE_OCUPADO = "Ya hay un ritual en curso o esperando aprobación. Esperá a que termine."


def _avisar(store: ReactiveStore, texto: str, tipo: str) -> None:
    store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": texto, "type": tipo})


def _oracion(texto: str) -> str:
    """Con un solo punto final: el motivo puede traer el suyo."""
    return f"{texto.rstrip('.')}."


def _publicar(store: ReactiveStore, avisos: list[str], pendientes: list[str], restaurable: bool) -> None:
    """ÚNICO punto que escribe ``STORE_KEY_BODYSLIDE_TRABA``."""
    hay = bool(avisos or pendientes)
    store.set(
        STORE_KEY_BODYSLIDE_TRABA,
        {"avisos": avisos, "pendientes": pendientes, "restaurable": restaurable} if hay else None,
    )


async def mirar_traba(*, store: ReactiveStore, app_context: Any) -> None:
    """Lee qué dejó pendiente BodySlide y lo publica para el panel. Nunca levanta.

    Una lectura fallida se loguea y deja lo que ya se mostraba: el botón vuelve a comprobar todo antes de tocar nada.
    Una que empezó antes que la ya publicada se descarta: volvería a mostrar una traba que se acaba de resolver.
    """
    leer = getattr(app_context, "estado_de_bodyslide", None)
    if not callable(leer):
        return
    turno = next(_turnos)
    try:
        estado = await leer()
    except Exception:
        logger.exception("No se pudo leer si BodySlide quedó trabado")
        return
    if turno < store.get(_STORE_KEY_TURNO, 0):
        return
    store.set(_STORE_KEY_TURNO, turno)
    avisos = list(getattr(app_context, "avisos_de_bodyslide", ()))
    _publicar(store, avisos, list(estado.mensajes), estado.restaurable)


def traba_de_bodyslide(store: ReactiveStore) -> dict[str, Any] | None:
    """Lo que dibuja el panel, o ``None`` si no hay nada que decir."""
    traba = store.get(STORE_KEY_BODYSLIDE_TRABA)
    if not traba:
        return None
    return {"mensajes": [*traba["avisos"], *traba["pendientes"]], "restaurable": traba["restaurable"]}


def hay_avisos_de_bodyslide(store: ReactiveStore) -> bool:
    """Si hay avisos que el usuario puede cerrar. Lo pendiente no se cierra: se va cuando se resuelve."""
    return bool((store.get(STORE_KEY_BODYSLIDE_TRABA) or {}).get("avisos"))


def descartar_avisos(*, store: ReactiveStore, app_context: Any) -> None:
    """El usuario ya leyó lo que el arranque resolvió: no se le repite en esta sesión."""
    if app_context is not None:
        app_context.avisos_de_bodyslide = ()
    traba = store.get(STORE_KEY_BODYSLIDE_TRABA)
    if traba:
        _publicar(store, [], traba["pendientes"], traba["restaurable"])


async def volver_a_la_config_anterior(*, store: ReactiveStore, app_context: Any) -> bool:
    """Copia la configuración actual de BodySlide, repone la de antes de construir y lo cuenta en el feedback.

    Devuelve ``True`` solo si quedó repuesta. Un rechazo dice que no se cambió nada; cualquier otro fallo dice que no se
    pudo confirmar, porque la copia o la autorización pueden haber quedado hechas.
    """
    restaurar = getattr(app_context, "restaurar_config_de_bodyslide", None)
    if not callable(restaurar):
        _avisar(store, MENSAJE_SIN_CONTEXTO, "warning")
        return False
    if not tomar_single_flight_de_rituales(store, "bodyslide"):
        _avisar(store, MENSAJE_OCUPADO, "warning")
        return False
    hecho = False
    try:
        texto = await restaurar(EVIDENCIA_DE_LA_VENTANA)
        hecho = True
        _avisar(store, texto, "positive")
    except AccionDelOperadorRechazadaError as exc:
        _avisar(store, _oracion(f"No se cambió nada: {exc}"), "warning")
    except Exception as exc:
        logger.exception("No se pudo confirmar la vuelta a la configuración anterior de BodySlide")
        _avisar(
            store,
            _oracion(f"No se pudo confirmar que BodySlide volviera a la configuración anterior: {exc}"),
            "negative",
        )
    finally:
        soltar_single_flight_de_rituales(store)
    await mirar_traba(store=store, app_context=app_context)
    return hecho
