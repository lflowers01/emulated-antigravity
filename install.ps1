# Emulated Antigravity installer (Windows 10/11).
# One command (PowerShell):
#   irm https://raw.githubusercontent.com/lflowers01/emulated-antigravity/main/install.ps1 | iex
# Re-running it updates an existing install and keeps your sign-in.
# Unofficial student project; not affiliated with Purdue University or Google.
param(
    [string]$Dir,
    [ValidateSet('', 'firefox', 'msedge', 'chrome')][string]$Browser,
    [switch]$Update,
    [switch]$NonInteractive
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # also makes downloads much faster in Windows PowerShell 5.1
# Windows PowerShell 5.1 on older Windows 10 may not offer TLS 1.2 by default; GitHub and python.org require it
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$Repo = 'lflowers01/emulated-antigravity'
$Dir = if ($Dir) { $Dir } elseif ($env:EMULATED_ANTIGRAVITY_DIR) { $env:EMULATED_ANTIGRAVITY_DIR } else { Join-Path $env:LOCALAPPDATA 'EmulatedAntigravity' }
$isUpdate = [bool]($Update -or $env:EMULATED_ANTIGRAVITY_UPDATE -eq '1')
$isNonInteractive = [bool]($NonInteractive -or $env:EMULATED_ANTIGRAVITY_NONINTERACTIVE -eq '1' -or -not [Environment]::UserInteractive)

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Yellow }
function Done($msg) { Write-Host "    $msg" -ForegroundColor DarkGray }
function Fail($msg) { Write-Host "`nInstall failed: $msg" -ForegroundColor Red; throw $msg }

function Read-JsonUtf8([string]$Path) {
    if (-not (Test-Path $Path)) { return $null }
    try {
        $raw = (Get-Content $Path -Raw -Encoding UTF8).TrimStart([char]0xFEFF)
        if (-not $raw) { return $null }
        return ($raw | ConvertFrom-Json)
    } catch { return $null }
}

function Move-FileAtomic([string]$TempPath, [string]$Destination) {
    $lastErr = $null
    for ($i = 0; $i -lt 5; $i++) {
        try {
            if ([System.IO.File]::Exists($Destination)) {
                [System.IO.File]::Replace($TempPath, $Destination, [System.Management.Automation.Language.NullString]::Value, $true)
            } else {
                [System.IO.File]::Move($TempPath, $Destination)
            }
            return
        } catch {
            $lastErr = $_
            Start-Sleep -Milliseconds 100
        }
    }
    throw $lastErr
}

function Write-TextAtomic([string]$Path, [string]$Content) {
    $parent = Split-Path -Parent $Path
    if ($parent -and -not (Test-Path $parent)) { New-Item -ItemType Directory -Force $parent | Out-Null }
    $tmpPath = "$Path.tmp-" + [guid]::NewGuid().ToString('N')
    try {
        [System.IO.File]::WriteAllText($tmpPath, $Content, (New-Object System.Text.UTF8Encoding($false)))
        Move-FileAtomic $tmpPath $Path
    } finally {
        if (Test-Path $tmpPath) { Remove-Item $tmpPath -Force -ErrorAction SilentlyContinue }
    }
}

function Copy-FileAtomic([string]$Source, [string]$Destination) {
    $parent = Split-Path -Parent $Destination
    if ($parent -and -not (Test-Path $parent)) { New-Item -ItemType Directory -Force $parent | Out-Null }
    $tmpPath = "$Destination.tmp-" + [guid]::NewGuid().ToString('N')
    try {
        [System.IO.File]::Copy($Source, $tmpPath, $true)
        Move-FileAtomic $tmpPath $Destination
    } finally {
        if (Test-Path $tmpPath) { Remove-Item $tmpPath -Force -ErrorAction SilentlyContinue }
    }
}

