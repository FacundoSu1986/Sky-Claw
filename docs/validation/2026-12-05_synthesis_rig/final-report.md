# Synthesis en rig real Windows + MO2/USVFS — 2026-12-05

> **Operador:** Facundo (dueño del rig) · **Aprobador:** Facundo · **Auditor independiente:** pendiente de designar.
>
> **Alcance:** medir la evidencia que falta para poder discutir el levantamiento del HOLD
> `_CONTENCION_SYNTHESIS_VERIFICADA` (ADR 0019 §3.1 y §4). **Este paquete no levanta el HOLD**, no cambia
> código y no propone levantar el HOLD en este PR.
>
> **Base certificada:** `5b9a10667ad33f6def5d375a61a988c00e0da177` (PR-4b3). `origin/main` al iniciar era
> `692b257e486f1648af05e4b46a18b843f9f9ed63`; los cinco commits posteriores no tocan los archivos de
> Synthesis (`git diff --stat 5b9a106..origin/main -- sky_claw/app/agent/tools/synthesis_tools.py
> sky_claw/local/tools/synthesis_* sky_claw/local/mo2/brokered_synthesis.py docs/adr/0019-...` vacío).
> Worktree: `<WORKTREE>`, detached, **limpio** al cierre.

## Línea base

| Dato | Valor |
|---|---|
| `origin/main` | `692b257e486f1648af05e4b46a18b843f9f9ed63` (5 commits por delante de `5b9a106`; síntesis idéntica) |
| SHA usado | `5b9a10667ad33f6def5d375a61a988c00e0da177` |
| `.exe` congelado | `SkyClawApp.exe` · SHA-256 `0b729785f3d50dc06f6c4a3e6309a367f46ab0bcc96cf22f10c53e3734c64515` (62.910.901 bytes), registrado **antes** de usarlo; smoke `rc=0` |
| `_CONTENCION_SYNTHESIS_VERIFICADA` | `False` en `sky_claw/local/mo2/brokered_synthesis.py:48` |
| Windows | 10 Pro 19045, 64 bits, 12 CPU lógicos, 31,1 GB RAM |
| MO2 / USVFS | 2.5.2 portable · 0.5.6.1 |
| Skyrim | 1.6.1170.0 (copia aislada del rig) |
| .NET | SDK 10.0.404 x64; runtimes 3.1.32 / 8.0.34 / 9.0.23 / 10.0.15 |
| Synthesis CLI | 0.36.6 instalado con `ToolsInstaller.ensure_synthesis_cli` (la rutina de `setup_tools(tool="synthesis")`), SHA-256 `c23290158aacfa3f111a31941f99294ea3538cba8c68296785e532b30df07de6` (162.816 bytes); la copia usada por el worker tiene los mismos bytes |
| Git / Python | 2.51.1 · 3.11.9 (venv del repo) |
| Token e integridad | arnés en token **High** (elevado); MO2 lo abrió el operador desde el Explorador (token interactivo, no elevado por el arnés) |
| Aislamiento | MO2 portable con `portable.txt`, perfil `SynthesisRig`, `SKYCLAW_ISOLATED=1`; HOME/USERPROFILE/LOCALAPPDATA/APPDATA dentro del rig; sin keyring ni tokens del operador; **no** se tocó la instancia global de MO2 ni `%LOCALAPPDATA%\ModOrganizer` |
| Arnés brokered | local, **no commiteado**: `<RIG>/harness/fase2.py` y `rig.py`. El HOLD se levanta **sólo en memoria** en `fase2.py::levantar_hold()` (asigna `brokered_synthesis._CONTENCION_SYNTHESIS_VERIFICADA = True`) y se restaura a `False` en `finally`; el archivo queda en `False`. Punto de inyección declarado en `isolation.json` |

## Resultados

