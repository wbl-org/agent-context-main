[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$env:AGENT_CONTEXT_CODEX = 'none'
$env:AGENT_CONTEXT_UI_PATH = $null
$env:AGENT_CONTEXT_UI_MCP_WRITE = $null

$RepositoryRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$ModulePath = Join-Path $RepositoryRoot 'setup\shared\AgentContext.Setup.psm1'
Import-Module $ModulePath -Force
$SetupModule = Get-Module AgentContext.Setup

function Assert-True {
    param(
        [Parameter(Mandatory = $true)][bool]$Condition,
        [Parameter(Mandatory = $true)][string]$Message
    )
    if (-not $Condition) {
        throw "Assertion failed: $Message"
    }
}

function Write-Utf8NoBom {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Content
    )
    $parent = Split-Path -Parent $Path
    if ($parent) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
    $encoding = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Content, $encoding)
}

function Get-JsonLeafPointers {
    param(
        [Parameter(Mandatory = $true)][object]$Value,
        [string]$Prefix = ''
    )
    foreach ($property in @($Value.PSObject.Properties)) {
        $pointer = $Prefix + '/' + $property.Name.Replace('~', '~0').Replace('/', '~1')
        $child = $property.Value
        $marketplaceEntry = $Prefix -eq '/extraKnownMarketplaces'
        if (($child -is [System.Management.Automation.PSCustomObject]) -and @($child.PSObject.Properties).Count -gt 0 -and -not $marketplaceEntry) {
            Get-JsonLeafPointers -Value $child -Prefix $pointer
        }
        else {
            $pointer
        }
    }
}

function Invoke-TestGit {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $output = @(& git @Arguments 2>&1)
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($exitCode -ne 0) {
        throw "Fixture git command failed: git $($Arguments -join ' ')`n$($output -join [Environment]::NewLine)"
    }
    return @($output)
}

function Set-FixtureRepositoryContent {
    param(
        [Parameter(Mandatory = $true)][string]$Seed,
        [Parameter(Mandatory = $true)][string[]]$SkillNames,
        [string[]]$NestedSkillNames = @(),
        [string]$NestedSkillBucket = 'grouped'
    )

    $skillsRoot = Join-Path $Seed '.agents\skills'
    if (Test-Path -LiteralPath $skillsRoot) {
        Remove-Item -LiteralPath $skillsRoot -Recurse -Force
    }
    New-Item -ItemType Directory -Path $skillsRoot -Force | Out-Null
    $relativePaths = @{}
    foreach ($name in $SkillNames) {
        $relativePath = if ($NestedSkillNames -contains $name) {
            "$NestedSkillBucket/$name"
        }
        else {
            $name
        }
        $relativePaths[$name] = $relativePath
        $skillRoot = Join-Path $skillsRoot ($relativePath.Replace('/', '\'))
        New-Item -ItemType Directory -Path (Join-Path $skillRoot 'references') -Force | Out-Null
        Write-Utf8NoBom -Path (Join-Path $skillRoot 'SKILL.md') -Content "---`nname: $name`ndescription: Fixture $name skill.`n---`n`n# $name`n"
        Write-Utf8NoBom -Path (Join-Path $skillRoot 'references\details.txt') -Content "$name details`n"
    }

    $manifest = @(
        'version: 1',
        'context:',
        '  default_source_repository: fixture/repository',
        'skill_manifests:',
        '  - .agents/repository/*/manifest.yaml',
        'skills:'
    )
    foreach ($name in $SkillNames) {
        $manifest += "  - name: $name"
        $manifest += "    path: .agents/skills/$($relativePaths[$name])"
        $manifest += '    status: mirrored-and-git-sync-enabled'
    }
    Write-Utf8NoBom -Path (Join-Path $Seed '.agents\manifest.yaml') -Content (($manifest -join "`n") + "`n")
}

function Add-FixturePermissionRegistry {
    param([Parameter(Mandatory = $true)][string]$Seed)

    $registry = '{"schemaVersion": 1, "defaultProfile": "fixture", "assignments": [], ' +
        '"actionClasses": {"commit-publication": "Fixture action class."}, "dangerousCommands": [], ' +
        '"profiles": {"fixture": {"description": "Fixture profile.", "askBefore": ["commit-publication"]}}}'
    Write-Utf8NoBom -Path (Join-Path $Seed '.agents\permissions.json') -Content "$registry`n"
    $module = Join-Path $Seed 'scripts\permission_profiles.py'
    New-Item -ItemType Directory -Path (Split-Path -Parent $module) -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $RepositoryRoot 'scripts\permission_profiles.py') -Destination $module
}

function Add-FixtureBootstrapFiles {
    param([Parameter(Mandatory = $true)][string]$Seed)

    Add-FixturePermissionRegistry -Seed $Seed
    foreach ($relative in @(
        'setup\codex-local\AGENTS.fragment.md',
        'setup\claude-local\CLAUDE.fragment.md',
        'setup\copilot-local\copilot-instructions.md',
        'setup\antigravity-local\GEMINI.fragment.md'
    )) {
        $source = Join-Path $RepositoryRoot $relative
        $destination = Join-Path $Seed $relative
        New-Item -ItemType Directory -Path (Split-Path -Parent $destination) -Force | Out-Null
        Copy-Item -LiteralPath $source -Destination $destination
    }
    Write-Utf8NoBom -Path (Join-Path $Seed 'setup\codex-local\preferences\README.md') -Content "# Fixture Codex preferences`n"
}

function Add-FixtureNativeConfigFiles {
    param([Parameter(Mandatory = $true)][string]$Seed)

    Add-FixturePermissionRegistry -Seed $Seed
    foreach ($relative in @(
        'setup\claude-local\claude_skill_sync.py',
        'setup\claude-local\settings.fragment.json',
        'setup\codex-local\codex_config_sync.py',
        'setup\codex-local\config.fragment.toml',
        'setup\codex-local\hooks.fragment.json',
        'scripts\script_helpers.py'
    )) {
        $destination = Join-Path $Seed $relative
        New-Item -ItemType Directory -Path (Split-Path -Parent $destination) -Force | Out-Null
        Copy-Item -LiteralPath (Join-Path $RepositoryRoot $relative) -Destination $destination
    }
}

function Get-BackupItems {
    param([Parameter(Mandatory = $true)][string]$Path)
    $parent = Split-Path -Parent $Path
    $leaf = Split-Path -Leaf $Path
    if (-not (Test-Path -LiteralPath $parent -PathType Container)) { return @() }
    return @(Get-ChildItem -LiteralPath $parent -Force | Where-Object { $_.Name -like "$leaf.backup-*" })
}

function Get-SkillBackupItems {
    param([Parameter(Mandatory = $true)][string]$Path)
    $folder = Join-Path (Split-Path -Parent (Split-Path -Parent $Path)) '.agent-context-skill-backups'
    $leaf = Split-Path -Leaf $Path
    if (-not (Test-Path -LiteralPath $folder -PathType Container)) { return @() }
    return @(Get-ChildItem -LiteralPath $folder -Force | Where-Object { $_.Name -like "$leaf.backup-*" })
}

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    throw 'Git is required for local-agent setup regression tests.'
}

$driveRoot = [System.IO.Path]::GetPathRoot($RepositoryRoot)
$driveRootContains = & $SetupModule { param($Child, $Parent) Test-PathWithin -Path $Child -Parent $Parent } $RepositoryRoot $driveRoot
Assert-True $driveRootContains 'drive-root containment should preserve the existing root separator'
$uncRootContains = & $SetupModule { param($Child, $Parent) Test-PathWithin -Path $Child -Parent $Parent } '\\server\share\child' '\\server\share\'
Assert-True $uncRootContains 'UNC-root containment should preserve the existing share separator'
$remoteIdentity = { param($Url) Get-GitRemoteIdentity $Url }
foreach ($transferredUrl in @('https://github.com/wbl-org/agent-context.git', 'https://github.com/WBL-ORG/Agent-Context', 'git@github.com:wbl-org/agent-context.git')) {
    Assert-True ((& $SetupModule $remoteIdentity $transferredUrl) -eq 'github.com/wbld4a/agent-context') "the transferred repository URL '$transferredUrl' should keep its recorded identity"
}
Assert-True ((& $SetupModule $remoteIdentity 'https://github.com/WBLD4A/agent-context.git') -eq 'github.com/wbld4a/agent-context') 'the old repository URL should keep its identity'
Assert-True ((& $SetupModule $remoteIdentity 'https://github.com/wbl-org/other.git') -eq 'github.com/wbl-org/other') 'another wbl-org repository should not take the alias'
foreach ($userInfoUrl in @('https://deploy@github.com/wbl-org/other.git', 'https://deploy:%PASSWORD%@github.com/wbl-org/other.git', 'ssh://git@github.com:22/wbl-org/other.git')) {
    Assert-True ((& $SetupModule $remoteIdentity $userInfoUrl) -eq 'github.com/wbl-org/other') "user information in '$userInfoUrl' should not change the identity"
}
foreach ($case in @(@(0, 'git version 2.45.1.windows.1', '2.45.1'), @(0, 'git version 2.47.1 (Apple Git-155)', '2.47.1'), @(0, 'git version 3.0', '3.0.0'), @(0, 'unreadable', ''), @(0, $null, ''), @(1, 'git version 2.47.1', ''))) {
    $readVersion = & $SetupModule {
        param($Code, $Line)
        function Invoke-GitResult { param([string[]]$Arguments) return [PSCustomObject]@{ ExitCode = $Code; Output = @($Line | Where-Object { $null -ne $_ }) } }
        [string](Get-GitVersion)
    } $case[0] $case[1]
    Assert-True ($readVersion -eq $case[2]) "the version of '$($case[1])' (exit $($case[0])) should be read as '$($case[2])', not '$readVersion'"
}
foreach ($case in @(@($null, 'The Git version could not be read'), @('2.47.0', 'Git 2.47.0 is too old'))) {
    $fsmonitorWarning = & $SetupModule { param($Version) Get-FsmonitorWarning -Version $Version } $case[0]
    Assert-True ($fsmonitorWarning -like "$($case[1])*Update Git*") "Git '$($case[0])' should be reported as too old for fsmonitor"
}
foreach ($safeVersion in @('2.47.1', '2.48.0', '3.0.0')) {
    Assert-True ($null -eq (& $SetupModule { param($Version) Get-FsmonitorWarning -Version $Version } $safeVersion)) "Git $safeVersion should run fsmonitor without a warning"
}
$redact = { param($Text) Remove-UrlUserInfo $Text }
$echoed = "git clone -- https://deploy:%PASSWORD%@example.invalid/o/r.git`nfatal: unable to access 'https://deploy:%PASSWORD%@example.invalid/o/r.git/'"
Assert-True ((& $SetupModule $redact $echoed) -eq "git clone -- https://example.invalid/o/r.git`nfatal: unable to access 'https://example.invalid/o/r.git/'") 'every URL of a message should lose its user information'
foreach ($password in @("fake'quote", 'fake"double', 'fake space')) {
    Assert-True ((& $SetupModule $redact "Expected: https://deploy:$password@example.invalid/o/r.git.") -eq 'Expected: https://example.invalid/o/r.git.') "a password holding $password should be removed whole"
}
$gitError = $null
try { & $SetupModule { Invoke-Git -Arguments @('ls-remote', '--', 'https://deploy:%PASSWORD%@127.0.0.1:9/o/r.git') } } catch { $gitError = $_.Exception.Message }
Assert-True ($gitError -like '*Git command failed: git ls-remote -- https://127.0.0.1:9/o/r.git*' -and $gitError -notlike '*%PASSWORD%*' -and $gitError -notlike '*deploy*') 'a failed Git command must never print the user information of its URL'

$identityRoot = Join-Path ([System.IO.Path]::GetTempPath()) ('agent-context-identity-test-' + [Guid]::NewGuid().ToString('N'))
try {
    $identityCheckout = Join-Path $identityRoot 'checkout'
    New-Item -ItemType Directory -Path $identityCheckout -Force | Out-Null
    & git -C $identityCheckout init -q -b main
    & git -C $identityCheckout -c user.name=fixture -c user.email=fixture@example.invalid -c commit.gpgsign=false commit -q --allow-empty -m fixture
    & git -C $identityCheckout remote add origin 'https://deploy:%PASSWORD%@github.com/example-org/other.git'
    $initialize = { param($Path, $Url) Initialize-Repository -Path $Path -Url $Url -Branch 'main' -GitUserName 'fixture' -SkipUpdate }
    $originError = $null
    try { & $SetupModule $initialize $identityCheckout 'https://github.com/wbl-org/agent-context.git' } catch { $originError = $_.Exception.Message }
    Assert-True ($originError -like '*origin does not match the expected repository*' -and $originError -notlike '*%PASSWORD%*') 'a checkout of another repository must be refused without repeating its credentials'
    $sameRepository = & $SetupModule $initialize $identityCheckout 'https://github.com/example-org/other.git'
    Assert-True ($sameRepository.Identity -eq 'github.com/example-org/other') 'a checkout of the expected repository must pass the origin check'

    $identityState = Join-Path $identityRoot 'state.json'
    Write-Utf8NoBom -Path $identityState -Content '{"schemaVersion":1,"repositoryIdentity":"github.com/example-org/other"}'
    $readState = { param($Path, $Identity) Read-SetupState -StatePath $Path -ExpectedRepositoryIdentity $Identity }
    Assert-True ((& $SetupModule $readState $identityState 'GitHub.com/Example-Org/Other').repositoryIdentity -eq 'github.com/example-org/other') 'a state of the expected repository must be read'
    $stateError = $null
    try { & $SetupModule $readState $identityState 'github.com/wbl-org/agent-context' } catch { $stateError = $_.Exception.Message }
    Assert-True ($stateError -like '*unexpected repository identity*') 'a state of another repository must be refused'
}
finally {
    Remove-Item -LiteralPath $identityRoot -Recurse -Force -ErrorAction SilentlyContinue
}

$teamRoot = Join-Path ([System.IO.Path]::GetTempPath()) ('agent-context-team-test-' + [Guid]::NewGuid().ToString('N'))
try {
    $teamMsys = Join-Path $teamRoot 'msys64'
    New-Item -ItemType Directory -Path (Join-Path $teamMsys 'usr\bin') -Force | Out-Null
    $teamTmux = Join-Path $teamMsys 'usr\bin\tmux.exe'
    $teamCli = Join-Path $teamRoot 'claude.exe'
    $teamOn = Join-Path $teamRoot 'on.json'
    $teamOff = Join-Path $teamRoot 'off.json'
    Write-Utf8NoBom $teamOn '{"env":{"CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS":"1"}}'
    Write-Utf8NoBom $teamOff '{"env":{"BASH_MAX_OUTPUT_LENGTH":"16000"}}'
    $teamWarnings = { param($Fragment, $Root, $Cli, $OnWindows) @(Get-ClaudeAgentTeamWarnings -FragmentPath $Fragment -Msys2Root $Root -ClaudeCliPath $Cli -WindowsHost $OnWindows) }
    $missingBoth = @(& $SetupModule $teamWarnings $teamOn $teamMsys $teamCli $true)
    Assert-True ($missingBoth.Count -eq 2) 'enabled agent teams without tmux and CLI should produce two warnings'
    Assert-True ((@($missingBoth | Where-Object { $_ -like '*MSYS2 tmux is missing*install-agent-teams-prereqs.ps1*' })).Count -eq 1) 'the tmux warning should name the installer script'
    Set-Content -LiteralPath $teamTmux -Value '' -NoNewline
    Set-Content -LiteralPath $teamCli -Value '' -NoNewline
    Assert-True ((@(& $SetupModule $teamWarnings $teamOn $teamMsys $teamCli $true)).Count -eq 0) 'installed tmux and CLI should not be warned about'
    Assert-True ((@(& $SetupModule $teamWarnings $teamOff (Join-Path $teamRoot 'none') '' $true)).Count -eq 0) 'a fragment without agent teams should not be warned about'
    Assert-True ((@(& $SetupModule $teamWarnings $teamOn (Join-Path $teamRoot 'none') '' $false)).Count -eq 0) 'a non-Windows host should not be warned about'
}
finally {
    Remove-Item -LiteralPath $teamRoot -Recurse -Force -ErrorAction SilentlyContinue
}

$toolWarnings = { param($Ripgrep, $OnWindows) @(Get-ShellToolWarnings -RipgrepPath $Ripgrep -WindowsHost $OnWindows) }
$missingRipgrep = @(& $SetupModule $toolWarnings '' $true)
Assert-True (($missingRipgrep.Count -eq 1) -and ($missingRipgrep[0] -like 'rg (ripgrep) is not on PATH*winget install --id BurntSushi.ripgrep.MSVC*git grep --untracked -n*')) 'a missing rg should be one warning naming winget and git grep'
Assert-True ((@(& $SetupModule $toolWarnings '' $false))[0] -like "*your package manager's ripgrep package*") 'a missing rg outside Windows should name the package manager'
Assert-True ((@(& $SetupModule $toolWarnings 'C:\tools\rg.exe' $true)).Count -eq 0) 'an rg on PATH should not be warned about'

