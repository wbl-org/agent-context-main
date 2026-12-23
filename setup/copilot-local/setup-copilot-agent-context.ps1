[CmdletBinding()]
param(
    [string]$RepositoryUrl = 'https://github.com/wbl-org/agent-context.git',
    [string]$Branch = 'main',
    [string]$RepositoryPath = (Join-Path $HOME 'agent-context'),
    [string]$AgentsPath = (Join-Path $HOME '.agents'),
    [string]$CopilotHome = (Join-Path $HOME '.copilot'),
    [string]$GitUserName = 'WBLD4A',
    [ValidateSet('Auto', 'Junction', 'Mirror')]
    [string]$SkillInstallMode = 'Auto',
    [switch]$ReplaceExistingSkills,
    [switch]$SkipRepositoryUpdate,
    [switch]$SkipClientInstructions,
    [switch]$NoPause,
    [switch]$PassThru
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$setupScript = Join-Path (Split-Path -Parent $PSScriptRoot) 'setup-local-agents.ps1'
& $setupScript `
    -Clients Copilot `
    -RepositoryUrl $RepositoryUrl `
    -Branch $Branch `
    -RepositoryPath $RepositoryPath `
    -AgentsPath $AgentsPath `
    -CopilotHome $CopilotHome `
    -GitUserName $GitUserName `
    -SkillInstallMode $SkillInstallMode `
    -ReplaceExistingSkills:$ReplaceExistingSkills `
    -SkipRepositoryUpdate:$SkipRepositoryUpdate `
    -SkipClientInstructions:$SkipClientInstructions `
    -NoPause:$NoPause `
    -PassThru:$PassThru
