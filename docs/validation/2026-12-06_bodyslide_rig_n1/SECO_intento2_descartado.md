# SECO — Rig real BodySlide N1 (enmienda 2026-12-08 (2))

> **Estado: SECO EJECUTADO — DOS HALLAZGOS BLOQUEANTES. No se selló, no se completaron los
> `COMPLETAR AL SELLAR` y no se corrió ningún escenario (`N1-X-1`, `N1-1`, `N1-P-1`, `N1-F-1`).**
>
> Base: `origin/main` = `9fec530a891961cb1f0fe581a7175f8bdf9edcd5` (PR #1135, enmienda del
> preregistro N1). Worktree de evidencia `E:\Skyclaw_Main_Sync\.worktrees\rig-n1`, rama
> `docs/bodyslide-rig-n1`, sincronizada con `git merge origin/main --no-ff` (commit `69d581a2`).
> Fecha del seco: 2026-12-08 (America/Montevideo).
>
> **Resumen:** puntos §6.1, §6.2 y §6.3 del seco: **PASS**. §6.5: lista blanca obtenida, pero la
> corrida real termina en `EVIDENCE_INCOMPLETE` por **atribución del `Log_BS.txt` bajo USVFS**
> (hallazgo A): `N1-1` fallaría por ese motivo, no por lo que mide. §6.4: las 7 capas vuelven al
> estado inicial, pero **MO2 reescribe metadatos suyos** (`profiles\N1\archives.txt` y
> `ModOrganizer.ini`) que el procedimiento de restauración §9 no repone (hallazgo B). Ambos hallazgos
> requieren decisión del propietario antes del sello.

---

## 0. Verificaciones previas

