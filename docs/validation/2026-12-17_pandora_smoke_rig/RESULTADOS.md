# Etapa 3 — Smoke real de Pandora U-04: resultados finales P0–P6b y veredicto

**Fecha:** 2026-12-17 (America/Montevideo, UTC-3)\
**Worktree:** `G:\Tests_Agentes\deepseek\skyclaw_rig_2026-12-17\etapa2_dag\repo` @ `e88b186a9ead679db8ea72ef06ff7fc3a587a48e` (limpio; sin cambios de código).\
**Guía:** `docs/operations/pandora_smoke_rig.md` (160 líneas; SHA `333b30a8…`).\
**Rig real:** **no tocado** (`G:\Modding\Skyrim_Runtime_1.6.1170`, `G:\Modding\MO2\SkyrimSE`, `<perfil-real>`). Todo P0–P6a corrió en `etapa3_pandora\sandbox` + `home` aislado.\
**Evidencia:** `...\etapa3_pandora\evidence\` (`run3a\`, `p0_result.json`, `p6a_*`, `verify_p6a*`, `audit_aggregate_sha.json`, `userconfig_cleanup.json`, `integrity_after_p4.json`).\
**Estado:** **P0–P4 OK; P6a válido en intento 1; P5 NO EJECUTADA; P6b NO EJECUTADO. U-04: CERRADO con salvedades documentadas.**

---

## 1. Veredicto U-04

# **U-04 — CERRADO con salvedades documentadas**

- **H5 y H6 confirmadas en P4 y en P6a**; **H5 también en P1** (y en P2/P3). La regla de cierre de la guía —H5/H6 en P4 + al menos uno de P5/P6a, y H5 en P1— se cumple con **P6a** (P5 no ejecutada).
- Se registran **H1–H4**: H2, H3 y H4 confirmadas; **H1 refutada en su forma 4.3.1 y adaptada/confirmada para Pandora 5.0.0-beta** según D3, con el contrato de #1215.
- **Salvedades:** (a) waiver D2: sin XPMSSE y con un solo mod Pandora (`MazoSismico_v` + `Pandora Base`); (b) P5 NO EJECUTADA; (c) P6a se ejecutó con **`SKY_CLAW_GUI_EXIT_GRACE_SECONDS=0.3`** como compresión autorizada del temporizador de cierre; (d) P6b NO EJECUTADO (no decide U-04); (e) queda un **finding de producto** sobre el cierre normal por defecto (ver §5), que no bloquea el cierre bajo la regla acordada pero debe triagearse en PR aparte.
- **No se editó código, no hubo commits/push/PR, no se tocó el rig real.**

---

## 2. Tabla final P0–P6b

| Esc. | Superficie | Resultado | Duración | Evidencia clave |
|---|---|---|---|---|
| **P0** | Manual, copia B, fuera de Sky-Claw | **OK**: rc 0; `--output` ignorado; `Settings.json` obedecido; `p0_cli_out` vacío; `p0_settings_out` 12 archivos / 5,112,240 B | **3.500 s** | `p0_result.json`, `p0_output\`; Engine.log 1689 B con Mazo + Base |
| **P1** | Servicio real `PandoraPipelineService` (núcleo agente), sin GUI | **success=true**, rc 0; sin caché; salida 12 archivos; **H5 OK** | **2.453 s** (pared 2.500) | `run3a\p1.json`; TX1 `committed`; Settings pin/restore |
| **P2** | Servicio real | **success=true**, rc 0; caché sembrada (`[mazosismico]`); salida 12; **H5 OK** | **2.328 s** (pared 2.375) | `run3a\p2.json`; TX2 `committed`; `ActiveMods` seed `true` |
| **P3** | Servicio real | **success=true**, rc 0; Mazo deshabilitado y retirado del `Data`; salida 9 (solo Base); **H5 OK** | **2.203 s** (pared 2.265) | `run3a\p3.json`; TX3 `committed`; Engine.log 1629 B solo Base |
| **P4** | Servicio real; fixture `ZZ Prueba SkyClaw` con `0_master.xml` inválido | **success=false**, **rc 0**, `ERROR` en Engine.log; **H4/H5/H6 OK**; salida restaurada bit a bit | **2.282 s** (pared 2.360) | `run3a\p4.json`; TX4 `rolled_back`; Engine.log fallido 1969 B |
| **P5** | — | **NO EJECUTADA** (decisión del operador; timeout no configurable) | — | — |
| **P6a** | **GUI real** (Firefox, perfil `PandoraSmoke`, HOME aislado) con override de gracia 0.3 s | **VÁLIDO en intento 1**: cierre de ventana → `ExitWatchdog` → cancelación en vuelo → rollback → **TX5 `rolled_back`**; **H5/H6 OK**; sin procesos/portuarios huérfanos | cierre a **1.169 s** del inicio de Pandora; cancelación a los 5.2 s del cierre; app exit 0 | `p6a_gui_override_stdout.log`, `p6a_verification.json`, `p6a_monitor_events.jsonl` |
| **P6b** | — | **NO EJECUTADO** (no decide U-04) | — | — |

Todas las corridas P1–P4 y P6a: **preflight GREEN** (`vfs`, `overwrite`, `write_permissions`, `vfs_visibility`). P6a además: **HITL** `generate_animations`: pedido 18:29:10.109 → aprobado por el operador 18:29:12.098 → ejecución 18:29:12.154.

---

## 3. H1–H6 — estado final

| Hip. | Estado final | Evidencia |
|---|---|---|
| **H1** — vector CLI | **REFUTADA en su forma 4.3.1; ADAPTADA/CONFIRMADA en 5.0.0** | P0: `--output p0_cli_out` vacío; salida en `p0_settings_out`; Settings obedecido; auto-close 3.5 s. P1–P4: Settings fijado/restaurado por #1215. |
| **H2** — `--auto_run` sin caché | **CONFIRMADA** | P1 sin caché: success, 12 archivos, Mazo + Base, `ActiveMods` generado; nunca success con salida vacía. P2 con caché: seed y success. |
| **H3** — ubicación de `Engine.log` | **CONFIRMADA** | `Engine.log` en `<juego>\Pandora_Output\Engine.log` (P0: en `p0_settings_out`); no en copia A/B, `Data` ni raíz del juego. El runner lo atribuyó: P4 detectó el `ERROR` y falló por eso. |
| **H4** — severidad de la reversión | **CONFIRMADA** | P4: `ERROR : Pandora Assembler > Mod "ZZ Prueba SkyClaw" > ... 0_master.xml > Load > FAILED > 'es' is an unexpected token...`; Sky-Claw `success=false`; **exit code 0**; TX `rolled_back`. |
| **H5** — contención en los desenlaces | **CONFIRMADA** | P1, P2, P3, P4 y **P6a**: `Data/meshes` y árbol del juego fuera de `Pandora_Output` idénticos. P6a: 330/330 archivos, `Data/meshes` 1 archivo / SHA `810d846c…` idéntico. |
| **H6** — restauración de la salida | **CONFIRMADA** | P4: salida restaurada bit a bit (9 archivos), TX4 `rolled_back`. **P6a**: salida restaurada bit a bit a la de P2 (12 archivos / SHA agregado `071c0f03…`), TX5 `rolled_back`, sin `rollback-*` residuales. |

**Conclusión:** H5/H6 confirmadas en P4 + P6a (y H5 en P1) → regla de cierre de U-04 satisfecha. H1–H4 registradas; H1 adaptada.

---

## 4. P6a — detalle y validez del intento

### 4.1 Preparación

- Sandbox restaurado a estado sano: se retiraron `Data\Pandora_Engine\mod\zzprueba` y `PandoraInvalidFixture`; se restauraron `MazoSismico_v` en perfil y `Data` (32 archivos); se restauró la salida sana de P2 (12 archivos / 5,112,246 B / SHA agregado `071c0f03ce08955142d240bbb7640bf4959c17fe70536d7ec9890c8ff9da7696`) como baseline de H6. `Data/meshes`: 1 archivo (SHA agregado `810d846c…`). Journal: TX1–TX4; sin pendientes.
- **GUI real** lanzada con `HOME` aislado y `SKY_CLAW_GUI_EXIT_GRACE_SECONDS=0.3`, `--mode gui --profile PandoraSmoke`; Firefox abrió `http://127.0.0.1:8080`; Pandora detectado `FOUND`; perfil `PandoraSmoke`; 8080/8765 LISTENING.
- El prime lanzamiento (default, sin override) se usó solo para verificar el arranque (log: «Watchdog de cierre armado: **15s** tras irse el último cliente»); se detuvo sin correr ritual y se relanzó con el override.

