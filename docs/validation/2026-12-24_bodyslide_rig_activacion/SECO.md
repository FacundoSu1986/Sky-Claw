# Seco — rig de Activación de BodySlide

> **Audiencia:** el propietario, quien corra la serie y el auditor.
>
> **Estado:** hecho el 2026-12-24 y el 2026-12-25 en el Windows del propietario, por un agente. **No es la serie:** ningún caso del
> [preregistro](PREREGISTRO.md) quedó aprobado ni desaprobado. Las vueltas 1 a 5 son de antes de la
> [primera serie](RESULTADOS.md) y no construyeron ningún cuerpo; la 6 y la 7 son de antes de la segunda y sí construyeron (§6).

## 1. Con qué se hizo

Con cinco construcciones, todas `controlled_certifiable` y con el árbol limpio. La primera serie probó la de la vuelta 5; la
segunda prueba la de la vuelta 7. Las dos incluyen `main` (`4625b4e16`).

| Pieza | Valor |
|---|---|
| Commit, vueltas 1 a 3 | `1ad784aa5a2619620b99d02e6ed5ad7a955fe149` |
| `SkyClawApp.exe`, vueltas 1 a 3 | 49.075.105 bytes, SHA-256 `32f9e9e8c50d20271e972a130b205ec5f60d78b82131e45c0b697e24bc9581b8` |
| Commit, vuelta 4 | `78c767a6ae83325f4e85c883ec75cc4e228d4286` |
| `SkyClawApp.exe`, vuelta 4 | 49.106.908 bytes, SHA-256 `50601771bd1b889d4be32502fe4394d940ed5c0cfe68eb8ab1072bff3670242b` |
| Commit, vuelta 5 | `eeb481486c506cc63047efb1c9e9766b85adc11b` |
| `SkyClawApp.exe`, vuelta 5 | 49.248.866 bytes, SHA-256 `951b20974fca3cc90f5d44bc8dab2bbd92373d03f8d0a5617a25c9292014c683` |
| Commit, vuelta 6 | `a7eef6b0e03ef55bacf5f20e28e58c8ff0b8e15e` |
| `SkyClawApp.exe`, vuelta 6 | 49.248.869 bytes, SHA-256 `a73631a5015a06860fa0a28bc37c1b212bc40faa6036e8edd285d454341dd815` |
| Commit, vuelta 7 | `a279d2f23f0831357929feba6d2d462a91eb4725` |
| `SkyClawApp.exe`, vuelta 7 | 49.252.634 bytes, SHA-256 `f9955f93804d489b4decba3ccb7a415ee000d2329c524780e2672edd006f4735` |
| `BodySlide.exe` | SHA-256 `356a6b79de9efe5ecbf5cad136193dd1f29ef21e5b7976f7981c889139445a3a` |
| `Config.xml` | SHA-256 `decc27d42134e45af8172bb1ef9c7aadcd57f1483be46468a6fd97f7bbf0aa15` |
| `BuildSelection.xml` | SHA-256 `83be048a904f80c70cb344aa7d7d325f1a8cf1a1b7973d74e006950f8c9b45f0` |
| `BodySlide.xml` | SHA-256 `882f4ccabbc4dec2937ff68364901931d28654de3395d0ed4659f7e02c4d666b` |
| Puente (`bridge_config.json`) | SHA-256 `7da2a2a12ce0f8d27f39b1f5efa74ab88201df8b960ee2e112877154da847733` |

Los cuatro archivos de BodySlide coinciden con §3 del [preregistro 4c](../2026-12-12_bodyslide_rig_4c/PREREGISTRO.md).

## 2. Qué se probó

Las primeras cinco vueltas: la segunda con los scripts corregidos y el laboratorio creado de cero; la tercera, corta, para la
versión final de `evidencia.ps1`; la cuarta con la segunda construcción, y la quinta, el 2026-12-25, con el programa de
la primera serie. La cuarta y la quinta repitieron todo lo de la tabla menos los programas señuelo, la comprobación de Jobs y la clave inventada, que quedaron probados en las anteriores.

| Prueba | Resultado |
|---|---|
| `1_abrir_mo2.cmd` y `2_abrir_skyclaw.cmd` desde el Explorador | Abren. MO2 y Sky-Claw quedan fuera de todo Job |
| Puente | Conecta en las cuatro vueltas con Sky-Claw (1, 2, 4 y 5), y vuelve a conectar solo al reabrir MO2 después del cierre forzado |
| AC-3a (ensayo) | El mensaje nombra `femalebody` y los siete candidatos; ningún `BodySlide.exe`; mods de salida y scratch, `overwrite`, `modlist.txt`, XML y ejecutable iguales |
| `cerrar_mo2.ps1`, con BodySlide abierto desde el MO2 del rig | Espera, cierra ese MO2 a los 15 ms de ver BodySlide (21 en la vuelta 4 y 11 en la 5) y BodySlide sigue abierto. No toca un `ModOrganizer.exe` ni un `BodySlide.exe` de otra carpeta |
| `3_recuperar.cmd` | Con un programa del rig abierto se niega (código 1). Con todo cerrado y nada pendiente corre los dos pasos: 0 y 1, porque no hay journal que confirmar |
| `evidencia.ps1` | Fotos `antes` y `despues` en 2 s; muestras cada 200 ms con línea de comandos y título de ventana |
| Clave en el `config.toml` | Con una clave inventada: sobrevive al guardado de una elección y no aparece en los logs ni en la evidencia |

## 3. Qué se corrigió antes del sello

