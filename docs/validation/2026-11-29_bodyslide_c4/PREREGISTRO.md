# PREREGISTRO — BodySlide C4: ubicaciones físicas bajo USVFS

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

- **Estado:** `BORRADOR`. Se sella el día de la corrida, **antes** de abrir MO2: se completan los
  campos marcados `<completar>`, se calcula `PREREGISTRO.md.sha256` y no se edita después. Toda
  desviación va a un addendum aparte.
- **Revisión 2026-12-01:** se corrigieron el nombre del binario, la definición de los estados
  “presentes/ausentes”, el criterio de corrida inválida y el alcance de H3 (que necesita las
  corridas de control C4-5/C4-6). Fundamento y evidencia: `INFORME_REVISION_PROMPT.md`. Las
  hipótesis H1, H2, H4 y H5 no cambiaron.
- **Origen:** brief de BodySlide PR 2, §13.2 **C4**. D3 (scratch como overwrite forzado) y D4
  (siembra y restauración sobre el archivo físico ganador) son **hipótesis** hasta este sondeo.
- **Esta ronda no levanta la barrera** `_CONTENCION_BODYSLIDE_VERIFICADA` ni lo propone. No se
  cambia código y no se publica nada en un mod habilitado.
- **SHA de Sky-Claw:** `<completar: origin/main del día>`. Solo se usa el script
  `scripts/bodyslide_sondeo_c4.py` de ese SHA (en `8991c988`: `4DE002AE32988198134209F58C70564613A4B966DEFAD1738B1B90E39E201BFE`); Sky-Claw no se ejecuta.
- **Rig:** `G:\SkyClaw_Rigs\BodySlide_Rig` (P-5), MO2 2.5.2 portable propio, perfil `C4`. No
  comparte `gamePath` con el rig de Synthesis ni con `G:\SkyClaw_R0_Rig_G`.
- **BodySlide and Outfit Studio:** 6.2.0, paquete `BodySlide and Outfit Studio - v6.2.0 201 6.2.0
  2026-11-21T21-35Z xDLPwUPQK.7z` (14.822.105 B, SHA-256
  `F3C1AB6A6DD9D544BB0DFDC12F62CD5C89FFAF8994849BA6FD3A2A0FD994032D`), binario
  `CalienteTools/BodySlide/BodySlide.exe` (SHA-256
  `356A6B79DE9EFE5ECBF5CAD136193DD1F29EF21E5B7976F7981C889139445A3A`). Instalado como el mod
  `BodySlide and Outfit Studio`. Autorización P-5 del propietario: `<completar: sí, fecha>`.
- **Slider set de prueba:** `<completar: grupo, origen y licencia>`. Sin grupo validado en el
  calentamiento (Fase 0.8) no se sella.

## Hipótesis

| ID | Hipótesis | La refuta |
|---|---|---|
| H1 (D4) | Con los archivos **presentes** en el mod de BodySlide, lo que BodySlide **escribe** de ellos queda **en ese mod** (`mods/BodySlide and Outfit Studio/CalienteTools/BodySlide/`) | en C4-1 o C4-2, `inventario` del `*_cambios.json` muestra creado o modificado en el overwrite o el scratch algún archivo que no sea `Log_BS.txt` ni una malla. `Log_BS.txt` no cuenta: se retira a propósito y se espera que se cree ahí. **Qué archivo leyó BodySlide queda sin resolver por este sondeo**: las capturas prueban escrituras, no lecturas. Esa parte de D4 sigue siendo hipótesis salvo que `Log_BS.txt` nombre la ruta leída |
| H2 | Con los archivos **ausentes**, los que BodySlide crea van al overwrite global (overwrite normal) | en C4-3, `inventario.mod_bodyslide` o `inventario.scratch` muestran algún archivo creado (en cualquier ruta del mod, no solo en `CalienteTools/BodySlide`) |
| H3 (D3) | Con el overwrite **forzado** al scratch, todo archivo **nuevo** va al scratch y el overwrite global no cambia | en **C4-6** (build sin `-t`, o sea con las mallas yendo al árbol de `Data`), `mallas_nuevas.overwrite` no está vacío o el scratch no recibió las mallas. En C4-2/C4-4 no se evalúa: con `-t` no hay escrituras al árbol de `Data`, así que la tilde no tiene nada que redirigir y la hipótesis pasaría sin probarse |
| H4 (R-1) | Las mallas van al `-t` (staging fuera de `Data`) y nunca al overwrite ni al scratch | `mallas_nuevas.overwrite` o `mallas_nuevas.scratch` no vacíos. Además, H4 solo da `PASS` si `mallas_nuevas.staging` **no** está vacío: una corrida que no produjo mallas no prueba nada |
| H5 (R-3) | MO2 acepta el mod scratch como destino forzado estando **habilitado** al final del orden | MO2 rechaza el destino o lo crea por su cuenta |