$playwrightAgents = Join-Path ([System.IO.Path]::GetTempPath()) ("agent-context-next-playwright-" + [guid]::NewGuid().ToString('N'))
$savedNextVariables = @{}
foreach ($name in @('NEXT_PROFILE_DIR', 'NEXT_PLAYWRIGHT_MODULE', 'npm_config_prefix')) {
    $savedNextVariables[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
    [Environment]::SetEnvironmentVariable($name, $null, 'Process')
}
[Environment]::SetEnvironmentVariable('npm_config_prefix', (Join-Path $playwrightAgents 'global-npm'), 'Process')
try {
    $playwrightCheck = { param($Repository, $Agents) @(Get-NextPlaywrightWarnings -RepositoryPath $Repository -AgentsPath $Agents -Action 'check') }
    Assert-True ((@(& $SetupModule $playwrightCheck $playwrightAgents $playwrightAgents)).Count -eq 0) 'a checkout without the handoff script should get no Playwright warning'
    foreach ($bracketName in @('example[1]', 'example[x')) {
        $bracketCheckout = Join-Path $playwrightAgents $bracketName
        Assert-True ((@(& $SetupModule $playwrightCheck $bracketCheckout $playwrightAgents)).Count -eq 0) "a bracketed checkout $bracketName without the handoff script should get no Playwright warning"
        $bracketScripts = Join-Path $bracketCheckout '.agents\skills\example-handoff\scripts'
        $null = [System.IO.Directory]::CreateDirectory($bracketScripts)
        Set-Content -LiteralPath (Join-Path $bracketScripts 'next-task.mjs') -Value 'export {};' -Encoding ASCII
        $bracketShared = Join-Path $bracketCheckout 'setup\shared'
        $null = [System.IO.Directory]::CreateDirectory($bracketShared)
        Copy-Item -LiteralPath (Join-Path $RepositoryRoot 'setup\agent_context_setup.py') -Destination (Join-Path $bracketCheckout 'setup')
        Copy-Item -LiteralPath (Join-Path $RepositoryRoot 'setup\shared\agent_context_setup') -Destination $bracketShared -Recurse
        $null = [System.IO.Directory]::CreateDirectory((Join-Path $bracketCheckout 'scripts'))
        Copy-Item -LiteralPath (Join-Path $RepositoryRoot 'scripts\script_helpers.py') -Destination (Join-Path $bracketCheckout 'scripts')
        $bracketWarnings = @(& $SetupModule $playwrightCheck $bracketCheckout $playwrightAgents) -join "`n"
        Assert-True ($bracketWarnings -notmatch 'helper is missing') "a bracketed checkout $bracketName with the handoff script should run the setup helper: $bracketWarnings"
        Assert-True ($bracketWarnings -match 'Playwright \S+ is missing from .*example-handoff') "a bracketed checkout $bracketName with the handoff script should report the missing Playwright of its skill: $bracketWarnings"
    }
    $handoffScripts = @(Get-ChildItem -LiteralPath (Join-Path $RepositoryRoot '.agents\skills') -Directory -ErrorAction SilentlyContinue |
        ForEach-Object { Get-Item -LiteralPath (Join-Path $_.FullName 'scripts\next-task.mjs') -ErrorAction SilentlyContinue } |
        Where-Object { -not $_.PSIsContainer })
    $playwrightWarnings = @(& $SetupModule $playwrightCheck $RepositoryRoot $playwrightAgents)
    if ($handoffScripts.Count -ne 1) {
        Assert-True ($playwrightWarnings.Count -eq [int]($handoffScripts.Count -gt 1)) 'a checkout without exactly one handoff script should skip the Playwright check'
    }
    else {
        $handoffFolder = Join-Path $playwrightAgents $handoffScripts[0].Directory.Parent.Name
        Assert-True (($playwrightWarnings.Count -eq 2) -and ($playwrightWarnings[0] -like 'Playwright * is missing from*') -and ($playwrightWarnings[1] -like '*sign-in profile*next-task.mjs login*')) 'validation should warn about a missing Playwright and a missing Next sign-in profile'
        $playwrightDeferred = { param($Repository, $Agents) @(Get-NextPlaywrightWarnings -RepositoryPath $Repository -AgentsPath $Agents -Action 'install' -NoNpm) }
        $deferredWarnings = @(& $SetupModule $playwrightDeferred $RepositoryRoot $playwrightAgents)
        Assert-True (($deferredWarnings.Count -eq 1) -and ($deferredWarnings[0] -like '*session-start sync does not run npm*')) 'the session-start sync should only report a missing Playwright'
        Assert-True (-not (Test-Path -LiteralPath (Join-Path $handoffFolder 'playwright'))) 'the session-start sync should run no npm install'
        $pinnedModules = Join-Path $handoffFolder 'playwright\node_modules'
        New-Item -ItemType Directory -Force (Join-Path $pinnedModules 'playwright-core') | Out-Null
        $pinnedVersion = [regex]::Match((Get-Content -LiteralPath (Join-Path $RepositoryRoot 'setup\shared\agent_context_setup\next_playwright.py') -Raw), '(?m)^VERSION = "([^"]+)"').Groups[1].Value
        Assert-True ($pinnedVersion -match '^\d+\.\d+\.\d+$') 'the pinned Playwright version should be readable from next_playwright.py'
        Set-Content -LiteralPath (Join-Path $pinnedModules 'playwright-core\package.json') -Value "{`"version`":`"$pinnedVersion`"}" -Encoding ASCII
        Set-Content -LiteralPath (Join-Path $pinnedModules '.package-lock.json') -Value "{`"packages`":{`"node_modules/playwright-core`":{`"version`":`"$pinnedVersion`"}}}" -Encoding ASCII
        $playwrightInstall = { param($Repository, $Agents) @(Get-NextPlaywrightWarnings -RepositoryPath $Repository -AgentsPath $Agents -Action 'install') }
        Assert-True ((@(& $SetupModule $playwrightInstall $RepositoryRoot $playwrightAgents)).Count -eq 0) 'an installed pinned Playwright should give setup no warning'
    }
}
finally {
    foreach ($name in @($savedNextVariables.Keys)) { [Environment]::SetEnvironmentVariable($name, $savedNextVariables[$name], 'Process') }
    Remove-Item -LiteralPath $playwrightAgents -Recurse -Force -ErrorAction SilentlyContinue
}

$temporaryRoot = Join-Path ([System.IO.Path]::GetTempPath()) ('agent-context-setup-test-' + [Guid]::NewGuid().ToString('N'))
$emptyInput = New-Object System.IO.FileStream([System.IO.Path]::GetTempFileName(), [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, ([System.IO.FileShare]'ReadWrite, Delete, Inheritable'), 1, [System.IO.FileOptions]::DeleteOnClose)
$standardInput = Add-Type -Namespace AgentContextSuite -Name StandardInput -PassThru -MemberDefinition @'
[DllImport("kernel32.dll")] public static extern IntPtr GetStdHandle(int handle);
[DllImport("kernel32.dll")] public static extern bool SetStdHandle(int handle, IntPtr value);
'@
$originalInput = $standardInput::GetStdHandle(-10)
Assert-True ($standardInput::SetStdHandle(-10, $emptyInput.SafeFileHandle.DangerousGetHandle())) 'the suite should give its child processes empty standard input'
try {
    New-Item -ItemType Directory -Path $temporaryRoot -Force | Out-Null
    $extensionFixture = Join-Path $temporaryRoot 'manifest-extension-fixture'
    Write-Utf8NoBom -Path (Join-Path $extensionFixture '.agents\manifest.yaml') -Content @"
version: 1
skill_manifests:
  - .agents/repository/*/manifest.yaml
skills:
  - name: alpha
    path: .agents/skills/alpha
    status: mirrored-and-git-sync-enabled
"@
    Write-Utf8NoBom -Path (Join-Path $extensionFixture '.agents\repository\fixture\manifest.yaml') -Content @"
version: 1
skills:
  - name: beta
    path: .agents/skills/beta
    status: mirrored-and-git-sync-enabled
"@
    $extensionEntries = @(& $SetupModule {
        param($ManifestPath, $RepositoryPath)
        Get-ManifestSkillEntries -ManifestPath $ManifestPath -RepositoryPath $RepositoryPath
    } (Join-Path $extensionFixture '.agents\manifest.yaml') $extensionFixture)
    Assert-True ($extensionEntries.Count -eq 2) 'manifest extensions should contribute every skill entry'
    Assert-True ((@($extensionEntries.Name | Sort-Object) -join ',') -eq 'alpha,beta') 'manifest extension skill names should remain discoverable'
    $bracketFixture = Join-Path $temporaryRoot 'manifest [1] fixture'
    Copy-Item -LiteralPath $extensionFixture -Destination $bracketFixture -Recurse
    $bracketEntries = @(& $SetupModule {
        param($ManifestPath, $RepositoryPath)
        Get-ManifestSkillEntries -ManifestPath $ManifestPath -RepositoryPath $RepositoryPath
    } (Join-Path $bracketFixture '.agents\manifest.yaml') $bracketFixture)
    Assert-True ((@($bracketEntries.Name | Sort-Object) -join ',') -eq 'alpha,beta') 'a repository root with wildcard characters should keep its manifest extensions'

    $permissionFixture = Join-Path $temporaryRoot 'permission-fixture'
    Add-FixturePermissionRegistry -Seed $permissionFixture
    $resolveProfile = { param($RepositoryPath) Get-ActivePermissionProfile -RepositoryPath $RepositoryPath }
    Assert-True ((& $SetupModule $resolveProfile $permissionFixture) -eq 'fixture') 'an account without an assignment should get the default permission profile'
    $savedUserName = $env:USERNAME
    try {
        $env:USERNAME = ''
        Assert-True ((& $SetupModule $resolveProfile $permissionFixture) -eq 'fixture') 'an empty USERNAME should fall back like the Python module'
    }
    finally {
        $env:USERNAME = $savedUserName
    }
    $permissionRegistry = Join-Path $permissionFixture '.agents\permissions.json'
    Write-Utf8NoBom -Path $permissionRegistry -Content ((Get-Content -LiteralPath $permissionRegistry -Raw).Replace('"description": "Fixture profile.", ', ''))
    $invalidPermissionsFailed = $false
    try {
        & $SetupModule $resolveProfile $permissionFixture | Out-Null
    }
    catch {
        $invalidPermissionsFailed = $_.Exception.Message.Contains('needs a description')
    }
    Assert-True $invalidPermissionsFailed 'a registry that permission_profiles.py rejects should fail the profile resolution'

    Assert-True ((& $SetupModule { Get-PythonProbeVersion -Output @('Python 3.10.14') }) -eq [version]'3.10') 'the Python probe should read the major and minor version'
    Assert-True ($null -eq (& $SetupModule { Get-PythonProbeVersion -Output @('Python was not found; run without arguments to install') })) 'an unrecognized probe output should give no version'
    $pythonFixture = Join-Path $temporaryRoot 'python-fixture'
    Write-Utf8NoBom -Path (Join-Path $pythonFixture 'python.cmd') -Content "@echo Python 3.10.14`r`n"
    Write-Utf8NoBom -Path (Join-Path $pythonFixture 'py.cmd') -Content "@echo Python 3.12.3`r`n"
    $savedPath = $env:PATH
    try {
        $env:PATH = $pythonFixture
        $pythonChosen = & $SetupModule { $script:PythonCommand = $null; Get-PythonCommand }
        Assert-True (($pythonChosen.Path -eq (Join-Path $pythonFixture 'py.cmd')) -and ((@($pythonChosen.Prefix) -join ' ') -eq '-3')) 'an interpreter older than 3.11 should be skipped for the next candidate'
        Remove-Item -LiteralPath (Join-Path $pythonFixture 'py.cmd')
        $pythonMissing = & $SetupModule {
            param($RepositoryPath)
            $script:PythonCommand = $null
            try {
                Invoke-PythonHelper -RepositoryPath $RepositoryPath -RelativePath 'helper.py' -RequiredBy 'the fixture' -HelperLabel 'Fixture helper' -Arguments @('--version')
            }
            catch {
                $_.Exception.Message
            }
        } $pythonFixture
        Assert-True ($pythonMissing -ceq "Python 3.11 or later is required by the fixture but was not found in PATH. Skipped: $(Join-Path $pythonFixture 'python.cmd') (Python 3.10.14).") 'the missing-Python error should name 3.11 and the skipped interpreter'
    }
    finally {
        $env:PATH = $savedPath
        & $SetupModule { $script:PythonCommand = $null }
    }

    $mergeCommit = 'a' * 40
    $mergeParents = ('b' * 40) + ' ' + ('c' * 40)
    $githubKey = '968479A1AFF927E37D1A566BB5690EEEBB952194'
    $checkedLine = "$mergeCommit|U|$githubKey|$githubKey|$mergeParents"
    $uncheckedLine = "$mergeCommit|E|||$mergeParents"
    $retries = @(@(0, $checkedLine, $null), @(0, $uncheckedLine, $mergeCommit), @(1, $checkedLine, $mergeCommit), @(0, "$mergeCommit|N|||$mergeParents", $mergeCommit))
    foreach ($case in $retries) {
        $retried = & $SetupModule {
            param($Head, $FirstLine, $RetryCode, $RetryLine)
            $keyringsRead = New-Object System.Collections.Generic.List[string]
            function Invoke-GitResult {
                param([string[]]$Arguments)
                if ($Arguments -contains 'merge-base') {
                    return [PSCustomObject]@{ ExitCode = 0; Output = @() }
                }
                $keyringsRead.Add($env:GNUPGHOME)
                if ($keyringsRead.Count -eq 1) {
                    return [PSCustomObject]@{ ExitCode = 0; Output = @($FirstLine) }
                }
                return [PSCustomObject]@{ ExitCode = $RetryCode; Output = @($RetryLine) }
            }
            $unverified = Get-UnverifiedPendingCommit -Path 'unused' -Commit $Head -SignersFile 'unused'
            [PSCustomObject]@{ Unverified = $unverified; Keyrings = $keyringsRead.ToArray() }
        } $mergeCommit $uncheckedLine $case[0] $case[1]
        Assert-True ($retried.Unverified -ceq $case[2]) "a retry that answers '$($case[1])' (exit $($case[0])) should leave '$($case[2])' unverified"
        Assert-True (($retried.Keyrings.Count -eq 2) -and ($retried.Keyrings[1] -cmatch '^/[a-z]/')) 'an unchecked signature should be retried with the MSYS keyring path'
    }

    $signedFixture = Join-Path $temporaryRoot 'signed-head-fixture'
    New-Item -ItemType Directory -Path $signedFixture -Force | Out-Null
    Invoke-TestGit @('-C', $signedFixture, 'init', '-q') | Out-Null
    Invoke-TestGit @('-C', $signedFixture, '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.test', 'commit', '-q', '--allow-empty', '-m', 'fixture') | Out-Null
    $signedHead = (Invoke-TestGit @('-C', $signedFixture, 'rev-parse', 'HEAD') | Select-Object -First 1).Trim()
    $signedCheck = { param($Path, $Commit) Test-FetchedHeadSigned -Path $Path -Commit $Commit }
    Assert-True ($null -eq (& $SetupModule $signedCheck $signedFixture $signedHead).Verified) 'a checkout without an allowed signers file should verify nothing'
    Invoke-TestGit @('-C', $signedFixture, 'config', 'agentcontext.allowedSignersFile', (Join-Path $signedFixture 'absent-signers')) | Out-Null
    Assert-True ((& $SetupModule $signedCheck $signedFixture $signedHead).Verified -eq $false) 'a missing allowed signers file should refuse the fetched head'
    Set-Content -LiteralPath (Join-Path $signedFixture 'signers') -Value 'fixture@example.test ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeFakeFakeFakeFakeFakeFakeFakeFakeFakeFake'
    Invoke-TestGit @('-C', $signedFixture, 'config', 'agentcontext.allowedSignersFile', (Join-Path $signedFixture 'signers')) | Out-Null
    Assert-True ((& $SetupModule $signedCheck $signedFixture $signedHead).Verified -eq $false) 'an unsigned fetched head should be refused once signers are configured'

    $machineGnuPgHome = $env:GNUPGHOME
    $mergedBatch = '0cf9c0fa1cd6e1f77346330c52a91c44d0647295'
    $repositoryObjects = (Invoke-TestGit @('-C', $RepositoryRoot, 'rev-parse', '--path-format=absolute', '--git-path', 'objects') | Select-Object -First 1).Trim()
    Write-Utf8NoBom -Path (Join-Path $signedFixture '.git\objects\info\alternates') -Content "$repositoryObjects`n"
    $scratchKeyring = Join-Path $temporaryRoot 'scratch-keyring'
    $emptyKeyring = Join-Path $temporaryRoot 'empty-keyring'
    New-Item -ItemType Directory -Path $scratchKeyring, $emptyKeyring -Force | Out-Null
    $armoredKey = [System.IO.File]::ReadAllText((Join-Path $RepositoryRoot 'setup\shared\github-web-flow.asc')).Replace("`r`n", "`n")
    $keyBody = (($armoredKey -split "`n`n", 2)[1] -split "`n=", 2)[0]
    [System.IO.File]::WriteAllBytes((Join-Path $scratchKeyring 'pubring.gpg'), [System.Convert]::FromBase64String($keyBody))
    $env:GNUPGHOME = $scratchKeyring
    try { Invoke-TestGit @('-C', $signedFixture, 'verify-commit', $mergedBatch) | Out-Null; $msysGpg = $false } catch { $msysGpg = $true }
    if ($msysGpg) {
        $scratchKeyring = '/' + $scratchKeyring.Substring(0, 1).ToLowerInvariant() + $scratchKeyring.Substring(2).Replace('\', '/')
        $emptyKeyring = '/' + $emptyKeyring.Substring(0, 1).ToLowerInvariant() + $emptyKeyring.Substring(2).Replace('\', '/')
    }
    $env:GNUPGHOME = $emptyKeyring
    Invoke-TestGit @('-C', $signedFixture, 'config', '--local', 'agentcontext.syncSignaturePolicy', 'warn') | Out-Null
    $signedSync = {
        param($Path, $Local, $Fetched, [bool]$SyncMode)
        Invoke-GitResult -Arguments @('-C', $Path, 'update-ref', 'HEAD', $Local) | Out-Null
        Test-FetchedHeadSigned -Path $Path -Commit $Fetched -SyncMode:$SyncMode
    }
    $signingKey = Join-Path $temporaryRoot 'signing-key'
    $keyScript = Join-Path $temporaryRoot 'signing-key.sh'
    Write-Utf8NoBom -Path $keyScript -Content "ssh-keygen -q -t ed25519 -N '' -f `"`$1`"`n"
    Invoke-TestGit @('-c', "alias.fixture-key=!sh '$($keyScript.Replace('\', '/'))'", 'fixture-key', $signingKey.Replace('\', '/')) | Out-Null
    $signedCommit = (Invoke-TestGit @(
        '-C', $signedFixture, '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.test', '-c', 'gpg.format=ssh',
        '-c', "user.signingkey=$signingKey", 'commit-tree', '-S', '-p', '1028f64a3', '-m', 'signed', '1028f64a3^{tree}'
    ) | Select-Object -First 1).Trim()
    Invoke-TestGit @('-C', $signedFixture, 'update-ref', 'HEAD', '1028f64a3^') | Out-Null
    $pendingCheck = { param($Path, $Commit, $Signers) Get-UnverifiedPendingCommit -Path $Path -Commit $Commit -SignersFile $Signers }
    $fixtureSigners = Join-Path $signedFixture 'signers'
    Assert-True ((& $SetupModule $pendingCheck $signedFixture $signedCommit $fixtureSigners) -ceq $signedCommit) 'a signature of an unknown key should stay unverified'
    $pendingSigners = Join-Path $temporaryRoot 'pending-signers'
    Write-Utf8NoBom -Path $pendingSigners -Content "fixture@example.test $([System.IO.File]::ReadAllText("$signingKey.pub"))"
    Assert-True ($null -eq (& $SetupModule $pendingCheck $signedFixture $signedCommit $pendingSigners)) 'an allowed signature should cover the history under it'
    Invoke-TestGit @('-C', $signedFixture, 'config', 'agentcontext.allowedSignersFile', $pendingSigners) | Out-Null
    Assert-True ((& $SetupModule $signedCheck $signedFixture $signedCommit).Verified -eq $true) 'strict setup should accept a head signed by an allowed SSH key'
    Invoke-TestGit @('-C', $signedFixture, 'config', 'agentcontext.allowedSignersFile', $fixtureSigners) | Out-Null
    $savedGnuPgHome = $env:GNUPGHOME
    $githubMerge = & $SetupModule $signedSync $signedFixture "$mergedBatch^1" $mergedBatch $true
    Assert-True ($githubMerge.Verified -eq $true) 'advisory sync should accept a merge that GitHub signed'
    Assert-True ($env:GNUPGHOME -ceq $savedGnuPgHome) 'the GitHub check should restore GNUPGHOME'
    $strictMerge = & $SetupModule $signedSync $signedFixture "$mergedBatch^1" $mergedBatch $false
    Assert-True (($strictMerge.Verified -eq $false) -and (-not $strictMerge.Advisory)) 'strict setup should refuse a merge that GitHub signed'
    $directPush = (Invoke-TestGit @('-C', $signedFixture, 'rev-parse', '1028f64a3') | Select-Object -First 1).Trim()
    $mergeOverPush = (Invoke-TestGit @('-C', $signedFixture, 'rev-parse', '05408a63c') | Select-Object -First 1).Trim()
    $hiddenPush = & $SetupModule $signedSync $signedFixture "$directPush^" $mergeOverPush $true
    Assert-True ($hiddenPush.Advisory -and ($hiddenPush.Detail -like "commit $($directPush.Substring(0, 12)) *")) 'an unsigned direct push under a GitHub merge should keep the warning'
    $forgedContent = Join-Path $temporaryRoot 'forged-merge'
    $mergeLines = Invoke-TestGit @('-C', $signedFixture, 'cat-file', 'commit', $mergedBatch)
    Write-Utf8NoBom -Path $forgedContent -Content ((($mergeLines -join "`n") -replace 'integration batch 2', 'integration batch 3') + "`n")
    $forgedMerge = (Invoke-TestGit @('-C', $signedFixture, 'hash-object', '-t', 'commit', '-w', $forgedContent) | Select-Object -First 1).Trim()
    Assert-True ((& $SetupModule $signedSync $signedFixture "$mergedBatch^1" $forgedMerge $true).Advisory) 'a changed GitHub merge should keep the warning'
    try {
        $env:GNUPGHOME = $scratchKeyring
        Invoke-TestGit @('-C', $signedFixture, 'verify-commit', $mergedBatch) | Out-Null
        $keyringMerge = & $SetupModule $signedSync $signedFixture "$mergedBatch^1" $mergedBatch $false
        $keyringPush = & $SetupModule $signedSync $signedFixture "$directPush^" $mergeOverPush $true
    }
    finally {
        $env:GNUPGHOME = $savedGnuPgHome
    }
    Assert-True (($keyringMerge.Verified -eq $false) -and (-not $keyringMerge.Advisory)) 'strict setup should refuse a head signed by an OpenPGP key of the keyring'
    Assert-True ($keyringPush.Advisory -and ($keyringPush.Detail -like "commit $($directPush.Substring(0, 12)) *")) 'an OpenPGP key of the keyring should not hide a direct push'
    $env:GNUPGHOME = $machineGnuPgHome

    $requiredFixture = Join-Path $temporaryRoot 'required-fixture'
    $requiredRegistry = Join-Path $requiredFixture 'setup\required\environment.json'
    $requiredWarning = { param($RepositoryPath) Get-RequiredEnvironmentWarning -RepositoryPath $RepositoryPath }
    New-Item -ItemType Directory -Path $requiredFixture -Force | Out-Null
    Assert-True ($null -eq (& $SetupModule $requiredWarning $requiredFixture)) 'a checkout without the required-variable registry should have no warning'
    $requiredName = 'AGENT_CONTEXT_TEST_' + [Guid]::NewGuid().ToString('N')
    Write-Utf8NoBom -Path $requiredRegistry -Content "{`"variables`": [{`"name`": `"$requiredName`"}]}`n"
    Assert-True ((& $SetupModule $requiredWarning $requiredFixture) -ceq "Required environment variables are not set: $requiredName. Run the 'required:env' script (setup/required/set-user-environment.ps1).") 'an unset required variable should be named as the Python validator names it'
    [Environment]::SetEnvironmentVariable($requiredName, 'fixture', 'Process')
    try {
        Assert-True ($null -eq (& $SetupModule $requiredWarning $requiredFixture)) 'a required variable set in the process should not be warned about'
    }
    finally {
        [Environment]::SetEnvironmentVariable($requiredName, $null, 'Process')
    }
    Write-Utf8NoBom -Path $requiredRegistry -Content "{`"names`": []}`n"
    Assert-True ((& $SetupModule $requiredWarning $requiredFixture) -ceq 'The required environment variables could not be checked: setup\required\environment.json has no "variables" list.') 'a registry without a variables list should be a warning'
    Write-Utf8NoBom -Path $requiredRegistry -Content "{`"variables`": [{`"name`": `" `"}, {`"name`": `"$requiredName`"}]}`n"
    Assert-True ((& $SetupModule $requiredWarning $requiredFixture) -ceq 'The required environment variables could not be checked: setup\required\environment.json: every variable needs a name.') 'a blank variable name should be a warning'

    $seed = Join-Path $temporaryRoot 'seed'
    $remote = Join-Path $temporaryRoot 'remote.git'
    $checkout = Join-Path $temporaryRoot 'checkout'
    $agents = Join-Path $temporaryRoot 'user\.agents'
    $codex = Join-Path $temporaryRoot 'user\.codex'
    $claude = Join-Path $temporaryRoot 'user\.claude'
    $copilot = Join-Path $temporaryRoot 'user\.copilot'

    New-Item -ItemType Directory -Path $seed -Force | Out-Null
    Invoke-TestGit @('init', $seed) | Out-Null
    Invoke-TestGit @('-C', $seed, 'checkout', '-b', 'main') | Out-Null
    Invoke-TestGit @('-C', $seed, 'config', 'user.name', 'WBLD4A') | Out-Null
    Invoke-TestGit @('-C', $seed, 'config', 'user.email', 'fixture@example.invalid') | Out-Null
    Set-FixtureRepositoryContent -Seed $seed -SkillNames @('alpha', 'beta')
    Add-FixtureBootstrapFiles -Seed $seed
    Invoke-TestGit @('-C', $seed, 'add', '.') | Out-Null
    Invoke-TestGit @('-C', $seed, 'commit', '-m', 'fixture: initial setup resources') | Out-Null
    Invoke-TestGit @('init', '--bare', $remote) | Out-Null
    Invoke-TestGit @('-C', $seed, 'remote', 'add', 'origin', $remote) | Out-Null
    Invoke-TestGit @('-C', $seed, 'push', '-u', 'origin', 'main') | Out-Null

    New-Item -ItemType Directory -Path (Join-Path $agents 'skills\alpha') -Force | Out-Null
    Write-Utf8NoBom -Path (Join-Path $agents 'skills\alpha\user.txt') -Content "stale user content`n"
    New-Item -ItemType Directory -Path (Join-Path $agents 'skills\user-owned') -Force | Out-Null
    Write-Utf8NoBom -Path (Join-Path $agents 'skills\user-owned\SKILL.md') -Content "user owned`n"
    Write-Utf8NoBom -Path (Join-Path $codex 'AGENTS.md') -Content "codex sentinel`n"
    Write-Utf8NoBom -Path (Join-Path $codex 'config.toml') -Content "approval_policy = 'never'`n"
    Write-Utf8NoBom -Path (Join-Path $claude 'CLAUDE.md') -Content "claude sentinel`n"
    Write-Utf8NoBom -Path (Join-Path $claude 'settings.json') -Content "{}`n"
    Write-Utf8NoBom -Path (Join-Path $copilot 'instructions\COPILOT.md.instructions.md') -Content "---`napplyTo: '**'`n---`n`ncopilot sentinel`n"
    Write-Utf8NoBom -Path (Join-Path $copilot 'settings.json') -Content "{}`n"

    $setGitVersion = { param($Version) Set-Item -Path Function:script:Get-GitVersion -Value ({ [version]$Version }.GetNewClosure()) }
    $realGitVersion = & $SetupModule { (Get-Item Function:Get-GitVersion).ScriptBlock }
    $realGitRunsMonitor = & $SetupModule { $null -eq (Get-FsmonitorWarning -Version (Get-GitVersion)) }
    & $SetupModule $setGitVersion '2.47.1'
    $first = Invoke-AgentContextSetup `
        -Clients @('Codex', 'Claude', 'Copilot') `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $agents `
        -CodexHome $codex `
        -ClaudeHome $claude `
        -CopilotHome $copilot `
        -SkillInstallMode Mirror `
        -ClaudeNativeSkills Enable `
        -ReplaceExistingSkills

    Assert-True ($first.status -eq 'passed') 'the first all-client setup should pass'
    Assert-True ($first.installedSkillCount -eq 2) 'the first setup should report two installed skills'
    Assert-True ((Invoke-TestGit @('-C', $checkout, 'config', '--local', '--get', 'core.fsmonitor')) -eq 'true') 'setup should enable fsmonitor'
    Assert-True (@($first.warnings | Where-Object { $_ -like '*core.fsmonitor*' }).Count -eq 0) 'a recent Git should produce no fsmonitor warning'
    $setupMonitor = & $SetupModule { param($Path) (Invoke-GitResult -Arguments @('-C', $Path, 'config', '--get', 'core.fsmonitor')).Output -join '' } $checkout
    Assert-True ($setupMonitor -eq 'false') 'the Git commands of the setup should run without fsmonitor'
    Assert-True ((Invoke-TestGit @('-C', $checkout, 'config', '--local', '--get', 'core.untrackedCache')) -eq 'true') 'setup should enable the untracked cache'
    $monitorWorktree = Join-Path $temporaryRoot 'monitor-worktree'
    Invoke-TestGit @('-C', $checkout, '-c', 'core.fsmonitor=false', 'worktree', 'add', '--detach', $monitorWorktree, 'HEAD') | Out-Null
    Assert-True ((Invoke-TestGit @('-C', $monitorWorktree, 'config', '--get', 'core.fsmonitor')) -eq 'true') 'linked worktree should inherit fsmonitor'
    Assert-True ((Invoke-TestGit @('-C', $monitorWorktree, 'config', '--get', 'core.untrackedCache')) -eq 'true') 'linked worktree should inherit the untracked cache'
    if ($realGitRunsMonitor) {
        $monitorFailure = $null
        try {
            Invoke-TestGit @('-C', $monitorWorktree, 'status', '--porcelain') | Out-Null
        }
        catch {
            $monitorFailure = $_
            throw
        }
        finally {
            try {
                Invoke-TestGit @('-C', $monitorWorktree, 'fsmonitor--daemon', 'stop') | Out-Null
            }
            catch {
                if ($null -eq $monitorFailure) { throw }
                Write-Warning "Fixture monitor cleanup failed: $_"
            }
        }
    }
    Invoke-TestGit @('-C', $checkout, '-c', 'core.fsmonitor=false', 'worktree', 'remove', $monitorWorktree) | Out-Null
    Assert-True (-not (Test-Path -LiteralPath $monitorWorktree)) 'a monitored worktree should be removable after stopping its daemon'
    Assert-True (@(Get-SkillBackupItems (Join-Path $agents 'skills\alpha')).Count -eq 1) 'the stale alpha directory should be backed up exactly once'
    Assert-True (Test-Path -LiteralPath (Join-Path $agents 'skills\user-owned\SKILL.md')) 'an unrelated user skill should be preserved'
    Assert-True ((Get-Content -LiteralPath (Join-Path $codex 'config.toml') -Raw) -eq "approval_policy = 'never'`n") 'Codex settings should be byte-preserved'
    Assert-True ((Get-Content -LiteralPath (Join-Path $claude 'settings.json') -Raw) -eq "{}`n") 'Claude settings should be byte-preserved'
    Assert-True ((Get-Content -LiteralPath (Join-Path $copilot 'settings.json') -Raw) -eq "{}`n") 'Copilot settings should be byte-preserved'
    Assert-True ((Get-Content -LiteralPath (Join-Path $codex 'AGENTS.md') -Raw).Contains('codex sentinel')) 'Codex native instructions should retain unrelated text'
    Assert-True ((Get-Content -LiteralPath (Join-Path $claude 'CLAUDE.md') -Raw).Contains('claude sentinel')) 'Claude native instructions should retain unrelated text'
    Assert-True ((Get-Content -LiteralPath (Join-Path $copilot 'instructions\COPILOT.md.instructions.md') -Raw).Contains('copilot sentinel')) 'Copilot personal instructions should retain unrelated text and frontmatter'
    Assert-True (Test-Path -LiteralPath (Join-Path $claude 'skills\alpha\SKILL.md')) 'Claude native discovery should expose repository skills when enabled'

    $sourceMoveAgents = Join-Path $temporaryRoot 'source-move-user\.agents'
    $sourceMoveCodex = Join-Path $temporaryRoot 'source-move-user\.codex'
    New-Item -ItemType Directory -Path (Join-Path $sourceMoveAgents 'skills\user-owned') -Force | Out-Null
    Write-Utf8NoBom -Path (Join-Path $sourceMoveAgents 'skills\user-owned\SKILL.md') -Content "user owned`n"
    & $SetupModule $setGitVersion '2.47.0'
    $sourceMoveInitial = Invoke-AgentContextSetup `
        -Clients Codex `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $sourceMoveAgents `
        -CodexHome $sourceMoveCodex `
        -ClaudeHome (Join-Path $temporaryRoot 'source-move-user\.claude') `
        -CopilotHome (Join-Path $temporaryRoot 'source-move-user\.copilot') `
        -SkillInstallMode Junction `
        -SkipRepositoryUpdate
    & $SetupModule { param($Block) Set-Item -Path Function:script:Get-GitVersion -Value $Block } $realGitVersion
    Assert-True ($sourceMoveInitial.status -eq 'passed') 'the source-move junction baseline should pass'
    Assert-True ((Invoke-TestGit @('-C', $checkout, 'config', '--local', '--get', 'core.fsmonitor')) -eq 'false') 'setup should turn fsmonitor off with an old Git'
    Assert-True (@($sourceMoveInitial.warnings | Where-Object { $_ -like 'Git 2.47.0 is too old*Update Git*' }).Count -eq 1) 'validation should warn once about an old Git'
    $sourceMoveAlpha = Join-Path $sourceMoveAgents 'skills\alpha'
    $sourceMoveFlatTarget = & $SetupModule {
        param($Path)
        Get-JunctionTarget -Item (Get-Item -LiteralPath $Path -Force) -LinkPath $Path
    } $sourceMoveAlpha
    Assert-True ([string]::Equals(
        $sourceMoveFlatTarget,
        [System.IO.Path]::GetFullPath((Join-Path $checkout '.agents\skills\alpha')),
        [System.StringComparison]::OrdinalIgnoreCase
    )) 'the source-move baseline should target the original flat source'

    $freshCopilotAgents = Join-Path $temporaryRoot 'fresh-copilot-user\.agents'
    $freshCopilotHome = Join-Path $temporaryRoot 'fresh-copilot-user\.copilot'
    $freshCopilotResult = Invoke-AgentContextSetup `
        -Clients Copilot `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $freshCopilotAgents `
        -CodexHome (Join-Path $temporaryRoot 'fresh-copilot-user\.codex') `
        -ClaudeHome (Join-Path $temporaryRoot 'fresh-copilot-user\.claude') `
        -CopilotHome $freshCopilotHome `
        -SkillInstallMode Mirror `
        -SkipRepositoryUpdate
    Assert-True ($freshCopilotResult.status -eq 'passed') 'fresh Copilot setup should pass'
    $freshCopilotInstructions = Get-Content -LiteralPath (Join-Path $freshCopilotHome 'instructions\COPILOT.md.instructions.md') -Raw
    Assert-True ($freshCopilotInstructions.StartsWith("---`r`napplyTo: '**'`r`n---")) 'fresh Copilot instructions should receive globally applicable activation frontmatter'

    $defaultHomes = @{
        RepositoryUrl = $remote
        RepositoryPath = $checkout
        AgentsPath = $freshCopilotAgents
        CodexHome = (Join-Path $temporaryRoot 'fresh-copilot-user\.codex')
        ClaudeHome = (Join-Path $temporaryRoot 'fresh-copilot-user\.claude')
        CopilotHome = $freshCopilotHome
        AntigravityHome = (Join-Path $temporaryRoot 'fresh-copilot-user\.gemini\config')
        SkillInstallMode = 'Mirror'
        ClaudeSettingsSync = 'Unchanged'
        CodexConfigSync = 'Unchanged'
        SkipRepositoryUpdate = $true
    }
    $recordedDefault = & (Join-Path $RepositoryRoot 'setup\setup-local-agents.ps1') @defaultHomes -NoPause -PassThru
    Assert-True ((@($recordedDefault.clients) -join ',') -eq 'Codex,Claude,Copilot') 'a setup without clients should keep a recorded optional client selected'
    foreach ($name in @('AgentsPath', 'CodexHome', 'ClaudeHome', 'CopilotHome', 'AntigravityHome')) {
        $defaultHomes[$name] = $defaultHomes[$name].Replace('fresh-copilot-user', 'default-user')
    }
    $freshDefault = Invoke-AgentContextSetup @defaultHomes
    Assert-True ((@($freshDefault.clients) -join ',') -eq 'Codex,Claude') 'a first setup without clients should select Codex and Claude'
    Assert-True (-not (Test-Path -LiteralPath $defaultHomes.CopilotHome)) 'a first setup without clients should not create a Copilot home'
    Assert-True (-not (Test-Path -LiteralPath $defaultHomes.AntigravityHome)) 'a first setup without clients should not create an Antigravity home'

    $antigravityAgents = Join-Path $temporaryRoot 'antigravity-user\.agents'
    $antigravityHome = Join-Path $temporaryRoot 'antigravity-user\.gemini\config'
    $antigravitySkills = Join-Path $antigravityHome 'skills.json'
    $antigravityRules = Join-Path $antigravityHome 'GEMINI.md'
    $userSkills = '{"entries":[{"path":"personal","exclude":["private"]}],"inherits":[{"path":"C:/skills.json"}]}'
    Write-Utf8NoBom -Path $antigravitySkills -Content $userSkills
    Write-Utf8NoBom -Path $antigravityRules -Content "# Personal rules`n"
    $antigravitySetup = @{
        Clients = 'Antigravity'
        RepositoryUrl = $remote
        RepositoryPath = (Join-Path $temporaryRoot 'antigravity-user\agent-context')
        AgentsPath = $antigravityAgents
        ClaudeHome = (Join-Path $temporaryRoot 'antigravity-user\.claude')
        AntigravityHome = $antigravityHome
        SkillInstallMode = 'Mirror'
        NoPause = $true
        PassThru = $true
    }
    $antigravityResult = & (Join-Path $RepositoryRoot 'setup\setup-local-agents.ps1') @antigravitySetup
    Assert-True ($antigravityResult.status -eq 'passed') 'Antigravity setup should pass'
    $discovery = Get-Content -LiteralPath $antigravitySkills -Raw | ConvertFrom-Json
    Assert-True ($discovery.entries.Count -eq 2) 'Antigravity setup should add the shared directory once'
    Assert-True ($discovery.entries[1].path -eq (Join-Path $antigravityAgents 'skills')) 'Antigravity should discover the shared skills'
    Assert-True ($discovery.entries[0].exclude[0] -eq 'private') 'Antigravity setup should preserve entry filters'
    Assert-True ($discovery.inherits[0].path -eq 'C:/skills.json') 'Antigravity setup should preserve inherited manifests'
    $rules = Get-Content -LiteralPath $antigravityRules -Raw
    Assert-True ($rules.StartsWith("# Personal rules`n")) 'Antigravity setup should preserve personal rules'
    Assert-True ($rules.Contains('--runtime-profile antigravity-local') -and (-not $rules.Contains('{{'))) 'Antigravity setup should render its scoped bootstrap'
    $unchangedDiscovery = Get-Content -LiteralPath $antigravitySkills -Raw
    $null = & (Join-Path $RepositoryRoot 'setup\setup-local-agents.ps1') @antigravitySetup
    Assert-True ((Get-Content -LiteralPath $antigravitySkills -Raw) -ceq $unchangedDiscovery) 'Antigravity setup should be idempotent'
    [IO.File]::WriteAllBytes($antigravityRules, [byte[]]@())
    $repairedRules = & (Join-Path $RepositoryRoot 'setup\setup-local-agents.ps1') @antigravitySetup
    Assert-True ($repairedRules.status -eq 'passed') 'Antigravity setup should populate an empty instruction file'
    Write-Utf8NoBom -Path $antigravitySkills -Content $userSkills
    $drift = Test-AgentContextSetup -RepositoryPath $antigravitySetup.RepositoryPath -AgentsPath $antigravityAgents -ClaudeHome $antigravitySetup.ClaudeHome -AntigravityHome $antigravityHome
    Assert-True ($drift.status -eq 'failed') 'Antigravity validation should detect a missing shared entry'
    Assert-True (($drift.errors -join ' ') -match 'Missing unrestricted Antigravity skills entry') 'Antigravity validation should identify discovery drift'

    $SetupModule = Get-Module AgentContext.Setup

    $cacheAgents = Join-Path $temporaryRoot 'bytecode-user\.agents'
    $cacheClaude = Join-Path $temporaryRoot 'bytecode-user\.claude'
    $cacheHomes = @{
        RepositoryPath = $checkout
        AgentsPath = $cacheAgents
        CodexHome = (Join-Path $temporaryRoot 'bytecode-user\.codex')
        ClaudeHome = $cacheClaude
        CopilotHome = (Join-Path $temporaryRoot 'bytecode-user\.copilot')
    }
    $cacheScripts = Join-Path $checkout '.agents\skills\alpha\scripts'
    $cacheExclude = Join-Path $checkout '.git\info\exclude'
    $previousCacheExclude = [System.IO.File]::ReadAllBytes($cacheExclude)
    try {
        Write-Utf8NoBom -Path $cacheExclude -Content "__pycache__/`n*.py[co]*`n*.PYC`nsecret.txt`n"
        Invoke-TestGit @('-C', $checkout, 'config', 'core.quotePath', 'true') | Out-Null
        Write-Utf8NoBom -Path (Join-Path $cacheScripts '__pycache__\tool.cpython-312.pyc') -Content "bytecode`n"
        Write-Utf8NoBom -Path (Join-Path $cacheScripts 'tool.pyc') -Content "bytecode`n"
        $unicodeCache = Join-Path $cacheScripts (([string][char]0xe9) + '.pyc')
        Write-Utf8NoBom -Path $unicodeCache -Content "bytecode`n"
        Write-Utf8NoBom -Path (Join-Path $cacheScripts 'upper.PYC') -Content "bytecode`n"
        & $SetupModule { param($Path) Assert-NoIgnoredManagedSourceFiles -RepositoryPath $Path } $checkout
        $lookalikes = @('secret.txt', 'secret.pyc.txt', '.pyc', (([string][char]0xe9) + '.pyc.txt'))
        if ([System.IO.Path]::DirectorySeparatorChar -eq '/') {
            $lookalikes += 'secret.pyc '
        }
        foreach ($name in $lookalikes) {
            $ignoredPath = Join-Path $cacheScripts $name
            Write-Utf8NoBom -Path $ignoredPath -Content "ignored`n"
            try {
                $refused = $false
                try {
                    & $SetupModule { param($Path) Assert-NoIgnoredManagedSourceFiles -RepositoryPath $Path } $checkout
                }
                catch {
                    $refused = $_.Exception.Message.Contains('Ignored files exist under the managed skill source')
                }
                Assert-True $refused "ignored non-cache content must be refused: $name"
            }
            finally {
                Remove-Item -LiteralPath $ignoredPath -Force
            }
        }
        Remove-Item -LiteralPath (Join-Path $cacheScripts 'upper.PYC') -Force
    }
    finally {
        [System.IO.File]::WriteAllBytes($cacheExclude, $previousCacheExclude)
    }
    $cacheInstall = Invoke-AgentContextSetup @cacheHomes -Clients Claude -RepositoryUrl $remote -SkillInstallMode Mirror -ClaudeNativeSkills Enable -SkipRepositoryUpdate -AllowUnrelatedLocalChanges
    Assert-True ($cacheInstall.status -eq 'passed') "a mirror install beside a bytecode cache should pass: $(@($cacheInstall.errors) -join '; ')"
    $global:PlaywrightNoNpmCalls = [System.Collections.Generic.List[string]]::new()
    & $SetupModule { $script:RealGetNextPlaywrightWarnings = ${function:Get-NextPlaywrightWarnings}; function script:Get-NextPlaywrightWarnings { param($RepositoryPath, $AgentsPath, $Action, [switch]$NoNpm) $global:PlaywrightNoNpmCalls.Add("$Action $([bool]$NoNpm)"); @() } }
    try {
        $null = Invoke-AgentContextSetup @cacheHomes -Clients Claude -RepositoryUrl $remote -SkillInstallMode Mirror -ClaudeNativeSkills Enable -SkipRepositoryUpdate -AllowUnrelatedLocalChanges
        $null = Invoke-AgentContextSetup @cacheHomes -Clients Claude -RepositoryUrl $remote -SkillInstallMode Mirror -ClaudeNativeSkills Enable -SkipRepositoryUpdate -SkipNextPlaywrightInstall -AllowUnrelatedLocalChanges
    }
    finally {
        & $SetupModule { Set-Item -Path function:script:Get-NextPlaywrightWarnings -Value $script:RealGetNextPlaywrightWarnings }
    }
    Assert-True ((@($global:PlaywrightNoNpmCalls | Where-Object { $_ -like "install *" }) -join ",") -eq "install False,install True") "a setup run should install Playwright and a session-start run should not: $($global:PlaywrightNoNpmCalls -join ',')"
    Remove-Variable -Name PlaywrightNoNpmCalls -Scope Global
    foreach ($cacheMirror in @((Join-Path $cacheAgents 'skills\alpha'), (Join-Path $cacheClaude 'skills\alpha'))) {
        Assert-True ((Get-Item -LiteralPath $cacheMirror -Force).LinkType -ne 'Junction') "the bytecode fixture should install a mirror: $cacheMirror"
        Assert-True (@(Get-ChildItem -LiteralPath $cacheMirror -Recurse -Force -File | Where-Object { $_.FullName.Contains('__pycache__') -or ($_.Extension -in @('.pyc', '.pyo')) }).Count -eq 0) "the mirror should leave out bytecode caches: $cacheMirror"
    }
    Remove-Item -LiteralPath $cacheScripts -Recurse -Force
    $cacheRemoved = Test-AgentContextSetup @cacheHomes -Clients Claude -AllowUnrelatedLocalChanges
    Assert-True ($cacheRemoved.status -eq 'passed') "tolerant validation should pass after a bytecode cache is removed: $(@($cacheRemoved.errors) -join '; ')"
    Write-Utf8NoBom -Path (Join-Path $cacheScripts '__pycache__\tool.cpython-312.pyc') -Content "bytecode`n"
    Write-Utf8NoBom -Path (Join-Path $cacheScripts 'tool.pyo') -Content "bytecode`n"
    Write-Utf8NoBom -Path (Join-Path $cacheClaude 'skills\alpha\references\__pycache__\details.cpython-312.pyc') -Content "bytecode`n"
    $cacheAdded = Test-AgentContextSetup @cacheHomes -Clients Claude -AllowUnrelatedLocalChanges
    Assert-True ($cacheAdded.status -eq 'passed') "tolerant validation should pass after a bytecode cache appears: $(@($cacheAdded.errors) -join '; ')"
    Remove-Item -LiteralPath $cacheScripts -Recurse -Force
    $cacheShared = Join-Path $cacheAgents 'skills\alpha'
    Write-Utf8NoBom -Path (Join-Path $cacheShared 'scripts\__pycache__\tool.cpython-312.pyc') -Content "bytecode`n"
    $cacheRecorded = & $SetupModule {
        param($Root)
        (Get-TreeDigest -Root $Root -ExcludeName $script:ManagedMarkerName -IncludeBytecodeCaches).Sha256
    } $cacheShared
    $cacheRecordedMatches = & $SetupModule {
        param($Root, $Recorded)
        Test-RecordedTreeDigest -Root $Root -Recorded $Recorded
    } $cacheShared $cacheRecorded
    Assert-True ([bool]$cacheRecordedMatches) 'a mirror whose recorded digest covers copied bytecode caches should count as unmodified'
    Write-Utf8NoBom -Path (Join-Path $cacheShared 'references\details.txt') -Content "user edit`n"
    $cacheEditedMatches = & $SetupModule {
        param($Root, $Recorded)
        Test-RecordedTreeDigest -Root $Root -Recorded $Recorded
    } $cacheShared $cacheRecorded
    Assert-True (-not [bool]$cacheEditedMatches) 'an edited mirror whose recorded digest covers bytecode caches should not count as unmodified'

    $legacyAdapterAgents = Join-Path $temporaryRoot 'legacy-adapter-user\.agents'
    $legacyAdapterCodex = Join-Path $temporaryRoot 'legacy-adapter-user\.codex'
    $legacyAdapterClaude = Join-Path $temporaryRoot 'legacy-adapter-user\.claude'
    $legacyAdapterCopilot = Join-Path $temporaryRoot 'legacy-adapter-user\.copilot'
    $legacyStart = '<!-- BEGIN WBLD4A AGENT-CONTEXT MANAGED BLOCK -->'
    $legacyEnd = '<!-- END WBLD4A AGENT-CONTEXT MANAGED BLOCK -->'
    Write-Utf8NoBom -Path (Join-Path $legacyAdapterCodex 'AGENTS.md') -Content "codex legacy sentinel`n`n$legacyStart`nlegacy codex instructions`n$legacyEnd`n"
    Write-Utf8NoBom -Path (Join-Path $legacyAdapterClaude 'CLAUDE.md') -Content "claude legacy sentinel`n`n$legacyStart`nlegacy claude instructions`n$legacyEnd`n"
    Write-Utf8NoBom -Path (Join-Path $legacyAdapterCopilot 'instructions\COPILOT.md.instructions.md') -Content "copilot legacy sentinel`n`n$legacyStart`nlegacy copilot instructions`n$legacyEnd`n"
    $legacyAdapterResult = Invoke-AgentContextSetup `
        -Clients @('Codex', 'Claude', 'Copilot') `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $legacyAdapterAgents `
        -CodexHome $legacyAdapterCodex `
        -ClaudeHome $legacyAdapterClaude `
        -CopilotHome $legacyAdapterCopilot `
        -SkillInstallMode Mirror `
        -SkipRepositoryUpdate
    Assert-True ($legacyAdapterResult.status -eq 'passed') 'Codex, Claude, and Copilot legacy managed blocks should migrate successfully'
    $legacyCodexInstructions = Get-Content -LiteralPath (Join-Path $legacyAdapterCodex 'AGENTS.md') -Raw
    $legacyClaudeInstructions = Get-Content -LiteralPath (Join-Path $legacyAdapterClaude 'CLAUDE.md') -Raw
    $legacyCopilotInstructions = Get-Content -LiteralPath (Join-Path $legacyAdapterCopilot 'instructions\COPILOT.md.instructions.md') -Raw
    Assert-True ($legacyCodexInstructions.Contains('codex legacy sentinel')) 'Codex legacy migration should preserve unrelated instruction text'
    Assert-True ($legacyClaudeInstructions.Contains('claude legacy sentinel')) 'Claude legacy migration should preserve unrelated instruction text'
    Assert-True ($legacyCopilotInstructions.Contains('copilot legacy sentinel')) 'Copilot legacy migration should preserve unrelated instruction text'
    Assert-True (-not $legacyCodexInstructions.Contains($legacyStart)) 'Codex legacy migration should remove the generic managed block'
    Assert-True (-not $legacyClaudeInstructions.Contains($legacyStart)) 'Claude legacy migration should remove the generic managed block'
    Assert-True (-not $legacyCopilotInstructions.Contains($legacyStart)) 'Copilot legacy migration should remove the generic managed block'
    Assert-True ($legacyCodexInstructions.Contains('<!-- BEGIN WBLD4A AGENT-CONTEXT CODEX MANAGED BLOCK -->')) 'Codex legacy migration should install the client-qualified block'
    Assert-True ($legacyClaudeInstructions.Contains('<!-- BEGIN WBLD4A AGENT-CONTEXT CLAUDE MANAGED BLOCK -->')) 'Claude legacy migration should install the client-qualified block'
    Assert-True ($legacyCopilotInstructions.Contains('<!-- BEGIN WBLD4A AGENT-CONTEXT COPILOT MANAGED BLOCK -->')) 'Copilot legacy migration should install the client-qualified block'

    Write-Utf8NoBom `
        -Path (Join-Path $legacyAdapterCopilot 'instructions\COPILOT.md.instructions.md') `
        -Content ($legacyCopilotInstructions + "`n$legacyStart`nstale duplicate`n$legacyEnd`n")
    $legacyMixedValidation = Test-AgentContextSetup `
        -RepositoryPath $checkout `
        -AgentsPath $legacyAdapterAgents `
        -CodexHome $legacyAdapterCodex `
        -ClaudeHome $legacyAdapterClaude `
        -CopilotHome $legacyAdapterCopilot `
        -Clients @('Claude', 'Copilot')
    Assert-True ($legacyMixedValidation.status -eq 'failed') 'validation should reject a leftover generic block beside a client-qualified block'
    Assert-True ((@($legacyMixedValidation.errors | Where-Object { $_ -like '*Legacy managed instruction block remains*' })).Count -eq 1) 'validation should report the leftover legacy managed block exactly once'

    $stablePaths = @(
        (Join-Path $agents 'agent-context.setup-state.json'),
        (Join-Path $codex 'AGENTS.md'),
        (Join-Path $claude 'CLAUDE.md'),
        (Join-Path $copilot 'instructions\COPILOT.md.instructions.md')
    )
    $stableHashes = @{}
    foreach ($path in $stablePaths) { $stableHashes[$path] = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash }
    $backupCount = @(Get-SkillBackupItems (Join-Path $agents 'skills\alpha')).Count

    $second = Invoke-AgentContextSetup `
        -Clients @('Codex', 'Claude', 'Copilot') `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $agents `
        -CodexHome $codex `
        -ClaudeHome $claude `
        -CopilotHome $copilot `
        -SkillInstallMode Mirror `
        -ClaudeNativeSkills Unchanged `
        -ReplaceExistingSkills `
        -SkipRepositoryUpdate

    Assert-True ($second.status -eq 'passed') 'an idempotent rerun should pass'
    Assert-True (@(Get-SkillBackupItems (Join-Path $agents 'skills\alpha')).Count -eq $backupCount) 'an idempotent rerun should not create another skill backup'
    foreach ($path in $stablePaths) {
        Assert-True (((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash) -eq $stableHashes[$path]) "an idempotent rerun should not change $path"
    }

    Write-Utf8NoBom -Path (Join-Path $agents 'skills\beta\references\.agent-context-managed.json') -Content "preserve modified obsolete mirror`n"
    Set-FixtureRepositoryContent -Seed $seed -SkillNames @('alpha', 'gamma') -NestedSkillNames alpha
    Add-FixtureBootstrapFiles -Seed $seed
    Invoke-TestGit @('-C', $seed, 'add', '-A') | Out-Null
    Invoke-TestGit @('-C', $seed, 'commit', '-m', 'fixture: replace beta with gamma') | Out-Null
    Invoke-TestGit @('-C', $seed, 'push', 'origin', 'main') | Out-Null

    $updated = Invoke-AgentContextSetup `
        -Clients @('Codex', 'Claude', 'Copilot') `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $agents `
        -CodexHome $codex `
        -ClaudeHome $claude `
        -CopilotHome $copilot `
        -SkillInstallMode Mirror `
        -ClaudeNativeSkills Unchanged

    Assert-True ($updated.status -eq 'passed') 'setup after a fast-forward manifest change should pass'
    Assert-True ($updated.installedSkillCount -eq 2) 'updated setup should still report the dynamic manifest count'
    Assert-True (Test-Path -LiteralPath (Join-Path $agents 'skills\gamma\SKILL.md')) 'new manifest skill gamma should be installed'
    Assert-True ($null -eq (Get-Item -LiteralPath (Join-Path $agents 'skills\beta') -Force -ErrorAction SilentlyContinue)) 'obsolete beta should no longer occupy its managed path'
    $betaBackups = @(Get-SkillBackupItems (Join-Path $agents 'skills\beta'))
    Assert-True ($betaBackups.Count -eq 1) 'modified obsolete beta should be backed up'
    Assert-True (Test-Path -LiteralPath (Join-Path $betaBackups[0].FullName 'references\.agent-context-managed.json')) 'the modified obsolete mirror backup should preserve nested same-named marker content'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $claude 'skills\beta'))) 'unmodified obsolete Claude-native beta should be removed'
    Assert-True (Test-Path -LiteralPath (Join-Path $claude 'skills\gamma\SKILL.md')) 'Claude-native discovery should reconcile the new manifest skill'
    Assert-True (Test-Path -LiteralPath (Join-Path $agents 'skills\user-owned\SKILL.md')) 'manifest reconciliation should preserve unrelated user skills'
    Assert-True (Test-Path -LiteralPath (Join-Path $agents 'skills\alpha\SKILL.md')) 'a nested manifest source should retain the flat shared discovery destination'
    Assert-True (Test-Path -LiteralPath (Join-Path $claude 'skills\alpha\SKILL.md')) 'a nested manifest source should retain the flat Claude-native destination'
    $updatedAlphaMarker = Get-Content -LiteralPath (Join-Path $agents 'skills\alpha\.agent-context-managed.json') -Raw | ConvertFrom-Json
    Assert-True ($updatedAlphaMarker.relativePath -eq '.agents/skills/grouped/alpha') 'an existing managed mirror should reconcile from the flat source to the nested manifest source'
    Assert-True (@(Get-SkillBackupItems (Join-Path $agents 'skills\alpha')).Count -eq $backupCount) 'an unmodified managed mirror should be replaced in place without a duplicate backup'
    Assert-True (@(Get-SkillBackupItems (Join-Path $claude 'skills\alpha')).Count -eq 0) 'an unmodified Claude-native mirror should be replaced in place without a duplicate backup'
    Assert-True (@(Get-ChildItem -LiteralPath (Join-Path $agents 'skills') -Force | Where-Object { $_.Name -like '*.backup-*' -or $_.Name -like '.*agent-context-staging*' }).Count -eq 0) 'no backup or staging folder should stay in the shared skill root'

    $leftoverRoot = Join-Path $claude 'skills'
    $leftoverStaging = Join-Path $leftoverRoot '.alpha.agent-context-staging-0123abcd'
    $leftoverBackup = Join-Path $leftoverRoot 'gamma.backup-20260101-000000000'
    Write-Utf8NoBom -Path (Join-Path $leftoverStaging 'SKILL.md') -Content "---`nname: alpha`n---`n"
    Write-Utf8NoBom -Path (Join-Path $leftoverBackup 'SKILL.md') -Content "---`nname: gamma`n---`nA user note.`n"
    $staleStaging = Join-Path $claude '.agent-context-staging\alpha.feedface'
    $freshStaging = Join-Path $claude '.agent-context-staging\gamma.cafebabe'
    Write-Utf8NoBom -Path (Join-Path $staleStaging 'SKILL.md') -Content "---`nname: alpha`n---`n"
    Write-Utf8NoBom -Path (Join-Path $freshStaging 'SKILL.md') -Content "---`nname: gamma`n---`n"
    (Get-Item -LiteralPath $staleStaging).LastWriteTimeUtc = [DateTime]::UtcNow.AddHours(-1)
    $leftoverState = Get-Content -LiteralPath (Join-Path $agents 'agent-context.setup-state.json') -Raw | ConvertFrom-Json
    $leftoverCurrent = & $SetupModule { param($Surface) Test-InstalledSurfaceCurrent $Surface } $leftoverState.claudeNativeSkills
    Assert-True (-not $leftoverCurrent) 'a leftover in the skill root should make the sync fast path reconcile'

    $leftoverRun = Invoke-AgentContextSetup `
        -Clients @('Codex', 'Claude', 'Copilot') `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $agents `
        -CodexHome $codex `
        -ClaudeHome $claude `
        -CopilotHome $copilot `
        -SkillInstallMode Mirror `
        -ClaudeNativeSkills Unchanged
    Assert-True ($leftoverRun.status -eq 'passed') 'setup should clean the leftovers of an interrupted run'
    Assert-True (-not (Test-Path -LiteralPath $leftoverStaging)) 'leftover staging should be removed from the skill root'
    Assert-True (-not (Test-Path -LiteralPath $leftoverBackup)) 'a leftover backup should leave the skill root'
    $movedBackup = Join-Path $claude '.agent-context-skill-backups\gamma.backup-20260101-000000000'
    Assert-True ((Get-Content -LiteralPath (Join-Path $movedBackup 'SKILL.md') -Raw).Contains('A user note.')) 'a leftover backup should be moved, never deleted'
    Assert-True (-not (Test-Path -LiteralPath $staleStaging)) 'stale staging beside the skill root should be removed'
    Assert-True (Test-Path -LiteralPath $freshStaging) 'staging younger than any running install should be kept'
    $leftoverState = Get-Content -LiteralPath (Join-Path $agents 'agent-context.setup-state.json') -Raw | ConvertFrom-Json
    Assert-True (& $SetupModule { param($Surface) Test-InstalledSurfaceCurrent $Surface } $leftoverState.claudeNativeSkills) 'the cleaned skill root should be current again'
    Remove-Item -LiteralPath (Join-Path $claude '.agent-context-staging') -Recurse -Force
    Remove-Item -LiteralPath (Join-Path $claude '.agent-context-skill-backups') -Recurse -Force

    $linkedStagingParent = Join-Path $temporaryRoot 'linked-staging'
    $linkedStagingRoot = Join-Path $linkedStagingParent 'skills'
    $linkedStagingTarget = Join-Path $temporaryRoot 'linked-staging-target'
    $linkedStagingOld = Join-Path $linkedStagingTarget 'alpha.feedface'
    New-Item -ItemType Directory -Path $linkedStagingRoot -Force | Out-Null
    Write-Utf8NoBom -Path (Join-Path $linkedStagingOld 'SKILL.md') -Content "---`nname: alpha`n---`n"
    (Get-Item -LiteralPath $linkedStagingOld).LastWriteTimeUtc = [DateTime]::UtcNow.AddHours(-1)
    New-Item -ItemType Junction -Path (Join-Path $linkedStagingParent '.agent-context-staging') -Target $linkedStagingTarget | Out-Null
    $linkedStagingWarnings = [System.Collections.Generic.List[string]]::new()
    & $SetupModule { param($Root, $Warnings) Clear-SkillRootLeftovers -Root $Root -Warnings $Warnings } $linkedStagingRoot $linkedStagingWarnings
    Assert-True (Test-Path -LiteralPath (Join-Path $linkedStagingOld 'SKILL.md')) 'a junction in place of the staging folder should never have its old subfolders removed'
    [System.IO.Directory]::Delete((Join-Path $linkedStagingParent '.agent-context-staging'))

    $sourceMoveUpdated = Invoke-AgentContextSetup `
        -Clients Codex `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $sourceMoveAgents `
        -CodexHome $sourceMoveCodex `
        -ClaudeHome (Join-Path $temporaryRoot 'source-move-user\.claude') `
        -CopilotHome (Join-Path $temporaryRoot 'source-move-user\.copilot') `
        -SkillInstallMode Junction `
        -SkipRepositoryUpdate
    Assert-True ($sourceMoveUpdated.status -eq 'passed') 'an existing managed junction should reconcile after its manifest source moves'
    $sourceMoveNestedTarget = & $SetupModule {
        param($Path)
        Get-JunctionTarget -Item (Get-Item -LiteralPath $Path -Force) -LinkPath $Path
    } $sourceMoveAlpha
    Assert-True ([string]::Equals(
        $sourceMoveNestedTarget,
        [System.IO.Path]::GetFullPath((Join-Path $checkout '.agents\skills\grouped\alpha')),
        [System.StringComparison]::OrdinalIgnoreCase
    )) 'the reconciled flat discovery junction should target the nested repository source'
    Assert-True (Test-Path -LiteralPath (Join-Path $sourceMoveAgents 'skills\user-owned\SKILL.md')) 'source-path reconciliation should preserve unrelated user-owned skills'

    Set-FixtureRepositoryContent -Seed $seed -SkillNames @('alpha', 'delta') -NestedSkillNames alpha
    Add-FixtureBootstrapFiles -Seed $seed
    Invoke-TestGit @('-C', $seed, 'add', '-A') | Out-Null
    Invoke-TestGit @('-C', $seed, 'commit', '-m', 'fixture: replace gamma with delta') | Out-Null
    Invoke-TestGit @('-C', $seed, 'push', 'origin', 'main') | Out-Null
    $subsetUpdated = Invoke-AgentContextSetup `
        -Clients Codex `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $agents `
        -CodexHome $codex `
        -ClaudeHome $claude `
        -CopilotHome $copilot `
        -SkillInstallMode Mirror
    Assert-True ($subsetUpdated.status -eq 'passed') 'a Codex-only update should reconcile a previously enabled Claude-native surface'
    Assert-True (Test-Path -LiteralPath (Join-Path $claude 'skills\delta\SKILL.md')) 'subset update should add the new Claude-native manifest skill'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $claude 'skills\gamma'))) 'subset update should remove obsolete Claude-native managed skills'

    $unselectedClaudeTarget = Join-Path $temporaryRoot 'unselected-claude-target'
    New-Item -ItemType Directory -Path $unselectedClaudeTarget -Force | Out-Null
    $unselectedClaudeJunction = Join-Path $temporaryRoot 'unselected-claude-junction'
    New-Item -ItemType Junction -Path $unselectedClaudeJunction -Target $unselectedClaudeTarget | Out-Null
    $subsetIgnoresUnselectedHome = Invoke-AgentContextSetup `
        -Clients Codex `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $agents `
        -CodexHome $codex `
        -ClaudeHome $unselectedClaudeJunction `
        -CopilotHome $copilot `
        -SkillInstallMode Mirror `
        -SkipRepositoryUpdate
    Assert-True ($subsetIgnoresUnselectedHome.status -eq 'passed') 'a subset run should ignore an unselected client home reparse point'
    [System.IO.Directory]::Delete($unselectedClaudeJunction, $false)

    New-Item -ItemType Directory -Path (Join-Path $agents 'skills\orphan') -Force | Out-Null
    Write-Utf8NoBom -Path (Join-Path $agents 'skills\orphan\SKILL.md') -Content "orphan`n"
    $alphaMarker = Get-Content -LiteralPath (Join-Path $agents 'skills\alpha\.agent-context-managed.json') -Raw
    Write-Utf8NoBom -Path (Join-Path $agents 'skills\orphan\.agent-context-managed.json') -Content $alphaMarker.Replace('.agents\\skills\\grouped\\alpha', '.agents\\skills\\orphan').Replace('.agents/skills/grouped/alpha', '.agents/skills/orphan')
    $orphanReconciled = Invoke-AgentContextSetup `
        -Clients Codex `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $agents `
        -CodexHome $codex `
        -ClaudeHome $claude `
        -CopilotHome $copilot `
        -SkillInstallMode Mirror `
        -SkipRepositoryUpdate
    Assert-True ($orphanReconciled.status -eq 'passed') 'orphan marker-owned mirror reconciliation should pass'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $agents 'skills\orphan'))) 'orphan marker-owned mirrors should be reconciled without state inventory'

    New-Item -ItemType Directory -Path (Join-Path $seed '.agents\skills\orphan-junction') -Force | Out-Null
    Write-Utf8NoBom -Path (Join-Path $seed '.agents\skills\orphan-junction\SKILL.md') -Content "orphan junction source`n"
    Invoke-TestGit @('-C', $seed, 'add', '.agents/skills/orphan-junction/SKILL.md') | Out-Null
    Invoke-TestGit @('-C', $seed, 'commit', '-m', 'fixture: add unlisted orphan junction source') | Out-Null
    Invoke-TestGit @('-C', $seed, 'push', 'origin', 'main') | Out-Null
    Invoke-TestGit @('-C', $checkout, 'fetch', 'origin', 'refs/heads/main') | Out-Null
    $orphanSourceHead = (Invoke-TestGit @('-C', $checkout, 'rev-parse', 'FETCH_HEAD^{commit}') | Select-Object -First 1).Trim()
    Invoke-TestGit @('-C', $checkout, 'merge', '--ff-only', $orphanSourceHead) | Out-Null
    New-Item -ItemType Junction -Path (Join-Path $agents 'skills\orphan-junction') -Target (Join-Path $checkout '.agents\skills\orphan-junction') | Out-Null
    New-Item -ItemType Junction -Path (Join-Path $agents 'skills\user-mismatched-junction') -Target (Join-Path $checkout '.agents\skills\grouped\alpha') | Out-Null
    $orphanJunctionReconciled = Invoke-AgentContextSetup `
        -Clients Codex `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $agents `
        -CodexHome $codex `
        -ClaudeHome $claude `
        -CopilotHome $copilot `
        -SkillInstallMode Mirror `
        -SkipRepositoryUpdate
    Assert-True ($orphanJunctionReconciled.status -eq 'passed') 'orphan managed junction reconciliation should pass'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $agents 'skills\orphan-junction'))) 'orphan repository-skill junctions should be removed before persistence'
    Assert-True (Test-Path -LiteralPath (Join-Path $agents 'skills\user-mismatched-junction')) 'a mismatched user-owned junction should be preserved'
    [System.IO.Directory]::Delete((Join-Path $agents 'skills\user-mismatched-junction'), $false)

    $validated = Test-AgentContextSetup `
        -RepositoryPath $checkout `
        -AgentsPath $agents `
        -CodexHome $codex `
        -ClaudeHome $claude `
        -CopilotHome $copilot `
        -Clients @('Codex', 'Claude', 'Copilot')
    Assert-True ($validated.status -eq 'passed') 'standalone deterministic validation should pass'
    Assert-True ($validated.head -match '^[0-9a-f]{40}$') 'validation should report the exact full repository commit'
    Assert-True (($validated.installedSkillCount -eq 2) -and ($validated.manifestSkillCount -eq 2)) 'validation should report exact installed and manifest counts'

    $unicodeAgents = Join-Path $temporaryRoot 'utilisateur-é\.agents'
    $unicodeCodex = Join-Path $temporaryRoot 'utilisateur-é\.codex'
    $unicodeResult = Invoke-AgentContextSetup `
        -Clients Codex `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $unicodeAgents `
        -CodexHome $unicodeCodex `
        -ClaudeHome (Join-Path $temporaryRoot 'utilisateur-é\.claude') `
        -CopilotHome (Join-Path $temporaryRoot 'utilisateur-é\.copilot') `
        -SkillInstallMode Mirror `
        -SkipRepositoryUpdate
    Assert-True ($unicodeResult.status -eq 'passed') 'UTF-8 setup state should round-trip non-ASCII paths under Windows PowerShell 5.1'
    $unicodeRerun = Invoke-AgentContextSetup `
        -Clients Codex `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $unicodeAgents `
        -CodexHome $unicodeCodex `
        -ClaudeHome (Join-Path $temporaryRoot 'utilisateur-é\.claude') `
        -CopilotHome (Join-Path $temporaryRoot 'utilisateur-é\.copilot') `
        -SkillInstallMode Mirror `
        -SkipRepositoryUpdate
    Assert-True ($unicodeRerun.status -eq 'passed') 'UTF-8 setup state should remain readable on rerun'

    Invoke-TestGit @('-C', $checkout, 'config', 'remote.origin.fetch', '+refs/heads/other:refs/remotes/origin/other') | Out-Null
    Set-FixtureRepositoryContent -Seed $seed -SkillNames @('alpha', 'delta') -NestedSkillNames alpha
    Add-FixtureBootstrapFiles -Seed $seed
    Write-Utf8NoBom -Path (Join-Path $seed '.agents\skills\delta\references\fetch-head.txt') -Content "new fetched content`n"
    Invoke-TestGit @('-C', $seed, 'add', '-A') | Out-Null
    Invoke-TestGit @('-C', $seed, 'commit', '-m', 'fixture: update through fetch head') | Out-Null
    Invoke-TestGit @('-C', $seed, 'push', 'origin', 'main') | Out-Null
    $expectedFetchedHead = (Invoke-TestGit @('-C', $seed, 'rev-parse', 'HEAD') | Select-Object -First 1).Trim()
    $previousFetchedHead = (Invoke-TestGit @('-C', $checkout, 'rev-parse', 'HEAD') | Select-Object -First 1).Trim()
    Assert-True ($previousFetchedHead -ne $expectedFetchedHead) 'the checkout must start behind the remote'
    # Wrap only the module's Git runner; the real fetch still runs. Clear its
    # FETCH_HEAD immediately afterwards to reproduce the concurrent-fetch race.
    & $SetupModule {
        $script:FixtureOriginalGitResult = (Get-Item Function:Invoke-GitResult).ScriptBlock
        $script:FixtureFetchHeadCleared = $false
        Set-Item -Path Function:script:Invoke-GitResult -Value {
            param([string[]]$Arguments)
            $result = & $script:FixtureOriginalGitResult -Arguments $Arguments
            if (($Arguments -contains 'fetch') -and ($result.ExitCode -eq 0)) {
                $checkoutPath = $Arguments[([Array]::IndexOf($Arguments, '-C') + 1)]
                [System.IO.File]::WriteAllBytes((Join-Path $checkoutPath '.git\FETCH_HEAD'), [byte[]]@())
                $script:FixtureFetchHeadCleared = $true
            }
            return $result
        }
    }
    try {
        $fetchHeadResult = Invoke-AgentContextSetup `
            -Clients Codex `
            -RepositoryUrl $remote `
            -RepositoryPath $checkout `
            -AgentsPath $agents `
            -CodexHome $codex `
            -ClaudeHome $claude `
            -CopilotHome $copilot `
            -SkillInstallMode Mirror
        Assert-True (& $SetupModule { $script:FixtureFetchHeadCleared }) 'the fixture must clear FETCH_HEAD after a successful real fetch'
    }
    finally {
        & $SetupModule {
            Set-Item -Path Function:script:Invoke-GitResult -Value $script:FixtureOriginalGitResult
            Remove-Variable -Name FixtureOriginalGitResult, FixtureFetchHeadCleared -Scope Script
        }
    }
    Assert-True ($fetchHeadResult.head -eq $expectedFetchedHead) 'setup should fast-forward to the fetched origin/main even when FETCH_HEAD is empty and the fetch mapping does not cover it'
    Assert-True (((Invoke-TestGit @('-C', $checkout, 'rev-parse', 'HEAD') | Select-Object -First 1).Trim()) -eq $expectedFetchedHead) 'the actual checkout must advance'

    $invalidLegacyAgents = Join-Path $temporaryRoot 'invalid-legacy-user\.agents'
    Write-Utf8NoBom -Path (Join-Path $invalidLegacyAgents 'agent-context.manifest.yaml') -Content "not a manifest`n"
    $invalidLegacyFailed = $false
    try {
        Invoke-AgentContextSetup `
            -Clients Codex `
            -RepositoryUrl $remote `
            -RepositoryPath $checkout `
            -AgentsPath $invalidLegacyAgents `
            -CodexHome (Join-Path $temporaryRoot 'invalid-legacy-user\.codex') `
            -ClaudeHome (Join-Path $temporaryRoot 'invalid-legacy-user\.claude') `
            -CopilotHome (Join-Path $temporaryRoot 'invalid-legacy-user\.copilot') `
            -SkillInstallMode Mirror `
            -SkipRepositoryUpdate | Out-Null
    }
    catch {
        $invalidLegacyFailed = $_.Exception.Message.Contains('will not be overwritten')
    }
    Assert-True $invalidLegacyFailed 'invalid legacy manifest should fail closed without explicit replacement'
    $invalidLegacyRecovered = Invoke-AgentContextSetup `
        -Clients Codex `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $invalidLegacyAgents `
        -CodexHome (Join-Path $temporaryRoot 'invalid-legacy-user\.codex') `
        -ClaudeHome (Join-Path $temporaryRoot 'invalid-legacy-user\.claude') `
        -CopilotHome (Join-Path $temporaryRoot 'invalid-legacy-user\.copilot') `
        -SkillInstallMode Mirror `
        -SkipRepositoryUpdate `
        -ReplaceExistingSkills
    Assert-True ($invalidLegacyRecovered.status -eq 'passed') 'explicit replacement should back up an invalid legacy manifest and recover'
    Assert-True (@(Get-BackupItems (Join-Path $invalidLegacyAgents 'agent-context.manifest.yaml')).Count -eq 1) 'invalid legacy manifest should be backed up exactly once'

    $restrictiveCopilotAgents = Join-Path $temporaryRoot 'restrictive-copilot-user\.agents'
    $restrictiveCopilotHome = Join-Path $temporaryRoot 'restrictive-copilot-user\.copilot'
    Write-Utf8NoBom -Path (Join-Path $restrictiveCopilotHome 'instructions\COPILOT.md.instructions.md') -Content "---`napplyTo: 'src/**'`n---`n`nmixed`r`nbody`n"
    $restrictiveCopilotFailed = $false
    try {
        Invoke-AgentContextSetup `
            -Clients Copilot `
            -RepositoryUrl $remote `
            -RepositoryPath $checkout `
            -AgentsPath $restrictiveCopilotAgents `
            -CodexHome (Join-Path $temporaryRoot 'restrictive-copilot-user\.codex') `
            -ClaudeHome (Join-Path $temporaryRoot 'restrictive-copilot-user\.claude') `
            -CopilotHome $restrictiveCopilotHome `
            -SkillInstallMode Mirror `
            -SkipRepositoryUpdate | Out-Null
    }
    catch {
        $restrictiveCopilotFailed = $_.Exception.Message.Contains('restrictive applyTo')
    }
    Assert-True $restrictiveCopilotFailed 'mixed-newline restrictive Copilot frontmatter should fail closed'
    Assert-True (-not (Test-Path -LiteralPath $restrictiveCopilotAgents)) 'late Copilot preflight failure should not create shared skills, state, manifest, or backups'

    $unquotedCopilotAgents = Join-Path $temporaryRoot 'unquoted-copilot-user\.agents'
    $unquotedCopilotHome = Join-Path $temporaryRoot 'unquoted-copilot-user\.copilot'
    Write-Utf8NoBom -Path (Join-Path $unquotedCopilotHome 'instructions\COPILOT.md.instructions.md') -Content "---`napplyTo: **`n---`n"
    $unquotedCopilotFailed = $false
    try {
        Invoke-AgentContextSetup `
            -Clients Copilot `
            -RepositoryUrl $remote `
            -RepositoryPath $checkout `
            -AgentsPath $unquotedCopilotAgents `
            -CodexHome (Join-Path $temporaryRoot 'unquoted-copilot-user\.codex') `
            -ClaudeHome (Join-Path $temporaryRoot 'unquoted-copilot-user\.claude') `
            -CopilotHome $unquotedCopilotHome `
            -SkillInstallMode Mirror `
            -SkipRepositoryUpdate | Out-Null
    }
    catch {
        $unquotedCopilotFailed = $_.Exception.Message.Contains('restrictive applyTo')
    }
    Assert-True $unquotedCopilotFailed 'unquoted Copilot applyTo alias syntax should fail preflight'
    Assert-True (-not (Test-Path -LiteralPath $unquotedCopilotAgents)) 'unquoted Copilot activation failure should not create shared managed resources'

    $emptyFrontmatterAgents = Join-Path $temporaryRoot 'empty-frontmatter-user\.agents'
    $emptyFrontmatterCopilot = Join-Path $temporaryRoot 'empty-frontmatter-user\.copilot'
    Write-Utf8NoBom -Path (Join-Path $emptyFrontmatterCopilot 'instructions\COPILOT.md.instructions.md') -Content "---`n---`n"
    $emptyFrontmatterResult = Invoke-AgentContextSetup `
        -Clients Copilot `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $emptyFrontmatterAgents `
        -CodexHome (Join-Path $temporaryRoot 'empty-frontmatter-user\.codex') `
        -ClaudeHome (Join-Path $temporaryRoot 'empty-frontmatter-user\.claude') `
        -CopilotHome $emptyFrontmatterCopilot `
        -SkillInstallMode Mirror `
        -SkipRepositoryUpdate
    Assert-True ($emptyFrontmatterResult.status -eq 'passed') 'empty Copilot frontmatter should receive a valid top-level activation field'
    $emptyFrontmatterText = Get-Content -LiteralPath (Join-Path $emptyFrontmatterCopilot 'instructions\COPILOT.md.instructions.md') -Raw
    Assert-True ($emptyFrontmatterText -match "(?s)^---\r?\napplyTo: '\*\*'\r?\n---") 'empty Copilot frontmatter should retain a newline before its closing delimiter'

    $nestedFrontmatterAgents = Join-Path $temporaryRoot 'nested-frontmatter-user\.agents'
    $nestedFrontmatterCopilot = Join-Path $temporaryRoot 'nested-frontmatter-user\.copilot'
    Write-Utf8NoBom -Path (Join-Path $nestedFrontmatterCopilot 'instructions\COPILOT.md.instructions.md') -Content "---`nscope:`n  applyTo: '**'`n---`n"
    $nestedFrontmatterFailed = $false
    try {
        Invoke-AgentContextSetup `
            -Clients Copilot `
            -RepositoryUrl $remote `
            -RepositoryPath $checkout `
            -AgentsPath $nestedFrontmatterAgents `
            -CodexHome (Join-Path $temporaryRoot 'nested-frontmatter-user\.codex') `
            -ClaudeHome (Join-Path $temporaryRoot 'nested-frontmatter-user\.claude') `
            -CopilotHome $nestedFrontmatterCopilot `
            -SkillInstallMode Mirror `
            -SkipRepositoryUpdate | Out-Null
    }
    catch {
        $nestedFrontmatterFailed = $_.Exception.Message.Contains('nested field')
    }
    Assert-True $nestedFrontmatterFailed 'nested applyTo metadata should not satisfy the required top-level Copilot activation field'

    $orphanDisableAgents = Join-Path $temporaryRoot 'orphan-disable-user\.agents'
    $orphanDisableClaude = Join-Path $temporaryRoot 'orphan-disable-user\.claude'
    New-Item -ItemType Junction -Path (Join-Path $orphanDisableClaude 'skills\delta') -Target (Join-Path $checkout '.agents\skills\delta') -Force | Out-Null
    $orphanDisableResult = Invoke-AgentContextSetup `
        -Clients Claude `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $orphanDisableAgents `
        -CodexHome (Join-Path $temporaryRoot 'orphan-disable-user\.codex') `
        -ClaudeHome $orphanDisableClaude `
        -CopilotHome (Join-Path $temporaryRoot 'orphan-disable-user\.copilot') `
        -SkillInstallMode Mirror `
        -ClaudeNativeSkills Disable `
        -SkipRepositoryUpdate
    Assert-True ($orphanDisableResult.status -eq 'passed') 'explicit disable should reconcile orphaned managed Claude-native entries without prior state'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $orphanDisableClaude 'skills\delta'))) 'explicit disable should remove an orphaned repository-skill junction'

    $junctionAgents = Join-Path $temporaryRoot 'junction-user\.agents'
    $junctionCodex = Join-Path $temporaryRoot 'junction-user\.codex'
    $junctionClaude = Join-Path $temporaryRoot 'junction-user\.claude'
    $junctionCopilot = Join-Path $temporaryRoot 'junction-user\.copilot'
    Write-Utf8NoBom -Path (Join-Path $junctionClaude 'CLAUDE.md') -Content "unselected Claude sentinel`n"
    Write-Utf8NoBom -Path (Join-Path $junctionCopilot 'instructions\COPILOT.md.instructions.md') -Content "unselected Copilot sentinel`n"
    $junctionResult = Invoke-AgentContextSetup `
        -Clients Codex `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $junctionAgents `
        -CodexHome $junctionCodex `
        -ClaudeHome $junctionClaude `
        -CopilotHome $junctionCopilot `
        -SkillInstallMode Junction `
        -SkipRepositoryUpdate
    Assert-True ($junctionResult.status -eq 'passed') 'forced junction setup should pass on the Windows test filesystem'
    $junctionItem = Get-Item -LiteralPath (Join-Path $junctionAgents 'skills\alpha') -Force
    Assert-True (($junctionItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) 'forced junction mode should create reparse points'
    Assert-True ((Get-Content -LiteralPath (Join-Path $junctionClaude 'CLAUDE.md') -Raw) -eq "unselected Claude sentinel`n") 'a Codex-only run should not change Claude instructions'
    Assert-True ((Get-Content -LiteralPath (Join-Path $junctionCopilot 'instructions\COPILOT.md.instructions.md') -Raw) -eq "unselected Copilot sentinel`n") 'a Codex-only run should not change Copilot instructions'

    $modeMigration = Invoke-AgentContextSetup `
        -Clients Codex `
        -RepositoryUrl $remote `
        -RepositoryPath $checkout `
        -AgentsPath $junctionAgents `
        -CodexHome $junctionCodex `
        -ClaudeHome $junctionClaude `
        -CopilotHome $junctionCopilot `
        -SkillInstallMode Mirror `
        -SkipRepositoryUpdate
    Assert-True ($modeMigration.status -eq 'passed') 'an exact current junction should migrate safely to mirror mode'
    Assert-True (Test-Path -LiteralPath (Join-Path $junctionAgents 'skills\alpha\.agent-context-managed.json')) 'junction-to-mirror migration should install a managed mirror'

    Write-Utf8NoBom -Path (Join-Path $checkout '.git\info\exclude') -Content ".agents/skills/grouped/alpha/ignored-secret.txt`n"
    Write-Utf8NoBom -Path (Join-Path $checkout '.agents\skills\grouped\alpha\ignored-secret.txt') -Content "ignored but installable without the guard`n"
    $ignoredSourceFailed = $false
    try {
        Invoke-AgentContextSetup `
            -Clients Codex `
            -RepositoryUrl $remote `
            -RepositoryPath $checkout `
            -AgentsPath $junctionAgents `
            -CodexHome $junctionCodex `
            -ClaudeHome $junctionClaude `
            -CopilotHome $junctionCopilot `
            -SkipRepositoryUpdate | Out-Null
    }
    catch {
        $ignoredSourceFailed = $_.Exception.Message.Contains('Ignored files exist under the managed skill source')
    }
    Assert-True $ignoredSourceFailed 'ignored skill-source files should fail before installation'
    Remove-Item -LiteralPath (Join-Path $checkout '.agents\skills\grouped\alpha\ignored-secret.txt') -Force
    Remove-Item -LiteralPath (Join-Path $checkout '.git\info\exclude') -Force

    Write-Utf8NoBom -Path (Join-Path $checkout 'dirty-untracked.txt') -Content "dirty`n"
    $dirtyFailed = $false
    try {
        Invoke-AgentContextSetup `
            -Clients Codex `
            -RepositoryUrl $remote `
            -RepositoryPath $checkout `
            -AgentsPath $junctionAgents `
            -CodexHome $junctionCodex `
            -ClaudeHome $junctionClaude `
            -CopilotHome $junctionCopilot `
            -SkipRepositoryUpdate | Out-Null
    }
    catch {
        $dirtyFailed = $_.Exception.Message.Contains('local changes')
    }
    Assert-True $dirtyFailed 'setup should fail closed on a dirty repository even when update is skipped'
    Remove-Item -LiteralPath (Join-Path $checkout 'dirty-untracked.txt') -Force

    $equalRootFailed = $false
    try {
        Invoke-AgentContextSetup `
            -Clients Codex `
            -RepositoryUrl $remote `
            -RepositoryPath $checkout `
            -AgentsPath $checkout `
            -CodexHome $junctionCodex `
            -ClaudeHome $junctionClaude `
            -CopilotHome $junctionCopilot `
            -SkipRepositoryUpdate | Out-Null
    }
    catch {
        $equalRootFailed = $_.Exception.Message.Contains('overlaps the Agent Context checkout')
    }
    Assert-True $equalRootFailed 'setup should reject a managed destination equal to the checkout'

    $unsafeAgents = Join-Path $temporaryRoot 'unsafe-agents-root'
    New-Item -ItemType Junction -Path $unsafeAgents -Target (Join-Path $checkout '.agents') | Out-Null
    $rootJunctionFailed = $false
    try {
        Invoke-AgentContextSetup `
            -Clients Codex `
            -RepositoryUrl $remote `
            -RepositoryPath $checkout `
            -AgentsPath $unsafeAgents `
            -CodexHome $junctionCodex `
            -ClaudeHome $junctionClaude `
            -CopilotHome $junctionCopilot `
            -SkipRepositoryUpdate | Out-Null
    }
    catch {
        $rootJunctionFailed = $_.Exception.Message.Contains('contains or traverses a reparse point')
    }
    Assert-True $rootJunctionFailed 'setup should reject a managed root junction that resolves into the checkout'
    [System.IO.Directory]::Delete($unsafeAgents, $false)

    $stateHashBeforeInvalidManifest = (Get-FileHash -LiteralPath (Join-Path $junctionAgents 'agent-context.setup-state.json') -Algorithm SHA256).Hash
    $validManifest = Get-Content -LiteralPath (Join-Path $seed '.agents\manifest.yaml') -Raw
    $duplicateEntry = "  - name: delta`n    path: .agents/skills/delta`n    status: mirrored-and-git-sync-enabled`n"
    Write-Utf8NoBom -Path (Join-Path $seed '.agents\manifest.yaml') -Content ($validManifest + $duplicateEntry)
    Invoke-TestGit @('-C', $seed, 'add', '.agents/manifest.yaml') | Out-Null
    Invoke-TestGit @('-C', $seed, 'commit', '-m', 'fixture: invalid duplicate manifest skill') | Out-Null
    Invoke-TestGit @('-C', $seed, 'push', 'origin', 'main') | Out-Null
    $invalidManifestFailed = $false
    try {
        Invoke-AgentContextSetup `
            -Clients Codex `
            -RepositoryUrl $remote `
            -RepositoryPath $checkout `
            -AgentsPath $junctionAgents `
            -CodexHome $junctionCodex `
            -ClaudeHome $junctionClaude `
            -CopilotHome $junctionCopilot | Out-Null
    }
    catch {
        $invalidManifestFailed = $_.Exception.Message.Contains('Duplicate manifest skill name')
    }
    Assert-True $invalidManifestFailed 'a duplicate manifest name should fail strict validation'
    Assert-True (((Get-FileHash -LiteralPath (Join-Path $junctionAgents 'agent-context.setup-state.json') -Algorithm SHA256).Hash) -eq $stateHashBeforeInvalidManifest) 'manifest failure should occur before setup state mutation'

    $syncSeed = Join-Path $temporaryRoot 'sync-seed'
    $syncRemote = Join-Path $temporaryRoot 'sync-remote.git'
    $syncCheckout = Join-Path $temporaryRoot 'sync-checkout'
    $syncAgents = Join-Path $temporaryRoot 'sync-user\.agents'
    $syncCodex = Join-Path $temporaryRoot 'sync-user\.codex'
    $syncClaude = Join-Path $temporaryRoot 'sync-user\.claude'
    $syncCopilot = Join-Path $temporaryRoot 'sync-user\.copilot'
    $syncHomes = @{
        RepositoryUrl = $syncRemote
        RepositoryPath = $syncCheckout
        AgentsPath = $syncAgents
        CodexHome = $syncCodex
        ClaudeHome = $syncClaude
        CopilotHome = $syncCopilot
    }
    New-Item -ItemType Directory -Path $syncSeed -Force | Out-Null
    Invoke-TestGit @('init', $syncSeed) | Out-Null
    Invoke-TestGit @('-C', $syncSeed, 'checkout', '-b', 'main') | Out-Null
    Invoke-TestGit @('-C', $syncSeed, 'config', 'user.name', 'WBLD4A') | Out-Null
    Invoke-TestGit @('-C', $syncSeed, 'config', 'user.email', 'fixture@example.invalid') | Out-Null
    Set-FixtureRepositoryContent -Seed $syncSeed -SkillNames @('alpha', 'beta')
    Add-FixtureBootstrapFiles -Seed $syncSeed
    Add-FixtureNativeConfigFiles -Seed $syncSeed
    foreach ($relative in @(
        'setup\shared\AgentContext.Setup.psm1',
        'setup\claude-local\sync-claude-skills.ps1',
        'setup\claude-local\claude_skill_sync.py',
        'setup\git-hooks\pre-push',
        'scripts\review_approval.py',
        'scripts\classify_changed_paths.py',
        'scripts\verify_skill_sync.py'
    )) {
        $destination = Join-Path $syncSeed $relative
        New-Item -ItemType Directory -Path (Split-Path -Parent $destination) -Force | Out-Null
        Copy-Item -LiteralPath (Join-Path $RepositoryRoot $relative) -Destination $destination
    }
    Invoke-TestGit @('-C', $syncSeed, 'add', '.') | Out-Null
    Invoke-TestGit @('-C', $syncSeed, 'commit', '-m', 'fixture: sync resources') | Out-Null
    Invoke-TestGit @('init', '--bare', $syncRemote) | Out-Null
    Invoke-TestGit @('-C', $syncSeed, 'remote', 'add', 'origin', $syncRemote) | Out-Null
    Invoke-TestGit @('-C', $syncSeed, 'push', '-u', 'origin', 'main') | Out-Null
    $syncSettings = Join-Path $syncClaude 'settings.json'
    Write-Utf8NoBom -Path $syncSettings -Content "{`n  `"model`": `"opus`"`n}`n"

    $savedWarningGitGlobal = $env:GIT_CONFIG_GLOBAL
    $savedWarningGitNoSystem = $env:GIT_CONFIG_NOSYSTEM
    try {
        $env:GIT_CONFIG_GLOBAL = Join-Path $temporaryRoot 'sync-warning.gitconfig'
        $env:GIT_CONFIG_NOSYSTEM = '1'
        Write-Utf8NoBom -Path $env:GIT_CONFIG_GLOBAL -Content "`n"

        $syncInstalled = Invoke-AgentContextSetup @syncHomes -Clients Claude -SkillInstallMode Junction -ClaudeNativeSkills Enable -ClaudeSessionSync Enable
        Assert-True ($syncInstalled.status -eq 'passed') 'setup with the Claude session hook should pass'
        Assert-True ([bool]$syncInstalled.claudeSessionSyncEnabled) 'validation should report the enabled Claude session hook'
        Assert-True (((Invoke-TestGit @('-C', $syncCheckout, 'config', '--get', 'core.hooksPath')) -join '').Trim() -eq 'setup/git-hooks') 'setup should enable the versioned pre-push approval gate'
        Assert-True ($syncInstalled.pushApprovalGate -eq 'active') 'validation should report the active pre-push approval gate'
        $signersWarning = 'Claude session sync is enabled without agentcontext.allowedSignersFile; fetched commits can execute without signature verification. Configure an external SSH allowed-signers file (see setup/README.md).'
        Assert-True ($syncInstalled.warnings -contains $signersWarning) 'session sync should warn when no signers file is configured'
        Invoke-TestGit @('-C', $syncCheckout, 'config', 'agentcontext.allowedSignersFile', ' ') | Out-Null
        $blankSigners = Test-AgentContextSetup -RepositoryPath $syncCheckout -AgentsPath $syncAgents -CodexHome $syncCodex -ClaudeHome $syncClaude -CopilotHome $syncCopilot -Clients Claude
        Assert-True ($blankSigners.warnings -contains $signersWarning) 'a blank signers setting should warn'
        $syncSigners = Join-Path $temporaryRoot 'sync-allowed-signers'
        Set-Content -LiteralPath $syncSigners -Value ''
        Invoke-TestGit @('-C', $syncCheckout, 'config', 'agentcontext.allowedSignersFile', $syncSigners) | Out-Null
        $configuredSigners = Test-AgentContextSetup -RepositoryPath $syncCheckout -AgentsPath $syncAgents -CodexHome $syncCodex -ClaudeHome $syncClaude -CopilotHome $syncCopilot -Clients Claude
        Assert-True ($configuredSigners.warnings -notcontains $signersWarning) 'a configured signers file should suppress the missing-setting warning'
        Invoke-TestGit @('-C', $syncCheckout, 'config', '--unset', 'agentcontext.allowedSignersFile') | Out-Null
        $signingMarker = 'pre-push gate refuses direct pushes to main until these are set'
        $localOrigin = ((Invoke-TestGit @('-C', $syncCheckout, 'remote', 'get-url', 'origin')) -join '').Trim()
        $localSigning = Test-AgentContextSetup -RepositoryPath $syncCheckout -AgentsPath $syncAgents -CodexHome $syncCodex -ClaudeHome $syncClaude -CopilotHome $syncCopilot -Clients Claude
        Assert-True (-not (@($localSigning.warnings) -match $signingMarker)) 'a checkout whose origin is not Agent Context should not warn about main signing'
        Invoke-TestGit @('-C', $syncCheckout, 'remote', 'set-url', 'origin', 'https://github.com/wbl-org/agent-context.git') | Out-Null
        $unsignedMain = Test-AgentContextSetup -RepositoryPath $syncCheckout -AgentsPath $syncAgents -CodexHome $syncCodex -ClaudeHome $syncClaude -CopilotHome $syncCopilot -Clients Claude
        $signingWarning = @($unsignedMain.warnings | Where-Object { $_ -match $signingMarker })
        Assert-True (($signingWarning.Count -eq 1) -and ($signingWarning[0] -like '*one agentcontext.allowedSignersFile naming an existing file by its absolute path, SSH commit signing (gpg.format ssh, user.signingkey, commit.gpgsign true)*') -and ($signingWarning[0] -like '*push the task branch and report a blocker*')) 'an Agent Context checkout without signing setup should name what is missing'
        Invoke-TestGit @('-C', $syncCheckout, 'remote', 'set-url', 'origin', 'git@ssh.github.com:wbl-org/agent-context.git') | Out-Null
        $scpOrigin = Test-AgentContextSetup -RepositoryPath $syncCheckout -AgentsPath $syncAgents -CodexHome $syncCodex -ClaudeHome $syncClaude -CopilotHome $syncCopilot -Clients Claude
        Assert-True (-not (@($scpOrigin.warnings) -match $signingMarker)) 'an scp-form ssh.github.com origin should not warn about main signing'
        Invoke-TestGit @('-C', $syncCheckout, 'remote', 'set-url', 'origin', 'ssh://git@ssh.github.com:443/wbl-org/agent-context.git') | Out-Null
        $portOrigin = @((Test-AgentContextSetup -RepositoryPath $syncCheckout -AgentsPath $syncAgents -CodexHome $syncCodex -ClaudeHome $syncClaude -CopilotHome $syncCopilot -Clients Claude).warnings | Where-Object { $_ -match $signingMarker })
        Assert-True ($portOrigin.Count -eq 1) 'an ssh.github.com:443 origin should warn about main signing'
        Invoke-TestGit @('-C', $syncCheckout, 'remote', 'set-url', 'origin', 'https://github.com/wbl-org/agent-context.git') | Out-Null
        Invoke-TestGit @('-C', $syncCheckout, 'config', '--local', 'agentcontext.allowedSignersFile', $syncSigners) | Out-Null
        Invoke-TestGit @('-C', $syncCheckout, 'config', '--local', '--add', 'agentcontext.allowedSignersFile', $syncSigners) | Out-Null
        $twoSigners = @((Test-AgentContextSetup -RepositoryPath $syncCheckout -AgentsPath $syncAgents -CodexHome $syncCodex -ClaudeHome $syncClaude -CopilotHome $syncCopilot -Clients Claude).warnings | Where-Object { $_ -match $signingMarker })
        Assert-True (($twoSigners.Count -eq 1) -and ($twoSigners[0] -like '*one agentcontext.allowedSignersFile naming*')) 'two allowed-signers settings should be named as the gate refuses them'
        Invoke-TestGit @('-C', $syncCheckout, 'config', '--local', '--replace-all', 'agentcontext.allowedSignersFile', $syncSigners) | Out-Null
        foreach ($pair in @(@('gpg.format', 'ssh'), @('user.signingkey', $syncSigners), @('commit.gpgsign', 'true'))) {
            Invoke-TestGit @('-C', $syncCheckout, 'config', '--local', $pair[0], $pair[1]) | Out-Null
        }
        $signedMain = Test-AgentContextSetup -RepositoryPath $syncCheckout -AgentsPath $syncAgents -CodexHome $syncCodex -ClaudeHome $syncClaude -CopilotHome $syncCopilot -Clients Claude
        Assert-True (-not (@($signedMain.warnings) -match $signingMarker)) 'a complete signing setup should not warn about main signing'
        foreach ($key in @('agentcontext.allowedSignersFile', 'gpg.format', 'user.signingkey', 'commit.gpgsign')) {
            Invoke-TestGit @('-C', $syncCheckout, 'config', '--local', '--unset', $key) | Out-Null
        }
        Invoke-TestGit @('-C', $syncCheckout, 'remote', 'set-url', 'origin', $localOrigin) | Out-Null
        $readFailureWarning = 'The Agent Context allowed-signers configuration could not be read.'
        $readOnlyPaths = @(
            (Join-Path $syncCheckout '.git\config'),
            (Join-Path $syncAgents 'agent-context.setup-state.json'),
            (Join-Path $syncAgents 'agent-context.manifest.yaml'),
            $syncSettings
        )
        $beforeHashes = (Get-FileHash -LiteralPath $readOnlyPaths -Algorithm SHA256).Hash -join ','
        $beforeHead = (Invoke-TestGit @('-C', $syncCheckout, 'rev-parse', 'HEAD')) -join ''
        $beforeStatus = (Invoke-TestGit @('-C', $syncCheckout, 'status', '--porcelain', '--untracked-files=all')) -join "`n"
        $failedSigners = & $SetupModule {
            param($repo, $agents, $codex, $claude, $copilot)
            $script:signersTestOriginalGitResult = (Get-Item Function:Invoke-GitResult).ScriptBlock
            try {
                function script:Invoke-GitResult {
                    param([string[]]$Arguments)
                    if (($Arguments.Count -eq 5) -and (($Arguments[2..4] -join ' ') -eq 'config --get agentcontext.allowedSignersFile')) {
                        return [PSCustomObject]@{ ExitCode = 2; Output = @('injected signers lookup failure') }
                    }
                    & $script:signersTestOriginalGitResult -Arguments $Arguments
                }
                Test-AgentContextSetup -RepositoryPath $repo -AgentsPath $agents -CodexHome $codex -ClaudeHome $claude -CopilotHome $copilot -Clients Claude
            }
            finally {
                Set-Item -Path Function:script:Invoke-GitResult -Value $script:signersTestOriginalGitResult
                Remove-Variable -Scope Script -Name signersTestOriginalGitResult
            }
        } $syncCheckout $syncAgents $syncCodex $syncClaude $syncCopilot
        Assert-True ($failedSigners.status -eq 'passed') 'a signers lookup failure should remain advisory'
        Assert-True ($failedSigners.warnings -contains $readFailureWarning) 'a signers lookup failure should report a read failure'
        Assert-True ($failedSigners.warnings -notcontains $signersWarning) 'a signers lookup failure should not be diagnosed as missing configuration'
        Assert-True (((Get-FileHash -LiteralPath $readOnlyPaths -Algorithm SHA256).Hash -join ',') -eq $beforeHashes) 'validation should not rewrite configuration, state, manifest or settings'
        Assert-True (((Invoke-TestGit @('-C', $syncCheckout, 'rev-parse', 'HEAD')) -join '') -eq $beforeHead) 'validation should leave HEAD unchanged'
        Assert-True (((Invoke-TestGit @('-C', $syncCheckout, 'status', '--porcelain', '--untracked-files=all')) -join "`n") -eq $beforeStatus) 'validation should leave the worktree unchanged'
    }
    finally {
        $env:GIT_CONFIG_GLOBAL = $savedWarningGitGlobal
        $env:GIT_CONFIG_NOSYSTEM = $savedWarningGitNoSystem
    }
    $syncSettingsData = Get-Content -LiteralPath $syncSettings -Raw | ConvertFrom-Json
    Assert-True ($syncSettingsData.model -eq 'opus') 'installing the session hook should preserve unrelated Claude settings'
    $syncHookArgs = @($syncSettingsData.hooks.SessionStart[0].hooks[0].args)
    Assert-True ($syncHookArgs[[Array]::IndexOf($syncHookArgs, '-File') + 1] -eq (Join-Path $syncCheckout 'setup\claude-local\sync-claude-skills.ps1')) 'the session hook should run the checkout sync script'
    Assert-True (@(Get-BackupItems $syncSettings).Count -eq 1) 'changing Claude settings should back them up once'
    $syncSettingsHash = (Get-FileHash -LiteralPath $syncSettings -Algorithm SHA256).Hash
    $syncRerun = Invoke-AgentContextSetup @syncHomes -Clients Claude -SkipRepositoryUpdate
    Assert-True ($syncRerun.status -eq 'passed') 'an unchanged rerun should keep the enabled session hook'
    Assert-True (((Get-FileHash -LiteralPath $syncSettings -Algorithm SHA256).Hash) -eq $syncSettingsHash) 'an unchanged rerun should not rewrite Claude settings'
    Assert-True (@(Get-BackupItems $syncSettings).Count -eq 1) 'an unchanged rerun should not back up Claude settings again'

    $syncFirst = Invoke-AgentContextSkillSync @syncHomes -SkipClaudeAiReport -SkipSkillsUpload -LockTimeoutSeconds 30
    Assert-True ($syncFirst.status -eq 'current') 'a sync right after setup should find the surfaces current'
    Assert-True ([bool]$syncFirst.fetched) 'the first sync should fetch'
    Assert-True ([bool]$syncFirst.notify) 'the first sync report should be surfaced once'
    Assert-True (Test-Path -LiteralPath (Join-Path $syncAgents 'agent-context.skill-sync-report.json')) 'the sync should write its report'
    $syncQuiet = Invoke-AgentContextSkillSync @syncHomes -SkipClaudeAiReport -SkipSkillsUpload -LockTimeoutSeconds 30
    Assert-True ($syncQuiet.status -eq 'current') 'an unchanged sync should stay current'
    Assert-True (-not [bool]$syncQuiet.fetched) 'the fetch interval should throttle a repeated fetch'
    Assert-True (-not [bool]$syncQuiet.notify) 'an unchanged sync should stay silent'

    Rename-Item -LiteralPath $syncRemote -NewName 'sync-remote-offline.git'
    $syncOffline = Invoke-AgentContextSkillSync @syncHomes -SkipClaudeAiReport -SkipSkillsUpload -FetchIntervalMinutes 0 -LockTimeoutSeconds 30
    $syncOfflineThrottled = Invoke-AgentContextSkillSync @syncHomes -SkipClaudeAiReport -SkipSkillsUpload -LockTimeoutSeconds 30
    Rename-Item -LiteralPath (Join-Path $temporaryRoot 'sync-remote-offline.git') -NewName 'sync-remote.git'
    Assert-True ($syncOffline.status -eq 'current') 'an unreachable remote should not block the sync'
    Assert-True ((@($syncOffline.warnings | Where-Object { $_ -like 'Fetching origin/main failed*' })).Count -eq 1) 'an unreachable remote should produce a warning'
    Assert-True ([bool]$syncOffline.notify) 'a new fetch warning should be surfaced once'
    Assert-True (-not [bool]$syncOfflineThrottled.fetched) 'a failed fetch attempt should also be throttled'
    Assert-True ((@($syncOfflineThrottled.warnings | Where-Object { $_ -like 'Fetching origin/main failed*' })).Count -eq 1) 'a throttled run should carry the last fetch warning'
    Assert-True (-not [bool]$syncOfflineThrottled.notify) 'a carried fetch warning should not be surfaced again'

    Set-FixtureRepositoryContent -Seed $syncSeed -SkillNames @('alpha', 'beta', 'gamma')
    Invoke-TestGit @('-C', $syncSeed, 'add', '-A') | Out-Null
    Invoke-TestGit @('-C', $syncSeed, '-c', 'commit.gpgsign=false', 'commit', '-m', 'fixture: add gamma') | Out-Null
    Invoke-TestGit @('-C', $syncSeed, 'push', 'origin', 'main') | Out-Null
    $syncSigners = Join-Path $temporaryRoot 'sync-allowed-signers'
    Write-Utf8NoBom -Path $syncSigners -Content "`n"
    Invoke-TestGit @('-C', $syncCheckout, 'config', 'agentcontext.allowedSignersFile', $syncSigners) | Out-Null
    $syncOldHead = (Invoke-TestGit @('-C', $syncCheckout, 'rev-parse', 'HEAD') | Select-Object -First 1).Trim()
    $savedGitGlobal = $env:GIT_CONFIG_GLOBAL
    $savedGitNoSystem = $env:GIT_CONFIG_NOSYSTEM
    try {
        $env:GIT_CONFIG_GLOBAL = Join-Path $temporaryRoot 'sync-signature.gitconfig'
        $env:GIT_CONFIG_NOSYSTEM = '1'
        Write-Utf8NoBom -Path $env:GIT_CONFIG_GLOBAL -Content "`n"

        $syncRefused = Invoke-AgentContextSkillSync @syncHomes -SkipClaudeAiReport -SkipSkillsUpload -FetchIntervalMinutes 0 -LockTimeoutSeconds 30
        Assert-True ($syncRefused.head -eq $syncOldHead) 'the default policy should keep the local head when the fetched head cannot be verified'
        Assert-True ((@($syncRefused.warnings | Where-Object { $_ -like '*was refused: commit*' })).Count -eq 1) 'the refusal should be reported'

        Invoke-TestGit @('-C', $syncCheckout, 'config', '--global', 'agentcontext.syncSignaturePolicy', 'warn') | Out-Null
        $syncGlobalOnly = Invoke-AgentContextSkillSync @syncHomes -SkipClaudeAiReport -SkipSkillsUpload -FetchIntervalMinutes 0 -LockTimeoutSeconds 30
        Assert-True ($syncGlobalOnly.head -eq $syncOldHead) 'a global-only warn must not authorize an unverified head'
        Assert-True ((@($syncGlobalOnly.warnings | Where-Object { $_ -like '*was refused: commit*' })).Count -eq 1) 'global-only warn should report refusal'
        Invoke-TestGit @('-C', $syncCheckout, 'config', '--global', '--unset', 'agentcontext.syncSignaturePolicy') | Out-Null

        foreach ($case in @(
            @{ Name = 'unknown'; Values = @('unknown') },
            @{ Name = 'mixed'; Values = @('unknown', 'warn') },
            @{ Name = 'duplicate warn'; Values = @('warn', 'warn') }
        )) {
            foreach ($value in $case.Values) {
                Invoke-TestGit @('-C', $syncCheckout, 'config', '--local', '--add', 'agentcontext.syncSignaturePolicy', $value) | Out-Null
            }
            $syncInvalid = Invoke-AgentContextSkillSync @syncHomes -SkipClaudeAiReport -SkipSkillsUpload -FetchIntervalMinutes 0 -LockTimeoutSeconds 30
            Assert-True ($syncInvalid.head -eq $syncOldHead) "policy '$($case.Name)' should keep the local head"
            Assert-True ((@($syncInvalid.warnings | Where-Object { $_ -like '*was refused: commit*' })).Count -eq 1) "policy '$($case.Name)' should report refusal"
            Invoke-TestGit @('-C', $syncCheckout, 'config', '--local', '--unset-all', 'agentcontext.syncSignaturePolicy') | Out-Null
        }

        Invoke-TestGit @('-C', $syncCheckout, 'config', '--local', 'agentcontext.syncSignaturePolicy', 'warn') | Out-Null
        $strictSignatureRefused = $false
        try {
            Invoke-AgentContextSetup @syncHomes -Clients Claude | Out-Null
        }
        catch {
            $strictSignatureRefused = $_.Exception.Message -like "*will not fast-forward 'main' to an unverified origin/main*"
        }
        Assert-True $strictSignatureRefused 'strict setup must refuse an unverified head even with local warn'
        Assert-True (((Invoke-TestGit @('-C', $syncCheckout, 'rev-parse', 'HEAD') | Select-Object -First 1).Trim()) -eq $syncOldHead) 'strict setup should leave HEAD unchanged'

        Invoke-TestGit @('-C', $syncCheckout, 'config', '--local', 'agentcontext.allowedSignersFile', (Join-Path $temporaryRoot 'absent-sync-signers')) | Out-Null
        $syncMissingSigners = Invoke-AgentContextSkillSync @syncHomes -SkipClaudeAiReport -SkipSkillsUpload -FetchIntervalMinutes 0 -LockTimeoutSeconds 30
        Assert-True ($syncMissingSigners.head -eq $syncOldHead) 'local warn must not allow a missing signers file'
        Assert-True ((@($syncMissingSigners.warnings | Where-Object { $_ -like '*was refused: the allowed signers file*does not exist*' })).Count -eq 1) 'missing signers should report refusal'
        Invoke-TestGit @('-C', $syncCheckout, 'config', '--local', 'agentcontext.allowedSignersFile', $syncSigners) | Out-Null

        Write-Utf8NoBom -Path (Join-Path $syncCheckout 'logs\unrelated.txt') -Content "unrelated local work`n"
        $global:SyncPlaywrightCalls = [System.Collections.Generic.List[string]]::new()
        & $SetupModule { $script:RealGetNextPlaywrightWarnings = ${function:Get-NextPlaywrightWarnings}; function script:Get-NextPlaywrightWarnings { param($RepositoryPath, $AgentsPath, $Action, [switch]$NoNpm) $global:SyncPlaywrightCalls.Add("$Action $([bool]$NoNpm)"); @() } }
        try {
            $syncUpdated = Invoke-AgentContextSkillSync @syncHomes -SkipClaudeAiReport -SkipSkillsUpload -FetchIntervalMinutes 0 -LockTimeoutSeconds 30
        }
        finally {
            & $SetupModule { Set-Item -Path function:script:Get-NextPlaywrightWarnings -Value $script:RealGetNextPlaywrightWarnings }
        }
        Assert-True (($global:SyncPlaywrightCalls -contains 'install True') -and (-not ($global:SyncPlaywrightCalls -contains 'install False'))) "the session sync should install Playwright only in no-npm mode: $($global:SyncPlaywrightCalls -join ',')"
        Remove-Variable -Name SyncPlaywrightCalls -Scope Global
        Assert-True ((@($syncUpdated.warnings | Where-Object { $_ -like 'Signature verification of origin/main failed*' })).Count -eq 1) 'advisory sync should report failed verification'
        Invoke-TestGit @('-C', $syncCheckout, 'config', '--local', '--unset', 'agentcontext.syncSignaturePolicy') | Out-Null
        Invoke-TestGit @('-C', $syncCheckout, 'config', '--local', '--unset', 'agentcontext.allowedSignersFile') | Out-Null
    }
    finally {
        $env:GIT_CONFIG_GLOBAL = $savedGitGlobal
        $env:GIT_CONFIG_NOSYSTEM = $savedGitNoSystem
    }
    Assert-True ($syncUpdated.status -eq 'updated') 'an upstream skill addition should update the installed surfaces'
    Assert-True ((@($syncUpdated.actions | Where-Object { $_ -like 'Fast-forwarded*' })).Count -eq 1) 'the sync should fast-forward past unrelated local changes'
    Assert-True ((@($syncUpdated.actions | Where-Object { $_ -like 'Reconciled*' })).Count -eq 1) 'the sync should reconcile after the fast-forward'
    Assert-True (Test-Path -LiteralPath (Join-Path $syncAgents 'skills\gamma\SKILL.md')) 'the shared surface should gain the upstream skill'
    Assert-True (Test-Path -LiteralPath (Join-Path $syncClaude 'skills\gamma\SKILL.md')) 'the Claude-native surface should gain the upstream skill'
    Assert-True (Test-Path -LiteralPath (Join-Path $syncCheckout 'logs\unrelated.txt')) 'unrelated local work should be preserved'
    Assert-True (@($syncUpdated.notes).Count -eq 1) 'unrelated local changes should be recorded as a note'
    $tolerantValidation = Test-AgentContextSetup -RepositoryPath $syncCheckout -AgentsPath $syncAgents -CodexHome $syncCodex -ClaudeHome $syncClaude -CopilotHome $syncCopilot -Clients Claude -AllowUnrelatedLocalChanges
    Assert-True ($tolerantValidation.status -eq 'passed') 'tolerant validation should accept unrelated local changes'
    $strictValidation = Test-AgentContextSetup -RepositoryPath $syncCheckout -AgentsPath $syncAgents -CodexHome $syncCodex -ClaudeHome $syncClaude -CopilotHome $syncCopilot -Clients Claude
    Assert-True ($strictValidation.status -eq 'failed') 'strict validation should still reject unrelated local changes'

    $syncReportPath = Join-Path $syncAgents 'agent-context.skill-sync-report.json'
    $agedReport = Get-Content -LiteralPath $syncReportPath -Raw | ConvertFrom-Json
    $agedReport.lastFetchAttemptUtc = '2000-01-01T00:00:00.0000000Z'
    Write-Utf8NoBom -Path $syncReportPath -Content (($agedReport | ConvertTo-Json -Depth 8) + "`n")
    $alphaSource = Join-Path $syncCheckout '.agents\skills\alpha\SKILL.md'
    Add-Content -LiteralPath $alphaSource -Value 'local protected edit'
    $syncBlocked = Invoke-AgentContextSkillSync @syncHomes -SkipClaudeAiReport -SkipSkillsUpload -LockTimeoutSeconds 30
    Assert-True ($syncBlocked.status -eq 'blocked') 'a protected source change should block the sync'
    Assert-True ((@($syncBlocked.errors | Where-Object { $_ -like 'Protected Agent Context installation inputs*' })).Count -eq 1) 'the blocked sync should explain the protected change'
    Assert-True ([bool]$syncBlocked.notify) 'a blocked sync should always be surfaced'
    Invoke-TestGit @('-C', $syncCheckout, 'checkout', '--', '.agents/skills/alpha/SKILL.md') | Out-Null
    $syncUnblocked = Invoke-AgentContextSkillSync @syncHomes -SkipClaudeAiReport -SkipSkillsUpload -LockTimeoutSeconds 30
    Assert-True ([bool]$syncUnblocked.fetched) 'a blocked run should not consume the fetch interval'
    $syncStatePath = Join-Path $syncAgents 'agent-context.setup-state.json'
    $syncStateText = Get-Content -LiteralPath $syncStatePath -Raw
    $foreignState = $syncStateText | ConvertFrom-Json
    $foreignState.repositoryIdentity = 'github.com/example-org/other'
    Write-Utf8NoBom -Path $syncStatePath -Content ($foreignState | ConvertTo-Json -Depth 12)
    $syncForeign = Invoke-AgentContextSkillSync @syncHomes -SkipClaudeAiReport -SkipSkillsUpload -FetchIntervalMinutes 0 -LockTimeoutSeconds 30
    Assert-True ($syncForeign.status -eq 'blocked' -and (@($syncForeign.errors) -join ' ') -like '*unexpected repository identity*') 'a setup state of another repository should block the sync'
    Write-Utf8NoBom -Path $syncStatePath -Content $syncStateText
    $syncOwnState = Invoke-AgentContextSkillSync @syncHomes -SkipClaudeAiReport -SkipSkillsUpload -FetchIntervalMinutes 0 -LockTimeoutSeconds 30
    Assert-True ($syncOwnState.status -ne 'blocked') 'the restored setup state should let the sync run'

    $alphaScripts = Join-Path $syncCheckout '.agents\skills\alpha\scripts'
    Write-Utf8NoBom -Path (Join-Path $alphaScripts '__pycache__\tool.cpython-312.pyc') -Content "bytecode`n"
    Write-Utf8NoBom -Path (Join-Path $alphaScripts 'tool.pyc') -Content "bytecode`n"
    Write-Utf8NoBom -Path (Join-Path $alphaScripts 'tool.pyo') -Content "bytecode`n"
    $syncWithCache = Invoke-AgentContextSkillSync @syncHomes -SkipClaudeAiReport -SkipSkillsUpload -LockTimeoutSeconds 30
    Assert-True ($syncWithCache.status -ne 'blocked') "a bytecode cache in a skill folder should not block the sync: $(@($syncWithCache.errors) -join '; ')"
    $cacheValidation = Test-AgentContextSetup -RepositoryPath $syncCheckout -AgentsPath $syncAgents -CodexHome $syncCodex -ClaudeHome $syncClaude -CopilotHome $syncCopilot -Clients Claude -AllowUnrelatedLocalChanges
    Assert-True ((@($cacheValidation.errors | Where-Object { $_ -like 'Protected Agent Context installation inputs*' })).Count -eq 0) 'tolerant validation should not count a bytecode cache as a protected change'
    Remove-Item -LiteralPath $alphaScripts -Recurse -Force

    Add-Content -LiteralPath (Join-Path $syncSeed 'setup\claude-local\claude_skill_sync.py') -Value '# installer-only change'
    Invoke-TestGit @('-C', $syncSeed, 'add', '-A') | Out-Null
    Invoke-TestGit @('-C', $syncSeed, 'commit', '-m', 'fixture: installer-only change') | Out-Null
    Invoke-TestGit @('-C', $syncSeed, 'push', 'origin', 'main') | Out-Null
    $syncInstaller = Invoke-AgentContextSkillSync @syncHomes -SkipClaudeAiReport -SkipSkillsUpload -FetchIntervalMinutes 0 -LockTimeoutSeconds 30
    Assert-True ((@($syncInstaller.actions | Where-Object { $_ -like 'Reconciled*' })).Count -eq 1) 'an installer-only change should trigger a reconciliation'

    Invoke-TestGit @('-C', $syncCheckout, 'config', 'user.email', 'fixture@example.invalid') | Out-Null
    Write-Utf8NoBom -Path (Join-Path $syncCheckout 'docs\local.md') -Content "local commit`n"
    Invoke-TestGit @('-C', $syncCheckout, 'add', 'docs/local.md') | Out-Null
    Invoke-TestGit @('-C', $syncCheckout, 'commit', '-m', 'fixture: local-only commit') | Out-Null
    $syncAhead = Invoke-AgentContextSkillSync @syncHomes -SkipClaudeAiReport -SkipSkillsUpload -FetchIntervalMinutes 0 -LockTimeoutSeconds 30
    Assert-True ($syncAhead.status -eq 'current') 'a local commit that touches no installed input should not trigger a reconciliation'
    Assert-True ((@($syncAhead.warnings | Where-Object { $_ -like '*ahead of origin/main*' })).Count -eq 1) 'a local-ahead checkout should produce a warning instead of a failure'
    Assert-True ((@($syncAhead.notes | Where-Object { $_ -like 'Recorded * as the installed commit*' })).Count -eq 1) 'the fast path should record the new commit as installed'
    $aheadValidation = Test-AgentContextSetup -RepositoryPath $syncCheckout -AgentsPath $syncAgents -CodexHome $syncCodex -ClaudeHome $syncClaude -CopilotHome $syncCopilot -Clients Claude -AllowUnrelatedLocalChanges
    Assert-True ($aheadValidation.status -eq 'passed') 'validation should accept the recorded commit after the fast path'

    $pluginRoot = Join-Path $temporaryRoot 'sync-plugin'
    New-Item -ItemType Directory -Path (Join-Path $pluginRoot 'skills') -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $syncCheckout '.agents\skills\alpha') -Destination (Join-Path $pluginRoot 'skills\alpha') -Recurse
    Write-Utf8NoBom -Path (Join-Path $pluginRoot 'manifest.json') -Content "{`"lastUpdated`": 1, `"skills`": []}`n"
    $syncClaudeAi = Invoke-AgentContextSkillSync @syncHomes -ClaudeAiPluginRoots @($pluginRoot) -LockTimeoutSeconds 30
    Assert-True ($syncClaudeAi.claudeAi.status -eq 'match') 'a skill absent from claude.ai is not drift'
    Assert-True ((@($syncClaudeAi.claudeAi.missing) -join ',') -eq 'beta,gamma') 'the claude.ai comparison should list every missing manifest skill'
    Assert-True (@($syncClaudeAi.claudeAi.packages).Count -eq 0) 'a skill absent from claude.ai should not be packaged'
    Assert-True (-not [bool]$syncClaudeAi.notify) 'a skill absent from claude.ai is intentional and should not be surfaced'
    Assert-True ($syncClaudeAi.skillsUpload.status -eq 'started') 'the sync should start the skill archive packaging without waiting for it'
    $uploadResultPath = Join-Path $syncAgents 'agent-context.skills-upload-result.json'
    $uploadDeadline = [DateTime]::UtcNow.AddSeconds(60)
    while ((-not (Test-Path -LiteralPath $uploadResultPath -PathType Leaf)) -and ([DateTime]::UtcNow -lt $uploadDeadline)) {
        Start-Sleep -Milliseconds 200
    }
    Assert-True (Test-Path -LiteralPath $uploadResultPath -PathType Leaf) 'the background packaging should leave its result for the next sync'
    $uploadSummary = Get-Content -LiteralPath $uploadResultPath -Raw | ConvertFrom-Json
    Assert-True ([string]$uploadSummary.head -eq [string]$syncClaudeAi.head) 'the background packaging should record the commit it was started for'
    $waitForUploadResult = {
        $uploadDeadline = [DateTime]::UtcNow.AddSeconds(60)
        while ((-not (Test-Path -LiteralPath $uploadResultPath -PathType Leaf)) -and ([DateTime]::UtcNow -lt $uploadDeadline)) {
            Start-Sleep -Milliseconds 200
        }
    }
    $syncUploadResult = Invoke-AgentContextSkillSync @syncHomes -ClaudeAiPluginRoots @($pluginRoot) -SkipSkillsUpload:$false -LockTimeoutSeconds 30
    Assert-True ($syncUploadResult.skillsUpload.status -eq 'unavailable') 'the next sync should record the skill archive result'
    Assert-True (-not (Test-Path -LiteralPath "$uploadResultPath.taken")) 'a recorded skill archive result should leave no taken file'
    & $waitForUploadResult
    Write-Utf8NoBom -Path $uploadResultPath -Content "{`"status`": `"packaged`", `"head`": `"$('0' * 40)`", `"packaged`": [`"alpha`"], `"removed`": [`"delta.zip`"], `"current`": [], `"failed`": [], `"kept`": []}`n"
    $syncStaleUpload = Invoke-AgentContextSkillSync @syncHomes -ClaudeAiPluginRoots @($pluginRoot) -SkipSkillsUpload:$false -LockTimeoutSeconds 30
    Assert-True ($syncStaleUpload.skillsUpload.status -eq 'started') 'a skill archive result of another commit should not be recorded as current'
    Assert-True (@($syncStaleUpload.skillsUpload.PSObject.Properties | Where-Object { (@('packaged', 'removed') -contains $_.Name) -and (@($_.Value).Count -gt 0) }).Count -eq 0) 'a stale skill archive result should not retain archive actions'
    Assert-True (@($syncStaleUpload.actions).Count -eq 0) 'a stale skill archive result should not emit archive actions'
    & $waitForUploadResult
    Write-Utf8NoBom -Path $uploadResultPath -Content "{`"status`": `"failed`", `"head`": `"$($syncStaleUpload.head)`", `"error`": `"beta: broken skill`"}`n"
    $syncFailedUpload = Invoke-AgentContextSkillSync @syncHomes -ClaudeAiPluginRoots @($pluginRoot) -SkipSkillsUpload:$false -LockTimeoutSeconds 30
    $failedUploadWarning = 'Some skill archives could not be packaged: beta: broken skill'
    Assert-True ([bool]$syncFailedUpload.notify -and (@($syncFailedUpload.warnings) -contains $failedUploadWarning)) 'a failed skill archive packaging should be announced'
    & $waitForUploadResult
    Remove-Item -LiteralPath $uploadResultPath -Force
    $syncWaitingUpload = Invoke-AgentContextSkillSync @syncHomes -ClaudeAiPluginRoots @($pluginRoot) -SkipSkillsUpload:$false -LockTimeoutSeconds 30
    Assert-True (($syncWaitingUpload.skillsUpload.status -eq 'started') -and ($syncWaitingUpload.skillsUpload.lastError -eq 'beta: broken skill')) 'a sync without a new result should keep the last packaging failure'
    Assert-True ((-not [bool]$syncWaitingUpload.notify) -and (@($syncWaitingUpload.warnings) -contains $failedUploadWarning)) 'an unchanged packaging failure should be announced once'
    & $waitForUploadResult
    Remove-Item -LiteralPath $uploadResultPath -Force -ErrorAction SilentlyContinue
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $syncCheckout '.agents\skills-upload'))) 'an unavailable skill packager should leave no skills-upload folder'

    $installedHook = (Get-Content -LiteralPath $syncSettings -Raw | ConvertFrom-Json).hooks.SessionStart[0].hooks[0]
    $installedArguments = @($installedHook.args)
    $agentsArgumentIndex = [Array]::IndexOf($installedArguments, '-AgentsPath')
    $claudeArgumentIndex = [Array]::IndexOf($installedArguments, '-ClaudeHome')
    Assert-True (($agentsArgumentIndex -ge 0) -and ($installedArguments[$agentsArgumentIndex + 1] -eq $syncAgents)) 'the installed hook should carry the installation agents path'
    Assert-True (($claudeArgumentIndex -ge 0) -and ($installedArguments[$claudeArgumentIndex + 1] -eq $syncClaude)) 'the installed hook should carry the installation Claude home'
    $previousAppData = $env:APPDATA
    $previousLocalAppData = $env:LOCALAPPDATA
    try {
        $env:APPDATA = Join-Path $temporaryRoot 'hook-appdata'
        $env:LOCALAPPDATA = Join-Path $temporaryRoot 'hook-localappdata'
        $quietHookOutput = @(& $installedHook.command @installedArguments)
        $quietHookExit = $LASTEXITCODE
        $alwaysHookOutput = (@(& $installedHook.command @($installedArguments + @('-Always'))) -join "`n")
        $alwaysHookExit = $LASTEXITCODE
    }
    finally {
        $env:APPDATA = $previousAppData
        $env:LOCALAPPDATA = $previousLocalAppData
    }
    Assert-True ($quietHookExit -eq 0) 'the hook should always exit successfully'
    Assert-True ($alwaysHookExit -eq 0) 'the hook should exit successfully when forced to report'
    $hookPayload = $alwaysHookOutput | ConvertFrom-Json
    Assert-True ($hookPayload.hookSpecificOutput.hookEventName -eq 'SessionStart') 'the hook should emit SessionStart output'
    Assert-True ($hookPayload.hookSpecificOutput.additionalContext -like 'Agent Context skill sync: current*') 'the hook run with only its installed arguments should sync the installation that registered it'
    Assert-True (Test-Path -LiteralPath (Join-Path $syncClaude 'skills\alpha\SKILL.md')) 'the hook should keep the custom Claude-native surface installed'
    Assert-True ([bool](Test-AgentContextSetup -RepositoryPath $syncCheckout -AgentsPath $syncAgents -CodexHome $syncCodex -ClaudeHome $syncClaude -CopilotHome $syncCopilot -Clients Claude -AllowUnrelatedLocalChanges).claudeSessionSyncEnabled) 'the hook should keep itself registered in the custom Claude home'
    Assert-True (-not [string]::IsNullOrWhiteSpace($hookPayload.systemMessage)) 'the hook should show a one-line summary'
    Assert-True (([string]$hookPayload.hookSpecificOutput.additionalContext -split "`n").Count -eq 1) 'the sync report pointer should occupy one context line'
    Assert-True ($hookPayload.hookSpecificOutput.additionalContext -like '*Report:*Read only relevant report fields*') 'the hook should point to the report rather than repeat its contents'
    Assert-True ((@($quietHookOutput | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })).Count -le 1) 'the hook should print at most one JSON document'
    $priorSnapshot = $syncFailedUpload.notificationReportPath
    Assert-True (Test-Path -LiteralPath $priorSnapshot -PathType Leaf) 'a later sync should not erase a prior notification'
    Assert-True (@((Get-Content -LiteralPath $priorSnapshot -Raw | ConvertFrom-Json).warnings) -contains $failedUploadWarning) 'the old notification should preserve its own warning'

    $replacedPath = Join-Path $temporaryRoot 'atomic-replace.txt'
    Write-Utf8NoBom -Path $replacedPath -Content 'old'
    $replaced = & $SetupModule {
        param($Path)
        function Move-Item { throw 'the fallback was used' }
        Write-BytesAtomic -Path $Path -Bytes ([System.Text.Encoding]::ASCII.GetBytes('new'))
    } $replacedPath
    Assert-True ($replaced -and ([System.IO.File]::ReadAllText($replacedPath) -eq 'new')) 'an existing file must be replaced atomically, without the fallback'

    $hookFixture = Join-Path $temporaryRoot 'hook-report-fixture'
    $hookFixtureAgents = Join-Path $hookFixture 'agents'
    $hookFixtureShared = Join-Path $hookFixture 'setup\shared'
    New-Item -ItemType Directory -Path $hookFixtureShared, $hookFixtureAgents -Force | Out-Null
    Write-Utf8NoBom -Path (Join-Path $hookFixtureShared 'AgentContext.Setup.psm1') -Content @'
function Invoke-AgentContextSkillSync {
    param($RepositoryUrl, $Branch, $RepositoryPath, $AgentsPath, $ClaudeHome, $FetchIntervalMinutes,
          [switch]$SkipClaudeAiReport, [switch]$SkipSkillsUpload, [switch]$AlwaysReport)
    Get-Content -LiteralPath (Join-Path $AgentsPath 'result.json') -Raw | ConvertFrom-Json
}
'@
    $fixtureResultPath = Join-Path $hookFixtureAgents 'result.json'
    $fixtureSnapshot = Join-Path $hookFixtureAgents 'notification.json'
    $largeDetail = 'large detail ' * 1000
    $fixtureResult = [ordered]@{
        status = 'updated'; notify = $true; head = 'a' * 40
        reportPath = (Join-Path $hookFixtureAgents 'stale.json')
        notificationReportPath = $fixtureSnapshot
        actions = @($largeDetail); warnings = @($largeDetail)
        errors = @()
        scheduledTasks = @{ pending = @(@{ taskId = 'one' }); lines = @($largeDetail) }
    }
    $fixtureHook = Join-Path $syncCheckout 'setup\claude-local\sync-claude-skills.ps1'
    $invokeFixtureHook = {
        Write-Utf8NoBom -Path $fixtureResultPath -Content ($fixtureResult | ConvertTo-Json -Depth 8)
        $output = (@(& $installedHook.command -NoProfile -File $fixtureHook -RepositoryPath $hookFixture -AgentsPath $hookFixtureAgents) -join "`n")
        Assert-True ($LASTEXITCODE -eq 0) 'the representative hook must exit zero'
        $output | ConvertFrom-Json
    }
    $resumeText = "waiting for revue $([char]0x2192) int$([char]0xE9)gration"
    Write-Utf8NoBom -Path (Join-Path $hookFixture 'scripts\delivery_resume_hook.py') -Content "import sys`nsys.stdout.buffer.write('waiting for revue \u2192 int\u00e9gration'.encode('utf-8'))`n"
    $resumeStart = New-Object System.Diagnostics.ProcessStartInfo
    $resumeStart.FileName = (Get-Command $installedHook.command -CommandType Application | Select-Object -First 1).Source
    $resumeStart.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$fixtureHook`" -RepositoryPath `"$hookFixture`" -AgentsPath `"$hookFixtureAgents`""
    $resumeStart.UseShellExecute = $false
    $resumeStart.CreateNoWindow = $true
    $resumeStart.RedirectStandardInput = $true
    $resumeStart.RedirectStandardOutput = $true
    $resumeStart.StandardOutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $resumeProcess = [System.Diagnostics.Process]::Start($resumeStart)
    $resumeProcess.StandardInput.Write('{"source":"compact"}')
    $resumeProcess.StandardInput.Close()
    $resumePayload = $resumeProcess.StandardOutput.ReadToEnd() | ConvertFrom-Json
    $resumeProcess.WaitForExit()
    Assert-True ($resumePayload.hookSpecificOutput.additionalContext.Contains($resumeText)) 'the resume line must reach the session intact'

    $fixtureContext = (& $invokeFixtureHook).hookSpecificOutput.additionalContext
    Assert-True ($fixtureContext.Length -lt 700 -and $fixtureContext -like '*session with the Claude desktop scheduled-tasks tools must read scheduledTasks and register/update/pause and confirm*' -and $fixtureContext -like '*scheduled-task sessions defer*' -and $fixtureContext -like '*sessions without these tools leave it pending and do not report it as open work*') 'the snapshot pointer must stay bounded and direct pending registration'
    Assert-True ($fixtureContext -like "*Report: $fixtureSnapshot.*") 'the hook must use the notification-specific snapshot'
    $fixtureResult.notificationReportPath = $null
    $fixtureResult.actions = @('Packaged skill archive; import them in ChatGPT.', $largeDetail)
    $fixtureResult.errors = @('first error', 'second error')
    $fixtureResult.warnings = @('Codex config warning', 'another warning', ('The sync report could not be written: ' + $largeDetail), 'The notification report could not be written: disk full')
    $fixtureContext = (& $invokeFixtureHook).hookSpecificOutput.additionalContext
    Assert-True ($fixtureContext.Length -lt 1200 -and $fixtureContext -notlike '*stale.json*') 'failed persistence must stay bounded and never point to the stale report'
    foreach ($notice in @('import them in ChatGPT', 'first error', 'second error', 'Codex config warning', 'another warning', 'disk full', 'retry session sync', 'Claude desktop scheduled-tasks tools must retry to recover scheduledTasks', 'register/update/pause and confirm', 'sessions without these tools leave it pending')) {
        Assert-True ($fixtureContext.Contains($notice)) "failed persistence must retain $notice"
    }
    $fixtureResult.claudeAi = @{ drift = @() }
    Assert-True ((& $invokeFixtureHook).hookSpecificOutput.additionalContext -notlike '*claude.ai:*') 'claude.ai without outdated copies must add no line'
    $fixtureResult.claudeAi = @{ drift = @('alpha', 'beta') }
    Assert-True ((& $invokeFixtureHook).hookSpecificOutput.additionalContext -like '*claude.ai: 2 outdated*') 'outdated claude.ai copies must be reported'
    $fixtureResult.Remove('claudeAi')

    # Exercise the actual persistence producer, not only the hook fixture.
    $journalPath = Join-Path $hookFixtureAgents 'journal.json'
    $journalResults = & $SetupModule {
        param($Path)
        $action = 'Packaged skill archive; import them in ChatGPT.'
        $newReport = {
            param($Actions, $Notify)
            [PSCustomObject]@{
                status = 'current'; head = 'a' * 40; generatedAtUtc = [DateTime]::UtcNow.ToString('o')
                notify = $Notify; reportPath = $Path; actions = @($Actions); warnings = @(); errors = @()
                notificationFingerprint = 'fixture'
            }
        }
        $failSnapshot = {
            param($Target, $Content)
            if ($Target -like '*.notification-*') {
                $saved = Read-Utf8JsonFile $Path
                if (-not $saved.notificationPending) { throw 'journal was not pending' }
                throw 'snapshot unavailable'
            }
            Write-Utf8NoBomAtomic -Path $Target -Content $Content | Out-Null
        }
        $failed = Save-AgentContextSyncReport -Report (& $newReport @($action, 'older action two') $true) -ReportPath $Path -Writer $failSnapshot
        $stored = Read-Utf8JsonFile $Path
        $quiet = Save-AgentContextSyncReport -Report (& $newReport @() $false) -ReportPath $Path -PreviousReport $stored -Writer $failSnapshot
        $quietJournal = $quiet.recoveredNotifications | ConvertTo-Json -Depth 12 -Compress
        $previous = $quiet
        for ($i = 0; $i -lt 4; $i++) {
            $previous = Save-AgentContextSyncReport -Report (& $newReport @() $false) -ReportPath $Path -PreviousReport $previous -Writer $failSnapshot
            if (($previous.recoveredNotifications | ConvertTo-Json -Depth 12 -Compress) -cne $quietJournal) { throw 'quiet retry grew the journal' }
        }
        $new = Save-AgentContextSyncReport -Report (& $newReport @('new action one', 'new action two') $true) -ReportPath $Path -PreviousReport $previous -Writer $failSnapshot
        $retry = Save-AgentContextSyncReport -Report (& $newReport @() $false) -ReportPath $Path -PreviousReport $new
        $snapshot = Read-Utf8JsonFile $retry.notificationReportPath
        $final = Read-Utf8JsonFile $Path
        $failAll = { param($Target, $Content) throw 'disk full' }
        $both = Save-AgentContextSyncReport -Report (& $newReport @($action) $true) -ReportPath $Path -Writer $failAll
        # A, B, A, followed by 31 distinct actions: the production cap must evict B, not A.
        $overflowPrevious = $null
        $overflowActions = @('recurring', 'older', 'recurring') + @(1..31 | ForEach-Object { "distinct $_" })
        for ($index = 0; $index -lt $overflowActions.Count; $index++) {
            $attemptReport = & $newReport @($overflowActions[$index]) $true
            $attemptReport.generatedAtUtc = [DateTime]::UtcNow.Date.AddSeconds($index).ToString('o')
            $attemptReport | Add-Member -NotePropertyName skillsUpload -NotePropertyValue ([PSCustomObject]@{ attempt = $index })
            if ($index -eq 2) { $recurringTimestamp = $attemptReport.generatedAtUtc }
            $overflowPrevious = Save-AgentContextSyncReport -Report $attemptReport -ReportPath $Path -PreviousReport $overflowPrevious -Writer $failSnapshot
        }
        $overflowRecovery = Save-AgentContextSyncReport -Report (& $newReport @() $false) -ReportPath $Path -PreviousReport $overflowPrevious
        $overflowSnapshot = Read-Utf8JsonFile $overflowRecovery.notificationReportPath
        [PSCustomObject]@{ failed = $failed; stored = $stored; new = $new; retry = $retry; snapshot = $snapshot; final = $final; both = $both
            overflow = $overflowSnapshot; recurringTimestamp = $recurringTimestamp }
    } $journalPath
    Assert-True ($journalResults.failed.notificationPending -and $null -eq $journalResults.failed.notificationReportPath) 'snapshot failure should leave pending metadata without a stale pointer'
    Assert-True ($journalResults.stored.notificationPending -and $null -eq $journalResults.stored.notificationReportPath -and $journalResults.stored.notificationFingerprint -eq $journalResults.failed.notificationFingerprint) 'stored failure metadata must match the returned report'
    Assert-True (@($journalResults.stored.warnings) -contains 'The notification report could not be written: snapshot unavailable') 'the injected failure must occur after the pending journal was written'
    Assert-True (@($journalResults.stored.actions) -contains 'Packaged skill archive; import them in ChatGPT.') 'the journal must retain the original action'
    Assert-True ($journalResults.retry.notify -and -not $journalResults.retry.notificationPending) 'the next quiet sync should publish the undelivered notification'
    Assert-True (@($journalResults.snapshot.recoveredNotifications[0].actions) -contains 'Packaged skill archive; import them in ChatGPT.') 'the next snapshot must preserve the original action'
    Assert-True ($journalResults.snapshot.recoveredNotifications.Count -eq 2 -and @($journalResults.snapshot.recoveredNotifications[1].actions) -contains 'new action one') 'the retry must retain distinct new and historical actions'
    Write-Utf8NoBom -Path $fixtureResultPath -Content ($journalResults.new | ConvertTo-Json -Depth 12)
    $newPayload = ((@(& $installedHook.command -NoProfile -File $fixtureHook -RepositoryPath $hookFixture -AgentsPath $hookFixtureAgents) -join "`n") | ConvertFrom-Json)
    $newContext = $newPayload.hookSpecificOutput.additionalContext
    Assert-True ($newContext -like '*new action one*' -and $newContext -like '*new action two*' -and $newContext -like '*historical action(s); sample:*' -and $newContext -like '*import them in ChatGPT*' -and $newContext.Length -lt 1200) 'failed retries must reserve samples for new and historical actions'
    $overflow = $journalResults.overflow
    $expectedActions = @('recurring') + @(1..31 | ForEach-Object { "distinct $_" })
    $retainedActions = @($overflow.recoveredNotifications | ForEach-Object { $_.actions[0] })
    Assert-True ($retainedActions.Count -eq 32 -and ($retainedActions -join '|') -ceq ($expectedActions -join '|')) 'overflow must retain the most recent distinct identities in chronological order'
    Assert-True (([DateTimeOffset]$overflow.recoveredNotifications[0].generatedAtUtc).UtcDateTime -eq ([DateTimeOffset]$journalResults.recurringTimestamp).UtcDateTime -and $overflow.recoveredNotifications[0].skillsUpload.attempt -eq 2) 'a recurring identity must retain its latest payload and timestamp'
    Assert-True ($overflow.recoveredNotificationsOmitted -eq 1 -and -not $overflow.notificationPending) 'successful overflow recovery must report exactly one omitted identity'
    Assert-True ($journalResults.final.notificationReportPath -eq $journalResults.retry.notificationReportPath) 'stored retry metadata must identify the actual snapshot'
    Assert-True ($null -eq $journalResults.both.notificationReportPath -and $journalResults.both.notificationPending) 'dual persistence failure must never publish a pointer'
    Write-Utf8NoBom -Path $fixtureResultPath -Content ($journalResults.both | ConvertTo-Json -Depth 12)
    $bothPayload = ((@(& $installedHook.command -NoProfile -File $fixtureHook -RepositoryPath $hookFixture -AgentsPath $hookFixtureAgents) -join "`n") | ConvertFrom-Json)
    Assert-True ($bothPayload.hookSpecificOutput.additionalContext -like '*import them in ChatGPT*' -and $bothPayload.hookSpecificOutput.additionalContext -notlike '*Report:*') 'the actual hook should preserve actionable samples when both writes fail'

    $lessonText = "shell-guard: the shell pitfalls agents hit most often here.`n- fixture rule"
    $lessonFile = Join-Path $syncAgents 'shell-guard.lesson.txt'
    Write-Utf8NoBom -Path $lessonFile -Content $lessonText
    try {
        $env:APPDATA = Join-Path $temporaryRoot 'hook-appdata'
        $env:LOCALAPPDATA = Join-Path $temporaryRoot 'hook-localappdata'
        $lessonHookOutput = (@(& $installedHook.command @installedArguments) -join "`n")
        $lessonHookExit = $LASTEXITCODE
    }
    finally {
        $env:APPDATA = $previousAppData
        $env:LOCALAPPDATA = $previousLocalAppData
        Remove-Item -LiteralPath $lessonFile -Force
    }
    Assert-True ($lessonHookExit -eq 0) 'the hook should exit successfully with a lesson'
    $lessonPayload = $lessonHookOutput | ConvertFrom-Json
    Assert-True (([string]$lessonPayload.hookSpecificOutput.additionalContext).EndsWith($lessonText)) 'the hook should print the shell-guard lesson as context'
    if ((@($quietHookOutput | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })).Count -eq 0) {
        Assert-True ($lessonPayload.hookSpecificOutput.additionalContext -eq $lessonText) 'a quiet sync should print the shell-guard lesson alone'
        Assert-True ($null -eq $lessonPayload.PSObject.Properties['systemMessage']) 'a quiet sync with a lesson should show no message'
    }

    Invoke-TestGit @('-C', $syncCheckout, 'config', 'core.hooksPath', 'custom-hooks') | Out-Null
    $gateOverridden = Invoke-AgentContextSetup @syncHomes -Clients Claude -SkipRepositoryUpdate -AllowUnrelatedLocalChanges
    Assert-True (((Invoke-TestGit @('-C', $syncCheckout, 'config', '--get', 'core.hooksPath')) -join '').Trim() -eq 'custom-hooks') 'setup should never overwrite a user hooks path'
    Assert-True ($gateOverridden.pushApprovalGate -eq 'overridden') 'validation should report an overridden pre-push approval gate'
    Assert-True ((@($gateOverridden.warnings | Where-Object { $_ -like '*pre-push approval gate*not active*' })).Count -ge 1) 'an overridden gate should produce a warning'
    $absoluteGate = Join-Path $syncCheckout 'setup\git-hooks'
    Invoke-TestGit @('-C', $syncCheckout, 'config', 'core.hooksPath', $absoluteGate) | Out-Null
    $gateAbsolute = Invoke-AgentContextSetup @syncHomes -Clients Claude -SkipRepositoryUpdate -AllowUnrelatedLocalChanges
    Assert-True ($gateAbsolute.pushApprovalGate -eq 'active') 'an absolute hooks path to the versioned gate should be active'
    Assert-True ((@($gateAbsolute.warnings | Where-Object { $_ -like '*core.hooksPath*' })).Count -eq 0) 'an absolute hooks path to the versioned gate should not warn'
    Invoke-TestGit @('-C', $syncCheckout, 'config', 'core.hooksPath', 'bad<hooks|path') | Out-Null
    $gateInvalid = Invoke-AgentContextSetup @syncHomes -Clients Claude -SkipRepositoryUpdate -AllowUnrelatedLocalChanges
    Assert-True ($gateInvalid.pushApprovalGate -eq 'overridden') 'a hooks path with invalid characters should be reported as overridden'
    Assert-True ((@($gateInvalid.warnings | Where-Object { $_ -like '*pre-push approval gate*not active*' })).Count -ge 1) 'a hooks path with invalid characters should produce a warning'
    Invoke-TestGit @('-C', $syncCheckout, 'config', 'core.hooksPath', 'setup/git-hooks') | Out-Null

    $syncDisabled = Invoke-AgentContextSetup @syncHomes -Clients Claude -SkipRepositoryUpdate -AllowUnrelatedLocalChanges -ClaudeSessionSync Disable
    Assert-True ($syncDisabled.status -eq 'passed') 'disabling the session hook should pass'
    $disabledSettings = Get-Content -LiteralPath $syncSettings -Raw | ConvertFrom-Json
    Assert-True ($disabledSettings.model -eq 'opus') 'disabling the session hook should preserve unrelated Claude settings'
    Assert-True ($null -eq $disabledSettings.PSObject.Properties['hooks']) 'disabling the session hook should remove only the managed hook'
    Assert-True (-not [bool]$syncDisabled.claudeSessionSyncEnabled) 'validation should report the disabled session hook'
    Assert-True ($syncDisabled.warnings -notcontains $signersWarning) 'disabled session sync should not warn about missing signers'

    $effortSeed = Join-Path $temporaryRoot 'effort-seed'
    $effortRemote = Join-Path $temporaryRoot 'effort-remote.git'
    $effortHomes = @{
        RepositoryUrl = $effortRemote
        RepositoryPath = (Join-Path $temporaryRoot 'effort-checkout')
        AgentsPath = (Join-Path $temporaryRoot 'effort-user\.agents')
        CodexHome = (Join-Path $temporaryRoot 'effort-user\.codex')
        ClaudeHome = (Join-Path $temporaryRoot 'effort-user\.claude')
        CopilotHome = (Join-Path $temporaryRoot 'effort-user\.copilot')
    }
    New-Item -ItemType Directory -Path $effortSeed -Force | Out-Null
    Invoke-TestGit @('init', $effortSeed) | Out-Null
    Invoke-TestGit @('-C', $effortSeed, 'checkout', '-b', 'main') | Out-Null
    Invoke-TestGit @('-C', $effortSeed, 'config', 'user.name', 'WBLD4A') | Out-Null
    Invoke-TestGit @('-C', $effortSeed, 'config', 'user.email', 'fixture@example.invalid') | Out-Null
    Set-FixtureRepositoryContent -Seed $effortSeed -SkillNames @('alpha', 'beta')
    Add-FixtureBootstrapFiles -Seed $effortSeed
    $effortRouting = Join-Path $effortSeed '.agents\routing.json'
    Write-Utf8NoBom -Path $effortRouting -Content "{`n  `"routes`": [`n    { `"id`": `"alpha-route`", `"ownerSkill`": `"alpha`", `"claudeEffort`": `"xhigh`" }`n  ]`n}`n"
    Invoke-TestGit @('-C', $effortSeed, 'add', '.') | Out-Null
    Invoke-TestGit @('-C', $effortSeed, 'commit', '-m', 'fixture: route effort') | Out-Null
    Invoke-TestGit @('init', '--bare', $effortRemote) | Out-Null
    Invoke-TestGit @('-C', $effortSeed, 'remote', 'add', 'origin', $effortRemote) | Out-Null
    Invoke-TestGit @('-C', $effortSeed, 'push', '-u', 'origin', 'main') | Out-Null

    function Get-LfText {
        param([Parameter(Mandatory = $true)][string]$Path)
        return ((Get-Content -LiteralPath $Path -Raw) -replace "`r`n", "`n")
    }
    $effortAlphaSource = "---`nname: alpha`ndescription: Fixture alpha skill.`n---`n`n# alpha`n"
    $effortAlphaProjected = "---`nname: alpha`ndescription: Fixture alpha skill.`neffort: xhigh`n---`n`n# alpha`n"
    $effortAlphaNative = Join-Path $effortHomes.ClaudeHome 'skills\alpha'
    $effortAlphaInstalled = Join-Path $effortAlphaNative 'SKILL.md'
    $effortStatePath = Join-Path $effortHomes.AgentsPath 'agent-context.setup-state.json'
    $effortJunctions = Invoke-AgentContextSetup @effortHomes -Clients Claude -SkillInstallMode Junction -ClaudeNativeSkills Enable -ClaudeSkillEffort Disable
    Assert-True ($effortJunctions.status -eq 'passed') 'a native bridge without route effort should pass validation'
    Assert-True (-not [bool]$effortJunctions.claudeSkillEffortEnabled) 'validation should report the disabled projection'
    Assert-True ((Get-Item -LiteralPath $effortAlphaNative -Force).LinkType -eq 'Junction') 'a native bridge without route effort should keep junctions'

    $effortInstalled = Invoke-AgentContextSetup @effortHomes -Clients Claude -SkipRepositoryUpdate -SkillInstallMode Junction -ClaudeSkillEffort Enable
    Assert-True ($effortInstalled.status -eq 'passed') 'enabling route effort should pass validation'
    Assert-True ([bool]$effortInstalled.claudeSkillEffortEnabled) 'validation should report the enabled projection'
    Assert-True ((Get-LfText $effortAlphaInstalled) -ceq $effortAlphaProjected) 'the Claude-native copy of a routed skill should carry its effort line'
    Assert-True ((Get-LfText (Join-Path $effortHomes.ClaudeHome 'skills\beta\SKILL.md')) -ceq "---`nname: beta`ndescription: Fixture beta skill.`n---`n`n# beta`n") 'an unrouted skill should keep its repository SKILL.md'
    Assert-True ((Get-LfText (Join-Path $effortHomes.AgentsPath 'skills\alpha\SKILL.md')) -ceq $effortAlphaSource) 'the shared surface should keep the repository SKILL.md'
    Assert-True ((@($effortInstalled.warnings | Where-Object { $_ -like 'Claude-native skills use installer-managed mirrors*' })).Count -eq 1) 'a Junction request should warn that projected native copies are mirrors'
    Assert-True (@(Get-SkillBackupItems $effortAlphaNative).Count -eq 0) 'managed native junctions should be replaced without backups'
    $effortState = Get-Content -LiteralPath $effortStatePath -Raw | ConvertFrom-Json
    Assert-True ($effortState.claudeNativeSkills.mode -eq 'Mirror') 'projected native copies should be installer-managed mirrors'
    Assert-True ([bool]$effortState.claudeNativeSkills.skillEffort) 'setup state should record the enabled projection'
    Assert-True ((@($effortState.claudeNativeSkills.entries | Where-Object { $_.name -eq 'alpha' }))[0].skillEffort -eq 'xhigh') 'setup state should record the projected level'
    Assert-True (& $SetupModule { param($Surface) Test-InstalledSurfaceCurrent $Surface } $effortState.claudeNativeSkills) 'a projected native surface should be reported current'

    $effortRerun = Invoke-AgentContextSetup @effortHomes -Clients Claude -SkipRepositoryUpdate
    Assert-True ($effortRerun.status -eq 'passed') 'an unchanged rerun should keep the projection valid'
    Assert-True ((Get-LfText $effortAlphaInstalled) -ceq $effortAlphaProjected) 'an unchanged rerun should keep the effort line'
    $effortSync = Invoke-AgentContextSkillSync @effortHomes -SkipClaudeAiReport -SkipSkillsUpload -LockTimeoutSeconds 30
    Assert-True ($effortSync.status -eq 'current') 'a sync right after setup should find the projected native surface current'

    foreach ($mutexAgentsPath in @('C:\Users\Example\.agents', 'c:/users/example/.agents/')) {
        $mutexName = & $SetupModule { param($Path) Get-SkillSyncMutexName -AgentsPath $Path } $mutexAgentsPath
        Assert-True ($mutexName -ceq 'Local\WBLD4A-AgentContext-SkillSync-0c8233f3253ca731') "the skill-sync mutex name of '$mutexAgentsPath' should equal the one the Python lock derives"
    }

    function Invoke-SyncWhileLockHeld {
        param(
            [Parameter(Mandatory = $true)][string]$LockAgentsPath,
            [scriptblock]$Action = { Invoke-AgentContextSkillSync @effortHomes -SkipClaudeAiReport -SkipSkillsUpload -LockTimeoutSeconds 1 }
        )

        $lockName = & $SetupModule { param($Path) Get-SkillSyncMutexName -AgentsPath $Path } $LockAgentsPath
        $releaseSignal = Join-Path $temporaryRoot ('release-' + [guid]::NewGuid().ToString('N'))
        $holder = Start-Job -ArgumentList $lockName, $releaseSignal -ScriptBlock {
            param($MutexName, $ReleasePath)
            $heldMutex = New-Object System.Threading.Mutex($false, $MutexName)
            $null = $heldMutex.WaitOne()
            'acquired'
            $releaseDeadline = [DateTime]::UtcNow.AddSeconds(300)
            while ((-not (Test-Path -LiteralPath $ReleasePath)) -and ([DateTime]::UtcNow -lt $releaseDeadline)) {
                Start-Sleep -Milliseconds 100
            }
            $heldMutex.ReleaseMutex()
            $heldMutex.Dispose()
        }
        try {
            $deadline = [DateTime]::UtcNow.AddSeconds(120)
            $holderOutput = @()
            while ((@($holderOutput) -notcontains 'acquired') -and ([DateTime]::UtcNow -lt $deadline) -and ($holder.State -eq 'Running')) {
                Start-Sleep -Milliseconds 200
                $holderOutput += @(Receive-Job -Job $holder)
            }
            Assert-True (@($holderOutput) -contains 'acquired') 'the lock holder should acquire its skill-sync lock'
            return & $Action
        }
        finally {
            Set-Content -LiteralPath $releaseSignal -Value 'release'
            $null = Wait-Job -Job $holder -Timeout 120
            Remove-Job -Job $holder -Force
        }
    }
    $otherInstallationLock = Invoke-SyncWhileLockHeld -LockAgentsPath (Join-Path $temporaryRoot 'other-user\.agents')
    Assert-True ($otherInstallationLock.status -eq 'current') 'a sync should not wait on the skill-sync lock of another installation'
    $sameInstallationLock = Invoke-SyncWhileLockHeld -LockAgentsPath ($effortHomes.AgentsPath.ToLowerInvariant() + '\')
    Assert-True ($sameInstallationLock.status -eq 'skipped') 'a sync should still wait on the skill-sync lock of its own installation'
    Assert-True ((@($sameInstallationLock.warnings) -join '|') -ceq 'Another Agent Context skill sync or setup is still running.') 'a skipped sync should say that a sync or a setup holds the lock'
    $effortStateBefore = Get-LfText $effortStatePath
    foreach ($lockTimeout in @(1, 0)) {
        $setupWhileLocked = ''
        try {
            $null = Invoke-SyncWhileLockHeld -LockAgentsPath $effortHomes.AgentsPath -Action {
                Invoke-AgentContextSetup @effortHomes -Clients Claude -SkipRepositoryUpdate -ClaudeSkillEffort Disable -LockTimeoutSeconds $lockTimeout
            }
        }
        catch {
            $setupWhileLocked = $_.Exception.Message
        }
        Assert-True ($setupWhileLocked -like 'Another Agent Context skill sync or setup is still running*') "a setup with a lock timeout of $lockTimeout should stop while another run holds the skill-sync lock of its installation"
        Assert-True ((Get-LfText $effortStatePath) -ceq $effortStateBefore) 'a setup that could not take the skill-sync lock should change nothing'
    }
    $lockTimeoutRefused = ''
    try {
        $null = Invoke-AgentContextSetup @effortHomes -Clients Claude -SkipRepositoryUpdate -LockTimeoutSeconds 3601
    }
    catch {
        $lockTimeoutRefused = $_.Exception.Message
    }
    Assert-True ($lockTimeoutRefused -like '*LockTimeoutSeconds*') 'a setup should refuse a lock timeout above 3600 seconds'
    Assert-True ((Get-LfText $effortStatePath) -ceq $effortStateBefore) 'a setup with a refused lock timeout should change nothing'

    $effortDisabled = Invoke-AgentContextSetup @effortHomes -Clients Claude -SkipRepositoryUpdate -ClaudeSkillEffort Disable
    Assert-True ($effortDisabled.status -eq 'passed') 'disabling the projection should pass validation'
    Assert-True (-not [bool]$effortDisabled.claudeSkillEffortEnabled) 'validation should report the disabled projection again'
    Assert-True ((Get-LfText $effortAlphaInstalled) -ceq $effortAlphaSource) 'disabling the projection should restore the repository SKILL.md'
    $effortKeptDisabled = Invoke-AgentContextSetup @effortHomes -Clients Claude -SkipRepositoryUpdate
    Assert-True (-not [bool]$effortKeptDisabled.claudeSkillEffortEnabled) 'an Unchanged rerun should keep the disabled projection'

    $legacyState = Get-Content -LiteralPath $effortStatePath -Raw | ConvertFrom-Json
    $legacyState.claudeNativeSkills.PSObject.Properties.Remove('skillEffort')
    Write-Utf8NoBom -Path $effortStatePath -Content (($legacyState | ConvertTo-Json -Depth 12) + "`n")
    $effortLegacySync = Invoke-AgentContextSkillSync @effortHomes -SkipClaudeAiReport -SkipSkillsUpload -LockTimeoutSeconds 30
    Assert-True ($effortLegacySync.status -eq 'updated') 'a sync over state without a recorded effort choice should reconcile'
    Assert-True ((Get-LfText $effortAlphaInstalled) -ceq $effortAlphaProjected) 'a state without a recorded effort choice should receive the enabled default'
    Assert-True ([bool]((Get-Content -LiteralPath $effortStatePath -Raw | ConvertFrom-Json).claudeNativeSkills.skillEffort)) 'the reconciled state should record the enabled default'

    $effortAlphaLowered = $effortAlphaProjected.Replace('effort: xhigh', 'effort: high')
    Write-Utf8NoBom -Path $effortRouting -Content "{`n  `"routes`": [`n    { `"id`": `"alpha-route`", `"ownerSkill`": `"alpha`", `"claudeEffort`": `"high`" }`n  ]`n}`n"
    Invoke-TestGit @('-C', $effortSeed, 'commit', '-am', 'fixture: lower route effort') | Out-Null
    Invoke-TestGit @('-C', $effortSeed, 'push', 'origin', 'main') | Out-Null
    $effortResync = Invoke-AgentContextSkillSync @effortHomes -SkipClaudeAiReport -SkipSkillsUpload -FetchIntervalMinutes 0 -LockTimeoutSeconds 30
    Assert-True ($effortResync.status -eq 'updated') 'a routing change should make the session sync reconcile'
    Assert-True ((Get-LfText $effortAlphaInstalled) -ceq $effortAlphaLowered) 'a routing change should reach the native copy through the session sync'

    Write-Utf8NoBom -Path $effortRouting -Content "{`n  `"routes`": [`n    { `"id`": `"alpha-route`", `"ownerSkill`": `"alpha`", `"claudeEffort`": `"extreme`" }`n  ]`n}`n"
    Invoke-TestGit @('-C', $effortSeed, 'commit', '-am', 'fixture: unsupported route effort') | Out-Null
    Invoke-TestGit @('-C', $effortSeed, 'push', 'origin', 'main') | Out-Null
    $unsupportedEffortRejected = $false
    try {
        Invoke-AgentContextSetup @effortHomes -Clients Claude | Out-Null
    }
    catch {
        $unsupportedEffortRejected = $_.Exception.Message -like '*unsupported claudeEffort*'
    }
    Assert-True $unsupportedEffortRejected 'an unsupported route effort should fail setup'
    Assert-True ((Get-LfText $effortAlphaInstalled) -ceq $effortAlphaLowered) 'a rejected projection should leave the installed native copy untouched'

    $nativeSeed = Join-Path $temporaryRoot 'native-seed'
    $nativeRemote = Join-Path $temporaryRoot 'native-remote.git'
    $nativeHomes = @{
        RepositoryUrl = $nativeRemote
        RepositoryPath = (Join-Path $temporaryRoot 'native-checkout')
        AgentsPath = (Join-Path $temporaryRoot 'native-user\.agents')
        CodexHome = (Join-Path $temporaryRoot 'native-user\.codex')
        ClaudeHome = (Join-Path $temporaryRoot 'native-user\.claude')
        CopilotHome = (Join-Path $temporaryRoot 'native-user\.copilot')
    }
    New-Item -ItemType Directory -Path $nativeSeed -Force | Out-Null
    Invoke-TestGit @('init', $nativeSeed) | Out-Null
    Invoke-TestGit @('-C', $nativeSeed, 'checkout', '-b', 'main') | Out-Null
    Invoke-TestGit @('-C', $nativeSeed, 'config', 'user.name', 'WBLD4A') | Out-Null
    Invoke-TestGit @('-C', $nativeSeed, 'config', 'user.email', 'fixture@example.invalid') | Out-Null
    Set-FixtureRepositoryContent -Seed $nativeSeed -SkillNames @('alpha', 'beta')
    Add-FixtureBootstrapFiles -Seed $nativeSeed
    Add-FixtureNativeConfigFiles -Seed $nativeSeed
    foreach ($relative in @(
        'setup\shared\AgentContext.Setup.psm1',
        'setup\claude-local\sync-claude-skills.ps1',
        'setup\git-hooks\pre-push',
        'scripts\review_approval.py',
        'scripts\verify_skill_sync.py'
    )) {
        $destination = Join-Path $nativeSeed $relative
        New-Item -ItemType Directory -Path (Split-Path -Parent $destination) -Force | Out-Null
        Copy-Item -LiteralPath (Join-Path $RepositoryRoot $relative) -Destination $destination
    }
    Invoke-TestGit @('-C', $nativeSeed, 'add', '.') | Out-Null
    Invoke-TestGit @('-C', $nativeSeed, 'commit', '-m', 'fixture: native config resources') | Out-Null
    Invoke-TestGit @('init', '--bare', $nativeRemote) | Out-Null
    Invoke-TestGit @('-C', $nativeSeed, 'remote', 'add', 'origin', $nativeRemote) | Out-Null
    Invoke-TestGit @('-C', $nativeSeed, 'push', '-u', 'origin', 'main') | Out-Null

    $nativeSettings = Join-Path $nativeHomes.ClaudeHome 'settings.json'
    $nativeConfig = Join-Path $nativeHomes.CodexHome 'config.toml'
    $nativeStatePath = Join-Path $nativeHomes.AgentsPath 'agent-context.setup-state.json'
    $nativeSettingsOriginal = "{`n  `"model`": `"opus`",`n  `"autoCompactWindow`": 100000,`n  `"permissions`": {`n    `"allow`": [`"Bash(git status)`"]`n  }`n}`n"
    $nativeConfigOriginal = "notify = [`"C:/machine/notify.exe`"]`napproval_policy = `"never`"`nmodel_verbosity = `"high`"`n`n[projects.'C:\some\project']`ntrust_level = `"trusted`"`n"
    Write-Utf8NoBom -Path $nativeSettings -Content $nativeSettingsOriginal
    Write-Utf8NoBom -Path $nativeConfig -Content $nativeConfigOriginal
    $nativeHooks = Join-Path $nativeHomes.CodexHome 'hooks.json'
    Write-Utf8NoBom -Path $nativeHooks -Content "{`"hooks`": {`"Stop`": [{`"hooks`": [{`"type`": `"command`", `"command`": `"user-stop`"}]}]}}`n"
    $nativeFragmentKeyCount = @(Get-Content -LiteralPath (Join-Path $RepositoryRoot 'setup\codex-local\config.fragment.toml') | Where-Object { $_ -match '^\s*([A-Za-z_][A-Za-z0-9_]*\s*=|\[)' }).Count
    $nativeSettingsPointers = @(Get-JsonLeafPointers -Value (Get-Content -LiteralPath (Join-Path $RepositoryRoot 'setup\claude-local\settings.fragment.json') -Raw | ConvertFrom-Json) | Sort-Object)

    $nativeFirst = Invoke-AgentContextSetup @nativeHomes -Clients Claude, Codex -SkillInstallMode Mirror -ClaudeSettingsSync Enable -CodexConfigSync Enable
    Assert-True ($nativeFirst.status -eq 'passed') 'setup with both native config fragments should pass'
    Assert-True ([bool]$nativeFirst.claudeSettingsSyncEnabled) 'validation should report the enabled Claude settings fragment'
    Assert-True ([bool]$nativeFirst.codexConfigSyncEnabled) 'validation should report the enabled Codex config fragment'
    $settingsSyncOffWarning = "Claude settings sync is off, so the repository's Claude settings fragment (setup/claude-local/settings.fragment.json) is not applied; rerun setup with -ClaudeSettingsSync Enable."
    Assert-True (@($nativeFirst.warnings) -notcontains $settingsSyncOffWarning) 'an enabled Claude settings sync should not be warned about'
    $nativeSettingsData = Get-Content -LiteralPath $nativeSettings -Raw | ConvertFrom-Json
    Assert-True ($nativeSettingsData.model -eq 'opus') 'the settings merge should preserve unrelated Claude settings'
    Assert-True (@($nativeSettingsData.permissions.allow)[0] -eq 'Bash(git status)') 'the settings merge should preserve unrelated nested Claude settings'
    Assert-True ($nativeSettingsData.autoCompactWindow -eq 300000) 'the repository fragment should win over a local value for a managed key'
    Assert-True ([bool]$nativeSettingsData.agentPushNotifEnabled) 'the settings merge should add managed keys the user lacked'
    Assert-True (@($nativeSettingsData.deniedMcpServers).Count -eq 3) 'the settings merge should own managed arrays wholesale'
    Assert-True (@($nativeSettingsData.hooks.Stop).Count -eq 1) 'the settings fragment should add the managed Stop hook'
    Assert-True ($null -eq $nativeSettingsData.hooks.PSObject.Properties['SessionStart']) 'the settings fragment should not add a SessionStart hook'
    Assert-True (@(Get-BackupItems $nativeSettings).Count -eq 1) 'the settings merge should back up the changed file once'
    $nativeConfigText = Get-Content -LiteralPath $nativeConfig -Raw
    Assert-True ($nativeConfigText.Contains('notify = ["C:/machine/notify.exe"]')) 'the config merge should preserve the machine-specific notify key'
    Assert-True ($nativeConfigText.Contains("[projects.'C:\some\project']") -and $nativeConfigText.Contains('trust_level = "trusted"')) 'the config merge should preserve project trust entries'
    Assert-True ($nativeConfigText.Contains('model_verbosity = "low"') -and (-not $nativeConfigText.Contains('model_verbosity = "high"'))) 'the repository fragment should win over a local value for a managed key'
    Assert-True ($nativeConfigText.Contains('approval_policy = "never"')) 'a fixture profile without a native policy should preserve the unowned approval policy'
    Assert-True (([regex]::Matches($nativeConfigText, '# agent-context:managed')).Count -eq $nativeFragmentKeyCount) 'every managed config line should carry the managed marker'
    Assert-True (@(Get-BackupItems $nativeConfig).Count -eq 1) 'the config merge should back up the changed file once'
    $nativeStopHooks = @((Get-Content -LiteralPath $nativeHooks -Raw | ConvertFrom-Json).hooks.Stop | ForEach-Object { $_.hooks })
    Assert-True ((@($nativeStopHooks | Where-Object { $_.command -eq 'user-stop' })).Count -eq 1) 'the hooks merge should keep the user Stop hook'
    Assert-True ((@($nativeStopHooks | Where-Object { $_.PSObject.Properties['statusMessage'] -and $_.statusMessage -eq 'Agent Context finisher check' -and $_.commandWindows -like '*finisher_check.py*' })).Count -eq 1) 'the hooks merge should add the managed Codex Stop hook'
    Assert-True (@($nativeFirst.warnings | Where-Object { $_ -like 'Codex Stop hook*trust it through /hooks*' }).Count -eq 1) 'setup should tell the user to trust the new Codex Stop hook'
    $nativeState = Get-Content -LiteralPath $nativeStatePath -Raw | ConvertFrom-Json
    Assert-True ([bool]$nativeState.claudeSettingsSync.enabled -and ($nativeState.claudeSettingsSync.targetPath -eq $nativeSettings)) 'setup state should record the settings fragment target'
    $nativeOwnedPointers = @($nativeState.claudeSettingsSync.owned.PSObject.Properties | ForEach-Object { $_.Name } | Sort-Object)
    Assert-True (($nativeOwnedPointers -join "`n") -ceq ($nativeSettingsPointers -join "`n")) 'setup state should record one ownership digest per managed settings leaf'
    Assert-True ([bool]$nativeState.codexConfigSync.enabled -and ($nativeState.codexConfigSync.targetPath -eq $nativeConfig)) 'setup state should record the config fragment target'

    $nativeSettingsHash = (Get-FileHash -LiteralPath $nativeSettings -Algorithm SHA256).Hash
    $nativeConfigHash = (Get-FileHash -LiteralPath $nativeConfig -Algorithm SHA256).Hash
    $nativeRerun = Invoke-AgentContextSetup @nativeHomes -Clients Claude, Codex -SkipRepositoryUpdate
    Assert-True ($nativeRerun.status -eq 'passed') 'an unchanged rerun should keep both fragments enabled'
    Assert-True ([bool]$nativeRerun.claudeSettingsSyncEnabled -and [bool]$nativeRerun.codexConfigSyncEnabled) 'an unchanged rerun should keep both fragments enabled in validation'
    Assert-True (((Get-FileHash -LiteralPath $nativeSettings -Algorithm SHA256).Hash) -eq $nativeSettingsHash) 'an unchanged rerun should not rewrite Claude settings'
    Assert-True (((Get-FileHash -LiteralPath $nativeConfig -Algorithm SHA256).Hash) -eq $nativeConfigHash) 'an unchanged rerun should not rewrite the Codex config'
    Assert-True (@($nativeRerun.warnings | Where-Object { $_ -like 'Codex Stop hook*' }).Count -eq 0) 'an unchanged rerun should not ask to trust the Codex Stop hook again'
    Assert-True ((@(Get-BackupItems $nativeSettings).Count -eq 1) -and (@(Get-BackupItems $nativeConfig).Count -eq 1)) 'an unchanged rerun should not add backups'

    $nativeRequirementFailures = 0
    foreach ($case in @(
        @{ Clients = @('Codex'); Extra = @{ ClaudeSettingsSync = 'Enable' }; Pattern = '*-ClaudeSettingsSync*requires Claude*' },
        @{ Clients = @('Claude'); Extra = @{ CodexConfigSync = 'Disable' }; Pattern = '*-CodexConfigSync*requires Codex*' }
    )) {
        $caseExtra = $case.Extra
        try {
            Invoke-AgentContextSetup @nativeHomes -Clients $case.Clients -SkipRepositoryUpdate @caseExtra | Out-Null
        }
        catch {
            if ($_.Exception.Message -like $case.Pattern) { $nativeRequirementFailures++ }
        }
    }
    Assert-True ($nativeRequirementFailures -eq 2) 'a fragment switch should require its client in -Clients'

    $nativeCarried = Invoke-AgentContextSetup @nativeHomes -Clients Claude -SkipRepositoryUpdate
    Assert-True ($nativeCarried.status -eq 'passed') 'a Claude-only rerun should pass'
    Assert-True ([bool]$nativeCarried.codexConfigSyncEnabled) 'a run that does not select Codex should carry the Codex fragment state forward'
    Assert-True ([bool](Get-Content -LiteralPath $nativeStatePath -Raw | ConvertFrom-Json).codexConfigSync.enabled) 'carried state should still record the Codex fragment as enabled'
    Assert-True (((Get-FileHash -LiteralPath $nativeConfig -Algorithm SHA256).Hash) -eq $nativeConfigHash) 'a run that does not select Codex should leave its config untouched'

    Write-Utf8NoBom -Path $nativeSettings -Content ((Get-Content -LiteralPath $nativeSettings -Raw).Replace('300000', '1'))
    Write-Utf8NoBom -Path $nativeConfig -Content ((Get-Content -LiteralPath $nativeConfig -Raw).Replace('"low"', '"high"'))
    $nativeDrift = Test-AgentContextSetup -RepositoryPath $nativeHomes.RepositoryPath -AgentsPath $nativeHomes.AgentsPath -CodexHome $nativeHomes.CodexHome -ClaudeHome $nativeHomes.ClaudeHome -CopilotHome $nativeHomes.CopilotHome -Clients Claude, Codex
    Assert-True ($nativeDrift.status -eq 'failed') 'validation should fail when a managed key drifts'
    Assert-True ((@($nativeDrift.errors | Where-Object { $_ -like 'Claude settings fragment is different*' })).Count -eq 1) 'validation should name the drifted Claude settings fragment'
    Assert-True ((@($nativeDrift.errors | Where-Object { $_ -like 'Codex config fragment is different*' })).Count -eq 1) 'validation should name the drifted Codex config fragment'
    $nativeClaudeDrift = Test-AgentContextSetup -RepositoryPath $nativeHomes.RepositoryPath -AgentsPath $nativeHomes.AgentsPath -CodexHome $nativeHomes.CodexHome -ClaudeHome $nativeHomes.ClaudeHome -CopilotHome $nativeHomes.CopilotHome -Clients Claude
    Assert-True ((@($nativeClaudeDrift.errors | Where-Object { $_ -like 'Claude settings fragment is different*' })).Count -eq 1) 'a Claude-only validation should fail on the drifted Claude settings fragment'
    Assert-True ((@($nativeClaudeDrift.errors | Where-Object { $_ -like 'Codex config fragment is different*' })).Count -eq 0) 'a Claude-only validation should not fail on the drifted Codex config fragment'
    Assert-True ((@($nativeClaudeDrift.warnings | Where-Object { $_ -like 'Codex config fragment is different*Rerun setup for Codex.' })).Count -eq 1) 'a Claude-only validation should warn about the drifted Codex config and name its setup run'
    $nativeRepaired = Invoke-AgentContextSetup @nativeHomes -Clients Claude, Codex -SkipRepositoryUpdate
    Assert-True ($nativeRepaired.status -eq 'passed') 'a rerun should repair drifted managed keys'
    Assert-True ((Get-Content -LiteralPath $nativeSettings -Raw | ConvertFrom-Json).autoCompactWindow -eq 300000) 'a rerun should re-apply the repository value to the settings'
    Assert-True ((Get-Content -LiteralPath $nativeConfig -Raw).Contains('model_verbosity = "low"')) 'a rerun should re-apply the repository value to the config'
    Assert-True ((@(Get-BackupItems $nativeSettings).Count -eq 2) -and (@(Get-BackupItems $nativeConfig).Count -eq 2)) 'repairing drift should back up the changed files once more'

    foreach ($nativeFragmentRelative in @('setup\claude-local\settings.fragment.json', 'setup\codex-local\config.fragment.toml')) {
        $nativeFragmentPath = Join-Path $nativeHomes.RepositoryPath $nativeFragmentRelative
        $nativeFragmentOriginal = Get-Content -LiteralPath $nativeFragmentPath -Raw
        Write-Utf8NoBom -Path $nativeFragmentPath -Content ($nativeFragmentOriginal + "`n")
        $nativeDirtyFragment = Test-AgentContextSetup -RepositoryPath $nativeHomes.RepositoryPath -AgentsPath $nativeHomes.AgentsPath -CodexHome $nativeHomes.CodexHome -ClaudeHome $nativeHomes.ClaudeHome -CopilotHome $nativeHomes.CopilotHome -Clients Claude, Codex -AllowUnrelatedLocalChanges
        Write-Utf8NoBom -Path $nativeFragmentPath -Content $nativeFragmentOriginal
        Assert-True ($nativeDirtyFragment.status -eq 'failed') "tolerant validation should reject a local change to $nativeFragmentRelative"
        Assert-True ((@($nativeDirtyFragment.errors | Where-Object { $_ -like 'Protected Agent Context installation inputs have local changes*' })).Count -eq 1) "tolerant validation should name the protected inputs when $nativeFragmentRelative changes"
    }
    $nativeFragmentsRestored = Test-AgentContextSetup -RepositoryPath $nativeHomes.RepositoryPath -AgentsPath $nativeHomes.AgentsPath -CodexHome $nativeHomes.CodexHome -ClaudeHome $nativeHomes.ClaudeHome -CopilotHome $nativeHomes.CopilotHome -Clients Claude, Codex -AllowUnrelatedLocalChanges
    Assert-True ($nativeFragmentsRestored.status -eq 'passed') 'tolerant validation should pass again once the fragments are restored'

    $nativeConfigBroken = (Get-Content -LiteralPath $nativeConfig -Raw) + "this is = = broken`n"
    Write-Utf8NoBom -Path $nativeConfig -Content $nativeConfigBroken
    $nativeSettingsHash = (Get-FileHash -LiteralPath $nativeSettings -Algorithm SHA256).Hash
    $nativeStateHash = (Get-FileHash -LiteralPath $nativeStatePath -Algorithm SHA256).Hash
    $nativePreflightFailed = $false
    try {
        Invoke-AgentContextSetup @nativeHomes -Clients Claude, Codex -SkipRepositoryUpdate -ClaudeSettingsSync Disable | Out-Null
    }
    catch {
        $nativePreflightFailed = $_.Exception.Message -like 'Codex config fragment check failed*'
    }
    Assert-True $nativePreflightFailed 'an invalid Codex config should fail the run with a named error'
    Assert-True (((Get-FileHash -LiteralPath $nativeSettings -Algorithm SHA256).Hash) -eq $nativeSettingsHash) 'a failed preflight should not touch the Claude settings'
    Assert-True (((Get-FileHash -LiteralPath $nativeStatePath -Algorithm SHA256).Hash) -eq $nativeStateHash) 'a failed preflight should not touch the setup state'
    Assert-True ((Get-Content -LiteralPath $nativeConfig -Raw) -ceq $nativeConfigBroken) 'a failed preflight should not touch the invalid config'
    Write-Utf8NoBom -Path $nativeConfig -Content ($nativeConfigBroken.Replace("this is = = broken`n", ''))

    $nativeWithHook = Invoke-AgentContextSetup @nativeHomes -Clients Claude, Codex -SkipRepositoryUpdate -ClaudeSessionSync Enable
    Assert-True ($nativeWithHook.status -eq 'passed') 'enabling the session hook next to the settings fragment should pass'
    $nativeWithHookSettings = Get-Content -LiteralPath $nativeSettings -Raw | ConvertFrom-Json
    Assert-True (@($nativeWithHookSettings.hooks.SessionStart).Count -eq 1) 'the session hook should be added beside the settings fragment'
    Assert-True ($nativeWithHookSettings.autoCompactWindow -eq 300000) 'enabling the session hook should keep the managed settings keys'

    $nativeDisabled = Invoke-AgentContextSetup @nativeHomes -Clients Claude, Codex -SkipRepositoryUpdate -ClaudeSettingsSync Disable -CodexConfigSync Disable
    Assert-True ($nativeDisabled.status -eq 'passed') 'disabling both fragments should pass'
    Assert-True ((-not [bool]$nativeDisabled.claudeSettingsSyncEnabled) -and (-not [bool]$nativeDisabled.codexConfigSyncEnabled)) 'validation should report both fragments disabled'
    Assert-True (@($nativeDisabled.warnings) -ccontains $settingsSyncOffWarning) 'a disabled Claude settings sync should be a warning while the checkout has the fragment'
    $nativeValidation = @{
        RepositoryPath = $nativeHomes.RepositoryPath
        AgentsPath = $nativeHomes.AgentsPath
        CodexHome = $nativeHomes.CodexHome
        ClaudeHome = $nativeHomes.ClaudeHome
        CopilotHome = $nativeHomes.CopilotHome
    }
    Assert-True (@((Test-AgentContextSetup @nativeValidation -Clients Codex).warnings) -notcontains $settingsSyncOffWarning) 'a validation without Claude should not warn about the Claude settings sync'
    $nativeRequiredName = 'AGENT_CONTEXT_TEST_' + [Guid]::NewGuid().ToString('N')
    $nativeRequiredRegistry = Join-Path $nativeHomes.RepositoryPath 'setup\required\environment.json'
    Write-Utf8NoBom -Path $nativeRequiredRegistry -Content "{`"variables`": [{`"name`": `"$nativeRequiredName`"}]}`n"
    try {
        $nativeRequired = Test-AgentContextSetup @nativeValidation -Clients Codex -AllowUnrelatedLocalChanges
    }
    finally {
        Remove-Item -LiteralPath (Split-Path -Parent $nativeRequiredRegistry) -Recurse -Force
    }
    Assert-True ($nativeRequired.status -eq 'passed') 'an unset required variable should leave the validation passing'
    Assert-True (@($nativeRequired.warnings) -ccontains "Required environment variables are not set: $nativeRequiredName. Run the 'required:env' script (setup/required/set-user-environment.ps1).") 'the PowerShell validator should warn about an unset required variable'
    $nativeDisabledSettings = Get-Content -LiteralPath $nativeSettings -Raw | ConvertFrom-Json
    Assert-True ($nativeDisabledSettings.model -eq 'opus') 'disabling should preserve unrelated Claude settings'
    Assert-True (@($nativeDisabledSettings.permissions.allow)[0] -eq 'Bash(git status)') 'disabling should preserve unrelated nested Claude settings'
    foreach ($managedKey in @('autoCompactWindow', 'agentPushNotifEnabled', 'inputNeededNotifEnabled', 'deniedMcpServers')) {
        Assert-True ($null -eq $nativeDisabledSettings.PSObject.Properties[$managedKey]) "disabling should remove the managed settings key $managedKey"
    }
    Assert-True (@($nativeDisabledSettings.hooks.SessionStart).Count -eq 1) 'disabling the settings fragment should keep the managed session hook'
    Assert-True ($null -eq $nativeDisabledSettings.hooks.PSObject.Properties['Stop']) 'disabling the settings fragment should remove the managed Stop hook'
    $nativeDisabledConfig = Get-Content -LiteralPath $nativeConfig -Raw
    Assert-True ((-not $nativeDisabledConfig.Contains('agent-context:managed')) -and (-not $nativeDisabledConfig.Contains('[agents]')) -and (-not $nativeDisabledConfig.Contains('[features]'))) 'disabling should remove every managed config line and table'
    Assert-True ($nativeDisabledConfig.Contains('notify = ["C:/machine/notify.exe"]') -and $nativeDisabledConfig.Contains("[projects.'C:\some\project']")) 'disabling should preserve unrelated Codex config'
    $nativeDisabledStop = @((Get-Content -LiteralPath $nativeHooks -Raw | ConvertFrom-Json).hooks.Stop | ForEach-Object { $_.hooks })
    Assert-True (($nativeDisabledStop.Count -eq 1) -and ($nativeDisabledStop[0].command -eq 'user-stop')) 'disabling should remove only the managed Codex Stop hook'
    $nativeDisabledState = Get-Content -LiteralPath $nativeStatePath -Raw | ConvertFrom-Json
    Assert-True ((-not [bool]$nativeDisabledState.claudeSettingsSync.enabled) -and (-not [bool]$nativeDisabledState.codexConfigSync.enabled)) 'setup state should record both fragments as disabled'
    $nativeKeptDisabled = Invoke-AgentContextSetup @nativeHomes -Clients Claude, Codex -SkipRepositoryUpdate
    Assert-True ((-not [bool]$nativeKeptDisabled.claudeSettingsSyncEnabled) -and (-not [bool]$nativeKeptDisabled.codexConfigSyncEnabled)) 'an Unchanged rerun should keep both fragments disabled'
    Assert-True ($null -eq (Get-Content -LiteralPath $nativeSettings -Raw | ConvertFrom-Json).PSObject.Properties['autoCompactWindow']) 'an Unchanged rerun should not re-add disabled settings'

    Invoke-AgentContextSetup @nativeHomes -Clients Claude, Codex -SkipRepositoryUpdate -ClaudeSettingsSync Enable -CodexConfigSync Enable | Out-Null
    $nativeClaudeFragment = Join-Path $nativeSeed 'setup\claude-local\settings.fragment.json'
    Write-Utf8NoBom -Path $nativeClaudeFragment -Content ((Get-Content -LiteralPath $nativeClaudeFragment -Raw).Replace('300000', '350000'))
    Invoke-TestGit @('-C', $nativeSeed, 'add', '-A') | Out-Null
    Invoke-TestGit @('-C', $nativeSeed, 'commit', '-m', 'fixture: raise auto compact window') | Out-Null
    Invoke-TestGit @('-C', $nativeSeed, 'push', 'origin', 'main') | Out-Null
    $nativeSync = Invoke-AgentContextSkillSync @nativeHomes -SkipClaudeAiReport -SkipSkillsUpload -FetchIntervalMinutes 0 -LockTimeoutSeconds 30
    Assert-True ($nativeSync.status -eq 'updated') 'a changed settings fragment should make the session sync reconcile'
    Assert-True ((Get-Content -LiteralPath $nativeSettings -Raw | ConvertFrom-Json).autoCompactWindow -eq 350000) 'the session sync should apply the changed settings fragment'
    Assert-True ((Get-Content -LiteralPath $nativeConfig -Raw).Contains('model_verbosity = "low"')) 'the session sync should not touch the Codex config'

    $nativeCodexFragment = Join-Path $nativeSeed 'setup\codex-local\config.fragment.toml'
    Write-Utf8NoBom -Path $nativeCodexFragment -Content ((Get-Content -LiteralPath $nativeCodexFragment -Raw).Replace('"low"', '"medium"'))
    Invoke-TestGit @('-C', $nativeSeed, 'add', '-A') | Out-Null
    Invoke-TestGit @('-C', $nativeSeed, 'commit', '-m', 'fixture: raise verbosity') | Out-Null
    Invoke-TestGit @('-C', $nativeSeed, 'push', 'origin', 'main') | Out-Null
    $nativeCodexSync = Invoke-AgentContextSkillSync @nativeHomes -SkipClaudeAiReport -SkipSkillsUpload -FetchIntervalMinutes 0 -LockTimeoutSeconds 30
    Assert-True ((@($nativeCodexSync.warnings | Where-Object { $_ -like 'The Codex config fragment changed*' })).Count -eq 1) 'the session sync should report a changed Codex config fragment'
    Assert-True ((Get-Content -LiteralPath $nativeConfig -Raw).Contains('model_verbosity = "low"')) 'the session sync should leave the Codex config for a Codex setup run'
    Write-Utf8NoBom -Path $nativeClaudeFragment -Content ((Get-Content -LiteralPath $nativeClaudeFragment -Raw).Replace('350000', '360000'))
    Invoke-TestGit @('-C', $nativeSeed, 'add', '-A') | Out-Null
    Invoke-TestGit @('-C', $nativeSeed, 'commit', '-m', 'fixture: raise auto compact window again') | Out-Null
    Invoke-TestGit @('-C', $nativeSeed, 'push', 'origin', 'main') | Out-Null
    $nativeStaleCodexSync = Invoke-AgentContextSkillSync @nativeHomes -SkipClaudeAiReport -SkipSkillsUpload -FetchIntervalMinutes 0 -LockTimeoutSeconds 30
    Assert-True ($nativeStaleCodexSync.status -eq 'updated') 'a reconciling session sync should not end blocked while the Codex config lags its fragment'
    Assert-True ((@($nativeStaleCodexSync.warnings | Where-Object { $_ -like '*Codex config fragment is different*Rerun setup for Codex.' })).Count -eq 1) 'the session sync should warn about the outdated Codex config and name its setup run'
    Assert-True ((Get-Content -LiteralPath $nativeSettings -Raw | ConvertFrom-Json).autoCompactWindow -eq 360000) 'the session sync should apply the changed settings fragment'
    Assert-True ((Get-Content -LiteralPath $nativeConfig -Raw).Contains('model_verbosity = "low"')) 'the session sync should leave the Codex config for a Codex setup run'
    $nativeCodexRerun = Invoke-AgentContextSetup @nativeHomes -Clients Codex -SkipRepositoryUpdate
    Assert-True ($nativeCodexRerun.status -eq 'passed') 'a Codex run should pass after the fragment changed'
    Assert-True ((Get-Content -LiteralPath $nativeConfig -Raw).Contains('model_verbosity = "medium"')) 'a Codex run should apply the changed config fragment'

    Write-Utf8NoBom -Path $nativeCodexFragment -Content ((Get-Content -LiteralPath $nativeCodexFragment -Raw).Replace('"medium"', '"high"'))
    Write-Utf8NoBom -Path $nativeClaudeFragment -Content ((Get-Content -LiteralPath $nativeClaudeFragment -Raw).Replace('360000', '370000'))
    Invoke-TestGit @('-C', $nativeSeed, 'add', '-A') | Out-Null
    Invoke-TestGit @('-C', $nativeSeed, 'commit', '-m', 'fixture: change both native fragments') | Out-Null
    Invoke-TestGit @('-C', $nativeSeed, 'push', 'origin', 'main') | Out-Null
    $nativeBothSync = Invoke-AgentContextSkillSync @nativeHomes -SkipClaudeAiReport -SkipSkillsUpload -FetchIntervalMinutes 0 -LockTimeoutSeconds 30
    Assert-True ($nativeBothSync.status -eq 'updated') 'a sync whose commits change both fragments should not end blocked'
    Assert-True ((@($nativeBothSync.warnings | Where-Object { $_ -like 'The Codex config fragment changed*' })).Count -eq 1) 'the sync should keep the Codex fragment warning'
    Assert-True ((@($nativeBothSync.warnings | Where-Object { $_ -like '*Codex config fragment is different*Rerun setup for Codex.' })).Count -eq 1) 'the sync should warn about the outdated Codex config and name its setup run'
    Assert-True ((Get-Content -LiteralPath $nativeSettings -Raw | ConvertFrom-Json).autoCompactWindow -eq 370000) 'the sync should apply the changed settings fragment'
    $nativeCodexCatchUp = Invoke-AgentContextSetup @nativeHomes -Clients Codex -SkipRepositoryUpdate
    Assert-True ($nativeCodexCatchUp.status -eq 'passed') 'a Codex run should clear the lagging config'
    Assert-True ((Get-Content -LiteralPath $nativeConfig -Raw).Contains('model_verbosity = "high"')) 'a Codex run should apply the fragment changed with the settings'

    $nativeSyncFragment = Join-Path $nativeHomes.RepositoryPath 'setup\claude-local\settings.fragment.json'
    Add-Content -LiteralPath $nativeSyncFragment -Value ' '
    $nativeSyncBlocked = Invoke-AgentContextSkillSync @nativeHomes -SkipClaudeAiReport -SkipSkillsUpload -FetchIntervalMinutes 0 -LockTimeoutSeconds 30
    Assert-True ($nativeSyncBlocked.status -eq 'blocked') 'a locally edited settings fragment should block the session sync'
    Assert-True ((@($nativeSyncBlocked.errors | Where-Object { $_ -like 'Protected Agent Context installation inputs*' })).Count -eq 1) 'the blocked session sync should explain the protected fragment'
    Invoke-TestGit @('-C', $nativeHomes.RepositoryPath, 'checkout', '--', 'setup/claude-local/settings.fragment.json') | Out-Null

    $nativeSessionOff = Invoke-AgentContextSetup @nativeHomes -Clients Claude, Codex -SkipRepositoryUpdate -ClaudeSessionSync Disable
    Assert-True ($nativeSessionOff.status -eq 'passed') 'disabling the session hook should pass while the settings fragment stays enabled'
    $nativeSessionOffSettings = Get-Content -LiteralPath $nativeSettings -Raw | ConvertFrom-Json
    Assert-True ($null -eq $nativeSessionOffSettings.hooks.PSObject.Properties['SessionStart']) 'disabling the session hook should remove only the managed hook'
    Assert-True (@($nativeSessionOffSettings.hooks.Stop).Count -eq 1) 'disabling the session hook should keep the fragment Stop hook'
    Assert-True ($nativeSessionOffSettings.autoCompactWindow -eq 370000) 'disabling the session hook should keep the managed settings keys'

    $scopedSeed = Join-Path $temporaryRoot 'scoped-seed'
    $scopedRemote = Join-Path $temporaryRoot 'scoped-remote.git'
    $scopedHomes = @{
        RepositoryUrl = $scopedRemote
        RepositoryPath = (Join-Path $temporaryRoot 'scoped-checkout')
        AgentsPath = (Join-Path $temporaryRoot 'scoped-user\.agents')
        CodexHome = (Join-Path $temporaryRoot 'scoped-user\.codex')
        ClaudeHome = (Join-Path $temporaryRoot 'scoped-user\.claude')
        CopilotHome = (Join-Path $temporaryRoot 'scoped-user\.copilot')
    }
    New-Item -ItemType Directory -Path $scopedSeed -Force | Out-Null
    Invoke-TestGit @('init', $scopedSeed) | Out-Null
    Invoke-TestGit @('-C', $scopedSeed, 'checkout', '-b', 'main') | Out-Null
    Invoke-TestGit @('-C', $scopedSeed, 'config', 'user.name', 'WBLD4A') | Out-Null
    Invoke-TestGit @('-C', $scopedSeed, 'config', 'user.email', 'fixture@example.invalid') | Out-Null
    Set-FixtureRepositoryContent -Seed $scopedSeed -SkillNames @('alpha', 'app-one', 'app-tracked') -NestedSkillNames @('app-one', 'app-tracked') -NestedSkillBucket 'repositories/fixture__repository'
    Add-FixtureBootstrapFiles -Seed $scopedSeed
    Invoke-TestGit @('-C', $scopedSeed, 'add', '.') | Out-Null
    Invoke-TestGit @('-C', $scopedSeed, 'commit', '-m', 'fixture: repository-scoped skills') | Out-Null
    Invoke-TestGit @('init', '--bare', $scopedRemote) | Out-Null
    Invoke-TestGit @('-C', $scopedSeed, 'remote', 'add', 'origin', $scopedRemote) | Out-Null
    Invoke-TestGit @('-C', $scopedSeed, 'push', '-u', 'origin', 'main') | Out-Null

    $scopedApp = Join-Path $temporaryRoot 'scoped-app'
    New-Item -ItemType Directory -Path $scopedApp -Force | Out-Null
    Invoke-TestGit @('init', $scopedApp) | Out-Null
    Invoke-TestGit @('-C', $scopedApp, 'checkout', '-b', 'main') | Out-Null
    Invoke-TestGit @('-C', $scopedApp, 'config', 'user.name', 'WBLD4A') | Out-Null
    Invoke-TestGit @('-C', $scopedApp, 'config', 'user.email', 'fixture@example.invalid') | Out-Null
    Write-Utf8NoBom -Path (Join-Path $scopedApp 'README.md') -Content "Application.`n"
    Write-Utf8NoBom -Path (Join-Path $scopedApp '.claude\skills\app-tracked\SKILL.md') -Content "---`nname: app-tracked`n---`n"
    Invoke-TestGit @('-C', $scopedApp, 'add', '.') | Out-Null
    Invoke-TestGit @('-C', $scopedApp, 'commit', '-m', 'fixture: application') | Out-Null
    Invoke-TestGit @('-C', $scopedApp, 'remote', 'add', 'origin', 'https://example.invalid/Fixture/Repository.git') | Out-Null
    $scopedNative = Join-Path $scopedHomes.ClaudeHome 'skills'
    $scopedMirror = Join-Path $scopedApp '.claude\skills\app-one'
    $scopedExclude = Join-Path $scopedApp '.git\info\exclude'
    $scopedStatePath = Join-Path $scopedHomes.AgentsPath 'agent-context.setup-state.json'
    function Test-ScopedAppClean {
        return (@(Invoke-TestGit @('-C', $scopedApp, 'status', '--porcelain', '--untracked-files=all')).Count -eq 0)
    }
    function Get-ScopedExcludeText {
        if (Test-Path -LiteralPath $scopedExclude -PathType Leaf) { return [System.IO.File]::ReadAllText($scopedExclude) }
        return ''
    }

    $scopedInstalled = Invoke-AgentContextSetup @scopedHomes -Clients Claude -ClaudeNativeSkills Enable -ClaudeRepositoryCheckouts $scopedApp
    Assert-True ($scopedInstalled.status -eq 'passed') 'repository-scoped skills should install into a verified checkout'
    Assert-True (Test-Path -LiteralPath (Join-Path $scopedMirror '.agent-context-managed.json') -PathType Leaf) 'the checkout should receive an installer-managed mirror'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $scopedNative 'app-one'))) 'a placed repository skill should leave the user-wide Claude skills'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $scopedNative 'app-tracked\SKILL.md'))) 'a tracked name must not trigger a global fallback by default'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $scopedApp '.claude\skills\app-tracked\.agent-context-managed.json'))) 'a tracked checkout skill should never be touched'
    Assert-True ((@($scopedInstalled.warnings | Where-Object { $_ -like "Repository skill 'app-tracked' cannot be placed*(content_duplication)." })).Count -eq 1) 'setup should classify a tracked name whose skill does not name its source'
    $conflictRoot = Join-Path $temporaryRoot 'name-conflicts'
    $conflictSkills = Join-Path $conflictRoot 'skills'
    Write-Utf8NoBom -Path (Join-Path $conflictSkills 'adapter\SKILL.md') -Content "---`nname: adapter`n---`n`nRead ``.claude/skills/adapter/SKILL.md`` first.`n"
    Write-Utf8NoBom -Path (Join-Path $conflictSkills 'copy\SKILL.md') -Content "---`nname: copy`n---`n"
    Write-Utf8NoBom -Path (Join-Path $conflictRoot 'repository\setup\claude-local\settings.fragment.json') -Content '{"skillOverrides": {"adapter": "name-only", "copy": "off", "general": "OFF"}}'
    $conflictCheckout = [PSCustomObject]@{ RepositoryName = 'fixture/repository'; Root = (Join-Path $conflictRoot 'app\.claude\skills'); TrackedNames = @{ adapter = $false; copy = $false; general = $false } }
    $conflictEntries = @(
        [PSCustomObject]@{ Name = 'adapter'; RelativePath = '.agents/skills/repositories/Fixture__Repository/adapter'; SourcePath = (Join-Path $conflictSkills 'adapter') },
        [PSCustomObject]@{ Name = 'copy'; RelativePath = '.agents/skills/repositories/Fixture__Repository/copy'; SourcePath = (Join-Path $conflictSkills 'copy') },
        [PSCustomObject]@{ Name = 'general'; RelativePath = '.agents/skills/general'; SourcePath = (Join-Path $conflictSkills 'copy') }
    )
    foreach ($badPath in @(
        '.agents/skills/repositories/Fixture__Repository/group/private-skill',
        '.agents/skills/Repositories/Fixture__Repository/private-skill'
    )) {
        $malformedScopeRejected = & $SetupModule {
            param($RelativePath)
            $bad = [PSCustomObject]@{ Name = 'private-skill'; RelativePath = $RelativePath }
            try {
                Get-SelectedSharedSkills -Entries @($bad) -GlobalScopes @{} | Out-Null
                return $false
            } catch {
                return ($_.Exception.Message -like '*Malformed repository-scoped skill path*')
            }
        } $badPath
        Assert-True $malformedScopeRejected "malformed repository scope must not become a global skill: $badPath"
    }
    $conflictWarnings = New-Object 'System.Collections.Generic.List[string]'
    $conflictPlacement = & $SetupModule {
        param($Entries, $Checkout, $Warnings)
        Get-ClaudeSkillPlacement -Entries $Entries -Checkouts @($Checkout) -RepositoryIdentity 'fixture' -GlobalScopes @{ 'fixture/repository' = $true } -Warnings $Warnings
    } $conflictEntries $conflictCheckout $conflictWarnings
    Assert-True (@($conflictPlacement.NativeEntries).Count -eq 3) 'every conflicting name should stay user-wide'
    Assert-True (@($conflictWarnings | Where-Object { $_ -like "*'adapter'*" }).Count -eq 0) 'an adapter naming its tracked source should raise no warning'
    Assert-True (@($conflictWarnings | Where-Object { $_ -like "Repository skill 'copy'*(content_duplication)." }).Count -eq 1) 'a copy without its source should be content_duplication'
    Assert-True (@($conflictWarnings | Where-Object { $_ -like "User-wide Claude skill 'general'*(discovery_collision)." }).Count -eq 1) 'a shadowing general skill should be discovery_collision'
    $conflictHidden = @(& $SetupModule {
        param($Checkout, $Path)
        Get-ClaudeHiddenSkillWarnings -Checkouts @($Checkout) -RepositoryPath $Path
    } $conflictCheckout (Join-Path $conflictRoot 'repository'))
    Assert-True (($conflictHidden.Count -eq 1) -and ($conflictHidden[0] -like "*for 'copy' to 'off' (discovery_collision).")) 'only an exact off override of a tracked name should warn'
    $mirrorApp = Join-Path $conflictRoot 'mirror-app'
    Write-Utf8NoBom -Path (Join-Path $mirrorApp '.agents\skills\copy\SKILL.md') -Content "---`nname: copy`n---`n"
    Write-Utf8NoBom -Path (Join-Path $mirrorApp '.agents\skills\general\notes.md') -Content "No skill file.`n"
    Invoke-TestGit @('init', $mirrorApp) | Out-Null
    Invoke-TestGit @('-C', $mirrorApp, 'add', '-A') | Out-Null
    $mirrorWarnings = @(& $SetupModule {
        param($Entries, $Path, $Mode)
        Get-SharedMirrorSkillWarnings -Entries $Entries -Checkouts @([PSCustomObject]@{ Path = $Path }) -Mode $Mode
    } $conflictEntries $mirrorApp 'Mirror')
    Assert-True (($mirrorWarnings.Count -eq 1) -and ($mirrorWarnings[0] -like "Shared skill 'copy' is a mirror*(discovery_collision).")) 'a mirror named like a tracked Codex skill should warn'
    $junctionWarnings = @(& $SetupModule {
        param($Entries, $Path, $Mode)
        Get-SharedMirrorSkillWarnings -Entries $Entries -Checkouts @([PSCustomObject]@{ Path = $Path }) -Mode $Mode
    } $conflictEntries $mirrorApp 'Junction')
    Assert-True ($junctionWarnings.Count -eq 0) 'a junction surface should not warn about a tracked Codex skill'
    Assert-True ((Get-ScopedExcludeText).Contains('/.claude/skills/app-one/')) 'the mirror should be excluded from Git'
    Assert-True (Test-ScopedAppClean) 'the checkout status should stay clean'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $scopedHomes.AgentsPath 'skills\app-one'))) 'scoped skills should not be exposed by the shared catalog by default'
    $scopedSurface = @($scopedInstalled.surfaces | Where-Object { $_.id -eq 'claude-repository' })
    Assert-True (($scopedSurface.Count -eq 1) -and ($scopedSurface[0].installedSkillCount -eq 1)) 'validation should report the repository surface'
    Assert-True ((@($scopedInstalled.surfaces | Where-Object { $_.id -eq 'claude-native' }))[0].installedSkillCount -eq 1) 'the Claude-native surface should hold only the user-wide skills'
    $scopedState = Get-Content -LiteralPath $scopedStatePath -Raw | ConvertFrom-Json
    Assert-True ((@($scopedState.PSObject.Properties.Name) -join ',') -like '*claudeNativeSkills,claudeRepositorySkills,claudeSessionSync*') 'setup state should record the repository skills after the native skills'
    Assert-True ((@($scopedState.claudeRepositorySkills.checkouts) -join ';') -eq $scopedApp) 'setup state should record the configured checkout'

    $scopedRerun = Invoke-AgentContextSetup @scopedHomes -Clients Claude -SkipRepositoryUpdate
    Assert-True ($scopedRerun.status -eq 'passed') 'an Unchanged rerun should keep the recorded checkout'
    Assert-True (Test-Path -LiteralPath (Join-Path $scopedMirror 'SKILL.md') -PathType Leaf) 'an Unchanged rerun should keep the mirror'
    $scopedSync = Invoke-AgentContextSkillSync @scopedHomes -SkipClaudeAiReport -SkipSkillsUpload -LockTimeoutSeconds 30
    Assert-True ($scopedSync.status -eq 'current') 'a sync right after setup should find the repository surface current'
    Remove-Item -LiteralPath $scopedMirror -Recurse -Force
    $scopedRepair = Invoke-AgentContextSkillSync @scopedHomes -SkipClaudeAiReport -SkipSkillsUpload -LockTimeoutSeconds 30
    Assert-True ($scopedRepair.status -eq 'updated') 'a missing repository mirror should make the session sync reconcile'
    Assert-True ((@($scopedRepair.actions | Where-Object { $_ -like '*, 1 in repository checkouts.' })).Count -eq 1) 'the reconcile message should count the repository skills'
    Assert-True (Test-Path -LiteralPath (Join-Path $scopedMirror 'SKILL.md') -PathType Leaf) 'the session sync should restore the mirror'

    $scopedCleared = Invoke-AgentContextSetup @scopedHomes -Clients Claude -SkipRepositoryUpdate -ClaudeRepositoryCheckouts ''
    Assert-True ($scopedCleared.status -eq 'passed') 'clearing the checkouts should pass validation'
    Assert-True (-not (Test-Path -LiteralPath $scopedMirror)) 'clearing the checkouts should remove the mirror'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $scopedNative 'app-one\SKILL.md'))) 'clearing the checkouts should not publish the skill user-wide'
    Assert-True (-not (Get-ScopedExcludeText).Contains('# BEGIN Agent Context managed Claude skills')) 'clearing the checkouts should remove the exclude block'
    Assert-True (Test-ScopedAppClean) 'the checkout status should stay clean after clearing'

    $scopedMissing = Join-Path $temporaryRoot 'scoped-missing'
    $scopedSkipped = Invoke-AgentContextSetup @scopedHomes -Clients Claude -SkipRepositoryUpdate -ClaudeRepositoryCheckouts "$scopedMissing;$scopedApp"
    Assert-True ($scopedSkipped.status -eq 'passed') 'a missing checkout should not block setup'
    Assert-True ((@($scopedSkipped.warnings | Where-Object { $_ -like "Configured Claude repository checkout is missing: $scopedMissing*" })).Count -eq 1) 'a missing checkout should be reported'
    Assert-True (Test-Path -LiteralPath (Join-Path $scopedMirror '.agent-context-managed.json') -PathType Leaf) 'the verified checkout should receive the mirror again'

    $scopedLinked = Join-Path $temporaryRoot 'scoped-app-linked'
    Invoke-TestGit @('-C', $scopedApp, 'worktree', 'add', '-b', 'side', $scopedLinked) | Out-Null
    $scopedLinkedRun = Invoke-AgentContextSetup @scopedHomes -Clients Claude -SkipRepositoryUpdate -ClaudeRepositoryCheckouts "$scopedApp;$scopedLinked"
    Assert-True ($scopedLinkedRun.status -eq 'passed') 'a linked worktree should not block setup'
    Assert-True ((@($scopedLinkedRun.warnings | Where-Object { $_ -like "Configured Claude repository checkout is a linked worktree, which shares the Git exclude file of its main work tree: $scopedLinked*" })).Count -eq 1) 'a linked worktree should be skipped with a warning'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $scopedLinked '.claude\skills\app-one'))) 'a linked worktree should receive no mirror'
    Assert-True (Test-Path -LiteralPath (Join-Path $scopedMirror '.agent-context-managed.json') -PathType Leaf) 'the main work tree should keep its mirror'

    Write-Utf8NoBom -Path (Join-Path $scopedMirror 'SKILL.md') -Content "---`nname: app-one`n---`nEdited.`n"
    $scopedBackedUp = Invoke-AgentContextSetup @scopedHomes -Clients Claude -SkipRepositoryUpdate -ClaudeRepositoryCheckouts ''
    Assert-True ($scopedBackedUp.status -eq 'passed') 'an edited obsolete mirror should not block setup'
    Assert-True (@(Get-ChildItem -LiteralPath (Join-Path $scopedApp '.claude\skills') -Directory -Force -Filter 'app-one.backup-*').Count -eq 0) 'a backup should never stay in the skill root'
    $scopedBackups = @(Get-ChildItem -LiteralPath (Join-Path $scopedApp '.claude\.agent-context-skill-backups') -Directory -Force -Filter 'app-one.backup-*')
    Assert-True ($scopedBackups.Count -eq 1) 'an edited obsolete mirror should be backed up'
    Assert-True ((Get-ScopedExcludeText).Contains('/.claude/.agent-context-skill-backups/app-one.backup-*/')) 'the backup should stay excluded from Git'
    Assert-True (Test-ScopedAppClean) 'the checkout status should stay clean with a backup'
    Remove-Item -LiteralPath $scopedBackups[0].FullName -Recurse -Force

    $scopedStart = '# BEGIN Agent Context managed Claude skills'
    [System.IO.File]::WriteAllText($scopedExclude, "# user`n$scopedStart`n/keep-me/`n" + (Get-ScopedExcludeText))
    $scopedDamaged = Invoke-AgentContextSetup @scopedHomes -Clients Claude -SkipRepositoryUpdate -ClaudeRepositoryCheckouts $scopedApp
    Assert-True ($scopedDamaged.status -eq 'passed') 'a damaged exclude block should not block setup'
    Assert-True ((Get-ScopedExcludeText).StartsWith("# user`n$scopedStart`n/keep-me/`n")) 'an unpaired start line should keep the user lines after it'
    Assert-True ((Get-ScopedExcludeText).Contains('/.claude/skills/app-one/')) 'the managed block should be written after a damaged one'

    $scopedValidExclude = [System.IO.File]::ReadAllBytes($scopedExclude)
    $scopedInvalidExclude = [byte[]]($scopedValidExclude + [byte[]](0x23, 0x20, 0x63, 0x61, 0x66, 0xE9, 0x0A))
    [System.IO.File]::WriteAllBytes($scopedExclude, $scopedInvalidExclude)
    $scopedUnreadable = Invoke-AgentContextSetup @scopedHomes -Clients Claude -SkipRepositoryUpdate
    Assert-True ($scopedUnreadable.status -eq 'passed') 'an unreadable exclude file of a recorded checkout should not block setup'
    Assert-True ((@($scopedUnreadable.warnings | Where-Object { $_ -like "Repository skills of '$scopedApp' were left in place: Git exclude file is not UTF-8 text*" })).Count -eq 1) 'an unreadable exclude file should leave the recorded skills in place with a warning'
    Assert-True (Test-Path -LiteralPath (Join-Path $scopedMirror '.agent-context-managed.json') -PathType Leaf) 'a recorded mirror should stay while its exclude file is unreadable'
    Assert-True ([Convert]::ToBase64String([System.IO.File]::ReadAllBytes($scopedExclude)) -eq [Convert]::ToBase64String($scopedInvalidExclude)) 'an unreadable exclude file should not be rewritten'
    Assert-True (@((Get-Content -LiteralPath $scopedStatePath -Raw | ConvertFrom-Json).claudeRepositorySkills.surfaces).Count -eq 1) 'a surface left in place should stay recorded'
    [System.IO.File]::WriteAllBytes($scopedExclude, $scopedValidExclude)
    $scopedRestored = Invoke-AgentContextSetup @scopedHomes -Clients Claude -SkipRepositoryUpdate
    Assert-True ($scopedRestored.status -eq 'passed') 'a repaired exclude file should let the checkout receive its skills again'
    Assert-True (Test-ScopedAppClean) 'the checkout status should stay clean after the exclude file is repaired'

    Invoke-TestGit @('-C', $scopedApp, 'add', '-f', '.claude/skills/app-one/SKILL.md', '.claude/skills/app-one/references/details.txt') | Out-Null
    Invoke-TestGit @('-C', $scopedApp, 'commit', '-m', 'fixture: track app-one') | Out-Null
    $scopedTracked = Invoke-AgentContextSetup @scopedHomes -Clients Claude -SkipRepositoryUpdate
    Assert-True ($scopedTracked.status -eq 'passed') 'a name the checkout starts tracking should pass validation'
    Assert-True (Test-Path -LiteralPath (Join-Path $scopedMirror 'SKILL.md') -PathType Leaf) 'a tracked skill directory should never be removed'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $scopedMirror '.agent-context-managed.json'))) 'only the installer marker should leave a tracked skill directory'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $scopedNative 'app-one\SKILL.md'))) 'a newly tracked name should not return user-wide'
    Assert-True (Test-ScopedAppClean) 'the checkout status should stay clean after it tracks the name'

    $scopedOverlapRejected = $false
    try {
        Invoke-AgentContextSetup @scopedHomes -Clients Claude -SkipRepositoryUpdate -ClaudeRepositoryCheckouts $scopedHomes.RepositoryPath | Out-Null
    }
    catch {
        $scopedOverlapRejected = $_.Exception.Message -like '*overlaps the Agent Context checkout*'
    }
    Assert-True $scopedOverlapRejected 'a checkout overlapping the Agent Context checkout should fail'
    $scopedClientRejected = $false
    try {
        Invoke-AgentContextSetup @scopedHomes -Clients Codex -SkipRepositoryUpdate -ClaudeRepositoryCheckouts $scopedApp | Out-Null
    }
    catch {
        $scopedClientRejected = $_.Exception.Message -like '*requires Claude in -Clients*'
    }
    Assert-True $scopedClientRejected '-ClaudeRepositoryCheckouts should require Claude'

    $savedUiPath = $env:AGENT_CONTEXT_UI_PATH
    $savedUiWrite = $env:AGENT_CONTEXT_UI_MCP_WRITE
    try {
        $env:AGENT_CONTEXT_UI_PATH = $null
        $env:AGENT_CONTEXT_UI_MCP_WRITE = $null
        $uiCheckout = Join-Path $temporaryRoot 'agent-context-ui-mcp'
        New-Item -ItemType Directory -Path $uiCheckout -Force | Out-Null
        Write-Utf8NoBom -Path (Join-Path $uiCheckout 'package.json') -Content "{}`n"
        $uiResults = & $SetupModule {
            param($checkout)
            [PSCustomObject]@{
                Unset = (Get-AgentContextUiMcpConfig)
                ReadOnly = (Get-AgentContextUiMcpConfig -Path $checkout)
                Write = (Get-AgentContextUiMcpConfig -Path $checkout -Write)
                Findings = (Get-AgentContextUiMcpFindings -Clients @() -Path $checkout)
                NoCheckout = (Get-AgentContextUiMcpFindings -Clients @('Claude') -Path (Join-Path $checkout 'missing'))
            }
        } $uiCheckout
        Assert-True ($null -eq $uiResults.Unset) 'the portal MCP server should not be registered without a configured checkout'
        Assert-True (-not $uiResults.ReadOnly.Write) 'the portal MCP server should be read-only by default'
        Assert-True (-not (@($uiResults.ReadOnly.Command) -contains '--allow=start,message,retry')) 'the read-only portal MCP command should carry no --allow'
        Assert-True (@($uiResults.Write.Command) -contains '--allow=start,message,retry') 'the write opt-in should add --allow=start,message,retry'
        Assert-True ($uiResults.ReadOnly.Present) 'a checkout with package.json should be present'
        Assert-True (@($uiResults.Findings.Errors).Count -eq 0) 'validating with no client should report no error'
        Assert-True (@($uiResults.NoCheckout.Warnings).Count -eq 1) 'a configured checkout without package.json should warn'

        $global:UiMcpFakeOutput = ''
        $global:UiMcpFakeCalls = @()
        function global:claude {
            $global:UiMcpFakeCalls += , @($args)
            if ($args[1] -eq 'get') { $global:LASTEXITCODE = 0; return $global:UiMcpFakeOutput }
            $global:LASTEXITCODE = 0
        }
        try {
            $global:UiMcpFakeOutput = "Command: npm --prefix $uiCheckout-old run --silent mcp"
            $siblingStatus = & $SetupModule {
                param($checkout)
                (Get-AgentContextUiMcpRegistration -Client Claude -Config (Get-AgentContextUiMcpConfig -Path $checkout)).Status
            } $uiCheckout
            Assert-True ($siblingStatus -eq 'different') 'a sibling checkout whose name extends the configured one should not count as current'
            $global:UiMcpFakeOutput = "Command: npm --prefix $uiCheckout run --silent mcp"
            $exactStatus = & $SetupModule {
                param($checkout)
                (Get-AgentContextUiMcpRegistration -Client Claude -Config (Get-AgentContextUiMcpConfig -Path $checkout)).Status
            } $uiCheckout
            Assert-True ($exactStatus -eq 'current') 'the exact configured checkout should count as current'
            $global:UiMcpFakeOutput = "Command: npm --prefix $uiCheckout-old run --silent mcp -- --allow=start,message,retry"
            $global:UiMcpFakeCalls = @()
            $replaceWarnings = & $SetupModule {
                param($checkout)
                Register-AgentContextUiMcpServer -Clients @('Claude') -Path $checkout
            } $uiCheckout
            Assert-True (@($replaceWarnings).Count -eq 0) 'replacing a different registration should not warn'
            $removedScopes = @($global:UiMcpFakeCalls | Where-Object { $_[1] -eq 'remove' } | ForEach-Object { $_[4] })
            Assert-True ((@($removedScopes) -contains 'user') -and (@($removedScopes) -contains 'local')) 'replacing a Claude registration should remove it from the user and local scopes'
            $unconfigured = & $SetupModule { Get-AgentContextUiMcpFindings -Clients @('Claude') }
            Assert-True (@($unconfigured.Errors).Count -eq 1) 'a write-enabled registration without a configured checkout should be an error'
            $global:UiMcpFakeOutput = "Command: npm --prefix $uiCheckout run --silent mcp"
            $unconfiguredReadOnly = & $SetupModule { Get-AgentContextUiMcpFindings -Clients @('Claude') }
            Assert-True (@($unconfiguredReadOnly.Errors).Count -eq 0) 'a read-only registration without a configured checkout should not be an error'
        }
        finally {
            Remove-Item -LiteralPath Function:\claude -ErrorAction Stop
            Remove-Variable -Name UiMcpFakeOutput, UiMcpFakeCalls -Scope Global -ErrorAction SilentlyContinue
        }
    }
    finally {
        $env:AGENT_CONTEXT_UI_PATH = $savedUiPath
        $env:AGENT_CONTEXT_UI_MCP_WRITE = $savedUiWrite
    }

    $agentHome = Join-Path $temporaryRoot 'managed-agent-claude'
    $agentCheck = & $SetupModule { param($Root, $Home_) Invoke-ClaudeManagedAgentAction -RepositoryPath $Root -ClaudeHome $Home_ -Action 'check' } $RepositoryRoot $agentHome
    Assert-True (($agentCheck.status -eq 'failed') -and (@($agentCheck.errors) -join ' ') -like '*missing or stale*') 'missing managed agents must fail the PowerShell check'
    $agentInstall = & $SetupModule { param($Root, $Home_) Invoke-ClaudeManagedAgentAction -RepositoryPath $Root -ClaudeHome $Home_ -Action 'install' } $RepositoryRoot $agentHome
    Assert-True (($agentInstall.status -eq 'passed') -and (@($agentInstall.actions).Count -eq 2)) 'the PowerShell install must write both managed agents'
    foreach ($agentName in @('ac-reviewer.md', 'ac-tester.md')) {
        Assert-True (Test-Path -LiteralPath (Join-Path $agentHome "agents\$agentName") -PathType Leaf) "$agentName must be installed"
    }
    $agentRecheck = & $SetupModule { param($Root, $Home_) Invoke-ClaudeManagedAgentAction -RepositoryPath $Root -ClaudeHome $Home_ -Action 'check' } $RepositoryRoot $agentHome
    Assert-True ($agentRecheck.status -eq 'passed') 'installed managed agents must pass the PowerShell check'
    Add-Content -LiteralPath (Join-Path $agentHome 'agents\ac-tester.md') -Value 'edited'
    $agentConflict = & $SetupModule { param($Root, $Home_) Invoke-ClaudeManagedAgentAction -RepositoryPath $Root -ClaudeHome $Home_ -Action 'preflight' } $RepositoryRoot $agentHome
    Assert-True (($agentConflict.status -eq 'failed') -and (@($agentConflict.errors) -join ' ') -like '*conflicts with user content*') 'a locally edited managed agent must stop setup'

    Write-Host 'Local-agent setup regression tests passed.' -ForegroundColor Green
}
finally {
    $null = $standardInput::SetStdHandle(-10, $originalInput)
    $emptyInput.Dispose()
    if (Test-Path -LiteralPath $temporaryRoot) {
        $reparsePoints = @(Get-ChildItem -LiteralPath $temporaryRoot -Recurse -Force -ErrorAction SilentlyContinue | Where-Object {
            ($_.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0
        } | Sort-Object { $_.FullName.Length } -Descending)
        foreach ($reparsePoint in $reparsePoints) {
            if (Test-Path -LiteralPath $reparsePoint.FullName) {
                [System.IO.Directory]::Delete($reparsePoint.FullName, $false)
            }
        }
        Remove-Item -LiteralPath $temporaryRoot -Recurse -Force
    }
}
