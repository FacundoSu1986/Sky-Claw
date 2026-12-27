# Reconstrucción del auxiliar para listas niveladas de Wrye Bash

Versión de las fuentes **315.0.61.2**, 26 de diciembre de 2026. Paquete de código para reconstrucción local. No instalar en una copia admitida por otra versión de Sky-Claw. Un cambio de contenido exige inventario nuevo, revisión del controlador y prueba funcional de esa edición.

## Alcance y licencia

Esta adaptación independiente usa [Wrye Bash v315](https://github.com/wrye-bash/wrye-bash/tree/9b3e1c57a28f60580a6f15a7c0f5650a91781c89), © 2005–2009 Wrye y © 2010–2026 Wrye Bash Team. Conserva sus avisos y los de los componentes externos. Se entrega bajo GNU GPL versión 3 o posterior, sin garantía. Consultá [LICENSE.md](LICENSE.md), [avisos de terceros](Mopy/LICENSE-THIRD-PARTY), [cambios y fechas](CHANGELOG.md) e [inventario](source-inventory.json). Los avisos originales también describen componentes usados por la aplicación gráfica completa. Su presencia en un aviso no significa que este ZIP los contenga.

El archivo sólo incluye fuentes. Los paquetes de Python que descarga pip para la compilación tienen avisos y licencias propios. No se autoriza en este documento una redistribución indiscriminada de las dependencias. Si ofrecés un binario, revisá los componentes que realmente incorpora y entregá sus fuentes correspondientes, avisos y mecanismos de modificación en las condiciones que correspondan. Conservá esta versión del código, sus instrucciones y cualquier cambio que hagas. El resultado de una comprobación automática no es una certificación legal.

## Requisitos de la receta probada

- Windows x64 con [CPython 3.11.9 x64](https://www.python.org/downloads/release/python-3119/) y su pip. Usá [Microsoft Visual C++ Redistributable x64](https://learn.microsoft.com/es-es/cpp/windows/latest-supported-vc-redist?view=msvc-170) desde el canal oficial si lo necesitás. La receta presupone que el sistema administra esas bibliotecas.
- Partí de una carpeta local vacía, sin enlaces y con espacio para compilar. Guardá ahí el ZIP y una copia del verificador obtenida de una fuente de confianza. Verificá por separado sus huellas publicadas antes de ejecutar código. También podés usar `Get-FileHash -Algorithm SHA256` y revisar las fuentes manualmente antes de empezar.
- El ZIP debe extraerse sin normalizar saltos de línea. No uses un checkout que transforme el código de Wrye Bash. El controlador comprueba la huella exacta del módulo de fusión.
- No se requiere un juego, MO2, LOOT, Wrye Bash instalado, wxPython ni el submódulo de recursos de prueba. Compilar el auxiliar y ejecutar su ayuda no producen un Bashed Patch.

## Pasos de compilación

Ejecutá estos comandos en PowerShell desde la carpeta de trabajo. La huella del ZIP se proporciona aparte. Comprobá el código de salida de cada comando antes de seguir. Las carpetas `src`, `env` y `out` deben estar libres.

```powershell
$hash = Read-Host 'SHA-256 del ZIP, obtenido del publicador'
py -3.11 -I -B -X utf8 verify_wb315.py SkyClawWB315LL-315.0.61.2-gpl-sources.zip --expected-sha256 $hash --extract-to src
if ($LASTEXITCODE -ne 0) { throw 'Falló la verificación' }
py -3.11 -I -B -m venv --without-pip env
if ($LASTEXITCODE -ne 0) { throw 'Falló la creación del entorno' }
py -3.11 -I -B -m pip --python .\env\Scripts\python.exe --no-cache-dir --disable-pip-version-check --isolated install --only-binary=:all: --no-compile --require-hashes -r src\requirements-wb315.lock
if ($LASTEXITCODE -ne 0) { throw 'Falló la instalación' }
.\env\Scripts\python.exe -I -B -X utf8 src\rebuild_wb315.py --output out
if ($LASTEXITCODE -ne 0) { throw 'Consultá out\build.log' }
```

Para una instalación sin red, agregá `--no-index --find-links .\wheels` al comando de instalación. Ese directorio debe contener las 21 ruedas de la lista con los hashes correctos. Esta es la modalidad del ensayo local.

La carpeta completa es `out/dist/SkyClawWB315LL/`. El ejecutable necesita `_internal/` y el controlador usa `sources/Mopy/`. Conservá el árbol entero. La verificación comprueba los recursos PE, el inventario y la respuesta real de `--help` con `--run-root`. El campo de protocolo `sidecar_version` vale `wb315-ll-profile/1` y la edición de la copia es `wb315-perfiles-v2`. Son identificadores distintos de la versión del archivo. No existe una opción `--version`.

La comparación de la reconstrucción debe usar `out/verification.json`. No se garantiza identidad binaria entre entornos. La verificación incluida comprueba la entrada original. Para estudiar o modificar estos programas podés trabajar en otra copia de las fuentes y actualizar el inventario o usar directamente la especificación de PyInstaller. Conservá los avisos e identificá tus modificaciones. Las restricciones de admisión de otra aplicación siguen siendo independientes.

El auxiliar sólo prepara listas niveladas. La receta usa el lector XML de la biblioteca estándar para los manifiestos de Windows. No incluye lxml ni un instalador FOMOD. Hay 21 paquetes fijados en el entorno de compilación.
