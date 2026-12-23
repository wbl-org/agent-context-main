<#
.SYNOPSIS
Installs what Claude Code agent teams need on Windows to open teammates in split panes.

.DESCRIPTION
The Claude settings fragment enables agent teams (env CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS).
Teammates open in split panes only when the Claude Code CLI runs inside tmux; on Windows
that is MSYS2 tmux running the native CLI. This script checks MSYS2, tmux and the CLI,
installs what is missing (tmux through MSYS2 pacman, the CLI through the official
installer at https://claude.ai/install.ps1, run only when its SHA-256 matches
-ClaudeInstallerSha256; it may add %USERPROFILE%\.local\bin to the user PATH), and prints the command that
starts the CLI inside tmux. The settings fragment sets teammateMode auto, so teammates open
in split panes inside tmux. MSYS2 itself is never installed: install it from https://www.msys2.org or
with `winget install MSYS2.MSYS2`, then rerun. Signing in to the CLI (`/login`) stays
with the user. Validation (`validate-local-agent-setup.ps1`) warns while a piece is missing.

.PARAMETER CheckOnly
Report the state and change nothing.

.PARAMETER Msys2Root
MSYS2 installation folder; defaults to $env:MSYS2_ROOT, else C:\msys64.

.PARAMETER ClaudeInstallerSha256
SHA-256 of https://claude.ai/install.ps1 that the user approved after reading it. The CLI
installer runs only when the downloaded script has this hash; without it, the script reports
the current hash and installs nothing.
#>
[CmdletBinding()]
param(
    [switch]$CheckOnly,
    [string]$ClaudeInstallerSha256,
    [string]$Msys2Root = $(if ($env:MSYS2_ROOT) { $env:MSYS2_ROOT } else { 'C:\msys64' })
)

$ErrorActionPreference = 'Stop'

function Get-ClaudeCliPath {
    $command = Get-Command 'claude' -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -ne $command) { return $command.Source }
    $default = Join-Path $HOME '.local\bin\claude.exe'
    if (Test-Path -LiteralPath $default -PathType Leaf) { return $default }
    return $null
}

$bash = Join-Path $Msys2Root 'usr\bin\bash.exe'
$tmux = Join-Path $Msys2Root 'usr\bin\tmux.exe'
$missing = @()

if (-not (Test-Path -LiteralPath $bash -PathType Leaf)) {
    $missing += "MSYS2 is not installed at '$Msys2Root': install it (https://www.msys2.org or winget install MSYS2.MSYS2), then rerun this script."
}
elseif (-not (Test-Path -LiteralPath $tmux -PathType Leaf)) {
    if ($CheckOnly) {
        $missing += "tmux is missing in MSYS2; rerun without -CheckOnly to install it."
    }
    else {
        Write-Host 'Installing tmux with MSYS2 pacman...'
        & $bash -lc 'pacman -S --noconfirm --needed tmux'
        if (($LASTEXITCODE -ne 0) -or (-not (Test-Path -LiteralPath $tmux -PathType Leaf))) {
            $missing += "pacman could not install tmux (exit code $LASTEXITCODE)."
        }
    }
}

$cli = Get-ClaudeCliPath
if ($null -eq $cli) {
    if ($CheckOnly) {
        $missing += 'The Claude Code CLI is missing; rerun without -CheckOnly to install it.'
    }
    else {
        # The remote installer runs only when its SHA-256 matches the one the user approved after
        # reading it; otherwise the computed hash is reported and nothing runs.
        $installerPath = Join-Path ([System.IO.Path]::GetTempPath()) ("claude-install-" + [guid]::NewGuid().ToString('N') + '.ps1')
        try {
            Invoke-WebRequest -Uri 'https://claude.ai/install.ps1' -OutFile $installerPath -UseBasicParsing
            $actualHash = (Get-FileHash -LiteralPath $installerPath -Algorithm SHA256).Hash
            if ([string]::IsNullOrWhiteSpace($ClaudeInstallerSha256) -or ($actualHash -ne $ClaudeInstallerSha256.Trim().ToUpperInvariant())) {
                $missing += "The Claude Code CLI is missing. Review https://claude.ai/install.ps1 (SHA-256 $actualHash now), then rerun with -ClaudeInstallerSha256 $actualHash, or install the CLI yourself."
            }
            else {
                Write-Host 'Installing the Claude Code CLI with the verified official installer...'
                & ([scriptblock]::Create([System.IO.File]::ReadAllText($installerPath)))
                $cli = Get-ClaudeCliPath
                if ($null -eq $cli) {
                    $missing += 'The official installer did not leave claude.exe on the PATH or in %USERPROFILE%\.local\bin.'
                }
            }
        }
        finally {
            Remove-Item -LiteralPath $installerPath -Force -ErrorAction SilentlyContinue
        }
    }
}

if (Test-Path -LiteralPath $tmux -PathType Leaf) {
    Write-Host ("tmux: " + ((& $bash -lc 'tmux -V') -join ' '))
}
if ($null -ne $cli) {
    Write-Host ("Claude Code CLI: $cli " + ((& $cli --version) -join ' '))
}

# The settings sync applies both keys; check them, since without them no pane opens.
$claudeHome = if ($env:CLAUDE_CONFIG_DIR) { $env:CLAUDE_CONFIG_DIR } else { Join-Path $HOME '.claude' }
$settingsPath = Join-Path $claudeHome 'settings.json'
$settings = $null
if (Test-Path -LiteralPath $settingsPath -PathType Leaf) {
    $settings = [System.IO.File]::ReadAllText($settingsPath) | ConvertFrom-Json
}
$teamsOn = ($null -ne $settings) -and ($null -ne $settings.PSObject.Properties['env']) -and ([string]$settings.env.CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS -eq '1')
$modeOn = ($null -ne $settings) -and ($null -ne $settings.PSObject.Properties['teammateMode']) -and (@('auto', 'tmux') -contains [string]$settings.teammateMode)
if (-not ($teamsOn -and $modeOn)) {
    $missing += "'$settingsPath' does not yet enable agent teams with teammateMode auto or tmux; run setup\claude-local\setup-claude-agent-context.ps1 (settings sync enabled)."
}

if ($missing.Count -gt 0) {
    foreach ($item in $missing) { Write-Warning $item }
    exit 1
}

$shell = Join-Path $Msys2Root 'msys2_shell.cmd'
Write-Host ''
Write-Host 'Ready. Start Claude Code inside tmux from the project folder (sign in with /login the first time):'
Write-Host "  & '$shell' -msys -use-full-path -here -c 'tmux new-session -A -s claude claude'"
Write-Host 'Teammates then open in split panes (teammateMode auto from the settings fragment); outside tmux they run in-process (Up/Down in the agent panel).'
exit 0