| Verificación | Resultado |
|---|---|
| `git fetch origin` en el worktree | OK. Falló solo el ref colateral `refs/remotes/origin/arena/3e28f113-sky-claw` («reference already exists»); no se usa. |
| `origin/main` | `9fec530a891961cb1f0fe581a7175f8bdf9edcd5` — «N1 se mide sobre un grupo propio de un outfit; 4c antes de la Activación (#1135)» |
| `git merge-base --is-ancestor 9fec530a origin/main` | **exit 0** |
| Sincronización | `git merge origin/main --no-ff` → `69d581a2`; **sin rebase ni force-push** |
| `SECO.md` del intento anterior | renombrado a `SECO_intento1_descartado.md` en este directorio (sin commitear) |
| Leído completo | `AGENTS.md`; [PREREGISTRO.md](PREREGISTRO.md) enmendado (encabezado, §2.4, §2.5, §3, §4.2, §4.5, §6.1); receta de PR 2 (§3/§4.5/§10/§11) y addendum; brief de PR 3 y de PR 4 |

---

## 1. Exe congelado y bridge (§2.5 y §3) — PASS

| Dato | Valor |
|---|---|
| `main_sha` | `9fec530a891961cb1f0fe581a7175f8bdf9edcd5` |
| `SETUPTOOLS_SCM_PRETEND_VERSION` | `0.0.0+g9fec530a` (solo en la terminal del build; retirada al terminar) |
| Receta | `git archive --format=tar <main_sha>` → `python scripts/build_controlado.py --prepare-venv bvenv2 --profile base` → `python -m PyInstaller sky_claw.spec --clean --noconfirm` con ese venv |
| Python / PyInstaller | 3.11.9 / 6.22.3 |
| `source_archive_sha256` | `aa7b2321f53331d5cee53de944d2f414c4b431ea883a1b3fe83185e7c68773a7` (56.217.600 B) |
| `spec_sha256` | `05850ae532ee19d937062c6af836b0b543ec9cbc28eec3dbf2e38dabd63bd420` |
| Log del build | `build_pyinstaller.log` SHA-256 `1eb7b0a0a33486b3309ef7836661f06f2dd9122be8278765843a4e940a361175`; `build_rc=0` |
| `exe_sha256` / `exe_bytes` | **`4ef6b49a65a276fab042c6a2780c12528469d18fc3ef7149a850d912c51c94dd`** / **`56.415.359`** |
| Exe instalado | `G:\SkyClaw_Rigs\BodySlide_Rig\exe_9fec530a\SkyClawApp.exe` (mismo SHA-256 y bytes) |
| Bridge reinstalado | `--mode install-vfs-bridge --mo2-root <rig>\mo2` con `SKYCLAW_ISOLATED=1` y HOME del rig → `worker_executable` = exe nuevo |
| `bridge_config.json` SHA-256 | **`3b59e030b850e9ee31b5491eb6fafab8803d1f7e46763e5d4122e38d30c288e2`** |
| `bundle_digest` | **`40023718f8b95b62a4d224f68399422c52c50dc3ffb822dbccefbc92b1b742eb`** |
| Artefactos junto al exe | `procedencia.txt` (SHA-256 `dd6647672aa02b382756b86d12eaca126e78e6ec51f871368674b4b1c97faee3`), `MANIFIESTO.sha256` (verificado línea por línea), `build_pyinstaller.log` |

Ese tamaño (~56,4 MB) es el esperado con el perfil `base` (sin `numpy`/`pillow`, ADR 0014); no es desvío.
**Precaución:** el log del build contiene rutas del perfil de Windows; queda junto al exe, **fuera del
repo**, y no debe commitearse.

---

## 2. Preparación (§4)

1. **Nada pendiente de PR 2:** sin journals, sin cuarentena, sin `*.rollback-*`, sin `mo2\.skyclaw`;
   `Output`/`Scratch`/`overwrite` vacíos; sin procesos del rig. `Config.xml`/`BodySlide.xml`/
   `BuildSelection.xml` con sus hashes base (`decc27d4…`, `882f4cca…`, `83be048a…`).
2. **Mod `Sky-Claw N1 Catalogo`** (exactamente dos archivos, ningún `meta.ini`; MO2 no lo agregó):

| Archivo | Bytes | SHA-256 |
|---|---|---|
| `CalienteTools\BodySlide\SliderGroups\skyclaw_n1.xml` | 147 | `15238994c9b9ea0bec356db2d6900c076d8fc4000861cf56a726c4b9b46375c7` |
| `CalienteTools\BodySlide\SliderPresets\skyclaw_n1.xml` | 2418 | `30b933881bf4f128d5a87bd9ebf0817393cb40461c8b1e206ac46aaf551919ee` |

   Contenido exacto en el Anexo A. El preset es copia literal de los 42 `SetSlider` de `CBBE Curvy`,
   con `set="CBBE Body"` y `<Group name="SkyClaw N1"/>`; no se tocó ningún archivo de CBBE.
3. **Perfil MO2 `N1`** = copia nueva de `PR2`; `selected_profile=@ByteArray(N1)` en
   `ModOrganizer.ini`. Orden del `modlist.txt` (orden físico = prioridad descendente; primera línea
   habilitada = mayor prioridad): `+Sky-Claw BodySlide Output`, `+Sky-Claw N1 Catalogo`,
   `+BodySlide and Outfit Studio`, `+CBBE`, `+Sky-Claw BodySlide Scratch`. Se abrió y cerró MO2 una
   vez (preparación) para normalizar: `mo_interface.log` muestra MO2 2.5.2 rev `9c130cbf`, USVFS
   0.5.6.1 y el juego en `…\BodySlide_Rig\skyrim`; sin cambios en el mod ni en las capas.
   **Nota de interpretación:** «`Sky-Claw BodySlide Output` … último en prioridad» se aplicó como
   **mayor** prioridad (último en la tupla de prioridad creciente de `read_enabled_mods`, primera
   línea del archivo), que es lo que hace que nada tape lo publicado; con la lectura inversa
   `published_shadowed` taparía la salida y `N1-1` fallaría.
4. **Capa vacía y configs base:** `Sky-Claw BodySlide Output`, `Sky-Claw BodySlide Scratch` y
   `overwrite` vacíos; los tres XML del mod BodySlide con sus hashes base.
5. **Señuelos (fuera de las capas, sin activar):**

| Señuelo | Archivo | Bytes | SHA-256 |
|---|---|---|---|
| P (`ProjectPath`) | `senuelo_proyecto\SliderSets\senuelo.osp` | 25.543 | `73755a333eac5ba9052fc5577287f847d83daa36066f6670fe02893a784629ce` |
| P | `senuelo_proyecto\SliderGroups\senuelo.xml` | 156 | `d9f04fb13bc9d1c9e99d02939f5c096316f45a5870cd16c297b60a38ac8387d7` |
| F (`Data` físico) | `senuelo_data\SliderSets\skyclaw_senuelo_f.osp` | 25.543 | `1e3e92edd7c7ba00f4adb695fc9b32453c9afd4d189253db5b08f8eb75ee0cac` |
| F | `senuelo_data\SliderGroups\skyclaw_senuelo_f.xml` | 156 | `128fe61db14041fb6c65e8d638b1fbdc634f6d88204e78d5ad894e71439c36d8` |

   Cada uno copia el outfit real `CBBE Body` (mismo `SourceFile`/`DataFolder`, `GenWeights=true`
   sobre `OutputFile`), con nombre propio `SkyClaw Senuelo P`/`F` y `OutputPath`
   `meshes\skyclaw_senuelo_p`/`meshes\skyclaw_senuelo_f`; el grupo declarado es `SkyClaw N1` con
   ese outfit como único miembro. `senuelo_data` **no** se copió al `Data` físico (se hará solo en
   `N1-F-1`, §5.4). `Config.xml` con `ProjectPath` al señuelo P calculado con la misma transformación
   que usará el arnés (texto normalizado a LF + `write_text(newline="")`):
   **`d4d976327bd0806659f50e1552d4b16d44260776078fd0baae6340c9db33d96e`** (6.005 B; se compara antes
   de `N1-P-1`).
6. **Inventario inicial** (script de PR 2 §4.5 ampliado a **todos** los archivos de cada capa;
   178,7 s):

| Capa | Archivos | Bytes | Mallas | Manifiesto SHA-256 |
|---|---|---|---|---|
| `mod:BodySlide and Outfit Studio` | 273 | 83.598.836 | 9 | `7faf58af1c6876812b9b41a44bce8934fbd4afe5ee3c12fa2af9b236d4dc5df2` |
| `mod:CBBE` | 83 | 199.404.065 | 37 | `90d20fd530bc2406bc6c3e314dc69bc1da449abc6bc2ffcf5d8fbeb22a1928d3` |
| `mod:Sky-Claw N1 Catalogo` | 2 | 2.565 | 0 | `91e0d85741c7292a61e62fbd7d9371b781e6b1afff04e8e7975c3a671158cccf` |
| `mod:Sky-Claw BodySlide Output` | 0 | 0 | 0 | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` |
| `mod:Sky-Claw BodySlide Scratch` | 0 | 0 | 0 | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` |
| `overwrite` | 0 | 0 | 0 | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` |
| `data` (`skyrim\Data`) | 22.987 | 18.598.632.046 | 4.825 | `eca8b7758467389d30a86c434e3093adf939f6f6cd2e6c28e63b2c64ab7a6954` |

   `ESTADO_INICIAL.json` SHA-256 **`9be9f96856babacce22efe9ebcecd03b6a5f933f73d028e63720fa1abca2570e`**
   (+ `sha256sums/` en este directorio). Estado verificado: `scratch/output/overwrite` vacíos,
   `skyrim\Data\Datameshes` y `skyrim\Data\CalienteTools` ausentes, sin rollbacks, sin journals, sin
   cuarentena, sin `mo2\.skyclaw`, sin procesos.

---

## 3. Seco (§6)

### 3.1 §6.1 — Grupo y preset — PASS

Script de seco **aparte** (no es el arnés de escenarios):
`G:\Tests_Agentes\lead\bodyslide_rig_n1\seco_lead\seco_n1_enmienda.py` (SHA-256
`28487ae5f9d6d3ce5135b6406a3ce814df4a8e55ee4a832b2267cb45443237e8`; informe
`…\seco_lead\tmp_enmienda\informe.json` SHA-256
`ed4ccc2870b34bac7012aa80951348381e457759832d13a3ca50d7f54f830771`). Corrió con
`SKYCLAW_ISOLATED=1`, HOME del rig, código de `origin/main` del worktree, **sin spawn** (0 procesos
antes y después; no tocó el rig; el staging de prueba vive bajo `G:\Tests_Agentes\…`).

- Catálogo de la vista del perfil `N1`:
  `procedencia = catalogo:v1:73f23d8f0e2d039f5f5144b22de8a537fd082b4fedd691560b7c540e4c6371c8`;
  fuentes (5): `CBBE.osp`, `SliderGroups\CBBE.xml`, `SliderPresets\CBBE.xml`,
  `SliderGroups\skyclaw_n1.xml` y `SliderPresets\skyclaw_n1.xml` → **la procedencia incluye los dos
  archivos del mod**.
- Grupo `SkyClaw N1`: **un solo miembro, `CBBE Body`**, `conflictos = []`, salidas
  `meshes/actors/character/character assets/femalebody_0.nif` y `…_1.nif` (2).
- `copia.catalogo.preset_verificado("SkyClaw N1", "SkyClaw N1")` → **`True`**
  (`presets_verificados = ("SkyClaw N1",)`).
- `_preparar_catalogo` sobre el staging de prueba: **no** devuelve `CONFLICT_IN_GROUP`; devuelve
  manifiesto con `preset_verified=True`, `nif_requeridos=2`, la procedencia de la copia y las dos
  rutas. Control negativo `SkyClaw-N1-Inexistente` → `PRECONDITION_FAILED` con el mensaje de preset
  no verificado (contrato de §5.1).

### 3.2 §6.2 — Señuelos construibles con BodySlide GUI fuera del rig — PASS

Realizado con el binario real BodySlide 6.2.0 **copiado** a un área temporal
(`G:\Tests_Agentes\lead\bodyslide_rig_n1\seco\decoy_build\bodyslide_gui`), con un `Config.xml` de
copia cuyo `ProjectPath` apunta al proyecto señuelo y `-t` a un target temporal (nada del `Data`
físico ni de las capas). Invocación: `BodySlide.exe -gbuild "SkyClaw N1" -t <target> -q`
(argumentos entrecomillados; la primera versión del script no citaba el grupo y falló antes de
construir — ver §5, incidente 3).

| Señuelo | rc | ms | `.nif` construidos | SHA-256 |
|---|---|---|---|---|
| P | **0** | 1.416 | `meshes\skyclaw_senuelo_p\femalebody_0.nif` (1.277.844 B) | `c75e2cc3d65f5ce82661df61ff1e92c36e230b6c14f9ab86ae442b8d0282cd38` |
| P | | | `…\femalebody_1.nif` (1.277.844 B) | `c9bd9c63ca71c9df0c2c0c64a45bcf1ae7a1c86eac7ad062d892a78aa0fdc654` |
| F | **0** | 1.218 | `meshes\skyclaw_senuelo_f\femalebody_0.nif` (1.277.844 B) | `c75e2cc3d65f5ce82661df61ff1e92c36e230b6c14f9ab86ae442b8d0282cd38` |
| F | | | `…\femalebody_1.nif` (1.277.844 B) | `c9bd9c63ca71c9df0c2c0c64a45bcf1ae7a1c86eac7ad062d892a78aa0fdc654` |

Evidencia: `…\seco\decoy_build\resumen.json` (SHA-256
`295f78f1de0718d72a55249a603c60f5f215833eeb251bc39d941e75867d8188`) y los `Log_BS.txt` de cada
build (copias `Log_BS_P.txt`/`Log_BS_F.txt`); los logs muestran `Project path` y
`Game data path` correctos y el build exitoso.

### 3.3 §6.3 — Parches del arnés — PASS

Arnes LOCAL no commiteado en `G:\Tests_Agentes\lead\bodyslide_rig_n1\harness\`
(`harness.py`, `orquestador.py`). Salida en `…\seco\fixtures.json` (SHA-256
`1870668ea144636cdc6bc307cfcf510fee3fbb0db2ff081b3f9731254a526def`).

| Verificación | Resultado |
|---|---|
| Hash de los archivos del arnés | `harness.py` `1604c2eafbb40d37914fbf58f8120ff26bdce025613b620e5fcf91ba17ad2483`; `orquestador.py` `c44a4295cc25c4dc73354e251ed1e25ed07e845f8fc55a2f2e3a92ec7fa17a4c`; hash global `6e7a33d40b56dc87d31357e1436dfa29bbab2f01bef6f87dd296c3978be0de4c` |
| `grep` de §6.3 (`ManifiestoArtefactos`, `preset_verified=`, `_preparar_catalogo`, `evaluar_veredicto`) | **0 coincidencias** (los tokens se arman por concatenación en el orquestador para que el propio grep no se autoincumpla) |
| Espía `run_batch` | registra y **pasa al original los mismos objetos**: `args` `is` = True, `kwargs` `is` = True; registra `manifest` (nif_rutas, nif_requeridos, tri_requeridos, procedencia, verificado), `preset_verified`, `project_path`, `staging` y el `target` |
| Lector de presets por escenario | `N1-X-1` → `{"SkyClaw N1": "SkyClaw-N1-Inexistente"}`; `N1-1`, `N1-P-1`, `N1-F-1` → `{"SkyClaw N1": "SkyClaw N1"}`; **exacto** en los cuatro |
| Parches literales de §2.2 | en `fixtures.json`: barrera solo en memoria, `identidad_de_maquina = lambda: MAQUINA`, `MAQUINA = "rig-n1-body-slide-2026-12"`, `quiet_verified=True`, lanzador brokered/destino/lock TTL 30 s construidos directamente, lector de presets, espía de solo lectura, **sin** wrapper que inyecte manifiesto o preset verificado |
| Barrera en el archivo del repo | `_CONTENCION_BODYSLIDE_VERIFICADA = False` (releído: `es_false=True`); el servicio sigue `7913e9ba…` |

### 3.4 §6.4 — Restauración vuelve al estado inicial — **PARCIAL (hallazgo B)**

Procedimiento §9 ejecutado tras la corrida real de §6.5: reconciliadores reales de arranque
(config y publicación) sin journals pendientes; restauración de `Config.xml`/`BodySlide.xml`/
`BuildSelection.xml` desde `backup\presentes`; retiro de `Log_BS.txt`; vaciado de
`Output`/`Scratch`/`overwrite`; retiro de `mo2\.skyclaw`; sin journals ni cuarentena; ningún proceso.

| Capa | ¿Igual al inventario? |
|---|---|
| `mod:BodySlide and Outfit Studio` | **sí** |
| `mod:CBBE` | **sí** |
| `mod:Sky-Claw N1 Catalogo` | **sí** |
| `mod:Sky-Claw BodySlide Output` | **sí** (vacío) |
| `mod:Sky-Claw BodySlide Scratch` | **sí** (vacío) |
| `overwrite` | **sí** (vacío) |
| `data` (`skyrim\Data`) | **sí** (22.987 archivos, hash completo verificado) |

**Pero** MO2, al lanzarse/cerrarse durante la corrida, reescribió dos metadatos propios que §4.5
tapaba de forma informativa y que §9 no repone:

| Archivo | Inventario | Al terminar |
|---|---|---|
| `profiles\N1\archives.txt` | `30297693f4e08bdcc1536a0b78d19f78f86f29437087a3da6a957f4dc273c1c9` (421 B) | quedó **vacío** (`e3b0c442…b855`, 0 B) a las 18:06:50; se repuso manualmente desde `profiles\PR2` (hash idéntico al inventario) |
| `ModOrganizer.ini` | `a27ff1432df807775c3fb536337bb5ae0f09413e98212790cb2581e58cc0177c` | `abf4d4175361e296320c987556d031e78b19ec197698a806b42846e2c3a98db7` (MO2 guarda estado de UI al cerrar); **no hay copia del contenido del inventario**, así que no se puede reponer byte a byte |

Los demás archivos de perfil quedaron idénticos al inventario (9/10 antes de reponer
`archives.txt`, 10/10 después; solo `ModOrganizer.ini` sigue distinto).

### 3.5 §6.5 — Lista blanca de cambios fuera del mod de salida — **PARCIAL + HALLAZGO A**

Corrida **real** por el camino completo: broker + MO2 abierto con el perfil `N1` + worker congelado
(`SkyClawApp.exe --vfs-worker`) + `BodySlide.exe` real del mod. El worker terminó limpio
(`worker_exit … exit_code=0, job_empty=True`) y el log de BodySlide muestra:

```
BodySlideAppBuild.cpp(1367): Command-line build: 1 outfit(s) belong to the specified group(s).
BodySlideAppBuild.cpp(969): Processing 'CBBE Body' (1 of 1)...
BodySlideAppBuild.cpp(1496): All command-line build sets processed successfully!
```

Sin embargo, el servicio terminó:

```
estado: EVIDENCE_INCOMPLETE  (duracion 9,25 s)
message: Evidencia insuficiente (log ausente, vacío o no atribuible a esta corrida) en
         'G:\SkyClaw_Rigs\BodySlide_Rig\mo2\.skyclaw\bodyslide\8f0fd3bb4cf413fd8ab94d4c8353bced\out'.
```

Causa raíz (hallazgo A, detalle en §4): el `Log_BS.txt` que BodySlide escribe **nuevo** bajo USVFS cae
en el **overwrite** de MO2 (`overwrite\CalienteTools\BodySlide\Log_BS.txt`), mientras el runner lee
`<exe.parent>\Log_BS.txt` (carpeta física del mod, donde el archivo no existe) y por eso el veredicto
es `EVIDENCE_INCOMPLETE` **antes** de mirar el manifiesto certificado.

Lista blanca observada (cambios fuera del mod de salida en la corrida real), única entrada:

| Capa | Acción | Ruta |
|---|---|---|
| `overwrite` | **agregado** | `CalienteTools/BodySlide/Log_BS.txt` (2.023 B, SHA-256 `9d476adb1c71cf733fdfc53d08cfd3ce02fd669e344b1c65d66590560a3818fc`) |

Dentro del mod de salida no hubo ningún cambio (no se publicó: el servicio se detuvo antes);
ningún `.nif`/`.tri` cambió fuera del mod de salida; no quedaron journals, cuarentena ni
`mo2\.skyclaw`. El espía sí dejó el manifiesto certificado de la corrida
(`corrida_real\manifiesto.json`): `nif_rutas` = las dos `femalebody_*.nif`, `nif_requeridos=2`,
`procedencia = catalogo:v1:73f23d8f…`, `preset_verified=True`, `project_path` = la copia fija.

**Advertencia:** si el propietario aprueba una de las remedias del hallazgo A, esta lista blanca deja
de ser la definitiva (cambia dónde queda el `Log_BS.txt`) y hay que re-tomarla en un seco nuevo.

---

## 4. Hallazgos bloqueantes (requieren decisión antes del sello)

### A. Atribución del `Log_BS.txt` bajo USVFS → `N1-1` daría `EVIDENCE_INCOMPLETE` (FAIL de §5.2)

- **Qué pasa:** por USVFS, un archivo que **no existe** en la capa virtual (el `Log_BS.txt`, que
  §4.2 deja ausente como en PR 2) se crea en el mod `overwrite` de MO2. El runner lee el log
  **físico** junto al exe (`sky_claw/local/tools/bodyslide_runner.py`, `_leer_log` /
  `_atribuir_log_a_corrida`: `exe.parent / "Log_BS.txt"`), no lo encuentra y devuelve
  `log_atribuible=False`; `evaluar_veredicto` (`bodyslide_headless.py`) exige `log_atribuible` para
  `SUCCESS` → `EVIDENCE_INCOMPLETE`. No es un problema del binario ni del grupo/preset: BodySlide
  construyó bien las dos mallas (log y `worker_exit` lo prueban).
- **Consecuencia:** `N1-1` no puede llegar a `PUBLISHED` con la base actual; la serie se detendría
  en el primer escenario de la serie (FAIL de §5.2, parada de §7). `N1-X-1` sí mediría lo suyo
  (falla antes, sin spawn), pero sin `N1-1` la serie no sirve.
- **Precedente:** PR 2 ya había observado lo mismo en R-Q («log no atribuible»,
  `2026-12-04_bodyslide_rig_pr2/RESULTADOS.md`) y lo dejó como pendiente de «atribución de log».
- **Remedias posibles (ninguna aplicada):**
  1. **Base:** dejar un `Log_BS.txt` base (vacío) en el mod BodySlide y no retirarlo. Los archivos
     que **ya existen** en una capa se mutan en su lugar bajo USVFS (evidencia C4 H1, C4-5 y brief
     de PR 2), así que el runner podría atribuirlo. Cambia §4.2/§4.5/§9/§6.5 y exige re-seco.
  2. **Producto:** que el runner busque el log también en
     `<mo2>\overwrite\CalienteTools\BodySlide\Log_BS.txt` cuando el físico falte/no cambie (PR de
     código; nuevo `main_sha`, exe y re-sello).
  3. **Otra base de ejecución:** lanzar el `BodySlide.exe` real desde una copia física **fuera** de
     las capas (como los sustitutos de PR 2), para que sus escrituras no pasen por el overwrite;
     cambia §3/§4.5 y debilita la propiedad «el mod BodySlide se siembra y restaura».

### B. MO2 reescribe metadatos suyos fuera de §9 → la restauración no devuelve el estado inicial exacto

- **Qué pasa:** al abrir/cerrar MO2 para la corrida, MO2 vació `profiles\N1\archives.txt` y reescribió
  `ModOrganizer.ini` (estado de UI). §11/§9 restaura las capas y las tres configs del mod BodySlide,
  pero no estos dos metadatos; el inventario sellable los incluye (como PR 2), así que
  `verificar_estado_inicial` queda `ok=false` por esos dos archivos aunque las 7 capas estén exactas.
- **Remedias posibles:** (a) que §9 reponga `profiles\N1\*` y `ModOrganizer.ini` desde una copia
  tomada al sellar (y que el inventario guarde esas copias); (b) re-capturar `ESTADO_INICIAL` después
  de un arranque «de calentamiento» de MO2, de modo que el baseline ya refleje lo que MO2 escribe;
  (c) declarar esos metadatos fuera del estado estricto (§4.5 solo enumera capas).

---

## 5. Incidentes y desvíos

1. **Escritura accidental en el `Data` físico (revertida).** Un diagnóstico manual del build señuelo
   invocó `BodySlide.exe` **sin `-t`**; BodySlide usó `GameDataPath` como destino y creó
   `skyrim\Data\Meshes\skyclaw_senuelo_p\femalebody_0.nif` y `_1.nif` (1.277.844 B cada uno,
   2026-12-08T17:58:03-03:00). Se detectó en la verificación previa de la corrida real
   (`sobran=2`, `faltan=0`), se retiraron y se verificó el `Data` completo: 22.987 archivos, sin
   faltantes ni sobrantes y hash completo igual al manifiesto (`estado_antes.json`: `ok=true` en las
   7 capas). **Es la única violación de «no escribir en el `Data` físico salvo en `N1-F-1`»**, fue
   transitoria y está revertida.
2. **Bug propio del verificador del arnés (corregido antes de la corrida).** La primera versión de
   `verificar_estado_inicial` mapeaba la capa `scratch` al manifiesto de `data`; se corrigió el mapeo
   antes de la corrida y se regeneraron `fixtures.json` y los hashes del arnés (por eso el hash del
   arnés en `fixtures.json` es el definitivo, no el de la primera pasada).
3. **Scripts del build señuelo:** primera versión con `Start-Process -ArgumentList` sin citar
   `SkyClaw N1` (el grupo se partía en dos argumentos) y con la ruta de `ShapeData` equivocada; los
   builds se repitieron con `ProcessStartInfo` y quoting correcto. El diagnóstico que causó el
   incidente 1 también salió de esta depuración.
4. **Log del build:** contiene rutas del perfil de Windows; queda fuera del repo y no se commitea.
5. **Ruido del broker al cerrar:** al bajar MO2, `asyncio` registró un
   `ConnectionResetError: [WinError 10054]` del pipe del bridge. Es de cierre (el worker ya había
   terminado limpio, `job_empty=True`), no afectó la corrida ni la restauración.
6. **Arranque de `N1-1` no ejecutado:** la corrida real de §6.5 no se cuenta como escenario; se
   etiqueta solo como corrida de lista blanca. No se completaron `COMPLETAR AL SELLAR` ni se selló.

---

## 6. Hashes para el sello (§11)

| Campo | Valor |
|---|---|
| `fecha_hora_sello_local` / `_utc` | `COMPLETAR AL SELLAR` (no se selló: hallazgos A y B) |
| `main_sha` | `9fec530a891961cb1f0fe581a7175f8bdf9edcd5` |
| `exe_sha256` / `exe_bytes` | `4ef6b49a65a276fab042c6a2780c12528469d18fc3ef7149a850d912c51c94dd` / `56.415.359` |
| `bridge_config_sha256` / `bundle_digest` | `3b59e030b850e9ee31b5491eb6fafab8803d1f7e46763e5d4122e38d30c288e2` / `40023718f8b95b62a4d224f68399422c52c50dc3ffb822dbccefbc92b1b742eb` |
| `grupo` / `preset` | `SkyClaw N1` / `SkyClaw N1` |
| SHA-256 de los XML del mod | `skyclaw_n1.xml` grupos `15238994c9b9ea0bec356db2d6900c076d8fc4000861cf56a726c4b9b46375c7`; presets `30b933881bf4f128d5a87bd9ebf0817393cb40461c8b1e206ac46aaf551919ee` |
| `estado_inicial_json_sha256` | `9be9f96856babacce22efe9ebcecd03b6a5f933f73d028e63720fa1abca2570e` |
| manifiestos por capa | los 7 de la tabla §2.6 |
| `senuelos_sha256` | P: `73755a33…629ce`, `d9f04fb1…387d7`; F: `1e3e92ed…e0cac`, `128fe61d…c36d8` |
| `config_xml_con_senuelo_sha256` | `d4d976327bd0806659f50e1552d4b16d44260776078fd0baae6340c9db33d96e` (6.005 B) |
| `seco_sha256` | `COMPLETAR AL SELLAR` (hash de este archivo al sellar) |
| `barrera_en_archivo` | `False` (releído; `bodyslide_service.py` `7913e9ba…`) |
| `worktree_git_status` | `?? docs/validation/2026-12-06_bodyslide_rig_n1/ESTADO_INICIAL.json`; `?? …/SECO_intento1_descartado.md`; `?? …/sha256sums/`; `?? …/SECO.md` (sin commitear) |
| `procesos_previos` | ninguno (sin MO2/BodySlide/OutfitStudio/SkyClawApp) |
| `hash_del_preregistro` | `COMPLETAR AL SELLAR` |

**No se debe sellar con los hallazgos A y B abiertos**: `N1-1` fallaría por A y la restauración no
reproduce el baseline por B.

---

## 7. Estado del rig al terminar

| Comprobación | Resultado |
|---|---|
| Capas (7) vs inventario | **todas iguales** (hash completo, incluido `Data` 18,6 GB) |
| `Output` / `Scratch` / `overwrite` | vacíos |
| Journals / cuarentena / `mo2\.skyclaw` / `*.rollback-*` | ninguno |
| Procesos del rig | ninguno |
| Perfil `N1` y mod `Sky-Claw N1 Catalogo` | presentes; perfil normalizado con MO2 2.5.2 |
| Señuelos | P en `senuelo_proyecto\`; F en `senuelo_data\` (fuera de capas); sin activar |
| Bridge | reinstalado, `worker_executable` = `exe_9fec530a\SkyClawApp.exe` |
| `profiles\N1\*` | 10/10 iguales al inventario (se repuso `archives.txt` desde `profiles\PR2`, mismo hash) |
| `ModOrganizer.ini` | **distinto** del inventario (estado de UI guardado por MO2); sin copia del contenido del inventario |
| `mo2\logs\mo_interface.log`, `home\.sky_claw\logs\sky_claw.log` | crecieron con las corridas (no son capas) |

---

## 8. Reproducción

```powershell
# Exe: git archive 9fec530a + venv controlado + PyInstaller; luego instalación y bridge
G:\Tests_Agentes\lead\bodyslide_rig_n1\scripts\finalize_exe_n1_enmienda.ps1
<exe>\SkyClawApp.exe --mode install-vfs-bridge --mo2-root G:\SkyClaw_Rigs\BodySlide_Rig\mo2

# Creación del mod y los señuelos; apertura de MO2; inventario inicial
G:\Tests_Agentes\lead\bodyslide_rig_n1\scripts\prep_01_mod_y_senuelos.ps1
G:\Tests_Agentes\lead\bodyslide_rig_n1\scripts\prep_02_abrir_mo2_n1.ps1
G:\Tests_Agentes\lead\bodyslide_rig_n1\exe_9fec530a\bvenv2\Scripts\python.exe `
  G:\Tests_Agentes\lead\bodyslide_rig_n1\scripts\prep_03_inventario.py

# Seco §6.1 (catálogo, sin spawn)
G:\Tests_Agentes\lead\bodyslide_rig_n1\exe_9fec530a\bvenv2\Scripts\python.exe `
  G:\Tests_Agentes\lead\bodyslide_rig_n1\seco_lead\seco_n1_enmienda.py

# Seco §6.2 (señuelos con BodySlide real fuera del rig)
G:\Tests_Agentes\lead\bodyslide_rig_n1\scripts\seco_02_decoy_gui.ps1

# Seco §6.3/§6.4/§6.5 (arnés local): fixtures, corrida real + lista blanca + restauración
$py = 'G:\Tests_Agentes\lead\bodyslide_rig_n1\exe_9fec530a\bvenv2\Scripts\python.exe'
$h  = 'G:\Tests_Agentes\lead\bodyslide_rig_n1\harness\orquestador.py'
& $py $h --modo fixtures
& $py $h --modo whitelist
& $py $h --modo estado
```

Evidencia cruda local (no se commitea): `G:\Tests_Agentes\lead\bodyslide_rig_n1\seco\` y
`…\seco_lead\`. En el repo quedan, sin commitear, `ESTADO_INICIAL.json`, `sha256sums/*.sha256`,
`prep__mo_interface.log` y este `SECO.md`.

---

## Anexo A — Contenido exacto de los dos XML de `Sky-Claw N1 Catalogo`

`CalienteTools\BodySlide\SliderGroups\skyclaw_n1.xml` (147 B, UTF-8 sin BOM, LF):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<SliderGroups>
    <Group name="SkyClaw N1">
        <Member name="CBBE Body"/>
    </Group>
</SliderGroups>
```

`CalienteTools\BodySlide\SliderPresets\skyclaw_n1.xml` (2.418 B, UTF-8 sin BOM, LF) — el `<Preset>` es
copia literal de los 42 `SetSlider` de `CBBE Curvy`, con `set="CBBE Body"` y el grupo renombrados:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<SliderPresets>
    <Preset name="SkyClaw N1" set="CBBE Body"><Group name="SkyClaw N1" /><SetSlider name="AppleCheeks" size="big" value="35" /><SetSlider name="Arms" size="big" value="30" /><SetSlider name="Arms" size="small" value="50" /><SetSlider name="Back" size="big" value="25" /><SetSlider name="BigButt" size="big" value="15" /><SetSlider name="BreastCenter" size="big" value="20" /><SetSlider name="BreastGravity2" size="big" value="30" /><SetSlider name="BreastGravity2" size="small" value="10" /><SetSlider name="BreastTopSlope" size="big" value="40" /><SetSlider name="BreastTopSlope" size="small" value="20" /><SetSlider name="Breasts" size="big" value="80" /><SetSlider name="BreastsTogether" size="big" value="35" /><SetSlider name="BreastsTogether" size="small" value="25" /><SetSlider name="Butt" size="big" value="80" /><SetSlider name="Butt" size="small" value="50" /><SetSlider name="ButtCrack" size="big" value="80" /><SetSlider name="ButtCrack" size="small" value="80" /><SetSlider name="CalfSize" size="big" value="45" /><SetSlider name="CalfSmooth" size="big" value="100" /><SetSlider name="CalfSmooth" size="small" value="100" /><SetSlider name="ChestWidth" size="big" value="20" /><SetSlider name="CrotchBack" size="big" value="30" /><SetSlider name="CrotchBack" size="small" value="25" /><SetSlider name="HipForward" size="big" value="45" /><SetSlider name="HipForward" size="small" value="35" /><SetSlider name="HipUpperWidth" size="big" value="25" /><SetSlider name="HipUpperWidth" size="small" value="25" /><SetSlider name="LegsThin" size="small" value="25" /><SetSlider name="NippleDown" size="big" value="10" /><SetSlider name="NippleDown" size="small" value="20" /><SetSlider name="NippleSize" size="big" value="50" /><SetSlider name="NippleSize" size="small" value="50" /><SetSlider name="NippleTip" size="big" value="10" /><SetSlider name="NippleTip" size="small" value="10" /><SetSlider name="ShoulderWidth" size="big" value="30" /><SetSlider name="ShoulderWidth" size="small" value="60" /><SetSlider name="SlimThighs" size="small" value="10" /><SetSlider name="Thighs" size="big" value="25" /><SetSlider name="TummyTuck" size="small" value="20" /><SetSlider name="WaistHeight" size="big" value="15" /><SetSlider name="WaistHeight" size="small" value="15" /><SetSlider name="WideWaistLine" size="small" value="20" /></Preset>
</SliderPresets>
```

## Anexo B — Evidencia principal

| Artefacto | SHA-256 |
|---|---|
| `seco_lead\seco_n1_enmienda.py` | `28487ae5f9d6d3ce5135b6406a3ce814df4a8e55ee4a832b2267cb45443237e8` |
| `seco_lead\tmp_enmienda\informe.json` | `ed4ccc2870b34bac7012aa80951348381e457759832d13a3ca50d7f54f830771` |
| `seco\fixtures.json` | `1870668ea144636cdc6bc307cfcf510fee3fbb0db2ff081b3f9731254a526def` |
| `seco\decoy_build\resumen.json` | `295f78f1de0718d72a55249a603c60f5f215833eeb251bc39d941e75867d8188` |
| `seco\corrida_real\resultado_servicio.json` | `7e8a3a917f5a18a66a476425fa153772d1990dc7b7eb0714ff2afcdbf78c5bce` |
| `seco\corrida_real\manifiesto.json` (espía) | `2c3fb376441fbf253d77b099ab8448825b66f1aef6a9a6e75d1a7121d5aca1a9` |
| `seco\corrida_real\cambios.json` | `7c5060e7eaa16ae4d7b6858ef28050936a0b1ad2db5f61b90c53b79ef4579787` |
| `seco\corrida_real\whitelist.json` | `87ac180d1ed9f7028d89ecb9f2cbfd143baad8d8b0526e64efaf44eeff450255` |
| `seco\corrida_real\restauracion.json` | `4d5c82e71103c1436195e947d9071cc9427d9802659c13a3a7d2658760ad6aa8` |
| `seco\corrida_real\logs\BodySlide__Log_BS.txt` | `9d476adb1c71cf733fdfc53d08cfd3ce02fd669e344b1c65d66590560a3818fc` |
