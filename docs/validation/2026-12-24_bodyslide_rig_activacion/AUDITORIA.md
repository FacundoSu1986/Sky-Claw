# Auditoría de la segunda serie del rig de Activación de BodySlide

> **Audiencia:** el propietario, que decide si firma, y quien mergee el
> [PR #1265](https://github.com/FacundoSu1986/Sky-Claw/pull/1265).
>
> **Estado (2026-12-26): APTO CON LIMITACIONES.** Los seis casos cumplen lo que pedía el preregistro. No hay nada que obligue a
> frenar ni a repetir la serie. Esta auditoría no es la firma: la firma es del propietario.

La hizo una sesión que no corrió el rig. Las cuentas se rehicieron desde los archivos crudos con programas propios, escritos
aparte: los de `scripts_del_agente` no se usaron como prueba. No se abrió MO2, BodySlide, Sky-Claw ni Steam, y no se tocó el rig
ni la evidencia.

## Veredicto

| Caso | Veredicto | Por qué |
|---|---|---|
| **AC-3a** | **APTO** | Se negó, nombró `femalebody` y sus siete candidatos, y no abrió ni cambió nada |
| **AC-1** | **APTO** | Construyó una sola vez, por el camino previsto, y dejó todo como pide el criterio |
| **AC-2** | **APTO CON LIMITACIONES** | Cumple el criterio. El asistente hizo una pregunta que el preregistro no preveía |
| **AC-4** | **APTO** | Se negó con BodySlide abierto, dijo qué cerrar y no cambió nada |
| **AC-5** | **APTO CON LIMITACIONES** | Cumple el criterio. Falta una foto de archivos, y otras cuatro pruebas la reemplazan |
| **AC-6** | **APTO** | Rechazó el programa alterado y no abrió nada |
| **Global** | **APTO CON LIMITACIONES** | Según §4 del preregistro, los seis casos dan PASS |

**Vale para el programa construido en el commit `a279d2f23`.** El `.exe` que salga después de mergear no va a ser ese mismo: ver
[qué cambia al traer `main`](#traer-main-obliga-a-repetir).

**¿Se puede firmar?** Sí. La firma tiene que decir que acepta dos cosas:

1. El desvío de AC-2.
2. Que el `.exe` final lleva otro SQLite que el probado (3.53.4 en vez de 3.45.1).

Recomendación, que no frena el merge: cuando exista el `.exe` final, correr **una** construcción con él antes de dárselo a alguien.

## 1. El sello y el programa

| Qué se comprobó | Resultado |
|---|---|
| SHA-256 de `PREREGISTRO.md` como lo guarda git (LF) | `e969a971b78f19d3192b595109e251e9e663ea4925b40a734a9aa17ccefd67a7`. Es el mismo en `2406a0e60`, en `85fee8cf5` y en `PREREGISTRO.md.sha256` |
| Sellado **antes** de probar | GitHub registró la subida del sello el 25/12 a las 19:59:30. El primer «forjar» fue a las 20:01:08 |
| Criterios de §4 | La tabla es idéntica entre el segundo sello (`47f54ba46`) y el tercero: no se aflojó después del primer FAIL |
| Commits posteriores a `a279d2f23` en la rama | Nueve archivos, todos de `docs/`. Nada de `sky_claw/`, `scripts/` ni dependencias |
| `SkyClawApp.exe` del rig | 49.252.634 bytes, `f9955f93804d489b4decba3ccb7a415ee000d2329c524780e2672edd006f4735`: igual que §2, `exe_sha256.json` y `build_manifest.json` |
| Manifiesto de construcción | Commit `a279d2f23`, árbol `103c2bd34631724345cd75804340dd380fa39e1d` (el de ese commit), `source_tree_clean: true` |
| `condiciones.txt` de cada caso | Los ocho SHA-256 de §2 coinciden en todos |

Las horas de este documento son de la PC (UTC−3). El registro de Sky-Claw está en UTC: hay que restarle tres horas.

**Evidencia.** El índice `SHA256SUMS.txt` tiene el SHA-256 publicado (`665634ab…`). Se recalcularon los 336 archivos que lista:
coinciden todos y no sobra ninguno. El registro de cada caso es el comienzo exacto del registro final, así que nadie lo reescribió
en el medio. No se encontró ninguna clave con forma `sk-…`.

El índice se generó el 26/12 a las 06:47, después de reiniciar la PC. Prueba que nada cambió **desde entonces**. Lo anterior se
apoya en que las horas de los archivos, el registro, las fotos y la lista de procesos coinciden entre sí.

## 2. Caso por caso

Las rutas son relativas a `G:\Tests_Agentes\claude\bodyslide-rig-activacion\evidencia`.

### AC-3a: APTO

- **Mensaje:** `pantalla_mensaje.jpg` nombra `…\femalebody` y los siete candidatos.
- **No abrió nada:** `procesos.tsv` tiene 290 muestras entre 20:00:56 y 20:01:55, sin huecos de más de 0,22 s y sin ningún
  `BodySlide.exe`.
- **No cambió nada:** `antes.sha256.txt` y `despues.sha256.txt` son iguales en las capas de MO2 y en los tres XML. Solo aparece la
  carpeta vacía `.skyclaw\bodyslide`.

### AC-1: APTO

- **Resultado:** aprobado a las 20:02:29 y terminado a las 20:02:48. `pantalla_mensaje.jpg`: «Ritual «bodyslide» completado.».
- **Un solo `BodySlide.exe`** (pid 17452), con `-t` hacia `mo2\.skyclaw\bodyslide\0748a77163e1d4745f64205ec417548b\out`.
- **Salida:** 14 `.nif` y `.skyclaw\bodyslide_ownership.json`. `femalebody_0.nif` y `femalebody_1.nif` tienen `CBBE`, `Bra` y
  `Panty`, leídos con un lector propio.
- **Cierre:** los tres XML vuelven byte a byte (`config_xml.tsv`), cero journals y ninguna carpeta de corrida.

### AC-2: APTO CON LIMITACIONES

- **La aprobación apareció antes que BodySlide.** El pedido salió a las 20:05:45 (`pantalla_3_aprobacion.jpg`). `BodySlide.exe`
  (pid 3236) recién arrancó a las 20:06:13, ya aprobado.
- **Después se cumple todo lo de AC-1:** `-t` hacia su propia carpeta `81878e0f…\out`, 14 `.nif`, las tres formas, los tres XML
  iguales, cero journals y ninguna carpeta de corrida.
- **La salida es idéntica a la de AC-1**, así que comparar archivos no prueba que se haya construido de nuevo. Lo prueba
  `fechas_salida.txt`: los 22 archivos son de las 20:06:17.

**El desvío.** El preregistro preveía un solo mensaje. El asistente preguntó qué preset usar, se le contestó «CBBE Curvy» y ahí
pidió la aprobación. **No cambia el resultado:** el criterio pide que la aprobación aparezca antes de cualquier `BodySlide.exe`, y
así fue. Sin preset, el programa no construye y pregunta (`sky_claw/app/agent/tools/__init__.py`, `_iniciar_run_bodyslide`): es más
cuidadoso que lo previsto, no menos. Queda como limitación porque el sello no lo anticipó y le toca aceptarlo al propietario.

### AC-4: APTO

- **BodySlide lo abrió MO2:** `procesos.tsv` muestra el pid 20548 como hijo del MO2 del rig.
- **Mensaje:** «Cerrá BodySlide.exe (pid 20548) y volvé a intentar […] No se cambió nada.».
- **Nada cambió:** 476 archivos antes y 476 después, todos iguales. Las dos fotos se sacaron con ese BodySlide abierto (20:07:10 y
  20:08:26).
- **No apareció un segundo `BodySlide.exe`** en 288 muestras.

### AC-5: APTO CON LIMITACIONES

- **El corte sirve:** `cerrar_mo2.txt` dice que BodySlide apareció a las 20:09:33,790, que MO2 se cerró a las 20:09:33,798 y que
  BodySlide seguía corriendo.
- **El aviso llegó en plazo:** la cuarentena es de las 20:10:03,83, **30,03 s** después. El criterio pedía entre 25 y 60.
- **Journal en `LANZADO`** (`despues.journal\01753aa5a353cfa9eb1ef6ef36a3ea9c.json`) e instancia en cuarentena
  (`despues.vfs_bridge`).
- **Recuperación:** los dos comandos salieron con código 0 (`recuperacion.txt`), los tres XML volvieron byte a byte
  (`xml_tras_reabrir.txt`) y la construcción nueva terminó en éxito a las 20:13:07.

**El nombre `HOLD_TERMINALITY_UNKNOWN` se dedujo, y la deducción es válida.** No aparece escrito en ningún lado, pero todo apunta a
ese estado:

- El mensaje de la pantalla existe una sola vez en el código, en la rama que devuelve ese estado
  (`sky_claw/local/tools/bodyslide_runner.py:975-987`).
- El registro de las 20:10:03 dice «journal en LANZADO, HOLD hasta tener evidencia».
- La carpeta de esa corrida quedó guardada, y el servicio solo la conserva con ese estado
  (`sky_claw/local/tools/bodyslide_service.py:1078-1085`).

**La foto pisada.** Se perdió la lista de hashes tomada justo después del corte. Que el mod de salida quedó como estaba se sostiene
por otras cuatro vías:

1. La transcripción guardada coincide palabra por palabra con la salida original, que sigue en el historial de la sesión que corrió
   el rig. Sus 45 cambios son 36 de `.skyclaw`, 5 de Scratch y 4 de dos XML: ninguno del mod de salida.
2. La carpeta `out` de la corrida cortada está vacía: no había nada para publicar.
3. En el código, una corrida sin éxito vuelve antes de llegar a publicar.
4. A las 20:12:55, antes de publicar la construcción nueva, el registro muestra `bodyslide_ownership.json` con el mismo hash de
   antes del corte (`b211199c…`).

Alcanza para dar el caso por cumplido. No es lo mismo que tener la foto, y por eso es una limitación.

### AC-6: APTO

- **El programa estaba alterado como pedía el caso:** `38e77a98…` es el original más un byte `00` al final. Se recalculó.
- **Mensaje:** «No se construyó nada: este BodySlide.exe no es uno de los que se probaron con Sky-Claw (versión 6.2.0)».
- **Nada cambió:** 507 archivos antes y 507 después, todos iguales. Cero `BodySlide.exe` del rig en 287 muestras.
- **El original se repuso** (`exe_repuesto.txt`, `356a6b79…`), y hoy sigue siendo ese.

**El `BodySlide.exe` ajeno no cuenta.** Arrancó 16 s **después** del rechazo, lo abrió un proceso que no es del rig y su línea de
comandos es `-S -c "import time; time.sleep(120)"`: es un Python renombrado. Lo usa un test del repo
(`tests/test_bodyslide_censo_de_procesos.py`, `test_a9_con_un_proceso_real…`).

**Control cruzado.** En los seis casos, Sky-Claw le pidió a MO2 que abriera algo solo cuatro veces: AC-1, AC-2 y las dos de AC-5.
En AC-3a, AC-4 y AC-6 no hubo ningún pedido.

## 3. Desvíos que los resultados no declaran

Ninguno cambia un veredicto. No hace falta corregirlos para mergear.

1. **AC-4: BodySlide no se eligió a mano en la lista de MO2.** Lo abrió un script que llamó a MO2 con ese ejecutable, y el script no
   quedó en `scripts_del_agente`. La cadena de procesos prueba que lo lanzó el MO2 del rig, que es lo que importa.
2. **Los `.cmd` se abrieron desde un script y no con doble clic.** El de recuperación se corrió desde una terminal. Hace lo mismo,
   pero no es lo que haría un usuario.
3. **Los comandos que muestra la pantalla no se probaron tal cual.** La recuperación usó `--mo2-root` y `--bodyslide-exe`, que el
   mensaje no incluye. Por código, sin ellos se toman de la configuración guardada; eso se leyó, no se probó.
4. **AC-6 tuvo un primer registro de procesos que venció antes de forjar.** Está guardado (`procesos_antes_de_forjar.tsv`); el que
   cuenta es el segundo.
5. **AC-2 tiene 7 s sin vigilar** entre los dos mensajes del chat (20:05:34 a 20:05:41) y dos huecos de más de medio segundo. El
   registro no muestra actividad ahí, y todavía no se había aprobado nada.
6. **En AC-1 se ve menos de un segundo un `SkyClawApp.exe --help` de otra sesión.** No tocó el rig.

## Traer `main`: ¿obliga a repetir?

**No hace falta repetir los seis casos.** Pero `main` ya no tiene un commit de más, como dice `RESULTADOS.md`: el 26/12 a las 06:54
entró otro. Los dos se midieron contra el árbol que resulta del merge, que sale sin conflictos.

| Commit | Qué cambia en el programa | ¿Llega a BodySlide? |
|---|---|---|
| `4050df8ea` (#1286) | `rollback_manager.py`, el «deshacer» | **No.** Ninguno de los 21 módulos de BodySlide lo importa. Se llega a él solo a través del código de xEdit, y BodySlide no llama a ninguna de sus funciones. El preregistro ya lo preveía |
| `5b8c6484a` (#1289) | El SQLite que va dentro del `.exe`: de 3.45.1 a 3.53.4 | **Un poco.** BodySlide usa SQLite para tomar y soltar el candado que evita dos construcciones a la vez. El preregistro **no** lo preveía |

**Por qué no obliga.** En `sky_claw/`, el merge cambia ese archivo de «deshacer» y un documento: el código de BodySlide queda
idéntico al probado. El cambio de SQLite corrige una falla. Según su PR se construyó el `.exe` en Windows y arrancó, y la suite de
`main` se corrió con un SQLite nuevo. Si el candado fallara, Sky-Claw no abre BodySlide: es una falla visible, que no pisa archivos.

**Por qué hay que aceptarlo por escrito.** §2 dice que el sello no vale para una versión con cambios en `sky_claw/`, `scripts/` o las
dependencias. Leído al pie de la letra, el `.exe` final queda fuera del sello. No traer `main` a la rama no lo evita: al mergear se
juntan igual.

**Qué falta probar.** Nadie corrió BodySlide con el `.exe` que lleva el SQLite nuevo. Una construcción como la de AC-1 lo cubre,
porque toma y suelta el candado. No hace falta otra serie ni otro sello.

Esta conclusión vale para `main` en `5b8c6484a`. Si antes del merge entra algo que toque BodySlide, el puente de MO2, los candados o
las aprobaciones, hay que mirarlo de nuevo.

## 4. Lo que no se pudo comprobar

- **La lista completa de hashes del mod de salida** justo después del corte de AC-5: se perdió.
- **Que la evidencia no cambió entre la serie y el índice** (25/12 a la noche y 26/12 a las 06:47): solo por coherencia interna.
- **Las variables de aislamiento dentro del proceso de MO2.** Hay prueba indirecta: lo que lanzó MO2 escribió en la carpeta del
  laboratorio.
- **Los comandos de recuperación tal como los muestra la pantalla:** ver el punto 3 de la sección anterior.
- **Lo que hizo falta creerle al PR #1289:** su construcción en Windows y sus tests no se repitieron acá.
- **El CI de `85fee8cf5`:** al cerrar esta auditoría todavía estaba corriendo. Tiene que terminar en verde antes de mergear.
- **Cómo se ven los cuerpos dentro del juego:** no era parte de esta prueba. Se probó un solo grupo, un preset y una PC, como ya
  dicen los resultados.

## Cierre

### Semáforo de Cierre: 🟡 AMARILLO — MEDIA

- **Estado:** `DONE_WITH_LIMITATIONS`
- **Recomendación al propietario:** se puede firmar, aceptando por escrito el desvío de AC-2 y el cambio de SQLite.
- **SHA / Versión verificada:** programa `a279d2f23`; preregistro `2406a0e60`; resultados `85fee8cf5`; `main` `5b8c6484a`.
- **Honestidad de verificación:**
  - *Ejecutado:* los SHA-256 del sello, del programa y de los 336 archivos; el conteo de procesos, fotos y formas de cada caso; el
    merge simulado y el mapa de imports.
  - *Leído en código:* la rama del aviso de AC-5, el corte antes de publicar, la pregunta del preset y los argumentos por defecto de
    los comandos.
  - *No verificado:* lo de la sección 4.
- **Hallazgos clasificados:**
  - 🔴 Bloqueantes (P0/P1): ninguno.
  - 🟡 Diferidos (P2): una construcción con el `.exe` final; los comandos de recuperación tal como los muestra la pantalla.
  - 🟢 Descartados (P3): los demás desvíos de la sección 3.
- **Por qué corresponde detenerse ahora:** los seis casos cumplen el criterio sellado y nada de lo encontrado lo contradice.
