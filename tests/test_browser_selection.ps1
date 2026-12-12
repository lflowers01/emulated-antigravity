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
Test-Selection firefox '' msedge 'firefox,msedge'
Test-Selection firefox '' chrome 'firefox,msedge,chrome'
Test-Selection firefox msedge msedge 'msedge'
Test-Selection chrome '' chrome 'chrome'
Test-Selection firefox '' '' 'firefox,msedge,chrome'
Test-Selection firefox msedge '' 'msedge'
Write-Output 'Seven browser selection cases passed.'
