# Interfaz gráfica

> **Audiencia:** usuarios de la aplicación NiceGUI.
>
> **Estado:** Implementado con algunas capacidades dependientes del entorno.
>
> **Fuentes canónicas:** `sky_claw/app/gui/sky_claw_gui.py`,
> `sky_claw/app/gui/views/forge_dashboard.py` y
> `sky_claw/app/gui/controllers/ritual_runner.py`.
>
> **Última verificación:** 2026-08-09 sobre `origin/main` `67eaeec5` más este cambio.
> «El Panel de un vistazo» y «Estados de una tarjeta»: 2026-12-24 sobre `origin/main`
> `7c97a186` más este cambio.
> «Apariencia» verificada con un perfil de prueba en Chromium el 2026-12-29
> sobre `origin/main` `cea556cf` más este cambio.

## Arranque

```powershell
.\.venv\Scripts\python.exe -m sky_claw --mode gui
```

El binario congelado selecciona GUI por defecto y abre Sky-Claw en su propia
ventana, con Microsoft Edge o Google Chrome; si no están instalados, en el
navegador de siempre. El bootloader escanea el entorno, inicia servicios y
publica el resultado en el store reactivo.

Mientras tanto la ventana muestra en qué etapa va. Si el arranque falla, dice
la causa, qué hacer y dónde está el registro; los casos conocidos están en
[Diagnóstico y resolución](troubleshooting.md).

Para salir, «Cerrar Sky-Claw» cierra también la ventana; con un ritual en curso
avisa y no cierra nada. Si cerrás la ventana con la X, Sky-Claw termina solo a
los 15 segundos.

## Secciones

| Sección | Propósito |
|---|---|
| Panel | Estado, telemetría, chat y rituales disponibles |
| Mods | Inventario y selección |
| Conflictos | Conflictos detectados y resoluciones |
| Descargas | Pedir un mod de Nexus por número o enlace, aprobaciones pendientes e historial |
| Ajustes | Apariencia (Forja, Hielo y fuego o Enterprise), configuración visible de la aplicación y «Acerca de Sky-Claw»: versión, licencia y componentes de terceros |

La disponibilidad de un ritual deriva del escaneo real; no se debe interpretar
una tarjeta visible como prueba de que el ejecutable o el perfil sean válidos.

## Apariencia

En **Ajustes → Apariencia** elegí entre **Forja** (el tema predeterminado),
**Hielo y fuego** y **Enterprise**.

**Enterprise** arranca en **Oscuro**. Para pasar a **Claro** usá el botón del sol
en la barra superior. Para volver a **Oscuro** usá el de la luna. También podés
elegir el color en **Ajustes → Apariencia → Modo de Enterprise**.

El tema y el color se guardan al elegirlos y se aplican en todas las ventanas
abiertas. Sky-Claw recuerda el color al reiniciar y al volver a Enterprise desde
otro tema. Los demás campos que estás editando se conservan como borradores.
Para guardarlos usá **Guardar Ajustes**.

En Enterprise, **Gestionar mods** abre el inventario. **Herramientas** reúne los
rituales, su estado y la acción disponible. Si aparece **Ver motivo**, el escaneo aún
no terminó o falta un instalador automático. El orden de carga y el asistente aparecen
a la derecha o debajo, según el ancho. El cofre y el diagnóstico de cierres siguen en
el mismo panel, después de las herramientas.

![Panel de Enterprise en modo oscuro con herramientas, orden de carga y asistente en un perfil de prueba](assets/panel-enterprise.png)

[Ver el mismo panel en modo claro](assets/panel-enterprise-claro.png).

**Integridad** es una estimación basada en la cantidad de conflictos registrados.
Parte del 100 %, resta cinco puntos por conflicto y tiene un mínimo del 60 %.
Sin mods activos ni conflictos se muestra **Sin mods activos**. El porcentaje por
sí solo no confirma que el juego arranque.

## El Panel de un vistazo

**Estado de la Forja** resume cómo está tu lista. El fuego acompaña al texto, no lo
reemplaza:

| Lo que dice | Cuándo | Lo que se ve |
|---|---|---|
| `ESTABLE` | Sin conflictos | Brasas quietas |
| `VIGILANTE` | Entre 1 y 4 conflictos | Fuego bajo |
| `EN DISPUTA` | 5 conflictos o más | Fuego rojo, más alto |
| `En la fragua: LOOT` | Mientras corre un ritual o una instalación | Fuego entero, con el nombre de la herramienta |

Si en tu sistema pediste menos movimiento, el fuego queda quieto. En Enterprise
el estado se lee junto a la barra y la tarea que está corriendo figura como
`En curso`.