### 4.2 Cronología del intento (hora local America/Montevideo)

| Hora | Evento |
|---|---|
| 18:29:10.109 | Operador dispara `generate_animations`; HITL pide aprobación (`request_id=tool-generate_animations-a6312e12861d`) |
| 18:29:12.098 | HITL **APPROVED** por el operador |
| 18:29:12.119 | Preflight GREEN |
| 18:29:12.125 | Lock `behavior-graphs` adquirido |
| 18:29:12.143 | Transaction TX5 iniciada |
| 18:29:12.153 | ActionManifest persistido |
| 18:29:12.154 | `[M-02] Executing Pandora Behavior Engine...` |
| 18:29:12.323 | Monitor: `Settings.json` de copia A presente; `Pandora_Output` apartado (`Pandora_Output.rollback-1797542952154606700`); salida nueva 1 archivo; TX5 **pending** |
| 18:29:13.167 | Monitor: proceso nuevo PID 13608 (Pandora) |
| 18:29:13.323 | **`Watchdog de cierre: se fue el último cliente tras 0.3s, apagando la app`** — cierre del operador; **1.169 s** después de iniciar Pandora |
| 18:29:17.501 | Monitor: salida nueva con 2 archivos; TX5 aún `pending`; Pandora seguía en vuelo |
| 18:29:18.558 | `Apagado: 1 task(s) de la GUI no terminaron en 5.0s y se cancelan: gui-ritual-run` |
| 18:29:18.676 | `DirectoryRollback: 'Pandora_Output' restaurado desde backup tras fallo del pipeline` |
| 18:29:18.679 | `Transaction marked as rolled back`; `ToolStateMachine: task_1 RUNNING → FAILED` |
| 18:29:18.820 | Monitor: Pandora (PID 13608) ya no está; salida 12 archivos; sin `rollback-*`; TX5 `rolled_back` |
| 18:29:18.932 | Proceso GUI termina con **exit code 0**; 8080/8765 liberados |

