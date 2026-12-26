@echo off
rem Caso AC-5, con Sky-Claw, MO2 y BodySlide del rig cerrados. Doble clic: los dos pasos tienen que dar codigo 0.
setlocal
call "%~dp0entorno.cmd"
cd /d "%BS_LAB%"
rem Mira la ruta del ejecutable, no el nombre: el MO2 de todos los dias o el Sky-Claw de otro agente no cuentan.
powershell -NoProfile -Command "$ErrorActionPreference = 'Stop'; $p = @(Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and ($_.ExecutablePath.StartsWith($env:BS_RIG + '\', 'OrdinalIgnoreCase') -or $_.ExecutablePath -eq $env:BS_EXE) }); $p | ForEach-Object { '  ' + $_.Name + '  pid ' + $_.ProcessId }; exit [int]($p.Count -gt 0)"
if errorlevel 1 (
  echo Hay un programa del rig abierto: es el de la lista de arriba. Cerralo y volve a intentar. No se cambio nada.
  pause
  exit /b 1
)
start "" /wait "%BS_EXE%" --mode vfs-quarantine --mo2-root "%BS_RIG%\mo2" --vfs-quarantine-action release --vfs-evidence "Rig AC-5: ningun proceso abierto desde la carpeta del rig"
echo Paso 1 de 2, liberar MO2. Codigo de salida: %errorlevel%
start "" /wait "%BS_EXE%" --mode bodyslide-recovery --bodyslide-recovery-action confirm-terminal --bodyslide-exe "%BS_BODYSLIDE%" --bodyslide-evidence "Rig AC-5: ningun proceso abierto desde la carpeta del rig"
echo Paso 2 de 2, confirmar BodySlide. Codigo de salida: %errorlevel%
pause
