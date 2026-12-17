# Auditoría técnica fail-closed — rebaseline del runtime Sky-Claw

- **Fecha de auditoría:** 2026-12-17 (UTC)
- **Rama:** `arena/28bc1cea-sky-claw`
- **HEAD auditado:** `cf908acd16e03d1ec31e73416132586bb92c7d09`
- **Alcance:** código ejecutable de `sky_claw/`, tests focalizados, wiring de producción y
  superficies de persistencia, red, HITL, MO2/USVFS, subprocessos, LOOT, instaladores y
  validadores de plugins.
- **Regla de evidencia:** código actual + comportamiento ejercitado por tests. La documentación
  histórica y los smokes de Windows/MO2/LOOT/Skyrim que no se repitieron en esta sesión no se
  usan como certificación del estado actual.
- **Cambios de producto:** ninguno. Este archivo es el único artefacto nuevo de esta
  auditoría; no se modificó código de producción.

## 1. Dictamen ejecutivo

La arquitectura de seguridad mantiene una postura **mayoritariamente fail-closed**: no se
confirmó un bypass de egress, de aprobación HITL, de extracción de archives ni del requisito
VFS productivo de LOOT. Los locks, snapshots, journal, atestación de perfil y supervisión de
los caminos brokered tienen evidencia estática y suites focalizadas fuertes.

El dictamen **no es GA ni una certificación de rig real** por dos hallazgos P1 confirmados:

1. **Ollama es inusable por default.** `OllamaProvider` construye
   `http://localhost:11434/v1/chat/completions`, pero el `NetworkGateway` rechaza `localhost`
   por allowlist y `127.0.0.1` por la política de loopback/private-IP. Es un bloqueo de
   disponibilidad, no una relajación de SSRF.
2. **El scanner clásico de conflictos de assets no usa el resolutor de ganadores efectivo.**
   Reporta el primer mod del `modlist` invertido, pero no considera `overwrite` y no comparte
   la semántica de archivos ocultos/missing-layer del índice canónico. En producción el
   reporte se persiste en la tabla de conflictos, por lo que puede mostrar un ganador falso.

Quedan además tres clases de asuntos que no deben elevarse a defecto confirmado sin una
prueba o decisión adicional: lifecycle de wrappers legacy sin caller productivo, la política
semántica para nodos FOMOD malformados que hoy se omiten con warning, y la ausencia de smoke
nuevo sobre Windows/MO2/LOOT/Skyrim.

### Semáforo usado

- **VERDE:** contrato respaldado por código y tests de esta sesión; si se aclara, se indica
  aparte cuando falta una corrida real.
- **AMARILLO:** deuda, limitación o contrato incompleto; no alcanza para afirmar un defecto
  P1 sin evidencia adicional.
- **ROJO:** defecto funcional confirmado en una superficie productiva.
- **P1:** disponibilidad o exactitud del producto; bloquea una declaración de release fiable.
- **P2:** lifecycle/contrato/cobertura que requiere cierre antes de una certificación más fuerte.
- **P3:** superficie legacy o mantenimiento sin caller productivo demostrado.

## 2. Matriz A1–G2