### 4.3 ¿Intento válido?

**Sí — intento 1 válido:**
- El **watchdog disparó el apagado a las 18:29:13.323**, mientras Pandora estaba en ejecución (`[M-02] Executing` 18:29:12.154; proceso/PID 13608 desde 18:29:13.167; salida parcial de 2 archivos a las 18:29:17.501).
- **Pandora no llegó a `committed`:** TX5 pasó de `pending` (18:29:12.323) a `rolled_back` (18:29:18.679); no hay TX5 `committed`; `pending_count=0`.
- La cancelación efectiva ocurrió a las 18:29:18.558 (el apagado esperó 5.0 s a que terminara `gui-ritual-run` antes de cancelarla); el proceso nuevo PID 13608 se seguía muestreando vivo a las 18:29:17.930 y ya no estaba en el muestreo de las 18:29:18.820 (posterior a la cancelación 18.558 y al rollback 18.676); la TX seguía `pending` y el rollback restauró la salida.
- **No fue necesario reintentar** (1 intento); no se usaron los 3 autorizados.
- **No quedó TX pendiente de reconciliación** (`pending_count=0`), por lo que no hizo falta un arranque limpio posterior para reconciliar. El reconciliador de arranque (U-08) no fue ejercitado en este intento.

**Limitación del monitor casero:** `psutil.net_connections` en esta versión devuelve `sconn` con `laddr`, no `lport`, por lo que la detección de puertos del monitor quedó vacía; y la heurística de procesos por `cmdline` marcó como «Pandora» a los PIDs del wrapper de lanzamiento (11624/11644/16148) que llevaban `PANDORA_EXE` en su línea de comando. Esos falsos positivos **no** se usaron para el veredicto: la validez se sostiene en los timestamps del log de la GUI, el journal (`pending→rolled_back`), el rollback de `DirectoryRollback`, el conteo de salida (1→2→12) y las comprobaciones directas de procesos/puertos. El PID nuevo 13608 (visto por primera vez a las 13.167; ausente en el muestreo de las 18.820) es el candidato real a Pandora; el log del runner no imprime PID.

