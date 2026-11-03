<#
.SYNOPSIS
Create or verify the optional, pinned source-reference clones for MACP.
.DESCRIPTION
Normal mode clones missing repositories with full history and no shallow/filter
options. Existing directories are verified, never fetched, reset, or overwritten.
VerifyOnly is read-only and fails if a clone is missing or differs from its pin.
These reference clones are not installed runtime dependencies.
#>
[CmdletBinding()]
param([switch]$VerifyOnly)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$projectRoot = [System.IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$referenceRoot = Join-Path $projectRoot '.local-upstreams'
$references = @(
    @{ Name = 'evoagentx'; Url = 'https://github.com/EvoAgentX/EvoAgentX.git'; Commit = 'e3df900662443e94dd92141be5633b040a69a70a' },
    @{ Name = 'deepseek-superagent'; Url = 'https://github.com/deepseek-ai/dsh-superagent-prototype.git'; Commit = '6337fc823ce20251c8de8085948165c81aaa701e' },
    @{ Name = 'mini-swe-agent'; Url = 'https://github.com/SWE-agent/mini-swe-agent.git'; Commit = '04d809ceab9df28f9adaed044884180159172930' },
    @{ Name = 'owl'; Url = 'https://github.com/camel-ai/owl.git'; Commit = '4e5e6e2c427eca82ce1f4db2c77dee1fa546e1fc' },
    @{ Name = 'chatdev'; Url = 'https://github.com/OpenBMB/ChatDev.git'; Commit = '464a681ba7bda869db97a50c5fa707c9a0fb57a0' },
    @{ Name = 'chatdev1'; Url = 'https://github.com/OpenBMB/ChatDev.git'; Commit = '31fd994416a251ecdeb1f0a73c329271743bfb56'; Branch = 'chatdev1.0' },
    @{ Name = 'aflow'; Url = 'https://github.com/FoundationAgents/AFlow.git'; Commit = '3f457218fc716093fe53f6df8a5d5e6379d66346' }
)

function Get-OptionalItem([string]$Path) {
    try {
        return Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    }
    catch [System.Management.Automation.ItemNotFoundException] {
        return $null
    }
}

function Assert-NoLinkedPath([string]$Path) {
    $current = [System.IO.Path]::GetFullPath($Path)
    while ($current) {
        $item = Get-OptionalItem $current
        if ($null -ne $item -and ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
            throw "Refusing a symbolic link or junction: $current"
        }
        $parent = Split-Path -Parent $current
        if ($parent -eq $current) { break }
        $current = $parent
    }
}

function Get-ReferencePath([string]$Name) {
    if ($Name -notmatch '^[a-z0-9-]+$') { throw "Invalid reference name: $Name" }
    $path = [System.IO.Path]::GetFullPath((Join-Path $referenceRoot $Name))
    $prefix = $referenceRoot.TrimEnd([char[]]'\/') + [System.IO.Path]::DirectorySeparatorChar
    if (-not $path.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Reference path escapes its root: $path"
    }
    Assert-NoLinkedPath $path
    return $path
}

function Invoke-CheckedGit([string[]]$GitArguments) {
    # Suppress optional index refreshes and executable local hooks even in verify mode.
    $arguments = @('--no-optional-locks', '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false') + $GitArguments
    $previousPreference = $ErrorActionPreference
    $previousLazyFetch = [Environment]::GetEnvironmentVariable('GIT_NO_LAZY_FETCH', 'Process')
    try {
        # This is an extra safeguard on Git versions that support the variable;
        # effective partial-clone configuration is rejected independently below.
        [Environment]::SetEnvironmentVariable('GIT_NO_LAZY_FETCH', '1', 'Process')
        # Windows PowerShell represents native stderr as ErrorRecords; use the exit
        # code for failure and keep diagnostics separate from machine-readable stdout.
        $ErrorActionPreference = 'Continue'
        $output = @(& $script:gitExecutable @arguments 2>&1)
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
        [Environment]::SetEnvironmentVariable('GIT_NO_LAZY_FETCH', $previousLazyFetch, 'Process')
    }
    if ($exitCode -ne 0) {
        $detail = ($output | ForEach-Object { $_.ToString() }) -join "`n"
        throw "Git failed (exit $exitCode): $($GitArguments -join ' ')`n$detail"
    }
    return (($output | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] } | ForEach-Object { $_.ToString() }) -join "`n").Trim()
}

function Get-NormalizedPath([string]$Path, [string]$Base) {
    if (-not [System.IO.Path]::IsPathRooted($Path)) { $Path = Join-Path $Base $Path }
    return [System.IO.Path]::GetFullPath($Path).TrimEnd([char[]]'\/')
}

