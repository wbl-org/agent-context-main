Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$script:ManagedMarkerName = '.agent-context-managed.json'
# Skill staging and backups live beside a skill root, never in it: Claude loads
# every folder of the root that holds a SKILL.md, hidden or not, as a skill.
$script:SkillStagingFolderName = '.agent-context-staging'
$script:SkillBackupFolderName = '.agent-context-skill-backups'
$script:SkillStagingMaximumAge = [TimeSpan]::FromMinutes(10)
$script:LegacySkillBackupPattern = '^(?<name>[A-Za-z0-9][A-Za-z0-9._-]*?)\.backup-\d{8}-\d{9}(?:-\d+)?$'
$script:LegacySkillStagingPattern = '^\..*\.agent-context-staging-'
$script:PythonCommand = $null
# The setup's Python helpers import tomllib, which Python 3.11 added.
$script:MinimumPythonVersion = [version]'3.11'
$script:PythonSkipped = @()
$script:LegacyBlockStart = '<!-- BEGIN WBLD4A AGENT-CONTEXT MANAGED BLOCK -->'
$script:LegacyBlockEnd = '<!-- END WBLD4A AGENT-CONTEXT MANAGED BLOCK -->'
$script:ClaudeRepositoryExcludeStart = '# BEGIN Agent Context managed Claude skills'
$script:ClaudeRepositoryExcludeEnd = '# END Agent Context managed Claude skills'

function Resolve-NormalizedPath {
    param([Parameter(Mandatory = $true)][string]$Path)

    $full = [System.IO.Path]::GetFullPath($Path)
    $root = [System.IO.Path]::GetPathRoot($full)
    while (($full.Length -gt $root.Length) -and
        (($full.EndsWith([System.IO.Path]::DirectorySeparatorChar)) -or
        ($full.EndsWith([System.IO.Path]::AltDirectorySeparatorChar)))) {
        $full = $full.Substring(0, $full.Length - 1)
    }
    return $full
}

function Test-PathWithin {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Parent
    )

    $normalizedPath = Resolve-NormalizedPath $Path
    $normalizedParent = Resolve-NormalizedPath $Parent
    $prefix = if ($normalizedParent.EndsWith([System.IO.Path]::DirectorySeparatorChar) -or
        $normalizedParent.EndsWith([System.IO.Path]::AltDirectorySeparatorChar)) {
        $normalizedParent
    }
    else {
        $normalizedParent + [System.IO.Path]::DirectorySeparatorChar
    }
    return $normalizedPath.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)
}

function Test-PathAtOrWithin {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Parent
    )

    $normalizedPath = Resolve-NormalizedPath $Path
    $normalizedParent = Resolve-NormalizedPath $Parent
    return [string]::Equals(
        $normalizedPath,
        $normalizedParent,
        [System.StringComparison]::OrdinalIgnoreCase
    ) -or (Test-PathWithin -Path $normalizedPath -Parent $normalizedParent)
}

function Test-PathsOverlap {
    param(
        [Parameter(Mandatory = $true)][string]$Left,
        [Parameter(Mandatory = $true)][string]$Right
    )

    return (Test-PathAtOrWithin -Path $Left -Parent $Right) -or
        (Test-PathAtOrWithin -Path $Right -Parent $Left)
}

function Assert-NoReparsePathComponents {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Label
    )

    $normalized = Resolve-NormalizedPath $Path
    $root = [System.IO.Path]::GetPathRoot($normalized)
    $relative = $normalized.Substring($root.Length)
    $parts = @($relative.Split([char[]]@(
        [System.IO.Path]::DirectorySeparatorChar,
        [System.IO.Path]::AltDirectorySeparatorChar
    ), [System.StringSplitOptions]::RemoveEmptyEntries))
    $current = $root
    foreach ($part in $parts) {
        $candidate = Join-Path $current $part
        $item = Get-PathItem $candidate
        if ($null -eq $item) {
            break
        }
        if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "$Label contains or traverses a reparse point: $candidate"
        }
        $current = $candidate
    }
}

function Assert-NonOverlappingRoots {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][hashtable]$ManagedRoots
    )

    foreach ($name in @($ManagedRoots.Keys)) {
        $path = [string]$ManagedRoots[$name]
        if (Test-PathsOverlap -Left $path -Right $RepositoryPath) {
            throw "Managed root '$name' overlaps the Agent Context checkout: $path"
        }
    }
    $names = @($ManagedRoots.Keys | Sort-Object)
    for ($leftIndex = 0; $leftIndex -lt $names.Count; $leftIndex++) {
        for ($rightIndex = $leftIndex + 1; $rightIndex -lt $names.Count; $rightIndex++) {
            $leftName = $names[$leftIndex]
            $rightName = $names[$rightIndex]
            $leftPath = [string]$ManagedRoots[$leftName]
            $rightPath = [string]$ManagedRoots[$rightName]
            if (Test-PathsOverlap -Left $leftPath -Right $rightPath) {
                throw "Managed roots '$leftName' and '$rightName' overlap: '$leftPath' and '$rightPath'."
            }
        }
    }
}

function Get-ObjectProperty {
    param(
        [AllowNull()][object]$Object,
        [Parameter(Mandatory = $true)][string]$Name,
        [AllowNull()][object]$Default = $null
    )

    if ($null -eq $Object) {
        return $Default
    }
    $property = $Object.PSObject.Properties[$Name]
    if ($null -eq $property) {
        return $Default
    }
    return $property.Value
}

function Get-PathItem {
    param([Parameter(Mandatory = $true)][string]$Path)

    $parent = Split-Path -Parent $Path
    $leaf = Split-Path -Leaf $Path
    if ([string]::IsNullOrWhiteSpace($parent) -or (-not (Test-Path -LiteralPath $parent -PathType Container))) {
        return $null
    }

    $pathItems = @(Get-ChildItem -LiteralPath $parent -Force -ErrorAction Stop | Where-Object {
        [string]::Equals($_.Name, $leaf, [System.StringComparison]::OrdinalIgnoreCase)
    })
    if ($pathItems.Count -gt 1) {
        throw "Multiple filesystem entries resolve to '$Path'."
    }
    if ($pathItems.Count -eq 1) {
        return $pathItems[0]
    }
    return $null
}

function Test-ByteArraysEqual {
    param(
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][byte[]]$Left,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][byte[]]$Right
    )

    if ($Left.Length -ne $Right.Length) {
        return $false
    }
    for ($index = 0; $index -lt $Left.Length; $index++) {
        if ($Left[$index] -ne $Right[$index]) {
            return $false
        }
    }
    return $true
}

function Write-BytesAtomic {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][byte[]]$Bytes
    )

    $existingItem = Get-PathItem $Path
    if (($null -ne $existingItem) -and
        ($existingItem.PSIsContainer -or
        (($existingItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0))) {
        throw "Refusing to replace a non-regular file: $Path"
    }

    $parent = Split-Path -Parent $Path
    if ($parent) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }

    if ($null -ne $existingItem) {
        $existing = [System.IO.File]::ReadAllBytes($Path)
        if (Test-ByteArraysEqual -Left $existing -Right $Bytes) {
            return $false
        }
    }

    $temporary = Join-Path $parent ('.' + (Split-Path -Leaf $Path) + '.tmp-' + [Guid]::NewGuid().ToString('N'))
    try {
        [System.IO.File]::WriteAllBytes($temporary, $Bytes)
        if ($null -ne $existingItem) {
            try {
                # A plain $null reaches .NET as an empty backup path, which Replace always refuses.
                [System.IO.File]::Replace($temporary, $Path, [NullString]::Value)
            }
            catch {
                Move-Item -LiteralPath $temporary -Destination $Path -Force
            }
        }
        else {
            Move-Item -LiteralPath $temporary -Destination $Path
        }
    }
    finally {
        if (Test-Path -LiteralPath $temporary -PathType Leaf) {
            Remove-Item -LiteralPath $temporary -Force
        }
    }
    return $true
}

function Write-Utf8NoBomAtomic {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Content
    )

    $encoding = New-Object System.Text.UTF8Encoding($false, $true)
    return Write-BytesAtomic -Path $Path -Bytes $encoding.GetBytes($Content)
}

function Read-Utf8JsonFile {
    param([Parameter(Mandatory = $true)][string]$Path)

    $item = Get-PathItem $Path
    if (($null -eq $item) -or $item.PSIsContainer -or
        (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw "JSON state must be a regular file: $Path"
    }
    $bytes = [System.IO.File]::ReadAllBytes($Path)
    $offset = 0
    if (($bytes.Length -ge 3) -and ($bytes[0] -eq 0xEF) -and
        ($bytes[1] -eq 0xBB) -and ($bytes[2] -eq 0xBF)) {
        $offset = 3
    }
    $encoding = New-Object System.Text.UTF8Encoding($false, $true)
    $text = $encoding.GetString($bytes, $offset, $bytes.Length - $offset)
    return $text | ConvertFrom-Json
}

function Get-StringSha256 {
    param([Parameter(Mandatory = $true)][string]$Value)

    $encoding = New-Object System.Text.UTF8Encoding($false)
    $algorithm = [System.Security.Cryptography.SHA256]::Create()
    try {
        $hash = $algorithm.ComputeHash($encoding.GetBytes($Value))
    }
    finally {
        $algorithm.Dispose()
    }
    return ([BitConverter]::ToString($hash)).Replace('-', '').ToLowerInvariant()
}

function Get-FileSha256 {
    param([Parameter(Mandatory = $true)][string]$Path)

    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Invoke-GitResult {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)

    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        # Before Git 2.47.1, a command that starts the filesystem monitor can wait for it forever.
        $output = @(& git -c core.fsmonitor=false @Arguments 2>&1)
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
    return [PSCustomObject]@{
        ExitCode = $exitCode
        Output = @($output | ForEach-Object { $_.ToString() })
    }
}

function Invoke-Git {
    param(
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [switch]$CaptureOutput,
        [switch]$AllowFailure
    )

    $result = Invoke-GitResult -Arguments $Arguments
    if (($result.ExitCode -ne 0) -and (-not $AllowFailure)) {
        $details = if ($result.Output.Count -gt 0) {
            $result.Output -join [Environment]::NewLine
        }
        else {
            "git exited with code $($result.ExitCode)."
        }
        throw (Remove-UrlUserInfo "Git command failed: git $($Arguments -join ' ')`n$details")
    }
    if ($CaptureOutput) {
        return @($result.Output)
    }
}

function Remove-UrlUserInfo {
    param([AllowEmptyString()][string]$Text)

    # A URL can carry a user name or token before its host (a clone URL, Git's echo of it);
    # a message never repeats it. The user information runs to the last @ before the next /
    # on its line, quotes and spaces included; a password must percent-encode a /, as Git
    # rejects a URL whose user information holds one.
    return [Regex]::Replace($Text, '([A-Za-z][A-Za-z0-9+.-]*://)[^/\r\n]*@', '$1')
}

# GitHub transferred WBLD4A/agent-context to wbl-org/agent-context on 2026-11-03.
# Setup state and installed-skill markers keep the identity they recorded, so the
# new location resolves to it.
$script:RepositoryIdentityAliases = @{ 'github.com/wbl-org/agent-context' = 'github.com/wbld4a/agent-context' }

function Get-GitRemoteIdentity {
    param([Parameter(Mandatory = $true)][string]$RemoteUrl)

    $trimmed = $RemoteUrl.Trim().TrimEnd('/')
    if ($trimmed.StartsWith('file://', [System.StringComparison]::OrdinalIgnoreCase)) {
        try {
            $uri = New-Object System.Uri($trimmed)
            return (Resolve-NormalizedPath $uri.LocalPath).ToLowerInvariant()
        }
        catch {
            return $trimmed.ToLowerInvariant()
        }
    }
    if ([System.IO.Path]::IsPathRooted($trimmed)) {
        return (Resolve-NormalizedPath $trimmed).ToLowerInvariant()
    }

    $match = [Regex]::Match($trimmed, '^(?:https?|ssh)://(?:[^@/]+@)?(?<host>[^/:]+)(?::\d+)?/(?<path>.+)$')
    if (-not $match.Success) {
        $match = [Regex]::Match($trimmed, '^(?:[^@/:]+@)?(?<host>[^:]+):(?<path>.+)$')
    }
    if ($match.Success) {
        $hostName = $match.Groups['host'].Value.ToLowerInvariant()
        $repositoryPath = $match.Groups['path'].Value.Trim('/').Replace('\', '/')
        if ($repositoryPath.EndsWith('.git', [System.StringComparison]::OrdinalIgnoreCase)) {
            $repositoryPath = $repositoryPath.Substring(0, $repositoryPath.Length - 4)
        }
        $identity = "$hostName/$($repositoryPath.ToLowerInvariant())"
        if ($script:RepositoryIdentityAliases.ContainsKey($identity)) {
            return $script:RepositoryIdentityAliases[$identity]
        }
        return $identity
    }
    return $trimmed.ToLowerInvariant()
}

function Get-RepositoryHead {
    param([Parameter(Mandatory = $true)][string]$RepositoryPath)

    $head = ((Invoke-Git -Arguments @('-C', $RepositoryPath, 'rev-parse', 'HEAD') -CaptureOutput) | Select-Object -First 1).Trim().ToLowerInvariant()
    if ($head -notmatch '^[0-9a-f]{40}$') {
        throw "Git did not return a full 40-character commit SHA for '$RepositoryPath'. Received: $head"
    }
    return $head
}

function Get-RepositoryChanges {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [string[]]$Pathspecs = @()
    )

    $arguments = @('-C', $RepositoryPath, 'status', '--porcelain=v1', '--untracked-files=all')
    if ($Pathspecs.Count -gt 0) {
        $arguments += '--'
        $arguments += $Pathspecs
    }
    $status = @(Invoke-Git -Arguments $arguments -CaptureOutput)
    return @($status | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
}

function Test-RepositoryClean {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [string[]]$Pathspecs = @()
    )

    return @(Get-RepositoryChanges -RepositoryPath $RepositoryPath -Pathspecs $Pathspecs).Count -eq 0
}

function Get-ClientFragmentPathspecs {
    param(
        [Parameter(Mandatory = $true)][string]$Client,
        [switch]$Instruction,
        [switch]$Config
    )

    $instructionFragments = @{
        Codex = 'setup/codex-local/AGENTS.fragment.md'
        Claude = 'setup/claude-local/CLAUDE.fragment.md'
        Copilot = 'setup/copilot-local/copilot-instructions.md'
        Antigravity = 'setup/antigravity-local/GEMINI.fragment.md'
    }
    # Portable native-config fragments merged by -ClaudeSettingsSync / -CodexConfigSync.
    $configFragments = @{
        Codex = @('setup/codex-local/config.fragment.toml', 'setup/codex-local/hooks.fragment.json')
        Claude = 'setup/claude-local/settings.fragment.json'
    }
    $pathspecs = @()
    if ($Instruction -and $instructionFragments.ContainsKey($Client)) {
        $pathspecs += $instructionFragments[$Client]
    }
    if ($Config -and $configFragments.ContainsKey($Client)) {
        $pathspecs += $configFragments[$Client]
    }
    return $pathspecs
}

function Get-ProtectedSourcePathspecs {
    param(
        [string[]]$FragmentClients = @(),
        [string[]]$ConfigFragmentClients = @()
    )

    # Installed inputs must stay commit-identified; every other checkout path
    # (logs, plans, docs, scripts) may carry unrelated local changes in sync mode.
    # Only the fragments of clients whose instructions are being installed count,
    # and only the native-config fragments of clients whose config sync is active.
    # The routing registry is an input because its route effort levels are
    # projected into the Claude-native skill copies, and the permission registry
    # because its active profile reaches the bootstraps and the native configs.
    # Python bytecode caches written next to an imported skill script are
    # regenerated, never skill content, and committed bytecode is rejected by
    # the skills check. The ignored-file guard likewise exempts generated
    # caches, but refuses other ignored skill content.
    $pathspecs = @(
        '.agents/skills',
        '.agents/manifest.yaml',
        '.agents/routing.json',
        '.agents/permissions.json',
        '.agents/scheduled-tasks',
        'setup/claude-local/agents',
        ':(glob).agents/repository/*/manifest.yaml',
        ':(exclude,glob).agents/skills/**/__pycache__/**',
        ':(exclude,glob).agents/skills/**/*.py[co]'
    )
    foreach ($client in @($FragmentClients | Sort-Object -Unique)) {
        $pathspecs += @(Get-ClientFragmentPathspecs -Client $client -Instruction)
    }
    foreach ($client in @($ConfigFragmentClients | Sort-Object -Unique)) {
        $pathspecs += @(Get-ClientFragmentPathspecs -Client $client -Config)
    }
    return $pathspecs
}

function Get-NativeConfigFragmentClients {
    param(
        [Parameter(Mandatory = $true)][string]$StatePath,
        [Parameter(Mandatory = $true)][string[]]$SelectedClients,
        [Parameter(Mandatory = $true)][string]$ClaudeSettingsSync,
        [Parameter(Mandatory = $true)][string]$CodexConfigSync
    )

    # The protected-input set is needed before the checkout is prepared, so the
    # previous state is peeked at tolerantly; the authoritative read happens later.
    $state = $null
    try {
        $state = Read-SetupState -StatePath $StatePath
    }
    catch {
        $state = $null
    }
    $clients = @()
    $requests = @(
        [PSCustomObject]@{ Client = 'Claude'; Key = 'claudeSettingsSync'; Requested = $ClaudeSettingsSync },
        [PSCustomObject]@{ Client = 'Codex'; Key = 'codexConfigSync'; Requested = $CodexConfigSync }
    )
    foreach ($request in $requests) {
        if (-not ($SelectedClients -contains $request.Client)) { continue }
        $entry = Get-ObjectProperty $state $request.Key $null
        $wasEnabled = ($null -ne $entry) -and [bool](Get-ObjectProperty $entry 'enabled' $false)
        if (($request.Requested -eq 'Enable') -or (($request.Requested -eq 'Unchanged') -and $wasEnabled)) {
            $clients += $request.Client
        }
    }
    return $clients
}

function Test-ProtectedInputsUnchanged {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][string]$FromCommit,
        [Parameter(Mandatory = $true)][string]$ToCommit,
        [Parameter(Mandatory = $true)][string[]]$Pathspecs
    )

    # Exit 0 proves the installed inputs are byte-identical between the two
    # commits; an unknown commit or any difference (exit 1/128) means reconcile.
    $diff = Invoke-GitResult -Arguments (@('-C', $RepositoryPath, 'diff', '--quiet', $FromCommit, $ToCommit, '--') + $Pathspecs)
    return $diff.ExitCode -eq 0
}

function Assert-ProtectedSourcesClean {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][string[]]$Pathspecs,
        [Parameter(Mandatory = $true)][string]$Context
    )

    $changes = @(Get-RepositoryChanges -RepositoryPath $RepositoryPath -Pathspecs $Pathspecs)
    if ($changes.Count -gt 0) {
        $sample = @($changes | Select-Object -First 5 | ForEach-Object { $_.Trim() }) -join '; '
        throw "Protected Agent Context installation inputs have local changes ($($changes.Count)); $Context Commit or otherwise resolve them without reset, stash, or discard: $sample"
    }
}

function Get-PushGateState {
    param([Parameter(Mandatory = $true)][string]$RepositoryPath)

    # A hooks path other than setup/git-hooks, such as its absolute form, is active
    # when its pre-push is byte-identical to the versioned one, as in scripts/git_state.py.
    $managed = 'setup/git-hooks'
    $versioned = Join-Path $RepositoryPath 'setup\git-hooks\pre-push'
    if (-not (Test-Path -LiteralPath $versioned -PathType Leaf)) {
        return [PSCustomObject]@{ Status = 'unavailable'; Managed = $managed; Current = '' }
    }
    $current = Invoke-GitResult -Arguments @('-C', $RepositoryPath, 'config', '--get', 'core.hooksPath')
    $value = if ($current.ExitCode -eq 0) { ([string]($current.Output | Select-Object -First 1)).Trim() } else { '' }
    $status = if ([string]::IsNullOrWhiteSpace($value)) {
        'unset'
    } elseif ($value -eq $managed -or (Test-SameFileBytes -Candidate (Join-HooksPath -RepositoryPath $RepositoryPath -HooksPath $value) -Reference $versioned)) {
        'active'
    } else {
        'overridden'
    }
    return [PSCustomObject]@{ Status = $status; Managed = $managed; Current = $value }
}

function Join-HooksPath {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][string]$HooksPath
    )

    # Windows PowerShell 5.1 throws on invalid path characters; such a path holds no hook.
    try {
        return [System.IO.Path]::Combine($RepositoryPath, $HooksPath, 'pre-push')
    }
    catch {
        return ''
    }
}

function Test-SameFileBytes {
    param(
        [Parameter(Mandatory = $true)][AllowEmptyString()][string]$Candidate,
        [Parameter(Mandatory = $true)][string]$Reference
    )

    if ([string]::IsNullOrEmpty($Candidate) -or -not (Test-Path -LiteralPath $Candidate -PathType Leaf)) {
        return $false
    }
    $left = [System.IO.File]::ReadAllBytes($Candidate)
    $right = [System.IO.File]::ReadAllBytes($Reference)
    if ($left.Length -ne $right.Length) {
        return $false
    }
    for ($index = 0; $index -lt $left.Length; $index++) {
        if ($left[$index] -ne $right[$index]) {
            return $false
        }
    }
    return $true
}

function Enable-PushGate {
    param([Parameter(Mandatory = $true)][string]$RepositoryPath)

    # The versioned pre-push approval gate lives in setup/git-hooks. A hooks path
    # the user already set (in any config scope) is reported, never overwritten.
    $gate = Get-PushGateState -RepositoryPath $RepositoryPath
    if ($gate.Status -eq 'unset') {
        Invoke-Git -Arguments @('-C', $RepositoryPath, 'config', 'core.hooksPath', $gate.Managed)
        return $null
    }
    if ($gate.Status -eq 'overridden') {
        return "core.hooksPath is '$($gate.Current)', so the Agent Context pre-push approval gate in $($gate.Managed) is not active."
    }
    return $null
}

function Get-GitVersion {
    # The installed Git version, or $null when Git does not print a readable one.
    $result = Invoke-GitResult -Arguments @('version')
    if (($result.ExitCode -eq 0) -and ((($result.Output | Select-Object -First 1) -as [string]) -match '^git version (\d+)\.(\d+)(?:\.(\d+))?')) {
        $patch = if ($Matches.ContainsKey(3)) { [int]$Matches[3] } else { 0 }
        return [version]::new([int]$Matches[1], [int]$Matches[2], $patch)
    }
    return $null
}

function Get-FsmonitorWarning {
    param([AllowNull()][version]$Version)

    # Says that Git is too old for the filesystem monitor, or returns $null: before Git 2.47.1, a command that starts
    # the monitor can wait for it forever (git/git 51907f8fee).
    if (($null -ne $Version) -and ($Version -ge [version]'2.47.1')) {
        return $null
    }
    $found = if ($null -eq $Version) { 'The Git version could not be read' } else { "Git $Version is too old" }
    return "${found}: before Git 2.47.1, its filesystem monitor can hang Git commands forever, so setup turns core.fsmonitor off in the checkout. Update Git (Windows: winget upgrade Git.Git), then rerun setup."
}

function Set-GitConfigValue {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$Value
    )

    $current = Invoke-GitResult -Arguments @('-C', $RepositoryPath, 'config', '--local', '--get', $Name)
    if (($current.ExitCode -eq 0) -and ((($current.Output | Select-Object -First 1) -as [string]) -eq $Value)) {
        return
    }
    Invoke-Git -Arguments @('-C', $RepositoryPath, 'config', $Name, $Value)
}

function Assert-NoIgnoredManagedSourceFiles {
    param([Parameter(Mandatory = $true)][string]$RepositoryPath)

    $ignored = @(Invoke-Git -Arguments @(
        '-C', $RepositoryPath, '-c', 'core.quotePath=true',
        'ls-files', '--others', '--ignored', '--exclude-standard', '--', '.agents/skills'
    ) -CaptureOutput)
    # Git's C-quoted form is ASCII, including on Windows PowerShell 5.1.
    # Only strip enclosing quotes for classification: Git never escapes
    # '/' or the printable ASCII cache markers, and its escapes cannot turn
    # into those markers. The inner form preserves the segment and suffix
    # tests (including the nonempty stem). Do not trim whitespace.
    # Keep Git's original, unambiguous display form for refusal diagnostics.
    $ignored = @($ignored | Where-Object {
        $candidate = [string]$_
        if ($candidate.StartsWith('"') -and $candidate.EndsWith('"') -and $candidate.Length -ge 2) {
            $candidate = $candidate.Substring(1, $candidate.Length - 2)
        }
        ($candidate.Length -gt 0) -and (-not (Test-BytecodeCachePath $candidate))
    })
    if ($ignored.Count -gt 0) {
        throw "Ignored files exist under the managed skill source and cannot be installed as commit-identified content: $($ignored -join ', ')"
    }
}

function Get-UnverifiedPendingCommit {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Commit,
        [Parameter(Mandatory = $true)][string]$SignersFile,
        [string]$KeyFile = (Join-Path $PSScriptRoot 'github-web-flow.asc')
    )

    # Same rule as _unverified_pending_commit in agent_context_setup/repository.py, which explains it: the newest
    # commit to fast-forward to that neither an allowed signer nor a merge signed by GitHub accounts for, $null when
    # there is none, and $Commit when the check cannot run.
    $githubFingerprint = '968479A1AFF927E37D1A566BB5690EEEBB952194'
    $keyring = Join-Path ([System.IO.Path]::GetTempPath()) ('agent-context-keyring-' + [guid]::NewGuid().ToString('N'))
    $savedGnuPgHome = $env:GNUPGHOME
    try {
        $armored = [System.IO.File]::ReadAllText($KeyFile).Replace("`r`n", "`n")
        $body = ($armored -split "`n`n", 2)[1]
        $key = [System.Convert]::FromBase64String(($body -split "`n=", 2)[0])
        New-Item -ItemType Directory -Path $keyring | Out-Null
        [System.IO.File]::WriteAllBytes((Join-Path $keyring 'pubring.gpg'), $key)
        $env:GNUPGHOME = $keyring
        $arguments = @(
            '-C', $Path, '-c', "gpg.ssh.allowedSignersFile=$SignersFile", 'log', '--first-parent',
            '--max-count=100', '--no-show-signature', '--no-color', '--format=%H|%G?|%GP|%GF|%P', "HEAD..$Commit"
        )
        $log = Invoke-GitResult -Arguments $arguments
        # Git for Windows' own gpg takes a drive letter for a relative path and finds no key there, while a native
        # Gpg4win needs that form: try the other one only when a signature could not be checked, and keep it only
        # when it checks more of them.
        $uncheckedLine = '^[0-9a-f]{40,64}\|E\|'
        $unchecked = @($log.Output | Where-Object { $_ -cmatch $uncheckedLine }).Count
        if (($unchecked -gt 0) -and ($keyring -match '^([A-Za-z]):[\\/](.*)$')) {
            $env:GNUPGHOME = '/' + $Matches[1].ToLowerInvariant() + '/' + $Matches[2].Replace('\', '/')
            $retry = Invoke-GitResult -Arguments $arguments
            if (($retry.ExitCode -eq 0) -and (@($retry.Output | Where-Object { $_ -cmatch $uncheckedLine }).Count -lt $unchecked)) {
                $log = $retry
            }
        }
    }
    catch {
        return $Commit
    }
    finally {
        $env:GNUPGHOME = $savedGnuPgHome
        Remove-Item -LiteralPath $keyring -Recurse -Force -ErrorAction SilentlyContinue
    }
    $pending = @($log.Output | Where-Object { $_ -cmatch '^[0-9a-f]{40,64}\|\w\|[^|]*\|[^|]*\|[0-9a-f ]*$' })
    if (($log.ExitCode -ne 0) -or ($pending.Count -eq 0)) {
        return $Commit
    }
    $expected = $Commit
    foreach ($line in $pending) {
        $pendingCommit, $status, $primaryFingerprint, $fingerprint, $parents = $line.Split('|')
        if ($pendingCommit -cne $expected) {
            return $Commit
        }
        if (($status -ceq 'G') -and $fingerprint.StartsWith('SHA256:')) {
            return $null
        }
        if (($status -cnotin @('G', 'U')) -or ($primaryFingerprint -cne $githubFingerprint) -or ($parents.Trim() -notmatch ' ')) {
            return $pendingCommit
        }
        $expected = $parents.Split(' ')[0]
    }
    $reached = Invoke-GitResult -Arguments @('-C', $Path, 'merge-base', '--is-ancestor', $expected, 'HEAD')
    if ($reached.ExitCode -ne 0) {
        return $Commit
    }
    return $null
}

function Test-FetchedHeadSigned {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Commit,
        [switch]$SyncMode
    )

    # Optional trust anchor for the fast-forward: the git setting agentcontext.allowedSignersFile of the checkout
    # names an SSH allowed-signers file kept outside the checkout. Once it is set, the fetched head must carry a
    # valid signature of one of those keys: the signature covers the whole history under it, so one check covers
    # the range. An OpenPGP or X.509 signature never counts. Sync mode can explicitly opt into advisory verification through local Git config, which also
    # accepts the merges that GitHub signed itself.
    # Without an allowed-signers setting nothing is verified (Verified = $null).
    $configured = Invoke-GitResult -Arguments @('-C', $Path, 'config', '--get', 'agentcontext.allowedSignersFile')
    $file = (@($configured.Output | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Select-Object -First 1) -join '').Trim()
    if (($configured.ExitCode -ne 0) -or [string]::IsNullOrWhiteSpace($file)) {
        return [PSCustomObject]@{ Verified = $null; Detail = ''; Advisory = $false }
    }
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) {
        return [PSCustomObject]@{ Verified = $false; Detail = "the allowed signers file '$file' does not exist"; Advisory = $false }
    }
    $sshTrust = @('-C', $Path, '-c', 'gpg.format=ssh', '-c', "gpg.ssh.allowedSignersFile=$file")
    $verify = Invoke-GitResult -Arguments ($sshTrust + @('verify-commit', $Commit))
    $signature = @()
    if ($verify.ExitCode -eq 0) {
        # Git picks the verifier from the signature itself, so verify-commit also accepts any key of the user's
        # GnuPG keyring; only an SSH signature has a SHA256: fingerprint.
        $signature = @((Invoke-GitResult -Arguments ($sshTrust + @('log', '-1', '--no-show-signature', '--no-color', '--format=%G?|%GF', $Commit))).Output)
    }
    if (@($signature | Where-Object { ([string]$_).StartsWith('G|SHA256:') }).Count -eq 0) {
        $advisory = $false
        if ($SyncMode) {
            $policy = Invoke-GitResult -Arguments @('-C', $Path, 'config', '--local', '--get-all', 'agentcontext.syncSignaturePolicy')
            $advisory = ($policy.ExitCode -eq 0) -and (@($policy.Output).Count -eq 1) -and ($policy.Output[0] -ceq 'warn')
        }
        if ($advisory) {
            $unverified = Get-UnverifiedPendingCommit -Path $Path -Commit $Commit -SignersFile $file
            if ($null -eq $unverified) {
                return [PSCustomObject]@{ Verified = $true; Detail = ''; Advisory = $false }
            }
            $Commit = $unverified
        }
        return [PSCustomObject]@{ Verified = $false; Detail = "commit $($Commit.Substring(0, 12)) has no valid signature of an allowed signer"; Advisory = $advisory }
    }
    return [PSCustomObject]@{ Verified = $true; Detail = ''; Advisory = $false }
}

function Initialize-Repository {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Url,
        [Parameter(Mandatory = $true)][string]$Branch,
        [Parameter(Mandatory = $true)][string]$GitUserName,
        [switch]$SkipUpdate,
        [switch]$AllowUnrelatedLocalChanges,
        [string[]]$ProtectedPathspecs = @(),
        [switch]$NoClone
    )

    if ($AllowUnrelatedLocalChanges -and ($ProtectedPathspecs.Count -eq 0)) {
        throw '-AllowUnrelatedLocalChanges requires the protected installation pathspecs.'
    }
    Assert-NoReparsePathComponents -Path $Path -Label 'Repository path'
    $existing = Get-PathItem $Path
    if (($null -eq $existing) -and $NoClone) {
        throw "The Agent Context checkout is missing: $Path. Run the local-agent setup to clone it."
    }
    if ($null -eq $existing) {
        $parent = Split-Path -Parent $Path
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
        $staging = Join-Path $parent ('.agent-context-clone-' + [Guid]::NewGuid().ToString('N'))
        try {
            Invoke-Git -Arguments @('clone', '--branch', $Branch, '--single-branch', $Url, $staging)
            if ($null -ne (Get-PathItem $Path)) {
                throw "Repository destination appeared during clone: $Path"
            }
            Move-Item -LiteralPath $staging -Destination $Path
        }
        finally {
            if (Test-Path -LiteralPath $staging -PathType Container) {
                Remove-Item -LiteralPath $staging -Recurse -Force
            }
        }
    }
    elseif (-not $existing.PSIsContainer) {
        throw "RepositoryPath exists but is not a directory: $Path"
    }
    Assert-NoReparsePathComponents -Path $Path -Label 'Repository path'

    $inside = ((Invoke-Git -Arguments @('-C', $Path, 'rev-parse', '--is-inside-work-tree') -CaptureOutput) | Select-Object -First 1).Trim()
    if ($inside -ne 'true') {
        throw "RepositoryPath is not a Git working tree: $Path"
    }

    $origin = ((Invoke-Git -Arguments @('-C', $Path, 'remote', 'get-url', 'origin') -CaptureOutput) | Select-Object -First 1).Trim()
    if ([string]::IsNullOrWhiteSpace($origin)) {
        throw "The checkout has no origin remote: $Path"
    }
    $expectedIdentity = Get-GitRemoteIdentity $Url
    $actualIdentity = Get-GitRemoteIdentity $origin
    if (-not [string]::Equals($actualIdentity, $expectedIdentity, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "The checkout origin does not match the expected repository. Expected: $(Remove-UrlUserInfo $Url). Current origin: $(Remove-UrlUserInfo $origin)"
    }

    Set-GitConfigValue -RepositoryPath $Path -Name 'core.longpaths' -Value 'true'
    $fsmonitor = if ($null -eq (Get-FsmonitorWarning -Version (Get-GitVersion))) { 'true' } else { 'false' }
    Set-GitConfigValue -RepositoryPath $Path -Name 'core.fsmonitor' -Value $fsmonitor
    Set-GitConfigValue -RepositoryPath $Path -Name 'core.untrackedCache' -Value 'true'
    if (-not [string]::IsNullOrWhiteSpace($GitUserName)) {
        Set-GitConfigValue -RepositoryPath $Path -Name 'user.name' -Value $GitUserName
    }

    if ($AllowUnrelatedLocalChanges) {
        Assert-ProtectedSourcesClean -RepositoryPath $Path -Pathspecs $ProtectedPathspecs -Context 'setup will not fetch, update, or install from them.'
    }
    elseif (-not (Test-RepositoryClean $Path)) {
        throw "The repository has local changes. Setup will not fetch, update, or install from a dirty checkout. Commit or otherwise resolve the local changes without reset, stash, or discard, then rerun."
    }

    $currentBranch = ((Invoke-Git -Arguments @('-C', $Path, 'branch', '--show-current') -CaptureOutput) | Select-Object -First 1).Trim()
    if ([string]::IsNullOrWhiteSpace($currentBranch)) {
        throw "The repository is in detached HEAD state. Check out '$Branch' explicitly, then rerun."
    }
    if ($currentBranch -ne $Branch) {
        throw "The repository is on branch '$currentBranch', not '$Branch'. Switch branches explicitly, then rerun."
    }

    # In sync mode every update obstacle becomes a warning: the installed
    # surfaces are then reconciled from the local commit, never from a rewritten one.
    $warnings = New-Object 'System.Collections.Generic.List[string]'
    $previousHead = Get-RepositoryHead $Path
    $fetched = $false
    # FETCH_HEAD is shared by every fetch of the checkout, so a concurrent one
    # can empty it before it is read; the explicit tracking ref is updated
    # atomically, whatever remote.origin.fetch maps.
    $trackingRef = "refs/remotes/origin/$Branch"
    if (-not $SkipUpdate) {
        $fetchArguments = @('-C', $Path, 'fetch', '--prune', 'origin', "+refs/heads/${Branch}:$trackingRef")
        if ($AllowUnrelatedLocalChanges) {
            # Sync mode runs at session start: abort a stalled HTTP transfer
            # instead of holding the session until the hook timeout.
            $fetch = Invoke-GitResult -Arguments (@('-c', 'http.lowSpeedLimit=1000', '-c', 'http.lowSpeedTime=10') + $fetchArguments)
            $fetched = $fetch.ExitCode -eq 0
            if (-not $fetched) {
                $warnings.Add("Fetching origin/$Branch failed; installed skills follow the local commit.") | Out-Null
            }
        }
        else {
            Invoke-Git -Arguments $fetchArguments
            $fetched = $true
        }
    }
    if ($fetched) {
        $head = Get-RepositoryHead $Path
        $remoteHead = ((Invoke-Git -Arguments @('-C', $Path, 'rev-parse', '--verify', "$trackingRef^{commit}") -CaptureOutput) | Select-Object -First 1).Trim().ToLowerInvariant()
        if ($remoteHead -notmatch '^[0-9a-f]{40}$') {
            throw "Unable to resolve the fetched origin/$Branch commit to a full SHA."
        }
        if ($head -ne $remoteHead) {
            $forward = Invoke-GitResult -Arguments @('-C', $Path, 'merge-base', '--is-ancestor', $head, $remoteHead)
            $signed = $null
            if ($forward.ExitCode -eq 0) {
                $signed = Test-FetchedHeadSigned -Path $Path -Commit $remoteHead -SyncMode:$AllowUnrelatedLocalChanges
            }
            if (($null -ne $signed) -and ($signed.Verified -eq $false) -and (-not $signed.Advisory)) {
                if (-not $AllowUnrelatedLocalChanges) {
                    throw "Setup will not fast-forward '$Branch' to an unverified origin/${Branch}: $($signed.Detail)."
                }
                $warnings.Add("Fast-forwarding '$Branch' to origin/$Branch was refused: $($signed.Detail); installed skills follow the local commit.") | Out-Null
            }
            elseif ($forward.ExitCode -eq 0) {
                if (($null -ne $signed) -and $signed.Advisory) {
                    $warnings.Add("Signature verification of origin/$Branch failed: $($signed.Detail); continuing the fast-forward attempt under agentcontext.syncSignaturePolicy=warn.") | Out-Null
                }
                if ($AllowUnrelatedLocalChanges) {
                    $merge = Invoke-GitResult -Arguments @('-C', $Path, 'merge', '--ff-only', $remoteHead)
                    if ($merge.ExitCode -ne 0) {
                        $detail = (@($merge.Output | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Select-Object -First 2) -join ' ').Trim()
                        $warnings.Add("Fast-forwarding '$Branch' to origin/$Branch was refused by Git ($detail); installed skills follow the local commit.") | Out-Null
                    }
                }
                else {
                    Invoke-Git -Arguments @('-C', $Path, 'merge', '--ff-only', $remoteHead)
                }
            }
            else {
                $ahead = Invoke-GitResult -Arguments @('-C', $Path, 'merge-base', '--is-ancestor', $remoteHead, $head)
                if ($ahead.ExitCode -eq 0) {
                    if (-not $AllowUnrelatedLocalChanges) {
                        throw "The local '$Branch' branch is ahead of origin/$Branch. Setup will not publish, reset, or rewrite it."
                    }
                    $warnings.Add("The local '$Branch' branch is ahead of origin/$Branch; installed skills follow the local commit.") | Out-Null
                }
                elseif (-not $AllowUnrelatedLocalChanges) {
                    throw "The local '$Branch' branch has diverged from origin/$Branch. Setup will not merge, reset, rebase, or rewrite history."
                }
                else {
                    $warnings.Add("The local '$Branch' branch has diverged from origin/$Branch; installed skills follow the local commit.") | Out-Null
                }
            }
        }
    }

    if ($AllowUnrelatedLocalChanges) {
        Assert-ProtectedSourcesClean -RepositoryPath $Path -Pathspecs $ProtectedPathspecs -Context 'they changed during preparation, so installation was stopped.'
    }
    elseif (-not (Test-RepositoryClean $Path)) {
        throw "The repository became dirty during preparation; installation was stopped."
    }
    # Everything recorded so far comes from the fetch/fast-forward step; callers
    # that throttle fetches carry these forward instead of dropping them.
    $fetchWarnings = @($warnings)
    $gateWarning = Enable-PushGate -RepositoryPath $Path
    if ($null -ne $gateWarning) {
        $warnings.Add($gateWarning) | Out-Null
    }
    return [PSCustomObject]@{
        Identity = $actualIdentity
        Head = Get-RepositoryHead $Path
        PreviousHead = $previousHead
        Fetched = $fetched
        FetchAttempted = -not $SkipUpdate
        FetchWarnings = $fetchWarnings
        Warnings = @($warnings)
    }
}