### 4.4 Verificación post-cierre

| Verificación | Resultado |
|---|---|
| Procesos Pandora / SkyClaw / Python-GUI | **ninguno** (psutil + `Get-CimInstance` + puertos) |
| Puertos 8080 / 8765 en LISTENING | **ninguno** |
| Ventana Firefox Sky-Claw | cerrada (solo queda la ventana personal del operador) |
| `copies\A\Settings.json` | **ausente** al terminar; se observó presente durante la corrida (18:29:12.323), ausente a las 18:29:18.820 |
| `copies\A\Settings.json.antes-de-skyclaw*` | **0** |
| `copies\A\Engine.log` | **ausente** |
| `Engine.log` en `Pandora_Output` | presente (el de la salida restaurada P2); no en `Data` ni raíz del juego |
| **H5** `Data/meshes` | 1 archivo / 433,888 B / SHA agregado `810d846c2d484fa481b6cf2a4aa75cabf571d3cf8acc6b64ec7c42c423d17b68` — **idéntico** |
| **H5** árbol `sandbox\game` fuera de `Pandora_Output` | 330 archivos antes/después; `new=[]`, `removed=[]`, `changed=[]` — **idéntico** |
| **H6** `Pandora_Output` final | 12 archivos / 5,112,246 B / SHA agregado `071c0f03…` — **idéntico bit a bit** al baseline P2 |
| **H6** `rollback-*` residuales | **ninguno** |
| **H6** TX de la corrida | **TX5 `rolled_back`** (creada 21:29:12, rolled_back 21:29:18 UTC); TX1–TX3 `committed`, TX4 `rolled_back`; `pending_count=0` |
| Exit code de la GUI | **0** |
| `run3a` / `p6a` outputs | `P2_output_backup` y baseline intactos; `run3a` P0–P4 intactos |

**#1215 en P6a:** Settings fijado al inicio (observado durante la corrida) y **borrado** al terminar (no existía antes); sin `.antes-de-skyclaw*`; sin `Engine.log` en copia A; salida canónica `<juego>\Pandora_Output`; `ActiveMods` de la salida restaurada es el de P2. El sembrado de `ActiveMods` ya se había verificado en P2/P3; en P6a la salida restaurada es bit a bit la de P2.

---

## 5. Hallazgo de producto: cierre normal y rituales en curso

**Documentado explícitamente (regla del operador):**

