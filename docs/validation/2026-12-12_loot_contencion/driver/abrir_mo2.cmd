@echo off
rem Abre el MO2 del lab con el entorno AISLADO (MO2 y el worker que lanza lo heredan).
rem Lanzar con:  powershell -NoProfile -Command "Invoke-CimMethod Win32_Process -MethodName Create -Arguments @{CommandLine='cmd /c \"%~f0\"'}"
rem (via WMI, para que MO2 quede fuera de cualquier Job de la terminal: F-02).
setlocal
if "%LOOT_RIG_LAB%"=="" set "LOOT_RIG_LAB=G:\Tests_Agentes\Claude\loot_contencion"
set "SKYCLAW_ISOLATED=1"
set "HOME=%LOOT_RIG_LAB%\home"
set "USERPROFILE=%LOOT_RIG_LAB%\home"
set "APPDATA=%LOOT_RIG_LAB%\appdata"
set "LOCALAPPDATA=%LOOT_RIG_LAB%\localappdata"
set "TEMP=%LOOT_RIG_LAB%\tmp"
set "TMP=%LOOT_RIG_LAB%\tmp"
set "PYTHONUTF8="
set "PYTHONIOENCODING="
set "LOOT_EXE=G:\Tools\LOOT\LOOT.exe"
set "SKYRIM_PATH=G:\SkyClaw_R0_Rig_G\skyrim"
set "MO2_PATH=%LOOT_RIG_LAB%\mo2"
set "MO2_PROFILE=R0_Descartable"
cd /d "%LOOT_RIG_LAB%\mo2"
"%LOOT_RIG_LAB%\mo2\ModOrganizer.exe" >> "%LOOT_RIG_LAB%\logs\mo2_stdout.log" 2>&1