Un archivo **presente** está en `mods/BodySlide and Outfit Studio/CalienteTools/BodySlide/`: los
tres (`Config.xml`, `BodySlide.xml`, `BuildSelection.xml`) se dejan ahí antes de C4-1/C4-2, aunque
el calentamiento los haya creado en otra capa (se copian y se registra la capa de origen).

**Ausentes** (C4-3/C4-4): se retiran `BodySlide.xml` y `BuildSelection.xml` de esa carpeta;
`Log_BS.txt` se retira en las seis corridas. `Config.xml` **queda**: es la precondición del build;
sin él BodySlide abre el diálogo de Setup y escribe configuración, que no es lo que H2 mide.

La capa de `AppDir` se registra por corrida a partir de la línea `Executable directory:` del
`Log_BS.txt`; es el dato que decide si H1 se cumple por construcción.

## Matriz de corridas

| Corrida | Archivos | Overwrite | `-t` | Esperado si las hipótesis valen |
|---|---|---|---|---|
| C4-1 | presentes | normal | sí | los cuatro archivos, en `mod_bodyslide`; sin mallas fuera del `-t` |
| C4-2 | presentes | forzado al scratch | sí | igual que C4-1; el scratch no recibe archivos de app; overwrite sin cambios |
| C4-3 | ausentes | normal | sí | `BodySlide.xml`, `BuildSelection.xml` y `Log_BS.txt` creados en el overwrite; `mod_bodyslide` sin cambios |
| C4-4 | ausentes | forzado al scratch | sí | los tres creados en el scratch; overwrite sin cambios |
| C4-5 | presentes | normal | **no** | las mallas van al overwrite; los cuatro archivos, como en C4-1 |
| C4-6 | presentes | forzado al scratch | **no** | las mallas van al scratch; el overwrite no cambia |

C4-5 y C4-6 son el control de H3: sin `-t` el build escribe en el árbol de `Data` y la tilde sí
tiene algo que redirigir. Si el propietario no autoriza estas dos corridas, H3 se informa
`NO_VERIFICADO` (no `PASS`).

Cada corrida es: captura `antes` → abrir MO2 → lanzar el ejecutable de la corrida → esperar que
BodySlide termine → cerrar MO2 → copiar el `Log_BS.txt` nuevo a `logs/` y transcribir sus líneas
`Executable directory:` y `Game data path in config:` → captura `despues` → `comparar`. Entre
corridas se restaura el estado inicial desde `backup/` y se borra lo que la corrida anterior dejó
en el overwrite, el scratch y el staging.

**Corrida inválida:** si en C4-1 a C4-4 `mallas_nuevas.staging` queda vacío, la corrida no probó
H4; se registra como inválida y se repite **renumerada** (`C4-1b`, …) tras restaurar, porque el
script no pisa salidas. Si el `Game data path in config:` del log no es el Skyrim del rig, la
corrida se invalida y se para.

## Ejecutable en MO2 (uno por corrida)

- **Binario:** `<mod BodySlide>\CalienteTools\BodySlide\BodySlide.exe`.
- **Argumentos:** `-gbuild "<grupo>" -t "G:\SkyClaw_Rigs\BodySlide_Rig\c4_staging\<corrida>" -tri`
  para C4-1 a C4-4; `-gbuild "<grupo>" -tri` (sin `-t`) para C4-5 y C4-6. Es el argv que arma
  `construir_argv`, sin `-q` ni `-p`: la capacidad de `-q` es otra pregunta y no entra acá.
- **Overwrite forzado:** tilde «Create files in mod instead of overwrite» → `Sky-Claw BodySlide
  Scratch` en C4-2, C4-4 y C4-6. Sin tilde en C4-1, C4-3 y C4-5.
- **Un ejecutable por corrida**, con el argv y la tilde fijos: no se edita el argv entre capturas.

## Reglas de parada

- Algo **cambia** en un mod que no es ni el de BodySlide ni el scratch (`otros_mods` no vacío en
  `c4-<n>_cambios.json`) → se para y se registra.
- Durante Fase 1, contacto con el rig de Synthesis, con `G:\SkyClaw_R0_Rig_G` o con la instalación
  real → se para. La copia de Fase 0.2 es la única lectura autorizada de `G:\SkyClaw_R0_Rig_G`.
- BodySlide no termina, o pide interacción → se registra tal cual; no se reintenta con otros
  argumentos dentro de esta ronda.
- Una salida del script que ya existe no se pisa: el script falla y la corrida se renumera.

## Evidencia que queda

`c4-<n>_antes.json`, `c4-<n>_despues.json` y `c4-<n>_cambios.json` por corrida, más el
`Log_BS.txt` de cada corrida copiado a `logs/c4-<n>.log` (con las líneas `Executable directory:`,
`Game data path in config:` y `Project path in config:` transcritas al registro) y el listado del
staging. Se suman `backup/presentes/` con su `manifest.sha256` y `logs/calentamiento.log`. Con eso
se escribe `final-report.md`: cada hipótesis `PASS`, `FAIL` o `NO_VERIFICADO` contra esta tabla, y
qué cambia en D3/D4.
