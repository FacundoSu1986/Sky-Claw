# Parallax nativo (beta): estado y cómo ajustar la profundidad

> **Audiencia:** operadores y agentes (IA) con acceso a la línea de comandos de SkyClaw.
>
> **Estado:** **BETA.** Usable en modo asistido; sin garantías de calidad automática. Ver abajo qué significa y qué no está validado.
>
> **Procedencia.** Las valoraciones visuales históricas corresponden al operador. La nueva prueba controlada mide diferencias de imagen y conserva por separado los resultados de calibración.
>
> **Fuentes canónicas:** [guía de prueba en un rig real](native_parallax_prueba_en_rig.md),
> [resultados del rig](../design/research/native-parallax/np-prueba-rig-v32-resultados.md),
> [ADR 0014](../adr/0014-native-parallax-producto-brief-y-dependencias.md) y el issue #834.
>
> El último juicio visual del operador documentado es del 2026-11-08. El 2026-12-27 se revisaron [la generación y las licencias](../audits/2026-12-27_parallax_produccion.md) y se realizó [un ensayo de calibración y uso en Skyrim](../design/research/native-parallax/np-d0b-matsynth-2026-12-27.md).

## Qué significa «beta» acá

- **Modo asistido.** El operador genera con la línea de comandos y decide a ojo. Todo lo que se genera queda en revisión (`REVIEW`): el gate de calidad no tiene umbrales validados, así que la herramienta escribe solo si se le pide `--incluir-revision`.
- Generá con `SkyClawApp-native-parallax.exe --parallax generar` o con `python -m sky_claw --parallax generar`. La GUI y el agente ofrecen diagnósticos de solo lectura.
  El `.exe` no abre una consola: el texto de la última corrida queda en `%USERPROFILE%\.sky_claw\logs\parallax.txt`.
- **Lo probado** (una persona, una máquina, un mod de texturas, sin pares a ciegas):
  - Celda de prueba con luz fija: el relieve se notó en **12 de 12** estaciones.
  - A/B del interruptor `--centrado media` (2026-11-06): el operador prefirió el centrado en 2 de 3 pares que miró.
  - **Juego real** (2026-11-08, clima y hora normales, distancia normal): el relieve se notó en **2 de 6** lugares; en los otros 4, «casi nada». Sin tirones, parpadeos ni picos. Una textura (el piso debajo del trono del Jarl de Falkreath) se vio «grumosa».
- **No validado:** otras máquinas, otros mods de texturas, otros observadores, ENB, LOD, clima controlado.

## Qué normal conviene usar

- **La más grande que ofrezca el mod, sin achicarla antes.** Sky-Claw trabaja a la resolución del archivo. En 390
  materiales de prueba, achicar la normal de 4K a 1K bajó los aciertos de 172 a 126.
- **BC7 o sin comprimir antes que DXT5.** Sobre 48 materiales de 4K acertó en 35 sin comprimir, 29 con BC7 y 12 con DXT5.
  Si el mod solo trae DXT5, revisá ese relieve con más cuidado.

Son medidas contra alturas conocidas, no pruebas dentro del juego. Detalle en el
[ensayo NP-D2](../design/research/native-parallax/np-d2-red-periodica.md).

## Qué cambia al repetir un lote

- La primera vez que autorices la escritura con el cálculo `pcg-rfft2-v1`, Sky-Claw vuelve a generar
  las salidas de versiones anteriores. El manifiesto guarda la versión en `procedencia.entorno`.
  Si repetís el lote con la misma entrada, parámetros y entorno, una salida vigente figura como `OMITIDA`.
- Una normal frontal uniforme puede quedar un poco inclinada al guardar los canales con pocos bits.
  Sky-Claw reconoce los códigos centrales del formato y evita amplificar esa diferencia.
  El informe la marca `EN_REVISION`, con veredicto `REVIEW` y motivo `SIN_CONTENIDO`. El lote puede
  terminar con código 0. Esa textura queda sin métricas de altura y sin DDS nuevo, incluso con
  `--incluir-revision`. Si pediste retirar salidas que ya no están incluidas, el retiro de esas otras
  salidas sigue permitido. Una entrada ilegible o que cambió durante el cálculo lo cancela.
