# Seco — Rig real de ganadores de BodySlide (4c) bajo MO2/USVFS

**Fecha:** 2026-12-12  
**Rama:** `docs/bodyslide-rig-4c` (`origin/main` = `a1b904ca22b3e26ce3b92e20e52146277535f1af`)  
**Rig:** `G:\SkyClaw_Rigs\BodySlide_Rig` (perfil clonado `4C` desde `PR2`; `PR2` intacto)  
**Artefactos brutos en disco:** `G:\Tests_Agentes\claude\bodyslide-rig-4c\seco\` y `seco_con_pythonutf8_1\`

---

## 1. Primer intento fallido bajo `PYTHONUTF8=1` (conservado intacto)

En la primera ejecución de `seco_4c.py` (`pid=8824`), el shell padre heredaba `PYTHONUTF8=1` (`sys.flags.utf8_mode == 1`) sobre Windows en español (`chcp 850`).

- **Resultado observado en `4C-X-1`:** `estado = EXECUTION_ERROR`, `message = "expected string or bytes-like object, got 'NoneType'"`, `espia_llamadas = 0`.
- **Causa verificada:** al crear staging, `restrict_to_owner` llama a `_get_current_logon_sid()` (`sky_claw/app/security/file_permissions.py:261-273`), que ejecuta `whoami /groups` con `text=True` sin `encoding`/`errors`. El byte `0xe0` en CP850 rompe el hilo lector UTF-8 de `subprocess` (`UnicodeDecodeError`), deja `result.stdout = None` y `re.search(..., result.stdout)` fuera del `try/except` lanza `TypeError`. Este mismo defecto ya estaba documentado como preexistente en `tests/test_rev02_package_d_r2_f05.py:46-55` y no se modifica dentro del alcance de 4c.
- **Evidencia conservada:** `G:\Tests_Agentes\claude\bodyslide-rig-4c\seco_con_pythonutf8_1\4C-X-1\` (rollback limpio: `0` archivos mutados, `0` journals pendientes, `PR2` y XMLs intactos).
- **Regla fijada en `PREREGISTRO.md` (§4 y §8.11):** toda corrida válida del rig 4c corre con `PYTHONUTF8` sin definir (`utf8_mode == 0`).

---

## 2. Seco limpio con `PYTHONUTF8` sin definir (`utf8_mode = 0`)

### 2.1 Catálogo real CBBE 2.0.3 en perfil `4C`
- Outfits del grupo `CBBE`: **13**.
- `.nif` esperados: **14**.
- Claves en conflicto: **1** (`meshes\actors\character\character assets\femalebody`), candidatos: `CBBE Body`, `CBBE Body Physics`, `CBBE Body Special`, `CBBE NeverNude`, `CBBE NeverNude Physics`, `CBBE Underwear`, `CBBE Underwear Physics`. `choques_sin_clave_comun == []`.
- `BuildSelection.xml` base (`83be048a...`) ya declaraba `choice="CBBE Body"`; el plan compuesto con `CBBE NeverNude` produjo SHA-256 `d9d041982af1126739ad1b4fd0b30c2bceef7ecd55bc258f60d9a70dc06c1595`.

### 2.2 Ensayo de los tres escenarios (`4C-X-1` → `4C-1` → `4C-I-1`)
- **`4C-X-1`** *(sin ganadores)*: `CONFLICT_IN_GROUP`, `success = False`, `espia_llamadas = 0`, `procesos_durante = []`, `2.141 s`; XMLs y capas sin cambios, `0` journals, `PR2` intacto.
- **`4C-1`** *(ganador `CBBE NeverNude`, preset `CBBE Curvy`, MO2/USVFS + BodySlide 6.2.0)*: `PUBLISHED`, `success = True`, `espia_llamadas = 1`, `runner_resultado.estado = "SUCCESS"`, `artifacts_built = 14`, `119.735 s`.
  - Línea capturada en `Log_BS.txt` (`overwrite/CalienteTools/BodySlide/Log_BS.txt`):
    `BodySlideAppBuild.cpp(1477): Command-line build applied saved BuildSelection for output 'meshes\actors\character\character assets\femalebody': selected 'CBBE NeverNude', skipped 6 conflicting choice(s).`
  - **`4C-1_mallas` (tras corregir la ruta de inspección a `Sky-Claw BodySlide Output/` raíz):**
    - `14` `.nif` publicados bajo `Sky-Claw BodySlide Output\meshes\actors\character\character assets\` + `.skyclaw\bodyslide_ownership.json`.
    - `nif_materiales.leer_materiales_de_archivo`: `femalebody_0.nif` (`2a1d166f...`, `1,393,935` B) y `femalebody_1.nif` (`512965a6...`, `1,393,935` B), `version_bs = 100`, `formas_no_soportadas = []`, contienen exactamente **`['CBBE', 'Bra', 'Panty']`** (`BSTriShape`), frente a `['CBBE']` en `CBBE Body.nif`.
  - `Config.xml` (`decc27d4...`) y `BuildSelection.xml` (`83be048a...`) volvieron byte a byte apenas terminó `run_batch`.
- **`4C-I-1`** *(ganador `CBBE Feet` sobre `femalebody`)*: `PRECONDITION_FAILED` (`GANADOR_INVALIDO`), `success = False`, `espia_llamadas = 0`, `procesos_durante = []`, `0.828 s`; XMLs, capas y `PR2` intactos.
- **`bridge_revert_check` y verificación global:**
  - Reversión a `exe_127e505d`: `bridge_config.json` volvió a `43c589f948658f406504f7b3798e5d6a5df83456d235e2cbd70921ef6e702e17` (`rc=0`).
  - Reinstalación hacia `exe_a1b904ca`: SHA-256 `215bcf97896adf662adb7184bdfa7291e9e8fab3d1b2b688f131ea1dbdb73eda` (`rc=0`).
  - `skyrim\Data` (`22,987` archivos) intacto antes y después (`data_dir_intacto = True`), `PR2` intacto, `0` journals, `0` procesos vivos.

### 2.3 Ajustes incorporados al preregistro antes del sello
1. Ruta de publicación en `§5` (`4C-1`): `Sky-Claw BodySlide Output\meshes\actors\character\character assets\` + `.skyclaw\bodyslide_ownership.json`.
2. Criterio exacto de formas publicadas en `4C-1`: **`CBBE`**, **`Bra`** y **`Panty`** en `femalebody_0.nif` y `femalebody_1.nif`.
3. Regla de entorno en `§4` y `§8.11`: `PYTHONUTF8` sin definir (`utf8_mode == 0`).
4. Hash completo de base fija en `§3`, incluido `harness.py` (`77922314...`), `seco_4c.py` (`453e4abf...`), `ModOrganizer.ini` original (`N1`, `8eee6294...`), perfil `4C` y `PR2`.