function ConvertFrom-ManifestScalar {
    param([Parameter(Mandatory = $true)][string]$Value)

    $trimmed = $Value.Trim()
    if ([string]::IsNullOrWhiteSpace($trimmed)) {
        throw 'Manifest scalar cannot be empty.'
    }
    if (($trimmed.StartsWith('&')) -or ($trimmed.StartsWith('*')) -or
        ($trimmed -eq '|') -or ($trimmed -eq '>')) {
        throw "Unsupported YAML feature in manifest scalar: $trimmed"
    }
    if ($trimmed.Length -ge 2) {
        if ($trimmed.StartsWith("'") -and $trimmed.EndsWith("'")) {
            return $trimmed.Substring(1, $trimmed.Length - 2).Replace("''", "'")
        }
        if ($trimmed.StartsWith('"') -and $trimmed.EndsWith('"')) {
            $inner = $trimmed.Substring(1, $trimmed.Length - 2)
            if ($inner.Contains('\')) {
                throw 'Backslash escapes are not supported in manifest skill scalars.'
            }
            return $inner
        }
    }
    if ($trimmed.Contains('#')) {
        throw 'Inline comments are not supported in manifest skill scalars.'
    }
    return $trimmed
}

function Get-ManifestSkillEntries {
    param(
        [Parameter(Mandatory = $true)][string]$ManifestPath,
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [switch]$RequireSources,
        [switch]$SkipExtensions
    )

    if (-not (Test-Path -LiteralPath $ManifestPath -PathType Leaf)) {
        throw "The repository manifest is required but was not found: $ManifestPath"
    }
    $content = [System.IO.File]::ReadAllText($ManifestPath)
    if ($content.Contains("`t")) {
        throw "Tabs are not allowed in the repository manifest: $ManifestPath"
    }
    $lines = [Regex]::Split($content, "`r`n|`n|`r")
    $versionLines = @($lines | Where-Object { $_ -match '^version:\s*' })
    if (($versionLines.Count -ne 1) -or ($versionLines[0] -notmatch '^version:\s*1\s*$')) {
        throw 'The repository manifest must declare exactly version: 1.'
    }
    $skillManifestIndexes = @()
    for ($index = 0; $index -lt $lines.Count; $index++) {
        if ($lines[$index] -match '^skill_manifests:\s*$') {
            $skillManifestIndexes += $index
        }
    }
    if ($skillManifestIndexes.Count -gt 1) {
        throw 'The repository manifest may contain at most one top-level skill_manifests list.'
    }
    if ($SkipExtensions -and ($skillManifestIndexes.Count -gt 0)) {
        throw "Manifest extensions cannot declare nested skill_manifests lists: $ManifestPath"
    }
    $extensionPatterns = @()
    if ((-not $SkipExtensions) -and ($skillManifestIndexes.Count -eq 1)) {
        for ($index = $skillManifestIndexes[0] + 1; $index -lt $lines.Count; $index++) {
            $line = $lines[$index]
            if (($line -match '^\S') -and (-not [string]::IsNullOrWhiteSpace($line))) {
                break
            }
            if ([string]::IsNullOrWhiteSpace($line) -or $line.TrimStart().StartsWith('#')) {
                continue
            }
            $patternMatch = [Regex]::Match($line, '^  -\s*(?<value>.+?)\s*$')
            if (-not $patternMatch.Success) {
                throw "Malformed skill_manifests entry at line $($index + 1): $line"
            }
            $extensionPatterns += ConvertFrom-ManifestScalar $patternMatch.Groups['value'].Value
        }
    }
    $skillsIndexes = @()
    for ($index = 0; $index -lt $lines.Count; $index++) {
        if ($lines[$index] -match '^skills:\s*$') {
            $skillsIndexes += $index
        }
    }
    if ($skillsIndexes.Count -ne 1) {
        throw 'The repository manifest must contain exactly one top-level skills list.'
    }

    $rawEntries = @()
    $current = $null
    for ($index = $skillsIndexes[0] + 1; $index -lt $lines.Count; $index++) {
        $line = $lines[$index]
        if (($line -match '^\S') -and (-not [string]::IsNullOrWhiteSpace($line))) {
            break
        }
        if ([string]::IsNullOrWhiteSpace($line) -or $line.TrimStart().StartsWith('#')) {
            continue
        }
        $nameMatch = [Regex]::Match($line, '^  - name:\s*(?<value>.+?)\s*$')
        if ($nameMatch.Success) {
            if ($null -ne $current) {
                $rawEntries += $current
            }
            $current = [ordered]@{
                name = ConvertFrom-ManifestScalar $nameMatch.Groups['value'].Value
                path = $null
                status = $null
            }
            continue
        }
        $fieldMatch = [Regex]::Match($line, '^    (?<field>[A-Za-z][A-Za-z0-9_-]*):\s*(?<value>.+?)\s*$')
        if (($null -eq $current) -or (-not $fieldMatch.Success)) {
            throw "Malformed manifest skills entry at line $($index + 1): $line"
        }
        $field = $fieldMatch.Groups['field'].Value
        if (($field -ne 'path') -and ($field -ne 'status')) {
            throw "Unknown manifest skill field '$field' at line $($index + 1)."
        }
        if ($null -ne $current[$field]) {
            throw "Duplicate manifest skill field '$field' at line $($index + 1)."
        }
        $current[$field] = ConvertFrom-ManifestScalar $fieldMatch.Groups['value'].Value
    }
    if ($null -ne $current) {
        $rawEntries += $current
    }
    if ($rawEntries.Count -eq 0) {
        throw 'The repository manifest skills list is empty.'
    }

    $skillsRoot = Resolve-NormalizedPath (Join-Path $RepositoryPath '.agents\skills')
    $seenNames = @{}
    $seenPaths = @{}
    $entries = @()
    foreach ($rawEntry in $rawEntries) {
        if (($null -eq $rawEntry.path) -or ($null -eq $rawEntry.status)) {
            throw "Manifest skill '$($rawEntry.name)' must declare exactly name, path, and status."
        }
        $name = [string]$rawEntry.name
        $relativePath = ([string]$rawEntry.path).Replace('\', '/')
        $status = [string]$rawEntry.status
        if ($name -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]*$') {
            throw "Manifest skill name is invalid: $name"
        }
        if ($status -ne 'mirrored-and-git-sync-enabled') {
            throw "Manifest skill '$name' has unsupported status '$status'."
        }
        if ([System.IO.Path]::IsPathRooted($relativePath) -or $relativePath.Contains(':')) {
            throw "Manifest skill path must be repository-relative: $relativePath"
        }
        $segments = @($relativePath.Split('/') | Where-Object { $_ -ne '' })
        if (($segments.Count -eq 0) -or ($segments -contains '.') -or ($segments -contains '..') -or
            ($segments.Count -ne $relativePath.Split('/').Count)) {
            throw "Manifest skill path is unsafe: $relativePath"
        }
        $nameKey = $name.ToLowerInvariant()
        $pathKey = $relativePath.ToLowerInvariant()
        if ($seenNames.ContainsKey($nameKey)) {
            throw "Duplicate manifest skill name: $name"
        }
        if ($seenPaths.ContainsKey($pathKey)) {
            throw "Duplicate manifest skill path: $relativePath"
        }

        $sourcePath = Resolve-NormalizedPath (Join-Path $RepositoryPath ($relativePath.Replace('/', [System.IO.Path]::DirectorySeparatorChar)))
        if (-not (Test-PathWithin -Path $sourcePath -Parent $skillsRoot)) {
            throw "Manifest skill path is outside .agents/skills: $relativePath"
        }
        if (-not [string]::Equals((Split-Path -Leaf $sourcePath), $name, [System.StringComparison]::Ordinal)) {
            throw "Manifest skill name '$name' does not match its directory '$relativePath'."
        }

        if ($RequireSources) {
            Assert-NoReparsePathComponents -Path $sourcePath -Label "Manifest skill source '$name'"
            if (-not (Test-Path -LiteralPath $sourcePath -PathType Container)) {
                throw "Manifest skill directory does not exist: $sourcePath"
            }
            $sourceItem = Get-Item -LiteralPath $sourcePath -Force
            if (($sourceItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "Manifest skill source cannot be a reparse point: $sourcePath"
            }
            $skillFile = Join-Path $sourcePath 'SKILL.md'
            if (-not (Test-Path -LiteralPath $skillFile -PathType Leaf)) {
                throw "Manifest skill has no SKILL.md: $sourcePath"
            }
            if (Test-Path -LiteralPath (Join-Path $sourcePath $script:ManagedMarkerName)) {
                throw "Manifest skill contains the reserved installer marker '$($script:ManagedMarkerName)': $sourcePath"
            }
            $reparseDescendants = @(Get-ChildItem -LiteralPath $sourcePath -Recurse -Force | Where-Object {
                ($_.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0
            })
            if ($reparseDescendants.Count -gt 0) {
                throw "Manifest skill source contains a reparse point: $($reparseDescendants[0].FullName)"
            }
            $reservedMarkers = @(Get-ChildItem -LiteralPath $sourcePath -Recurse -Force -File | Where-Object {
                [string]::Equals($_.Name, $script:ManagedMarkerName, [System.StringComparison]::OrdinalIgnoreCase)
            })
            if ($reservedMarkers.Count -gt 0) {
                throw "Manifest skill source contains the reserved installer marker '$($script:ManagedMarkerName)': $($reservedMarkers[0].FullName)"
            }
        }

        $seenNames[$nameKey] = $true
        $seenPaths[$pathKey] = $true
        $entries += [PSCustomObject][ordered]@{
            Name = $name
            RelativePath = $relativePath
            SourcePath = $sourcePath
            TreeSha256 = $null
        }
    }

    $repositoryRoot = Resolve-NormalizedPath $RepositoryPath
    $extensionPaths = @()
    foreach ($pattern in $extensionPatterns) {
        $normalizedPattern = ([string]$pattern).Replace('\', '/')
        if ([System.IO.Path]::IsPathRooted($normalizedPattern) -or $normalizedPattern.Contains(':')) {
            throw "Manifest extension glob must be repository-relative: $normalizedPattern"
        }
        $segments = @($normalizedPattern.Split('/') | Where-Object { $_ -ne '' })
        if (($segments.Count -eq 0) -or ($segments -contains '.') -or ($segments -contains '..') -or
            ($segments.Count -ne $normalizedPattern.Split('/').Count)) {
            throw "Manifest extension glob is unsafe: $normalizedPattern"
        }
        # Only the pattern is a wildcard: a root such as 'repo [1]' is matched literally.
        $candidatePattern = Join-Path ([WildcardPattern]::Escape($repositoryRoot)) ($normalizedPattern.Replace('/', [System.IO.Path]::DirectorySeparatorChar))
        $matches = @(Get-ChildItem -Path $candidatePattern -File -ErrorAction SilentlyContinue | Sort-Object FullName)
        if ($matches.Count -eq 0) {
            continue
        }
        foreach ($match in $matches) {
            $resolvedExtension = Resolve-NormalizedPath $match.FullName
            if (-not (Test-PathWithin -Path $resolvedExtension -Parent $repositoryRoot)) {
                throw "Manifest extension is outside the repository: $resolvedExtension"
            }
            if ($extensionPaths -contains $resolvedExtension) {
                continue
            }
            $extensionPaths += $resolvedExtension
        }
    }

    foreach ($extensionPath in $extensionPaths) {
        $extensionEntries = @(Get-ManifestSkillEntries `
            -ManifestPath $extensionPath `
            -RepositoryPath $RepositoryPath `
            -RequireSources:$RequireSources `
            -SkipExtensions)
        foreach ($entry in $extensionEntries) {
            $nameKey = $entry.Name.ToLowerInvariant()
            $pathKey = $entry.RelativePath.ToLowerInvariant()
            if ($seenNames.ContainsKey($nameKey)) {
                throw "Duplicate manifest skill name: $($entry.Name)"
            }
            if ($seenPaths.ContainsKey($pathKey)) {
                throw "Duplicate manifest skill path: $($entry.RelativePath)"
            }
            $seenNames[$nameKey] = $true
            $seenPaths[$pathKey] = $true
            $entries += $entry
        }
    }
    return @($entries)
}

function Test-BytecodeCachePath {
    <#
    .SYNOPSIS
    Tells whether a root-relative path with '/' separators is a Python bytecode cache.
    .DESCRIPTION
    Python writes bytecode caches next to a skill script that a test or tool imports.
    They are regenerated, never skill content, so mirrors and their digests leave out
    the set that scripts/verify_skill_sync.py skips: any path with a __pycache__
    segment and any .pyc or .pyo file.
    #>
    param([Parameter(Mandatory = $true)][string]$RelativePath)

    $segments = $RelativePath.Split('/')
    $name = $segments[-1]
    return ($segments -ccontains '__pycache__') -or
        (($name.Length -gt 4) -and (@('.pyc', '.pyo') -contains $name.Substring($name.Length - 4)))
}

function Get-TreeDigest {
    <#
    .SYNOPSIS
    Digests a directory tree from each file's relative path, byte length, and SHA-256,
    leaving out Python bytecode caches.
    .PARAMETER ContentOverrides
    Maps a root-relative file path to the UTF-8 text that replaces that file's bytes,
    so the digest of a projected copy can be computed before the copy exists.
    .PARAMETER IncludeBytecodeCaches
    Also digests Python bytecode caches, as the digest recorded by a mirror installed
    before mirrors left them out does.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [string]$ExcludeName,
        [hashtable]$ContentOverrides = @{},
        [switch]$IncludeBytecodeCaches
    )

    if (-not (Test-Path -LiteralPath $Root -PathType Container)) {
        throw "Tree root does not exist: $Root"
    }
    $normalizedRoot = Resolve-NormalizedPath $Root
    $items = @(Get-ChildItem -LiteralPath $normalizedRoot -Recurse -Force)
    $reparse = @($items | Where-Object { ($_.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0 })
    if ($reparse.Count -gt 0) {
        throw "Tree contains a reparse point: $($reparse[0].FullName)"
    }
    $excludedPath = if ([string]::IsNullOrWhiteSpace($ExcludeName)) {
        $null
    }
    else {
        Resolve-NormalizedPath (Join-Path $normalizedRoot $ExcludeName)
    }
    $files = @($items | Where-Object {
        (-not $_.PSIsContainer) -and (($null -eq $excludedPath) -or
        (-not [string]::Equals(
            (Resolve-NormalizedPath $_.FullName),
            $excludedPath,
            [System.StringComparison]::OrdinalIgnoreCase
        ))) -and ($IncludeBytecodeCaches -or
        (-not (Test-BytecodeCachePath $_.FullName.Substring($normalizedRoot.Length + 1).Replace('\', '/'))))
    } | Sort-Object { $_.FullName.Substring($normalizedRoot.Length + 1).Replace('\', '/') })

    $lines = @()
    $overrideEncoding = New-Object System.Text.UTF8Encoding($false)
    foreach ($file in $files) {
        $relative = $file.FullName.Substring($normalizedRoot.Length + 1).Replace('\', '/')
        if ($ContentOverrides.ContainsKey($relative)) {
            $overrideText = [string]$ContentOverrides[$relative]
            $lines += "$relative`0$($overrideEncoding.GetByteCount($overrideText))`0$(Get-StringSha256 $overrideText)"
            continue
        }
        $hash = Get-FileSha256 $file.FullName
        $lines += "$relative`0$($file.Length)`0$hash"
    }
    return [PSCustomObject]@{
        Sha256 = Get-StringSha256 ($lines -join "`n")
        FileCount = $files.Count
    }
}

function Get-ClaudeSkillEffortMap {
    <#
    .SYNOPSIS
    Reads the route effort levels of .agents/routing.json, keyed by lowercase owner skill.
    .DESCRIPTION
    A missing registry yields an empty map, so a checkout without routing keeps the
    plain Claude-native surface. An unsupported level, an invalid owner name, or two
    routes giving one owner skill different levels fail closed.
    #>
    param([Parameter(Mandatory = $true)][string]$RepositoryPath)

    $allowed = @('low', 'medium', 'high', 'xhigh', 'max')
    $map = @{}
    $routingPath = Join-Path $RepositoryPath '.agents\routing.json'
    if (-not (Test-Path -LiteralPath $routingPath -PathType Leaf)) {
        return $map
    }
    $routing = Read-Utf8JsonFile $routingPath
    $routesProperty = if ($null -eq $routing) { $null } else { $routing.PSObject.Properties['routes'] }
    if (($null -eq $routesProperty) -or ($routesProperty.Value -isnot [System.Array])) {
        throw '.agents/routing.json must contain a routes list.'
    }
    foreach ($route in @($routesProperty.Value)) {
        $effortProperty = $route.PSObject.Properties['claudeEffort']
        if ($null -eq $effortProperty) {
            continue
        }
        $routeId = [string](Get-ObjectProperty $route 'id' '')
        $owner = [string](Get-ObjectProperty $route 'ownerSkill' '')
        $effort = [string]$effortProperty.Value
        if ($allowed -cnotcontains $effort) {
            throw "Route '$routeId' in .agents/routing.json has an unsupported claudeEffort '$effort'. Use one of: $($allowed -join ', ')."
        }
        if ($owner -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]*\z') {
            throw "Route '$routeId' in .agents/routing.json has an invalid ownerSkill '$owner'."
        }
        $key = $owner.ToLowerInvariant()
        if ($map.ContainsKey($key) -and ($map[$key] -cne $effort)) {
            throw "Routes in .agents/routing.json give owner skill '$owner' conflicting claudeEffort levels."
        }
        $map[$key] = $effort
    }
    $defaultsProperty = $routing.PSObject.Properties['skillEfforts']
    if ($null -ne $defaultsProperty) {
        if ($defaultsProperty.Value -isnot [System.Management.Automation.PSCustomObject]) {
            throw '.agents/routing.json skillEfforts must be a mapping.'
        }
        foreach ($property in $defaultsProperty.Value.PSObject.Properties) {
            $owner = [string]$property.Name
            $effort = [string]$property.Value
            if ($owner -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]*\z') {
                throw "Invalid skillEfforts skill name '$owner' in .agents/routing.json."
            }
            if (($property.Value -isnot [string]) -or ($allowed -cnotcontains $effort)) {
                throw "Unsupported skillEfforts level for '$owner' in .agents/routing.json: '$effort'. Use one of: $($allowed -join ', ')."
            }
            $key = $owner.ToLowerInvariant()
            if ($map.ContainsKey($key)) {
                throw "Skill '$owner' declares effort in both routes and skillEfforts in .agents/routing.json."
            }
            $map[$key] = $effort
        }
    }
    return $map
}

function Get-ClaudeSkillModelMap {
    <#
    .SYNOPSIS
    Reads the skillModels mapping of .agents/routing.json, keyed by lowercase skill.
    .DESCRIPTION
    A missing registry or mapping yields an empty map. An unsupported model alias or
    an invalid skill name fails closed.
    #>
    param([Parameter(Mandatory = $true)][string]$RepositoryPath)

    $allowed = @('haiku', 'sonnet', 'opus')
    $map = @{}
    $routingPath = Join-Path $RepositoryPath '.agents\routing.json'
    if (-not (Test-Path -LiteralPath $routingPath -PathType Leaf)) {
        return $map
    }
    $routing = Read-Utf8JsonFile $routingPath
    $modelsProperty = if ($null -eq $routing) { $null } else { $routing.PSObject.Properties['skillModels'] }
    if ($null -eq $modelsProperty) {
        return $map
    }
    if ($modelsProperty.Value -isnot [System.Management.Automation.PSCustomObject]) {
        throw '.agents/routing.json skillModels must be a mapping.'
    }
    foreach ($property in $modelsProperty.Value.PSObject.Properties) {
        $owner = [string]$property.Name
        $model = [string]$property.Value
        if ($owner -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]*\z') {
            throw "Invalid skillModels skill name '$owner' in .agents/routing.json."
        }
        if (($property.Value -isnot [string]) -or ($allowed -cnotcontains $model)) {
            throw "Unsupported skillModels model for '$owner' in .agents/routing.json: '$model'. Use one of: $($allowed -join ', ')."
        }
        $key = $owner.ToLowerInvariant()
        if ($map.ContainsKey($key)) {
            throw "Skill '$owner' declares its model twice in skillModels in .agents/routing.json."
        }
        $map[$key] = $model
    }
    return $map
}

function Get-ClaudeEffortSkillText {
    <#
    .SYNOPSIS
    Returns SKILL.md text with `effort: <level>` and/or `model: <alias>` added to its YAML frontmatter.
    .DESCRIPTION
    The keys are inserted immediately before the closing delimiter, effort first, with
    the file's own newline style, so the projected copy differs from the repository
    source by exactly those lines. scripts/verify_skill_sync.py applies the same
    projection to recognise installed copies; both must stay byte-identical. A
    byte-order mark, a missing frontmatter block, or an existing `effort` or `model`
    key that would be added again is rejected instead of guessed at.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$SkillPath,
        [AllowNull()][string]$Effort,
        [AllowNull()][string]$Model
    )

    $bytes = [System.IO.File]::ReadAllBytes($SkillPath)
    if (($bytes.Length -ge 3) -and ($bytes[0] -eq 0xEF) -and
        ($bytes[1] -eq 0xBB) -and ($bytes[2] -eq 0xBF)) {
        throw "Cannot add a Claude effort to '$SkillPath': the file starts with a byte-order mark."
    }
    $encoding = New-Object System.Text.UTF8Encoding($false, $true)
    $text = $encoding.GetString($bytes)
    $opening = [Regex]::Match($text, '\A---(\r?\n)')
    if (-not $opening.Success) {
        throw "Cannot add a Claude effort to '$SkillPath': it has no YAML frontmatter."
    }
    $closing = [Regex]::new('(?m)^---\r?$').Match($text, $opening.Length)
    if (-not $closing.Success) {
        throw "Cannot add a Claude effort to '$SkillPath': its YAML frontmatter is not closed."
    }
    $frontmatter = $text.Substring($opening.Length, $closing.Index - $opening.Length)
    if ((-not [string]::IsNullOrEmpty($Effort)) -and [Regex]::IsMatch($frontmatter, '(?m)^effort[ \t]*:')) {
        throw "Cannot add a Claude effort to '$SkillPath': its frontmatter already declares effort."
    }
    if ((-not [string]::IsNullOrEmpty($Model)) -and [Regex]::IsMatch($frontmatter, '(?m)^model[ \t]*:')) {
        throw "Cannot add a Claude model to '$SkillPath': its frontmatter already declares model."
    }
    $newline = $opening.Groups[1].Value
    $added = ''
    if (-not [string]::IsNullOrEmpty($Effort)) {
        $added += "effort: $Effort" + $newline
    }
    if (-not [string]::IsNullOrEmpty($Model)) {
        $added += "model: $Model" + $newline
    }
    return $text.Substring(0, $closing.Index) + $added + $text.Substring($closing.Index)
}

function Get-ClaudeNativeSkillEntries {
    <#
    .SYNOPSIS
    Builds the entry list for the Claude-native surface.
    .DESCRIPTION
    When effort projection is enabled, each manifest skill that owns a route with a
    claudeEffort receives its projected SKILL.md text, the matching tree digest, and
    the expected SKILL.md hash. SourcePath stays the repository source so ownership
    proofs and setup state keep pointing at the real skill. Other entries are
    returned unchanged; an effort for a skill missing from the manifest fails closed.
    #>
    param(
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][object[]]$Entries,
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][bool]$Enabled
    )

    if (-not $Enabled) {
        return @($Entries)
    }
    $effortMap = Get-ClaudeSkillEffortMap -RepositoryPath $RepositoryPath
    $modelMap = Get-ClaudeSkillModelMap -RepositoryPath $RepositoryPath
    $declared = @{}
    foreach ($entry in $Entries) {
        $declared[$entry.Name.ToLowerInvariant()] = $true
    }
    foreach ($owner in @($effortMap.Keys | Sort-Object)) {
        if (-not $declared.ContainsKey($owner)) {
            throw "Owner skill '$owner' has a claudeEffort in .agents/routing.json but is not declared in the manifest."
        }
    }
    foreach ($owner in @($modelMap.Keys | Sort-Object)) {
        if (-not $declared.ContainsKey($owner)) {
            throw "Skill '$owner' has a skillModels entry in .agents/routing.json but is not declared in the manifest."
        }
    }
    $nativeEntries = @()
    foreach ($entry in $Entries) {
        $key = $entry.Name.ToLowerInvariant()
        if ((-not $effortMap.ContainsKey($key)) -and (-not $modelMap.ContainsKey($key))) {
            $nativeEntries += $entry
            continue
        }
        $effort = if ($effortMap.ContainsKey($key)) { [string]$effortMap[$key] } else { $null }
        $model = if ($modelMap.ContainsKey($key)) { [string]$modelMap[$key] } else { $null }
        $skillText = Get-ClaudeEffortSkillText -SkillPath (Join-Path $entry.SourcePath 'SKILL.md') -Effort $effort -Model $model
        $nativeEntries += [PSCustomObject][ordered]@{
            Name = $entry.Name
            RelativePath = $entry.RelativePath
            SourcePath = $entry.SourcePath
            TreeSha256 = (Get-TreeDigest -Root $entry.SourcePath -ExcludeName $script:ManagedMarkerName -ContentOverrides @{ 'SKILL.md' = $skillText }).Sha256
            SkillEffort = $effort
            SkillModel = $model
            SkillText = $skillText
            SkillSha256 = Get-StringSha256 $skillText
        }
    }
    return @($nativeEntries)
}

function Get-RepositoryScopedSkillOwner {
    <#
    .SYNOPSIS
    Returns the lowercase owner/repository of a repository-scoped manifest entry.
    .DESCRIPTION
    An extension manifest declares the skills of one application repository under
    .agents/skills/repositories/<owner>__<repository>/<skill>. Malformed paths
    in the reserved subtree are rejected; only other entries return $null.
    #>
    param([Parameter(Mandatory = $true)][object]$Entry)

    $path = ([string]$Entry.RelativePath).Replace('\', '/')
    $match = [Regex]::Match(
        $path,
        '^\.agents/skills/repositories/(?<owner>[A-Za-z0-9._-]+)__(?<repository>[A-Za-z0-9._-]+)/[^/]+$'
    )
    if (-not $match.Success) {
        $root = '.agents/skills/repositories'
        if (($path -ieq $root) -or $path.StartsWith("$root/", [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "Malformed repository-scoped skill path: $($Entry.RelativePath)"
        }
        return $null
    }
    return "$($match.Groups['owner'].Value)/$($match.Groups['repository'].Value)".ToLowerInvariant()
}

function Get-GlobalSkillScopes {
    param([Parameter(Mandatory = $true)][string]$RepositoryPath)
    $result = Invoke-GitResult -Arguments @('-C', $RepositoryPath, 'config', '--local', '--get-all', 'agentcontext.globalSkillScope')
    $scopes = @{}
    if (($result.ExitCode -eq 1) -and ($result.Output.Count -eq 0)) { return $scopes }
    if ($result.ExitCode -ne 0) { throw 'Could not read local agentcontext.globalSkillScope configuration.' }
    foreach ($value in $result.Output) {
        if ($value -notmatch '^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$') {
            throw 'agentcontext.globalSkillScope must contain exact owner/repository values.'
        }
        $scopes[$value.ToLowerInvariant()] = $true
    }
    return $scopes
}

function Get-SelectedSharedSkills {
    param(
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][object[]]$Entries,
        [Parameter(Mandatory = $true)][hashtable]$GlobalScopes
    )
    foreach ($entry in $Entries) {
        $owner = Get-RepositoryScopedSkillOwner $entry
        if (($null -eq $owner) -or $GlobalScopes.ContainsKey($owner)) { $entry }
    }
}

function Get-RemoteRepositoryName {
    # The owner/repository of a hosted remote identity (host/owner/repository);
    # a local-path identity has none.
    param([AllowNull()][string]$Identity)

    if ([string]::IsNullOrWhiteSpace($Identity) -or [System.IO.Path]::IsPathRooted($Identity)) {
        return $null
    }
    $parts = @($Identity.Split('/') | Where-Object { $_ })
    if ($parts.Count -lt 3) {
        return $null
    }
    return "$($parts[$parts.Count - 2])/$($parts[$parts.Count - 1])".ToLowerInvariant()
}

function ConvertTo-ClaudeRepositoryCheckoutList {
    # Normalizes the configured checkout paths; a value may hold several paths
    # separated by ';' so a -File invocation can pass a list.
    param([AllowNull()][AllowEmptyCollection()][object[]]$Values)

    $seen = @{}
    $paths = @()
    foreach ($value in @($Values)) {
        foreach ($part in ([string]$value).Split(';')) {
            if ([string]::IsNullOrWhiteSpace($part)) {
                continue
            }
            $path = Resolve-NormalizedPath $part.Trim()
            if (-not $seen.ContainsKey($path.ToLowerInvariant())) {
                $seen[$path.ToLowerInvariant()] = $true
                $paths += $path
            }
        }
    }
    return @($paths)
}

function Get-CheckoutTrackedSkillNames {
    # The first-level names that the checkout's index tracks under .claude/skills,
    # each mapped to whether the index also tracks an installer marker in it.
    param([Parameter(Mandatory = $true)][string]$CheckoutPath)

    $result = Invoke-GitResult -Arguments @('-C', $CheckoutPath, '-c', 'core.quotePath=false', 'ls-files', '--', '.claude/skills')
    if ($result.ExitCode -ne 0) {
        throw "Git could not list the tracked Claude skills of '$CheckoutPath': $($result.Output -join ' ')"
    }
    $names = @{}
    foreach ($line in $result.Output) {
        $match = [Regex]::Match($line, '^\.claude/skills/(?<name>[^/]+)(?:/(?<rest>.+))?$')
        if ($match.Success) {
            $key = $match.Groups['name'].Value.ToLowerInvariant()
            $markerTracked = [string]::Equals($match.Groups['rest'].Value, $script:ManagedMarkerName, [System.StringComparison]::OrdinalIgnoreCase)
            $names[$key] = ($names.ContainsKey($key) -and [bool]$names[$key]) -or $markerTracked
        }
    }
    return $names
}

function Resolve-ClaudeRepositoryCheckouts {
    <#
    .SYNOPSIS
    Verifies the configured application checkouts that receive repository skills.
    .DESCRIPTION
    A checkout must be the root of the main work tree of a Git repository whose
    origin owns repository-scoped skills. A linked worktree is skipped because it
    shares the info/exclude file of its main work tree. A missing or unusable
    checkout is skipped with a warning, so its skills stay user-wide and the
    session hook never blocks; a checkout overlapping the Agent Context checkout
    or another managed root fails closed.
    #>
    param(
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][string[]]$Paths,
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][hashtable]$ManagedRoots,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][hashtable]$ScopedRepositories,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][System.Collections.Generic.List[string]]$Warnings
    )

    $checkouts = @()
    foreach ($path in $Paths) {
        if (Test-PathsOverlap -Left $path -Right $RepositoryPath) {
            throw "Claude repository checkout overlaps the Agent Context checkout: $path"
        }
        $root = Resolve-NormalizedPath (Join-Path $path '.claude\skills')
        foreach ($name in @($ManagedRoots.Keys | Sort-Object)) {
            if (Test-PathsOverlap -Left $root -Right ([string]$ManagedRoots[$name])) {
                throw "Claude repository skill root '$root' overlaps managed root '$name'."
            }
        }
        $skip = "its repository skills are not installed there."
        if (-not (Test-Path -LiteralPath $path -PathType Container)) {
            $Warnings.Add("Configured Claude repository checkout is missing: $path; $skip") | Out-Null
            continue
        }
        $topLevel = Invoke-GitResult -Arguments @('-C', $path, 'rev-parse', '--show-toplevel')
        if (($topLevel.ExitCode -ne 0) -or ($topLevel.Output.Count -lt 1) -or (-not [string]::Equals(
            (Resolve-NormalizedPath ([string]$topLevel.Output[0])),
            $path,
            [System.StringComparison]::OrdinalIgnoreCase
        ))) {
            $Warnings.Add("Configured Claude repository checkout is not the root of a Git work tree: $path; $skip") | Out-Null
            continue
        }
        $origin = Invoke-GitResult -Arguments @('-C', $path, 'remote', 'get-url', 'origin')
        $repositoryName = if (($origin.ExitCode -eq 0) -and ($origin.Output.Count -gt 0)) {
            Get-RemoteRepositoryName (Get-GitRemoteIdentity ([string]$origin.Output[0]))
        }
        else {
            $null
        }
        if (($null -eq $repositoryName) -or (-not $ScopedRepositories.ContainsKey($repositoryName))) {
            $Warnings.Add("Configured Claude repository checkout '$path' has no origin with repository-scoped Agent Context skills; it is skipped.") | Out-Null
            continue
        }
        $gitDirs = Invoke-GitResult -Arguments @('-C', $path, 'rev-parse', '--git-dir', '--git-common-dir')
        if (($gitDirs.ExitCode -ne 0) -or ($gitDirs.Output.Count -lt 2)) {
            $Warnings.Add("Git could not resolve the repository directory of '$path'; $skip") | Out-Null
            continue
        }
        $resolvedDirs = @(foreach ($value in @($gitDirs.Output[0], $gitDirs.Output[1])) {
            $text = [string]$value
            if (-not [System.IO.Path]::IsPathRooted($text)) { $text = Join-Path $path $text }
            Resolve-NormalizedPath $text
        })
        if (-not [string]::Equals($resolvedDirs[0], $resolvedDirs[1], [System.StringComparison]::OrdinalIgnoreCase)) {
            $Warnings.Add("Configured Claude repository checkout is a linked worktree, which shares the Git exclude file of its main work tree: $path; $skip") | Out-Null
            continue
        }
        $excludePath = Resolve-NormalizedPath (Join-Path $resolvedDirs[1] 'info\exclude')
        try {
            Assert-NoReparsePathComponents -Path $root -Label 'Claude repository skill root'
            $null = Read-ClaudeRepositoryExcludeText -Path $excludePath
            $tracked = Get-CheckoutTrackedSkillNames -CheckoutPath $path
        }
        catch {
            $Warnings.Add("Configured Claude repository checkout '$path' cannot receive skills: $($_.Exception.Message); $skip") | Out-Null
            continue
        }
        $checkouts += [PSCustomObject][ordered]@{
            Path = $path
            RepositoryName = $repositoryName
            Root = $root
            ExcludePath = $excludePath
            TrackedNames = $tracked
        }
    }
    return @($checkouts)
}

function Test-SkillNamesNativeSource {
    <#
    .SYNOPSIS
    Tells whether a skill's SKILL.md names the tracked skill of its own name as its source.
    #>
    param([Parameter(Mandatory = $true)]$Entry)

    $skillPath = Join-Path $Entry.SourcePath 'SKILL.md'
    if (-not (Test-Path -LiteralPath $skillPath -PathType Leaf)) {
        return $false
    }
    $text = [System.IO.File]::ReadAllText($skillPath).Replace('\', '/').ToLowerInvariant()
    return $text.Contains(".claude/skills/$($Entry.Name.ToLowerInvariant())/")
}

function Get-ClaudeAgentTeamWarnings {
    <#
    The Claude settings fragment can enable agent teams
    (env CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS = "1"). Teammates open in split
    panes only when the Claude Code CLI runs inside tmux; on Windows that is
    MSYS2 tmux with the native CLI. A missing piece is only a warning, since
    teammates still run in-process.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$FragmentPath,
        [string]$Msys2Root = $(if ($env:MSYS2_ROOT) { $env:MSYS2_ROOT } else { 'C:\msys64' }),
        [AllowEmptyString()][string]$ClaudeCliPath = $(
            $command = Get-Command 'claude' -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($null -ne $command) { $command.Source } else { Join-Path $HOME '.local\bin\claude.exe' }
        ),
        [bool]$WindowsHost = ($env:OS -eq 'Windows_NT')
    )

    if ((-not $WindowsHost) -or (-not (Test-Path -LiteralPath $FragmentPath -PathType Leaf))) {
        return @()
    }
    $fragmentEnv = Get-ObjectProperty ([System.IO.File]::ReadAllText($FragmentPath) | ConvertFrom-Json) 'env' $null
    if ([string](Get-ObjectProperty $fragmentEnv 'CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS' '') -ne '1') {
        return @()
    }
    $installer = 'setup\claude-local\install-agent-teams-prereqs.ps1'
    $warnings = @()
    if (-not (Test-Path -LiteralPath (Join-Path $Msys2Root 'usr\bin\tmux.exe') -PathType Leaf)) {
        $warnings += "Claude agent teams are enabled, but MSYS2 tmux is missing under '$Msys2Root', so teammates run in-process instead of in split panes; run $installer."
    }
    if ([string]::IsNullOrWhiteSpace($ClaudeCliPath) -or (-not (Test-Path -LiteralPath $ClaudeCliPath -PathType Leaf))) {
        $warnings += "Claude agent teams are enabled, but the Claude Code CLI is not installed, so no terminal session can open teammate panes; run $installer (it prints the SHA-256 of the official installer, which you pass back as -ClaudeInstallerSha256 after reading the script)."
    }
    return $warnings
}

function Get-ShellToolWarnings {
    <#
    The bootstrap tells every client to search with rg (ripgrep). Claude Code's
    Grep tool bundles its own, but a shell command such as Codex's `rg -n`
    fails when rg is not on PATH. Setup installs no software, so a missing rg
    is only a warning naming the install command and the fallback.
    #>
    param(
        [AllowEmptyString()][string]$RipgrepPath = $(
            $command = Get-Command 'rg' -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($null -ne $command) { $command.Source } else { '' }
        ),
        [bool]$WindowsHost = ($env:OS -eq 'Windows_NT')
    )

    if (-not [string]::IsNullOrWhiteSpace($RipgrepPath)) {
        return @()
    }
    $install = if ($WindowsHost) { 'winget install --id BurntSushi.ripgrep.MSVC --exact' } else { "your package manager's ripgrep package" }
    return @("rg (ripgrep) is not on PATH, so the bootstrap's rg searches fail in shell commands; install it with $install and restart the clients, or search with git grep --untracked -n meanwhile.")
}

function Get-ClaudeHiddenSkillWarnings {
    <#
    .SYNOPSIS
    Warns for each tracked skill that an off override of the settings fragment also hides.
    .DESCRIPTION
    An override matches a skill name at every level, so it hides the project skill too.
    #>
    param(
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][object[]]$Checkouts,
        [Parameter(Mandatory = $true)][string]$RepositoryPath
    )

    $path = Join-Path $RepositoryPath 'setup\claude-local\settings.fragment.json'
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        return @()
    }
    try {
        $overrides = ([System.IO.File]::ReadAllText($path) | ConvertFrom-Json).skillOverrides
    }
    catch {
        return @()
    }
    if ($null -eq $overrides) {
        return @()
    }
    $found = @()
    foreach ($property in @($overrides.PSObject.Properties | Sort-Object -Property Name)) {
        if ($property.Value -cne 'off') {
            continue
        }
        foreach ($checkout in $Checkouts) {
            if ($checkout.TrackedNames.ContainsKey($property.Name.ToLowerInvariant())) {
                $found += "Claude settings fragment hides the project skill '$(Join-Path $checkout.Root $property.Name)' by setting skillOverrides for '$($property.Name)' to 'off' (discovery_collision)."
            }
        }
    }
    return @($found)
}

function Get-SharedMirrorSkillWarnings {
    <#
    .SYNOPSIS
    Warns for each shared mirror that Codex lists under the name of a skill the checkout tracks.
    .DESCRIPTION
    Codex lists a repository skill and a plain user-wide directory of one name side
    by side; a junction into the Agent Context checkout resolves to a namespaced name.
    #>
    param(
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][object[]]$Entries,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][object[]]$Checkouts,
        [AllowEmptyString()][string]$Mode
    )

    if ($Mode -cne 'Mirror') {
        return @()
    }
    $found = @()
    foreach ($checkout in $Checkouts) {
        $result = Invoke-GitResult -Arguments @('-C', $checkout.Path, '-c', 'core.quotePath=false', 'ls-files', '--', '.agents/skills')
        if ($result.ExitCode -ne 0) {
            throw "Git could not list the tracked Codex skills of '$($checkout.Path)': $($result.Output -join ' ')"
        }
        $tracked = @{}
        foreach ($line in $result.Output) {
            $match = [Regex]::Match($line, '^\.agents/skills/(?<name>[^/]+)/SKILL\.md$')
            if ($match.Success) {
                $tracked[$match.Groups['name'].Value.ToLowerInvariant()] = $true
            }
        }
        foreach ($entry in $Entries) {
            if ($tracked.ContainsKey($entry.Name.ToLowerInvariant())) {
                $found += "Shared skill '$($entry.Name)' is a mirror, so Codex lists it under the same name as the repository skill '$(Join-Path $checkout.Path ".agents\skills\$($entry.Name)")' (discovery_collision)."
            }
        }
    }
    return @($found)
}

