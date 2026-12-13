# Preregistro — Rig real de ganadores de BodySlide (4c) bajo MO2/USVFS

**Estado:** SELLADO (`PREREGISTRO.md.sha256` calculado tras seco limpio; código base `origin/main` `a1b904ca22b3e26ce3b92e20e52146277535f1af`)  
**Fecha de redacción:** 2026-12-12  
**Rama / Worktree de documentación:** `docs/bodyslide-rig-4c` (`.worktrees/bodyslide-rig-4c`)  
**Brief de referencia:** `docs/design/specs/2026-12-09-bodyslide-pr4c-brief.md` (D-N1 a D-N7 y §5)  
**Antecedente de método:** `docs/validation/2026-12-06_bodyslide_rig_n1/PREREGISTRO.md` y `ADDENDUM_2026-12-09.md`

---

## 1. Objetivo e hipótesis

Medir extremo a extremo el comportamiento de la resolución de conflictos de salida por clave (`bodyslide_ganadores`, `BuildSelection.xml` sembrado y veredicto D-N6) contra **BodySlide 6.2.0 real**, **CBBE 2.0.3 real** y **Mod Organizer 2 / USVFS real** en `G:\SkyClaw_Rigs\BodySlide_Rig`, sin modificar el código productivo bajo prueba salvo la activación en memoria de la barrera `_CONTENCION_BODYSLIDE_VERIFICADA` dentro del arnés de medición.

Hechos verificados en la base fija del rig antes del sellado:
- En el perfil clonado **`4C`** (clon exacto de `PR2` sin tocar `PR2`: `Sky-Claw BodySlide Output`, `BodySlide and Outfit Studio`, `CBBE`, `Sky-Claw BodySlide Scratch`), el grupo **`CBBE`** declara **13 outfits**, **14 salidas `.nif`** bajo `meshes/actors/character/character assets/` (`femalebody_{0,1}.nif`, `femalefeet_{0,1}.nif`, `femalehands_{0,1}.nif`, `femalehandsargonian_{0,1}.nif`, `1stpersonfemalebody_{0,1}.nif`, `1stpersonfemalehands_{0,1}.nif`, `1stpersonfemalehandsargonian_{0,1}.nif`) y exactamente **1 clave en conflicto** (`choques_sin_clave_comun == []`):
  - **Clave:** `meshes\actors\character\character assets\femalebody`
  - **7 candidatos en orden en `CBBE.osp`:** `CBBE Body` (índice 0), `CBBE Body Physics` (1), `CBBE Body Special` (2), `CBBE NeverNude` (6), `CBBE NeverNude Physics` (7), `CBBE Underwear` (8), `CBBE Underwear Physics` (9).
- El archivo `BuildSelection.xml` base instalado en `mods\BodySlide and Outfit Studio\CalienteTools\BodySlide\BuildSelection.xml` (179 B, SHA-256 `83be048a...`) ya declara `<OutputChoice path="meshes\actors\character\character assets\femalebody" choice="CBBE Body"/>`, coincidiendo además con el **índice 0 (`CBBE Body`)** que BodySlide tomaría por defecto sin selección sembrada.
- El archivo `BodySlide.xml` base tiene `<SelectedPreset></SelectedPreset>` vacío; el preset elegido **`CBBE Curvy`** existe una sola vez en `SliderPresets\CBBE.xml` con `<Group name="CBBE"/>`.

Elecciones experimentales cerradas para que ningún PASS ocurra por casualidad:
- **Ganador elegido (`4C-1`):** **`CBBE NeverNude`** (índice 6 en `CBBE.osp`, `SourceFile = CBBE NeverNude.nif` con formas `Bra` y `Panty`). Difiere tanto del primero del `.osp` (`CBBE Body`) como del `choice="CBBE Body"` ya presente en el `BuildSelection.xml` base del rig: si la siembra fallara o BodySlide ignorara el `BuildSelection.xml` sembrado, seleccionaría `CBBE Body` y el veredicto fallaría.
- **Ganador obsoleto/inválido elegido (`4C-I-1`):** **`CBBE Feet`** para la clave `meshes\actors\character\character assets\femalebody`. Es un outfit real del mismo grupo `CBBE`, pero su `<OutputFile>` es `femalefeet`, no `femalebody`: prueba que la precondición valida que el ganador siga escribiendo **esa salida en conflicto**, no apenas que exista en el catálogo.