| Paquete | Escenario | Esperado | Observado | Resultado | Evidencia |
|---|---|---|---|---|---|
| **S-A / C1'** | fijar el preset por `iniciar_fijar_preset_synthesis` vía `GestorDeTrabajosDeSynthesis` | 1 HITL `synthesis-git-ls-remote`; preset en `runtime_state_dir()/synthesis_presets/<sha256>.json` | 1 HITL; pin `wdd-tag` tag `1.2` → `b96b69faf8959ca5bdb24b23e63b89d7530f6221`; preset `9786fb59…e35a.json` (SHA-256 `58a9b203…`); round-trip OK; 0 restos `.trabajo-ls-remote-*` | **PASS** | [c1-preset.json](s-a/c1-preset.json) · [log](s-a/extractos/c1-preset.txt) |
| **S-A / C2' (frío)** | mover el preset y correr con la caché de builds fría | `Fase1Error` «fijá el SynthesisPreset», **sin red** | `Fase1Error` correcto, pero **antes** se ejecutó `dotnet restore` del patcher estático Tofu: **1 HITL** `synthesis-restore` y conexión externa `23.64.58.205:443` (en el primer intento, con fuentes git también frías, fueron **2 HITL**: `synthesis-git-fetch` + `synthesis-restore`); 0 shims | **FAIL** | [c2-cold-fail.json](s-a/c2-cold-fail.json) · [log](s-a/extractos/c2-cold.txt) |
| **S-A / C2' (tibio)** | ídem con builds en caché | sin red | `Fase1Error` correcto; 0 HITL; 0 conexiones; 0 shims | **PASS** | [c2-warm-pass.json](s-a/c2-warm-pass.json) |
| **S-A / C2''** | preset de **otro** perfil en la ruta | `Fase1Error` sin crear shims | `El SynthesisPreset del perfil 'SynthesisRig' no es utilizable (… es del perfil 'OtroPerfilQueNoEsElActivo')`; 0 HITL; 0 shims; 0 red | **PASS** | [c2-ajeno.json](s-a/c2-ajeno.json) |
| **S-A / C3** | Fase 1 real con el preset de C1' | compila los patchers del perfil con los commits fijados | 3 shims (`tofu-commit`, `wdd-tag`, `minimal-cli`); Tofu `13d254ab…` (commit del settings) y WDD `b96b69fa…` (pin del preset); la corrida fría pidió 2 HITL `synthesis-restore`; la tibia 0 | **PASS** | [c3-fase1.json](s-a/c3-fase1.json) · [log](s-a/extractos/c3-fase1.txt) |
| **S-A / C4** | Fase 2 brokered bajo MO2/USVFS real | `success=True`, salida en `<mods>/Sky-Claw Synthesis Output`, árbol contenido, 0 red y 0 `git`/`MSBuild`/`VBCSCompiler`, plugins/modlist/settings intactos | `success=True`, `return_code=0`, 4 patchers, `Synthesis.esp` de 528.120 B en la raíz administrada (**no** en `overwrite`), 0 conexiones externas, 0 huérfanos, sin `git`/`MSBuild`/`VBCSCompiler`; árbol real (ver abajo); `plugins.txt`, `modlist.txt` y `PipelineSettings.json` con el mismo SHA-256 antes y después; TX `committed` | **PASS** (con inyección declarada de `dotnet_root`) | [c4-fase2.json](s-a/c4-fase2.json) · [árbol](s-a/process-tree.txt) · [log](s-a/extractos/c4-fase2.txt) |
| **S-A / C5** | liberación de shims | no queda la carpeta de la corrida | `shims_antes=[]`, `shims_despues=[]`; TX `committed` | **PASS** | [c5-shims.json](s-a/c5-shims.json) |
| **S-A / C6a** | cancelación en Fase 1 | 0 huérfanos, sin `WinError 32` | `task.cancel()` al ver `dotnet.exe` (pid 22732) con la caché de builds borrada, a los 0,8 s; el log de la corrida muestra la Fase 1 **esperando el HITL `synthesis-restore`** y no registra inicio de restore/build ni el linaje de ese pid; 0 huérfanos, `CancelledError`, la carpeta de shims (0 bytes) quedó (comportamiento de PR-3j) y la limpieza link-aware del arnés la borró sin `WinError 32`. **Corrección (revisión del PR):** es una cancelación en Fase 1 *antes* de aceptar el build, no durante el build; la cancelación con restore/build en curso **no quedó medida** | **PASS** (alcance reducido) | [c6a-cancelacion-fase1.json](s-a/c6a-cancelacion-fase1.json) · [log](s-a/extractos/c6a.txt) |
| **S-A / C7** | ADR 0017 con MO2 GUI abierto | exclusión establecida, segundo proceso rechazado, INI intacto | `EXCLUSION_ESTABLISHED` sobre `ModOrganizer.ini`; segundo proceso real `EXCLUSION_NOT_ESTABLISHED` (`WinError 32`); tras cerrar, `ESTABLISHED`; SHA-256 del INI igual antes/después; MO2 abierto (pid 21200) | **PASS** | [c7-adr0017.json](s-a/c7-adr0017.json) |
| **S-A / C8** | dos corridas consecutivas | salida byte-idéntica y transacciones `committed` | SHA-256 de `Synthesis.esp` idéntico en las dos corridas: `fe9b7b8a9ef8d25eaae625abb161f7772d1d1b8461fdb27f307280ffb0625275` (528.120 B); TX 1 y 2 `committed`; 0 huérfanos | **PASS** | [c8-repeticion.json](s-a/c8-repeticion.json) · [log](s-a/extractos/c8.txt) |
| **S-B / C6b** | cancelar durante la Fase 2 (×3) | 0 procesos huérfanos, journal coherente, sin `WinError 32`, estado de la raíz registrado | 3/3 canceladas a 3 s, 5 s y 8 s; en la 2.ª el árbol ya tenía CLI y `dotnet`, y en la 3.ª shim y `TofuPatcher.exe`; 0 huérfanos; 0 conexiones externas; limpieza del arnés con `rmtree_link_aware` sin `WinError 32`; TX 1–3 **PENDING** al cierre de la medición (sin `committed` falso; su reconciliación posterior —`sweep_stale_pending` del journal en un arranque— **no se observó** en este paquete); la raíz administrada conservó el `Synthesis.esp` previo (rollback del move-aside); `overwrite` vacío | **PASS** | [c6b-cancelacion-fase2.json](s-b/c6b-cancelacion-fase2.json) · [listados](s-b/process-lists.txt) · [log](s-b/log.txt) |
| **S-C / S4** | 5 ciclos Fase 1 + Fase 2 (1 frío) + cancelación (rotulada «mid-build» por el arnés) | 5/5 verdes, 0 huérfanos, 0 `WinError 32` | 5/5 `success=True`; el primero con `builds` borrado (48,3 s) y los otros 12,6–13,5 s; las 5 salidas con el mismo SHA-256 `fe9b7b8a…`; TX 1–5 `committed`; 6.ª corrida cancelada al ver `dotnet.exe` (0,8 s), 0 huérfanos, limpieza sin `WinError 32`, TX no iniciada; es la misma corrida que C6a: cancelación durante la espera del HITL `synthesis-restore`, **no** con el build en curso | **PASS** (cancelación fuera del build) | [s4-ciclos.json](s-c/s4-ciclos.json) · [resumen](s-c/summary.txt) · [log](s-c/log.txt) |
| **S-D / S3a** | `--PersistenceMode Text` sin split, 20 plugins | dos corridas con FormIDs estables y verde de `etapas_previas_lods.py` | `Rig.esp` con 15 masters y 15 registros; identidades `(ModKey, FormID local)` estables entre las dos corridas; persistencia de 15 pares; guard **verde**; el split no se ejerce (declarado) | **PASS** | [s3a-formids.json](s-d/s3a-formids.json) · [log](s-d/extractos/s3a.txt) |
| **S-D / S3b** | split real >254 masters con ~260 plugins sintéticos | salida partida, cada plugin ≤254 masters, FormIDs estables, guard verde | 260 plugins sintéticos; `Rig.esp` 254 masters / 254 registros + `Rig_2.esp` 6 masters / 6 registros (unión 260); byte-idénticos entre dos corridas; persistencia de 260 pares; guard **verde** | **PASS** | [s3b-split.json](s-d/s3b-split.json) · [patcher local](s-d/patcher/) · [log](s-d/extractos/s3b.txt) |