- **Un `_p.dds` anterior de la textura incluida puede seguir en uso.** Revisalo antes de activar el mod.
  Si Sky-Claw comprobó que conservó ese archivo, lo identifica en `salida_anterior` con su huella.
  Cuando no hay escrituras ni retiros, el generador avisa sin abrir el mod. En ese caso la ausencia
  de `salida_anterior` no confirma que la ruta esté vacía.
- Con bordes periódicos una pendiente constante tampoco produce relieve. Si la inclinación es
  intencional y la textura no se repite, probá `--bordes neumann` sobre una copia.

## Cuándo usar bordes de Neumann

Dejá los bordes periódicos si la textura se repite. Para una pared que termina en los bordes,
compará una copia generada con `--bordes neumann`. Mirá si conserva tanto la pendiente de la pared
como las juntas. No hay garantía de que cierre la costura al repetirla.

En una superficie frontal, incluso un canal de valor 128 en vez de 127,5 puede introducir una
pendiente. En 1024×1024, el error de ambos ejes suma cerca de 8 píxeles entre esquinas.
Con Neumann, por cada eje, Sky-Claw corrige el código central que ocupa **más de la mitad**
de los píxeles. Solo compensa el exceso respecto del código simétrico. Si aparecen 66 y 62 veces,
multiplica la componente mayoritaria por 62/66 para conservar una onda tenue. Corrige direcciones
hacia adelante cuando hay variación y conserva los empates y las direcciones constantes. En RGB565 conserva además una inclinación si hay
detalle a ambos lados del código expandido y su media está más cerca de ese código que de cero.
Una pendiente débil todavía puede confundirse con el redondeo. El parámetro de procedencia
`neutro=balance-por-eje-v1` hace que el lote regenere los mapas de Neumann al autorizar la
escritura. La caché de bordes periódicos conserva su identidad.

En un ensayo propio de CPU con 24 DDS sintéticos, mejoró la correlación con el relieve conocido
en 18 casos y quedó igual en 4. En los otros 2, la compresión BC1 y BC3 RGB dejó una pendiente
constante débil con los mismos códigos que una pared lisa. No es posible recuperarla de esos bytes.

- Se midieron cuatro superficies de 256×256 con DDS RGBA8, BC7, BC5, BC3 RGB, BC3 alfa/verde y BC1.
  Se usó DirectXTex de mayo de 2026, un solo nivel, sin GPU. Se comparó la altura ponderada con
  bordes de Neumann antes y después de corregir el neutro. La medida es la correlación de Pearson.
- Los ladrillos tienen juntas de coseno de profundidad 3/1024 y cinco repeticiones por eje, como
  en `test_neumann_quita_la_rampa_de_las_mesetas_sin_aplanar_los_ladrillos`. En BC7 la correlación
  pasó de 0,546 a 0,981. Al añadir una pendiente horizontal de 0,03 a los ladrillos, BC1 y BC3 RGB
  pasaron de 0,912 a 0,9997. Las otras superficies fueron un plano de pendientes (0,03, −0,02)
  y una onda de cuatro ciclos de amplitud 0,002. Es una prueba numérica, sin evaluación en Skyrim.

## Probar la corrección de inclinaciones

En `generar`, `--filtro coherencia` reduce el relieve de las escalas donde las pendientes de la normal
se contradicen. Puede servir si una pared se ve inclinada de punta a punta. También puede reducir
una ondulación real. El ajuste predeterminado sigue siendo `--filtro ninguno`. Es independiente de
`--centrado` y de la profundidad del efecto.

1. Usá una carpeta de prueba con su subcarpeta `textures` y dos destinos vacíos distintos.
   Compará la opción anterior y la nueva con el mismo material, convención y canales.
2. Usá `--incluir-revision` solo para producir las copias que vas a inspeccionar. El filtro es
   experimental y siempre genera un veredicto de revisión. Sin esa opción el lote las retiene.
