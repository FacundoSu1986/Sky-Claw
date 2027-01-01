# Preparar WB315 por consola

> **Audiencia:** desarrollo y usuarios avanzados.
>
> **Estado:** Parcial. El recorrido por consola tiene [evidencia en Windows](../validation/2026-12-29_nexus_loot_wb315.md) de una versión anterior.
>
> **Fuentes canónicas:** `scripts/wb315_panel.py`, `sky_claw/local/mo2/wb315_inicio.py` y `auxiliares/wb315/compilar.py`.

Para el uso habitual seguí la [guía del asistente](wb315.md), que no necesita estos comandos. Sirven para desarrollo, para usar listas de LOOT que ya tenés o para preparar una copia sin la ventana. Armá primero la copia como explica [esa guía](wb315.md#armar-la-copia).

## Qué se comprueba en la copia

- MO2 original 2.5.2 con `portable.txt`, su propio `ModOrganizer.ini`, `mods`, `profiles`, `plugins` y `overwrite` vacío. Sus rutas no pueden salir de la copia. Por consola tampoco puede traer otro puente de Sky-Claw. El asistente aparta el que haya venido con tus carpetas.
- Un perfil con **INI locales** y `bEnableFileSelection=1` bajo `[Launcher]` en su `Skyrim.ini`. Si esa opción falta, MO2 puede cambiar el archivo durante el ordenamiento. Se detecta sin corregirla automáticamente.
- Ningún Bashed Patch previo ni datos propios de Wrye Bash, como `BashTags`, en los mods activos.
- Los diez primarios de esta edición y las tablas en inglés, sueltas o en BSA conocidos. Revisá [el detalle de plugins, Skyrim.ccc y tablas](../../auxiliares/wb315_lectura/README.md). El límite del puente es de 2.048 rutas relevantes en ocho lotes. No es una cantidad de mods.
- Los puertos locales 8080 y 8765 libres. Los directorios de usuario separados reducen la interferencia. No aíslan por completo a Windows ni a complementos de terceros.

## Compilar una vez

Necesitás Git y CPython 3.11.9 x64 con pip. Usá una copia Git limpia del proyecto con sus etiquetas, que incluya `scripts/wb315_panel.py` y las dos recetas en `auxiliares`. Los binarios de una versión anterior tienen otro contrato. Si falta el runtime de Visual C++, usá [el instalador oficial de Microsoft](https://learn.microsoft.com/es-es/cpp/windows/latest-supported-vc-redist?view=msvc-170). No copies DLL de otro equipo.

Abrí PowerShell en la raíz del repositorio. Ajustá la unidad del ejemplo. La carpeta de compilación debe ser nueva, fuera de la copia del juego y del repositorio. Conservá las fuentes y mantené el ejecutable en la misma ruta después de instalar el puente.

```powershell
$base = "D:\WB\Local"
if (Test-Path -LiteralPath $base) { throw "Elegí una carpeta de compilación nueva." }
$env:TEMP = $env:TMP = (New-Item -ItemType Directory -Path "$base\temporal" -Force).FullName
$env:PYINSTALLER_CONFIG_DIR = "$base\cache"
$env:SKYCLAW_ISOLATED = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"
py -3.11 -I -B -X utf8 .\auxiliares\wb315\compilar.py --lectura --descargar --pypi --destino "$base\aux"
if ($LASTEXITCODE -ne 0) { throw "Falló la compilación del auxiliar." }
py -3.11 -B -X utf8 .\scripts\build_controlado.py --profile base --build-dir "$base\compilar" --out-dir "$base\informe" --dist-dir "$base\dist"
if ($LASTEXITCODE -ne 0) { throw "Falló la compilación de Sky-Claw." }
py -3.11 -B -X utf8 .\scripts\build_controlado.py --profile base --prepare-venv "$base\panel"
if ($LASTEXITCODE -ne 0) { throw "Falló la preparación del entorno del Panel." }
```

La [receta de lectura 315.0.63.1](../../auxiliares/wb315_lectura/README.md) comprueba la fuente oficial y las dependencias. Conservá la carpeta completa del auxiliar, incluidas `_internal` y `sources`. El asistente verifica sus 327 archivos. Si la receta termina con el código 3, compiló un resultado distinto de los que admite Sky-Claw. Lo más probable es que ese Python 3.11.9 no sea el de python.org. La [edición base](../../auxiliares/wb315/README.md) sin `--lectura` sirve para un contrato anterior.

## Preparar y abrir por consola

Abrí **dos consolas de PowerShell en el repositorio**. Pegá este bloque en ambas con tus rutas y el nombre exacto de tu perfil. El último comando de compilación prepara un entorno persistente en `panel`. La carpeta `compilar` es temporal y desaparece al terminar el build.

```powershell
$base = "D:\WB\Local"
$py = "$base\panel\Scripts\python.exe"
$opciones = @(
    "--copia", "D:\WB\Copia",
    "--perfil", "Mi perfil",
    "--sky-claw", "$base\dist\SkyClawApp.exe",
    "--auxiliar", "$base\aux\build\dist\SkyClawWB315LL"
)
```

**Primera consola.** Sólo la primera vez, con todo cerrado, ejecutá la preparación. Al confirmar autorizás instalar el plugin de Sky-Claw en la copia de MO2. Sus ejecutables originales se conservan. El asistente crea `WB315` en la raíz de la copia, con estado, registros y temporales propios. Pide las listas oficiales de LOOT para la rama de la versión comprobada. No descarga mods.

```powershell
& $py -B -X utf8 -m scripts.wb315_panel preparar @opciones --confirmo-copia --descargar-listas
if ($LASTEXITCODE -ne 0) { throw "Conservá los registros de preparación y revisá el mensaje." }
```

Si ya tenés las listas de Sky-Claw, podés reemplazar `--descargar-listas` por `--listas "D:\WB\Listas"`. Esa carpeta debe contener `games\Skyrim Special Edition\masterlist.yaml` y `prelude\prelude.yaml` con sus respectivos archivos `.skyclaw-source`. No inventes ni edites esos registros. La fecha se conserva y una copia antigua puede quedar desactualizada.

En la misma consola abrí el Panel y dejá el comando en marcha. Aparece en tu navegador de siempre.

```powershell
& $py -B -X utf8 -m scripts.wb315_panel panel @opciones
```

**Segunda consola.** Cuando veas el Panel, abrí el organizador de esa misma copia y esperá a que cargue el perfil.

```powershell
& $py -B -X utf8 -m scripts.wb315_panel mo2 @opciones
```

En aperturas posteriores de una copia preparada, repetí sólo los comandos `panel` y `mo2` con los mismos argumentos. Cada uno comprueba la identidad de la sesión. Conservá los registros de toda operación pendiente y resolvela antes de volver a ejecutar herramientas.

Los Ajustes que cambies en el Panel de la copia valen hasta cerrarlo. Si desde ahí instalás una herramienta, cambia la configuración que acredita el comprobante y estos comandos rechazan la apertura. En ese caso, abrí la copia una vez con el asistente de ese mismo `SkyClawApp.exe`.

## Completar una activación interrumpida

Si la activación ya se confirmó en el registro de operaciones pero se interrumpió el guardado del recibo, cerrá normalmente el Panel y MO2. Desde el repositorio, con las mismas opciones, podés pedir esta comprobación.

```powershell
& $py -B -X utf8 -m scripts.wb315_panel reconciliar @opciones
```

Sólo completa el recibo de una operación cerrada y coherente. No activa el mod, no retira reservas y no sustituye archivos de MO2. Si la comprobación falla, frená y conservá la copia para revisión. Si termina bien, reabrí y comprobá de nuevo desde el Panel.
