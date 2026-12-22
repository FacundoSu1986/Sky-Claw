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
| Ajustes | Configuración visible de la aplicación |

La disponibilidad de un ritual deriva del escaneo real; no se debe interpretar
una tarjeta visible como prueba de que el ejecutable o el perfil sean válidos.

## Pedir una descarga de Nexus

En **Descargas**, escribí el número del mod de Skyrim SE o pegá su enlace de
Nexus. El número de archivo es opcional: sin él se baja el archivo principal.
«Pedir descarga» usa la misma herramienta que el agente (`download_mod`):

- La solicitud aparece en «Solicitud pendiente» y hay que aprobarla. Desde acá
  nunca se aprueba sola, ni siquiera con la descarga automática de Ajustes,
  que es solo para las herramientas de los rituales.
- La aprobación es de la ventana que la pidió.
- El resultado final, con la ruta validada o el aviso «sin validar», aparece en
  el «Registro de la Puerta».

## Flujo de ritual

1. Seleccionar una acción.
2. Revisar el preflight y la tool detectada.
3. Examinar el preview cuando exista.
4. Si la ruta incluye un gate HITL, aprobar o denegar la solicitud. Los cinco
   rituales cableados al dispatcher —LOOT, xEdit, Wrye Bash, Pandora y
   DynDOLOD— pasan por ese gate; si el gate no está disponible, fallan
   cerrados. El Panel expone además tarjetas que sólo instalan y no ejecutan.
5. Esperar el resultado normalizado y revisar la evidencia.

`ritual_runner.py` consume `normalize_tool_result()` para presentar una vista
común. El resultado visual no sustituye la revisión del journal, logs o
artefactos cuando la operación cambia archivos.

La ruta LLM general es `lock-only` y no muestra este gate por herencia; sólo los
handlers que inyectan `HITLGuard` solicitan aprobación propia: ciertas descargas
e instalaciones, y LOOT, Pandora y BodySlide cuando los pide el agente. Si se los
pedís al agente desde el chat de esta ventana con «Modo local» prendido, corren sin
preguntar; si los pedís por Telegram, o con «Modo local» apagado, aparece el modal.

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
