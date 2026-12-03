# One-time setup that turns this PC into the HomeFlix server (steps in deploy\HOME-SERVER.md).
# Run it from the HomeFlix folder on the server PC:
#   powershell -ExecutionPolicy Bypass -File .\deploy\setup-home-server.ps1
# Running it again is safe: it only adds what is missing and updates the Python packages.
#
#   -NoSleep   Also stop this PC from going to sleep while plugged in, so HomeFlix stays online.

param([switch]$NoSleep)

$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$venvPython = Join-Path $root '.venv\Scripts\python.exe'
$taskName = 'HomeFlix server'

function Step($text) { Write-Host "`n== $text" -ForegroundColor Cyan }

function Find-Python {
    # The "python" in WindowsApps only opens the Microsoft Store, so it doesn't count
    foreach ($version in '3.13', '3.12', '3.11') {
        $exe = & py "-$version" -c 'import sys; print(sys.executable)' 2>$null
        if ($LASTEXITCODE -eq 0 -and $exe) { return $exe.Trim() }
    }
    foreach ($path in "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
                      "$env:ProgramFiles\Python313\python.exe") {
        if (Test-Path $path) { return $path }
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notlike '*WindowsApps*') { return $cmd.Source }
    return $null
}

if (-not (Test-Path (Join-Path $root 'media_server.py'))) {
    throw "This script must stay in the deploy folder of HomeFlix (media_server.py not found in $root)."
}

Step 'Python'
$python = Find-Python
if (-not $python) {
    Write-Host 'Installing Python 3.13 with winget (answer its questions if it asks)...'
    winget install -e --id Python.Python.3.13 --scope user
    $python = Find-Python
    if (-not $python) { throw 'Python was not found after installing. Close this window, open a new one and run the script again.' }
}
Write-Host "Using $python"

Step 'HomeFlix packages'
if (-not (Test-Path $venvPython)) { & $python -m venv (Join-Path $root '.venv') }
& $venvPython -m pip install --upgrade pip --quiet
# waitress is the web server on Windows (gunicorn, used on Linux hosts, doesn't run on Windows)
& $venvPython -m pip install -r (Join-Path $root 'requirements.txt') waitress --quiet
if ($LASTEXITCODE -ne 0) { throw 'Installing the Python packages failed (see the messages above).' }

Step 'Cloudflare tunnel (cloudflared)'
$haveCloudflared = (Get-Command cloudflared -ErrorAction SilentlyContinue) -or
    (Test-Path "${env:ProgramFiles(x86)}\cloudflared\cloudflared.exe") -or
    (Test-Path "$env:ProgramFiles\cloudflared\cloudflared.exe") -or
    (Test-Path "$env:LOCALAPPDATA\Microsoft\WinGet\Links\cloudflared.exe")
if (-not $haveCloudflared) {
    Write-Host 'Installing cloudflared with winget (answer its questions if it asks)...'
    winget install -e --id Cloudflare.cloudflared
} else {
    Write-Host 'Already installed.'
}

Step 'Settings file (.env)'
if (-not (Test-Path (Join-Path $root '.env'))) {
    Write-Host "No .env in $root." -ForegroundColor Yellow
    Write-Host 'Copy the .env file from your main PC into this folder (USB stick or similar; it holds your keys,'
    Write-Host 'so never send it by chat or e-mail), then run this script again.'
    exit 1
}
Write-Host 'Found.'

Step 'Start at sign-in'
$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$PSScriptRoot\home-server.ps1`" -Watch"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
# No time limit (the default stops tasks after 3 days); keep running on battery
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings `
    -Description 'Runs HomeFlix and its Cloudflare link (deploy\home-server.ps1 -Watch)' -Force | Out-Null
Write-Host "Scheduled task '$taskName' starts HomeFlix every time you sign in to Windows."

if ($NoSleep) {
    Step 'Sleep'
    powercfg /change standby-timeout-ac 0
    powercfg /change hibernate-timeout-ac 0
    Write-Host 'This PC no longer sleeps while plugged in. The screen can still turn off.'
}

Step 'Starting HomeFlix'
& (Join-Path $PSScriptRoot 'home-server.ps1')
