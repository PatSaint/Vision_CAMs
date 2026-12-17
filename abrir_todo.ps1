$ErrorActionPreference = 'SilentlyContinue'
$baseDir = 'C:\proyectos\Seguridad_camaras'
$url = 'http://localhost:1984/'

$go2rtcRunning = [bool](Get-Process -Name 'go2rtc' -ErrorAction SilentlyContinue)
$grabadorRunning = [bool](Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*grabador.py*' })

if (-not $go2rtcRunning -or -not $grabadorRunning) {
  & "$baseDir\iniciar_background.ps1"
  # Esperar hasta que go2rtc responda (máximo 8 segundos)
  for ($i = 0; $i -lt 16; $i++) {
    try {
      $r = Invoke-WebRequest -Uri 'http://localhost:1984/api' -TimeoutSec 1 -UseBasicParsing
      if ($r.StatusCode -eq 200) { break }
    } catch {}
    Start-Sleep -Milliseconds 500
  }
}

Start-Process $url
