# Informe de revisión del prompt — sondeo C4 (BodySlide bajo USVFS)

| Dato | Valor |
|---|---|
| Fecha | 2026-12-01, 19:45 −03 (America/Montevideo) |
| Revisor | `lead` (agente operador), a pedido del propietario |
| Objeto revisado | `GUIA_DEL_OPERADOR.md`, `PREREGISTRO.md`, `scripts/bodyslide_sondeo_c4.py` en `8991c988` (`d0bf540e`, ya en `origin/main`) |
| Método | Lectura del fuente de BodySlide 6.2.0, inspección del paquete y del rig, `7z l`, hashes. **No se ejecutó BodySlide ni MO2 y no se escribió en el rig.** |
| Veredicto | **NO CORRER COMO ESTÁ.** 5 bloqueos, 9 defectos y 3 riesgos. Guía y preregistro corregidos en este mismo directorio. |

El objetivo del prompt es bueno y el script está sano (13/13 tests en verde). El problema no es
el instrumento: es que **el procedimiento no puede alcanzar los estados que el preregistro
define**, pide un binario que no existe en la versión elegida, y en dos puntos mide una variable
distinta de la que cree medir. Abajo va cada hallazgo con la cita, la evidencia y la corrección.

---

## 1. Qué se auditó

| Artefacto | Dato verificado | Cómo |
|---|---|---|
| Paquete BodySlide | `BodySlide and Outfit Studio - v6.2.0 201 6.2.0 2026-11-21T21-35Z xDLPwUPQK.7z` · **14.822.105 B** · SHA-256 `F3C1AB6A6DD9D544BB0DFDC12F62CD5C89FFAF8994849BA6FD3A2A0FD994032D` | `Get-FileHash` |
| Contenido del paquete | `CalienteTools/BodySlide/{BodySlide.exe, OutfitStudio.exe, Config.xml, ReadMe.txt, lang, res, SliderSets, ShapeData, SliderPresets, SliderGroups, SliderCategories, Automations, PoseData, RefTemplates}` + `FOMod/info.xml` + `Textures` | `7z l` |
| `BodySlide.exe` | 30.325.760 B · SHA-256 `356A6B79DE9EFE5ECBF5CAD136193DD1F29EF21E5B7976F7981C889139445A3A` | `Get-FileHash` |
| `Config.xml` del paquete | 5.899 B · SHA-256 `5066D2DEA0EADB3D9CEBCEB00699822D4BCBA30DC9ED4E354DA91403FD64D903` · `TargetGame=-1`, `GameDataPath`, `OutputDataPath`, `ProjectPath` vacíos, `LogLevel=3` | lectura |
| FOMod | Ousnius, versión 6.2.0, `nexusmods.com/skyrimspecialedition/mods/201`; fuente GPLv3 | `FOMod/info.xml`, `LICENSE` |
| MO2 disponible | **2.5.2**, `gamePath=G:\SkyClaw_R0_Rig_G\skyrim`, perfil `NGIO_Smoke`; no hay instalador ni archivo de MO2 aparte | `ModOrganizer.ini` |
| Skyrim del R0 | 22.992 archivos · **17,36 GB** · `SkyrimSE.exe` + `Data` + `skse64` | medición |
| Checkout | `d0bf540e` contenido en `origin/main` (`ffcaafc2`); los tres archivos del C4 existen en `8991c988` y no difieren de `origin/main` | `git` |
| Script | `13 passed` en `tests/test_bodyslide_sondeo_c4.py` | `pytest` |

---

## 2. Bloqueos (impiden correr el sondeo tal como está escrito)

### B-1 🔴 No hay slider set: `-gbuild "CBBE"` no compila nada y H4 queda vacua

**Dice el prompt** (preregistro, versión original): `-gbuild "<grupo>" -t "...\c4_staging\<corrida>" -tri`.
Y la guía (paso 5) deja el slider set como “uno sintético propio, o uno de un mod cuya licencia
permita uso local”.

