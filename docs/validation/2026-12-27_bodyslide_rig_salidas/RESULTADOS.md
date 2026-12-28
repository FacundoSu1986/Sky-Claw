# Resultados del rig: las salidas cuando BodySlide queda trabado

> **Estado (2026-12-27).** El comando y el botón **cumplen** (C1 a C4). El rescate de una publicación cortada (C5) dio **FAIL**:
> si Sky-Claw se reabre antes de que venza el candado del proceso muerto, que dura 10 minutos, no recupera nada y no lo dice.
> Pasado ese plazo cumplió todo. No se perdió ningún archivo en ningún caso.
>
> Los dos defectos importantes que mostró ya están corregidos (#1315 y #1316) y se [volvieron a probar](#repetición-con-los-arreglos-2026-12-27)
> en el rig el mismo día: **PASS**, C5 incluido. Queda **abierto** uno menor (hallazgo 3).

Se probaron con MO2, BodySlide y el programa real tres arreglos que hasta ahora solo tenían tests: el comando
`restore-original` (#1296), el rescate de una publicación cortada (#1299) y el botón «Volver a la configuración anterior» (#1302).

| Dato | Valor |
|---|---|
| Fecha | 2026-12-27 |
| Programa | `SkyClawApp.exe` `8eb9e41975880463d7a390b3dcb6d2e1070344edaa00e8055e30e2852a4187a6`, construido de `1695ece7b` con `build_controlado.py --profile base` |
| Diferencia con `main` al cerrar | Solo #1309 (`e5398ac53`), que cambia el aspecto de la ventana |
| Rig | `G:\SkyClaw_Rigs\BodySlide_Rig`: MO2 2.5.2, perfil `4C`, grupo CBBE, preset CBBE Curvy, ganador CBBE NeverNude |
| Criterios | Escritos antes de correr (`CRITERIOS.md`, en la carpeta de evidencia). No hubo sello: es una comprobación, no la firma de una barrera |
| Quién tocó los botones | El agente, también el de aprobar. La ventana se usó desde el navegador (`localhost:8080`) |

**O** son `Config.xml`, `BodySlide.xml` y `BuildSelection.xml` originales, comparados por SHA-256.

## Resultados

| Caso | Resultado | Qué pasó |
|---|---|---|
| **C1** comando `restore-original` (#1296) | **PASS**, con un fallo ajeno | Construcción cortada cerrando MO2. Los dos comandos de liberar salieron con código 0. BodySlide real cambió su configuración; Sky-Claw no la pisó al arrancar y se negó a construir, con el comando completo en el mensaje. `restore-original` salió con código 0 y guardó una copia igual byte a byte de los tres archivos. Al abrir, los tres eran O y no quedaban journals. **La primera construcción nueva falló** por el [hallazgo 1](#1-una-construcción-buena-se-descarta-si-el-lanzador-tarda-en-cerrar); la segunda terminó, con la misma salida que la base |
| **C2** botón (#1302) | **PASS** | El panel explicó la traba y ofreció el botón. Cancelar no cambió nada. Confirmar guardó la copia igual byte a byte, repuso O sin reiniciar y sacó el aviso. La construcción nueva dio la misma salida que la base |
| **C3** botón con BodySlide abierto (#1302) | **PASS** | «No se cambió nada: cerrá BodySlide.exe (pid 36940) y volvé a intentar.» Journal, XML y copias quedaron iguales |
| **C4** traba nacida en la sesión abierta (#1302) | **PASS** | Con ese mismo Sky-Claw abierto no hubo botón y el panel pidió reabrir. Después de reabrir, no pisó el cambio de BodySlide, el botón apareció y funcionó: O repuesto y copia igual byte a byte |
| **C5** publicación cortada (#1299) | **FAIL** al reabrir enseguida; bien pasados los 10 minutos | Se mató Sky-Claw con el journal en `PUBLISHING_ASIDE`. Al reabrir a los pocos segundos **no recuperó nada**, el panel no mostró ningún aviso y construir dio un error en inglés. Al reabrir después de que venció el candado: el mod volvió a la versión anterior (22 de 22 archivos iguales), lo que se estaba poniendo quedó entero en `rescate` (22 de 22), sin journals; el panel lo avisó con la ruta, «Entendido» lo sacó y la construcción nueva dio la misma salida que la base |

La traba de C4 se provocó reteniendo `Config.xml` 4,7 s con otro programa, para que la restauración fallara (`WinError 5`).
En C4 la copia tiene dos archivos y no tres: `BuildSelection.xml` ya era el original.

### C5, paso a paso

| Hora | Qué se hizo | Qué pasó |
|---|---|---|
| 17:31:06 | Se mata Sky-Claw a mitad de la publicación | Corte válido: journal en `PUBLISHING_ASIDE`, versión anterior apartada en `backups` |
| 17:31:18 | Se reabre, con MO2 todavía abierto | El registro dice «Reconciliación de 'bodyslide-publicacion' salteada: el lock 'bodyslide-meshes' sigue vivo (ritual en curso)». El mod sigue siendo el nuevo, sin confirmar |
| 17:31–17:32 | Se abre «Forjar Cuerpos» y se intenta construir | Ningún aviso en el panel. El intento falla: «Could not acquire 'bodyslide-meshes' lock: Failed to acquire lock on 'bodyslide-meshes' for agent 'bodyslide-tool'». No cambia nada |
| 17:39 | Se libera la cuarentena de MO2 desde la ventana | Bien: el panel la explica y el botón funciona |
| 17:40:54 | Vence el candado | Sin reabrir, el panel recién ahora avisa y pide cerrar Sky-Claw, MO2 y el juego |
| 17:42:18 | Se cierra todo y se reabre | Recupera y avisa |

## Repetición con los arreglos (2026-12-27)

El mismo día se corrigieron los hallazgos 1 (#1316) y 2 (#1315), y se probaron **juntos** en el mismo rig. Los cuatro casos dieron **PASS**.

| Dato | Valor |
|---|---|
| Programa | `SkyClawApp.exe` `420fefe949d84d001cff0d23ea80bbf514b89c71fc2a3cc3e4776a03a3dfe3d9`, construido con `build_controlado.py --profile base` |
| Código | Árbol `82ad721cf8ab7785fa19615f6c287ccef80aa029`: `main` `e5398ac53` + #1315 (`8900a8708`) + #1316 (`5fc931417`) |
| Criterios | Escritos antes de correr |

| Caso | Resultado | Qué pasó |
|---|---|---|
| **D1** el C5 que había fallado: publicación cortada y reabrir a los 2 s | **PASS** | El arranque reconoció el candado de un Sky-Claw que ya no existe. Volvió el mod anterior (22 de 22 archivos iguales), lo que se estaba poniendo quedó entero en `rescate` (22 de 22) y el panel lo avisó con la ruta. Después de liberar la cuarentena de MO2 desde la ventana, una construcción nueva terminó 2 minutos después del corte |
| **D2** corte con BodySlide corriendo y reabrir enseguida | **PASS** | El arranque no salteó el journal (`LANZADO`), no tocó la configuración y el panel dio los dos comandos en vez de quedar vacío. Con ellos y otra reapertura, los tres XML volvieron a O y la construcción nueva dio la salida de la base |
| **D3** cierre lento, dos veces | **PASS** | A los 5,08 y 5,09 s Sky-Claw pidió el cierre, el código fue 1 y la construcción quedó como buena, con la salida de la base |
| **D4** cuatro construcciones seguidas | **PASS** | Las cuatro bien, con cierres de 0,52, 2,48, 0,57 y 0,63 s |

- **La demora de D3 fue provocada:** se congeló el lanzador mientras BodySlide corría. En las 8 construcciones sin demorar, el cierre más
  lento tardó 2,48 s, así que en esta serie no volvió a aparecer sola.
- **No se probó:** dos Sky-Claw abiertos a la vez, Grass Cache, un corte de luz, ni el cierre lento en las demás herramientas del broker.
- El rig quedó otra vez como antes (390 de 390). Evidencia en `G:\Tests_Agentes\claude\bodyslide-rig-arreglos\evidencia`; índice
  `SHA256SUMS.txt`: `9ca0b66a0cbea6aa4b3b0361649ed52370fbfcb973952bfd9926b9865d38e58d`.

## Hallazgos

El 1 y el 2 están **corregidos** (#1316 y #1315). El 3 sigue abierto. Lo que sigue es lo que se vio en la primera serie, antes de los arreglos.

### 1. Una construcción buena se descarta si el lanzador tarda en cerrar

**Importante. Está en `main` y viene de #889, no de los arreglos probados.** Pasó en C1:

1. BodySlide terminó bien y el proceso que lo maneja avisó «terminé bien».
2. Ese proceso tardó más de 5 s en cerrarse. Sky-Claw le pidió entonces al puente de MO2 que lo cerrara
   (`_POST_RESULT_CANCEL_GRACE_SECONDS`).
3. El puente cierra con `TerminateJobObject(…, 1)`, y Windows informa código de salida **1**.
4. `_await_job_completion` ve «terminó bien» con código distinto de 0, lo toma por una contradicción y tira la construcción:
   «resultado exitoso contradice salida real del worker: 1».

No rompió nada: los XML volvieron a O, no quedó journal y el mod de salida no cambió. Pero el usuario pierde una construcción
buena y lee un error que no explica qué hacer.

- **A quién alcanza.** El camino es del broker, así que lo comparten las herramientas que Sky-Claw lanza dentro de MO2: BodySlide,
  LOOT, Pandora, Synthesis, DynDOLOD, xEdit y Grass Cache. Solo se vio en BodySlide.
- **Qué tan seguido.** Segundos entre el aviso y el cierre, en esta serie: 0,52; **8,91**; 2,70; 0,56; 0,61; 0,53; 0,86. En la del 25/12 llegó a 4,08.
- **Por qué no lo vieron los tests.** `tests/test_vfs_teardown_deadline.py` simula que, después del pedido de cierre, el código es 0.
  Con 1, que es lo que manda el puente real, los dos casos de ese camino fallan con el mismo mensaje (reproducido con una copia
  temporal del test).
- Lo que tarda en cerrar es el lanzador del `.exe`. Que esté borrando sus archivos temporales es una hipótesis, no se probó.

### 2. Si Sky-Claw se corta y se reabre enseguida, no se recupera y no lo dice

**Importante. Está en `main`.** Es el FAIL de C5, y lo que haría cualquiera después de un corte: volver a abrir.

- **Causa.** El candado `bodyslide-meshes` guarda cuándo vence (10 minutos, `DEFAULT_LOCK_TTL_SECONDS`), pero no qué proceso lo
  tomó. El de un Sky-Claw muerto cuenta como «ritual en curso», así que el arranque saltea la recuperación. Esa recuperación
  corre una sola vez, al arrancar: cuando el candado vence, nadie la reintenta.
- **Por qué no avisa.** El arranque devuelve `omitido_por_lock`, pero en producción nadie lo lee: solo los tests. Y
  `AppContext.estado_de_bodyslide` devuelve «nada pendiente» mientras el candado esté tomado, así que el panel queda vacío.
- **Consecuencia.** Durante ese rato queda activa la versión sin confirmar, y construir da un error en inglés que no dice qué hacer.
  La [guía](../../user/bodyslide.md) promete que al reabrir «lo resuelve solo». Sale esperando 10 minutos y reabriendo.
- **Hermanos.** En el mismo arranque también se salteó la recuperación de la configuración (`bodyslide-config`), que es la de
  #1296 y #1302. Grass Cache usa el mismo salteo con su candado: visto en el código, no probado.

### 3. Si la restauración falla, BodySlide queda apuntando a carpetas borradas

**Menor.** Tras `RESTAURACION_FALLIDA`, `Config.xml` sigue con las rutas temporales de la corrida, que ya no existen. Si el
usuario abre BodySlide antes de reabrir Sky-Claw ve dos avisos («No read/write permission for game data path!» y el mismo para
«project path») que piden abrirlo como administrador, y la lista de presets aparece **vacía**. No es un problema de permisos: se
arregla reabriendo Sky-Claw. El panel ya dice que hay que reabrir, pero no advierte de esto.

## Desvíos y límites

- **C5 usó CBBE Slim en la construcción cortada**, para distinguir lo viejo de lo nuevo. Los criterios decían CBBE Curvy. El resto se hizo con Curvy.
- **C1 se da por PASS con la segunda construcción.** El criterio pide que «una construcción nueva termine bien» y no dice en cuántos
  intentos. La primera falló después de que `restore-original` cumpliera todo lo suyo, por un defecto que no es de #1296.
- En C1, una foto del estado se tomó con la construcción en curso y se renombró (`10_construccion_en_curso`).
- Las carpetas de las corridas cortadas quedan en `mo2\.skyclaw\bodyslide` después de recuperar. Ya se había visto en la Activación.
- La primera parte (C0 y el corte de C1) la corrió otro agente, que se quedó sin cuota. Se verificó su evidencia antes de seguir.
- No se probó un corte de luz ni apagar la PC, ni el rescate de Grass Cache, que usa el mismo código de publicación.

## Evidencia y estado del rig

En `G:\Tests_Agentes\claude\bodyslide-rig-salidas\evidencia`, una carpeta por caso (`C0` a `C5`) con fotos de archivos por SHA-256,
capturas y registros; `registros_de_skyclaw`; `scripts`; `rig_final` con lo que la prueba dejó en el rig, y `construccion_del_exe`. Índice `SHA256SUMS.txt`:
SHA-256 `49a3ee67e8c8f3925111a65c9bed81b3d8c8279a7dceab790fef1c53457799eb`. No contiene claves.

El rig quedó como antes de la prueba: 390 de 390 archivos iguales al listado del inicio, sin archivos de más en `mods`, con la salida,
Scratch y `overwrite` vacíos y ningún programa abierto. Solo quedan de más los registros propios de MO2 (`mo2\logs`).
