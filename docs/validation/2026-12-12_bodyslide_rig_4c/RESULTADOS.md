# Resultados — Rig real BodySlide 4c (ganadores bajo MO2/USVFS)

- **Fecha de la serie:** 2026-12-12 (`2026-12-12T22:04:00-0300`)
- **Veredicto global (`SERIE_PASS`):** **PASS** (`true` en los 3 escenarios y en el cierre §9)
- **PR #1173 (`docs/bodyslide-rig-n1`):** conservado `OPEN` sin mergear (`headRefOid`: `f47c65753e7b0bbef4c7d019c37751559aa8cd59`, `mergedAt`: `null`)
- **Estado de código en repo:** `sky_claw/local/tools/bodyslide_service.py:66` conserva `_CONTENCION_BODYSLIDE_VERIFICADA = False` sin modificar (`git diff origin/main -- sky_claw/ tests/ scripts/` vacío)

## 1. Base, sello y artefactos probados

| Artefacto | Referencia / valor verificado |
|---|---|
| `origin/main` probado | `a1b904ca22b3e26ce3b92e20e52146277535f1af` |
| Commit de sello del preregistro | `48b3f27cc71af770e9636a700a5ef901991057ac` |
| `PREREGISTRO.md` SHA-256 (`PREREGISTRO.md.sha256`) | `7e2d64ef525cf81d99b34b1074379d54c104c60d5981a855ec41feb27ca793fb` (sin ediciones post-sello) |
| Script de serie (`serie_4c.py`) SHA-256 | `7ffbfedb3a5df5fc056eaf2e6e943ae7b537f01b13a99bc003f58bb96046f6b2` |
| Arnés global (`harness.py` + `seco_4c.py`) SHA-256 | `959d7e84fa16995d1cf37722fc976e8a92b3ae331f7d5cfac21f4d72e29e700a` |
| Binario controlado (`exe_a1b904ca\SkyClawApp.exe`) | `56,651,691` bytes · SHA-256 `602d1919d9dbbfb46d74232b2625c21e2be2768c871ae65e55df9f88857e76ff` |
| Modo de compilación controlada | `build_mode = "controlled_certifiable"`, `certifiable = True`, `smoke_passed = True`, `legal_blockers = 0`, `dirty_entries_count = 0` |
| Aislamiento y modo UTF-8 de la serie | `SKYCLAW_ISOLATED=1`, `PYTHONUTF8` sin definir (`utf8_mode=0`) |

## 2. Resumen del seco previo (`SECO.md`) y hallazgo preservado

1. **Seco #1 (`PYTHONUTF8=1`, corrida inválida / hallazgo de entorno):** falló antes de lanzar BodySlide en `4C-X-1` con `estado = "EXECUTION_ERROR"`, `success = false`, `espia_llamadas = 0`, `duracion_s = 1.203` y mensaje `"expected string or bytes-like object, got 'NoneType'"` (por `whoami /groups` en página CP850 capturado con UTF-8 en `sky_claw/app/security/file_permissions.py`, sin tocar en 4c por decisión del propietario). Evidencia conservada fuera del repo en `G:\Tests_Agentes\claude\bodyslide-rig-4c\seco_con_pythonutf8_1\4C-X-1\`.
2. **Seco #2 (`PYTHONUTF8` sin definir, `utf8_mode=0`):** pasaron los 3 escenarios (`4C-X-1`, `4C-1`, `4C-I-1`), se midió la ruta real de publicación y se fijó en el preregistro el criterio estructural de formas `['CBBE', 'Bra', 'Panty']` en `femalebody_0.nif` y `femalebody_1.nif`. Ver [SECO.md](SECO.md).

## 3. Resultados de la serie sellada (`serie.json`)

Evidencia cruda completa exportada en [serie.json](serie.json).

| Corrida | Estado | `success` | `espia_llamadas` | Duración total / runner (s) | Veredicto |
|---|---|---|---|---|---|
| `4C-X-1` | `CONFLICT_IN_GROUP` | `false` | `0` | `1.594` / — | **PASS** |
| `4C-1` | `PUBLISHED` | `true` | `1` | `8.860` / `6.360` | **PASS** |
| `4C-I-1` | `PRECONDITION_FAILED` | `false` | `0` | `1.109` / — | **PASS** |

### 3.1 `4C-X-1` — Grupo `CBBE` sin ganadores guardados (`PASS`)

- **Configuración:** `grupo = "CBBE"`, `preset_pedido = "CBBE Curvy"`, `ganadores_configurados = {}`.
- **Resultado:** `estado = "CONFLICT_IN_GROUP"`, `success = false`, `espia_llamadas = 0`, `procesos_durante = []`.
- **Mensaje observado:**
  `BodySlide no se lanzó: outfits del grupo 'CBBE' escriben la misma malla: 'meshes\actors\character\character assets\femalebody' la escriben CBBE Body, CBBE Body Physics, CBBE Body Special, CBBE NeverNude, CBBE NeverNude Physics, CBBE Underwear, CBBE Underwear Physics`
