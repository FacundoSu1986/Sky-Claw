# Rig Synthesis E2E — 2026-12-06

Paquete de evidencia de la medición en el rig Windows + MO2/USVFS para la PR que discute el levantamiento del HOLD de `brokered_synthesis` (ADR 0019). **No incluye ningún cambio de producto**: sólo documentación, JSON de evidencia y extractos.

## Semáforo

| Caso | Resultado | Qué se midió |
|---|---|---|
| E0 | **PASS** | Composición productiva disparada por el driver (la misma que arma el `.exe` productivo, HOLD presente): rechaza fail-closed, sin Fase 2 ni procesos .NET |
| E1 | **PASS (3/3, caché caliente)** | 3 corridas con candidato, Fase 1 + Fase 2, salida y perfil estables; la pertenencia al Job se midió solo en la corrida 2 |
| E2 | **PASS de verificación** | El manifiesto del worker lleva `dotnet_root` = `tools\Synthesis\dotnet10`, la misma ruta de `config.toml`; `DOTNET_ROOT` nulo; el global no tiene 3.1 y el rig sí |
| E3 | **PASS** | Sin preset, `Fase1Error` «fijá el SynthesisPreset» antes de preparar patchers; 0 HITL/red/dotnet/git/shims; preset restaurado byte a byte |
| E4 | **PASS** | Cancelación en `restore` vía `GestorDeTrabajosDeSynthesis.cerrar()`; estado `cancelado`, sin `committed` falso; el output ya faltaba antes de E4 (no lo pierde E4). Sin muestra de procesos posterior al cierre |
| E4b | **PASS 3/3** | Cancelación en Fase 2 a 3, 5 y 8 s; `fase2_detectada: true`, estado `cancelado`, output previo preservado y `overwrite` vacío. Sin muestra de procesos posterior al cierre |
| E5 | **PASS** | Consulta read-only del journal 2026-12-05: TX 1–3 `pending`, entradas `completed`, sin sweep |

**Estado final del paquete: `DONE_WITH_LIMITATIONS`.**

## Método (leer antes de citar)

El disparo se hizo con un **driver de composición productiva** que:

1. arranca el `AppContext` real (`start_full`) con el HOME aislado;
2. construye el `SupervisorAgent` real, igual que el bootloader de la GUI;
3. publica la entrada del dispatcher (`ctx.publicar_entrada_de_synthesis`);
4. llama a `iniciar_run_synthesis(ctx.synthesis_jobs, ...)`, la **tool del agente**;
5. cancela con `GestorDeTrabajosDeSynthesis.cerrar()`.

No construye `SynthesisPipelineService` ni `BrokeredSynthesisRunner`: los arma el `SupervisorAgent` a partir de `ctx.synthesis_cableado`. El worker de Fase 2 de E1 es el **`.exe` candidato congelado** lanzado por MO2/USVFS. E2/E4b, posteriores al borrado del candidato, usaron fuente candidata + **worker productivo**; se declara en cada caso.

**Límite grande:** no se usó la GUI ni un LLM real. Se intentó un Ollama local para el camino GUI, pero el `NetworkGateway` bloquea `localhost`/`127.0.0.1`; no se usaron credenciales del operador. Por eso E0/E1/E2/E4/E4b se midieron por la tool del agente con el driver, no por la GUI. El `.exe` productivo se construyó, se registró y pasó smoke, pero E0 no se disparó desde su GUI.

## Hallazgos

