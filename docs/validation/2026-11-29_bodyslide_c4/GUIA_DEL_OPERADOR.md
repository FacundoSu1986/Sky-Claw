# Guía del operador — rig de BodySlide (v2)

> **Estado 2026-12-03: histórico.** C4 ya corrió (ver `RESULTADOS_C4.md`); esta guía y el
> `PREREGISTRO.md` quedan como registro de lo que se hizo y **no se reescriben**. La review de #1059
> dejó correcciones válidas para una **próxima** corrida, que pasan al preregistro del rig completo
> (brief §13.8):
>
> 1. El calentamiento no compila, así que no genera `BuildSelection.xml`: el respaldo de
>    `backup/presentes/` necesita un build previo.
> 2. Verificar el scratch en la **primera** entrada habilitada de `modlist.txt` (MO2 lo escribe de
>    mayor a menor prioridad; contrato de `read_enabled_mods`).
> 3. Correr sin `-t` solo con destinos nuevos: si el mod de cuerpo ya aporta una malla de salida, la
>    corrida escribe en ese mod.
> 4. Crear el directorio de evidencia (`logs/`) antes de copiar los logs.
> 5. Generar `backup/presentes/manifest.sha256` dentro del procedimiento, y guardarlo sin BOM.
> 6. Fijar `SKYCLAW_ISOLATED=1` para todo proceso de Sky-Claw del rig.
> 7. Retirar `Log_BS.txt` también del mod de BodySlide antes de cada corrida.
> 8. Refutar H3 ante **cualquier** cambio en el overwrite, no solo ante mallas nuevas.
> 9. Aclarar que los controles sin `-t` (C4-5/C4-6) no usan el argv de producción
>    (`construir_argv` siempre emite `-t`).
> 10. Inventariar las mallas en **todos** los mods proveedores y restaurarlas entre corridas
>     (ver «Límites de la evidencia» en `RESULTADOS_C4.md`).

> **Audiencia:** el propietario, que corre el rig en su Windows.
>
> **Cuándo:** el sondeo C4 se puede correr **ya**: no depende de 2d-2. El rig completo (N1, A1,
> A2, A7, A13/A14, A16) va **después** de que 2d-2 esté mergeado.
>
> **Revisión 2026-12-01.** Esta versión corrige el prompt original; el detalle de cada corrección y
> su evidencia está en [INFORME_REVISION_PROMPT.md](INFORME_REVISION_PROMPT.md). Si algo no
> coincide con `PREREGISTRO.md`, manda el informe hasta que el preregistro se selle.

## Fase 0 — Preparar el rig (una vez)

Todos los comandos son de **`cmd.exe`** y se corren desde la raíz de tu checkout de Sky-Claw, salvo
los que dicen `powershell` (se usan solo para verificar).

### 0.0 — Precondiciones

```bat
tasklist | findstr /i "ModOrganizer.exe BodySlide.exe OutfitStudio.exe"
```

No debe imprimir nada: MO2 cerrado y BodySlide no corriendo. Y tiene que haber ≥ 25 GB libres en
`G:` (la copia del juego son 17,36 GB):

```bat
powershell -NoProfile -Command "[math]::Round((Get-PSDrive G).Free/1GB,1)"
```

### 0.1 — Carpeta propia

```bat
mkdir G:\SkyClaw_Rigs\BodySlide_Rig
mkdir G:\SkyClaw_Rigs\BodySlide_Rig\logs
mkdir G:\SkyClaw_Rigs\BodySlide_Rig\c4_staging
```

### 0.2 — Copiar Skyrim

```bat
robocopy G:\SkyClaw_R0_Rig_G\skyrim G:\SkyClaw_Rigs\BodySlide_Rig\skyrim /E /COPY:DAT /DCOPY:DAT /R:2 /W:2 /NP /LOG:G:\SkyClaw_Rigs\BodySlide_Rig\logs\robocopy_skyrim.log
```

`robocopy` devuelve 0–7 cuando copió bien. Verificá el conteo contra el original (deben ser
**22.992** archivos):