function Copy-TreeAtomic([string]$Source, [string]$Destination) {
    if (Test-Path $Source -PathType Leaf) {
        Copy-FileAtomic $Source $Destination
        return
    }
    New-Item -ItemType Directory -Force $Destination | Out-Null
    $root = (Get-Item $Source).FullName.TrimEnd('\')
    Get-ChildItem -Path $root -Recurse -File | ForEach-Object {
        $rel = $_.FullName.Substring($root.Length).TrimStart('\')
        Copy-FileAtomic $_.FullName (Join-Path $Destination $rel)
    }
}

function Start-DetachedProcess([string]$CommandLine, [string]$WorkingDirectory, [switch]$Hidden) {
    $startup = New-CimInstance -ClassName Win32_ProcessStartup -Property @{ ShowWindow = [uint16]$(if ($Hidden) { 0 } else { 1 }) } -ClientOnly
    $res = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine = $CommandLine
        CurrentDirectory = $WorkingDirectory
        ProcessStartupInformation = $startup
    }
    if ($res.ReturnValue -ne 0) { throw "Win32_Process.Create failed ($($res.ReturnValue))" }
    return [int]$res.ProcessId
}

function Test-FileLocked([string]$Path) {
    if (-not (Test-Path $Path)) { return $false }
    try {
        $fs = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
        $fs.Close()
        return $false
    } catch [System.IO.FileNotFoundException] {
        return $false
    } catch {
        return $true
    }
}

function Get-ProfileLockFile([string]$ProfilePath, [string]$BrowserName) {
    $name = if ($BrowserName -eq 'firefox') { 'parent.lock' } else { 'lockfile' }
    return (Join-Path $ProfilePath $name)
}

function Test-ConnectorBusy($Health) {
    if (-not $Health) { return $false }
    if ($Health.busy -and [int]$Health.busy -gt 0) { return $true }
    if ($Health.busy_subagents -and [int]$Health.busy_subagents -gt 0) { return $true }
    if ($Health.inflight_tags) {
        foreach ($p in $Health.inflight_tags.PSObject.Properties) {
            if ($p.Value -and [int]$p.Value -gt 0) { return $true }
        }
    }
    if ($Health.inflight_conversations) {
        if (@($Health.inflight_conversations.PSObject.Properties).Count -gt 0) { return $true }
    }
    if ($Health.recent_conversations) {
        $nowEpoch = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
        foreach ($p in $Health.recent_conversations.PSObject.Properties) {
            $rc = $p.Value
            if ($rc -and $rc.last_stop_kind -eq 'tool_call' -and $null -ne $rc.last_activity_ts) {
                if (($nowEpoch - [double]$rc.last_activity_ts) -lt 600) { return $true }
            }
        }
    }
    return $false
}

function Get-ZipCommitSha([string]$ZipPath) {
    try {
        $bytes = [System.IO.File]::ReadAllBytes($ZipPath)
        $take = [Math]::Min(128, $bytes.Length)
        if ($take -lt 40) { return $null }
        $tail = [System.Text.Encoding]::ASCII.GetString($bytes, $bytes.Length - $take, $take)
        if ($tail -match '([0-9a-fA-F]{40})\s*$') { return $Matches[1].ToLowerInvariant() }
    } catch {}
    return $null
}

Write-Host "Emulated Antigravity: Gemini Enterprise models in Google Antigravity" -ForegroundColor White
Write-Host "Unofficial student project. Not affiliated with Purdue University or Google." -ForegroundColor DarkGray
Write-Host "Install folder: $Dir" -ForegroundColor DarkGray

# --- 1. Python 3.10+ -----------------------------------------------------------------------
function Find-Python {
    # returns the full path of a python.exe >= 3.10 (skips the Microsoft Store stub)
    $ErrorActionPreference = 'Continue'  # 5.1 turns a candidate's stderr output into a terminating error under 'Stop'
    $candidates = New-Object System.Collections.Generic.List[string]
    foreach ($cmd in @('py', 'python')) {
        $c = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($c -and $c.Source -notlike '*WindowsApps*') { $candidates.Add($c.Source) }
    }
    Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe" -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending | ForEach-Object { $candidates.Add($_.FullName) }
    foreach ($exe in $candidates) {
        $pyArgs = @(); if ($exe -like '*\py.exe') { $pyArgs = @('-3') }
        try {
            $out = @(& $exe @pyArgs -c "import sys; print(sys.executable); print(sys.version_info >= (3, 10))" 2>$null)
            if ($LASTEXITCODE -eq 0 -and $out.Count -ge 2 -and $out[1] -eq 'True') { return $out[0] }
        } catch {}
    }
    return $null
}

Step "Checking Python"
$Python = Find-Python
if (-not $Python) {
    Done "Python 3.10+ not found; installing Python 3.12 for this user with winget..."
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements | Out-Host
    } else {  # no winget (e.g. Windows Sandbox, some LTSC builds): official python.org installer, per-user
        $pyTmp = Join-Path $env:TEMP ("emulated-antigravity-py-" + [guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Force $pyTmp | Out-Null
        try {
            $pyExe = Join-Path $pyTmp 'python-3.12.10-amd64.exe'
            $pySha256 = '67B5635E80EA51072B87941312D00EC8927C4DB9BA18938F7AD2D27B328B95FB'
            Invoke-WebRequest 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' -OutFile $pyExe -UseBasicParsing
            $actualHash = (Get-FileHash -Path $pyExe -Algorithm SHA256).Hash
            if ($actualHash -ne $pySha256) { Fail "Python installer SHA-256 mismatch (expected $pySha256, got $actualHash)." }
            $sig = Get-AuthenticodeSignature -FilePath $pyExe
            if ($sig.Status -ne 'Valid' -or -not $sig.SignerCertificate -or $sig.SignerCertificate.Subject -notlike '*Python Software Foundation*') {
                Fail "Python installer Authenticode signature verification failed (Status=$($sig.Status))."
            }
            $p = Start-Process $pyExe -ArgumentList '/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_test=0' -Wait -PassThru
            if ($p.ExitCode -ne 0) { Fail "Python installer exited with code $($p.ExitCode)." }
        } finally {
            if (Test-Path $pyTmp) { Remove-Item $pyTmp -Recurse -Force -ErrorAction SilentlyContinue }
        }
    }
    $Python = Find-Python
    if (-not $Python) { Fail "Python installed but not found. Open a new PowerShell window and run the installer again." }
}
Done "Python: $Python"

# --- 2. Get the code -----------------------------------------------------------------------
Step "Downloading Emulated Antigravity"
New-Item -ItemType Directory -Force $Dir | Out-Null
$src = $null; $ver = $null; $tmp = $null
try {
$gh = [bool](Get-Command gh -ErrorAction SilentlyContinue)
# the tray's "Update" button sets EMULATED_ANTIGRAVITY_UPDATE=1 (or -Update) so the copy in the install folder downloads the new code
if (-not $isUpdate -and $PSScriptRoot -and (Test-Path (Join-Path $PSScriptRoot 'gemproxy.py'))) {
    $src = $PSScriptRoot   # running from a cloned/unzipped copy
    Done "Using local copy at $src"
    if (Get-Command git -ErrorAction SilentlyContinue) { $ver = (cmd /c "git -C `"$src`" rev-parse HEAD 2>nul") }
} else {
    $tmp = Join-Path $env:TEMP ("emulated-antigravity-" + [guid]::NewGuid())
    New-Item -ItemType Directory -Force $tmp | Out-Null
    $zip = Join-Path $tmp 'src.zip'
    try {
        Invoke-WebRequest "https://github.com/$Repo/archive/refs/heads/main.zip" -OutFile $zip -UseBasicParsing
        try { $ver = (Invoke-RestMethod "https://api.github.com/repos/$Repo/commits/main" -Headers @{ Accept = 'application/vnd.github.sha' }) } catch {}
        if (-not $ver) { $ver = Get-ZipCommitSha $zip }
        if (-not $ver -and (Get-Command git -ErrorAction SilentlyContinue)) {
            $ls = (cmd /c "git ls-remote https://github.com/$Repo.git refs/heads/main 2>nul")
            if ("$ls" -match '^([0-9a-fA-F]{40})\b') { $ver = $Matches[1].ToLowerInvariant() }
        }
        if (-not $ver -and $gh) { $ver = (cmd /c "gh api repos/$Repo/commits/main --jq .sha 2>nul") }
    } catch {  # private repo: download with the GitHub CLI's sign-in (cmd's > keeps the zip's bytes intact)
        if (-not $gh) { Fail "Couldn't download from GitHub. The repo is private: install the GitHub CLI (winget install GitHub.cli), run 'gh auth login', then run this again." }
        cmd /c "gh api repos/$Repo/zipball/main > `"$zip`" 2>nul"
        if ($LASTEXITCODE -ne 0) { Fail "Couldn't download with the GitHub CLI. Run 'gh auth login' with the GitHub account that was given access, then run this again." }
        $ver = (cmd /c "gh api repos/$Repo/commits/main --jq .sha 2>nul")
        if (-not $ver) { $ver = Get-ZipCommitSha $zip }
    }
    Expand-Archive $zip -DestinationPath $tmp -Force
    $src = (Get-ChildItem $tmp -Directory | Select-Object -First 1).FullName
}

# --- 3. Check the browser before stopping or replacing the existing connector ----------------
Step "Testing the connector browser in a temporary profile"
$cfgPath = Join-Path $Dir 'config.json'
$previous = Read-JsonUtf8 $cfgPath
$oldBrowser = if ($previous -and $previous.browser) { $previous.browser } elseif (Test-Path (Join-Path $Dir 'profile')) { 'firefox' } elseif (Test-Path (Join-Path $Dir 'profile-chrome')) { 'chrome' } elseif (Test-Path (Join-Path $Dir 'profile-msedge')) { 'msedge' } else { $null }
$oldProfileDir = if (-not $oldBrowser) { $null } elseif ($oldBrowser -eq 'firefox') { 'profile' } else { "profile-$oldBrowser" }
$hasSignedInProfile = [bool]($oldBrowser -and $previous -and $previous.app_url -and $oldProfileDir -and (Test-Path (Join-Path $Dir $oldProfileDir)))
$requested = if ($Browser) { $Browser } else { $env:EMULATED_ANTIGRAVITY_BROWSER }
$validBrowsers = @('firefox', 'msedge', 'chrome')
if ($requested -and $requested -cnotin $validBrowsers) { Fail "Choose firefox, msedge or chrome." }
& $Python -m pip install --user --disable-pip-version-check -q "playwright>=1.45" imageio-ffmpeg | Out-Host
if ($LASTEXITCODE -ne 0) { Fail "pip install playwright imageio-ffmpeg failed" }

function Select-ConnectorBrowser {
    # Respect an explicit choice. Otherwise retain a working profile, or prefer Chrome/Edge before Firefox on fresh installs.
    $pin = [bool](Get-Variable -Name pinExisting -ValueOnly -ErrorAction SilentlyContinue)
    $defaultOrder = if ($oldBrowser -and $pin) { @($oldBrowser) } elseif ($oldBrowser) { @($oldBrowser, 'chrome', 'msedge', 'firefox') } else { @('chrome', 'msedge', 'firefox') }
    $order = if ($requested) { @($requested) } else { $defaultOrder | Select-Object -Unique }
    foreach ($candidate in $order) {
        if ($candidate -cnotin $validBrowsers) { continue }
        if ($candidate -eq 'firefox') {
            & $Python -m playwright install firefox | Out-Host
            if ($LASTEXITCODE -ne 0) { continue }
        }
        & $Python (Join-Path $src 'gemproxy.py') browser-check $candidate | Out-Host
        if ($LASTEXITCODE -eq 0) { return $candidate }
        Done "$candidate could not launch. This check does not change Windows security settings."
    }
    if ($oldBrowser -and $pin -and -not $requested) {
        Fail "Existing signed-in browser '$oldBrowser' failed startup check. Refusing to switch browsers and wipe your signed-in profile. Re-run with -Browser <chrome|msedge|firefox> (or EMULATED_ANTIGRAVITY_BROWSER) to switch intentionally."
    }
    Fail "No compatible browser started. Keep Smart App Control on. Ask IT for an approved Microsoft Edge or Google Chrome installation and check the Windows Code Integrity log."
}
$pinExisting = [bool]($hasSignedInProfile -and (-not $requested) -and ($isNonInteractive -or $isUpdate -or $oldBrowser -ne 'firefox'))
$browser = Select-ConnectorBrowser
Done "Selected browser: $browser"

# --- 4. Replace files only after a successful launch -----------------------------------------
$existingPort = if ($previous -and $previous.port) { [int]$previous.port } else { 48765 }
$endpoint = "http://127.0.0.1:$existingPort"
$health = $null
try { $health = Invoke-RestMethod "$endpoint/health" -TimeoutSec 3 } catch {
    # An unresponsive port is not evidence that the connector has stopped.
    if ([System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
        Where-Object { $_.Port -eq $existingPort }) {
        Fail "The connector port is occupied but its health could not be verified. No service was stopped."
    }
}
if ($health -and ((Test-ConnectorBusy $health) -or -not $health.dir -or $health.dir.TrimEnd('\') -ne $Dir.TrimEnd('\'))) {
    Fail "The connector is busy (active requests, subagents, or recent tool calls) or the port belongs to a different installation. Leave it running and update when idle."
}

$profileDir = if ($browser -eq 'firefox') { 'profile' } else { "profile-$browser" }
$targetProfilePath = Join-Path $Dir $profileDir
$dirNorm = $Dir.TrimEnd('\')
$procs = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
foreach ($proc in $procs) {
    $cmd = $proc.CommandLine
    if (-not $cmd) { continue }
    if ($proc.Name -match '^pythonw?\.exe$' -and $cmd -like '*gemproxy.py*' -and $cmd -match '(?i)\blogin\b' -and $cmd.IndexOf($dirNorm, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
        Fail "An interactive sign-in ('gemproxy.py login') is currently running for $Dir. Finish or close it before updating."
    }
}
if (-not $health -or ($oldProfileDir -and $profileDir -ne $oldProfileDir)) {
    $lockFile = Get-ProfileLockFile $targetProfilePath $browser
    $browserHolding = $false
    foreach ($proc in $procs) {
        $cmd = $proc.CommandLine
        if ($cmd -and $proc.Name -match '^(firefox|chrome|msedge)\.exe$' -and $cmd.IndexOf($targetProfilePath, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
            $browserHolding = $true; break
        }
    }
    if ($browserHolding -or (Test-FileLocked $lockFile)) {
        Fail "Browser profile '$targetProfilePath' is locked by another process. Close the browser using it and run the installer again."
    }
}

Step "Stopping the previous copy if running"
Get-Process EmulatedAntigravityTray -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -eq (Join-Path $Dir 'EmulatedAntigravityTray.exe') } |
    Stop-Process -Force -PassThru -ErrorAction SilentlyContinue |
    Wait-Process -Timeout 5 -ErrorAction SilentlyContinue
if ($health) {
    try {
        Invoke-WebRequest -Method Post -Uri "$endpoint/shutdown" -UseBasicParsing -TimeoutSec 5 | Out-Null
    } catch {
        $statusCode = $null
        if ($_.Exception.Response) { try { $statusCode = [int]$_.Exception.Response.StatusCode } catch {} }
        if ($statusCode -eq 409) {
            Fail "The connector became busy before shutdown (HTTP 409). Leave it running and update when idle."
        }
        throw
    }
    $stopped = $false
    $deadline = [DateTime]::UtcNow.AddSeconds(8)
    while ([DateTime]::UtcNow -lt $deadline) {
        $listening = [bool]([System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
            Where-Object { $_.Port -eq $existingPort })
        if (-not $listening) {
            try { $null = Invoke-RestMethod "$endpoint/health" -TimeoutSec 1 } catch { $stopped = $true; break }
        }
        Start-Sleep -Milliseconds 250
    }
    if (-not $stopped) {
        Fail "The connector did not finish shutting down within 8 seconds. Leave it running and update when idle."
    }
    if ($oldProfileDir) {
        $oldLock = Get-ProfileLockFile (Join-Path $Dir $oldProfileDir) $oldBrowser
        $lockDeadline = [DateTime]::UtcNow.AddSeconds(5)
        while ([DateTime]::UtcNow -lt $lockDeadline -and (Test-FileLocked $oldLock)) {
            Start-Sleep -Milliseconds 250
        }
    }
}
if ($src.TrimEnd('\') -ne $Dir.TrimEnd('\')) {
    foreach ($item in @('gemproxy.py', 'EmulatedAntigravityTray.cs', 'agy-settings.json', 'README.md', 'LICENSE', 'install.ps1', 'assets', 'docs')) {
        $p = Join-Path $src $item
        if (Test-Path $p) { Copy-TreeAtomic $p (Join-Path $Dir $item) }
    }
    $testsDir = Join-Path $Dir 'tests'
    New-Item -ItemType Directory -Force $testsDir | Out-Null
    foreach ($pat in @('tests\*.py', 'tests\*.ps1')) {
        Get-ChildItem -Path (Join-Path $src $pat) -File -ErrorAction SilentlyContinue | ForEach-Object {
            Copy-FileAtomic $_.FullName (Join-Path $testsDir $_.Name)
        }
    }
}
if ($ver -and ("$ver".Trim() -match '^[0-9a-fA-F]{40}$')) {
    Write-TextAtomic (Join-Path $Dir 'version.txt') ("$ver".Trim() + "`n")
}  # the tray compares it with GitHub
Done "Files in $Dir"
} finally {
    if ($tmp -and (Test-Path $tmp)) { Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue }
}

# --- 5. Antigravity CLI (agy) --------------------------------------------------------------
Step "Checking the Antigravity CLI (agy)"
function Find-Agy {
    $p = Join-Path $env:LOCALAPPDATA 'agy\bin\agy.exe'
    if (Test-Path $p) { return $p }
    $c = Get-Command agy -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    return $null
}
$Agy = Find-Agy
if (-not $Agy) {
    Done "Not found; running Google's official installer (https://antigravity.google/cli/install.ps1)..."
    Invoke-RestMethod https://antigravity.google/cli/install.ps1 | Invoke-Expression
    $Agy = Find-Agy
    if (-not $Agy) { Fail "Antigravity CLI install did not produce agy.exe. Install it from https://antigravity.google and run this again." }
}
Done "agy: $Agy ($(& $Agy --version))"

# --- 6. Launcher + tray app ----------------------------------------------------------------
Step "Building launcher and tray app"
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path $csc)) { $csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\csc.exe' }
if (-not (Test-Path $csc)) { Fail ".NET Framework 4 compiler (csc.exe) not found; it ships with Windows 10/11." }
Push-Location $Dir
try {
    # The launcher is a .cmd running the signed python.exe, not an exe built here: Smart App Control and other
    # Application Control policies block unsigned exes compiled on the machine. T3 accepts agy.cmd; bin\ is not on PATH.
    New-Item -ItemType Directory -Force bin | Out-Null
    Write-TextAtomic (Join-Path $Dir 'bin\agy.cmd') "@`"$Python`" `"$Dir\gemproxy.py`" agy %*`r`n"
    # a terminal session may still be running the old exes: Windows can rename a running exe but not overwrite it
    Get-ChildItem bin\*.old-*.exe, *.old-*.exe -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
    $stamp = [DateTime]::Now.Ticks
    foreach ($exe in @('bin\agy.exe', 'EmulatedAntigravityTray.exe')) {  # bin\agy.exe: the old compiled launcher
        if (Test-Path $exe) { try { Remove-Item $exe -Force -ErrorAction Stop } catch { Rename-Item $exe ((Split-Path $exe -Leaf) + ".old-$stamp.exe") } }  # new name only, no folder
    }
    & $csc /nologo /target:winexe /win32icon:assets\icon.ico /r:System.Windows.Forms.dll /r:System.Drawing.dll /out:EmulatedAntigravityTray.exe EmulatedAntigravityTray.cs | Out-Host
    if ($LASTEXITCODE -ne 0) { Fail "building EmulatedAntigravityTray.exe failed" }
} finally { Pop-Location }

# --- 7. Config ------------------------------------------------------------------------------
$cfgScript = @'
import json, os, sys, time, pathlib
f = pathlib.Path(sys.argv[1])
try: c = json.loads(f.read_text(encoding="utf-8-sig"))
except Exception: c = {}
old = sys.argv[5] if len(sys.argv) > 5 and sys.argv[5] else c.get("browser")
if old and old != sys.argv[4]:
    c["app_url"] = None
c.update(python=sys.argv[2], agy=sys.argv[3], browser=sys.argv[4])
c.setdefault("full_access", True)  # terminal agent runs tools without approval prompts; set false to be asked
tmp = f.with_name(f".{f.name}.{os.getpid()}.tmp")
tmp.write_text(json.dumps(c, indent=2), encoding="utf-8")
for i in range(5):
    try:
        os.replace(tmp, f)
        break
    except PermissionError:
        if i == 4:
            try: tmp.unlink()
            except OSError: pass
            raise
        time.sleep(0.1)
'@
# run from a file: Windows PowerShell 5.1 strips the double quotes from a script passed with -c
$cfgFile = Join-Path $env:TEMP ("emulated-antigravity-config-" + [guid]::NewGuid().ToString('N') + ".py")
$cfgExit = 1
try {
    Write-TextAtomic $cfgFile $cfgScript
    $oldBrowserArg = if ($oldBrowser) { $oldBrowser } else { '' }
    & $Python $cfgFile (Join-Path $Dir 'config.json') $Python $Agy $browser $oldBrowserArg
    $cfgExit = $LASTEXITCODE
} finally {
    Remove-Item $cfgFile -Force -ErrorAction SilentlyContinue
}
if ($cfgExit -ne 0) { Fail "writing config.json failed" }
if ($oldBrowser -and $browser -ne $oldBrowser) {
    Remove-Item (Join-Path $Dir 'sessions_state.json') -Force -ErrorAction SilentlyContinue
}

# --- 8. Sign in ----------------------------------------------------------------------------
$needsLogin = ($oldBrowser -and $browser -ne $oldBrowser) -or -not ($previous -and $previous.app_url) -or -not (Test-Path (Join-Path $Dir $profileDir))
if ($needsLogin) {
    if ($isNonInteractive) {
        Step "Skipping interactive sign-in (-NonInteractive)"
        Done "Sign in later with: `"$Python`" `"$Dir\gemproxy.py`" login"
    } else {
        Step "Sign in: a $browser window will open. Sign in with your Purdue account (Gemini Enterprise)."
        & $Python (Join-Path $Dir 'gemproxy.py') login
        if ($LASTEXITCODE -ne 0) { Write-Host "    Sign-in didn't finish. You can do it later from the tray icon: Sign in / switch account." -ForegroundColor Red }
    }
} else { Step "Keeping the existing browser profile" }

# --- 9. T3 Code (optional GUI) -------------------------------------------------------------
if (Test-Path (Join-Path $env:USERPROFILE '.t3\userdata\settings.json')) {
    Step "T3 Code found: adding the 'Emulated Antigravity' provider"
    & $Python (Join-Path $Dir 'gemproxy.py') setup-t3 | Out-Host
    if ($LASTEXITCODE -ne 0) { Write-Host "    T3 Code setup exited with code $LASTEXITCODE. You can retry from the tray menu -> Add to T3 Code." -ForegroundColor DarkYellow }
} else { Done "T3 Code not found (optional). Later: tray menu -> Add to T3 Code." }

# --- 10. Startup + Start menu ---------------------------------------------------------------
Step "Adding Start menu shortcuts and starting with Windows"
$tray = Join-Path $Dir 'EmulatedAntigravityTray.exe'
$menu = Join-Path ([Environment]::GetFolderPath('Programs')) 'Emulated Antigravity'
New-Item -ItemType Directory -Force $menu | Out-Null
Get-ChildItem $menu -Filter *.lnk -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
$sh = New-Object -ComObject WScript.Shell
$l = $sh.CreateShortcut((Join-Path $menu 'Emulated Antigravity (terminal).lnk')); $l.TargetPath = (Join-Path $Dir 'bin\agy.cmd'); $l.WorkingDirectory = $env:USERPROFILE; $l.IconLocation = (Join-Path $Dir 'assets\icon.ico'); $l.Save()
$run = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$trayOk = $false
try {
    $trayPid = Start-DetachedProcess -CommandLine "`"$tray`" --show" -WorkingDirectory $Dir
    $trayAlive = $true
    for ($i = 0; $i -lt 4; $i++) {
        Start-Sleep -Milliseconds 300
        $tp = Get-Process -Id $trayPid -ErrorAction SilentlyContinue
        if (-not $tp -or $tp.HasExited) { $trayAlive = $false; break }
    }
    if ($trayAlive) { $trayOk = $true }
} catch { $trayOk = $false }
if ($trayOk) {
    New-ItemProperty -Path $run -Name 'EmulatedAntigravity' -Value "`"$tray`"" -PropertyType String -Force | Out-Null
    $l = $sh.CreateShortcut((Join-Path $menu 'Emulated Antigravity.lnk')); $l.TargetPath = $tray; $l.Arguments = '--show'; $l.WorkingDirectory = $Dir; $l.IconLocation = (Join-Path $Dir 'assets\icon.ico'); $l.Save()
} else {
    # Smart App Control / Application Control blocks the tray exe built here: run the connector without it
    $pyw = Join-Path (Split-Path $Python) 'pythonw.exe'; if (-not (Test-Path $pyw)) { $pyw = $Python }
    $serve = "`"$pyw`" `"$Dir\gemproxy.py`" serve"
    New-ItemProperty -Path $run -Name 'EmulatedAntigravity' -Value $serve -PropertyType String -Force | Out-Null
    $null = Start-DetachedProcess -CommandLine $serve -WorkingDirectory $Dir -Hidden
    Write-Host "    Windows Application Control (Smart App Control) blocks the tray icon on this PC, so the connector" -ForegroundColor DarkYellow
    Write-Host "    runs without it: it starts with Windows, and T3 Code / the terminal launcher start it when needed." -ForegroundColor DarkYellow
    Write-Host "    Logs: $Dir\proxy.log   Sign in again: `"$Python`" `"$Dir\gemproxy.py`" login" -ForegroundColor DarkYellow
}

Step "Verifying connector health"
$healthDeadline = [DateTime]::UtcNow.AddSeconds(45)
$readyHealth = $null
$lastStatus = $null
while ([DateTime]::UtcNow -lt $healthDeadline) {
    $h = $null
    try {
        $h = Invoke-RestMethod "$endpoint/health" -TimeoutSec 2
    } catch {}
    if ($h -and $h.dir -and $h.dir.TrimEnd('\') -eq $Dir.TrimEnd('\')) {
        $lastStatus = $h.status
        if ($h.status -eq 'error') {
            $errDetail = if ($h.last_error) { $h.last_error } else { 'unknown startup error' }
            Fail "Connector started in error state: $errDetail (see $Dir\proxy.log)"
        }
        if ($h.status -in @('ready', 'signed_out')) {
            $readyHealth = $h
            break
        }
    }
    Start-Sleep -Milliseconds 500
}
if (-not $readyHealth) {
    $stateNote = if ($lastStatus) { " (last status: $lastStatus)" } else { " (no response on $endpoint/health)" }
    Fail "Connector did not become ready within 45 seconds$stateNote. Check $Dir\proxy.log."
}
Done "Connector status: $($readyHealth.status) on $endpoint"

Write-Host "`nDone." -ForegroundColor Green
if ($trayOk) { Write-Host "  - The gold arch icon in your system tray shows the connector's health (hover it; click for details)." }
Write-Host "  - Terminal: Start menu -> 'Emulated Antigravity (terminal)', or run: `"$Dir\bin\agy.cmd`""
Write-Host "  - T3 Code: pick the 'Emulated Antigravity' provider (restart T3 Code if it doesn't show up)."
Write-Host "  - Full access is on: the terminal agent edits files and runs commands without asking."
Write-Host "    To be asked first, set `"full_access`": false in $Dir\config.json."
