@echo off
rem Doble clic desde el Explorador (no desde una terminal): abre el MO2 del rig con el entorno aislado.
setlocal
call "%~dp0entorno.cmd"
cd /d "%BS_RIG%\mo2"
start "" "%BS_RIG%\mo2\ModOrganizer.exe"
