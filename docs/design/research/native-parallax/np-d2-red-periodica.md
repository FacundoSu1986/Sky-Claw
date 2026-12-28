# NP-D2 · Normal a resolución original, red correctora y selección de casos

**28 de diciembre de 2026.** VERIFIED para la medición técnica de los pares descritos abajo.
REAL_RIG_REQUIRED para el resultado visual en Skyrim. NOT_PRODUCTION_APPROVED.

**Decisión.** Mantener la revisión manual. Ningún corte cumple la cota de errores, así que la aprobación
automática sigue apagada y no se publican umbrales. La reserva de 686 materiales no se abrió y queda
disponible para el próximo candidato.

| Meta | Pedido | Mejor resultado |
|---|---|---|
| Errores entre aceptados, cota al 95 % | hasta 5 % | 9,3 % aceptando solo 244 de 1916 |
| Errores entre aceptados con 15 % de revisión | hasta 5 % | 618 de 1629 (cota 40,0 %) |
| Revisión manual | hasta 15 % | no alcanza: ni el corte más estricto cumple la cota |

**Lo que sí mejora.** Integrar la normal a su resolución original y reducir la altura después. Se encontró con
materiales de desarrollo y se comprobó en calibración: el integrador del producto pasó de 126 a 172 aciertos
sobre 390. Ganó 50 materiales y perdió 4. No usa IA y no cambia el criterio.

## La resolución de la normal

NP-D0b y NP-D1 redujeron la normal de 4096 a 1024 antes de integrar. Promediar direcciones no equivale a
promediar pendientes, y las paredes casi verticales contaminan a sus vecinas. Esa reducción daña la superficie
antes de que el integrador la vea.

| Entrada del integrador | Desarrollo | Mediana | Calibración | Mediana |
|---|---:|---:|---:|---:|
| Normal de 1024 | 606/1526 (39,7 %) | 0,0674 | 126/390 (32,3 %) | 0,0790 |
| Normal de 4096, altura sin reducir | 781/1526 (51,2 %) | 0,0465 | 159/390 (40,8 %) | 0,0648 |
| Normal de 4096, altura reducida a 1024 | 845/1526 (55,4 %) | 0,0387 | 172/390 (44,1 %) | 0,0598 |

En desarrollo la última fila gana 252 materiales y pierde 13 contra la primera.

- **El generador ya trabaja así.** `lote.py` integra a la resolución del archivo. Las tasas de acierto de NP-D0b
  y NP-D1 describen normales reducidas y subestiman lo que hace con un original de 4K sin comprimir.
- **El filtro de coherencia de NP-D1 también se calibró con normales reducidas.** Antes de recomendarlo habría que
  repetir su calibración con la normal original.
- **Para el usuario:** conviene generar desde la normal más grande que ofrezca el mod, sin achicarla antes, y
  preferir BC7 o sin comprimir a DXT5.
- **La compresión pesa tanto como la resolución.** La tabla de abajo usa 48 materiales de ambientCG.

| Normal que recibe el integrador | Sin comprimir | BC7 | BC3 (DXT5) |
|---|---:|---:|---:|
| 4096 | 35/48 | 29/48 | 12/48 |
| 2048 | 26/48 | 24/48 | 10/48 |

Lo que más empeora son las superficies casi planas, donde la compresión borra las pendientes chicas, y las paredes muy
empinadas. **Los porcentajes de este informe valen para originales sin comprimir.** Con las texturas que traen los mods
hay que esperar menos, sobre todo si la normal es DXT5. Se comprimió con `etcpak` 0.9.15 y se leyó con el decodificador
del producto. `texconv` puede dar números algo distintos.

## Cuánto falta y dónde está

Estas filas usan la altura de referencia para corregir una parte del error. Son topes, no métodos.
Desarrollo, normal de 4096 y altura reducida a 1024.