function Get-ClaudeSkillPlacement {
    <#
    .SYNOPSIS
    Splits the Claude-native entries between the user-wide root and checkouts.
    .DESCRIPTION
    A repository-scoped entry moves to every verified checkout of its repository
    unless one of them tracks that name under .claude/skills or holds an entry of
    that name that this installer does not own. Without placement, only an
    explicit global scope permits a user-wide fallback.
    A name shared with a tracked skill is an allowed adapter pair when the entry
    names .claude/skills/<name>/ as its source; otherwise it warns with
    content_duplication or discovery_collision.
    #>
    param(
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][object[]]$Entries,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][object[]]$Checkouts,
        [Parameter(Mandatory = $true)][string]$RepositoryIdentity,
        [Parameter(Mandatory = $true)][hashtable]$GlobalScopes,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][System.Collections.Generic.List[string]]$Warnings
    )

    $surfaces = @()
    foreach ($checkout in $Checkouts) {
        $surfaces += [PSCustomObject]@{ Checkout = $checkout; Entries = @() }
    }
    $nativeEntries = @()
    foreach ($entry in $Entries) {
        $owner = Get-RepositoryScopedSkillOwner $entry
        $targets = @($surfaces | Where-Object { ($null -ne $owner) -and ($_.Checkout.RepositoryName -eq $owner) })
        if ($targets.Count -eq 0) {
            if (($null -ne $owner) -and (-not $GlobalScopes.ContainsKey($owner))) { continue }
            $nativeEntries += $entry
            foreach ($surface in $surfaces) {
                if ($surface.Checkout.TrackedNames.ContainsKey($entry.Name.ToLowerInvariant()) -and (-not (Test-SkillNamesNativeSource $entry))) {
                    $Warnings.Add("User-wide Claude skill '$($entry.Name)' takes precedence over the project skill '$(Join-Path $surface.Checkout.Root $entry.Name)' without naming it as its source (discovery_collision).") | Out-Null
                }
            }
            continue
        }
        $collision = $null
        $tracked = $false
        foreach ($target in $targets) {
            $destination = Join-Path $target.Checkout.Root $entry.Name
            if ($target.Checkout.TrackedNames.ContainsKey($entry.Name.ToLowerInvariant())) {
                $collision = $destination
                $tracked = $true
                break
            }
            $item = Get-PathItem $destination
            if ($null -eq $item) {
                continue
            }
            $marker = Read-ManagedMarker -Item $item -DirectoryPath $destination
            if (($null -eq $marker) -or (-not [string]::Equals(
                [string](Get-ObjectProperty $marker 'repositoryIdentity' ''),
                $RepositoryIdentity,
                [System.StringComparison]::OrdinalIgnoreCase
            ))) {
                $collision = $destination
                break
            }
        }
        if ($null -ne $collision) {
            if (-not ($tracked -and (Test-SkillNamesNativeSource $entry))) {
                $kind = if ($tracked) { 'content_duplication' } else { 'discovery_collision' }
                $Warnings.Add("Repository skill '$($entry.Name)' cannot be placed because '$collision' exists and is not installer-managed ($kind).") | Out-Null
            }
            if ($GlobalScopes.ContainsKey($owner)) { $nativeEntries += $entry }
            continue
        }
        foreach ($target in $targets) {
            $target.Entries = @($target.Entries) + @($entry)
        }
    }
    return [PSCustomObject]@{
        NativeEntries = @($nativeEntries)
        Surfaces = @($surfaces)
    }
}

function Get-ClaudeRepositoryExcludeLines {
    # Git ignore patterns hiding each installed mirror, its backups, and staging,
    # sorted like the Python setup: case-insensitively, then ordinally.
    param([Parameter(Mandatory = $true)][AllowEmptyCollection()][string[]]$Names)

    $unique = New-Object 'System.Collections.Generic.List[string]'
    foreach ($name in @($Names)) {
        if (-not $unique.Contains($name)) { $unique.Add($name) }
    }
    $unique.Sort([System.Comparison[string]]{
        param($Left, $Right)
        $order = [string]::CompareOrdinal($Left.ToLowerInvariant(), $Right.ToLowerInvariant())
        if ($order -ne 0) { return $order }
        return [string]::CompareOrdinal($Left, $Right)
    })
    $lines = @()
    foreach ($name in $unique) {
        $lines += "/.claude/skills/$name/"
        $lines += "/.claude/$($script:SkillBackupFolderName)/$name.backup-*/"
        $lines += "/.claude/$($script:SkillStagingFolderName)/$name.*/"
    }
    return @($lines)
}

function Read-ClaudeRepositoryExcludeText {
    # The info/exclude text, or '' when absent; a file that is not UTF-8 fails
    # instead of being rewritten with replacement characters.
    param([Parameter(Mandatory = $true)][string]$Path)

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return ''
    }
    $bytes = [System.IO.File]::ReadAllBytes($Path)
    try {
        return (New-Object System.Text.UTF8Encoding($false, $true)).GetString($bytes)
    }
    catch {
        throw "Git exclude file is not UTF-8 text: $Path"
    }
}

function Split-ClaudeRepositoryExcludeText {
    <#
    .SYNOPSIS
    Splits an info/exclude text into the lines outside and inside the managed block.
    .DESCRIPTION
    A start line opens the block only when an end line follows it before any
    other start line, so a damaged block never hides the user lines after it.
    #>
    param([Parameter(Mandatory = $true)][AllowEmptyString()][string]$Text)

    $lines = @([Regex]::Split($Text, "`r`n|`n"))
    $outside = @()
    $inside = @()
    $index = 0
    while ($index -lt $lines.Count) {
        $line = $lines[$index]
        if ($line -ceq $script:ClaudeRepositoryExcludeStart) {
            $end = -1
            for ($next = $index + 1; $next -lt $lines.Count; $next++) {
                if ($lines[$next] -ceq $script:ClaudeRepositoryExcludeStart) { break }
                if ($lines[$next] -ceq $script:ClaudeRepositoryExcludeEnd) { $end = $next; break }
            }
            if ($end -ge 0) {
                if ($end -gt $index + 1) { $inside += @($lines[($index + 1)..($end - 1)]) }
                $index = $end + 1
                continue
            }
        }
        $outside += $line
        $index++
    }
    return [PSCustomObject]@{ Outside = @($outside); Inside = @($inside) }
}

function Set-ClaudeRepositoryExcludeBlock {
    <#
    .SYNOPSIS
    Writes the managed block of the checkout's info/exclude file.
    .DESCRIPTION
    The block lists the installed repository mirrors so the checkout status stays
    clean; it is removed when no name remains. Lines outside the block are kept.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][string[]]$Names
    )

    $text = Read-ClaudeRepositoryExcludeText -Path $Path
    if (($text.Length -eq 0) -and (@($Names).Count -eq 0)) {
        return
    }
    $newline = if ($text.Contains("`r`n")) { "`r`n" } else { "`n" }
    $kept = @((Split-ClaudeRepositoryExcludeText -Text $text).Outside)
    while (($kept.Count -gt 0) -and [string]::IsNullOrEmpty($kept[$kept.Count - 1])) {
        $kept = @($kept | Select-Object -First ($kept.Count - 1))
    }
    $lines = @($kept)
    if (@($Names).Count -gt 0) {
        $lines += $script:ClaudeRepositoryExcludeStart
        $lines += @(Get-ClaudeRepositoryExcludeLines -Names $Names)
        $lines += $script:ClaudeRepositoryExcludeEnd
    }
    $content = if ($lines.Count -gt 0) { ($lines -join $newline) + $newline } else { '' }
    if ($content -cne $text) {
        New-Item -ItemType Directory -Path (Split-Path -Parent $Path) -Force | Out-Null
        if ($content.Length -eq 0) {
            [System.IO.File]::WriteAllBytes($Path, [byte[]]@())
        }
        else {
            Write-Utf8NoBomAtomic -Path $Path -Content $content | Out-Null
        }
    }
}

function Get-MissingClaudeRepositoryExcludeNames {
    # The names whose ignore line is absent from the managed block.
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][string[]]$Names
    )

    $block = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)
    try {
        foreach ($line in @((Split-ClaudeRepositoryExcludeText -Text (Read-ClaudeRepositoryExcludeText -Path $Path)).Inside)) {
            $block.Add([string]$line) | Out-Null
        }
    }
    catch {
        $block.Clear()
    }
    return @($Names | Where-Object { -not $block.Contains("/.claude/skills/$_/") } | Sort-Object)
}

function Get-JunctionTarget {
    param(
        [AllowNull()][object]$Item,
        [Parameter(Mandatory = $true)][string]$LinkPath
    )

    if ($null -eq $Item) {
        return $null
    }
    if (($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -eq 0) {
        return $null
    }
    $linkType = Get-ObjectProperty -Object $Item -Name 'LinkType'
    if (($null -ne $linkType) -and ($linkType -ne 'Junction')) {
        return $null
    }
    $targetValue = Get-ObjectProperty -Object $Item -Name 'Target'
    $targets = @($targetValue)
    if (($targets.Count -ne 1) -or [string]::IsNullOrWhiteSpace([string]$targets[0])) {
        return $null
    }
    $target = [string]$targets[0]
    if ($target.StartsWith('\??\')) {
        $target = $target.Substring(4)
    }
    elseif ($target.StartsWith('\\?\')) {
        $target = $target.Substring(4)
    }
    if (-not [System.IO.Path]::IsPathRooted($target)) {
        $target = Join-Path (Split-Path -Parent $LinkPath) $target
    }
    return Resolve-NormalizedPath $target
}

function Assert-SafeManagedRoot {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$RepositoryPath
    )

    if (Test-PathsOverlap -Left $Path -Right $RepositoryPath) {
        throw "Managed destination overlaps the Agent Context checkout: $Path"
    }
    Assert-NoReparsePathComponents -Path $Path -Label 'Managed destination root'
}

function Remove-Junction {
    param([Parameter(Mandatory = $true)][string]$Path)

    $item = Get-PathItem $Path
    if ($null -eq (Get-JunctionTarget -Item $item -LinkPath $Path)) {
        throw "Refusing to remove a path that is not a verified junction: $Path"
    }
    [System.IO.Directory]::Delete($Path, $false)
}

function Read-ManagedMarker {
    param(
        [AllowNull()][object]$Item,
        [Parameter(Mandatory = $true)][string]$DirectoryPath
    )

    if (($null -eq $Item) -or (-not $Item.PSIsContainer) -or
        (($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)) {
        return $null
    }
    $markerPath = Join-Path $DirectoryPath $script:ManagedMarkerName
    if (-not (Test-Path -LiteralPath $markerPath -PathType Leaf)) {
        return $null
    }
    try {
        $marker = Read-Utf8JsonFile $markerPath
        if ((Get-ObjectProperty $marker 'schemaVersion') -ne 1) {
            return $null
        }
        return $marker
    }
    catch {
        return $null
    }
}

function Get-BackupPath {
    param([Parameter(Mandatory = $true)][string]$Path)

    $base = "$Path.backup-$([DateTime]::UtcNow.ToString('yyyyMMdd-HHmmssfff'))"
    $candidate = $base
    $index = 1
    while ($null -ne (Get-PathItem $candidate)) {
        $candidate = "$base-$index"
        $index++
    }
    return $candidate
}

function Move-ToBackup {
    param([Parameter(Mandatory = $true)][string]$Path)

    $backup = Get-BackupPath $Path
    Move-Item -LiteralPath $Path -Destination $backup
    return $backup
}

function Get-SkillWorkFolder {
    # A work folder (staging or backups) beside a skill root, on the same volume.
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][string]$FolderName
    )

    return Join-Path (Split-Path -Parent (Resolve-NormalizedPath $Root)) $FolderName
}

function Get-FreePath {
    param([Parameter(Mandatory = $true)][string]$Path)

    $candidate = $Path
    $index = 1
    while ($null -ne (Get-PathItem $candidate)) {
        $candidate = "$Path-$index"
        $index++
    }
    return $candidate
}

function Move-SkillToBackup {
    <#
    .SYNOPSIS
    Moves a skill entry of a skill root to `<backup folder>\<name>.backup-<UTC timestamp>`.
    .DESCRIPTION
    The backup folder sits beside the root, so the backup is never discovered as a
    duplicate skill.
    #>
    param([Parameter(Mandatory = $true)][string]$Path)

    $folder = Get-SkillWorkFolder -Root (Split-Path -Parent $Path) -FolderName $script:SkillBackupFolderName
    New-Item -ItemType Directory -Path $folder -Force | Out-Null
    $backup = Get-BackupPath (Join-Path $folder (Split-Path -Leaf $Path))
    Move-Item -LiteralPath $Path -Destination $backup
    return $backup
}

function Get-SkillRootLeftovers {
    # The staging and backup folders that older installers left inside a skill root.
    param([Parameter(Mandatory = $true)][string]$Root)

    if (-not (Test-Path -LiteralPath $Root -PathType Container)) {
        return @()
    }
    return @(Get-ChildItem -LiteralPath $Root -Force | Where-Object {
        $_.PSIsContainer -and (($_.Name -match $script:LegacySkillStagingPattern) -or ($_.Name -match $script:LegacySkillBackupPattern))
    })
}

function Clear-SkillRootLeftovers {
    <#
    .SYNOPSIS
    Removes leftover staging and moves leftover backups out of a skill root.
    .DESCRIPTION
    An interrupted run of an older installer left `.<name>.agent-context-staging-*`
    and `<name>.backup-*` folders inside the root, where they load as duplicate
    skills. Staging only holds a copy of the repository source and is removed; a
    backup may hold user edits and is moved, never deleted, into the backup folder.
    Staging in the staging folder is removed once it is older than any running
    install. Names the checkout tracks are left in place.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][System.Collections.Generic.List[string]]$Warnings,
        [AllowNull()][hashtable]$ProtectedNames
    )

    foreach ($child in @(Get-SkillRootLeftovers -Root $Root)) {
        if (($null -ne $ProtectedNames) -and $ProtectedNames.ContainsKey($child.Name.ToLowerInvariant())) {
            continue
        }
        $isLink = ($child.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0
        try {
            if ($child.Name -match $script:LegacySkillStagingPattern) {
                if (-not $isLink) {
                    Remove-Item -LiteralPath $child.FullName -Recurse -Force
                    $Warnings.Add("Removed the leftover skill staging folder '$($child.FullName)'.") | Out-Null
                }
                continue
            }
            $folder = Get-SkillWorkFolder -Root $Root -FolderName $script:SkillBackupFolderName
            New-Item -ItemType Directory -Path $folder -Force | Out-Null
            $destination = Get-FreePath (Join-Path $folder $child.Name)
            Move-Item -LiteralPath $child.FullName -Destination $destination
            $Warnings.Add("Skill backup '$($child.FullName)' was moved out of the skill root to '$destination'.") | Out-Null
        }
        catch {
            $Warnings.Add("Leftover '$($child.FullName)' could not be moved out of the skill root: $($_.Exception.Message)") | Out-Null
        }
    }

    $stagingFolder = Get-SkillWorkFolder -Root $Root -FolderName $script:SkillStagingFolderName
    $stagingItem = Get-Item -LiteralPath $stagingFolder -Force -ErrorAction SilentlyContinue
    # A junction or symbolic link in place of the staging folder is never cleaned: its old subfolders lie elsewhere.
    if (($null -ne $stagingItem) -and $stagingItem.PSIsContainer -and
        (($stagingItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -eq 0)) {
        $cutoff = [DateTime]::UtcNow - $script:SkillStagingMaximumAge
        foreach ($child in @(Get-ChildItem -LiteralPath $stagingFolder -Force)) {
            if ($child.PSIsContainer -and (($child.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -eq 0) -and
                ($child.LastWriteTimeUtc -lt $cutoff)) {
                try {
                    Remove-Item -LiteralPath $child.FullName -Recurse -Force
                }
                catch {
                    $Warnings.Add("Stale skill staging '$($child.FullName)' could not be removed: $($_.Exception.Message)") | Out-Null
                }
            }
        }
        Remove-EmptyFolder $stagingFolder
    }
}

function Remove-EmptyFolder {
    param([Parameter(Mandatory = $true)][string]$Path)

    try {
        if ((Test-Path -LiteralPath $Path -PathType Container) -and (@(Get-ChildItem -LiteralPath $Path -Force).Count -eq 0)) {
            [System.IO.Directory]::Delete($Path)
        }
    }
    catch {
        # Another install may have just staged into it.
    }
}

function Test-JunctionCapability {
    param(
        [Parameter(Mandatory = $true)][string]$DestinationRoot,
        [Parameter(Mandatory = $true)][string]$Target
    )

    $probeRoot = Resolve-NormalizedPath $DestinationRoot
    while (-not (Test-Path -LiteralPath $probeRoot -PathType Container)) {
        $parent = Split-Path -Parent $probeRoot
        if ([string]::IsNullOrWhiteSpace($parent) -or [string]::Equals(
            $parent,
            $probeRoot,
            [System.StringComparison]::OrdinalIgnoreCase
        )) {
            return $false
        }
        $probeRoot = $parent
    }
    $probe = Join-Path $probeRoot ('.agent-context-junction-probe-' + [Guid]::NewGuid().ToString('N'))
    try {
        New-Item -ItemType Junction -Path $probe -Target $Target -ErrorAction Stop | Out-Null
        $item = Get-PathItem $probe
        $actual = Get-JunctionTarget -Item $item -LinkPath $probe
        return ($null -ne $actual) -and [string]::Equals(
            $actual,
            (Resolve-NormalizedPath $Target),
            [System.StringComparison]::OrdinalIgnoreCase
        )
    }
    catch {
        return $false
    }
    finally {
        $probeItem = Get-PathItem $probe
        if ($null -ne $probeItem) {
            Remove-Junction $probe
        }
    }
}

function Copy-DirectoryContents {
    <#
    .SYNOPSIS
    Copies a directory tree, leaving out the Python bytecode caches that Get-TreeDigest
    does not cover.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Source,
        [Parameter(Mandatory = $true)][string]$Destination
    )

    [System.IO.Directory]::CreateDirectory($Destination) | Out-Null
    foreach ($child in @(Get-ChildItem -LiteralPath $Source -Force)) {
        if ((Test-BytecodeCachePath $child.Name) -and (($child.Name -ceq '__pycache__') -or (-not $child.PSIsContainer))) {
            continue
        }
        $target = Join-Path $Destination $child.Name
        if ($child.PSIsContainer) {
            Copy-DirectoryContents -Source $child.FullName -Destination $target
        }
        else {
            [System.IO.File]::Copy($child.FullName, $target, $true)
        }
    }
}

function Clear-ReplacedSkillEntry {
    <#
    .SYNOPSIS
    Backs up or removes the installed entry that a skill action replaces.
    #>
    param(
        [Parameter(Mandatory = $true)][object]$Action,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][object]$Warnings
    )

    if ($Action.Action -eq 'BackupInstall') {
        $backup = Move-SkillToBackup $Action.Destination
        $Warnings.Add("Existing skill '$($Action.Entry.Name)' was backed up to '$backup'.") | Out-Null
    }
    elseif ($Action.Action -eq 'ReplaceInstall') {
        if ($Action.IsJunction) {
            Remove-Junction $Action.Destination
        }
        else {
            Remove-Item -LiteralPath $Action.Destination -Recurse -Force
        }
    }
}

function Install-ManagedMirror {
    <#
    .SYNOPSIS
    Stages, proves and marks a copy of a skill, then moves it to its destination.
    .DESCRIPTION
    The installed entry that the copy replaces, when Replace names one, is backed up
    or removed only after the staged copy is proven, so a failed stage keeps the
    installed skill.
    #>
    param(
        [Parameter(Mandatory = $true)][object]$Entry,
        [Parameter(Mandatory = $true)][string]$Destination,
        [Parameter(Mandatory = $true)][string]$RepositoryIdentity,
        [AllowNull()][object]$Replace = $null,
        [AllowNull()][object]$Warnings = $null
    )

    # Staging beside the skill root: an interrupted install never leaves a second
    # copy where it would load as a duplicate skill.
    $stagingFolder = Get-SkillWorkFolder -Root (Split-Path -Parent $Destination) -FolderName $script:SkillStagingFolderName
    $staging = Join-Path $stagingFolder ($Entry.Name + '.' + [Guid]::NewGuid().ToString('N'))
    try {
        Copy-DirectoryContents -Source $Entry.SourcePath -Destination $staging
        $skillText = Get-ObjectProperty $Entry 'SkillText' $null
        if ($null -ne $skillText) {
            # A Claude-native copy carries its route effort; the digest check below
            # proves the staged tree is exactly the projected source.
            Write-Utf8NoBomAtomic -Path (Join-Path $staging 'SKILL.md') -Content ([string]$skillText) | Out-Null
        }
        $digest = Get-TreeDigest -Root $staging -ExcludeName $script:ManagedMarkerName
        if ($digest.Sha256 -ne $Entry.TreeSha256) {
            throw "Staged mirror for '$($Entry.Name)' does not match the repository source."
        }
        $marker = [ordered]@{
            schemaVersion = 1
            repositoryIdentity = $RepositoryIdentity
            relativePath = $Entry.RelativePath
            treeSha256 = $Entry.TreeSha256
            fileCount = $digest.FileCount
        }
        $markerContent = ($marker | ConvertTo-Json -Depth 5) + "`n"
        Write-Utf8NoBomAtomic -Path (Join-Path $staging $script:ManagedMarkerName) -Content $markerContent | Out-Null
        if ($null -ne $Replace) {
            Clear-ReplacedSkillEntry -Action $Replace -Warnings $Warnings
        }
        Move-Item -LiteralPath $staging -Destination $Destination
    }
    finally {
        if (Test-Path -LiteralPath $staging -PathType Container) {
            Remove-Item -LiteralPath $staging -Recurse -Force
        }
        Remove-EmptyFolder $stagingFolder
    }
}

function Get-StateEntryMap {
    param([AllowNull()][object]$Surface)

    $map = @{}
    foreach ($entry in @(Get-ObjectProperty -Object $Surface -Name 'entries' -Default @())) {
        if ($null -eq $entry) {
            continue
        }
        $name = [string](Get-ObjectProperty -Object $entry -Name 'name' -Default '')
        if ($name -match '^[A-Za-z0-9][A-Za-z0-9._-]*$') {
            $map[$name.ToLowerInvariant()] = $entry
        }
    }
    return $map
}

function Test-ExistingManaged {
    param(
        [Parameter(Mandatory = $true)][object]$Item,
        [Parameter(Mandatory = $true)][string]$Destination,
        [Parameter(Mandatory = $true)][object]$Entry,
        [AllowNull()][object]$PreviousEntry,
        [AllowNull()][object]$LegacyEntry,
        [Parameter(Mandatory = $true)][string]$RepositoryIdentity
    )

    $junctionTarget = Get-JunctionTarget -Item $Item -LinkPath $Destination
    if ($null -ne $junctionTarget) {
        $expectedTargets = @($Entry.SourcePath)
        if ($null -ne $PreviousEntry) {
            $expectedTargets += [string](Get-ObjectProperty $PreviousEntry 'sourcePath' '')
        }
        if ($null -ne $LegacyEntry) {
            $expectedTargets += [string](Get-ObjectProperty $LegacyEntry 'SourcePath' '')
        }
        foreach ($expected in $expectedTargets) {
            if ((-not [string]::IsNullOrWhiteSpace($expected)) -and [string]::Equals(
                $junctionTarget,
                (Resolve-NormalizedPath $expected),
                [System.StringComparison]::OrdinalIgnoreCase
            )) {
                return $true
            }
        }
    }

    $marker = Read-ManagedMarker -Item $Item -DirectoryPath $Destination
    if ($null -ne $marker) {
        $markerIdentity = [string](Get-ObjectProperty $marker 'repositoryIdentity' '')
        $markerPath = [string](Get-ObjectProperty $marker 'relativePath' '')
        if ([string]::Equals($markerIdentity, $RepositoryIdentity, [System.StringComparison]::OrdinalIgnoreCase)) {
            $expectedPaths = @($Entry.RelativePath)
            if ($null -ne $PreviousEntry) {
                $expectedPaths += [string](Get-ObjectProperty $PreviousEntry 'relativePath' '')
            }
            if ($null -ne $LegacyEntry) {
                $expectedPaths += [string](Get-ObjectProperty $LegacyEntry 'RelativePath' '')
            }
            foreach ($expectedPath in $expectedPaths) {
                if ([string]::Equals($markerPath, $expectedPath, [System.StringComparison]::OrdinalIgnoreCase)) {
                    return $true
                }
            }
        }
    }
    return $false
}

function Test-ExactInstalledEntry {
    param(
        [Parameter(Mandatory = $true)][object]$Item,
        [Parameter(Mandatory = $true)][string]$Destination,
        [Parameter(Mandatory = $true)][object]$Entry,
        [Parameter(Mandatory = $true)][string]$Mode,
        [Parameter(Mandatory = $true)][string]$RepositoryIdentity
    )

    if ($Mode -eq 'Junction') {
        $target = Get-JunctionTarget -Item $Item -LinkPath $Destination
        return ($null -ne $target) -and [string]::Equals(
            $target,
            (Resolve-NormalizedPath $Entry.SourcePath),
            [System.StringComparison]::OrdinalIgnoreCase
        )
    }

    $marker = Read-ManagedMarker -Item $Item -DirectoryPath $Destination
    if ($null -eq $marker) {
        return $false
    }
    if (-not [string]::Equals(
        [string](Get-ObjectProperty $marker 'repositoryIdentity' ''),
        $RepositoryIdentity,
        [System.StringComparison]::OrdinalIgnoreCase
    )) {
        return $false
    }
    if (-not [string]::Equals(
        [string](Get-ObjectProperty $marker 'relativePath' ''),
        $Entry.RelativePath,
        [System.StringComparison]::OrdinalIgnoreCase
    )) {
        return $false
    }
    try {
        $digest = Get-TreeDigest -Root $Destination -ExcludeName $script:ManagedMarkerName
        return $digest.Sha256 -eq $Entry.TreeSha256
    }
    catch {
        return $false
    }
}

function Remove-ObsoleteManagedEntries {
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][hashtable]$CurrentNames,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][hashtable]$PreviousEntries,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][hashtable]$LegacyEntries,
        [Parameter(Mandatory = $true)][string]$RepositoryIdentity,
        [Parameter(Mandatory = $true)][string]$RepositorySkillsRoot,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][System.Collections.Generic.List[string]]$Warnings,
        [AllowNull()][hashtable]$ProtectedNames
    )

    $candidateNames = @{}
    foreach ($key in $PreviousEntries.Keys) { $candidateNames[$key] = $true }
    foreach ($key in $LegacyEntries.Keys) { $candidateNames[$key] = $true }
    if (Test-Path -LiteralPath $Root -PathType Container) {
        foreach ($child in @(Get-ChildItem -LiteralPath $Root -Force)) {
            if (($child.Name -match '^[A-Za-z0-9][A-Za-z0-9._-]*$') -and
                ($child.Name -notmatch '\.backup-\d{8}-\d{9}(?:-\d+)?$') -and
                ($child.Name -notmatch '^\..*\.agent-context-staging-')) {
                $target = Get-JunctionTarget -Item $child -LinkPath $child.FullName
                $expectedOrphanTarget = Resolve-NormalizedPath (Join-Path $RepositorySkillsRoot $child.Name)
                if (($null -ne $target) -and [string]::Equals(
                    $target,
                    $expectedOrphanTarget,
                    [System.StringComparison]::OrdinalIgnoreCase
                )) {
                    $candidateNames[$child.Name.ToLowerInvariant()] = $true
                    continue
                }
                if ((-not $child.PSIsContainer) -or
                    (($child.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)) {
                    continue
                }
                $marker = Read-ManagedMarker -Item $child -DirectoryPath $child.FullName
                if (($null -ne $marker) -and [string]::Equals(
                    [string](Get-ObjectProperty $marker 'repositoryIdentity' ''),
                    $RepositoryIdentity,
                    [System.StringComparison]::OrdinalIgnoreCase
                )) {
                    $candidateNames[$child.Name.ToLowerInvariant()] = $true
                }
            }
        }
    }

    foreach ($key in @($candidateNames.Keys | Sort-Object)) {
        if ($CurrentNames.ContainsKey($key)) {
            continue
        }
        $previous = if ($PreviousEntries.ContainsKey($key)) { $PreviousEntries[$key] } else { $null }
        $legacy = if ($LegacyEntries.ContainsKey($key)) { $LegacyEntries[$key] } else { $null }
        $name = if ($null -ne $previous) {
            [string](Get-ObjectProperty $previous 'name' '')
        }
        elseif ($null -ne $legacy) {
            [string](Get-ObjectProperty $legacy 'Name' '')
        }
        else {
            $key
        }
        if ($name -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]*$') {
            $Warnings.Add("Ignored unsafe obsolete managed entry name '$name'.") | Out-Null
            continue
        }
        $destination = Join-Path $Root $name
        $item = Get-PathItem $destination
        if ($null -eq $item) {
            continue
        }
        if (($null -ne $ProtectedNames) -and $ProtectedNames.ContainsKey($key)) {
            # The application repository now tracks this name: its directory holds
            # repository files and is never moved; only an untracked marker of ours
            # is removed.
            $marker = Read-ManagedMarker -Item $item -DirectoryPath $destination
            if ([bool]$ProtectedNames[$key]) {
                $Warnings.Add("The checkout tracks the installer marker in '$destination'; it was left in place.") | Out-Null
            }
            elseif (($null -ne $marker) -and [string]::Equals(
                [string](Get-ObjectProperty $marker 'repositoryIdentity' ''),
                $RepositoryIdentity,
                [System.StringComparison]::OrdinalIgnoreCase
            )) {
                Remove-Item -LiteralPath (Join-Path $destination $script:ManagedMarkerName) -Force
                $Warnings.Add("The checkout now tracks '$destination'; only the installer marker was removed from it.") | Out-Null
            }
            continue
        }

        $junctionTarget = Get-JunctionTarget -Item $item -LinkPath $destination
        $expectedTargets = @()
        if ($null -ne $previous) {
            $expectedTargets += [string](Get-ObjectProperty $previous 'sourcePath' '')
        }
        if ($null -ne $legacy) {
            $expectedTargets += [string](Get-ObjectProperty $legacy 'SourcePath' '')
        }
        $junctionManaged = $false
        $expectedOrphanTarget = Resolve-NormalizedPath (Join-Path $RepositorySkillsRoot $name)
        if (($null -ne $junctionTarget) -and [string]::Equals(
            $junctionTarget,
            $expectedOrphanTarget,
            [System.StringComparison]::OrdinalIgnoreCase
        )) {
            $junctionManaged = $true
        }
        foreach ($expected in $expectedTargets) {
            if (($null -ne $junctionTarget) -and (-not [string]::IsNullOrWhiteSpace($expected)) -and
                [string]::Equals($junctionTarget, (Resolve-NormalizedPath $expected), [System.StringComparison]::OrdinalIgnoreCase)) {
                $junctionManaged = $true
                break
            }
        }
        if ($junctionManaged) {
            Remove-Junction $destination
            continue
        }

        $marker = Read-ManagedMarker -Item $item -DirectoryPath $destination
        if (($null -ne $marker) -and [string]::Equals(
            [string](Get-ObjectProperty $marker 'repositoryIdentity' ''),
            $RepositoryIdentity,
            [System.StringComparison]::OrdinalIgnoreCase
        )) {
            try {
                $recorded = [string](Get-ObjectProperty $marker 'treeSha256' '')
                if (Test-RecordedTreeDigest -Root $destination -Recorded $recorded) {
                    Remove-Item -LiteralPath $destination -Recurse -Force
                }
                else {
                    $backup = Move-SkillToBackup $destination
                    $Warnings.Add("Modified obsolete managed skill '$name' was preserved at '$backup'.") | Out-Null
                }
            }
            catch {
                $backup = Move-SkillToBackup $destination
                $Warnings.Add("Unverifiable obsolete managed skill '$name' was preserved at '$backup'.") | Out-Null
            }
            continue
        }

        $Warnings.Add("Preserved unproven obsolete entry '$destination'.") | Out-Null
    }
}