```bat
powershell -NoProfile -Command "(Get-ChildItem 'G:\SkyClaw_Rigs\BodySlide_Rig\skyrim' -Recurse -File).Count"
```

### 0.3 — MO2 2.5.2 portable

El rig ya trae el MO2 portable armado: binarios 2.5.2, `portable.txt`, `ModOrganizer.ini` con
`gamePath` al Skyrim del paso 0.2 y el perfil **`C4`** creado (verificado: la barra inferior dice
`Skyrim Special Edition - Portable - C4`).

Si hubiera que rearmarlo de cero, se copian **solo los binarios** del MO2 del R0, sin su
`gamePath`, sin sus perfiles y sin sus mods:

```bat
robocopy G:\SkyClaw_R0_Rig_G\mo2 G:\SkyClaw_Rigs\BodySlide_Rig\mo2 /E /XD mods profiles overwrite downloads logs crashDumps webcache tools_dyndolod /XF ModOrganizer.ini
```

Verificá que el MO2 del rig no sepa nada del R0:

```bat
findstr /i "gamePath" G:\SkyClaw_Rigs\BodySlide_Rig\mo2\ModOrganizer.ini
findstr /i "SkyClaw_R0_Rig_G" G:\SkyClaw_Rigs\BodySlide_Rig\mo2\ModOrganizer.ini
```

La primera línea tiene que mostrar `...\BodySlide_Rig\skyrim`; la segunda **no** debe encontrar
nada (exit 1). Si abrís MO2 y no dice `Portable - C4`, no sigas: corregí el perfil o el `gamePath`
antes de la primera captura, y no aceptes la instalación real de Skyrim si la sugiere.

### 0.4 — BodySlide and Outfit Studio (P-5)

Artefacto auditado — si el hash no coincide, **no se instala**:

| Dato | Valor |
|---|---|
| Archivo | `BodySlide and Outfit Studio - v6.2.0 201 6.2.0 2026-11-21T21-35Z xDLPwUPQK.7z` |
| Origen | Nexus mod 201 (`nexusmods.com/skyrimspecialedition/mods/201`), autor Ousnius |
| Versión | 6.2.0 |
| Licencia | GPLv3 (fuente) |
| Tamaño | 14.822.105 B |
| SHA-256 del `.7z` | `F3C1AB6A6DD9D544BB0DFDC12F62CD5C89FFAF8994849BA6FD3A2A0FD994032D` |
| SHA-256 de `BodySlide.exe` | `356A6B79DE9EFE5ECBF5CAD136193DD1F29EF21E5B7976F7981C889139445A3A` |
| SHA-256 de `Config.xml` | `5066D2DEA0EADB3D9CEBCEB00699822D4BCBA30DC9ED4E354DA91403FD64D903` |

Pedile al propietario la autorización por escrito de **ese** SHA antes de instalar. En MO2:
*Install a new mod from an archive* → el `.7z` → nombre exacto **`BodySlide and Outfit Studio`**
(no dejes el que propone MO2) → el instalador FOMod corre solo → finalizá con el mod habilitado.

Comprobá los hashes ya instalados:

```bat
certutil -hashfile "G:\SkyClaw_Rigs\BodySlide_Rig\mo2\mods\BodySlide and Outfit Studio\CalienteTools\BodySlide\BodySlide.exe" SHA256
certutil -hashfile "G:\SkyClaw_Rigs\BodySlide_Rig\mo2\mods\BodySlide and Outfit Studio\CalienteTools\BodySlide\Config.xml" SHA256
```

El binario es **`BodySlide.exe`** (en 6.2.0 no existe `BodySlide x64.exe`).

### 0.5 — Slider set de prueba (decisión, no trámite)