| ID | Superficie | Estado | Prioridad | Evidencia y clasificación |
|---|---|---|---|---|
| **A1** | Egress HTTP, allowlist y SSRF | **VERDE** | — | Los callers productivos de scraper, Nexus, Reddit, Telegram, masterlist y tools pasan por `NetworkGateway`/`GatewayTCPConnector`. La única `urlopen` localizada está en `local/native_parallax/research/fetch_exp_m3_primary_corpus.py`, marcada research-only. No se encontró bypass productivo. |
| **A2** | Provider Ollama y fallback local | **ROJO** | **P1 confirmado** | `sky_claw/app/agent/providers.py:404-438` fija `localhost:11434`; `create_provider` y el fallback de `AppContext` llegan a esa clase. `network_gateway.py:314-323,449-455,492-494` rechaza los destinos observados. Corregir el transporte/capability local sin abrir la allowlist pública; no relajar SSRF globalmente. |
| **B1** | HITL de herramientas destructivas | **VERDE** | — | `HitlGateMiddleware` deniega sin guard y solo acepta el bypass explícito `allow_unattended=True`, con log crítico. El pedido/timeout/denegación queda fail-closed. La suite HITL/red/Nexus pasó 404 tests. |
| **B2** | Alcance de “modo local” y canales | **VERDE** | — | `modo_local_del_pedido` usa `ContextVar` y solo `/ws/ui` lo arma alrededor del turno autenticado; `/api/chat`, Telegram y CLI permanecen en aprobación normal. Download, promoción de sandbox y confirmaciones de DynDOLOD no heredan el atajo. |
| **C1** | LOOT productivo bajo MO2/USVFS | **VERDE en wiring; rig pendiente** | P2 de cobertura | `build_vfs_loot_runner()` devuelve `VfsRequiredLootRunner` si faltan broker/rutas; `AppContext` crea el servicio único con `require_vfs=True` y la composition reutiliza esa instancia. No se confirmó fallback standalone en producción. La suite VFS/atestación/subprocesos pasó 178 tests; no se repitió Windows/MO2 en esta sesión. |
| **C2** | Atestación de perfil, canary y prioridad MO2 | **VERDE** | — | `read_enabled_mods` es la fuente canónica de `modlist.txt`, normaliza a prioridad creciente y rechaza duplicados; los gates validan enlaces, identidad y cambios entre preview/spawn. La limitación temporal del canary está documentada: reduce, no elimina, una ventana TOCTOU. |
| **D1** | Subprocessos administrados y Job Objects | **VERDE en paths administrados** | — | `_process.run_capture` mata/reapea; DynDOLOD/UIA/VRAMr y el broker VFS tienen Job Object/teardown. El runner brokered espera al hijo directo y deja el Job del bridge como backstop del árbol. `spawn_detached` es una excepción GUI interactiva deliberada, no un camino headless de mutación. |
| **D2** | Wrappers directos LOOT/MO2 y superficies legacy | **AMARILLO** | **P2/P3 no verificado** | `local/loot/cli.py:217-239,434-472` mata y reapea el hijo directo, pero no demuestra contención de descendientes. `local/mo2/vfs.py:862-897` enumera y mata el árbol, sin una espera/reap explícita posterior a `_kill_process_tree`. El factory productivo de LOOT evita el primer camino; `VFSOrchestrator` y `ManagedToolExecutor` no tienen caller productivo verificado. No se clasifica orphaning confirmado. |
| **E1** | LOOT: targets reales, snapshot, lock y rollback | **VERDE en código** | P2 de cobertura | `LoadOrderFileResolver` resuelve `plugins.txt`/`loadorder.txt`; el servicio obtiene targets antes de mutar, rechaza target/baseline inobservable, corre bajo lock y deja que `SnapshotTransactionLock` restaure. Verifica estado semántico y activación antes/después. Falta smoke nuevo para certificar el entorno real. |
| **E2** | Journal, metadata y rollback durable | **VERDE producción; AMARILLO test helper** | **P2 de portabilidad del test** | `fail_operation` fusiona estado/evidencia en un boundary, usa `allow_nan=False` y descarta metadata previa ilegible sin tragar la metadata nueva. `tests/test_journal.py` dio 122 passed y 6 failed: los seis esperan `json_valid(NULL) is None`, pero SQLite 3.40.1 devuelve `0` para SQL `NULL`; la fila conserva `metadata=NULL` y no hay JSON inválido persistido. |
| **F1** | Parser/resolver/installer FOMOD | **AMARILLO; no defecto confirmado** | **P2 de contrato** | `defusedxml` bloquea DTD/entities/XXE y el installer valida paths lexical/resueltos, symlinks y staging atómico. El parser omite nodos malformados con warning; además algunos valores desconocidos caen a defaults (`SelectAny`, `Optional`, `Active`, `And`). Esto puede producir instalación parcial o semántica distinta, pero el contrato vigente no demuestra que esos nodos deban abortar toda la instalación. Requiere decisión/test explícito, no corrección automática. |
| **F2** | Archives, traversal, enlaces y promoción | **VERDE** | — | ZIP/7z/RAR validan nombres y destino resuelto; los enlaces se rechazan. El parser del listado `7z -slt` falla cerrado si no entiende el bloque completo y valida valores de todas las claves. FOMOD promueve staging de forma atómica y limpia con primitives link-aware. Suite FOMOD/tools/archive: 361 passed, 6 skipped. |
| **G1** | Conflictos de assets vs. índice de ganadores | **ROJO** | **P1 confirmado** | `asset_scanner.py:154-209,384-453` invierte el `modlist` y toma `asset_infos[0]`; no consulta `ganadores.indexar_ganadores`, no agrega `overwrite` y no aplica el mismo filtro `.mohidden`/missing-layer. El índice de `ganadores.py:202-256` sí agrega `overwrite` como capa superior y falla si falta un mod habilitado. El scanner se invoca desde GUI/dispatcher y sus pares se persisten en `conflicts`; es un defecto de diagnóstico, no una mutación destructiva. |
| **G2** | Plugins/load order, claims de dominio y smoke real | **AMARILLO** | **P2 de certificación** | `plugin_sources.py` separa activación (`plugins.txt`) de orden (`loadorder.txt`) y masters oficiales físicamente presentes; el parser TES4 usa flags reales y los headers ilegibles degradan con warning/fallback por extensión. Las suites pasan, pero no se ejecutó smoke nuevo sobre un rig Windows/MO2/LOOT/Skyrim en esta sesión. No hay evidencia verificable para afirmar equivalencia con `houseCARL` o `SkyrimForge`. |

