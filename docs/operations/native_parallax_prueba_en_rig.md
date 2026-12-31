# Prueba del generador nativo de parallax en un rig real

> **Audiencia:** operadores (no hace falta ser técnico).
>
> **Estado:** **beta** (ver [native_parallax_beta.md](native_parallax_beta.md): qué significa y cómo ajustar la profundidad). El gate de calidad no tiene umbrales validados: **todo** lo que se genera queda «en revisión»
> y la herramienta lo escribe solo si se lo pedís (`--incluir-revision`). Esta prueba existe justamente para juntar los datos
> con los que se calibran esos umbrales.
>
> **Fuentes canónicas:** `sky_claw/local/native_parallax/cli.py`, `sky_claw/local/native_parallax/lote.py`,
> [ADR 0014](../adr/0014-native-parallax-producto-brief-y-dependencias.md) («Actualización de NP-A0a») y
> `sky_claw/local/native_parallax/AGENTS.md`.
>
> **Verificación.** Hay pruebas de [generación y verificación con `texconv` en Windows](../audits/2026-12-27_parallax_produccion.md)
> y un [ensayo con tres mapas](../design/research/native-parallax/np-d0b-matsynth-2026-12-27.md). Cada perfil requiere comprobar los archivos que efectivamente cargan MO2 y el juego.

## Qué toca y qué no

- **Lee** la carpeta de entrada que le indiques. Nunca la modifica.
- **Escribe** las texturas solo en `<mods>\Sky-Claw - Native Parallax Output` (el mod de salida) y en su subcarpeta de control
  `.skyclaw-output`. Si se corta a la mitad (cierre, Ctrl+C, corte de luz), la próxima corrida lo recupera sola. Además deja,
  fuera del mod: el informe `informe_parallax.json` (en la carpeta actual o donde le indiques con `--informe`), una carpeta
  temporal propia que borra al terminar (si no puede, te avisa) y el estado del bloqueo que evita que dos instancias escriban a
  la vez, en la carpeta de datos de tu usuario.
- Usá un `--informe` por lote, fuera de los mods, de las texturas y de los archivos de configuración. Cada corrida reserva su nombre, marca `EN_CURSO`
  y publica el informe final al terminar. Si existe otro documento o el informe está en uso, elegí un nombre nuevo.
- Para volver atrás, desactivá el mod de salida en MO2. Conservá los archivos hasta comprobar el resultado.
- **No crea `meta.ini` ni lo habilita en MO2**: tenés que refrescar MO2 (F5) y activarlo a mano. No verifiqué cómo lo
  muestra MO2; si no aparece, avisá.

## Preparación (una sola vez)

1. Windows, con el repo **al día**: el comando vive en `main` desde el PR #783, y una copia vieja del repo da
   `No module named sky_claw.local.native_parallax.cli`. Hacé `git fetch origin` y trabajá desde una copia de `origin/main` (lo más
   seguro es una carpeta aparte, por ejemplo `git worktree add .worktrees\rig -b rig/prueba origin/main`, para no mover tu copia de trabajo).
   Corré todos los comandos **desde la carpeta de esa copia**.
   **Comprobá de qué copia importa el código.** Si usás un entorno virtual que vive en otra carpeta (por ejemplo el de tu copia principal),
   puede importar `sky_claw` de **esa otra copia, más vieja**, y generarías con código viejo sin que nada lo avise (le pasó a la prueba del 30/10).
   Antes de generar: `.venv\Scripts\python -c "import sky_claw; print(sky_claw.__file__)"` tiene que imprimir una ruta **dentro de la carpeta de tu copia
   al día**. Si apunta a otra, corregí la ruta antes de generar.
2. Desde fuentes, instalá las dependencias fijadas con `uv sync --locked --extra dev --extra native-parallax`. Con la edición de Windows
   `SkyClawApp-native-parallax.exe` podés omitir este paso y usar `--parallax`. La edición base permite diagnosticar y verificar.
