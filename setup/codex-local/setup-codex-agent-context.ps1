[CmdletBinding()]
param(
    [string]$RepositoryUrl = 'https://github.com/wbl-org/agent-context.git',
    [string]$Branch = 'main',
    [string]$RepositoryPath = (Join-Path $HOME 'agent-context'),
    [string]$AgentsPath = (Join-Path $HOME '.agents'),
    [string]$CodexHome = $(if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }),
    [string]$GitUserName = 'WBLD4A',
    [ValidateSet('Auto', 'Junction', 'Mirror')]
    [string]$SkillInstallMode = 'Auto',
    [ValidateSet('Unchanged', 'Enable', 'Disable')]
    [string]$CodexConfigSync = 'Unchanged',
    [string]$AgentContextUiPath,
    [switch]$AgentContextUiMcpWrite,
    [switch]$ReplaceExistingSkills,
    [switch]$SkipRepositoryUpdate,
    [switch]$SkipGlobalInstructions,
    [switch]$NoPause,
    [switch]$PassThru
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$setupScript = Join-Path (Split-Path -Parent $PSScriptRoot) 'setup-local-agents.ps1'
& $setupScript `
    -Clients Codex `
    -RepositoryUrl $RepositoryUrl `
    -Branch $Branch `
    -RepositoryPath $RepositoryPath `
    -AgentsPath $AgentsPath `
    -CodexHome $CodexHome `
    -GitUserName $GitUserName `
    -SkillInstallMode $SkillInstallMode `
    -CodexConfigSync $CodexConfigSync `
    -AgentContextUiPath $AgentContextUiPath `
    -AgentContextUiMcpWrite:$AgentContextUiMcpWrite `
    -ReplaceExistingSkills:$ReplaceExistingSkills `
    -SkipRepositoryUpdate:$SkipRepositoryUpdate `
    -SkipClientInstructions:$SkipGlobalInstructions `
    -NoPause:$NoPause `
    -PassThru:$PassThru