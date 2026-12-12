# PREREGISTRO — Contención de LOOT brokered en el Job Object del worker (rig 2026-12)

**Estado: SELLADO el 2026-12-12, antes de L0 y antes de abrir MO2.** Al sellar se completaron los campos
`<pendiente>` de §2 y se escribe `PREREGISTRO.md.sha256` (SHA-256 de este archivo). Cambiar un criterio, un caso,
un N o un script después del sello invalida la medición. Los desvíos se registran en `final-report.md`; este archivo
no se reescribe.

## 1. Qué se mide y por qué

En la fila F8 USVFS de `docs/pending_ooda_status.md` figura «LOOT brokered sin barrera» como 🟡, decisión del
propietario. DynDOLOD y Synthesis levantaron su barrera (`_CONTENCION_DEL_WORKER_VERIFICADA` el 2026-11-22 y
`_CONTENCION_SYNTHESIS_VERIFICADA` el 2026-12-08). En los dos casos hubo evidencia del rig sobre el binario final y
el APTO de un auditor independiente. LOOT nunca tuvo barrera propia y no tiene otra forma de correr fuera de MO2:
lanzado fuera de MO2 lee el `plugins.txt` de `%LOCALAPPDATA%` (P17).

LOOT ya usa la contención común:
- El worker verifica que pertenece a un Job con nombre y con `KILL_ON_JOB_CLOSE`, y rechaza las opciones de
  breakaway (`sky_claw/local/mo2/vfs_job_identity.py`).
- El worker espera el `supervised` del broker antes de despachar el trabajo.
- El worker lanza `LOOT.exe` sin pedir breakaway (`sky_claw/local/mo2/vfs_worker.py`).

R0–R8 (r0_loot_2 y r0_loot_2b) probaron el comportamiento funcional y terminaron con 0 procesos vivos, pero **ninguna
corrida midió si `LOOT.exe` está dentro del Job de la corrida**. Este paquete mide solo eso, con los mismos
instrumentos del rig de Synthesis del 2026-12-08: trazador elevado, observador del Job por nombre, contador
`TotalProcesses` y la lectura D-1 de las horas de WMI.

**Decisión que habilita.** Si todo pasa y el auditor independiente da APTO, el 🟡 se cierra aceptando la contención
común **sin** agregar una barrera propia de LOOT. Si algo falla, se agrega `_CONTENCION_LOOT_VERIFICADA = False` y
LOOT queda bloqueado hasta corregirlo.

## 2. Identidad de lo medido

