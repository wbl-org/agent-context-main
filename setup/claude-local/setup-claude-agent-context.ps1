[CmdletBinding()]
param(
    [string]$RepositoryUrl = 'https://github.com/wbl-org/agent-context.git',
    [string]$Branch = 'main',
    [string]$RepositoryPath = (Join-Path $HOME 'agent-context'),
    [string]$AgentsPath = (Join-Path $HOME '.agents'),
    [string]$ClaudeHome = (Join-Path $HOME '.claude'),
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
    [string]$AgentContextUiPath,
    [switch]$AgentContextUiMcpWrite,
    [switch]$ReplaceExistingSkills,
    [switch]$SkipRepositoryUpdate,
    [switch]$SkipClientInstructions,
    [switch]$AllowUnrelatedLocalChanges,
    [switch]$NoPause,
    [switch]$PassThru
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$setupScript = Join-Path (Split-Path -Parent $PSScriptRoot) 'setup-local-agents.ps1'
$repositoryCheckoutArguments = @{}
if ($PSBoundParameters.ContainsKey('ClaudeRepositoryCheckouts')) {
    $repositoryCheckoutArguments['ClaudeRepositoryCheckouts'] = $ClaudeRepositoryCheckouts
}
& $setupScript `
    @repositoryCheckoutArguments `
    -Clients Claude `
    -RepositoryUrl $RepositoryUrl `
    -Branch $Branch `
    -RepositoryPath $RepositoryPath `
    -AgentsPath $AgentsPath `
    -ClaudeHome $ClaudeHome `
    -GitUserName $GitUserName `
    -SkillInstallMode $SkillInstallMode `
    -ClaudeNativeSkills $ClaudeNativeSkills `
    -ClaudeSessionSync $ClaudeSessionSync `
    -ClaudeSkillEffort $ClaudeSkillEffort `
    -ClaudeSettingsSync $ClaudeSettingsSync `
    -AgentContextUiPath $AgentContextUiPath `
    -AgentContextUiMcpWrite:$AgentContextUiMcpWrite `
    -ReplaceExistingSkills:$ReplaceExistingSkills `
    -SkipRepositoryUpdate:$SkipRepositoryUpdate `
    -SkipClientInstructions:$SkipClientInstructions `
    -AllowUnrelatedLocalChanges:$AllowUnrelatedLocalChanges `
    -NoPause:$NoPause `
    -PassThru:$PassThru