### Árbol de C4 (run tibio `184255`)

```
explorer.exe
└─ ModOrganizer.exe                         (lo abrió el operador)
   └─ SkyClawApp.exe                        (bootloader onefile)
      └─ SkyClawApp.exe                     (hijo onefile)
         └─ SkyClawApp.exe                  (worker --vfs-worker)
            └─ Synthesis.Bethesda.CLI.exe
               ├─ dotnet.exe                (dotnet --info del CLI)
               └─ SkyClawSynthesisShim.exe  (uno por patcher)
                  ├─ TofuPatcher.exe
                  ├─ WaterDoesDamagePatcher.exe
                  └─ dotnet.exe             (shim framework-dependent)
```

El `SkyClawApp.exe` aparece tres veces por el bootloader de PyInstaller onefile; el árbol efectivo es el
esperado. Los `dotnet.exe` observados son el `--info` del CLI y el shim; **no** hay `git`, `MSBuild` ni
`VBCSCompiler` en la Fase 2.

## Desvíos y hallazgos

- **F1 — `C2'` no falla antes de la red (🟡, P2).** Con el preset ausente, la Fase 1 recorre y compila los
  patchers estáticos anteriores al dinámico; recién al llegar a `wdd-tag` falla cerrado. En caché fría eso
  produce HITL de `synthesis-git-fetch`/`synthesis-restore` y conexiones externas antes del error. Es
  fail-closed, no fail-fast. **PR correctivo propuesto (aparte):** validar todos los refs dinámicos contra
  el preset **antes** de cualquier fetch/build; test en rojo
  `test_sin_preset_falla_antes_de_la_red` (hoy fallaría con los 2 HITL). No se corrige en este PR. **Corregido
  después en #1099** (F1 del ADR 0019: la Fase 1 resuelve todo commit Git contra el preset antes de
  preparar el primer patcher); no se re-midió en rig.
