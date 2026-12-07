# Informe final — huecos rig Synthesis 2026-12-07

Base `d10a0bb6c778aa4c268236bcf8bb0d5f60666cd0`. Rig `G:\SkyClaw_R0_Rig_G\synthesis_20261205`. Sin cambios de producto y sin push del cambio de HOLD.

## Tabla

| Caso | Estado | Evidencia |
|---|---|---|
| H0 | **PASS** | `cases/h0.json`: F8, `patchers_executed=[]`, 0 procesos nuevos .NET/shims, 0 HITL. Superficie: composición productiva. GUI no ejercida; conexiones externas no muestreadas (limitación) |
| H1 | **PASS 4/4** | `cases/h1-e4b-3/5/8.json`, `cases/h1-e4.json`: `cancelado`, snapshots +0/+2/+10/+30 sin procesos del runner, `WinError 32=false`, output previo idéntico, `overwrite={}`, sin `committed` falso |
| H2 | **FAIL estricto** | `cases/h2-run1/2/3.json`: árbol N/N 3/3; Job con 1 miembro extra sin imagen en 2/3 |
| H3 | **FAIL** | `cases/h3-kill.json` + `cases/h3-recovery.json`: TX 32 `pending`, rollback con hash correcto, raíz vacía y 4 rollbacks tras el reinicio; sin restauración automática |
| H4 | **PASS con limitación** | driver versionado y comandos en README; reproduce H0/H1/H5 y los fallos H2/H3 |
| H5 | **PASS** | `cases/h5.json`: caché fría 6211→0→6211; `success=true`; 3 patchers; `Synthesis.esp` `fe9b7b8a…`; TX 17 `committed` |

**Estado final: `DONE_WITH_LIMITATIONS`.**

## H0 — control HOLD

- Productivo `SkyClawApp_huecos_productivo.exe` SHA-256 `f4191fbb702d519c2b6cae48e6472019232b703595db98d193572e657d1b8aad`, 56.324.156 B, smoke PASS.
- `success=false`, `estado=fallido`, mensaje F8 de `WIRING_SECURITY_HOLD`; `patchers_executed=[]`; `nuevos_despues=[]`; `hitl_auto=[]`. **Conexiones externas no muestreadas**: H0 no incluyó monitor de red.
- El arranque barrió 7 TX `pending` viejas a `rolled_back` (producto). Se registra en `cases/h0.json`.
- **GUI no ejercida:** no hay proveedor LLM local permitido (el gateway bloquea `localhost`) y no se usaron credenciales del operador. Es una limitación de superficie, no un PASS de GUI.

## H1 — cancelación y huérfanos

- E4b 3/5/8 s desde Fase 2: `fase2_detectada=true`, `cerrar()` 0,116/0,6/0,74 s, estado `cancelado`.
- E4 restore: trigger `dotnet restore` a 0,95 s; `cerrar()` 0,071 s; estado `cancelado`.
- En +0/+2/+10/+30 s no hay `dotnet.exe`, `MSBuild`, `Synthesis.Bethesda.CLI`, shims ni patchers nuevos respecto de t0; sólo aparecen `powershell.exe`/`DeepSeek Harness.exe` del operador.
- Output previo y posterior `fe9b7b8a…`, `overwrite={}`, `WinError 32=false`.
- Journal de las cuatro cancelaciones: TX 18–21 `pending`, entradas `completed`, sin `committed` falso.
- No se usó `task.cancel()`.

## H2 — Job (FAIL estricto)

| Run | Árbol identificado | Job identificado | Extra sin imagen | Fuera persistente |
|---|---|---|---|---|
| 1 | 13/13 | 13/14 | 19232 | 0 |
| 2 | 12/12 | 13/14 | 18664 | 0 (1 transitorio 7704) |
| 3 | 14/14 | 14/14 | — | 0 |

- Muestreo de `JobObjectBasicProcessIdList` cada 200 ms; tabla de procesos global cada 20 ms.
- **No hay proceso del árbol fuera del Job de forma persistente**; el requisito “cada miembro del Job con imagen, N/N” falla en 2/3 porque un pid extra del Job ya no existía al primer avistamiento y no estaba en el árbol. No se le asigna identidad inventada.
- `h2-run1-sampler-bug*.json` son intentos descartados por bugs del sampler; no cuentan.

## H3 — muerte dura (FAIL)