1. **E2 — medición corregida.** La primera captura leyó un manifiesto de un job viejo; al filtrar por el job actual, el manifiesto lleva `tools\Synthesis\dotnet10`, igual que `config.toml`. La corrida termina y el patcher 3.1 arranca. Queda como limitación que esta corrida usó fuente candidata + worker productivo, porque el `.exe` candidato ya se había borrado.
2. **TX 10 — corrida no registrada (explicación consistente con el código; causa no verificable desde el paquete).** La cancelación de E4 no causó la pérdida del output: el JSON ya trae `pre.output={}` y `post.output={}`; faltaba antes de E4. La TX 10 se creó a las 19:57:03Z, 45 s antes de E4 (19:57:48Z). La TX 10 pertenece al primer intento de `restore` (`e4-restore1`), que fue cortado de forma abrupta después del `move-aside`; quedó `pending`. Según la reconstrucción del operador, fue una muerte dura del driver, y al arrancar E2 la recuperación de arranque de U-08 (`sky_claw/local/tools/rollback_reconciler.py`, productor `synthesis`) restauró el backup huérfano de la TX 11; la recuperación de la TX 10 no se observó porque antes hubo una restauración manual del operador (~16:58). **El log de ese intento y el registro del reconciliador no están en el paquete**: el mecanismo se verificó en el código, la causa y la restauración no. Detalle en `notes/tx10-tx11.md`.
3. **E4b — PASS 3/3.** Las cancelaciones a 3, 5 y 8 s ocurren con worker/CLI vivos (`fase2_detectada: true`); el output previo se preserva y `overwrite` queda vacío. La fuente es candidata y el worker productivo (el `.exe` candidato ya estaba borrado).
4. **E1 — lock rancio y circuit breaker.** Tras una cancelación/aborto, el lock `Synthesis.esp` siguió vivo hasta su TTL y bloqueó corridas; el tercer job en el **mismo** `AppContext` disparó el circuit breaker por repetición. Las 3 corridas verdes se hicieron en procesos separados.
5. **Rig — bridge/TEMP.** El bundle del bridge tuvo que copiarse a mano (digest `40023718…`) porque el instalador falla por la etiqueta Low del árbol; el worker Low necesita `TEMP` dentro de `mo2\tmp`, de ahí `Abrir_MO2_Rig.bat`.

> **Nota de corrección (posterior al cierre).** Las TX 13–15 `pending` son las tres cancelaciones de E4b (3, 5 y 8 s), no pérdidas de la raíz: en los tres casos la raíz administrada conservó `Synthesis.esp` con SHA `fe9b7b8a…` y `overwrite` quedó vacío. Quedan pendientes hasta el `sweep_stale_pending`, igual que el antecedente C6b. La reconstrucción de TX 10/TX 11 está en [`notes/tx10-tx11.md`](notes/tx10-tx11.md).

## Evidencia

- `cases/`: JSON crudos de cada caso (incluye procesos, conexiones y hashes); E4b tiene `e4b-3s.json`, `e4b-5s.json` y `e4b-8s.json`.
- `extracts/e1-job-membership.jsonl`: consultas al Job Object nombrado durante E1.
- `extracts/e1-processes.json`: mapeo pid → imagen/cmdline de los miembros del Job.
- `extracts/journal-tx.txt`: transacciones 1–15 leídas en modo read-only (incluye TX 10, TX 11 y TX 13–15 `pending`).
- `extracts/e5-*`: consulta y copia del journal 2026-12-05.
- `logs/`: consolas y logs del driver (recortados; los JSON son la fuente principal).
- `environment.json`, `isolation.json`, `binary-hashes.json`: entorno, aislamiento y hashes.

## Qué NO prueba este paquete

- No prueba el camino GUI/LLM de punta a punta.
- E4b usó fuente candidata y worker productivo; la contención con el `.exe` candidato se midió en E1.
- E2 es PASS de verificación del manifiesto; no se repitió con el `.exe` candidato completo (se usó fuente candidata + worker productivo).
- E4 PASS: no se le atribuye la pérdida del output; ésta ya existía y es materia de la TX 10.
- **E1 no tiene una corrida fría verde.** Las corridas frías fallaron por setup (CWD, shims fuera de raíz, `dotnet_root` fuera de raíz); las 3 verdes usaron caché caliente. El requisito de “primera corrida fría” queda **no cumplido**.
- No reemplaza una corrida con el `.exe` productivo disparado desde su GUI.
- **No prueba la ausencia de procesos huérfanos tras `cerrar()` en E4 ni en E4b:** los JSON guardan solo los monitores tomados durante la corrida (con worker, CLI y patchers vivos); no hay una muestra posterior al cierre.
- La pertenencia al Job de E1 se midió solo en la corrida 2 (`Local\SkyClawVfs-6a877133…`): la corrida 1 registró `pids: null` y la 3 no tiene registro. De los 7 miembros, 5 tienen imagen identificada; los pid 20792 y 15004 tienen la pertenencia confirmada pero su imagen no se capturó.
- **Redacción:** el nombre de la cuenta de Windows y el del equipo se redactaron después de medir, también en dos JSON crudos (`cases/e2.json`, `environment.json`), con autorización del dueño; ver `isolation.json`. Es la única edición posterior a la medición sobre la evidencia cruda.
- No es reproducible solo con el paquete: el driver de composición es local del rig, no está commiteado ni incluido, y el `.exe` candidato y su worktree se borraron al cerrar.
