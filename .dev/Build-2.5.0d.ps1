#Requires -Version 5.1
<#
.SYNOPSIS
    Bouwt de schone NovaTTS 2.5.0d-installer (pausable / resumable).

    Herhaaldelijk draaien hervat waar het laatst gestopt is: elke stage schrijft
    een marker in .build\2.5.0d\. Als je het script onderbreekt, wordt de stage
    niet gemarkeerd en wordt hij bij de volgende run opnieuw geprobeerd (idempotent).

    Volledige pipeline:
      1. Provision   - Tauri CLI + Inno Setup (ISCC) + 7-Zip controleren/installeren
      2. Version     - versie naar 2.5.0d in tauri.conf.json + installer/NovaTTS-2.5.0d.iss
      3. Scaffold    - .build\payload-2.5.0c -> .build\2.5.0d\payload (bekende goeie layout),
                        daarna ALTIJD live-sync van scripts, backend-bron en
                        shipped data-defaults (nooit een verouderde scaffold-copy)
      4. BackendExe  - PyInstaller-freeze van de live backend/Novabackend.spec
      5. GuiExe      - Tauri release-build + NovaTTS.exe uittrekken naar payload
      6. VerifyPayload - verboden dirs/Bestanden afwezig, live-defaults hash-gelijk
      7. CompileInno - ISCC -> dist-installer\NovaTTS-Setup-2.5.0d.exe
      8. FinalVerify  - SHA + inhoudscontrole

    Gebruik:
      .\.dev\Build-2.5.0d.ps1                 # alles, hervatbaar
      .\.dev\Build-2.5.0d.ps1 -FromStage 4    # hervat vanaf stage 4 (bijv. na pauze)
      .\.dev\Build-2.5.0d.ps1 -ReuseGui       # hergebruik laatste Tauri-build voor NovaTTS.exe (GUI niet herbuilden)
#>
[CmdletBinding()]
param(
    [ValidateSet('All','Provision','Version','Scaffold','BackendExe','GuiExe','VerifyPayload','CompileInno','FinalVerify')]
    [string]$FromStage = 'All',

    [switch]$ReuseGui,          # hergebruik de laatste Tauri-release-build voor NovaTTS.exe (GUI niet herbuilden)
    [switch]$Rebuild,           # forceer backend + GUI + installer opnieuw (negeer .ok-markers van stage 4-8)
    [string]$InnoPath = '',     # optioneel: pad naar ISCC.exe
    [string]$SevenZipPath = ''  # optioneel: pad naar 7z.exe
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

# ---------------------------------------------------------------------------
# Pad-en markering
# ---------------------------------------------------------------------------
$ROOT   = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path   # repo root, absoluut
$CK     = Join-Path $ROOT '.build\2.5.0d'                      # markers + log (repo-root .build)
$LOG    = Join-Path $CK 'log.txt'

# Versie voor de output/berichten (ook buiten Stage-Version beschikbaar).
$VER = '2.5.0d'
# Tauri eist een geldige semver; '2.5.0d' is dat niet. De installer/UI mag
# gewoon 2.5.0d blijven heten.
$TAURI_VER = '2.5.0-d'

# Stage-index: 'All' = vanaf stage 1; een getal is 1-gebaseerd (4 = BackendExe),
# een stagnaam werkt ook.
$allStages = @('Provision','Version','Scaffold','BackendExe','GuiExe','VerifyPayload','CompileInno','FinalVerify')
if ($FromStage -ieq 'All') {
    $startIdx = 0
} elseif ($FromStage -match '^\d+$') {
    $startIdx = [int]$FromStage - 1
} else {
    $startIdx = [array]::IndexOf($allStages, $FromStage)
    if ($startIdx -lt 0) { throw "Onbekende stage: $FromStage" }
}

if (-not (Test-Path $CK)) { New-Item -ItemType Directory -Path $CK -Force | Out-Null }

function Write-Ck   { param([string]$Msg, [ConsoleColor]$ForegroundColor = [ConsoleColor]::Gray) Add-Content -Path $LOG -Value ("[" + (Get-Date -Format 'o') + "] " + $Msg) -Encoding UTF8; Write-Host $Msg -ForegroundColor $ForegroundColor }

# -Rebuild: altijd een verse backend-exe + GUI + installer. De scaffold- en
# versie-stages blijven staan, zodat een codewijziging niet opnieuw een
# volledige payload hoeft op te bouwen. Zonder deze switch doet de marker-
# logica wat hij moet doen: alleen ontbrekende stages draaien.
if ($Rebuild) {
    foreach ($stage in @('BackendExe','GuiExe','VerifyPayload','CompileInno','FinalVerify')) {
        Remove-Item (Join-Path $CK "$stage.ok") -Force -ErrorAction SilentlyContinue
    }
    Write-Ck "[rebuild] markers van BackendExe t/m FinalVerify gewist - alles wordt opnieuw gebouwd"
}

function Mark-Done  { param([string]$Stage) (Set-Content -Path (Join-Path $CK "$Stage.ok") -Value (Get-Date -Format o) -Encoding UTF8); Write-Ck "[marker] stage '$Stage' VOLTOOID" }
# Marker bestaat -> stage is al gedaan (true). Marker ontbreekt -> nog te doen (false).
function Test-Done  { param([string]$Stage) (Test-Path (Join-Path $CK "$Stage.ok")) }

# SHA256 rechtstreeks via .NET: geen afhankelijkheid van de Get-FileHash-
# cmdlet (die in PS 5.1 uit Microsoft.PowerShell.Utility komt en soms niet
# beschikbaar is bij een afwijkende PATH/PSModulePath of oudere host).
function Get-Sha256Hex {
    param([string]$Path)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $stream = [IO.File]::OpenRead($Path)
        try { return ([BitConverter]::ToString($sha.ComputeHash($stream)) -replace '-', '') }
        finally { $stream.Dispose() }
    } finally { $sha.Dispose() }
}