function Test-UnmodifiedManagedEntry {
    param(
        [Parameter(Mandatory = $true)][object]$Item,
        [Parameter(Mandatory = $true)][string]$Destination,
        [Parameter(Mandatory = $true)][bool]$IsJunction
    )

    # A proven managed junction holds no content of its own. A mirror is
    # unmodified only when its tree still matches the digest recorded at install.
    if ($IsJunction) {
        return $true
    }
    $marker = Read-ManagedMarker -Item $Item -DirectoryPath $Destination
    if ($null -eq $marker) {
        return $false
    }
    try {
        return Test-RecordedTreeDigest -Root $Destination -Recorded ([string](Get-ObjectProperty $marker 'treeSha256' ''))
    }
    catch {
        return $false
    }
}

function Test-RecordedTreeDigest {
    <#
    .SYNOPSIS
    Tells whether an installed mirror still matches the tree digest recorded in its marker.
    .DESCRIPTION
    A mirror installed before mirrors left out Python bytecode caches may hold copied
    caches that its recorded digest covers; it is unmodified too.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [string]$Recorded
    )

    if ([string]::IsNullOrEmpty($Recorded)) {
        return $false
    }
    $digest = Get-TreeDigest -Root $Root -ExcludeName $script:ManagedMarkerName
    if ($digest.Sha256 -eq $Recorded) {
        return $true
    }
    $withCaches = Get-TreeDigest -Root $Root -ExcludeName $script:ManagedMarkerName -IncludeBytecodeCaches
    return ($withCaches.FileCount -ne $digest.FileCount) -and ($withCaches.Sha256 -eq $Recorded)
}

function Install-SkillSurface {
    param(
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][object[]]$Entries,
        [Parameter(Mandatory = $true)][string]$Root,
        [ValidateSet('Auto', 'Junction', 'Mirror')][string]$RequestedMode,
        [AllowNull()][object]$PreviousSurface,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][object[]]$LegacyEntries,
        [Parameter(Mandatory = $true)][string]$RepositoryIdentity,
        [Parameter(Mandatory = $true)][string]$RepositorySkillsRoot,
        [switch]$ReplaceExisting,
        [AllowNull()][hashtable]$ProtectedNames
    )

    $previousRoot = [string](Get-ObjectProperty $PreviousSurface 'root' '')
    if (($null -ne $PreviousSurface) -and
        ([string]::IsNullOrWhiteSpace($previousRoot) -or
        (-not [string]::Equals(
            (Resolve-NormalizedPath $previousRoot),
            (Resolve-NormalizedPath $Root),
            [System.StringComparison]::OrdinalIgnoreCase
        )))) {
        throw "Previous managed surface ownership does not match the requested root '$Root'."
    }

    New-Item -ItemType Directory -Path $Root -Force | Out-Null
    $warnings = New-Object 'System.Collections.Generic.List[string]'
    Clear-SkillRootLeftovers -Root $Root -Warnings $warnings -ProtectedNames $ProtectedNames
    $previousMap = Get-StateEntryMap $PreviousSurface
    $legacyMap = @{}
    foreach ($entry in $LegacyEntries) {
        $legacyMap[$entry.Name.ToLowerInvariant()] = $entry
    }

    $mode = $RequestedMode
    if ($Entries.Count -eq 0) {
        $previousMode = [string](Get-ObjectProperty $PreviousSurface 'mode' 'Mirror')
        if (($previousMode -eq 'Junction') -or ($previousMode -eq 'Mirror')) {
            $mode = $previousMode
        }
        else {
            $mode = 'Mirror'
        }
    }
    elseif ($mode -eq 'Auto') {
        $previousMode = [string](Get-ObjectProperty $PreviousSurface 'mode' '')
        if (($previousMode -eq 'Mirror') -and
            (-not [string]::IsNullOrWhiteSpace($previousRoot)) -and
            [string]::Equals((Resolve-NormalizedPath $previousRoot), $Root, [System.StringComparison]::OrdinalIgnoreCase)) {
            $mode = $previousMode
        }
        elseif (($previousMode -eq 'Junction') -and
            (-not [string]::IsNullOrWhiteSpace($previousRoot)) -and
            [string]::Equals((Resolve-NormalizedPath $previousRoot), $Root, [System.StringComparison]::OrdinalIgnoreCase) -and
            (Test-JunctionCapability -DestinationRoot $Root -Target $Entries[0].SourcePath)) {
            $mode = $previousMode
        }
        elseif (Test-JunctionCapability -DestinationRoot $Root -Target $Entries[0].SourcePath) {
            $mode = 'Junction'
        }
        else {
            $mode = 'Mirror'
            $warnings.Add("Junction creation is unavailable for '$Root'; using installer-managed mirrors.") | Out-Null
        }
    }
    elseif (($mode -eq 'Junction') -and ($Entries.Count -gt 0) -and
        (-not (Test-JunctionCapability -DestinationRoot $Root -Target $Entries[0].SourcePath))) {
        throw "Junction mode was requested but junction creation is unavailable for '$Root'. Use -SkillInstallMode Mirror or Auto."
    }

    # A junction exposes the repository file itself, so it cannot carry a projected SKILL.md.
    if (($mode -eq 'Junction') -and
        (@($Entries | Where-Object { $null -ne (Get-ObjectProperty $_ 'SkillText' $null) }).Count -gt 0)) {
        throw "Projected Claude-native skill copies require installer-managed mirrors, not junctions: $Root"
    }

    $actions = @()
    $currentNames = @{}
    foreach ($entry in $Entries) {
        $key = $entry.Name.ToLowerInvariant()
        $currentNames[$key] = $true
        $destination = Join-Path $Root $entry.Name
        $item = Get-PathItem $destination
        if ($null -eq $item) {
            $actions += [PSCustomObject]@{ Entry = $entry; Destination = $destination; Action = 'Install' }
            continue
        }
        if (Test-ExactInstalledEntry -Item $item -Destination $destination -Entry $entry -Mode $mode -RepositoryIdentity $RepositoryIdentity) {
            $actions += [PSCustomObject]@{ Entry = $entry; Destination = $destination; Action = 'Keep' }
            continue
        }
        $previousEntry = if ($previousMap.ContainsKey($key)) { $previousMap[$key] } else { $null }
        $legacyEntry = if ($legacyMap.ContainsKey($key)) { $legacyMap[$key] } else { $null }
        $managed = Test-ExistingManaged -Item $item -Destination $destination -Entry $entry -PreviousEntry $previousEntry -LegacyEntry $legacyEntry -RepositoryIdentity $RepositoryIdentity
        if ((-not $managed) -and (-not $ReplaceExisting)) {
            throw "Existing unproven skill entry blocks installation: $destination. Rerun with -ReplaceExistingSkills to back it up before replacement."
        }
        # An unmodified managed entry is replaced in place; only entries that could
        # hold user edits are backed up, beside the skill root.
        $isJunction = $null -ne (Get-JunctionTarget -Item $item -LinkPath $destination)
        $replaceAction = if ($managed -and (Test-UnmodifiedManagedEntry -Item $item -Destination $destination -IsJunction $isJunction)) { 'ReplaceInstall' } else { 'BackupInstall' }
        $actions += [PSCustomObject]@{ Entry = $entry; Destination = $destination; Action = $replaceAction; IsJunction = $isJunction }
    }

    $stateEntries = @()
    foreach ($action in $actions) {
        if ($action.Action -ne 'Keep') {
            if ($mode -eq 'Junction') {
                Clear-ReplacedSkillEntry -Action $action -Warnings $warnings
                New-Item -ItemType Junction -Path $action.Destination -Target $action.Entry.SourcePath | Out-Null
            }
            else {
                Install-ManagedMirror -Entry $action.Entry -Destination $action.Destination -RepositoryIdentity $RepositoryIdentity -Replace $action -Warnings $warnings
            }
        }
        $stateEntry = [ordered]@{
            name = $action.Entry.Name
            relativePath = $action.Entry.RelativePath
            sourcePath = $action.Entry.SourcePath
            destinationPath = $action.Destination
            mode = $mode
            treeSha256 = $action.Entry.TreeSha256
        }
        if ($null -ne (Get-ObjectProperty $action.Entry 'SkillText' $null)) {
            $skillEffort = Get-ObjectProperty $action.Entry 'SkillEffort' $null
            if ($null -ne $skillEffort) {
                $stateEntry['skillEffort'] = $skillEffort
            }
            $skillModel = Get-ObjectProperty $action.Entry 'SkillModel' $null
            if ($null -ne $skillModel) {
                $stateEntry['skillModel'] = $skillModel
            }
            $stateEntry['skillSha256'] = [string](Get-ObjectProperty $action.Entry 'SkillSha256' '')
        }
        $stateEntries += [PSCustomObject]$stateEntry
    }

    Remove-ObsoleteManagedEntries -Root $Root -CurrentNames $currentNames -PreviousEntries $previousMap -LegacyEntries $legacyMap -RepositoryIdentity $RepositoryIdentity -RepositorySkillsRoot $RepositorySkillsRoot -Warnings $warnings -ProtectedNames $ProtectedNames

    return [PSCustomObject]@{
        Surface = [PSCustomObject][ordered]@{
            root = $Root
            mode = $mode
            entries = @($stateEntries)
        }
        Warnings = @($warnings)
    }
}

function Assert-SkillSurfacePreflight {
    param(
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][object[]]$Entries,
        [Parameter(Mandatory = $true)][string]$Root,
        [ValidateSet('Auto', 'Junction', 'Mirror')][string]$RequestedMode,
        [AllowNull()][object]$PreviousSurface,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][object[]]$LegacyEntries,
        [Parameter(Mandatory = $true)][string]$RepositoryIdentity,
        [switch]$ReplaceExisting
    )

    $rootItem = Get-PathItem $Root
    if (($null -ne $rootItem) -and
        ((-not $rootItem.PSIsContainer) -or
        (($rootItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0))) {
        throw "Skill surface root is not a regular directory: $Root"
    }

    $previousRoot = [string](Get-ObjectProperty $PreviousSurface 'root' '')
    if (($null -ne $PreviousSurface) -and
        ([string]::IsNullOrWhiteSpace($previousRoot) -or
        (-not [string]::Equals(
            (Resolve-NormalizedPath $previousRoot),
            (Resolve-NormalizedPath $Root),
            [System.StringComparison]::OrdinalIgnoreCase
        )))) {
        throw "Previous managed surface ownership does not match the requested root '$Root'."
    }

    if (($RequestedMode -eq 'Junction') -and ($Entries.Count -gt 0) -and
        (-not (Test-JunctionCapability -DestinationRoot $Root -Target $Entries[0].SourcePath))) {
        throw "Junction mode was requested but junction creation is unavailable for '$Root'. Use -SkillInstallMode Mirror or Auto."
    }

    $previousMap = Get-StateEntryMap $PreviousSurface
    $legacyMap = @{}
    foreach ($entry in $LegacyEntries) {
        $legacyMap[$entry.Name.ToLowerInvariant()] = $entry
    }
    foreach ($entry in $Entries) {
        $destination = Join-Path $Root $entry.Name
        $item = Get-PathItem $destination
        if ($null -eq $item) {
            continue
        }
        $isExact = (Test-ExactInstalledEntry -Item $item -Destination $destination -Entry $entry -Mode 'Junction' -RepositoryIdentity $RepositoryIdentity) -or
            (Test-ExactInstalledEntry -Item $item -Destination $destination -Entry $entry -Mode 'Mirror' -RepositoryIdentity $RepositoryIdentity)
        if ($isExact) {
            continue
        }
        $key = $entry.Name.ToLowerInvariant()
        $previousEntry = if ($previousMap.ContainsKey($key)) { $previousMap[$key] } else { $null }
        $legacyEntry = if ($legacyMap.ContainsKey($key)) { $legacyMap[$key] } else { $null }
        $managed = Test-ExistingManaged -Item $item -Destination $destination -Entry $entry -PreviousEntry $previousEntry -LegacyEntry $legacyEntry -RepositoryIdentity $RepositoryIdentity
        if ((-not $managed) -and (-not $ReplaceExisting)) {
            throw "Existing unproven skill entry blocks installation: $destination. Rerun with -ReplaceExistingSkills to back it up before replacement."
        }
    }
}

function Get-PreviousClaudeRepositorySurfaceMap {
    # The recorded repository surfaces indexed by their lowercase root.
    param([AllowNull()][object]$PreviousState)

    $map = @{}
    foreach ($surface in @(Get-ObjectProperty $PreviousState 'surfaces' @())) {
        $root = [string](Get-ObjectProperty $surface 'root' '')
        if (-not [string]::IsNullOrWhiteSpace($root)) {
            $map[(Resolve-NormalizedPath $root).ToLowerInvariant()] = $surface
        }
    }
    return $map
}

function Get-ClaudeRepositoryBackupNames {
    # The untracked skill names that still have an installer backup in the
    # checkout; their exclude lines stay so a backup never shows in Git status.
    param([Parameter(Mandatory = $true)][object]$Checkout)

    $names = @()
    $backupFolder = Get-SkillWorkFolder -Root $Checkout.Root -FolderName $script:SkillBackupFolderName
    if (Test-Path -LiteralPath $backupFolder -PathType Container) {
        foreach ($child in @(Get-ChildItem -LiteralPath $backupFolder -Force -Directory)) {
            $match = [Regex]::Match($child.Name, $script:LegacySkillBackupPattern)
            if ($match.Success -and (-not $Checkout.TrackedNames.ContainsKey($match.Groups['name'].Value.ToLowerInvariant()))) {
                $names += $match.Groups['name'].Value
            }
        }
    }
    return @($names)
}

function Install-ClaudeRepositorySurfaces {
    <#
    .SYNOPSIS
    Installs the repository skills placed in each checkout and cleans up the rest.
    .DESCRIPTION
    Each placed checkout receives installer-managed mirrors, hidden from Git by the
    managed block of its info/exclude file: the block lists the previous and the
    current names while the mirrors change, then only the current names. A
    recorded checkout that receives nothing now is cleaned up the same way. Names
    the checkout tracks are protected from removal. Returns the state of every
    surface that holds at least one entry.
    #>
    param(
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][object[]]$Surfaces,
        [AllowNull()][object]$PreviousState,
        [Parameter(Mandatory = $true)][string]$RepositoryIdentity,
        [Parameter(Mandatory = $true)][string]$RepositorySkillsRoot,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][System.Collections.Generic.List[string]]$Warnings
    )

    $previousByRoot = Get-PreviousClaudeRepositorySurfaceMap $PreviousState
    $work = @()
    # A recorded surface that cannot be cleaned up safely stays recorded, so a later run retries.
    $leftInPlace = @()
    foreach ($surface in $Surfaces) {
        $key = $surface.Checkout.Root.ToLowerInvariant()
        $previous = if ($previousByRoot.ContainsKey($key)) { $previousByRoot[$key] } else { $null }
        $previousByRoot.Remove($key)
        $work += [PSCustomObject]@{ Checkout = $surface.Checkout; Entries = @($surface.Entries); Previous = $previous }
    }
    foreach ($key in @($previousByRoot.Keys | Sort-Object)) {
        $previous = $previousByRoot[$key]
        $checkoutPath = [string](Get-ObjectProperty $previous 'checkoutPath' '')
        $excludePath = [string](Get-ObjectProperty $previous 'excludePath' '')
        $root = Resolve-NormalizedPath ([string](Get-ObjectProperty $previous 'root' ''))
        if ([string]::IsNullOrWhiteSpace($checkoutPath) -or [string]::IsNullOrWhiteSpace($excludePath) -or
            (-not (Test-Path -LiteralPath $root -PathType Container))) {
            continue
        }
        try {
            Assert-NoReparsePathComponents -Path $root -Label 'Claude repository skill root'
            $null = Read-ClaudeRepositoryExcludeText -Path $excludePath
            $tracked = Get-CheckoutTrackedSkillNames -CheckoutPath $checkoutPath
        }
        catch {
            $Warnings.Add("Repository skills of '$checkoutPath' were left in place: $($_.Exception.Message)") | Out-Null
            $leftInPlace += $previous
            continue
        }
        $checkout = [PSCustomObject]@{
            Path = $checkoutPath
            RepositoryName = [string](Get-ObjectProperty $previous 'repositoryName' '')
            Root = $root
            ExcludePath = $excludePath
            TrackedNames = $tracked
        }
        $work += [PSCustomObject]@{ Checkout = $checkout; Entries = @(); Previous = $previous }
    }

    $installed = @($leftInPlace)
    foreach ($item in $work) {
        $currentNames = @($item.Entries | ForEach-Object { [string]$_.Name })
        $previousNames = @(@(Get-ObjectProperty $item.Previous 'entries' @()) |
            ForEach-Object { [string](Get-ObjectProperty $_ 'name' '') } |
            Where-Object { $_ -match '^[A-Za-z0-9][A-Za-z0-9._-]*$' })
        if (($currentNames.Count -eq 0) -and ($previousNames.Count -eq 0)) {
            continue
        }
        Set-ClaudeRepositoryExcludeBlock -Path $item.Checkout.ExcludePath -Names @($currentNames + $previousNames)
        $result = $null
        if (($currentNames.Count -gt 0) -or (Test-Path -LiteralPath $item.Checkout.Root -PathType Container)) {
            $result = Install-SkillSurface `
                -Entries $item.Entries `
                -Root $item.Checkout.Root `
                -RequestedMode 'Mirror' `
                -PreviousSurface $item.Previous `
                -LegacyEntries @() `
                -RepositoryIdentity $RepositoryIdentity `
                -RepositorySkillsRoot $RepositorySkillsRoot `
                -ProtectedNames $item.Checkout.TrackedNames
            foreach ($warning in $result.Warnings) { $Warnings.Add($warning) | Out-Null }
        }
        Set-ClaudeRepositoryExcludeBlock -Path $item.Checkout.ExcludePath -Names @($currentNames + @(Get-ClaudeRepositoryBackupNames -Checkout $item.Checkout))
        if ($currentNames.Count -gt 0) {
            $installed += [PSCustomObject][ordered]@{
                checkoutPath = $item.Checkout.Path
                repositoryName = $item.Checkout.RepositoryName
                excludePath = $item.Checkout.ExcludePath
                root = $result.Surface.root
                mode = $result.Surface.mode
                entries = @($result.Surface.entries)
            }
        }
    }
    return @($installed)
}

function Read-SetupState {
    param(
        [Parameter(Mandatory = $true)][string]$StatePath,
        [string]$ExpectedRepositoryIdentity
    )

    $item = Get-PathItem $StatePath
    if ($null -eq $item) {
        return $null
    }
    if ($item.PSIsContainer -or
        (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw "Setup state is not a regular file and will not be overwritten automatically: $StatePath"
    }
    try {
        $state = Read-Utf8JsonFile $StatePath
    }
    catch {
        throw "Setup state is invalid JSON and will not be overwritten automatically: $StatePath"
    }
    if ((Get-ObjectProperty $state 'schemaVersion') -ne 1) {
        throw "Unsupported setup state schemaVersion in '$StatePath'."
    }
    $identity = [string](Get-ObjectProperty $state 'repositoryIdentity' '')
    if ((-not [string]::IsNullOrWhiteSpace($ExpectedRepositoryIdentity)) -and
        (-not [string]::Equals($identity, $ExpectedRepositoryIdentity, [System.StringComparison]::OrdinalIgnoreCase))) {
        throw "Setup state belongs to an unexpected repository identity: $identity"
    }
    return $state
}

function Read-TextFileInfo {
    param([Parameter(Mandatory = $true)][string]$Path)

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return [PSCustomObject]@{
            Exists = $false
            Text = ''
            EncodingName = 'utf8-no-bom'
            NewLine = "`r`n"
        }
    }
    $bytes = [System.IO.File]::ReadAllBytes($Path)
    $offset = 0
    if (($bytes.Length -ge 3) -and ($bytes[0] -eq 0xEF) -and ($bytes[1] -eq 0xBB) -and ($bytes[2] -eq 0xBF)) {
        $encoding = New-Object System.Text.UTF8Encoding($true, $true)
        $encodingName = 'utf8-bom'
        $offset = 3
    }
    elseif (($bytes.Length -ge 2) -and ($bytes[0] -eq 0xFF) -and ($bytes[1] -eq 0xFE)) {
        $encoding = New-Object System.Text.UnicodeEncoding($false, $true, $true)
        $encodingName = 'utf16-le'
        $offset = 2
    }
    elseif (($bytes.Length -ge 2) -and ($bytes[0] -eq 0xFE) -and ($bytes[1] -eq 0xFF)) {
        $encoding = New-Object System.Text.UnicodeEncoding($true, $true, $true)
        $encodingName = 'utf16-be'
        $offset = 2
    }
    else {
        $encoding = New-Object System.Text.UTF8Encoding($false, $true)
        $encodingName = 'utf8-no-bom'
    }
    $text = $encoding.GetString($bytes, $offset, $bytes.Length - $offset)
    $newLine = if ($text.Contains("`r`n")) { "`r`n" } elseif ($text.Contains("`n")) { "`n" } else { "`r`n" }
    return [PSCustomObject]@{
        Exists = $true
        Text = $text
        EncodingName = $encodingName
        NewLine = $newLine
    }
}

function ConvertTo-EncodedBytes {
    param(
        [Parameter(Mandatory = $true)][string]$Text,
        [Parameter(Mandatory = $true)][string]$EncodingName
    )

    switch ($EncodingName) {
        'utf8-bom' {
            $encoding = New-Object System.Text.UTF8Encoding($true, $true)
            $preamble = $encoding.GetPreamble()
        }
        'utf16-le' {
            $encoding = New-Object System.Text.UnicodeEncoding($false, $true, $true)
            $preamble = $encoding.GetPreamble()
        }
        'utf16-be' {
            $encoding = New-Object System.Text.UnicodeEncoding($true, $true, $true)
            $preamble = $encoding.GetPreamble()
        }
        default {
            $encoding = New-Object System.Text.UTF8Encoding($false, $true)
            $preamble = @()
        }
    }
    $body = $encoding.GetBytes($Text)
    $bytes = New-Object byte[] ($preamble.Length + $body.Length)
    if ($preamble.Length -gt 0) {
        [Array]::Copy($preamble, 0, $bytes, 0, $preamble.Length)
    }
    [Array]::Copy($body, 0, $bytes, $preamble.Length, $body.Length)
    return $bytes
}

function Get-ActivePermissionProfile {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath
    )

    # scripts/permission_profiles.py owns the registry validation and the account
    # resolution, including its fallback when USERNAME is empty, so the bootstrap
    # names exactly the profile that the native config helpers apply.
    $registryPath = Join-Path $RepositoryPath '.agents\permissions.json'
    if (-not (Test-Path -LiteralPath $registryPath -PathType Leaf)) {
        throw "Permission registry is missing: $registryPath"
    }
    $result = Invoke-PythonHelper `
        -RepositoryPath $RepositoryPath `
        -RelativePath 'scripts\permission_profiles.py' `
        -RequiredBy 'the permission profile resolution' `
        -HelperLabel 'Permission profiles module' `
        -Arguments @("--registry=$registryPath", 'show', '--json')
    if (($result.ExitCode -ne 0) -or ($null -eq $result.Json) -or [string]::IsNullOrWhiteSpace([string]$result.Json.profile)) {
        $detail = if ($result.Error) { $result.Error } else { "exit code $($result.ExitCode)" }
        throw "Permission registry is invalid: $registryPath ($detail)"
    }
    return [string]$result.Json.profile
}

function Get-ClientDefinition {
    param(
        [Parameter(Mandatory = $true)][string]$Client,
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][string]$AgentsPath,
        [Parameter(Mandatory = $true)][string]$CodexHome,
        [Parameter(Mandatory = $true)][string]$ClaudeHome,
        [Parameter(Mandatory = $true)][string]$CopilotHome,
        [string]$AntigravityHome = (Join-Path (Join-Path $HOME '.gemini') 'config')
    )

    switch ($Client) {
        'Codex' {
            $fragment = Join-Path $RepositoryPath 'setup\codex-local\AGENTS.fragment.md'
            $target = Join-Path $CodexHome 'AGENTS.md'
            $start = '<!-- BEGIN WBLD4A AGENT-CONTEXT CODEX MANAGED BLOCK -->'
            $end = '<!-- END WBLD4A AGENT-CONTEXT CODEX MANAGED BLOCK -->'
            $requiresCopilotActivation = $false
        }
        'Claude' {
            $fragment = Join-Path $RepositoryPath 'setup\claude-local\CLAUDE.fragment.md'
            $target = Join-Path $ClaudeHome 'CLAUDE.md'
            $start = '<!-- BEGIN WBLD4A AGENT-CONTEXT CLAUDE MANAGED BLOCK -->'
            $end = '<!-- END WBLD4A AGENT-CONTEXT CLAUDE MANAGED BLOCK -->'
            $requiresCopilotActivation = $false
        }
        'Copilot' {
            $fragment = Join-Path $RepositoryPath 'setup\copilot-local\copilot-instructions.md'
            $target = Join-Path (Join-Path $CopilotHome 'instructions') 'COPILOT.md.instructions.md'
            $start = '<!-- BEGIN WBLD4A AGENT-CONTEXT COPILOT MANAGED BLOCK -->'
            $end = '<!-- END WBLD4A AGENT-CONTEXT COPILOT MANAGED BLOCK -->'
            $requiresCopilotActivation = $true
        }
        'Antigravity' {
            $fragment = Join-Path $RepositoryPath 'setup\antigravity-local\GEMINI.fragment.md'
            $target = Join-Path $AntigravityHome 'GEMINI.md'
            $start = '<!-- BEGIN WBLD4A AGENT-CONTEXT ANTIGRAVITY MANAGED BLOCK -->'
            $end = '<!-- END WBLD4A AGENT-CONTEXT ANTIGRAVITY MANAGED BLOCK -->'
            $requiresCopilotActivation = $false
        }
        default {
            throw "Unsupported local client: $Client"
        }
    }
    if (-not (Test-Path -LiteralPath $fragment -PathType Leaf)) {
        throw "Client bootstrap fragment is missing: $fragment"
    }
    $fragmentText = (Read-TextFileInfo $fragment).Text
    if ($fragmentText.Contains('{{PERMISSION_PROFILE}}')) {
        $fragmentText = $fragmentText.Replace('{{PERMISSION_PROFILE}}', (Get-ActivePermissionProfile -RepositoryPath $RepositoryPath))
    }
    $rendered = $fragmentText.Replace('{{REPOSITORY_PATH}}', $RepositoryPath).Replace('{{AGENTS_PATH}}', $AgentsPath).Replace('{{PYTHON}}', 'python').Trim()
    return [PSCustomObject]@{
        Client = $Client
        FragmentPath = $fragment
        TargetPath = $target
        StartMarker = $start
        EndMarker = $end
        RenderedFragment = $rendered
        RequiresCopilotActivation = $requiresCopilotActivation
    }
}

function Add-CopilotActivationMetadata {
    param(
        [Parameter(Mandatory = $true)][AllowEmptyString()][string]$Text,
        [Parameter(Mandatory = $true)][string]$NewLine
    )

    $activationLine = "applyTo: '**'"
    $opening = [Regex]::Match($Text, '\A---(?<newline>\r\n|\n|\r)')
    if (-not $opening.Success) {
        return '---' + $NewLine + $activationLine + $NewLine + '---' + $NewLine + $NewLine + $Text
    }
    $openingNewLine = $opening.Groups['newline'].Value
    $bodyStart = $opening.Length
    $closing = [Regex]::Match($Text.Substring($bodyStart), '(?m)^(?<delimiter>---)[ \t]*(?<newline>\r\n|\n|\r|$)')
    if (-not $closing.Success) {
        throw 'Copilot personal instructions contain malformed YAML frontmatter.'
    }
    $closingIndex = $bodyStart + $closing.Index
    $frontmatterBody = $Text.Substring($bodyStart, $closingIndex - $bodyStart)
    $lines = @($frontmatterBody.Split([char[]]@("`r", "`n"), [System.StringSplitOptions]::RemoveEmptyEntries))
    $applyLines = @($lines | Where-Object { $_ -match '^applyTo\s*:' })
    $nestedApplyLines = @($lines | Where-Object { $_ -match '^\s+applyTo\s*:' })
    if (($applyLines.Count -eq 0) -and ($nestedApplyLines.Count -gt 0)) {
        throw 'Copilot personal instructions contain applyTo only as a nested field; a top-level globally applicable applyTo is required.'
    }
    if ($applyLines.Count -gt 1) {
        throw 'Copilot personal instructions contain duplicate applyTo fields.'
    }
    if ($applyLines.Count -eq 1) {
        if ($applyLines[0] -notmatch '^applyTo\s*:\s*(?:"\*\*"|''\*\*'')\s*$') {
            throw "Copilot personal instructions use a restrictive applyTo value. Preserve that file and choose a separate globally applicable personal instruction file before rerunning setup."
        }
        return $Text
    }
    $insert = if ([string]::IsNullOrEmpty($frontmatterBody)) {
        $activationLine + $openingNewLine
    }
    else {
        $frontmatterBody.TrimEnd("`r", "`n") + $openingNewLine + $activationLine + $openingNewLine
    }
    return $Text.Substring(0, $bodyStart) + $insert + $Text.Substring($closingIndex)
}

function Get-ManagedBlock {
    param(
        [Parameter(Mandatory = $true)][object]$Definition,
        [Parameter(Mandatory = $true)][string]$NewLine
    )

    $fragment = [Regex]::Replace($Definition.RenderedFragment, "`r`n|`n|`r", $NewLine)
    return $Definition.StartMarker + $NewLine + $fragment + $NewLine + $Definition.EndMarker
}

function Assert-ManagedMarkerState {
    param(
        [Parameter(Mandatory = $true)][AllowEmptyString()][string]$Text,
        [Parameter(Mandatory = $true)][string]$Start,
        [Parameter(Mandatory = $true)][string]$End,
        [Parameter(Mandatory = $true)][string]$Label
    )

    $startCount = [Regex]::Matches($Text, [Regex]::Escape($Start)).Count
    $endCount = [Regex]::Matches($Text, [Regex]::Escape($End)).Count
    if (($startCount -ne $endCount) -or ($startCount -gt 1)) {
        throw "Malformed or duplicate $Label managed instruction markers."
    }
    if ($startCount -eq 1) {
        $pattern = '(?s)' + [Regex]::Escape($Start) + '.*?' + [Regex]::Escape($End)
        if (-not [Regex]::IsMatch($Text, $pattern)) {
            throw "Malformed $Label managed instruction block."
        }
    }
    return $startCount
}

function Install-ManagedInstruction {
    param(
        [Parameter(Mandatory = $true)][object]$Definition,
        [switch]$PreflightOnly
    )

    $targetItem = Get-PathItem $Definition.TargetPath
    if (($null -ne $targetItem) -and
        ($targetItem.PSIsContainer -or
        (($targetItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0))) {
        throw "Client instruction target is not a regular file: $($Definition.TargetPath)"
    }
    Assert-NoReparsePathComponents -Path $Definition.TargetPath -Label "$($Definition.Client) instruction target"
    $file = Read-TextFileInfo $Definition.TargetPath
    $baseText = if ($Definition.RequiresCopilotActivation) {
        Add-CopilotActivationMetadata -Text $file.Text -NewLine $file.NewLine
    }
    else {
        $file.Text
    }
    $specificCount = Assert-ManagedMarkerState -Text $baseText -Start $Definition.StartMarker -End $Definition.EndMarker -Label $Definition.Client
    $legacyCount = Assert-ManagedMarkerState -Text $baseText -Start $script:LegacyBlockStart -End $script:LegacyBlockEnd -Label 'legacy'
    if (($legacyCount -gt 0) -and ($specificCount -gt 0)) {
        throw "Both generic legacy and client-qualified managed instruction blocks exist in '$($Definition.TargetPath)'. Reconcile them manually."
    }

    $block = Get-ManagedBlock -Definition $Definition -NewLine $file.NewLine
    if ($specificCount -eq 1) {
        $pattern = '(?s)' + [Regex]::Escape($Definition.StartMarker) + '.*?' + [Regex]::Escape($Definition.EndMarker)
        $newText = [Regex]::Replace($baseText, $pattern, [System.Text.RegularExpressions.MatchEvaluator]{ param($match) $block })
    }
    elseif ($legacyCount -eq 1) {
        $pattern = '(?s)' + [Regex]::Escape($script:LegacyBlockStart) + '.*?' + [Regex]::Escape($script:LegacyBlockEnd)
        $newText = [Regex]::Replace($baseText, $pattern, [System.Text.RegularExpressions.MatchEvaluator]{ param($match) $block })
    }
    elseif ([string]::IsNullOrEmpty($baseText)) {
        $newText = $block + $file.NewLine
    }
    else {
        $separator = if ($baseText.EndsWith($file.NewLine + $file.NewLine)) {
            ''
        }
        elseif ($baseText.EndsWith($file.NewLine)) {
            $file.NewLine
        }
        else {
            $file.NewLine + $file.NewLine
        }
        $newText = $baseText + $separator + $block + $file.NewLine
    }

    if ((-not $PreflightOnly) -and ($newText -cne $file.Text)) {
        if ($file.Exists) {
            $backup = Get-BackupPath $Definition.TargetPath
            Copy-Item -LiteralPath $Definition.TargetPath -Destination $backup
        }
        $bytes = ConvertTo-EncodedBytes -Text $newText -EncodingName $file.EncodingName
        Write-BytesAtomic -Path $Definition.TargetPath -Bytes $bytes | Out-Null
    }
    return [PSCustomObject][ordered]@{
        client = $Definition.Client
        path = $Definition.TargetPath
        fragmentSha256 = Get-StringSha256 $Definition.RenderedFragment
    }
}

function Invoke-AntigravitySkillsConfig {
    param(
        [Parameter(Mandatory = $true)][string]$Action,
        [Parameter(Mandatory = $true)][string]$AntigravityHome,
        [Parameter(Mandatory = $true)][string]$AgentsPath
    )

    $result = Invoke-PythonHelper `
        -RepositoryPath (Split-Path -Parent $PSScriptRoot) `
        -RelativePath 'agent_context_setup.py' `
        -RequiredBy 'Antigravity skills discovery' `
        -HelperLabel 'Agent Context setup helper' `
        -Arguments @('antigravity-skills', $Action, '--antigravity-home', $AntigravityHome, '--agents-path', $AgentsPath)
    if ($result.ExitCode -ne 0) {
        throw "Antigravity skills discovery ${Action} failed. $($result.Error)"
    }
}

function Get-CanonicalClients {
    param([Parameter(Mandatory = $true)][string[]]$Clients)

    $result = @()
    foreach ($client in @('Codex', 'Claude', 'Copilot', 'Antigravity')) {
        if ($Clients -contains $client) {
            $result += $client
        }
    }
    if ($result.Count -eq 0) {
        throw 'Select at least one client: Codex, Claude, Copilot, or Antigravity.'
    }
    return $result
}

function Get-DefaultSetupClients {
    <#
    .SYNOPSIS
    Returns the clients of a setup that names none.
    .DESCRIPTION
    Codex and Claude are the minimum supported installation; the other clients
    are opt-in. A client the setup state records stays selected, so a rerun
    keeps its bootstrap current.
    #>
    param([Parameter(Mandatory = $true)][string]$AgentsPath)

    $statePath = Join-Path (Resolve-NormalizedPath $AgentsPath) 'agent-context.setup-state.json'
    $recorded = Get-AdapterMap (Read-SetupState -StatePath $statePath)
    return Get-CanonicalClients (@('Codex', 'Claude') + @($recorded.Keys))
}

function Get-AdapterMap {
    param([AllowNull()][object]$State)

    $map = @{}
    foreach ($adapter in @(Get-ObjectProperty $State 'adapters' @())) {
        if ($null -eq $adapter) { continue }
        $client = [string](Get-ObjectProperty $adapter 'client' '')
        if ($client -in @('Codex', 'Claude', 'Copilot', 'Antigravity')) {
            $map[$client] = $adapter
        }
    }
    return $map
}

