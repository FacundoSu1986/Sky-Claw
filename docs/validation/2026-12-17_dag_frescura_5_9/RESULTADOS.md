# Etapa 2 — Validación real del DAG (Etapas 5→9) y endurecimiento de Etapa 9 sobre MO2 real

> **Estado en el inventario OODA:** `Parcial`. Esta corrida **no** cierra la frescura 5→9: F-01/G5, F-02/G2 y F-08/G9 quedan bloqueando; F-03 queda sujeta al cierre de Grass Cache. Evidencia cruda en el rig; copia sanitizada en este paquete.

**Fecha:** 2026-12-17 (America/Montevideo, UTC-3)\
**Host:** Windows 10 Pro 22H2, build 19045.7940, x64\
**Worktree:** `G:\Tests_Agentes\deepseek\skyclaw_rig_2026-12-17\etapa2_dag\repo`\
**SHA validado:** `e88b186a9ead679db8ea72ef06ff7fc3a587a48e` (= `origin/main`)\
**Run final:** `evidence\run_20261217T202518Z\`\
**Evidencia:** `G:\Tests_Agentes\deepseek\skyclaw_rig_2026-12-17\etapa2_dag\evidence\`\
**Ruta `%TEMP%` pedida:** `%TEMP%\skyclaw_rig_2026-12-17\etapa2_dag` (junction al árbol físico en G:)

---

## 1. Veredicto

# **FAIL / NO-GO — FRENO antes de Pandora U-04**

La captura de perfil, los estados 6/7/8 y la paridad del mapa en el guard funcionan; **pero quedan 3 fallos reales** contra los criterios de la etapa y 1 limitación de frescura que impide declarar el cierre:

| # | Escenario | Veredicto | Resumen |
|---|---|---|---|
| 1 | Perfil real + frescura 5→9 | **FAIL (frescura)** | Captura OK; sin enlaces; estados 6/7/8 coinciden con la visibilidad real (6 MISSING, 7 MISSING, 8 COMMITTED_FRESH; real: 6/7/8 MISSING). **Pero** etapa 8 da `COMMITTED_FRESH` con 307 `.cgid` del 6/12 y perfil modificado el 15/12; el guard **no verifica frescura** (solo visibilidad). Si “COMMITTED_FRESH” debe significar fresco, es un falso positivo. |
| 2 | Paridad GUI vs. Agente + HITL | **FAIL (logging y corte por checklist)** | Con el guard alcanzado: mapas y `etapas_faltantes` **idénticos** GUI/agente, HITL denegado sin `execute`. **Pero** el agente no emite registro con `pipeline_stage=9`/`tx_id` en denegado/sin canal/checklist; y si el checklist corta por otro bloqueante (p. ej. DynDOLOD/TexGen no configurados), **ninguna** superficie publica el mapa. |
| 3 | `SKYRIM_PATH` reversible | **FAIL (inexistente)** | Vacío → **PASS**: etapa 6 `STALE` + `RAIZ_FALTANTE_ETAPA6` + mensaje criollo que manda a revisar la configuración. **Inexistente dentro del sandbox** (incluido el path real `FrozenClones\clone-p7-01`) → etapa 6 **`MISSING`**, sin `RAIZ_FALTANTE` ni mensaje de Skyrim. Restauración de config y no-escritura: **PASS**. |
| 4 | D4 (#1218) en real | **PASS con limitación** | Una sola captura para 6/7/8; `evaluar_etapa6` recibe exactamente el mismo objeto; etapa 8 usa los mismos bytes de `modlist`; 3 archivos UTF-8/CRLF sin BOM parsean sin error. **Limitación:** el perfil real no tiene Bashed Patch ni recibo → no se ejerció la relectura de estabilidad de la etapa 6; la rama completa está cubierta por 18 tests. |
| 5 | Integridad de configs y repo | **PASS** | Configs reales con SHA idéntico antes/después; copia de prueba restaurada byte a byte; worktree limpio en `e88b186a`; sin commits/push/PR; sin DynDOLOD/TexGen/Synthesis/Wrye/LOOT/MO2/Skyrim lanzados; sin escrituras al store real. |

**Semáforo:** ROJO para cerrar la etapa. Los fallos son reproducibles, con evidencia cruda y sin tocar código. No se hicieron hotfixes.

---

## 2. Resolución de las instancias reales

### 2.1 Tabla de resolución

| Configuración | Instalación MO2 (`InstallRoot`) | DataRoot | Perfil activo Sky-Claw | ModsDir | Juego (`SKYRIM_PATH`) |
|---|---|---|---|---|---|
| Rig `G:\SkyClaw_R0_Rig_G\home\.sky_claw\config.toml` | `G:\SkyClaw_R0_Rig_G\mo2` (portable, con exe) | `G:\SkyClaw_R0_Rig_G\mo2` | `NGIO_Descartable` **solo con `--profile`/`MO2_PROFILE`**; si no `Default` (no existe) | `...\mo2\mods` | `G:\SkyClaw_R0_Rig_G\skyrim` |
| Instancia real `G:\Modding\MO2\SkyrimSE` (root/perfil inyectados) | `G:\Modding\MO2\SkyrimSE` (sin exe) | `G:\Modding\MO2\SkyrimSE` | `<perfil-real>` con `--profile`; si no `Default` (existe, **otro** perfil) | `...\SkyrimSE\mods` | `G:\Modding\Skyrim_Runtime_1.6.1170` con `SKYRIM_PATH` |
| Config actual `C:\Users\<usuario>\.sky_claw\config.toml` tal cual | **`C:\MO2Portable`** (existe, solo `downloads/`, sin exe) | `G:\Modding\MO2\SkyrimSE` (vía INI global `%LOCALAPPDATA%\ModOrganizer`) | `Default` (sin `--profile`) | `G:\Modding\MO2\SkyrimSE\mods` | `None` si `SKYRIM_PATH` no está exportado; `skyrim_path` config = `G:\Modding\FrozenClones\clone-p7-01` **inexistente** |

Hallazgos de resolución:

- **Sky-Claw no lee `selected_profile`** de `ModOrganizer.ini`: el perfil sale de `--profile` → `MO2_PROFILE` → `Default`. Sin inyectarlo, el rig busca `profiles\Default` (inexistente → 6/7/8 `STALE CAPTURA_DE_PERFIL_FALLIDA`) y la instancia real usa `Default` (existe, pero es otro perfil). Verificado también en `recon_mo2.md` §1.4/§4.
- **`AutoDetector.find_mo2()` = None** en esta máquina. La config `C:` no declara `mo2_root`; usa `C:\MO2Portable` (existe) y por eso ni siquiera intenta auto-detectar. El `DataRoot` real llega por la única instancia global de `%LOCALAPPDATA%`, no por declaración de la config.
- **La config `C:` está orientada a un clon inexistente** (`FrozenClones\clone-p7-01`, `FrozenRuntime`); su `skyrim_path`/`gamePath` no apuntan al juego actual (`G:\Modding\Skyrim_Runtime_1.6.1170`). Para validar la instancia real se inyectaron `MO2_PATH`, `--profile "<perfil-real>"` y `SKYRIM_PATH=G:\Modding\Skyrim_Runtime_1.6.1170`.
- `G:\Modding\MO2\SkyrimSE\downloads` es **junction** a `I:\Archivo_Frio_DiscoG\Modding_Caches\MO2_SkyrimSE_downloads`; está **fuera** de la ruta de captura y no afecta `capturar_perfil`.
- **Enlaces**: ninguno en cadenas de perfiles, `plugins.txt`/`loadorder.txt`/`modlist.txt`, `mods`, `overwrite` ni `overwrite\Grass`. `capturar_perfil` OK en ambos perfiles objetivo.

Evidencia: `probe_config_resolution.json`, `recon_mo2.md`, `resultados_etapa2.json` (`resolution`).

### 2.2 Por qué se usó perfil y path explícitos

Toda la validación de estados/paridad se hizo con `--profile`/`MO2_PROFILE` y `SKYRIM_PATH` explícitos, equivalentes a lo que la GUI hidrata desde scanner. Sin eso, la etapa 6 da `STALE` por `RAIZ_FALTANTE` o se evalúa el perfil equivocado; no es un fallo del guard, es una condición de entorno que el operador debe fijar.

---

## 3. Escenario 1 — Perfil real, `capturar_perfil`, estados 6/7/8

### 3.1 Rig `NGIO_Descartable` (`G:\SkyClaw_R0_Rig_G\mo2`)

`estados_etapas_previas` exacto:

```json
{"6": "MISSING", "7": "MISSING", "8": "COMMITTED_FRESH"}
```

Motivos estructurados (`CodigoDeMotivo`):

```json
[
  {"codigo": "BASHED_PATCH_NO_HABILITADO", "dependencias": ["6"], "estado": "MISSING",
   "texto": "etapa 6 (Wrye Bash): 'Bashed Patch, 0.esp' no está habilitado en el perfil"},
  {"codigo": "SYNTHESIS_NO_HABILITADO", "dependencias": ["7"], "estado": "MISSING",
   "texto": "etapa 7 (Synthesis): no está(n) habilitado(s) en el perfil: Synthesis.esp"}
]
```

Contraste con la realidad de MO2:

- **Etapa 6:** `Bashed Patch, 0.esp` no existe en game Data, overwrite ni mods habilitados; no está habilitado en `plugins.txt`; recibo `etapa6_testigos.json` ausente. → MISSING correcto, sin falso FRESH.
- **Etapa 7:** `Synthesis.esp` no existe en el overlay del perfil ni está habilitado; sin `SYNTHESIS_PIPELINE_SETTINGS` se usa el default legado `("Synthesis.esp",)`. → MISSING correcto.
- **Etapa 8:** `overwrite\Grass` tiene **307 `.cgid` normales**, todos >0 bytes, 0 estacionales, 0 `dgid/fail`; ningún mod habilitado aporta cache. → La visibilidad es real; por eso el guard devuelve `COMMITTED_FRESH`.

**Hallazgo de frescura (F-03):** los 307 `.cgid` tienen mtime **2026-12-06 18:36:29–31**, mientras `plugins.txt`/`loadorder.txt` son del **2026-12-15 16:03** y `modlist.txt` del **15/12 15:45**. El guard de etapa 8 **solo verifica visibilidad**, no frescura ni recibo; por contrato documentado del módulo, un artefacto viejo pasa. Si `COMMITTED_FRESH` debe acreditar frescura 5→9, **es un falso positivo**. Evidencia: `08_mtimes_grass.txt`, `recon_mo2.md` §3.3/§6.5.

### 3.2 Instancia real `<perfil-real>` (`G:\Modding\MO2\SkyrimSE`)

```json
{"6": "MISSING", "7": "MISSING", "8": "MISSING"}
```

Motivos: `BASHED_PATCH_NO_HABILITADO`, `SYNTHESIS_NO_HABILITADO`, `GRASS_CACHE_NO_VISIBLE`. Contraste real: no hay Bashed Patch ni Synthesis en overlay/perfil, no hay `.cgid` en overwrite ni mods habilitados. → Estados correctos, sin falsos FRESH.

### 3.3 Perfil `Default` sin inyectar (informativo)

- Rig: `profiles\Default` no existe → 6/7/8 `STALE CAPTURA_DE_PERFIL_FALLIDA`.
- Real: `profiles\Default` existe y es otro perfil → 6/7/8 `MISSING` (no es `<perfil-real>`).

Confirmado en `recon_mo2.md` §4 (casos 7 y 8).

---

## 4. Escenario 2 — Paridad GUI vs. Agente y HITL

Se usaron **servicio real**, `GenerateLodsStrategy` (superficie GUI) y `GestorDeTrabajosDeLods`/`lod_tools` (superficie agente), con `execute` envenenado. Perfil rig `NGIO_Descartable`; herramientas reales del rig (`DYNDLOD_EXE`, `TEXGEN_EXE`) para que el checklist no corte antes del guard.

### 4.1 Paridad de mapa y diagnóstico

| Camino | `estados_etapas_previas` | `etapas_faltantes` | `confirmacion` | `execute` |
|---|---|---|---|---|
| GUI desatendido | `{6: MISSING, 7: MISSING, 8: COMMITTED_FRESH}` | 2 motivos (6/7) | — | 0 |
| Agente sin canal | idem | idem | — | 0 |
| GUI asistido + HITL denegado | idem | idem | `denegada` | 0 |
| Agente asistido + HITL denegado | idem | idem | `denegada` (en `resultado`) | 0 |

- `desatendido_map_igual = true`, `denegado_map_igual = true`; `desatendido_faltantes_igual = true`, `denegado_faltantes_igual = true`.
- El aprobador HITL fue llamado **1 vez** en GUI y **1 vez** en agente en la ruta denegada; `execute_calls = []`.
- El agente `iniciar` responde `success=true, estado="esperando_aprobacion"` (es asíncrono); tras la denegación, `estado()="fallido"` y conserva mapa/faltantes en el resumen. El mensaje final es adaptado a la superficie (no idéntico literal), pero los motivos son los mismos.
- GUI denegado incluye `confirmacion: "denegada"`; agente lo incluye en `resultado.message`. **Mapa y motivos no se pierden.**
- **Evidencia de la fila «Agente asistido + HITL denegado»:** trabajo `lods-20261217-202519-211e38`, con `interaction_mode: "asistido"` (`resultados.json`, `agente_denegado_iniciar` y `agente_denegado_estado`), `estado: "fallido"` y la aprobación «denegada» en `resultado.message`; su registro es la sección `scenario2_agente_denegado` del log. Los trabajos `lods-20261217-202027-b9687a` (`probe_service_output.json`) y `lods-20261217-202112-ce42e2` (`probe_logs_output.json`) son de los probes previos, corrieron en `desatendido` y **no** sustentan esta fila.

### 4.2 Fallo F-02 — Logs del agente sin `pipeline_stage`/`tx_id`

Extractos exactos del log JSON:

```json
{"level":"WARNING","logger":"sky_claw.app.orchestrator.tool_strategies.generate_lods",
 "message":"la etapa 9 asistida no se lanza: faltan etapas previas ... (confirmación: denegada)",
 "pipeline_stage":9,"tx_id":null}
