# Parallax automático: pruebas que faltan en local

> **Audiencia:** operador del equipo con Windows, GPU, MO2 y Skyrim.
>
> **Verificación parcial en Windows (28/12/2026).** Se prepararon las 12 parejas de la prueba 2.
> El error del integrador difirió del registro en menos de 0,000001 en cada caso. En una RTX 3080 se
> comprobó que la red entrena y predice con cuatro ejemplos sintéticos. Faltan la comparación de la red
> con los pesos de la nube, el entrenamiento completo y las pruebas dentro del juego. La aprobación
> automática sigue apagada. La reserva permanece cerrada.
>
> **Contexto y resultados en la nube:** [informe NP-D2](../design/research/native-parallax/np-d2-red-periodica.md).

| Prueba | Qué decide | Descarga | Necesita |
|---|---|---:|---|
| 1. Windows | Si el equipo da los mismos números que la nube | hasta 3 GB | Windows |
| 2. Skyrim, escala del relieve | Si una cuarta parte de los errores medidos se nota al jugar | unos 3 GB | MO2 y Skyrim |
| 3. GPU, red más grande | Si con más entrenamiento se llega a la meta | unos 350 GB | GPU y uno o dos días |
| 4. Skyrim, integrador contra red | Si la red mejora lo que se ve | nada extra | Haber hecho la 3 y que mejore |

**Si solo hay tiempo para una, hacer la 2.** No necesita GPU ni las redes.

Trabajá en una carpeta nueva, fuera del juego y de MO2. Los ejemplos usan `D:\np-d2`. Los comandos van en
PowerShell desde la raíz del repositorio.

## Preparación

