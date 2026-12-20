# Refresh an existing Git-backed installation. Never replace a live version in place.
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$pluginId = 'solidworks@foggystar'

function Get-SolidWorksPluginEntry {
    $raw = codex plugin list --marketplace foggystar --json
    if ($LASTEXITCODE -ne 0) { throw 'Cannot read Codex plugin list.' }
    $entry = ($raw | ConvertFrom-Json).installed | Where-Object { $_.pluginId -eq $pluginId }
    if (-not $entry) { throw "Install $pluginId first (see docs/codex-plugin.md)." }
    if (-not $entry.enabled) { throw "$pluginId is disabled. No changes made." }
    return $entry
}

function Update-SolidWorksCodexPlugin {
    # Windows PowerShell treats redirected native stderr as a terminating
    # error under Stop. Probe for missing commits with Git's quiet exit code.
    $PSNativeCommandUseErrorActionPreference = $false
    # "marketplace upgrade" can replace the active cache even for the same version.
    # Resolve the configured marketplace checkout first, independently of the developer's branch.
    $entry = Get-SolidWorksPluginEntry
    $root = $entry.source.path
    if (-not $root -or -not (Test-Path -LiteralPath (Join-Path $root '.git'))) {
        throw 'Expected a Git-backed foggystar marketplace checkout.'
    }
    $branch = git -C $root branch --show-current
    if ($LASTEXITCODE -ne 0 -or -not $branch) { throw 'Cannot determine the marketplace branch.' }
    $source = git -C $root remote get-url origin
    if ($LASTEXITCODE -ne 0 -or $source -notmatch '^(git@github\.com:|https://github\.com/|ssh://git@github\.com/)foggystar/Solidworks-MCP(\.git)?$') {
        throw 'Unexpected marketplace origin.'
    }

    $repo = Split-Path -Parent $PSScriptRoot
    $ref = "refs/heads/$branch"
    $remote = git ls-remote --exit-code --heads $source $ref
    if ($LASTEXITCODE -ne 0 -or $remote -notmatch '^([0-9a-f]{40})\s+') {
        throw "Cannot check the remote branch $branch. No cache refresh attempted."
    }
    $revision = $Matches[1]
    # Only fetch missing objects into the developer checkout. Never write to the plugin cache.
    $null = git -C $repo rev-parse --verify --quiet "${revision}^{commit}"
    if ($LASTEXITCODE -ne 0) {
        git -C $repo fetch --no-write-fetch-head --no-tags --no-recurse-submodules $source $ref
        if ($LASTEXITCODE -ne 0) { throw "Cannot fetch $branch." }
    }
    $raw = git -C $repo show "${revision}:.codex-plugin/plugin.json"
    if ($LASTEXITCODE -ne 0) { throw 'Cannot read plugin manifest from the remote commit.' }
    $manifest = $raw | ConvertFrom-Json
    if ($manifest.name -ne 'solidworks' -or $manifest.version -notmatch '^\d+\.\d+\.\d+$' -or
        $entry.version -notmatch '^\d+\.\d+\.\d+$') {
        throw 'Unexpected plugin source or version. No install attempted.'
    }

    $current = [version]$entry.version
    $target = [version]$manifest.version
    Write-Output "$pluginId $branch $($revision.Substring(0, 8)) | installed $current | remote $target"
    if ($target -eq $current) {
        $mcp = codex mcp get solidworks --json
        if ($LASTEXITCODE -ne 0) { throw 'Cannot verify the active SolidWorks MCP configuration.' }
        $cache = ($mcp | ConvertFrom-Json).transport.cwd
        if ($cache -and (Test-Path -LiteralPath (Join-Path $cache '.git'))) {
            $installedRevision = git -C $cache rev-parse HEAD
            if ($LASTEXITCODE -ne 0) { throw 'Cannot verify the installed revision.' }
            if ($installedRevision -ne $revision) {
                Write-Warning "Different commits have version $current. Bump the plugin version before publishing code changes."
            }
        }
        Write-Output "Skipping same-version marketplace refresh and reinstall."
        return
    }
    if ($target -lt $current) { throw "Refusing to downgrade $pluginId from $current to $target." }

    Write-Output "Updating $pluginId from $current to $target."
    $refresh = codex plugin marketplace upgrade foggystar --json
    if ($LASTEXITCODE -ne 0) { throw 'Marketplace refresh failed. Check for a locked Codex cache before retrying.' }
    $update = $refresh | ConvertFrom-Json
    if ($update.errors -or $update.selectedMarketplaces -notcontains 'foggystar') {
        throw 'Could not refresh the foggystar marketplace.'
    }
    $updated = Get-SolidWorksPluginEntry
    if ($updated.source.path -ne $root) { throw 'Unexpected marketplace location.' }
    $actual = git -C $root rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or $actual -ne $revision) { throw 'Marketplace changed during refresh. Recheck before installing.' }
    # Recent Codex builds refresh installed plugins during marketplace upgrade.
    if ($updated.version -eq $entry.version) {
        codex plugin add $pluginId
        if ($LASTEXITCODE -ne 0) { throw 'Plugin installation failed.' }
    }
    if ((Get-SolidWorksPluginEntry).version -ne $manifest.version) {
        throw "Codex did not report the expected version $target."
    }
    Write-Output "Installed $pluginId $target. Use a new conversation to load it."
}

# Git and Codex return UTF-8 JSON even when the console uses a legacy code page.
$previousEncoding = [Console]::OutputEncoding
try {
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    Update-SolidWorksCodexPlugin
} finally {
    [Console]::OutputEncoding = $previousEncoding
}