**Evidencia.**
- El paquete instala `CalienteTools\BodySlide\SliderSets\` y `ShapeData\` **vacíos**. El único
  `SliderSets` que existe en todo el rig es ese, y está vacío.
- `G:\SkyClaw_R0_Rig_G\mo2\mods` tiene nueve mods (DynDOLOD, NGIO, R0 Canary, TexGen…) y
  **ninguno** aporta `CalienteTools` ni un body. Búsqueda recursiva: 0 resultados fuera del paquete.
- El propio producto asume CBBE como grupo por defecto: `group: str = "CBBE"`
  (`sky_claw/app/agent/tools/system_tools.py:812`, `schemas.py:403`, `__init__.py:635`). Es decir:
  el argv del preregistro da por instalado algo que el rig no tiene.

**Por qué importa.** Sin un outfit en el grupo, BodySlide termina con código 0 sin compilar nada.
No hay mallas en el staging, y el preregistro exige `mallas_nuevas.staging` no vacío para que H4
sea PASS. Las seis corridas producirían evidencia vacua para H4 y la mitad de H1–H3.

**Corrección aplicada.** Fase 0.5 pasa a ser una decisión explícita (CBBE/3BA del propietario o un
set sintético), con el **grupo exacto** anotado antes del sello y una validación en el
calentamiento: si el grupo no aparece o no tiene outfits, **no se sella**. Se agrega además el
criterio “corrida inválida si el staging queda vacío”.

### B-2 🔴 El estado “presentes” no existe en el paquete, y el primer arranque abre el diálogo de Setup

**Dice el preregistro** (versión original, definición de estados): archivos **presentes** =
`Config.xml`, `BodySlide.xml` y `BuildSelection.xml` en el mod; ausentes = se retiran.

**Evidencia.**
- El paquete trae **solo `Config.xml`**. No hay `BodySlide.xml`, ni `BuildSelection.xml`, ni
  `Log_BS.txt` (listado del `.7z`).
- `Config.xml` trae `TargetGame=-1` y `GameDataPath` vacío.
- `BodySlideApp::OnInit` → `SetDefaultConfig()`: si `TargetGame == -1` llama a `ShowSetup()`
  (`src/bodyslide/BodySlideApp.cpp:620-625`), que es modal y se abre **antes** de construir la
  ventana y antes de `CommandLineBuild()`.
- `AppSetup::ShowSetup` escribe `Config.xml` al aceptar (`src/ui/AppSetup.cpp:106-109`).
- Al cerrar, `BodySlideFrame::OnClose` reescribe `BodySlide.xml` sin condición
  (`src/bodyslide/BodySlideFrame.cpp:307` y `:345`).

**Por qué importa.** No se puede llegar a C4-1 (“presentes”) sin una corrida previa que cree
`BodySlide.xml` (y, con build, `BuildSelection.xml`). Y esa corrida previa, si no está prevista,
contamina la captura `antes` y reescribe `Config.xml` en medio del experimento. Tal como está, la
C4-1 siempre incluye un cambio de `Config.xml` que no tiene nada que ver con H1.

El mismo problema, espejado, en las corridas “ausentes”: si a C4-3/C4-4 se les quita `Config.xml`,
BodySlide vuelve a abrir el diálogo de Setup y lo reescribe; la corrida mediría la escritura del
diálogo, no la del build. Por eso “ausentes” se redefine sobre `BodySlide.xml` y
`BuildSelection.xml`, y `Config.xml` se conserva.

**Corrección aplicada.** Fase 0.8 nueva: **corrida de calentamiento** (sin `-b`, sin `-t`) que fija
`TargetGame`/`GameDataPath`, crea `BodySlide.xml`, valida el grupo y produce la **foto canónica**
`backup/presentes/` con manifiesto y con la capa donde quedó cada archivo. C4-1/C4-2 exigen esos
tres archivos **en el mod** (se copian ahí si el calentamiento los creó en overwrite). “Ausentes”
pasa a ser “sin `BodySlide.xml` ni `BuildSelection.xml` en el mod”, conservando `Config.xml` para
no reabrir el diálogo de Setup.

### B-3 🔴 Fase 0.3 no dice de dónde sale MO2; copiar el MO2 del R0 arrastra `gamePath` y perfil ajenos

**Dice la guía** (paso 3): “MO2 portable en `G:\SkyClaw_Rigs\BodySlide_Rig\mo2` (`portable.txt`),
con un perfil nuevo `C4` y `gamePath` apuntando al Skyrim del paso 2”.

**Evidencia.** No hay instalador de MO2 en el rig. Lo único disponible es
`G:\SkyClaw_R0_Rig_G\mo2` (2.5.2) con `gamePath=G:\SkyClaw_R0_Rig_G\skyrim`, perfil `NGIO_Smoke`,
`mods/` con nueve mods y ejecutables personalizados. Copiarlo entero reproduce exactamente lo que
P-5 prohíbe: compartir `gamePath` y estado con el rig de R0.

**Corrección aplicada.** Comando `robocopy` que copia **solo los binarios** de MO2 (excluye
`mods profiles overwrite downloads logs crashDumps webcache tools_dyndolod` y
`ModOrganizer.ini`) y quita los plugins `mo2aibridge`/`skyclaw_bridge`, instancia nueva con
`gamePath` verificado y perfil `C4` (en este rig quedó pre-sembrada y comprobada por el título
`Skyrim Special Edition - Portable - C4`), más **dos verificaciones**: `gamePath` nuevo y ausencia
de cualquier ruta del R0 en el ini.

### B-4 🔴 P-5: el artefacto no tiene procedencia registrada

**Dice la guía** (paso 4): “antes de descargarlo, pasame archivo, origen, versión, licencia y
tamaño y lo autorizás por escrito (P-5)”.

**Evidencia.** El `.7z` está en `G:\SkyClaw_R0_Rig_G\Body slide\` (creado 2026-12-01 18:31:15). Su
Mark-of-the-Web (`Zone.Identifier`) registra el canal: `ZoneId=3`,
`ReferrerUrl=https://www.nexusmods.com/`, `HostUrl=https://cf-files.nexusmods.com/cdn/...&user_id=207416661`.
El zip de fuentes registra `codeload.github.com/ousnius/BodySlide-and-Outfit-Studio` (rama `dev`).
La MOTW prueba el canal y la cuenta, no la persona: lo descargó la otra sesión, no este revisor.

