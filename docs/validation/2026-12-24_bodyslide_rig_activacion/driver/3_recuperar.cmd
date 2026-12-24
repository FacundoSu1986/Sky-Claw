@echo off
rem Caso AC-5, con Sky-Claw, MO2 y BodySlide cerrados. Doble clic: los dos pasos tienen que dar codigo 0.
setlocal
call "%~dp0entorno.cmd"
cd /d "%BS_LAB%"
tasklist | findstr /i "ModOrganizer.exe BodySlide.exe OutfitStudio.exe SkyClawApp.exe"
if not errorlevel 1 (
  echo Hay un programa de la lista de arriba abierto. Cerralo y volve a intentar. No se cambio nada.
  pause
  exit /b 1
)
start "" /wait "%BS_EXE%" --mode vfs-quarantine --mo2-root "%BS_RIG%\mo2" --vfs-quarantine-action release --vfs-evidence "Rig AC-5: tasklist sin MO2, BodySlide, OutfitStudio ni SkyClawApp"
echo Paso 1 de 2, liberar MO2. Codigo de salida: %errorlevel%
start "" /wait "%BS_EXE%" --mode bodyslide-recovery --bodyslide-recovery-action confirm-terminal --bodyslide-exe "%BS_BODYSLIDE%" --bodyslide-evidence "Rig AC-5: tasklist sin MO2, BodySlide, OutfitStudio ni SkyClawApp"
echo Paso 2 de 2, confirmar BodySlide. Codigo de salida: %errorlevel%
pause