El paquete **no trae slider set**: `SliderSets\` y `ShapeData\` vienen vacíos. Sin un outfit en un
grupo, `-gbuild` no compila nada y H4 no se puede evaluar. Opciones, en orden de preferencia:

1. **CBBE o 3BA ya presente en otro perfil/rig del propietario** (copiar el mod y anotar licencia).
2. **Descarga autorizada** del body mod, con la misma autorización P-5 del paso 0.4.
3. **Set sintético propio** (requiere autoría de NIF + `SliderSets/*.osp`; no está hecho).

Anotá **grupo exacto**, origen y licencia. El grupo se valida en 0.8: si no aparece en BodySlide,
**no selles el preregistro**.

### 0.6 — Mod scratch

Con MO2 cerrado:

Ya está creado y habilitado al final del orden de carga. Verificá:

```bat
type G:\SkyClaw_Rigs\BodySlide_Rig\mo2\profiles\C4\modlist.txt | findstr /i "Sky-Claw BodySlide Scratch"
```

Tiene que salir `+Sky-Claw BodySlide Scratch` como última línea. Si falta, creá la carpeta con MO2
cerrado y habilitala en la GUI.

### 0.7 — Respaldo base

Antes del calentamiento solo existe `Config.xml`. Guardalo:

```bat
mkdir docs\validation\2026-11-29_bodyslide_c4\backup\base
copy "G:\SkyClaw_Rigs\BodySlide_Rig\mo2\mods\BodySlide and Outfit Studio\CalienteTools\BodySlide\Config.xml" docs\validation\2026-11-29_bodyslide_c4\backup\base\
for /f "delims=" %H in ('certutil -hashfile docs\validation\2026-11-29_bodyslide_c4\backup\base\Config.xml SHA256 ^| findstr /v ":"') do @echo %H *Config.xml> docs\validation\2026-11-29_bodyslide_c4\backup\base\Config.xml.sha256
```

**No copies los `.exe`**: son 74,4 MiB y ya están cubiertos por el registro de 0.4.

### 0.8 — Calentamiento y foto canónica

Es la corrida que hace alcanzable el estado “presentes”. Se hace **una vez**, no es evidencia.

1. En MO2, *Modify Executables* → agregá **`BodySlide calentamiento`** con
   `...\CalienteTools\BodySlide\BodySlide.exe` y **sin argumentos**; sin tilde de overwrite.
2. Lanzalo. Aparece el diálogo de Setup (el `Config.xml` trae `TargetGame=-1`):
   - juego: **Skyrim Special Edition**;
   - carpeta de datos: `G:\SkyClaw_Rigs\BodySlide_Rig\skyrim\Data`.
   - **Guardia:** si la ruta que muestra no es esa, cancelá y repetí. Ese diálogo prerellena la
     instalación real del propietario; aceptar la ruta equivocada manda el build al Skyrim real.
3. En BodySlide, comprobá que el grupo de 0.5 aparece en la lista y tiene al menos un outfit.
   Cerrá BodySlide y después MO2.
4. Localizá dónde quedaron los archivos:

```bat
dir /s /b "G:\SkyClaw_Rigs\BodySlide_Rig\mo2\mods\BodySlide and Outfit Studio" | findstr /i "Config.xml BodySlide.xml BuildSelection.xml Log_BS.txt"
dir /s /b "G:\SkyClaw_Rigs\BodySlide_Rig\mo2\overwrite"
```

5. Anotá la **capa** (`mod_bodyslide` u `overwrite`) de cada archivo. En los comandos, `<capa>` es
   `...\mo2\mods\BodySlide and Outfit Studio` o `...\mo2\overwrite`, según lo que haya mostrado el
   `dir`. Copiá los tres de configuración a `backup\presentes\` y el log a `logs\calentamiento.log`.
   Si el calentamiento los creó en el **overwrite**, copialos también a
   `mods\BodySlide and Outfit Studio\CalienteTools\BodySlide\`: las corridas C4-1/C4-2 necesitan
   que estén **en el mod**.

```bat
mkdir docs\validation\2026-11-29_bodyslide_c4\backup\presentes
copy "<capa>\CalienteTools\BodySlide\Config.xml"        docs\validation\2026-11-29_bodyslide_c4\backup\presentes\
copy "<capa>\CalienteTools\BodySlide\BodySlide.xml"     docs\validation\2026-11-29_bodyslide_c4\backup\presentes\
copy "<capa>\CalienteTools\BodySlide\BuildSelection.xml" docs\validation\2026-11-29_bodyslide_c4\backup\presentes\
copy "<capa>\CalienteTools\BodySlide\Log_BS.txt"        docs\validation\2026-11-29_bodyslide_c4\logs\calentamiento.log
```

6. Del log, transcribí al registro de la corrida estas líneas (son la prueba de qué leyó BodySlide):
   `Working directory:`, `Executable directory:`, `Game data path in config:`, `Project path in config:`.
   Si `Game data path` no es `...\BodySlide_Rig\skyrim\Data`, **pará**: el calentamiento se hizo
   contra otra instalación.

### 0.9 — Sellar el preregistro

Completá los `<completar>` con los datos de 0.4/0.5, y sellalo en el formato del repo
(una línea `hash *archivo`, verificable con `sha256sum -c`):

```bat
for /f "delims=" %H in ('certutil -hashfile docs\validation\2026-11-29_bodyslide_c4\PREREGISTRO.md SHA256 ^| findstr /v ":"') do @echo %H *PREREGISTRO.md> docs\validation\2026-11-29_bodyslide_c4\PREREGISTRO.md.sha256
type docs\validation\2026-11-29_bodyslide_c4\PREREGISTRO.md.sha256
```

Después del sello no se edita: toda desviación va a un addendum. (Si guardás ese `for` en un `.bat`,
duplicá el `%` de `%H`.)

## Fase 1 — Sondeo C4

Seis corridas, con MO2 cerrado entre capturas. Un **ejecutable de MO2 por corrida** (no se edita el
argv a mitad de camino): en *Modify Executables*, duplicá seis veces el ejecutable de BodySlide,
nombrálos `C4-1` … `C4-6`, y en cada uno pegá el binario del mod, los argumentos y la tilde de la
tabla.

| Corrida | Archivos en el mod | Overwrite | `-t` | Ejecutable |
|---|---|---|---|---|
| C4-1 | presentes | normal | `...\c4_staging\c4-1` | `C4-1` |
| C4-2 | presentes | forzado al scratch | `...\c4_staging\c4-2` | `C4-2` |
| C4-3 | ausentes | normal | `...\c4_staging\c4-3` | `C4-3` |
| C4-4 | ausentes | forzado al scratch | `...\c4_staging\c4-4` | `C4-4` |
| C4-5 | presentes | normal | **sin `-t`** | `C4-5` |
| C4-6 | presentes | forzado al scratch | **sin `-t`** | `C4-6` |

C4-1 a C4-4 miden los archivos de app y H4 (mallas al staging). C4-5 y C4-6 son el control que
hace falsable H3: sin `-t`, las mallas van al árbol de `Data` y la tilde tiene algo que redirigir.
Si el propietario no autoriza C4-5/C4-6, H3 se informa `NO_VERIFICADO`.

“Ausentes” significa sin `BodySlide.xml` ni `BuildSelection.xml`; `Config.xml` queda siempre,
porque es la precondición que evita el diálogo de Setup.

Argumentos (reemplazá `<grupo>` por el de 0.5):

```text
C4-1..C4-4:  -gbuild "<grupo>" -t "G:\SkyClaw_Rigs\BodySlide_Rig\c4_staging\c4-<n>" -tri
C4-5..C4-6:  -gbuild "<grupo>" -tri
```

La tilde **«Create files in mod instead of overwrite»** (en el diálogo del ejecutable) va con
`Sky-Claw BodySlide Scratch` en C4-2, C4-4 y C4-6; sin tilde en C4-1, C4-3 y C4-5.

Por cada corrida — en los comandos, reemplazá `c4-1` por `c4-2`, `c4-3`, … en **las tres** rutas
(staging, capturas y comparación):

1. Restaurá el estado base (ver “Entre corridas”), con MO2 cerrado.
2. Capturá `antes`:

```bat
python -I scripts\bodyslide_sondeo_c4.py captura --mo2 G:\SkyClaw_Rigs\BodySlide_Rig\mo2 ^
    --mod-bodyslide "BodySlide and Outfit Studio" --mod-scratch "Sky-Claw BodySlide Scratch" ^
    --staging G:\SkyClaw_Rigs\BodySlide_Rig\c4_staging\c4-1 ^
    --salida docs\validation\2026-11-29_bodyslide_c4\c4-1_antes.json
```

3. Abrí MO2, lanzá **el ejecutable de la corrida**, esperá a que BodySlide termine y cerrá MO2.
   Si aparece un diálogo, cerralo, anotalo y seguí: la corrida no se reintenta con otros argumentos.
4. Copiá el log nuevo a `logs\c4-1.log` desde la capa donde esté y transcribí las cuatro líneas de
   `Executable directory:` / `Game data path in config:`.
5. Capturá `despues` (mismo comando, `--salida ...\c4-1_despues.json`) y compará:

```bat
python -I scripts\bodyslide_sondeo_c4.py comparar ^
    docs\validation\2026-11-29_bodyslide_c4\c4-1_antes.json ^
    docs\validation\2026-11-29_bodyslide_c4\c4-1_despues.json ^
    --salida docs\validation\2026-11-29_bodyslide_c4\c4-1_cambios.json
```

**Corrida inválida:** si en C4-1..C4-4 `mallas_nuevas.staging` queda vacío, la corrida no probó H4.
Se registra como inválida y se repite **renumerada** (p. ej. `C4-1b`, con salidas `c4-1b_*.json`):
el script no pisa una salida existente y esos JSON quedan como evidencia. No se cambia de
argumentos ni de grupo dentro de esta ronda.

### Entre corridas

Con MO2 cerrado:

```bat
rmdir /s /q G:\SkyClaw_Rigs\BodySlide_Rig\mo2\overwrite
mkdir G:\SkyClaw_Rigs\BodySlide_Rig\mo2\overwrite
rmdir /s /q "G:\SkyClaw_Rigs\BodySlide_Rig\mo2\mods\Sky-Claw BodySlide Scratch"
mkdir "G:\SkyClaw_Rigs\BodySlide_Rig\mo2\mods\Sky-Claw BodySlide Scratch"
rmdir /s /q G:\SkyClaw_Rigs\BodySlide_Rig\c4_staging
mkdir G:\SkyClaw_Rigs\BodySlide_Rig\c4_staging
```

Después reponé el estado de la corrida desde `backup\`:

- **presentes** (C4-1, C4-2, C4-5, C4-6): copiá `Config.xml`, `BodySlide.xml` y `BuildSelection.xml`
  de `backup\presentes\` a `mods\BodySlide and Outfit Studio\CalienteTools\BodySlide\`.
- **ausentes** (C4-3, C4-4): borrá de esa carpeta **solo** `BodySlide.xml` y `BuildSelection.xml`.
  `Config.xml` queda: sin él aparece el diálogo de Setup y la corrida mide otra cosa.

### Reglas de parada

- Cambios en un mod que no sea BodySlide ni el scratch (`otros_mods` no vacío) → se para y se registra.
- Durante Fase 1, ningún proceso del sondeo lee ni escribe `G:\SkyClaw_R0_Rig_G`; la única lectura
  autorizada fue la copia de 0.2.
- Si el log dice un `Game data path` que no es el rig, o aparece la instalación real → se para.
- Una salida que ya existe no se pisa: el script falla y la corrida se renumera.

Al final: `c4-<n>_antes.json`, `c4-<n>_despues.json`, `c4-<n>_cambios.json`, `logs/c4-<n>.log` y el
listado del staging de cada corrida.

## Fase 2 — Rig completo (después de 2d-2)

Cuando 2d-2 esté mergeado te preparo el preregistro de N1, A1, A2, A7, A13/A14 y A16 con un exe
nuevo de la rama. No se corre antes: sin la publicación no hay `PUBLISHED` que verificar.