# Run a native tool without letting its stderr lines terminate the script
# (PS 5.1 turns native stderr into NativeCommandError while the preference is
# 'Stop'). Returns the exit code; all output goes to $LogFile.
function Invoke-Native {
    param([string]$LogFile, [scriptblock]$Command)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $Command 2>&1 | Out-String | Add-Content -LiteralPath $LogFile
        return $LASTEXITCODE
    } finally { $ErrorActionPreference = $prev }
}

# Stages die nog moeten draaien:
$todo = $allStages[$startIdx..($allStages.Count - 1)]

if ($todo.Count -eq 0) { Write-Ck "Alles gedaan (of geen stages geselecteerd). Niets te doen."; return }
Write-Ck "Start Build-2.5.0d. Te draaien: $($todo -join ', ')   (FromStage=$FromStage)"

# ===========================================================================
# STAGE 1 — Provision (Tauri CLI + Inno Setup + 7-Zip)
# ===========================================================================
function Stage-Provision {
    if (Test-Done 'Provision') { Write-Ck "Provision al gedaan - overslaan"; return }

    # --- Tauri CLI ---------------------------------------------------------
    $tauri = Get-Command tauri.cmd -ErrorAction SilentlyContinue
    if (-not $tauri) {
        Write-Ck "Tauri CLI ontbreekt. Installeer: npm install -g @tauri-apps/cli"
        try { npm install -g @tauri-apps/cli 2>&1 | Out-String | Add-Content $LOG; Write-Ck "npm i -g @tauri-apps/cli uitgevoerd" }
        catch { Write-Ck "Tauri CLI installatie mislukt: $_" }
    } else { Write-Ck "Tauri CLI gevonden: $($tauri.Source)" }

    # --- Inno Setup (ISCC) -------------------------------------------------
    $iscc = Find-ISCC $InnoPath
    if (-not $iscc) {
        Write-Ck "Inno Setup ontbreekt. Installeer: https://jrsoftware.org/isdl.php  (of draai met -InnoPath)"
        try { winget install --id JRSoftware.InnoSetup --silent --accept-package-agreements --accept-source-agreements 2>&1 | Out-String | Add-Content $LOG; Write-Ck "winget Inno Setup uitgevoerd" }
        catch { Write-Ck "Inno Setup installatie mislukt: $_" }
    } else { Write-Ck "ISCC gevonden: $iscc" }

    # --- 7-Zip (voor NovaTTS.exe uittrekken uit Tauri NSIS) -----------------
    $seven = Get-Command 7z.exe -ErrorAction SilentlyContinue
    if (-not $seven) {
        Write-Ck "7-Zip ontbreekt. Installeer: https://www.7-zip.org/  (nodig om NovaTTS.exe uit de NSIS-bundel te halen)"
        try { winget install --id.7zip.7zip --silent --accept-package-agreements --accept-source-agreements 2>&1 | Out-String | Add-Content $LOG; Write-Ck "winget 7-Zip uitgevoerd" }
        catch { Write-Ck "7-Zip installatie mislukt: $_" }
    } else { Write-Ck "7z gevonden: $($seven.Source)" }

    Mark-Done 'Provision'
}
function Find-ISCC($hint) {
    if ($hint -and (Test-Path $hint)) { return $hint }
    $candidates = @(
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 7\ISCC.exe"
    )
    # Inno Setup installeert standaard per-user onder LocalAppData; dat vond
    # de oude check niet, waardoor de installer-stage onnodig faalde.
    foreach ($base in @("$env:LOCALAPPDATA\Programs", "$env:ProgramFiles", ${env:ProgramFiles(x86)})) {
        if (-not $base -or -not (Test-Path $base)) { continue }
        foreach ($dir in Get-ChildItem $base -Directory -Filter "Inno Setup*" -ErrorAction SilentlyContinue) {
            $candidates += (Join-Path $dir.FullName "ISCC.exe")
        }
    }
    foreach ($p in $candidates) { if ($p -and (Test-Path $p)) { return $p } }
    $c = Get-Command ISCC -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    return $null
}

