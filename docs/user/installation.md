# Instalación

> **Audiencia:** usuarios y desarrolladores que preparan Sky-Claw en Windows.
>
> **Estado:** Implementado para ejecución desde fuente; Parcial para entrega
> empaquetada.
>
> **Fuentes canónicas:** `pyproject.toml`, `build.bat`, `sky_claw.spec` y
> `.github/workflows/ci.yml`.
>
> **Última verificación:** 2026-07-25 sobre `origin/main` `c6ab35e`.

## Requisitos

- Windows 10/11 para el flujo completo MO2/USVFS.
- Python 3.11 o 3.12, las versiones ejecutadas por CI.
- Mod Organizer 2 y Skyrim Special Edition/Anniversary Edition.
- Las herramientas que vaya a usar el ritual: LOOT, SSEEdit u otras.
- Para el ritual de Synthesis: el **.NET 10 SDK x64**, con el instalador oficial (deja `dotnet`
  en el `PATH`). No alcanza con el runtime: la Fase 1 compila los patchers. Sky-Claw descarta
  el `dotnet` de `Program Files (x86)\dotnet`, pero no detecta un `dotnet` x86 instalado en otra
  ruta: no lo deje en el `PATH`. Ver [ADR 0019](../adr/0019-synthesis-two-phase-usvfs.md) §2.4.
- Además, los **runtimes .NET x64** para los que se compilaron los patchers que elija: .NET no
  salta de versión principal por defecto, así que un patcher `net8.0` necesita el runtime .NET 8
  aunque esté instalado el SDK 10 (el SDK 10 ya trae el runtime 10).

## Entorno desde fuente

Desde la raíz del repositorio:

```powershell
uv sync --locked --extra dev
.\.venv\Scripts\python.exe -m sky_claw --mode gui
```

`build.bat` también crea y usa `.venv`, instala dependencias, ejecuta pytest y
construye `dist\SkyClawApp.exe`. No es un instalador de release firmado.

El `.exe` lleva su propio SQLite, sin la falla «WAL-reset» (SQLite 3.51.2 o anterior; muy rara, puede
dañar una base). Desde fuente se usa el de su Python. Para ver qué versión es:

```powershell
.\.venv\Scripts\python.exe -c "import sqlite3; print(sqlite3.sqlite_version)"
```

Si muestra 3.51.3 o superior, no hay nada que hacer. Si muestra una anterior (el Python 3.11.9 de
python.org la trae, y el de `uv` también hasta mayo de 2026), con Sky-Claw cerrado:

```powershell
pip install --upgrade uv
uv python install --reinstall 3.11.15
uv sync --locked --extra dev --python 3.11.15
```

Si instaló `uv` con su propio instalador y no con `pip`, la primera línea es `uv self update`. No la
saltee: un `uv` viejo reinstala el mismo Python con la falla y no avisa. Al terminar, repita la
comprobación.

## Configuración inicial

El asistente comprobado está en:

```powershell
.\.venv\Scripts\python.exe local_scripts\scripts\first_run.py
```

Revisar la [configuración](configuration.md) antes del primer arranque.

## Bridge MO2/USVFS

La instalación productiva del bridge exige Windows y el ejecutable congelado:

```powershell
.\dist\SkyClawApp.exe --mode install-vfs-bridge --mo2-root "D:\MO2Portable"
```

El modo de desarrollo con `SKYCLAW_ALLOW_DEV_WORKER=1` es una vía de prueba; un
`python.exe` de venv puede ser rechazado por USVFS. Reiniciar MO2 después de
instalar un plugin nuevo y ejecutar el
[smoke del rig real](../operations/real_rig_validation.md).

## Verificación mínima

- La GUI o CLI arranca sin exponer secretos.
- `~/.sky_claw/config.toml` existe y no contiene claves sensibles.
- `ModOrganizer.exe` y el directorio `Data` existen en las rutas elegidas.
- La instalación del bridge y el canary VFS se validan antes de ejecutar LOOT.