1. **`3_recuperar.cmd`** buscaba los programas por nombre: el `SkyClawApp.exe` de otro agente o el MO2 de todos los
   días lo frenaban, y le pedía al operador cerrarlos. Ahora mira la ruta del ejecutable.
2. **`evidencia.ps1`** es nuevo: §7 pedía la captura y no había con qué hacerla. Cubre todos los mods y el perfil, no
   solo la salida: en el sondeo C4-5, BodySlide había reescrito mallas del mod CBBE.
3. **Entre casos** se vacía `overwrite`: BodySlide deja ahí `Log_BS.txt` cada vez que se abre bajo MO2. Sin ese paso,
   el caso siguiente a AC-1, AC-2 o AC-4 no podía cumplir §3.5.
4. **Guía:** la clave va antes de abrir Sky-Claw; el botón se llama «Elegir y forjar»; los ganadores están debajo de
   «Guardar y forjar»; y para AC-4 se usa la entrada `C4-1`, porque `calentamiento` lanza una construcción.
5. **`mo2\.skyclaw\bodyslide`**, vacía, aparece al intentar construir. Está fuera de las capas de MO2.
6. **`archives.txt`** del perfil: MO2 lo vacía mientras corre un programa. Quedó anotado en §7 para que no se lea
   como un cambio de Sky-Claw.

7. **Steam cerrado** (vuelta 5): el primer intento de abrir BodySlide desde MO2 no lanzó nada, porque MO2 preguntaba
   «Launch Steam». En las vueltas anteriores Steam estaba abierto. El `ModOrganizer.ini` del rig lleva ahora guardada
   la respuesta «seguir sin Steam» y no volvió a preguntar. Sky-Claw lanza por el mismo MO2, así que un usuario con
   Steam cerrado puede toparse con esa ventana: se mide en M5.
8. **Un intento de AC-3a del propietario, el 2026-12-24, no llegó a empezar:** el Sky-Claw de una prueba de otro agente
   ocupaba `localhost:8080` y el del rig no arrancó. No se tocó ningún botón y el rig quedó igual.

Los criterios de PASS de §4 no se tocaron.

## 4. Qué no probaron las vueltas 1 a 5

- Una construcción real, el pedido desde el chat (la clave del ensayo era inventada) y el bloqueo de AC-4.
- `3_recuperar.cmd` con una cuarentena y un journal de verdad: los códigos 0 y 0 se ven recién en AC-5.
- Que el puente lance su proceso con la respuesta de Steam guardada: se probó abriendo BodySlide desde MO2, y con el
  puente se ve recién en AC-1.

Las vueltas 6 y 7 cubrieron la construcción, la recuperación y el lanzamiento con esa respuesta (§6).

## 5. Cómo quedó el rig

Restaurado desde `G:\SkyClaw_Rigs\BodySlide_Rig\backup_antes_activacion`, con los hashes comparados: `overwrite` y los
mods de salida y scratch vacíos, sin journals ni procesos, y el laboratorio solo con su `config.toml`. Desde la vuelta 5 se
usa uno sin clave; el del propietario quedó como estaba. Después de la vuelta 7, `modlist.txt` y `ModOrganizer.ini` son los de
§2 del preregistro. La evidencia del seco está en `G:\Tests_Agentes\claude\bodyslide-rig-activacion-seco`.

## 6. Vueltas 6 y 7, con una construcción completa

Son del 2026-12-25, después de la primera serie, con `Scratch` habilitado y los botones tocados por el agente en la ventana de
Sky-Claw. La vuelta 6 probó el arreglo de AC-1. Mientras corría entró a la rama otro cambio del programa (`590e9e713`: no
construir si otra copia tapa la configuración de BodySlide), así que se rearmó y la vuelta 7 repitió todo.

| Prueba | Vuelta 6 | Vuelta 7 |
|---|---|---|
| AC-3a | Nombra `femalebody` y los siete candidatos; ningún `BodySlide.exe`; nada cambió | Igual |
| AC-1 | Cumple el criterio entero: 14 `.nif`, las tres formas, XML repuestos, sin journals ni carpeta de corrida | Igual |
| AC-5 | MO2 cerrado 17 ms después de ver BodySlide; aviso a los 30 s; journal en `LANZADO` y MO2 en cuarentena | 11 ms; lo demás, igual |
| Recuperación | `3_recuperar.cmd` dio 0 y 0; los tres XML volvieron al abrir; la construcción siguiente salió completa | Igual |
| `Scratch` deshabilitado (M6) | Se niega antes de pedirle nada a MO2, nombra el mod y dice cómo habilitarlo | Igual |
| Copia de `BuildSelection.xml` en `overwrite` (M7) | No se probó | Se niega, nombra el archivo y dice de dónde sacarlo y adónde llevarlo |

Qué se vio de nuevo:

1. El aviso de AC-5 mostraba los dos comandos sin el programa ni la evidencia, y la CLI los rechaza sin ella. Lo señaló
   CodeRabbit; se corrigió antes de la vuelta 6, que ya lo mostró completo en la ventana.
2. Después de AC-5 queda la carpeta de la corrida cortada, de unos 29 MB. Sky-Claw no la borra.
3. MO2 dejó `archives.txt` vacío después de cada construcción.
4. En AC-5 de la vuelta 7, `evidencia.ps1` no llegó a ver a BodySlide entre dos muestras. Lo vio `cerrar_mo2.ps1`, que mira más
   seguido y anotó que seguía abierto.

Los scripts de `driver/` no cambiaron. Sin probar todavía: el pedido desde el chat, que necesita la clave del propietario, el
bloqueo de AC-4, AC-6 y M5.
