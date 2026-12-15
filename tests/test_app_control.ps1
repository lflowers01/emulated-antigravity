# Audit-mode evidence for the tested build and machine only. Does not certify enforced policy on another PC.
#
#   powershell -ExecutionPolicy Bypass -File tests\test_app_control.ps1 [-Dir <install folder>]
#
# Loads Microsoft's own Smart App Control policy (C:\Windows\schemas\CodeIntegrity\ExamplePolicies) in AUDIT
# mode, so nothing is blocked but Windows logs every file it would block (CodeIntegrity events 3076/3077).
# Then it runs the real connector path and passes only if:
#   1. a freshly compiled unsigned exe IS flagged (proves the audit sees what Smart App Control would block), and
#   2. nothing the connector runs is flagged: headless browser, Python add-ons, bin\agy.cmd, T3's ACP path, terminal.
# The policy is removed at the end, even on failure. Needs admin (asks once via UAC). Restarts the connector.
param([string]$Dir = (Join-Path $env:LOCALAPPDATA 'EmulatedAntigravity'), [string]$Out = (Join-Path $env:TEMP 'ea-app-control-test'))
$ErrorActionPreference = 'Stop'

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    $p = Start-Process powershell -Verb RunAs -Wait -PassThru -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Dir `"$Dir`" -Out `"$Out`""
    Get-Content (Join-Path $Out 'result.txt') -ErrorAction SilentlyContinue
    exit $p.ExitCode
}

New-Item -ItemType Directory -Force $Out | Out-Null
Remove-Item (Join-Path $Out '*') -Recurse -Force -ErrorAction SilentlyContinue
$lines = New-Object System.Collections.Generic.List[string]
function Say($m) { $lines.Add($m); Write-Host $m }
$fail = 0
function Check($ok, $what) { if ($ok) { Say "PASS  $what" } else { Say "FAIL  $what"; $script:fail++ } }

# --- audit-mode copy of the Smart App Control policy, with its own id so the real SAC policy is untouched
$xml = Join-Path $Out 'sac-audit.xml'
Copy-Item 'C:\Windows\schemas\CodeIntegrity\ExamplePolicies\SmartAppControl.xml' $xml
Set-RuleOption -FilePath $xml -Option 3  # Audit Mode
# "Conditional Windows Lockdown" makes the policy apply only while Smart App Control is on: drop it
(Get-Content $xml -Raw) -replace '\s*<Rule>\s*<Option>Enabled:Conditional Windows Lockdown Policy</Option>\s*</Rule>', '' | Set-Content $xml -Encoding UTF8
$id = ((Set-CIPolicyIdInfo -FilePath $xml -ResetPolicyID -PolicyName 'EmulatedAntigravity SAC audit test') -replace '.*(\{[0-9a-fA-F-]+\}).*', '$1')
$cip = Join-Path $Out "$id.cip"
ConvertFrom-CIPolicy -XmlFilePath $xml -BinaryFilePath $cip | Out-Null

$cfgRaw = (Get-Content (Join-Path $Dir 'config.json') -Raw -Encoding UTF8).TrimStart([char]0xFEFF)
$cfg = $cfgRaw | ConvertFrom-Json
$py = $cfg.python
$agy = Join-Path $Dir 'bin\agy.cmd'
$port = if ($cfg.port) { [int]$cfg.port } else { 48765 }
function Ready { try { (Invoke-RestMethod "http://127.0.0.1:$port/health" -TimeoutSec 3).status -eq 'ready' } catch { $false } }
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

CiTool.exe --update-policy $cip -json | Out-Null
Say "Audit policy $id loaded $(Get-Date -Format s)"
$t0 = (Get-Date).AddSeconds(-2)
try {
    # 1. positive control: a brand-new unsigned exe, like the tray the installer used to build
    $csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    $canary = Join-Path $Out ("canary-" + [guid]::NewGuid().ToString('N').Substring(0, 8) + ".exe")
    Set-Content (Join-Path $Out 'canary.cs') 'class C { static void Main() { } }'
    & $csc /nologo "/out:$canary" (Join-Path $Out 'canary.cs') | Out-Null
    & $canary

    # 2. restart the connector so the browser and Python add-ons load under the policy
    try { Invoke-WebRequest -Method Post "http://127.0.0.1:$port/shutdown?force=1" -UseBasicParsing -TimeoutSec 5 | Out-Null } catch {}
    Start-Sleep 4
    for ($i = 0; $i -lt 20 -and -not (Ready); $i++) { Start-Sleep 1 }  # the tray restarts it if running
    if (-not (Ready)) {
        $pyw = Join-Path (Split-Path $py) 'pythonw.exe'
        if (-not (Test-Path $pyw)) { $pyw = $py }
        $null = Start-DetachedProcess -CommandLine "`"$pyw`" `"$Dir\gemproxy.py`" serve" -WorkingDirectory $Dir -Hidden
    }
    for ($i = 0; $i -lt 120 -and -not (Ready); $i++) { Start-Sleep 1 }
    Check (Ready) 'connector starts and signs in (headless browser + Python add-ons)'

    # 3. the launcher: version probe, T3's ACP path with a real prompt, terminal one-shot
    $v = cmd /c "`"$agy`" --version" 2>&1
    Check ($LASTEXITCODE -eq 0 -and "$v" -match '\d+\.\d+\.\d+') "agy.cmd --version ($v)"
    $env:PROBE_PROMPT = 'Say only the word OK'
    $acp = & $py (Join-Path $PSScriptRoot 'acp_probe.py') $agy --prompt 2>&1 | Out-String
    Check ($acp -match '"stopReason"' -and $acp -match 'chunk:') 'T3 path: ACP session + prompt through agy.cmd'
    Push-Location $Out
    $term = cmd /c "`"$agy`" -p `"Say only the word OK`"" 2>&1 | Out-String
    Pop-Location
    Check ($term -match 'OK') 'terminal: agy.cmd one-shot prompt'
    Start-Sleep 5
} finally {
    CiTool.exe --remove-policy $id -json | Out-Null
    Say "Audit policy removed $(Get-Date -Format s)"
}

