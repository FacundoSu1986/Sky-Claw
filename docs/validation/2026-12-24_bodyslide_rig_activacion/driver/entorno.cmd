@echo off
rem Entorno aislado del rig de Activacion de BodySlide. Lo llaman los otros .cmd de esta carpeta.
rem Cambiar aca si el rig o el laboratorio estan en otra ruta.
if "%BS_RIG%"=="" set "BS_RIG=G:\SkyClaw_Rigs\BodySlide_Rig"
if "%BS_LAB%"=="" set "BS_LAB=G:\Tests_Agentes\claude\bodyslide-rig-activacion"
if "%BS_PERFIL%"=="" set "BS_PERFIL=4C"
if "%BS_EXE%"=="" set "BS_EXE=%BS_RIG%\exe_activacion\SkyClawApp.exe"
set "BS_BODYSLIDE=%BS_RIG%\mo2\mods\BodySlide and Outfit Studio\CalienteTools\BodySlide\BodySlide.exe"

set "SKYCLAW_ISOLATED=1"
set "SKYCLAW_ISOLATED_MACHINE_ID=rig-bodyslide"
set "SKY_CLAW_GUI_NO_BROWSER=1"
set "PYTHONUTF8="
set "PYTHONIOENCODING="

set "HOME=%BS_LAB%\home"
set "USERPROFILE=%BS_LAB%\home"
set "APPDATA=%BS_LAB%\home\AppData\Roaming"
set "LOCALAPPDATA=%BS_LAB%\home\AppData\Local"
set "TEMP=%BS_LAB%\home\AppData\Local\Temp"
set "TMP=%BS_LAB%\home\AppData\Local\Temp"

if not exist "%BS_LAB%\evidencia" mkdir "%BS_LAB%\evidencia"
if not exist "%HOME%\.sky_claw" mkdir "%HOME%\.sky_claw"
if not exist "%APPDATA%" mkdir "%APPDATA%"
if not exist "%TEMP%" mkdir "%TEMP%"
if not exist "%HOME%\AppData\LocalLow" mkdir "%HOME%\AppData\LocalLow"
if not exist "%HOME%\Documents" mkdir "%HOME%\Documents"
if not exist "%HOME%\Desktop" mkdir "%HOME%\Desktop"
if not exist "%HOME%\Downloads" mkdir "%HOME%\Downloads"
