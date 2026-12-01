# install-windows.ps1  —  BrettjoAstro FITS Importer for Windows 11 (1.5.0)
#
# The Windows counterpart of install-scripts.sh. Run it from the unzipped
# folder (double-click "Install on Windows.cmd", or in PowerShell):
#
#   powershell -ExecutionPolicy Bypass -File .\install-windows.ps1
#
# No administrator rights needed (and it refuses an Administrator window). It:
#   1. finds Python 3 (python.org) and installs astropy for it if missing
#   2. copies the engine, panel and watcher to %LOCALAPPDATA%\BrettjoAstro\bin
#   3. writes a starter config.json (only if you have none) — the archive
#      E:\Astro Image Data is filled in when that folder exists
#   4. starts the camera watcher now and at every logon (Startup folder)
#   5. puts "Restart FITS Importer" on your Desktop
#   6. schedules the twice-daily ship (09:30, 21:30) when an archive is set
#   7. on the archive PC (1.7.0): the archive's _verify\pc, _verify\mac and
#      _verify\lock folders, the sweep at logon and 03:30, and every five
#      minutes the answer to what the Mac asks for - all in Python, as you
#   8. the Starfront source (1.10.0): the hours scan every 2 hours and the
#      night watch every 20 minutes, read only, as you
# Your ledger, config and backed-up frames are never touched.
# While the FITs Importer App is in charge here (1.5.3), only the files are
# updated: no watcher, Restart button or panel start (4, 5 and the start).

param([switch]$NoStart, [switch]$AllowElevated)
# 'Continue', not 'Stop': in Windows PowerShell 5.1 a native program writing
# to stderr (pip, a Python traceback) would otherwise abort the installer.
# Cmdlets that must succeed say -ErrorAction Stop themselves.
$ErrorActionPreference = 'Continue'
# read what Python prints as UTF-8 (a user folder like "Zoë" would otherwise
# arrive garbled from the console code page)
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
function Ok($m)   { Write-Host "  OK  $m" -ForegroundColor Green }
function Info($m) { Write-Host "  ->  $m" -ForegroundColor Cyan }
function Warn($m) { Write-Host "  !!  $m" -ForegroundColor Yellow }
function Utf8NoBom($path, $text) {
    [System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding $false))
}

Write-Host ""
Write-Host "BrettjoAstro FITS Importer - Windows installer" -ForegroundColor White
Write-Host ""

# Never from an Administrator window (1.7.0). A scheduled task registered as
# administrator can't be replaced later from a normal window, and files made
# that way end up owned by the wrong account. -AllowElevated is for the one
# case where that's wanted knowingly.
$winId = [Security.Principal.WindowsIdentity]::GetCurrent()
$me = $winId.Name            # DOMAIN\user, as the task scheduler wants it
$isAdmin = (New-Object Security.Principal.WindowsPrincipal $winId).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if ($isAdmin -and -not $AllowElevated) {
    Warn "This window is running as Administrator. The importer is installed for your own account,"
    Warn "so please close this window and run 'Install on Windows.cmd' from a normal (non-admin) one."
    Warn "If an earlier install was done as administrator, first remove its tasks from THIS window:"
    foreach ($tn in @('BrettjoAstro FITS Importer ship', 'Astro archive sweep', 'Astro sync requests', 'Astro Starfront scan', 'Astro Starfront watch')) {
        Warn "  Unregister-ScheduledTask -TaskName '$tn' -Confirm:`$false"
    }
    exit 1
}

# ── 1. Python ────────────────────────────────────────────────────────────────
Info "Looking for Python 3..."
$py = $null
foreach ($cand in @(@('py', '-3'), @('python'))) {
    try {
        $exe = $cand[0]; $rest = @($cand | Select-Object -Skip 1)
        $out = & $exe @rest -X utf8 -c "import sys; print(sys.executable); print(sys.version_info >= (3, 9))" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out -and $out[1] -eq 'True' -and $out[0] -notlike '*WindowsApps*') {
            $py = $out[0].Trim(); break
        }
    } catch { }
}
if (-not $py) {
    Warn "Python 3.9 or newer was not found."
    Warn "Install it from https://www.python.org/downloads/windows/ (tick 'Add python.exe to PATH'),"
    Warn "then run this installer again."
    exit 1
}
$pyw = Join-Path (Split-Path -Parent $py) 'pythonw.exe'
if (-not (Test-Path -LiteralPath $pyw)) { $pyw = $py }
Ok "Python: $py"

