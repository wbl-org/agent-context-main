# Positional binding is off: under `powershell -File`, `-Clients Claude Codex`
# binds only `Claude` to -Clients, and the other names used to land silently in
# the positional parameters such as -RepositoryUrl. They are collected and merged
# into -Clients instead, and a comma-joined list is accepted too.
[CmdletBinding(PositionalBinding = $false)]
param(
    [string[]]$Clients,
    [string]$RepositoryUrl = 'https://github.com/wbl-org/agent-context.git',
    [string]$Branch = 'main',
    [string]$RepositoryPath = (Join-Path $HOME 'agent-context'),
    [string]$AgentsPath = (Join-Path $HOME '.agents'),
    [string]$CodexHome = $(if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }),
    [string]$ClaudeHome = (Join-Path $HOME '.claude'),
    [string]$CopilotHome = (Join-Path $HOME '.copilot'),
    [string]$AntigravityHome = (Join-Path (Join-Path $HOME '.gemini') 'config'),
    [string]$GitUserName = 'WBLD4A',
    [ValidateSet('Auto', 'Junction', 'Mirror')]
    [string]$SkillInstallMode = 'Auto',
    [ValidateSet('Unchanged', 'Enable', 'Disable')]
    [string]$ClaudeNativeSkills = 'Unchanged',
    [ValidateSet('Unchanged', 'Enable', 'Disable')]
    [string]$ClaudeSessionSync = 'Unchanged',
    [ValidateSet('Unchanged', 'Enable', 'Disable')]
    [string]$ClaudeSkillEffort = 'Unchanged',
    [ValidateSet('Unchanged', 'Enable', 'Disable')]
    [string]$ClaudeSettingsSync = 'Enable',
    [AllowEmptyCollection()]
    [AllowEmptyString()]
    [string[]]$ClaudeRepositoryCheckouts,
    [ValidateSet('Unchanged', 'Enable', 'Disable')]
    [string]$CodexConfigSync = 'Enable',
    [string]$AgentContextUiPath,
    [switch]$AgentContextUiMcpWrite,
    [switch]$ReplaceExistingSkills,
    [switch]$SkipRepositoryUpdate,
    [switch]$SkipClientInstructions,
    [switch]$AllowUnrelatedLocalChanges,
    [switch]$NoPause,
    [switch]$PassThru,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$RemainingClients
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$modulePath = Join-Path $PSScriptRoot 'shared\AgentContext.Setup.psm1'
Import-Module $modulePath -Force

if ($RemainingClients) {
    if (-not $PSBoundParameters.ContainsKey('Clients')) {
        throw "Unexpected argument(s): $($RemainingClients -join ' '). Name clients with -Clients."
    }
    $Clients = @($Clients) + @($RemainingClients)
}
if (-not $PSBoundParameters.ContainsKey('Clients')) {
    $Clients = Get-DefaultSetupClients -AgentsPath $AgentsPath
}
$Clients = @($Clients | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })
foreach ($client in $Clients) {
    if ($client -notin @('Codex', 'Claude', 'Copilot', 'Antigravity')) {
        throw "Unknown client '$client'; expected Codex, Claude, Copilot, or Antigravity."
    }
}

Write-Host 'Agent Context local-agent setup' -ForegroundColor White
Write-Host "Clients: $($Clients -join ', ')"
Write-Host "Repository path: $RepositoryPath"
Write-Host "Shared skills path: $(Join-Path $AgentsPath 'skills')"

# The checkout list is forwarded only when given, so an omitted value keeps the
# recorded list.
$repositoryCheckoutArguments = @{}
if ($PSBoundParameters.ContainsKey('ClaudeRepositoryCheckouts')) {
    $repositoryCheckoutArguments['ClaudeRepositoryCheckouts'] = $ClaudeRepositoryCheckouts
}

# Claude settings sync is on by default; a run without Claude keeps the recorded
# state instead of failing on an Enable it cannot apply.
if ((-not $PSBoundParameters.ContainsKey('ClaudeSettingsSync')) -and (-not ($Clients -contains 'Claude'))) {
    $ClaudeSettingsSync = 'Unchanged'
}
if ((-not $PSBoundParameters.ContainsKey('CodexConfigSync')) -and (-not ($Clients -contains 'Codex'))) {
    $CodexConfigSync = 'Unchanged'
}

$result = Invoke-AgentContextSetup `
    @repositoryCheckoutArguments `
    -Clients $Clients `
    -RepositoryUrl $RepositoryUrl `
    -Branch $Branch `
    -RepositoryPath $RepositoryPath `
    -AgentsPath $AgentsPath `
    -CodexHome $CodexHome `
    -ClaudeHome $ClaudeHome `
    -CopilotHome $CopilotHome -AntigravityHome $AntigravityHome `
    -GitUserName $GitUserName `
    -SkillInstallMode $SkillInstallMode `
    -ClaudeNativeSkills $ClaudeNativeSkills `
    -ClaudeSessionSync $ClaudeSessionSync `
    -ClaudeSkillEffort $ClaudeSkillEffort `
    -ClaudeSettingsSync $ClaudeSettingsSync `
    -CodexConfigSync $CodexConfigSync `
    -AgentContextUiPath $AgentContextUiPath `
    -AgentContextUiMcpWrite:$AgentContextUiMcpWrite `
    -ReplaceExistingSkills:$ReplaceExistingSkills `
    -SkipRepositoryUpdate:$SkipRepositoryUpdate `
    -SkipClientInstructions:$SkipClientInstructions `
    -AllowUnrelatedLocalChanges:$AllowUnrelatedLocalChanges

Write-Host "Verified skills: $($result.installedSkillCount)/$($result.manifestSkillCount)" -ForegroundColor Green
Write-Host "Repository commit: $($result.head)" -ForegroundColor Green
foreach ($warning in $result.warnings) {
    Write-Warning $warning
}
Write-Host 'Setup complete. Restart the selected clients so they rebuild instruction and skill discovery state.' -ForegroundColor Green

if ($PassThru) {
    Write-Output $result
}

if ((-not $NoPause) -and [Environment]::UserInteractive) {
    try {
        if (-not [Console]::IsInputRedirected) {
            Read-Host 'Press Enter to close' | Out-Null
        }
    }
    catch {
        # Hosts without a console do not need a pause.
    }
}
