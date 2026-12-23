[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$repositoryRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
Import-Module (Join-Path $repositoryRoot 'setup\shared\AgentContext.Setup.psm1') -Force
$setupModule = Get-Module AgentContext.Setup
$temporaryRoot = [System.IO.Path]::GetFullPath((Join-Path ([System.IO.Path]::GetTempPath()) ('test-specialty-setup-' + [Guid]::NewGuid().ToString('N'))))
$expectedTemporaryRoot = $temporaryRoot
$specialties = @('unit-test-planner', 'unit-test-writer', 'e2e-test-planner', 'e2e-test-writer')

function Assert-Result {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) { throw $Message }
}

function Write-TestManifest {
    param([string]$Fixture, [string[]]$Names)
    $lines = @('version: 1', 'skills:')
    foreach ($name in $Names) {
        $lines += @("  - name: $name", "    path: .agents/skills/$name", '    status: mirrored-and-git-sync-enabled')
    }
    [System.IO.File]::WriteAllText((Join-Path $Fixture '.agents\manifest.yaml'), ($lines -join "`n") + "`n")
}

try {
    $fixture = Join-Path $temporaryRoot 'source'
    $skillsRoot = Join-Path $fixture '.agents\skills'
    $obsolete = Join-Path $skillsRoot 'repo-test-writer'
    New-Item -ItemType Directory -Path $obsolete -Force | Out-Null
    [System.IO.File]::WriteAllText((Join-Path $obsolete 'SKILL.md'), "---`nname: repo-test-writer`ndescription: Previous managed fixture.`n---`n")
    Write-TestManifest $fixture @('repo-test-writer')
    $oldEntries = @(& $setupModule {
        param($root)
        $entries = @(Get-ManifestSkillEntries -ManifestPath (Join-Path $root '.agents\manifest.yaml') -RepositoryPath $root -RequireSources)
        foreach ($entry in $entries) { $entry.TreeSha256 = (Get-TreeDigest -Root $entry.SourcePath).Sha256 }
        return $entries
    } $fixture)
    $surfaces = @{}
    foreach ($mode in @('Mirror', 'Junction')) {
        $surfaceRoot = Join-Path $temporaryRoot $mode
        $installed = & $setupModule {
            param($entries, $destination, $installMode, $source)
            Install-SkillSurface -Entries $entries -Root $destination -RequestedMode $installMode -PreviousSurface $null -LegacyEntries @() -RepositoryIdentity 'github.com/fixture/test-specialties' -RepositorySkillsRoot $source
        } $oldEntries $surfaceRoot $mode $skillsRoot
        $surfaces[$mode] = $installed.Surface
        [System.IO.File]::WriteAllText((Join-Path $surfaceRoot 'user-file.txt'), 'unrelated content')
    }
    foreach ($name in $specialties) {
        Copy-Item -LiteralPath (Join-Path $repositoryRoot ".agents\skills\$name") -Destination (Join-Path $skillsRoot $name) -Recurse
    }
    Write-TestManifest $fixture $specialties
    $entries = @(& $setupModule {
        param($root)
        $entries = @(Get-ManifestSkillEntries -ManifestPath (Join-Path $root '.agents\manifest.yaml') -RepositoryPath $root -RequireSources)
        foreach ($entry in $entries) { $entry.TreeSha256 = (Get-TreeDigest -Root $entry.SourcePath).Sha256 }
        return $entries
    } $fixture)
    foreach ($mode in @('Mirror', 'Junction')) {
        $surfaceRoot = Join-Path $temporaryRoot $mode
        $previous = $surfaces[$mode]
        $current = & $setupModule {
            param($entries, $destination, $installMode, $previous, $source)
            Install-SkillSurface -Entries $entries -Root $destination -RequestedMode $installMode -PreviousSurface $previous -LegacyEntries @() -RepositoryIdentity 'github.com/fixture/test-specialties' -RepositorySkillsRoot $source
        } $entries $surfaceRoot $mode $previous $skillsRoot
        Assert-Result (-not (Test-Path -LiteralPath (Join-Path $surfaceRoot 'repo-test-writer'))) "$mode must retire the proven managed obsolete entry"
        Assert-Result (Test-Path -LiteralPath (Join-Path $obsolete 'SKILL.md')) "$mode retirement must preserve the source target"
        Assert-Result ((Get-Content -Raw -LiteralPath (Join-Path $surfaceRoot 'user-file.txt')) -eq 'unrelated content') "$mode must preserve unrelated files"
        Assert-Result ($current.Surface.entries.Count -eq 4) "$mode must install exactly four specialties"
        foreach ($name in $specialties) {
            $text = Get-Content -Raw -LiteralPath (Join-Path $surfaceRoot "$name\SKILL.md")
            Assert-Result ($text.Contains('inherited verified Agent Context root')) "$mode must preserve common-reference resolution for $name"
            $actual = (Get-FileHash -LiteralPath (Join-Path $surfaceRoot "$name\SKILL.md") -Algorithm SHA256).Hash
            $expected = (Get-FileHash -LiteralPath (Join-Path $skillsRoot "$name\SKILL.md") -Algorithm SHA256).Hash
            Assert-Result ($actual -eq $expected) "$mode must preserve the exact specialty source"
        }
        $repeat = & $setupModule {
            param($entries, $destination, $installMode, $previous, $source)
            Install-SkillSurface -Entries $entries -Root $destination -RequestedMode $installMode -PreviousSurface $previous -LegacyEntries @() -RepositoryIdentity 'github.com/fixture/test-specialties' -RepositorySkillsRoot $source
        } $entries $surfaceRoot $mode $current.Surface $skillsRoot
        Assert-Result ($repeat.Surface.entries.Count -eq 4) "$mode idempotent installation must preserve every specialty"
    }
    $nativeEntries = @(& $setupModule { param($root) Get-ManifestSkillEntries -ManifestPath (Join-Path $root '.agents\manifest.yaml') -RepositoryPath $root -RequireSources } $repositoryRoot)
    $projected = @(& $setupModule { param($entries, $root) Get-ClaudeNativeSkillEntries -Entries $entries -RepositoryPath $root -Enabled $true } $nativeEntries $repositoryRoot)
    $routes = (Get-Content -LiteralPath (Join-Path $repositoryRoot '.agents\routing.json') -Raw | ConvertFrom-Json).routes
    foreach ($name in $specialties) {
        $entry = @($projected | Where-Object { $_.Name -eq $name })[0]
        $matchingRoutes = @($routes | Where-Object { $_.ownerSkill -eq $name })
        Assert-Result ($matchingRoutes.Count -eq 1) "Each test specialty must have exactly one effort-owning route: $name"
        $expectedEffort = $matchingRoutes[0].claudeEffort
        Assert-Result ($entry.SkillText.Contains("effort: $expectedEffort")) "Claude projection must preserve the route effort for $name"
    }
    Write-Output 'PASS: four specialties, managed mirror/junction retirement, source preservation, idempotence and Claude effort projection'
}
finally {
    if (Test-Path -LiteralPath $temporaryRoot) {
        if ([System.IO.Path]::GetFullPath($temporaryRoot) -ne $expectedTemporaryRoot -or -not (Split-Path -Leaf $temporaryRoot).StartsWith('test-specialty-setup-')) {
            throw 'Refusing fixture cleanup outside the verified task directory'
        }
        $links = @(Get-ChildItem -LiteralPath $temporaryRoot -Recurse -Force -Attributes ReparsePoint)
        foreach ($link in $links) { [System.IO.Directory]::Delete($link.FullName) }
        Remove-Item -LiteralPath $temporaryRoot -Recurse -Force
    }
}