1. **Botón «Cerrar Sky-Claw»:** `sky_claw/app/gui/controllers/cierre_controller.py::pedir_cierre` **rechaza** el cierre si hay un ritual en curso (`ritual_en_curso(store)`), con el mensaje «No se cerró Sky-Claw: hay un ritual en curso… Esperá a que termine y volvé a tocar «Cerrar Sky-Claw»». El cierre ordenado usa `app.shutdown` y no corta rituales. No se ejercitó el clic durante P6a; es evidencia de código y del diseño del control.
2. **Cerrar la ventana/pestaña del navegador:** `ExitWatchdog` tiene una gracia por defecto de **15 s** (`GUI_EXIT_WATCHDOG_GRACE_SECONDS = _umbral_env("SKY_CLAW_GUI_EXIT_GRACE_SECONDS", 15.0)`; log del primer lanzamiento: «Watchdog de cierre armado: **15s** tras irse el último cliente»). Con una corrida de ~2.3 s, el cierre normal por defecto **no** interrumpe: la corrida terminaría y luego la app se apagaría a los 15 s.
3. **Override para P6a:** se relanzó la GUI con `SKY_CLAW_GUI_EXIT_GRACE_SECONDS=0.3` **solo** para comprimir el temporizador y ejercer el apagado real en vuelo dentro de la ventana de ~2.3 s del sandbox. El log formatea con `%.0f` y muestra «0s» en el armado, pero el apagado registra «tras **0.3s**» y la metadata de lanzamiento guarda `0.3`.
4. **Demora de 5 s del apagado:** aun con gracia 0.3 s, `task_tracking` esperó 5.0 s a que terminara `gui-ritual-run` antes de cancelarla (18:29:13.323 → 18:29:18.558). La cancelación llegó mientras Pandora seguía viva y la TX seguía `pending`; por eso P6a es válido, pero el cierre no es instantáneo.
5. **Implicación:** en producción con el default de 15 s, cerrar la ventana durante una corrida corta (~2.3 s) **no** cancelaría; el botón «Cerrar Sky-Claw» directamente se niega. P6a confirma el mecanismo de cancelación/rollback **bajo el override autorizado**, no el comportamiento default. Se recomienda un PR/triage aparte para decidir si el cierre normal debe cancelar rituales o si el default/UX debe cambiar; **no bloquea el cierre de U-04 bajo la regla acordada**.

---

## 6. Aclaración de auditoría: `aggregate_sha256` de `fallback_data`

- En `integrity_after_p4.json`, `before.aggregate_sha256=8c8bc7a9…` y `after=128ab7c1…`, pero `count=6/bytes=2,696,181` y el `diff` archivo-por-archivo están vacíos. **No hubo cambio de contenido.**
- Causa exacta: el hash agregado depende del **orden de serialización**. `baseline_before_p0.py` hasheó en el orden de `sorted(Path.rglob("*"))` de Windows (**case-insensitive**) → `8c8bc7a9…`; `integrity_after_p4.py` ordenó por `rel` (**POSIX, case-sensitive**) → `128ab7c1…`.
- Bajo una **misma convención**: rel-order antes=después=`128ab7c1d5df90085f0055810f9e3ee60719d73e6c2398dd9bb3cba7be4f6b20`; path-order Windows antes=después=`8c8bc7a919d1f41905c84c8bb793a154830ca54aadc23a51c383a64b2a4a1b59`.
- Los 6 archivos tienen SHA-256 y tamaño idénticos; count=6, bytes=2,696,181; 0 cambios. Evidencia: `audit_aggregate_sha.json` (incluye los 6 SHA por archivo) y la corrección en `RESULTADOS_3A_P0_P4.md` §5.1.
- El testigo de `E:\Sectores` sigue en 0 cambios también tras P6a (`128ab7c1…` canónico; mismo conjunto de 6 archivos).

---

## 7. `user.config` nuevo en `%LOCALAPPDATA%` — limpieza