function Test-ManagedInstruction {
    param([Parameter(Mandatory = $true)][object]$Definition)

    if (-not (Test-Path -LiteralPath $Definition.TargetPath -PathType Leaf)) {
        return "Missing $($Definition.Client) instruction bootstrap: $($Definition.TargetPath)"
    }
    try {
        Assert-NoReparsePathComponents -Path $Definition.TargetPath -Label "$($Definition.Client) instruction target"
        $file = Read-TextFileInfo $Definition.TargetPath
        if ($Definition.RequiresCopilotActivation) {
            $activated = Add-CopilotActivationMetadata -Text $file.Text -NewLine $file.NewLine
            if ($activated -cne $file.Text) {
                return 'Copilot personal instructions are missing globally applicable applyTo metadata.'
            }
        }
        $legacyCount = Assert-ManagedMarkerState -Text $file.Text -Start $script:LegacyBlockStart -End $script:LegacyBlockEnd -Label 'legacy'
        if ($legacyCount -gt 0) {
            return "Legacy managed instruction block remains beside or instead of the $($Definition.Client) managed block."
        }
        $count = Assert-ManagedMarkerState -Text $file.Text -Start $Definition.StartMarker -End $Definition.EndMarker -Label $Definition.Client
        if ($count -ne 1) {
            return "Missing $($Definition.Client) managed instruction block: $($Definition.TargetPath)"
        }
        $block = Get-ManagedBlock -Definition $Definition -NewLine $file.NewLine
        $pattern = '(?s)' + [Regex]::Escape($Definition.StartMarker) + '.*?' + [Regex]::Escape($Definition.EndMarker)
        $actual = [Regex]::Match($file.Text, $pattern).Value
        if ($actual -cne $block) {
            return "$($Definition.Client) managed instruction block does not match the current repository fragment."
        }
        return $null
    }
    catch {
        return $_.Exception.Message
    }
}

function Test-SurfaceEntry {
    param(
        [Parameter(Mandatory = $true)][object]$Entry,
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][string]$RepositoryIdentity
    )

    $destination = Join-Path $Root $Entry.Name
    $item = Get-PathItem $destination
    if ($null -eq $item) {
        return "Missing installed skill '$($Entry.Name)' at '$destination'."
    }
    $junctionTarget = Get-JunctionTarget -Item $item -LinkPath $destination
    $expectedSkillSha256 = [string](Get-ObjectProperty $Entry 'SkillSha256' '')
    if ($null -ne $junctionTarget) {
        if (-not [string]::IsNullOrWhiteSpace($expectedSkillSha256)) {
            return "Installed skill '$($Entry.Name)' is a junction but must be an installer-managed mirror carrying its Claude effort."
        }
        if (-not [string]::Equals($junctionTarget, (Resolve-NormalizedPath $Entry.SourcePath), [System.StringComparison]::OrdinalIgnoreCase)) {
            return "Installed skill '$($Entry.Name)' points to '$junctionTarget' instead of '$($Entry.SourcePath)'."
        }
    }
    else {
        $marker = Read-ManagedMarker -Item $item -DirectoryPath $destination
        if ($null -eq $marker) {
            return "Installed skill '$($Entry.Name)' is neither the expected junction nor an installer-managed mirror."
        }
        if (-not [string]::Equals([string](Get-ObjectProperty $marker 'repositoryIdentity' ''), $RepositoryIdentity, [System.StringComparison]::OrdinalIgnoreCase)) {
            return "Installed mirror '$($Entry.Name)' has an unexpected repository identity."
        }
        if (-not [string]::Equals([string](Get-ObjectProperty $marker 'relativePath' ''), $Entry.RelativePath, [System.StringComparison]::OrdinalIgnoreCase)) {
            return "Installed mirror '$($Entry.Name)' has an unexpected manifest path."
        }
        try {
            $digest = Get-TreeDigest -Root $destination -ExcludeName $script:ManagedMarkerName
            if ($digest.Sha256 -ne $Entry.TreeSha256) {
                return "Installed mirror '$($Entry.Name)' does not match the current repository tree."
            }
        }
        catch {
            return $_.Exception.Message
        }
    }

    $sourceSkill = Join-Path $Entry.SourcePath 'SKILL.md'
    $installedSkill = Join-Path $destination 'SKILL.md'
    if (-not (Test-Path -LiteralPath $installedSkill -PathType Leaf)) {
        return "Installed skill '$($Entry.Name)' does not expose SKILL.md."
    }
    if ([string]::IsNullOrWhiteSpace($expectedSkillSha256)) {
        $expectedSkillSha256 = Get-FileSha256 $sourceSkill
    }
    if ($expectedSkillSha256 -ne (Get-FileSha256 $installedSkill)) {
        return "Installed SKILL.md for '$($Entry.Name)' does not match the current repository content."
    }
    return $null
}

function Get-ExtraManagedSurfaceEntries {
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][object[]]$Entries,
        [Parameter(Mandatory = $true)][string]$RepositoryIdentity,
        [Parameter(Mandatory = $true)][string]$RepositorySkillsRoot
    )

    if (-not (Test-Path -LiteralPath $Root -PathType Container)) {
        return @()
    }
    $declaredNames = @{}
    foreach ($entry in $Entries) {
        $declaredNames[$entry.Name.ToLowerInvariant()] = $true
    }
    $extras = @()
    foreach ($child in @(Get-ChildItem -LiteralPath $Root -Force)) {
        if ($declaredNames.ContainsKey($child.Name.ToLowerInvariant())) {
            continue
        }
        if (($child.Name -match '\.backup-\d{8}-\d{9}(?:-\d+)?$') -or
            ($child.Name -match '^\..*\.agent-context-staging-')) {
            continue
        }
        $isManaged = $false
        $target = Get-JunctionTarget -Item $child -LinkPath $child.FullName
        $expectedTarget = Resolve-NormalizedPath (Join-Path $RepositorySkillsRoot $child.Name)
        if (($null -ne $target) -and [string]::Equals(
            $target,
            $expectedTarget,
            [System.StringComparison]::OrdinalIgnoreCase
        )) {
            $isManaged = $true
        }
        elseif ($child.PSIsContainer -and
            (($child.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -eq 0)) {
            $marker = Read-ManagedMarker -Item $child -DirectoryPath $child.FullName
            if (($null -ne $marker) -and [string]::Equals(
                [string](Get-ObjectProperty $marker 'repositoryIdentity' ''),
                $RepositoryIdentity,
                [System.StringComparison]::OrdinalIgnoreCase
            )) {
                $isManaged = $true
            }
        }
        if ($isManaged) {
            $extras += $child.Name
        }
    }
    return @($extras | Sort-Object -Unique)
}

function Get-PythonProbeVersion {
    param([AllowNull()][string[]]$Output)

    foreach ($line in @($Output)) {
        if ([string]$line -match '^\s*Python\s+(\d+)\.(\d+)') {
            return New-Object System.Version([int]$Matches[1], [int]$Matches[2])
        }
    }
    return $null
}

function Get-PythonCommand {
    if ($null -ne $script:PythonCommand) {
        return $script:PythonCommand
    }
    $script:PythonSkipped = @()
    foreach ($name in @('python', 'python3', 'py')) {
        foreach ($command in @(Get-Command $name -CommandType Application -All -ErrorAction SilentlyContinue)) {
            $prefix = @()
            if ($name -eq 'py') {
                $prefix = @('-3')
            }
            # Probe instead of trusting PATH: a Microsoft Store alias without an
            # installed Python exits non-zero on --version (without opening the Store).
            $probeArguments = @($prefix) + @('--version')
            $probe = Invoke-NativeResult -FilePath $command.Source -Arguments $probeArguments
            if ($probe.ExitCode -ne 0) {
                continue
            }
            # An older interpreter is remembered for the error message and the next candidate is tried.
            $version = Get-PythonProbeVersion -Output $probe.Output
            if (($null -ne $version) -and ($version -ge $script:MinimumPythonVersion)) {
                $script:PythonCommand = [PSCustomObject]@{ Path = $command.Source; Prefix = [string[]]$prefix }
                return $script:PythonCommand
            }
            $script:PythonSkipped += "$($command.Source) ($((@($probe.Output) -join ' ').Trim()))"
        }
    }
    return $null
}

function Invoke-NativeResult {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$Arguments = @()
    )

    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $output = @(& $FilePath @Arguments 2>&1)
        $exitCode = $LASTEXITCODE
    }
    catch {
        return [PSCustomObject]@{ ExitCode = -1; Output = @($_.Exception.Message) }
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
    return [PSCustomObject]@{ ExitCode = $exitCode; Output = @($output | ForEach-Object { $_.ToString() }) }
}

function Invoke-PythonHelper {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][string]$RelativePath,
        [Parameter(Mandatory = $true)][string]$RequiredBy,
        [Parameter(Mandatory = $true)][string]$HelperLabel,
        [Parameter(Mandatory = $true)][string[]]$Arguments
    )

    $python = Get-PythonCommand
    if ($null -eq $python) {
        $message = "Python $script:MinimumPythonVersion or later is required by $RequiredBy but was not found in PATH."
        if (@($script:PythonSkipped).Count -gt 0) {
            $message += " Skipped: $(@($script:PythonSkipped) -join '; ')."
        }
        throw $message
    }
    $helper = Join-Path $RepositoryPath $RelativePath
    if (-not (Test-Path -LiteralPath $helper -PathType Leaf)) {
        throw "$HelperLabel is missing: $helper"
    }
    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $pythonArguments = @($python.Prefix) + @($helper) + $Arguments
        $output = @(& $python.Path @pythonArguments 2>&1)
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
    $stdout = @($output | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] } | ForEach-Object { $_.ToString() })
    $stderr = @($output | Where-Object { $_ -is [System.Management.Automation.ErrorRecord] } | ForEach-Object { $_.ToString() })
    $json = $null
    if ($stdout.Count -gt 0) {
        try {
            $json = ($stdout -join "`n") | ConvertFrom-Json
        }
        catch {
            $json = $null
        }
    }
    return [PSCustomObject]@{
        ExitCode = $exitCode
        Json = $json
        Error = ($stderr -join ' ').Trim()
    }
}

function Invoke-ClaudeSyncHelper {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][string[]]$Arguments
    )

    return Invoke-PythonHelper `
        -RepositoryPath $RepositoryPath `
        -RelativePath 'setup\claude-local\claude_skill_sync.py' `
        -RequiredBy 'the Claude session sync helpers' `
        -HelperLabel 'Claude session sync helper' `
        -Arguments $Arguments
}

function Start-ClaudeSkillsUpload {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][string]$OutputPath,
        [Parameter(Mandatory = $true)][string]$ResultPath,
        [AllowEmptyString()][string]$Head = '',
        [ValidateRange(0, 3600)][int]$TimeoutSeconds = 600
    )

    # Starts the archive packaging detached and returns at once. Start-Process
    # shares no stream with the caller, so the session hook's output closes when
    # the hook ends; the helper's own lock keeps a second run from overlapping it.
    # The helper records $Head, the commit this sync packages, in its summary.
    $python = Get-PythonCommand
    if ($null -eq $python) {
        throw "Python $script:MinimumPythonVersion or later was not found in PATH."
    }
    $helper = Join-Path $RepositoryPath 'setup\claude-local\claude_skill_sync.py'
    if (-not (Test-Path -LiteralPath $helper -PathType Leaf)) {
        throw "Claude session sync helper is missing: $helper"
    }
    $arguments = @($python.Prefix) + @(
        $helper, 'skills-upload',
        '--repository-root', $RepositoryPath,
        '--output-dir', $OutputPath,
        '--timeout', [string]$TimeoutSeconds,
        '--result-file', $ResultPath
    )
    if (-not [string]::IsNullOrWhiteSpace($Head)) {
        $arguments += @('--head', $Head)
    }
    $argumentLine = (@($arguments | ForEach-Object { '"' + ([string]$_).TrimEnd('\') + '"' }) -join ' ')
    Start-Process -FilePath $python.Path -ArgumentList $argumentLine -WorkingDirectory $RepositoryPath -WindowStyle Hidden | Out-Null
}

function Get-ClaudeSessionHookArguments {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryUrl,
        [Parameter(Mandatory = $true)][string]$Branch,
        [Parameter(Mandatory = $true)][string]$AgentsPath,
        [Parameter(Mandatory = $true)][string]$ClaudeHome
    )

    # The hook must sync exactly the installation that registered it; profile
    # defaults could reconcile (and uninstall) a different Claude home.
    return [string[]]@(
        '-RepositoryUrl', $RepositoryUrl,
        '-Branch', $Branch,
        '-AgentsPath', $AgentsPath,
        '-ClaudeHome', $ClaudeHome
    )
}

function Get-ClaudeSessionHookDefinition {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][string]$SettingsPath,
        [string[]]$HookArguments = @()
    )

    return [PSCustomObject]@{
        SettingsPath = $SettingsPath
        ScriptPath = Join-Path $RepositoryPath 'setup\claude-local\sync-claude-skills.ps1'
        PowerShellPath = Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\powershell.exe'
        HookArguments = [string[]]@($HookArguments)
    }
}

function Invoke-ClaudeSessionHookAction {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][object]$Definition,
        [Parameter(Mandatory = $true)][ValidateSet('install', 'check', 'remove')][string]$Action
    )

    Assert-NoReparsePathComponents -Path $Definition.SettingsPath -Label 'Claude settings path'
    $helperArguments = @(
        'settings-hook', $Action,
        '--settings', $Definition.SettingsPath,
        '--script', $Definition.ScriptPath,
        '--powershell', $Definition.PowerShellPath
    )
    foreach ($argument in @($Definition.HookArguments)) {
        $helperArguments += "--hook-arg=$argument"
    }
    $result = Invoke-ClaudeSyncHelper -RepositoryPath $RepositoryPath -Arguments $helperArguments
    $allowedExitCodes = if ($Action -eq 'check') { @(0, 3) } else { @(0) }
    if (($allowedExitCodes -notcontains $result.ExitCode) -or ($null -eq $result.Json)) {
        $detail = if ($result.Error) { $result.Error } else { "exit code $($result.ExitCode)" }
        throw "Claude session hook $Action failed for '$($Definition.SettingsPath)': $detail"
    }
    return $result.Json
}

function Get-NativeConfigDefinition {
    param(
        [Parameter(Mandatory = $true)][ValidateSet('Claude', 'Codex')][string]$Client,
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][string]$AgentsPath,
        [Parameter(Mandatory = $true)][string]$TargetPath
    )

    # Fragments stay machine-independent: every path they need is a {{placeholder}}
    # resolved here from the installation's own parameters.
    $nativeHome = Split-Path -Parent $TargetPath
    # The active permission profile's native settings are merged with the fragment.
    $permissionsPath = Join-Path $RepositoryPath '.agents\permissions.json'
    if ($Client -eq 'Claude') {
        return [PSCustomObject]@{
            Client = 'Claude'
            Label = 'Claude settings fragment'
            TargetPath = $TargetPath
            HelperPath = 'setup\claude-local\claude_skill_sync.py'
            HelperCommand = 'settings-fragment'
            TargetOption = '--settings'
            FragmentPath = Join-Path $RepositoryPath 'setup\claude-local\settings.fragment.json'
            PermissionsPath = $permissionsPath
            TracksOwnership = $true
            Placeholders = [string[]]@("repositoryPath=$RepositoryPath", "agentsPath=$AgentsPath", "claudeHome=$nativeHome")
        }
    }
    return [PSCustomObject]@{
        Client = 'Codex'
        Label = 'Codex config fragment'
        TargetPath = $TargetPath
        HelperPath = 'setup\codex-local\codex_config_sync.py'
        HelperCommand = 'config-fragment'
        TargetOption = '--config'
        FragmentPath = Join-Path $RepositoryPath 'setup\codex-local\config.fragment.toml'
        PermissionsPath = $permissionsPath
        TracksOwnership = $false
        Placeholders = [string[]]@("repositoryPath=$RepositoryPath", "agentsPath=$AgentsPath", "codexHome=$nativeHome")
    }
}

function Invoke-NativeConfigAction {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][object]$Definition,
        [Parameter(Mandatory = $true)][ValidateSet('install', 'check', 'remove')][string]$Action,
        [AllowNull()][object]$Owned = $null
    )

    Assert-NoReparsePathComponents -Path $Definition.TargetPath -Label "$($Definition.Label) target"
    $helperArguments = @(
        $Definition.HelperCommand, $Action,
        $Definition.TargetOption, $Definition.TargetPath,
        '--fragment', $Definition.FragmentPath,
        '--permissions', $Definition.PermissionsPath
    )
    foreach ($placeholder in @($Definition.Placeholders)) {
        $helperArguments += "--placeholder=$placeholder"
    }
    # Ownership travels as pointer=digest pairs, never as JSON: Windows PowerShell
    # 5.1 mangles embedded double quotes in native command lines.
    if ($Definition.TracksOwnership -and ($null -ne $Owned)) {
        foreach ($property in @($Owned.PSObject.Properties)) {
            $helperArguments += "--owned=$($property.Name)=$($property.Value)"
        }
    }
    $result = Invoke-PythonHelper `
        -RepositoryPath $RepositoryPath `
        -RelativePath $Definition.HelperPath `
        -RequiredBy "the $($Definition.Client) native config helpers" `
        -HelperLabel "$($Definition.Client) native config helper" `
        -Arguments $helperArguments
    $allowedExitCodes = if ($Action -eq 'check') { @(0, 3) } else { @(0) }
    if (($allowedExitCodes -notcontains $result.ExitCode) -or ($null -eq $result.Json)) {
        $detail = if ($result.Error) { $result.Error } else { "exit code $($result.ExitCode)" }
        throw "$($Definition.Label) $Action failed for '$($Definition.TargetPath)': $detail"
    }
    return $result.Json
}

function Get-NativeConfigPlan {
    param(
        [Parameter(Mandatory = $true)][ValidateSet('Claude', 'Codex')][string]$Client,
        [AllowNull()][object]$PreviousEntry,
        [Parameter(Mandatory = $true)][ValidateSet('Unchanged', 'Enable', 'Disable')][string]$Requested,
        [Parameter(Mandatory = $true)][bool]$ClientSelected,
        [Parameter(Mandatory = $true)][string]$TargetPath,
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][string]$AgentsPath
    )

    # Same shape as the session hook: an explicit Enable/Disable needs the client
    # selected, and an enabled fragment is kept current by every later run that
    # selects that client. Disable only acts on what a previous run recorded, so a
    # user's own equal-valued keys are never mistaken for managed ones.
    $wasEnabled = ($null -ne $PreviousEntry) -and [bool](Get-ObjectProperty $PreviousEntry 'enabled' $false)
    $previousTarget = ''
    if ($wasEnabled) {
        $previousTarget = [string](Get-ObjectProperty $PreviousEntry 'targetPath' '')
        if ([string]::IsNullOrWhiteSpace($previousTarget)) {
            throw "Previous $Client native config ownership state has no target path."
        }
        $previousTarget = Resolve-NormalizedPath $previousTarget
    }
    $action = $null
    if ($ClientSelected -and ($Requested -eq 'Disable') -and $wasEnabled) {
        $action = 'remove'
    }
    elseif ($ClientSelected -and (($Requested -eq 'Enable') -or (($Requested -eq 'Unchanged') -and $wasEnabled))) {
        $action = 'install'
    }

    $definition = $null
    $previousDefinition = $null
    if ($action -eq 'remove') {
        $definition = Get-NativeConfigDefinition -Client $Client -RepositoryPath $RepositoryPath -AgentsPath $AgentsPath -TargetPath $previousTarget
    }
    elseif ($action -eq 'install') {
        $definition = Get-NativeConfigDefinition -Client $Client -RepositoryPath $RepositoryPath -AgentsPath $AgentsPath -TargetPath $TargetPath
        if ($wasEnabled -and (-not [string]::Equals($previousTarget, $TargetPath, [System.StringComparison]::OrdinalIgnoreCase))) {
            $previousDefinition = Get-NativeConfigDefinition -Client $Client -RepositoryPath $RepositoryPath -AgentsPath $AgentsPath -TargetPath $previousTarget
        }
    }
    $previousOwned = $null
    if ($wasEnabled) {
        $previousOwned = Get-ObjectProperty $PreviousEntry 'owned' $null
    }
    return [PSCustomObject]@{
        Client = $Client
        Action = $action
        Definition = $definition
        PreviousDefinition = $previousDefinition
        PreviousEntry = $PreviousEntry
        PreviousOwned = $previousOwned
        TargetPath = $TargetPath
    }
}

function Assert-NativeConfigPlan {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][object]$Plan
    )

    # Read-only: surfaces invalid targets, unreadable fragments, and merge conflicts
    # before any managed surface changes.
    if ($null -eq $Plan.Action) {
        return
    }
    $movedTarget = $null -ne $Plan.PreviousDefinition
    Invoke-NativeConfigAction -RepositoryPath $RepositoryPath -Definition $Plan.Definition -Action 'check' -Owned $(if ($movedTarget) { $null } else { $Plan.PreviousOwned }) | Out-Null
    if ($movedTarget) {
        Invoke-NativeConfigAction -RepositoryPath $RepositoryPath -Definition $Plan.PreviousDefinition -Action 'check' -Owned $Plan.PreviousOwned | Out-Null
    }
}

function New-NativeConfigState {
    param(
        [Parameter(Mandatory = $true)][bool]$Enabled,
        [Parameter(Mandatory = $true)][string]$TargetPath,
        [AllowNull()][string]$FragmentPath = $null,
        [AllowNull()][object]$Owned = $null
    )

    $fragmentDigest = $null
    $recordedFragment = $null
    if ($Enabled -and (-not [string]::IsNullOrWhiteSpace($FragmentPath))) {
        $recordedFragment = $FragmentPath
        $fragmentDigest = Get-FileSha256 $FragmentPath
    }
    $recordedOwned = if ($null -ne $Owned) { $Owned } else { [PSCustomObject]@{} }
    return [PSCustomObject][ordered]@{
        enabled = $Enabled
        targetPath = $TargetPath
        fragmentPath = $recordedFragment
        fragmentSha256 = $fragmentDigest
        owned = $recordedOwned
    }
}

function Invoke-NativeConfigPlan {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][object]$Plan,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][System.Collections.Generic.List[string]]$Warnings
    )

    if ($null -eq $Plan.Action) {
        if ($null -ne $Plan.PreviousEntry) {
            return $Plan.PreviousEntry
        }
        return New-NativeConfigState -Enabled $false -TargetPath $Plan.TargetPath
    }
    if ($null -ne $Plan.PreviousDefinition) {
        $movedResult = Invoke-NativeConfigAction -RepositoryPath $RepositoryPath -Definition $Plan.PreviousDefinition -Action 'remove' -Owned $Plan.PreviousOwned
        $movedBackup = [string](Get-ObjectProperty $movedResult 'backup' '')
        if (-not [string]::IsNullOrWhiteSpace($movedBackup)) {
            $Warnings.Add("Previous $($Plan.Definition.Label) target was backed up to '$movedBackup'.") | Out-Null
        }
    }
    $owned = if ($null -ne $Plan.PreviousDefinition) { $null } else { $Plan.PreviousOwned }
    $result = Invoke-NativeConfigAction -RepositoryPath $RepositoryPath -Definition $Plan.Definition -Action $Plan.Action -Owned $owned
    $backup = [string](Get-ObjectProperty $result 'backup' '')
    if (-not [string]::IsNullOrWhiteSpace($backup)) {
        $Warnings.Add("$($Plan.Definition.Label) target was backed up to '$backup'.") | Out-Null
    }
    foreach ($extraProfile in @(Get-ObjectProperty $result 'profiles' @())) {
        $profileError = [string](Get-ObjectProperty $extraProfile 'error' '')
        $profileBackup = [string](Get-ObjectProperty $extraProfile 'backup' '')
        if ($profileError) {
            $Warnings.Add("$($Plan.Definition.Label) did not update '$($extraProfile.settings)': $profileError") | Out-Null
        }
        elseif ($profileBackup) {
            $Warnings.Add("$($Plan.Definition.Label) extra profile was backed up to '$profileBackup'.") | Out-Null
        }
    }
    $preserved = @(Get-ObjectProperty $result 'preserved' @())
    if ($preserved.Count -gt 0) {
        $Warnings.Add("$($Plan.Definition.Label) left user-modified value(s) unchanged: $($preserved -join ', ').") | Out-Null
    }
    # The Codex helper's notices, such as trusting a new or changed Stop hook through /hooks.
    foreach ($notice in @(Get-ObjectProperty $result 'notices' @())) {
        $Warnings.Add([string]$notice) | Out-Null
    }
    if (($Plan.Action -eq 'remove') -or ((Get-ObjectProperty $result 'status' '') -eq 'skipped')) {
        return New-NativeConfigState -Enabled $false -TargetPath $Plan.Definition.TargetPath
    }
    return New-NativeConfigState `
        -Enabled $true `
        -TargetPath $Plan.Definition.TargetPath `
        -FragmentPath $Plan.Definition.FragmentPath `
        -Owned (Get-ObjectProperty $result 'owned' $null)
}

function Get-ClaudeScheduledTaskCall {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][string]$AgentsPath,
        [Parameter(Mandatory = $true)][string]$ClaudeHome,
        [AllowEmptyCollection()][string[]]$Checkouts = @()
    )

    # The scheduled task helper reads the Agent Context checkout and each recorded
    # application checkout. It is in scope only when one of them declares tasks or
    # setup recorded installed ones, so an installation without scheduled tasks
    # needs nothing it did not need before.
    $inScope = (Test-Path -LiteralPath (Join-Path $RepositoryPath '.agents\scheduled-tasks') -PathType Container) -or
        (Test-Path -LiteralPath (Join-Path $AgentsPath 'agent-context.scheduled-tasks.json') -PathType Leaf)
    $arguments = @('--agent-context', $RepositoryPath, '--agents-path', $AgentsPath, '--claude-home', $ClaudeHome)
    foreach ($checkout in @($Checkouts)) {
        if ([string]::IsNullOrWhiteSpace($checkout)) {
            continue
        }
        $arguments += "--checkout=$checkout"
        if (Test-Path -LiteralPath (Join-Path $checkout '.agents\scheduled-tasks') -PathType Container) {
            $inScope = $true
        }
    }
    return [PSCustomObject]@{ InScope = $inScope; Arguments = [string[]]$arguments }
}

function Invoke-ClaudeScheduledTaskAction {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][object]$Call,
        [Parameter(Mandatory = $true)][ValidateSet('preflight', 'install', 'check', 'sync')][string]$Action
    )

    # setup\claude-local\claude_scheduled_tasks.py owns the format and the install,
    # shared with the Python setup core. Invalid definitions come back as JSON with
    # errors (exit 1, or 3 for check drift); a run without JSON is a helper failure.
    $result = Invoke-PythonHelper `
        -RepositoryPath $RepositoryPath `
        -RelativePath 'setup\claude-local\claude_scheduled_tasks.py' `
        -RequiredBy 'the Claude scheduled task setup' `
        -HelperLabel 'Claude scheduled task helper' `
        -Arguments (@($Action) + @($Call.Arguments))
    $allowedExitCodes = if ($Action -eq 'check') { @(0, 3) } else { @(0, 1) }
    if (($allowedExitCodes -notcontains $result.ExitCode) -or ($null -eq $result.Json)) {
        $detail = if ($result.Error) { $result.Error } else { "exit code $($result.ExitCode)" }
        throw "Claude scheduled task $Action failed: $detail"
    }
    return $result.Json
}

function Invoke-ClaudeManagedAgentAction {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][string]$ClaudeHome,
        [Parameter(Mandatory = $true)][ValidateSet('preflight', 'install', 'check', 'sync')][string]$Action
    )

    # The Python setup core owns the managed ac-reviewer and ac-tester definitions
    # (setup/shared/agent_context_setup/claude_agents.py); this wrapper installs and
    # checks the same bytes. A failure comes back as JSON errors (exit 1). An older
    # checkout without the projection has nothing to install, as in the Python core.
    if (-not (Test-Path -LiteralPath (Join-Path $RepositoryPath 'setup\claude-local\agents'))) {
        return [PSCustomObject][ordered]@{ status = 'passed'; agentCount = 0; actions = @(); errors = @() }
    }
    $result = Invoke-PythonHelper `
        -RepositoryPath $RepositoryPath `
        -RelativePath 'setup\agent_context_setup.py' `
        -RequiredBy 'the Claude managed agents' `
        -HelperLabel 'Agent Context setup helper' `
        -Arguments @('claude-agents', $Action, '--repository-path', $RepositoryPath, '--claude-home', $ClaudeHome)
    if ((@(0, 1) -notcontains $result.ExitCode) -or ($null -eq $result.Json)) {
        $detail = if ($result.Error) { $result.Error } else { "exit code $($result.ExitCode)" }
        throw "Claude managed agents $Action failed: $detail"
    }
    return $result.Json
}

function Get-NextPlaywrightWarnings {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][string]$AgentsPath,
        [Parameter(Mandatory = $true)][ValidateSet('install', 'check')][string]$Action,
        [switch]$NoNpm
    )

    # setup/shared/agent_context_setup/next_playwright.py owns the pinned Playwright of
    # the Next handoff script of a skill, shared with the Python setup core. Every problem
    # is a warning: a machine that never uses Next still completes setup, and a checkout
    # whose skills ship no next-task.mjs skips the step.
    $skillsRoot = Join-Path $RepositoryPath '.agents\skills'
    $handoffScripts = @(Get-ChildItem -LiteralPath $skillsRoot -Directory -ErrorAction SilentlyContinue |
        Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'scripts\next-task.mjs') -PathType Leaf })
    if ($handoffScripts.Count -eq 0) {
        return @()
    }
    $helperArguments = @('next-playwright', $Action, '--repository-path', $RepositoryPath, '--agents-path', $AgentsPath)
    if ($NoNpm) { $helperArguments += '--no-npm' }
    try {
        $result = Invoke-PythonHelper `
            -RepositoryPath $RepositoryPath `
            -RelativePath 'setup\agent_context_setup.py' `
            -RequiredBy 'the Next handoff Playwright' `
            -HelperLabel 'Agent Context setup helper' `
            -Arguments $helperArguments
    }
    catch {
        return @("The Next handoff Playwright $Action failed: $($_.Exception.Message)")
    }
    if (($result.ExitCode -ne 0) -or ($null -eq $result.Json)) {
        $detail = if ($result.Error) { $result.Error } else { "exit code $($result.ExitCode)" }
        return @("The Next handoff Playwright $Action failed: $detail")
    }
    return @(@(Get-ObjectProperty $result.Json 'warnings' @()) | Where-Object { $_ } | ForEach-Object { [string]$_ })
}

function Get-MainSigningWarning {
    param([Parameter(Mandatory = $true)][string]$RepositoryPath)

    # Names what a signed push to main of Agent Context still lacks (the pre-push gate refuses it otherwise), or
    # returns $null. Like the gate, the signers setting is read from the checkout's own configuration only.
    $values = @{}
    foreach ($key in @('agentcontext.allowedSignersFile', 'gpg.format', 'user.signingkey', 'commit.gpgsign')) {
        $scope = if ($key.StartsWith('agentcontext.')) { @('--local') } elseif ($key -eq 'commit.gpgsign') { @('--type=bool') } else { @() }
        $result = Invoke-GitResult -Arguments (@('-C', $RepositoryPath, 'config') + $scope + @('--get-all', $key))
        if ($result.ExitCode -notin @(0, 1)) {
            return $null
        }
        $values[$key] = @(if ($result.ExitCode -eq 0) { @($result.Output | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | ForEach-Object { ([string]$_).Trim() }) })
    }
    # Like the gate, a leading ~ names the home directory; only a fully qualified path counts (a drive and a
    # separator, a UNC path, or / off Windows), tested by pattern since IsPathRooted throws on Windows PowerShell.
    $signers = @($values['agentcontext.allowedSignersFile'] | ForEach-Object { if ($_ -match '^~(?=$|[\\/])') { $HOME + $_.Substring(1) } else { $_ } })
    $qualified = if ([System.IO.Path]::DirectorySeparatorChar -eq '\') { '^(?:[A-Za-z]:[\\/]|[\\/]{2}[^\\/])' } else { '^/' }
    $missing = [System.Collections.Generic.List[string]]::new()
    if (-not ($signers.Count -eq 1 -and $signers[0] -match $qualified -and (Test-Path -LiteralPath $signers[0] -PathType Leaf))) {
        $missing.Add('one agentcontext.allowedSignersFile naming an existing file by its absolute path') | Out-Null
    }
    foreach ($key in @($values.Keys)) {
        $values[$key] = if ($values[$key].Count -gt 0) { $values[$key][-1] } else { '' }
    }
    if (-not (($values['gpg.format'] -ceq 'ssh') -and $values['user.signingkey'] -and ($values['commit.gpgsign'] -ceq 'true'))) {
        $missing.Add('SSH commit signing (gpg.format ssh, user.signingkey, commit.gpgsign true)') | Out-Null
    }
    if ($missing.Count -eq 0) {
        return $null
    }
    return "The Agent Context pre-push gate refuses direct pushes to main until these are set: $($missing -join ', '). Create the signing trust anchor as 'Signing main pushes' in setup/README.md describes; until then push the task branch and report a blocker."
}

function Get-RequiredEnvironmentWarning {
    param([Parameter(Mandatory = $true)][string]$RepositoryPath)

    # Mirrors setup/shared/agent_context_setup/required_env.py, messages included: a
    # variable counts as set when this process or the Windows user scope holds a
    # non-blank value, and a registry that cannot be read is a warning, never an error.
    $registry = [System.IO.Path]::Combine('setup', 'required', 'environment.json')
    try {
        $path = Join-Path $RepositoryPath $registry
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            return $null
        }
        $body = [System.IO.File]::ReadAllText($path, (New-Object System.Text.UTF8Encoding($false, $true))) | ConvertFrom-Json
        $variables = $null
        if ($body -is [System.Management.Automation.PSCustomObject]) {
            $variables = $body.PSObject.Properties['variables']
        }
        if (($null -eq $variables) -or ($variables.Value -isnot [System.Array])) {
            throw "$registry has no `"variables`" list."
        }
        $missing = New-Object 'System.Collections.Generic.List[string]'
        foreach ($entry in $variables.Value) {
            $name = $null
            if (($entry -is [System.Management.Automation.PSCustomObject]) -and ($null -ne $entry.PSObject.Properties['name'])) {
                $name = $entry.PSObject.Properties['name'].Value
            }
            if (($name -isnot [string]) -or [string]::IsNullOrWhiteSpace($name)) {
                throw "${registry}: every variable needs a name."
            }
            if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($name, 'Process')) -and
                [string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($name, 'User'))) {
                $missing.Add($name) | Out-Null
            }
        }
    }
    catch {
        return "The required environment variables could not be checked: $($_.Exception.Message)"
    }
    if ($missing.Count -eq 0) {
        return $null
    }
    return "Required environment variables are not set: $($missing -join ', '). Run the 'required:env' script (setup/required/set-user-environment.ps1)."
}

