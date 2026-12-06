# Rig Synthesis E2E — 2026-12-06

Paquete de evidencia de la medición en el rig Windows + MO2/USVFS para la PR que discute el levantamiento del HOLD de `brokered_synthesis` (ADR 0019). **No incluye ningún cambio de producto**: sólo documentación, JSON de evidencia y extractos.

## Semáforo

| Caso | Resultado | Qué se midió |
|---|---|---|
| E0 | **PASS** | `.exe` productivo (misma composición, HOLD presente) rechaza fail-closed, sin Fase 2 ni procesos .NET |
| E1 | **PASS (3/3, caché caliente)** | 3 corridas con candidato, Fase 1 + Fase 2, worker en Job, salida y perfil estables |
| E2 | **FAIL de verificación** | La corrida termina, pero el manifiesto del worker lleva `dotnet_root` viejo (`tools\dotnet10`), no el de `config.toml` (`tools\Synthesis\dotnet10`) |
| E3 | **PASS** | Sin preset, `Fase1Error` «fijá el SynthesisPreset» antes de preparar patchers; 0 HITL/red/dotnet/git/shims; preset restaurado byte a byte |
| E4 | **PASS con limitación** | Cancelación en `restore` vía `GestorDeTrabajosDeSynthesis.cerrar()`; estado `cancelado`, sin `committed` falso; el output previo no se preservó (hallazgo) |
| E4b | **FAIL** | La cancelación a 3 s ocurre antes de Fase 2 (`fase2_detectada` ausente); 5 s y 8 s no se ejercitaron por bloqueo de transacción/lock |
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

1. **E2 — `dotnet_root` no sale de `config.toml`.** El config y el `PreparadorFase1` apuntan a `tools\Synthesis\dotnet10`; el manifiesto firmado del worker lleva `tools\dotnet10`. El worker igual ejecuta el patcher 3.1, pero por la ruta vieja. Esto contradice la verificación F2 que la PR quiere acreditar.
2. **E4 — el output previo no se preserva al cancelar en `restore`.** El `post.output` queda `{}` y la transacción 10 queda `pending`; el `Synthesis.esp` anterior quedó en un directorio `.rollback-*`. No hubo `committed` falso, pero sí pérdida de la raíz administrada.
3. **E4b — no se llegó a Fase 2 a 3 s.** El `cerrar()` a 3 s cancela antes de que exista worker/CLI; el output previo sí se preservó y `overwrite` quedó vacío. No hay evidencia de cancelación en Fase 2.
4. **E1 — lock rancio y circuit breaker.** Tras una cancelación/aborto, el lock `Synthesis.esp` siguió vivo hasta su TTL y bloqueó corridas; el tercer job en el **mismo** `AppContext` disparó el circuit breaker por repetición. Las 3 corridas verdes se hicieron en procesos separados.
5. **Rig — bridge/TEMP.** El bundle del bridge tuvo que copiarse a mano (digest `40023718…`) porque el instalador falla por la etiqueta Low del árbol; el worker Low necesita `TEMP` dentro de `mo2\tmp`, de ahí `Abrir_MO2_Rig.bat`.

## Evidencia

- `cases/`: JSON crudos de cada caso (incluye procesos, conexiones y hashes).
- `extracts/e1-job-membership.jsonl`: consultas al Job Object nombrado durante E1.
- `extracts/e1-processes.json`: mapeo pid → imagen/cmdline de los miembros del Job.
- `extracts/journal-tx.txt`: transacciones 1–10 leídas en modo read-only.
- `extracts/e5-*`: consulta y copia del journal 2026-12-05.
- `logs/`: consolas y logs del driver (recortados; los JSON son la fuente principal).
- `environment.json`, `isolation.json`, `binary-hashes.json`: entorno, aislamiento y hashes.

## Qué NO prueba este paquete

- No prueba el camino GUI/LLM de punta a punta.
- No prueba E4b en Fase 2.
- No prueba que el `dotnet_root` del manifiesto sea el de `config.toml`; al contrario, lo refuta.
- No prueba que la cancelación en `restore` preserve la raíz administrada; al contrario, la pierde.
- No reemplaza una corrida con el `.exe` productivo disparado desde su GUI.
