# Run with Windows PowerShell 5.1. Stub external changes, keep real Git object and UTF-8 reads.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$updater = Join-Path $root 'scripts\update_codex_plugin.ps1'
$head = git.exe -C $root rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw 'A Git checkout is required.' }
$originalEncoding = [Console]::OutputEncoding
$manifest = git.exe -C $root show HEAD:.codex-plugin/plugin.json
$versionLine = $manifest | Where-Object { $_ -match '^\s*"version"' }
if ($versionLine -notmatch '"(\d+\.\d+\.\d+)"') { throw 'Missing version.' }
$version = $Matches[1]

function Invoke-TestCodexCommand {
    $global:LASTEXITCODE = 0
    switch ($args[1]) {
        'list' {
            @{installed=@(@{pluginId='solidworks@foggystar'; enabled=$true
                source=@{path=$root}; version=$version})} | ConvertTo-Json -Depth 5
        }
        'get' { '{"transport":{"cwd":null}}' }
        default { throw "Unexpected write to Codex: $args" }
    }
}

function Invoke-TestGitCommand {
    $global:LASTEXITCODE = 0
    if ($args[0] -eq 'ls-remote') { return "$revision`trefs/heads/dev" }
    switch ($args[2]) {
        'branch' { 'dev' }
        'remote' { 'https://github.com/foggystar/Solidworks-MCP.git' }
        'fetch' { $testState.fetched = $true }
        'show' { git.exe -C $root show HEAD:.codex-plugin/plugin.json }
        'cat-file' { git.exe @args }
        'rev-parse' { git.exe @args }
        default { throw "Unexpected Git command: $args" }
    }
}

Set-Alias -Scope Local -Name codex -Value Invoke-TestCodexCommand
Set-Alias -Scope Local -Name git -Value Invoke-TestGitCommand
try {
    foreach ($missing in @($true, $false)) {
        $revision = if ($missing) { '0' * 40 } else { $head }
        $testState = @{ fetched = $false }
        $codePage = if ($missing) { 65001 } else { 936 }
        [Console]::OutputEncoding = [Text.Encoding]::GetEncoding($codePage)
        $messages = & $updater
        if ($testState.fetched -ne $missing -or -not ($messages -match 'Skipping same-version')) {
            throw "Unexpected updater result (missing=$missing fetched=$($testState.fetched)): $messages"
        }
        if ([Console]::OutputEncoding.CodePage -ne $codePage) { throw 'Console encoding changed.' }
        Write-Output "PASS missing=$missing codepage=$codePage"
    }
} finally {
    [Console]::OutputEncoding = $originalEncoding
}
