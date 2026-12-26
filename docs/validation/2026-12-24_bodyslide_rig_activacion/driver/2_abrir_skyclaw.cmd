@echo off
rem Doble clic desde el Explorador, con MO2 ya abierto. Despues abrir http://localhost:8080 en el navegador.
setlocal
call "%~dp0entorno.cmd"
cd /d "%BS_LAB%"
start "" "%BS_EXE%" --mode gui --mo2-root "%BS_RIG%\mo2" --profile "%BS_PERFIL%"
