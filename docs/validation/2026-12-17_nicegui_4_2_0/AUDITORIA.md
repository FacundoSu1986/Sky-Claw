=== AUDITORÍA FINAL ETAPA 1 — 2026-12-17T17:12:40-03:00 ===
=== GIT ===
## HEAD (no branch)
worktree_HEAD=8770219abcfc4e76e7a9ab3e1112ce22f2727550
origin_main=e88b186a9ead679db8ea72ef06ff7fc3a587a48e
main_HEAD=8a577fcf5f8fe04a51ecf1bed41189bfaf2975dc
main_tracked_status=
main_untracked=115
validated_8770219a_ancestor_of_origin_main=YES
1214_b2250ad8_ancestor_of_origin_main=YES
1218_f9115f4e_ancestor_of_origin_main=YES
origin_main_log:
e88b186a fix(pandora): fijar y restaurar el Settings.json de Pandora 5 y sembrar ActiveMods (#1215)
8770219a docs(agents): recortar «Contratos vigentes» de AGENTS.md a propiedad + ancla (#1221)
7fe14d25 docs: ordenar la raíz del repo y corregir rutas de source_of_truth (#1220)
f9115f4e fix(dag): evaluar etapa 6 con captura compartida en etapa 9 y Synthesis (D4) (#1218)
3b7c5395 feat(grass): PR-L estado y activación del caché de pasto por perfil (#1212)
=== VERSIONES ===
python 3.11.9
nicegui 4.2.0
meteorjson 3.13.0
orjson_spec None
socketio 5.16.3
engineio 4.13.3
=== APP LOG ===
json_lines=145 unparsed=0
by_level={'INFO': 136, 'WARNING': 9}
traceback_records=0
  2026-12-17T20:02:27Z WARNING SkyClaw.AuthToken :: Token file not found at G:\Tests_Agentes\deepseek\skyclaw_rig_2026-12-17\etapa1_nicegui\home\.sky_claw\tokens\ws_auth_token
  2026-12-17T20:02:27Z WARNING SkyClaw.AgentComm :: Daemon connection lost (AuthError). Reconnecting in 2.0s...
  2026-12-17T20:02:27Z WARNING sky_claw :: LLM provider config error: No API key found for provider 'deepseek'. Checked keyring keys: 'deepseek_api_key' and 'llm_api_key'. — falling back to Ollama
  2026-12-17T20:02:27Z WARNING sky_claw :: Database empty and Nexus API key missing; importing local MO2 identity without remote enrichment
  2026-12-17T20:02:27Z WARNING sky_claw.app.orchestrator.sync_engine :: Nexus enrichment disabled; importing local MO2 identity only
  2026-12-17T20:02:27Z WARNING sky_claw.local.mo2.vfs_broker :: El MO2 bridge instalado (G:\SkyClaw_R0_Rig_G\mo2\plugins\skyclaw_bridge\bridge_config.json) busca el descriptor del broker en G:\SkyClaw_R0_Rig_G\home\.sky_claw\vfs_bridge\mo2-e51d9782e19a167d\mo2-e51d9782e19a167d.json, pero este broker lo publica en G:\Tests_Agentes\deepseek\skyclaw_rig_2026-12-17\etapa1_nicegui\home\.sky_claw\vfs_bridge\mo2-e51d9782e19a167d\mo2-e51d9782e19a167d.json: se instaló con otro perfil de usuario (USERPROFILE) que el que corre Sky-Claw.
  2026-12-17T20:02:27Z WARNING SkyClaw.DatabaseLifecycle :: Recovering from orphaned WAL file at G:\Tests_Agentes\deepseek\skyclaw_rig_2026-12-17\etapa1_nicegui\run\sky_claw_state.db (wal=True, shm=True)
  2026-12-17T20:02:27Z WARNING SkyClaw.AuthToken :: Token file not found at G:\Tests_Agentes\deepseek\skyclaw_rig_2026-12-17\etapa1_nicegui\home\.sky_claw\tokens\ws_auth_token
  2026-12-17T20:02:27Z WARNING SkyClaw.Interface :: RCA: Enlace con Gateway perdido (AuthError: No auth token available for handshake to 'ws://127.0.0.1:18789'; AuthTokenManager.generate() must run before this client connects). Reconectando silenciosamente en 2.0s...
=== TARGET PATTERNS (log final) ===
add_sass=0
add_scss=0
meteorjson=0
Traceback=0
ERROR=3
CRITICAL=0
Quasar=0
Vue 3=0
Tailwind=0
socket.io=0
serialization=0
serializ=0
=== STDOUT/STDERR ===
stderr_bytes=0
stdout_bytes=39278
=== EXIT / POST ===
﻿finished_at=2026-12-17T17:10:05.1304831-03:00
exit_code=0
elapsed_seconds=459.7
﻿=== 2026-12-17T17:10:42.2098764-03:00 ===
=== proceso Sky-Claw ===
NINGUNO
=== puertos 8080/8765 ===
NINGUNO
=== ventana Firefox Sky-Claw ===
NINGUNA
=== gui_process_end.txt ===
finished_at=2026-12-17T17:10:05.1304831-03:00
exit_code=0
elapsed_seconds=459.7
=== CONSOLA (captura ui_printwindow.png) ===
0 errores rojos; 2 advertencias amarillas de Firefox atribuidas a nicegui.js:2:11:
  - MouseEvent.mozPressure está obsoleto. Use PointerEvent.pressure en su lugar.
  - MouseEvent.mozInputSource está obsoleto. Use PointerEvent.pointerType en su lugar.
Sin texto nuevo en consola al hacer clic (normal: la app no loguea cada interacción en el navegador).
=== USUARIO ===
Confirmó navegación Panel/Mods/Conflictos/Descargas/Ajustes (logs de attempt4), toggle Confirmar<->Modo local,
diálogo Cerrar Sky-Claw abre / Cancelar cierra / reabre, y cierre con Cerrar Sky-Claw -> Cerrar.
F12: sin errores rojos de JS/WebSocket; solo las 2 advertencias amarillas de arriba.
=== OBSERVACIÓN DEL OPERADOR (cierre) ===
En la corrida final no apareció el cartel 'Cerrando Sky-Claw… Podés cerrar esta pestaña' que sí vio antes;
el cierre fue limpio igualmente: exit_code=0, sin procesos Sky-Claw, sin puertos 8080/8765 en LISTENING,
y shutdown completo registrado en el log. Queda como observación cosmética/de timing para triage.