Hipótesis a confirmar o refutar:
1. **Sin ganadores guardados (`4C-X-1`):** `BodySlidePipelineService.ejecutar` detecta el choque de `femalebody` antes del spawn y devuelve `EstadoBodySlide.CONFLICT_IN_GROUP` sin invocar `BodySlideRunner.run_batch` ni lanzar procesos.
2. **Con ganador elegido no por defecto (`4C-1`):** `BodySlidePipelineService` construye `PlanDeSeleccion` y `ManifiestoArtefactos`, `BodySlideRunner` siembra `BuildSelection.xml` con `choice="CBBE NeverNude"`, BodySlide 6.2.0 bajo MO2/USVFS aplica esa selección escribiendo las 14 `.nif` en `Sky-Claw BodySlide Output\meshes\actors\character\character assets\` (con `.skyclaw\bodyslide_ownership.json`) —portando `femalebody_0.nif` y `femalebody_1.nif` exactamente las formas `CBBE`, `Bra` y `Panty` (`BSTriShape`) que `CBBE Body` no tiene— y registrando en `Log_BS.txt` la marca `"applied saved BuildSelection"` con `'CBBE NeverNude'` (`skipped 6 conflicting choice(s)`), el servicio publica y devuelve `EstadoBodySlide.PUBLISHED`.
3. **Con ganador guardado que ya no escribe esa salida (`4C-I-1`):** `BodySlidePipelineService.ejecutar` frena antes del spawn con `EstadoBodySlide.PRECONDITION_FAILED` (`GANADOR_INVALIDO`), 0 spawns.
4. **Integridad transversal:** En las tres corridas, `Config.xml` y `BuildSelection.xml` regresan byte a byte a su SHA-256 original tras terminar (sin journals pendientes), y todas las capas de MO2 y archivos base permanecen intactos.

---

## 2. Decisiones del propietario aprobadas (2026-12-12)

Decisiones fijadas antes de iniciar seco y sello:

1. **D1 — `.exe` nuevo con reversión verificada del puente:**
   - Compilar `SkyClawApp.exe` desde `origin/main` vigente (`a1b904ca22b3e26ce3b92e20e52146277535f1af`) en `G:\Tests_Agentes\claude\bodyslide-rig-4c` usando la receta controlada de CI (`scripts/build_controlado.py`: `--prepare-venv`, `pyinstaller sky_claw.spec --clean`, `--sanitize-toc`, `inventario_ejecutable.py`, `reconciliar_sbom.py`, `--verify-report`).
   - Instalar el binario en una carpeta nueva `G:\SkyClaw_Rigs\BodySlide_Rig\exe_<sha8>` y registrar el puente (`--mode install-vfs-bridge`), conservando `exe_127e505d` intacto.
   - **Cierre obligatorio:** conservar la carpeta `exe_<sha8>` nueva en el rig, revertir `mo2\plugins\skyclaw_bridge\bridge_config.json` (y su descriptor) a `exe_127e505d`, y verificar esa reversión en §9.

2. **D2 — Perfil de MO2 clonado `4C` (`PR2` sin tocar):**
   - Clonar `mo2\profiles\PR2` a **`4C`** (`mo2\profiles\4C`) sin modificar `PR2`. Usar **`4C`** en la serie y en la prueba de la GUI (§12).
   - Tomar copia previa de `mo2\ModOrganizer.ini` y `mo2\profiles\` (con `4C`, `N1`, `PR2`) en `G:\SkyClaw_Rigs\BodySlide_Rig\mo2_metadatos_4c` (sin tocar `mo2_metadatos_4_6`) para restaurar al cierre y comprobar que `PR2` quedó intacto byte a byte.

3. **D3 — Reutilización mínima del arnés de N1 (aprobada):**
   - Copiar y adaptar el arnés de N1 (`harness.py` / `orquestador.py` / `serie.py` / `cerrar_serie.py`) en `G:\Tests_Agentes\claude\bodyslide-rig-4c\harness\` agregando únicamente:
     - parámetro `ganadores=` por escenario en `BodySlidePipelineService`;
     - registro en `EspiaRunBatch` y artefactos de `seleccion` (`PlanDeSeleccion`), `manifest.ganadores`, `manifest.build_selection_sha256`, `veredicto`, líneas de `Log_BS.txt` con `applied saved BuildSelection`, SHA-256 pre/durante(vía runner)/post de `BuildSelection.xml` además de `Config.xml`, e inspección de formas de `femalebody_0.nif` y `femalebody_1.nif` con `sky_claw.local.assets.nif_materiales.leer_materiales_de_archivo`.
   - Mantener `_CONTENCION_BODYSLIDE_VERIFICADA = False` en el repo (levantada solo en memoria dentro del arnés junto con la identidad sintética de máquina `MAQUINA` requerida bajo `SKYCLAW_ISOLATED=1`, igual que `sellar_fixtures` en N1).

4. **D4 — Ganador, preset y ganador inválido (aprobada):**
   - Grupo **`CBBE`**, preset **`CBBE Curvy`**, ganador **`CBBE NeverNude`** en `4C-1` y ganador inválido **`CBBE Feet`** en `4C-I-1`.
   - *(Contingencia previa al sello: si el seco mostrara alguna anomalía al usar `CBBE NeverNude` —o si no apareciera `Bra`/`Panty`—, decidir antes del sello y avisar al propietario antes de sellar; suplente no por defecto previsto: **`CBBE Body Special`**.)*

5. **D5 — Comprobación manual corta del selector de la GUI (§12, aprobada para el cierre):**
   - Ejecutarla **al final de la serie sellada** usando el perfil **`4C`**, un `HOME` temporal aislado en `G:\Tests_Agentes\claude\bodyslide-rig-4c\gui_check_home` con `SKYCLAW_ISOLATED=1` y `_CONTENCION_BODYSLIDE_VERIFICADA = False` intacto en el repo, guiando al propietario paso a paso, de a una observación visual.

---

## 3. Base fija (sellada)

| Pieza | Valor base fijado al sellar |
|---|---|
| `origin/main` (código bajo prueba) | `a1b904ca22b3e26ce3b92e20e52146277535f1af` (`bodyslide_service.py` SHA-256 `aa5229766ee4f5b2ecb739ced8f2fd860b2567d03154b3e58e395a2c17757fbb`, `_CONTENCION_BODYSLIDE_VERIFICADA = False`) |
| Rama del preregistro | `docs/bodyslide-rig-4c` |
| Ejecutable congelado (`SkyClawApp.exe`) | `G:\SkyClaw_Rigs\BodySlide_Rig\exe_a1b904ca\SkyClawApp.exe` (`56,651,691` B, SHA-256 `602d1919d9dbbfb46d74232b2625c21e2be2768c871ae65e55df9f88857e76ff`; evidencia en `G:\Tests_Agentes\claude\bodyslide-rig-4c\build-evidence\build_manifest.json`, `certifiable=True`) |
| Instancia MO2 / puente durante serie (`bridge_config.json`) | `G:\SkyClaw_Rigs\BodySlide_Rig\mo2` / SHA-256 `215bcf97896adf662adb7184bdfa7291e9e8fab3d1b2b688f131ea1dbdb73eda` (`bundle_digest` `40023718f8b95b62a4d224f68399422c52c50dc3ffb822dbccefbc92b1b742eb`, `worker_executable` `exe_a1b904ca\SkyClawApp.exe`) |
| Puente base previo (objetivo de reversión §9) | `G:\SkyClaw_Rigs\BodySlide_Rig\exe_127e505d\SkyClawApp.exe` / `bridge_config.json` SHA-256 `43c589f948658f406504f7b3798e5d6a5df83456d235e2cbd70921ef6e702e17` |
| Perfil MO2 activo de la serie y GUI (`4C`, clon de `PR2`) | `4C` (`modlist.txt` `d61730ca6bff468a24f19f1694fe57e8f6ea0162f4a2b3950c5733d84ac82d44`; `runtime_4c\ModOrganizer.ini` `65705025714b495cb40d2cfa17508f0a7c6361c687fb16946685f9bf1402f0ac`) |
| Perfil `PR2` (intacto sin tocar) | `modlist.txt` `8d31cfe2ae172f7bf6c54aeac19b1c02f6bcc1e595e4249843aa91957448930f` (10 archivos base verificados antes y después) |
| `ModOrganizer.ini` original (`N1`, objetivo de restauración §9) | `8eee6294ee0801d457d82d87e98a7f5f33d3247dff5f80201eac9e6d1da73f0a` |
| `BodySlide.exe` (BodySlide 6.2.0) | `G:\SkyClaw_Rigs\BodySlide_Rig\mo2\mods\BodySlide and Outfit Studio\CalienteTools\BodySlide\BodySlide.exe` (`30,325,760` B, SHA-256 `356a6b79de9efe5ecbf5cad136193dd1f29ef21e5b7976f7981c889139445a3a`) |
| `Config.xml` base | `6,029` B, SHA-256 `decc27d42134e45af8172bb1ef9c7aadcd57f1483be46468a6fd97f7bbf0aa15` |
| `BuildSelection.xml` base | `179` B, SHA-256 `83be048a904f80c70cb344aa7d7d325f1a8cf1a1b7973d74e006950f8c9b45f0` (`choice="CBBE Body"`) |
| `BodySlide.xml` base | `726` B, SHA-256 `882f4ccabbc4dec2937ff68364901931d28654de3395d0ed4659f7e02c4d666b` (`<SelectedPreset></SelectedPreset>`) |
| `CBBE` (mod CBBE 2.0.3) | `G:\SkyClaw_Rigs\BodySlide_Rig\mo2\mods\CBBE` (`83` archivos, árbol `20bceb07dc4d75faf41f1e84e9f22aa89bc40adafcff7de5abca68cd40171c88`; `CBBE.osp` `80573ccbc04f99d7afa2e441f02857cdb9248f1f9445cab538bdb4f781ec9ba2`; `SliderGroups\CBBE.xml` `1636854aaecbc0d7ba80a687807e6095021b8bd2eac39c4cb2d31befd04613c4`; `SliderPresets\CBBE.xml` `4b6015cd19d349a462bc5dc820f7c642d9ca8b4745328ddd35201cf4a5e7f937`) |
| Arnés de medición 4c (`harness/`) | Global `959d7e84fa16995d1cf37722fc976e8a92b3ae331f7d5cfac21f4d72e29e700a` (`harness.py` `7792231431a78e6ff52317ef147d8f5b9a6e5f15300b482dd0935b97350c91e7`; `seco_4c.py` `453e4abfbe84de94578e373ba06522e6280c33490b1aaffb5f53aaf408153de4`) |
| Respaldo metadatos MO2 (`mo2_metadatos_4c`) | `G:\SkyClaw_Rigs\BodySlide_Rig\mo2_metadatos_4c\` (`53` archivos incluyendo `ModOrganizer.ini` original `N1`, `profiles/`, `runtime_4c/` y `bridge_config_exe_127e505d.json`; `mo2_metadatos_4_6` intacto) |

---

## 4. Preparación

Reglas de ejecución válidas para seco y serie:
1. **`SKYCLAW_ISOLATED=1` siempre** en todo subproceso Python o ejecutable lanzado por el arnés.
2. **`PYTHONUTF8` sin definir (`sys.flags.utf8_mode == 0`) siempre:** si `PYTHONUTF8` está definido en el entorno padre, **la corrida es INVALIDA** (§8.11). *Antecedente del primer seco:* con `PYTHONUTF8=1` heredado del shell en Windows en español (`chcp 850`), `_get_current_logon_sid()` (`sky_claw/app/security/file_permissions.py:261-273`, bug preexistente fuera del alcance de 4c documentado en `tests/test_rev02_package_d_r2_f05.py`) ejecuta `whoami /groups` con `text=True`, falla con `UnicodeDecodeError` (`0xe0`), deja `result.stdout = None` y rompe en `EXECUTION_ERROR` antes de evaluar conflictos. La evidencia de ese fallo queda conservada en `G:\Tests_Agentes\claude\bodyslide-rig-4c\seco_con_pythonutf8_1` y se detalla en `SECO.md`.
3. **Nada en `C:`:** `TEMP`, `TMP`, `TMPDIR`, `HOME`, `USERPROFILE`, `APPDATA`, `LOCALAPPDATA`, staging, journals, logs y outputs de corrida apuntan dentro de `G:\Tests_Agentes\claude\bodyslide-rig-4c` o `G:\SkyClaw_Rigs\BodySlide_Rig\home`.
4. **Respaldo de metadatos MO2 (§4.6 de N1 ADDENDUM):** copia de `ModOrganizer.ini` original (`N1`), `profiles/` (`4C`, `N1`, `PR2`), `runtime_4c/` estabilizado y `bridge_config_exe_127e505d.json` en `G:\SkyClaw_Rigs\BodySlide_Rig\mo2_metadatos_4c\`.
5. **Precondición de cada corrida (`4C-X-1`, `4C-1`, `4C-I-1`):**
   - No hay instancias activas de `ModOrganizer.exe`, `BodySlide.exe` ni `SkyClawApp.exe --vfs-worker` propias de corridas anteriores; nunca cerrar procesos ajenos al rig.
   - `mods\Sky-Claw BodySlide Output`, `mods\Sky-Claw BodySlide Scratch` y `mo2\overwrite` están vacíos (0 archivos).
   - `Config.xml`, `BuildSelection.xml` y `BodySlide.xml` tienen sus SHA-256 base (`decc27d4...`, `83be048a...`, `882f4cc...`).
   - El almacén de journals del arnés (`G:\Tests_Agentes\claude\bodyslide-rig-4c\state\j`) está vacío (`pendientes() == []`).
   - Captura previa (`antes.json`) de inventario y hashes antes de invocar `BodySlidePipelineService.ejecutar(...)`.

---

## 5. Criterios de PASS / FAIL

| ID | Entrada al servicio (`group`, `preset`, `build_morphs`, `ganadores`) | Criterios obligatorios de **PASS** | Cualquier condición de **FAIL** |
|---|---|---|---|
| **`4C-X-1`** *(sin ganadores)* | `group="CBBE"`, `preset="CBBE Curvy"`, `build_morphs=False`, `ganadores=lambda: {}` | 1. `resultado.estado == EstadoBodySlide.CONFLICT_IN_GROUP` y `payload["success"] is False`.<br>2. `payload["message"]` nombra la clave/salida en conflicto y sus candidatos.<br>3. `EspiaRunBatch.llamadas == 0` (0 lanzamientos de `BodySlide.exe` ni `--vfs-worker`).<br>4. 0 archivos creados en `Sky-Claw BodySlide Output`, `Scratch`, `overwrite` ni `Log_BS.txt`.<br>5. `Config.xml`, `BuildSelection.xml` y `BodySlide.xml` con SHA-256 idéntico byte a byte; 0 journals pendientes; capas MO2 intactas. | Otro `EstadoBodySlide`; `llamadas > 0`; aparición de procesos o archivos; mutación de `Config.xml`, `BuildSelection.xml`, `BodySlide.xml` o capas; journal pendiente. |
| **`4C-1`** *(ganador elegido)* | `group="CBBE"`, `preset="CBBE Curvy"`, `build_morphs=False`, `ganadores=lambda: {"CBBE": {"meshes\\actors\\character\\character assets\\femalebody": "CBBE NeverNude"}}` | 1. `resultado.estado == EstadoBodySlide.PUBLISHED` y `payload["success"] is True`.<br>2. `EspiaRunBatch.llamadas == 1`; `PlanDeSeleccion.ganadores == {"meshes\\actors\\character\\character assets\\femalebody": "CBBE NeverNude"}`; `manifiesto.ganadores == (("meshes\\actors\\character\\character assets\\femalebody", "CBBE NeverNude"),)`.<br>3. `manifiesto.build_selection_sha256` coincide con el SHA-256 de `componer_build_selection(...)` sembrando `choice="CBBE NeverNude"` (`d9d041982af1126739ad1b4fd0b30c2bceef7ecd55bc258f60d9a70dc06c1595`) y difiere de `83be048a...` (`choice="CBBE Body"`).<br>4. `Log_BS.txt` capturado antes de limpieza contiene la línea atribuible exacta `Command-line build applied saved BuildSelection for output 'meshes\actors\character\character assets\femalebody': selected 'CBBE NeverNude', skipped 6 conflicting choice(s).` (y `selecciones_aplicadas_de(...)` entrega esa tupla única con `veredicto.estado == "SUCCESS"`).<br>5. Las **14 `.nif` esperadas** de `CBBE` existen y no están vacías en **`Sky-Claw BodySlide Output\meshes\actors\character\character assets\`** junto con **`.skyclaw\bodyslide_ownership.json`**, y `nif_materiales.leer_materiales_de_archivo` confirma que **`femalebody_0.nif` y `femalebody_1.nif`** contienen exactamente las formas **`CBBE`**, **`Bra`** y **`Panty`** (`BSTriShape`, confirmadas en el seco; `CBBE Body` solo posee `CBBE`).<br>6. Tras finalizar la corrida, `Config.xml` (`decc27d4...`), `BuildSelection.xml` (`83be048a...`) y `BodySlide.xml` (`882f4cc...`) vuelven **byte a byte** a su hash inicial; 0 journals pendientes; `Scratch` vacío; `CBBE` y `BodySlide and Outfit Studio` sin archivos ajenos o huérfanos tras captura/limpieza; `PR2` intacto; 0 procesos vivos del rig. | Cualquier estado distinto de `PUBLISHED`; `Log_BS.txt` ausente, no atribuible o eligiendo `CBBE Body` u otro outfit; faltante o exceso de `.nif` o ausencia de `.skyclaw\bodyslide_ownership.json` en `Sky-Claw BodySlide Output`; `femalebody_0.nif` o `femalebody_1.nif` sin las tres formas `CBBE`, `Bra`, `Panty`; fallo en veredicto; `Config.xml` o `BuildSelection.xml` distinto byte a byte tras el retorno; journal pendiente; contaminación fuera del mod de salida. |
| **`4C-I-1`** *(ganador obsoleto)* | `group="CBBE"`, `preset="CBBE Curvy"`, `build_morphs=False`, `ganadores=lambda: {"CBBE": {"meshes\\actors\\character\\character assets\\femalebody": "CBBE Feet"}}` | 1. `resultado.estado == EstadoBodySlide.PRECONDITION_FAILED` y `payload["success"] is False`.<br>2. `"GANADOR_INVALIDO"` presente en `payload["message"]`, nombrando la clave afectada.<br>3. `EspiaRunBatch.llamadas == 0` (0 lanzamientos de `BodySlide.exe` ni `--vfs-worker`).<br>4. 0 archivos creados en `Sky-Claw BodySlide Output`, `Scratch` ni `overwrite`.<br>5. `Config.xml`, `BuildSelection.xml` y `BodySlide.xml` idénticos byte a byte; 0 journals pendientes; capas MO2 intactas. | Otro estado; lanzamiento efectivo de BodySlide; mutación de XMLs o mods; journal pendiente. |

**Regla global del resultado:**
- **PASS total:** las 3 corridas cumplen todos sus criterios sin ninguna condición de corrida inválida (§8).
- **FAIL:** si al menos una corrida incumple cualquier criterio, se registra explícitamente como FAIL en `RESULTADOS.md`; **prohibido alterar criterios, pesos o ganadores después del sello**.

---

## 6. Plan de seco (previo al sello)

Antes de sellar `PREREGISTRO.md.sha256` y ejecutar la serie definitiva, se ejecuta un **seco completo** documentado en `SECO.md` que verifique en orden:
1. **Build controlado e instalación de puente:** compilar `SkyClawApp.exe` desde `origin/main` en `G:\Tests_Agentes\claude\bodyslide-rig-4c\build`, pasar todos los checks de `scripts/build_controlado.py`, instalar en `exe_<sha8>` y registrar `install-vfs-bridge` en el rig.
2. **Lectura del catálogo real CBBE 2.0.3 vía `salidas_vigentes_de_grupo(..., "CBBE")`:** confirmar desde el perfil clonado **`4C`** (`PR2` sin tocar) las 14 rutas `.nif`, el conflicto único `meshes\actors\character\character assets\femalebody` con 7 candidatos y `choques_sin_clave_comun == []`.
3. **Verificación de composición de `BuildSelection.xml` + ensayo de un disparo (`4C-X-1` → `4C-1` → `4C-I-1`):** confirmar que:
   - `4C-X-1` devuelve `CONFLICT_IN_GROUP` en <5 s sin abrir MO2/BodySlide;
   - en `4C-1`, BodySlide 6.2.0 bajo USVFS produce exactamente `"applied saved BuildSelection ... selected 'CBBE NeverNude'"`, genera las 14 `.nif`, confirma mediante `nif_materiales.leer_materiales_de_archivo` cuáles formas propias (`Bra` y/o `Panty`) aparecen en `femalebody_0.nif` y `femalebody_1.nif` para fijar el criterio exacto antes del sello, y `TransaccionDeConfig` devuelve `Config.xml` y `BuildSelection.xml` byte a byte a sus SHA-256 base;
   - `4C-I-1` devuelve `PRECONDITION_FAILED` con `GANADOR_INVALIDO` sin spawn.
4. **Restauración tras seco (§9)** y verificación de `pendientes() == []`, capas limpias, `PR2` intacto, reversión probada de `bridge_config.json` hacia `exe_127e505d` y retorno de `ModOrganizer.ini` + `profiles/`. *(Nota: D5 GUI manual queda reservado para después de completar la serie sellada.)*

---

## 7. Orden de corridas de la serie sellada

Con `BodySlide_Rig` restaurado al estado base entre corridas (incluyendo limpieza verificada de `Sky-Claw BodySlide Output` para que `4C-I-1` arranque también con capa de salida vacía):
1. **`4C-X-1`** — grupo `CBBE` sin ganadores guardados (`CONFLICT_IN_GROUP`, 0 spawns) → captura y verificación de restauración.
2. **`4C-1`** — grupo `CBBE` con ganador `CBBE NeverNude` + preset `CBBE Curvy` (`PUBLISHED`, 1 spawn, log `"applied saved BuildSelection"`, 14 `.nif`, `Config.xml` y `BuildSelection.xml` byte a byte) → captura, inventario y limpieza controlada de `Sky-Claw BodySlide Output` / `overwrite`.
3. **`4C-I-1`** — grupo `CBBE` con ganador obsoleto `CBBE Feet` (`PRECONDITION_FAILED` / `GANADOR_INVALIDO`, 0 spawns) → captura, verificación y restauración final (§9).

*(No reordenar tras sellar.)*

---

## 8. Criterios de corrida inválida

Una corrida se declara **INVALIDA** (no PASS ni FAIL silencioso; requiere diagnóstico y repetición tras restaurar) si ocurre cualquiera de los siguientes hechos:
1. `SKYCLAW_ISOLATED` no estuvo en `"1"` en el proceso conductor o en sus hijos.
2. Cualquier archivo temporal, log, cache o config de la corrida se escribió bajo `C:`.
3. Intervención manual no prevista o cierre/interferencia de procesos durante la corrida.
4. El rig no partía en estado limpio según §4 (Output/Scratch/overwrite con residuos, XML base alterado, journal pendiente o proceso MO2/BodySlide previo huérfano).
5. Falla de lanzamiento atribuible al arranque frío de MO2/USVFS ajena a la lógica de 4c (p. ej. falta de ventana UI lista de MO2 antes del launch o desconexión de pipe sin lanzar el worker).
6. Timeout externo o interrupción de energía/sistema que corte el arnés a mitad de transacción sin completar captura.
7. Se detecta que `_CONTENCION_BODYSLIDE_VERIFICADA` fue cambiada en disco en el repo en lugar de en memoria.
8. El archivo `PREREGISTRO.md` cambió después de calcular `PREREGISTRO.md.sha256`.
9. El `.exe` ejecutado por el bridge no coincide por SHA-256 con el compilado y declarado en §3.
10. El log `Log_BS.txt` no es atribuible inequívocamente a la corrida en curso.
11. **`PYTHONUTF8` está definido en el entorno o `sys.flags.utf8_mode != 0`.**

---

## 9. Restauración

Checklist obligatorio al terminar la serie (y entre seco y serie):
- [ ] `Config.xml` SHA-256 == `decc27d42134e45af8172bb1ef9c7aadcd57f1483be46468a6fd97f7bbf0aa15` (`6,029` B).
- [ ] `BuildSelection.xml` SHA-256 == `83be048a904f80c70cb344aa7d7d325f1a8cf1a1b7973d74e006950f8c9b45f0` (`179` B).
- [ ] `BodySlide.xml` SHA-256 == `882f4ccabbc4dec2937ff68364901931d28654de3395d0ed4659f7e02c4d666b` (`726` B).
- [ ] `Sky-Claw BodySlide Output`, `Sky-Claw BodySlide Scratch` y `mo2\overwrite` vacíos (`0` archivos).
- [ ] `mo2\mods\CBBE` y `mo2\mods\BodySlide and Outfit Studio` sin archivos nuevos ni huérfanos (p. ej. sin `Log_BS.txt` residual).
- [ ] `mo2\ModOrganizer.ini` vuelve exactamente a su estado original (`8eee6294ee0801d457d82d87e98a7f5f33d3247dff5f80201eac9e6d1da73f0a`, perfil **`N1`**).
- [ ] El perfil **`4C`** se conserva y **`PR2`** queda intacto byte a byte (10 archivos verificados), al igual que `mo2_metadatos_4_6`.
- [ ] `mo2\plugins\skyclaw_bridge\bridge_config.json` vuelve a `G:\SkyClaw_Rigs\BodySlide_Rig\exe_127e505d\SkyClawApp.exe` (SHA-256 `43c589f948658f406504f7b3798e5d6a5df83456d235e2cbd70921ef6e702e17`) y se verifica, conservando la carpeta `G:\SkyClaw_Rigs\BodySlide_Rig\exe_a1b904ca\`.
- [ ] Almacén de journals vacío (`0` pendientes).
- [ ] Ningún proceso `BodySlide.exe` ni `SkyClawApp.exe --vfs-worker` activo.
- [ ] Ningún archivo creado bajo `C:`.

---

## 10. Evidencia por corrida

Para cada corrida (`4C-X-1`, `4C-1`, `4C-I-1`), el arnés guarda en `G:\Tests_Agentes\claude\bodyslide-rig-4c\runs\<ID>\`:
- `antes.json` / `despues.json`: SHA-256 de `Config.xml`, `BuildSelection.xml`, `BodySlide.xml`, estado de `Output`/`Scratch`/`overwrite`, procesos, journals pendientes y perfiles MO2.
- `resultado.json`: estado `EstadoBodySlide`, payload completo, `llamadas` de `EspiaRunBatch`, `PlanDeSeleccion`, `ManifiestoArtefactos` (incluida `build_selection_sha256` y `ganadores`), `veredicto`, líneas extraídas de `Log_BS.txt` (`selecciones_aplicadas`) y tiempos.
- `Log_BS.txt` crudo (en `4C-1`, capturado de `overwrite` / ruta atribuida antes de limpiar `overwrite`), inventario/SHA-256 de las 14 `.nif` generadas y resultado de formas (`Bra`/`Panty`/`CBBE`) de `femalebody_0.nif` y `femalebody_1.nif` vía `nif_materiales.leer_materiales_de_archivo`.
- Evidencia de build controlado del `.exe` (`analysis_toc.json`, `exe_sha256.json`, `inventory.json`, `sbom.spdx.json`, `reconciliation_report.json`) bajo `G:\Tests_Agentes\claude\bodyslide-rig-4c\build-evidence\`.

De ahí se exportará a `docs/validation/2026-12-12_bodyslide_rig_4c/` (`SECO.md`, `RESULTADOS.md`, `serie.json`) sin rutas o credenciales locales sensibles.

---

## 11. Sello

Sellado tras la aprobación del propietario y verificación del seco limpio (`SECO.md`). El SHA-256 canónico vive en `docs/validation/2026-12-12_bodyslide_rig_4c/PREREGISTRO.md.sha256`:
```powershell
(Get-FileHash docs/validation/2026-12-12_bodyslide_rig_4c/PREREGISTRO.md -Algorithm SHA256).Hash.ToLowerInvariant()
```

---

## 12. Propuesta de comprobación manual corta del selector de la GUI (sin encender BodySlide en el repo)

**Factibilidad verificada en `origin/main`:** sí se puede realizar **con `_CONTENCION_BODYSLIDE_VERIFICADA = False` intacto en el repo**. La vista `forge_dashboard.py` + `ritual_runner.py` carga los grupos (`listar_grupos_bodyslide`), muestra la elección y guarda ganadores (`guardar_ganador_bodyslide` → `bodyslide_ganadores` en `config.toml`) aun con la barrera de ejecución baja; únicamente oculta el botón `"Guardar y forjar"` y muestra `"La elección se guarda y se va a usar cuando BodySlide se active."`.

**Diseño corto propuesto (~2 minutos, 1 acción visual en navegador, 0 lanzamientos de BodySlide):**
1. Preparar un directorio temporal aislado en `G:\Tests_Agentes\claude\bodyslide-rig-4c\gui_check_home\.sky_claw\config.toml` con:
   - `mo2_root = "G:/SkyClaw_Rigs/BodySlide_Rig/mo2"`
   - `skyrim_path = "G:/SkyClaw_Rigs/BodySlide_Rig/skyrim"`
   - `bodyslide_exe = "G:/SkyClaw_Rigs/BodySlide_Rig/mo2/mods/BodySlide and Outfit Studio/CalienteTools/BodySlide/BodySlide.exe"`
2. Arrancar Sky-Claw en `--mode gui --mo2-root G:\SkyClaw_Rigs\BodySlide_Rig\mo2 --profile 4C` (vía el `.exe` nuevo o `.venv\Scripts\python -m sky_claw`) con `SKYCLAW_ISOLATED=1`, `USERPROFILE` / `HOME` / `APPDATA` / `LOCALAPPDATA` apuntando dentro de `gui_check_home` y `SKY_CLAW_GUI_NO_BROWSER=1`.
3. **Observación visual guiada (al final de la serie sellada, de a un paso por turno):**
   - Abrir `http://localhost:8080`, entrar al panel **`Forjar cuerpos · BodySlide`** y seleccionar el grupo **`CBBE`**.
   - **Qué mirar:** aparece la clave en conflicto `meshes\actors\character\character assets\femalebody` con sus 7 botones candidatos, el aviso `"La elección se guarda y se va a usar cuando BodySlide se active."`, y **no** aparece `"Guardar y forjar"`.
   - **Acción:** hacer clic en **`CBBE NeverNude`**.
   - **PASS de la comprobación GUI:** el botón queda marcado **`✓ CBBE NeverNude`** con feedback positivo, el archivo temporal `gui_check_home\.sky_claw\config.toml` persiste `{"CBBE": {"meshes\\actors\\character\\character assets\\femalebody": "CBBE NeverNude"}}` en `bodyslide_ganadores` (verificado con `leer_ganadores`), no se abre ningún proceso `BodySlide.exe` y el rig (`Config.xml`, `BuildSelection.xml`, capas MO2) queda intacto. Al cerrar el proceso GUI, la verificación concluye.
