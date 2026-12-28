# BenchDesk installer for Windows (PowerShell).
#
#   irm https://raw.githubusercontent.com/dharm72/benchdesk/main/install.ps1 | iex
#
# From a clone of the repository you can also build the image yourself:
#   .\install.ps1 -Build
#
# Needs Docker Desktop (WSL 2 backend). Everything else runs in containers.
# Run it again any time to update BenchDesk; your benches and sites are kept.
# Frappe benches already set up in WSL (Ubuntu...) are found and can be imported.
param([switch]$Build)

function Install-BenchDesk {
    param([switch]$Build, [string]$ScriptPath)
    $ErrorActionPreference = "Stop"

    $Image = if ($env:BENCHDESK_IMAGE) { $env:BENCHDESK_IMAGE } else { "ghcr.io/dharm72/benchdesk:latest" }
    $Port  = if ($env:BENCHDESK_PORT)  { $env:BENCHDESK_PORT }  else { "8800" }
    $Name  = "benchdesk-agent"

    function Say($m)  { Write-Host "==> $m" -ForegroundColor Cyan }
    function Warn($m) { Write-Host "!!  $m" -ForegroundColor Yellow }
    # throw instead of exit: with `irm | iex`, exit would close the user's PowerShell window
    function Die($m)  { throw "BENCHDESK: $m" }

    # ------------------------------------------------------------ Docker
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Warn "Docker Desktop is not installed."
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            $ans = Read-Host "Install Docker Desktop with winget now? [y/N]"
            if ($ans -match '^[Yy]') {
                winget install -e --id Docker.DockerDesktop --accept-package-agreements --accept-source-agreements
                Warn "Docker Desktop installed. Start it once (it may ask to enable WSL 2 and restart), then run this installer again."
                return
            }
        }
        Die "Install Docker Desktop from https://www.docker.com/products/docker-desktop/ (WSL 2 backend), start it, then run this again."
    }

    docker info *> $null
    if ($LASTEXITCODE -ne 0) { Die "Docker is installed but not running. Start Docker Desktop, wait for 'Engine running', then run this again." }
    Say "Docker $(docker version --format '{{.Server.Version}}') is running"

    $mem = [int64](docker info --format '{{.MemTotal}}')
    if ($mem -gt 0 -and $mem -lt 4000000000) {
        Warn "Docker has only $([math]::Round($mem / 1MB)) MB of memory. For ERPNext give WSL 2 6 GB or more: add [wsl2] memory=6GB to %UserProfile%\.wslconfig, then run 'wsl --shutdown'."
    }

    # ------------------------------------------------------------ image
    if ($Build) {
        if (-not $ScriptPath) { Die "-Build works only from a downloaded copy of the repository (.\install.ps1 -Build)." }
        $Root = Split-Path -Parent $ScriptPath
        Say "Building the BenchDesk image from $Root"
        docker build -f "$Root\docker\Dockerfile" -t benchdesk:local $Root
        if ($LASTEXITCODE -ne 0) { Die "Image build failed" }
        $Image = "benchdesk:local"
    } else {
        Say "Downloading $Image"
        docker pull $Image
        if ($LASTEXITCODE -ne 0) { Die "Could not download $Image. Check your internet connection." }
    }

    # ------------------------------------------------------------ run
    $existing = docker ps -a --format '{{.Names}}' | Where-Object { $_ -eq $Name }
    if ($existing) {
        Say "Updating BenchDesk (your benches and sites are kept)"
        docker rm -f $Name | Out-Null
    }

    docker volume create benchdesk-data | Out-Null
    docker run -d --name $Name --restart unless-stopped `
        -p "127.0.0.1:${Port}:8800" `
        -v /var/run/docker.sock:/var/run/docker.sock `
        -v benchdesk-data:/data `
        $Image | Out-Null
    if ($LASTEXITCODE -ne 0) { Die "Could not start BenchDesk. Is port $Port free? (set `$env:BENCHDESK_PORT to use another)" }

    Say "Waiting for BenchDesk to start..."
    $url = "http://localhost:$Port"
    # Check 127.0.0.1, not localhost: Windows tries IPv6 (::1) first for "localhost",
    # and BenchDesk listens on IPv4 127.0.0.1 only, so every check would fail.
    $up = $false
    for ($i = 0; $i -lt 40; $i++) {
        try { Invoke-WebRequest "http://127.0.0.1:$Port/api/health" -UseBasicParsing -TimeoutSec 2 | Out-Null; $up = $true; break } catch { Start-Sleep 1 }
    }
    if (-not $up) { Warn "BenchDesk is taking long to start. See 'docker logs $Name'." }
    Say "BenchDesk is running at $url"
    Start-Process $url

    # ------------------------------------------------------------ benches already in WSL
    # Someone who set Frappe up by hand in WSL (Ubuntu...) can bring those benches over.
    # The helper only looks and asks; nothing in WSL is changed.
    if ($up -and (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
        $env:WSL_UTF8 = "1"
        $linux = @(& wsl.exe -l -q 2>$null | ForEach-Object { ("$_" -replace '[\x00\uFEFF]', "").Trim() } |
                   Where-Object { $_ -and $_ -notmatch '^docker-desktop' })
        if ($linux.Count -gt 0) {
            try {
                $helper = Invoke-RestMethod "http://127.0.0.1:$Port/api/wsl/import.ps1" -UseBasicParsing
                $ErrorActionPreference = "Continue"
                Invoke-Expression $helper
            } catch {
                Warn "Couldn't look for benches in WSL: $($_.Exception.Message)"
            }
        }
    }
}

try {
    Install-BenchDesk -Build:$Build -ScriptPath $MyInvocation.MyCommand.Path
} catch {
    $msg = $_.Exception.Message -replace '^BENCHDESK: ', ''
    Write-Host "xx  $msg" -ForegroundColor Red
}