**Antes de arrancar DynDOLOD** aparece debajo de los rituales cuando DynDOLOD está
instalado. Tocá «Revisar» y te dice qué está listo, qué falta y cómo arreglarlo. Si algo
falta, el botón de la tarjeta queda frenado hasta que lo resuelvas. Durante la corrida, el
paso actual se lee arriba de los rituales.

**Preparar parche automático** aparece arriba de los rituales en el programa de Windows. Abre
un asistente experimental que crea el Bashed Patch en una copia aparte de MO2, Skyrim y LOOT.
Mientras prepara o abre la copia, el botón dice **Ver el avance** y los demás rituales esperan.
Los pasos están en [su guía](wb315.md).

## Voz en el Asistente Arcano

En **Panel → Asistente Arcano** podés usar el micrófono y el altavoz por separado.

### Preparar el micrófono una sola vez

1. Tocá **Dictar**. Si falta Whisper, seguí el enlace para descargar
   [PrepararVoz.ps1](../../sky_claw/app/gui/assets/PrepararVoz.ps1). El archivo también viene
   en el código fuente, en `sky_claw\app\gui\assets`.
2. En Windows x64 abrí PowerShell en la carpeta donde guardaste el archivo y ejecutá
   `.\PrepararVoz.ps1` con tu usuario habitual. El instalador descarga unos 157 MB de GitHub y
   Hugging Face, comprueba las huellas SHA-256 e instala el motor y el modelo en
   `%USERPROFILE%\.sky_claw\voz`. No necesita permisos de administrador, Python ni una GPU.
3. Volvé a **Dictar** y permití el uso del micrófono. Decí, por ejemplo, «Mostrame mi orden
   de carga». Tocá **Terminar** para transcribir. La grabación se detiene sola a los 20 segundos.
   **Esc** cancela el dictado.
4. Revisá el borrador, en especial los nombres de mods, y apretá **Enter** o **Enviar**.
   Lo que dictaste se agrega al texto que ya tenías escrito. El envío conserva las opciones y
   aprobaciones del chat, incluido el **Modo local** si lo tenés activado.

