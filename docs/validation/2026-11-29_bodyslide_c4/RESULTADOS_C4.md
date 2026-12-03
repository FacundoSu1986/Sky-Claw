# Resultados del sondeo C4 — BodySlide bajo USVFS (2026-12-02)

> **Estado:** resultados **exploratorios**. El `PREREGISTRO.md` no llegó a sellarse: las seis
> corridas se hicieron con el preregistro en `BORRADOR`, después de corregir la guía (ver
> `INFORME_REVISION_PROMPT.md`). Valen como evidencia técnica; para evidence formal hay que sellar
> un preregistro v2 y repetir, o aceptar este addendum como desvío declarado.

| Dato | Valor |
|---|---|
| Rig | `G:\SkyClaw_Rigs\BodySlide_Rig` |
| MO2 | 2.5.2, portable, perfil `C4`, `gamePath` al Skyrim del rig |
| BodySlide | 6.2.0, `CalienteTools\BodySlide\BodySlide.exe`, `Config.xml` sembrado (TargetGame 4) |
| Slider set | CBBE 2.0.3, grupo `CBBE`, 13 outfits (se compilan 7 por conflicto de salidas) |
| Lanzador | `moshortcut://Portable:calentamiento` desde `run_c4.ps1` (MO2 fuera del sandbox de la sesión) |
| Evidencia | `C4-<n>_antes.json`, `C4-<n>_despues.json`, `C4-<n>_cambios.json` (los `logs/C4-<n>.log` quedaron en el rig, ver «Límites de la evidencia») |

## Matriz observada

| Corrida | Archivos en el mod | Overwrite | `-t` | Archivos de app observados | Mallas | CBBE |
|---|---|---|---|---|---|---|
| C4-1 | presentes | normal | sí | `overwrite: Log_BS.txt creado` | staging 21; overwrite 0; scratch 0 | sin inventario (no verificado) |
| C4-2 | presentes | forzado al scratch | sí | `scratch: Log_BS.txt creado` | staging 21; overwrite 0; scratch 0 | sin inventario (no verificado) |
| C4-3 | ausentes | normal | sí | `overwrite: BodySlide.xml, BuildSelection.xml, Log_BS.txt creados` | staging 21 | sin inventario (no verificado) |
| C4-4 | ausentes | forzado al scratch | sí | `scratch: BodySlide.xml, BuildSelection.xml, Log_BS.txt creados` | staging 21 | sin inventario (no verificado) |
| C4-5 | presentes | normal | **no** | `mod_bodyslide: BuildSelection.xml modificado`; `overwrite: Log_BS.txt + 7 .tri` | overwrite 7; staging 0 | **4 NIF modificados en el mod CBBE** (solo informe del operador) |
| C4-6 | presentes | forzado al scratch | **no** | `mod_bodyslide: BuildSelection.xml modificado`; `scratch: Log_BS.txt + 7 .tri` | scratch 7; staging 0 | sin inventario en el JSON (ver «Límites de la evidencia») |

Las seis corridas registran `Executable directory: G:\SkyClaw_Rigs\BodySlide_Rig\skyrim\data\CalienteTools\BodySlide`
(la ruta **virtual** de `Data`), y `otros_mods` quedó vacío en todas.

## Veredictos contra las hipótesis

| ID | Resultado | Evidencia |
|---|---|---|
| H1 (D4) | **PASS** | Los archivos que ya existen en un mod se escriben **en ese mod**, no en overwrite: `BuildSelection.xml` se modificó en `mod_bodyslide` (C4-5/C4-6) respaldado por `C4-5_cambios.json` y `C4-6_cambios.json`. Los cuatro NIF del mod `CBBE` (C4-5) son solo informe del operador. En C4-1/C4-2 `BodySlide.xml` y `BuildSelection.xml` quedaron byte-idénticos, por eso el diff no los marca |
| H2 | **PASS** | C4-3: con `BodySlide.xml` y `BuildSelection.xml` ausentes, los tres archivos se crean en el overwrite global |
| H3 (D3) | **PASS, solo para archivos nuevos** | C4-2: `Log_BS.txt` va al scratch y el overwrite no cambia. C4-4: los tres van al scratch. C4-6: los `.tri` nuevos van al scratch. **Los archivos que ya existen en un mod no se mueven**: según el informe del operador, los NIF de CBBE se reescriben en el mod (C4-5); los JSON no inventarían CBBE |
| H4 (R-1) | **PASS** | C4-1 a C4-4: 21 mallas en el `-t`, 0 en overwrite y 0 en scratch |
| H5 (R-3) | **PASS** | MO2 aceptó `Sky-Claw BodySlide Scratch` como destino forzado estando habilitado al final del orden |