**Por qué importa.** P-5 no pide un archivo cualquiera: pide autorizar **ese** archivo. Si mañana
aparece otro `.7z` con el mismo nombre y otro hash, el rig habría corrido con un binario no
autorizado.

**Corrección aplicada.** Tabla de registro del artefacto en la guía (archivo, origen Nexus 201,
versión 6.2.0, licencia GPLv3, tamaño, SHA-256 del `.7z`, SHA-256 del `.exe` y del `Config.xml`),
con la regla: si el hash no coincide, **no se instala**. Se agrega la MOTW como prueba de canal. La
autorización por escrito sigue siendo del propietario y queda como decisión pendiente (§6).

### B-5 🔴 H3 no es falsable con el argv preregistrado: `-t` deja al overwrite sin escrituras que observar

**Dice el preregistro** (H3): “Con el overwrite forzado al scratch, todo archivo nuevo va al
scratch y el overwrite global no cambia”. Y el argv de las cuatro corridas incluye `-t`.

**Evidencia (fuente).**
- `-t` fija `cmdTargetDir` (`src/bodyslide/BodySlideApp.cpp:283-289`) y ese valor se pasa al build
  (`BodySlideAppBuild.cpp:1488`); las mallas se escriben en
  `targetDir + <OutputPath>/<OutputFile>` (`BodySlideAppBuild.cpp:486`).
- Sin `-t`, el destino es `GetOutputDataPath()`, que es `OutputDataPath` o, si está vacío,
  `GameDataPath` (`BodySlideAppOutfits.cpp:237-239`). `Config.xml` del paquete tiene ambos vacíos.
- Con `-t`, la corrida **no escribe nada dentro del árbol de `Data`**: los cuatro archivos de app
  van a `AppDir` y las mallas al staging. La tilde “Create files in mod instead of overwrite”
  sustituye el destino de las escrituras que el VFS manda al overwrite; si no hay ninguna, no hay
  nada que redirigir.

**Por qué importa.** C4-2 y C4-4 pueden dar “overwrite sin cambios” y H3 quedaría **PASS sin haber
probado la tilde**: un falso positivo de manual.