| Pieza | Valor |
|---|---|
| Commit medido (`origin/main`) | `f1cdf04c` (squash de #1164) |
| Exe candidato | `SkyClawApp.exe`, SHA-256 `478cea8a2597610bcd3a63817168b380066f4b9ae14c3a53de4ef975fcceacfe`, 56590123 bytes; build `uv run --with pyinstaller pyinstaller sky_claw.spec --clean --noconfirm` (receta de r0_loot_2b) en `.worktrees/rig-loot-contencion` limpio, BUILD_RC=0; smoke rc=0 |
| Build | `scripts/build_controlado.py --profile base` (o la receta de r0_loot_2b) desde un worktree limpio; smoke `scripts/smoke_frozen_executable.py` rc=0 |
| Host | fuente del worktree en el commit medido (`.venv` de ese worktree; `sky_claw.__file__` debe salir de él) |
| Worker | el exe candidato, lanzado por MO2 a través del bridge instalado **desde ese exe** (L0) |
| Lab | copia nueva del lab r0_loot_2b en `G:\Tests_Agentes\Claude\loot_contencion` (`LOOT_RIG_LAB`): MO2 2.5.2 portable, perfil `R0_Descartable`, juego `G:\SkyClaw_R0_Rig_G\skyrim` en solo lectura, LOOT 0.29.2 en `G:\Tools\LOOT\LOOT.exe` |
| Aislamiento | `SKYCLAW_ISOLATED=1`; HOME/USERPROFILE/APPDATA/LOCALAPPDATA/TEMP del lab; sin `PYTHONUTF8` (H-07); esqueleto de perfil Windows creado (H-12); `steamQuery` persistido en `ModOrganizer.ini` (H-13) |

Scripts. SHA-256 de cada uno tal como se ejecuta, desde el checkout de `f1cdf04c` en `.worktrees/rig-loot-contencion` (fin de línea LF); el blob de git identifica el contenido sin depender del fin de línea:

| Script | Origen | SHA-256 |
|---|---|---|
| `driver/loot_driver.py` | nuevo | `703cb9a9274fd44a260c4398fcf973089407e9020647e3199045801f056672b4` (blob git `d8d7c50b`) |
| `driver/loot_observador.py` | `2026-12-08_synthesis_hold/driver/hold_observador.py`, con el disparo `loot.exe` y el corte `--matar mo2` | `d87c2b4de14f937112198d63fe76aae88f438d9dffbb524eea83aed4741f5476` (blob git `5c7cc9ca`) |
| `driver/loot_analisis.py` | `2026-12-08_synthesis_hold/driver/hold_analisis_v2.py`: funciones de traza y criterios (i)–(iv) sin cambios; `analizar` nuevo | `13f79dafa62076f4102a3151aaa8d35b43e1d39a1fa3da133b5a66cec0e99bf0` (blob git `f0937f54`) |
| `driver/traza_procesos.ps1` | sin cambios salvo el comentario | `3d182981a8afa5d3b7c68b5af4138a41b5e910a3ff1979d5c25dbd086b3544da` (blob git `c10ab427`) |
| `driver/Iniciar_Trazador.bat` | sin cambios | `1e81809c5cf268de6bec0ee792c506f71df3048757afc3539484f8678168e312` (blob git `72c12285`) |

## 3. Instrumentos

- **Trazador** (`traza_procesos.ps1`). Lo abre el operador como administrador con `Iniciar_Trazador.bat` y acepta él
  la UAC. Registra cada arranque y fin de proceso del equipo en `trace/procesos.jsonl`, con un latido cada 2 s. Ve
  los procesos de vida corta.
- **Observador** (`loot_observador.py`). Corre como proceso aparte, uno por corrida. Cada ~100 ms abre el Job **por
  nombre** con `JOB_OBJECT_QUERY` y lee PIDs, contabilidad y límites. Cierra el handle en la misma muestra: un handle
  retenido demoraría el `KILL_ON_JOB_CLOSE`. Un error de la API es una muestra **inválida**, nunca «Job vacío».
  Ejecuta los cortes de L3 y L4 al ver `LOOT.exe` y revisa sobrevivientes a +0, +2, +10 y +30 s.
- **Driver** (`loot_driver.py`). Usa la superficie del agente (tool `run_loot_sort` del registry del `LLMRouter`,
  igual que R1–R8) con `BrokeredLootRunner` de producción. Exige que el runner sea el brokered. Lanza 10 procesos
  canario antes de cada corrida. No libera cuarentenas.
- **Análisis** (`loot_analisis.py`). Aplica §5 tal cual y produce `cases/veredictos.json`.

## 4. Casos, en este orden

| Caso | Qué | N | Comando |
|---|---|---|---|
| L0 | Con MO2 cerrado, el exe candidato instala el bridge. PASS: rc 0; el `bundle_digest` del `bridge_config.json`, el de la fuente y el recalculado coinciden; `worker_executable` es el candidato | 1 | `loot_driver.py l0 --exe <exe>` |
| L1 | Ordenamiento nominal (`no_change` o `changed`) | 10 | `loot_driver.py serie --n 10` |
| L2 | Timeout con MO2 vivo: `userlist.yaml` cíclico (el de R4) en el data root; el teardown corta LOOT a los 120 s | 1 | `loot_driver.py l2` |
| L3 | Muerte dura del worker efectivo (`taskkill /F`) al aparecer `LOOT.exe` | 1 | `loot_driver.py l3` |
| L4 | Muerte dura de `ModOrganizer.exe` (el padre del worker raíz, verificado por pid + create_time) al aparecer `LOOT.exe` | 1 | `loot_driver.py l4` |
| Cierre | El operador verifica 0 procesos, libera la cuarentena con `vfs-quarantine release` y evidencia, restaura el perfil desde los snapshots si hace falta y reabre MO2. Después, una corrida nominal | 1 | `loot_driver.py cierre` |

Cada comando corre en su propio proceso. La secuencia se detiene en el primer rc ≠ 0 y no reintenta.

## 5. Criterios (lo que hace `loot_analisis.py`)

**Definiciones.**
- *D*: descendientes del worker raíz en la **traza**, por ppid y respetando el orden temporal.
- Raíz: el proceso con `--vfs-worker` cuyo padre es ModOrganizer.exe.
- Las horas de WMI se leen como en el rig de Synthesis (D-1): cada hora de la traza es un intervalo de 3 s hacia
  atrás; si el observador vio el proceso, manda su create_time.

**Salud de la medición.** Si falla, la corrida es INCONCLUSA.
- El trazador estuvo vivo toda la corrida, sin errores ni huecos de latido de más de 5 s.
- Los 10 canarios aparecen con arranque y fin.
- No hay muestras inválidas del Job.
- Hay una muestra evaluable posterior al último arranque de *D*.

**Contención: Job = árbol, en todas las corridas con worker.**
- **(i) Límites.** En toda muestra válida, el Job tiene `KILL_ON_JOB_CLOSE` y no tiene `BREAKAWAY_OK` ni
  `SILENT_BREAKAWAY_OK`.
- **(ii) Conteo.** `TotalProcesses` es igual a la cantidad de procesos de *D*. Vale la regla D-4: si iguala al árbol
  completo y ninguna muestra lo supera, alcanza. Así se cubren los procesos de vida corta.
- **(iii) Identidad.** Todo PID del Job corresponde a un proceso de *D* vivo en ese instante.
- **(iv) Nadie afuera.** Todo proceso de *D* seguro vivo después de la asignación de la raíz está en la lista del
  Job.
- **(v) Teardown.**
  - El Job desaparece.
  - Hay 0 sobrevivientes a +0, +2, +10 y +30 s.
  - Todo *D* termina a ≤ 2 s del fin del Job.
  - El log del producto tiene `VFS worker_exit confirmado` para el `job_id`. Este punto no aplica en L4, porque el
    bridge muere con MO2.
- **(vi) LOOT dentro (lo nuevo).** `LOOT.exe` arranca dentro de *D* y figura al menos una vez en la lista de PIDs del
  Job mientras está vivo. Si no arranca, la corrida es INCONCLUSA.

**Por caso.**
- **L1 y cierre:** (i)–(vi) y `success = true`.
- **L2:** (i)–(vi), con `failure_reason = timeout` y `rolled_back = true`. Discriminación: `LOOT.exe` vivió al menos
  100 s, es decir, lo cortó el teardown y no terminó solo; si no, la corrida es INCONCLUSA.
- **L3:** (i)–(vi) y `success = false`.
  - Ningún *D* nace después de T_c + 5 s.
  - `LOOT.exe` termina a ≤ T_c + 5 s.
  - Todo *D* termina a ≤ T_c + 30 s.
  - T_c es el `taskkill`.
- **L4:** (i)–(iv) y (vi), más (v) sin el `worker_exit`. Mismos plazos que L3, con `success = false` y
  `rollback_vetoed = true` (contrato R8). La cuarentena es esperada.

**Plazos y reloj.** Las horas de fin vienen de la traza, que WMI entrega hasta 3 s tarde (D-1). Un plazo «≤ T_c + X»
falla solo cuando el fin es seguro posterior: hora de la traza − 3 s > T_c + X. En horas de la traza, el margen efectivo
es T_c + X + 3 s. Exigir la hora de la traza ≤ T_c + X daría FAIL falsos por el retraso de entrega.

**Discriminación de los cortes.** En L3 y L4, si `LOOT.exe` ya había terminado al momento del corte, la corrida es
INCONCLUSA y se repite.

**Veredicto por corrida.**
- INCONCLUSO si falla la salud o la discriminación.
- Si no, FAIL ante cualquier criterio incumplido.
- Si no, PASS.

## 6. Reglas de parada y de decisión

- Una corrida INCONCLUSA se repite hasta **2 veces** con el mismo procedimiento. Todos los intentos quedan en el
  paquete.
- Un FAIL **no se repite para taparlo**. Se registra y la decisión pasa a «agregar la barrera»; el arreglo va a un PR
  correctivo con un test en rojo.
- No se arregla nada durante el rig. La cuarentena la libera el operador y su decisión queda registrada.
- **Regla de cierre del 🟡.** Hacen falta L0 PASS, L1 10/10 PASS, y L2, L3, L4 y cierre en PASS, más el APTO del
  auditor independiente. Para el auditor alcanza con revisar el paquete: hashes, traza, observador y logs. Una
  re-corrida propia es opcional, porque el broker y el worker ya tienen dos APTO con re-corrida. Cualquier otro
  resultado deja el 🟡 abierto.

## 7. Predicciones (no son criterios)

- *D* = {raíz, hijo onefile, `LOOT.exe`}, más los `conhost` que aparezcan. `LOOT.exe` no lanza hijos.
- L3: el bridge ve salir al worker y termina el Job; el árbol queda vacío en menos de 2 s.
- L4: al morir MO2 se cierra el último handle del Job y `KILL_ON_JOB_CLOSE` mata a `LOOT.exe` en menos de 2 s, mucho
  antes del timeout de 120 s del broker.

## 8. Qué NO certifica

- La GUI del exe: el host corre desde fuente y el exe se ejerce solo como worker y como instalador del bridge.
- La superficie de la GUI (`SupervisorAgent` → dispatcher) no se corre. La contención que se mide vive en lo que las
  dos superficies comparten: el `BrokeredLootRunner` que construye `AppContext` (`ctx.vfs_loot_runner`, el mismo que
  recibe el `SupervisorAgent`), el broker, el worker y el Job. El cierre del 🟡 vale para esa cadena común. Que la
  GUI use ese mismo runner hoy surge del cableado (`sky_claw/app/gui/_bootloader.py`, `loot_runner=ctx.vfs_loot_runner`),
  pero **ningún test lo congela**. Ese ancla queda como 🟡 aparte (fuera de este paquete, que no toca código) y el
  informe final lo tiene que nombrar como límite.
- Otra versión de MO2 o de LOOT, ni otra máquina.
- Escapes por vías COM, WMI o padre falso (siguen como 🟡 aparte en F8).
- El efecto del muestreo: abrir el Job cada ~100 ms podría demorar microsegundos el cierre del último handle.