function Test-AgentContextSetup {
    [CmdletBinding()]
    param(
        [string]$RepositoryPath = (Join-Path $HOME 'agent-context'),
        [string]$AgentsPath = (Join-Path $HOME '.agents'),
        [string]$CodexHome = $(if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }),
        [string]$ClaudeHome = (Join-Path $HOME '.claude'),
        [string]$CopilotHome = (Join-Path $HOME '.copilot'),
        [string]$AntigravityHome = (Join-Path (Join-Path $HOME '.gemini') 'config'),
        [ValidateSet('Codex', 'Claude', 'Copilot', 'Antigravity')][AllowEmptyCollection()][string[]]$Clients,
        [ValidateSet('Codex', 'Claude', 'Copilot', 'Antigravity')][AllowEmptyCollection()][string[]]$NativeConfigClients,
        [string[]]$AdditionalWarnings = @(),
        [switch]$AllowUnrelatedLocalChanges,
        [string[]]$ProtectedPathspecs = @(),
        [string]$AgentContextUiPath,
        [switch]$AgentContextUiMcpWrite
    )

    if ($AllowUnrelatedLocalChanges -and ($ProtectedPathspecs.Count -eq 0)) {
        $ProtectedPathspecs = Get-ProtectedSourcePathspecs -FragmentClients @('Codex', 'Claude', 'Copilot', 'Antigravity') -ConfigFragmentClients @('Codex', 'Claude')
    }
    $RepositoryPath = Resolve-NormalizedPath $RepositoryPath
    $AgentsPath = Resolve-NormalizedPath $AgentsPath
    $CodexHome = Resolve-NormalizedPath $CodexHome
    $ClaudeHome = Resolve-NormalizedPath $ClaudeHome
    $CopilotHome = Resolve-NormalizedPath $CopilotHome
    $AntigravityHome = Resolve-NormalizedPath $AntigravityHome

    $errors = New-Object 'System.Collections.Generic.List[string]'
    $warnings = New-Object 'System.Collections.Generic.List[string]'
    foreach ($warning in $AdditionalWarnings) {
        if (-not [string]::IsNullOrWhiteSpace($warning)) { $warnings.Add($warning) | Out-Null }
    }

    $head = $null
    $clean = $false
    $identity = $null
    $manifestHash = $null
    $entries = @()
    $sharedEntries = @()
    $globalScopes = @{}
    try {
        $origin = ((Invoke-Git -Arguments @('-C', $RepositoryPath, 'remote', 'get-url', 'origin') -CaptureOutput) | Select-Object -First 1).Trim()
        $identity = Get-GitRemoteIdentity $origin
        $head = Get-RepositoryHead $RepositoryPath
        $clean = Test-RepositoryClean $RepositoryPath
        if ($AllowUnrelatedLocalChanges) {
            if (-not (Test-RepositoryClean -RepositoryPath $RepositoryPath -Pathspecs $ProtectedPathspecs)) {
                $errors.Add("Protected Agent Context installation inputs have local changes: $RepositoryPath") | Out-Null
            }
        }
        elseif (-not $clean) {
            $errors.Add("Repository working tree is not clean: $RepositoryPath") | Out-Null
        }
        $manifestPath = Join-Path $RepositoryPath '.agents\manifest.yaml'
        $manifestHash = Get-FileSha256 $manifestPath
        $entries = @(Get-ManifestSkillEntries -ManifestPath $manifestPath -RepositoryPath $RepositoryPath -RequireSources)
        foreach ($entry in $entries) {
            $entry.TreeSha256 = (Get-TreeDigest -Root $entry.SourcePath -ExcludeName $script:ManagedMarkerName).Sha256
        }
        $globalScopes = Get-GlobalSkillScopes $RepositoryPath
        $sharedEntries = @(Get-SelectedSharedSkills -Entries $entries -GlobalScopes $globalScopes)
    }
    catch {
        $errors.Add($_.Exception.Message) | Out-Null
    }

    $state = $null
    $statePath = Join-Path $AgentsPath 'agent-context.setup-state.json'
    try {
        $state = Read-SetupState -StatePath $statePath -ExpectedRepositoryIdentity $identity
        if ($null -eq $state) {
            $errors.Add("Setup state is missing: $statePath") | Out-Null
        }
        else {
            if (($null -ne $identity) -and (-not [string]::Equals(
                [string](Get-ObjectProperty $state 'repositoryIdentity' ''),
                $identity,
                [System.StringComparison]::OrdinalIgnoreCase
            ))) {
                $errors.Add('Setup state repository identity does not match the current checkout origin.') | Out-Null
            }
            if (-not [string]::Equals(
                (Resolve-NormalizedPath ([string](Get-ObjectProperty $state 'repositoryPath' $RepositoryPath))),
                $RepositoryPath,
                [System.StringComparison]::OrdinalIgnoreCase
            )) {
                $errors.Add('Setup state repository path does not match the current checkout path.') | Out-Null
            }
            if (($null -ne $head) -and ([string](Get-ObjectProperty $state 'head' '') -ne $head)) {
                $errors.Add('Setup state repository commit does not match the current checkout.') | Out-Null
            }
            if (($null -ne $manifestHash) -and ([string](Get-ObjectProperty $state 'manifestSha256' '') -ne $manifestHash)) {
                $errors.Add('Setup state manifest digest does not match the current repository manifest.') | Out-Null
            }
        }
    }
    catch {
        $errors.Add($_.Exception.Message) | Out-Null
    }

    $installedCount = 0
    if ($entries.Count -gt 0) {
        foreach ($entry in $sharedEntries) {
            $entryError = Test-SurfaceEntry -Entry $entry -Root (Join-Path $AgentsPath 'skills') -RepositoryIdentity $identity
            if ($null -eq $entryError) {
                $installedCount++
            }
            else {
                $errors.Add($entryError) | Out-Null
            }
        }
        $installedManifest = Join-Path $AgentsPath 'agent-context.manifest.yaml'
        if (-not (Test-Path -LiteralPath $installedManifest -PathType Leaf)) {
            $errors.Add("Installed manifest is missing: $installedManifest") | Out-Null
        }
        elseif ((Get-FileSha256 $installedManifest) -ne $manifestHash) {
            $errors.Add('Installed manifest does not match the current repository manifest.') | Out-Null
        }
        foreach ($extra in @(Get-ExtraManagedSurfaceEntries `
            -Root (Join-Path $AgentsPath 'skills') `
            -Entries $sharedEntries `
            -RepositoryIdentity $identity `
            -RepositorySkillsRoot (Join-Path $RepositoryPath '.agents\skills'))) {
            $errors.Add("Obsolete installer-managed shared skill remains installed: $extra") | Out-Null
        }
    }

    $claudeNativeCount = 0
    $repositorySurfaceResults = @()
    $claudeSkillEffortEnabled = $false
    $claudeNativeRoot = Join-Path $ClaudeHome 'skills'
    $claudeNative = Get-ObjectProperty $state 'claudeNativeSkills' $null
    if (($null -ne $claudeNative) -and [bool](Get-ObjectProperty $claudeNative 'enabled' $false)) {
        $nativeRoot = [string](Get-ObjectProperty $claudeNative 'root' '')
        if ([string]::IsNullOrWhiteSpace($nativeRoot)) {
            $errors.Add('Claude native skill state has no root path.') | Out-Null
        }
        else {
            $claudeNativeRoot = Resolve-NormalizedPath $nativeRoot
            $claudeSkillEffortEnabled = [bool](Get-ObjectProperty $claudeNative 'skillEffort' $false)
            $nativeEntries = @($entries)
            $placement = $null
            try {
                $nativeEntries = @(Get-ClaudeNativeSkillEntries -Entries $entries -RepositoryPath $RepositoryPath -Enabled $claudeSkillEffortEnabled)
                $scopedRepositories = @{}
                foreach ($entry in $entries) {
                    $owner = Get-RepositoryScopedSkillOwner $entry
                    if ($null -ne $owner) { $scopedRepositories[$owner] = $true }
                }
                $repositoryCheckouts = @(Resolve-ClaudeRepositoryCheckouts `
                    -Paths @(ConvertTo-ClaudeRepositoryCheckoutList @(Get-ObjectProperty (Get-ObjectProperty $state 'claudeRepositorySkills' $null) 'checkouts' @())) `
                    -RepositoryPath $RepositoryPath `
                    -ManagedRoots @{ AgentsPath = $AgentsPath; ClaudeHome = $ClaudeHome } `
                    -ScopedRepositories $scopedRepositories `
                    -Warnings $warnings)
                $placement = Get-ClaudeSkillPlacement -Entries $nativeEntries -Checkouts $repositoryCheckouts -RepositoryIdentity $identity -GlobalScopes $globalScopes -Warnings $warnings
                foreach ($hidden in @(Get-ClaudeHiddenSkillWarnings -Checkouts $repositoryCheckouts -RepositoryPath $RepositoryPath)) { $warnings.Add($hidden) | Out-Null }
                if ((Get-AdapterMap $state).ContainsKey('Codex')) {
                    $sharedMode = [string](Get-ObjectProperty (Get-ObjectProperty $state 'sharedSkills' $null) 'mode' '')
                    foreach ($mirrored in @(Get-SharedMirrorSkillWarnings -Entries $sharedEntries -Checkouts $repositoryCheckouts -Mode $sharedMode)) { $warnings.Add($mirrored) | Out-Null }
                }
                $nativeEntries = @($placement.NativeEntries)
            }
            catch {
                $errors.Add("Claude native discovery: $($_.Exception.Message)") | Out-Null
            }
            foreach ($surface in @(Get-ObjectProperty $placement 'Surfaces' @())) {
                $surfaceEntries = @($surface.Entries)
                if ($surfaceEntries.Count -eq 0) {
                    continue
                }
                $surfaceCount = 0
                foreach ($entry in $surfaceEntries) {
                    $entryError = Test-SurfaceEntry -Entry $entry -Root $surface.Checkout.Root -RepositoryIdentity $identity
                    if ($null -eq $entryError) {
                        $surfaceCount++
                    }
                    else {
                        $errors.Add("Claude repository skills in '$($surface.Checkout.Path)': $entryError") | Out-Null
                    }
                }
                foreach ($extra in @(Get-ExtraManagedSurfaceEntries `
                    -Root $surface.Checkout.Root `
                    -Entries $surfaceEntries `
                    -RepositoryIdentity $identity `
                    -RepositorySkillsRoot (Join-Path $RepositoryPath '.agents\skills'))) {
                    $errors.Add("Obsolete installer-managed Claude repository skill remains installed in '$($surface.Checkout.Path)': $extra") | Out-Null
                }
                foreach ($name in @(Get-MissingClaudeRepositoryExcludeNames -Path $surface.Checkout.ExcludePath -Names @($surfaceEntries | ForEach-Object { [string]$_.Name }))) {
                    $errors.Add("Claude repository skill '$name' is not excluded from Git in '$($surface.Checkout.ExcludePath)'.") | Out-Null
                }
                $repositorySurfaceResults += [PSCustomObject][ordered]@{
                    id = 'claude-repository'
                    root = $surface.Checkout.Root
                    checkoutPath = $surface.Checkout.Path
                    repositoryName = $surface.Checkout.RepositoryName
                    installedSkillCount = $surfaceCount
                }
            }
            foreach ($entry in $nativeEntries) {
                $entryError = Test-SurfaceEntry -Entry $entry -Root $nativeRoot -RepositoryIdentity $identity
                if ($null -eq $entryError) {
                    $claudeNativeCount++
                }
                else {
                    $errors.Add("Claude native discovery: $entryError") | Out-Null
                }
            }
            foreach ($extra in @(Get-ExtraManagedSurfaceEntries `
                -Root $nativeRoot `
                -Entries $nativeEntries `
                -RepositoryIdentity $identity `
                -RepositorySkillsRoot (Join-Path $RepositoryPath '.agents\skills'))) {
                $errors.Add("Obsolete installer-managed Claude native skill remains installed: $extra") | Out-Null
            }
        }
    }
    elseif ($null -ne $claudeNative) {
        $disabledRoot = [string](Get-ObjectProperty $claudeNative 'root' $claudeNativeRoot)
        if (-not [string]::IsNullOrWhiteSpace($disabledRoot)) {
            $claudeNativeRoot = Resolve-NormalizedPath $disabledRoot
            foreach ($extra in @(Get-ExtraManagedSurfaceEntries `
                -Root $claudeNativeRoot `
                -Entries @() `
                -RepositoryIdentity $identity `
                -RepositorySkillsRoot (Join-Path $RepositoryPath '.agents\skills'))) {
                $errors.Add("Disabled Claude native discovery still contains an installer-managed skill: $extra") | Out-Null
            }
        }
    }

    $pushGate = 'unknown'
    try {
        $gateState = Get-PushGateState -RepositoryPath $RepositoryPath
        $pushGate = $gateState.Status
        if ($pushGate -eq 'overridden') {
            $warnings.Add("core.hooksPath is '$($gateState.Current)', so the Agent Context pre-push approval gate is not active.") | Out-Null
        }
        elseif ($pushGate -eq 'unset') {
            $warnings.Add('The Agent Context pre-push approval gate is not enabled; rerun setup to set core.hooksPath.') | Out-Null
        }
    }
    catch {
        $warnings.Add("The pre-push approval gate state could not be read: $($_.Exception.Message)") | Out-Null
    }

    $fsmonitorWarning = Get-FsmonitorWarning -Version (Get-GitVersion)
    if ($null -ne $fsmonitorWarning) {
        $warnings.Add($fsmonitorWarning) | Out-Null
    }

    $requiredWarning = Get-RequiredEnvironmentWarning -RepositoryPath $RepositoryPath
    if ($null -ne $requiredWarning) {
        $warnings.Add($requiredWarning) | Out-Null
    }

    # The gate protects ssh.github.com only as ssh://[git@]ssh.github.com:443/..., so no other form of it warns.
    if (($identity -in @('github.com/wbld4a/agent-context', 'github.com/wbl-org/agent-context')) -or
        (($identity -in @('ssh.github.com/wbld4a/agent-context', 'ssh.github.com/wbl-org/agent-context')) -and ($origin -match '^(?i)ssh://(git@)?ssh\.github\.com:443/'))) {
        $signingWarning = Get-MainSigningWarning -RepositoryPath $RepositoryPath
        if ($null -ne $signingWarning) {
            $warnings.Add($signingWarning) | Out-Null
        }
    }

    $claudeSessionSync = Get-ObjectProperty $state 'claudeSessionSync' $null
    $claudeSessionSyncEnabled = ($null -ne $claudeSessionSync) -and [bool](Get-ObjectProperty $claudeSessionSync 'enabled' $false)
    if ($claudeSessionSyncEnabled) {
        try {
            $configured = Invoke-GitResult -Arguments @('-C', $RepositoryPath, 'config', '--get', 'agentcontext.allowedSignersFile')
            if ($configured.ExitCode -notin @(0, 1)) {
                $warnings.Add('The Agent Context allowed-signers configuration could not be read.') | Out-Null
            }
            elseif (($configured.ExitCode -eq 1) -or (@($configured.Output | Where-Object { -not [string]::IsNullOrWhiteSpace($_) }).Count -eq 0)) {
                $warnings.Add('Claude session sync is enabled without agentcontext.allowedSignersFile; fetched commits can execute without signature verification. Configure an external SSH allowed-signers file (see setup/README.md).') | Out-Null
            }
        }
        catch {
            $warnings.Add("The Agent Context allowed-signers configuration could not be read: $($_.Exception.Message)") | Out-Null
        }
        try {
            $hookDefinition = Get-ClaudeSessionHookDefinition `
                -RepositoryPath $RepositoryPath `
                -SettingsPath ([string](Get-ObjectProperty $claudeSessionSync 'settingsPath' (Join-Path $ClaudeHome 'settings.json'))) `
                -HookArguments @(Get-ObjectProperty $claudeSessionSync 'hookArguments' @())
            $hookStatus = Invoke-ClaudeSessionHookAction -RepositoryPath $RepositoryPath -Definition $hookDefinition -Action 'check'
            if ([string](Get-ObjectProperty $hookStatus 'status' '') -ne 'present') {
                $errors.Add("Claude session sync hook is $([string](Get-ObjectProperty $hookStatus 'status' 'unknown')) in '$($hookDefinition.SettingsPath)'.") | Out-Null
            }
        }
        catch {
            $errors.Add($_.Exception.Message) | Out-Null
        }
    }

    # A run that names its clients only fails on their native config; another
    # client's drift is a warning naming the setup run that applies it.
    $nativeConfigScope = @()
    if ($PSBoundParameters.ContainsKey('NativeConfigClients')) {
        $nativeConfigScope = @($NativeConfigClients)
    }
    elseif ($PSBoundParameters.ContainsKey('Clients')) {
        $nativeConfigScope = @($Clients)
    }
    $nativeConfigEnabled = @{}
    foreach ($nativeConfig in @(
        [PSCustomObject]@{ Client = 'Claude'; StateKey = 'claudeSettingsSync' },
        [PSCustomObject]@{ Client = 'Codex'; StateKey = 'codexConfigSync' }
    )) {
        $nativeEntry = Get-ObjectProperty $state $nativeConfig.StateKey $null
        $isEnabled = ($null -ne $nativeEntry) -and [bool](Get-ObjectProperty $nativeEntry 'enabled' $false)
        $nativeConfigEnabled[$nativeConfig.Client] = $isEnabled
        if (-not $isEnabled) {
            continue
        }
        $nativeUnselected = ($nativeConfigScope.Count -gt 0) -and (-not ($nativeConfigScope -contains $nativeConfig.Client))
        $nativeProblem = $null
        try {
            $recordedTarget = [string](Get-ObjectProperty $nativeEntry 'targetPath' '')
            if ([string]::IsNullOrWhiteSpace($recordedTarget)) {
                throw "$($nativeConfig.Client) native config ownership state has no target path."
            }
            $nativeDefinition = Get-NativeConfigDefinition `
                -Client $nativeConfig.Client `
                -RepositoryPath $RepositoryPath `
                -AgentsPath $AgentsPath `
                -TargetPath (Resolve-NormalizedPath $recordedTarget)
            $nativeStatus = Invoke-NativeConfigAction `
                -RepositoryPath $RepositoryPath `
                -Definition $nativeDefinition `
                -Action 'check' `
                -Owned (Get-ObjectProperty $nativeEntry 'owned' $null)
            if ([string](Get-ObjectProperty $nativeStatus 'status' '') -ne 'present') {
                $extras = @(Get-ObjectProperty $nativeStatus 'profiles' @())
                $namedTargets = @()
                if (-not (Get-ObjectProperty $nativeStatus 'extraProfilesOnly' $false)) {
                    $namedTargets += $nativeDefinition.TargetPath
                }
                $namedTargets += @($extras | ForEach-Object { $_.settings })
                $nativeProblem = "$($nativeDefinition.Label) is $([string](Get-ObjectProperty $nativeStatus 'status' 'unknown')) in '$($namedTargets -join "', '")'."
                foreach ($extra in $extras) {
                    $extraError = [string](Get-ObjectProperty $extra 'error' '')
                    if ($extraError) {
                        $nativeProblem += " $extraError"
                    }
                }
            }
        }
        catch {
            $nativeProblem = $_.Exception.Message
        }
        if ($null -eq $nativeProblem) {
            continue
        }
        if ($nativeUnselected) {
            $warnings.Add("$nativeProblem Rerun setup for $($nativeConfig.Client).") | Out-Null
        }
        else {
            $errors.Add($nativeProblem) | Out-Null
        }
    }

    $clientsToValidate = @()
    if ($PSBoundParameters.ContainsKey('Clients')) {
        if ($Clients.Count -gt 0) {
            $clientsToValidate = Get-CanonicalClients $Clients
        }
    }
    elseif ($null -ne $state) {
        foreach ($client in @('Codex', 'Claude', 'Copilot', 'Antigravity')) {
            $adapterMap = Get-AdapterMap $state
            if ($adapterMap.ContainsKey($client)) {
                $clientsToValidate += $client
            }
        }
    }

    foreach ($client in $clientsToValidate) {
        try {
            $definition = Get-ClientDefinition -Client $client -RepositoryPath $RepositoryPath -AgentsPath $AgentsPath -CodexHome $CodexHome -ClaudeHome $ClaudeHome -CopilotHome $CopilotHome -AntigravityHome $AntigravityHome
            $instructionError = Test-ManagedInstruction $definition
            if ($null -ne $instructionError) {
                $errors.Add($instructionError) | Out-Null
            }
            if ($client -eq 'Antigravity') {
                Invoke-AntigravitySkillsConfig -Action validate -AntigravityHome $AntigravityHome -AgentsPath $AgentsPath
            }
            if ($client -eq 'Codex') {
                $override = Join-Path $CodexHome 'AGENTS.override.md'
                if (Test-Path -LiteralPath $override -PathType Leaf) {
                    $warnings.Add("Codex override takes precedence over the managed AGENTS.md bootstrap: $override") | Out-Null
                }
            }
            # Without the fragment, its skillOverrides do not apply and the skill
            # listing outgrows its budget; an explicit Disable is warned about too.
            if (($client -eq 'Claude') -and (-not $nativeConfigEnabled['Claude'])) {
                $settingsDefinition = Get-NativeConfigDefinition -Client 'Claude' -RepositoryPath $RepositoryPath -AgentsPath $AgentsPath -TargetPath (Join-Path $ClaudeHome 'settings.json')
                if (Test-Path -LiteralPath $settingsDefinition.FragmentPath -PathType Leaf) {
                    $warnings.Add("Claude settings sync is off, so the repository's Claude settings fragment (setup/claude-local/settings.fragment.json) is not applied; rerun setup with -ClaudeSettingsSync Enable.") | Out-Null
                }
            }
            if (($client -eq 'Claude') -and $nativeConfigEnabled['Claude']) {
                $teamDefinition = Get-NativeConfigDefinition -Client 'Claude' -RepositoryPath $RepositoryPath -AgentsPath $AgentsPath -TargetPath (Join-Path $ClaudeHome 'settings.json')
                foreach ($teamWarning in @(Get-ClaudeAgentTeamWarnings -FragmentPath $teamDefinition.FragmentPath)) { $warnings.Add($teamWarning) | Out-Null }
            }
        }
        catch {
            $errors.Add($_.Exception.Message) | Out-Null
        }
    }

    if ($clientsToValidate -contains 'Claude') {
        try {
            $agentCheck = Invoke-ClaudeManagedAgentAction -RepositoryPath $RepositoryPath -ClaudeHome $ClaudeHome -Action 'check'
            foreach ($agentError in @(Get-ObjectProperty $agentCheck 'errors' @() | Where-Object { $_ })) { $errors.Add([string]$agentError) | Out-Null }
        }
        catch {
            $errors.Add($_.Exception.Message) | Out-Null
        }
    }

    # Scheduled tasks are validated with Claude: their prompts must match the
    # definitions; a task waiting for registration is reported, never an error.
    $scheduledTasks = $null
    if ($clientsToValidate -contains 'Claude') {
        $scheduledTasks = [PSCustomObject][ordered]@{ taskCount = 0; pending = @() }
        try {
            $taskCheckouts = @(ConvertTo-ClaudeRepositoryCheckoutList @(Get-ObjectProperty (Get-ObjectProperty $state 'claudeRepositorySkills' $null) 'checkouts' @()))
            $taskCall = Get-ClaudeScheduledTaskCall -RepositoryPath $RepositoryPath -AgentsPath $AgentsPath -ClaudeHome $ClaudeHome -Checkouts $taskCheckouts
            if ($taskCall.InScope) {
                $taskStatus = Invoke-ClaudeScheduledTaskAction -RepositoryPath $RepositoryPath -Call $taskCall -Action 'check'
                foreach ($taskError in @(Get-ObjectProperty $taskStatus 'errors' @() | Where-Object { $_ })) { $errors.Add([string]$taskError) | Out-Null }
                foreach ($taskWarning in @(Get-ObjectProperty $taskStatus 'warnings' @() | Where-Object { $_ })) { $warnings.Add([string]$taskWarning) | Out-Null }
                $scheduledTasks = [PSCustomObject][ordered]@{
                    taskCount = [int](Get-ObjectProperty $taskStatus 'taskCount' 0)
                    pending = @(@(Get-ObjectProperty $taskStatus 'pending' @()) | ForEach-Object { [string](Get-ObjectProperty $_ 'taskId' '') })
                }
            }
        }
        catch {
            $errors.Add($_.Exception.Message) | Out-Null
        }
        foreach ($playwrightWarning in @(Get-NextPlaywrightWarnings -RepositoryPath $RepositoryPath -AgentsPath $AgentsPath -Action 'check')) {
            $warnings.Add($playwrightWarning) | Out-Null
        }
    }

    if (@($clientsToValidate).Count -gt 0) {
        foreach ($toolWarning in @(Get-ShellToolWarnings)) { $warnings.Add($toolWarning) | Out-Null }
    }

    $uiMcpClients = @(@($clientsToValidate) + @($NativeConfigClients) | Where-Object { $_ } | Sort-Object -Unique)
    $uiMcp = Get-AgentContextUiMcpFindings -Clients $uiMcpClients -Path $AgentContextUiPath -Write:$AgentContextUiMcpWrite
    foreach ($uiError in @($uiMcp.Errors)) { $errors.Add($uiError) | Out-Null }
    foreach ($uiWarning in @($uiMcp.Warnings)) { $warnings.Add($uiWarning) | Out-Null }

    $uniqueErrors = @($errors | Sort-Object -Unique)
    $uniqueWarnings = @($warnings | Sort-Object -Unique)
    $status = if (($uniqueErrors.Count -eq 0) -and ($entries.Count -gt 0) -and ($installedCount -eq $sharedEntries.Count)) { 'passed' } else { 'failed' }
    return [PSCustomObject][ordered]@{
        schemaVersion = 1
        status = $status
        repositoryIdentity = $identity
        repositoryPath = $RepositoryPath
        head = $head
        workingTreeClean = $clean
        manifestSha256 = $manifestHash
        manifestSkillCount = $sharedEntries.Count
        installedSkillCount = $installedCount
        claudeSessionSyncEnabled = $claudeSessionSyncEnabled
        claudeSettingsSyncEnabled = [bool]$nativeConfigEnabled['Claude']
        codexConfigSyncEnabled = [bool]$nativeConfigEnabled['Codex']
        claudeSkillEffortEnabled = $claudeSkillEffortEnabled
        claudeScheduledTasks = $scheduledTasks
        pushApprovalGate = $pushGate
        clients = @($clientsToValidate)
        surfaces = @(
            [PSCustomObject][ordered]@{ id = 'shared'; root = (Join-Path $AgentsPath 'skills'); installedSkillCount = $installedCount },
            [PSCustomObject][ordered]@{ id = 'claude-native'; root = $claudeNativeRoot; installedSkillCount = $claudeNativeCount }
        ) + @($repositorySurfaceResults)
        errors = $uniqueErrors
        warnings = $uniqueWarnings
    }
}

function Invoke-AgentContextSetup {
    <#
    .SYNOPSIS
    Runs one setup while holding the skill-sync lock of its installation.
    .DESCRIPTION
    A setup and a session-start skill sync reconcile the same installed skills,
    setup state and Claude settings, so both hold the lock named after AgentsPath.
    The sync calls this function while it holds the lock: a named mutex is
    re-entrant for the thread that owns it. Only the parameters this function
    was given are passed on, so the defaults and the allowed values live in
    Invoke-AgentContextSetupUnlocked alone; AgentsPath, which names the lock,
    keeps the same default here.
    #>
    [CmdletBinding()]
    param(
        [string[]]$Clients,
        [string]$RepositoryUrl,
        [string]$Branch,
        [string]$RepositoryPath,
        [string]$AgentsPath = (Join-Path $HOME '.agents'),
        [string]$CodexHome,
        [string]$ClaudeHome,
        [string]$CopilotHome,
        [string]$AntigravityHome,
        [string]$GitUserName,
        [string]$SkillInstallMode,
        [string]$ClaudeNativeSkills,
        [string]$ClaudeSessionSync,
        [string]$ClaudeSkillEffort,
        [string]$ClaudeSettingsSync,
        [string]$CodexConfigSync,
        [AllowEmptyCollection()][AllowEmptyString()][string[]]$ClaudeRepositoryCheckouts,
        [string]$AgentContextUiPath,
        [switch]$AgentContextUiMcpWrite,
        [switch]$ReplaceExistingSkills,
        [switch]$SkipRepositoryUpdate,
        [switch]$SkipClientInstructions,
        # The session-start sync sets it: its hook time limit leaves no room for an npm download.
        [switch]$SkipNextPlaywrightInstall,
        [switch]$AllowUnrelatedLocalChanges,
        # A session sync holds the lock for seconds; a manual setup waits for it.
        [ValidateRange(0, 3600)][int]$LockTimeoutSeconds = 120
    )

    $mutex = New-Object System.Threading.Mutex($false, (Get-SkillSyncMutexName -AgentsPath $AgentsPath))
    try {
        $acquired = $mutex.WaitOne($LockTimeoutSeconds * 1000)
    }
    catch [System.Threading.AbandonedMutexException] {
        $acquired = $true
    }
    if (-not $acquired) {
        $mutex.Dispose()
        throw "Another Agent Context skill sync or setup is still running for $(Resolve-NormalizedPath $AgentsPath). Wait for it to finish, then run setup again."
    }
    try {
        $null = $PSBoundParameters.Remove('LockTimeoutSeconds')
        return Invoke-AgentContextSetupUnlocked @PSBoundParameters
    }
    finally {
        $mutex.ReleaseMutex()
        $mutex.Dispose()
    }
}

function Invoke-AgentContextSetupUnlocked {
    [CmdletBinding()]
    param(
        [ValidateSet('Codex', 'Claude', 'Copilot', 'Antigravity')][string[]]$Clients,
        [string]$RepositoryUrl = 'https://github.com/wbl-org/agent-context.git',
        [string]$Branch = 'main',
        [string]$RepositoryPath = (Join-Path $HOME 'agent-context'),
        [string]$AgentsPath = (Join-Path $HOME '.agents'),
        [string]$CodexHome = $(if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }),
        [string]$ClaudeHome = (Join-Path $HOME '.claude'),
        [string]$CopilotHome = (Join-Path $HOME '.copilot'),
        [string]$AntigravityHome = (Join-Path (Join-Path $HOME '.gemini') 'config'),
        [string]$GitUserName = 'WBLD4A',
        [ValidateSet('Auto', 'Junction', 'Mirror')][string]$SkillInstallMode = 'Auto',
        [ValidateSet('Unchanged', 'Enable', 'Disable')][string]$ClaudeNativeSkills = 'Unchanged',
        [ValidateSet('Unchanged', 'Enable', 'Disable')][string]$ClaudeSessionSync = 'Unchanged',
        [ValidateSet('Unchanged', 'Enable', 'Disable')][string]$ClaudeSkillEffort = 'Unchanged',
        [ValidateSet('Unchanged', 'Enable', 'Disable')][string]$ClaudeSettingsSync = 'Unchanged',
        [ValidateSet('Unchanged', 'Enable', 'Disable')][string]$CodexConfigSync = 'Unchanged',
        [AllowEmptyCollection()][AllowEmptyString()][string[]]$ClaudeRepositoryCheckouts,
        [string]$AgentContextUiPath,
        [switch]$AgentContextUiMcpWrite,
        [switch]$ReplaceExistingSkills,
        [switch]$SkipRepositoryUpdate,
        [switch]$SkipClientInstructions,
        [switch]$SkipNextPlaywrightInstall,
        [switch]$AllowUnrelatedLocalChanges
    )

    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        throw 'Git is required but was not found in PATH. Install Git for Windows, restart PowerShell, and rerun setup.'
    }
    if (-not $PSBoundParameters.ContainsKey('Clients')) { $Clients = Get-DefaultSetupClients -AgentsPath $AgentsPath }
    $selectedClients = Get-CanonicalClients $Clients
    if (($ClaudeNativeSkills -ne 'Unchanged') -and (-not ($selectedClients -contains 'Claude'))) {
        throw '-ClaudeNativeSkills Enable or Disable requires Claude in -Clients.'
    }
    if (($ClaudeSessionSync -ne 'Unchanged') -and (-not ($selectedClients -contains 'Claude'))) {
        throw '-ClaudeSessionSync Enable or Disable requires Claude in -Clients.'
    }
    if (($ClaudeSkillEffort -ne 'Unchanged') -and (-not ($selectedClients -contains 'Claude'))) {
        throw '-ClaudeSkillEffort Enable or Disable requires Claude in -Clients.'
    }
    if (($ClaudeSettingsSync -ne 'Unchanged') -and (-not ($selectedClients -contains 'Claude'))) {
        throw '-ClaudeSettingsSync Enable or Disable requires Claude in -Clients.'
    }
    if (($CodexConfigSync -ne 'Unchanged') -and (-not ($selectedClients -contains 'Codex'))) {
        throw '-CodexConfigSync Enable or Disable requires Codex in -Clients.'
    }
    $repositoryCheckoutsBound = $PSBoundParameters.ContainsKey('ClaudeRepositoryCheckouts')
    if ($repositoryCheckoutsBound -and (-not ($selectedClients -contains 'Claude'))) {
        throw '-ClaudeRepositoryCheckouts requires Claude in -Clients.'
    }
    $fragmentClients = if ($SkipClientInstructions) { @() } else { @($selectedClients) }

    $RepositoryPath = Resolve-NormalizedPath $RepositoryPath
    $AgentsPath = Resolve-NormalizedPath $AgentsPath
    $CodexHome = Resolve-NormalizedPath $CodexHome
    $ClaudeHome = Resolve-NormalizedPath $ClaudeHome
    $CopilotHome = Resolve-NormalizedPath $CopilotHome
    $AntigravityHome = Resolve-NormalizedPath $AntigravityHome
    $configFragmentClients = @(Get-NativeConfigFragmentClients `
        -StatePath (Join-Path $AgentsPath 'agent-context.setup-state.json') `
        -SelectedClients $selectedClients `
        -ClaudeSettingsSync $ClaudeSettingsSync `
        -CodexConfigSync $CodexConfigSync)
    $protectedPathspecs = Get-ProtectedSourcePathspecs -FragmentClients $fragmentClients -ConfigFragmentClients $configFragmentClients
    $managedRoots = @{ AgentsPath = $AgentsPath }
    if ($selectedClients -contains 'Codex') { $managedRoots['CodexHome'] = $CodexHome }
    if ($selectedClients -contains 'Claude') { $managedRoots['ClaudeHome'] = $ClaudeHome }
    if ($selectedClients -contains 'Copilot') { $managedRoots['CopilotHome'] = $CopilotHome }
    if ($selectedClients -contains 'Antigravity') { $managedRoots['AntigravityHome'] = $AntigravityHome }
    Assert-NonOverlappingRoots -RepositoryPath $RepositoryPath -ManagedRoots $managedRoots
    foreach ($name in @($managedRoots.Keys)) {
        Assert-NoReparsePathComponents -Path ([string]$managedRoots[$name]) -Label "Managed root '$name'"
    }

    $repository = Initialize-Repository -Path $RepositoryPath -Url $RepositoryUrl -Branch $Branch -GitUserName $GitUserName -SkipUpdate:$SkipRepositoryUpdate -AllowUnrelatedLocalChanges:$AllowUnrelatedLocalChanges -ProtectedPathspecs $protectedPathspecs
    if (-not [string]::Equals($repository.Identity, (Get-GitRemoteIdentity $RepositoryUrl), [System.StringComparison]::OrdinalIgnoreCase)) {
        throw 'Prepared repository identity changed unexpectedly.'
    }
    Assert-NoIgnoredManagedSourceFiles -RepositoryPath $RepositoryPath
    $managedDestinations = @($AgentsPath, (Join-Path $AgentsPath 'skills'))
    if ($selectedClients -contains 'Codex') { $managedDestinations += $CodexHome }
    if ($selectedClients -contains 'Claude') {
        $managedDestinations += $ClaudeHome
        $managedDestinations += (Join-Path $ClaudeHome 'skills')
    }
    if ($selectedClients -contains 'Copilot') { $managedDestinations += $CopilotHome }
    if ($selectedClients -contains 'Antigravity') { $managedDestinations += $AntigravityHome }
    foreach ($destination in $managedDestinations) {
        Assert-SafeManagedRoot -Path $destination -RepositoryPath $RepositoryPath
    }

    $manifestPath = Join-Path $RepositoryPath '.agents\manifest.yaml'
    $entries = @(Get-ManifestSkillEntries -ManifestPath $manifestPath -RepositoryPath $RepositoryPath -RequireSources)
    foreach ($entry in $entries) {
        $entry.TreeSha256 = (Get-TreeDigest -Root $entry.SourcePath -ExcludeName $script:ManagedMarkerName).Sha256
    }
    $globalScopes = Get-GlobalSkillScopes $RepositoryPath
    $sharedEntries = @(Get-SelectedSharedSkills -Entries $entries -GlobalScopes $globalScopes)
    $manifestHash = Get-FileSha256 $manifestPath
    $repositorySkillsRoot = Resolve-NormalizedPath (Join-Path $RepositoryPath '.agents\skills')

    $statePath = Join-Path $AgentsPath 'agent-context.setup-state.json'
    $previousState = Read-SetupState -StatePath $statePath -ExpectedRepositoryIdentity $repository.Identity
    # Route effort projection defaults to enabled and persists in setup state, so an
    # Unchanged rerun or the session sync keeps the last explicit choice.
    $previousSkillEffort = Get-ObjectProperty (Get-ObjectProperty $previousState 'claudeNativeSkills' $null) 'skillEffort' $null
    $skillEffortEnabled = if ($ClaudeSkillEffort -ne 'Unchanged') {
        $ClaudeSkillEffort -eq 'Enable'
    }
    elseif ($null -ne $previousSkillEffort) {
        [bool]$previousSkillEffort
    }
    else {
        $true
    }
    # The checkouts that receive repository-scoped skills persist like the toggles:
    # a bound value replaces the list (an empty value clears it).
    $previousRepositorySkills = Get-ObjectProperty $previousState 'claudeRepositorySkills' $null
    $repositoryCheckoutPaths = @(if ($repositoryCheckoutsBound) {
        ConvertTo-ClaudeRepositoryCheckoutList $ClaudeRepositoryCheckouts
    }
    else {
        ConvertTo-ClaudeRepositoryCheckoutList @(Get-ObjectProperty $previousRepositorySkills 'checkouts' @())
    })
    $scopedRepositories = @{}
    foreach ($entry in $entries) {
        $owner = Get-RepositoryScopedSkillOwner $entry
        if ($null -ne $owner) { $scopedRepositories[$owner] = $true }
    }
    $placement = $null
    $nativeEntries = @($entries)
    $nativeProjected = $false
    $stateOwnedRoots = @{}
    $stateSharedSurface = Get-ObjectProperty $previousState 'sharedSkills' $null
    if ($null -ne $stateSharedSurface) {
        $stateSharedRoot = [string](Get-ObjectProperty $stateSharedSurface 'root' '')
        if ([string]::IsNullOrWhiteSpace($stateSharedRoot)) {
            throw 'Previous shared skill ownership state has no root path.'
        }
        $stateOwnedRoots['PreviousSharedSkills'] = Resolve-NormalizedPath $stateSharedRoot
    }
    $stateClaudeSurface = Get-ObjectProperty $previousState 'claudeNativeSkills' $null
    if (($null -ne $stateClaudeSurface) -and [bool](Get-ObjectProperty $stateClaudeSurface 'enabled' $false)) {
        $stateClaudeRoot = [string](Get-ObjectProperty $stateClaudeSurface 'root' '')
        if ([string]::IsNullOrWhiteSpace($stateClaudeRoot)) {
            throw 'Previous Claude-native skill ownership state has no root path.'
        }
        $stateOwnedRoots['PreviousClaudeNativeSkills'] = Resolve-NormalizedPath $stateClaudeRoot
    }
    foreach ($name in @($stateOwnedRoots.Keys)) {
        $stateRoot = [string]$stateOwnedRoots[$name]
        Assert-SafeManagedRoot -Path $stateRoot -RepositoryPath $RepositoryPath
        foreach ($activeName in @($managedRoots.Keys)) {
            if (($name -eq 'PreviousSharedSkills') -and ($activeName -eq 'AgentsPath') -and
                (Test-PathWithin -Path $stateRoot -Parent $AgentsPath)) {
                continue
            }
            if (($name -eq 'PreviousClaudeNativeSkills') -and ($activeName -eq 'ClaudeHome') -and
                (Test-PathWithin -Path $stateRoot -Parent $ClaudeHome)) {
                continue
            }
            $activeRoot = [string]$managedRoots[$activeName]
            if (Test-PathsOverlap -Left $stateRoot -Right $activeRoot) {
                throw "State-owned root '$name' overlaps unrelated active managed root '$activeName': '$stateRoot' and '$activeRoot'."
            }
        }
    }
    $stateNames = @($stateOwnedRoots.Keys | Sort-Object)
    $stateRootsOverlap = if ($stateNames.Count -eq 2) {
        Test-PathsOverlap `
            -Left ([string]$stateOwnedRoots[$stateNames[0]]) `
            -Right ([string]$stateOwnedRoots[$stateNames[1]])
    }
    else {
        $false
    }
    if ($stateRootsOverlap) {
        throw "State-owned roots '$($stateNames[0])' and '$($stateNames[1])' overlap."
    }
    $legacyEntries = @()
    $setupWarnings = New-Object 'System.Collections.Generic.List[string]'
    foreach ($warning in @($repository.Warnings)) { $setupWarnings.Add($warning) | Out-Null }
    $installedManifestNeedsBackup = $false
    $installedManifestBackupReason = $null
    $installedManifestPath = Join-Path $AgentsPath 'agent-context.manifest.yaml'
    $installedManifestItem = Get-PathItem $installedManifestPath
    if ($null -ne $installedManifestItem) {
        if ($installedManifestItem.PSIsContainer -or
            (($installedManifestItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)) {
            if (-not $ReplaceExistingSkills) {
                throw "Installed manifest path is not a regular file: $installedManifestPath. Rerun with -ReplaceExistingSkills to back it up before replacement."
            }
            $installedManifestNeedsBackup = $true
            $installedManifestBackupReason = 'Untrusted installed manifest entry'
        }
        else {
        try {
            $legacyEntries = @(Get-ManifestSkillEntries -ManifestPath $installedManifestPath -RepositoryPath $RepositoryPath)
        }
        catch {
                if (-not $ReplaceExistingSkills) {
                    throw "Legacy installed manifest is invalid and will not be overwritten: $($_.Exception.Message) Rerun with -ReplaceExistingSkills to back it up before replacement."
                }
                $installedManifestNeedsBackup = $true
                $installedManifestBackupReason = 'Invalid legacy installed manifest'
            }
        }
    }

    # Complete all deterministic conflict and adapter checks before changing any
    # managed skill, manifest, state, backup, or native instruction resource.
    $preflightSharedRoot = Resolve-NormalizedPath (Join-Path $AgentsPath 'skills')
    $preflightPreviousShared = Get-ObjectProperty $previousState 'sharedSkills' $null
    $preflightSharedForTarget = $preflightPreviousShared
    if ($null -ne $preflightPreviousShared) {
        $preflightPreviousSharedRoot = Resolve-NormalizedPath ([string](Get-ObjectProperty $preflightPreviousShared 'root' ''))
        if (-not [string]::Equals(
            $preflightPreviousSharedRoot,
            $preflightSharedRoot,
            [System.StringComparison]::OrdinalIgnoreCase
        )) {
            if (Test-PathsOverlap -Left $preflightPreviousSharedRoot -Right $preflightSharedRoot) {
                throw "Previous and requested shared skill roots overlap: '$preflightPreviousSharedRoot' and '$preflightSharedRoot'."
            }
            if ($null -ne (Get-PathItem $preflightPreviousSharedRoot)) {
                Assert-SkillSurfacePreflight -Entries @() -Root $preflightPreviousSharedRoot -RequestedMode 'Mirror' -PreviousSurface $preflightPreviousShared -LegacyEntries @() -RepositoryIdentity $repository.Identity
            }
            $preflightSharedForTarget = $null
        }
    }
    Assert-SkillSurfacePreflight -Entries $sharedEntries -Root $preflightSharedRoot -RequestedMode $SkillInstallMode -PreviousSurface $preflightSharedForTarget -LegacyEntries $legacyEntries -RepositoryIdentity $repository.Identity -ReplaceExisting:$ReplaceExistingSkills

    $preflightPreviousClaude = Get-ObjectProperty $previousState 'claudeNativeSkills' $null
    $preflightRequestedClaudeRoot = Resolve-NormalizedPath (Join-Path $ClaudeHome 'skills')
    $preflightWasClaudeEnabled = ($null -ne $preflightPreviousClaude) -and [bool](Get-ObjectProperty $preflightPreviousClaude 'enabled' $false)
    $preflightPreviousClaudeRoot = if ($preflightWasClaudeEnabled) {
        Resolve-NormalizedPath ([string](Get-ObjectProperty $preflightPreviousClaude 'root' ''))
    }
    else {
        $null
    }
    $preflightClaudeSelected = $selectedClients -contains 'Claude'
    $preflightDisableClaude = $preflightClaudeSelected -and ($ClaudeNativeSkills -eq 'Disable')
    $preflightEnableClaude = $preflightClaudeSelected -and (($ClaudeNativeSkills -eq 'Enable') -or
        (($ClaudeNativeSkills -eq 'Unchanged') -and $preflightWasClaudeEnabled))
    if ($preflightDisableClaude) {
        if ($preflightWasClaudeEnabled -and ($null -ne (Get-PathItem $preflightPreviousClaudeRoot))) {
            Assert-SkillSurfacePreflight -Entries @() -Root $preflightPreviousClaudeRoot -RequestedMode 'Mirror' -PreviousSurface $preflightPreviousClaude -LegacyEntries @() -RepositoryIdentity $repository.Identity
        }
        if (((-not $preflightWasClaudeEnabled) -or (-not [string]::Equals(
            $preflightPreviousClaudeRoot,
            $preflightRequestedClaudeRoot,
            [System.StringComparison]::OrdinalIgnoreCase
        ))) -and ($null -ne (Get-PathItem $preflightRequestedClaudeRoot))) {
            Assert-SkillSurfacePreflight -Entries @() -Root $preflightRequestedClaudeRoot -RequestedMode 'Mirror' -PreviousSurface $null -LegacyEntries @() -RepositoryIdentity $repository.Identity
        }
    }
    elseif ($preflightWasClaudeEnabled -or $preflightEnableClaude) {
        $preflightTargetClaudeRoot = if ($preflightWasClaudeEnabled -and (-not $preflightClaudeSelected)) {
            $preflightPreviousClaudeRoot
        }
        else {
            $preflightRequestedClaudeRoot
        }
        $preflightClaudeForTarget = if ($preflightWasClaudeEnabled) { $preflightPreviousClaude } else { $null }
        if ($preflightWasClaudeEnabled -and (-not [string]::Equals(
            $preflightPreviousClaudeRoot,
            $preflightTargetClaudeRoot,
            [System.StringComparison]::OrdinalIgnoreCase
        ))) {
            if (Test-PathsOverlap -Left $preflightPreviousClaudeRoot -Right $preflightTargetClaudeRoot) {
                throw "Previous and requested Claude-native skill roots overlap: '$preflightPreviousClaudeRoot' and '$preflightTargetClaudeRoot'."
            }
            if ($null -ne (Get-PathItem $preflightPreviousClaudeRoot)) {
                Assert-SkillSurfacePreflight -Entries @() -Root $preflightPreviousClaudeRoot -RequestedMode 'Mirror' -PreviousSurface $preflightPreviousClaude -LegacyEntries @() -RepositoryIdentity $repository.Identity
            }
            $preflightClaudeForTarget = $null
        }
        # Projection errors surface here, before any managed surface changes.
        $nativeEntries = @(Get-ClaudeNativeSkillEntries -Entries $entries -RepositoryPath $RepositoryPath -Enabled $skillEffortEnabled)
        $repositoryCheckouts = @(Resolve-ClaudeRepositoryCheckouts `
            -Paths @($repositoryCheckoutPaths) `
            -RepositoryPath $RepositoryPath `
            -ManagedRoots $managedRoots `
            -ScopedRepositories $scopedRepositories `
            -Warnings $setupWarnings)
        $placement = Get-ClaudeSkillPlacement -Entries $nativeEntries -Checkouts $repositoryCheckouts -RepositoryIdentity $repository.Identity -GlobalScopes $globalScopes -Warnings $setupWarnings
        foreach ($hidden in @(Get-ClaudeHiddenSkillWarnings -Checkouts $repositoryCheckouts -RepositoryPath $RepositoryPath)) { $setupWarnings.Add($hidden) | Out-Null }
        $nativeEntries = @($placement.NativeEntries)
        $preflightRepositorySurfaces = Get-PreviousClaudeRepositorySurfaceMap $previousRepositorySkills
        foreach ($surface in @($placement.Surfaces | Where-Object { @($_.Entries).Count -gt 0 })) {
            $key = $surface.Checkout.Root.ToLowerInvariant()
            $previousSurface = if ($preflightRepositorySurfaces.ContainsKey($key)) { $preflightRepositorySurfaces[$key] } else { $null }
            Assert-SkillSurfacePreflight -Entries @($surface.Entries) -Root $surface.Checkout.Root -RequestedMode 'Mirror' -PreviousSurface $previousSurface -LegacyEntries @() -RepositoryIdentity $repository.Identity
        }
        $nativeProjected = @($nativeEntries | Where-Object { $null -ne (Get-ObjectProperty $_ 'SkillText' $null) }).Count -gt 0
        $preflightNativeMode = if ($nativeProjected) { 'Mirror' } elseif ($preflightClaudeSelected) { $SkillInstallMode } else { 'Auto' }
        Assert-SkillSurfacePreflight -Entries $nativeEntries -Root $preflightTargetClaudeRoot -RequestedMode $preflightNativeMode -PreviousSurface $preflightClaudeForTarget -LegacyEntries @() -RepositoryIdentity $repository.Identity -ReplaceExisting:$ReplaceExistingSkills
    }

    if (-not $SkipClientInstructions) {
        foreach ($client in $selectedClients) {
            $definition = Get-ClientDefinition -Client $client -RepositoryPath $RepositoryPath -AgentsPath $AgentsPath -CodexHome $CodexHome -ClaudeHome $ClaudeHome -CopilotHome $CopilotHome -AntigravityHome $AntigravityHome
            Install-ManagedInstruction -Definition $definition -PreflightOnly | Out-Null
            if ($client -eq 'Antigravity') {
                Invoke-AntigravitySkillsConfig -Action preflight -AntigravityHome $AntigravityHome -AgentsPath $AgentsPath
            }
        }
    }

    # The session hook follows the native-skill pattern: explicit Enable/Disable
    # needs Claude selected, and an enabled hook is kept current by every later run.
    $previousSessionSync = Get-ObjectProperty $previousState 'claudeSessionSync' $null
    $wasSessionSyncEnabled = ($null -ne $previousSessionSync) -and [bool](Get-ObjectProperty $previousSessionSync 'enabled' $false)
    $previousSessionSettings = if ($wasSessionSyncEnabled) {
        [string](Get-ObjectProperty $previousSessionSync 'settingsPath' '')
    }
    else {
        ''
    }
    $sessionSettingsPath = if ($wasSessionSyncEnabled -and (-not ($selectedClients -contains 'Claude')) -and
        (-not [string]::IsNullOrWhiteSpace($previousSessionSettings))) {
        Resolve-NormalizedPath $previousSessionSettings
    }
    else {
        Resolve-NormalizedPath (Join-Path $ClaudeHome 'settings.json')
    }
    $sessionAction = if (($selectedClients -contains 'Claude') -and ($ClaudeSessionSync -eq 'Disable')) {
        'remove'
    }
    elseif ((($selectedClients -contains 'Claude') -and ($ClaudeSessionSync -eq 'Enable')) -or $wasSessionSyncEnabled) {
        'install'
    }
    else {
        $null
    }
    $sessionHookArguments = Get-ClaudeSessionHookArguments -RepositoryUrl $RepositoryUrl -Branch $Branch -AgentsPath $AgentsPath -ClaudeHome (Split-Path -Parent $sessionSettingsPath)
    $sessionDefinition = Get-ClaudeSessionHookDefinition -RepositoryPath $RepositoryPath -SettingsPath $sessionSettingsPath -HookArguments $sessionHookArguments
    $previousSessionDefinition = $null
    if ($wasSessionSyncEnabled -and (-not [string]::IsNullOrWhiteSpace($previousSessionSettings)) -and
        (-not [string]::Equals((Resolve-NormalizedPath $previousSessionSettings), $sessionSettingsPath, [System.StringComparison]::OrdinalIgnoreCase))) {
        $previousSessionDefinition = Get-ClaudeSessionHookDefinition -RepositoryPath $RepositoryPath -SettingsPath (Resolve-NormalizedPath $previousSessionSettings)
    }
    if ($null -ne $sessionAction) {
        Invoke-ClaudeSessionHookAction -RepositoryPath $RepositoryPath -Definition $sessionDefinition -Action 'check' | Out-Null
        if ($null -ne $previousSessionDefinition) {
            Invoke-ClaudeSessionHookAction -RepositoryPath $RepositoryPath -Definition $previousSessionDefinition -Action 'check' | Out-Null
        }
    }

    # Native-config fragments follow the same pattern; their read-only check runs
    # before any managed surface changes.
    $claudeSettingsPlan = Get-NativeConfigPlan `
        -Client 'Claude' `
        -PreviousEntry (Get-ObjectProperty $previousState 'claudeSettingsSync' $null) `
        -Requested $ClaudeSettingsSync `
        -ClientSelected ($selectedClients -contains 'Claude') `
        -TargetPath (Resolve-NormalizedPath (Join-Path $ClaudeHome 'settings.json')) `
        -RepositoryPath $RepositoryPath `
        -AgentsPath $AgentsPath
    $codexConfigPlan = Get-NativeConfigPlan `
        -Client 'Codex' `
        -PreviousEntry (Get-ObjectProperty $previousState 'codexConfigSync' $null) `
        -Requested $CodexConfigSync `
        -ClientSelected ($selectedClients -contains 'Codex') `
        -TargetPath (Resolve-NormalizedPath (Join-Path $CodexHome 'config.toml')) `
        -RepositoryPath $RepositoryPath `
        -AgentsPath $AgentsPath
    Assert-NativeConfigPlan -RepositoryPath $RepositoryPath -Plan $claudeSettingsPlan
    Assert-NativeConfigPlan -RepositoryPath $RepositoryPath -Plan $codexConfigPlan
    # Scheduled task definitions are checked with the other inputs, before any
    # managed surface changes; only Claude reads them.
    $scheduledTaskCall = $null
    if ($selectedClients -contains 'Claude') {
        # A conflicting or locally edited managed agent stops setup before any surface changes.
        $agentPreflight = Invoke-ClaudeManagedAgentAction -RepositoryPath $RepositoryPath -ClaudeHome $ClaudeHome -Action 'preflight'
        $agentErrors = @(Get-ObjectProperty $agentPreflight 'errors' @() | Where-Object { $_ })
        if ($agentErrors.Count -gt 0) {
            throw "Claude managed agents are invalid:`n - $($agentErrors -join "`n - ")"
        }
        $scheduledTaskCall = Get-ClaudeScheduledTaskCall -RepositoryPath $RepositoryPath -AgentsPath $AgentsPath -ClaudeHome $ClaudeHome -Checkouts @($repositoryCheckoutPaths)
        if ($scheduledTaskCall.InScope) {
            $taskPreflight = Invoke-ClaudeScheduledTaskAction -RepositoryPath $RepositoryPath -Call $scheduledTaskCall -Action 'preflight'
            $taskErrors = @(Get-ObjectProperty $taskPreflight 'errors' @() | Where-Object { $_ })
            if ($taskErrors.Count -gt 0) {
                throw "Scheduled task definitions are invalid:`n - $($taskErrors -join "`n - ")"
            }
        }
    }

    if ($installedManifestNeedsBackup) {
        $backup = Move-ToBackup $installedManifestPath
        $setupWarnings.Add("$installedManifestBackupReason was backed up to '$backup'.") | Out-Null
    }
    New-Item -ItemType Directory -Path $AgentsPath -Force | Out-Null

    $sharedRoot = Resolve-NormalizedPath (Join-Path $AgentsPath 'skills')
    $previousShared = Get-ObjectProperty $previousState 'sharedSkills' $null
    if ($null -ne $previousShared) {
        $previousSharedRoot = [string](Get-ObjectProperty $previousShared 'root' '')
        if ([string]::IsNullOrWhiteSpace($previousSharedRoot)) {
            throw 'Previous shared skill ownership state has no root path.'
        }
        $previousSharedRoot = Resolve-NormalizedPath $previousSharedRoot
        Assert-SafeManagedRoot -Path $previousSharedRoot -RepositoryPath $RepositoryPath
        if (-not [string]::Equals($previousSharedRoot, $sharedRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            if (Test-PathsOverlap -Left $previousSharedRoot -Right $sharedRoot) {
                throw "Previous and requested shared skill roots overlap: '$previousSharedRoot' and '$sharedRoot'."
            }
            if ($null -ne (Get-PathItem $previousSharedRoot)) {
                $cleanup = Install-SkillSurface -Entries @() -Root $previousSharedRoot -RequestedMode 'Mirror' -PreviousSurface $previousShared -LegacyEntries @() -RepositoryIdentity $repository.Identity -RepositorySkillsRoot $repositorySkillsRoot
                foreach ($warning in $cleanup.Warnings) { $setupWarnings.Add($warning) | Out-Null }
            }
            $previousShared = $null
        }
    }
    $sharedResult = Install-SkillSurface -Entries $sharedEntries -Root $sharedRoot -RequestedMode $SkillInstallMode -PreviousSurface $previousShared -LegacyEntries $legacyEntries -RepositoryIdentity $repository.Identity -RepositorySkillsRoot $repositorySkillsRoot -ReplaceExisting:$ReplaceExistingSkills
    foreach ($warning in $sharedResult.Warnings) { $setupWarnings.Add($warning) | Out-Null }

    $previousClaudeNative = Get-ObjectProperty $previousState 'claudeNativeSkills' $null
    $requestedClaudeNativeRoot = Resolve-NormalizedPath (Join-Path $ClaudeHome 'skills')
    $wasEnabled = ($null -ne $previousClaudeNative) -and [bool](Get-ObjectProperty $previousClaudeNative 'enabled' $false)
    $claudeSelected = $selectedClients -contains 'Claude'
    $disableClaudeNative = $claudeSelected -and ($ClaudeNativeSkills -eq 'Disable')
    $enableClaudeNative = $claudeSelected -and (($ClaudeNativeSkills -eq 'Enable') -or
        (($ClaudeNativeSkills -eq 'Unchanged') -and $wasEnabled))
    $previousClaudeNativeRoot = $null
    if ($wasEnabled) {
        $previousClaudeNativeRoot = [string](Get-ObjectProperty $previousClaudeNative 'root' '')
        if ([string]::IsNullOrWhiteSpace($previousClaudeNativeRoot)) {
            throw 'Previous Claude-native skill ownership state has no root path.'
        }
        $previousClaudeNativeRoot = Resolve-NormalizedPath $previousClaudeNativeRoot
        Assert-SafeManagedRoot -Path $previousClaudeNativeRoot -RepositoryPath $RepositoryPath
    }

    if ($disableClaudeNative) {
        if ($wasEnabled -and ($null -ne (Get-PathItem $previousClaudeNativeRoot))) {
            $disableResult = Install-SkillSurface -Entries @() -Root $previousClaudeNativeRoot -RequestedMode 'Mirror' -PreviousSurface $previousClaudeNative -LegacyEntries @() -RepositoryIdentity $repository.Identity -RepositorySkillsRoot $repositorySkillsRoot
            foreach ($warning in $disableResult.Warnings) { $setupWarnings.Add($warning) | Out-Null }
        }
        if (((-not $wasEnabled) -or (-not [string]::Equals(
            $previousClaudeNativeRoot,
            $requestedClaudeNativeRoot,
            [System.StringComparison]::OrdinalIgnoreCase
        ))) -and ($null -ne (Get-PathItem $requestedClaudeNativeRoot))) {
            $requestedDisableResult = Install-SkillSurface -Entries @() -Root $requestedClaudeNativeRoot -RequestedMode 'Mirror' -PreviousSurface $null -LegacyEntries @() -RepositoryIdentity $repository.Identity -RepositorySkillsRoot $repositorySkillsRoot
            foreach ($warning in $requestedDisableResult.Warnings) { $setupWarnings.Add($warning) | Out-Null }
        }
        $claudeNativeState = [PSCustomObject][ordered]@{
            enabled = $false
            root = $requestedClaudeNativeRoot
            mode = $null
            entries = @()
            skillEffort = $skillEffortEnabled
        }
        $repositorySurfaces = @(Install-ClaudeRepositorySurfaces -Surfaces @() -PreviousState $previousRepositorySkills -RepositoryIdentity $repository.Identity -RepositorySkillsRoot $repositorySkillsRoot -Warnings $setupWarnings)
    }
    elseif ($wasEnabled -or $enableClaudeNative) {
        $targetNativeRoot = if ($wasEnabled -and (-not $claudeSelected)) {
            $previousClaudeNativeRoot
        }
        else {
            $requestedClaudeNativeRoot
        }
        $previousForTarget = if ($wasEnabled) { $previousClaudeNative } else { $null }
        if ($wasEnabled -and (-not [string]::Equals(
            $previousClaudeNativeRoot,
            $targetNativeRoot,
            [System.StringComparison]::OrdinalIgnoreCase
        ))) {
            if (Test-PathsOverlap -Left $previousClaudeNativeRoot -Right $targetNativeRoot) {
                throw "Previous and requested Claude-native skill roots overlap: '$previousClaudeNativeRoot' and '$targetNativeRoot'."
            }
            if ($null -ne (Get-PathItem $previousClaudeNativeRoot)) {
                $cleanup = Install-SkillSurface -Entries @() -Root $previousClaudeNativeRoot -RequestedMode 'Mirror' -PreviousSurface $previousClaudeNative -LegacyEntries @() -RepositoryIdentity $repository.Identity -RepositorySkillsRoot $repositorySkillsRoot
                foreach ($warning in $cleanup.Warnings) { $setupWarnings.Add($warning) | Out-Null }
            }
            $previousForTarget = $null
        }
        Assert-SafeManagedRoot -Path $targetNativeRoot -RepositoryPath $RepositoryPath
        $nativeMode = if ($nativeProjected) { 'Mirror' } elseif ($claudeSelected) { $SkillInstallMode } else { 'Auto' }
        if ($nativeProjected -and $claudeSelected -and ($SkillInstallMode -eq 'Junction')) {
            $setupWarnings.Add('Claude-native skills use installer-managed mirrors because route effort levels are projected into them; -SkillInstallMode Junction applies to the shared surface only.') | Out-Null
        }
        $nativeResult = Install-SkillSurface -Entries $nativeEntries -Root $targetNativeRoot -RequestedMode $nativeMode -PreviousSurface $previousForTarget -LegacyEntries @() -RepositoryIdentity $repository.Identity -RepositorySkillsRoot $repositorySkillsRoot -ReplaceExisting:$ReplaceExistingSkills
        foreach ($warning in $nativeResult.Warnings) { $setupWarnings.Add($warning) | Out-Null }
        $claudeNativeState = [PSCustomObject][ordered]@{
            enabled = $true
            root = $nativeResult.Surface.root
            mode = $nativeResult.Surface.mode
            entries = @($nativeResult.Surface.entries)
            skillEffort = $skillEffortEnabled
        }
        $repositorySurfaces = @(Install-ClaudeRepositorySurfaces -Surfaces @($placement.Surfaces) -PreviousState $previousRepositorySkills -RepositoryIdentity $repository.Identity -RepositorySkillsRoot $repositorySkillsRoot -Warnings $setupWarnings)
    }
    else {
        $claudeNativeState = [PSCustomObject][ordered]@{
            enabled = $false
            root = $requestedClaudeNativeRoot
            mode = $null
            entries = @()
            skillEffort = $skillEffortEnabled
        }
        $repositorySurfaces = @(Install-ClaudeRepositorySurfaces -Surfaces @() -PreviousState $previousRepositorySkills -RepositoryIdentity $repository.Identity -RepositorySkillsRoot $repositorySkillsRoot -Warnings $setupWarnings)
    }
    $claudeRepositoryState = [PSCustomObject][ordered]@{
        checkouts = @($repositoryCheckoutPaths)
        surfaces = @($repositorySurfaces)
    }
    if ($repositoryCheckoutsBound -and (@($repositoryCheckoutPaths).Count -gt 0) -and (-not [bool]$claudeNativeState.enabled)) {
        $setupWarnings.Add('Claude repository checkouts were recorded, but they receive skills only while -ClaudeNativeSkills is enabled.') | Out-Null
    }

    $adapterMap = Get-AdapterMap $previousState
    if (-not $SkipClientInstructions) {
        foreach ($client in $selectedClients) {
            $definition = Get-ClientDefinition -Client $client -RepositoryPath $RepositoryPath -AgentsPath $AgentsPath -CodexHome $CodexHome -ClaudeHome $ClaudeHome -CopilotHome $CopilotHome -AntigravityHome $AntigravityHome
            $adapterMap[$client] = Install-ManagedInstruction $definition
            if ($client -eq 'Antigravity') {
                Invoke-AntigravitySkillsConfig -Action install -AntigravityHome $AntigravityHome -AgentsPath $AgentsPath
            }
        }
    }
    $claudeSessionSyncState = [PSCustomObject][ordered]@{
        enabled = $false
        settingsPath = $sessionSettingsPath
        scriptPath = $null
        hookArguments = @()
    }
    if ($null -ne $previousSessionDefinition) {
        $previousHookResult = Invoke-ClaudeSessionHookAction -RepositoryPath $RepositoryPath -Definition $previousSessionDefinition -Action 'remove'
        $previousHookBackup = [string](Get-ObjectProperty $previousHookResult 'backup' '')
        if (-not [string]::IsNullOrWhiteSpace($previousHookBackup)) {
            $setupWarnings.Add("Previous Claude settings were backed up to '$previousHookBackup'.") | Out-Null
        }
    }
    if ($null -ne $sessionAction) {
        $hookResult = Invoke-ClaudeSessionHookAction -RepositoryPath $RepositoryPath -Definition $sessionDefinition -Action $sessionAction
        $hookBackup = [string](Get-ObjectProperty $hookResult 'backup' '')
        if (-not [string]::IsNullOrWhiteSpace($hookBackup)) {
            $setupWarnings.Add("Claude settings were backed up to '$hookBackup'.") | Out-Null
        }
        if ($sessionAction -eq 'install') {
            $claudeSessionSyncState = [PSCustomObject][ordered]@{
                enabled = $true
                settingsPath = $sessionSettingsPath
                scriptPath = $sessionDefinition.ScriptPath
                hookArguments = @($sessionHookArguments)
            }
        }
    }

    $claudeSettingsSyncState = Invoke-NativeConfigPlan -RepositoryPath $RepositoryPath -Plan $claudeSettingsPlan -Warnings $setupWarnings
    $codexConfigSyncState = Invoke-NativeConfigPlan -RepositoryPath $RepositoryPath -Plan $codexConfigPlan -Warnings $setupWarnings
    if ($selectedClients -contains 'Claude') {
        $agentResult = Invoke-ClaudeManagedAgentAction -RepositoryPath $RepositoryPath -ClaudeHome $ClaudeHome -Action 'install'
        $agentErrors = @(Get-ObjectProperty $agentResult 'errors' @() | Where-Object { $_ })
        if ($agentErrors.Count -gt 0) {
            throw "Claude managed agents installation failed:`n - $($agentErrors -join "`n - ")"
        }
    }
    if (($null -ne $scheduledTaskCall) -and $scheduledTaskCall.InScope) {
        $taskResult = Invoke-ClaudeScheduledTaskAction -RepositoryPath $RepositoryPath -Call $scheduledTaskCall -Action 'install'
        $taskErrors = @(Get-ObjectProperty $taskResult 'errors' @() | Where-Object { $_ })
        if ($taskErrors.Count -gt 0) {
            throw "Scheduled task installation failed:`n - $($taskErrors -join "`n - ")"
        }
        foreach ($warning in @(Get-ObjectProperty $taskResult 'warnings' @() | Where-Object { $_ })) {
            $setupWarnings.Add([string]$warning) | Out-Null
        }
    }
    if ($claudeSelected) {
        foreach ($warning in @(Get-NextPlaywrightWarnings -RepositoryPath $RepositoryPath -AgentsPath $AgentsPath -Action 'install' -NoNpm:$SkipNextPlaywrightInstall)) {
            $setupWarnings.Add($warning) | Out-Null
        }
    }

    $adapters = @()
    foreach ($client in @('Codex', 'Claude', 'Copilot', 'Antigravity')) {
        if ($adapterMap.ContainsKey($client)) {
            $adapter = $adapterMap[$client]
            $adapters += [PSCustomObject][ordered]@{
                client = [string](Get-ObjectProperty $adapter 'client' $client)
                path = [string](Get-ObjectProperty $adapter 'path' '')
                fragmentSha256 = [string](Get-ObjectProperty $adapter 'fragmentSha256' '')
            }
        }
    }

    $state = [ordered]@{
        schemaVersion = 1
        repositoryIdentity = $repository.Identity
        repositoryPath = $RepositoryPath
        branch = $Branch
        head = $repository.Head
        manifestSha256 = $manifestHash
        manifestSkillCount = $sharedEntries.Count
        sharedSkills = $sharedResult.Surface
        claudeNativeSkills = $claudeNativeState
        claudeRepositorySkills = $claudeRepositoryState
        claudeSessionSync = $claudeSessionSyncState
        claudeSettingsSync = $claudeSettingsSyncState
        codexConfigSync = $codexConfigSyncState
        adapters = @($adapters)
    }
    $stateContent = ($state | ConvertTo-Json -Depth 12) + "`n"
    Write-Utf8NoBomAtomic -Path $statePath -Content $stateContent | Out-Null
    Write-BytesAtomic -Path $installedManifestPath -Bytes ([System.IO.File]::ReadAllBytes($manifestPath)) | Out-Null

    foreach ($warning in @(Register-AgentContextUiMcpServer -Clients $selectedClients -Path $AgentContextUiPath -Write:$AgentContextUiMcpWrite)) { $setupWarnings.Add($warning) | Out-Null }
    $validationClients = if ($SkipClientInstructions) { @() } else { $selectedClients }
    $validation = Test-AgentContextSetup -RepositoryPath $RepositoryPath -AgentsPath $AgentsPath -CodexHome $CodexHome -ClaudeHome $ClaudeHome -CopilotHome $CopilotHome -AntigravityHome $AntigravityHome -Clients $validationClients -NativeConfigClients $selectedClients -AdditionalWarnings @($setupWarnings) -AllowUnrelatedLocalChanges:$AllowUnrelatedLocalChanges -ProtectedPathspecs $protectedPathspecs -AgentContextUiPath $AgentContextUiPath -AgentContextUiMcpWrite:$AgentContextUiMcpWrite
    if ($validation.status -ne 'passed') {
        throw "Setup verification failed:`n - $($validation.errors -join "`n - ")"
    }
    return $validation
}

function Test-InstalledSurfaceCurrent {
    param([AllowNull()][object]$Surface)

    # Cheap structural check for the sync fast path: with an unchanged commit and
    # manifest, each recorded entry only needs to still resolve to its source.
    $entries = @(Get-ObjectProperty $Surface 'entries' @())
    if ($entries.Count -eq 0) {
        return $false
    }
    # Staging or backups an interrupted run left in the root load as duplicate
    # skills; reconciliation moves them out.
    $root = [string](Get-ObjectProperty $Surface 'root' '')
    if ((-not [string]::IsNullOrWhiteSpace($root)) -and (@(Get-SkillRootLeftovers -Root $root).Count -gt 0)) {
        return $false
    }
    foreach ($entry in $entries) {
        $destination = [string](Get-ObjectProperty $entry 'destinationPath' '')
        $source = [string](Get-ObjectProperty $entry 'sourcePath' '')
        if ([string]::IsNullOrWhiteSpace($destination) -or [string]::IsNullOrWhiteSpace($source)) {
            return $false
        }
        $item = Get-Item -LiteralPath $destination -Force -ErrorAction SilentlyContinue
        $installedSkill = Join-Path $destination 'SKILL.md'
        if (($null -eq $item) -or (-not (Test-Path -LiteralPath $installedSkill -PathType Leaf))) {
            return $false
        }
        if ([string](Get-ObjectProperty $entry 'mode' '') -eq 'Junction') {
            $target = Get-JunctionTarget -Item $item -LinkPath $destination
            if (($null -eq $target) -or (-not [string]::Equals($target, (Resolve-NormalizedPath $source), [System.StringComparison]::OrdinalIgnoreCase))) {
                return $false
            }
        }
        else {
            # A projected Claude-native copy records the hash of its own SKILL.md.
            $expectedSkillSha256 = [string](Get-ObjectProperty $entry 'skillSha256' '')
            if ([string]::IsNullOrWhiteSpace($expectedSkillSha256)) {
                $expectedSkillSha256 = Get-FileSha256 (Join-Path $source 'SKILL.md')
            }
            if (($null -eq (Read-ManagedMarker -Item $item -DirectoryPath $destination)) -or
                ((Get-FileSha256 $installedSkill) -ne $expectedSkillSha256)) {
                return $false
            }
        }
    }
    return $true
}

function Set-SetupStateHead {
    param(
        [Parameter(Mandatory = $true)][string]$StatePath,
        [Parameter(Mandatory = $true)][string]$Head
    )

    $state = Read-SetupState -StatePath $StatePath
    if ($null -eq $state) {
        throw "Setup state is missing: $StatePath"
    }
    $state.head = $Head
    Write-Utf8NoBomAtomic -Path $StatePath -Content (($state | ConvertTo-Json -Depth 12) + "`n") | Out-Null
}

function ConvertTo-UtcDateTime {
    param([AllowNull()][object]$Value)

    if ($Value -is [DateTime]) {
        return $Value.ToUniversalTime()
    }
    $parsed = [DateTime]::MinValue
    if (($Value -is [string]) -and [DateTime]::TryParse(
        $Value,
        [System.Globalization.CultureInfo]::InvariantCulture,
        [System.Globalization.DateTimeStyles]::RoundtripKind,
        [ref]$parsed
    )) {
        return $parsed.ToUniversalTime()
    }
    return $null
}

function Get-SkillSyncMutexName {
    param([Parameter(Mandatory = $true)][string]$AgentsPath)

    # The lock guards one installation's setup state and sync report, so it is named
    # after its AgentsPath (case-insensitively, as Windows paths compare): syncs of
    # the same installation still serialize, while another installation, such as a
    # test fixture, never waits on the user's session sync.
    # The Python lock (`skill_sync_mutex_name` of session_sync.py) derives the same
    # name, so keep the prefix and the key in step with it.
    $key = (Resolve-NormalizedPath $AgentsPath).ToUpperInvariant()
    return 'Local\WBLD4A-AgentContext-SkillSync-' + (Get-StringSha256 $key).Substring(0, 16)
}

function Save-AgentContextSyncReport {
    param(
        [Parameter(Mandatory = $true)]$Report,
        [Parameter(Mandatory = $true)][string]$ReportPath,
        $PreviousReport,
        [switch]$AlwaysReport,
        [scriptblock]$Writer = {
            param($Path, $Content)
            Write-Utf8NoBomAtomic -Path $Path -Content $Content | Out-Null
        }
    )

    $recovered = @()
    $omitted = 0
    if (Get-ObjectProperty $PreviousReport 'notificationPending' $false) {
        $omitted = [int](Get-ObjectProperty $PreviousReport 'recoveredNotificationsOmitted' 0)
        $seen = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::Ordinal)
        $candidates = @(Get-ObjectProperty $PreviousReport 'recoveredNotifications' @()) + @($PreviousReport)
        # Walk newest first so a recurring identity retains its latest payload and position.
        [Array]::Reverse($candidates)
        foreach ($candidate in $candidates) {
            if ($null -eq $candidate) { continue }
            $historical = [ordered]@{}
            foreach ($key in @('generatedAtUtc', 'head', 'status', 'actions', 'warnings', 'errors', 'claudeAi', 'skillsUpload')) {
                if ($key -in @('actions', 'warnings', 'errors')) {
                    $historical[$key] = @(Get-ObjectProperty $candidate $key @())
                }
                else {
                    $historical[$key] = Get-ObjectProperty $candidate $key $null
                }
            }
            $historical.warnings = @($historical.warnings | Where-Object {
                $_ -cnotlike 'The sync report could not be written:*' -and $_ -cnotlike 'The notification report could not be written:*'
            })
            $drift = @(Get-ObjectProperty $historical.claudeAi 'drift' @())
            $packageErrors = @(Get-ObjectProperty $historical.claudeAi 'packageErrors' @())
            # A quiet retry or a repeated persistence failure is not a new notification.
            if (-not ($historical.actions.Count -or $historical.warnings.Count -or $historical.errors.Count -or $drift.Count -or $packageErrors.Count)) { continue }
            $identity = [ordered]@{
                head = $historical.head; status = $historical.status
                actions = $historical.actions; warnings = $historical.warnings; errors = $historical.errors
                drift = $drift; packageErrors = $packageErrors
            } | ConvertTo-Json -Depth 12 -Compress
            if ($seen.Add($identity)) { $recovered += [PSCustomObject]$historical }
        }
        $omitted += [Math]::Max(0, $recovered.Count - 32)
        $recovered = @($recovered | Select-Object -First 32)
        [Array]::Reverse($recovered)
        $Report.notify = $true
    }
    $Report | Add-Member -NotePropertyName recoveredNotifications -NotePropertyValue $recovered
    $Report | Add-Member -NotePropertyName recoveredNotificationsOmitted -NotePropertyValue $omitted
    $prefix = "$ReportPath.notification-"
    $snapshot = "$prefix$([DateTime]::UtcNow.ToString('yyyyMMddHHmmssffffff'))-$([Guid]::NewGuid().ToString('N')).json"
    # Journal undelivered data before attempting the immutable snapshot.
    $Report | Add-Member -NotePropertyName notificationPending -NotePropertyValue ([bool]($Report.notify -or $AlwaysReport))
    $Report | Add-Member -NotePropertyName notificationReportPath -NotePropertyValue $null
    $latestSaved = $false
    try {
        New-Item -ItemType Directory -Path (Split-Path -Parent $ReportPath) -Force | Out-Null
        & $Writer $ReportPath (($Report | ConvertTo-Json -Depth 12) + "`n") | Out-Null
        $latestSaved = $true
    }
    catch {
        $Report.warnings = @($Report.warnings) + @("The sync report could not be written: $($_.Exception.Message)")
        $Report.notify = $true
        $Report.notificationPending = $true
    }
    if (-not $Report.notificationPending) { return $Report }

    $Report.notificationReportPath = $snapshot
    $Report.notificationPending = $false
    try {
        & $Writer $snapshot (($Report | ConvertTo-Json -Depth 12) + "`n") | Out-Null
    }
    catch {
        $Report.warnings = @($Report.warnings) + @("The notification report could not be written: $($_.Exception.Message)")
        $Report.notificationReportPath = $null
        $Report.notificationPending = $true
        $Report.notify = $true
    }
    if ($latestSaved) {
        try {
            & $Writer $ReportPath (($Report | ConvertTo-Json -Depth 12) + "`n") | Out-Null
        }
        catch {
            $Report.warnings = @($Report.warnings) + @("The sync report could not be written: $($_.Exception.Message)")
            $Report.notify = $true
            if ($Report.notificationReportPath) {
                try {
                    & $Writer $snapshot (($Report | ConvertTo-Json -Depth 12) + "`n") | Out-Null
                }
                catch { } # The original snapshot remains valid; the journal will replay.
            }
        }
    }
    if ($Report.notificationReportPath) {
        try {
            $snapshotPattern = '^' + [regex]::Escape([IO.Path]::GetFileName($prefix)) + '[0-9]{20}-[0-9a-f]{32}\.json$'
            Get-ChildItem -LiteralPath (Split-Path -Parent $ReportPath) -File | Where-Object {
                ($_.Name -cmatch $snapshotPattern) -and ($_.FullName -ne $snapshot) -and
                (($_.Attributes -band [IO.FileAttributes]::ReparsePoint) -eq 0)
            } | Sort-Object Name -Descending | Select-Object -Skip 31 | ForEach-Object {
                Remove-Item -LiteralPath $_.FullName -Force
            }
        }
        catch { } # Cleanup must not invalidate the new snapshot.
    }
    return $Report
}

function Invoke-AgentContextSkillSync {
    <#
    .SYNOPSIS
    Keeps the installed Agent Context skill surfaces current for Claude sessions.
    .DESCRIPTION
    Designed for the Claude SessionStart hook: it never throws for sync problems.
    It fast-forwards the checkout when possible (fetch throttled, protected inputs
    must be clean), reconciles the shared and Claude-native surfaces only when the
    commit, manifest, or installed entries changed, installs the versioned
    scheduled tasks, compares the claude.ai copies,
    keeps one archive per skill current in the checkout's .agents\skills-upload
    through a detached packaging run it never waits for (the next sync reports
    its result), and records everything in agent-context.skill-sync-report.json. The returned
    notify flag is true only when the session should be told about the result.
    #>
    [CmdletBinding()]
    param(
        [string]$RepositoryUrl = 'https://github.com/wbl-org/agent-context.git',
        [string]$Branch = 'main',
        [string]$RepositoryPath = (Join-Path $HOME 'agent-context'),
        [string]$AgentsPath = (Join-Path $HOME '.agents'),
        [string]$CodexHome = $(if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }),
        [string]$ClaudeHome = (Join-Path $HOME '.claude'),
        [string]$CopilotHome = (Join-Path $HOME '.copilot'),
        [string]$AntigravityHome = (Join-Path (Join-Path $HOME '.gemini') 'config'),
        [string]$GitUserName = 'WBLD4A',
        [ValidateRange(0, 1440)][int]$FetchIntervalMinutes = 10,
        # A sync that holds the lock is doing this one's work; a session start
        # waits for it only briefly.
        [ValidateRange(0, 600)][int]$LockTimeoutSeconds = 10,
        [switch]$SkipClaudeAiReport,
        [string[]]$ClaudeAiPluginRoots = @(),
        [switch]$SkipSkillsUpload,
        [switch]$AlwaysReport
    )

    $RepositoryPath = Resolve-NormalizedPath $RepositoryPath
    $AgentsPath = Resolve-NormalizedPath $AgentsPath
    $reportPath = Join-Path $AgentsPath 'agent-context.skill-sync-report.json'
    $uploadPath = Join-Path $AgentsPath 'claude-ai-upload'
    $skillsUploadPath = Join-Path (Join-Path $RepositoryPath '.agents') 'skills-upload'
    $actions = New-Object 'System.Collections.Generic.List[string]'
    $warnings = New-Object 'System.Collections.Generic.List[string]'
    $errors = New-Object 'System.Collections.Generic.List[string]'
    $notes = New-Object 'System.Collections.Generic.List[string]'

    $mutex = New-Object System.Threading.Mutex($false, (Get-SkillSyncMutexName -AgentsPath $AgentsPath))
    try {
        $acquired = $mutex.WaitOne($LockTimeoutSeconds * 1000)
    }
    catch [System.Threading.AbandonedMutexException] {
        $acquired = $true
    }
    if (-not $acquired) {
        $mutex.Dispose()
        return [PSCustomObject][ordered]@{
            status = 'skipped'
            notify = $false
            reportPath = $reportPath
            warnings = @('Another Agent Context skill sync or setup is still running.')
        }
    }

    $previousPrompt = $env:GIT_TERMINAL_PROMPT
    $previousGcmInteractive = $env:GCM_INTERACTIVE
    $previousSshCommand = $env:GIT_SSH_COMMAND
    try {
        # A session hook must never block on a credential, passphrase, or host-key prompt.
        $env:GIT_TERMINAL_PROMPT = '0'
        $env:GCM_INTERACTIVE = 'never'
        # GIT_SSH_COMMAND outranks core.sshCommand and GIT_SSH, so only supply the
        # non-interactive default when the user configured no SSH program at all.
        if ([string]::IsNullOrWhiteSpace($env:GIT_SSH_COMMAND) -and [string]::IsNullOrWhiteSpace($env:GIT_SSH)) {
            $sshConfig = Invoke-GitResult -Arguments @('-C', $RepositoryPath, 'config', '--get', 'core.sshCommand')
            if (($sshConfig.ExitCode -ne 0) -or [string]::IsNullOrWhiteSpace(($sshConfig.Output -join ''))) {
                $env:GIT_SSH_COMMAND = 'ssh -o BatchMode=yes -o ConnectTimeout=10'
            }
        }
        $previousReport = $null
        if (Test-Path -LiteralPath $reportPath -PathType Leaf) {
            try {
                $previousReport = Read-Utf8JsonFile $reportPath
            }
            catch {
                $previousReport = $null
            }
        }
        $lastFetchUtc = ConvertTo-UtcDateTime (Get-ObjectProperty $previousReport 'lastFetchUtc' $null)
        $lastFetchAttemptUtc = ConvertTo-UtcDateTime (Get-ObjectProperty $previousReport 'lastFetchAttemptUtc' (Get-ObjectProperty $previousReport 'lastFetchUtc' $null))
        # Fetch-derived warnings (ahead, diverged, unreachable) stay valid until the
        # next real fetch attempt, including across throttled or blocked runs.
        $fetchWarnings = @(Get-ObjectProperty $previousReport 'fetchWarnings' @())
        $head = $null
        $previousHead = $null
        $fetched = $false
        $state = $null
        $claudeAi = $null
        $skillsUpload = $null

        try {
            $state = Read-SetupState -StatePath (Join-Path $AgentsPath 'agent-context.setup-state.json')
            if ($null -eq $state) {
                throw 'Agent Context local setup has not run on this machine. Run setup\claude-local\setup-claude-agent-context.ps1 first.'
            }
            $includeFragments = (Get-AdapterMap $state).ContainsKey('Claude')
            $fragmentClients = @()
            if ($includeFragments) {
                $fragmentClients = @('Claude')
            }
            # An enabled Claude settings sync keeps its fragment commit-identified like
            # the other installed inputs; the session hook reconciles it with the rest.
            $configFragmentClients = @(Get-NativeConfigFragmentClients `
                -StatePath (Join-Path $AgentsPath 'agent-context.setup-state.json') `
                -SelectedClients @('Claude') `
                -ClaudeSettingsSync 'Unchanged' `
                -CodexConfigSync 'Unchanged')
            $pathspecs = Get-ProtectedSourcePathspecs -FragmentClients $fragmentClients -ConfigFragmentClients $configFragmentClients
            # Throttle on the last attempt, not the last success, so an unreachable
            # remote is not retried (and waited on) at every session start.
            $skipFetch = ($FetchIntervalMinutes -gt 0) -and ($null -ne $lastFetchAttemptUtc) -and
                (([DateTime]::UtcNow - $lastFetchAttemptUtc).TotalMinutes -lt $FetchIntervalMinutes)
            $attemptStartedUtc = [DateTime]::UtcNow
            $repository = Initialize-Repository -Path $RepositoryPath -Url $RepositoryUrl -Branch $Branch -GitUserName $GitUserName -SkipUpdate:$skipFetch -AllowUnrelatedLocalChanges -ProtectedPathspecs $pathspecs -NoClone
            # Setup and validation pin the state to the checkout's origin; so does the sync.
            $null = Read-SetupState -StatePath (Join-Path $AgentsPath 'agent-context.setup-state.json') -ExpectedRepositoryIdentity $repository.Identity
            $head = $repository.Head
            $previousHead = $repository.PreviousHead
            $fetched = [bool]$repository.Fetched
            if ([bool]$repository.FetchAttempted) {
                $lastFetchAttemptUtc = $attemptStartedUtc
                $fetchWarnings = @($repository.FetchWarnings)
            }
            if ($fetched) {
                $lastFetchUtc = [DateTime]::UtcNow
            }
            foreach ($warning in @($repository.Warnings)) {
                if (@($repository.FetchWarnings) -notcontains $warning) {
                    $warnings.Add($warning) | Out-Null
                }
            }
            if ($head -ne $previousHead) {
                $actions.Add("Fast-forwarded $Branch from $($previousHead.Substring(0, 12)) to $($head.Substring(0, 12)).") | Out-Null
            }
            $unrelatedCount = @(Get-RepositoryChanges -RepositoryPath $RepositoryPath).Count
            if ($unrelatedCount -gt 0) {
                $notes.Add("The checkout has $unrelatedCount unrelated local change(s); installed inputs remain commit-identified.") | Out-Null
            }

            $manifestHash = Get-FileSha256 (Join-Path $RepositoryPath '.agents\manifest.yaml')
            $stateHead = [string](Get-ObjectProperty $state 'head' '')
            $headRecorded = $stateHead -eq $head
            # A new commit that leaves every installed input and the installer itself
            # untouched (log or doc commits) needs no reconciliation, only a new
            # recorded commit. Installer paths trigger a reconcile but, unlike the
            # installed inputs, may carry local changes.
            $knownStateHead = $stateHead -match '^[0-9a-f]{40}$'
            $inputsUnchanged = $headRecorded -or ($knownStateHead -and
                (Test-ProtectedInputsUnchanged -RepositoryPath $RepositoryPath -FromCommit $stateHead -ToCommit $head -Pathspecs ($pathspecs + @('setup/shared', 'setup/claude-local'))))
            if ((-not $headRecorded) -and $knownStateHead) {
                foreach ($otherClient in @((Get-AdapterMap $state).Keys | Where-Object { $_ -ne 'Claude' } | Sort-Object)) {
                    $otherFragment = @(Get-ClientFragmentPathspecs -Client $otherClient -Instruction)
                    if (($otherFragment.Count -gt 0) -and (-not (Test-ProtectedInputsUnchanged -RepositoryPath $RepositoryPath -FromCommit $stateHead -ToCommit $head -Pathspecs $otherFragment))) {
                        $warnings.Add("The $otherClient instruction fragment changed; the Claude session sync does not update it. Rerun setup for $otherClient.") | Out-Null
                    }
                    $otherConfigEntry = Get-ObjectProperty $state 'codexConfigSync' $null
                    if (($otherClient -eq 'Codex') -and ($null -ne $otherConfigEntry) -and [bool](Get-ObjectProperty $otherConfigEntry 'enabled' $false)) {
                        $otherConfig = @(Get-ClientFragmentPathspecs -Client $otherClient -Config)
                        if (-not (Test-ProtectedInputsUnchanged -RepositoryPath $RepositoryPath -FromCommit $stateHead -ToCommit $head -Pathspecs $otherConfig)) {
                            $warnings.Add("The $otherClient config fragment changed; the Claude session sync does not update it. Rerun setup for $otherClient.") | Out-Null
                        }
                    }
                }
            }
            $surfacesCurrent = $inputsUnchanged -and
                ([string](Get-ObjectProperty $state 'manifestSha256' '') -eq $manifestHash) -and
                (Test-InstalledSurfaceCurrent (Get-ObjectProperty $state 'sharedSkills' $null))
            if ($surfacesCurrent) {
                $currentEntries = @(Get-ManifestSkillEntries -ManifestPath (Join-Path $RepositoryPath '.agents\manifest.yaml') -RepositoryPath $RepositoryPath)
                $selected = @(Get-SelectedSharedSkills -Entries $currentEntries -GlobalScopes (Get-GlobalSkillScopes $RepositoryPath))
                $recorded = @(Get-ObjectProperty (Get-ObjectProperty $state 'sharedSkills' $null) 'entries' @())
                $selectedNames = (@($selected | ForEach-Object { $_.Name.ToLowerInvariant() } | Sort-Object) -join ',')
                $recordedNames = (@($recorded | ForEach-Object { ([string]$_.name).ToLowerInvariant() } | Sort-Object) -join ',')
                $surfacesCurrent = $selectedNames -eq $recordedNames
            }
            $nativeState = Get-ObjectProperty $state 'claudeNativeSkills' $null
            if ($surfacesCurrent -and ($null -ne $nativeState) -and [bool](Get-ObjectProperty $nativeState 'enabled' $false)) {
                # State written before route effort projection has no recorded choice;
                # reconcile once so the enabled default reaches the native copies.
                $surfacesCurrent = ($null -ne $nativeState.PSObject.Properties['skillEffort']) -and
                    (Test-InstalledSurfaceCurrent $nativeState)
                # Repository skills installed in application checkouts must still be
                # in place; a checkout that appears or changes is reconciled with the
                # next installed-input change.
                foreach ($repositorySurface in @(Get-ObjectProperty (Get-ObjectProperty $state 'claudeRepositorySkills' $null) 'surfaces' @())) {
                    if ($surfacesCurrent -and (-not (Test-InstalledSurfaceCurrent $repositorySurface))) {
                        $surfacesCurrent = $false
                    }
                }
            }
            if ($surfacesCurrent -and $includeFragments) {
                $definition = Get-ClientDefinition -Client 'Claude' -RepositoryPath $RepositoryPath -AgentsPath $AgentsPath -CodexHome $CodexHome -ClaudeHome $ClaudeHome -CopilotHome $CopilotHome -AntigravityHome $AntigravityHome
                $surfacesCurrent = $null -eq (Test-ManagedInstruction $definition)
            }
            if ($surfacesCurrent -and (-not $headRecorded)) {
                Set-SetupStateHead -StatePath (Join-Path $AgentsPath 'agent-context.setup-state.json') -Head $head
                $notes.Add("Recorded $($head.Substring(0, 12)) as the installed commit; no installed input changed since $($stateHead.Substring(0, 12)).") | Out-Null
            }
            if (-not $surfacesCurrent) {
                $validation = Invoke-AgentContextSetup `
                    -Clients @('Claude') `
                    -RepositoryUrl $RepositoryUrl `
                    -Branch $Branch `
                    -RepositoryPath $RepositoryPath `
                    -AgentsPath $AgentsPath `
                    -CodexHome $CodexHome `
                    -ClaudeHome $ClaudeHome `
                    -CopilotHome $CopilotHome -AntigravityHome $AntigravityHome `
                    -GitUserName $GitUserName `
                    -SkipRepositoryUpdate `
                    -SkipClientInstructions:(-not $includeFragments) `
                    -SkipNextPlaywrightInstall `
                    -AllowUnrelatedLocalChanges
                foreach ($warning in @($validation.warnings)) { $warnings.Add($warning) | Out-Null }
                $nativeCount = @($validation.surfaces | Where-Object { $_.id -eq 'claude-native' } | ForEach-Object { $_.installedSkillCount }) | Select-Object -First 1
                $repositoryCount = 0
                foreach ($repositorySurface in @($validation.surfaces | Where-Object { $_.id -eq 'claude-repository' })) {
                    $repositoryCount += [int]$repositorySurface.installedSkillCount
                }
                $repositoryText = if ($repositoryCount -gt 0) { ", $repositoryCount in repository checkouts" } else { '' }
                $actions.Add("Reconciled installed skills at $($head.Substring(0, 12)): $($validation.installedSkillCount)/$($validation.manifestSkillCount) shared, $nativeCount Claude-native$repositoryText.") | Out-Null
            }
        }
        catch {
            $errors.Add($_.Exception.Message) | Out-Null
            if ($null -eq $head) {
                try {
                    $head = Get-RepositoryHead $RepositoryPath
                }
                catch {
                    $head = $null
                }
            }
        }
        foreach ($warning in @($fetchWarnings | Where-Object { $_ })) { $warnings.Add($warning) | Out-Null }

        # Scheduled tasks install at every session start, after any reconciliation,
        # so a task an application checkout added or a prompt deleted by hand is
        # restored without waiting for an Agent Context commit.
        if ($errors.Count -eq 0) {
            try {
                $agentSync = Invoke-ClaudeManagedAgentAction -RepositoryPath $RepositoryPath -ClaudeHome $ClaudeHome -Action 'sync'
                foreach ($item in @(Get-ObjectProperty $agentSync 'actions' @() | Where-Object { $_ })) { $actions.Add([string]$item) | Out-Null }
                foreach ($item in @(Get-ObjectProperty $agentSync 'errors' @() | Where-Object { $_ })) { $errors.Add([string]$item) | Out-Null }
            }
            catch {
                $errors.Add("Claude managed agents could not be installed: $($_.Exception.Message)") | Out-Null
            }
        }
        $scheduledTasks = $null
        if ($errors.Count -eq 0) {
            try {
                $taskState = Read-SetupState -StatePath (Join-Path $AgentsPath 'agent-context.setup-state.json')
                $taskCheckouts = @(ConvertTo-ClaudeRepositoryCheckoutList @(Get-ObjectProperty (Get-ObjectProperty $taskState 'claudeRepositorySkills' $null) 'checkouts' @()))
                $taskCall = Get-ClaudeScheduledTaskCall -RepositoryPath $RepositoryPath -AgentsPath $AgentsPath -ClaudeHome $ClaudeHome -Checkouts $taskCheckouts
                if ($taskCall.InScope) {
                    $scheduledTasks = Invoke-ClaudeScheduledTaskAction -RepositoryPath $RepositoryPath -Call $taskCall -Action 'sync'
                    foreach ($item in @(Get-ObjectProperty $scheduledTasks 'actions' @() | Where-Object { $_ })) { $actions.Add([string]$item) | Out-Null }
                    foreach ($item in @(Get-ObjectProperty $scheduledTasks 'warnings' @() | Where-Object { $_ })) { $warnings.Add([string]$item) | Out-Null }
                    foreach ($item in @(Get-ObjectProperty $scheduledTasks 'errors' @() | Where-Object { $_ })) { $errors.Add([string]$item) | Out-Null }
                }
            }
            catch {
                $errors.Add("Scheduled tasks could not be installed: $($_.Exception.Message)") | Out-Null
            }
        }

        if ((-not $SkipClaudeAiReport) -and ($errors.Count -eq 0)) {
            try {
                $reportArguments = @('claude-ai-report', '--repository-root', $RepositoryPath, '--output-dir', $uploadPath)
                foreach ($root in $ClaudeAiPluginRoots) {
                    $reportArguments += @('--plugin-root', $root)
                }
                $helperResult = Invoke-ClaudeSyncHelper -RepositoryPath $RepositoryPath -Arguments $reportArguments
                if (($helperResult.ExitCode -ne 0) -or ($null -eq $helperResult.Json)) {
                    $warnings.Add("The claude.ai skill comparison failed: $($helperResult.Error)") | Out-Null
                }
                else {
                    $claudeAi = $helperResult.Json
                    $privateEnabled = @(Get-ObjectProperty $claudeAi 'privateEnabled' @())
                    if ($privateEnabled.Count -gt 0) {
                        $warnings.Add("Disable or remove these repository-scoped claude.ai copies manually: $($privateEnabled -join ', ')") | Out-Null
                    }
                }
            }
            catch {
                $warnings.Add("The claude.ai skill comparison failed: $($_.Exception.Message)") | Out-Null
            }
        }

        if ((-not $SkipSkillsUpload) -and ($errors.Count -eq 0)) {
            # Packaging takes longer than a session should wait: this sync reports what
            # the previous background run left, then starts the next one without waiting.
            $skillsUploadResultPath = Join-Path $AgentsPath 'agent-context.skills-upload-result.json'
            $skillsUploadStartFailure = 'packaging could not start: '
            $syncedHead = [string]$head
            $skillsUpload = [PSCustomObject]@{ status = 'started' }
            $uploadResultTaken = $false
            if (Test-Path -LiteralPath $skillsUploadResultPath -PathType Leaf) {
                # The file is renamed before it is read: a summary a background run
                # writes meanwhile is a new file, which stays for the next sync.
                $takenUploadResultPath = "$skillsUploadResultPath.taken"
                try {
                    Move-Item -LiteralPath $skillsUploadResultPath -Destination $takenUploadResultPath -Force -ErrorAction Stop
                    try {
                        $previousUpload = Read-Utf8JsonFile $takenUploadResultPath
                    }
                    finally {
                        Remove-Item -LiteralPath $takenUploadResultPath -Force -ErrorAction SilentlyContinue
                    }
                    if ($previousUpload -is [System.Management.Automation.PSCustomObject]) {
                        $skillsUpload = $previousUpload
                        $uploadResultTaken = $true
                    }
                }
                catch {
                    $skillsUpload = [PSCustomObject]@{ status = 'started' }
                }
            }
            if ((@('current', 'packaged') -contains [string](Get-ObjectProperty $skillsUpload 'status' '')) -and
                ([string]::IsNullOrEmpty($syncedHead) -or
                    ([string](Get-ObjectProperty $skillsUpload 'head' '') -ne $syncedHead))) {
                # Readers of the report take 'current' or 'packaged' as true of the recorded
                # commit, and the summary names the commit its run packaged; one without
                # that name, or with another, says nothing of this commit.
                $skillsUpload = [PSCustomObject]@{ status = 'started' }
            }
            $selectedNames = @(Get-ObjectProperty (Get-ObjectProperty $taskState 'sharedSkills' $null) 'entries' @() | ForEach-Object { [string]$_.name })
            $reportedNames = Get-ObjectProperty $skillsUpload 'selectedSkills' $null
            $offeredNames = @(Get-ObjectProperty $skillsUpload 'packaged' @()) + @(Get-ObjectProperty $skillsUpload 'current' @())
            if ((($null -ne $reportedNames) -and ((@($reportedNames | Sort-Object) -join ',') -cne (@($selectedNames | Sort-Object) -join ','))) -or
                @($offeredNames | Where-Object { $_ -cnotin $selectedNames }).Count -gt 0) {
                $skillsUpload = [PSCustomObject]@{ status = 'started' }
            }
            if (-not $uploadResultTaken) {
                # A failed background run is reported by the sync that reads its summary.
                # Until another summary arrives the failure still holds, so its warning is
                # kept instead of being dropped and notified again when it comes back. A
                # packaging that could not start is not carried: the next start settles it.
                $previousSkillsUpload = Get-ObjectProperty $previousReport 'skillsUpload' $null
                $previousUploadError = [string](Get-ObjectProperty $previousSkillsUpload 'error' '')
                $lastUploadError = [string](Get-ObjectProperty $previousSkillsUpload 'lastError' '')
                if (([string](Get-ObjectProperty $previousSkillsUpload 'status' '') -eq 'failed') -and
                    (-not $previousUploadError.StartsWith($skillsUploadStartFailure, [StringComparison]::Ordinal))) {
                    $lastUploadError = $previousUploadError
                }
                if (-not [string]::IsNullOrEmpty($lastUploadError)) {
                    $skillsUpload | Add-Member -NotePropertyName 'lastError' -NotePropertyValue $lastUploadError -Force
                }
            }
            try {
                Start-ClaudeSkillsUpload -RepositoryPath $RepositoryPath -OutputPath $skillsUploadPath -ResultPath $skillsUploadResultPath -Head $syncedHead
            }
            catch {
                $startFailureMessage = $_.Exception.Message
                $failedUpload = [ordered]@{}
                foreach ($property in $skillsUpload.PSObject.Properties) {
                    $failedUpload[$property.Name] = $property.Value
                }
                $failedUpload['status'] = 'failed'
                $failedUpload['error'] = "$skillsUploadStartFailure$startFailureMessage"
                $skillsUpload = [PSCustomObject]$failedUpload
            }
            $packagedSkills = @(Get-ObjectProperty $skillsUpload 'packaged' @())
            $removedArchives = @(Get-ObjectProperty $skillsUpload 'removed' @())
            if ($packagedSkills.Count -gt 0) {
                $actions.Add(
                    "Packaged $($packagedSkills.Count) skill archive(s) in " +
                    "$(Get-ObjectProperty $skillsUpload 'uploadDirectory' ''): $($packagedSkills -join ', '); " +
                    'import them in ChatGPT.'
                ) | Out-Null
            }
            if ($removedArchives.Count -gt 0) {
                $actions.Add("Removed the archives of undeclared skills: $($removedArchives -join ', ').") | Out-Null
            }
            $keptArchives = @(Get-ObjectProperty $skillsUpload 'kept' @())
            if ($keptArchives.Count -gt 0) {
                $warnings.Add("Potentially obsolete skill archives could not be inspected or removed; do not import them and retry: $($keptArchives -join ', ')") | Out-Null
            }
            if ([string](Get-ObjectProperty $skillsUpload 'status' '') -eq 'failed') {
                $warnings.Add(
                    "Some skill archives could not be packaged: $(Get-ObjectProperty $skillsUpload 'error' '')"
                ) | Out-Null
            }
            elseif (-not [string]::IsNullOrEmpty([string](Get-ObjectProperty $skillsUpload 'lastError' ''))) {
                $warnings.Add(
                    "Some skill archives could not be packaged: $(Get-ObjectProperty $skillsUpload 'lastError' '')"
                ) | Out-Null
            }
        }

        $status = if ($errors.Count -gt 0) { 'blocked' } elseif ($actions.Count -gt 0) { 'updated' } else { 'current' }
        # Unchanged warnings and claude.ai findings are reported once, not at every
        # session start; actions and blocking errors are always surfaced. The status
        # is excluded so an 'updated' run is not echoed by the next 'current' one.
        # Skills absent from claude.ai are intentional and never reported, so they
        # do not take part in the fingerprint either.
        $fingerprintSource = [ordered]@{
            warnings = @($warnings | Sort-Object -Unique)
            errors = @($errors | Sort-Object -Unique)
            claudeAiDrift = @(Get-ObjectProperty $claudeAi 'drift' @())
            claudeAiPackageErrors = @(Get-ObjectProperty $claudeAi 'packageErrors' @())
        }
        $fingerprint = Get-StringSha256 ($fingerprintSource | ConvertTo-Json -Depth 4 -Compress)
        # A pending registration needs Claude, so it is surfaced at every session
        # start until it is confirmed.
        $pendingTasks = @(Get-ObjectProperty $scheduledTasks 'pending' @())
        $notify = ($actions.Count -gt 0) -or ($errors.Count -gt 0) -or ($pendingTasks.Count -gt 0) -or
            ($fingerprint -ne [string](Get-ObjectProperty $previousReport 'notificationFingerprint' ''))

        $report = [PSCustomObject][ordered]@{
            schemaVersion = 1
            generatedAtUtc = [DateTime]::UtcNow.ToString('o')
            status = $status
            repositoryPath = $RepositoryPath
            branch = $Branch
            head = $head
            previousHead = $previousHead
            fetched = $fetched
            lastFetchUtc = if ($null -ne $lastFetchUtc) { $lastFetchUtc.ToString('o') } else { $null }
            lastFetchAttemptUtc = if ($null -ne $lastFetchAttemptUtc) { $lastFetchAttemptUtc.ToString('o') } else { $null }
            fetchWarnings = @($fetchWarnings | Where-Object { $_ })
            actions = @($actions)
            warnings = @($warnings | Sort-Object -Unique)
            errors = @($errors | Sort-Object -Unique)
            notes = @($notes)
            claudeAi = $claudeAi
            skillsUpload = $skillsUpload
            scheduledTasks = if ($null -ne $scheduledTasks) {
                [PSCustomObject][ordered]@{
                    pending = $pendingTasks
                    confirmCommand = [string](Get-ObjectProperty $scheduledTasks 'confirmCommand' '')
                    releaseCommand = [string](Get-ObjectProperty $scheduledTasks 'releaseCommand' '')
                    lines = @(Get-ObjectProperty $scheduledTasks 'lines' @())
                }
            } else { $null }
            notificationFingerprint = $fingerprint
            notify = $notify
            reportPath = $reportPath
        }
        return Save-AgentContextSyncReport -Report $report -ReportPath $reportPath -PreviousReport $previousReport -AlwaysReport:$AlwaysReport
    }
    finally {
        $env:GIT_TERMINAL_PROMPT = $previousPrompt
        $env:GCM_INTERACTIVE = $previousGcmInteractive
        $env:GIT_SSH_COMMAND = $previousSshCommand
        $mutex.ReleaseMutex()
        $mutex.Dispose()
    }
}

function Get-AgentContextUiMcpConfig {
    <#
    .SYNOPSIS
    Resolves the optional agent-context-ui portal MCP server registration.
    .DESCRIPTION
    Returns $null when no checkout is configured (-Path, else the
    AGENT_CONTEXT_UI_PATH variable). The server is read-only unless write
    actions are opted in with -Write or AGENT_CONTEXT_UI_MCP_WRITE=1.
    #>
    param([string]$Path, [switch]$Write)

    if ([string]::IsNullOrWhiteSpace($Path)) { $Path = $env:AGENT_CONTEXT_UI_PATH }
    if ([string]::IsNullOrWhiteSpace($Path)) { return $null }
    $checkout = Resolve-NormalizedPath $Path
    $writeEnabled = [bool]$Write -or ($env:AGENT_CONTEXT_UI_MCP_WRITE -eq '1')
    $command = @('npm', '--prefix', $checkout, 'run', '--silent', 'mcp')
    if ($writeEnabled) { $command += @('--', '--allow=start,message,retry') }
    # Native Windows clients start a stdio server without a shell, so npm.cmd needs cmd.
    if ($env:OS -eq 'Windows_NT') { $command = @('cmd', '/c') + $command }
    return [PSCustomObject][ordered]@{
        Name = 'agent-context-ui'
        Path = $checkout
        Write = $writeEnabled
        Command = @($command)
        Present = (Test-Path -LiteralPath (Join-Path $checkout 'package.json') -PathType Leaf)
    }
}

function Get-AgentContextUiMcpRegistration {
    # Status is absent, different, current or cli-missing; Write tells whether write tools are granted.
    param(
        [Parameter(Mandatory = $true)][ValidateSet('Claude', 'Codex')][string]$Client,
        [Parameter(Mandatory = $true)][object]$Config
    )

    $exe = $Client.ToLowerInvariant()
    if ($null -eq (Get-Command $exe -ErrorAction SilentlyContinue)) {
        return [PSCustomObject]@{ Status = 'cli-missing'; Write = $false }
    }
    $result = Invoke-NativeResult -FilePath $exe -Arguments @('mcp', 'get', $Config.Name)
    if ($result.ExitCode -ne 0) {
        return [PSCustomObject]@{ Status = 'absent'; Write = $false }
    }
    $text = $result.Output -join "`n"
    $hasWrite = $text -match '--allow='
    $samePath = $false
    if (-not [string]::IsNullOrWhiteSpace($Config.Path)) {
        $samePath = $text -match ('(?i)(?<![\w.\-])' + [regex]::Escape($Config.Path) + '(?![\w.\-\\/])')
    }
    $status = if ($samePath -and ($hasWrite -eq $Config.Write)) { 'current' } else { 'different' }
    return [PSCustomObject]@{ Status = $status; Write = $hasWrite }
}

function Register-AgentContextUiMcpServer {
    # Idempotent: a current registration is left alone; a different one (other
    # checkout, or write tools no longer opted in) is replaced. Returns warnings.
    param(
        [Parameter(Mandatory = $true)][string[]]$Clients,
        [string]$Path,
        [switch]$Write
    )

    $config = Get-AgentContextUiMcpConfig -Path $Path -Write:$Write
    if ($null -eq $config) { return @() }
    if (-not $config.Present) {
        return @("The agent-context-ui checkout '$($config.Path)' has no package.json, so its portal MCP server was not registered.")
    }
    $warnings = @()
    foreach ($client in @($Clients | Where-Object { $_ -in @('Claude', 'Codex') })) {
        $exe = $client.ToLowerInvariant()
        $registration = Get-AgentContextUiMcpRegistration -Client $client -Config $config
        if ($registration.Status -eq 'cli-missing') {
            $warnings += "The $exe command is not in PATH, so the agent-context-ui portal MCP server was not registered for $client."
            continue
        }
        if ($registration.Status -eq 'current') { continue }
        if ($registration.Status -eq 'different') {
            $removeScopes = if ($client -eq 'Claude') { @('user', 'local') } else { @($null) }
            foreach ($removeScope in $removeScopes) {
                $removeArguments = @('mcp', 'remove', $config.Name)
                if ($removeScope) { $removeArguments += @('--scope', $removeScope) }
                $null = Invoke-NativeResult -FilePath $exe -Arguments $removeArguments
            }
        }
        $addArguments = if ($client -eq 'Claude') { @('mcp', 'add', '--scope', 'user', $config.Name, '--') } else { @('mcp', 'add', $config.Name, '--') }
        $added = Invoke-NativeResult -FilePath $exe -Arguments ($addArguments + $config.Command)
        if ($added.ExitCode -ne 0) {
            $warnings += "Registering the agent-context-ui portal MCP server for $client failed: $(($added.Output -join ' ').Trim())"
        }
    }
    return @($warnings)
}

function Get-AgentContextUiMcpFindings {
    # Read-only validation; nothing is reported unless a checkout is configured.
    param(
        [string[]]$Clients = @(),
        [string]$Path,
        [switch]$Write
    )

    $errors = @()
    $warnings = @()
    $config = Get-AgentContextUiMcpConfig -Path $Path -Write:$Write
    if ($null -eq $config) {
        $unconfigured = [PSCustomObject]@{ Name = 'agent-context-ui'; Path = ''; Write = $false }
        foreach ($client in @($Clients | Where-Object { $_ -in @('Claude', 'Codex') })) {
            $registration = Get-AgentContextUiMcpRegistration -Client $client -Config $unconfigured
            if ($registration.Status -notin @('cli-missing', 'absent') -and $registration.Write) {
                $errors += "The agent-context-ui portal MCP server grants write actions for $client while no checkout is configured (-AgentContextUiPath or AGENT_CONTEXT_UI_PATH); remove it ($($client.ToLowerInvariant()) mcp remove agent-context-ui$(if ($client -eq 'Claude') { ' --scope user' })) or rerun setup with the checkout configured."
            }
        }
        return [PSCustomObject]@{ Errors = $errors; Warnings = @() }
    }
    if (-not $config.Present) {
        $warnings += "The configured agent-context-ui checkout '$($config.Path)' has no package.json."
        return [PSCustomObject]@{ Errors = $errors; Warnings = $warnings }
    }
    foreach ($client in @($Clients | Where-Object { $_ -in @('Claude', 'Codex') })) {
        $registration = Get-AgentContextUiMcpRegistration -Client $client -Config $config
        switch ($registration.Status) {
            'cli-missing' { $warnings += "The $($client.ToLowerInvariant()) command is not in PATH, so the agent-context-ui portal MCP server cannot be checked for $client." }
            'absent' { $warnings += "The agent-context-ui portal MCP server is not registered for $client; rerun setup." }
            'different' {
                if ($registration.Write -and (-not $config.Write)) {
                    $errors += "The agent-context-ui portal MCP server grants write actions for $client without the explicit opt-in (-AgentContextUiMcpWrite or AGENT_CONTEXT_UI_MCP_WRITE=1); rerun setup to make it read-only."
                }
                else {
                    $warnings += "The agent-context-ui portal MCP server registered for $client does not match the configured checkout and mode; rerun setup."
                }
            }
        }
    }
    return [PSCustomObject]@{ Errors = $errors; Warnings = $warnings }
}

Export-ModuleMember -Function Get-DefaultSetupClients, Invoke-AgentContextSetup, Test-AgentContextSetup, Invoke-AgentContextSkillSync
