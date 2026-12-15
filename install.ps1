# Emulated Antigravity installer (Windows 10/11).
# One command (PowerShell):
#   irm https://raw.githubusercontent.com/lflowers01/emulated-antigravity/main/install.ps1 | iex
# Re-running it updates an existing install and keeps your sign-in.
# Unofficial student project; not affiliated with Purdue University or Google.

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # also makes downloads much faster in Windows PowerShell 5.1
# Windows PowerShell 5.1 on older Windows 10 may not offer TLS 1.2 by default; GitHub and python.org require it
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$Repo = 'lflowers01/emulated-antigravity'
$Dir = if ($env:EMULATED_ANTIGRAVITY_DIR) { $env:EMULATED_ANTIGRAVITY_DIR } else { Join-Path $env:LOCALAPPDATA 'EmulatedAntigravity' }

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Yellow }
function Done($msg) { Write-Host "    $msg" -ForegroundColor DarkGray }
function Fail($msg) { Write-Host "`nInstall failed: $msg" -ForegroundColor Red; throw $msg }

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
        $pyExe = Join-Path $env:TEMP 'python-3.12.10-amd64.exe'
        Invoke-WebRequest 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' -OutFile $pyExe -UseBasicParsing
        Start-Process $pyExe -ArgumentList '/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_test=0' -Wait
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
# the tray's "Update" button sets EMULATED_ANTIGRAVITY_UPDATE=1 so the copy in the install folder downloads the new code
if ($env:EMULATED_ANTIGRAVITY_UPDATE -ne '1' -and $PSScriptRoot -and (Test-Path (Join-Path $PSScriptRoot 'gemproxy.py'))) {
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
    } catch {  # private repo: download with the GitHub CLI's sign-in (cmd's > keeps the zip's bytes intact)
        if (-not $gh) { Fail "Couldn't download from GitHub. The repo is private: install the GitHub CLI (winget install GitHub.cli), run 'gh auth login', then run this again." }
        cmd /c "gh api repos/$Repo/zipball/main > `"$zip`" 2>nul"
        if ($LASTEXITCODE -ne 0) { Fail "Couldn't download with the GitHub CLI. Run 'gh auth login' with the GitHub account that was given access, then run this again." }
        $ver = (cmd /c "gh api repos/$Repo/commits/main --jq .sha 2>nul")
    }
    Expand-Archive $zip -DestinationPath $tmp -Force
    $src = (Get-ChildItem $tmp -Directory | Select-Object -First 1).FullName
}

# --- 3. Check the browser before stopping or replacing the existing connector ----------------
Step "Testing the connector browser in a temporary profile"
$cfgPath = Join-Path $Dir 'config.json'
$previous = if (Test-Path $cfgPath) { try { Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json } catch { $null } }
$oldBrowser = if ($previous.browser) { $previous.browser } elseif (Test-Path (Join-Path $Dir 'profile')) { 'firefox' } elseif (Test-Path (Join-Path $Dir 'profile-chrome')) { 'chrome' } elseif (Test-Path (Join-Path $Dir 'profile-msedge')) { 'msedge' } else { $null }
$requested = $env:EMULATED_ANTIGRAVITY_BROWSER
$validBrowsers = @('firefox', 'msedge', 'chrome')
if ($requested -and $requested -cnotin $validBrowsers) { Fail "Choose firefox, msedge or chrome." }
& $Python -m pip install --user --disable-pip-version-check -q "playwright>=1.45" imageio-ffmpeg | Out-Host
if ($LASTEXITCODE -ne 0) { Fail "pip install playwright imageio-ffmpeg failed" }

function Select-ConnectorBrowser {
    # Respect an explicit choice. Otherwise retain a working profile, or prefer Chrome/Edge before Firefox on fresh installs.
    $defaultOrder = if ($oldBrowser) { @($oldBrowser, 'chrome', 'msedge', 'firefox') } else { @('chrome', 'msedge', 'firefox') }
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
    Fail "No compatible browser started. Keep Smart App Control on. Ask IT for an approved Microsoft Edge or Google Chrome installation and check the Windows Code Integrity log."
}
$browser = Select-ConnectorBrowser
Done "Selected browser: $browser"

# --- 4. Replace files only after a successful launch -----------------------------------------
$existingPort = if ($previous.port) { [int]$previous.port } else { 48765 }
$endpoint = "http://127.0.0.1:$existingPort"
$health = $null
try { $health = Invoke-RestMethod "$endpoint/health" -TimeoutSec 3 } catch {
    # An unresponsive port is not evidence that the connector has stopped.
    if ([System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
        Where-Object { $_.Port -eq $existingPort }) {
        Fail "The connector port is occupied but its health could not be verified. No service was stopped."
    }
}
if ($health -and ($health.busy -or -not $health.dir -or $health.dir.TrimEnd('\') -ne $Dir.TrimEnd('\'))) {
    Fail "The connector is busy or the port belongs to a different installation. Leave it running and update when idle."
}
Step "Stopping the previous copy if running"
Get-Process EmulatedAntigravityTray -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -eq (Join-Path $Dir 'EmulatedAntigravityTray.exe') } |
    Stop-Process -Force -PassThru -ErrorAction SilentlyContinue |
    Wait-Process -Timeout 5 -ErrorAction SilentlyContinue
if ($health) {
    Invoke-WebRequest -Method Post -Uri "$endpoint/shutdown" -UseBasicParsing -TimeoutSec 3 | Out-Null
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
}
if ($src.TrimEnd('\') -ne $Dir.TrimEnd('\')) {
    foreach ($item in @('gemproxy.py', 'EmulatedAntigravityTray.cs', 'agy-settings.json', 'README.md', 'LICENSE', 'install.ps1', 'assets', 'docs')) {
        $p = Join-Path $src $item
        if (Test-Path $p) { Copy-Item $p -Destination $Dir -Recurse -Force }
    }
    $testsDir = Join-Path $Dir 'tests'
    New-Item -ItemType Directory -Force $testsDir | Out-Null
    foreach ($pat in @('tests\*.py', 'tests\*.ps1')) {
        $m = Join-Path $src $pat
        if (Test-Path $m) { Copy-Item $m -Destination $testsDir -Force }
    }
}
if ($ver) { Set-Content -Path (Join-Path $Dir 'version.txt') -Value ("$ver".Trim()) -Encoding ASCII }  # the tray compares it with GitHub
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
    Set-Content -Path bin\agy.cmd -Value "@`"$Python`" `"$Dir\gemproxy.py`" agy %*" -Encoding ASCII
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
import json, sys, pathlib
f = pathlib.Path(sys.argv[1])
try: c = json.loads(f.read_text(encoding="utf-8-sig"))
except Exception: c = {}
old = sys.argv[5] if len(sys.argv) > 5 and sys.argv[5] else c.get("browser")
if old and old != sys.argv[4]:
    c["app_url"] = None
c.update(python=sys.argv[2], agy=sys.argv[3], browser=sys.argv[4])
c.setdefault("full_access", True)  # terminal agent runs tools without approval prompts; set false to be asked
f.write_text(json.dumps(c, indent=2), encoding="utf-8")
'@
# run from a file: Windows PowerShell 5.1 strips the double quotes from a script passed with -c
$cfgFile = Join-Path $env:TEMP 'emulated-antigravity-config.py'
Set-Content -Path $cfgFile -Value $cfgScript -Encoding ASCII
$oldBrowserArg = if ($oldBrowser) { $oldBrowser } else { '' }
& $Python $cfgFile (Join-Path $Dir 'config.json') $Python $Agy $browser $oldBrowserArg
$cfgExit = $LASTEXITCODE
Remove-Item $cfgFile -ErrorAction SilentlyContinue
if ($cfgExit -ne 0) { Fail "writing config.json failed" }
if ($oldBrowser -and $browser -ne $oldBrowser) {
    Remove-Item (Join-Path $Dir 'sessions_state.json') -Force -ErrorAction SilentlyContinue
}

# --- 8. Sign in ----------------------------------------------------------------------------
$profileDir = if ($browser -eq 'firefox') { 'profile' } else { "profile-$browser" }
if (($oldBrowser -and $browser -ne $oldBrowser) -or -not $previous.app_url -or -not (Test-Path (Join-Path $Dir $profileDir))) {
    Step "Sign in: a $browser window will open. Sign in with your Purdue account (Gemini Enterprise)."
    & $Python (Join-Path $Dir 'gemproxy.py') login
    if ($LASTEXITCODE -ne 0) { Write-Host "    Sign-in didn't finish. You can do it later from the tray icon: Sign in / switch account." -ForegroundColor Red }
} else { Step "Keeping the existing browser profile" }

# --- 9. T3 Code (optional GUI) -------------------------------------------------------------
if (Test-Path (Join-Path $env:USERPROFILE '.t3\userdata\settings.json')) {
    Step "T3 Code found: adding the 'Emulated Antigravity' provider"
    & $Python (Join-Path $Dir 'gemproxy.py') setup-t3 | Out-Host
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
$trayOk = $true
try { Start-Process $tray -ArgumentList '--show' -ErrorAction Stop } catch { $trayOk = $false }
if ($trayOk) {
    New-ItemProperty -Path $run -Name 'EmulatedAntigravity' -Value "`"$tray`"" -PropertyType String -Force | Out-Null
    $l = $sh.CreateShortcut((Join-Path $menu 'Emulated Antigravity.lnk')); $l.TargetPath = $tray; $l.Arguments = '--show'; $l.WorkingDirectory = $Dir; $l.IconLocation = (Join-Path $Dir 'assets\icon.ico'); $l.Save()
} else {
    # Smart App Control / Application Control blocks the tray exe built here: run the connector without it
    $pyw = Join-Path (Split-Path $Python) 'pythonw.exe'; if (-not (Test-Path $pyw)) { $pyw = $Python }
    $serve = "`"$pyw`" `"$Dir\gemproxy.py`" serve"
    New-ItemProperty -Path $run -Name 'EmulatedAntigravity' -Value $serve -PropertyType String -Force | Out-Null
    Start-Process $pyw -ArgumentList "`"$Dir\gemproxy.py`"", 'serve' -WorkingDirectory $Dir -WindowStyle Hidden
    Write-Host "    Windows Application Control (Smart App Control) blocks the tray icon on this PC, so the connector" -ForegroundColor DarkYellow
    Write-Host "    runs without it: it starts with Windows, and T3 Code / the terminal launcher start it when needed." -ForegroundColor DarkYellow
    Write-Host "    Logs: $Dir\proxy.log   Sign in again: `"$Python`" `"$Dir\gemproxy.py`" login" -ForegroundColor DarkYellow
}

Write-Host "`nDone." -ForegroundColor Green
if ($trayOk) { Write-Host "  - The gold arch icon in your system tray shows the connector's health (hover it; click for details)." }
Write-Host "  - Terminal: Start menu -> 'Emulated Antigravity (terminal)', or run: `"$Dir\bin\agy.cmd`""
Write-Host "  - T3 Code: pick the 'Emulated Antigravity' provider (restart T3 Code if it doesn't show up)."
Write-Host "  - Full access is on: the terminal agent edits files and runs commands without asking."
Write-Host "    To be asked first, set `"full_access`": false in $Dir\config.json."
