@echo off
rem Abre el trazador de procesos ELEVADO. Windows pide permiso (UAC): aceptalo vos.
rem Deja la ventana azul abierta; se cierra sola al final de la prueba.
set "AQUI=%~dp0"
set "PAQ=%AQUI%.."
powershell -NoProfile -Command "Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File','%AQUI%traza_procesos.ps1','-Salida','%PAQ%\trace\procesos.jsonl','-Detener','%PAQ%\trace\DETENER'"
