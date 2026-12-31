# WB315 para listas niveladas · fuentes independientes

Esta receta reconstruye **SkyClawWB315LL 315.0.61.2** en Windows x64. Es una adaptación de Wrye Bash v315 para combinar listas niveladas. La podés compilar sin tener instalado Skyrim o MO2. El resultado es un auxiliar experimental que recibe un contrato de Sky-Claw. **Compilarlo no habilita el botón de construcción desatendida** en la aplicación publicada. Para usar Wrye Bash hoy, conservá la modalidad asistida con la [instalación oficial](https://github.com/wrye-bash/wrye-bash/releases/tag/v315).

El 26 de diciembre de 2026 se añadió una [edición experimental para lectura en origen](../wb315_lectura/README.md). La opción `--lectura` requiere ambas carpetas. Los comandos e inventarios de esta página siguen correspondiendo a la edición base.

## Qué se entrega

La carpeta contiene la adaptación en código fuente, la [licencia GPL](LICENSE), las [modificaciones con fechas](adaptacion/CHANGELOG.md), la receta y las [referencias de origen](procedencia.json). La receta toma 171 archivos de la [revisión oficial](https://github.com/wrye-bash/wrye-bash/tree/9b3e1c57a28f60580a6f15a7c0f5650a91781c89) y 17 de la adaptación. Agrega dos inventarios y una lista de huellas. No copia el juego, mods, perfiles, herramientas instaladas ni material de pruebas.

## Compilar en Windows

1. Usá [CPython 3.11.9 x64 con pip](https://www.python.org/downloads/release/python-3119/) y el [runtime x64 oficial de Visual C++](https://learn.microsoft.com/es-es/cpp/windows/latest-supported-vc-redist?view=msvc-170) si lo necesitás. Es la versión de Python usada para reproducir esta edición. Mantené el entorno de construcción separado de tus otros proyectos.
2. Usá una copia de la receta fuera del repositorio. Si recibiste el ZIP, extraelo en una carpeta nueva y abrí PowerShell en `auxiliares`, donde se encuentra el directorio `wb315`. Elegí un directorio local **nuevo**, de ruta corta y fuera del código, de Steam y de MO2. El padre tiene que existir y permitir escritura. El ejemplo crea un directorio hermano de `wb315`.
3. Ejecutá el comando. `--descargar` obtiene el ZIP del commit de GitHub. `--pypi` descarga las 21 ruedas identificadas de PyPI. El script comprueba sus huellas, crea un entorno propio e instala los paquetes sólo en ese entorno. No hace falta configurar claves.

```powershell
py -3.11 -I -B -X utf8 .\wb315\compilar.py --descargar --pypi --destino .\wb315-local
if ($LASTEXITCODE -ne 0) { throw 'No uses el resultado parcial. Revisá el mensaje.' }
```

El resultado está en `.\wb315-local\build\dist\SkyClawWB315LL\`. Conservá la carpeta completa. El EXE necesita `_internal\` y las fuentes de `sources\`. El script verifica el recurso de versión, la ejecución real de `--help` y los 324 archivos, que tienen que coincidir con uno de los dos resultados admitidos. Si compila y sale otro, termina con el código 3. La comprobación termina después de validar los archivos y la ayuda, sin abrir Skyrim o MO2 ni crear un parche. Si hay diferencias, conservá `build\build.log` y el informe si existe, y usá otro destino para el próximo intento. No sustituyas huellas del controlador.

### Alternativas

Para obtener sólo el ZIP de fuentes, usá `--solo-fuentes` en lugar de `--pypi`. Para reconstruir sin conexión, guardá antes el [ZIP original de GitHub](https://codeload.github.com/wrye-bash/wrye-bash/zip/9b3e1c57a28f60580a6f15a7c0f5650a91781c89) como `.\origen.zip` y usá la carpeta de ruedas de una compilación anterior. También podés obtenerlas por las URLs de `procedencia.json`.

```powershell
py -3.11 -I -B -X utf8 .\wb315\compilar.py --upstream .\origen.zip --ruedas .\wb315-local\ruedas --destino .\wb315-offline
```

El ZIP del commit y el ZIP reconstruido son archivos distintos. Para verificar el segundo, compará el SHA-256 con esta tabla en una revisión fiable y usá `verify_wb315.py` según la [guía de reconstrucción](adaptacion/REBUILD_WB315_AUX.md). Se puede estudiar y modificar la receta. Los valores siguientes identifican exclusivamente esta edición.

| Referencia | SHA-256 |
|---|---|
| `SkyClawWB315LL-315.0.61.2-gpl-sources.zip` | `e044b7a595f32bf6936c966bac633a1aa803fff57bcb17eb192e2113c343370d` |
| Resultado A, `SkyClawWB315LL.exe` | `1f49fc4e29b1d618c88e3c47720b3b7f071d7f74088be4245d3771f979ef3ace` |
| Resultado A, inventario completo de `build/verification.json`, campo `inventory_sha256` | `f76520dc517eb89b2437fa7b7a9239680a14614d3b36ab97f6d4800086bf4904` |
| Resultado B, `SkyClawWB315LL.exe` | `e2120e3e808a480dc87275990b7405128185dfee9f92c604301edebb6f685f3c` |
| Resultado B, inventario completo | `b96ae7290609d166482b81053c286b90f4f7a7e2ef7e64860128b45e3015b32f` |

### Por qué hay dos resultados

El resultado A salió de la PC de desarrollo. El B sale con el Python 3.11.9 de python.org y se obtuvo en Windows Server 2022. Las fuentes, las ruedas y la receta son las mismas. Todavía no se sabe qué archivos difieren. El B sólo tiene evidencia de compilación y de `--help`. Se admite el par completo de cada uno, nunca el EXE de uno con los archivos del otro.

Al final de la compilación, PyInstaller le pide a Windows que agregue al EXE el icono, la versión y el manifiesto. Cada Windows puede ubicar esa sección en otro orden y anotar otra página de códigos. Desde el 30 de diciembre de 2026 la receta la escribe siempre de la misma manera, sin cambiar el código ni los recursos. Lo hace únicamente si con eso los 324 archivos coinciden con un resultado admitido, y vuelve a ejecutar `--help`. En ese caso `build/verification.json` conserva la huella anterior en `compiled_exe_sha256`.

## Qué falta para usarlo con MO2 original

La prueba histórica de la interfaz usó MO2 2.5.2 original y su plugin, LOOT 0.29.2, el auxiliar **315.0.58.1** y una plantilla privada. El plugin consulta los archivos que gana cada mod en el perfil. Después de cerrar MO2, el controlador ejecuta WB en un directorio aparte. Ese recorrido no necesita distribuir una modificación de MO2. El modo asistido y la ejecución dentro de MO2 con otro proveedor son recorridos diferentes.

- La aplicación todavía exige una plantilla concreta y las huellas de su auxiliar admitido. La receta de fuentes no cambia esa admisión. La integración debe comprobar a la vez el directorio entero, el controlador, el plugin y las herramientas oficiales. Una prueba de la ayuda sólo acredita el arranque.
- El motor comprobado exige una edición concreta del juego y las tablas en inglés de un archivo de Survival Mode. No hay evidencia para todos los idiomas, versiones o perfiles. La versión que se ofrezca debe pasar la secuencia completa de LOOT y construcción desde el Panel, con el parche inactivo y los originales intactos.
- La plantilla de pruebas contiene archivos que no se pueden ofrecer con esta receta. La [licencia de Skyrim SE en Steam](https://store.steampowered.com/eula/489830_eula_0?eulaLang=english) tiene términos por región. El apartado para América restringe las copias a respaldo o archivo. Antes de habilitar el recorrido público hay que resolver el uso de esas copias de trabajo o sustituirlo por lectura de la instalación autorizada con salida separada. Verificá también las condiciones de los mods. Esta guía no propone copiar una instalación para eludir esas condiciones.

## Procedencia y derechos

Wrye Bash © 2005–2009 Wrye y © 2010–2026 Wrye Bash Team, con sus colaboradores. Las cabeceras originales, `LICENSE.md`, `Mopy/LICENSE-THIRD-PARTY` y `Mopy/bash/images/ICON_LICENSES.md` se conservan en la reconstrucción. [Licencia original](https://github.com/wrye-bash/wrye-bash/blob/v315/LICENSE.md). Los cambios de Sky-Claw entre noviembre y diciembre de 2026 incluyen el adaptador, la importación diferida de `Progress` y la preparación de la edición de fuentes del 26 de diciembre. El algoritmo de `mergers.py` no se modifica. El submódulo de recursos de prueba queda fuera y no hace falta para compilar.

Esta adaptación y su receta se ofrecen bajo **GPL-3.0-or-later**, sin garantía. Podés usarlas, estudiarlas, modificarlas y redistribuirlas bajo los términos de la [GNU GPL versión 3 o posterior](LICENSE). Conservá avisos y fechas y señalá tus cambios. La entrega de fuentes no incluye los binarios de terceros descargados por el usuario. Cada dependencia tiene sus propias condiciones. Para redistribuir un binario, revisá todos los componentes incorporados y ofrecé el código fuente correspondiente y los materiales exigibles. La verificación técnica no certifica esa redistribución.
