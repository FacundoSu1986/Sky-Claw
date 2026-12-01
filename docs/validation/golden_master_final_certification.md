# Golden Master — certificación final P7-A…P7-G

> **Audiencia:** propietario del producto, operadores del rig, maintainers y revisores.
>
> **Estado:** `GOLDEN_MASTER_CERTIFIED`. Certificación **histórica y acotada**: describe lo
> observado en las campañas P7-A…P7-G sobre los SHA y árboles que se declaran en §1, no el
> estado de cualquier `main` futuro.
>
> **Fuentes canónicas:** este documento consolida evidencia de campaña; el contrato de
> arquitectura vive en [ADR 0012](../adr/0012-frozen-runtime.md) y el procedimiento operativo en
> el [runbook P7](../operations/p7_golden_master_runbook.md). Ante contradicción entre este
> certificado y el código ejecutable, manda el código
> ([source_of_truth.md](../documentation/source_of_truth.md)).
>
> **Última verificación:** 2026-11-29 sobre `origin/main`
> `4aff8a73224e613512db0ea116ff6b21fa5c0c6f`. Los SHAs certificados son ancestros de ese
> commit (`git merge-base --is-ancestor` = 0 para ambos).

## 1. Resumen ejecutivo

**Objetivo original.** Provisionar un *Golden Master* de Skyrim SE/AE —un runtime de versión
fija, verificado e independiente de la Managed Source— de modo que una actualización de Steam
pueda ocurrir sin alterar el runtime que el operador ejecuta, y que una transición fallida
pueda recuperarse sin intervención manual ni pérdida de datos ajenos.

**Arquitectura finalmente adoptada.**

```text
Steam Managed Source  ──(independiente)──  Frozen Runtime
                                            Stock verificado      (fuente preservada)
                                              └─ Generation        (inmutable lógica, verificada)
                                                   └─ Runtime Clone (copia escribible, independiente)
                                                        └─ skse64_loader.exe → SkyrimSE.exe
                                                           (MO2 se ejecuta desde su instalación)
```

**Estado:** `GOLDEN_MASTER_CERTIFIED`, con dictámenes `P7F_PASS` y `P7G_PASS`, y estado de
`completion_policy` = `DONE`.

**Fecha de certificación:** 2026-11-28 (cierre de la ventana productiva P7-G, 20:26:27Z →
20:32:50Z) y consolidación documental el 2026-11-29.

**Baselines certificados.**

| Campaña | SHA | Tree | CI/CD | CodeQL |
|---|---|---|---|---|
| P7-F | `8faa7ebacde1321f08c89abfc5901e1029fe761c` | `d59fc2da5bf8b0ae494791ae1b87135bb842bb85` | `46137844070` | `46137844018` |
| P7-G | `b896517af316a5807306b956d327c179335d3d1c` | `1ba5c1d3869bac6749ec2caae8bc73c061da92fa` | `46149070963` | `46149071110` |

Ambos árboles se verificaron por igualdad exacta (`git rev-parse <sha>^{tree}`) y ambos commits
son ancestros de `origin/main` en el momento de esta consolidación. `P7-F` es dos commits
anterior a `P7-G`; entre ambos no hay cambios en
`sky_claw/local/frozen_runtime/`.

**Alcance de la garantía.** Lo que sigue está demostrado *dentro de las condiciones
observadas*: el Clone sobrevive a una actualización real de Steam byte-idéntico; Sky-Claw no
escribe superficies de Steam; el journal recupera, aborta y completa transiciones en las
fronteras C3/C4/C6/C7, con terminaciones externas reales en IP-3, C4, C6 y C7; y la cadena
MO2 → SKSE → SkyrimSE resuelve el juego dentro del Clone, sin administrador. Lo que **no** se
garantiza está en §7 y §8: no hay garantía ante corte de energía, no se certifica el contenido
de una partida cargada, y la observación productiva es una ventana acotada, no un monitoreo
continuo.

## 2. Matriz P7-A…P7-G