```
```json
{"level":"INFO","logger":"sky_claw.app.agent.tools.lod_tools",
 "message":"etapa 9 remota: ❌ Etapa 9 (asistido) falló ... la aprobación ... quedó en denegada ...",
 "pipeline_stage":null,"tx_id":null}
```

- GUI: **1 WARNING** con `pipeline_stage=9` y `tx_id=null` (clave presente) en cada corte (desatendido, checklist bloqueado, denegado).
- Agente denegado: **0 registros con `pipeline_stage=9`**; solo el INFO del notificador, **sin** `pipeline_stage` ni `tx_id` (atributos ausentes). Agente sin canal: **ningún registro** de etapa. Agente con checklist bloqueado: WARNING **sin** `pipeline_stage`/`tx_id`.
- `tx_id=None` es honesto antes de abrir TX; el problema es que el registro de etapa directamente no existe en esos caminos del agente. El test que congela `pipeline_stage/tx_id` solo cubre `generate_lods.py`, no `lod_tools.py`.

### 4.3 Fallo F-04 — Checklist bloqueado no publica mapa

Prueba adicional con `DYNDLOD_EXE`/`TEXGEN_EXE` sin configurar (estado de la config `C:`/sin scanner), perfil rig con 6/7 faltantes:

- Checklist: `listo=false`; bloqueantes `dyndolod_encontrado`, `texgen_encontrado`; `etapas_previas` es AVISO y aparece en `guia`.
- GUI (`_corte_por_checklist`): claves `assisted, checklist, errors, guia, interaction_mode, message, reason, success`. **Sin** `etapas_faltantes` ni `estados_etapas_previas`.
- Agente (`iniciar`): claves `checklist, guia, message, success`. **Sin** `etapas_faltantes` ni `estados_etapas_previas`.
- `execute_calls = []`.

Es decir: si se alcanza el guard, el mapa es paritario; si el checklist corta por **otro** bloqueante, el diagnóstico de 6–8 queda solo dentro de `checklist`/`guia` (texto) y ninguna superficie publica el mapa tipado. Esto contradice el requisito si se exige el mapa en todo corte con etapas faltantes. Evidencia: `probe_checklist_block_output.json`.

### 4.4 Hallazgo de auditoría (no ejercitado en el harness): GUI por dispatcher

La GUI real de producción pasa por `build_orchestration_dispatcher` + `HitlGateMiddleware` + `prepare_for_approval`; en ese camino, un checklist/backend bloqueante se convierte en `DynDOLODPipelineExecutionFailed` con `details` textual, y una denegación de `tool_execution` en `HITLApprovalDenied`, sin el dict estructurado `checklist`/`guia`/`estados` que produce `GenerateLodsStrategy.execute` directo. No se validó el dispatcher en esta corrida (requiere construir el composition root); queda como **G3** en `recon_code.md` §3.4 y §6.3. Si el requisito de paridad es sobre la GUI real end-to-end, este punto debe cubrirse antes de cerrar.

---

## 5. Escenario 3 — `SKYRIM_PATH` reversible (#1194 L5)

Se usó **copia aislada** de la config del rig (permitido por el pedido); la config real no se tocó. Se varió `skyrim_path` en la copia y `SKYRIM_PATH` en el proceso; se restauró la copia byte a byte.

| Caso | `SKYRIM_PATH` / config | `game` resuelto | Estado 6 | Motivos 6 | Mensaje visible |
|---|---|---|---|---|---|
| Baseline | `G:\SkyClaw_R0_Rig_G\skyrim` | idem | `MISSING` | `BASHED_PATCH_NO_HABILITADO` | sin mención a Skyrim |
| **Vacío** | `""` | `None` | **`STALE`** | `BASHED_PATCH_NO_HABILITADO` (MISSING) + **`RAIZ_FALTANTE_ETAPA6` (STALE)** | incluye: *“STALE — falta la carpeta de Skyrim: sin esa ruta no se puede comprobar que el Bashed Patch esté al día (revisala en la configuración de Sky-Claw)”* |
| **Inexistente** | `G:\SkyClaw_R0_Rig_G\skyrim_NO_EXISTE` | path aceptado (existe en raíces) | **`MISSING`** | solo `BASHED_PATCH_NO_HABILITADO` | **sin** mención a Skyrim; no hay `RAIZ_FALTANTE_ETAPA6` |
| **Real, path de config C:** | `G:\Modding\FrozenClones\clone-p7-01` | path aceptado aunque no existe | **`MISSING`** | `BASHED_PATCH_NO_HABILITADO`, `SYNTHESIS_NO_HABILITADO`, `GRASS_CACHE_NO_VISIBLE` | **sin** mención a Skyrim |

**Fallo F-01 (G5):** el resolver valida el path contra el sandbox, pero **no exige que exista**; `_construir_raices_sandbox` agrega el `skyrim_path` de la config aunque no exista, así que un `SKYRIM_PATH` inexistente dentro de las raíces se acepta como `game`. Entonces la etapa 6 no entra en la rama `raices_faltantes`, no emite `RAIZ_FALTANTE_ETAPA6`, y el mensaje criollo no indica revisar la ruta de Skyrim. En el perfil real con Bashed deshabilitado el estado queda `MISSING` (degradación de lo que debería ser `STALE`); con un recibo que matchee ese game, quedaría `STALE` pero por `ETAPA6_SIN_FRESCURA`, con el texto genérico de recibo/huella/SHA, no el mensaje de configuración. Solo `SKYRIM_PATH` vacío, ausente, fuera de raíces o `game=None` produce `RAIZ_FALTANTE_ETAPA6` (verificado también en `recon_code.md` §2.1 y `recon_mo2.md` caso 6).

- **Vacío:** PASS (STALE, mensaje correcto, nunca FRESH).
- **Inexistente:** FAIL.
- **Restauración:** copy SHA = original SHA (`4db1d2b7…`); config real rig SHA `4db1d2b7…` antes=después; config real usuario SHA `85a8d3cc…` antes=después. **PASS**.
- No se modificó la config real; se usó la opción de copia aislada permitida.

Evidencia: `resultados_etapa2.json` (`scenario3`), `08_mtimes_grass.txt`, `recon_code.md` §2.1, `recon_mo2.md` §4 (casos 5 y 6).

---

## 6. Escenario 4 — D4 (#1218) en entorno real

### 6.1 Traza de captura compartida

Instrumentación no invasiva (wrappers en memoria) sobre el verificador real:

**Rig `NGIO_Descartable`:**

```text
capturar_perfil                    → 1 llamada; sha plugins=60565740…, loadorder=c418b882…, modlist=85f4303e…
_plugins_habilitados_de_bytes      → sha=60565740…  (igual a la captura)
evaluar_etapa6                     → captura_id = mismo objeto que la 1.ª captura (is_same=True)
hay_cache_de_pasto_visible         → modlist_bytes sha=85f4303e… (igual a la captura)
```

**Instancia real `<perfil-real>`:**

```text
capturar_perfil                    → 1 llamada; sha plugins=abcc7bfe…, loadorder=1ba125ee…, modlist=528877fe…
_plugins_habilitados_de_bytes      → sha=abcc7bfe… (igual)
evaluar_etapa6                     → mismo objeto que la 1.ª captura (is_same=True)
hay_cache_de_pasto_visible         → modlist_bytes sha=528877fe… (igual)
```

- **Etapa 7 y 8 se evalúan sobre los bytes de la captura**, no sobre relecturas. Etapa 6 recibe el mismo dict.
- No hubo error de parseo UTF-8 ni CRLF. Ambos perfiles: `plugins.txt`, `loadorder.txt`, `modlist.txt` **CRLF, sin BOM, UTF-8 estricto**, con `parse_load_order_bytes` y `parsear_modlist_bytes` OK. Plugins habilitados: rig 1 (`ModSoloOverlay.esp`), real 45; mods habilitados: rig 4, real 85.
- `capturar_perfil` se llamó **1 vez** en la verificación real (no 2), porque el recibo de etapa 6 no existe y `evaluar_etapa6` retorna `MISSING` antes de la relectura final de estabilidad. En un fixture con recibo, la auditoría de código midió **2 capturas** (verificador + relectura) y el mismo objeto en `evaluar_etapa6` (`recon_code.md` §4.2, `probe_output.json`).
- **Limitación real:** no se pudo ejercer la rama de frescura/estabilidad positiva de etapa 6 ni un `COMMITTED_FRESH` real de etapa 6 porque el perfil no tiene Bashed Patch ni recibo. No es un fallo de D4; es una limitación del estado del rig. Los 18 tests de `test_etapa6_captura_compartida.py` pasaron (`pytest_d4_support.log`).
- **G4 (auditoría):** D4 vale dentro de cada verificación, pero el guard 6–8→9 corre antes de `execute` y `execute` no re-evalúa 6–8 bajo lock; además puede haber hasta 3 capturas independientes por intento (checklist temprano, evidencia del guard, checklist de `execute`). Un cambio de perfil entre guard y lock no corta por 6–8. No se reprodujo con mutación real; queda documentado en `recon_code.md` §6.4.

### 6.2 Veredicto

**PASS con limitación** para el alcance D4 de esta etapa: la captura compartida y el parseo real se confirman. El cierre completo de frescura 6→9 no se puede declarar por F-03/G4 y por la ausencia de recibo real.

---

## 7. Hallazgos consolidados

| ID | Hallazgo | Severidad | Evidencia | ¿Bloquea cierre? |
|---|---|---|---|---|
| **F-01 / G5** | `SKYRIM_PATH` inexistente dentro del sandbox → etapa 6 `MISSING`, sin `RAIZ_FALTANTE_ETAPA6`/mensaje de configuración; solo vacío/fuera de raíces da `STALE` con el mensaje criollo. | **Alta** | `scenario3` del JSON; `probe_readiness_output.json`; `recon_code.md` §2.1; `recon_mo2.md` caso 6 | **Sí** (Escenario 3) |
| **F-02 / G2** | Agente sin `pipeline_stage`/`tx_id` en denegado, sin canal, backend-no-list y checklist; GUI sí lo emite. | **Alta** | `stage_records_final.json`; `probe_logs_output.json`; `recon_code.md` §3.3 | **Sí** (Escenario 2) |
| **F-03** | Etapa 8 `COMMITTED_FRESH` con 307 `.cgid` del 6/12 vs perfil del 15/12; el guard no verifica frescura (solo visibilidad). | **Alta** (si `COMMITTED_FRESH` debe significar frescura) | `08_mtimes_grass.txt`; `recon_mo2.md` §3.3/§6.5 | **Sí** (Escenario 1 estricto) |
| **F-04 / G1** | Con checklist bloqueado por otro ítem (DynDOLOD/TexGen no configurados), ninguna superficie publica `estados_etapas_previas`/`etapas_faltantes`; solo `checklist`/`guia`. | **Media-Alta** | `probe_checklist_block_output.json`; `recon_code.md` §3.2/§6.1 | **Sí** si se exige mapa en todo corte |
| **F-05** | Perfil activo: Sky-Claw ignora `selected_profile`; sin `--profile` usa `Default`. En real, `Default` es otro perfil (silencioso); en rig, no existe. | **Media-Alta** | `probe_config_resolution.json`; `recon_mo2.md` §1.4/§5; `recon_code.md` §2 | **Sí** para operación real sin flags |
| **F-06 / G3** | GUI real por dispatcher convierte checklist/backend en `DynDOLODPipelineExecutionFailed` textual; no conserva mapa/guía estructurada. No ejercitado en harness. | **Media** | `recon_code.md` §3.4/§6.3 | A validar si el alcance es dispatcher end-to-end |
| **F-07 / G4** | Guard 6–8→9 no se re-evalúa bajo lock en `execute`; hasta 3 capturas por intento; D4 es intra-verificación, no intra-intento. | **Media** | `recon_code.md` §6.4 | A decisión (endurecimiento futuro) |
| **F-08 / G9** | Con `interaction_mode` inválido y etapas faltantes: GUI no pregunta; agente sí consulta aprobador y puede registrar `SKIPPED_EXPLICIT` antes de que `execute` rechace el modo. | **Media** | `recon_code.md` §6.9; `probe_invalid_mode_output.json` | A decisión (no cubierto por escenarios) |
| **F-09 / G6** | `SYNTHESIS_PIPELINE_SETTINGS` no lo setea nadie en producción; el guard usa `usar_cwd=False` y espera `Synthesis.esp` aunque Synthesis use un `PipelineSettings.json` con grupos propios. | **Media** (según entorno) | `recon_code.md` §6.6; `recon_mo2.md` §3.2 | A decisión |

**Lo que sí pasó:**

- Captura de perfil real y sin enlaces; `capturar_perfil` OK en ambos perfiles.
- Estados 6/7/8 coincidentes con la realidad visible de MO2 (sin falsos FRESH en 6/7; sin degradación en el caso `SKYRIM_PATH` vacío).
- Mapas `estados_etapas_previas` y `etapas_faltantes` idénticos GUI/agente cuando se alcanza el guard; HITL denegado no ejecuta nada.
- D4: captura compartida real; UTF-8/CRLF sin errores; 18 tests D4 y 261 tests de motivos/paridad pasan.
- Configs reales y worktree intactos; sin ejecución destructiva.

---

## 8. Integridad de la configuración y del repo

| Ítem | Antes | Después |
|---|---|---|
| `G:\SkyClaw_R0_Rig_G\home\.sky_claw\config.toml` | SHA `4db1d2b7585705c8ec1ef05be2137a3c391bef604b15cb2ac61cffcf4f78786d`, 180 B | **idéntico** |
| `C:\Users\<usuario>\.sky_claw\config.toml` | SHA `85a8d3cc19dfa22ae79b7e51b981e4108c69e04eef7babc07df4a367cf5c0f80`, 850 B | **idéntico** |
| `C:\Users\<usuario>\.sky_claw\state\etapa6_testigos.json` | 2 B, SHA `44136fa3…`, mtime 9/11 15:36:11 | **idéntico** (no escrito) |
| Copia de config de prueba | SHA `4db1d2b7…` | restaurada exacta |
| Perfiles reales (`plugins/loadorder/modlist`) | — | sin cambios (hashes en el JSON) |
| Worktree Stage 2 | `e88b186a` | `git status` limpio; `HEAD=e88b186a`; sin commits/push |
| `origin/main` | `e88b186a` | `e88b186a` |
| Procesos DynDOLOD/TexGen/Synthesis/Wrye/LOOT/MO2/Skyrim | — | **ninguno** |
| `execute_calls` del harness | — | **0** en todos los escenarios |

- No se editó `sky_claw/`, tests, `docs/` ni configuración del repo.
- No se tocó MO2/Skyrim real, ni perfiles/mods/overwrite, ni la config real.
- La evidencia física está en **G:**; la ruta `%TEMP%\skyclaw_rig_2026-12-17\etapa2_dag` es un **junction** a esa carpeta, para no duplicar datos en C:.

---

## 9. Evidencia

- `RESULTADOS_ETAPA2.md` — este informe.
- `resultados_etapa2.json` — resultados completos (run final `run_20261217T202518Z`).
- `stage_records_final.json` — registros por sección con `pipeline_stage`/`tx_id` y presencia de atributos.
- `etapa2_app_final.log` — log JSON de la aplicación del harness.
- `probe_checklist_block_output.json` — corte por checklist sin mapa.
- `probe_config_resolution.json` — resolución de config rig, instancia real y config C:.
- `probe_service_output.json`, `probe_readiness_output.json`, `probe_logs_output.json` — sondas previas.
- `recon_mo2.md` — verdad de terreno MO2 y perfiles (task 1).
- `recon_code.md` — auditoría de código, G1–G12 y plan de harness (task 2).
- `08_mtimes_grass.txt` — mtimes de `.cgid` vs perfil.
- `pytest_d4_support.log`, `pytest_stage9_support.log` — soporte de tests.
- `config_rig_backup.toml` — backup de la config de prueba.
- `entorno_etapa2.txt` — entorno, rutas, comandos e integridad.

---

## 10. FRENO

**No se avanza a Pandora U-04.** Etapa 2 queda en **FAIL / NO-GO** hasta decisión del operador:

1. **Corregir y re-validar** F-01 (`SKYRIM_PATH` inexistente), F-02 (logs del agente), F-03 (frescura etapa 8 / semántica `COMMITTED_FRESH`) y, si aplica, F-04/G1 (mapa en corte por checklist) y F-05/G3 (perfil/dispatcher).
2. **Aceptar formalmente** las limitaciones conocidas (frescura 8 solo visibilidad, G4, G6, G9) y avanzar con salvedades explícitas.
3. **Corregir antes** la config `C:` (mo2_root/perfil/skyrim_path) si se va a operar la instancia real sin flags.

No se modificó código ni se hizo hotfix; los hallazgos quedan documentados con trazas y JSON para el PR de corrección.
