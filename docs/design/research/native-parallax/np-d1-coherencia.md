# NP-D1 · Corrección de inclinaciones al reconstruir la altura

**27 de diciembre de 2026.** VERIFIED para la medición técnica de los pares descritos abajo.
REAL_RIG_REQUIRED para el resultado visual del filtro en Skyrim.

**Decisión.** Mantener la revisión manual. En la reserva principal el filtro bajó el error
en 95 de 122 casos, pero solo 42 quedaron dentro de la tolerancia. La simulación habría
aprobado 50 resultados incorrectos entre 83 aceptados. No se activan umbrales de producción.

## Qué cambia en el generador

Una normal indica pendientes. Si las pendientes de distintas partes de la textura se contradicen,
integrarlas puede levantar una punta de una pared entera. El filtro experimental reduce el relieve
en las escalas donde la solución explica poco de las pendientes. También puede atenuar una onda real.
Un error compatible con una superficie, por ejemplo una curvatura suave perfectamente integrable,
puede pasar intacto. Por eso el filtro no decide qué textura es apta para instalar.

El problema de integración y sus condiciones de borde están descritos en
[Quéau, Durou y Aujol](https://arxiv.org/abs/1709.05940) (consulta del 27 de diciembre de 2026).
La ponderación por bandas es una **hipótesis propia**. La implementación y su parámetro se
basan en los ensayos de esta nota. El cálculo se hace en la misma grilla y después de la
convergencia de mínimos cuadrados ponderados por la componente Z de la normal.

1. Sean `H` la FFT real de la altura, `D` la derivada espectral y `g` las dos pendientes objetivo.
   Para cada eje se calcula el residuo espacial `w D h − d g`. En puntos con pendiente válida,
   `w = d = nz`. En los demás `d = 0` y `w` es el peso de relleno del integrador.
2. En cada banda se acumulan dos energías. `S` suma `|H|² (wx² + wy²) media(w)²`. `R` suma las
   potencias de las transformadas de ambos residuos. Se cuentan las parejas conjugadas omitidas,
   se excluye la constante y se excluyen las líneas de Nyquist donde se anula una derivada.
3. Con radio `r` en ciclos de la grilla resuelta, la posición es `max(0, log2(r) − 0,5)`.
   Las energías se reparten linealmente entre los dos centros de octava vecinos. La ganancia
   de cada centro es `S² / (S² + (2 R)²)`, calculada con `hypot`. Un centro vacío conserva ganancia
   uno. El espectro se multiplica por la interpolación de esas ganancias y queda con media cero.
4. Se invierte la transformada antes de medir y normalizar. Para Neumann se filtra la extensión
   por espejo antes del recorte. La medición sobre materiales reales de esta nota cubre el borde
   periódico. Los dos bordes se ejercitan en las pruebas del integrador.

El valor predeterminado de `--filtro` sigue siendo `ninguno`. El modo `coherencia` requiere
ponderación NZ y tiene otra identidad de algoritmo y de caché. El generador retiene las salidas
para revisión salvo que se pidan expresamente. El verificador rechaza informes con aceptación
automática del filtro experimental. Véase la [guía de uso](../../../operations/native_parallax_beta.md).

## Datos y separación de las pruebas

- Se usó la [revisión fijada de MatSynth](https://huggingface.co/datasets/gvecchio/MatSynth/tree/5d5c84bbaf19fbdf64c617073a719e97082f6202)
  con licencia [CC0](https://creativecommons.org/publicdomain/zero/1.0/) por fila, sin mezclas.
  Se conservaron metadatos, huellas y medidas en el [registro del experimento](np-d1-coherencia.json).
  Se consultaron las fuentes el 27 de diciembre de 2026.
- Para desarrollo se reutilizaron los 176 pares únicos de entrenamiento de
  [NP-D0b](np-d0b-matsynth-2026-12-27.md), incluida su antigua reserva de entrenamiento.
  Los 58 casos de la partición de prueba oficial anterior quedaron fuera del ajuste.
- De los 431 bloques de entrenamiento se descartaron los 26 sorteados en NP-D0b. Los demás se
  ordenaron por el SHA-256 de `Sky-Claw-MatSynth-d1-v1\n` seguido del nombre de bloque. Se usaron
  los primeros 32 en ese orden y las filas por índice creciente desde cero.
- De 194 materiales se excluyeron 8 coincidencias de normal, 4 de altura y 3 variantes de nombre.
  Se cotejaron las 239 filas anteriores, incluidas las descartadas, y las precedentes de la nueva
  selección. Para las variantes de ambientCG se agruparon los identificadores que solo difieren en
  la letra final del número.
- El grupo principal excluye además 57 materiales con una dirección genérica repetida del proveedor.
  Quedan 122. El análisis de sensibilidad incluye esos 57 para totalizar 179 y comparte los otros
  122 con el principal. Contarlos dos veces inflaría la evidencia. Ni las huellas distintas ni la
  separación por bloques prueban independencia entre materiales de una misma familia.

## Desarrollo y protocolo de confirmación

Se conservaron la preparación y la métrica de [NP-D0b](np-d0b-matsynth-2026-12-27.md#procedimiento-reproducible).
El error es la raíz del error cuadrático medio (RMSE) de las dos alturas normalizadas por separado
entre su mínimo y su máximo. El criterio técnico admite un error de hasta 0,05. Si falta el rango,
el caso falla y se contabiliza como 1 en los resúmenes. Se consideran empates cambios absolutos de
hasta 0,000001. Esta medida no está validada como umbral de percepción.

Se exploraron variantes en desarrollo. En la comparación final de 20 combinaciones,
`o` indica uno o dos centros por octava en `max(0, o log2(r) − 0,5)`, `a` es 1 o 2 y
`k` vale 1, 2, 4, 8 o 16 en `S^a / (S^a + (k R)^a)`. El único máximo que conservó todos
los aciertos previos fue `o1a2k2`. Logró 46 de 176 frente a 41 de 176. Con `k = 4`
también se alcanzaron 46, con seis recuperaciones y una pérdida. La comparación en desarrollo
está sesgada por la elección del candidato. En confirmación se midió solo el elegido y el control.

Se derivaron límites separados con el cuantil 0,95 de los aciertos de cada método y signo esperado
positivo. Se fijaron el código, las huellas de los conjuntos, los parámetros y los dos candidatos
antes de calcular la primera medida de la reserva. La huella de ese registro fue
`df9c4b7e4c0a2e940d46f896b06109f3f31596d5a1c64935b38ee8e02e2cdbf2`.
Cada material se midió una vez por método, alternando quién se ejecutaba primero.
Los números de aceptación son simulaciones con `experiments.calibracion.Ensayo`.
El producto conserva `UMBRALES_VIGENTES = None`.

## Resultados

| Muestra | Método | Dentro de tolerancia | RMSE mediano | RMSE medio | Percentil 90 |
|---|---|---:|---:|---:|---:|
| Desarrollo | Original | 41/176 | 0,10262 | 0,14135 | 0,31773 |
| Desarrollo | Coherencia | 46/176 | 0,09401 | 0,13561 | 0,30784 |
| Principal | Original | 40/122 | 0,07646 | 0,10612 | 0,25323 |
| Principal | Coherencia | 42/122 | 0,07151 | 0,09797 | 0,23123 |
| Sensibilidad | Original | 48/179 | 0,10003 | 0,14089 | 0,33213 |
| Sensibilidad | Coherencia | 51/179 | 0,08820 | 0,13463 | 0,30759 |

**VERIFIED.** En la reserva principal mejoran 95 casos, empeoran 24 y empatan 3. Tres entran en
tolerancia y uno sale de ella. La mayor mejora fue 0,13563 y la mayor pérdida fue 0,04919.
La mediana de las diferencias pareadas es 0,00269. La caída del 6,48 % al comparar las dos
medianas de RMSE mide otra cosa. En el conjunto ampliado mejoran 124, empeoran 49 y empatan 6.
Cuatro pasan a cumplir el criterio y uno deja de cumplirlo. Un material carece de rango en ambos
métodos. En desarrollo hubo una regresión individual de 0,07014, aun sin perder un acierto.

La reserva principal contiene 91 materiales de ambientCG, 10 de CGBookcase y 21 de Textures
Heaven. Los aciertos pasaron de 35 a 37, de 3 a 3 y de 2 a 2 respectivamente. Entre los 57 casos
adicionales, ShareTextures pasó de 4 a 5 aciertos de 26 y TextureCan mantuvo 4 de 31. En este
último grupo la mediana empeoró de 0,1621 a 0,1715.

**Análisis exploratorio posterior.** La mejora media pareada fue 0,00815 en el grupo principal
y 0,00626 en el ampliado. Al remuestrear bloques, los intervalos entre percentiles 2,5 y 97,5
fueron [0,00481, 0,01183] y [0,00365, 0,00902]. Se ordenaron los 32 bloques por nombre y se
generaron 20 000 muestras de 32 índices con reposición mediante
`numpy.random.default_rng(20261227).integers(32, size=(20000, 32))` por grupo.
Se dividió la suma de las diferencias de los bloques sorteados por su número total de materiales.
Este cálculo describe la variación de la muestra bajo ese agrupamiento. No resuelve la dependencia
por autor ni mide calidad visual.

### Decisión sobre la automatización

La [política provisional del ADR 0014](../../../adr/0014-native-parallax-producto-brief-y-dependencias.md)
admite hasta 15 % de revisión. La cota binomial superior unilateral de Clopper-Pearson al 95 %
para los errores entre aceptados debe ser como máximo del 5 %.

| Muestra | Método | Errores entre aceptados | Cota superior | A revisión | Cota con selección perfecta y revisión máxima |
|---|---|---:|---:|---:|---:|
| Principal | Original | 50/82 | 70,03 % | 32,79 % | 69,54 % |
| Principal | Coherencia | 50/83 | 69,29 % | 31,97 % | 67,72 % |
| Sensibilidad | Original | 78/117 | 73,88 % | 34,64 % | 74,81 % |
| Sensibilidad | Coherencia | 77/118 | 72,53 % | 34,08 % | 72,98 % |

En el grupo principal la revisión puede apartar como máximo 18 de 122. Aun apartando los 18
peores con conocimiento perfecto de la referencia, quedarían 62 errores entre 104. Con ese
denominador el límite admite uno. Hacen falta al menos 103 aciertos de reconstrucción. Incluso
eligiendo el mejor de los dos métodos para cada material con ayuda de la referencia solo se
obtendrían 43. Cambiar el umbral de decisión sin mejorar la estimación de la superficie no basta.
La cota ideal de la última columna respeta el presupuesto de revisión. Por eso puede ser mayor
que la de una simulación que lo supera.

## Reproducción

1. Usar el [registro NP-D0b](np-d0b-matsynth-2026-12-27.json) y las filas de
   [NP-D1](np-d1-coherencia.json). Comprobar la ficha y los bytes de cada pareja mediante
   `bench.matsynth.preparar`, con normales OpenGL convertidas al convenio del integrador y
   la reducción `np-d0b.v1` de 4096² a 1024². El entorno probado fue Windows, Python 3.11.9,
   NumPy 2.4.6 y Pillow 13.0.0.
2. Ejecutar `experiments.calibracion.medir` por separado con cada `FiltroDeIntegracion`
   y los mismos registros, bordes periódicos y medición `np-x0b.v2`. Conservar los casos
   sin rango. Cotejar las métricas `np-q0a.v1` y las huellas de las fuentes y del código
   registradas en el candidato. Las huellas de código normalizan finales de línea a LF.
3. Para comprobar los resultados sin imágenes, ejecutar
   `tests/test_native_parallax_ensayo_coherencia.py` con pytest. La prueba verifica la huella
   total, reconstruye los grupos, compara las 20 opciones, vuelve a derivar los candidatos y
   recalcula los conteos y las cotas sobre las mediciones guardadas.
4. Para una futura evaluación confirmatoria hay que separar datos nuevos antes de ajustar
   otra variante. Esta reserva ya fue examinada. Las pruebas visuales de la versión anterior
   no verifican el modo experimental.
