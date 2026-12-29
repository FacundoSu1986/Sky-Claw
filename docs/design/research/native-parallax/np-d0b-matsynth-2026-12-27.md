# NP-D0b · Prueba de la reconstrucción de altura y su uso en Skyrim

**27 de diciembre de 2026 · VERIFIED** para los conteos y la instalación probada. **REAL_RIG_REQUIRED** para extrapolar a otros perfiles, materiales o configuraciones.

**Decisión.** Mantener la revisión manual. De 81 materiales que el candidato habría dejado pasar, 53 superaron el error permitido o carecían de un rango útil. Aun con un selector que conociera cada error, el generador actual incumpliría el objetivo provisional del [ADR 0014](../../../adr/0014-native-parallax-producto-brief-y-dependencias.md). El ensayo se ejecutó fuera del producto. `UMBRALES_VIGENTES` sigue en `None`.

## Qué se midió

En laboratorio se comparó cada altura reconstruida con la altura de referencia. En Skyrim se comprobó si la imagen respondía al mapa en una superficie determinada. Son preguntas distintas. Ninguna toma del juego intervino en la elección de límites. El ensayo no autoriza una publicación ni permite asignar una puntuación de calidad visual.

El [manifiesto de mediciones](np-d0b-matsynth-2026-12-27.json) guarda la revisión, la fila, su licencia, huellas de fuentes y campos reducidos, exclusiones, candidato, métricas y conteos. Se comprobó por separado la [ficha de MatSynth](https://huggingface.co/datasets/gvecchio/MatSynth/blob/5d5c84bbaf19fbdf64c617073a719e97082f6202/README.md) el 27 de diciembre. La ficha declara normales OpenGL. Se usó `height`, la altura de 16 bits. Se excluyó `displacement`.

### Muestra y partición

1. Se tomaron los ocho bloques de prueba y 26 de entrenamiento de la [revisión fijada](https://huggingface.co/datasets/gvecchio/MatSynth/tree/5d5c84bbaf19fbdf64c617073a719e97082f6202). Para entrenamiento se ordenaron las rutas relativas por SHA-256 de `Sky-Claw-MatSynth-d0b-v1`, un salto LF y la ruta con barras simples en UTF-8. Los primeros 14 bloques se destinaron a derivación y los 12 siguientes a reserva.
2. En las 432 filas se exigió `metadata.license == "CC0"`. Quedaron fuera 137 con BY-NC-ND y 23 con BY. De las 272 CC0 se apartaron 31 mezclas. De los 241 pares restantes se excluyeron dos variantes por nombre antes de medir. El manifiesto identifica ambas.
3. La prueba oficial tiene prioridad sobre la reserva y esta sobre la derivación. Se eliminaron cinco duplicados de imagen. Un primer cálculo exploratorio de derivación quedó invalidado antes de medir la reserva. Con la partición definitiva se recalculó el candidato desde cero sobre 89 pares. Se verificó la unicidad sobre el conjunto de 234, incluidas las huellas reducidas.
4. Los materiales afines de un mismo autor pueden compartir técnicas y detalles. La exclusión de duplicados exactos y variantes evidentes no demuestra independencia estadística entre familias. Tampoco se presupone que esta muestra represente el catálogo de mods.

### Procedimiento reproducible

- En la revisión fijada, buscar el bloque y el índice de cada registro, desde cero. Para reproducir la huella de fila se serializan `name`, `metadata` y `category` en JSON UTF-8 compacto, claves ordenadas, caracteres sin escape ASCII obligatorio y valores ausentes como `null`. Verificar los SHA-256 de los dos PNG originales antes de medir.
- `bench.matsynth.preparar` decodifica normales RGB de 8 bits a vectores DirectX, promedia bloques de 4 × 4 en float64 y vuelve a normalizar. Para la altura en gris de 16 bits usa `generar_mips(...)[2]`. Ambos campos pasan de 4096² a 1024². Las huellas de los campos se calculan en float64 de orden little-endian por filas.
- `experiments.calibracion.medir` ejecuta `medicion.medir_textura` con los bordes periódicos y la ponderación del producto. Se declararon de antemano una tolerancia de 0,05 para el error cuadrático medio con raíz (RMSE) entre alturas normalizadas por mínimo y máximo y el rechazo de casos sin rango. Esta etiqueta técnica se basa en NP-X0b. Su equivalencia con la percepción del jugador sigue sin validar.
- En derivación, 24 de los 89 pares cumplieron la tolerancia. Se usó un solo candidato con el cuantil 0,95 de las métricas de esos casos y signo esperado positivo. Se fijaron las identidades reservadas y el candidato antes de evaluar las etiquetas de prueba. Los resultados de prueba no se usaron para retocar los límites.
- Se repitió el cálculo desde los PNG con Python 3.11.9, NumPy 2.4.6 y Pillow 13.0.0 en Windows. Coincidieron las 234 observaciones, los cinco rechazos por repetición y el resultado. `tests/test_native_parallax_ensayo_real.py` permite recontar el manifiesto sin descargar imágenes. El recuento local depende de la evidencia de adquisición para vincular los valores a los píxeles.

### Resultados

| Grupo | Casos | Fuera de tolerancia o sin rango | Aceptaciones simuladas | Errores entre aceptadas | En revisión |
|---|---:|---:|---:|---:|---:|
| Derivación | 89 | 65 | 53 | 32 | 36 |
| Prueba oficial | 58 | 34 | 37 | 19 | 21 |
| Reserva | 87 | 70 | 44 | 34 | 43 |
| **Prueba y reserva** | **145** | **104** | **81** | **53** | **64** |

En prueba y reserva hubo 102 casos por encima de 0,05 y dos sin rango. El candidato mandaría a revisión el 44,14 % frente al máximo provisional del 15 %. Fallaron el 65,43 % de sus aceptaciones. La cota superior unilateral de Clopper-Pearson al 95 % fue del 74,20 % frente al objetivo del 5 %. Son cifras para esta definición del error, esta muestra y el supuesto de independencia.

Se observaron falsos aceptos en las cinco fuentes. Al agrupar la prueba por proveedor y contar errores sobre aceptaciones hubo 20 de 37 en ambientCG, 7 de 11 en CGBookcase, 13 de 14 en ShareTextures, 8 de 14 en TextureCan y 5 de 5 en Textures Heaven. Este desglose es descriptivo y no se usó para seleccionar proveedores.

Incluso apartando los 21 peores casos que permite ese presupuesto quedarían al menos 83 errores entre 124 aceptadas. La cota sería del 73,92 %. Con 124 aceptaciones, dos errores todavía cumplen la cota y tres ya la exceden. Bajo esas condiciones habría que corregir al menos 81 de los 104 resultados defectuosos incluso con una selección perfecta.

Como diagnóstico posterior en derivación se calculó el mejor ajuste lineal de escala no negativa y desplazamiento por material usando la referencia, sin recortar la salida. De los 65 fallos, 40 siguieron fuera de tolerancia. Una ganancia visual más suave puede cambiar la imagen en Skyrim. Por sí sola no recupera la forma que falta.

## Ensayo controlado en Skyrim

**VERIFIED** el 27 de diciembre de 2026. Se usaron Skyrim SE 1.6.1170, SKSE 2.2.8, MO2 portable 2.5.2 y Auto Parallax 1.0.6.0 junto a Community Shaders en Windows. Las copias derivan del mismo perfil y conservan sus 84 mods activos. Se activó Auto Parallax en las copias con `bAutoEnableParallax` y registro de diagnóstico. Se excluyeron cuatro entradas de plugins de un mod inactivo sin archivo ganador. Se comprobó la resolución de archivos desde dentro de MO2, los maestros y los ajustes locales. La instalación habitual se abrió con autorización después de descartar la prueba en otro directorio que Windows bloqueó. Se conservaron las protecciones del equipo.

Los tres mapas se generaron en la [revisión de producción en Windows](../../../audits/2026-12-27_parallax_produccion.md), desde normales de Skyland AIO 4.32. Se usaron los bytes exactos de los DDS del piloto del commit `38f64de5b9b975ee8fc4ff2e0a1d6a93aee4a5ee`. Se decodificaron los 34 niveles BC4. En el primer nivel, la diferencia RMSE frente al campo antes de comprimir fue inferior a 0,0032 en cada mapa. Esto verifica la compresión y deja abierta la calidad de la altura reconstruida.

Se colocaron los objetos del juego en interiores privados de prueba. Se fijaron cámara, iluminación, resolución de 1280 × 720 y campo de visión de 65 grados. Se entró desde el menú sin cargar partidas. Los recortes se fijaron sobre la referencia plana. Se descartaron las tomas preliminares con consola visible o desplazamiento de cámara. Las pruebas aceptadas salieron sin guardar.

- A1 y A2 son dos recorridos en una misma sesión, con mapas planos a 128 en todos los niveles. Capturan la variación entre visitas. B usa los mapas generados. C usa ondas deliberadamente visibles como control positivo. A, B y C corresponden a procesos distintos. El banco conserva sus texturas en las tres variantes.
- Por recorte se calcula la diferencia absoluta media de los canales RGB en la escala 0–255. Se exige una diferencia positiva, al menos tres veces A1–A2 y superior al cambio del banco testigo en la misma variante. Se aplica también a C. Es una regla operacional propia para este ensayo. Sin respuesta del control, no se acredita que esa superficie utilice la altura.
- El anexo exploratorio repitió el procedimiento en dos copias estáticas del mismo NIF de Ventalia, cada una con ruta propia y bytes idénticos. Ambas usan 90 grados. Una lleva `SnowMaterialObject1P` del registro ganador y la otra no lleva material direccional. El cotejo de cada variante se hace con su propio plano. Se verificaron las celdas, referencias y materiales con Mutagen.
- D es una variante exploratoria con un octavo del contraste de altura alrededor del plano, calculada antes de exportar BC4 mediante `128 / 255 + (altura − 0,5) / 8`. Se eligió para probar la sensibilidad a la amplitud tras observar estiramiento. No cambia el generador ni la política de aceptación.

### Diferencia media absoluta por zona

Se cotejaron 55 capturas de siete sesiones válidas, los registros de carga de SKSE y los archivos efectivos de MO2. Cada variante se compara con la referencia plana de su propia escena. Un número mayor expresa más cambio. También puede reflejar una distorsión.

| Vista | Ruido A1–A2 | Piloto B | Ondas C | Suave D | ¿El piloto supera las dos comprobaciones? |
|---|---:|---:|---:|---:|---|
| Soledad · columna en diagonal | 0,214 | 21,555 | 20,776 | 9,663 | Sí |
| Ventalia · techo original | 0,234 | 0,183 | 0,251 | — | Sin señal del control |
| Alto Hrothgar · puerta real | 0,105 | 0,132 | 0,116 | — | Sin señal del control |
| Banco sin cambios | 0,152 | 0,191 | 0,169 | 0,200 | Testigo |
| Alto Hrothgar · bisagra fija | 0,110 | 6,910 | 16,975 | 2,037 | Sí |
| Alto Hrothgar · puerta completa | 0,237 | 0,129 | 0,245 | — | Sin señal del control |
| Soledad · columna de frente | 0,206 | 15,021 | 14,867 | 6,389 | Sí |
| Ventalia · techo completo | 0,346 | 0,277 | 0,304 | — | Sin señal del control |
| Alto Hrothgar · estructura fija | 0,307 | 2,713 | 9,586 | — | Sí |
| Ventalia · sin capa de nieve | 0,094 | 21,083 | 26,865 | 9,920 | Sí |
| Ventalia · con capa de nieve | 0,185 | 0,247 | 0,199 | 0,155 | Sin señal del control |
| Banco de referencia del techo | 0,200 | 0,211 | 0,174 | 0,142 | Testigo |

Los registros de Auto Parallax coincidieron con los controles. La columna de Soledad (`SLgFTraCon02`) respondió en las dos vistas. El portón interactivo (`HHSprintGate01`) no mostró señal. Al usar una copia de su malla como objeto fijo sí respondió la bisagra. La casa de Ventalia (`WHaretino`) no mostró señal en el registro habitual con nieve. El anexo detectó respuesta solo en la copia sin el material direccional. No se atribuye el resultado a otros edificios, puertas o versiones del plugin.

**INFERRED** a partir de las tomas de la columna. Se aprecian estiramientos en la piedra al mirar en diagonal con el piloto. La prueba D los reduce y conserva un cambio medible. El porcentaje de píxeles de esa zona cuya diferencia media RGB supera ocho niveles baja de 73,4 % a 40,3 %. Es una descripción de la diferencia de imágenes. La preferencia visual del operador sigue pendiente y un octavo de contraste no se propone como constante del producto.

### Qué hacer con los resultados

1. Conservar el generador en modo de revisión. Separar la detección de un archivo, la elegibilidad de una forma del NIF, el uso en un objeto real y la calidad percibida. No activar una textura basándose solo en el resultado estructural `SI`.
2. Verificar el tipo de registro ganador y los materiales direccionales antes de atribuir falta de relieve a la amplitud. La [regla de elegibilidad](../../../../sky_claw/local/assets/auto_parallax_regla.py) y la [lectura de mallas](../../../../sky_claw/local/native_parallax/elegibilidad.py) no inspeccionan esos registros del juego. Conservar las funciones de las puertas y el aspecto de la nieve.
3. Para volver a evaluar la aprobación automática hace falta mejorar la reconstrucción y comprobar la relación entre error técnico y defectos visibles. Usar una partición confirmatoria inédita si se modifica el método con estos datos. La revisión actual queda como evidencia de un resultado negativo.

## Licencias y límites

Se conservan la [política de desarrollo independiente](../../../../CLEAN_ROOM.md) y la [revisión de licencias](../../../audits/2026-12-27_parallax_produccion.md). Las imágenes de MatSynth se filtraron por licencia individual. El registro publicado en el repositorio contiene mediciones y huellas.

La [GPLv3](https://spdx.org/licenses/GPL-3.0-only.html) cubre el programa combinado. Quien lo ofrece para descarga debe conservar los avisos y ofrecer las fuentes correspondientes de esa versión conforme a la licencia. El [permiso de Skyland AIO](https://www.nexusmods.com/skyrimspecialedition/mods/34179?file_id=428505) es independiente. En la ficha pública indexada consultada el 27 de diciembre se pide autorización para modificar o reutilizar recursos. No se acreditó una autorización específica para estos mapas. Mantener privados mapas, imágenes, mallas y partidas de prueba. Antes de ofrecer los mapas, obtener permiso escrito del autor con alcance y condiciones suficientes.

Este ensayo no demuestra estabilidad prolongada, rendimiento en exteriores, compatibilidad con otras configuraciones ni autorización jurídica para distribuir activos.
