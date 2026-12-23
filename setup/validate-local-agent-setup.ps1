# Positional binding is off: under `powershell -File`, `-Clients Claude Codex`
# binds only `Claude` to -Clients, and the other names used to land silently in
# the positional path parameters. They are collected and merged into -Clients
# instead, and a comma-joined list is accepted too.
[CmdletBinding(PositionalBinding = $false)]
param(
    [string]$RepositoryPath = (Join-Path $HOME 'agent-context'),
    [string]$AgentsPath = (Join-Path $HOME '.agents'),
    [string]$CodexHome = $(if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }),
    [string]$ClaudeHome = (Join-Path $HOME '.claude'),
    [string]$CopilotHome = (Join-Path $HOME '.copilot'),
    [string]$AntigravityHome = (Join-Path (Join-Path $HOME '.gemini') 'config'),
    [string[]]$Clients,
    [string]$AgentContextUiPath,
    [switch]$AgentContextUiMcpWrite,
    [switch]$AllowUnrelatedLocalChanges,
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
if ($PSBoundParameters.ContainsKey('Clients')) {
    $Clients = @($Clients | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    foreach ($client in $Clients) {
        if ($client -notin @('Codex', 'Claude', 'Copilot', 'Antigravity')) {
            throw "Unknown client '$client'; expected Codex, Claude, Copilot, or Antigravity."
        }
    }
}

if ($PSBoundParameters.ContainsKey('Clients')) {
    $result = Test-AgentContextSetup `
        -RepositoryPath $RepositoryPath `
        -AgentsPath $AgentsPath `
        -CodexHome $CodexHome `
        -ClaudeHome $ClaudeHome `
        -CopilotHome $CopilotHome -AntigravityHome $AntigravityHome `
        -Clients $Clients `
        -AgentContextUiPath $AgentContextUiPath `
        -AgentContextUiMcpWrite:$AgentContextUiMcpWrite `
        -AllowUnrelatedLocalChanges:$AllowUnrelatedLocalChanges
}
else {
    $result = Test-AgentContextSetup `
        -RepositoryPath $RepositoryPath `
        -AgentsPath $AgentsPath `
        -CodexHome $CodexHome `
        -ClaudeHome $ClaudeHome `
        -CopilotHome $CopilotHome -AntigravityHome $AntigravityHome `
        -AgentContextUiPath $AgentContextUiPath `
        -AgentContextUiMcpWrite:$AgentContextUiMcpWrite `
        -AllowUnrelatedLocalChanges:$AllowUnrelatedLocalChanges
}

Write-Output ($result | ConvertTo-Json -Depth 10)
if ($result.status -ne 'passed') {
    exit 1
}