3. Verificá el informe y los DDS de cada destino. Un código 0 de `generar` indica que terminó el lote.
   Solo un 0 de `verificar` permite continuar automáticamente. La revisión devuelve 3. El verificador
   también pide revisión si trabajaste sin perfil. Si un informe declara `AUTO_ACCEPT` con el filtro
   experimental, el verificador lo considera inconsistente y devuelve 2.
4. Para volver al método anterior, omití `--filtro` o elegí `ninguno`. Cambiar el filtro invalida la
   caché del material. El cambio de opción por sí solo deja los archivos ya escritos en su sitio.

La [calibración de coherencia](../design/research/native-parallax/np-d1-coherencia.md) documenta las
pruebas con alturas de referencia. Las comparaciones visuales anteriores a esa calibración corresponden
al modo original.

## Antes de tocar la amplitud: ¿el plugin usa la salida?

Gran parte de los «no se nota» no es un problema de amplitud. Comprobá, en este orden:

1. `.venv\Scripts\python -m sky_claw.local.native_parallax.cli elegibilidad --mod "<mod>" --mods <carpeta mods> --data-root <carpeta MO2> --perfil "<perfil con el que se juega>"` da `SI` para esa textura. Sin `--perfil` usa `Default`, que puede no ser el perfil del juego. Si da `NO_VERIFICADO` (por ejemplo, porque la malla está dentro de un `.bsa`, que la herramienta no lee), **no concluyas que no se usa**: seguí con la comprobación manual de la guía de prueba (paso 4, punto 5: consola, xEdit y NifSkope).
2. El `AutoParallax.ini` que gana en el perfil tiene `bAutoEnableParallax = true`. Apagado, ninguna salida se usa.
3. El objeto que muestra la textura es **Static, Movable Static o Container** (probado con la DLL 1.0.6.0 en una máquina). En puertas y activadores no hay relieve aunque la elegibilidad diga `SI`; las mallas con relieve de fábrica también las apaga el plugin.
   Comprobá también si el registro ganador le aplica un material de nieve. En el [ensayo de Ventalia](../design/research/native-parallax/np-d0b-matsynth-2026-12-27.md) una forma estática resultó elegible al leer su malla y solo respondió en la copia sin el material de nieve. Un cambio de intensidad no resuelve un mapa que el juego no usa. Conservá los registros y materiales del perfil original.
4. En la pestaña «Datos» de MO2, la columna «Mod» del `*_p.dds` dice «Sky-Claw - Native Parallax Output». Si dice otro mod, lo que se ve es el suyo. El comando `perfil` (guía de prueba, paso 3) lo lista para todo un mod, en los dos sentidos: quién tapa la salida y a quién le tapa el parallax ella.

## Para el agente: qué ajustar si el operador quiere más (o menos) profundidad

**Hoy no existe un parámetro directo de «profundidad» o «altura».** La salida siempre se normaliza a [0, 1] y cuánto se ve lo decide también el juego. Una barra o un parámetro `--altura` se evaluó y el operador decidió no construirlo (2026-11-08): queda como idea pendiente en #834. Lo que hay hoy:

| El operador dice… | Probá | Qué esperar | Evidencia |
|---|---|---|---|
| «Se ve plano; quiero más relieve» (y los controles de arriba están bien) | `--normalizacion percentiles --percentil-bajo 2 --percentil-alto 98` | Estira el rango central: más desviación; un pequeño porcentaje de píxeles se satura (se recorta). | **Medido en una sola textura** (ADR 0014, NP-V0d, 2026-10-24): desviación 33,8 → 55,8 sobre 255, 4,3 % saturado; el propietario la vio «más» que con la normalización por defecto. Una persona; no probado en otras texturas. |
| «Se ve puntiagudo / grumoso» | Primero, dejar de usar la salida de esa textura (no basta con no volver a generarla: ver «Cómo aplicar un cambio», paso 2) o dejar el mapa de otro mod. Si querés bajar amplitud: `--centrado media`. | Lleva la media a 0,5 y baja la amplitud entre 0,5 y 1 veces (casi nada si la textura ya estaba centrada). | En la celda de prueba el operador prefirió el centrado en 2 de 3 pares. En `rottingwood01` (la «grumosa») la amplitud baja solo ≈7 %: **no la arregla**. En el juego real la textura grumosa iba sin centrar, pero la causa no se aisló. **No hay un control para bajar mucho la amplitud.** |
| «Quiero más profundidad que la que da percentiles» | No hay otro control en SkyClaw. | — | El shader del juego (Community Shaders / Auto Parallax) puede tener su propia escala; **no está verificado** si la trae. |

