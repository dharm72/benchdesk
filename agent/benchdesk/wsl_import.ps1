# BenchDesk: import Frappe benches you set up by hand in WSL (Ubuntu, Debian...).
#
#   irm http://localhost:8800/api/wsl/import.ps1 | iex
#
# Served by the BenchDesk agent, which runs in Docker and can't see WSL itself. This
# script runs on Windows: it looks for benches in every WSL Linux, shows what BenchDesk
# will make of each, and for the ones you pick
#   1. asks BenchDesk to set up the same bench (same Frappe version, apps and branches,
#      code fetched from each app's git remote),
#   2. backs up every site in WSL (`bench backup --with-files`, into
#      %LOCALAPPDATA%\BenchDesk\wsl-import; removed once the site is copied),
#   3. uploads each backup into a new BenchDesk site (emails muted, scheduler off,
#      Administrator password "admin", the site's encryption key kept).
# Your WSL bench is not changed. Run it again any time: an import that stopped
# continues where it left off.

function Import-WslBenches {
    param([string]$Agent, [switch]$ScanOnly)
    # Continue, not Stop: with Stop, Windows PowerShell turns any line a Linux command
    # prints on stderr into an exception. Failures are checked by exit code instead.
    $ErrorActionPreference = "Continue"

    function Say($m)  { Write-Host "==> $m" -ForegroundColor Cyan }
    function Warn($m) { Write-Host "!!  $m" -ForegroundColor Yellow }
    function Bad($m)  { Write-Host "xx  $m" -ForegroundColor Red }
    function Dim($m)  { Write-Host "    $m" -ForegroundColor DarkGray }

    if (-not $Agent) {
        $p = if ($env:BENCHDESK_PORT) { $env:BENCHDESK_PORT } else { "8800" }
        # 127.0.0.1, not localhost: Windows tries IPv6 first for localhost
        $Agent = "http://127.0.0.1:$p"
    }
    $UiBase = $Agent -replace '127\.0\.0\.1', 'localhost'

    function Invoke-Agent($Method, $Path, $Body) {
        $params = @{ Method = $Method; Uri = "$Agent$Path"; ErrorAction = "Stop"; UseBasicParsing = $true }
        if ($null -ne $Body) {
            $json = $Body | ConvertTo-Json -Depth 12 -Compress
            $params.Body = [Text.Encoding]::UTF8.GetBytes($json)
            $params.ContentType = "application/json; charset=utf-8"
        }
        try {
            return Invoke-RestMethod @params
        } catch {
            $msg = $_.Exception.Message
            if ($_.ErrorDetails -and $_.ErrorDetails.Message) {
                try { $msg = ($_.ErrorDetails.Message | ConvertFrom-Json).detail } catch { $msg = $_.ErrorDetails.Message }
            }
            throw "BENCHDESK: $msg"
        }
    }

    function Wait-BenchJob($JobId) {
        $last = -1
        while ($true) {
            $job = Invoke-Agent GET "/api/jobs/$JobId"
            if ($job.current -ne $last -and $job.status -eq "running" -and $job.current -lt $job.steps.Count) {
                $last = $job.current
                Dim ("[{0}/{1}] {2}" -f ($last + 1), $job.steps.Count, $job.steps[$last].name)
            }
            if ($job.status -in @("done", "failed", "cancelled")) { return $job }
            Start-Sleep -Seconds 3
        }
    }

    # ------------------------------------------------------------ agent and WSL
    try { Invoke-Agent GET "/api/health" | Out-Null } catch {
        Bad "BenchDesk isn't running at $UiBase. Start it (run the BenchDesk installer again), then run this again."
        return
    }
    if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
        Say "WSL isn't installed on this computer, so there are no WSL benches to import."
        return
    }
    $env:WSL_UTF8 = "1"
    $distros = @(& wsl.exe -l -q 2>$null | ForEach-Object { ("$_" -replace '[\x00\uFEFF]', "").Trim() } |
                 Where-Object { $_ -and $_ -notmatch '^docker-desktop' })
    if ($distros.Count -eq 0) {
        Say "No WSL Linux (Ubuntu, Debian...) on this computer, so there are no WSL benches to import."
        return
    }

    $prevEnc = [Console]::OutputEncoding
    [Console]::OutputEncoding = [Text.Encoding]::UTF8
    try {
        $scanSrc = Invoke-Agent GET "/api/wsl/scan.py"

        # ------------------------------------------------------------ scan
        $found = @()
        foreach ($d in $distros) {
            Say "Looking for Frappe benches in WSL ($d)..."
            $lines = @($scanSrc | & wsl.exe -d $d -e python3 - scan 2>$null)
            if (-not ($lines | Where-Object { "$_" -like "BENCHDESK_WSL_DONE*" })) {
                Dim "Couldn't look inside $d (it has no python3, or didn't start)."
                continue
            }
            foreach ($l in $lines) {
                if ("$l" -like "BENCHDESK_WSL {*") {
                    $b = ("$l".Substring(14)) | ConvertFrom-Json
                    $b | Add-Member -NotePropertyName distro -NotePropertyValue $d -Force
                    $found += $b
                }
            }
        }
        if ($found.Count -eq 0) {
            Say "No Frappe benches found in WSL."
            return
        }
        Say "Checking the apps' repositories..."
        $view = Invoke-Agent POST "/api/wsl/found" @{ distros = $distros; benches = $found }
        $plans = @($view.benches)

        # ------------------------------------------------------------ show
        Write-Host ""
        Say "Found $($plans.Count) bench(es) in WSL:"
        $i = 0
        foreach ($p in $plans) {
            $i++
            Write-Host ""
            Write-Host ("  {0}) {1}  in {2}" -f $i, $p.display_path, $p.distro) -ForegroundColor White
            if ($p.problem) { Bad "   $($p.problem)"; continue }
            $state = if ($p.imported) { "  (already imported; importing again only copies what's missing)" } else { "" }
            Write-Host ("     -> BenchDesk bench '{0}', Frappe {1}{2}" -f $p.bench_name, ($p.frappe_version -replace 'version-', 'v'), $state)
            $apps = @($p.apps | ForEach-Object { if ($_.branch) { "$($_.name) ($($_.branch))" } else { $_.name } })
            Write-Host ("     apps:  " + $(if ($apps.Count) { $apps -join ", " } else { "frappe only" }))
            foreach ($s in $p.sites) { Write-Host ("     site:  {0} -> {1}" -f $s.from, $s.to) }
            foreach ($s in $p.skipped) { Bad "   not imported: $($s.app): $($s.why)" }
            foreach ($n in $p.notes) { Warn "  $n" }
        }
        Write-Host ""
        $choices = @($plans | Where-Object { -not $_.problem })
        if ($ScanOnly -or $choices.Count -eq 0) {
            Say "To import later, run:  irm $UiBase/api/wsl/import.ps1 | iex"
            return
        }
        $ans = Read-Host "Import which? Numbers (like 1 or 1,2), 'all', or press Enter to skip"
        $ans = "$ans".Trim()
        if (-not $ans) {
            Say "Nothing imported. To import later, run:  irm $UiBase/api/wsl/import.ps1 | iex"
            return
        }
        $picked = @()
        if ($ans -match '^(a|all)$') { $picked = $choices } else {
            foreach ($tok in ($ans -split '[,\s]+')) {
                $n = 0
                if ([int]::TryParse($tok, [ref]$n) -and $n -ge 1 -and $n -le $plans.Count -and -not $plans[$n - 1].problem) {
                    $picked += $plans[$n - 1]
                } elseif ($tok) { Warn "Skipping '$tok': not a bench number from the list" }
            }
        }

        # ------------------------------------------------------------ import
        $done = @()
        foreach ($p in $picked) {
            Write-Host ""
            Say "Importing $($p.display_path) from $($p.distro) as '$($p.bench_name)'"
            $allow = $false
            if (@($p.skipped).Count -gt 0 -and -not $p.imported) {
                $names = (@($p.skipped) | ForEach-Object { $_.app }) -join ", "
                Warn "Sites that use $names lose them in the copy (their data stays in the database)."
                $ok = Read-Host "Import without $($names)? [y/N]"
                if ($ok -notmatch '^[Yy]') { Dim "Skipped."; continue }
                $allow = $true
            }
            try {
                $res = Invoke-Agent POST "/api/wsl/import" @{ key = $p.key; allow_skipped = $allow }
            } catch {
                Bad ($_.Exception.Message -replace '^BENCHDESK: ', '')
                continue
            }
            $bench = $res.bench.name
            $have = @($res.bench.sites | ForEach-Object { $_.name })
            $todo = @($res.sites | Where-Object { $have -notcontains $_.to })
            if ($res.resumed -and $todo.Count -eq 0 -and $res.job -and $res.job.status -eq "done") {
                Say "'$bench' and all its sites are already in BenchDesk; nothing left to copy."
                $done += $bench
                continue
            }

            # Back the sites up in WSL while BenchDesk sets the bench up.
            $backups = @{}
            foreach ($s in $todo) {
                # Not %TEMP%: it can be a short 8.3 path (JOHNDO~1) that WSL can't follow.
                $dir = Join-Path $env:LOCALAPPDATA ("BenchDesk\wsl-import\{0}\{1}" -f $bench, $s.from)
                if (Test-Path $dir) { Remove-Item -Recurse -Force $dir }
                New-Item -ItemType Directory -Force $dir | Out-Null
                $linuxDir = ("" + (& wsl.exe -d $p.distro -e wslpath -a ($dir -replace '\\', '/') 2>$null)).Trim()
                if (-not $linuxDir) { Bad "WSL can't reach $dir (is C: mounted in $($p.distro)?)"; continue }
                for ($attempt = 1; $attempt -le 2; $attempt++) {
                    Say "Backing up $($s.from) in WSL..."
                    $info = @{ dir = $dir; key = $null }
                    $scanSrc | & wsl.exe -d $p.distro -e python3 - backup $p.path $s.from $linuxDir 2>&1 | ForEach-Object {
                        $line = "$_"
                        if ($line -like "BENCHDESK_FILE *") { $parts = $line.Split(" ", 3); $info[$parts[1]] = Join-Path $dir $parts[2] }
                        elseif ($line -like "BENCHDESK_KEY *") { $info.key = $line.Substring(14).Trim() }
                        else { Dim $line }
                    }
                    $code = $LASTEXITCODE
                    if ($code -eq 3 -and $attempt -eq 1) {
                        Warn "The database in $($p.distro) isn't running; starting MariaDB there..."
                        & wsl.exe -d $p.distro -u root -e sh -c "service mariadb start || service mysql start" | ForEach-Object { Dim "$_" }
                        continue
                    }
                    break
                }
                if ($code -eq 0 -and $info.database) { $backups[$s.from] = $info }
                else { Bad "Could not back up $($s.from) (exit $code). Its site is left out; fix the error above and run this again." }
            }

            if ($res.job -and $res.job.status -notin @("done")) {
                Say "Setting up bench '$bench' (watch it in the browser: $UiBase/#/job/$($res.job.id))"
                $job = Wait-BenchJob $res.job.id
                if ($job.status -ne "done") {
                    Bad "Setting up '$bench' stopped: $($job.error)"
                    Bad "Open $UiBase/#/job/$($job.id), fix the cause and press Retry; then run this import again to bring the sites over."
                    continue
                }
            }

            foreach ($s in $todo) {
                $info = $backups[$s.from]
                if (-not $info) { continue }
                Say "Copying $($s.from) into BenchDesk as $($s.to)..."
                $form = @("--form-string", "site=$($s.to)", "--form-string", "new_site=true",
                          "--form-string", "admin_password=admin", "--form-string", "mute_emails=true",
                          "--form-string", "disable_scheduler=true", "--form-string", "migrate=true",
                          "-F", "database=@$($info.database)")
                if ($info.public)  { $form += @("-F", "public_files=@$($info.public)") }
                if ($info.private) { $form += @("-F", "private_files=@$($info.private)") }
                if ($info.key)     { $form += @("--form-string", "site_encryption_key=$($info.key)") }
                $respFile = Join-Path $info.dir "response.json"
                $status = & curl.exe --progress-bar -o $respFile -w "%{http_code}" -X POST @form "$Agent/api/benches/$bench/restore-upload"
                $body = if (Test-Path $respFile) { Get-Content -Raw $respFile | ConvertFrom-Json } else { $null }
                if ("$status" -notmatch '^2') {
                    $why = if ($body -and $body.detail) { $body.detail } else { "HTTP $status" }
                    Bad "Upload of $($s.from) failed: $why. The backup is kept in $($info.dir)."
                    continue
                }
                $job = Wait-BenchJob $body.id
                if ($job.status -eq "done") {
                    Remove-Item -Recurse -Force $info.dir
                    Say "$($s.to) is ready: http://$($s.to):$($res.bench.web_port)  (Administrator / admin)"
                } else {
                    Bad "Restoring $($s.to) stopped: $($job.error). See $UiBase/#/job/$($job.id); the backup is kept in $($info.dir)."
                }
            }
            $benchDir = Join-Path $env:LOCALAPPDATA "BenchDesk\wsl-import\$bench"
            if ((Test-Path $benchDir) -and -not (Get-ChildItem $benchDir)) { Remove-Item $benchDir }
            $done += $bench
        }

        Write-Host ""
        if ($done.Count) {
            Say ("Imported: " + ($done -join ", ") + ". Your WSL benches are unchanged; stop them if you don't need them.")
            Start-Process "$UiBase/#/bench/$($done[0])"
        }
    } finally {
        [Console]::OutputEncoding = $prevEnc
    }
}

try {
    Import-WslBenches
} catch {
    $msg = $_.Exception.Message -replace '^BENCHDESK: ', ''
    Write-Host "xx  $msg" -ForegroundColor Red
}
