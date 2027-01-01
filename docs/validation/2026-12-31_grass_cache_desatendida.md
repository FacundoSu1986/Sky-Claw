# Caché de pasto desatendida en Windows con MO2

31 de diciembre de 2026 · Etapa 8 · [Guía para generar y activar](../operations/grass_cache_desatendida.md)

## Entorno y alcance

La prueba usó una copia independiente de R0 en G, con una sola instancia portátil de
MO2 2.5.2, USVFS 0.5.6.1 y el perfil local `NGIO_Descartable`. El juego era Skyrim AE
1.6.1170 con SKSE 2.2.6, Address Library v13, NGIO-NG 2.3.1 y Grass Cache Helper NG
1.0.3. Seasons estaba deshabilitado. Tanto el juego como el perfil, el estado de
Sky-Claw, el historial y el directorio de salida eran de la copia. Se comprobó la
identidad del puente, el perfil y el ejecutable antes de abrirlos.

Se partió de un `overwrite` vacío. Los 307 archivos de invierno de R0 quedaron fuera
de la prueba. El control de la instalación de origen comparó 322 archivos por SHA-256.
SKSE escribe en la carpeta de registros de la sesión de Windows. Se guardaron copias
previas en G con tamaño, fecha y SHA-256 de los cinco registros de SKSE, NGIO y GCH.

La consola de prueba creó el supervisor, el gestor de trabajos, el registro asíncrono
del agente y la entrada del panel. La aprobación del laboratorio comprobaba operación,
perfil y alcance. Sólo admitía una generación nueva de `WhiterunWorld`. En la aplicación
la decisión corresponde al operador. Las pruebas de denegación y concurrencia se ejecutaron
por separado con `pytest`.

## Evidencia por paso

1. La prueba de salud del puente rechazó un perfil inexistente. Con el perfil de prueba,
   el proceso de trabajo y su descendiente leyeron el mismo archivo de control.
   El puente confirmó la terminación con código 0.
2. LOOT 0.29.2 ordenó el perfil a través de Sky-Claw y registró el resultado.
   El primer arranque en frío superó el límite de la comprobación del proceso descendiente.
   La repetición pasó con el mismo límite.
