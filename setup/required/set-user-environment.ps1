<#
.SYNOPSIS
Required setup: asks for the environment variables the Agent Context skills need and stores them as user variables.

.DESCRIPTION
Reads the variables from environment.json beside this script. A variable that
is already set is kept, and its value is never shown; -Force asks for every
variable again, and an empty answer then keeps the current value. An empty
answer for an unset variable takes the registry default, or leaves it unset.
Secret variables are read without echo and never printed. A variable with a
credentialTarget in the registry (the Jira API token) is a user variable by
default. -UseCredentialStore stores it in the Windows Credential Manager under
that target instead and removes a value that an earlier run left in the user
scope: HKCU\Environment holds clear text that every process of the account, an
agent session included, inherits, while a credential is read on demand by the
program that needs it. scripts/route_target.py, scripts/env_preflight.py and
test-evidence-publisher read it when the environment lacks the token; the setup
validator still reports the variable as unset then. Every other variable is a
user variable; the user scope also updates this process, and the clients
started before the run read the new values only once they restart.

.EXAMPLE
.\setup\required\set-user-environment.ps1

.EXAMPLE
.\setup\required\set-user-environment.ps1 -Name JIRA_API_TOKEN -Force

.EXAMPLE
.\setup\required\set-user-environment.ps1 -Name JIRA_API_TOKEN -Force -UseCredentialStore
#>
[CmdletBinding()]
param(
    [string]$Registry,
    [ValidateSet('User', 'Process')]
    [string]$Scope = 'User',
    [string[]]$Name,
    [switch]$Force,
    [switch]$UseCredentialStore,
    [switch]$NoPause
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Windows PowerShell leaves $PSScriptRoot empty in parameter defaults.
if ([string]::IsNullOrWhiteSpace($Registry)) {
    $Registry = Join-Path $PSScriptRoot 'environment.json'
}

# Generic Windows credential, secret stored as UTF-16 like cmdkey does, kept on this machine only.
# Add-Type compiles for Windows PowerShell 5.1, hence no newer C# syntax.
function Initialize-CredentialStore {
    if ('AgentContextCredentialStore' -as [type]) { return }
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class AgentContextCredentialStore {
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct CREDENTIAL {
        public uint Flags; public uint Type; public string TargetName; public string Comment;
        public System.Runtime.InteropServices.ComTypes.FILETIME LastWritten;
        public uint CredentialBlobSize; public IntPtr CredentialBlob; public uint Persist;
        public uint AttributeCount; public IntPtr Attributes; public string TargetAlias; public string UserName;
    }
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool CredWrite(ref CREDENTIAL credential, uint flags);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool CredRead(string target, uint type, uint flags, out IntPtr credential);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool CredDelete(string target, uint type, uint flags);
    [DllImport("advapi32.dll")]
    private static extern void CredFree(IntPtr buffer);
    public static void Write(string target, string userName, string secret) {
        byte[] blob = Encoding.Unicode.GetBytes(secret);
        IntPtr pointer = Marshal.AllocHGlobal(blob.Length);
        try {
            Marshal.Copy(blob, 0, pointer, blob.Length);
            CREDENTIAL credential = new CREDENTIAL();
            credential.Type = 1; credential.TargetName = target; credential.UserName = userName;
            credential.CredentialBlobSize = (uint)blob.Length; credential.CredentialBlob = pointer;
            credential.Persist = 2;
            if (!CredWrite(ref credential, 0)) { throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error()); }
        }
        finally { Marshal.FreeHGlobal(pointer); }
    }
    public static bool Exists(string target) {
        IntPtr credential;
        if (!CredRead(target, 1, 0, out credential)) { return false; }
        CredFree(credential);
        return true;
    }
}
'@
}

function Get-Field([object]$Entry, [string]$Field) {
    $property = $Entry.PSObject.Properties[$Field]
    if ($null -eq $property) { return $null }
    return $property.Value
}

