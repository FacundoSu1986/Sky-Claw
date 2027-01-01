# G74 · WB315 en Windows con MO2 original y archivos reales de Skyrim

En dos copias independientes, Wrye Bash construyó el parche sin intervención una vez aprobada la construcción. En ambas se verificaron los mismos 392 registros. La activación requirió una aprobación separada en cada copia.

El 31 de diciembre de 2026 se probó el [asistente de preparación](../user/wb315.md) en Windows 10 de 64 bits, compilación 19045, con MO2 2.5.2 portátil y LOOT 0.29.2. La aplicación se compiló localmente desde el árbol integrado de [#1360](https://github.com/FacundoSu1986/Sky-Claw/pull/1360), que incluye [#1359](https://github.com/FacundoSu1986/Sky-Claw/pull/1359) y [#1353](https://github.com/FacundoSu1986/Sky-Claw/pull/1353). Es una validación del código fuente de esa revisión. Falta comprobar un paquete publicado.

## Muestra y método

- 92 mods habilitados en una muestra mixta. 18 procedían de la biblioteca de validación, 60 eran mods sintéticos de listas y 14 añadían carga, conflictos o recursos. La prueba abarcó 12.000 archivos de carga y tres proveedores de un mismo plugin. Las cifras de mods y descargas se cuentan por separado.
- 86 plugins activos, incluidos diez primarios. Dos plugins desmarcados. Se comprobaron 30 tablas en seis BSA del juego, incluidas las tres originales de Survival Mode. El código conservó las huellas de admisión del commit ensayado.
- Se automatizaron los controles reales del Panel y de MO2. El ejecutable usó una carpeta de usuario privada. Para comprobar los rechazos se usaron una carpeta de demostración que representaba la instalación habitual, otra sin LOOT y una estructura vacía. La validación cubrió el asistente desde la revisión de la copia ya materializada.
- La autorización de laboratorio permitía una activación por copia. Se canceló la primera vista previa de cada una. El parche siguió inactivo. Hubo una sola confirmación de activación por copia. No se inició el juego, una partida, Synthesis, TexGen ni DynDOLOD.

## Qué sucedió

| Paso | Resultado observado |
|---|---|
| Asistente | Detectó las tres rutas inadecuadas y reconoció la copia válida. Se detuvo durante la descarga de bibliotecas y durante la compilación sin dejar procesos del compilador. Al reanudar, verificó las fuentes y los 327 archivos del auxiliar A. |
| Primera apertura | El Panel de la copia abrió MO2 con el perfil correcto. El cambio de tema quedó limitado a esa sesión. |
| Orden y construcción | LOOT cambió la posición de 75 de 88 entradas. La interfaz de MO2 y los archivos del perfil coincidieron. Wrye Bash produjo el ESP inactivo a partir de 43 fuentes. |
| Verificación | El ESP de 121.801 bytes usa 25 maestros. La lectura de los registros y el informe de Wrye Bash coinciden en 343 listas de objetos, 27 de actores y 22 de hechizos. Total de 392 registros. |
| Activación y reapertura | Las etapas 5 y 6 conservaron `COMMITTED_FRESH`, la generación, el hash y las tres operaciones. El control de entrada de Synthesis aceptó el resultado para una configuración con dos grupos. El ejecutable de Synthesis figuró ausente. |
| Salidas simuladas | Las tres salidas de prueba se reconocieron también al reabrir. Al deshabilitar y volver a habilitar la última salida se reconocieron dos y tres respectivamente. |
| Rechazos | Se detectaron un mod inesperado, un INI ajeno, una lista nivelada antes del parche, un archivo en Overwrite, un plugin de salida adelantado y dos plugins de origen intercambiados. Al revertir cada cambio desde el laboratorio, las dos etapas volvieron a estar vigentes. |
| Último ordenamiento | Un nuevo pedido de LOOT con el parche activo se rechazó. Las 111 huellas, incluidas las listas, el recibo y el ESP, se mantuvieron iguales. Desde ese momento Sky-Claw ya no acredita la copia, como se advierte en la guía. |

Para probar los cambios de orden se usó el menú de prioridad de MO2. Las salidas posteriores fueron plugins mínimos y una textura de prueba. La consulta de entrada de Synthesis es de sólo lectura. Quedan fuera del alcance la ejecución de los generadores, la calidad de sus salidas y el comportamiento dentro del juego.

## Dos construcciones con el mismo programa

Las dos copias partieron de la misma biblioteca. Coincidieron 14.027 archivos. Sólo cambió la ruta del juego en `ModOrganizer.ini`. En ambas se obtuvo el mismo informe de verificación de los 327 archivos del auxiliar. El tiempo corresponde a reanudar la preparación después de los dos ensayos de cancelación.

| Observación | Primera copia | Segunda copia |
|---|---:|---:|
| Preparación reanudada | 71,017 s | 83,855 s |
| Primera apertura del Panel de la copia en el navegador predeterminado | 9,301 s | 8,979 s |
| Registros del ESP | 392 | 392 |
| Posición de DynDOLOD.esm al incorporar la salida de prueba | 11 de 95 | 11 de 95 |

Los dos parches difieren sólo en cinco caracteres de la hora de actualización de la descripción del archivo. La comparación del resto se hizo byte a byte. Los grupos de registros son idénticos. Su SHA-256 es `0d51d55fd07e94eac8c9d2fe089c713c430b79493966991633d49369f7c7643f`.

### Límites observados

- En el primer intervalo también hubo instalaciones ajenas al ensayo. Cambiaron algunas huellas de la instalación habitual, de modo que ese intervalo quedó descartado para medir aislamiento. En el segundo se reservó el uso de las herramientas. Las 748 huellas seleccionadas de la instalación habitual se mantuvieron iguales en las cinco comparaciones con la referencia. Un enlace se omitió siempre, sin recorrerlo. El muestreo no cubre cada escritura transitoria posible.
- Con la salida de DynDOLOD apagada, las tres filas inactivas permanecían en la lista guardada y ya no aparecían en MO2. El Panel reconoció las dos salidas correctas y siguió sugiriendo F5 y marcar los plugins, incluso tras actualizar. Falló el control adicional de ausencia de avisos. Si se apagó esa salida a propósito, no hace falta marcar sus plugins sólo para eliminar el aviso.
- Se necesitó traer MO2 al frente una vez para que la prueba automática de cambios en su lista pudiera continuar. Los cuadros de permisos y activación siguieron requiriendo confirmación. La construcción de Wrye Bash no requirió manejar su ventana.
- El lanzamiento se hizo en un entorno de prueba. No se calificaron el doble clic del Explorador, la experiencia de instalación de una futura versión pública ni otros perfiles, idiomas o ediciones del juego.

## Identificación

| Componente | Huella |
|---|---|
| Commit de la aplicación | `e52af2071eed7139177ab1f6147013acfdef7f0c` |
| Árbol Git | `27e5702ad42db54612046ea75c3e857c2ad11ffa` |
| SkyClawApp.exe, SHA-256 | `41f8c713b10f23ec7a73e944b90c033a7aac5e5d453123449cd23811b5d17de4` |
| Auxiliar A local, SHA-256 | `cd854c15d2ae0a8662aa29f9f863f7ce76a04d31a1be2d9a0a3f40f4b72c729a` |

Los registros completos, rutas, capturas, perfiles y archivos del juego permanecen en el laboratorio privado. La [prueba anterior en GitHub](2026-12-30_asistente_wb315_windows.md) identifica por separado el cambio usado allí para datos ficticios.
