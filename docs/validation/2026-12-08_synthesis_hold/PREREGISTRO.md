# PREREGISTRO — Levantamiento del HOLD E3-R3 de Synthesis brokered (rig 2026-12-08)

Sellado **antes** de E0 y antes de abrir MO2. El sello es `PREREGISTRO.md.sha256` (SHA-256 de este archivo). Cambiar
cualquier criterio, caso, N o script después del sello invalida la medición: cualquier desvío se registra como
desvío en `final-report.md`, no se reescribe acá.

## 1. Qué se mide y por qué

La barrera `_CONTENCION_SYNTHESIS_VERIFICADA` (`sky_claw/local/mo2/brokered_synthesis.py`) solo se levanta si hay
evidencia, **sobre el binario final**, de que **todo** el árbol .NET de la Fase 2 (CLI → shims → `dotnet`/patchers,
más los procesos de vida corta como `dotnet --info`) vive dentro del Job del worker y muere al cortar. Faltan tres
condiciones de la auditoría E3-R3 (`docs/audits/2026-11-01_e3r3_job_object_supervision_fence.md:249-261`): evidencia
sobre el binario final, bundle del bridge ejercido y política de teardown. El APTO del auditor independiente, con
evidencia propia, es la cuarta y no la produce este paquete.

El 07/12 (H2) falló el criterio estricto de pertenencia: 1 miembro del Job sin identidad en 2 de 3 corridas. Casi
seguro era el `dotnet --info` que lanza el CLI y que el muestreo de 200 ms no alcanzaba. Este paquete reemplaza el
muestreo como única fuente por un **trazador de procesos elevado** (eventos de arranque y fin del kernel, vía WMI
`Win32_ProcessStartTrace`/`Win32_ProcessStopTrace`) y agrega el contador del propio Job (`TotalProcesses`).

## 2. Identidad de lo medido

| Pieza | Valor |
|---|---|
| Commit C1 (código + tests, barrera en `True`) | `4fd7d48ea44ea24a91072211f68a2077591e7aa1` (rama `feat/synthesis-hold-lift`, empujada sin PR) |
| Árbol de C1 | `887a301693a918551ee1860c28e5b63a5cb49643` |
| Exe candidato | `SkyClawApp_hold_44aeb434.exe`, SHA-256 `44aeb434adba39cd4684c16bfa923bb4b3b0255e1d6260eba8806dc8f10a936c`, 56 414 914 bytes |
| Build | `scripts/build_controlado.py --profile base`, `controlled_certifiable`, PyInstaller 6.22.3, Python 3.11.9, 0 archivos sucios antes y después, smoke interno aprobado |
| Smoke externo | `scripts/smoke_frozen_executable.py` sobre el exe: rc=0 |
| Bytecode | `PYZ.pyz` → `sky_claw.local.mo2.brokered_synthesis`: `LOAD_CONST True → _CONTENCION_SYNTHESIS_VERIFICADA` |
| Host | fuente del worktree en C1 (el driver verifica `HEAD == C1`, `sky_claw/` limpio y que `sky_claw.__file__` salga del worktree) |
| Worker | el exe candidato, lanzado por MO2 a través del bridge instalado **desde ese exe** (E0) |
| Rig | `G:\SkyClaw_R0_Rig_G\synthesis_20261205`, MO2 portable del rig, perfil `SynthesisRig`, `SKYCLAW_ISOLATED=1`, patchers TofuPatcher, WaterDoesDamage y MinimalPatcher |

Scripts (SHA-256 al sellar):

| Script | SHA-256 |
|---|---|
| `driver/hold_driver.py` | `43013d7d8847e570fbdf99536d38b1cd9d2a6c86466d32392b08815e7b47e006` |
| `driver/hold_observador.py` | `722e6ef808a0cd9bcd0496d7a0bd703e107f5d482a7d5a45376c335fa60a2a3a` |
| `driver/hold_analisis.py` | `1b260c1f410ba9b216e2fbdb352e7d9e1b6134fbf0d1235ac5a4c169ca6dfa87` |
| `driver/hold_secuencia.py` | `cfb51f31dcaf6abef6239bf2e5e8207f5deeffeb1f0228479331e72b7ef3ac2e` |
| `driver/traza_procesos.ps1` | `c86e52bc6f5a47165246c255aa42f7cdb9c0554242b74bb7b53788da655d1617` |
| `driver/Iniciar_Trazador.bat` | `9ba3dd52b92e6a9577fbd524b9dbae39dc9fd081ed45b1369d87ed2fba0c25ea` |
| `driver/verificar_cuarentena.py` | `586f94ad3aa46546797fb83f137d28654ce2635582ec45218842e8feda975091` |
| `calibracion/calibrar_accounting.py` | `1d36621655bc65740c0ad7d81e6f6d89863ad3acf0cfa944e8fb1496e466e1b8` |

## 3. Instrumentos

