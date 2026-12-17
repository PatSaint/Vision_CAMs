@echo off
title Seguridad Camaras - Inicio en segundo plano
wscript.exe "%~dp0lanzar_oculto.vbs"
timeout /t 2 /nobreak >nul
start "" "http://localhost:1984/"