# Redirected input is read line by line so the script can run unattended in tests.
function Read-Answer([string]$Prompt, [bool]$IsSecret) {
    if ([Console]::IsInputRedirected) {
        Write-Host "${Prompt}: " -NoNewline
        $line = [Console]::In.ReadLine()
        Write-Host ''
        if ($null -eq $line) { return '' }
        return $line
    }
    if (-not $IsSecret) {
        return Read-Host $Prompt
    }
    $secure = Read-Host $Prompt -AsSecureString
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    }
    finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    }
}

$variables = @((Get-Content -Raw -LiteralPath $Registry | ConvertFrom-Json).variables)
foreach ($variable in $variables) {
    $variableName = [string](Get-Field $variable 'name')
    if ($variableName -notmatch '^[A-Za-z_][A-Za-z0-9_]*$' -or [string]::IsNullOrWhiteSpace([string](Get-Field $variable 'prompt'))) {
        throw "Invalid entry in ${Registry}: every variable needs a valid name and a prompt."
    }
}
if ($Name) {
    $unknown = @($Name | Where-Object { $_ -notin $variables.name })
    if ($unknown.Count -gt 0) {
        throw "Not in ${Registry}: $($unknown -join ', ')"
    }
    $variables = @($variables | Where-Object { $_.name -in $Name })
}

Write-Host "Required setup: $($variables.Count) environment variable(s), $Scope scope."
$changed = @()
$missing = @()
foreach ($variable in $variables) {
    $variableName = [string]$variable.name
    $isSecret = [bool](Get-Field $variable 'secret')
    $default = [string](Get-Field $variable 'default')
    $target = [string](Get-Field $variable 'credentialTarget')
    $useCredential = ($target -ne '') -and ($Scope -eq 'User') -and $UseCredentialStore
    $isSet = -not [string]::IsNullOrEmpty([Environment]::GetEnvironmentVariable($variableName, $Scope))
    if ($useCredential) {
        Initialize-CredentialStore
        $isSet = $isSet -or [AgentContextCredentialStore]::Exists($target)
    }
    if ($isSet -and -not $Force) {
        Write-Host "  ${variableName}: already set, kept (-Force to replace)"
        continue
    }
    $hint = if ($isSet) { 'Enter keeps the current value' } elseif ($default -ne '') { "Enter uses $default" } else { $null }
    $prompt = "  $($variable.prompt) [$variableName]"
    if ($null -ne $hint) { $prompt = "$prompt ($hint)" }
    $answer = (Read-Answer $prompt $isSecret).Trim()
    if ($answer -eq '') {
        if ($isSet) {
            Write-Host "  ${variableName}: kept"
            continue
        }
        if ($default -eq '') {
            Write-Host "  ${variableName}: left unset"
            $missing += $variableName
            continue
        }
        $answer = $default
    }
    if ($useCredential) {
        [AgentContextCredentialStore]::Write($target, $variableName, $answer)
        # A clear text value of an earlier run would still be inherited by every process.
        [Environment]::SetEnvironmentVariable($variableName, $null, 'User')
        [Environment]::SetEnvironmentVariable($variableName, $answer, 'Process')
        $answer = $null
        Write-Host "  ${variableName}: stored in the Windows Credential Manager ($target)"
        $changed += $variableName
        continue
    }
    [Environment]::SetEnvironmentVariable($variableName, $answer, $Scope)
    if ($Scope -eq 'User') {
        [Environment]::SetEnvironmentVariable($variableName, $answer, 'Process')
    }
    $answer = $null
    Write-Host "  ${variableName}: set"
    $changed += $variableName
}

if ($changed.Count -gt 0 -and $Scope -eq 'User') {
    Write-Host 'Restart Claude, Codex, Copilot and the open terminals so they read the new values.'
}
if ($missing.Count -gt 0) {
    Write-Warning "Still unset: $($missing -join ', '). Rerun this script to set them."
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
if ($missing.Count -gt 0) {
    exit 1
}