## 3. Hallazgos confirmados

### P1-01 — Ollama queda bloqueado por la combinación default + gateway

Cadena reproducible:

1. `OllamaProvider()` deja `_base_url` en `http://localhost:11434`.
2. `chat()` forma `/v1/chat/completions` y llama al `gateway.request()`.
3. `localhost` no está en la allowlist; `127.0.0.1` además es loopback/private-IP bloqueado.
4. `create_provider()` usa ese provider tanto cuando se solicita Ollama como en el fallback sin
   credenciales; `AppContext` también lo construye durante el fallback de configuración.

La política de red está actuando como fue diseñada. El problema es que el provider local no
posee una ruta de transporte/capability compatible con esa política. El remedio debe ser
explícito y acotado al backend local (por ejemplo, un conector local atestado o una capability
separada), no una excepción genérica de `NetworkGateway` para hosts privados.

### P1-02 — El reporte de assets puede atribuir el ganador equivocado

Reproducción mínima ejecutada contra un fixture temporal:

```text
classic scanner: textures/x.dds -> winner=High, overwritten=(Low,)
winner index:   textures/x.dds -> overwrite
```

El fixture tenía `Low` y `High` habilitados, ambos con la textura, y `overwrite/textures/x.dds`.
El resultado clásico es coherente solo si no existe `overwrite`; no es el overlay completo que
la propia documentación del scanner promete. La consecuencia productiva es una disputa
persistida como `High` contra `Low` cuando el juego ve bytes de `overwrite`.

La corrección futura debe decidir una única API de overlay y usarla desde scanner, effectivity,
BodySlide/parallax y cualquier persistencia de conflictos. No se aplicó durante esta auditoría
porque el alcance era clasificación, no edición de código.

## 4. Clasificaciones que no deben inflarse

### 4.1 FOMOD: omitir nodos malformados

La omisión con warning es una **deuda de contrato**, no una vulnerabilidad de path confirmada.
El XML se parsea con `defusedxml`, los paths seleccionados se vuelven a validar al instalar y
la publicación usa staging. El riesgo residual es de completitud/semántica: un `<file>` inválido,
un plugin o un install step malformado puede desaparecer del modelo y el resto seguir adelante.
Antes de cambiarlo hay que fijar si el producto ofrece “mejor esfuerzo con warning” o “cualquier
anomalía del manifest aborta y no publica nada”.

### 4.2 Lifecycle directo LOOT/MO2

Las observaciones de `kill()`/`wait()` no constituyen una reproducción de orphaning. La ruta
productiva de LOOT pasa por `BrokeredLootRunner`/worker cuando el wiring de AppContext está
presente, y el bridge aporta la supervisión del Job Object. Los wrappers directos son una
superficie de riesgo no certificada y deben cerrarse o retirarse antes de prometer una garantía
universal de árbol de procesos. `spawn_detached` no es comparable: existe para una GUI que el
operador cierra manualmente.

### 4.3 Journal: seis fallos del helper

