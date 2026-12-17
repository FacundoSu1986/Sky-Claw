# Plan — Grass Cache de punta a punta en Sky-Claw (NGIO + Grass Cache Helper NG + Seasons)

> **Estado:** plan aprobado por el propietario el 2026-12-06. **Sin implementar**, salvo PR-A
> (hotfix, #1109). Evidencia del rig: [F0](../../validation/2026-12-06_grass_cache_f0.md).
>
> **Audiencia:** desarrolladores, reviewers y agentes. Antes de implementar cualquier PR de esta
> secuencia, verificar contra el código de `main`: este plan no es una referencia de runtime.

## Actualización tras F0 (2026-12-06)

El rig F0 corrió los experimentos E1–E7. Los cambios que impone a este plan **mandan sobre el texto
original de abajo** cuando se contradicen:

- **Modo tolerante (decisión del propietario, E4).** GCH se publica con `SetGrassLoadCreate=0` y el
  `Skyrim.ini` efectivo con `bAllowCreateGrass=1` y `bAllowLoadGrass=1`: usa la caché donde existe y
  crea el pasto en vivo donde falta. Los mundos marcados sin pasto siguen sin pasto. En consecuencia,
  la cobertura W sobre el overlay (PR-I) **deja de ser bloqueante para activar GCH**: pasa a ser
  calidad de la caché. Con `SetGrassLoadCreate=0` GCH ya no fija los settings de generación, así que
  el clon tiene que fijarlos explícitamente (PR-D).
- **MO2 cerrado para escribir `modlist.txt` (E6).** Con MO2 abierto, un mod nuevo no se monta y MO2
  borra la línea escrita al lanzar. D2 deja de ser recomendación y pasa a ser **obligatoria** en
  PR-K/L: comprobar que MO2 esté cerrado antes y verificar después.
- **`GrassControl.ini` completo (E2).** NGIO 2.3.1 reescribe el archivo si le faltan claves y muestra
  una vez un diálogo modal en el menú (raycast). PR-G escribe el conjunto completo de claves de la
  versión fijada, incluidas `Asked-Enable-Raycast-Warning` y `Ray-cast-error-message`, o la generación
  desatendida puede trabarse en el menú.
- **Huella (E2).** `Smooth-grass-placement` cambia la ubicación del pasto y exige regenerar: entra en
  la huella del manifiesto (PR-H).
- **Flag de generación (E3).** NGIO borra `PrecacheGrass.txt` al terminar: PR-D lo crea en cada
  corrida y no asume que sigue ahí.
- **Fin de la pasada (E7).** Con Seasons instalado el juego **no se cierra solo** al terminar de
  generar. PR-D/S detectan el final por la línea de éxito del log de NGIO y cierran el juego de forma
  ordenada; no esperan la salida del proceso.
- **Seasons (E7).** La DLL crea su INI en el overwrite con las cuatro estaciones en `Grass = true`, así
  que con Seasons la caché estacional es **obligatoria**. NGIO escribe nombres normales (el renombre a
  `.WIN/.SPR/.SUM/.AUT.cgid` es de Sky-Claw) y omite las celdas sin pasto de esa estación: la cobertura
  por estación se mide con el progreso del log, no contando archivos.
- **Confirmado sin cambios:** E1 (GCH estricto sin caché ⇒ sin pasto y sin error), E3 (las listas
  Force actúan también en modo generación) y E5 (GCH no persiste sus ajustes en los INIs: no hace
  falta restaurarlos).
- **Sin verificar:** N5 (qué hook cede NGIO al detectar GCH). No es bloqueante.

---

## Plan original (aprobado el 2026-12-06, antes de F0)

## Contexto

Este plan parte de `E:\Descargas\Grass_Cache_SkyClaw_Investigacion_y_Diseno.md`, que propone completar la caché de pasto. Ese documento se basaba en el baseline 3d3de41e y en datos de upstream supuestos, así que en esta sesión se contrastó contra:

- `main` en dc5461f5;
- los artefactos reales que bajó Facundo de Nexus: GCH-NG 1.0.3 con su código fuente C++, NGIO-NG 2.3.1 y Grass Cache Fixes;
- el código de NGIO-NG en GitHub;
- dyndolod.info.

**La generación ya es robusta** (P0 #1008, P1 #1087). Lo que falla es todo lo que viene alrededor:

- **Nadie puede disparar la generación.** Ni la GUI ni el LLM llegan al Stage 8 en producción.
- **La caché no se publica.** Queda en `overwrite/Grass`, que es lo que pide P4.
- **El consumo al jugar no se configura.** NGIO trae `Use-grass-cache=false` por defecto: en SE la caché se genera y nadie la usa.
- **Hay un defecto vivo en AE.** `setup_tools` instala GCH-NG y lo **activa** sin caché. El C++ confirma la consecuencia: `SetGrassLoadCreate=1` fuerza `bAllowCreateGrass=false` y el hook redirige a `.cgid` inexistentes, así que Skyrim queda **sin pasto y sin ningún error**.

## Decisiones del propietario (2026-12-06)

1. **Consumo:** GCH-NG se instala en SE **y** AE, apagado. Se enciende solo cuando hay caché certificada.
2. **Seasons:** las cuatro pasadas estacionales entran en v1. Seasons exige GCH, así que el recorte "v1 sin GCH" que propuso la revisión adversarial no aplica.
3. **Hotfix primero:** un PR chico corta la activación prematura antes que el resto.
4. **Rig:** GCH-NG 1.0.3 y NGIO 2.3.1 se instalan en `G:\SkyClaw_R0_Rig_G`, en un perfil descartable, para el contrato real (F0).

## Hechos verificados que corrigen al documento

| El documento decía | Lo verificado (fuente) |
|---|---|
| Claves `AddNoGrassFlag`/`RemoveNoGrassFlag` | Son `ForceNoGrassWorlds=KatariahWorld` y `ForceGrassWorlds=WhiterunWorld` (INI 1.0.3) |
| Excluir GCH del clon al generar | En modo generación (`PrecacheGrass.txt` exacto en su cwd), GCH **no instala el hook**. Las listas Force, en cambio, se aplican en **ambos** modos. Por eso el estado de GCH en el clon tiene que ser **igual** al del perfil de juego |
| GCH cae al `.cgid` normal si falta el estacional | **Falso en 1.0.3.** Cambia `.gid` por `.WIN/.SPR/.SUM/.AUT.cgid` sin fallback cuando `[Winter] Grass == "true"` (comparación exacta) en `po3_SeasonsOfSkyrim.ini`. Mapa de estaciones: 1 WIN, 2 SPR, 3 SUM, 4 AUT |
| DynDOLOD ignora los estacionales | dyndolod.info: usa el estacional si existe y si no cae al normal, así que la caché normal siempre es obligatoria. Para generar las estacionales se fuerza `Season Type`, se renombra `*.cgid`→`*.WIN.cgid` y la normal se genera al final con `Season Type=0` |
| Escribir `bEnableGrassFade` | GCH lo fuerza siempre a `false`, y también fuerza `bDrawShaderGrass` y `bShadowsOnGrass`: no hay que tocarlos |
| `UsingGrassLOD` siempre tiene efecto | Solo actúa si `AutoGrassDistanceSettings=1` y NGIO no extiende la distancia. GCH detecta eso así: existe `Data\SKSE\Plugins\NGIO-NG.dll` (nombre exacto) y `GrassControl.ini [GrassConfig] Extend-grass-distance` vale `true` o `1` |
| — | Defaults de GCH **en código** cuando falta la clave: `SetGrassLoadCreate=0` y `AutoGrassDistanceSettings=0`, distintos del INI que viene en el zip. Su parser distingue mayúsculas en sección y clave, corta comentarios `#` inline y usa `std::stoi`, así que un valor no numérico tira una excepción al cargar el plugin, lo que probablemente cierra el juego al arrancar (inferencia, sin probar) |
| — | NGIO-NG upstream: defaults `Use-grass-cache=false` y `Only-load-from-cache=false`. Si falta `GrassControl.ini` **lo crea** (bajo MO2 cae en `overwrite` y tapa a todos los mods) y si le faltan claves **lo reescribe**. Al detectar `GrassCacheHelperNG.dll` hace `LoadLibraryW` y pone `cacheHelperInstalled=true` (qué hook cede: N5) |
| — | El zip MAIN de GCH trae `SKSE/Plugins/{GrassCacheHelperNG.dll, .ini, .pdb de 19.8 MB}`; el código fuente es un archivo aparte. `Config.h` dice 1.0.1 aunque el paquete es 1.0.3: no usar el log como identidad |
| — | El NGIO del rig es GitHub 1.0.17; en Nexus está 2.3.1. Son numeraciones distintas: la identidad se fija por sha256 y origen. El zip de Nexus no trae INI |
| — | Grass Cache Fixes es `Grass Cache Fixes.esp` (ESL) más un `.bsa` con `.gid` vacíos: conflicto duro |
| — | En el rig, la carpeta de caché en overwrite se llama `grass`, en minúscula |

SHA-256 de los 7z: GCH 1.0.3 `9BFE7646…31B6`, fuente `9D6863BB…C5E8`, NGIO 2.3.1 `C0867258…06B6`, Grass Cache Fixes `82634AC8…A8A2`.

## Objetivo cumplido (estado final observable)

El operador pide "Grass Cache" para el perfil P, desde un panel de la GUI o desde una tool del LLM. Las dos superficies entran por la **misma** entrada del dispatcher y pasan por el mismo gate HITL destructivo. Sky-Claw entonces:

1. **Preflight.** Bloquea ante Grass Cache Fixes, `PrecacheGrass.txt.txt`, falta de NGIO/SKSE/Address Library, juego abierto, INIs globales o un runtime no soportado. Si detecta Seasons, arma un plan estacional.
2. **Fase A sobre el overlay efectivo.** El conjunto esperado W se calcula como:
   W = {worldspaces con LAND→LTEX→GNAM que no tienen "No Grass", o lo tienen pero están en `ForceGrassWorlds` si GCH participa} − `ForceNoGrassWorlds` − `Skip-pregenerate` de NGIO.
3. **Clon.** No hereda ningún proveedor de `grass/`, ni siquiera la caché publicada, porque NGIO en NEW borraría a través de USVFS. El estado de GCH es el mismo que tendrá P. El mod de config lleva el `GrassControl.ini` con todas las claves conocidas y, por cada pasada estacional, `po3_SeasonsOfSkyrim.ini` con `Season Type=N`.
4. **Pasadas.** Una por cada estación con `Grass=true`, más la normal al final. Cada una con veredicto `completed_verified` y cobertura W. Las salidas estacionales salen del VFS antes de la pasada siguiente.
5. **Manifiesto y publicación.** Se publica en **un mod por perfil**, `SkyClaw - Grass Cache [P]`, con `grass/*.cgid`, `grass/*.{WIN,SPR,SUM,AUT}.cgid`, `SKSE/Plugins/GrassControl.ini` (`Use-grass-cache=True`, `Only-load-from-cache=True`) y `SKSE/Plugins/GrassCacheHelperNG.ini`. El último es una copia del efectivo en la que solo cambia `UsingGrassLOD`. La publicación usa journal y conserva la caché previa hasta el commit.
6. **Activación.** Es **una sola escritura** del `modlist.txt` que habilita el mod de caché, con la prioridad más alta, y GCH. La valida la política del embudo y después se verifica con `read_enabled_mods` y con los ganadores del overlay.
7. **Estado único.** `estado_grass` responde lo mismo a la GUI, al LLM y al Stage 9: `sin_cache`, `no_certificada`, `fresca`, `obsoleta(razones)`, `sombreada(capas)` o `consumidor_sin_cache`.
8. **Stage 9 (#1020).** Decide según la intención del preset (`DoGrass`, `DoSeasons`) y el backend. Después de verificar un output con Grass LOD, sincroniza `UsingGrassLOD=1` dentro del mod de caché, con journal.

## Camino inverso (qué exige cada capacidad)

Cada capacidad del estado final depende de la que viene en la línea siguiente:

- Que el Stage 9 diga "Grass LOD disponible"
- exige una caché fresca, visible y con estaciones completas;
- que exige un manifiesto con huella y cobertura W sobre el overlay;
- que exige una Fase A sobre el overlay **y** un clon cuyo `grass/` sea solo `overwrite`;
- que exige un preflight que bloquee los conflictos y un instalador que provea las versiones exactas;
- y todo eso solo es seguro si **nada en Sky-Claw puede dejar a GCH activo sin caché** (PR-A).

GCH es un consumidor **estricto**: sin `.cgid` no hay pasto. Por eso la cobertura sobre el overlay (PR-I) es obligatoria en v1 antes de cualquier activación, salvo que F0-E4 demuestre que existe un modo tolerante.

## Invariantes (propiedad del mecanismo → ancla)

- **I-1. Escritura de `modlist.txt`.** Toda escritura de `modlist.txt` hecha por Sky-Claw cruza el embudo de `MO2Controller`, y el embudo evalúa el estado **resultante** contra el invariante **estructural**: `GCH habilitado ⇒ mod de caché habilitado una vez, ganador (ningún mod de mayor prioridad provee `grass/` ni los INIs de consumo), certificado y con el manifiesto del certificado`. La **frescura** completa (plugins y claves de generación contra la huella) se exige al **activar** GCH (`grass_activacion`, con permiso del embudo), no en cada escritura: el embudo no recalcula la huella. Deshabilitar **GCH** siempre se permite; deshabilitar o quitar el **mod de caché**, o hacerle perder prioridad, dejando GCH habilitado es una transición que rompe o empeora el invariante y se rechaza. Si el perfil ya estaba en `consumidor_sin_cache` y la escritura toca un mod ajeno sin tocar GCH ni el mod de caché, se preserva el precedente de PR-A (decisión del propietario en PR-L). «Estaciones completas» queda como alcance de PR-S.
  - Ancla: un censo por AST de los métodos que llaman a `_write_modlist_atomic`, igual a un conjunto literal, con la política llamada antes de la escritura. Más un censo congelado de los módulos que llaman a `add/toggle/remove_mod_in_modlist`, con un escenario por superficie.
- **I-2. Overlay del clon.** El overlay de `grass/` del clon es exactamente `overwrite`. Ancla: una tabla congelada de tipos de proveedor (overwrite, mod, Data físico, BSA) y su veredicto.
- **I-3. Escritores de INI.** Todo escritor de `SKSE/Plugins/{GrassControl,GrassCacheHelperNG,po3_SeasonsOfSkyrim}.ini` pasa por el gate de sombra compartido, y el canary del broker atesta **cada** INI que inyecta. Ancla: un censo por AST de los escritores y de los INIs atestados (igualdad).
- **I-4. Lectura de la caché.** Toda pregunta sobre la caché usa el lector único del overlay, que no distingue mayúsculas. Ancla: un censo de los módulos que comparan el sufijo `.cgid` o arman la ruta `Grass`.
- **I-5. Superficies.** La GUI (panel propio, que invoca el dispatcher) y el LLM (`GestorDeTrabajosDeGrass`, que invoca el mismo dispatcher) alcanzan exactamente las mismas entradas de grass del dispatcher, y las mismas claves de estado. Ancla: igualdad literal, como en H-02 de LOOT.
- **I-6. Mypy.** Todo módulo nuevo de grass nace en el override estricto de mypy. Ancla: `sky_claw/**/*grass*.py` tiene que estar contenido en la lista de `pyproject.toml`.

## Secuencia de PRs

Un PR por paquete. Cada uno: TDD (RED → GREEN), tests en español, `ruff check` + `ruff format --check` + `mypy`, actualización de `docs/pending_ooda_status.md` y semáforo de cierre. **F0 no es un PR**: es evidencia de rig que alimenta los PRs.

| PR | Contenido | Write-Set principal | Salida |
|---|---|---|---|
| **A — Hotfix** | El embudo de `MO2Controller` rechaza toda transición que **habilite** un mod con `SKSE/Plugins/GrassCacheHelperNG.dll` (detección por contenido, sin distinguir mayúsculas). La rama `ngio` de `setup_tools` filtra GCH antes de `_activar_en_modlist`, informa `gch: instalado_inactivo` y advierte si ya está activo sin caché visible. No lo apaga por su cuenta | `sky_claw/local/mo2/grass_consumo.py` (nuevo, estricto), `mo2/vfs.py` (los 4 mutadores), `app/agent/tools/external_tools.py`, extraer `etapas_previas_lods.py:285-291` a una función compartida, `pyproject.toml`, `sky_claw/local/AGENTS.md` §2.8 | CI |
| **B — Lector del overlay** | `grass_overlay.py`: proveedores de `grass/` (overwrite y mods habilitados) sin distinguir mayúsculas; clasifica normal, estacional, `.dgid` y `.fail`. Migra `_tiene_cgid` y `grass_runtime_deps.py:100`. Una caché solo estacional no cuenta | `mo2/grass_overlay.py`, `validators/etapas_previas_lods.py`, `app/orchestrator/grass_runtime_deps.py` | CI (Linux con `Grass`/`grass`/`GRASS`) |
| **C — Preflight** | `grass_preflight.py` con un vocabulario cerrado de bloqueos: `grass_cache_fixes_presente`, `flag_alternativo_presente`, `ngio/skse/address_library_ausente`, `juego_en_ejecucion`, `ini_globales`, `runtime_no_soportado`, desde #1154 `plugin_activo_sin_proveedor` y, desde PR-D, `proveedor_grass_no_excluible` y `cache_fisico_en_data` (tabla I-2). Además clasifica `seasons_presente ⇒ plan_estacional`. Lo llaman `generate()` (antes del fence) y `analyze_prerequisites` | `local/tools/grass_preflight.py`, `grass_cache_service.py`, strategy `analyze_grass_prerequisites` | CI + smoke rig |
| **D — Clon sin proveedores** | Después de clonar, deshabilita en el clon todo proveedor de `grass/` (incluida la caché publicada y la que viene en otros mods) y re-verifica I-2. El estado de GCH en el clon es el mismo que tendrá P. Si participa GCH, se exige el lanzamiento por broker (cwd = raíz del juego) y un canary del log de GCH ("Generating precache") en el primer arranque | `grass_cache_service.py`, `mo2/grass_profile.py` | CI + rig (señuelo intacto) |
| **E — HOLD USVFS** | `preparar_arranque` deja de exigir `ack_usvfs_no_verificado` solo cuando hay evidencia I-2. PR separado con revisión adversarial e informe en `docs/validation/` | `grass_cache_safety.py`, strategy `generate_grass_cache` | **Rig obligatorio** |
| **F — Instalador** | NGIO con tag, asset y sha fijados (no `releases/latest`). GCH con selector puro: solo MAIN, excluye source/pdb/debug, `file_id` entero no booleano y exactamente un candidato; la ambigüedad aborta antes del HITL. Pin 1.0.3 con sha medido. `required_files` = dll + ini, el pdb no se exige. GCH en SE y AE, **instalado inactivo**. Censo por contenido para no duplicar mods instalados a mano. Se reescribe `test_ae_exige_grass_cache_helper` | `local/tools_installer.py` (exento de mypy: el selector va en un módulo estricto aparte), `external_tools.py`, `tests/test_tools_installer_ngio.py` | CI + rig (T1–T10 del autoinstalador) |
| **G — Contratos INI** | Tres piezas: (1) `grass_ini.py` lee y escribe `GrassControl.ini` por semántica, con todas las claves conocidas, conserva `Extend-grass-distance` y `DynDOLOD-Grass-Mode` efectivos, y extrae `_verify_overwrite_compatibility` a un gate de sombra compartido; (2) `gch_ini.py` **emula el parser de GCH** (distingue mayúsculas, corta `#` inline, valida que el valor pase `stoi`) y edita solo el token del valor, sin tocar el comentario; (3) lector de `po3_SeasonsOfSkyrim.ini` (`Season Type`, meses, `[Estación] Grass == "true"` exacto). El mod de config se arma en staging, sin `.bak` | `local/tools/grass_ini.py`, `local/tools/gch_ini.py`, `local/tools/seasons_ini.py`, `mo2/grass_profile.py` | CI + rig (N2) |
| **H — Manifiesto y W** | Esquema v1 cerrado. Huella: plugins y orden, `[Grass]` efectivo de los INIs, sha de las DLL de NGIO/GCH/Seasons, `GrassControl`/GCH/Seasons efectivos, alcance de W. Sha por cada `.cgid`. El `.pas` gana el flag "No Grass" (sin romper la sincronía de 4 campos). El veredicto usa W | `local/tools/grass_manifiesto.py`, `xedit/scripts/list_grass_worldspaces.pas`, `grass_analyzer.py`, `grass_cache_verdict.py` | CI |
| **I — Fase A bajo broker** | El xEdit de Fase A corre sobre el clon a través del broker VFS, para ver el overlay (F-03). Agranda la allowlist del broker | `vfs_broker`/`vfs_contracts`/`vfs_worker`, `grass_analyzer.py` | **Rig obligatorio** |
| **J — Refactor de publicación** | `bodyslide_publicacion` pasa a ser un `publicacion_de_mod` genérico, sin cambiar la conducta | `local/tools/bodyslide_publicacion.py` → módulo genérico | CI (anclas de bodyslide en verde) |
| **K — Publicación P4** | Staging en `.skyclaw/grass/` (nunca dentro de `mods/`), copia y verificación de sha, journal `PUBLISHING_ASIDE`→`PUBLISHED`, recuperación al arranque. `overwrite/Grass` se aparta solo después del commit y solo con los archivos del manifiesto; antes se revisa si otros perfiles la consumen. Locks `grass-cache` + `load-order`. **D2 (obligatoria tras F0-E6): comprobar que MO2 esté cerrado antes de escribir `modlist.txt` y verificar después.** Todavía no se expone en ninguna superficie | `local/tools/grass_publicacion.py`, `output_targets.py`, `rollback_reconciler.py`, strategy `publicar_grass_cache`, `tool_dispatcher.py`, `middleware.py` | CI + rig (matar a mitad de la publicación y recuperar; N3) |
| **L — Estado y activación** | `estado_grass` con vocabulario cerrado. La política por estado reemplaza la regla fija de PR-A. `aplicar_transicion` hace activar y desactivar en **una sola escritura** (mod de caché con prioridad máxima + GCH; para desactivar, se apaga GCH primero). La exención del clon va por un marcador con el `run_id` del fence, no por nombre. **D2 (obligatoria tras F0-E6): MO2 cerrado antes de escribir y verificación con `read_enabled_mods` después** | `mo2/grass_consumo.py`, `mo2/vfs.py`, `grass_publicacion.py` | CI + rig (pasto visible) |
| **S — Seasons, 4 pasadas** | Orquesta una pasada por estación con `Grass=true` y la normal al final. En el mod de config del clon, `po3_SeasonsOfSkyrim.ini` con `Season Type=N`, y el canary lo atesta. Las salidas se renombran y mueven a un staging fuera del VFS entre pasadas. Cobertura por estación, journal por pasada con reanudación, sets estacionales en el manifiesto. La política exige `GCH + Seasons ⇒ set completo por cada estación con Grass=true` | `local/tools/grass_estaciones.py`, `grass_cache_service.py`, `grass_profile.py`, `grass_manifiesto.py`, `grass_consumo.py`, contrato del canary | CI + rig (F0-E7 validó **solo invierno**; primavera, verano y otoño —archivos omitidos, cierre del juego y cobertura por log— se validan en el rig de este PR) |
| **M — Superficies (P5)** | GUI: panel propio que invoca las mismas entradas del dispatcher, no `RITUAL_TOOL_MAP`, porque ese mapa exige `exe_names`. LLM: un `GestorDeTrabajosDeGrass` que corre las mismas entradas del dispatcher (el LLM corta cada tool a 120 s, el patrón está en `synthesis_tools.py`) y expone `grass_status`. Se registran las categorías HITL modales y se falla cerrado en el modo telegram | `app/gui/...` (panel), `app/agent/tools/grass_tools.py`, `app/agent/tools/__init__.py`, `tool_dispatcher.py` | CI + rig de punta a punta |
| **N — Stage 9 (#1020)** | Una tabla congelada cruza la intención del preset (`DoGrass`, `DoSeasons`), el backend y el estado (obligatorio/recomendado/no aplica × disponible/faltante/obsoleto/no verificable). Con DynDOLOD standalone y `DoGrass=1`, el resultado es "no verificable". Después de verificar un output con Grass LOD, se sincroniza `UsingGrassLOD` en el mod de caché | `validators/etapas_previas_lods.py`, `dyndolod_service.py`, `gch_ini.py`, `grass_publicacion.py` | CI + rig |

**Dependencias:** A → {B, C, F, G}. Después, B → D → E. Por otro lado, B+G → H → I. J → K (que también necesita H). K → L → S. Por último, L+S → M y L+S → N.

## Trampas y edge cases (y dónde se atajan)

| # | Trampa | Mitigación | PR |
|---|---|---|---|
| 1 | GCH activo sin `.cgid` deja Skyrim sin pasto y sin error | Invariante de estado en el embudo (I-1) | A, L |
| 2 | Superficies hermanas: `setup_tools`, `toggle_mod`, `install_mod_from_archive`, ritual CS de la GUI, clon | Guard en el embudo, no por superficie, más el censo de callers | A |
| 3 | GCH instalado a mano con otro nombre de carpeta | Detección por contenido (DLL), sin distinguir mayúsculas | A, F |
| 4 | El clon hereda la caché publicada y NGIO en NEW la borra a través de USVFS | Clon sin proveedores (I-2) | D |
| 5 | GCH en modo juego durante la generación (flag `.txt.txt` o cwd distinto, F-08) deja la corrida vacía | Preflight rechaza el flag alternativo; con GCH se exige broker; canary del log de GCH | C, D |
| 6 | Fase A mira el `Data` físico: los worldspaces de mods quedan sin caché y, con GCH estricto, sin pasto | Fase A bajo broker antes de activar | I |
| 7 | La fórmula de W del documento está mal (ForceGrass no crea pasto; se ignoraba Skip) | Fórmula corregida y flag "No Grass" en el `.pas` | H |
| 8 | NGIO crea o reescribe `GrassControl.ini` en `overwrite` y tapa todo | Gate de sombra compartido, detección antes y después de cada corrida, todas las claves escritas | G |
| 9 | `IniEditor` no sirve para el INI de GCH (no distingue mayúsculas, absorbe y borra el comentario inline) | `gch_ini.py` emula el parser real | G |
| 10 | Un valor no numérico en el INI de GCH tira una excepción de `stoi` al cargar y probablemente cierra el juego (inferencia) | Validar el INI efectivo con las reglas de GCH antes de activar | G, L |
| 11 | `add_mod_to_modlist` agrega con la prioridad **más baja**: el INI override pierde contra el de GCH | `highest_priority` y verificación por ganadores del overlay | K, L |
| 12 | `toggle_mod` sobre un mod ausente responde "enabled" sin escribir nada | Activar con `add` + `read_enabled_mods` | L |
| 13 | `Grass` vs `grass` en el CI de Linux (el rig usa minúscula) | Lector del overlay sin distinguir mayúsculas; tests parametrizados | B |
| 14 | Una caché solo estacional pasa el guard del Stage 9 | Clasificación normal/estacional | B, N |
| 15 | `.WIN.cgid` no matchea `_WS_DE_ARTEFACTO` | Las estacionales se renombran en staging, después del veredicto | S |
| 16 | Una estación sin pasto en un worldspace ("completado sin artefactos") vs una corrida incompleta | Política de cobertura por estación con evidencia de progreso de NGIO (F0-E7) | S |
| 17 | Las salidas estacionales visibles en la pasada siguiente: NGIO en NEW borra todo `*.cgid` | Staging fuera del VFS entre pasadas | S |
| 18 | El mod de config del clon (`Season Type=N`, `Only-load-from-cache`) habilitado a mano en P | Detección por contenido del INI efectivo; marcador del clon | L, S |
| 19 | Un perfil del usuario que se llame `SkyClaw-GrassCache` | Exención por marcador, no por nombre | L |
| 20 | MO2 agrega toda carpeta nueva de `mods/` a todos los perfiles | Staging fuera de `mods/`; identidad por huella, no por nombre | K |
| 21 | MO2 abierto pisa `modlist.txt` (ADR 0017/0019) | Comprobar que MO2 esté cerrado antes de escribir y verificar después (D2 abajo) | K, L |
| 22 | Dos instancias de `MO2Controller` con locks separados | Mutaciones de grass bajo `load-order`; el lock cross-process general queda 🟡 declarado | K |
| 23 | Mover `overwrite/Grass` deja sin caché a otro perfil Q | Revisar antes qué perfiles la consumen | K |
| 24 | Volumen distinto o handles abiertos: el rename falla | Copia + sha, journal y nunca un mod a medias | J, K |
| 25 | Numeración de NGIO GitHub ≠ Nexus; `releases/latest` | Pin + sha; nombre de la DLL `NGIO-NG.dll` (GCH lo exige para detectar Extend) | F |
| 26 | Licencia: el INI y el C++ de upstream son material de Nexus | Fixtures sintéticos con los nombres de clave; solo hashes; los artefactos reales solo en el test vivo opt-in, desde una ruta local | todos |
| 27 | INIs locales del perfil vs globales (`LocalSettings`) e I-5 (GCH podría persistir a `SkyrimPrefs.ini`) | Preflight `ini_globales`; hash de los INIs de My Games antes y después (F0-E5) | C |
| 28 | El juego se actualiza por Steam y NGIO o GCH dejan de cargar | Runtime en la huella; el watchdog de P1; el estado pasa a "obsoleta" | H |
| 29 | `DynDOLOD-Grass-Mode` queda horneado en el LOD | Conservarlo y registrarlo en el manifiesto | G, N |
| 30 | Seasons sin el export `GetCurrentSeason` usa el modo por meses | El lector de `po3` modela los meses y `Season Type` | G, S |
| 31 | DynDOLOD standalone lee el `Data` físico | Grass LOD = "no verificable" | N |
| 32 | `ngio_mods` falta en `_load_defaults()` | No usarlo como identidad; usar `getattr` | A |
| 33 | MAX_PATH con nombres de perfil largos | Tope de largo en el nombre del mod | K |

## F0 — Contrato real en el rig `G:\SkyClaw_R0_Rig_G` (después de aprobar)

- **Preparación.**
  - Snapshot con hash de `modlist.txt`, `plugins.txt` y los INIs del perfil y de My Games.
  - Mods nuevos en el MO2 del rig: `GCH-NG 1.0.3` y `NGIO-NG 2.3.1 (Nexus)`, extraídos de los 7z (sha registrado). Se habilitan **solo** en `NGIO_Descartable` o en un clon.
  - Lanzar con `Start-Process` desde PowerShell (trampa del Job de Bash), con `SKYCLAW_ISOLATED=1` donde se construya `AppContext`.
  - Evidencia en `G:\Tests_Agentes\claude\grass-cache-f0\`. Los logs de SKSE se copian apenas termina cada corrida.
- **Experimentos** (las pruebas visuales las hace Facundo; son simples):
  - **E1.** GCH activo sin caché: ¿pasto invisible? Log "Using precache".
  - **E2.** NGIO 2.3.1 vs 1.0.17: ¿crea o reescribe `GrassControl.ini` (N2)? ¿El log dice "Grass Cache Helper NG detected"? ¿Qué hook cede (N5)?
  - **E3.** Generación con GCH activo en el clon por broker: "Generating precache" en el log, y WhiterunWorld incluido.
  - **E4.** ¿Hay modo tolerante? Con GCH `SetGrassLoadCreate=0`, más `bAllowCreateGrass=1` y `bAllowLoadGrass=1`: ¿aparece pasto en las celdas sin caché? Y N1 con NGIO `Only-load-from-cache=False`.
  - **E5.** ¿GCH persiste settings en `SkyrimPrefs.ini`? Hash antes y después, abriendo y cerrando el menú de opciones (I-5/N6).
  - **E6.** ¿USVFS monta un mod nuevo sin refrescar MO2 (N3)?
  - **E7.** Seasons. **Requiere que Facundo baje Seasons of Skyrim** y sus datos de estación: una pasada forzada a WIN. ¿NGIO escribe `.cgid` para celdas sin pasto? ¿Deja progreso por worldspace?
- **Salida.** Informe con hashes. Cada N queda verificado o refutado, y los PRs se ajustan en consecuencia. El informe se commitea en `docs/validation/` junto con este diseño, en un PR de documentación.

## Decisiones que quedan para cada PR

No bloquean el arranque:

- **D2** (PR-K/L): para escribir el `modlist.txt` del perfil real, comprobar que MO2 esté cerrado y verificar después. Es la recomendación, frente al precedente de diff de solo lectura de ADR 0019 §2.3.
- **D3** (PR-C): con `LocalSettings=false`, HOLD (recomendado) o snapshot y restauración de los INIs globales.
- **D6** (PR-F): ¿adoptar NGIO y Address Library que el usuario ya instaló a mano con otro nombre?
- **Nombre del mod por perfil** (PR-K).

## Verificación

- **Por PR:**
  - `.venv/Scripts/python -m pytest --basetemp=G:/Tests_Agentes/claude/grass-cache/pytest`, más los tests nuevos y las anclas;
  - `ruff check sky_claw/ scripts/ tests/` y `ruff format --check sky_claw/ scripts/ tests/`;
  - `mypy sky_claw/ scripts/`, verificando que cada módulo nuevo esté en el override estricto.
- **Mutación de invariantes.** Los tests tienen que fallar si se quita el guard del embudo, si se acepta cualquier DLL, si se omite la cobertura W donde siga siendo exigible (modo estricto; en modo tolerante es calidad de la caché, ver «Actualización tras F0»), si se publica antes del veredicto o si el clon hereda proveedores.
- **Rig de punta a punta** (antes de declarar soporte):
  1. Instalar: GCH queda inactivo y el pasto vanilla sigue visible.
  2. Generar las 4 estaciones más la normal.
  3. Publicar y activar.
  4. Reiniciar Skyrim: hay pasto, y cambia con la estación.
  5. Fallo inducido a mitad de la publicación: recuperación sin perder la caché previa.
  6. TexGen/DynDOLOD con y sin Grass LOD.
- **CI verde no reemplaza la prueba en el juego.** No se declara soporte de runtimes que no se ensayaron (VR fuera).

## Fuera de alcance

- Skyrim VR (el enum no lo modela).
- Faster NGIO.
- Redistribuir binarios.
- Cachés importadas sin manifiesto: se tratan como "no_certificada" y nunca se activan automáticamente.

## Al aprobar

1. Guardar en memoria las decisiones del 06/12 y los hechos upstream verificados.
2. **PR-A (hotfix)** en la rama de este worktree (`claude/grass-cache-skyclaw-10aab3`), con TDD, PR abierto y revisión.
3. **F0 en el rig**, con Facundo para las observaciones visuales. Pedirle que baje Seasons of Skyrim para E7.
4. PR de documentación: este diseño más el informe F0.
5. Seguir con B, C, F y G (independientes entre sí), uno por vez o en sesiones separadas, según lo que decida el propietario.