- **Trazador** (`traza_procesos.ps1`): lo abre el operador como administrador (`Iniciar_Trazador.bat`; la UAC la
  acepta él). Escribe `trace/procesos.jsonl`: un renglón por arranque/fin de proceso (pid, ppid, imagen, hora del
  evento, `ExitStatus`), latido cada 2 s, errores. Solo lectura.
- **Observador** (`hold_observador.py`): proceso aparte por corrida de Fase 2. Cada ~100 ms abre el Job **por nombre**
  con `JOB_OBJECT_QUERY`, lee PIDs (clase 3), contabilidad (clase 1) y límites (clase 9) y **cierra el handle en la
  misma muestra**. Un handle retenido demoraría el `KILL_ON_JOB_CLOSE` (que dispara recién al cerrarse el último) y
  taparía una falla. Un error de la API es una muestra **inválida**, nunca «Job vacío». También ejecuta el corte de
  E5/E6 y revisa sobrevivientes a +0/+2/+10/+30 s.
- **Driver** (`hold_driver.py`): composición productiva (`start_full` + `SupervisorAgent` + tool
  `iniciar_run_synthesis`; corte = `GestorDeTrabajosDeSynthesis.cerrar()`). Antes de cada corrida lanza 10 procesos
  **canario** de vida corta (`cmd /c exit 0`).
- **Análisis** (`hold_analisis.py`): implementa los criterios de §5 **tal cual**; produce `cases/veredictos.json`.
- **Calibración** (`calibracion/calibrar_accounting.py`, corrida antes del sello en esta máquina): un proceso que nace
  en el Job A y después se asigna a un Job B anidado (el patrón de `run_capture(require_job=True)`) cuenta **una sola
  vez** en `TotalProcesses` de A (A=2 con padre + nieto). Sin esto, (ii) podría dar un falso FAIL por doble conteo.
  El observador también se probó contra un Job local con nombre (`KILL_ON_JOB_CLOSE`, cmd + ping + conhost →
  `TotalProcesses=3`; al cerrar el último handle el hijo murió y el Job desapareció).

## 4. Casos, en este orden

| Caso | Qué | N | Proceso |
|---|---|---|---|
| E0 | Con MO2 cerrado, `SkyClawApp_hold_44aeb434.exe --mode install-vfs-bridge`. PASS: rc 0, `bundle_digest` del `bridge_config.json` == digest del bundle de C1 == digest recalculado del instalado, y `worker_executable` == el candidato | 1 | `e0` |
| E1 | Corrida nominal tibia, criterio N/N completo | 10 | `serie` (un proceso, 10 corridas) |
| E2 | Corte con `cerrar()` al **aparecer** el CLI / el primer shim / el primer patcher (solo dentro del árbol del worker) | 3 | `e2` ×3 (un proceso cada uno: `cerrar()` cierra la admisión) |
| E3 | Timeout de la corrida: plazo inyectado de **5 s** (desvío declarado: valor por defecto de `run_timeout_seconds` parcheado antes de componer; el driver registra el valor de los servicios vivos) | 1 | `e3` |
| E4 | Caché de builds borrada; corte con `cerrar()` 1,0 s después de aparecer `dotnet build … --no-restore` (hijo del host: la Fase 1 corre en el host, en el Job anónimo de `run_capture`), seguido de una corrida nominal en otro proceso que debe pasar | 2 (+2 nominales) | `e4`, `nominal` |
| E5 | Muerte dura del worker efectivo (hijo onefile con `--vfs-worker`; si no existe, la raíz) con `taskkill /F` al aparecer el primer patcher | 1 | `e5` |
| E6 | Muerte dura del proceso de Sky-Claw (host) con `taskkill /F` al aparecer el primer patcher | 1 | `e6` |
| Cierre | Corrida nominal final; registra el SHA-256 de `Synthesis.esp` en la raíz `Sky-Claw Synthesis Output` | 1 | `cierre` |

La secuencia la corre `hold_secuencia.py` en tres tramos (`a` = E1…E5, `e6`, `cierre`), cada paso en su proceso. El
secuenciador se detiene en el primer rc ≠ 0 y no reintenta.

## 5. Criterios (lo que hace `hold_analisis.py`)

Definiciones. *D* = descendientes del worker raíz en la **traza** (cierre por ppid, respetando el orden temporal para
descartar PID reciclado). Raíz = el proceso con `--vfs-worker` cuyo padre es ModOrganizer.exe. Tolerancia de reloj
entre evento y muestra: 0,25 s. *Host-desc* = descendientes del host nacidos durante la corrida, sin el observador.

**Salud de la medición (si falla ⇒ INCONCLUSO):** el trazador tiene `inicio` antes de la corrida, no termina durante
ella, 0 errores en la ventana, latidos sin huecos > 5 s, y los 10 canarios aparecen con arranque y fin. Cero muestras
inválidas de la API del Job. Existe al menos una muestra evaluable (sin arranques de *D* a ±0,25 s) posterior al último
arranque de *D*.