# 4. what Smart App Control would have blocked
$ev = @(Get-WinEvent -FilterHashtable @{ LogName = 'Microsoft-Windows-CodeIntegrity/Operational'; Id = 3033, 3076, 3077; StartTime = $t0 } -ErrorAction SilentlyContinue)
$files = $ev | ForEach-Object {
    $fields = ([xml]$_.ToXml()).Event.EventData.Data
    $image = $fields | Where-Object { $_.Name -eq 'FileName' } | Select-Object -First 1
    if ($image) { $image.InnerText }
    elseif ($_.Message -match 'attempted to load (.+?) that did not meet') { $Matches[1] }
    else { Check $false "Unable to identify the image for event $($_.Id)" } } | Sort-Object -Unique
$files | Set-Content (Join-Path $Out 'flagged.txt')
Check ($files -match [regex]::Escape((Split-Path $canary -Leaf))) 'positive control: a new unsigned exe IS flagged (the audit works)'
$ours = @($files | Where-Object { $_ -notmatch 'canary-' } | Where-Object { $_ -match 'EmulatedAntigravity|ms-playwright|Python|site-packages|\\agy\\|node\.exe|firefox|msedge\.exe|chrome\.exe' })
Check ($ours.Count -eq 0) "nothing the connector runs is flagged$(if ($ours.Count) { ': ' + ($ours -join ', ') })"
$other = @($files | Where-Object { $_ -notmatch 'canary-' -and $ours -notcontains $_ })
if ($other.Count) { Say "note: unrelated flagged files (other apps running meanwhile): $($other -join ', ')" }

Say $(if ($fail) { "RESULT: FAIL ($fail)" } else { 'RESULT: PASS' })
$lines | Set-Content (Join-Path $Out 'result.txt')
exit $fail
