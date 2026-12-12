@echo off
rem Sube a Medium la etiqueta de integridad de las carpetas del rig de Synthesis (pide permiso de administrador).
powershell -NoProfile -Command "Start-Process powershell -Verb RunAs -Wait -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File','%~dp0subir_etiqueta_rig.ps1'"
echo Listo. Podes cerrar esta ventana.
pause