`torch` no es dependencia de Sky-Claw, por eso va en un entorno aparte. Solo hace falta para las pruebas 1, 3 y 4.
Para NVIDIA, elegí el comando de instalación en [pytorch.org](https://pytorch.org/get-started/locally/).

```powershell
py -3.11 -m venv D:\np-d2\venv
D:\np-d2\venv\Scripts\pip install torch pyarrow numpy pillow
function np-d2 { D:\np-d2\venv\Scripts\python -m sky_claw.local.native_parallax.research.run_np_d2 @args }
D:\np-d2\venv\Scripts\python -c "import torch; print(torch.cuda.is_available())"
```

## 1. Windows: repetir unas pocas medidas

**Qué responde:** si Windows da los mismos números que la nube.

Hacen falta los pesos de la nube (cuatro archivos `pliegue-N.pt`, entregados aparte del repositorio). Las
huellas están en el [registro del ensayo](../design/research/native-parallax/np-d2-red-periodica.json), en
`candidato.pesos`. Compararlas con `Get-FileHash`.

```powershell
np-d2 adquirir --datos D:\np-d2\corta --grupo calibracion --maximo 10
np-d2 medir --datos D:\np-d2\corta --pesos D:\np-d2\pesos-nube --grupo calibracion --salida D:\np-d2\windows.json
np-d2 comparar --mediciones D:\np-d2\windows.json
```

**Pasa** si la mayor diferencia con lo publicado es de hasta 0,001. No necesita GPU.

## 2. Skyrim: ¿se nota la diferencia de escala?

**Qué responde:** en 175 de los 681 materiales que fallan, la forma coincide casi por completo con la referencia y
lo que cambia es la escala. Si al jugar no se nota, la medida actual es más dura de lo necesario y corresponde
decidir si la meta debe cambiar. Si se nota, la meta está bien y hay que reconstruir mejor.

1. Generar las parejas. Son 12 materiales públicos, uno por familia, todos con error mayor a 0,05 y correlación de
   0,96 o más.

   ```powershell
   $lista = 'Asphalt024A','Bricks101','Concrete023','Ground056','Leather020','Metal018',
            'PaintedMetal002','PavingStones120','Rocks020','Tiles035','Wicker006','WoodFloor009'
   foreach ($m in $lista) { np-d2 pareja --material $m --datos D:\np-d2\datos --salida D:\np-d2\parejas\$m }
   ```

   Cada carpeta trae `color.png`, `normal.png`, `integrador.dds` (lo que hace Sky-Claw), `referencia.dds` (la altura
   original) e `informe.json`. El programa se niega a usar un material de la reserva.
2. Convertí cada pareja en una carpeta nueva con el `texconv` fijado por el proyecto. Usá la misma normal y el
   mismo color para ambos relieves. La normal tiene alfa cero para anular el brillo. Usá `-sepalpha` para que
   el filtro de los niveles de detalle no descarte el RGB de los píxeles transparentes. `-aw 64` da más peso
   al alfa al comprimir BC7 en la GPU. No cambia la altura.

   ```powershell
   foreach ($m in $lista) {
     $par = Join-Path 'D:\np-d2\parejas' $m
     $dds = Join-Path $par 'dds'
     New-Item -ItemType Directory -Path $dds -ErrorAction Stop | Out-Null
     foreach ($mapa in 'integrador', 'referencia') {
       & $env:SKYCLAW_TEXCONV_EXE -f BC4_UNORM -m 0 -o $dds "$par\$mapa.dds"
       if ($LASTEXITCODE -ne 0) { throw "Falló $mapa de $m" }
     }
     & $env:SKYCLAW_TEXCONV_EXE -f BC7_UNORM -m 0 -o $dds "$par\color.png"
     if ($LASTEXITCODE -ne 0) { throw "Falló el color de $m" }
     & $env:SKYCLAW_TEXCONV_EXE -f BC7_UNORM -sepalpha -aw 64 -m 0 -o $dds "$par\normal.png"
     if ($LASTEXITCODE -ne 0) { throw "Falló la normal de $m" }
   }
   ```

   **Comprobación en Windows (28/12/2026).** Con DirectXTex 2026.5.8.1, la conversión sin `-sepalpha`
   dejó en negro los diez niveles reducidos de `Asphalt024A`. Con la receta anterior, los 11 niveles de cada
   normal conservaron el canal azul y el alfa quedó en cero en las 12 parejas. Si cambiás de compresor o GPU,
   inspeccioná también los niveles reducidos antes de comparar en el juego.

3. Elegir 12 texturas del juego que usen objetos fijos (Static) y que la herramienta marque `SI`: ver el paso 4 de la
   [guía del rig](native_parallax_prueba_en_rig.md). Cada una se reemplaza por uno de los 12 materiales.
4. En un perfil de MO2 aparte, armar dos mods idénticos salvo por los `*_p.dds`: uno lleva las alturas del
   integrador y el otro las de referencia. No usar el mod de salida de Sky-Claw.
5. Sacar una captura de cada textura con cada mod, con la misma cámara, hora y clima, a distancia normal de juego.
6. Pedirle a otra persona que mezcle los nombres. Para cada pareja anotar «iguales» o «distintas» y, si son
   distintas, cuál se ve mejor. Revelar los nombres recién al final.

**Cómo leerlo.** Si casi todas salen «iguales», o si las distintas se reparten sin preferencia, la diferencia de
escala no es un defecto visible. Si la referencia gana casi siempre, sí lo es. Con 12 texturas y una persona es
una orientación, no una demostración. Cualquier cambio de meta se escribe **antes** de abrir la reserva.

## 3. GPU: entrenar una red más grande

**Qué responde:** si con más capacidad y más entrenamiento la reconstrucción llega a la meta.

**Atención con la descarga.** Baja unos 350 GB, porque usa las texturas originales de 4K, y guarda unos 45 GB. Con
100 Mb/s son unas 8 horas y con 300 Mb/s unas 3.

```powershell
foreach ($grupo in 'desarrollo', 'calibracion') {
  0..3 | ForEach-Object {
    Start-Process D:\np-d2\venv\Scripts\python -ArgumentList "-m sky_claw.local.native_parallax.research.run_np_d2 adquirir --datos D:\np-d2\datos --grupo $grupo --partes 4 --parte $_"
  }
}
```

Se abren ocho ventanas. Si alguna falla o hay que apagar el equipo, repetir el mismo comando: baja solo lo que falta.
La huella de cada material se verifica al bajarlo, no al repetir. Si más adelante un archivo se daña en el disco, el
programa se detiene y dice cuál es: borrarlo y repetir `adquirir`. Cuando terminen:

```powershell
np-d2 entrenar --datos D:\np-d2\datos --pesos D:\np-d2\pesos --dispositivo cuda --ancho 48 --epocas 150
np-d2 medir --datos D:\np-d2\datos --pesos D:\np-d2\pesos --grupo desarrollo --dispositivo cuda --salida D:\np-d2\desarrollo.json
np-d2 medir --datos D:\np-d2\datos --pesos D:\np-d2\pesos --grupo calibracion --dispositivo cuda --salida D:\np-d2\calibracion.json
np-d2 congelar --desarrollo D:\np-d2\desarrollo.json --calibracion D:\np-d2\calibracion.json --pesos D:\np-d2\pesos --salida D:\np-d2\candidato.json
```

`congelar` se detiene si falta algún pliegue o algún material de los dos grupos, o si las mediciones salieron de
otras redes: al reentrenar, las mediciones anteriores dejan de servir.

**Cómo leer `candidato.json`:**

- `apto_para_reserva: false`: el candidato no llega a las dos metas. Parar acá. El programa se niega a
  abrir la reserva y hace bien: sirve para un solo uso.
- `apto_para_reserva: true`: guardar `candidato.json` y la carpeta de pesos sin tocarlos. Recién
  entonces bajar la reserva (unos 100 GB más) y medirla una vez:

```powershell
np-d2 adquirir --datos D:\np-d2\datos --grupo reserva
np-d2 medir --datos D:\np-d2\datos --pesos D:\np-d2\pesos --grupo reserva --congelado D:\np-d2\candidato.json --dispositivo cuda --salida D:\np-d2\reserva.json
np-d2 evaluar --mediciones D:\np-d2\reserva.json --congelado D:\np-d2\candidato.json
```

Al empezar a medir, el programa escribe `np-d2-red-periodica.reserva-abierta.json` junto al registro del ensayo. Desde
ahí solo acepta ese candidato, aunque cambien la salida o la carpeta de datos. Hay que commitear ese archivo y nunca
borrarlo: es la constancia de que la reserva ya se usó. Si la medición se corta, repetir el mismo comando.

**Pasa** si `cumple` es `true`: cota de errores de hasta 5 % con 95 % de confianza y revisión de hasta 15 %.
Si no pasa, ese candidato queda descartado. No se puede ajustar algo y volver a medir sobre la misma reserva.

Si se prueban varias recetas, la comparación se hace siempre con desarrollo. La calibración se mide una vez,
con la receta elegida.

## 4. Skyrim: integrador contra red

**Qué responde:** si la mejora numérica de la red se nota y si aparecen defectos que la medida no ve. Hacerla solo si
la prueba 3 mejora el resultado.

1. Elegir al menos 12 texturas de familias distintas (piedra, madera, tejido, metal, techo y suelo) que usen un
   objeto fijo (Static) y que la herramienta marque `SI`.
2. Generar las dos alturas de esa textura. La normal tiene que ser cuadrada, potencia de dos y de 256 o más.

   ```powershell
   np-d2 aplicar --normal D:\np-d2\prueba\pared_n.dds --color D:\np-d2\prueba\pared.dds --datos D:\np-d2\datos --pesos D:\np-d2\pesos --congelado D:\np-d2\candidato.json --salida D:\np-d2\prueba\salida
   ```

   Si la normal es DXT5, indicar `--canales-dxt5 rgb` o `ag` según su origen. El programa no lo adivina.
3. Convertir `integrador.dds` y `red.dds` a BC4 con el `texconv` fijado por el proyecto y renombrar cada copia
   a la ruta que espera el juego (`pared_p.dds`):

   ```powershell
   & $env:SKYCLAW_TEXCONV_EXE -f BC4_UNORM -m 0 -y -o D:\np-d2\prueba\bc4 D:\np-d2\prueba\salida\red.dds
   ```

4. Armar dos mods de prueba, uno por altura, en un perfil de MO2 separado. No usar el mod de salida de
   Sky-Claw: lo administra el generador.
5. En la pestaña «Datos» de MO2, comprobar que el `*_p.dds` ganador es el del mod activado, y que al desactivar los
   dos mods vuelve el original.
6. Tomar tres capturas de cada textura con la misma cámara, hora y clima: sin relieve, con `integrador` y con `red`.
7. Pedirle a otra persona que mezcle los nombres. Anotar cuál se ve mejor o «igual», y si hay relieve invertido,
   costuras, inclinación de punta a punta o zonas grumosas. Revelar los nombres recién al final.

**Señal de alarma:** cualquier textura con relieve invertido o costura que el selector haya dado como confiable
(`riesgo_estimado` bajo en `informe.json`). Una sola alcanza para no automatizar.

Con 12 texturas no se demuestra una tasa de errores. La prueba sirve para encontrar defectos que el error
numérico no mide.

## Qué guardar

De cada prueba: el commit usado, la salida de los comandos, los JSON y el SHA-256 de los pesos. Las imágenes, las
texturas y los pesos quedan fuera del repositorio ([CLEAN_ROOM.md](../../CLEAN_ROOM.md)). Las texturas del
juego o de otros mods sirven para mirar, nunca para entrenar ni ajustar el corte.