3. El `texconv.exe` oficial **fijado por el proyecto** (DirectXTex, versión `may2026`). Bajalo de
   `https://github.com/microsoft/DirectXTex/releases/download/may2026/texconv.exe` (es el origen que fija el proyecto: `TEXCONV_PIN_VIGENTE`
   en `export.py`; pesa 966 480 bytes). La herramienta verifica su huella SHA-256 y se niega a correr con cualquier otro. Para comprobarla vos:
   `certutil -hashfile G:\Herramientas\texconv.exe SHA256` (con la ruta completa del archivo que vas a usar) tiene que dar
   `dcfdec10244e02cf5037fba089c55fb7e1326b1c8181742d77d15fa5cb5eef06`.
4. Decile dónde está (en la misma ventana de consola, antes de los comandos):
   `set SKYCLAW_TEXCONV_EXE=G:\Herramientas\texconv.exe` en cmd o `$env:SKYCLAW_TEXCONV_EXE='G:\Herramientas\texconv.exe'` en PowerShell.

### Windows y línea de comandos

El programa instalado usa los mismos comandos que `.venv\Scripts\python -m sky_claw --parallax`. El ejemplo de PowerShell
usa un proceso en primer plano para poder leer su código aunque el ejecutable se haya compilado sin consola. Cambiá las rutas
antes de ejecutarlo. Elegí una carpeta de trabajo nueva y mantené el perfil habitual fuera de la prueba.