Lo que **no** sirve para cambiar la profundidad: `--escala-x` y `--escala-y`. Una escala igual en los dos ejes no cambia la amplitud (la normalización la reescala); solo el signo importa (`-1` y `-1` invierte el relieve).

La desviación sola **no predice lo que se ve** (ADR 0014, NP-V0d): no prometas un resultado, proponé una prueba y que el operador mire.

## Cómo aplicar un cambio sin romper nada

1. **Respaldá** el mod de salida («Sky-Claw - Native Parallax Output») con huellas SHA-256 antes de regenerar. Para deshacer: restaurar el respaldo o desactivar el mod.
2. **Un cambio de parámetro reemplaza la salida de esa textura** (cambia su clave de caché) **solo si la textura se vuelve a escribir**. Lo que no cambió no se reescribe, y una textura que sale `SIN_CONTENIDO` (la altura queda bajo el piso de contenido y no se escribe, aunque pidas `--incluir-revision`) o que no está en la carpeta de entrada **conserva su salida anterior**. Antes de comparar, mirá en el informe que el `estado` sea `ESCRITA` y revisá el `efecto`: `REEMPLAZADA` o `PUBLICADA` es lo esperado; `OMITIDA` significa que la salida estaba vigente y no se reescribió, y `EN_REVISION` que no se escribió nada. Para **dejar de usar** una salida que no querés (por ejemplo, una textura «grumosa» ya generada): restaurá el respaldo, desactivá el mod de salida, o usá `--retirar-no-incluidas` con una carpeta de entrada que **no** la incluya (esa opción borra las salidas nuestras de **todas** las texturas que no estén en esa carpeta).
3. **Para aplicar valores distintos a texturas distintas**, usá carpetas de entrada separadas (cada una con su estructura `textures\...`), el mismo `--mods`, y **nunca** `--retirar-no-incluidas` salvo que quieras borrar el resto. Así se hizo en la prueba del juego real (dos corridas sobre el mismo mod de salida).
4. Generá con `--incluir-revision`. Corré `--parallax verificar <informe.json> "<raíz del mod de salida>"` con el mismo programa. El verificador compara los DDS con las huellas del manifiesto registradas en el informe. El código 3 pide revisión. Si falla o el informe dice `EN_CURSO`, conservá la instalación anterior. Revisá `perfil`, `estado`, `motivos` y `amplitud` antes de habilitar el resultado.
5. Confirmá en «Datos» y mirá en el juego, en el mismo lugar y con la misma luz, con y sin el mod. Si otro mod ya trae un `_p` para esa textura (lo dice el aviso `TAPA EL PARALLAX DE OTRO MOD`), «sin el mod» compara contra ese mapa, y dos mapas de relieve parecidos no se distinguen a ojo: usá un **mapa plano como control** (guía de prueba, paso 4, punto 3). **El operador decide.**

## Reglas para el agente

- No afirmes que algo «se ve mejor»: lo decide el operador mirando el juego.
- No cambies el valor por defecto de ningún parámetro del producto por un pedido de profundidad: eso se decide con evidencia, no por una preferencia.
- No toques INI, perfiles ni otros mods sin permiso expreso; avisá antes de abrir o cerrar MO2 o Skyrim.
- Separá siempre lo ejecutado, lo leído y lo no verificado.

## Límites conocidos

El [procedimiento de prueba](native_parallax_prueba_en_rig.md) detalla los límites. Sin umbrales validados, el operador revisa las salidas. DXT5 requiere conocer los canales de la fuente y elegir `--dxt5 rgb` o `--dxt5 ag` de manera explícita. El diagnóstico de MO2 ve archivos sueltos. La confirmación visual y la activación quedan en manos del operador.