& $py -c "import astropy" 2>$null
if ($LASTEXITCODE -ne 0) {
    Info "Installing astropy (the FITS reader) for this Python..."
    & $py -m pip install --user --disable-pip-version-check astropy
    if ($LASTEXITCODE -ne 0) { Warn "pip could not install astropy - run this in Terminal (PowerShell):  & `"$py`" -m pip install --user astropy"; exit 1 }
}
Ok "astropy is installed"

# ── 2. Files ─────────────────────────────────────────────────────────────────
$bin = Join-Path $env:LOCALAPPDATA 'BrettjoAstro\bin'
New-Item -ItemType Directory -Force -Path $bin -ErrorAction Stop | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $bin 'pc') -ErrorAction Stop | Out-Null

foreach ($f in @('astro-import.py', 'astro-app.py', 'astro-watch.py', 'selftest.py', 'astro-observatory.html')) {
    $src = Join-Path $here $f
    if (-not (Test-Path -LiteralPath $src)) { Warn "Missing from the package: $f"; exit 1 }
    Copy-Item -LiteralPath $src -Destination $bin -Force -ErrorAction Stop
}
# The contract (1.7): canonical targets and scopes, read by --projects. Brett may
# edit the installed copy, so an edited file is never replaced: the newer shipped
# copy lands beside it as <name>.new for him to merge. An installed copy that is
# still one we shipped (its hash is in contract\shipped.sha256) has no edits to
# lose, so it is simply updated.
# SHA-256 through .NET, never Get-FileHash (1.10.1): started from a PowerShell 7
# window, Windows PowerShell inherits its module path and Get-FileHash is "not
# recognized"; on 16 Nov 2026 both contract files were then taken for edited
# ones and kept. A hash that can't be worked out is said, never guessed.
function Get-Sha256Hex($path) {
    try {
        $sha = [System.Security.Cryptography.SHA256]::Create()
        $fs = [System.IO.File]::OpenRead($path)
        try { return ([System.BitConverter]::ToString($sha.ComputeHash($fs)) -replace '-', '').ToLower() }
        finally { $fs.Dispose(); $sha.Dispose() }
    } catch { return $null }
}
New-Item -ItemType Directory -Force -Path (Join-Path $bin 'contract') -ErrorAction Stop | Out-Null
$shippedList = Join-Path $here 'contract\shipped.sha256'
$shipped = @()
if (Test-Path -LiteralPath $shippedList) {
    $shipped = @(Get-Content -LiteralPath $shippedList | ForEach-Object { ($_ -split '\s+')[0].ToLower() } | Where-Object { $_ -match '^[0-9a-f]{64}$' })
}
foreach ($f in @('targets.json', 'scopes.json')) {
    $src = Join-Path $here "contract\$f"
    $dst = Join-Path $bin "contract\$f"
    if (-not (Test-Path -LiteralPath $src)) { Warn "Missing from the package: contract\$f"; continue }
    if (-not (Test-Path -LiteralPath $dst)) { Copy-Item -LiteralPath $src -Destination $dst -Force; continue }
    $have = Get-Sha256Hex $dst
    $want = Get-Sha256Hex $src
    if (-not $have -or -not $want) {
        Warn "contract\$f could not be compared (its hash could not be worked out), so it was left as it is"
        continue
    }
    if ($have -eq $want) {
        # already the shipped copy: a .new left beside it by an earlier run has nothing to add
        if (Test-Path -LiteralPath "$dst.new") { Remove-Item -LiteralPath "$dst.new" -Force -ErrorAction SilentlyContinue }
        continue
    }
    if ($shipped -contains $have) {
        Copy-Item -LiteralPath $src -Destination $dst -Force
        if (Test-Path -LiteralPath "$dst.new") { Remove-Item -LiteralPath "$dst.new" -Force -ErrorAction SilentlyContinue }
        Ok "contract\$f updated (your copy was an unedited shipped one)"
    } else {
        Copy-Item -LiteralPath $src -Destination "$dst.new" -Force
        Warn "contract\$f has your edits, so it is kept; the newer shipped copy is beside it as $f.new"
    }
}
Copy-Item -LiteralPath $shippedList -Destination (Join-Path $bin 'contract') -Force -ErrorAction SilentlyContinue
foreach ($f in @('set-archive-rights.ps1')) {
    $src = Join-Path $here "pc\$f"
    if (Test-Path -LiteralPath $src) { Copy-Item -LiteralPath $src -Destination (Join-Path $bin 'pc') -Force }
}
Ok "Engine, panel and watcher copied to $bin"

# Who is in charge here, the web version or the FITs Importer App (1.5.3)?
# While the app is, only files are updated: it runs its own watcher and panel.
# >>> app-owner check (test_v2 runs this block on its own on Windows, with a fake engine)
$owner = & $py -X utf8 "$bin\astro-import.py" --app-owner 2>$null
$ownerRc = $LASTEXITCODE
$appOwns = $ownerRc -eq 0 -and "$owner" -like 'app *'
if ($appOwns) {
    Info "The FITs Importer App is in charge here ($($owner -replace '^app ')): files updated only - no watcher, panel or Restart button"
} elseif ($ownerRc -eq 2 -and "$owner" -like 'stale *') {
    # the app was removed without handing back: the web version takes over again
    $archived = & $py -X utf8 "$bin\astro-import.py" --app-owner --archive-stale 2>$null
    if ($LASTEXITCODE -eq 0) {
        Ok "The FITs Importer App is gone: the web version is back in charge ($archived)"
    } else {
        Warn "The FITs Importer App is gone, but its record could not be set aside - the web version runs anyway"
    }
}
# <<< app-owner check

# stop a running panel / watcher so the new build is picked up: only the web
# version's own (bin\), never the app's
if (-not $appOwns) {
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '^pythonw?\.exe$' -and $_.CommandLine -and $_.CommandLine -match ([regex]::Escape("$env:LOCALAPPDATA\BrettjoAstro\bin\") + 'astro-(app|watch)\.py') } |
        ForEach-Object { try { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop; Info "Stopped the running $($_.Name) ($($_.ProcessId))" } catch { } }
}

# ── 3. Config (never overwritten) ────────────────────────────────────────────
$state = Join-Path $env:LOCALAPPDATA 'Astro Import'
New-Item -ItemType Directory -Force -Path $state -ErrorAction Stop | Out-Null
$cfg = Join-Path $state 'config.json'
$archive = 'E:\Astro Image Data'
if (-not (Test-Path -LiteralPath $cfg)) {
    $c = [ordered]@{ '//' = 'BrettjoAstro FITS Importer (Windows). Edit freely; see config.example.json for every setting.' }
    if (Test-Path -LiteralPath $archive) {
        $c['ASTRO_ARCHIVE_MOUNT'] = $archive
        $c['ASTRO_ARCHIVE_LABEL'] = $archive
    }
    Utf8NoBom $cfg ($c | ConvertTo-Json)
    Ok "Starter config written: $cfg"
} else {
    Ok "Config kept: $cfg"
}
$archiveSet = $false
# where frames land, for the closing line: the import folder config.json names (1.12.0), else the default
$landing = Join-Path $env:USERPROFILE 'Documents\Astro'
try {
    $cj = Get-Content -LiteralPath $cfg -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($cj.ASTRO_ARCHIVE_MOUNT -and (Test-Path -LiteralPath $cj.ASTRO_ARCHIVE_MOUNT)) { $archiveSet = $true; $archive = $cj.ASTRO_ARCHIVE_MOUNT }
    $landingSet = $cj.PSObject.Properties['ASTRO_IMPORT_ROOT']
    if ($landingSet -and $landingSet.Value) { $landing = [string]$landingSet.Value }
} catch { Warn "config.json does not parse - check it: $cfg" }

# ── 4. Watcher at logon (Startup folder shortcut — no admin needed) ──────────
$wsh = New-Object -ComObject WScript.Shell
$startup = [Environment]::GetFolderPath('Startup')
$lnk = $wsh.CreateShortcut((Join-Path $startup 'BrettjoAstro FITS Importer watcher.lnk'))
$lnk.TargetPath = $pyw
$lnk.Arguments = "-X utf8 `"$bin\astro-watch.py`""
$lnk.WorkingDirectory = $bin
$lnk.Description = 'Opens the FITS Importer when a Seestar or ASIAir is plugged in'
if (-not $appOwns) {
    $lnk.Save()
    Ok "Camera watcher starts at every logon"
}

# ── 5. Desktop restart button ────────────────────────────────────────────────
$desktop = [Environment]::GetFolderPath('Desktop')
$restart = @"
@echo off
rem BrettjoAstro FITS Importer - restart the control panel (Windows)
rem app-owner check: begin
"$py" -X utf8 "%LOCALAPPDATA%\BrettjoAstro\bin\astro-import.py" --app-owner >nul 2>&1
if %errorlevel% equ 0 (
    echo The FITs Importer App is in charge here: open it instead. You can close this window.
    timeout /t 8 >nul
    exit /b 0
)
rem app-owner check: end
echo Restarting the FITS Importer...
rem 1.12.0: ask the panel to stop first. It says no while it is importing, and then nothing is touched.
"$py" -X utf8 "%LOCALAPPDATA%\BrettjoAstro\bin\astro-app.py" --quit-panel
if %errorlevel% equ 3 (
    echo.
    echo Nothing was restarted. Press this button again when the job has finished.
    pause
    exit /b 1
)
rem whatever is left: a panel that did not answer, and the camera watcher, which must reread the settings too
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { `$_.Name -match '^pythonw?\.exe$' -and `$_.CommandLine -match ([regex]::Escape(`$env:LOCALAPPDATA + '\BrettjoAstro\bin\') + 'astro-(app|watch)\.py') } | ForEach-Object { Stop-Process -Id `$_.ProcessId -Force }"
timeout /t 1 /nobreak >nul
start "" /D "%LOCALAPPDATA%\BrettjoAstro\bin" "$pyw" -X utf8 "%LOCALAPPDATA%\BrettjoAstro\bin\astro-app.py" --no-browser
timeout /t 2 /nobreak >nul
start "" /D "%LOCALAPPDATA%\BrettjoAstro\bin" "$pyw" -X utf8 "%LOCALAPPDATA%\BrettjoAstro\bin\astro-watch.py"
start "" "http://127.0.0.1:8765"
echo Done - the panel is open in your browser and the camera watcher is running. You can close this window.
"@
# cmd.exe reads batch files in the OEM code page — write it that way, so a
# Python path with an accented user name survives
$oem = [System.Text.Encoding]::GetEncoding([System.Globalization.CultureInfo]::CurrentCulture.TextInfo.OEMCodePage)
if (-not $appOwns) {
    [System.IO.File]::WriteAllText((Join-Path $desktop 'Restart FITS Importer.cmd'), ($restart -replace "`r?`n", "`r`n"), $oem)
    Ok "Restart FITS Importer is on your Desktop"
}

# ── 6. Twice-daily ship (only with an archive) ───────────────────────────────
# All three scheduled tasks go through one helper (1.7.0): the same account,
# the same limited run level, and the same advice when a task made from an
# administrator window stands in the way.
$pri = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited
function Register-AstroTask($name, $arg, $triggers, $settings, $okText, $failText) {
    try {
        $act = New-ScheduledTaskAction -Execute $pyw -Argument "-X utf8 `"$bin\astro-import.py`" $arg" -WorkingDirectory $bin
        Register-ScheduledTask -TaskName $name -Action $act -Trigger $triggers -Settings $settings -Principal $pri -Force -ErrorAction Stop | Out-Null
        Ok $okText
        return $true
    } catch {
        Warn "Could not set up the '$name' task ($($_.Exception.Message)). $failText"
        Warn "If it was set up from an administrator window before, open PowerShell as administrator, run:"
        Warn "  Unregister-ScheduledTask -TaskName '$name' -Confirm:`$false"
        Warn "then close that window and run this installer again from a normal one."
        return $false
    }
}
$shipTask = 'BrettjoAstro FITS Importer ship'
if ($archiveSet) {
    # half an hour after the Mac's 09:00 / 21:00: the two never race
    # (the archive's ship lock would stop that anyway)
    $t1 = New-ScheduledTaskTrigger -Daily -At 09:30
    $t2 = New-ScheduledTaskTrigger -Daily -At 21:30
    $set = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 6) -MultipleInstances IgnoreNew
    Register-AstroTask $shipTask '--ship' @($t1, $t2) $set "Ship scheduled at 09:30 and 21:30 (files verified frames into $archive)" "Imports still ship straight after each import." | Out-Null
} else {
    Info "No archive folder configured - skipping the ship schedule (optional; see PC-SYNC.md)."
}

# ── 6b. The Starfront source (1.10.0): read only, as you ────────────────────
# One task, "Astro Starfront watch" (every 20 minutes): at night it reads the
# roof and says when the hosted Seestar has gone silent; once a day (when the
# roof has closed, or at sunrise at the site) it lists the Seestar's share over
# the WireGuard tunnel and counts hours per project; otherwise it exits at once
# in daytime. It runs as you with limited rights: the tunnel service must start
# by itself (one admin command, see the install notes), because a limited task
# may not start a service. From 1.13.0 it also starts the pull of everything not
# home after sunrise at the site, once a night (STARFRONT_AUTO_PULL false stops it).
# The two-hourly "Astro Starfront scan" task of the first 1.10.0 install is not
# used any more (the watch runs the scan once a day): it is taken away here
# when it is there, and nothing is said when it is not.
$oldScan = 'Astro Starfront scan'
if (Get-ScheduledTask -TaskName $oldScan -ErrorAction SilentlyContinue) {
    try {
        Unregister-ScheduledTask -TaskName $oldScan -Confirm:$false -ErrorAction Stop
        Ok "The two-hourly Starfront scan task is removed (the watch runs the scan once a day now)"
    } catch {
        Warn "Could not remove the old '$oldScan' task ($($_.Exception.Message))."
        Warn "If it was set up from an administrator window, open PowerShell as administrator, run:"
        Warn "  Unregister-ScheduledTask -TaskName '$oldScan' -Confirm:`$false"
        Warn "then close that window. Until then the scan also runs every 2 hours, which does no harm."
    }
}
$t = New-ScheduledTaskTrigger -Daily -At 00:00
$t.Repetition = (New-ScheduledTaskTrigger -Once -At 00:00 -RepetitionInterval (New-TimeSpan -Minutes 20) -RepetitionDuration (New-TimeSpan -Days 1)).Repetition
$set = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-AstroTask 'Astro Starfront watch' '--starfront-watch' @($t) $set "Starfront watch every 20 minutes (the roof and a silent Seestar at night, the scan once a day; nothing else in daytime)" "No 'Seestar silent' alert and no daily scan will come until it is." | Out-Null

# ── 7. The archive PC's own jobs (1.7.0): Python, as you ────────────────────
# "Astro archive sweep" (logon and 03:30) checks every shipped frame from this
# disk, sets aside copies a ship never finished, lists the archive and hashes
# new files. "Astro sync requests" (every 5 minutes) answers what the Mac asks
# for and keeps the heartbeat that tells it this PC is awake. Registering the
# sweep under its old name replaces the old sweep.ps1 task; the old script
# files are left where they are (they are yours to delete).
if ($archiveSet) {
    $made = $true
    foreach ($d in @('_verify\pc', '_verify\mac\requests', '_verify\lock', '_Quarantine\ship-incomplete')) {
        try { New-Item -ItemType Directory -Force -Path (Join-Path $archive $d) -ErrorAction Stop | Out-Null }
        catch { $made = $false; Warn "Could not create $archive\$d ($($_.Exception.Message))" }
    }
    if ($made) { Ok "The archive's _verify\pc, _verify\mac and _verify\lock folders are in place" }
    $t1 = New-ScheduledTaskTrigger -AtLogOn -User $me
    $t2 = New-ScheduledTaskTrigger -Daily -At 03:30
    $set = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 8) -MultipleInstances IgnoreNew
    $sweepOk = Register-AstroTask 'Astro archive sweep' '--pc-nightly' @($t1, $t2) $set "Archive sweep at logon and 03:30 (Python: sweep, list the archive, hash new files, rebuild projects.json)" "Until it is, nothing sweeps or lists the archive."
    if ($sweepOk) {
        # sweep.ps1 retired in 1.7.0: the sweep is Python now (--sweep). Set the old
        # scripts aside only once the Python task is really in place, so a failed
        # registration never leaves the PC with no sweep at all.
        foreach ($f in @('sweep.ps1', 'install_sweep.ps1')) {
            $old = Join-Path $bin "pc\$f"
            if (Test-Path -LiteralPath $old) { Rename-Item -LiteralPath $old -NewName "$f.retired-$(Get-Date -Format 'yyyyMMdd_HHmmss')" -ErrorAction SilentlyContinue }
        }
    }
    # every 5 minutes, all day, every day: a daily trigger that repeats
    $t = New-ScheduledTaskTrigger -Daily -At 00:00
    $t.Repetition = (New-ScheduledTaskTrigger -Once -At 00:00 -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 1)).Repetition
    $t1 = New-ScheduledTaskTrigger -AtLogOn -User $me
    # light work, so it runs on a UPS's battery too: the Mac keeps seeing the
    # heartbeat. A tick is seconds of work; one stuck on a dead share is cut
    # after 15 minutes so the next can run (IgnoreNew would otherwise wait).
    $set = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 15) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-AstroTask 'Astro sync requests' '--pc-tick' @($t, $t1) $set "Sync requests answered every 5 minutes (the Mac sees this PC is awake)" "The Mac will not see this PC's heartbeat until it is." | Out-Null
}

