# subpipe web sunucusunu başlatır: http://127.0.0.1:8765
#
# Proje kökünden çalışır (config.local.yaml, .env, work/ göreli yollarla
# okunuyor). Dışarıya Cloudflare Tunnel açar; bkz. README "Web arayüzü".

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$Host.UI.RawUI.WindowTitle = "subpipe sunucu"

# Masaüstü kısayoluna iki kez basılırsa ikinci kopya portu alamayıp çöker;
# onun yerine açık olanı söyle.
$port = if ($env:SUBPIPE_PORT) { [int]$env:SUBPIPE_PORT } else { 8765 }
if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
    Write-Host "subpipe sunucusu zaten çalışıyor (port $port). Bu pencereyi kapatabilirsin." -ForegroundColor Yellow
    return
}

# winget ile kurulan ffmpeg PATH'e ancak yeni oturumda girer; eski bir
# terminalden başlatılsa da bulunsun diye PATH'i kayıt defterinden tazele.
$env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
            [Environment]::GetEnvironmentVariable("Path", "User")
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Error "ffmpeg bulunamadı. Kur: winget install --id Gyan.FFmpeg -e"
}

$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Error ".venv yok. Kur: python -m venv .venv; .\.venv\Scripts\pip install -e .[web]"
}

$env:PYTHONIOENCODING = "utf-8"
& $python -m subpipe.web
