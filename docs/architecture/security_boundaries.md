# Fronteras de seguridad

> **Estado:** controles implementados y límites parciales.
>
> **Audiencia:** desarrolladores, operadores y agentes.
>
> **Fuentes canónicas:** `sky_claw/app/security/`, `sky_claw/config.py`
> y callers productivos.
>
> **Última verificación:** 2026-07-25 sobre `origin/main` `c6ab35e`.
>
> **Sincronización parcial xEdit LLM:** 2026-09-04 sobre `main` `10354c2b` (#548);
> limitada a la frontera read-only de `run_xedit_script`. No reverifica el resto.

> **Sincronización parcial contrato `summary`:** 2026-10-12 sobre `main` `da738b7`
> (#549); limitada a la lectura de `SUMMARY` en `run_xedit_script` y
> `ConflictAnalyzer.analyze`. No reverifica el resto.

## Entradas y controles

| Frontera | Control principal |
|---|---|
| Paths | `PathValidator`, `assert_safe_component` y validators específicos |
| Egress | `NetworkGateway.authorize()` / `request()` cuando está inyectado |
| Secrets | keyring del SO; vault cifrado para el flujo que lo cablea |
| LLM | schemas Pydantic, sanitización y guardrails |
| Tools | allowlist por sesión, locks y middleware de ruta |
| WebSocket | tokens y comparaciones seguras según flujo |
| MO2 | profile explícito, broker loopback y attestation/canary |

## HITL

HITL es una propiedad de un camino concreto:

- descargas externas y handlers que reciben `HITLGuard`;
- middleware de rituales destructivos;
- promoción post-run del sandbox.

La capa de tools del LLM no tiene HITL general: su política base es lock-only,
pero un handler puede recibir un gate explícito, como ocurre con
`download_mod`. `run_loot_sort`, `run_pandora`, `run_bodyslide`, `toggle_mod`, `uninstall_mod`,
`generate_lods` en modo asistido, la activación en `modlist.txt` de `setup_tools` (`ngio` y `community_shaders`, SEC-08) y el build headless
de `generate_bashed_patch` (ADR 0020; su vía asistida no muta y no pregunta) también lo tienen: piden aprobación (categoría `tool_execution`, prefijo `agente-corrida`)
después de sus precondiciones y antes del lock, y fallan cerrado sin guard, ante
un rechazo, un timeout o un error del canal. LOOT, Pandora, `toggle_mod`, `uninstall_mod`, la activación de `setup_tools`, la etapa 9 asistida y el build headless esperan la aprobación
como máximo 60 s, contando también el envío del aviso, y el router les suma esos
60 s a su ronda de tools (120 s + 60 s,
`presupuesto_del_round`), así que aprobar tarde no le recorta tiempo a la corrida
(el build headless suma además los 240 s de su propio límite);
BodySlide pregunta
dentro de su trabajo en segundo plano. «Modo local» deja correr sin preguntar a LOOT, Pandora, BodySlide,
el build headless y la etapa 9 asistida solo cuando el pedido sale del chat de la GUI con el toggle prendido: la GUI manda el
toggle en el frame de `/ws/ui` y el daemon arma un ContextVar
(`modo_local_del_pedido`) solo para ese turno. Telegram, `/api/chat` y la CLI corren
en otras tasks y siguen preguntando; el atajo cubre estas cinco tools y no el resto de
`tool_execution` del agente: `toggle_mod`, `uninstall_mod` y la activación de `setup_tools` preguntan siempre, igual que instalar un mod.
Con los mods ya activos `setup_tools` no pregunta, porque no cambia nada.
Lo desinstalado no se borra: va a la papelera de Sky-Claw y `restore_mod` lo devuelve
(sin aprobación, porque no borra ni pisa nada). Siguen sin
aprobación `generate_bashed_patch` en su vía asistida y `run_xedit_script` (read-only). No
documentar “todo es HITL” ni “todo es autónomo”.

**`generate_lods` (etapa 9) se sumó el 2026-12-25 — SEC-01.** Auditoría:
[`../audits/2026-12-25_auditoria_capacidades_agente_llm.md`](../audits/2026-12-25_auditoria_capacidades_agente_llm.md).
La tool llamaba `servicio.execute` directo y saltaba el `HitlGateMiddleware` que la GUI sí
atraviesa, así que en modo `asistido` no había autorización humana entre el pedido del modelo
—que puede venir de un texto que leyó— y una corrida que snapshotea el perfil, aparta los mods de
salida y publica. La compuerta vive en el gestor del trabajo
(`sky_claw/app/agent/tools/lod_tools.py`, `_rechazo_antes_de_lanzar`) —dueño del recurso, no el
cableado—, corre después del checklist y de la evidencia de etapas previas y antes de
`create_task`, y su detalle dice qué pasa con los mods de LOD anteriores si la corrida falla y si termina bien. Antes de
preguntar prueba el backend (H-6/B-3: no se aprueba una corrida que no puede arrancar) y después de
la respuesta vuelve a mirar el apagado: el «sí» del operador no alcanza si la app se está cerrando.
En `desatendido` no pregunta: ahí la configuración exacta la pide el pipeline con la categoría
`dyndolod_desatendido`, después de su propio preflight.
Ancla: `tests/test_etapa9_pide_aprobacion.py`.

## xEdit del agente LLM: read-only con pre-staging canónico (#548)

La tool `run_xedit_script` que expone el agente LLM es **read-only**. Su frontera
vigente (verificada en `sky_claw/app/agent/tools/xedit_readonly_tool.py`,
`xedit_policy.py` y `schemas.py`):

- **capacidad read-only**: sólo diagnósticos xEdit bundleados, no scripts arbitrarios
  ni mutantes;
- **schema y runtime comparten la misma política de nombres**
  (`XEDIT_AGENT_ALLOWED_SCRIPT_NAMES` / `XEditAnalysisParams`): el schema anuncia
  exactamente lo que la ejecución acepta;
- **fallo cerrado ante nombres desconocidos**, tanto en la validación del schema como
  en el handler;
- **pre-staging canónico obligatorio** antes de ejecutar: el handler exige que el
  runner exponga `ensure_scripts_staged()` y lo invoca sobre el script; si el método
  no es invocable, queda bloqueado (fail-closed). Limitación conocida: el handler
  **ignora el resultado** de `ensure_scripts_staged()` y luego ejecuta por nombre de
  archivo, de modo que no hay atestación en el lanzamiento de que los bytes ejecutados
  sean los stageados (ventana TOCTOU). Es pre-staging canónico, **no** provenance
  verificada; cerrar esa ventana requiere atestación en el lanzamiento (pendiente);
- **parsing por protocolo** para cada script.

Esto **no** significa que todas las rutas internas de xEdit sean read-only: los
rituales/orquestador ejecutan xEdit mutante por otra frontera
(`XEditPipelineService`, con lock, journal y rollback), con contratos distintos.
Ancla: `tests/test_xedit_agent_readonly_policy.py`.

El contrato del payload `list_all_conflicts.pas` (#549) es coherente entre sus dos
lectores: `ConflictAnalyzer.analyze` (superficie GUI/orquestador) y `run_xedit_script`
(superficie del agente LLM) exigen que el `SUMMARY` exista y que su conteo cierre contra
los conflictos parseados, y fallan cerrado si no. La diferencia deliberada es la
compatibilidad: sólo la tool del agente acepta un `XEditResult` preparseado por un
adapter heredado sin stdout, y ahí la ausencia de resumen se representa de forma
explícita — `summary` es `None`, clave siempre presente, y no un `{}` que simule un
resumen validado. La lectura de `parse_summary_line` está anclada por censo AST en
`tests/test_xedit_summary_contract_invariant.py`: un consumidor nuevo del protocolo no
puede heredar la rama ambigua en silencio.

## Secrets

La configuración de runtime de proveedores/Nexus/Telegram se obtiene
principalmente de keyring. `CredentialVault` es un almacén separado y sólo
participa donde el caller lo inyecta. Nunca documentar un secreto real ni
recomendar guardarlo en TOML plano.

## Garantías parciales

Un control definido pero no inyectado en el caller productivo no protege ese
camino. Las auditorías de seguridad son evidencia fechada; esta página debe
actualizarse desde código y tests cuando sus hallazgos cambien.
