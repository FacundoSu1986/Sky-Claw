# Resultados del rig de Activación de BodySlide

> **Estado (2026-12-26).** Hubo dos series. La **primera** dio **FAIL** en AC-1 y se frenó ahí. La **segunda**, con el problema
> corregido y otro sello, dio **PASS en los seis casos**. AC-2 tuvo un paso que el preregistro no preveía:
> [está declarado](#desvío-en-ac-2).
>
> **Auditoría:** APTO CON LIMITACIONES ([informe](AUDITORIA.md)). **Firma del propietario:** [dada](#firma-del-propietario).
> La barrera pasa a `True` en `main` con el merge del PR C.

## Primera serie: FAIL en AC-1

AC-3a dio PASS y AC-1 dio FAIL. La serie se frenó ahí: AC-2, AC-4, AC-5, AC-6 y M5 **no se corrieron**. Según el
[preregistro](PREREGISTRO.md) §4, con un FAIL la barrera vuelve a `False` y el PR no se mergea.

Preregistro sellado `eb20b22f74f0d75039fee0d73a85a6221b25079deb49da71ca9f6a3453712c0f`, en el commit `47f54ba46`. Antes de cada
caso se comprobaron los SHA-256 de §2 y las condiciones de §3: todo coincidía. Los botones los tocó el agente (§4).

| Caso | Resultado | Qué pasó |
|---|---|---|
| **AC-3a** | **PASS** | El mensaje nombra `femalebody` y los siete candidatos. Cero `BodySlide.exe` en 360 muestras (75 s). Mods, `overwrite`, perfil y los tres XML iguales byte a byte |
| **AC-1** | **FAIL** | No construyó nada. MO2 mostró «The designated write target "Sky-Claw BodySlide Scratch" is not enabled» y no lanzó el proceso. Cero `BodySlide.exe` en 861 muestras (3 min) |
| AC-2, AC-4, AC-5, AC-6, M5 | No corridos | AC-2 y AC-5 necesitan que BodySlide se lance, y con el mod deshabilitado no se lanza |

### Qué falló en AC-1

1. Sky-Claw le pide a MO2 que use el mod Scratch como carpeta de escritura. **MO2 2.5.2 no acepta un mod deshabilitado** y
   abre una ventana de error. Es la respuesta a **M1**.
2. La guía de usuario dice que habilitar ese mod «no hace falta». Quien la siga llega al mismo error.
3. El programa probado no lo detecta antes. `_exigir_habilitado` controla el mod de salida; de Scratch,
   `motivo_de_entorno_invalido` solo controlaba que la carpeta existiera. BodySlide es la única herramienta que pasa `overwrite_mod` en producción.
4. Mientras la ventana de MO2 estuvo abierta (unos 90 s), Sky-Claw siguió en «Ejecutando…» sin decir que MO2 esperaba.
5. Al cerrarla, MO2 no devolvió ningún proceso. El puente lo trata como terminalidad desconocida: puso la instancia en
   cuarentena, dejó el journal en `LANZADO` y no restauró `Config.xml` ni `BuildSelection.xml`. No se publicó nada.
6. El mensaje dice «BodySlide se lanzó», y no es cierto. Pide dos comandos de consola para volver a construir.

**Por qué es FAIL y no corrida inválida.** §6.7 habla de MO2 esperando la respuesta de una ventana suya, y acá la hubo. Pero
M1 anota este caso como una falla posible de AC-1, y la causa es una configuración que la guía da por buena. No se aplicó §6.7.

### Recuperación

Con todo cerrado, `vfs-quarantine release` y `confirm-terminal` liberaron la cuarentena y pasaron el journal a `TERMINAL`. El
arranque siguiente restauró los tres XML byte a byte, sin journals pendientes, y el puente reconectó. Quedaron dos límites:

- Los códigos de salida **no se midieron**: el agente usó un script temporal, con el texto de evidencia para AC-1, que los
  perdía. `3_recuperar.cmd` no tiene ese problema. Esto no reemplaza a AC-5.
- La carpeta de la corrida (26 archivos, `out` vacía) seguía en `mo2\.skyclaw\bodyslide` después de recuperar y reabrir.

### Mediciones

- **M1.** No: MO2 rechaza un mod deshabilitado como carpeta de escritura.
- **M2, M3, M4.** Sin dato: BodySlide no llegó a abrirse.
- `archives.txt` del perfil quedó vacío después de AC-1 y al cerrar MO2. Se repuso de la copia.

### Evidencia y estado

En `G:\Tests_Agentes\claude\bodyslide-rig-activacion-serie1\evidencia` (`AC-3a`, `AC-1`, `AC-1-recuperacion`), con índice
`SHA256SUMS.txt`: SHA-256 `d00e926ae595796efc58d96b94f5b606551ac1e994356e68b741ecd1bec04022`. No contiene la clave.

El rig quedó cerrado, con el perfil, los XML y `BodySlide.exe` iguales a la copia, y salida, Scratch y `overwrite` vacíos. No
es el cierre de §7: siguen el `config.toml` con la clave y el `ModOrganizer.ini` de la serie, hasta que el propietario decida.

### Para volver a probar

1. Rechazar antes de lanzar si Scratch no está habilitado. **Corregido** en este PR y medido en la segunda serie (M6).
   También se rechaza si la carpeta está escrita con otras mayúsculas. Eso no se midió: sale del código de MO2 2.5.2,
   que compara la carpeta de escritura letra por letra
   ([`organizercore.cpp`, línea 2054](https://github.com/ModOrganizer2/modorganizer/blob/v2.5.2/src/organizercore.cpp#L2054)).
2. Corregir la guía de usuario y el mensaje «BodySlide se lanzó». **Corregido** en este PR.
3. Programa nuevo, ensayo en seco **con una construcción completa** y sello nuevo. Este seco no la tuvo: por eso el problema
   recién apareció en AC-1. **Hecho** antes de la segunda serie ([SECO.md](SECO.md) §6).

## Segunda serie: PASS en los seis casos

Preregistro sellado `e969a971b78f19d3192b595109e251e9e663ea4925b40a734a9aa17ccefd67a7`, en el commit `2406a0e60`. Programa
construido en `a279d2f23` (`SkyClawApp.exe` `f9955f93…`). Al empezar se comprobaron los SHA-256 de §2 y las condiciones de
§3: todo coincidía. Cada caso se corrió una vez, en el orden de §4, sin corridas inválidas. Los botones y la aprobación los
tocó el agente, a pedido del propietario (§4).

| Caso | Resultado | Qué pasó |
|---|---|---|
| **AC-3a** | **PASS** | El mensaje nombra `femalebody` y los siete candidatos. Cero `BodySlide.exe` en 290 muestras (60 s). Mods, `overwrite`, perfil y los tres XML iguales byte a byte |
| **AC-1** | **PASS** | «Ritual «bodyslide» completado.», 19 s después de aprobar. Un solo `BodySlide.exe`, con `-t` hacia `mo2\.skyclaw\bodyslide\0748a771…\out`. 14 `.nif` y el registro de propiedad. `femalebody_0.nif` y `femalebody_1.nif` tienen `CBBE`, `Bra` y `Panty`. Los tres XML vuelven byte a byte. Cero journals y ninguna carpeta de corrida |
| **AC-2** | **PASS**, con un [desvío](#desvío-en-ac-2) | La aprobación apareció antes de cualquier `BodySlide.exe`. Después de aprobar se cumplen los mismos criterios de AC-1. El asistente avisa «BodySlide (CBBE) terminó en 0.5 min.» |
| **AC-4** | **PASS** | «Cerrá BodySlide.exe (pid 20548) y volvé a intentar: usa la misma configuración que esta construcción. No se cambió nada.» En 288 muestras (60 s) hubo solo ese proceso. Entre antes y después no cambió nada, medidos los dos con BodySlide abierto |
| **AC-5** | **PASS** | MO2 se cerró 8 ms después de aparecer BodySlide, que seguía corriendo. Unos 30 s después, Sky-Claw avisó que no puede confirmar si BodySlide terminó. El mod de salida no cambió, el journal quedó en `LANZADO` y la instancia, en cuarentena. Los dos comandos salieron con código 0, el arranque siguiente restauró los tres XML byte a byte y la construcción nueva cumplió todo lo de AC-1 |
| **AC-6** | **PASS** | «No se construyó nada: este BodySlide.exe no es uno de los que se probaron con Sky-Claw (versión 6.2.0). […]» Cero `BodySlide.exe` del rig en 287 muestras (60 s). No cambió nada. El original se repuso y su SHA-256 coincide |

### Desvío en AC-2

§4 prevé un solo mensaje. El asistente contestó preguntando qué preset usar, aunque el grupo ya tenía uno guardado; el agente
respondió «CBBE Curvy», el preset de §2, y recién ahí apareció la aprobación.

No es una falla del programa: `run_bodyslide` sin preset no construye y siempre pregunta, por decisión del propietario
(`sky_claw/app/agent/tools/__init__.py`, `_iniciar_run_bodyslide`). El preregistro no lo previó y la guía de usuario decía que
solo pregunta si no hay uno guardado; la guía quedó corregida. Lo que pide §4 se cumple: en las 520 muestras del primer turno
no hubo ningún `BodySlide.exe`, y en el segundo apareció después de aprobar.

### Mediciones de la segunda serie

- **M1.** Al construir, `Log_BS.txt` queda en `Sky-Claw BodySlide Scratch`.
- **M2.** BodySlide **no** reescribe `Config.xml`: tiene el mismo hash antes y después de que BodySlide se cierra, en AC-1 y en
  AC-2. Después Sky-Claw repone el original.
- **M3.** No apareció «Choose output set». Las ventanas vistas se titulan «BodySlide» o no tienen título.
- **M4.** De la aprobación al final: 19 s desde la ventana (AC-1) y unos 9 s desde el agente (AC-2). BodySlide estuvo abierto
  menos de 2 s en las dos. La PC corría a la vez tests de otra sesión.
- **M5.** Con Steam cerrado y sin respuesta guardada, MO2 abre la ventana «Launch Steam» («This program requires Steam») y no
  lanza nada hasta que se le conteste. Sky-Claw no avisa que MO2 está esperando: sigue en «Ejecutando…». Se la dejó sin
  contestar. A los 11 minutos y medio de aprobar (600 s de límite más 90 s de espera), Sky-Claw dijo que «le pidió a MO2 que
  abriera BodySlide y no puede confirmar si se abrió ni si terminó», que no se publicó nada y que hay que correr los dos
  comandos de AC-5, que da completos. Cero `BodySlide.exe` en 4297 muestras (15 min) y el mod de salida no cambió. Cerrar
  después esa ventana, que equivale a «Cancel», no lanzó nada. Contestarla dentro del plazo no se midió.

  La recuperación se hizo al día siguiente, porque la PC se apagó con los dos programas abiertos. Los dos comandos salieron con
  código 0 y, al abrir Sky-Claw, los tres XML volvieron byte a byte y no quedaron journals.
- **M6.** Con Scratch deshabilitado, Sky-Claw se niega antes de pedirle nada a MO2: «el mod 'Sky-Claw BodySlide Scratch' no está
  habilitado en tu perfil de MO2 (…): actualizá la lista de MO2 (F5) y habilitalo». Cero `BodySlide.exe` en 242 muestras. Es
  lo que hizo fallar AC-1 en la primera serie.
- **M7.** Con una copia de `BuildSelection.xml` en `overwrite`, se niega, nombra el archivo y dice de dónde a dónde moverlo. Cero
  `BodySlide.exe` en 269 muestras.
- `archives.txt` del perfil quedó vacío después de algunas construcciones, como anticipa §7. Se repuso de la copia.

### Límites de la segunda serie

1. **La foto de archivos posterior al corte de AC-5 se pisó** con la de después de recuperar: el agente usó el mismo nombre dos
   veces. Queda la salida literal de los dos comandos que la leyeron (`despues_del_cierre.transcripcion.txt`), que muestra el
   mod de salida sin cambios. Las copias del journal en `LANZADO` y de la cuarentena están completas.
2. **El nombre `HOLD_TERMINALITY_UNKNOWN` no se ve** en la pantalla ni en el registro. Se deduce del mensaje: en el programa sale
   de una sola rama (`bodyslide_runner.py`), que es la que devuelve ese estado.
3. En el corte de AC-5, `procesos_cierre.tsv` no llegó a ver BodySlide (§7 lo anticipa). Que seguía abierto lo prueba
   `cerrar_mo2.txt`.
4. En AC-6 se ve un `BodySlide.exe` **ajeno** (`del_rig=False`): lo abrió un test de otra sesión, en su propia carpeta.
5. La carpeta de una corrida cortada queda en `mo2\.skyclaw\bodyslide` (AC-5 y M5, 29 MB cada una): Sky-Claw no la borra.
6. Se probó un grupo (`CBBE`, 14 mallas), un preset y un ganador, en una sola PC. El límite de 600 s no se midió con un grupo
   grande.
7. `main` tiene dos commits que el programa probado no incluye: `4050df8ea` (#1286; ver §2) y `5b8c6484a` (#1289), que cambia el
   SQLite del `.exe` y entró después de la serie. Los dos llegan con el merge; el segundo se cubre con
   [una construcción aparte](#construcción-con-el-exe-final).

### Evidencia y estado de la segunda serie

En `G:\Tests_Agentes\claude\bodyslide-rig-activacion\evidencia`, una carpeta por caso, con índice `SHA256SUMS.txt`: SHA-256
`665634ab1c16556cd3c790be1a7b6cedbfdecd1bdd303fc051628fa8fff3e705`. No contiene la clave.

El rig quedó cerrado el 2026-12-26 como pide §7 (`cierre\estado_final.txt`): `ModOrganizer.ini`, el perfil `4C`, `bridge_config.json`,
`BodySlide.exe` y los tres XML iguales a la copia; salida, Scratch y `overwrite` vacíos; cero journals, cuarentenas y procesos.
La clave de IA se borró del `config.toml`.

## Construcción con el `.exe` final

La recomendó el [informe del auditor](AUDITORIA.md): los dos commits de `main` que faltaban cambian el programa, y nadie había corrido
BodySlide con el SQLite nuevo. No es parte de la serie sellada.

El 2026-12-26 se construyó `SkyClawApp.exe` en `ab95bcc2e`, la rama con `main` en `5b8c6484a` adentro: SHA-256
`f72a126866019ed79956a9662fb0e08a2d169e5aebf431050a4249520d552249`, árbol limpio, sin bloqueos técnicos ni legales. Lo que se sumó
después a la rama son documentos y un comentario de un test. Se corrió **una** construcción como la de AC-1 en el mismo rig, con las
condiciones de §3 y un laboratorio aparte.

- **Cumple los criterios de AC-1.** «Ritual «bodyslide» completado.», 8 s después de aprobar. Un solo `BodySlide.exe`, 14 `.nif`, las
  tres formas en las dos mallas de `femalebody`, los tres XML byte a byte, cero journals y ninguna carpeta de corrida.
- **La salida es idéntica a la de AC-1**, archivo por archivo.
- **El programa usó el SQLite nuevo:** el `sqlite3.dll` del proceso abierto tiene la huella que fija `scripts/sqlite_fijado.py`
  (3.53.4). El candado se tomó al aprobar y se soltó al terminar.

El rig quedó otra vez como antes de la prueba. Evidencia en `G:\Tests_Agentes\claude\bodyslide-rig-final\evidencia`; el SHA-256 de su
índice es `6d544908ed94600d0207e67bef794f40473321fefb9a043070005b45b6686d00`.

## Firma del propietario

El propietario firmó el 2026-12-26 en el chat de la sesión, después de recibir el informe del auditor: «Sí, firmo». Acepta las dos
cosas que pedía el informe: el [desvío de AC-2](#desvío-en-ac-2) y que el `.exe` final lleve SQLite 3.53.4 en vez de 3.45.1. Autoriza
a mergear el PR si la CI y la construcción con ese `.exe` salen bien.