| Corrección perfecta de… | Dentro de la tolerancia |
|---|---:|
| Nada (integrador) | 845/1526 (55,4 %) |
| Frecuencias por debajo de 8 ciclos | 1026/1526 (67,2 %) |
| Escala y desplazamiento | 1124/1526 (73,7 %) |
| Histograma | 1127/1526 (73,9 %) |
| Frecuencias por debajo de 32 ciclos | 1160/1526 (76,0 %) |
| Frecuencias por debajo de 64 ciclos | 1240/1526 (81,3 %) |

Con 15 % de revisión y 5 % de errores hacen falta alrededor de 81 % de reconstrucciones correctas, aun con un
selector perfecto.

**En parte de las fallas la forma es casi igual y lo que no coincide es la escala.** De los 681 materiales que
fallan, 175 tienen una correlación de 0,95 o más con la referencia. `Bricks101` llega a 0,998 y aun así su error
es 0,075. Con otra escala y otro desplazamiento baja a 0,004. Los pozos más hondos salen menos profundos y, como
cada altura se normaliza entre su mínimo y su máximo, esos pocos píxeles corren todo el resto.

La fila «Escala y desplazamiento» recupera 279 y exagera un poco: 39 de esas referencias son casi planas (desvío de
hasta 0,05) y entrarían con cualquier relieve chico.

En el juego, esa diferencia debería verse como un relieve algo más o menos marcado, no como uno deformado. Es una
**hipótesis**: no se probó. **El criterio no se cambió.** La prueba visual que lo aclararía está en la
[guía de pruebas locales](../../../operations/native_parallax_pruebas_locales.md).

## Qué se probó

| Idea | Resultado | Decisión |
|---|---|---|
| Integrar la normal original y reducir después | +239 aciertos netos en desarrollo y +46 en calibración | Se conserva |
| Cambiar el peso `nz^k` del integrador, 48 materiales a 4096 | `k = 1` acierta 35. Con 0, 0,25, 0,5, 0,75, 1,5 y 2 acierta entre 28 y 32 | Se mantiene el del producto |
| Recortar extremos por percentiles, 500 materiales | De 270 aciertos a 164 con 0,05 %, 55 con 0,5 % y 34 con 2 % | Se mantiene `min_max` |
| Integración robusta (Geman-McClure), 377 materiales con la normal reducida a 512 | 73 aciertos contra 69 | Se descarta |
| Red que corrige la altura | 859 contra 845 en desarrollo (gana 66 y pierde 52, p = 0,23) y 181 contra 172 en calibración (p = 0,08) | No demuestra mejora |
| Error estimado por la red como aviso | Entre los 305 más confiables fallan 24. Ordenando por el acuerdo del integrador fallan 163 | Sirve para ordenar la revisión, no para aprobar |