## Hallazgos que cambian D3/D4

1. **Write-through de archivos existentes.** `AppDir` se resuelve a la ruta virtual
   `<Data>\CalienteTools\BodySlide`, pero USVFS escribe los archivos que ya provee un mod **en el
   mod que los provee** (no crea copia en overwrite). Los archivos nuevos sí van a overwrite o al
   scratch forzado. D3 no puede asumir que el scratch protege los archivos existentes; D4 debe
   sembrar/restaurar **el mod ganador**, no solo el overwrite.
2. **`-t` no es opcional para el sondeo.** Sin `-t`, las mallas existentes se escriben en el mod
   `CBBE` (C4-5). Con `-t`, las mallas nuevas van al staging y ninguna aparece en overwrite ni scratch (C4-1..C4-4); que el mod `CBBE` no cambió no se verificó (ver «Límites de la evidencia»). Si el objetivo es no tocar mods, `-t`
   tiene que estar en todas las corridas.
3. **`Config.xml` necesita barra final en `GameDataPath`.** Con `G:\...\skyrim\Data` (sin `\`),
   BodySlide concatena `Data` + `meshes\...` y escribe en `G:\...\skyrim\Datameshes`. Pasó en la
   primera pasada de C4-5/C4-6; se corrigió a `...\Data\` y se repitió la matriz completa. Es un
   requisito del arnés, no del producto.
4. **El grupo CBBE abre «Choose output set».** Sin `-q`, BodySlide pide elegir entre sets que
   escriben el mismo archivo. Se resolvió pulsando OK (elige `CBBE Body` y omite 6 conflictos); la
   elección queda en `BuildSelection.xml`. Para automatizar hay que prever ese clic o usar `-q`
   (fuera del alcance de esta ronda).

## Desvíos declarados

- **Preregistro sin sellar:** las corridas son exploratorias. No se calculó `PREREGISTRO.md.sha256`.
- **Bug de `Datameshes`:** la primera pasada de C4-5/C4-6 quedó inválida y está en
  `descartados_pre_fix/`; se corrigió `GameDataPath` y se repitieron las seis corridas.
- **Lanzador:** MO2 se abrió con Explorer y el ejecutable se disparó con
  `moshortcut://Portable:calentamiento` desde un `.cmd`. El lanzamiento por GUI o por
  `ModOrganizer.exe launch` dentro del sandbox de la sesión falla con `ERROR_ACCESS_DENIED`.
- **Diálogo de conflicto:** se cerró por Win32 (`BM_CLICK` en OK), sin cambiar el argv.
- **Corrección de la expectativa del log:** la matriz v2 esperaba los cuatro archivos en el mod;
  cuando `Log_BS.txt` está ausente (todas las corridas) se crea en overwrite o scratch. La
  expectativa correcta es la de la matriz original para el log.

## Reproducción

`run_c4.ps1` (en la raíz del rig) hace, por corrida: restaura el estado desde
`backup/presentes/`, limpia overwrite/scratch/staging, captura, lanza por `moshortcut`, cierra el
diálogo si aparece, espera el cierre, copia el log y compara. Los JSON y logs de esta ronda están
en este directorio. Los logs no están en el repo (ver «Límites de la evidencia»).

## Límites de la evidencia (agregado al tomar el PR, review CodeRabbit #1059)

Lo que sigue corrige lo que este documento afirma más allá de los archivos versionados. No cambia
ningún veredicto: H1 se sostiene con `BuildSelection.xml` modificado dentro de `mod_bodyslide` en
`C4-5_cambios.json` y `C4-6_cambios.json`.

- **Mod `CBBE` sin inventario.** Los snapshots capturan `mod_bodyslide`, overwrite, scratch y
  staging; el mod `CBBE` no es una capa capturada (`otros_mods` está vacío en las seis corridas y
  ningún JSON lo menciona). Los «4 NIF modificados» de C4-5 son una observación del operador, sin
  hashes en el repo. Para C4-6 no hay ni eso: no se puede afirmar «reescritura idéntica».
- **C4-6 pudo heredar el estado de C4-5.** `run_c4.ps1` restaura solo `backup/presentes/`; si C4-5
  modificó NIF de `CBBE`, C4-6 arrancó con esas mallas y no con las originales.
- **Logs fuera del repo.** `logs/C4-<n>.log` quedó en el rig. La línea `Executable directory:`
  citada arriba no se puede verificar desde el repo; los JSON solo registran el hash del log.

Por eso el brief (§13.8 de `2026-11-23-bodyslide-pr2-concepts-brief.md`) cita los NIF de CBBE
«según el informe del operador» y pasa el inventario de mallas en todos los mods proveedores al
preregistro del rig completo.