**Corrección aplicada.** El preregistro ahora dice que H3 **no se evalúa** en C4-2/C4-4 y agrega
dos corridas de control **sin `-t`** (C4-5 normal, C4-6 forzado al scratch), que son las únicas
donde la tilde tiene algo que mover. Si el propietario no autoriza esas dos corridas, H3 se
informa `NO_VERIFICADO`.

---

## 3. Defectos (no impiden correr, pero están mal)

### E-1 🟠 `BodySlide x64.exe` no existe en 6.2.0

**Dice la guía** (paso 4): “Anotá el SHA-256 de `BodySlide x64.exe`”. **Dice el preregistro**
(versión original): `BodySlide x64.exe`.

**Evidencia.** El `.7z` trae `CalienteTools\BodySlide\BodySlide.exe` (30.325.760 B) y
`OutfitStudio.exe`; no hay ningún `x64`. El workflow de release copia
`build/windows-x64-relwithdebinfo/.../BodySlide.exe` a la raíz del paquete
(`.github/workflows/cmake-release.yml`). El sufijo `x64` era de la serie 5.x.

**Corrección aplicada.** Ambos documentos dicen `BodySlide.exe` y el preregistro apunta el
ejecutable de MO2 a ese nombre.

### E-2 🟠 C4-1 vs C4-2 no aíslan la variable que dicen aislar

**Dice el preregistro** (matriz): C4-1 normal vs C4-2 forzado al scratch, para ver si los cambios
de los cuatro archivos se mueven de capa.

**Evidencia (fuente).** Los cuatro archivos se leen y escriben en `AppDir`, que el programa deriva
de `wxStandardPaths::Get().GetExecutablePath()` (`BodySlideApp.cpp:62-70`), no de `GameDataPath`.
`Log_BS.txt` y `Config.xml` se abren en ese directorio; `BodySlide.xml` se guarda con
`Config["AppDir"] + "/BodySlide.xml"` (`BodySlideFrame.cpp:345`); `BuildSelection.xml` igual
(`BodySlideAppBuildRecords.cpp:19-21`). El producto ya lo asume: el runner lee
`exe.parent / "Log_BS.txt"` (`sky_claw/local/tools/bodyslide_runner.py:267`) y siembra
`exe_dir / "Config.xml"` (`bodyslide_config.py:113`).

Lo único que el fuente **no** fija es qué devuelve `GetExecutablePath()` bajo USVFS: la ruta real
del mod o la virtual `<Data>\CalienteTools\BodySlide`. Eso es exactamente lo que el sondeo debe
medir, y está bien que lo mida. El defecto es de redacción: la matriz da por hecho que la tilde
mueve esos archivos.

**Corrección aplicada.** El preregistro exige registrar **la capa de `AppDir`** que reporte el log
(§4) y dice explícitamente que, si `AppDir` resuelve al mod, H1 se cumple por construcción y H3
sobre esos archivos no se evalúa en C4-2/C4-4; la tilde solo se evalúa en C4-5/C4-6 sobre mallas.

### E-3 🟠 Falta la evidencia que el propio BodySlide escribe: la ruta efectiva

**Dice la guía** (paso 4 de Fase 1): “esperá que BodySlide termine y cerrá MO2”. El preregistro
pide copiar `Log_BS.txt` a `logs/`, pero no dice qué leer de él.

**Evidencia (fuente).** En el arranque, BodySlide loguea:
- `Working directory: …` y `Executable directory: …` (`BodySlideApp.cpp:97-98`),
- `Registry game data path: …` si tomó la ruta del registro (`:634`),
- `Game data path in config: …` (`:647`) y `Project path in config: …` (`:654`).

**Por qué importa.** Es la única prueba de **lectura** del sondeo y, además, el guardia contra la
instalación real: si `Game data path` no es el Skyrim del rig, la corrida escribió en otro lado y
hay que parar. Hoy el prompt no lo mira.

**Corrección aplicada.** Cada corrida copia las primeras líneas del `Log_BS.txt` a
`logs/c4-<n>.log` y transcribe esas cuatro líneas al registro. Si `Game data path` no es
`G:\SkyClaw_Rigs\BodySlide_Rig\skyrim\Data`, la corrida se invalida.

