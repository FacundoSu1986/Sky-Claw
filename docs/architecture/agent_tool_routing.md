# Enrutamiento de agentes y tools

> **Estado:** implementado en dos rutas distintas.
>
> **Audiencia:** desarrolladores y agentes.
>
> **Fuentes canónicas:** `sky_claw/app/agent/tools/`,
> `sky_claw/app/orchestrator/tool_dispatcher.py`,
> `sky_claw/app/orchestrator/dispatcher_dependencies.py`,
> `sky_claw/app/orchestrator/orchestration_composition.py` y sus callers.
>
> **Última verificación integral previa:** 2026-07-25 sobre `origin/main`
> `c6ab35e`.
>
> **Frontera del dispatcher:** re-verificada el 2026-08-29 contra el código y
> los tests estructurales de este cambio (PR2 de la composición).

## Ruta LLM

```mermaid
flowchart LR
    UI["CLI / Telegram / GUI chat"] --> Router["LLMRouter.chat"]
    Router --> Provider["LLMProvider"]
    Provider --> Call["native tool_use / XML <tool_call>"]
    Call --> Registry["AsyncToolRegistry.execute"]
    Registry --> Handler["agent/tools handler"]
    Handler --> Local["servicio o runner local"]
    Local --> Router
```

`AsyncToolRegistry` anuncia schemas, aplica el `params_model`, allowlist por
sesión y timeout del round. No tiene un middleware HITL general: la política
base es lock-only, aunque handlers concretos como `download_mod` reciben un
`HITLGuard` explícito, y `run_loot_sort`, `run_pandora`, `run_bodyslide`, `toggle_mod`, `uninstall_mod`,
`generate_lods` en modo asistido y el build headless de `generate_bashed_patch` piden aprobación propia (`aprobacion_corridas.py`, #1187).

## Ruta de rituales

```mermaid
flowchart LR
    UI["Acción GUI / supervisor"] --> Supervisor["SupervisorAgent.dispatch_tool"]
    Supervisor --> Comp["OrchestrationComposition<br>(build_orchestration_composition)"]
    Comp --> Deps["OrchestrationDispatcherDependencies"]
    Deps --> Dispatcher["OrchestrationToolDispatcher.dispatch"]
    Dispatcher --> MW["Middleware global y por tool"]
    MW --> Strategy["ToolStrategy.execute"]
    Strategy --> Service["servicio local"]
```

El dispatcher registra strategies con `register()`. Puede aplicar loop
guardrail, idempotencia, wrapping de errores, validación de dict y HITL.
Synthesis usa además `SandboxPromotionFlow`.

La frontera de composición es explícita: desde **PR2**, `build_orchestration_composition()`
(`sky_claw/app/orchestrator/orchestration_composition.py`) construye un
`OrchestrationComposition` inmutable (frozen, slots) con las 11 dependencias
finales: 7 servicios de pipeline, dependencias del dispatcher, dispatcher, loop
guardrail y máquina de estados. `SupervisorAgent.__init__` invoca el builder y
conserva las referencias que necesita para lifecycle, APIs existentes y reset
manual del loop guardrail. Desde **PR3** el seam de Grass vive en un provider
con dependencias explícitas y resolución lazy
(`sky_claw/app/orchestrator/grass_runtime_deps.py`); desde **PR4** el seam de
asset conflict scan vive en `AssetConflictScanner`
(`sky_claw/app/orchestrator/asset_conflict_scan.py`), que recibe el resolver de
rutas y el validator de modding y expone `scan` / `scan_json` como callables
estrechos. Desde **PR5** el gate M-04 (plugin-limit) vive en
`PluginLimitGuard` (`sky_claw/app/orchestrator/plugin_limit_guard.py`), que
recibe el `PathResolutionService` y expone su `run` como callable estrecho al
builder — el supervisor ya no entrega bound methods de dominio. El parser
puro de ``plugins.txt``/``loadorder.txt`` (``parse_active_plugins``) vive en
`sky_claw/app/orchestrator/active_plugins.py`; las políticas de precedencia
(``plugins.txt`` antes que ``loadorder.txt``, con la regla histórica de no
caer a fallback cuando ``plugins.txt`` existe pero produce lista vacía)
viven en el `PluginLimitGuard` y NO se unifican con las del scanner de
records, que tiene precedencia distinta (`loadorder.txt` primero, y con
fallback al siguiente candidato cuando el primero parsea a lista vacía).
Desde **PR6** ese análisis profundo vive en `RecordConflictScanner`
(`sky_claw/app/orchestrator/record_conflict_scan.py`), que recibe el
`PathResolutionService` y el `output_dir` de los patches ya calculado;
`SupervisorAgent.scan_record_conflicts` queda como facade delegante porque la
GUI la llama directamente.

`tool_dispatcher.py` no conoce ni consulta al supervisor. Los providers de
preview y Synthesis son lazy y cierran solamente sobre sus servicios, paths,
journal, buses, locks, perfil y guard concretos; construir la composition no
resuelve ejecutables ni rutas de MO2. El callable de Wrye Bash cierra sobre su
servicio y el perfil de sesión, sin capturar al supervisor completo.

La aprobación destructiva pre-ejecución permanece en exactamente seis tools:
LOOT, resolución xEdit, DynDOLOD, Pandora, QuickAutoClean y Grass Cache.
`generate_bashed_patch` (Wrye Bash) salió de esa lista tras retirar su camino
headless (#862) y cerrar la deuda HITL de [ADR 0016](../adr/0016-etapa-6-wrye-bash-asistida.md)
§7: sus dos fases asistidas (`preparar` y `verificar`) no mutan el parche, el
perfil ni `plugins.txt`, y la construcción real ocurre manualmente en Wrye Bash
GUI. Synthesis tampoco usa ese middleware porque su sandbox solicita aprobación
post-ejecución sobre el diff; agregar el gate previo sería double-gating.

## Servicio único de LOOT

Las dos rutas siguen siendo distintas, pero LOOT ya no tiene **dos instancias** de
su servicio. `AppContext` construye `LootSortingService` una sola vez (lock, journal,
snapshots, preflight, masterlist, runner VFS y `require_vfs=True`) y entrega esa
misma instancia a las dos superficies:

- ruta LLM: `AsyncToolRegistry(loot_service=…)` → `run_loot_sort(loot_service, profile=…)`,
  que no construye nada y falla cerrado si no recibe el servicio;
- ruta de rituales: el bootloader de la GUI la pasa a `SupervisorAgent(loot_service=…)`,
  y `build_orchestration_composition` la registra en `ExecuteLootSortingStrategy`.

La propiedad: *el lock, la caja negra, los snapshots, el preflight y la guardia VFS
protegen igual a la GUI y al agente solo si los dos usan la misma instancia*. Antes,
cada argumento nuevo del constructor había que cablearlo dos veces, y el segundo cable
se olvidaba (#190, #240, #243, A3 #1176, PR-B). El composition root conserva una
construcción de respaldo **solo** para el supervisor standalone y los tests, y
rechaza recibir a la vez el servicio y las piezas (`loot_runner`/`require_vfs`) para
construir otro. Si algún día `start_full` no publicara el servicio, el bootloader
pide ese respaldo con `require_vfs=True` (falla cerrado en vez de lanzar LOOT fuera
de MO2).

Lo que **no** se unifica: la aprobación humana, que es política de cada
superficie. La GUI sigue pasando por el `HitlGateMiddleware`, y el agente pide la
aprobación de corrida de `aprobacion_corridas` dentro de `run_loot_sort`, antes de
tocar el servicio compartido. Unificar la instancia no unifica esa política.

Un servicio que vive toda la sesión cambia una suposición del preflight: la
versión de LOOT (que decide el rojo compuesto «enlaces + LOOT <0.29») ya no se
mide una sola vez. La propiedad: *el preflight mide el binario que el runner va a
lanzar, y lo vuelve a medir si cambia*. El servicio le pregunta al runner de la
corrida (`loot_exe_efectivo`, que implementan `BrokeredLootRunner` y la guardia
rearmable) y cachea la versión por identidad del binario (ruta, tamaño y fecha).
Una versión desconocida no se cachea. Instalar o actualizar LOOT a mitad de sesión
se refleja en la corrida siguiente, sin reiniciar.

La misma regla vale para los plugins activos. La propiedad: *el preflight y el post-run
juzgan la lista que LOOT lee en esa corrida; la unión de listas es para cubrir, no para
juzgar*. Dentro de MO2 es sólo el perfil del pedido (el que el worker le pasa a LOOT como
`local_path`): ni `%LOCALAPPDATA%` ni un `explicit_dir` participan. Fuera de MO2 es la
carpeta declarada en `explicit_dir`, si no `%LOCALAPPDATA%`, y el perfil sólo si no hay
otra; siempre una sola carpeta. Qué copia de cada plugin gana lo dice el `modlist.txt` del
perfil en los dos casos: `%LOCALAPPDATA%` no tiene uno. Lo que se cubre no cambia: el sensor de permisos usa la
unión de `LoadOrderFileResolver`, y el snapshot y el rollback también, salvo dentro de MO2,
donde cubren los archivos que declara el runner.

Anclas: `tests/test_loot_servicio_unico.py` (censo AST de constructores congelado por
igualdad, cableado de `AppContext` y del bootloader, y comportamiento de cada costura),
`tests/test_loot_preflight_exe_del_runner.py` (el binario medido es el del runner,
instalación y actualización a mitad de sesión, las dos superficies sobre la misma
instancia y censo de los runners VFS-aware),
`tests/test_loot_lista_en_uso.py` (los sensores contra cada forma de correr LOOT y censo AST de
quiénes consultan la unión), `tests/test_loot_masterlist_provision.py` y
`tests/test_loot_exe_sandbox.py`.

## Contratos que no deben mezclarse

- `ToolDescriptor` no es `ToolStrategy`.
- `AsyncToolRegistry.execute()` no es
  `OrchestrationToolDispatcher.dispatch()`.
- El orden de registro no define el DAG de modding.
- `CONTRACT_SCHEMAS` no reemplaza los `params_model` ni los modelos de strategy.
- `normalize_tool_result()` normaliza resultados crudos en consumidores que
  necesitan la vista común; no convierte ambos dispatchers en uno.

Véanse [tools_ref.md](../api/tools_ref.md) y
[tool_creation.md](../agents/tool_creation.md).