- **Invariantes:** todas las capas (`mod_body_slide`, `mod_cbbe`, `mod_output`, `scratch`, `overwrite`, `data`) sin cambios (`false`); `Config.xml`, `BodySlide.xml` y `BuildSelection.xml` idénticos byte a byte; `0` journals pendientes; perfil `PR2` intacto.

### 3.2 `4C-1` — Ganador elegido distinto del primero alfabético (`PASS`)

- **Ganador configurado:** `{"CBBE": {"meshes\\actors\\character\\character assets\\femalebody": "CBBE NeverNude"}}` (en lugar de `CBBE Body`).
- **Resultado del servicio:** `estado = "PUBLISHED"`, `success = true`, `message = ""`, `return_code = 0`, `duration_seconds = 6.360`, `published_shadowed = []`, `espia_llamadas = 1`.
- **Plan / manifiesto / `BuildSelection.xml`:**
  - `preset_verified_kwarg = true`, `build_morphs = false`, `nif_requeridos = 14`, `artifacts_built = 14`.
  - `procedencia`: `catalogo:v1:68ec19c5bed9c6b05402fcce63ed98f056ff38f0174073e9442169465ce27cca`.
  - `build_selection_compuesto_esperado_sha256`: `d9d041982af1126739ad1b4fd0b30c2bceef7ecd55bc258f60d9a70dc06c1595`.
- **Ejecución real bajo MO2 2.5.2 / USVFS 0.5.6.1:** observados en `procesos_durante` `ModOrganizer.exe`, dos workers `SkyClawApp.exe --vfs-worker`, `--vfs-probe-child` y `BodySlide.exe -gbuild CBBE -t ... -p "CBBE Curvy" -q` (`wait_ok=True exit_code=0` en `mo_interface.log`).
- **Log real de BodySlide (`Log_BS.txt`):**
  `[21:54:29][3]	BodySlideAppBuild.cpp(1477): Command-line build applied saved BuildSelection for output 'meshes\actors\character\character assets\femalebody': selected 'CBBE NeverNude', skipped 6 conflicting choice(s).`
- **Mallas publicadas en `Sky-Claw BodySlide Output`:**
  - `14` archivos `.nif` bajo `meshes/actors/character/character assets/` más `.skyclaw/bodyslide_ownership.json` (`15` agregados en total, `0` quitados, `0` modificados).
  - `femalebody_0.nif`: `1,393,935` bytes · SHA-256 `2a1d166f309fcfd766547777d116640904e6fe250d7df483eef824b36c9cb21d` · `version_bs = 100` · formas `['CBBE', 'Bra', 'Panty']`.
  - `femalebody_1.nif`: `1,393,935` bytes · SHA-256 `512965a6a24980aabdd271d7e72810df2e156afac67a8ae4f7a944aa8d6cdea6` · `version_bs = 100` · formas `['CBBE', 'Bra', 'Panty']`.
- **Contención e integridad XML:** `mod_body_slide`, `mod_cbbe`, `scratch` y `data` sin cambios (`false`); `overwrite` solo registró `CalienteTools/BodySlide/Log_BS.txt` capturado y limpiado en restauración; `Config.xml`, `BodySlide.xml` y `BuildSelection.xml` volvieron byte a byte ya al terminar el runner y tras la restauración; `0` journals pendientes; `PR2` intacto.

### 3.3 `4C-I-1` — Ganador guardado que ya no escribe la salida (`PASS`)

- **Ganador configurado:** `{"CBBE": {"meshes\\actors\\character\\character assets\\femalebody": "CBBE Feet"}}`.
- **Resultado:** `estado = "PRECONDITION_FAILED"`, `success = false`, `espia_llamadas = 0`, `procesos_durante = []`.
- **Mensaje observado:**
  `BodySlide no se lanzó (GANADOR_INVALIDO): en el grupo 'CBBE' el ganador guardado ya no escribe la salida; hay que volver a elegirlo: 'meshes\actors\character\character assets\femalebody' la escriben CBBE Body, CBBE Body Physics, CBBE Body Special, CBBE NeverNude, CBBE NeverNude Physics, CBBE Underwear, CBBE Underwear Physics.`
- **Invariantes:** todas las capas sin cambios; XMLs intactos byte a byte; `0` journals pendientes; `PR2` intacto.

### 3.4 Desvío de ruta de staging respecto de `PREREGISTRO.md` §4.3 (`serie.json:216, 538`)