- **F2 — `synthesis_dotnet_path` no llega al runner brokered (🟡, P2).**
  `SynthesisPipelineService._ensure_synthesis_runner` construye `SynthesisConfig` sin `dotnet_root`; la
  clave de config sólo alimenta la Fase 1 y `setup_tools`. Con el `.exe` congelado y sin el runtime 3.1
  en `PATH`/global, el patcher WDD (`netcoreapp3.1`) no arranca. En este rig el arnés inyecta el runner con
  `dotnet_root=<RIG>/tools/Synthesis/dotnet10` (que incluye 3.1.32) y lo declara. **Corrección (la
  que se propuso al medir, aplicada después en #1096):** propagar `dotnet_root` desde `synthesis_dotnet_path` al `SynthesisConfig` del
  servicio, con test. La medición C4 es válida con esa inyección; no certifica el camino productivo sin
  ella. **Corregido después en #1096** (el runner brokered recibe el `dotnet_root` del `PreparadorFase1`
  ya validado; standalone sigue con el `dotnet` del sistema, ver ADR 0019 F2). La limitación de C4 se
  mantiene: la medición usó la inyección del arnés y no ejercitó el camino corregido.
- **F3 — el instalador del bridge rechaza volúmenes con etiqueta de integridad heredada (🟡, entorno).**
  El primer `--mode install-vfs-bridge` falló porque `bridge_config.json` heredaba
  `Mandatory Label\Low/Medium` y el hardening owner-only de `restrict_to_owner` la considera un ACE ajeno.
  Se quitaron las etiquetas del árbol del rig (no es código) y el instalador terminó `rc=0`; el bundle
  conserva el digest `24a1869e…`. En un perfil de usuario normal (C:) no se reprodujo. **PR opcional
  (aparte):** documentar el requisito de volumen o tolerar/reemplazar la etiqueta, con test.
- **F4 — árbol con tres `SkyClawApp.exe` (🟢, sin acción).** Es el bootloader onefile de PyInstaller; no
  cambia la contención del Job. Se documenta para que el auditor no lo lea como proceso extraño.
- **F5 — `job_result` no viaja en el resultado del servicio (🟢, limitación de evidencia).** El servicio
  devuelve `success`/`message`/outputs, pero no el `VfsJobResult`; el `job_result success=True` y el
  `worker_exit=0` están en el log del broker (`logs/harness-fase2-*.log`). No es un defecto funcional.
- **F6 — C7 y la premisa «splits» (🟢, aclaración).** ADR 0017 protege `modorganizer.ini`; no existe un
  «bloqueo de exclusión de splits» (eso es PR-5 de ADR 0019). Se midió el mecanismo real de ADR 0017 con
  MO2 abierto.
- **F7 — C4 depende de la inyección del arnés (🟡, límite de la certificación).** El `.exe` congelado no
  se ejercitó de punta a punta con el cableado productivo completo (`AppContext`/GUI/agente); el servicio
  y el runner se construyeron por el camino productivo en el proceso del arnés, con el HOLD levantado en
  memoria. La verificación E2E de contención del árbol .NET sobre el binario final sigue siendo requisito
  del PR que levante el HOLD y no se hace acá.

## Qué NO certifica

- **No levanta el HOLD** ni propone levantarlo en este PR; `_CONTENCION_SYNTHESIS_VERIFICADA` sigue en
  `False` y el worktree del repo queda limpio.
- **No certifica** la verificación E2E de contención del árbol `.NET` sobre el binario final, que el
  ADR 0019 §4 exige para el PR dedicado del HOLD.