function Assert-IndependentRepository([string]$Path) {
    Assert-NoLinkedPath $Path
    $item = Get-OptionalItem $Path
    $gitDirectory = Join-Path $Path '.git'
    $gitItem = Get-OptionalItem $gitDirectory
    Assert-NoLinkedPath $gitDirectory
    if ($null -eq $item -or -not $item.PSIsContainer -or $null -eq $gitItem -or -not $gitItem.PSIsContainer) {
        throw "Expected an independent clone with its own .git directory: $Path"
    }
    $top = Invoke-CheckedGit @('-C', $Path, 'rev-parse', '--show-toplevel')
    $absoluteGit = Invoke-CheckedGit @('-C', $Path, 'rev-parse', '--absolute-git-dir')
    $commonGit = Invoke-CheckedGit @('-C', $Path, 'rev-parse', '--git-common-dir')
    if ((Get-NormalizedPath $top $Path) -ine (Get-NormalizedPath $Path $Path) -or
        (Get-NormalizedPath $absoluteGit $Path) -ine (Get-NormalizedPath $gitDirectory $Path) -or
        (Get-NormalizedPath $commonGit $Path) -ine (Get-NormalizedPath $gitDirectory $Path)) {
        throw "Reference does not own an independent Git root: $Path"
    }
    if ($null -ne (Get-OptionalItem (Join-Path $gitDirectory 'objects/info/alternates'))) {
        throw "Reference uses a shared Git object store: $Path"
    }
}

function Assert-Reference([hashtable]$Reference, [string]$Path) {
    Assert-IndependentRepository $Path
    # List only effective key names, including conditional/global includes. Never
    # expose config values or run an object-reading command on a partial clone.
    $configNames = Invoke-CheckedGit @('-C', $Path, 'config', '--name-only', '--list', '--includes')
    foreach ($key in ($configNames -split "`n")) {
        if ($key.Trim() -match '^(extensions\.partialclone|remote\..+\.(promisor|partialclonefilter))$') {
            throw "Full-history non-partial clone required: $Path"
        }
    }
    $remote = Invoke-CheckedGit @('-C', $Path, 'remote', 'get-url', '--all', 'upstream')
    $expectedRemote = $Reference.Url.TrimEnd('/') -replace '\.git$', ''
    $actualRemote = $remote.TrimEnd('/') -replace '\.git$', ''
    if ($actualRemote -ine $expectedRemote) { throw "Unexpected upstream URL in $Path" }
    $head = Invoke-CheckedGit @('-C', $Path, 'rev-parse', '--verify', 'HEAD')
    if ($head -cne $Reference.Commit) { throw "Pinned commit mismatch in $Path" }
    $shallow = Invoke-CheckedGit @('-C', $Path, 'rev-parse', '--is-shallow-repository')
    if ($shallow -cne 'false') { throw "Full-history clone required: $Path" }
    $changes = Invoke-CheckedGit @('-C', $Path, 'status', '--porcelain=v1', '--untracked-files=all', '--ignore-submodules=none')
    if ($changes) { throw "Reference working tree is not clean: $Path" }
    if ($Reference.ContainsKey('Branch')) {
        $branchCommit = Invoke-CheckedGit @('-C', $Path, 'rev-parse', '--verify', ('refs/heads/' + $Reference.Branch))
        if ($branchCommit -cne $Reference.Commit) { throw "Pinned local branch mismatch in $Path" }
    }
}

try {
    foreach ($name in @('GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_SHALLOW_FILE')) {
        if ([Environment]::GetEnvironmentVariable($name)) {
            throw "Unset the Git location override before running this script: $name"
        }
    }
    Assert-NoLinkedPath $referenceRoot
    $rootItem = Get-OptionalItem $referenceRoot
    if ($null -ne $rootItem -and -not $rootItem.PSIsContainer) {
        throw "Reference root is not a directory: $referenceRoot"
    }
    $script:gitExecutable = (Get-Command git -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    $null = Invoke-CheckedGit @('--version')

    # Validate every existing clone before making any new reference directory.
    $missing = @()
    foreach ($reference in $references) {
        $path = Get-ReferencePath $reference.Name
        if ($null -eq (Get-OptionalItem $path)) {
            $missing += $reference
        }
        else {
            Assert-Reference $reference $path
            Write-Output "Verified $($reference.Name) at $($reference.Commit)."
        }
    }
    if ($VerifyOnly) {
        if ($missing.Count -ne 0) {
            throw "Missing reference clones: $(($missing | ForEach-Object { $_.Name }) -join ', '). VerifyOnly creates nothing."
        }
        Write-Output 'All seven optional reference clones match their pinned sources.'
        exit 0
    }
    if ($missing.Count -ne 0 -and $null -eq $rootItem) {
        Assert-NoLinkedPath $referenceRoot
        $null = New-Item -ItemType Directory -Path $referenceRoot
    }
    foreach ($reference in $missing) {
        $path = Get-ReferencePath $reference.Name
        if ($null -ne (Get-OptionalItem $path)) { throw "Reference target appeared during bootstrap: $path" }
        Write-Output "Cloning $($reference.Name) with full history."
        $null = Invoke-CheckedGit @('clone', '--origin', 'upstream', '--no-checkout', '--', $reference.Url, $path)
        Assert-IndependentRepository $path
        if ($reference.ContainsKey('Branch')) {
            $null = Invoke-CheckedGit @('-C', $path, 'checkout', '-b', $reference.Branch, $reference.Commit)
        }
        else {
            $null = Invoke-CheckedGit @('-C', $path, 'checkout', '--detach', $reference.Commit)
        }
        Assert-Reference $reference $path
        Write-Output "Verified $($reference.Name) at $($reference.Commit)."
    }
    Write-Output 'Reference bootstrap complete. Existing clones and the project remote were not changed.'
}
catch {
    Write-Error -Message ($_.Exception.Message + ' No existing clone is fetched, reset, or overwritten. Inspect any interrupted clone manually.') -ErrorAction Continue
    exit 1
}
