$ErrorActionPreference = 'SilentlyContinue'
$baseDir = 'C:\proyectos\Seguridad_camaras'
Set-Location $baseDir

# 1. Asegurar conexión al NAS (Z:) con reintentos leyendo nas_unc desde config_grabacion.json
$cfgPath = Join-Path $baseDir 'config_grabacion.json'
$nasUnc = $null
if (Test-Path $cfgPath) {
  try {
    $cfgObj = Get-Content $cfgPath -Raw | ConvertFrom-Json
    if ($cfgObj.nas_unc) { $nasUnc = $cfgObj.nas_unc }
  } catch {}
}
if ($nasUnc) {
  for ($i = 0; $i -lt 4; $i++) {
    if (Test-Path 'Z:\') { break }
    Start-Sleep -Seconds 5
    net use Z: $nasUnc /persistent:yes | Out-Null
  }
}

# 2. Iniciar go2rtc.exe en segundo plano con prioridad baja si no está corriendo
$go2rtcRunning = Get-Process -Name 'go2rtc' -ErrorAction SilentlyContinue
if (-not $go2rtcRunning) {
  $p1 = Start-Process -FilePath "$baseDir\go2rtc.exe" -WorkingDirectory $baseDir -WindowStyle Hidden -PassThru
  try { $p1.PriorityClass = 'BelowNormal' } catch {}
  Start-Sleep -Seconds 3
}

# 3. Iniciar grabador.py en segundo plano (sin consola, prioridad baja) si no está corriendo
$grabadorRunning = Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*grabador.py*' }
if (-not $grabadorRunning) {
  $pyw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
  if (-not $pyw) { $pyw = (Get-Command python.exe -ErrorAction SilentlyContinue).Source }
  $p2 = Start-Process -FilePath $pyw -ArgumentList "`"$baseDir\grabador.py`"" -WorkingDirectory $baseDir -WindowStyle Hidden -PassThru
  try { $p2.PriorityClass = 'BelowNormal' } catch {}
}
