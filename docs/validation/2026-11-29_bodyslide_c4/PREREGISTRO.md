# PREREGISTRO — BodySlide C4: ubicaciones físicas bajo USVFS

- **Estado:** `BORRADOR`. Se sella el día de la corrida, **antes** de abrir MO2: se completan los
  campos marcados `<completar>`, se calcula `PREREGISTRO.md.sha256` y no se edita después. Toda
  desviación va a un addendum aparte.
- **Origen:** brief de BodySlide PR 2, §13.2 **C4**. D3 (scratch como overwrite forzado) y D4
  (siembra y restauración sobre el archivo físico ganador) son **hipótesis** hasta este sondeo.
- **Esta ronda no levanta la barrera** `_CONTENCION_BODYSLIDE_VERIFICADA` ni lo propone. No se
  cambia código y no se publica nada en un mod habilitado.
- **SHA de Sky-Claw:** `<completar: origin/main del día>`. Solo se usa el script
  `scripts/bodyslide_sondeo_c4.py` de ese SHA; Sky-Claw no se ejecuta.
- **Rig:** `G:\SkyClaw_Rigs\BodySlide_Rig` (P-5), MO2 portable propio. No comparte `gamePath` con
  el rig de Synthesis ni con `G:\SkyClaw_R0_Rig_G`.
- **BodySlide and Outfit Studio:** versión `<completar>`, archivo `<completar>`, SHA-256 del exe
  `<completar>`. Instalado como el mod `BodySlide and Outfit Studio`.
- **Slider set de prueba:** `<completar: grupo, origen y licencia>`.

## Hipótesis

| ID | Hipótesis | La refuta |
|---|---|---|
| H1 (D4) | Con los archivos **presentes** en el mod de BodySlide, lo que BodySlide **escribe** de ellos queda **en ese mod** (`mods/BodySlide and Outfit Studio/CalienteTools/BodySlide/`) | en C4-1 o C4-2, `inventario` del `*_cambios.json` muestra creado o modificado en el overwrite o el scratch algún archivo que no sea `Log_BS.txt` ni una malla. `Log_BS.txt` no cuenta: se retira a propósito y se espera que se cree ahí. **Qué archivo leyó BodySlide queda sin resolver por este sondeo**: las capturas prueban escrituras, no lecturas. Esa parte de D4 sigue siendo hipótesis salvo que `Log_BS.txt` nombre la ruta leída |
| H2 | Con los archivos **ausentes**, los que BodySlide crea van al overwrite global (overwrite normal) | en C4-3, `inventario.mod_bodyslide` o `inventario.scratch` muestran algún archivo creado (en cualquier ruta del mod, no solo en `CalienteTools/BodySlide`) |
| H3 (D3) | Con el overwrite **forzado** al scratch, todo archivo **nuevo** va al scratch y el overwrite global no cambia | en C4-2 o C4-4, `inventario.overwrite` no está vacío |
| H4 (R-1) | Las mallas van al `-t` (staging fuera de `Data`) y nunca al overwrite ni al scratch | `mallas_nuevas.overwrite` o `mallas_nuevas.scratch` no vacíos. Además, H4 solo da `PASS` si `mallas_nuevas.staging` **no** está vacío: una corrida que no produjo mallas no prueba nada |
| H5 (R-3) | MO2 acepta el mod scratch como destino forzado estando **habilitado** al final del orden | MO2 rechaza el destino o lo crea por su cuenta |

Un archivo **ausente** en el mod de BodySlide significa que se retiran `Config.xml`,
`BodySlide.xml` y `BuildSelection.xml` de esa carpeta antes de la corrida (se respaldan en
`backup/`). `Log_BS.txt` se retira en las cuatro corridas.

## Matriz de corridas

| Corrida | Archivos en el mod de BodySlide | Overwrite | Esperado si las hipótesis valen |
|---|---|---|---|
| C4-1 | presentes | normal | cambios solo en `mod_bodyslide`; `Log_BS.txt` creado en el overwrite; sin mallas fuera del `-t` |
| C4-2 | presentes | forzado al scratch | cambios solo en `mod_bodyslide`; `Log_BS.txt` creado en el scratch; overwrite sin cambios |
| C4-3 | ausentes | normal | los archivos creados, en el overwrite; `mod_bodyslide` sin cambios |
| C4-4 | ausentes | forzado al scratch | los archivos creados, en el scratch; overwrite sin cambios |

Cada corrida es: captura `antes` → abrir MO2 → lanzar el ejecutable de la corrida → esperar que
BodySlide termine → cerrar MO2 → captura `despues` → `comparar`. Entre corridas se restaura el
estado inicial desde `backup/` y se borra lo que la corrida anterior dejó en el overwrite, el
scratch y el staging.

## Ejecutable en MO2 (uno por modo de overwrite)

- **Binario:** `<mod BodySlide>\CalienteTools\BodySlide\BodySlide x64.exe`.
- **Argumentos:** `-gbuild "<grupo>" -t "G:\SkyClaw_Rigs\BodySlide_Rig\c4_staging\<corrida>" -tri`.
  Es el argv que arma `construir_argv`, sin `-q` ni `-p`: la capacidad de `-q` es otra pregunta
  y no entra acá.
- **Overwrite forzado (C4-2, C4-4):** tilde «Create files in mod instead of overwrite» →
  `Sky-Claw BodySlide Scratch`. En C4-1 y C4-3, sin tilde.

## Reglas de parada

- Algo **cambia** en un mod que no es ni el de BodySlide ni el scratch (`otros_mods` no vacío en
  `c4-<n>_cambios.json`) → se para y se registra.
- Contacto con el rig de Synthesis, con `G:\SkyClaw_R0_Rig_G` o con la instalación real → se para.
- BodySlide no termina, o pide interacción → se registra tal cual; no se reintenta con otros
  argumentos dentro de esta ronda.
- Una salida del script que ya existe no se pisa: el script falla y la corrida se renumera.

## Evidencia que queda

`c4-<n>_antes.json`, `c4-<n>_despues.json` y `c4-<n>_cambios.json` por corrida, más
`Log_BS.txt` de cada corrida copiado a `logs/` y el listado del staging. Con eso se escribe
`final-report.md`: cada hipótesis `PASS` o `FAIL` contra esta tabla, y qué cambia en D3/D4.
