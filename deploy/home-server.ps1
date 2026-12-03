# Runs HomeFlix on this PC and puts it online through a free Cloudflare quick tunnel.
# Set up once with deploy\setup-home-server.ps1 (steps in deploy\HOME-SERVER.md).
#
#   home-server.ps1          Start HomeFlix if it isn't running and show the public link.
#   home-server.ps1 -Watch   Keep HomeFlix and the tunnel running; restart either one if it stops.
#                            The "HomeFlix server" scheduled task runs this, hidden, at sign-in.
#   home-server.ps1 -Stop    Stop HomeFlix and the tunnel.

param([switch]$Watch, [switch]$Stop)

$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$python = Join-Path $root '.venv\Scripts\python.exe'
$logs = Join-Path $root 'logs'
$urlFile = Join-Path $root 'tunnel-url.txt'
$tunnelLog = Join-Path $logs 'tunnel.log'
$port = 5000
$local = "http://127.0.0.1:$port"
$taskName = 'HomeFlix server'

function Test-Url($url, $seconds = 10) {
    try { (Invoke-WebRequest "$url/login" -UseBasicParsing -TimeoutSec $seconds).StatusCode -eq 200 } catch { $false }
}

function Find-Cloudflared {
    $cmd = Get-Command cloudflared -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($path in @("${env:ProgramFiles(x86)}\cloudflared\cloudflared.exe",
                        "$env:ProgramFiles\cloudflared\cloudflared.exe",
                        "$env:LOCALAPPDATA\Microsoft\WinGet\Links\cloudflared.exe")) {
        if (Test-Path $path) { return $path }
    }
    throw 'cloudflared is not installed. Run deploy\setup-home-server.ps1 first.'
}

function Get-ServerProcess {
    Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
        Where-Object { $_.CommandLine -like '*waitress*media_server:app*' }
}

function Get-TunnelProcess {
    Get-CimInstance Win32_Process -Filter "Name = 'cloudflared.exe'" |
        Where-Object { $_.CommandLine -like "*--url $local*" }
}

function Start-HomeFlix {
    if (Test-Url $local 5) { return }
    Get-ServerProcess | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

    # A local SQLite database needs this PC to fetch new titles itself. With Postgres (Neon)
    # the Vercel cron job already does it once a day.
    $envFile = Join-Path $root '.env'
    $usesPostgres = (Test-Path $envFile) -and (Select-String -Path $envFile -Pattern '^\s*DATABASE_URL\s*=\s*postgres' -Quiet)
    $env:SYNC_IN_APP = if ($usesPostgres) { '0' } else { '1' }

    Start-Process $python -WorkingDirectory $root -WindowStyle Hidden `
        -ArgumentList '-m', 'waitress', "--listen=127.0.0.1:$port", '--threads=8', 'media_server:app' `
        -RedirectStandardOutput (Join-Path $logs 'server.log') -RedirectStandardError (Join-Path $logs 'server-error.log')

    for ($i = 0; $i -lt 90 -and -not (Test-Url $local 5); $i++) { Start-Sleep -Seconds 2 }
    if (-not (Test-Url $local 5)) { throw "HomeFlix didn't start. Details: $logs\server-error.log" }
}

function Start-Tunnel {
    if ((Get-TunnelProcess) -and (Test-Path $urlFile)) {
        $url = (Get-Content $urlFile -TotalCount 1).Trim()
        if (Test-Url $url 15) { return $url }
    }
    Get-TunnelProcess | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Remove-Item $tunnelLog, $urlFile -ErrorAction SilentlyContinue

    $cloudflared = Find-Cloudflared
    Start-Process $cloudflared -WindowStyle Hidden `
        -ArgumentList 'tunnel', '--no-autoupdate', '--url', $local, '--logfile', "`"$tunnelLog`""

    $url = $null
    for ($i = 0; $i -lt 60 -and -not $url; $i++) {
        Start-Sleep -Seconds 1
        if (Test-Path $tunnelLog) {
            $match = Select-String -Path $tunnelLog -Pattern 'https://[a-z0-9-]+\.trycloudflare\.com' | Select-Object -First 1
            if ($match) { $url = $match.Matches[0].Value }
        }
    }
    if (-not $url) { throw "The tunnel didn't give a link within a minute. Details: $tunnelLog" }
    Set-Content -Path $urlFile -Value $url -Encoding ascii
    # A new link takes a few seconds before Cloudflare answers on it
    for ($i = 0; $i -lt 20 -and -not (Test-Url $url); $i++) { Start-Sleep -Seconds 2 }
    return $url
}

New-Item -ItemType Directory -Force $logs | Out-Null

if ($Stop) {
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    Get-TunnelProcess | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Get-ServerProcess | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Remove-Item $urlFile -ErrorAction SilentlyContinue
    Write-Host 'HomeFlix is stopped. It starts again at the next sign-in, or with "Start HomeFlix server.bat".'
    exit 0
}

if ($Watch) {
    while ($true) {
        try {
            Start-HomeFlix
            $null = Start-Tunnel
        } catch {
            Add-Content -Path (Join-Path $logs 'watch.log') -Value "$(Get-Date -Format s) $($_.Exception.Message)"
        }
        Start-Sleep -Seconds 60
    }
}

# Shown to a person: let the scheduled task do the work when it exists, so only one copy runs
if (-not (Test-Path $python)) {
    Write-Host 'HomeFlix is not set up on this PC yet. Run deploy\setup-home-server.ps1 first.' -ForegroundColor Yellow
    exit 1
}
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($task -and $task.State -ne 'Running') { Start-ScheduledTask -TaskName $taskName }

if ($task) {
    Write-Host 'Waiting for HomeFlix and its link (up to 3 minutes)...'
    $url = $null
    for ($i = 0; $i -lt 90 -and -not $url; $i++) {
        if ((Test-Path $urlFile) -and (Get-Item $urlFile).Length -gt 0) {
            $candidate = (Get-Content $urlFile -TotalCount 1).Trim()
            if (Test-Url $candidate 10) { $url = $candidate }
        }
        if (-not $url) { Start-Sleep -Seconds 2 }
    }
    if (-not $url) {
        Write-Host "No link yet. Details: $logs (watch.log, server-error.log, tunnel.log)" -ForegroundColor Yellow
        exit 1
    }
} else {
    Start-HomeFlix
    $url = Start-Tunnel
}

Write-Host "HomeFlix is online: $url" -ForegroundColor Green
Write-Host "Saved in $urlFile. The link changes when this PC restarts."