- Se registró el hash previo de la raíz: `Synthesis.esp` `fe9b7b8a…`.
- El driver detectó el rollback nuevo `Sky-Claw Synthesis Output.rollback-1796670945504023900` y ejecutó **`taskkill /F /T /PID 12264`** a las **2026-12-07T16:15:45-0300**.
- Estado posterior: TX **32 `pending`**, raíz `{}`, rollback con `Synthesis.esp` `fe9b7b8a…`; copia read-only en `extracts/h3-journal.db`.
- `h3-recover` (AppContext + SupervisorAgent, 8 s) dejó raíz `{}`, los 4 rollbacks intactos y **ningún mensaje del reconciliador**. No se restauró a mano.
- Se liberó el lock `Synthesis.esp` con `DistributedLockManager.force_release()` tras TTL vencido y lock contention persistente (log `logs/h3-release-lock.log`); es una intervención registrada, no una restauración de la raíz.
- **Repetición posterior (16:23:18):** el auto-kill disparó con el rollback `…1796671398738430200`, pero el producto falló el endurecimiento ACL del manifiesto (`Owner-only ACL enforcement failed … .json.tmp`) y la TX 33 terminó `rolled_back`; la raíz quedó con `Synthesis.esp` y no quedó rollback. No es una muerte dura limpia. Evidencia: `cases/h3-kill-attempt2.json`.
- **H3 no acredita U-08**: la restauración automática no ocurrió. Es un hallazgo P1.

## H5 — E1 en frío

- Caché `home\.sky_claw\state\synthesis_cache\builds`: 6211 archivos/906.026.930 B; borrada a 0; tras la corrida 6211/906.026.930 B.
- CWD `G:\...\mo2` con `PipelineSettings.json` (SHA `a113c8b2…`); `TEMP/TMP=G:\...\mo2\tmp`; `dotnet_root=G:\...\tools\Synthesis\dotnet10`; sin `DOTNET_ROOT`.
- `success=true`; TofuPatcher, WaterDoesDamage, MinimalPatcher y `patch.`; `Synthesis.esp` `fe9b7b8a…`; TX 17 `committed`.
- H5 intento 1 se cortó por MO2 abierta antes del descriptor; intento 2 falló por lock vivo; el intento 3 esperó el TTL y pasó. Logs de intentos en `logs/h5-attempt*.log`.

## H4 — reproducibilidad

`driver/huecos_driver.py` SHA-256 `f35338bfd72262c254daea27b90fd233b92c7566d685b07b5a6c36a1675ed1f1` (36.177 B); `driver/h3_kill.py` SHA-256 `a5e12ea2bf3ade43ee8dec66bea6b17412840142d212e83aa9c23f8621e0e501`. Comandos en README. El driver `h3` usa auto-kill por hilo al ver el rollback; el killer externo es alternativa. H3/H2 fallan por el producto/entorno, no por el driver.

## Hallazgos

> **Anotación posterior a la medición:** H3 se lee como **INCONCLUSO** (recover con el lock vivo y logs del reconciliador sin capturar), el defecto real del reconciliador se corrige en #1124, y la huella del driver de H4, `extracts/` y varias limitaciones del driver tienen fe de erratas. Ver «Anotación posterior» y «Fe de erratas» en `README.md`. La tabla de abajo queda como la midió el rig.

| Severidad | Hallazgo |
|---|---|
| **P1** | H3: la raíz no se restaura automáticamente tras muerte dura en `move-aside`; TX pendiente y rollback huérfano quedan, con la raíz vacía. |
| **P1** | H2: 2/3 corridas dejan un miembro del Job sin imagen identificable (no está en el árbol del runner); no se puede acreditar N/N de miembros. |
| **P1** | El manifiesto del bridge falla el endurecimiento ACL (`Owner-only ACL enforcement failed … .json.tmp`) en la repetición H3; la TX 33 quedó `rolled_back` antes de una muerte dura limpia. |
| **P2** | Lock `Synthesis.esp` sigue en `lock contention` con TTL vencido; fue necesario `force_release` para continuar H3. |
| **P2** | H5 requiere abrir MO2 después de que el driver publica el descriptor; el orden inverso deja al plugin sin descriptor y la corrida se cuelga. |
| **P2** | El sampler necesitó tabla global a 20 ms; a 200 ms se perdían procesos muy cortos. Los intentos fallidos quedan en el paquete. |

## Qué NO prueba

- H0 no prueba la GUI del `.exe`; sólo la composición productiva.
- H2 no prueba N/N de todos los miembros del Job; sólo el árbol del runner, 3/3.
- H3 no prueba U-08; prueba el fallo de restauración automática.
- H1/H5 usan HITL auto-aprobado por el driver, no por la GUI.
- H1/H5/H2 usan el worker candidato; la fuente del servicio es el worktree candidato, no el `.exe` de la app.
- Lo no enlazado a un archivo del paquete es **reportado por el operador, no verificable desde el paquete**.