```powershell
$programa = '.\SkyClawApp-native-parallax.exe'
$prueba = 'G:\Tests_Agentes\Operador\Parallax'
$env:TEMP = $env:TMP = (New-Item -ItemType Directory -Path "$prueba\temporales" -Force).FullName
$env:SKYCLAW_TEXCONV_EXE = 'G:\Herramientas\texconv.exe'
$proceso = Start-Process -FilePath $programa -ArgumentList "--parallax autoprueba --informe `"$prueba\autoprueba.json`"" -WindowStyle Hidden -Wait -PassThru
$proceso.ExitCode
Get-Content "$env:USERPROFILE\.sky_claw\logs\parallax.txt"
```

El ejecutable no abre una consola. El texto de la última corrida (avisos, veredicto y errores) queda en ese archivo, que se
reemplaza en cada comando de `--parallax`. Si la salida ya está redirigida, el texto va ahí y el archivo no se escribe.

Usá una ventana nueva y cerrala al terminar para que los cambios de entorno queden solo en esa sesión. Esta autoprueba usa
un mod temporal que se descarta. El comando `verificar` de abajo es para las salidas persistentes de `generar`.
Los ejemplos desde fuentes conservan la entrada directa al módulo.

## Paso 1 — Autoprueba (5 minutos, no usa tus texturas)

```
.venv\Scripts\python -m sky_claw.local.native_parallax.cli autoprueba
```

Fabrica una textura sintética, corre **todo** (lectura, integración, `texconv` real, escritor sobre el disco) en una carpeta
temporal y revisa que lo generado sea un BC4 válido. Tiene que terminar en `AUTOPRUEBA OK`. Si dice `AUTOPRUEBA FALLÓ` o
`Error:`, copiá el texto de la consola y el archivo `informe_parallax.json` que deja en la carpeta actual.

## Paso 2 — Elegí 5 a 10 texturas

Copiá a una carpeta nueva (por ejemplo `G:\Tests_Agentes\Operador\Parallax\entrada`) **solo** los mapas normales (`*_n.dds`) que quieras
probar, **conservando su estructura** `textures\...` (por ejemplo `entrada\textures\architecture\whiterun\muro01_n.dds`).
Conviene variar: piedra, madera, tierra, algo con relieve fuerte y algo suave. Pautas:

- Lados **potencia de 2** (256, 512, 1024, 2048, 4096). Los otros se rechazan y el informe lo dice.
- Sin un `*_p.dds` al lado: si ya hay uno (puede ser autoral) esa textura se omite a propósito.
- Las de 4096×4096 tardan del orden de 30 s y usan varios GiB de RAM (medido en Linux: unos 4 GiB; con `--bordes neumann`, casi 9 GiB y unos 4 minutos); empezá con 1024 o 2048.
  Si a una textura no le alcanza la memoria, esa queda `NO_PROCESADA` con el motivo y el lote sigue con las demás.

## Paso 3 — Mirar tu perfil y generar

**Primero mirá si otro mod ya trae su parallax para esas texturas.** El juego usa uno solo de los dos: si la salida queda con más prioridad, el mapa que hizo el otro autor deja de verse.
Esto solo mira, no escribe nada:

```
.venv\Scripts\python -m sky_claw.local.native_parallax.cli perfil --mod "Nombre del mod" --mods D:\MO2\mods --data-root D:\MO2
```

(`--mod` es el mod de donde copiaste los mapas normales, tal como figura en MO2. Si jugás con un perfil que no es `Default`, agregá `--perfil "Nombre del perfil"`.) Sale con 0 si no hay
nada que decidir y con 4 si hay avisos:

| Aviso | Qué significa | Qué hacer |
|---|---|---|
| `TAPA EL PARALLAX DE OTRO MOD` | ese mod ya trae su `*_p.dds` y el juego usaría el de Sky-Claw. Puede ser el mismo mod de texturas, si lo actualizaste y ahora lo trae | ¿preferís el suyo? Dale a ese mod **más prioridad** que a la salida (más abajo en la lista de MO2) o, si todavía no la generaste, sacá esa textura de tu carpeta de entrada. ¿Preferís el de Sky-Claw? No hagas nada |
| `SALIDA TAPADA` | es al revés: el juego usaría el `*_p.dds` de ese mod, no el de Sky-Claw | si lo elegiste vos, está bien. Si no, dale más prioridad a la salida; el de `overwrite` gana siempre, así que ese hay que sacarlo de ahí |
| `SALIDA NO HABILITADA` | el mod de salida todavía no está activo en ese perfil | es lo normal la primera vez: activalo después de generar (paso 4) |
| `ENTRADA TAPADA`, `ENTRADA FUERA DEL OVERLAY` | el juego no usa la normal de este mod: la tapa otro, o está oculta | no la generes desde este mod |

Es una vista del `modlist.txt` y de los archivos sueltos: **no ve el parallax que esté dentro de un `.bsa`**, y no reemplaza mirar la pestaña «Datos» ni probar en el juego.

**Después, generá:**

```
.venv\Scripts\python -m sky_claw --parallax generar --carpeta "G:\Tests_Agentes\Operador\Parallax\entrada" --mods D:\MO2\mods --incluir-revision --informe "G:\Tests_Agentes\Operador\Parallax\informe_parallax.json"
```

(`--mods` es la carpeta `mods` de tu MO2.) Muestra una línea por textura con sus métricas y el veredicto del gate, un
resumen, y escribe `informe_parallax.json`. Los `*_p.dds` quedan en `D:\MO2\mods\Sky-Claw - Native Parallax Output\textures\...`.

Si la carpeta de entrada **es** la de ese mod (y no una copia), `generar` hace la misma revisión sola: agregale `--data-root D:\MO2 --mod "Nombre del mod" [--perfil Default]`. No mide una
textura que otro mod tapa, muestra los avisos **antes de escribir** y los guarda en el informe. Los avisos no frenan la corrida: en la primera vez el mod de salida todavía no existe en tu
lista. Sin esos argumentos no mira tu perfil, y te lo dice.
El diagnóstico de `perfil` está disponible como tool de solo lectura `diagnosticar_parallax_perfil` desde la GUI —el botón de lupa de cada fila de la pantalla «Mods»; el
resultado aparece en un panel que se cierra con la ×— y desde el agente de Telegram / `/api/chat` (solo se le pasa el nombre del mod; usa el perfil de la sesión): las dos
contestan con la misma función y sobre las mismas carpetas de MO2.

Al empezar y justo antes de publicar, Sky-Claw vuelve a comprobar las normales, las omisiones y, si se indicó perfil, las
prioridades y los avisos de MO2. Si detecta cambios entre ambas lecturas sale con `1` y no inicia la escritura.
Mantené estable el perfil durante la corrida. Las comprobaciones puntuales no bloquean cambios externos.

Repetir el comando recalcula las alturas y reutiliza las salidas vigentes (`OMITIDA`). Al cambiar parámetros solo se reemplazan
las salidas propias afectadas. Sin `--incluir-revision` se escribe el informe. Los controles de calidad actuales retienen todas
las texturas en revisión. El retiro es una operación independiente que exige la opción completa `--retirar-no-incluidas`.

**Para DXT5 o BC3**, confirmá con la fuente cómo están guardadas las normales. Sin esa información, dejá la opción
predeterminada `--dxt5 rechazar`. Si el autor lo confirma, agregá `--dxt5 rgb` para XYZ en los canales rojo, verde y azul,
o `--dxt5 ag` para DXT5nm con X en alfa e Y en verde. En este último caso se reconstruye Z. La opción vale para todas las
normales BC3 del lote. Separá las variantes en carpetas distintas y omití el retiro. La caché de los demás formatos se conserva.

### Cómo leer el informe

Primero mirá `corrida.estado`:

- `TERMINADA`: el informe es el resultado de esa corrida (`inicio` y `fin` dicen cuándo, en hora UTC).
- `EN_CURSO`: todavía está corriendo **o se cortó** (Ctrl+C, la ventana cerrada, un corte de luz, el sistema sin memoria). No describe ningún resultado: si no hay ninguna
  corriendo, volvé a correr el lote.

Después mirá `perfil`, que es si el juego va a usar lo que se generó. No cambia el código de salida:

- `null`: no se miró tu perfil de MO2 (faltaron `--data-root` y `--mod`), así que **no se sabe**.
- `avisos` vacío: al empezar la corrida, en las texturas de ese mod, nada tapaba la salida ni la salida tapaba el parallax de otro.
- `avisos` con algo: qué textura, qué mod y qué pasa. La tabla del paso 3 dice qué hacer con cada uno.

Por último, el informe describe cada textura con los siguientes campos.

| Campo | Qué dice |
|---|---|
| `veredicto` | lo que decidió el gate con las métricas: `REVIEW` mientras no haya umbrales validados |
| `estado` | `ESCRITA` incluye la caché vigente. `EN_REVISION` indica que se retuvo la textura. `NO_PROCESADA` indica un fallo de cálculo o exportación. `NO_ESCRITA` indica que no se publicó. `SIN_CONFIRMAR` indica que la escritura empezó y se desconoce cómo terminó. |
| `efecto` | qué hizo el escritor con esa ruta: `PUBLICADA`, `REEMPLAZADA`, `OMITIDA` (la caché estaba vigente), `PRESERVADA`, `CONFLICTO`, `FALLIDA`… |
| `sha256_salida` | Huella del manifiesto confirmado para cada DDS publicado, reemplazado o reutilizado, también en `otras_rutas`. |
| `salida_anterior` | Si se retuvo la entrada nueva y el escritor confirmó que sigue la anterior, esta sección conserva su ruta, el efecto `OMITIDA` y su propia `sha256_salida`. El verificador comprueba ese DDS sin aplicarle la amplitud del cálculo descartado. |

Por eso una textura puede tener `veredicto: REVIEW`, `estado: ESCRITA` y `efecto: OMITIDA` sin que nada se contradiga, y `conteos` se calcula de la misma lista de archivos.

`amplitud` (p2, p98 y desviación estándar de la altura que se exporta, en la escala [0, 1]) dice qué tan plano quedó el mapa. **Describe, no decide**: no hay un valor «bueno»
ni un umbral. Una desviación cercana a 0 es un mapa que casi no desplaza nada en el juego; fuera de ese caso, qué tan fuerte se ve lo decide el juego (y tus ojos), no este número.

### Comprobar el resultado antes de habilitarlo

```powershell
.venv\Scripts\python -m sky_claw --parallax verificar "G:\Tests_Agentes\Operador\Parallax\informe_parallax.json" "D:\MO2\mods\Sky-Claw - Native Parallax Output"
```

La verificación es de solo lectura. Usá las dos rutas de la misma corrida. El límite del informe es 128 MiB.
El código `0` de **generar** indica que terminó el trabajo solicitado. Para decidir si se puede continuar sin intervención,
el único código de éxito es el `0` de **verificar**.

| Código de verificar | Decisión | Acción |
|---|---|---|
| 0 | PASS | El informe y los archivos superaron los controles. Inalcanzable con los umbrales actuales. |
| 1 | FAIL | Corregí el fallo. Una huella divergente puede señalar un reemplazo, otra carpeta o un informe viejo. |
| 2 | INCONSISTENTE | Revisá el JSON y la versión. Repetí el lote si falta información. |
| 3 | REVIEW | Revisá los avisos y cada resultado. También es el máximo posible para un informe anterior sin huellas. |
| 64 | Uso incorrecto | Indicá el informe y la raíz del mod de salida. |

La huella vincula el archivo con el informe. Conservá ambos en un lugar de confianza. Si alguien cambia las dos copias,
esta verificación no prueba autoría. Revisá de nuevo los ganadores en MO2 antes de activar el mod.

## Paso 4 — Mirarlo en el juego

1. En MO2, refrescá (F5), activá el mod «Sky-Claw - Native Parallax Output» y ponelo **por debajo del mod de texturas
   original** en la lista de prioridad (solo agrega archivos `_p.dds`, no pisa las normales). Si otro mod ya trae su `_p.dds`
   para alguna de esas texturas, el juego usa el del que quede **más abajo**: decidilo con los avisos del paso 3. Si no querés
   decidir una por una, dejalo **arriba de todo** (la menor prioridad): el juego usa el `_p.dds` suelto de cualquier otro mod,
   y el de Sky-Claw solo donde no hay ninguno.
2. Para que el parallax **se vea**, la malla o el terreno tiene que usar parallax (depende de tu ENB / preset / Community
   Shaders). No verifiqué cuál es tu caso: contame qué usás.
   **Antes de elegir qué mirar, preguntale a la herramienta** (solo lee, no genera nada y no necesita `texconv`):
   `.venv\Scripts\python -m sky_claw.local.native_parallax.cli elegibilidad --mod "Nombre del mod" --mods D:\MO2\mods --data-root D:\MO2 [--perfil Default]`.
   **Requisito:** `--mod` tiene que ser un mod **habilitado** de tu perfil de MO2 (una carpeta dentro de `--mods`): evalúa las texturas de ese mod, no las que copiaste a
   `G:\Tests_Agentes\Operador\Parallax\entrada`. Si probás con una carpeta suelta que no es un mod habilitado, salteá este diagnóstico (con un mod que no está habilitado devuelve un error de uso).
   Por cada textura del mod dice `SI` (hay una malla suelta del perfil donde el plugin de relieve automático usaría la salida, y cuál), `NO` (ninguna forma usaría esa salida: o todas
   las mallas que la referencian quedan fuera —relieve de fábrica que el plugin apaga, transparencia, sin colores de vértice…, con el desglose—, o el plugin elegiría antes otra
   textura suelta; también si el generador no la publicaría porque otro mod tapa la normal de entrada, o si el juego no cargaría lo publicado porque otro mod de mayor prioridad gana
   la ruta de salida o el mod de salida no está habilitado en el perfil) o `NO_VERIFICADO` (no se puede afirmar: ninguna malla suelta la referencia, la
   búsqueda del plugin depende de un archivo que no se puede comprobar, una ruta es ambigua o alguna malla no se pudo leer). Elegí para mirar las que dicen `SI`. **Límites:** no lee
   mallas dentro de un `.bsa` (las del juego base lo están: esas salen `NO_VERIFICADO`); el plugin solo actúa sobre objetos base Static, Movable Static y Container (no puertas ni
   activadores), y eso no se ve en la malla; la regla sale del código público del plugin y la versión que tenés instalada puede diferir.
   **El INI del plugin sí se mira:** el plugin solo enciende relieve con `bAutoEnableParallax` activo en `SKSE/Plugins/AutoParallax.ini` (se distribuye apagado). La herramienta lee el
   INI que **gana en tu perfil de MO2**: si está **apagado**, un `SI` pasa a `NO` (con el mod que entrega ese INI) y la salida imprime el aviso; si no hay INI en ningún mod del perfil,
   o no se puede interpretar (valor que no es `true/false/1/0`, clave repetida, archivo ilegible), **no cambia ningún veredicto** y se avisa que no se pudo comprobar. Tampoco ve un INI que viva
   solo en la carpeta del juego, fuera de MO2. La DLL (`AutoParallax.dll`) solo se comprueba por **presencia** suelta en el perfil (su ausencia avisa, no cambia nada: puede estar instalada
   fuera de MO2); la herramienta **no lee su versión**. Una prueba en el rig (02/11, **reportada**: una persona, una máquina, la DLL 1.0.6.0, una textura, una celda de prueba) vio relieve con el
   INI activo solo en objetos base Static, Movable Static y Container, **no** en puertas ni en activadores (la herramienta no ve el tipo base y da `SI` igual: es la limitación ya declarada), y con el INI
   apagado no lo vio en ninguno de los cinco tipos. **No están verificadas** otras versiones de la DLL, el INI ausente o indeterminado, ni otras texturas o mallas (ver la sección 11 de
   `docs/design/research/native-parallax/np-prueba-rig-v32-resultados.md`).
3. Comparalo con el mod desactivado, en el mismo lugar y con la misma luz, y sacá capturas. **Si ya tenés otro mod con relieve para esa textura**, no compares relieve
   contra relieve: dos mapas con relieve parecido (en la prueba del 30/10, desvíos de 48 y 32 sobre 255) no se distinguen a ojo. Compará contra un mapa **plano**.
   Dos cosas que la prueba del 30/10 vio y que **no demuestran por sí solas un defecto de la salida** según la lectura del operador (observación suya): una **banda oscura** en el borde
   de una puerta y un **tinte** (musgo) que se nota menos en un techo. La prueba que siguió (reportada) apagó las sombras de parallax de Community Shaders desde su menú, sin guardar:
   **explican solo en parte** la banda (recuperan el 47 % de su oscuridad, y sigue más oscura que con un mapa plano), y **no** recuperan el tinte del techo. La idea de que el tinte está
   pintado sobre líneas rectas que el desplazamiento deforma quedó **sin probar**. Si ves algo parecido, apagar esas sombras es una comprobación útil pero **no concluyente**.
4. **Antes de cada prueba, confirmá en la pestaña «Datos» de MO2 que la columna «Mod» del `*_p.dds` dice «Sky-Claw - Native Parallax Output»**. Un mod con más
   prioridad (incluido uno de control o de pruebas) tapa la salida; y un cambio de prioridad hecho desde la ventana de MO2 puede no aplicarse: si «Datos» sigue mostrando
   el mod anterior, cerrá MO2 y revisá `modlist.txt` antes de lanzar el juego, o esa corrida no prueba lo que creés.
5. Para ubicar qué textura usa un objeto en el juego, abrí la consola (`~`) y hacé clic en el objeto: la consola de Skyrim sin mods solo muestra su identificador. Con ese identificador lo buscás en
   xEdit para ver qué malla usa y abrís la malla en NifSkope para ver sus texturas (un mod como More Informative Console muestra más datos en la consola; no verifiqué cuántos). No supongas
   cuál es por el nombre del objeto (el aro de piedra de un pozo de Whiterun usaba `WRCityWall01`, no la textura de piedra que parecía obvia).

## Qué mandarme

- El texto de la consola y el archivo `informe_parallax.json` (tiene las métricas de cada textura: son los datos para
  calibrar los umbrales).
- Las capturas con y sin el mod, y qué viste: «se ve hundido / invertido», «ruido», «costuras al repetir», «muy plano»,
  «se ve bien».

## Si algo se ve mal: los botones

| Síntoma | Probá | Por qué |
|---|---|---|
| Relieve **invertido** (lo alto se ve hundido) | `--escala-x -1 --escala-y -1` | invertir los dos ejes a la vez da exactamente la altura al revés (invertir uno solo cambia la forma) |
| Detalle raro en texturas que vienen de otro programa | `--convencion opengl` | algunos programas exportan el canal verde al revés; Skyrim usa DirectX. La herramienta no lo adivina: lo fija el origen del archivo |
| Costura visible al repetir la textura | Compará los bordes periódicos con `--bordes neumann` en una copia | Neumann deja libres los bordes y puede conservar una inclinación real. Comprobá la unión de dos copias y revisá el [redondeo de la normal](native_parallax_beta.md#cuándo-usar-bordes-de-neumann) |
| Relieve muy plano o con puntos extremos | `--normalizacion percentiles --percentil-bajo 2 --percentil-alto 98` | recorta los extremos antes de normalizar |
| Prueba A/B de la altura (**experimental**) | `--centrado media` | lleva la **media** de la altura exportada a 0,5 (hoy queda donde caiga) sin recortar nada; la amplitud baja entre 0,5 y 1 veces. Apagado (por defecto) la salida no cambia ni un byte. Evidencia: en la celda de prueba el operador prefirió el centrado en 2 de 3 pares (2026-11-06) y en el juego real (2026-11-08) el relieve se notó en 2 de 6 lugares, uno con una textura centrada; es una persona y no es una regla (ver [native_parallax_beta.md](native_parallax_beta.md)). Compará contra la salida sin centrar, en el mismo lugar y con la misma luz |

El retiro afecta a las salidas propias de entradas que faltan en la carpeta elegida. No lo uses sobre una muestra.
Se rechaza con perfil, enumeración incompleta o cualquier omisión (código 2). Incluso una normal vacía o con un mapa
del autor sigue presente. Generá sin retiro si necesitás procesar las demás. Si falla el cálculo de cualquier textura, se cancela el retiro
y las entradas válidas aún pueden publicarse (código 1).

## Límites conocidos

- Hoy no hay umbrales validados: el gate manda todo a revisión. Por eso `--incluir-revision` es obligatorio para escribir.
- Lo que está probado en el juego (una persona, un equipo, **reportado**; ver `docs/design/research/native-parallax/np-prueba-rig-v32-resultados.md`): un `*_p.dds` en BC4
  lo usa el juego, y la salida del generador cambió lo que se ve frente a un mapa plano en **5 texturas** de una misma familia (entre 87 y 573 veces el ruido; la regla era 3 veces) y, en una
  tanda ampliada con el código actual, en **12 estaciones de 5 familias** (8 de objetos de exterior de 4 ciudades y 4 de interior; entre 22,5 y 162,6 veces el ruido, mediana 94,6).
  Todo se midió en una celda interior de prueba con luz fija y vista cercana, con Community Shaders más Auto Parallax y el post-proceso apagado, y con normales de un solo mod.
  Una prueba posterior en el **juego real** (2026-11-08: clima y hora normales sin fijar, distancia normal, ReShade encendido, una persona, 6 texturas de un mod) mostró el relieve en 2 de 6 lugares y sin rarezas (ver [native_parallax_beta.md](native_parallax_beta.md)). **No** está probado con ENB, a distancia de LOD, en otras máquinas, **ni contra otras herramientas**; se midió que **se nota**, no que sea **bueno**. A ojo, la sesión vio que
  una textura (`rottingwood01`) pasa de tablones a una superficie grumosa, y el operador lo confirmó («grumoso», 30/10, en la celda de prueba), aunque su acuerdo p95 (5,0°) es el más bajo de la tanda: **la métrica del generador no avisa de ese defecto**, así que
  mirá cada salida antes de dejarla activa. Las que salen con un acuerdo alto (más de ~20°) no se sabe todavía si se ven bien o mal.
- La CLI descubre `*_n.dds`. El decodificador admite PNG y DDS sin comprimir en RGB/RGBA de 8 bits por canal, DXT1 (BC1),
  BC5 sin signo, BC7 y DXT5 (BC3) bajo la condición de canales del paso 3. La extensión por sí sola no permite decidir entre RGB y AG.
- No hay un control de «altura» o «intensidad» en el generador: la salida siempre se normaliza a [0, 1] y qué tan fuerte se ve lo decide el juego. Un control así queda como idea
  pendiente (ver el issue de la auditoría), no como funcionalidad. `--centrado media` (experimental, #834 ítem 8) **no** es ese control: mueve la media de la altura y, como efecto secundario, reduce la amplitud (entre 0,5 y 1 veces; ver la tabla de arriba).
- Un mapa casi plano era sobre todo un defecto de la integración (unos pocos píxeles bajo el horizonte lo arruinaban) y ya está corregido; si igual lo ves en el informe (`amplitud` con
  desviación cercana a 0), mandame la textura de entrada.
- La generación solo existe como línea de comandos (sin interfaz gráfica ni agente). El diagnóstico del perfil (`diagnosticar_parallax_perfil`) sí está en la GUI y en el agente. La integración con MO2 (habilitar el mod solo) viene después.
- La carpeta se enumera con el proveedor endurecido: solo `*_n.dds` bajo `textures\`, sin seguir enlaces. Una textura que ya tiene un `*_p.dds` con la misma
  ruta de salida en la carpeta de entrada (en cualquier subcarpeta) se omite a propósito. Los `*_p.dds` de **otros mods** solo se miran con
  `perfil`, o al generar con `--data-root` y `--mod` (paso 3): se avisa, no se omite la textura. Los que están dentro de un `.bsa` no se ven.
- Códigos de salida: `0` bien, `1` el lote no quedó completo (una textura falló o no se pudo escribir, una salida anterior no se pudo retirar, o la escritura se interrumpió) **o el informe final no se pudo escribir**, `2` mala configuración (falta el `texconv`, carpeta inválida, el informe no se puede escribir…: se dice al empezar, sin procesar nada),
  `3` otra instancia ocupa la salida o el informe, `4` (solo `perfil`) hay avisos para decidir, `130` interrumpido.
- Si la escritura se corta a mitad (otro proceso toma el candado, falla el disco, no alcanza la memoria), el generador **intenta** escribir el informe con
  `interrupcion` (el motivo) y las texturas en duda como `SIN_CONFIRMAR`, y sale con `1`; no termina con un error sin informe. Si además falla la escritura del informe
  (el mismo disco), queda el que se marcó al empezar (`EN_CURSO`), no el de la corrida anterior: la consola lo avisa y el código sigue siendo `1`. Volvé a correr el mismo lote: al abrir la salida se recupera lo que haya quedado a medias.
  El informe se escribe de forma atómica (archivo temporal + reemplazo): un corte no deja un JSON truncado.
