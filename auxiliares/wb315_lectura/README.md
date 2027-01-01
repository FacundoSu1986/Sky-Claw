# WB315 con lectura en origen · 315.0.63.1

Esta edición experimental combina listas niveladas con el motor de Wrye Bash v315. Lee los plugins seleccionados, las tablas sueltas y las tablas de idioma de archivos BSA directamente desde su ubicación. El cálculo genera el ESP en un espacio privado. No requiere extraer las tablas ni replicar el juego para ese cálculo.

El **Panel de Sky-Claw** admite esta edición en una sesión privada con MO2 original y LOOT. La preparación y la aprobación del cálculo son explícitas. El diagnóstico por sí solo sigue siendo de lectura. El recorrido asistido con la [versión oficial](https://github.com/wrye-bash/wrye-bash/releases/tag/v315) continúa disponible.

## Compilación local en Windows x64

1. Instalá [CPython 3.11.9 x64 con pip](https://www.python.org/downloads/release/python-3119/) para reproducir esta edición. Si te hace falta el runtime de Visual C++, usá el [instalador x64 de Microsoft](https://learn.microsoft.com/es-es/cpp/windows/latest-supported-vc-redist?view=msvc-170). Mantené el entorno de compilación separado de otras instalaciones de Python.
2. Abrí PowerShell en la raíz del árbol que incluye ambas carpetas, `auxiliares/wb315` y `auxiliares/wb315_lectura`. Usá una ruta local corta y con permisos de escritura fuera de la instalación de juego y de MO2. El ejemplo crea un directorio nuevo al lado del repositorio.
3. Compilá con la receta. Con `--lectura` se verifica primero la edición base y después la variante de lectura. Sin ese argumento se obtiene la [edición 315.0.61.2](../wb315/README.md), que tiene otra interfaz y otras huellas.

```powershell
$salida = Join-Path (Split-Path -Parent $PWD.Path) "wb315-lectura-local"
py -3.11 -I -B -X utf8 .\auxiliares\wb315\compilar.py --lectura --descargar --pypi --destino $salida
if ($LASTEXITCODE -ne 0) { throw "Conservá el registro y descartá el uso del resultado parcial." }
$aux = Join-Path $salida "build\dist\SkyClawWB315LL"
```

La receta obtiene el [ZIP del commit oficial](https://codeload.github.com/wrye-bash/wrye-bash/zip/9b3e1c57a28f60580a6f15a7c0f5650a91781c89) y las [21 ruedas identificadas](../wb315/procedencia.json), verifica sus hashes y crea un entorno nuevo. Si sólo necesitás las fuentes, reemplazá `--pypi` por `--solo-fuentes`. Para construir sin conexión usá `--upstream RUTA_ZIP_ORIGINAL --ruedas CARPETA_RUEDAS` en lugar de `--descargar --pypi`. La carpeta de ruedas puede venir de una compilación anterior. No reutilices su entorno virtual ni uses una carpeta de salida existente.

Conservá el directorio completo. El EXE depende de `_internal` y `sources`. Una divergencia en el inventario impide aceptar la compilación. Si compila y sale un resultado que no está en la tabla, la receta termina con el código 3. Lo más probable es que ese Python no sea el de python.org. Revisá `build/build.log` y `build/verification.json` si existen. Un entorno reutilizado de comtypes con módulos ya generados puede cambiar el binario.

| Elemento | SHA-256 |
|---|---|
| ZIP de fuentes de 315.0.63.1 | `173d12efd357beb17bebdc68032a48bca85bb58ecf075508f277ea91b3ecc98e` |
| Resultado A, SkyClawWB315LL.exe | `cd854c15d2ae0a8662aa29f9f863f7ce76a04d31a1be2d9a0a3f40f4b72c729a` |
| Resultado A, inventario de 327 archivos, campo `inventory_sha256` | `70a59563e81a0ddc4dd67a2303d715f942cb2da5f584833718ef31e8fb57dc99` |
| Resultado B, SkyClawWB315LL.exe | `5042704c130915e55b42d32827cfeab7830461ed789806eb9ea37c1ba955cf86` |
| Resultado B, inventario de 327 archivos | `aed8f0a0134cceda69c88dfc427c3d0ffa7a786d4899be92856d7454d0e06453` |

Sky-Claw admite el resultado A o el B, cada uno con todos sus archivos. El A salió de la PC donde se hicieron las pruebas de esta página. El B sale con el Python 3.11.9 de python.org y se obtuvo en Windows Server 2022 y 2025. La [receta base](../wb315/README.md#por-qué-hay-dos-resultados) explica la diferencia.

## Diagnóstico opcional desde Sky-Claw

Desde la raíz del código, en el entorno de Python de **Sky-Claw** con las dependencias del proyecto instaladas, comprobá el auxiliar. El intérprete del entorno generado para WB sólo sirve para compilar WB.

```powershell
python -B -m sky_claw.local.mo2.wb315_externo --auxiliar $aux
```

Para revisar una instancia portable de prueba, cerrá MO2 y sustituí los tres valores de ejemplo. Seleccioná un perfil que ya exista y que esté elegido en la instancia. El diagnóstico usa la información en disco. No cambies tu perfil habitual para pasar la prueba.

```powershell
python -B -m sky_claw.local.mo2.wb315_externo --auxiliar $aux --mo2 "D:\Prueba\MO2" --juego "D:\Prueba\Skyrim SE" --perfil "Prueba"
```

El código de salida 0 acredita únicamente las comprobaciones solicitadas. El código 1 indica que faltan garantías y el 2 señala argumentos incorrectos. El diagnóstico de perfil contrasta los cinco componentes principales admitidos de MO2 original 2.5.2, las rutas, los archivos ganadores y el orden. Requiere Overwrite vacío, los diez primarios admitidos, las tablas en inglés de cada plugin localizado y el BSA conocido de Survival Mode. Para las tablas de los cinco primeros primarios dentro de `Skyrim - Interface.bsa`, el archivo debe formar parte de la selección de recursos según los INI del perfil. No se deduce el idioma de un perfil global externo. No se aceptan archivos BSA de idioma desconocidos ni un Bashed Patch previo.

El diagnóstico lee `Skyrim.ccc` en la carpeta del juego, junto a `Data`. `loadorder.txt` debe comenzar por los cinco maestros del juego, seguidos por Fish, Survival Mode, Curios, AdvDSGS y `_ResourcePack.esl`, en ese orden. En `plugins.txt` pueden omitirse los cinco maestros base y los contenidos que la instalación declara como primarios. Cuando falta `Skyrim.ccc`, los cinco contenidos deben figurar activos en `plugins.txt`. Se conservan las posiciones y la activación tanto de las entradas explícitas como de los plugins inactivos.

Si las listas discrepan, guardá el diagnóstico y verificá el perfil en MO2. No crees un `Skyrim.ccc` ni edites los archivos para forzar el resultado. Esta edición sólo admite nombres ASCII sin ambigüedad en la declaración y rechaza otros primarios presentes en la selección. Una lectura compatible con el formato de LOOT no acredita que LOOT haya ordenado esa selección.

## Construir en el Panel

El recorrido completo está en `docs/user/wb315.md` del repositorio de Sky-Claw. Requiere el código del controlador y un `SkyClawApp.exe` compilado desde la misma revisión. El ZIP del auxiliar por sí solo no incluye el controlador.

1. Usá una copia independiente de MO2 portable 2.5.2, el juego y LOOT 0.29.2 con las rutas y los INI locales indicados en la guía. El perfil de la copia debe estar seleccionado.
2. Con las aplicaciones cerradas, usá `python -B -m scripts.wb315_panel preparar` con los argumentos de la guía. El comando comprueba el auxiliar, prepara los datos locales e instala el puente mediante el EXE de Sky-Claw en la copia. La primera preparación necesita las listas oficiales o una copia con su procedencia. No instales un segundo puente a mano.
3. Abrí la sesión con las acciones `panel` y `mo2`, en ese orden. Ejecutá LOOT y esperá la confirmación del orden. Revisá y aprobá la selección para «Crear Parche». Verificá el resultado en el Panel sin activarlo. Si la conexión cambia o se requiere recuperación, conservá la copia y las evidencias para revisión.

## Evidencia y límites

En Windows, el 26 de diciembre de 2026 se comprobó el motor con 86 plugins activos y 43 fuentes de listas. Dio 392 registros y 25 maestros equivalentes a la previsión independiente y al parche de referencia. Se contrastaron tanto 27 tablas sueltas y tres en un BSA como 30 tablas en seis BSA sin extraerlas. Los primeros ensayos de la vista usaron respuestas simuladas.

El 27 de diciembre de 2026, dos ejecuciones con el controlador de desarrollo, el Panel y MO2 original en Windows completaron el orden de LOOT, la construcción y la verificación privada. Las selecciones de 92 y 90 mods incluían 60 mods sintéticos cada una y 86 y 85 plugins activos respectivamente. Tenían 43 fuentes contribuyentes en común. Los parches fueron equivalentes y quedaron inactivos. Son muestras de laboratorio de una versión concreta. No acreditan combinadores adicionales, perfiles arbitrarios, otros idiomas ni el uso del ESP dentro del juego. Todas usaron el resultado A.

El 30 de diciembre de 2026, en el Windows de GitHub, el resultado B se compiló con los pasos del asistente y construyó un parche de ejemplo igual al previsto. Ahí MO2 y LOOT son dobles de prueba. Después se [usó con MO2 2.5.2 y LOOT 0.29.2 oficiales](https://github.com/FacundoSu1986/Sky-Claw/actions/runs/52870916526), con un juego de prueba. Falta usarlo con un Skyrim real.

El protocolo `wb315-ll-read/1` y la edición `wb315-lectura-v1` son independientes de la vía anterior. No sustituyas el EXE de una instalación previa ni cambies sus huellas.

## Origen y licencia

Adaptación del 26 de diciembre de 2026 sobre la [receta base](../wb315/README.md) y su [revisión upstream](https://github.com/wrye-bash/wrye-bash/tree/9b3e1c57a28f60580a6f15a7c0f5650a91781c89). Cambian la entrada, la selección de archivos y de tablas en memoria, el soporte de lectura de `bolt.py`, las comprobaciones y la reconstrucción. Se conserva el algoritmo de fusión de listas de v315. El ZIP generado identifica los cambios y las huellas en `CHANGELOG.md`, `upstream.json` y `source-inventory.json`.

La adaptación y la receta se ofrecen bajo [GPL-3.0-or-later](../wb315/LICENSE), sin garantía. Conservá la licencia, las atribuciones y los avisos de cambios con sus fechas al compartirlas. Esta entrega de fuentes no trae medios del juego, mods, perfiles, MO2, DLL del equipo ni un binario del auxiliar. Las bibliotecas de terceros mantienen sus propias condiciones. El uso local de la receta no certifica la redistribución del ejecutable.