3. SSEEdit 4.1.5f dejó el error `Could not find ini` al localizar los ajustes. Indicar sólo
   `-I:` fue insuficiente. En los dos scripts, el proceso ahora recibe también `-M:` con el
   directorio del clon y verifica que el INI local sea un archivo físico. Ver la
   [inicialización de xEdit](https://github.com/TES5Edit/TES5Edit/blob/dev-4.1.5/xEdit/xeInit.pas#L421-L451).
   El análisis real devolvió 29 mundos con registros de pasto, 4 marcados sin pasto y 8
   hallazgos de dimensiones nulas. Con las excepciones de GCH quedaron 28 mundos.
4. Para acotar la prueba se creó un `GrassControl.ini` exclusivamente en la copia y se
   agregaron los otros mundos a la lista de omisiones. El supervisor volvió a analizar el
   perfil y pidió aprobación por un mundo. GCH participó también en el clon. El proceso
   validó la vista de los mods, el perfil y el inventario antes de abrir el juego.
5. En el primer intento el proceso de SKSE salió con `0xC0000005` antes de que naciera
   Skyrim. Sky-Claw terminó el trabajo con error sin emitir certificado. No quedaron
   archivos de caché, clon ni `PrecacheGrass.txt`. La consulta de versión de SKSE
   (`-crconly`) funcionó directamente, dentro de un Job de Windows y desde la vista
   virtual de MO2. Estas consultas sólo
   [identifican el ejecutable](https://github.com/ianpatt/skse64/blob/v2.2.6/skse64_loader/main.cpp#L166-L184).
6. En el reintento con el mismo cargador, el puente confirmó el perfil y el archivo
   de control. Sky-Claw comprobó el aislamiento I-2 antes de crear `PrecacheGrass.txt`.
   El proceso de trabajo identificó a Skyrim por su imagen y pertenencia al Job de
   Windows, y observó la salida usando el mismo handle. El registro de GCH muestra
   que quitó la marca `NoGrass` de `WhiterunWorld`. NGIO indicó el fin correcto y
   Skyrim salió por sí solo.
7. Con MO2 cerrado, el controlador de la Forja publicó y activó el mod de caché.
   Antes de la publicación se copiaron los artefactos, el certificado y la lista de
   mods a un respaldo independiente. Se cotejaron los 315 archivos con el manifiesto
   y se verificó que el mod estuviera primero en la lista. Se comprobó la lectura de
   `Use-grass-cache=true`, `Only-load-from-cache=false` y `SetGrassLoadCreate=0` en
   sus INIs. El diagnóstico dio `fresca`, sin avisos y con los dos mods habilitados.
8. El controlador desactivó el mod de caché y GCH. El diagnóstico volvió a dar
   `fresca` con ambos deshabilitados y sin artefactos en `overwrite`. Se repitió la
   verificación SHA-256 del mod y del respaldo. No quedaron procesos de la prueba,
   clon, mod temporal, reserva, cuarentena ni indicador de precálculo.

| Comprobación de la pasada normal | Resultado |
| --- | --- |
| Trabajo solicitado por el agente | `grass-20261231-132329-471d96` |
| Veredicto y alcance | `completed_verified`, `corrida_completa` |
| Archivos nuevos / heredados | 315 / 0 |
| Tamaño total | 10 921 087 bytes |
| Duración de la generación, sin análisis | 29,359 segundos |
| Caídas durante la generación / archivos de fallo al terminar | 0 / 0 |
| Comparación de R0 al terminar | 322 de 322 SHA-256 iguales, incluidos los 307 archivos de invierno |

## Cómo verificar el resultado

En una copia independiente y con el perfil preparado, seguir la [guía operativa](../operations/grass_cache_desatendida.md).
Para repetir la selección de este ensayo, habilitar GCH en el perfil de prueba con su ajuste
de generación `SetGrassLoadCreate=1`. Agregar a `Skip-pregenerate-world-spaces` los mundos
del análisis salvo `WhiterunWorld`. No usar ese perfil para jugar mientras GCH esté activo
sin caché. Antes de aprobar, comprobar que el detalle sólo mencione un mundo a generar.

El agente devuelve el identificador de trabajo. Esperar al resultado de `grass_status`
y comprobar `publicable`, el alcance, la ausencia de residuos y los archivos de
`overwrite/Grass`. Cerrar MO2 antes de publicar. Tras activar, comparar por tamaño y
SHA-256 cada entrada de `skyclaw_grass_manifest.json` con la carpeta de pasto del mod.
Tras desactivar, repetir la comparación y comprobar los dos componentes del perfil.

El informe local `R0-g/evidencia/verificacion-ciclo.json` incluye las firmas de los
resultados del dispatcher, los registros de sesión y la evidencia de publicación.
Su SHA-256 es `1ccfc45a92f48360cf40e60e616270ad3769b133199ddb52aa7d5e8d8c097980`.
El respaldo está en `R0-g/evidencia/respaldo-generados`. Los registros crudos quedan
fuera del repositorio.

## Límites de la evidencia

- GCH participó como mod de MO2. Los casos con DLL física en `Data` o `overwrite` se siguen
  por separado en el [PR #1364](https://github.com/FacundoSu1986/Sky-Claw/pull/1364).
  La lectura del registro de esta prueba fue posterior a la generación. Sigue pendiente el
  canario automático de primer lanzamiento que comprueba «Generating precache».
- El aislamiento entre los mods y la salida se comprobó antes del lanzamiento. En
  el JSON original el campo `cobertura_usvfs` conservaba un valor fijo de
  `no_verificada`. Se corrigió la serialización después de la prueba y se conservó
  el JSON original. Los tests de Windows y del plan de arranque comprueban el dato.
- El certificado acredita la corrida pedida y los artefactos observables. La
  completitud de cada celda sigue sin verificarse. La prueba se limitó a un mundo
  y una sola pasada. La selección estacional queda en PR-S.
- La causa del primer cierre de SKSE sigue sin determinarse. La recuperación tras
  una caída del juego y la cancelación se probaron con procesos de prueba de Windows.
- El flujo normal valida las entradas de la Forja y del agente. Quedan fuera de
  este ensayo el mundo exclusivo de un plugin de la vista virtual (PR-I), la
  interrupción forzada de una publicación real (PR-K), la comprobación visual en
  partida (PR-L), el ejecutable empaquetado y la integración con la etapa 9 (PR-N).