- **No certifica** el camino completo del `.exe` congelado con `AppContext`/GUI/agente/Telegram, ni el
  `GestorDeTrabajosDeSynthesis.cerrar()` como disparador de C6b (se usó `task.cancel()` sobre
  `execute_pipeline` y el broker absorbió el teardown). C6b mide el broker/servicio, no la GUI.
- **No certifica** la activación/contigüidad de los splits en `modlist.txt`/`plugins.txt` (PR-5) ni la
  promoción de la persistencia de FormIDs (`--PersistencePath`): el split de S3 se midió por CLI directo y
  el guard de etapas previas se alimentó con un perfil de andamiaje (Bashed Patch y `.cgid` sintéticos).
- **No certifica** la cancelación con restore/build en curso en la Fase 1: la cancelación de C6a/S4 ocurrió
  durante la espera del HITL `synthesis-restore` (ver la corrección en la fila C6a).
- **No certifica** el estado final de las TX 1–3 de C6b: quedaron `PENDING` al cierre; no se observó el
  barrido de `sweep_stale_pending` ni otra reconciliación. **Disposición (no destructiva):** el journal
  corresponde al perfil aislado del rig (fila «Aislamiento»; el log no imprime su ruta), no al de
  producción, y no se edita a mano. Por código, la próxima apertura
  de ese journal barre al arrancar las `PENDING` con más de `UMBRAL_PENDING_HUERFANA_HORAS` (6 h) y dueño
  muerto: las pasa a `ROLLED_BACK` con su recibo durable en `stale_pending_sweep_receipts`
  (`sky_claw/app/db/journal.py`, `sweep_stale_pending`). La raíz administrada ya quedó restaurada por el
  rollback del move-aside, así que no hay archivo que recuperar. **Pendiente para la próxima sesión del
  rig:** consultar en solo lectura `transactions` (ids 1–3) y sus recibos, y anexar el resultado; si el
  journal ya no existe, declararlo como limitación.
- **No certifica** una limpieza de shims por parte del servicio en cancelación: PR-3j la omite a propósito;
  la limpieza de C6a/C6b la hizo el arnés con `rmtree_link_aware` y se reporta como sonda, no como
  comportamiento del producto.
- **No certifica** el split con un patcher público: S3b usó un patcher local de prueba (`RigPatcher`,
  Mutagen 0.54.4 / Synthesis 0.36.6), no commiteado, incluido en `s-d/patcher/`. El primer intento con
  Mutagen 0.48 no aplicó el auto-split; se corrigió la versión del patcher, no el producto.
- **No certifica** el MO2 de producción del operador, otras versiones de MO2/USVFS/Skyrim, ni el
  comportamiento bajo carga.
- **No certifica** la ausencia de egress en Fase 1: C3/C4 tibios no tuvieron red, pero una Fase 1 fría sí
  pide HITL de NuGet/GitHub (comportamiento esperado de PR-3i/PR-3k).

## Firmas

Operador: Facundo · Aprobador: Facundo · Auditor independiente: **pendiente** (debe aportar evidencia
propia; este paquete no lo sustituye).

## Estado final

> ### Semáforo de cierre: 🟡 AMARILLO — MEDIA (Decidir)
> - **Estado:** `DONE_WITH_LIMITATIONS`
> - **Recomendación:** la operación de dos fases quedó verificada de punta a punta bajo MO2/USVFS real en
>   este rig (C1', C2'' , C3–C5, C6a —cancelación antes del build—, C7, C8), con C6b y S4 medidos y S3a/S3b verdes. **No hay P0/P1 de
>   código.** Quedan: C2' frío como **FAIL** de fail-fast/egress (corregido después en #1099, sin re-medir en rig), la cancelación con build en curso (no medida), la limpieza de shims en cancelación (decisión de producto) y la
>   verificación E2E de contención del árbol .NET sobre el binario final, que es requisito del PR que
>   levante el HOLD. F2 (`dotnet_root` del runner brokered) ya no queda pendiente: se corrigió
>   después en #1096.
> - **SHA / versión verificada:** `5b9a10667ad33f6def5d375a61a988c00e0da177`; exe
>   `0b729785f3d50dc06f6c4a3e6309a367f46ab0bcc96cf22f10c53e3734c64515`; .NET 10.0.404; MO2 2.5.2;
>   USVFS 0.5.6.1; Skyrim 1.6.1170.0; Synthesis CLI 0.36.6 `c2329015…`.
