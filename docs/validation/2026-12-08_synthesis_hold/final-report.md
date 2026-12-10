# Informe final — Rig de contención para el levantamiento del HOLD E3-R3 de Synthesis brokered (2026-12-08)

### Semáforo de Cierre: 🟢 VERDE — BAJA
- **Estado:** `DONE_WITH_LIMITATIONS`
- **Recomendación al propietario:** Mergear este paquete de evidencia (solo documentación, ahora con el informe `APTO` del auditor independiente incluido) y continuar con el PR dedicado de levantamiento del HOLD (#1143).
- **SHA / Versión verificada:** C1 `4fd7d48ea44ea24a91072211f68a2077591e7aa1` (árbol `887a301693a918551ee1860c28e5b63a5cb49643`, rama `feat/synthesis-hold-lift` sin PR) · exe `SkyClawApp_hold_44aeb434.exe` (SHA-256 `44aeb434adba39cd4684c16bfa923bb4b3b0255e1d6260eba8806dc8f10a936c`)
- **Honestidad de verificación:**
  - *Ejecutado:* E0 (1/1 PASS tras subir etiqueta MIC del rig), E1 (10/10 PASS: `e1-A01..A02` + `nominal-e1-B01..B08`, 16/16 en todas), E2 (3/3 PASS: CLI 9/9, shim 12/12, patcher 12/12), E3 (1/1 PASS: timeout 5 s, 9/9), E4 (2/2 PASS en pleno `dotnet build --no-restore` + 2/2 nominales post-E4 PASS 16/16), E5 (1/1 PASS: `taskkill /F` worker, 10/10, 0,426 s, sin cuarentena), E6 (1/1 PASS: `taskkill /F` host, 12/12, 0,648 s, cuarentena esperada liberada por el operador) y Cierre (`cierre-3` PASS 16/16, `Synthesis.esp` `fe9b7b8a…`); análisis v1 ([veredictos.json](cases/veredictos.json)) y v2 ([veredictos_v2.json](cases/veredictos_v2.json)) re-ejecutados sobre el árbol del paquete.
  - *Leído en código:* [PREREGISTRO.md](PREREGISTRO.md), [DESVIO_D1.md](DESVIO_D1.md), drivers y analizadores en `driver/`, logs crudos y salidas del verificador de cuarentena.
  - *No verificado:* GUI del `.exe` congelado (host corrió desde fuente de C1), Fase 1 dentro del `.exe`, `HITLGuard` interactivo real (auto-aprobado declarado), otra máquina/MO2/set de patchers ni caché de NuGet fría. El auditor independiente emitió **`APTO`** con re-derivación de 19/19 corridas y re-corrida propia en rig real ([INFORME_AUDITOR_INDEPENDIENTE_E3R3.md](INFORME_AUDITOR_INDEPENDIENTE_E3R3.md), SHA-256 `3125e0cf71de2ce61b0c890b370b6f5673dcc7cd48ee1b17d66cc7138c5e7e38`).
- **Hallazgos clasificados:**
  - 🔴 Bloqueantes (P0/P1): Ninguno en contención E3-R3 ni en el árbol de procesos .NET.
  - 🟡 Diferidos / Limitaciones (P2): (1) Desvíos de instrumento D-1..D-5 ([DESVIO_D1.md](DESVIO_D1.md)) a evaluar por el auditor; (2) `LoopGuardrailMiddleware` (`max_repeats=3`) bloquea la 3.ª ejecución consecutiva idéntica de `execute_synthesis_pipeline` en el mismo proceso (D-3, no verificado en GUI); (3) `file_permissions.py::_get_current_logon_sid` lanza `UnicodeDecodeError` (`0xe0`) si `PYTHONUTF8=1` está activo en Windows en español al leer `whoami /groups` (observado en `verificar_cuarentena.py`, fuera del flujo del driver); (4) `hold_driver.py::build_context` no cerró `ctx` al levantar `CUARENTENA` antes de retornarlo (`cierre-2`, defecto del script de rig, no del producto); (5) limitaciones declaradas de superficie en [PREREGISTRO.md §8](PREREGISTRO.md).
  - 🟢 Descartados (P3 / ruido de bots): Ninguno.
- **Por qué corresponde detenerse (o seguir) ahora:** El contrato de este paquete es aportar evidencia preregistrada y reproducible sobre el binario final sin tocar código productivo ni levantar `_CONTENCION_SYNTHESIS_VERIFICADA` en `main`. Todos los casos del preregistro dieron PASS; el próximo paso es el APTO del auditor independiente con evidencia propia y recién después el PR dedicado del levantamiento del HOLD.

---

> **Operador:** Facundo (dueño del rig) · **Aprobador:** Facundo · **Auditor independiente:** **`APTO`** ([INFORME_AUDITOR_INDEPENDIENTE_E3R3.md](INFORME_AUDITOR_INDEPENDIENTE_E3R3.md), SHA-256 `3125e0cf71de2ce61b0c890b370b6f5673dcc7cd48ee1b17d66cc7138c5e7e38`, sesión independiente con re-derivación 19/19 y re-corrida propia E1/E2/E5 PASS).
>
> **Alcance:** Paquete de evidencia del rig real Windows + MO2/USVFS para las condiciones E3-R3 del levantamiento de `_CONTENCION_SYNTHESIS_VERIFICADA` (`sky_claw/local/mo2/brokered_synthesis.py`). **Este PR no modifica código productivo y no levanta el HOLD en `main`.**

## 1. Identidad de lo medido y sello

| Pieza | Valor | Evidencia |
|---|---|---|
| Preregistro sellado (antes de E0 y de abrir MO2) | SHA-256 `3f28e93175a39eefba5c9dacb8b16b57ab11399d002272ab76a9c6cc1d08c9c3` (commits `60c3dce0` / `12b7d695`) | [PREREGISTRO.md](PREREGISTRO.md) · [PREREGISTRO.md.sha256](PREREGISTRO.md.sha256) |
| Commit candidato C1 (código + tests, barrera en `True`) | `4fd7d48ea44ea24a91072211f68a2077591e7aa1` (árbol `887a301693a918551ee1860c28e5b63a5cb49643`, rama `feat/synthesis-hold-lift` empujada sin PR) | `logs/*-verificacion.json` |
| Binario candidato (`--vfs-worker` e instalador del bridge) | `SkyClawApp_hold_44aeb434.exe`, SHA-256 `44aeb434adba39cd4684c16bfa923bb4b3b0255e1d6260eba8806dc8f10a936c`, 56.414.914 bytes | [build.log](build/build.log) · [exe-registro.json](build/exe-registro.json) |
| Build y smoke del `.exe` | `scripts/build_controlado.py --profile base`, `controlled_certifiable`, PyInstaller 6.22.3, Python 3.11.9, 0 archivos sucios; `smoke_frozen_executable.py` `rc=0` | [build.log](build/build.log) · [smoke.log](build/smoke.log) |
| Verificación de bytecode del `.exe` | `PYZ.pyz` → `sky_claw.local.mo2.brokered_synthesis`: `LOAD_CONST True → _CONTENCION_SYNTHESIS_VERIFICADA` | [verificar_bytecode.py](build/verificar_bytecode.py) |
| Bundle del bridge ejercido | Instalado desde el exe candidato (`--mode install-vfs-bridge`), `bundle_digest` = `40023718f8b95b62a4d224f68399422c52c50dc3ffb822dbccefbc92b1b742eb` == fuente C1 == recalculado en disco; `worker_executable` == candidato | [e0.json](cases/e0.json) |
| Rig y aislamiento | `G:\SkyClaw_R0_Rig_G\synthesis_20261205`, MO2 2.5.2 portable (abierto por el operador desde Explorador), perfil `SynthesisRig`, `SKYCLAW_ISOLATED=1`, patchers `TofuPatcher`, `WaterDoesDamage`, `MinimalPatcher` | `logs/*-producto.log` |
| Trazador elevado de procesos | `traza_procesos.ps1` (`Win32_ProcessStartTrace`/`Win32_ProcessStopTrace`), 46.145 eventos de proceso, 1.280 latidos, **0 errores**, `inicio`..`fin` limpios | [procesos.jsonl](trace/procesos.jsonl) |

## 2. Resultados (oráculos del PREREGISTRO evaluados por `hold_analisis_v2.py`)

El análisis v1 sellado ([veredictos.json](cases/veredictos.json)) quedó `INCONCLUSO` por el retraso de entrega de `TIME_CREATED` en WMI (D-1, 0,64–2,25 s, nunca negativo). Ambos archivos (`veredictos.json` y `veredictos_v2.json`) se preservan intactos en `cases/`.

| Caso | Corridas | Resultado (v2) | `TotalProcesses` / Árbol | Teardown (`fin_job − T_c`) y sobrevivientes (+0/+2/+10/+30 s) | Evidencia |
|---|---|---|---|---|---|
| **E0** | `e0` (intento 2; intento 1 falló fail-closed por etiqueta MIC `Low` del volumen, ver §4) | **PASS** (1/1) | — | `rc=0`, `bundle_digest` = `40023718…` == fuente C1 == instalado, `worker_executable` == candidato | [e0.json](cases/e0.json) · [e0-intento1.json](cases/e0-intento1.json) |
| **E1** | `e1-A01`, `e1-A02` + `nominal-e1-B01..B08` (`e1-A03..A10` `NO_EJECUTADA` por D-3) | **PASS** (**10/10**) | **16 / 16** en las 10 (`invalidas=0`, `iii=True`, `iv=True`) | `estado=exitoso`, `VFS worker_exit confirmado`, 0 sobrevivientes en las 10; `Synthesis.esp` `fe9b7b8a…` | [e1-A01.json](cases/e1-A01.json) · [e1-A02.json](cases/e1-A02.json) · `cases/nominal-e1-B01..B08.json` |
| **E2** | `e2-cli`, `e2-shim`, `e2-patcher` | **PASS** (**3/3**) | CLI **9/9**, shim **12/12**, patcher **12/12** (`invalidas=0`) | `estado=cancelado`; `cerrar()` en 0,256 / 0,252 / 0,250 s; Job vacío en **0,204 / 0,155 / 0,157 s**; 0 sobrevivientes; `Synthesis.esp` preservado | [e2-cli.json](cases/e2-cli.json) · [e2-shim.json](cases/e2-shim.json) · [e2-patcher.json](cases/e2-patcher.json) |
| **E3** | `e3-1` (timeout inyectado de 5 s declarado) | **PASS** (1/1) | **9 / 9** (`invalidas=0`) | `estado=fallido` (`"Synthesis timed out after 5s"`), 0 sobrevivientes, `VFS worker_exit confirmado` | [e3-1.json](cases/e3-1.json) · [e3-1-observador.json](cases/e3-1-observador.json) |
| **E4** | `e4-1`, `e4-2` (caché de builds borrada, corte 1 s tras ver `dotnet build … --no-restore`) + `nominal-post-e4-1`, `nominal-post-e4-2` | **PASS** (**2/2 + 2/2**) | Post-E4: **16 / 16** en las 2 (`invalidas=0`) | `e4-1`/`e4-2`: build vivo en `T_c`, `estado=cancelado`, `cerrar()` 0,095 / 0,556 s, 0 procesos tardíos ni vivos a +30 s; las 2 nominales posteriores `exitoso` con `Synthesis.esp` `fe9b7b8a…` | [e4-1.json](cases/e4-1.json) · [e4-2.json](cases/e4-2.json) · [nominal-post-e4-1.json](cases/nominal-post-e4-1.json) · [nominal-post-e4-2.json](cases/nominal-post-e4-2.json) |
| **E5** | `e5-1` (`taskkill /F` sobre worker efectivo al ver `TofuPatcher.exe`) | **PASS** (1/1) | **10 / 10** (`invalidas=0`) | Job vacío en **0,426 s**, 0 sobrevivientes, `VFS worker_exit confirmado`, **sin cuarentena** (`logs/cuarentena.jsonl` fila 1: `limpio: true`) | [e5-1.json](cases/e5-1.json) · [e5-1-observador.json](cases/e5-1-observador.json) |
| **E6** | `e6-1` (`taskkill /F` sobre host PID `9840` al ver `TofuPatcher.exe`) | **PASS** (1/1) | **12 / 12** (`invalidas=0`) | Job vacío en **0,648 s** tras caer el host, 0 sobrevivientes a +0/+2/+10/+30 s; al reiniciar el broker entró en cuarentena por diseño y `rollback_reconciler` restauró `Synthesis.esp` automáticamente | [e6-1.json](cases/e6-1.json) · [e6-1-observador.json](cases/e6-1-observador.json) · [cuarentena.jsonl](logs/cuarentena.jsonl) |
| **Cierre** | `cierre-3` (tras expirar lease de E6 y liberar cuarentena con decisión del operador) | **PASS** (1/1) | **16 / 16** (`invalidas=0`) | `estado=exitoso`, 0 sobrevivientes, `Synthesis.esp` SHA-256 `fe9b7b8a9ef8d25eaae625abb161f7772d1d1b8461fdb27f307280ffb0625275`, 0 rollbacks, `overwrite` vacío, lock libre, sin cuarentena | [cierre-3.json](cases/cierre-3.json) · [proceso-cierre-3.json](cases/proceso-cierre-3.json) |

## 3. Resolución del fallo estricto H2 del 2026-12-07

En la corrida del 07/12 (`H2`), el muestreo cada 200 ms vio 1 miembro del Job «sin imagen» en 2 de 3 corridas. Con el trazador del kernel + `JobObjectBasicAccountingInformation.TotalProcesses`, las **13 corridas nominales completas** (`e1-A01..A02`, `nominal-e1-B01..B08`, `nominal-post-e4-1..2`, `cierre-3`) exhiben exactamente **16 procesos en la traza y `TotalProcesses = 16` en el Job**, con identidad 100 % resuelta (`iii_sin_identidad = []`, `iv_fuera = []`):

```text
ModOrganizer.exe
└─ SkyClawApp_hold_44aeb434.exe              (1: bootloader onefile)
   └─ SkyClawApp_hold_44aeb434.exe           (2: worker efectivo --vfs-worker)
      ├─ SkyClawApp_hold_44aeb434.exe        (3: nieto de atestación onefile, vida corta ~1 s)
      └─ Synthesis.Bethesda.CLI.exe          (4) + conhost.exe (5)
         ├─ dotnet.exe                       (6: `dotnet --info` del CLI, vida corta) + conhost.exe (7)
         ├─ SkyClawSynthesisShim.exe         (8) + TofuPatcher.exe (9) + conhost.exe (10)
         ├─ SkyClawSynthesisShim.exe         (11) + WaterDoesDamagePatcher.exe (12) + conhost.exe (13)
         └─ SkyClawSynthesisShim.exe         (14) + dotnet.exe [MinimalPatcher] (15) + conhost.exe (16)
```

La predicción de [PREREGISTRO.md §7](PREREGISTRO.md) se confirma: los procesos de vida corta son el `dotnet.exe` (`dotnet --info`) que lanza `Synthesis.Bethesda.CLI.exe` (junto con su `conhost.exe`) y el nieto de atestación onefile; todos nacen y mueren dentro del Job del worker.

## 4. Desvíos, incidentes de entorno y secuencia post-E6

1. **Entorno — E0 intento 1 (etiqueta MIC `Low` en `G:\SkyClaw_R0_Rig_G`):** `--mode install-vfs-bridge` falló cerrado con `EtiquetaIntegridadInseguraError` (comportamiento introducido en #1128: `G:\SkyClaw_R0_Rig_G` heredaba etiqueta Low). El operador autorizó y ejecutó [entorno/Subir_Etiqueta_Rig.bat](entorno/Subir_Etiqueta_Rig.bat) (`icacls "G:\SkyClaw_R0_Rig_G" /setintegritylevel (OI)(CI)M`; registro en [entorno/entorno-etiqueta-integridad.log](entorno/entorno-etiqueta-integridad.log)). E0 intento 2 dio **PASS** sin cambios de código.
2. **Desvíos D-1 a D-5 (instrumento de análisis, publicados con fecha antes de consumir resultados):** documentados íntegramente en [DESVIO_D1.md](DESVIO_D1.md) (commits `c56773f1`, `1ed9cdfd`, `ee430ee0`, `32c4a009`, `57ce051d` en esta rama):
   - **D-1:** retraso de entrega WMI `TIME_CREATED` (medido en todos los casos dentro de `[0,07 s, 2,25 s]`, por debajo de la cota verificada de `3,0 s`); `hold_analisis_v2.py` usa intervalo `[t − 3,0 s, t]` y `create_time` exacto de `psutil` cuando el observador vio el proceso.
   - **D-2:** acotar `host-desc` al fin de cada corrida y excluir todos los observadores registrados (alineación con el texto de `PREREGISTRO.md §5`).
   - **D-3:** `e1-A03..A10` rechazadas en 0 s con `CircuitBreakerTripped` por `LoopGuardrailMiddleware` (`max_repeats=3`); marcadas `NO_EJECUTADA` (observadores en espera cerrados manualmente y registrados en [observadores_cortados_D3.jsonl](logs/observadores_cortados_D3.jsonl)) y reemplazadas por `nominal-e1-B01..B08` (una por proceso) para completar N = 10.
   - **D-4:** regla adicional para `(ii)`: `TotalProcesses == len(árbol completo)` sin ninguna muestra que lo supere.
   - **D-5:** el chequeo de texto de E3 acepta `"timed out"` además de `"timeout"`/`"plazo"`.
3. **Secuencia post-E6 (`cierre-1` → `cierre-2` → liberación de cuarentena → `cierre-3`):**
   - `cierre-1` (18:53:01) se detuvo por `LEASE_VIVA` (`Synthesis.esp`, ~594 s restantes de la muerte dura del host PID `9840` en E6; [SECUENCIA_DETENIDA_cierre-1_lease_e6.json](logs/SECUENCIA_DETENIDA_cierre-1_lease_e6.json)).
   - `cierre-2` (19:05:08, tras esperar 600 s con [cierre_reintento.cmd](driver/cierre_reintento.cmd)): la lease había expirado, `rollback_reconciler` restauró automáticamente `Sky-Claw Synthesis Output\Synthesis.esp` (`fe9b7b8a…`) desde el backup huérfano ([cierre-2-producto.log](logs/cierre-2-producto.log)), y `VfsExecutionBroker.start()` reclamó el lock huérfano de E6 y puso la instancia en **cuarentena por diseño** (`reclamación de lock huérfano tras salida no limpia de broker previo`). El script `hold_driver.py` registró el error en [proceso-cierre-2.json](cases/proceso-cierre-2.json) pero quedó colgado al salir reteniendo el `.lock` porque `build_context` lanzó antes de devolver `ctx` (no ejecutó `ctx.stop()`).
   - `verificar_cuarentena.py` confirmó 0 procesos de worker/CLI/patcher vivos y 0 Jobs activos (único problema: PID `2816` del propio `cierre-2`). Con autorización explícita del operador Facundo, se cerró `cierre-2` y se liberó la cuarentena con `verificar_cuarentena.py --liberar` (`limpio: true`, `cuarentena_despues_existe: false`, registrado en [cuarentena.jsonl](logs/cuarentena.jsonl)).
   - `cierre-3` (19:08:58) completó en **PASS** (`16/16`, `Synthesis.esp` `fe9b7b8a…`, lock libre, sin cuarentena).

## 5. Hallazgos de producto fuera de alcance (🟡, sin tocar aquí)

- **Cortacircuitos anti-bucle (D-3):** `LoopGuardrailMiddleware` (`max_repeats=3`) bloquea la 3.ª invocación consecutiva idéntica a `execute_synthesis_pipeline` en un mismo proceso hasta reiniciar o rearmar. No se verificó en la GUI física; queda como observación fuera de alcance de E3-R3.
- **`PYTHONUTF8=1` en Windows en español:** al ejecutar `verificar_cuarentena.py --liberar` desde un shell con `PYTHONUTF8=1`, `sky_claw/app/security/file_permissions.py::_get_current_logon_sid` recibió `UnicodeDecodeError` (`0xe0`) al decodificar `whoami /groups` (salida OEM CP850) y `result.stdout` quedó `None`. El driver (`hold_driver.py:628`) limpia `PYTHONUTF8`/`PYTHONIOENCODING` al arrancar, así que el rig no estuvo afectado; queda registrado como hallazgo 🟡 aparte.

## 6. Qué NO certifica

Se mantienen íntegras las fronteras de [PREREGISTRO.md §8](PREREGISTRO.md):

- **No certifica la GUI del `.exe`:** el host corrió desde la fuente de C1, no desde la GUI congelada. El `.exe` se ejerció como worker (`--vfs-worker`) y como instalador del bridge (`--mode install-vfs-bridge`).
- **No certifica la Fase 1 dentro del `.exe`:** la Fase 1 corrió en el host desde fuente.
- **No certifica otra versión de MO2, otra máquina, otro conjunto de patchers ni caché de NuGet fría.**
- **No certifica el flujo interactivo de `HITLGuard`:** `HITLGuard.request_approval` fue sustituido por una aprobación automática registrada (desvío declarado).
- **No elimina el efecto observador mínimo del muestreo:** `OpenJobObject` transitorio cada ~100 ms podría demorar microsegundos el cierre del último handle.
- **No levanta `_CONTENCION_SYNTHESIS_VERIFICADA` en `main`:** falta el informe `APTO` del auditor independiente con evidencia propia y el PR dedicado de levantamiento.

## 7. Reproducibilidad para el auditor independiente

Desde un checkout de esta rama en `docs/validation/2026-12-08_synthesis_hold/`:

1. Verificar sello del preregistro y hashes de los scripts sellados (con blobs LF del árbol git):
   ```powershell
   git cat-file blob HEAD:docs/validation/2026-12-08_synthesis_hold/PREREGISTRO.md | sha256sum
   ```
   Debe coincidir con `3f28e93175a39eefba5c9dacb8b16b57ab11399d002272ab76a9c6cc1d08c9c3` ([PREREGISTRO.md.sha256](PREREGISTRO.md.sha256)).
2. Re-derivar todos los veredictos desde la traza cruda y los JSON del driver/observador:
   ```powershell
   python driver/hold_analisis_v2.py
   python driver/hold_analisis.py
   ```
3. Verificar el binario candidato (`SkyClawApp_hold_44aeb434.exe`) y el bytecode de C1 (`4fd7d48ea44ea24a91072211f68a2077591e7aa1`):
   ```powershell
   python build/verificar_bytecode.py G:\SkyClaw_R0_Rig_G\synthesis_20261205\exe\SkyClawApp_hold_44aeb434.exe
   ```

## 8. Firmas

- **Operador:** Facundo (MO2 abierto desde Explorador, trazador elevado, autorización de `Subir_Etiqueta_Rig.bat`, autorización de cierre de `cierre-2` y liberación de cuarentena post-E6).
- **Aprobador:** Facundo.
- **Auditor independiente:** **`APTO`** — [INFORME_AUDITOR_INDEPENDIENTE_E3R3.md](INFORME_AUDITOR_INDEPENDIENTE_E3R3.md) (SHA-256 `3125e0cf71de2ce61b0c890b370b6f5673dcc7cd48ee1b17d66cc7138c5e7e38`): verificó 9/9 blobs LF del preregistro, 42/42 módulos de `PYZ.pyz` contra C1 `4fd7d48e`, re-derivó 19/19 corridas con worker + E4 sin el bug D-2, y ejecutó re-corrida propia en el rig (`nominal-aud-e1-1` 16/16, `e2-aud-e2-patcher` 12/12 en +0,222 s, `e5-aud-e5-1` 10/10 en +0,548 s, sin cuarentena).
