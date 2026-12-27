# WB315 con lectura en origen · 315.0.63.1

Esta edición experimental combina listas niveladas con el motor de Wrye Bash v315. Lee los plugins seleccionados, las tablas sueltas y las tablas de idioma de archivos BSA directamente desde su ubicación. El cálculo genera el ESP en un espacio privado. No requiere extraer las tablas ni replicar el juego para ese cálculo.

**El comando público disponible en este árbol es un diagnóstico.** No construye el parche desde el Panel, no inicia MO2, no sustituye la autorización de la sesión y no activa el ESP. Para usar Wrye Bash hoy, conservá la vía asistida con la [versión oficial](https://github.com/wrye-bash/wrye-bash/releases/tag/v315).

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

Conservá el directorio completo. El EXE depende de `_internal` y `sources`. Una divergencia en el inventario impide aceptar la compilación. Revisá `build/build.log` y `build/verification.json` si existen. Un entorno reutilizado de comtypes con módulos ya generados puede cambiar el binario.

| Elemento | SHA-256 |
|---|---|
| ZIP de fuentes de 315.0.63.1 | `173d12efd357beb17bebdc68032a48bca85bb58ecf075508f277ea91b3ecc98e` |
| SkyClawWB315LL.exe | `cd854c15d2ae0a8662aa29f9f863f7ce76a04d31a1be2d9a0a3f40f4b72c729a` |
| Inventario de 327 archivos, campo `inventory_sha256` | `70a59563e81a0ddc4dd67a2303d715f942cb2da5f584833718ef31e8fb57dc99` |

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

## Cotejo opcional con MO2 abierto

Esta prueba es experimental. Requiere una instancia portable de laboratorio, los INI locales del perfil y un puente de la misma revisión que el comando. Usá la misma cuenta de Windows y el mismo directorio de configuración para ambos. Reservá la instancia para la prueba. Si la usa otro proceso, esperá a que termine. Dejá tu instalación habitual intacta.

1. Verificá primero el perfil en disco con el comando anterior. Si falla, conservá el diagnóstico. No borres contenido de Overwrite ni cambies el orden para forzar la prueba.
2. Comprobá que el puente normal esté instalado en la instancia de laboratorio. Sólo si necesitás instalarlo, cerrá MO2 y usá el [instalador del puente de Sky-Claw](../../docs/api/cli_ref.md) con un EXE de **Sky-Claw** compilado desde esta revisión. Esta operación separada escribe en la carpeta de plugins de la instancia elegida. Conservá el EXE en su ubicación. El auxiliar de WB315 no instala el puente.

```powershell
$instalador = Start-Process -FilePath "D:\Prueba\SkyClawApp.exe" -ArgumentList '--mode install-vfs-bridge --mo2-root "D:\Prueba\MO2"' -Wait -PassThru -WindowStyle Hidden -ErrorAction Stop
if ($instalador.ExitCode -ne 0) { throw "No se pudo preparar el puente de laboratorio." }
```

3. Cerrá Sky-Claw. Abrí únicamente el MO2 de prueba y esperá a que termine de cargar el perfil ya elegido. No cambies la selección durante la consulta. Desde el entorno del proyecto repetí el diagnóstico con `--sesion`.

```powershell
python -B -m sky_claw.local.mo2.wb315_externo --auxiliar $aux --mo2 "D:\Prueba\MO2" --juego "D:\Prueba\Skyrim SE" --perfil "Prueba" --sesion
```

El diagnóstico abre una conexión local y usa el directorio de estado de Sky-Claw para reservar la instancia y publicar temporalmente el descriptor del broker. No instala el puente, no inicia un worker y no solicita cerrar MO2. Consulta dos veces los archivos ganadores y el orden de los plugins de esa sesión. Antes y después comprueba los datos en disco. Sólo acepta el proveedor normal de MO2 original y una selección de hasta 2.048 rutas en ocho lotes como máximo.

Una coincidencia describe esos instantes. No prueba que LOOT haya ordenado la lista, no autoriza un trabajo posterior y no crea el Bashed Patch. Una desconexión, un cambio de perfil, una respuesta tardía o una configuración de otra versión impiden confirmar la vista. Conservá el mensaje y verificá la versión y la instancia. Si hay una cuarentena, mantenela. No edites los identificadores ni el descriptor manualmente.

La prueba de integración usó el broker local con respuestas simuladas a partir de una selección guardada de 92 mods. Sigue pendiente el cotejo con la interfaz de una instancia real abierta en una instalación limpia.

## Evidencia y límites

El 26 de diciembre de 2026 se comprobó en Windows el motor compilado con una selección de laboratorio de 86 plugins activos y 43 fuentes de listas. Dio 392 registros y 25 maestros equivalentes a la previsión independiente y al parche de referencia. Se contrastaron tanto 27 tablas sueltas y tres en un BSA como 30 tablas en seis BSA sin extraerlas. En este último caso se usó una respuesta simulada de MO2 con 90 mods habilitados, 60 de ellos sintéticos, y tres plugins inactivos. El parche quedó privado e inactivo. No se acreditan perfiles arbitrarios, otros idiomas, una segunda máquina ni un recorrido nuevo del Panel.

El controlador debe obtener una vista vigente del puente de MO2 original, confirmar el orden de LOOT, pedir aprobación para esa selección y custodiar la ejecución y su cierre. Las pruebas sin una sesión viva no conceden esas garantías. El protocolo `wb315-ll-read/1` y la edición `wb315-lectura-v1` son independientes de la vía anterior. No sustituyas el EXE de una instalación previa ni cambies sus huellas.

## Origen y licencia

Adaptación del 26 de diciembre de 2026 sobre la [receta base](../wb315/README.md) y su [revisión upstream](https://github.com/wrye-bash/wrye-bash/tree/9b3e1c57a28f60580a6f15a7c0f5650a91781c89). Cambian la entrada, la selección de archivos y de tablas en memoria, el soporte de lectura de `bolt.py`, las comprobaciones y la reconstrucción. Se conserva el algoritmo de fusión de listas de v315. El ZIP generado identifica los cambios y las huellas en `CHANGELOG.md`, `upstream.json` y `source-inventory.json`.

La adaptación y la receta se ofrecen bajo [GPL-3.0-or-later](../wb315/LICENSE), sin garantía. Conservá la licencia, las atribuciones y los avisos de cambios con sus fechas al compartirlas. Esta entrega de fuentes no trae medios del juego, mods, perfiles, MO2, DLL del equipo ni un binario del auxiliar. Las bibliotecas de terceros mantienen sus propias condiciones. El uso local de la receta no certifica la redistribución del ejecutable.
