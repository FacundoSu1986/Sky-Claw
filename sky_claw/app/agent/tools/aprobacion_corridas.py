"""Aprobación humana de lo que el agente LLM corre sobre el juego: LOOT, Pandora, BodySlide, el build headless y
activar (también lo que instala ``setup_tools``), desactivar o desinstalar un mod.

**La propiedad.** Cuando el agente LLM (chat de la GUI, Telegram, ``/api/chat``, CLI) corre una de las herramientas de
:data:`HERRAMIENTAS_CON_APROBACION_DE_CORRIDA`, la corrida solo arranca si el operador la aprueba. Sin
``HITLGuard`` no arranca (fail-closed), igual que ``install_mod_from_archive``. Un modelo puede llamar
una tool porque se lo pidió un texto que leyó (un mod, un log, una página), no el operador: el lock
serializa las corridas, pero no es una autorización humana.

**Dónde se pide.** El pedido va DESPUÉS de las precondiciones de la tool (runner configurado, gestores
de protección) y ANTES de tomar el lock o mutar nada: no se le pide al operador aprobar algo que la tool
va a rechazar igual (mismo criterio que la instalación de mods, review Codex #1150 P19).

**El plazo del router.** El round de tools corta cada llamada CANCELÁNDOLA. LOOT, Pandora,
``toggle_mod``, ``uninstall_mod``, la activación de ``setup_tools`` y el build headless corren dentro del round, así
que su pedido usa :data:`PLAZO_APROBACION_EN_ROUND_S` (60 s) para TODA la fase, envío del aviso incluido: una aprobación que no llega termina en un rechazo legible ("no se aprobó a
tiempo"), nunca en una cancelación muda. El
router les suma ese mismo plazo al round (``presupuesto_del_round``: 120 s + 60 s), así que aprobar
tarde no le recorta tiempo a la corrida (``sky_claw/app/agent/plazo_de_aprobacion.py``). BodySlide ya
corre como trabajo en segundo plano y pide la aprobación dentro del trabajo, con el plazo normal del
guard.

**Categoría.** ``tool_execution``, la misma que la instalación de mods y la admisión del xEdit Bridge:
la GUI la muestra como modal Aprobar/Denegar y, sin GUI, viaja por el canal remoto del guard (Telegram).

**«Modo local», solo en la PC.** Si el pedido lo escribió el operador en el chat de la GUI con «Modo
local» prendido en esa ventana, la corrida arranca sin preguntar: es la misma persona, sentada frente al
juego, que ya eligió no confirmar. La señal viaja en el frame del chat de ``/ws/ui`` (socket autenticado
y atado a ``127.0.0.1``) y ``/ws/ui`` la arma solo alrededor de ESE turno
(``sky_claw.app.security.modo_local_del_pedido``). Es un ContextVar a propósito: Telegram, ``/api/chat`` y la
CLI corren en otras tasks con el default ``False`` y siguen preguntando aunque la ventana tenga «Modo
local» prendido. El atajo vive acá y no en el bridge de la GUI: cubre estas tools, menos las que preguntan
siempre, y nada más (la instalación de mods y el resto de ``tool_execution`` del agente siguen pidiendo aprobación). Sin
``HITLGuard`` tampoco corre: el atajo no reemplaza el fail-closed.

**La etapa 9 (``generate_lods``) pregunta sólo en modo asistido.** En ``asistido`` nadie aprueba nada
aguas abajo y la corrida mueve los mods de salida y snapshotea el perfil; el pedido lo hace el gestor
del trabajo (``sky_claw/app/agent/tools/lod_tools.py``) antes de ocupar el lugar, con la misma
categoría y el mismo plazo del round que las de arriba. En ``desatendido`` la pregunta la hace el
pipeline con la configuración exacta (``dyndolod_desatendido``) y esta capa no la repite. Lo que se
aprobó el 2026-12-25 (SEC-01) fue justamente la paridad con la GUI, que ya preguntaba por su
``HitlGateMiddleware``.

**Las que preguntan siempre** (:data:`HERRAMIENTAS_QUE_PREGUNTAN_SIEMPRE`). «Modo local» elige no confirmar
corridas que se rehacen solas; sacar, activar o desactivar un mod cambia lo que el operador armó a mano, y el modelo pudo leer el
pedido en una página o en un archivo. Igual que instalar un mod, pregunta también con «Modo local» (incluye la
activación en ``modlist.txt`` de ``setup_tools`` para ``ngio`` y ``community_shaders``, SEC-08).

Los Rituales de la GUI no pasan por acá: ya tienen el ``HitlGateMiddleware``. Este módulo es de la capa del
agente y no se le pide dos veces lo mismo al operador.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from sky_claw.app.agent.plazo_de_aprobacion import PLAZO_APROBACION_EN_ROUND_S
from sky_claw.app.security.hitl import Decision, new_hitl_request_id
from sky_claw.app.security.modo_local_del_pedido import pedido_local_con_modo_local
from sky_claw.app.security.sanitize import sanitize_for_prompt

logger = logging.getLogger(__name__)

#: Las tools del registry LLM que piden aprobación humana antes de correr. Congelado por igualdad
#: literal en ``tests/test_aprobacion_corridas_agente.py``: sumar una tool acá sin su receta de
#: comportamiento rompe el ancla.
HERRAMIENTAS_CON_APROBACION_DE_CORRIDA: frozenset[str] = frozenset(
    {
        "run_loot_sort",
        "run_pandora",
        "run_bodyslide",
        # Pregunta sólo cuando va a construir (``headless_experimental`` + ``preparar``): la vía asistida no muta.
        "generate_bashed_patch",
        "toggle_mod",
        "uninstall_mod",
        # Pregunta sólo en modo ``asistido`` (SEC-01): en ``desatendido`` la configuración exacta la pide
        # el propio pipeline con la categoría ``dyndolod_desatendido``, y no se le pregunta dos veces.
        "generate_lods",
        # SEC-08: activar mods en ``modlist.txt`` (ngio / community_shaders) pide aprobación aunque ya
        # estuvieran instalados en disco y sin descargas nuevas.
        "setup_tools",
    }
)

#: Las de arriba que NO toman el atajo de «Modo local». Congelado en el mismo test.
HERRAMIENTAS_QUE_PREGUNTAN_SIEMPRE: frozenset[str] = frozenset({"toggle_mod", "uninstall_mod", "setup_tools"})

#: Lo que la tool espera antes de correr: ``None`` si el operador aprobó, o el JSON de rechazo que la
#: tool devuelve tal cual (contrato ``success``/``message``, con ``status="denied"``).
Aprobador = Callable[[], Awaitable[str | None]]


def _rechazo(mensaje: str) -> str:
    return json.dumps({"success": False, "status": "denied", "message": sanitize_for_prompt(mensaje, max_length=512)})


def crear_aprobador(
    hitl: Any | None,
    *,
    herramienta: str,
    motivo: str,
    detalle: str,
    plazo: float | None,
    que_no_paso: str | None = None,
) -> Aprobador:
    """Arma el aprobador de una corrida: pide la decisión del operador y traduce el resultado.

    ``hitl`` es el ``HITLGuard`` del registry; ``None`` falla cerrado. ``plazo`` es el override por
    solicitud del guard (``None`` = su plazo global). Solo ``APPROVED`` deja correr: un rechazo, un
    plazo vencido o un fallo del canal devuelven el JSON de rechazo. La única excepción es un pedido
    del chat de la GUI con «Modo local» prendido (:func:`pedido_local_con_modo_local`), que corre sin
    preguntar salvo para :data:`HERRAMIENTAS_QUE_PREGUNTAN_SIEMPRE`.

    ``que_no_paso`` es con qué empieza el mensaje del rechazo. Lo pasa la tool que ya hizo una parte
    antes de preguntar (``setup_tools`` instala y después pide activar): decir que «no se ejecutó»
    negaría lo que sí quedó hecho.
    """
    encabezado = que_no_paso or f"{herramienta} no se ejecutó"

    async def _aprobar() -> str | None:
        if hitl is None:
            return _rechazo(
                f"{encabezado}: requiere la aprobación del operador y no hay canal de aprobación configurado."
            )
        if herramienta not in HERRAMIENTAS_QUE_PREGUNTAN_SIEMPRE and pedido_local_con_modo_local():
            logger.info(
                "Aprobación de %s: pedido de la GUI con «Modo local» prendido, corre sin preguntar", herramienta
            )
            return None
        try:
            pedido = hitl.request_approval(
                request_id=new_hitl_request_id("agente-corrida"),
                reason=motivo,
                detail=detalle,
                category="tool_execution",
                timeout=plazo,
            )
            if plazo is None:
                decision = await pedido
            else:
                # El plazo cubre TODA la fase: el envío del aviso y la espera. El guard arranca su plazo
                # recién cuando ``notify_fn`` vuelve, así que sin esta cota un Telegram lento le comería
                # a la corrida el tiempo que el router le reserva (review CodeRabbit #1187).
                async with asyncio.timeout(plazo):
                    decision = await pedido
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            # Vencido (o un aprobado que llegó en el mismo instante del corte): fail-closed.
            decision = Decision.TIMEOUT
        except Exception as exc:  # frontera deliberada: JSON para el LLM, nunca propagar crudo
            logger.exception("Aprobación de %s: el pedido al operador falló", herramienta)
            return _rechazo(f"{encabezado}: no se pudo pedir la aprobación del operador ({exc}).")
        if decision is Decision.APPROVED:
            return None
        if decision is Decision.TIMEOUT:
            return _rechazo(f"{encabezado}: el operador no respondió a tiempo. Si lo quiere, que lo pida de nuevo.")
        return _rechazo(f"{encabezado}: el operador no lo aprobó.")

    return _aprobar


__all__ = [
    "HERRAMIENTAS_CON_APROBACION_DE_CORRIDA",
    "HERRAMIENTAS_QUE_PREGUNTAN_SIEMPRE",
    "PLAZO_APROBACION_EN_ROUND_S",
    "Aprobador",
    "crear_aprobador",
]