- Antes de la limpieza, `Pandora_Behaviour_Engine+` tenía 4 archivos / 6,655 B: los 3 originales + `Pandora_Behaviour_Engine+_Url_zgrghihfngznfmrgkmzpibnfiz10gghe\5.0.0.0\user.config` (1,664 B), creado por Pandora (UI).
- Se borró **únicamente** la carpeta nueva `Pandora_Behaviour_Engine+_Url_zgrghihfngznfmrgkmzpibnfiz10gghe`; las 3 originales no se tocaron.
- Resultado: **3 archivos / 4,991 B** exactos; `%LOCALAPPDATA%\Pandora Behaviour Engine\Settings.json` **intacto** (266 B; SHA `74508f7f…`).
- Evidencia: `userconfig_cleanup.json`; `p6a_verification.json` (estado previo) y la comprobación final.

---

## 8. Integridad final

| Control | Resultado |
|---|---|
| `E:\Sectores\...\Data` | **0 cambios** (6 archivos / 2,696,181 B; diff vacío; rel-order `128ab7c1…`) |
| `%LOCALAPPDATA%\Pandora Behaviour Engine\Settings.json` | **0 cambios** (266 B; SHA `74508f7f…`) |
| `%LOCALAPPDATA%\Pandora_Behaviour_Engine+` | **restaurado** a 3 archivos / 4,991 B tras borrar solo la carpeta nueva |
| Rig real: `mods\PandoraOutput`, `overwrite\Settings.json`, `Data\Pandora_Engine`, `Data\Nemesis_Engine`, `Data\Pandora Behaviour Engine+.exe`, perfil `<perfil-real>`, `ModOrganizer.ini`, configs, `etapa6_testigos.json` | **0 cambios** |
| `Pandora_Output` real / `Data\meshes` real | siguen **ausentes** |
| Procesos Pandora/SkyClaw/Python-GUI | **ninguno** |
| Puertos 8080/8765 | **libres** |
| Worktree | **`e88b186a`, limpio**; sin commits/push/PR |
| `origin/main` | `cf908ac` (#1217 BodySlide); no actualicé el worktree por D0 |
| Sandbox | estado sano P2 restaurado (Mazo en perfil/Data; salida P2; fixture P4 retirado; sin rollback dirs) |

---

## 9. Evidencia

- **P0–P4:** `p0_result.json`, `p0_output\`, `run3a\p1.json`…`p4.json`, `p1..p4_Engine_log_*`, `run3a\P2_output_backup`, `P3_output_backup`, `p4_output_tras_runner\`.
- **P6a:** `p6a_baseline.json`, `p6a_baseline_final.json`, `p6a_gui_override_process_start.txt`, `p6a_gui_override_process_end.txt` (exit 0), `p6a_gui_override_stdout.log` (cronología), `p6a_monitor_events.jsonl`, `p6a_monitor_summary.json`, `p6a_verification.json`, `p6a_verification_summary.json`.
- **Auditoría SHA:** `audit_aggregate_sha.json`, `audit_aggregate_sha.py`.
- **Limpieza userconfig:** `userconfig_cleanup.json`.
- **Integridad P4:** `integrity_after_p4.json`, `integrity_after_p4.py`, `backup_manifest.json`.
- **Preflight/decisiones:** `PREFLIGHT_ETAPA3.md`, `sandbox_manifest.json`, `probe_sandbox.json`.
- **Informe parcial P0–P4:** `RESULTADOS_3A_P0_P4.md` (con la corrección del SHA agregado).

---

## 10. Cierre

- **P0–P4:** aprobados; **P6a:** válido en intento 1; **P5:** NO EJECUTADA; **P6b:** NO EJECUTADO.
- **U-04: CERRADO con salvedades documentadas** (H5/H6 en P4 + P6a; H5 en P1; H1 adaptada; waiver D2; P5/P6b no; override 0.3 en P6a; finding de cierre normal por defecto para triage).
- **No se editó código ni se hizo commit/push/PR.** Worktree `e88b186a` limpio; rig real intacto; evidencia en `G:\Tests_Agentes\deepseek\skyclaw_rig_2026-12-17\etapa3_pandora\evidence\`.
