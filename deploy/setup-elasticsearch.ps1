param([switch]$StartFunnel)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$envPath = Join-Path $repoRoot '.env'
$composeFiles = @(
    '-f', (Join-Path $repoRoot 'docker-compose.yml'),
    '-f', (Join-Path $PSScriptRoot 'docker-compose.elasticsearch.yml')
)

if (-not (Test-Path $envPath)) {
    throw 'Create .env from .env.example before setting up Elasticsearch.'
}

$envLines = [System.Collections.Generic.List[string]]::new()
foreach ($line in [System.IO.File]::ReadAllLines($envPath)) {
    $envLines.Add($line)
}

function Get-DotEnvValue([string]$name) {
    $pattern = '^\s*' + [regex]::Escape($name) + '\s*=(.*)$'
    foreach ($line in $envLines) {
        if ($line -match $pattern) {
            return $Matches[1].Trim().Trim('"').Trim("'")
        }
    }
    return ''
}

function Set-DotEnvValue([string]$name, [string]$value) {
    $pattern = '^\s*' + [regex]::Escape($name) + '\s*='
    $found = $false
    for ($i = 0; $i -lt $envLines.Count; $i++) {
        if ($envLines[$i] -match $pattern) {
            if (-not $found) {
                $envLines[$i] = "$name=$value"
                $found = $true
            } else {
                $envLines.RemoveAt($i)
                $i--
            }
        }
    }
    if (-not $found) {
        $envLines.Add("$name=$value")
    }
    [System.IO.File]::WriteAllLines($envPath, $envLines, [System.Text.UTF8Encoding]::new($false))
}

function Invoke-DockerCompose([string[]]$Arguments) {
    & docker compose @composeFiles @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Docker Compose failed with exit code $LASTEXITCODE."
    }
}

if ($StartFunnel) {
    $tailscale = Get-Command tailscale -ErrorAction SilentlyContinue
    if (-not $tailscale) {
        throw 'Install Tailscale and sign in before starting the Funnel.'
    }
    $tailnetJson = tailscale status --json
    if ($LASTEXITCODE -ne 0) {
        throw 'Sign in to Tailscale first, then rerun this script with -StartFunnel.'
    }
    $tailnet = $tailnetJson | ConvertFrom-Json
    if ($tailnet.BackendState -ne 'Running' -or -not $tailnet.Self.DNSName) {
        throw 'Sign in to Tailscale first, then rerun this script with -StartFunnel.'
    }

    $health = docker inspect --format '{{.State.Health.Status}}' homeflix-elasticsearch
    if ($LASTEXITCODE -ne 0 -or $health.Trim() -ne 'healthy') {
        throw 'Start the local Elasticsearch setup before enabling the Funnel.'
    }
    tailscale funnel --bg --https=443 http://127.0.0.1:9200
    if ($LASTEXITCODE -ne 0) {
        throw 'Tailscale Funnel could not start. Check that Funnel is enabled in the Tailscale admin policy.'
    }
    $hostname = $tailnet.Self.DNSName.TrimEnd('.')
    Write-Host "Set ELASTICSEARCH_URL=https://$hostname in Vercel."
    Write-Host 'Copy ELASTICSEARCH_API_KEY from .env into Vercel project settings; do not commit or share it.'
    return
}

Push-Location $repoRoot
try {
    $bootstrapPassword = Get-DotEnvValue 'ELASTICSEARCH_BOOTSTRAP_PASSWORD'
    if (-not $bootstrapPassword) {
        $randomBytes = New-Object byte[] 32
        $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
        try {
            $rng.GetBytes($randomBytes)
        } finally {
            $rng.Dispose()
        }
        $bootstrapPassword = [Convert]::ToBase64String($randomBytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
        Set-DotEnvValue 'ELASTICSEARCH_BOOTSTRAP_PASSWORD' $bootstrapPassword
    }

    $index = Get-DotEnvValue 'ELASTICSEARCH_INDEX'
    if (-not $index) {
        $index = 'homeflix-titles'
        Set-DotEnvValue 'ELASTICSEARCH_INDEX' $index
    }
    Set-DotEnvValue 'ELASTICSEARCH_URL' 'http://127.0.0.1:9200'

    Invoke-DockerCompose @('up', '-d', 'elasticsearch')

    $basic = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("elastic:$bootstrapPassword"))
    $adminHeaders = @{ Authorization = "Basic $basic" }
    $localUrl = 'http://127.0.0.1:9200'
    $ready = $false
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        try {
            Invoke-RestMethod -Uri "$localUrl/_cluster/health" -Headers $adminHeaders -TimeoutSec 5 | Out-Null
            $ready = $true
            break
        } catch {
            Start-Sleep -Seconds 5
        }
    }
    if (-not $ready) {
        throw 'Elasticsearch did not become ready. Check: docker compose logs elasticsearch'
    }

    $apiKey = Get-DotEnvValue 'ELASTICSEARCH_API_KEY'
    if (-not $apiKey) {
        $requestBody = @{
            name = 'homeflix-vercel-search'
            expiration = '365d'
            role_descriptors = @{
                homeflix_search = @{
                    cluster = @()
                    indices = @(@{
                        names = @($index)
                        privileges = @(
                            'read', 'view_index_metadata', 'create_index',
                            'index', 'delete_index', 'maintenance'
                        )
                    })
                }
            }
        } | ConvertTo-Json -Depth 8
        $createdKey = Invoke-RestMethod -Method Post `
            -Uri "$localUrl/_security/api_key" `
            -Headers $adminHeaders `
            -ContentType 'application/json' `
            -Body $requestBody
        $apiKey = $createdKey.encoded
        if (-not $apiKey) {
            throw 'Elasticsearch did not return an encoded API key.'
        }
        Set-DotEnvValue 'ELASTICSEARCH_API_KEY' $apiKey
    }

    $env:ELASTICSEARCH_URL = $localUrl
    $env:ELASTICSEARCH_API_KEY = $apiKey
    $env:ELASTICSEARCH_INDEX = $index
    $python = Join-Path $repoRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path $python)) {
        $python = 'python'
    }
    & $python (Join-Path $repoRoot 'search_index.py')
    if ($LASTEXITCODE -ne 0) {
        throw 'Catalog indexing failed. Check the Elasticsearch and HomeFlix logs.'
    }

    Invoke-DockerCompose @('up', '-d', 'homeflix', 'sync-scheduler')
    Write-Host "Elasticsearch is running locally and the catalog is indexed ($index)."
    Write-Host 'The bootstrap password and scoped API key are saved only in the git-ignored .env file.'
    Write-Host 'After signing in to Tailscale, expose the service with:'
    Write-Host '.\deploy\setup-elasticsearch.ps1 -StartFunnel'
} finally {
    Pop-Location
}
