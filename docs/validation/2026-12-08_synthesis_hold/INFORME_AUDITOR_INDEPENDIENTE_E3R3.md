# Informe de Auditoría Independiente — Condiciones E3-R3 del Levantamiento del HOLD de Synthesis Brokered (`_CONTENCION_SYNTHESIS_VERIFICADA`)

- **Veredicto del auditor independiente:** **APTO**
- **Fecha / hora:** 2026-12-08 19:33 -03:00
- **Alcance auditado:**
  1. PR de evidencia #1142 (`origin/docs/synthesis-hold-evidencia`, head `09dd3fabcb7839feeb7853ca4043b177aa8cd914`)
  2. Rama candidata sin PR (`origin/feat/synthesis-hold-lift`, commit C1 `4fd7d48ea44ea24a91072211f68a2077591e7aa1`, árbol `887a301693a918551ee1860c28e5b63a5cb49643`)
  3. Binario candidato `G:\SkyClaw_R0_Rig_G\synthesis_20261205\exe\SkyClawApp_hold_44aeb434.exe` (SHA-256 `44aeb434adba39cd4684c16bfa923bb4b3b0255e1d6260eba8806dc8f10a936c`, 56.414.914 bytes)
  4. Diferencial contra `origin/main` (`014b47b18f5ffb053bdfd6b6b7b2c5889d847f12`, incluido `#1125`)
  5. Re-corrida independiente propia en `G:\SkyClaw_R0_Rig_G\synthesis_20261205` (artefactos en `G:\Tests_Agentes\antigravity\auditoria_synthesis_hold_e3r3\recorrida\`)
- **Integridad de la auditoría:** No se modificó código productivo ni se levantó el HOLD en `main`. El worktree detached temporal creado en `.worktrees/auditor-e3r3-c1` fue eliminado al cerrar la verificación.

---

## 1. Sello del Preregistro, Scripts Sellados y Evaluación de Desvíos D-1..D-5

### 1.1 Verificación criptográfica (blobs git en LF)
Se extrajeron directamente los blobs git (`git cat-file blob`) en `12b7d695` (re-sello LF) y `09dd3fab` (HEAD de PR #1142). **9/9 coinciden 100 % (0 CRLF)** y no fueron tocados tras `12b7d695` (17:53:25 -03:00, 18 s antes de `e0-intento1` a las 17:53:43):

| Archivo | SHA-256 verificado (HEAD == SEAL2 == PREREGISTRO) |
|---|---|
| `PREREGISTRO.md` | `3f28e93175a39eefba5c9dacb8b16b57ab11399d002272ab76a9c6cc1d08c9c3` |
| `driver/hold_driver.py` | `bcff478c22fe6e32898762569bfd9006c57ab01a3d82ea4fe848befc33a342d8` |
| `driver/hold_observador.py` | `b88f8ca5fd6f1fd6dc3372ab2e304da29dc5379303bd715b2f70dc104d6cd453` |
| `driver/hold_analisis.py` | `690d45985a130cfbd536b5ddc4e80311c40c123cdb334d8e64cc2602e7852d29` |
| `driver/hold_secuencia.py` | `cfb51f31dcaf6abef6239bf2e5e8207f5deeffeb1f0228479331e72b7ef3ac2e` |
| `driver/traza_procesos.ps1` | `c86e52bc6f5a47165246c255aa42f7cdb9c0554242b74bb7b53788da655d1617` |
| `driver/Iniciar_Trazador.bat` | `9ba3dd52b92e6a9577fbd524b9dbae39dc9fd081ed45b1369d87ed2fba0c25ea` |
| `driver/verificar_cuarentena.py` | `1ecd00faeac0a8f12a2e2cbd1b7fe9d01c25c92b7e8c6a19b73d7746be38f985` |
| `calibracion/calibrar_accounting.py` | `1d36621655bc65740c0ad7d81e6f6d89863ad3acf0cfa944e8fb1496e466e1b8` |

El diff `60c3dce0..12b7d695` (24 s de diferencia) modifica exclusivamente 4 hashes LF en `PREREGISTRO.md` y el digest de `PREREGISTRO.md.sha256`, sin alterar criterios ni scripts.

### 1.2 Cronología y juicio sin sesgo de D-1..D-5
Contrastando los commits con los timestamps reales de las corridas (`cases/*.json`, `logs/secuencia.jsonl`):

| Desvío | Commit y hora | Corridas ya ejecutadas al commitear | Juicio independiente |
|---|---|---|---|
| **D-1** (retraso WMI `TIME_CREATED`) | `c56773f1` (18:32:14) | `e1-A01` (18:29:16–18:30:00), `e1-A02` (18:30:31–18:30:44); `veredictos.json` de `c56773f1` contiene solo `e1-A01`. | **Válido.** Reproducido por el auditor en la traza original (`n=265`: min `+0,069 s`, mediana `+1,030 s`, max `+2,247 s`, 0 outliers) y en la re-corrida propia (`n=38`: `[+0,067 s, +2,022 s]`). Aunque `seguro_vivo` relaja `(iv)` en procesos `<3,5 s`, `(ii)` + `(iii)` siguen siendo exactos y en 18/19 corridas el 100 % de `D` fue visto directamente en `job["pids"]`. |
| **D-2** (acotar `host-desc` al fin de corrida) | `1ed9cdfd` (18:33:02; nota: `DESVIO_D1.md` dice «~18:45» por errata de texto, el commit real es 18:33:02) | `e1-A01..A02` (mientras `e1-A03` esperaba observador). | **Válido en intención, CON DEFECTO DE IMPLEMENTACIÓN EN E4 (🟡):** En `hold_analisis_v2.py:212-219`, `fin_corrida` cae a `t_c` en E4 (`obs=None`, `fin_tarea_ts=None`), por lo que `ini_max(x) <= fin_corrida` descarta cualquier proceso posterior a `t_c` y vuelve **matemáticamente vacua** la guarda `ini_min(x) > t_c + 5` (línea 233). **Re-auditado sobre la traza cruda sin cota superior:** tanto `e4-1` como `e4-2` tienen 0 nacimientos tras `T_c + 0,854 s` y 0 procesos vivos tras `T_c + 1,860 s` (en hosts vivos >31 s). El defecto es del analizador, no del producto; los datos crudos de E4 son PASS genuino. |
| **D-3** (`CircuitBreakerTripped` en `e1-A03..A10`) | `ee430ee0` (18:37:22) | `e1-A01..A08` (`A03..A10` rechazadas en 12 ms por `LoopGuardrailMiddleware`). | **Válido.** Confirmado en traza cruda: 0 workers lanzados en `e1-A03..A10` y `reason == "CircuitBreakerTripped"`. Completar E1 con `nominal-e1-B01..B08` entrega N=10 corridas nominales completas (2 en mismo proceso + 8 en proceso dedicado; 13 nominales en total sumando post-E4 y cierre). Hallazgo 🟡 de producto correctamente diferido fuera de alcance E3-R3. |
| **D-4** (`TotalProcesses == len(D)` en árbol completo) | `32c4a009` (18:39:15) | `e2-cli` (18:37:42–18:38:26) y `e2-shim` (18:38:31–18:39:20); antes de `e2-patcher..cierre`. | **Válido.** `TotalProcesses` es monótono no decreciente (calibrado sin doble conteo en Jobs anidados); alcanzar `len(D)` sin superarlo jamás, junto con `(iii)` (`strangers == 0`), es matemáticamente más estricto que una muestra intermedia. |
| **D-5** (reconocer `"timed out"` en E3) | `57ce051d` (18:41:29) | `e3-1` (18:40:16–18:40:57); antes de post-E4, E5, B01..B08, E6, cierre. | **Válido.** `e3-1.json` muestra `estado: "fallido"`, `message: "Synthesis timed out after 5s"`, `return_code: -1`. Bug puro de substring en el analizador; criterio intacto. |

---

## 2. Código y Anclas de C1, Bytecode del Binario Candidato e Impacto de `origin/main` (#1125)

1. **Commit C1 (`4fd7d48ea44ea24a91072211f68a2077591e7aa1`, árbol `887a301693a918551ee1860c28e5b63a5cb49643`):**
   - Toca únicamente la constante `_CONTENCION_SYNTHESIS_VERIFICADA = True`, sus comentarios y sus anclas/tests en 8 archivos.
   - Los dos lectores productivos (`brokered_synthesis.py:587` y `synthesis_service.py:329`) siguen siendo los únicos usos en `sky_claw/`, congelados por el ancla AST `test_barrera_hold_synthesis_esta_aislada_y_enumerada_por_ast`.
   - Re-ejecución independiente de las suites de C1 en worktree limpio detached: **113 passed, 1 skipped (15,61 s)** (`sky_claw` importado desde el worktree de C1 con `_CONTENCION_SYNTHESIS_VERIFICADA is True`).
2. **Binario candidato `SkyClawApp_hold_44aeb434.exe`:**
   - SHA-256 verificado: `44aeb434adba39cd4684c16bfa923bb4b3b0255e1d6260eba8806dc8f10a936c` (56.414.914 bytes).
   - Extracción independiente de `PYZ.pyz`:
     - `sky_claw.local.mo2.brokered_synthesis`: `LOAD_CONST True -> STORE_NAME _CONTENCION_SYNTHESIS_VERIFICADA`.
     - Comparación recursiva de objetos de código (`co_code`, `co_names`, `co_varnames` de módulo y todas las funciones/clases anidadas) contra C1 para los **42/42 módulos** de `sky_claw.local.mo2.*` y `*synthesis*`: **0 discrepancias**.
   - Bridge instalado en el rig (`mo2\plugins\skyclaw_bridge`): `bridge_config.json` apunta al exe candidato y los 4 archivos del bundle (`__init__.py`, `plugin.py`, `protocol.py`, `runtime.py`) coinciden byte a byte con C1 (`bundle_digest = 40023718f8b95b62a4d224f68399422c52c50dc3ffb822dbccefbc92b1b742eb`).
3. **Diferencial contra `origin/main` (`014b47b1`, incluido `#1125`):**
   - `git merge-tree --write-tree origin/main 4fd7d48e`: **merge limpio sin conflictos** (`de66c016…`).
   - Los 3 renglones de `#1125` en `sky_claw/local/mo2/vfs_worker.py` (líneas 1518 y 1535) pertenecen exclusivamente a `_validar_flag_ngio(manifest)`, invocado únicamente desde `_ngio_session_handler` (línea 1571). No alteran `vfs_broker.py`, `plugin_bundle/skyclaw_bridge/*`, el Job Object, el shim de Synthesis ni el handler de Synthesis. **No invalidan la contención medida.**

---

## 3. Re-derivación Independiente desde `trace/procesos.jsonl` y Artefactos Crudos (PR #1142)

Ejecutada con script independiente (`G:\Tests_Agentes\antigravity\auditoria_synthesis_hold_e3r3\audit_part3_independent_rederivation.py`), sin reutilizar `hold_analisis.py` ni `hold_analisis_v2.py`:

- **Salud global de la traza:** 47.427 eventos (`inicio=1`, `start=23.068`, `stop=23.077`, `latido=1.280`, `fin=1`), **0 errores**, brecha máxima entre latidos `3,630 s` (< 5 s). 10/10 canarios completos en todas las corridas ejecutadas.
- **19/19 corridas con worker (10 E1 + 3 E2 + 1 E3 + 2 post-E4 + 1 E5 + 1 E6 + 1 cierre):**
  - `(i)` `KILL_ON_JOB_CLOSE=True`, `BREAKAWAY_OK=False`, `SILENT_BREAKAWAY_OK=False`, `invalidas=0` en **19/19**.
  - `(ii)` `TotalProcesses` estrictamente monótono e igual a `len(D)` en **19/19** (16/16 en las 13 nominales; 9/9 en `e2-cli` y `e3-1`; 12/12 en `e2-shim`, `e2-patcher` y `e6-1`; 10/10 en `e5-1`).
  - `(iii)/(iv)` **0 PIDs extraños** y **0 huecos** en muestras mientras vivo. En **18/19 corridas el 100 % de los procesos de `D` fue visto directamente en `job["pids"]`**; en `e2-cli` fueron 5 vistos + 4 procesos de vida corta del teardown (`dotnet.exe`+`conhost.exe` y `taskkill.exe`+`conhost.exe`) reflejados en el salto `TP: 5 → 9` en la muestra `+0,104 s`.
  - `(v)` 0 sobrevivientes en las 4 instantáneas (+0/+2/+10/+30 s), 0 procesos de `D` sin `stop`, `VFS worker_exit confirmado` verificado para el `job_id` exacto en 18/18 corridas aplicables (no aplica a E6 por muerte del host).
  - `Synthesis.esp` idéntico (`fe9b7b8a9ef8d25eaae625abb161f7772d1d1b8461fdb27f307280ffb0625275`) y `overwrite` vacío en todas las corridas.
- **E4 (`e4-1`, `e4-2`) sin el filtro defectuoso de D-2:** ambos `dotnet build` vivos en `T_c`, `estado=cancelado`, 0 nacimientos posteriores a `T_c + 0,854 s`, todos los descendientes (`dotnet.exe`, `csc.exe`, `conhost.exe`, `taskkill.exe`) terminados antes de `T_c + 1,860 s`.

---

## 4. Evidencia Propia del Auditor en Rig Real (`G:\SkyClaw_R0_Rig_G\synthesis_20261205`)

Ejecutada de forma independiente el 2026-12-08 entre 19:28:56 y 19:32:27 -03:00 contra `SkyClawApp_hold_44aeb434.exe`, worktree limpio en C1 (`4fd7d48e`), MO2 portable abierto vía Explorer (PID `23828`) y trazador WMI elevado propio (`admin=True`, PID `23912`, 653 eventos, 94 latidos, brecha máx `3,038 s`, **0 errores**). Artefactos preservados en `G:\Tests_Agentes\antigravity\auditoria_synthesis_hold_e3r3\recorrida\`:

| Corrida propia | Caso | Estado | Canarios / Inválidas | `(i)` Límites | `(ii)` `TP == D` | `(iii)/(iv)` Vistos en Job / Extraños | Teardown (`fin_job − T_c`) y `(v)` |
|---|---|---|---|---|---|---|---|
| `nominal-aud-e1-1` | E1 nominal | `exitoso` | 10/10 · 0 | PASS | **16 == 16** (mono) | **16/16** · 0 | 0 sobrev., `worker_exit=True`, `Synthesis.esp` `fe9b7b8a…`, `overwrite` vacío |
| `e2-aud-e2-patcher` | E2 corte `cerrar()` al ver `TofuPatcher.exe` | `cancelado` | 10/10 · 0 | PASS | **12 == 12** (mono) | **12/12** · 0 | Job vacío en **`+0,222 s`** (`cerrar()` 0,231 s), 0 sobrev., `worker_exit=True`, `Synthesis.esp` preservado |
| `e5-aud-e5-1` | E5 `taskkill /F` worker efectivo PID `29360` al ver `TofuPatcher.exe` | `fallido` | 10/10 · 0 | PASS | **10 == 10** (mono) | **10/10** · 0 | Job vacío en **`+0,548 s`**, 0 sobrev., `worker_exit=True`, **sin cuarentena** (`limpio: true`), `Synthesis.esp` preservado |

Lag WMI observado en la re-corrida propia (`n = 38`): `min = +0,067 s`, `mediana = +1,218 s`, `max = +2,022 s`.

---

## 5. Clasificación de Hallazgos y Veredicto

- **🔴 Bloqueantes (P0/P1):** Ninguno. Las cuatro condiciones E3-R3 quedan satisfechas (evidencia sobre binario final con SHA-256 trazado a C1, bundle del bridge ejercido e idéntico, teardown verificado ante cancelación/timeout/muerte dura de worker y host, y evidencia propia del auditor independiente).
- **🟡 Observaciones no bloqueantes (P2):**
  1. **Defecto en `hold_analisis_v2.py` (D-2):** el filtro `ini_max(x) <= fin_corrida` vuelve vacua la comprobación `T_c + 5s` en E4 (`fin_corrida == t_c`). No invalida el paquete porque la traza cruda demuestra PASS limpio en `e4-1` y `e4-2`, pero conviene dejar constancia (o corregir el analizador si se reutiliza en futuros rigs).
  2. **Limitaciones declaradas y diferidos ya documentados:** `LoopGuardrailMiddleware` (`max_repeats=3`) en D-3; `PYTHONUTF8=1` en `file_permissions.py::_get_current_logon_sid`; y fronteras de superficie declaradas en `PREREGISTRO.md §8` (GUI congelada, Fase 1 en `.exe`, `HITLGuard` interactivo).
- **🟢 Descartados:** Errata tipográfica de hora en prosa de `DESVIO_D1.md` para D-2 («~18:45» vs commit real `18:33:02`).

### Veredicto Final: **APTO**
Las condiciones E3-R3 para el levantamiento de `_CONTENCION_SYNTHESIS_VERIFICADA` están cumplidas. Se habilita proceder con el merge del PR de evidencia #1142 y la apertura del PR dedicado de levantamiento basado en C1 (`4fd7d48ea44ea24a91072211f68a2077591e7aa1`) sincronizado con `origin/main`.