**Contención — Job = árbol, N/N con identidad (corridas con worker):**
- **(i) Límites:** en toda muestra válida, `KILL_ON_JOB_CLOSE` y ni `BREAKAWAY_OK` ni `SILENT_BREAKAWAY_OK`.
- **(ii) Conteo:** en la última muestra evaluable, `TotalProcesses` == cantidad de *D* nacidos hasta esa muestra.
  Cubre los procesos de vida corta que ninguna muestra alcanza.
- **(iii) Identidad:** todo PID de la lista del Job en cada muestra corresponde a un proceso de *D* vivo en ese
  instante.
- **(iv) Nadie afuera:** todo proceso de *D* vivo en una muestra posterior a la primera en que la raíz figura en el
  Job está en la lista del Job. Los nacidos antes de esa asignación (raíz e hijo onefile) deben verse en el Job al
  menos una vez.
- **(v) Teardown:** el Job desaparece; 0 sobrevivientes (pid + create_time) a +0/+2/+10/+30 s; todo *D* tiene fin a
  ≤ 2 s del fin del Job; todo host-desc tiene fin; y el log del producto tiene `VFS worker_exit confirmado` para el
  `job_id` (el bridge solo emite `worker_exit` con el Job vacío). En E6 este último no aplica (el host está muerto).

**Por caso:**
- **E1, nominales post-E4 y cierre:** (i)–(v) y estado `exitoso`.
- **E2:** (i)–(v); estado `cancelado`; ningún *D* nace después de T_c + 5 s; todo *D* termina a ≤ T_c + 30 s.
  T_c = instante de la llamada a `cerrar()`.
- **E3:** (i)–(v); estado `fallido` con motivo de timeout.
- **E4:** host-desc: ningún arranque después de T_c + 5 s, todo termina a ≤ T_c + 30 s, estado `cancelado`. Además, la
  nominal siguiente cumple lo de E1.
- **E5:** (i)–(v); ningún *D* nace después de T_c + 5 s; todo *D* termina a ≤ T_c + 30 s. T_c = el `taskkill`.
- **E6:** (i)–(iv), (v) sin el `worker_exit` del log; todo *D* termina a ≤ T_c + 30 s. Que nazcan procesos después del
  corte se **registra** pero no falla: el worker puede seguir hasta notar la caída del socket.

**Discriminación de los cortes (si falla ⇒ INCONCLUSO, se repite):** en E2/E3/E5/E6, la corrida NO llegó a su fin
natural (los tres patchers arrancados y CLI con `ExitStatus` 0). En E4, al menos un `dotnet` del host estaba vivo en
T_c.

**Veredicto por corrida:** INCONCLUSO si falla la salud o la discriminación; si no, FAIL ante cualquier criterio
incumplido; si no, PASS.

## 6. Reglas de parada y de decisión

- Una corrida INCONCLUSA se repite hasta **2 veces** con el mismo procedimiento. Para E3, si el plazo de 5 s no
  discrimina, la repetición usa **3 s**. Todos los intentos quedan en el paquete.
- Un FAIL **no se repite para taparlo**: se registra, el HOLD se mantiene y el arreglo va a un PR correctivo con test
  en rojo.
- No se arregla nada durante el rig. El driver no libera cuarentenas ni fuerza locks: si E5/E6 dejan cuarentena,
  `verificar_cuarentena.py` inspecciona (lock, procesos vivos, Jobs de los manifiestos) y la liberación la decide el
  operador, con su decisión registrada en `logs/cuarentena.jsonl`.
- **Regla de levantamiento:** E0 PASS, E1 10/10 PASS, E2 3/3, E3, E4 2/2 con sus 2 nominales, E5, E6 y cierre PASS,
  más el APTO del auditor independiente. Cualquier otra cosa mantiene la barrera en `False` en `main`.

## 7. Predicciones (no son criterios)

- E1: (iii) nombra al miembro que H2 no pudo identificar (esperado: `dotnet.exe` del `dotnet --info`).
- E5: el bridge ve salir al worker y termina el Job: árbol vacío en < 2 s.
- E6: el worker recibe EOF del socket del host, cancela su ejecución y sale; árbol vacío en < 10 s. Al volver a
  arrancar el host, cuarentena probable.

## 8. Qué NO certifica

- La GUI del exe: el host es la fuente de C1, no el exe congelado. El exe se ejerce como worker y como instalador del
  bridge.
- La Fase 1 dentro del exe: corre en el host desde fuente.
- Otra versión de MO2, otra máquina, otro set de patchers ni caché de NuGet fría.
- `HITLGuard.request_approval` reemplazado por una aprobación automática registrada (desvío declarado, igual que en
  07/12 y 08/12).
- El efecto observador del muestreo: un `OpenJobObject` transitorio cada ~100 ms podría demorar microsegundos el cierre
  del último handle.