Si Windows restringe los scripts, consultá la política de ejecución de tu equipo. Si la verificación
falla, apartá la carpeta `voz` y repetí la instalación. Si el motor no arranca, comprobá que tengas
el [runtime de Microsoft Visual C++ x64](https://learn.microsoft.com/es-es/cpp/windows/latest-supported-vc-redist).

Para preparar otra PC sin conexión, llevá el instalador junto con
[whisper-bin-x64.zip de whisper.cpp b5907](https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-x64.zip)
y [ggml-base.bin multilingüe](https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-base.bin).
Ejecutá `.\PrepararVoz.ps1 -DesdeCarpeta .` desde esa carpeta. Para quitar Whisper, cerrá
Sky-Claw y retirá la carpeta `%USERPROFILE%\.sky_claw\voz`.

### Escuchar las respuestas

Tocá **Leer respuestas** para activar la lectura en esa ventana. Vas a escuchar una confirmación
y las respuestas nuevas del asistente, incluso si escribís la pregunta. **Esc** corta la lectura
actual. Volvé a tocar el botón para silenciar las siguientes. Al abrir otra ventana empieza apagado.

Sky-Claw prefiere una voz local de español de Argentina y acepta otras voces locales en español.
Si no encuentra ninguna, abrí **Configuración de Windows → Hora e idioma → Voz → Agregar voces**,
instalá una voz en español y volvé a abrir Sky-Claw en Edge o Chrome.

### Privacidad

El navegador envía el audio por la conexión local a Sky-Claw en la misma PC. Whisper lo recibe
en memoria y Sky-Claw no guarda grabaciones. La lectura usa exclusivamente voces que el navegador
identifica como locales. Al enviar, el **texto** sigue el circuito normal del chat, incluido
el proveedor de IA elegido y el historial. La instalación del motor es independiente de ese proveedor.

## Empezar una charla nueva

El asistente recuerda lo último que hablaron, aunque cierres y vuelvas a abrir Sky-Claw. Para
empezar de cero, tocá **Nueva charla**, arriba a la derecha del chat, o escribí `/nueva`. Eso
borra la charla anterior y no se puede deshacer. No toca tus mods, tus ajustes ni las
aprobaciones pendientes.

Mientras el asistente responde, el botón queda apagado: esperá a que termine. Si la charla se
hizo demasiado larga para seguir, el chat te avisa y te dice cómo empezar otra.

Lo que hablaste hace más de 30 días se borra solo al abrir Sky-Claw. La charla de Telegram es
otra: se borra desde Telegram.

## Si Skyrim se cierra solo

En **Panel → ¿Por qué se cerró Skyrim?**, tocá **Averiguar**. Sky-Claw lee el registro del
último crash y tus mods, y te dice qué pasó, qué tan seguro es y qué podés probar. Solo mira:
no desactiva ni borra nada. También se lo podés preguntar al asistente: «¿por qué se cerró
Skyrim?».

Hace falta un mod que guarde ese registro: Crash Logger, Trainwreck o .NET Script Framework.
Sin ninguno, la tarjeta te lo avisa. Si vas a instalar uno, elegí Crash Logger SSE AE VR.

Con Trainwreck, Sky-Claw puede decirte si falló la DLL de un mod, pero no si fue un plugin
(`.esp`, `.esm` o `.esl`): Trainwreck no anota cuáles tenías cargados. Cuando eso importa, la
respuesta te lo dice.

Si Skyrim se cerró al cargar un script, te nombra el mod que lo trae. Solo encuentra los scripts
sueltos, los `.pex` de la carpeta `Scripts` del mod: si vienen empaquetados en un `.bsa` no
los ve, y en ese caso no señala a nadie. El nombre del script puede estar en el detalle técnico.

| Lo que dice | Cómo tomarlo |
|---|---|
| «Es lo más probable» | El registro dice dónde falló. Empezá por ahí |
| «Es solo una pista» | Ese mod pudo estar de paso. Probá, pero no lo des por culpable |
| No señala a ninguno | No alcanza para saberlo. Te dice por qué y qué hacer para la próxima |

**Ver detalle técnico** tiene lo que te van a pedir si buscás ayuda en un foro. Si hubo otros
crashes, podés abrirlos por su fecha.

## Guardar Skyrim en el cofre

En **Panel → Guardar en el cofre**, elegí una copia de Skyrim que ya tenga el
SKSE de esa versión. Indicá dos carpetas vacías distintas, una para guardar el
cofre y otra para el Skyrim desde el que arrancará MO2. Completá las ubicaciones
de Skyrim en Steam y de tu instancia global de MO2 activa. La instancia debe
arrancar desde una carpeta existente y separada de Steam, distinta de la copia
que querés guardar. Esa ruta debe coincidir con la configuración de Sky-Claw.
Elegí **Usar estas carpetas** para guardarlas. Conviene tener 38 GB libres en el
disco del cofre y 17 GB en el de la carpeta de arranque; si es el mismo disco, 55 GB.

Si tu MO2 todavía arranca Skyrim desde la carpeta de Steam, el cofre no lo
admite por ahora: primero tiene que usar una carpeta aparte. Tampoco admite un
MO2 portable ni una instancia que no sea la activa; la tarjeta lo comprueba antes
de guardar las ubicaciones.

1. Elegí **Preparar el cofre** y aprobá el paso en tu chat privado de Telegram.
   Usá **Actualizar estado** al terminar. La tarjeta muestra el próximo paso
   hasta que la copia esté lista.
2. Cerrá Skyrim y MO2. Elegí **Sellar**, revisá la solicitud en Telegram y
   aprobala una vez. Si ya tenías una copia preparada, empezá en este paso.
3. Actualizá el estado. La tarjeta muestra la versión en el cofre, la ruta de
   arranque de MO2 y la versión observada en Steam. Con **Volver a abrir**
   podés inspeccionar los detalles de la copia guardada.

La tarjeta comprueba los registros, el ejecutable y el SKSE de la copia cada vez
que abrís el Panel, sin releer el resto del juego. **Verificar el cofre** relee
completa la versión guardada y comprueba que la copia para jugar conserve su
ejecutable y su SKSE. Puede tardar varios minutos, no cambia ningún archivo y no
necesita Telegram. Si encuentra diferencias, la tarjeta lo muestra hasta que
otra revisión salga bien o cierres Sky-Claw. **Sellar** siempre hace su propia
comprobación completa antes de pedirte la aprobación.

No cierres Sky-Claw mientras copia Skyrim. Si la copia se corta, la tarjeta dice
qué carpeta quedó a medias. Fijate que no haya nada tuyo ahí, borrala y elegí
**Actualizar estado** para retomar desde ese paso. Si lo que quedó a medias es un
registro, muestra qué archivo tenés que mover a otra carpeta para repetir el paso.

Si se interrumpe el sellado, la tarjeta muestra el estado guardado y las
acciones de recuperación disponibles. Las operaciones que requieren comprobar
superficies se gestionan con el [procedimiento P7](../operations/p7_golden_master_runbook.md#126-transición-pendiente-recuperar-abortar-o-continuar).

## Pedir una descarga de Nexus

En **Descargas**, escribí el número del mod de Skyrim SE o pegá su enlace de
Nexus. El número de archivo es opcional: sin él se baja el archivo principal.
«Pedir descarga» usa la misma herramienta que el agente (`download_mod`):

- La solicitud aparece en «Solicitud pendiente» y hay que aprobarla. Desde acá
  nunca se aprueba sola, ni siquiera con la descarga automática de Ajustes,
  que es solo para las herramientas de los rituales.
- La aprobación es de la ventana que la pidió.
- El sello de la solicitud acompaña al rótulo: azul para «Descarga de red», rojo
  para «Acción sobre tu instalación». Es la misma en la ventana emergente y acá.
- El resultado final, con la ruta validada o el aviso «sin validar», aparece en
  el «Registro de la Puerta».

## Flujo de ritual

1. Seleccionar una acción.
2. Revisar el preflight y la tool detectada.
3. Examinar el preview cuando exista.
4. Si la ruta incluye un gate HITL, aprobar o denegar la solicitud. Los
   rituales cableados al dispatcher —LOOT, xEdit, Wrye Bash, Pandora, DynDOLOD y
   [BodySlide](bodyslide.md)— pasan por ese gate; si el gate no está disponible, fallan
   cerrados. El Panel expone además tarjetas que sólo instalan y no ejecutan.
5. Esperar el resultado normalizado y revisar la evidencia.

`ritual_runner.py` consume `normalize_tool_result()` para presentar una vista
común. El resultado visual no sustituye la revisión del journal, logs o
artefactos cuando la operación cambia archivos.

La ruta LLM general es `lock-only` y no muestra este gate por herencia; sólo los
handlers que inyectan `HITLGuard` solicitan aprobación propia: ciertas descargas
e instalaciones, y LOOT, Pandora, BodySlide y los LODs cuando los pide el agente. Si se los
pedís al agente desde el chat de esta ventana con «Modo local» prendido, corren sin
preguntar; si los pedís por Telegram, o con «Modo local» apagado, aparece el modal.
Desinstalar un mod pregunta siempre, también con «Modo local», y se puede deshacer: ver
[desinstalar un mod y deshacer](safe_workflows.md#desinstalar-un-mod-y-deshacer).

## Estados de una tarjeta

Una tarjeta deriva su estado del último escaneo, y el botón que ofrece deriva del
cableado real: nunca promete una acción que no tenga a dónde ir.

| Estado | Etiqueta | Qué hace el botón |
|---|---|---|
| Sin escaneo todavía | `Verificando…` | Nada: sólo un aviso interino |
| Detectado y ejecutable | `Disponible` | `Ejecutar` despacha el ritual |
| Detectado, sin ejecución propia | `Disponible` | `Instalado` es un indicador; no despacha nada |
| No detectado, con auto-instalador | `No instalado` | `Instalar` descarga e instala |
| No detectado, sin auto-instalador | `No instalado` | Nada: aviso interino, sin acción cableada |

`Instalado` es el caso de un componente que carga el juego, no Sky-Claw: no hay nada que
ejecutar. No debe leerse como un fallo.

Mientras algo corre, su tarjeta dice `EJECUTANDO…` o `INSTALANDO…` y las demás
quedan bloqueadas hasta que termine. En Enterprise el indicador de actividad es
azul y las herramientas sin instalar llevan la etiqueta `No instalado`.

## Instalación desde una tarjeta

Una tarjeta `No instalado` con auto-instalador descarga a través del instalador de
herramientas. La aprobación de descarga abre el modal de la ventana que apretó
`Instalar` y no se autoaprueba con «Modo local». Una instalación y un ritual nunca se
solapan: comparten el mismo cerrojo.

La tarjeta **«Renderizado Moderno»** instala Community Shaders y sus dependencias, y los
activa en el perfil de la sesión. Sus requisitos previos se comprueban antes de descargar.
Un resultado con aviso significa que los mods quedaron en disco pero algo faltó: o no se
pudo guardar el registro de lo instalado (los mods siguen activados), o no se pudo activar
en el perfil (hay que habilitarlos a mano en MO2 o repetir la instalación). El detalle
completo está en [Community Shaders](community_shaders.md).

## Seguridad operativa

No activar autoaprobación en un perfil de uso real sin haber completado la
[validación del rig](../operations/real_rig_validation.md). Ante un estado
ambiguo, detener nuevas ejecuciones y seguir
[troubleshooting](troubleshooting.md).