- **Observación:** en `4C-1`, el argumento `-t` recibido por `BodySlide.exe` fue `G:\SkyClaw_Rigs\BodySlide_Rig\mo2\.skyclaw\bodyslide\3b7ed2f102da18d293d583d2f8e18320\out`, fuera de las dos raíces listadas de manera genérica para el arnés en `PREREGISTRO.md` §4.3 (`G:\Tests_Agentes\claude\bodyslide-rig-4c` o `BodySlide_Rig\home`).
- **Causa en el código bajo prueba:** la ruta `mo2\.skyclaw\bodyslide\<run_id>\out` no la fija el arnés, sino el propio contrato productivo de `bodyslide_staging.crear_staging(destino.mods_dir, run_id)` (`sky_claw/local/tools/bodyslide_staging.py` y `bodyslide_service.py`), que exige ubicar el staging en `<padre de mods_dir>/.skyclaw/bodyslide/<run_id>/out` (mismo volumen que `mods/`, hermano de `mods/` para permitir rename atómico O(1), validado también por el worker VFS).
- **Efecto sobre el veredicto:** ninguno. El destino permaneció en la unidad `G:` (`0` bytes en `C:`), se eliminó al terminar la corrida (`mo2\.skyclaw` ausente en el cierre §9), `PREREGISTRO.md` no se editó (`7e2d64ef...`) y el desvío confirma que `4C-1` ejercitó el staging real de producción sin parches.

## 4. Comprobación manual del selector en la GUI (D5)

Ejecutada al cierre de la serie con el binario compilado (`exe_a1b904ca\SkyClawApp.exe --mode gui --mo2-root G:\SkyClaw_Rigs\BodySlide_Rig\mo2 --profile 4C`), `SKYCLAW_ISOLATED=1` y un `HOME` aislado (`G:\Tests_Agentes\claude\bodyslide-rig-4c\gui_check_home`), manteniendo `_CONTENCION_BODYSLIDE_VERIFICADA = False`:

- El usuario abrió el diálogo **Forjar cuerpos · BodySlide** y seleccionó el grupo `CBBE`.
- Con la contención apagada, el botón principal mostró únicamente **GUARDAR ELECCIÓN** (sin botón de forjado) junto al aviso `"Forjar desde Sky-Claw se habilita con la activación de BodySlide."`.
- Para la clave en conflicto `meshes\actors\character\character assets\femalebody`, la GUI mostró `"Falta elección qué outfit gana."` y los 7 candidatos reales; al elegir `CBBE NeverNude`, el botón quedó marcado en dorado (`✓ CBBE NEVERNUDE`) y se mostró el toast `"Guardado: en «CBBE» gana «CBBE NeverNude» para «meshes\actors\character\character assets\femalebody»."`.
- En el `HOME` aislado (`gui_check_home\.sky_claw\config.toml`) quedó persistido bajo `[bodyslide_ganadores.CBBE]`: `"meshes\\actors\\character\\character assets\\femalebody" = "CBBE NeverNude"`.
- El log aislado (`sky_claw.log`) registró `listar_grupos_bodyslide`, `leer_eleccion_bodyslide` y `guardar_ganador_bodyslide` completados sin errores, con `0` procesos lanzados de `BodySlide.exe` ni `ModOrganizer.exe`.

## 5. Estado de cierre y restauración del rig (§9)

Verificado tras la serie (`CIERRE_9.pass = true`) y reverificado después de detener la GUI de D5:

- `ModOrganizer.ini`: restaurado byte a byte al estado `N1` (`selected_profile = N1`, SHA-256 `8eee6294ee0801d457d82d87e98a7f5f33d3247dff5f80201eac9e6d1da73f0a`).
- `mo2\plugins\skyclaw_bridge\bridge_config.json`: revertido y verificado con `exe_127e505d` (SHA-256 `43c589f948658f406504f7b3798e5d6a5df83456d235e2cbd70921ef6e702e17`, `bundle_digest` `40023718f8b95b62a4d224f68399422c52c50dc3ffb822dbccefbc92b1b742eb`).
- Carpeta `G:\SkyClaw_Rigs\BodySlide_Rig\exe_a1b904ca`: conservada (`602d1919...`).
- Perfil `4C`: conservado; perfil `PR2`: intacto en los 10 archivos; carpetas `mo2_metadatos_4_6` y `mo2_metadatos_4c`: intactas.
- `Config.xml` (`decc27d4...`), `BodySlide.xml` (`882f4cc...`) y `BuildSelection.xml` (`83be048a...`) intactos byte a byte; capas `Sky-Claw BodySlide Output`, `Sky-Claw BodySlide Scratch` y `overwrite` vacías; `0` journals pendientes y `0` procesos activos (`SkyClaw`, `ModOrganizer`, `BodySlide`, `OutfitStudio`).