# ── 8. Start ─────────────────────────────────────────────────────────────────
if (-not $NoStart -and -not $appOwns) {
    Start-Process -FilePath $pyw -ArgumentList @('-X', 'utf8', "`"$bin\astro-watch.py`"") -WorkingDirectory $bin -WindowStyle Hidden
    Start-Process -FilePath $pyw -ArgumentList @('-X', 'utf8', "`"$bin\astro-app.py`"", '--no-browser') -WorkingDirectory $bin -WindowStyle Hidden
    Start-Sleep -Seconds 2
    Start-Process 'http://127.0.0.1:8765'
    Ok "Watcher and panel started"
}

$ver = & $py -X utf8 "$bin\astro-import.py" --version 2>$null
Write-Host ""
Write-Host "All done: $ver" -ForegroundColor Green
Write-Host ""
if (-not $appOwns) {
    Write-Host "Next:" -ForegroundColor White
    Write-Host "  1. Plug in your Seestar or ASIAir - the panel opens by itself. It is always running:"
    Write-Host "     http://127.0.0.1:8765 any time, camera or not (the Observatory lives there)."
    Write-Host "  2. Tick what you want and press Import. The first import starts this PC's ledger;"
    Write-Host "     frames the Mac already imported show as backed up by the Mac and are not copied again."
    Write-Host "  3. Check the install any time (in Terminal):  & `"$py`" -X utf8 `"$bin\selftest.py`""
} else {
    Write-Host "Open the FITs Importer App to import: it handles the cameras on this PC." -ForegroundColor White
}
Write-Host ""
Write-Host "Frames go to $landing; the ledger lives in $state (keep that folder: it is the importer's memory)."
if ($archiveSet) { Write-Host "Verified frames are filed into the archive at $archive." }
Write-Host ""