| Fase | Estado | Evidencia | Baseline | Fecha | Limitaciones |
|---|---|---|---|---|---|
| **P7-A** — lanzar el juego desde MO2 con `gamePath` = Clone | `PASS` | AP-5: transición `FINALIZED`, `active.json` apuntando a `clone-p7-01` / `1.6.1170.0__7949c58cfd27`; `gamePath` del INI = Clone | No re-verificado en esta sesión; ver evidencia AP-5 | 2026-11-23 | Baseline histórico no fijado por SHA en este documento |
| **P7-B** — SKSE desde MO2 | `PASS` | `mo_interface.log` + `usvfs-*.log` con `skse64_loader.exe` y `SkyrimSE.exe` desde el Clone | Ídem P7-A | 2026-11-23 | Ídem P7-A |
| **P7-C** — ruta real del proceso | `PASS` | `ExecutablePath` observado = `<clone>\SkyrimSE.exe`, `FileVersion 1.6.1170.0` | Ídem P7-A | 2026-11-23 | Ídem P7-A |
| **P7-D** — arranques repetidos sin pasos manuales | `PASS` 5/5 | 5 arranques consecutivos, MO2 abierto sin elevar, `39/39` hooks USVFS en loader y juego | `9c0f12ec` (PR #1014) + post-remediación MIC | 2026-11-24 | Ejecutado **después** de la remediación MIC; el P7-D previo a la remediación no es válido para esta conclusión |
| **P7-E** — update de Steam no toca el Clone | `FAIL` histórico → `PASS_AFTER_REMEDIATION` | Steam actualizó `buildid 13189953 → 24914197`; Clone byte-idéntico (`16.215/16.215`, `0` cambios); criterio 5 (USVFS/Engine Fixes) falló por etiqueta MIC `Low` heredada | `a23369a4` para la re-aceptación | 2026-11-23 / 2026-11-24 | El `FAIL` histórico **no se reescribe**: se conserva y se complementa con `MIC_FIX_PASS` |
| **P7-F** — recuperación y rollback reales | `P7F_PASS` | 75/75 escenarios; 14/14 criterios; 4 kills externos reales (ip3, ip5, C6, C7) | `8faa7eba` / tree `d59fc2da` | 2026-11-28 | RIG **sintético** con procesos Windows reales: no acredita rig físico MO2/Skyrim. Ver §7 |
| **P7-G** — SFR-21 sin manipular Steam | `P7G_PASS` | 15/15 criterios; 382,46 s; 3.444.601 eventos; 1.729/1.729 búferes; 0 perdidos; controles 13/13 al inicio y 13/13 al cierre; 0 mutaciones prohibidas atribuidas a Sky-Claw | `b896517a` / tree `1ba5c1d3` | 2026-11-28 | Observación productiva **acotada**; no cubre carga de partida. Ver §7 |

Notas de la matriz:

- **P7-A/B/C/D** se apoyan en el registro de campaña (`P7E_GATE_VERDICT_V2.md` §4 y
  `MIC_POST_MERGE_ACCEPTANCE.md`), no en una re-ejecución. Este documento **no inventa** SHA
  para esas campañas: se declara el baseline solo cuando la evidencia lo fija.
- **P7-E** es el único dictamen histórico negativo. Se conserva tal cual, con su causa raíz
  demostrada después (`USVFS_ROOT_CAUSE_CONFIRMED`) y su remediación medida
  (`MIC_FIX_PASS`, 9/9 criterios).
- **P7-F** tuvo un intento previo el 2026-11-24 que quedó en diseño y protocolo, sin ejecución
  destructiva. La certificación vigente es la del 2026-11-28.

## 3. Evolución arquitectónica: del bloqueo del actualizador al aislamiento físico

### 3.1 Qué se descartó y por qué

El diseño original del *Skyrim Update Guard* (issue #494) proponía **bloquear** la
actualización de Steam aplicando `READ_ONLY` sobre `steamapps/appmanifest_489830.acf` (fase 1),
más *runtime pin* y *drift detection* (fases 2 y 3). Ese mecanismo se **sustituyó**, no se
implementó.

Razones, todas medidas:

1. **No protege lo que hay que proteger.** El appmanifest es un descriptor de estado; bloquearlo
   no impide que Steam escriba `steamapps/staging/**`, `downloading/**`, `temp/**`, la
   configuración del cliente o el propio contenido del juego. La garantía que importa —que el
   runtime ejecutado no cambie— no se obtiene ahí.
2. **Rompe el comportamiento legítimo del proveedor.** Con el manifiesto en `ReadOnly`, Steam
   registra `Failed to write app state file … Access Denied` cada ~6 s y muestra un diálogo de
   «registro de Steam» al iniciar. Es fricción permanente sobre un producto de terceros.
3. **Es innecesario si el runtime es físicamente independiente.** P7-E lo demostró de forma
   directa: Steam completó una actualización real (`SkyrimSE.exe` 1.6.1170.0 → 1.7.104.0,
   28 archivos, `BytesStaged` 16.292.165.466) mientras el Clone permaneció byte-idéntico y siguió
   ejecutándose en 1.6.1170.0 desde su propia ruta.
4. **El bloqueo tiene costo de reversibilidad.** Un `READ_ONLY` olvidado deja al usuario con un
   Steam que no puede reparar su instalación, y exige intervención manual para deshacerlo.

El reemplazo es **aislamiento físico**: el runtime ejecutado es una copia propia, en otra ruta,
sin inodos compartidos con la Managed Source. Steam puede actualizar cuando quiera porque el
Clone no depende de los archivos que Steam reescribe.

### 3.2 Los tres artefactos, y qué garantiza cada uno

| Artefacto | Qué es | Qué garantiza | Qué **no** garantiza |
|---|---|---|---|
| **Stock** | Copia preservada del runtime de origen, más una referencia independiente aprobada por el propietario (`reference_digest`, schema v2) | Que la fuente no cambió: cualquier byte —o cualquier directorio vacío, vía `directory_membership`— distinto hace fallar la adopción | Que la copia provenga de Steam: la referencia es un ancla del operador, no una atestación del proveedor |
| **Generation** | Publicación inmutable bajo `versions/<generation-id>/`, con sidecar de procedencia que embebe la referencia completa | Inmutabilidad **lógica** y verificación de integridad: `verificar_generation` recalcula el árbol y contrasta contra la referencia y la metadata | Inmutabilidad **física**: no hay ACL ni atributo que impida a otro proceso escribir ahí |
| **Runtime Clone** | Copia independiente y escribible, registrada `PROVISIONED`, donde efectivamente corre Skyrim | Independencia física: `st_nlink == 1` en todo el árbol, sin reparse points, sin inodos compartidos con la Generation ni con la Managed Source | Que el juego no escriba en su propio runtime: lo hace, y es legítimo (ver §5.5) |

### 3.3 Declaraciones de la arquitectura Frozen Runtime

```text
USES_ACL_MUTATION=NO
STEAM_UPDATE_BLOCKING=NO
ACL_UPDATE_GUARD=NO
```

Lectura precisa de cada una:

- **`USES_ACL_MUTATION=NO`.** `sky_claw/local/frozen_runtime/` no contiene primitivas de mutación
  de descriptores de seguridad: la inspección MIC de `clones.py` es explícitamente de **solo
  lectura** («sin mutar descriptores de seguridad»), y `independence.py` verifica enlaces e
  inodos sin tocar ACL. El gate de PR #1014 **rechaza** crear un Clone cuya etiqueta MIC sea
  incompatible; no la corrige.
- **`STEAM_UPDATE_BLOCKING=NO`.** Ningún componente de Frozen Runtime bloquea, pausa, redirige ni
  condiciona una actualización de Steam. El appmanifest debe permanecer **escribible**.
- **`ACL_UPDATE_GUARD=NO`.** No existe un guard que aplique o restaure ACL sobre el Clone ni
  sobre superficies de Steam.

**Estas declaraciones describen la arquitectura Frozen Runtime, no todos los subsistemas legacy
de Sky-Claw.** En particular, `sky_claw/local/runtime_vault/` conserva primitivas de
construcción y aplicación de DACL (`trusted_namespace.py`) que pertenecen al camino archivado
GP2-S4E y que **no tienen importador productivo** fuera de `runtime_vault/` (ver §8, issue
#624). No se debe leer `USES_ACL_MUTATION=NO` como una afirmación sobre ese código archivado.

### 3.4 Por qué el aislamiento es lógico y no NTFS

La independencia del Clone se **verifica**, no se impone: `st_nlink == 1`, ausencia de reparse
points y ausencia de inodos compartidos son post-condiciones comprobadas en cada
`verificar_runtime_clone`. No hay ninguna capa que impida a un tercero escribir en el Clone. Por
eso el Clone debe tratarse como **copia propia de trabajo**, no como bóveda inmutable, y por eso
`POWER_LOSS_GUARANTEE = NOT_CLAIMED` (ver §7).

## 4. Certificación de recuperación (P7-F)

### 4.1 Los tres PR que construyeron la recuperación

| PR | Merge | Qué cerró |
|---|---|---|
| **#1029** | `52a6f4b1` (2026-11-26) | **Incremento 1.** La recuperación solo restaura lo que puede probar que ella misma escribió. Una superficie se restaura solo si su contenido actual es idéntico, byte a byte, a la huella tomada por el escritor **bajo el lock** (bytes del INI leídos antes de liberar la exclusión; sha256 devuelto por `persistir_campo` para `config.toml`; huella que el CAS avisa antes del readback para `active.json`). La forma del contenido —TOML equivalente, mismos IDs— **no** prueba autoría. |
| **#1032** | `9d5362db` (2026-11-27) | **Incremento 2, PR 1.** Salida productiva del `PENDING` por aborto autorizado: `abortar_transicion_pendiente` persiste intención durable single-winner en `state/aborted_transitions/<tid>.json`, revalida superficies y quiescencia, restaura solo con confirmaciones exactas `PRESENTE(sha256)` / `AUSENTE` y rota `PENDING → NONE` sin fabricar registros `FINALIZED`. Incluye el guard que impide que `consumir_aprobacion` queme una aprobación nueva cuando ya existe un `PENDING` incompatible. |
| **#1035** | `8faa7eba` (2026-11-28) | **Incremento 2B.** Recuperación **hacia adelante** en las fronteras C3/C4/C6/C7 mediante `completar_transicion_pendiente`: completa la transición interrumpida sin consumir una aprobación nueva, reutilizando `transition_id`, `approval_id`/`approval_seq`/`approval_scope_digest` y la reserva original. C7 completa únicamente F2 y jamás recrea `FINALIZED`. |

### 4.2 Qué se ejecutó en la campaña P7-F

- **75/75 escenarios** PASS (matriz completa en la evidencia de campaña), agrupados en:
  aislamiento y control positivo (A1), fronteras deterministas e inyecciones controladas (A2),
  kills reales (A3) y continuidad (A4).
- **14/14 criterios** del contrato de campaña, incluidos `recuperacion_conservadora`,
  `aborto_autorizado`, `C3_C4_C6_C7`, `sin_consumo_indebido`,
  `sin_duplicar_reservas_finalizados` y `sin_mutacion_productiva_atribuible`.
- **4 terminaciones externas reales**, una por frontera, cada una con PID del intérprete real
  (no del launcher), `CreateTime`, PID padre, `CmdLine`, revalidación inmediata previa al kill y
  confirmación de terminación: `A3-S4-ip3` (PID 18036), `A3-S4-ip5` (PID 5572), `A3-C6`
  (PID 556), `A3-C7` (PID 11408).
- **Continuidad operativa:** una transición posterior completa (S9-B: `IP-0` → aborto autorizado
  → aprobación nueva → `CREATE` completo) y un forward desde C3 hasta estado operativo (S9-A).

### 4.3 Fronteras cubiertas

Marcador causal persistido **antes** de la escritura de la superficie:

| ID | Punto |
|---|---|
| IP-0 | journal `PENDING` persistido, sin registro de recuperación |
| IP-1 | registro de recuperación en fase `PREPARADO` |
| IP-2a | marcador `INI_ESCRITO` persistido, INI sin escribir |
| IP-2 | INI escrito |
| IP-3a | marcador `CONFIG_ESCRITA` persistido, config sin escribir |
| IP-3 | config escrita |
| IP-4a | marcador `ENTORNO_ACTUALIZADO` persistido, entorno sin actualizar |
| IP-4 | entorno actualizado (`SKYRIM_PATH` del proceso) |
| IP-5a / C3 | marcador `DESEADO_ACTUALIZADO` persistido, `active.json` sin CAS |
| IP-5 / C4 | `active.json` escrito por CAS, POST pendiente |
| IP-6 | `FINALIZED` escrito (F1b), registro de recuperación aún presente |

Finalización: F1a reserva durable en `state/finalization-seqs/`, F1b registro `FINALIZED`, F2
rotación a `NONE`. Aborto autorizado: `INTENCION → SUPERFICIES_VERIFICADAS → JOURNAL_NONE →
COMPLETO`, con sus ventanas inversas y bloqueo mientras el aborto permanezca incompleto.

## 5. Certificación de independencia de Steam (P7-E y P7-G)

### 5.1 La actualización real del 23 de noviembre de 2026

| Dato | Antes | Después |
|---|---|---|
| `buildid` | 13189953 | **24914197** |
| `TargetBuildID` | 24604991 → 24914197 | **24914197** |
| `StateFlags` | 518 (`UpdateRequired+UpdateRunning`) | **4** (`FullyInstalled`) |
| `BytesDownloaded` | 0 | **3.414.091.792** (= `BytesToDownload`) |
| `SkyrimSE.exe` de la instalación | 1.6.1170.0 / 37.157.144 B | **1.7.104.0 / 37.910.440 B** |

Ventana: inicio 20:37:30Z, descarga completa 20:48Z, staging hasta 21:02:40Z («finished update,
4 mounted depots (BuildID 24914197)»). 28 archivos de la instalación cambiaron: es exactamente
la actualización.

**Resultado central:** el Clone permaneció **byte-idéntico** (`16.215/16.215` archivos,
`18.213.904.782 B`, digest `06dee65b…d50d` antes y después; `0` cambios, `0` faltantes, `0`
extra, `0` archivos con `nlink≠1`), conservó `SkyrimSE.exe` `c4342088…33be9` en `1.6.1170.0` y se
ejecutó desde su propia ruta. Stock y Generation quedaron `STABLE`, sin cambios.

El dictamen de esa campaña fue **`P7E_FAIL`** por el criterio 5 —la pila de mods no quedó
operativa— y ese veredicto **se conserva**: no se reescribe evidencia histórica.

### 5.2 Causa raíz del fallo del criterio 5

`USVFS_ROOT_CAUSE_CONFIRMED`: el Clone y sus ejecutables habían heredado una etiqueta
obligatoria de integridad **`Low`** (`S:AI(ML;ID;NW;;;LW)`) de una ACL aplicada sobre el
directorio padre el 2026-10-23 por un script de sandbox ajeno a Sky-Claw. Con
`TokenMandatoryPolicy = NO_WRITE_UP | NEW_PROCESS_MIN`, los procesos lanzados desde un padre
`Medium` quedaban degradados a `Low`, y `AccessCheck` devolvía `ERROR_ACCESS_DENIED` sobre
`__shm_sink_usvfs`, la sección `mod_organizer_instance`, `C:\ProgramData\USVFS` y el directorio
de plugins de SKSE — mientras **sí** permitía escribir dentro del Clone (también `Low`), que es
la razón por la que `d3dx9_42.log` se escribía y el VFS no se montaba.

Aislamiento causal 2×2 en laboratorio desechable: solo `Low (NW)` reproduce la degradación;
solo `DENY(S,DC)` + `S-1-4-*` sin `Low` mantiene `Medium` con acceso normal.

### 5.3 Remediación MIC y PR #1014

- **Remediación operativa:** `icacls /setintegritylevel M` únicamente sobre `SkyrimSE.exe` y
  `skse64_loader.exe` del Clone (`S:AI(ML;ID;NW;;;LW)` → `S:AI(ML;;NW;;;ME)`), desde consola
  elevada por `WRITE_OWNER`. Resultado: `MIC_FIX_PASS` (9/9 criterios funcionales, 7/7
  invariantes post-cierre), arranque sin administrador, `39/39` hooks en loader y juego, `7/7`
  prologues parcheados verificados por `ReadProcessMemory`, menú principal en 19.609 ms.
- **Prevención productiva:** **PR #1014** (`9c0f12ec`, merge 2026-11-24) impide crear Clones
  nuevos con etiquetas MIC incompatibles (`evaluar_etiqueta_mic_archivo`,
  `evaluar_herencia_mic_clone_parent`, `VERIFIED_COMPATIBLE` / `INCOMPATIBLE_LOW`). Es un gate de
  admisión **fail-closed**: rechaza, no corrige.
- **Aceptación post-merge:** `MIC_POST_MERGE_ACCEPTANCE_PASS` sobre `a23369a4`, con 5/5 arranques
  sin elevación y `39/39` hooks en cada uno.

### 5.4 Retirada autorizada del `ReadOnly` del appmanifest

El atributo `ReadOnly` del `appmanifest_489830.acf` se retiró **una sola vez**, con autorización
explícita del propietario (`G-A3`), y **no se restauró**. La decisión es deliberada: el
manifiesto debe permanecer escribible para que Steam pueda escribir su propio estado, y esa
escritura es precisamente lo que P7-G debía poder observar y atribuir.

Estado al cierre de la campaña: 1.267 B, atributos `Archive`, `IsReadOnly = False`, SHA-256
`2f14c7af7619efc47afd5d628f41735ce2bb9a0efb7e241714ff7cd425f4da01`.

### 5.5 Escrituras legítimas de Steam, y la única no atribuible

En la ventana productiva final, sobre superficies protegidas (48.961 eventos, 382,46 s):

| Superficie | Proceso | Operaciones | Clasificación |
|---|---|---|---|
| Clone | `SkyrimSE.exe` (PIDs 4604, 6920) | 32 × Write sobre `d3dx9_42.log` | **legítima** — el juego escribe su propio log en su propio runtime |
| `steamapps` de la biblioteca | `steam.exe` (PID 9292) | 12 W · 12 Rename · 6 SetInfo · 6 Delete sobre `appmanifest_489830.acf.<n>.tmp` → rename | **legítima** — escritura propia de Steam, patrón temp+rename |
| `steam\config` | `steam.exe` (9292) | 9 W · 6 Rename · 3 SetInfo · 3 Delete | **legítima** — configuración del cliente |
| `steam\config` | `gameoverlayui64.exe` | 4 W sobre `dialogconfigoverlay_*.vdf` | **legítima** — overlay |
| `steamapps` | `steam.exe` (9292) | 3 W · 2 Rename · 1 SetInfo · 1 Delete | **legítima** — temporales |
| `steam\config` (raíz del directorio) | `System` (PID 4) | 1 × Write 4.096 B @ offset 0 | `SYSTEM_METADATA_WRITEBACK` — buffer de índice NTFS vaciado por el *lazy writer*; **no** es escritura de contenido ni atribuible a un proceso bajo prueba |

**Appmanifest:** el contenido cambió en un único campo, `LastPlayed` (`1795888225` →
`1795897940` = 2026-11-28T20:32:20Z), exactamente en el rename de `steam.exe`, 2,4 s después del
cierre normal del juego. `StateFlags` permaneció en 4, `buildid`/`TargetBuildID` en 24914197,
`UpdateResult` en 0. **No ocurrió una actualización de Skyrim durante esa ventana**: se observó
una escritura legítima del manifiesto.

### 5.6 Corrección de la instrumentación ETW

La primera campaña P7-G emitió `P7G_PARTIAL` porque el export se detuvo en el búfer **338 de
412** y porque tres defectos del parser producían atribuciones falsas. La corrección
(`P7G_OBSERVER_CLOSURE`) demostró que:

- el ETL original era **íntegro** y contenía la escritura del proceso hijo desde el principio;
- la causa era el **exportador**, no el proveedor ni la captura;
- el mapa **global** `FileObject`/`FileKey` mapeaba 2.530 de 2.732 objetos a más de una ruta
  (hasta 19.324 rutas para un mismo objeto, 582.308 reasignaciones en 16 s): no era una
  aproximación conservadora, era una fábrica de atribuciones falsas;
- con la configuración histórica `0x1E90` el observador **no podía** ver truncamientos ni
  cambios de atributos. Un cero de **capacidad** se había presentado como un cero de
  **observación**.

Configuración acreditada para observar metadatos: `Microsoft-Windows-Kernel-File` con keywords
**`0x1EF0`** (`FILENAME|CREATE|WRITE|DELETE_PATH|RENAME_SETLINK_PATH|CREATE_NEW_FILE|FILEIO|OP_END`),
nivel `0x4`, más `Microsoft-Windows-Kernel-Process` con `0x10`.

### 5.7 La ventana productiva final

| Comprobación | Resultado |
|---|---|
| Cobertura | 382,46 s (20:26:27.795Z → 20:32:50.244Z) |
| Búferes `kernel_file` | **1.729 escritos / 1.729 procesados**; `etl_bytes == BuffersWritten × BufferSize` |
| Eventos | 3.444.601 procesados, filas CSV == eventos; `EventsLost` = 0 en cabecera **y** en decoder |
| Búferes `kernel_process` | **13 / 13**; 315 eventos; 0 perdidos |
| Controles positivos | **13/13** al inicio (20:26:30–20:26:38) y **13/13** al cierre (20:32:40–20:32:48), atribución `EXACT` |
| Sky-Claw sobre superficies protegidas | **123 eventos; 0 escrituras atribuidas, 0 renames atribuidos, 0 borrados atribuidos, 0 cambios de atributos atribuidos** (excluye operaciones por handles abiertos antes de la captura) |
| Integridad Stock/Generation | idénticos antes y después (`16.213` archivos, `18.213.815.431 B`) |
| Integridad Clone | `IDENTITY_STABLE_DYNAMIC_ONLY`: único cambio `d3dx9_42.log`, mismo tamaño y **mismo SHA-256** |
| Estado durable | journal `NONE`, lock `RELEASED`, aprobación `CONSUMED` (seq 1), `recovery` vacío |

**SFR-21, dentro del alcance observado:** Sky-Claw abrió 6 superficies de Steam y no se le
atribuye ninguna escritura; Steam escribió su propio manifiesto, que el runbook admite
explícitamente como no violación. La afirmación es una **discriminación demostrada**, no una
ausencia de eventos: en la misma captura y sobre las mismas superficies se observan y atribuyen
24 escrituras y 20 renames de `steam.exe`.

## 6. Reconciliaciones documentales

Estas reconciliaciones corrigen **este documento y la documentación viva del repositorio**. No
modifican informes históricos, que se conservan como evidencia inmutable.

### R-01 — `PRIMERA_TRANSICION_REAL = NOT_EXECUTED`

La constante existe en `sky_claw/local/frozen_runtime/autorizacion_hitl_transicion.py` y expresa
el **alcance histórico del PR que cableó el HITL**: en ese PR no se ejecutó ninguna transición
real. **No es una descripción del estado vigente.**

AP-5 (2026-11-23) ejecutó la primera transición real, y su estado durable lo acredita:

| Comprobación | Valor observado |
|---|---|
| `state/transitions/7181077f-….json` → `record_state` | **`FINALIZED`** |
| `transition.json` → `state` | **`NONE`** |
| `transition.json` → `last_finalized_transition_id` | `7181077f-28d6-443c-b77a-12a5e88efe8a` |
| `approval.json` → `state` / `approval_revision` | **`CONSUMED`** / 2 |
| `approval.json` → `last_issued_approval_seq` / `last_consumed_approval_seq` | **1 / 1** (consumida exactamente una vez) |
| `approval.json` → `consumed_by_transition_id` | `7181077f-…` (la misma transición) |
| `active.json` | `desired_clone_id = clone-p7-01`, `desired_generation_id = 1.6.1170.0__7949c58cfd27` |
| `state/clones/clone-p7-01.json` → `lifecycle` | **`PROVISIONED`** |
| `state/finalization-seqs/1.json` | reserva 1 ligada a `7181077f-…` |

**Decisión:** la constante **se conserva en código** (es alcance de PR, no un gate) y se aclara
su significado documental aquí y en el runbook. **No se modifica ningún valor productivo.**

### R-02 — `CANDIDATE_OBJECT = NOT_CREATED`

El flujo Stock → Generation **no crea un Candidate de P3**, y no tiene por qué: el Candidate es
un objeto del camino de promoción de Runtime Vault, no del provisionamiento desde Stock. El
esquema exige un `candidate_id` en `PROMOTION`, y el cableado usa un surrogate determinista
`cand_<32 hex>` derivado del contenido verificado — declarado como identificador content-bound,
no como Candidate.

**Decisión:** no se crea un Candidate artificial y no se declara bloqueante. El residual queda
escrito donde corresponde (ADR 0012 y este documento).

### R-03 — `EMISION_PRODUCTIVA_HABILITADA`

Verificado contra el código en el baseline certificado:

- definición única en `sky_claw/local/frozen_runtime/approval.py:163` → **`True`**;
- introducida en `b31203ec` (PR #989, 2026-11-22), seis días antes de la certificación;
- el ancla `tests/test_frozen_runtime_p7_a5_pr3_hitl_wiring.py` espera `True`.

Toda referencia vigente que afirme que permanece en `False` es un defecto documental. Se corrige
en el runbook (§9.1) y en el ADR 0012. **La bandera no se modificó.** Su alcance es gobernar la
emisión de autorizaciones **nuevas**; en `False` actúa como kill-switch reversible, y las
operaciones de diagnóstico, consumo, abandono y recuperación sobre artefactos existentes siguen
operativas.

> **Deuda declarada (fuera del Write-Set de este PR):** el docstring de
> `sky_claw/local/frozen_runtime/autorizacion_hitl_transicion.py` todavía afirma «`approval.
> EMISION_PRODUCTIVA_HABILITADA` sigue en `False`». Es código productivo y no se toca aquí;
> queda registrado como corrección pendiente de un PR de código.

### R-04 — Integridad del appmanifest: hashes de 63 caracteres

Dos artefactos de la campaña P7-G inicial registran el SHA-256 del appmanifest con **63
caracteres hexadecimales**. Un SHA-256 no puede tener 63 caracteres: falta una `c`
(`…5b7d6da…` en lugar de `…5b7d6cd…`).

| Valor | Longitud | Fuente |
|---|---|---|
| `9f7a5764c0f84ed00c94980d93ec5b7d6cdae7ac476c049e0ce65cf2cbeaf5cf` | **64** | `appmanifest_diff.json`; verificado contra el archivo vivo antes de la ventana productiva |
| Variante con una `c` faltante | 63 | `P7G_FINAL_RESULT.json` y `P7G_STEAM_WRITE_ATTRIBUTION.json` — **error de transcripción** |

Este documento usa **solo** valores de 64 caracteres. Los informes originales **no se alteran**;
el archivo tampoco se re-hasheó para «cuadrar» el número: su contenido ya cambió después por una
escritura legítima de Steam.

### R-05 — Arranque fallido en la ventana final

La última campaña incluyó **dos** intentos, y no ambos exitosos:

| Intento | PID | Duración | Exit status | Uso como evidencia |
|---|---|---|---|---|
| 1 | 6920 | 145,5 s | **1** | **No** se usa como arranque exitoso |
| 2 (certificado) | 4604 | 19,0 s | **0** (cierre normal) | Sí |

**No se declara «2/2 arranques exitosos» en esa ventana.** La causa del exit status 1 **no está
establecida**: no hay evidencia causal que permita atribuirla al entorno ni a Golden Master, y
por eso no se atribuye a ninguno de los dos. Se conserva el P7-D histórico (5/5 arranques
consecutivos sin administrador, 2026-11-24) y el arranque exitoso de P7-G (intento 2, menú
principal confirmado por el propietario), cada uno con su alcance propio.

### R-06 — Conteo de eventos atribuidos a Sky-Claw

Los **123 eventos** se reconciliaron contra el stream procesado de la campaña
(`analysis/prod_events.jsonl`, 48.961 filas = eventos sobre superficies protegidas). Filtrado por
los PIDs de Sky-Claw (15084 shim, 2892 intérprete):

| Clase | Task ETW | Eventos |
|---|---|---:|
| `Create` (apertura) | 12 | **55** |
| `CreateNewFile` | 10 | **1** |
| `OperationEnd` | 24 | **67** |
| **Total** | | **123** |

- Los 123 eventos pertenecen **todos** al PID 2892; el shim 15084 no registra eventos sobre
  superficies protegidas.
- `OperationEnd` se descompone en 56 `STATUS_SUCCESS` + 6 `STATUS_END_OF_FILE` + 5
  `STATUS_OBJECT_NAME_NOT_FOUND` = **67**, coherente con el resultado por operación reportado.
- Por superficie: **16** eventos sobre superficies de Steam (6 de apertura: 4 `appmanifest`,
  1 `downloading`, 1 `temp`; 10 `OperationEnd`) y **107** sobre rutas de `FrozenRuntime`
  (50 de apertura + 57 `OperationEnd`).

**Discrepancia declarada:** el certificado P7-G (§6.2) presenta una columna «Aperturas» cuyos
valores suman **120** (4 + 1 + 1 + 114), cifra que **no se reproduce** desde el stream procesado
—que rinde 56 eventos de apertura y 107 eventos totales sobre rutas de `FrozenRuntime`—. El
total de 123 sí se reproduce y es el que se usa. **Limitación consecuente:** la afirmación
respaldada es «6 aperturas sobre superficies de Steam y 0 escrituras atribuidas», no el desglose
por ruta del informe original. No se ejecutó ninguna captura nueva.

### R-07 — Integridad de archivos: qué se re-hasheó y qué no

| Nivel | Qué cubre | Campaña |
|---|---|---|
| **Inventario completo** | Ruta, tamaño y mtime de los 16.213–16.216 archivos de Stock, Generation y Clone | P7-E y P7-G |
| **Hashes completos** | SHA-256 de **todo** archivo `.exe`, `.dll`, `.acf`, `.ini`, `.json`, `.txt` — no de todo el árbol | P7-G |
| **Hashes selectivos** | Archivos críticos del Clone (`6/6 MATCH`, incluido `SkyrimSE.exe` `c4342088…33be9`) | P7-E, P7-G |
| **Artefactos dinámicos legítimos** | `d3dx9_42.log`: mtime distinto, **mismo tamaño y mismo SHA-256** | P7-G |

**No se presenta un inventario con hashes parciales como un re-hasheo criptográfico completo.**
La conclusión «Clone byte-idéntico» se sostiene sobre la identidad de `hash_digest` del árbol más
el manifest path/size/mtime idéntico, con la excepción dinámica declarada.

### R-08 — Atribución ETW: límites del método

- **`Write` (task 16) no lleva ruta.** Toda ruta de escritura es una **inferencia
  correlacionada** por `FileObject`/`FileKey`/`Irp` en orden temporal y consumo único. No es una
  lectura del nombre desde el evento.
- **Resolución global acotada.** En la ventana productiva, la resolución estricta fue del
  **53,93 % global** y del **100 % para todo archivo abierto dentro de la ventana**. Ese 100 %
  es el universo **atribuible**, no el universo completo: los archivos abiertos **antes** del
  inicio quedan fuera por diseño, y una escritura hecha por uno de ellos no aparecería en el
  conteo. Este certificado no afirma que esos handles no existieran ni que no pudieran alcanzar
  superficies protegidas; afirma que **no se les atribuye** escritura alguna.
- **La apertura no prueba intención de escritura.** El payload de `Create` no lleva
  `DesiredAccess`; por eso la atribución se apoya en `Write` / `SetInformation` /
  `RenamePath` / `DeletePath`, nunca en la apertura.
- **`SetInformation` (task 17) tampoco lleva ruta** y exige la misma correlación estricta.
- **Una observación acotada no es una garantía universal.** Que no se observen escrituras de
  Sky-Claw en 382,46 s no demuestra que Sky-Claw no pueda escribir superficies de Steam en otro
  camino; lo que demuestra es que en esa ventana, sobre esas superficies, no lo hizo, y que el
  observador era capaz de verlo y atribuirlo.

## 7. Limitaciones conservadas

Estas limitaciones **no se resuelven** en esta certificación y no deben presentarse como
resueltas.

| ID | Limitación |
|---|---|
| **`POWER_LOSS_GUARANTEE`** | **`NOT_CLAIMED`.** No se promete durabilidad ante corte de energía ni caída del kernel: no hay WAL transaccional, ni `fsync` a nivel de directorio, ni barreras de caché en el controlador físico. `PROCESS_CRASH_RECOVERY = DEMONSTRATED` es una afirmación distinta y acotada. |
| **D1** | Ventana residual *burn-first*: entre la validación de la superficie y el `os.replace` queda una ventana de microsegundos frente a procesos que no participan de ningún lock de Sky-Claw. |
| **D7** | La exclusión del SO no es continua: el `participant_lock` coordina participantes de Sky-Claw; no excluye a otro proceso ni a un editor humano. |
| **Inmutabilidad lógica, no física** | La Generation es inmutable **por contrato y verificación**, no por bloqueo NTFS. No hay ACL ni atributo que impida escribir en ella. |
| **P7-F usa un RIG sintético** | Procesos Windows reales, kills reales, pero **no** se lanzaron MO2, Skyrim ni Steam reales en esa campaña. No acredita rig físico. |
| **P7-G usa observación productiva acotada** | 382,46 s de una sesión concreta, con la configuración de hardware y SO de esa máquina. No es monitoreo continuo. |
| **Sin carga de partida** | No se certificó el comportamiento con una partida cargada: no se cargó ninguna. |
| **Compatibilidad de mods** | No se garantiza compatibilidad con todos los mods; la pila observada es la del perfil del rig. |
| **Fallos de Skyrim** | No se garantiza ausencia de cualquier fallo del juego. |
| **Versiones futuras** | No se certifican futuras versiones de Steam ni de Skyrim. |
| **Alcance de SFR-21** | Satisfecho **dentro del alcance observado** de la ventana final, no como invariante universal del producto. |

**Golden Master no es protección absoluta contra cualquier modificación externa.** Es un runtime
propio, verificado e independiente, con recuperación demostrada ante caídas de proceso.

## 8. Matriz de cierre de issues

Preparada, **no ejecutada**: el cierre se realiza después del merge documental y de la
verificación de CI post-merge, por decisión del propietario.

| Issue | Título | Clasificación propuesta | Fundamento | Condición |
|---|---|---|---|---|
| **#867** | P7 — provisionamiento de Golden Master desde Stock verificado | `COMPLETED` | P7-A…P7-G certificados; el camino Stock → Generation → Clone está implementado, ejecutado y verificado sobre baselines con CI acreditada | Cerrar con `Closes #867` **solo** en el PR de código o en el cierre administrativo posterior al merge; no en este PR documental |
| **#494** | Skyrim Update Guard | `SUPERSEDED` | El bloqueo del appmanifest fue reemplazado por aislamiento físico. **No se implementó el mecanismo original**: no hay `READ_ONLY` aplicado por Sky-Claw, ni manipulación de `StateFlags`, ni bloqueo de red | Cerrar como *not planned* / sustituida, **sin** `Closes #494`: el motivo correcto es sustitución, no implementación |
| **#671** | Resume GP2-S4E Golden Master protection | `NOT_PLANNED` (para la arquitectura vigente) | La protección por mutación de ACL sobre un golden vault no forma parte de Frozen Runtime. Rama `feat/runtime-vault-s4e-production-wiring` (`db390ac5`), tag `archive/gp2-s4e-paused-2026-10-03` y handoff **se conservan** | No eliminar rama, tag ni código archivado. **Nota:** el handoff `docs/validation/2026-10-03_gp2_s4e_paused_handoff.md` existe **en el tag**, no en `origin/main`; el tag es por tanto la referencia de preservación |
| **#911** | Frozen Runtime: durabilidad ante corte de energía | `NOT_PLANNED` — decisión explícita de alcance | La decisión es **mantener** `POWER_LOSS_GUARANTEE = NOT_CLAIMED`. No se implementó durabilidad ante apagones y no se va a implementar en esta arquitectura | Cerrar declarando la decisión; **no** afirmar que se implementó |
| **#624** | Runtime Vault / TGR refresh | `SUPERSEDED` (alcance TGR) | Ver análisis abajo | Cerrar solo si el propietario acepta el alcance declarado |

### 8.1 Análisis de #624 (el único que exige verificación de consumidores)

Se verificó con censo de importadores sobre `sky_claw/` y `scripts/`, excluyendo `tests/`:

| Módulo | Importadores productivos fuera de `runtime_vault/` |
|---|---|
| `golden_admission_service` | **0** |
| `golden_protection_plan` | **0** |
| `golden_mutation_lock` | **0** |
| `authorized_plan_store` | **0** |
| `mutation_executor` | **0** |
| `finalization_orchestrator` | **0** |
| `sky_claw/app/**` → `runtime_vault` | **0** |

**Conclusión:** el camino de *refresh* del TGR —y con él los tres prerequisitos que #624
enumera (oráculo de refresh, verifier bajo `OperatorPrimaryToken`, primitiva de concurrencia del
registry)— **no tiene consumidor productivo**. Pertenece exclusivamente al camino archivado
GP2-S4E.

Dos matices que se declaran en lugar de omitirse:

1. **`runtime_vault` no es un subsistema muerto.** Sus primitivas de **solo lectura**
   (`models`, `inventory`, `verification`, `runtime_observation`) son dependencias vivas de
   `frozen_runtime` (`provisioning.py`, `generations.py`, `membership.py`, `binder_preflight.py`,
   `candidates.py`, `copying.py`, `effective_runtime/*`). Lo que está archivado es la **mutación**
   y el **refresh**, no la librería.
2. **El problema que #624 plantea en P0 está resuelto en el camino vivo, por otra vía.** #624
   advierte que usar `expected_tree = staged B` convertiría el staging en autoridad. El camino
   Stock → Generation no hace eso: `verify_golden_master` se invoca contra una **referencia
   externa aprobada en A1** (`reference_digest` registrado aparte), de modo que el árbol que se
   publica nunca es su propia autoridad.

Por eso la clasificación propuesta es `SUPERSEDED` para el alcance TGR, **no** `NOT_PLANNED` en
bloque ni cierre por término.

### 8.2 Issues descartadas explícitamente

Se revisaron las búsquedas de «frozen runtime», «golden master», «runtime vault», «GP2» y «steam
update» sobre issues abiertas. **No se cierran** por coincidencia de términos: #667
(native-parallax), #609 (DecisionEngine), #556, #591, #661, #691, #692 y #834 pertenecen a otros
subsistemas y no tienen relación con esta certificación.

## 9. Evidencias consultadas

Todas se inspeccionaron en **modo lectura**. Ninguna se modificó, eliminó ni publicó. Viven fuera
del repositorio, en el equipo del operador; se referencian por identificador, no por ruta
personal.

| Evidencia | Contenido usado |
|---|---|
| `P7-A5_PostAP5_20261123T115749Z` | Estado durable AP-5: `transition.json`, `approvals/`, `active.json`, `clones/clone-p7-01.json`, `transitions/7181077f-….json`, `finalization-seqs/1.json`, `hashes.json` |
| `P7E_Gate_20261123T184445Z` | `P7E_FINAL_REPORT.md` (actualización real de Steam, criterios 1–8), `P7E_GATE_VERDICT_V2.md`, `MIC_POST_MERGE_ACCEPTANCE.md`, `DIRECT_USVFS_RESULT.md`, `usvfs_diag/mic_fix_20261124/MIC_INCIDENT_CLOSURE_REPORT.md` |
| `P7F_Final_Certification_20261128T122028Z` | `P7F_FINAL_RESULT.json`, `P7F_FINAL_REPORT.md`, `P7F_FINAL_CERTIFICATION_PROTOCOL.md`, `P7F_KILL_EVENTS.jsonl` |
| `P7G_Final_Certification_20261128T161629Z` | Informe histórico de la primera campaña P7-G (conservado sin cambios) |
| `P7G_Observer_Closure_20261128T193635Z` | `P7G_OBSERVER_CLOSURE_SUPPLEMENT.md` (causa raíz del export, defectos D1–D9, calibración 13/13) |
| `P7G_Productive_Closure_20261128T202214Z` | `P7G_PRODUCTIVE_CLOSURE_CERTIFICATE.md`, `P7G_PRODUCTIVE_CLOSURE_RESULT.json`, `capture/integrity_kernel_file.json`, `SHA256SUMS.txt`, `analysis/prod_events.jsonl` |
| `P7F_Certification_20261124T1930Z` | Intento previo de P7-F (diseño y protocolo, sin ejecución destructiva) |
| Trazas productivas | `calP` (ETL/CSV de `kernel_file` y `kernel_process`), usadas solo para reconciliar conteos (§R-06); no se publican |

**Archivos no disponibles:** no se localizó un paquete de evidencia de P7-A/B/C/D con SHA de
baseline. Se declara como no disponible y no se reconstruye artificialmente. Las campañas
P7-A/B/C/D se registran por su dictamen documentado, no por una re-ejecución.

## 10. Qué no certifica este documento

- No certifica `main` en general: certifica dos SHAs concretos y su ascendencia.
- No certifica comportamiento ante corte de energía (§7).
- No certifica el contenido de una partida cargada: no se cargó ninguna.
- No certifica el intento 1 de la ventana final (§R-05).
- No certifica una actualización de Skyrim **durante** la ventana final: solo se observó una
  escritura del manifiesto.
- No certifica atribución de contenido por archivo para `Write` en general (§R-08).
- No certifica compatibilidad con todos los mods ni ausencia de fallos del juego.
- No autoriza por sí mismo ninguna mutación: cada paso operativo remite a una aprobación del
  propietario (ver el [runbook](../operations/p7_golden_master_runbook.md) §4).

## 11. STOP

`P7F_PASS` · `P7G_PASS` · `GOLDEN_MASTER_CERTIFIED` · `DONE`.

No se abren nuevas fases de desarrollo de Golden Master. El cierre de issues (§8) y el merge de
este PR quedan a decisión del propietario.
