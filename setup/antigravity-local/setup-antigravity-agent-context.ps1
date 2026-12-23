[CmdletBinding()]
param(
    [string]$RepositoryUrl = 'https://github.com/wbl-org/agent-context.git',
    [string]$Branch = 'main',
    [string]$RepositoryPath = (Join-Path $HOME 'agent-context'),
    [string]$AgentsPath = (Join-Path $HOME '.agents'),
    [string]$AntigravityHome = (Join-Path (Join-Path $HOME '.gemini') 'config'),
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
    -Clients Antigravity `
    -RepositoryUrl $RepositoryUrl `
    -Branch $Branch `
    -RepositoryPath $RepositoryPath `
    -AgentsPath $AgentsPath `
    -AntigravityHome $AntigravityHome `
    -GitUserName $GitUserName `
    -SkillInstallMode $SkillInstallMode `
    -ReplaceExistingSkills:$ReplaceExistingSkills `
    -SkipRepositoryUpdate:$SkipRepositoryUpdate `
    -SkipClientInstructions:$SkipClientInstructions `
    -NoPause:$NoPause `
    -PassThru:$PassThru