La integración robusta sigue la familia descrita por [Quéau, Durou y Aujol](https://arxiv.org/abs/1709.05965).
Los exponentes se midieron solo con materiales de ambientCG.

### La red

Es una U-Net de 1,2 millones de parámetros sobre 128×128 con bordes que se repiten. Recibe la normal, la altura
integrada, el color y rasgos de [DINOv2 Small](https://huggingface.co/facebook/dinov2-small) del color y de la
normal. Devuelve una altura corregida y el error que espera cometer. Las frecuencias bajas salen de la red y el
detalle fino, del integrador. La receta es una **hipótesis propia**.

Una regresión logística combina 12 indicadores (error esperado, cambio al girar la textura, distancia al
integrador y otros) y estima la probabilidad de quedar fuera de la tolerancia, sin ver la referencia.

El código está en `research/np_d2_*.py` y `research/run_np_d2.py`. El producto no lo importa y `torch` no es
dependencia de Sky-Claw.

### Un candidato anterior, descartado

El primer candidato integraba la normal reducida a 256 para alimentar la red. En las pruebas chicas parecía ganar
mucho: 88 aciertos contra 61 sobre 248. Medido a 1024 perdía contra el integrador, 549 contra 606 sobre 1526.
Había aprendido a reparar el daño de la reducción. Ese error llevó al hallazgo de la resolución. También se
midió una vez en calibración, así que **la calibración se leyó dos veces**. La reserva, ninguna.

## Datos y separación

- [MatSynth](https://huggingface.co/datasets/gvecchio/MatSynth/tree/5d5c84bbaf19fbdf64c617073a719e97082f6202)
  en la misma revisión que NP-D1, con licencia CC0 comprobada por fila y sin mezclas. Se agregaron materiales de
  [ambientCG](https://docs.ambientcg.com/license/) que esos bloques no incluían, también
  [CC0](https://creativecommons.org/publicdomain/zero/1.0/). Consulta del 27 y 28 de diciembre de 2026.
- El [registro](np-d2-red-periodica.json) guarda la huella de cada material y las mediciones. Se descartaron los
  que repetían una imagen. Las imágenes y los pesos quedan fuera del repositorio.
- El reparto se hizo por familia, solo con nombres y huellas, antes de medir. Ninguna familia cruza de un grupo a
  otro. Lo examinado en NP-D0b y NP-D1 solo se usa en desarrollo.

| Grupo | Materiales | Uso |
|---|---:|---|
| Desarrollo | 1526 | Entrenar las redes y el selector. Cada material se mide con la red que no vio su familia |
| Calibración | 390 | Elegir el corte junto con desarrollo |
| Reserva | 686 | Sin abrir. Solo se calcularon las huellas de los archivos |

Antes de publicar el registro se sacaron 10 materiales de la reserva, sin medir ninguno. `Metal006` trae una normal de
512 en su archivo de 4K. Los otros 9 son otro color o corte de un material ya examinado. En calibración quedaron 10
variantes de ese tipo, que se detectaron después de medir.

La reserva es difícil de reemplazar. Fuera de este reparto quedan en MatSynth 7 materiales CC0 de familias
nuevas. La próxima tendría que salir de material publicado después o de otra fuente CC0.

El error es el de [NP-D1](np-d1-coherencia.md): raíz del error cuadrático medio entre las dos alturas, cada una
normalizada entre su mínimo y su máximo, con tolerancia de 0,05. En esta nota la referencia es la altura original
reducida a 1024.

## Reglas del corte

Quedaron en el código antes de medir a 1024 el primer candidato (commits `3e04185` y `76544f0`) y no se cambiaron.

1. El corte sale de una rejilla de cuantiles del puntaje en desarrollo. Se recorre de más estricto a más permisivo
   y se detiene en la primera falla. Es la secuencia fija de [Learn then Test](https://arxiv.org/abs/2110.01052)
   con la cota de Clopper-Pearson al 95 %.
2. Entre los cortes que pasan se elige el que tiene más probabilidad de confirmarse en la reserva.
3. La reserva se mide una vez y solo si el candidato cumple las dos metas con los datos previos. El programa se
   niega a medirla en otro caso.

| Aceptados | Errores | Cota al 95 % | A revisión |
|---:|---:|---:|---:|
| 71 | 5 | 14,2 % | 96,3 % |
| 112 | 6 | 10,3 % | 94,2 % |
| 244 | 15 | 9,3 % | 87,3 % |
| 449 | 46 | 12,9 % | 76,6 % |
| 905 | 178 | 22,0 % | 52,8 % |
| 1629 | 618 | 40,0 % | 15,0 % |

Aun eligiendo con conocimiento perfecto de la referencia, con 15 % de revisión la cota sería 38,2 %. Falta
reconstruir mejor. Un selector más fino no alcanza.

## Métodos y licencias revisados

Consulta del 27 y 28 de diciembre de 2026. «Leída» indica que se abrió la ficha o el repositorio.
La licencia del modelo no aclara por sí sola los derechos sobre sus datos de entrenamiento.

| Recurso | Licencia | Uso posible acá |
|---|---|---|
| [DINOv2 Small](https://huggingface.co/facebook/dinov2-small) (leída) | Apache-2.0 | Rasgos del material a partir del color y de la normal. Se probó en este ensayo. Datos de entrenamiento propios de Meta, sin CC0 |
| [Depth Anything V2](https://github.com/DepthAnything/Depth-Anything-V2) (leída) | Small Apache-2.0. Base, Large y Giant CC-BY-NC | Solo Small. Predice profundidad de escenas y no relieve de materiales |
| [Comfy Tatami](https://huggingface.co/Comfy-Org/Comfy-Tatami) (leída) | Apache-2.0 | Altura desde el color. Unos 30 GB y GPU. **Contaminado para esta prueba**: se entrenó con 2869 materiales de MatSynth sin publicar cuáles. Además usa 3543 materiales de Megascans, con permiso de uso en IA declarado por la ficha y no verificado acá |
| [PBRify Remix](https://github.com/Kim2091/PBRify_Remix) (leída) | CC0, entrenado con ambientCG | Su modelo de altura viene desactivado. Contaminado para la reserva de ambientCG |
| [DeepBump](https://github.com/HugoTini/DeepBump) (leída) | GPL-3.0 | Requiere decidir la compatibilidad con la distribución. No declara sus datos |
| [Materialize](https://github.com/BoundingBoxSoftware/Materialize) (leída) | GPL-3.0 | Herramienta con interfaz y ajuste manual |
| [BiNI](https://github.com/xucao-42/bilateral_normal_integration) (leída) | GPL-3.0 | Integración con discontinuidades. Se probó una alternativa propia (IRLS) sin usar ese código |
| [MoGe](https://github.com/microsoft/MoGe) (leída) | Código MIT. Pesos CC BY-NC-SA | Descartado por los pesos |
| [CHORD de Ubisoft](https://github.com/ubisoft/ubisoft-laforge-chord) (leída) | Solo investigación | Descartado |

Comfy Tatami y PBRify Remix pueden haber visto materiales de la reserva. Para evaluarlos haría falta una muestra
publicada después de su entrenamiento.

## Qué sigue

1. **Medir en el juego si se nota la diferencia de escala.** Es la prueba con más impacto. Si no se nota,
   corresponde que el propietario decida si la meta debe medir la forma por separado. Eso exige una regla nueva,
   fijada antes de abrir la reserva.
2. **Entrenar una red más grande con GPU.** La de este ensayo se entrenó en CPU, 34 vueltas y sobre 128×128. No
   prueba que una mayor no sirva.
3. **Entrenar y medir con normales comprimidas.** Es lo que recibe el generador en la práctica, y es donde una red tiene
   más daño para reparar. La reserva también habría que medirla así.

Los pasos están en la [guía de pruebas locales](../../../operations/native_parallax_pruebas_locales.md).

## Reproducción

Desde la raíz del repositorio, en un entorno con `torch` y `pyarrow`:

```
python -m sky_claw.local.native_parallax.research.run_np_d2 adquirir --datos <carpeta> --grupo desarrollo
python -m sky_claw.local.native_parallax.research.run_np_d2 adquirir --datos <carpeta> --grupo calibracion
python -m sky_claw.local.native_parallax.research.run_np_d2 entrenar --datos <carpeta> --pesos <redes>
python -m sky_claw.local.native_parallax.research.run_np_d2 medir --datos <carpeta> --pesos <redes> --grupo desarrollo --salida desarrollo.json
python -m sky_claw.local.native_parallax.research.run_np_d2 medir --datos <carpeta> --pesos <redes> --grupo calibracion --salida calibracion.json
python -m sky_claw.local.native_parallax.research.run_np_d2 congelar --desarrollo desarrollo.json --calibracion calibracion.json --pesos <redes> --salida candidato.json
```

La medición se hizo en Linux con Python 3.11, por un camino equivalente que reutilizó archivos ya bajados. La
adquisición completa con estas órdenes se comprobó con una muestra corta. Un entrenamiento nuevo puede dar pesos
distintos en otra máquina. Con los pesos publicados por huella en el registro las mediciones tienen que coincidir
hasta 0,001 (orden `comparar`).

`tests/test_native_parallax_ensayo_red.py` recalcula las tablas desde el registro.

**Procedencia.** Ninguna decisión usa material de herramientas cerradas. El 28 de diciembre de 2026, con el candidato ya
congelado, una búsqueda de texto mostró por error una línea de la sección en cuarentena §2.2 del plan v3. Era una regla
sobre cómo identificar archivos, sin contenido del algoritmo, y no afectó nada de este ensayo.