La ejecución directa de `tests/test_journal.py` quedó en `122 passed, 6 failed`. Los seis casos
son las combinaciones lifecycle/standalone × NaN/Infinity/-Infinity del argumento de metadata.
En todos, la aserción relevante del comportamiento de la aplicación sí se mantiene: la excepción
`ValueError` propaga, el estado queda `STARTED` y la columna queda `NULL`. El fallo es que el
helper consulta solo `json_valid(metadata)` y confunde el retorno `0` para SQL `NULL` con JSON
inválido. Debe corregirse el helper/aserción con una comprobación explícita de `metadata IS NULL`
en un cambio posterior; no hay base para reportarlo como corrupción durable.

### 4.4 Legacy sin caller productivo

El censo de imports/callers no encontró uso productivo de `VFSOrchestrator` ni
`ManagedToolExecutor`; aparecen en sus módulos y tests. Sus defectos de lifecycle no se
atribuyen al runtime productivo sin un caller. La clasificación correcta es P3/deuda de
retiro o hardening, no P1 de producto.

## 5. Evidencia de tests y límites

Conteos de los lotes focalizados ejecutados en esta sesión:

| Lote | Resultado | Lectura |
|---|---:|---|
| HITL, red, Nexus | **404 passed** | gates de aprobación y egress focalizados |
| VFS, atestación, subprocessos | **178 passed** | contratos locales/brokered y teardown |
| LOOT, snapshots, journal, rollback | **325 passed, 6 failed** | los seis son el helper `json_valid(NULL)` descrito arriba |
| FOMOD, tools, archive | **361 passed, 6 skipped** | los skips son dependencias/entorno del lote |
| assets, load order, records, plugins, MO2 | **488 passed, 1 skipped** | no sustituye un rig real |
| red, providers, AppContext | **153 passed** | incluye la reproducción del rechazo de Ollama por gateway |
| `tests/test_journal.py` repetido directamente | **122 passed, 6 failed** | reproduce exactamente los seis fallos del helper |

Límites de esta auditoría:

- no se ejecutó smoke nuevo sobre Windows, MO2, LOOT, Skyrim, xEdit, DynDOLOD o el broker
  onefile;
- la evidencia histórica del repositorio se conserva como contexto, pero no se cuenta como una
  corrida actual;
- no existe fuente verificable en el workspace para afirmar equivalencia con `houseCARL` o
  `SkyrimForge`;
- los resultados verdes de tests de parser/plugins no prueban comportamiento sobre un perfil
  MO2 real con ACLs, junctions, USVFS y binarios instalados.

## 6. Orden recomendado de cierre

1. **P1 inmediato — transporte Ollama:** definir una ruta local explícita compatible con el
   modelo de seguridad; agregar test de disponibilidad para `OllamaProvider()` y para el
   fallback de `AppContext` sin abrir egress privado general.
2. **P1 inmediato — overlay de assets:** unificar scanner e índice de ganadores, incluyendo
   `overwrite`, capas ocultas y el comportamiento ante mod habilitado ausente; agregar una
   prueba de ganador efectiva y una de persistencia del par.
3. **P2 lifecycle:** decidir si los wrappers directos se eliminan, se marcan como no productivos
   o reciben la misma política de árbol/Job Object/reap que los caminos administrados; validar
   en Windows con descendientes reales.
4. **P2 FOMOD:** fijar el contrato de anomalías del manifest. Si es fail-closed estricto, una
   anomalía debe abortar antes de promover; si es best-effort, el resultado debe transportar
   warnings estructurados y dejar claro que la instalación fue parcial.
5. **P2 tests:** hacer portable la aserción de SQL `NULL` del journal sin tocar la política
   estricta de serialización del código.
6. **Certificación:** repetir el smoke Windows/MO2/LOOT/Skyrim y registrar SHA, perfil, targets,
   procesos al cierre, rollback y aislamiento del host antes de convertir este rebaseline en
   aprobación de release.

**Conclusión:** el núcleo de seguridad puede describirse como fail-closed en las superficies
verificadas, pero el producto no debe presentarse todavía como release-grade universal: Ollama
está bloqueado por default, el scanner de assets no es una vista efectiva del overlay y faltan
la decisión FOMOD y la certificación real de rig.
