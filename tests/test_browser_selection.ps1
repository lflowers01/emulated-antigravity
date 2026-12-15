# Exercise only the selection function, with a fake Python command. No installs, service or policy changes.
$ErrorActionPreference = "Stop"
$src = Split-Path $PSScriptRoot -Parent
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $src "install.ps1"), [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw $errors[0] }
$fn = $ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Select-ConnectorBrowser'}, $true)
if (-not $fn) { throw "Missing browser check" }
. ([scriptblock]::Create($fn.Extent.Text))
function Fail($message) { throw $message }
function Done($message) {}
function Invoke-TestPython {
    $script:LASTEXITCODE = 0
    if ($args[1] -eq 'browser-check') {
        $script:tested += $args[2]
        if ($args[2] -ne $available) { $script:LASTEXITCODE = 1 }
    }
}
$Python = "Invoke-TestPython"
$validBrowsers = @("firefox","msedge","chrome")
function Test-Selection($oldBrowser, $requested, $available, $expected) {
    $script:tested = @()
    try {
        $picked = Select-ConnectorBrowser
        if (!$available -or $picked -ne $available) { throw "Wrong selection" }
    } catch {
        if ($available -or $_.Exception.Message -notlike 'No compatible*') { throw }
    }
    if (($script:tested -join ',') -ne $expected) { throw "Unexpected probes: $script:tested" }
}
Test-Selection firefox '' firefox 'firefox'
Test-Selection firefox '' msedge 'firefox,chrome,msedge'
Test-Selection firefox '' chrome 'firefox,chrome'
Test-Selection firefox msedge msedge 'msedge'
Test-Selection chrome '' chrome 'chrome'
Test-Selection firefox '' '' 'firefox,chrome,msedge'
Test-Selection firefox msedge '' 'msedge'
Test-Selection $null '' chrome 'chrome'
Test-Selection $null '' msedge 'chrome,msedge'
Test-Selection $null '' firefox 'chrome,msedge,firefox'
Test-Selection $null '' '' 'chrome,msedge,firefox'

function Test-PinnedSelection($oldBrowser, $requested, $available, $expected, [bool]$expectFail) {
    $pinExisting = $true
    $script:tested = @()
    $failed = $false
    try {
        $picked = Select-ConnectorBrowser
        if ($expectFail -or !$available -or $picked -ne $available) { throw "Wrong pinned selection: $picked" }
    } catch {
        $failed = $true
        if (-not $expectFail) { throw }
        if ($_.Exception.Message -notlike 'Existing signed-in browser*' -and $_.Exception.Message -notlike 'No compatible*') { throw }
    }
    if ($expectFail -and -not $failed) { throw "Expected pinned failure for $oldBrowser" }
    if (($script:tested -join ',') -ne $expected) { throw "Unexpected pinned probes: $script:tested" }
}
Test-PinnedSelection chrome '' chrome 'chrome' $false
Test-PinnedSelection chrome '' msedge 'chrome' $true
Test-PinnedSelection firefox '' chrome 'firefox' $true
Test-PinnedSelection msedge '' '' 'msedge' $true
Test-PinnedSelection chrome msedge msedge 'msedge' $false
Test-PinnedSelection $null '' msedge 'chrome,msedge' $false

if (-not $ast.ParamBlock) { throw "Missing top-level param block" }
$paramBlockText = $ast.ParamBlock.Extent.Text
$iexOut = & { Invoke-Expression "$paramBlockText`n`$Browser" }
if ($iexOut -ne '') { throw "irm | iex param block failed empty Browser default: '$iexOut'" }
$validOut = & ([scriptblock]::Create("$paramBlockText`n`$Browser")) -Browser 'msedge'
if ($validOut -ne 'msedge') { throw "Explicit -Browser binding failed: '$validOut'" }
$rejectedInvalid = $false
try {
    $null = & ([scriptblock]::Create("$paramBlockText`n`$Browser")) -Browser 'safari'
} catch {
    $rejectedInvalid = $true
}
if (-not $rejectedInvalid) { throw "Invalid -Browser value was not rejected" }

Write-Output 'Seventeen browser selection cases passed (11 default + 6 pinned).'
