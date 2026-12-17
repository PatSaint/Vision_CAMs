@echo off
title Detener Seguridad Camaras
echo Deteniendo grabador.py, ffmpeg y go2rtc...
taskkill /F /IM go2rtc.exe >nul 2>&1
taskkill /F /IM ffmpeg.exe >nul 2>&1
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*grabador.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
echo Servicios detenidos.
timeout /t 2 /nobreak >nul
