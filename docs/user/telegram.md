# Telegram

> **Audiencia:** operadores que quieren interacción remota y HITL.
>
> **Estado:** Implementado mediante polling; existe además un gateway Node
> separado para el bridge de frontend.
>
> **Fuentes canónicas:** `sky_claw/app/modes/telegram_mode.py`,
> `sky_claw/app/comms/telegram_polling.py` y
> `sky_claw/app/comms/telegram_gateway_node/`.
>
> **Última verificación:** 2026-07-25 sobre `origin/main` `c6ab35e`.
>
> **Ampliación:** 2026-10-11 (#706) — contrato de flood-control **coordinado** entre
> corrutinas del mismo bot; no implica reverificación integral del resto del
> documento.

## Configuración

Guardar `telegram_bot_token` en el keyring del sistema y
`telegram_chat_id` en configuración. El modo recibe también
`--operator-chat-id`; sin un operador autorizado, las aprobaciones se rechazan
en forma cerrada.

```powershell
python -m sky_claw --mode telegram --operator-chat-id 123456789
```

No copiar tokens en la línea de comandos, commits o logs.

## Ruta vigente del modo

`_run_telegram()` construye `TelegramWebhook` y `TelegramPolling`, valida
router, sesión y gateway de red, y mantiene el polling hasta cancelación. El gateway Node es otro borde de comunicaciones; no es una precondición declarada
por `_run_telegram()`.

## Empezar una charla nueva

Escribí `/nueva`. Borra lo que el asistente recuerda de la charla de Telegram y no se puede
deshacer. No toca tus mods, las aprobaciones pendientes ni la charla de la ventana. Si había una
respuesta en camino, igual te llega, pero ya no queda en la charla nueva.

## Lifecycle visible de aprobaciones HITL

Una solicitud pendiente se muestra con botones inline **Aprobar** y **Denegar**.
Los botones transportan un token efímero, aleatorio y acotado al protocolo de
Telegram; el `request_id` interno completo nunca se embebe en `callback_data`.
Los comandos textuales `/approve` y `/deny` siguen aceptando el `request_id`
literal después de un espacio único como separador canónico, y preservan sus
espacios internos y su Unicode. Si un ID es muy largo, el texto visible muestra
sólo un prefijo bounded y una huella SHA-256; el ID completo permanece intacto
en el guard y el registry.

Cuando `HITLGuard` alcanza una decisión terminal, el mensaje original se actualiza
y deja de tener botones accionables, incluso si la resolución provino de un
comando textual, otra interfaz válida o un timeout:

| Estado | Presentación |
|---|---|
| Pendiente | Prompt HITL con botones **Aprobar** y **Denegar** |
| Aprobada | `✅ Solicitud aprobada`, sin botones |
| Denegada | `❌ Solicitud denegada`, sin botones |
| Expirada | `⌛ Solicitud expirada`, sin botones |
| Cancelada o invalidada | Estado no accionable, sin botones |

La interfaz de Telegram sólo refleja la decisión autoritativa del guard. Un
callback tardío no puede reabrir una solicitud ni cambiar una decisión terminal.

## Flood-control y envíos concurrentes

Telegram responde **HTTP 429 + `retry_after`** cuando una ráfaga excede sus límites.
Los envíos de mensajes reintentan de forma acotada —hasta 3 reintentos además del intento inicial;
el transporte sólo intenta otro envío si `retry_after` no supera 30 s—. Antes de cada intento espera
el *cooldown* compartido vigente y falla sin solicitar la red si la espera excede el presupuesto del
llamador. El transporte **coordina esa espera entre todas las corrutinas del mismo bot**:

- el límite de 30 s (`_RETRY_AFTER_MAX_SEGUNDOS`) determina exclusivamente si se realiza un nuevo
  reintento ante una respuesta 429, no la duración de cada suspensión ni el límite del *cooldown* compartido;
- un 429 publica un *cooldown* con **reloj monotónico** que retiene íntegramente el deadline del
  servidor (acotado a una política de sanidad de 24 h); los llamadores operan bajo presupuestos
  finitos (90 s acumulados de cooldown para texto, 10 s para acknowledgements de callback, o el
  remanente de `MAX_UPLOAD_TOTAL_SECONDS` para documentos) para fallar rápido determinísticamente
  sin colgar la tarea ni golpear prematuramente la API;
- la espera reevalúa el deadline en bucle tras cada suspensión, de modo que extensiones intercaladas
  concurrentes se honran efectivamente antes de llegar a la red;
- el presupuesto acumulado de cooldown para mensajes multichunk contabiliza únicamente el tiempo
  efectivamente dormido en cooldown, sin descontar la espera del rate limit local ni la latencia HTTP de la red;
- el aviso cubre el alcance global del bot: un 429 no informa cuál de los dos límites se excedió,
  así que se converge al mayor de forma conservadora;
- dos 429 concurrentes convergen en el deadline **más lejano** (un aviso nuevo nunca acorta uno
  vigente), la espera es cancelable y no hay lock sostenido durante una petición de red;
- los mensajes divididos en fragmentos (*multichunk*) comparten un presupuesto acumulado de
  cooldown único a nivel de `send()`; si un fragmento agota el presupuesto, se reportan las
  entregas parciales y se preserva el error tipado sin fabricar éxito;
- en `send_document`, si el cooldown activo excede el presupuesto disponible de la operación, el
  fallo se clasifica como `TelegramUploadTimeoutError`;
- las vías HITL (`editMessageText` y `answerCallbackQuery`) acotan su espera con presupuesto finito
  (10 s para acknowledgements de callback) para no bloquear el event loop ni el cliente de Telegram;
- **un 429 nunca cuenta como mensaje entregado**: no ocupa un cupo del rate limit local (20
  mensajes/minuto por chat) ni produce una identidad de mensaje, y una ráfaga que agota los
  reintentos termina en `TelegramRateLimitError` con el `retry_after` real — nunca en un éxito fabricado.

Contrato para quien consuma estas notificaciones (fase T3), con los reintentos ya
agotados: una actualización **no crítica** (progreso, estado de LOD, seguimiento) se
**descarta explícitamente** —su validez caduca dentro de la ventana de flood-control,
así que no se reprograma—; un evento **terminal** (fallo o completitud de un ritual)
se reporta además por una vía que no compita por el mismo chat (estado del pipeline en
la GUI/CLI) y, sólo si el caller tiene cola propia, puede reprogramarse **una** vez de
forma acotada. Está prohibido reintentar sin límite y tratar el 429 como entrega.

## Verificación segura


1. Probar con un chat de operador controlado.
2. Confirmar que un remitente distinto es rechazado.
3. Solicitar una acción no destructiva.
4. Verificar que una operación HITL no continúa sin aprobación explícita.
5. Detener con `Ctrl+C` y comprobar el cierre del polling.