### E-4 🟠 El sello SHA no usa el formato del repo y no es verificable con `sha256sum`

**Dice la guía** (paso 1): `certutil -hashfile … > …\PREREGISTRO.md.sha256`.

**Evidencia.** `certutil` escribe tres líneas (cabecera con la ruta, hash y “CertUtil: … completed
successfully”). El sello de la ronda anterior, que es la convención del repo, es de **82 bytes** y
una sola línea: `fb76fec2…a09e06 *PREREGISTRO.md`
(`docs/validation/2026-11-21_r0_recertificacion/PREREGISTRO.md.sha256`).

**Corrección aplicada.** Comando `for /f` que escribe solo el hash y le agrega ` *PREREGISTRO.md`,
más la verificación con `type`. Queda en formato `sha256sum -c`. Probado en un directorio temporal:
produce **82 bytes** idénticos en forma al sello de la ronda anterior y el hash verifica por
`Get-FileHash`. (Detalle: sin espacio antes de `>`, o `cmd` agrega un espacio final.)

### E-5 🟠 El backup mete 74 MiB de binarios en el repo

**Dice la guía** (paso 7): copiar `mods\BodySlide and Outfit Studio\CalienteTools\BodySlide\` a
`docs\validation\2026-11-29_bodyslide_c4\backup\`.

**Evidencia.** Esa carpeta contiene `BodySlide.exe` (30,3 MB) y `OutfitStudio.exe` (47,6 MB):
**74,4 MiB**. Todo `docs/validation` pesa 8,1 MB en 371 archivos. El `backup/` de la ronda
anterior solo guarda manifiestos JSON.

**Corrección aplicada.** El backup guarda **solo** `Config.xml`, `BodySlide.xml` y
`BuildSelection.xml` (los que el sondeo necesita restaurar) más `manifest.sha256`; los `.exe` se
verifican por hash contra el registro del artefacto y no se copian.

### E-6 🟡 La regla de parada “no contacto con `G:\SkyClaw_R0_Rig_G`” choca con Fase 0.2

La Fase 0.2 copia desde ese rig. La regla de parada es para las corridas. Corregido: “durante
Fase 1, ningún proceso del sondeo lee ni escribe en `G:\SkyClaw_R0_Rig_G`; la única lectura
autorizada es la copia de Fase 0.2, hecha antes de la primera captura”.

### E-7 🟡 `set SKYCLAW_ISOLATED=1` no lo lee el script

`bodyslide_sondeo_c4.py` solo usa la biblioteca estándar y no consulta esa variable; `python -I`
ignora variables `PYTHON*`, no esta. No hace daño, pero sugiere un aislamiento que no existe.
Corregido: se quitó del bloque de comandos. Si se conserva por higiene del entorno, no es una
garantía del script.

### E-8 🟡 `-gbuild` con un grupo inexistente “termina bien”

BodySlide registra el error por log y sale con 0. Sin el chequeo de staging (B-1), el operador
vería una corrida exitosa sin mallas. Corregido con el criterio de corrida inválida.

### E-9 🟠 La matriz esperaba `Log_BS.txt` en el overwrite y H1 lo esperaba en el mod

**Dice el preregistro**: en la matriz (C4-1), “`Log_BS.txt` creado en el overwrite”; en H1, que el
log “se espera que se cree ahí”, o sea en el mod. Es el mismo archivo y el mismo `AppDir`: no puede
estar en los dos.

**Evidencia.** `Log_BS.txt` se abre en `AppDir` (`src/bodyslide/BodySlideApp.cpp:70`), el mismo
directorio que `BodySlide.xml` y `BuildSelection.xml`; no hay ningún camino que lo mande al
overwrite.

**Corrección aplicada.** La matriz ya no afirma una capa para el log: C4-1 espera los cuatro
archivos en `mod_bodyslide`. Si el log aparece en el overwrite, es evidencia de que `AppDir`
resolvió al árbol virtual, y se registra como tal.

---

## 4. Riesgos

### R-1 🔴 El diálogo de Setup propone la instalación real

`AppSetup::ShowSetup` prerellena cada `wxDirPickerCtrl` con `GameUtil::GetGameDataPath(game)`, que
lee `GameDataPaths/<juego>` y, si no está, **HKLM** (`src/ui/AppSetup.cpp:80-86`,
`src/utils/GameUtil.cpp:29-40`). Como el paquete trae `GameDataPath` vacío, el primer diálogo
propone el Skyrim real del propietario. Un clic apurado manda las escrituras del build a la
instalación real.

**Mitigación aplicada en la guía:** antes de aceptar el diálogo, verificar que la ruta sea
`G:\SkyClaw_Rigs\BodySlide_Rig\skyrim\Data`; el calentamiento se revisa en el log antes de la
primera captura.

### R-2 🟡 El log rota cada 4 corridas

`Log::Initialize` cuenta firmas `[#Log` y, a la cuarta, reescribe el archivo conservando las
últimas (`src/utils/Log.cpp:20-90`). El hash de `Log_BS.txt` no es comparable entre corridas
distantes: copiarlo a `logs/` después de **cada** corrida, como ya pide el preregistro.

### R-3 🟡 Un diálogo modal cuelga la corrida y el operador puede confundirlo con un cuelgue

Sin `-q`, cualquier conflicto de salida o fallo abre diálogo. El preregistro lo prevé (“se
registra tal cual”), pero la guía no dice qué hacer: se cierra el diálogo, se registra la captura
y la corrida **no** se reintenta con otros argumentos.

---

## 5. Correcciones aplicadas en este mismo directorio

| Archivo | Cambio |
|---|---|
| `GUIA_DEL_OPERADOR.md` | v2: MO2 con origen y verificaciones; registro P-5 del artefacto; slider set como decisión con validación; backup sin binarios; **Fase 0.8 calentamiento y foto canónica**; guardia de `GameDataPath`; sello en formato `sha256sum`; Fase 1 con seis corridas y **un ejecutable de MO2 por corrida** (no dos compartidos); criterio de corrida inválida; aclaración de la regla de parada |
| `PREREGISTRO.md` | nombre del binario; definición de estados contra el calentamiento (C4-1/C4-2 con los tres archivos en el mod; ausentes sin `BodySlide.xml` ni `BuildSelection.xml`, conservando `Config.xml`); campo “capa de `AppDir`”; H3 solo evaluable en C4-5/C4-6; matriz con dos corridas de control y sin la capa errónea del log; evidencia del log; criterio de corrida inválida y renumeración; nota de revisión |
| `scripts/bodyslide_sondeo_c4.py` | **sin cambios**: 13/13 tests en verde; cubre capas, inventario completo, `otros_mods`, staging y no-pisar |

Las correcciones no cambian las hipótesis H1, H2, H4 ni H5; acotan H3 y hacen alcanzables los
estados que el propio preregistro exige.

---

## 6. Decisiones que necesito del propietario antes de sellar

1. **Autorización P-5 del artefacto**: confirmar que el `.7z` con SHA-256
   `F3C1AB6A…D994032D` es el autorizado (o indicar cuál). Sin eso no se instala.
2. **Slider set**: ¿CBBE/3BA ya instalado en otro perfil, o descarga autorizada, o set sintético?
   Con el **nombre exacto del grupo**. Sin esto B-1 no se cierra.
3. **Corridas de control C4-5/C4-6** (dos ejecuciones más, sin `-t`): ¿se autorizan? Si no, H3
   queda `NO_VERIFICADO` y D3 sigue siendo hipótesis.
4. **Espacio y ventana**: la copia del Skyrim son 17,36 GB y el calentamiento necesita que el
   propietario acepte un diálogo modal. ¿Se hace ahora?

---

## 7. Qué NO cubre esta revisión

- No ejecuté BodySlide ni MO2: **no sé todavía** qué devuelve `GetExecutablePath()` bajo USVFS.
  Eso lo responde el sondeo, no este informe.
- No verifiqué el comportamiento de la tilde “Create files in mod instead of overwrite” en 2.5.2
  más allá de su semántica documentada; C4-5/C4-6 lo miden.
- No revisé Fase 2 (N1, A1, A2, A7, A13/A14, A16) ni el rig de Synthesis.
- No verifiqué licencias de CBBE/3BA: el preregistro exige anotarlas y eso queda del propietario.

---

## Anexo A — evidencia reproducible

```text
# paquete
Get-FileHash -LiteralPath "<...>.7z" -Algorithm SHA256
F3C1AB6A6DD9D544BB0DFDC12F62CD5C89FFAF8994849BA6FD3A2A0FD994032D   14.822.105 B

# binario y config del paquete
BodySlide.exe  356A6B79DE9EFE5ECBF5CAD136193DD1F29EF21E5B7976F7981C889139445A3A   30.325.760 B
Config.xml     5066D2DEA0EADB3D9CEBCEB00699822D4BCBA30DC9ED4E354DA91403FD64D903        5.899 B

# listado del paquete (extracto)
2026-11-21 18:25:59  ....A  30325760  CalienteTools\BodySlide\BodySlide.exe
2026-05-31 13:05:18  ....A      5899  CalienteTools\BodySlide\Config.xml

# SliderSets y ShapeData del paquete, verificados con Get-ChildItem: sin archivos

# MO2 del R0
version=2.5.2
gamePath=@ByteArray(G:\\SkyClaw_R0_Rig_G\\skyrim)
selected_profile=@ByteArray(NGIO_Smoke)

# Skyrim del R0
22.992 archivos, 17,36 GB      G: libre 315,7 GB

# sello de la ronda anterior (formato del repo, 82 B)
fb76fec21d7f6f5e91ccdfca281aeb840ad40898732b8f03d01e627606a09e06 *PREREGISTRO.md

# procedencia del .7z (Zone.Identifier / Mark-of-the-Web)
ZoneId=3
ReferrerUrl=https://www.nexusmods.com/
HostUrl=https://cf-files.nexusmods.com/cdn/17/cd/25/...&user_id=207416661

# procedencia del fuente (Zone.Identifier del zip)
HostUrl=https://codeload.github.com/ousnius/BodySlide-and-Outfit-Studio/zip/refs/heads/dev
```

## Anexo B — por qué `AppDir` es la clave (traza del fuente)

1. `BodySlideApp::OnInit` calcula `dataDir = dirname(GetExecutablePath())` y carga
   `Config.xml`, `BodySlide.xml` y `Log_BS.txt` desde ahí (`BodySlideApp.cpp:62-70`).
2. `BodySlideFrame::OnClose` guarda `BodySlide.xml` en `Config["AppDir"]` (`BodySlideFrame.cpp:345`).
3. `GetBuildSelection` usa `Config["AppDir"] + "/BuildSelection.xml"`
   (`BodySlideAppBuildRecords.cpp:19-21`).
4. `ProjectUtil::GetProjectPath` es otra cosa: `ProjectPath`, si no `AppDir` con `SliderSets`, si no
   `GameDataPath/CalienteTools/BodySlide` (`ProjectUtil.cpp:12-25`).
5. `GetOutputDataPath` = `OutputDataPath` o `GameDataPath` (`BodySlideAppOutfits.cpp:237-239`).

Conclusión: **cuatro archivos van con el ejecutable; las mallas van al data path o al `-t`.**
La tilde de MO2 solo puede tocar lo segundo. Cualquier lectura de H1/H3 que ignore esa separación
va a confundir “no cambió” con “no se probó”.

## Addendum 2026-12-02 — el sondeo se ejecutó

Se corrieron las seis celdas con el runner `moshortcut` (ver `RESULTADOS_C4.md`). Dos correcciones
a este informe:

- **E-9 estaba al revés:** cuando `Log_BS.txt` falta (todas las corridas), se crea en el
  overwrite o en el scratch, no en el mod. La matriz original del preregistro acertaba; la
  corrección v2 introdujo esa expectativa equivocada.
- **“Presente” implica write-through:** los archivos que ya existen en un mod se escriben **en ese
  mod**; solo los nuevos van al overwrite o al scratch forzado. H1 y H2 se cumplen, pero D3 no
  protege los archivos existentes.

Además, el arnés necesita `GameDataPath` con barra final: sin ella, los builds sin `-t` escriben en
`skyrim\Datameshes` (concatenación `Data` + `meshes\...`).