# ===========================================================================
# STAGE 2 — Version naar 2.5.0d
# ===========================================================================
function Stage-Version {
    if (Test-Done 'Version') { Write-Ck "Versie al $VER - overslaan"; return }

    # tauri.conf.json (unieke literal vervanging via .Replace -> geen regex)
    $tc = Join-Path "$ROOT/gui/src-tauri" 'tauri.conf.json'
    # Read/write as BOM-free UTF-8: PS 5.1's default ANSI read turns the em
    # dash in the Perfect Cut title into mojibake.
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    $raw = Get-Content $tc -Raw -Encoding UTF8
    $current = [regex]::Match($raw, '"version":\s*"([^"]*)"').Groups[1].Value
    if ($current -eq $TAURI_VER) {
        Write-Ck "tauri.conf.json versie -> $TAURI_VER (al correct)"
    } elseif ($current -in @('2.0.0', '2.5.0d', '2.5.0')) {
        # Oude/ongeldige semver: vervang de eerste version-regel.
        $newRaw = [regex]::Replace($raw, '"version":\s*"[^"]*"', '"version": "' + $TAURI_VER + '"', 1)
        [IO.File]::WriteAllText($tc, $newRaw, $utf8)
        Write-Ck "tauri.conf.json versie -> $TAURI_VER (was $current)"
    } else {
        throw "Onverwachte versie in tauri.conf.json: '$current'"
    }

    # installer/NovaTTS-$VER.iss uit template (unieke literals, .Replace = letterlijke vervanging)
    $tpl = Join-Path "$ROOT/installer" 'NovaTTS-2.5.0c.iss'
    $out = Join-Path "$ROOT/installer" "NovaTTS-$VER.iss"
    if (-not (Test-Path $out)) {
        $raw = Get-Content $tpl -Raw -Encoding UTF8
        $raw = $raw.Replace('#define MyAppVersion "2.5.0c"', '#define MyAppVersion "' + $VER + '"')
        $raw = $raw.Replace('MyPayloadDir "..\.build\payload-2.5.0c"', 'MyPayloadDir "..\.build\' + $VER + '\payload"')
        [IO.File]::WriteAllText($out, $raw, $utf8)
        Write-Ck "Installer-script gemaakt: installer\NovaTTS-$VER.iss"
    } else { Write-Ck "Installer-script bestaat al: $out" }

    Mark-Done 'Version'
}

# ===========================================================================
# STAGE 3 — Scaffold payload uit de bekende goeie 2.5.0c-layout + live-sync
# ===========================================================================
function Sync-PayloadFromLive {
    param([string]$Dst)
    if (-not (Test-Path $Dst)) { throw "Payload ontbreekt: $Dst" }

    # The scaffold is a months-old snapshot. Everything versioned with the app
    # (scripts, docs, config templates and shipped data defaults) must always
    # come from the live tree, regardless of stage markers.
    $pairs = @(
        @("$ROOT\backend\.env.example", (Join-Path $Dst '.env.example')),
        @("$ROOT\backend\.env.example", (Join-Path $Dst 'backend\.env.example')),
        @("$ROOT\.dev\Write-NovaTTSEnv.ps1", (Join-Path $Dst 'Write-NovaTTSEnv.ps1')),
        @("$ROOT\.dev\Install-AITools-Inno.ps1", (Join-Path $Dst 'Install-AITools-Inno.ps1')),
        @("$ROOT\INSTALL.md", (Join-Path $Dst 'INSTALL.md')),
        @("$ROOT\data\emotion_patterns.json", (Join-Path $Dst 'data\emotion_patterns.json')),
        @("$ROOT\data\emotion_aliases.json.example", (Join-Path $Dst 'data\emotion_aliases.json.example')),
        @("$ROOT\data\emotion_sound_map.json.example", (Join-Path $Dst 'data\emotion_sound_map.json.example')),
        @("$ROOT\data\README.md", (Join-Path $Dst 'data\README.md'))
    )
    foreach ($pair in $pairs) {
        if (-not (Test-Path $pair[0])) { throw "Live-bron ontbreekt: $($pair[0])" }
        $parent = Split-Path -Parent $pair[1]
        if (-not (Test-Path $parent)) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
        Copy-Item $pair[0] $pair[1] -Force
    }

    # "NovaTTS (console)" starts backend\run.py from this copy, so the Python
    # sources must match the live backend too (no venv/build/dist/caches/.env).
    $backendDst = Join-Path $Dst 'backend'
    $backendTmp = Join-Path ([IO.Path]::GetTempPath()) "novatts-backend-src-$([Guid]::NewGuid().ToString('N').Substring(0,8))"
    try {
        robocopy "$ROOT\backend" $backendTmp /E /NFL /NDL /NJH /NJS /NP `
            /XD ".venv" "venv" "build" "dist" "__pycache__" ".mypy_cache" ".ruff_cache" ".pytest_cache" `
            /XF ".env" | Out-Null
        if ($LASTEXITCODE -ge 8) { throw "robocopy backend-bron faalde (exit $LASTEXITCODE)" }
        Remove-Item $backendDst -Recurse -Force
        Move-Item $backendTmp $backendDst
    } finally {
        Remove-Item $backendTmp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Stage-Scaffold {
    # No Test-Done short-circuit: re-running the build must refresh the payload
    # from the live tree even when Scaffold.ok is already present.
    $src = Join-Path $ROOT '.build\payload-2.5.0c'
    $dst = Join-Path $CK 'payload'
    if (-not (Test-Path $src)) { throw "Scaffold-bron .build\payload-2.5.0c ontbreekt - kan niet worden gebouwd." }
    # Keep already-built binaries: the 2.5.0c scaffold is months older and must
    # never downgrade a fresh NovaTTS.exe / novatts-backend.exe.
    $keep = Join-Path ([IO.Path]::GetTempPath()) "novatts-payload-bin-$([Guid]::NewGuid().ToString('N').Substring(0,8))"
    New-Item -ItemType Directory -Force -Path $keep | Out-Null
    $bins = @('NovaTTS.exe', 'resources\novatts-backend.exe')
    try {
        foreach ($bin in $bins) {
            $cur = Join-Path $dst $bin
            if (Test-Path $cur) {
                $stash = Join-Path $keep $bin
                New-Item -ItemType Directory -Force -Path (Split-Path -Parent $stash) | Out-Null
                Copy-Item $cur $stash -Force
            }
        }
        if (Test-Path $dst) { Remove-Item $dst -Recurse -Force }
        robocopy $src $dst /E /XF *.ok /XD ".build" | Out-Null
        foreach ($bin in $bins) {
            $stash = Join-Path $keep $bin
            $now = Join-Path $dst $bin
            if ((Test-Path $stash) -and (-not (Test-Path $now) -or (Get-Item $stash).LastWriteTime -gt (Get-Item $now).LastWriteTime)) {
                New-Item -ItemType Directory -Force -Path (Split-Path -Parent $now) | Out-Null
                Copy-Item $stash $now -Force
            }
        }
    } finally {
        Remove-Item $keep -Recurse -Force -ErrorAction SilentlyContinue
    }
    Sync-PayloadFromLive $dst
    Write-Ck "Payload-scaffold + live-sync: $CK\payload ($((Get-ChildItem $dst -Recurse -File -ErrorAction SilentlyContinue | Measure).Count) bestanden)"
    Mark-Done 'Scaffold'
}

# ===========================================================================
# STAGE 4 — Backend exe (PyInstaller, patched config.py -> geen E:\)
# ===========================================================================
function Stage-BackendExe {
    if (Test-Done 'BackendExe') { Write-Ck "Backend-exe al gebouwd - overslaan"; return }

    $py = "$ROOT/backend/.venv/Scripts/python.exe"
    if (-not (Test-Path $py)) {
        Write-Ck "Geen backend/.venv - maak Python 3.11 venv + deps..."
        python -m venv "$ROOT/backend/.venv" | Out-Null
        $pipLog = Join-Path $CK 'pip.log'
        Invoke-Native $pipLog { & $py -m pip install --upgrade pip wheel setuptools } | Out-Null
        Invoke-Native $pipLog { & $py -m pip install -r "$ROOT/backend/requirements.txt" } | Out-Null
        Get-Content $pipLog -ErrorAction SilentlyContinue | Add-Content $LOG
        Write-Ck "venv + requirements geinstalleerd"
    } else { Write-Ck "backend/.venv bestaat al" }

    # Freeze from the live spec in backend/. Never reuse the scaffolded
    # payload spec: it can be months old and would ship stale API routes.
    $spec = "$ROOT/backend/Novabackend.spec"
    if (-not (Test-Path $spec)) { throw "PyInstaller-spec ontbreekt: $spec" }

    # Freeze (kan 5-15 min duren). PyInstaller must be awaited: the old
    # Process.Start variant returned immediately and checked for the exe
    # before it existed.
    Write-Ck "PyInstaller-freeze: backend/Novabackend.spec ..."
    # Native stderr lines (PyInstaller logs INFO to stderr) turn into
    # terminating NativeCommandError records while ErrorActionPreference is
    # 'Stop'. Redirect all streams to a file and judge success by exit code.
    $freezeLog = Join-Path $CK 'pyinstaller.log'
    Push-Location "$ROOT/backend"
    try {
        $freezeCode = Invoke-Native $freezeLog { & $py -m PyInstaller $spec --noconfirm --distpath "$ROOT/backend/dist" --workpath "$ROOT/backend/build" }
    } finally { Pop-Location }
    Get-Content $freezeLog -ErrorAction SilentlyContinue | Add-Content $LOG
    if ($freezeCode -ne 0) { throw "PyInstaller faalde (exit $freezeCode). Zie $freezeLog" }

    $exe = "$ROOT/backend/dist/novatts-backend.exe"
    if (-not (Test-Path $exe)) { throw "novatts-backend.exe niet gegenereerd in backend\dist\" }
    Write-Ck "PyInstaller completed successfully: $exe ($((Get-Item $exe).Length) bytes)"

    # Plaats in payload resources/
    $destExe = "$CK/payload/resources/novatts-backend.exe"
    Copy-Item $exe $destExe -Force
    Write-Ck "resources/novatts-backend.exe -> $((Get-Item $destExe).Length) bytes (from live spec)"
    Mark-Done 'BackendExe'
}

# ===========================================================================
# STAGE 5 — GUI exe (Tauri release-build + NovaTTS.exe uittrekken)
# ===========================================================================
function Stage-GuiExe {
    if (Test-Done 'GuiExe') { Write-Ck "GUI-exe al gebouwd - overslaan"; return }

    # Fallback: laatste Tauri-release-build hergebruiken (GUI niet opnieuw bouwen)?
    if ($ReuseGui) {
        $old = Join-Path $CK 'payload\NovaTTS.exe'
        $srcGui = Join-Path $ROOT 'gui\src-tauri\target\release\novatts-gui.exe'
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $old) | Out-Null
        if (Test-Path $srcGui) {
            Copy-Item $srcGui $old -Force
        } elseif (-not (Test-Path $old)) {
            Copy-Item (Join-Path "$ROOT\.build\payload-2.5.0c" 'NovaTTS.exe') $old -Force
        }
        Write-Ck "ReuseGui: NovaTTS.exe uit de laatste Tauri-release-build hergebruikt (GUI NIET herbuilden)"
        Mark-Done 'GuiExe'
        return
    }

    # Frontend bouwen (tauri doet dit automatisch, expliciet voor de zekerheid)
    Write-Ck "Frontend build: npm run build ..."
    Push-Location ($ROOT + '/gui')
    try {
        $npmCode = Invoke-Native (Join-Path $CK 'npm-build.log') { npm run build }
    } finally { Pop-Location }
    Get-Content (Join-Path $CK 'npm-build.log') -ErrorAction SilentlyContinue | Add-Content $LOG
    if ($npmCode -ne 0) { throw "npm run build faalde (exit $npmCode). Zie .build\2.5.0d\npm-build.log" }

    # Tauri release-build -> NSIS installer
    Write-Ck "Tauri release-build (cargo, kan lang duren)..."
    Push-Location ($ROOT + '/gui')
    try {
        $tauriCode = Invoke-Native (Join-Path $CK 'tauri-build.log') { npm run tauri -- build --ci --config src-tauri/tauri.release.json }
    } finally { Pop-Location }
    Get-Content (Join-Path $CK 'tauri-build.log') -ErrorAction SilentlyContinue | Add-Content $LOG
    if ($tauriCode -ne 0) { throw "Tauri build faalde (exit $tauriCode). Zie .build\2.5.0d\tauri-build.log" }

    $nsis = "$ROOT/gui/src-tauri/target/release/bundle/nsis/NovaTTS_${TAURI_VER}_x64-setup.exe"
    if (-not (Test-Path $nsis)) { throw "NSIS-installer niet gevonden: $nsis - controleer de tauri build-output." }
    Write-Ck "NSIS-installer: $nsis ($((Get-Item $nsis).Length) bytes)"

    # NovaTTS.exe uittrekken uit de Inno/NSIS-bundel (7-Zip ondersteunt Inno)
    $stage = Join-Path ([System.IO.Path]::GetTempPath()) "novatts-gui-$([Guid]::NewGuid().ToString('N').Substring(0,8))"
    New-Item -ItemType Directory -Force -Path $stage | Out-Null
    try {
        if ($SevenZipPath) { $seven = $SevenZipPath } else { $seven = (Get-Command 7z.exe -ErrorAction SilentlyContinue).Source }
        if (-not $seven) { throw "7-Zip ontbreekt en geen pad gegeven - kan NovaTTS.exe niet uittrekken." }
        Write-Ck "Uittrekken NovaTTS.exe via 7z ..."
        # De Tauri/NSIS-bundel bewaart de binary onder de Cargo-naam
        # (novatts-gui.exe), niet onder productName. Vroeger werd hier op
        # 'app\NovaTTS.exe' gezocht, waardoor de build altijd strandde.
        $sevenCode = Invoke-Native (Join-Path $CK '7z-extract.log') { & $seven x -y $nsis "novatts-gui.exe" -o"$stage" }
        if ($sevenCode -ne 0) { throw "7z uitpakken faalde (exit $sevenCode). Zie .build\2.5.0d\7z-extract.log" }
        $guiExe = Join-Path $stage 'novatts-gui.exe'
        if (-not (Test-Path $guiExe)) { throw "novatts-gui.exe niet gevonden na uittrekken: $guiExe" }
        Copy-Item $guiExe (Join-Path "$CK\payload" 'NovaTTS.exe') -Force
        Write-Ck "NovaTTS.exe -> payload ($((Get-Item (Join-Path "$CK\payload" 'NovaTTS.exe')).Length) bytes, versie $VER)"
    } finally { Remove-Item -Recurse -Force $stage -ErrorAction SilentlyContinue }

    Mark-Done 'GuiExe'
}

# ===========================================================================
# STAGE 6 — Payload verifiëren (verboden dirs/Bestanden + binaries)
# ===========================================================================
function Stage-VerifyPayload {
    if (Test-Done 'VerifyPayload') { Write-Ck "Payload al geverifieerd - overslaan"; return }

    $p = Join-Path $CK 'payload'
    $forbidden = @('.venv','node_modules','target','__pycache__','.mypy_cache','.ruff_cache','.pytest_cache','cache','Output')
    foreach ($d in $forbidden) { if (Test-Path (Join-Path $p "$d")) { throw "Verboden dir in payload: $d" } }
    if (Test-Path (Join-Path $p 'backend\.env')) { throw "backend\.env mag niet in de payload zitten." }
    foreach ($req in @('NovaTTS.exe','resources\novatts-backend.exe','Run-Install-AITools.cmd','Start-NovaTTS.cmd','Write-NovaTTSEnv.ps1','installer\novatts.ico','.env.example')) {
        if (-not (Test-Path (Join-Path $p "$req"))) { throw "Ontbrekend payload-bestand: $req" }
    }
    # binaries nieuwer dan scaffold (beweegt dat ze echt herbuild zijn)
    $now = [DateTime]::Now
    foreach ($b in @('NovaTTS.exe','resources\novatts-backend.exe')) {
        $mt = (Get-Item (Join-Path $p "$b")).LastWriteTime
        if ($mt -lt $now.AddMinutes(-30)) { Write-Ck "Waarschuwing: $b lijkt niet herbuild ($((Get-Item (Join-Path $p $b)).Length) bytes)" }
    }
    # .env.example BOM-vrij + geen developerpaden baked in
    $envFiles = @((Join-Path $p '.env.example'), (Join-Path $p 'backend\.env.example'))
    foreach ($envFile in $envFiles) {
        if (-not (Test-Path $envFile)) { continue }
        $bytes = [IO.File]::ReadAllBytes($envFile)
        if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) {
            throw "$envFile begint met een UTF-8 BOM."
        }
        $ex = Get-Content $envFile -Raw -Encoding UTF8
        if ($ex -match '(?i)([A-Z]:\\\\(Projects|!!Scripts|Temp|Users\\\\BoBo)|Samples_Clone|LLM''s)') {
            throw "$envFile bevat nog een gehardcodeerd developepad."
        }
    }
    # Vangnet: geen enkele live-gesynchroniseerde default mag achterblijven op
    # een oude scaffold-versie (dit is precies wat de emotion-bug veroorzaakte).
    $livePairs = @(
        @("$ROOT\backend\.env.example", '.env.example'),
        @("$ROOT\backend\.env.example", 'backend\.env.example'),
        @("$ROOT\.dev\Write-NovaTTSEnv.ps1", 'Write-NovaTTSEnv.ps1'),
        @("$ROOT\.dev\Install-AITools-Inno.ps1", 'Install-AITools-Inno.ps1'),
        @("$ROOT\INSTALL.md", 'INSTALL.md'),
        @("$ROOT\data\emotion_patterns.json", 'data\emotion_patterns.json'),
        @("$ROOT\data\emotion_aliases.json.example", 'data\emotion_aliases.json.example'),
        @("$ROOT\data\emotion_sound_map.json.example", 'data\emotion_sound_map.json.example'),
        @("$ROOT\data\README.md", 'data\README.md'),
        @("$ROOT\backend\novatts\emotions.py", 'backend\novatts\emotions.py'),
        @("$ROOT\backend\novatts\text_clean.py", 'backend\novatts\text_clean.py'),
        @("$ROOT\backend\novatts\config.py", 'backend\novatts\config.py'),
        @("$ROOT\backend\novatts\main.py", 'backend\novatts\main.py')
    )
    foreach ($pair in $livePairs) {
        $cand = Join-Path $p $pair[1]
        if (-not (Test-Path $cand) -or (Get-Sha256Hex $cand) -ne (Get-Sha256Hex $pair[0])) {
            throw "Payloadbestand is niet actueel t.o.v. de live tree: $($pair[1])"
        }
    }

    Write-Ck "Payload OK: $($forbidden.Count) verboden dirs afwezig, binaries aanwezig, .env.example schoon en $($livePairs.Count) live-defaults hash-gelijk"
    Mark-Done 'VerifyPayload'
}

# ===========================================================================
# STAGE 7 — Inno Setup compileren -> setup.exe
# ===========================================================================
function Stage-CompileInno {
    if (Test-Done 'CompileInno') { Write-Ck "Setup al gebouwd - overslaan"; return }
    $iscc = Find-ISCC $InnoPath
    if (-not $iscc) { throw "ISCC niet gevonden - installeer Inno Setup of draai met -InnoPath." }
    Write-Ck "ISCC: $iscc"
    $isccCode = Invoke-Native (Join-Path $CK 'iscc.log') { & $iscc ($ROOT + '/installer/NovaTTS-' + $VER + '.iss') }
    Get-Content (Join-Path $CK 'iscc.log') -ErrorAction SilentlyContinue | Add-Content $LOG
    if ($isccCode -ne 0) { throw "ISCC faalde (exit $isccCode). Zie .build\2.5.0d\iscc.log" }
    $setup = Get-ChildItem ($ROOT + '/dist-installer/NovaTTS-Setup-' + $VER + '.exe') -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $setup) { throw "Setup-exe niet gevonden in dist-installer\" }
    Write-Ck "Setup EXE klaar: $($setup.FullName) ($($setup.Length) bytes)"
    Mark-Done 'CompileInno'
}

# ===========================================================================
# STAGE 8 — Finale verificatie (SHA + inhoud)
# ===========================================================================
function Stage-FinalVerify {
    if (Test-Done 'FinalVerify') { Write-Ck "Finale verificatie al gedaan - overslaan"; return }
    $setup = Get-ChildItem ($ROOT + '/dist-installer/NovaTTS-Setup-' + $VER + '.exe') -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $setup) { throw "Geen NovaTTS-Setup-$VER.exe in dist-installer\" }

    $sha = (Get-Sha256Hex $setup.FullName).Substring(0,32)
    Write-Ck "SHA256 (32 hex): $($sha)"
    Add-Content $LOG -Value ("[verify] SHA256=$sha" ) -Encoding UTF8

    # Inhoudscontrole: de payload die in de setup is gestopt moet compleet zijn.
    # (7-Zip kan een Inno Setup-exe niet uitpakken, dus controleren we de
    #  payload-map die ISCC heeft ingepakt en of de setup nieuwer is.)
    Write-Ck "Inhoudscontrole (payload die in de setup zit)..."
    $p = Join-Path $CK 'payload'
    $missing = @()
    foreach ($req in @('NovaTTS.exe','resources\novatts-backend.exe','Run-Install-AITools.cmd','Write-NovaTTSEnv.ps1')) {
        $full = Join-Path $p $req
        if (Test-Path $full) { Write-Ck "  OK  $req ($((Get-Item $full).Length) bytes)" } else { $missing += $req }
    }
    if ($missing.Count -gt 0) { throw "Payload mist bestanden: $($missing -join ', ')" }

    $newestPayload = Get-ChildItem $p -Recurse -File | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($newestPayload -and $setup.LastWriteTime -lt $newestPayload.LastWriteTime) {
        throw "Setup-exe is ouder dan de payload ($($newestPayload.Name)) - opnieuw compileren."
    }
    Write-Ck "Setup bevat de nieuwste payload (setup $($setup.LastWriteTime), payload $($newestPayload.LastWriteTime))"

    # Versie in setup-exe header controleren (NSIS/Inno slaat AppVersion in)
    Add-Content $LOG -Value ("[verify] Setup: $($setup.FullName), $(($setup.Length)/1MB).MB") -Encoding UTF8
    Write-Ck "Finale verificatie VOLTOOID -> dist-installer\NovaTTS-Setup-$VER.exe"
    Mark-Done 'FinalVerify'
}

# ===========================================================================
# Uitvoering
# ===========================================================================
# Bij -FromStage na Scaffold (bijv. alleen CompileInno) draait Stage-Scaffold
# niet; sync dan alsnog de live bestanden voordat de payload wordt ingepakt.
if ('Scaffold' -notin $todo -and (Test-Path (Join-Path $CK 'payload'))) {
    Sync-PayloadFromLive (Join-Path $CK 'payload')
}

$script:buildFailed = $false
for ($i = 0; $i -lt $todo.Count; $i++) {
    $name = $todo[$i]
    try {
        Write-Ck "`n========== STAGE: $name =========="
        & ("Stage-" + $name)
    } catch {
        Write-Ck "STAGE '$name' MISLUKKT: $_" -ForegroundColor Red
        Add-Content $LOG -Value ("[ERROR] stage=$name msg=$($_.Exception.Message)" ) -Encoding UTF8
        $script:buildFailed = $true
        break
    }
}

Write-Ck "`n=== Build-2.5.0d klaar (of gestopt op eerste mislukte stage). Log: $LOG ==="
if ($script:buildFailed) {
    Write-Ck "Build MISLUKT - zie $LOG" -ForegroundColor Red
    exit 1
}
if (Test-Path ($ROOT + '/dist-installer/NovaTTS-Setup-$VER.exe')) {
    Write-Ck "Resultaat: dist-installer/NovaTTS-Setup-$VER.exe" -ForegroundColor Green
}
