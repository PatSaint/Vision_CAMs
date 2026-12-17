# Ejecutar como Administrador UNA sola vez para registrar la tarea de sistema
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
  Write-Host "ERROR: Debes hacer clic derecho -> Ejecutar como Administrador." -ForegroundColor Red
  pause
  exit 1
}

$taskName = 'Seguridad_Camaras_Boot'
$scriptPath = 'C:\proyectos\Seguridad_camaras\iniciar_background.ps1'

# Eliminar versión previa si existía
Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue

$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$scriptPath`""

# Trigger 1: Al iniciar el sistema (antes del PIN, con 30s de espera para Wi-Fi)
$tBoot = New-ScheduledTaskTrigger -AtStartup
$tBoot.Delay = 'PT30S'

# Trigger 2: Al iniciar sesión del usuario
$tLogon = New-ScheduledTaskTrigger -AtLogOn

# Trigger 3: Watchdog cada 15 min (si algún proceso cayó, lo vuelve a levantar; si corren, no hace nada)
$tWatchdog = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 15)

# Configuración clave para laptop: permitir en batería y no detener si se corta la luz
$settings = New-ScheduledTaskSettingsSet `
  -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries `
  -StartWhenAvailable `
  -ExecutionTimeLimit (New-TimeSpan -Hours 0) `
  -MultipleInstances IgnoreNew

Write-Host ""
Write-Host "Registrando tarea '$taskName' para usuario $env:USERDOMAIN\$env:USERNAME..." -ForegroundColor Cyan
Write-Host "Se te pedira tu contraseña de Windows (necesaria para acceder a Z:\ antes de iniciar sesion)." -ForegroundColor Yellow

$cred = Get-Credential -UserName "$env:USERDOMAIN\$env:USERNAME" -Message "Ingresa tu contraseña de Windows para ejecutar Seguridad_Camaras al arrancar (incluso sin iniciar sesion)"

Register-ScheduledTask `
  -TaskName $taskName `
  -Action $action `
  -Trigger @($tBoot, $tLogon, $tWatchdog) `
  -Settings $settings `
  -User $cred.UserName `
  -Password $cred.GetNetworkCredential().Password `
  -RunLevel Highest `
  -Description "Inicia go2rtc y grabador.py en segundo plano al encender la laptop (incluso sin iniciar sesion) y vigila cada 15 min."

Write-Host ""
Write-Host "LISTO! Tarea '$taskName' instalada correctamente." -ForegroundColor Green
Get-ScheduledTask -TaskName $taskName | Select-Object TaskName, State | Format-Table -AutoSize
pause
