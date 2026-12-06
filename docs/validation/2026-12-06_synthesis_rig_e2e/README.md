# Rig Synthesis E2E — 2026-12-06

Paquete de evidencia de la medición en el rig Windows + MO2/USVFS para la PR que discute el levantamiento del HOLD de `brokered_synthesis` (ADR 0019). **No incluye ningún cambio de producto**: sólo documentación, JSON de evidencia y extractos.

## Semáforo

| Caso | Resultado | Qué se midió |
|---|---|---|
| E0 | **PASS** | `.exe` productivo (misma composición, HOLD presente) rechaza fail-closed, sin Fase 2 ni procesos .NET |
| E1 | **PASS (3/3, caché caliente)** | 3 corridas con candidato, Fase 1 + Fase 2, worker en Job, salida y perfil estables |
| E2 | **PASS de verificación** | El manifiesto del worker lleva `dotnet_root` = `tools\Synthesis\dotnet10`, la misma ruta de `config.toml`; `DOTNET_ROOT` nulo; el global no tiene 3.1 y el rig sí |
| E3 | **PASS** | Sin preset, `Fase1Error` «fijá el SynthesisPreset» antes de preparar patchers; 0 HITL/red/dotnet/git/shims; preset restaurado byte a byte |
| E4 | **PASS con limitación** | Cancelación en `restore` vía `GestorDeTrabajosDeSynthesis.cerrar()`; estado `cancelado`, sin `committed` falso; el output previo no se preservó (hallazgo) |
| E4b | **PASS 3/3** | Cancelación en Fase 2 a 3, 5 y 8 s; `fase2_detectada: true`, estado `cancelado`, output previo preservado y `overwrite` vacío |
| E5 | **PASS** | Consulta read-only del journal 2026-12-05: TX 1–3 `pending`, entradas `completed`, sin sweep |

**Estado final del paquete: `DONE_WITH_LIMITATIONS`.**

## Método (leer antes de citar)

El disparo se hizo con un **driver de composición productiva** que:

1. arranca el `AppContext` real (`start_full`) con el HOME aislado;
2. construye el `SupervisorAgent` real, igual que el bootloader de la GUI;
3. publica la entrada del dispatcher (`ctx.publicar_entrada_de_synthesis`);
4. llama a `iniciar_run_synthesis(ctx.synthesis_jobs, ...)`, la **tool del agente**;
5. cancela con `GestorDeTrabajosDeSynthesis.cerrar()`.

No construye `SynthesisPipelineService` ni `BrokeredSynthesisRunner`: los arma el `SupervisorAgent` a partir de `ctx.synthesis_cableado`. El worker de Fase 2 es el **`.exe` candidato congelado** lanzado por MO2/USVFS.

**Límite grande:** no se usó la GUI ni un LLM real. Se intentó un Ollama local para el camino GUI, pero el `NetworkGateway` bloquea `localhost`/`127.0.0.1`; no se usaron credenciales del operador. Por eso E0/E1/E2/E4/E4b se midieron por la tool del agente con el driver, no por la GUI. El `.exe` productivo se construyó, se registró y pasó smoke, pero E0 no se disparó desde su GUI.

## Hallazgos

1. **E2 — medición corregida.** La primera captura leyó un manifiesto de un job viejo; al filtrar por el job actual, el manifiesto lleva `tools\Synthesis\dotnet10`, igual que `config.toml`. La corrida termina y el patcher 3.1 arranca. Queda como limitación que esta corrida usó fuente candidata + worker productivo, porque el `.exe` candidato ya se había borrado.
2. **E4 — el output previo no se preserva al cancelar en `restore`.** El `post.output` queda `{}` y la transacción 10 queda `pending`; el `Synthesis.esp` anterior quedó en un directorio `.rollback-*`. No hubo `committed` falso, pero sí pérdida de la raíz administrada.
3. **E4b — PASS 3/3.** Las cancelaciones a 3, 5 y 8 s ocurren con worker/CLI vivos (`fase2_detectada: true`); el output previo se preserva y `overwrite` queda vacío. La fuente es candidata y el worker productivo (el `.exe` candidato ya estaba borrado).
4. **E1 — lock rancio y circuit breaker.** Tras una cancelación/aborto, el lock `Synthesis.esp` siguió vivo hasta su TTL y bloqueó corridas; el tercer job en el **mismo** `AppContext` disparó el circuit breaker por repetición. Las 3 corridas verdes se hicieron en procesos separados.
5. **Rig — bridge/TEMP.** El bundle del bridge tuvo que copiarse a mano (digest `40023718…`) porque el instalador falla por la etiqueta Low del árbol; el worker Low necesita `TEMP` dentro de `mo2\tmp`, de ahí `Abrir_MO2_Rig.bat`.

## Evidencia

- `cases/`: JSON crudos de cada caso (incluye procesos, conexiones y hashes); E4b tiene `e4b-3s.json`, `e4b-5s.json` y `e4b-8s.json`.
- `extracts/e1-job-membership.jsonl`: consultas al Job Object nombrado durante E1.
- `extracts/e1-processes.json`: mapeo pid → imagen/cmdline de los miembros del Job.
- `extracts/journal-tx.txt`: transacciones 1–10 leídas en modo read-only.
- `extracts/e5-*`: consulta y copia del journal 2026-12-05.
- `logs/`: consolas y logs del driver (recortados; los JSON son la fuente principal).
- `environment.json`, `isolation.json`, `binary-hashes.json`: entorno, aislamiento y hashes.

## Qué NO prueba este paquete

- No prueba el camino GUI/LLM de punta a punta.
- E4b usó fuente candidata y worker productivo; la contención con el `.exe` candidato se midió en E1.
- No prueba que el `dotnet_root` del manifiesto sea el de `config.toml`; al contrario, lo refuta.
- No prueba que la cancelación en `restore` preserve la raíz administrada; al contrario, la pierde.
- No reemplaza una corrida con el `.exe` productivo disparado desde su GUI.
