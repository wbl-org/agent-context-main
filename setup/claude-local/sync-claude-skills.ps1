[CmdletBinding()]
param(
    [string]$RepositoryUrl = 'https://github.com/wbl-org/agent-context.git',
    [string]$Branch = 'main',
    [string]$RepositoryPath,
    [string]$AgentsPath = (Join-Path $HOME '.agents'),
    [string]$ClaudeHome = (Join-Path $HOME '.claude'),
    [ValidateRange(0, 1440)][int]$FetchIntervalMinutes = 10,
    [switch]$SkipClaudeAiReport,
    [switch]$SkipSkillsUpload,
    [switch]$Always
)

# Claude SessionStart hook entry point. It must never fail the session: every
# problem becomes a message, stdout carries only the hook JSON, and the exit
# code is always 0. -Always prints the JSON even when nothing is notable; the
# shell-guard lesson alone is printed as context, without a message.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$WarningPreference = 'SilentlyContinue'
$InformationPreference = 'SilentlyContinue'
if ([string]::IsNullOrWhiteSpace($RepositoryPath)) {
    $RepositoryPath = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
}

# The hook input names the start source. After a compaction or a native resume,
# scripts/delivery_resume_hook.py names the running delivery this session must
# resume; a compaction skips the skill sync, which a startup or resume already ran.
$hookInput = ''
$hookSource = $null
try {
    if ([Console]::IsInputRedirected) {
        $hookInput = [Console]::In.ReadToEnd()
        if (-not [string]::IsNullOrWhiteSpace($hookInput)) {
            $hookSource = [string](($hookInput | ConvertFrom-Json).source)
        }
    }
}
catch {
    $hookSource = $null
}
$resumeContext = $null
if ($hookSource -in @('compact', 'resume')) {
    try {
        $python = Get-Command python -CommandType Application -ErrorAction Stop | Select-Object -First 1
        $resumeScript = Join-Path $RepositoryPath 'scripts\delivery_resume_hook.py'
        # The script writes UTF-8, which the console's default code page would garble.
        $consoleEncoding = [Console]::OutputEncoding
        try {
            # Setting it throws in a process without a console, where ASCII still arrives intact.
            try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }
            $resumeOutput = $hookInput | & $python.Source $resumeScript 2>$null
        }
        finally {
            try { [Console]::OutputEncoding = $consoleEncoding } catch { }
        }
        $resumeContext = (@($resumeOutput) -join ' ').Trim()
        if ([string]::IsNullOrWhiteSpace($resumeContext)) { $resumeContext = $null }
    }
    catch {
        $resumeContext = $null
    }
}
# A compaction also gets back the brief scripts/compaction_brief.py saved just before it.
if ($hookSource -eq 'compact') {
    try {
        $python = Get-Command python -CommandType Application -ErrorAction Stop | Select-Object -First 1
        $briefScript = Join-Path $RepositoryPath 'scripts\compaction_brief.py'
        $briefOutput = $hookInput | & $python.Source $briefScript restore --agents-path $AgentsPath 2>$null
        $briefText = (@($briefOutput) -join '').Trim()
        if (-not [string]::IsNullOrWhiteSpace($briefText)) {
            $briefContext = [string](($briefText | ConvertFrom-Json).additionalContext)
            if (-not [string]::IsNullOrWhiteSpace($briefContext)) {
                $resumeContext = if ($resumeContext) { "$resumeContext`n$briefContext" } else { $briefContext }
            }
        }
    }
    catch {
    }
}

try {
    if ($hookSource -eq 'compact') {
        $result = [PSCustomObject]@{ status = 'skipped'; notify = $false; head = $null; actions = @(); warnings = @(); errors = @(); claudeAi = $null }
    }
    else {
        Import-Module (Join-Path $RepositoryPath 'setup\shared\AgentContext.Setup.psm1') -Force
        $result = Invoke-AgentContextSkillSync `
            -RepositoryUrl $RepositoryUrl `
            -Branch $Branch `
            -RepositoryPath $RepositoryPath `
            -AgentsPath $AgentsPath `
            -ClaudeHome $ClaudeHome `
            -FetchIntervalMinutes $FetchIntervalMinutes `
            -SkipClaudeAiReport:$SkipClaudeAiReport `
            -SkipSkillsUpload:$SkipSkillsUpload `
            -AlwaysReport:$Always
    }
}
catch {
    $result = [PSCustomObject]@{
        status = 'blocked'
        notify = $true
        head = $null
        reportPath = Join-Path $AgentsPath 'agent-context.skill-sync-report.json'
        actions = @()
        warnings = @()
        errors = @("Agent Context skill sync could not run: $($_.Exception.Message)")
        claudeAi = $null
    }
}

# The shell-guard mod writes its session-start lesson here: a mod's own
# classic.SessionStart hook is skipped where a managed plugin continues past the
# user tier, so this core-tier hook delivers it.
$lesson = $null
try {
    $lessonPath = Join-Path $AgentsPath 'shell-guard.lesson.txt'
    if (Test-Path -LiteralPath $lessonPath -PathType Leaf) {
        $lesson = [System.IO.File]::ReadAllText($lessonPath, (New-Object System.Text.UTF8Encoding($false))).Trim()
    }
}
catch {
    $lesson = $null
}
$notify = [bool]$result.notify -or $Always
if ((-not $notify) -and [string]::IsNullOrWhiteSpace($lesson) -and (-not $resumeContext)) {
    exit 0
}

$property = {
    param($Object, $Name)
    if (($null -ne $Object) -and ($null -ne $Object.PSObject.Properties[$Name])) {
        return $Object.PSObject.Properties[$Name].Value
    }
    return $null
}
$head = [string](& $property $result 'head')
$shortHead = if ($head.Length -ge 12) { $head.Substring(0, 12) } else { 'unknown' }
$lines = New-Object 'System.Collections.Generic.List[string]'
$warningsList = @(& $property $result 'warnings') | Where-Object { $_ }

$claudeAi = & $property $result 'claudeAi'
$claudeAiSummary = $null
if ($null -ne $claudeAi) {
    $drift = @(& $property $claudeAi 'drift') | Where-Object { $_ }
    # Skills absent from claude.ai or turned off there are intentional (the native
    # bridge provides them), so only outdated copies that sessions still load are reported.
    if (@($drift).Count -gt 0) {
        $claudeAiSummary = "claude.ai: $(@($drift).Count) outdated"
    }
}

$scheduledTasks = & $property $result 'scheduledTasks'
$taskLines = @(& $property $scheduledTasks 'lines') | Where-Object { $_ }

$summary = "Agent Context skills $($result.status) ($shortHead)"
$errorsList = @(& $property $result 'errors') | Where-Object { $_ }
if (@($errorsList).Count -gt 0) {
    $firstError = (([string]@($errorsList)[0]) -replace '\s+', ' ').Trim()
    if ($firstError.Length -gt 160) { $firstError = $firstError.Substring(0, 157) + '...' }
    $summary += ": $firstError"
}
elseif (@(& $property $result 'actions' | Where-Object { $_ }).Count -gt 0) {
    $summary += ": $(@(& $property $result 'actions' | Where-Object { $_ }).Count) change(s) applied"
}
if (@($warningsList).Count -gt 0) {
    $summary += "; $(@($warningsList).Count) warning(s)"
}
if ($claudeAiSummary) {
    $summary += "; $claudeAiSummary"
}
$taskSummary = $null
if (@($taskLines).Count -gt 0) {
    # The last line holds the steps shared by the task lines before it.
    $pendingTasks = @(& $property $scheduledTasks 'pending') | Where-Object { $_ }
    $taskCount = if (@($pendingTasks).Count -gt 0) { @($pendingTasks).Count } else { @($taskLines).Count }
    $taskSummary = "$taskCount scheduled task change(s) for the desktop app"
    $summary += "; $taskSummary"
}

# Keep the details in the report, not the model context. Do not point to a stale
# report when the sync or report write failed.
if ($notify) {
    $snapshot = [string](& $property $result 'notificationReportPath')
    $recovered = @(& $property $result 'recoveredNotifications') | Where-Object { $_ }
    $historicalActions = @(
        foreach ($historical in $recovered) {
            @(& $property $historical 'actions') | Where-Object { $_ }
        }
    )
    $currentActions = @(@(& $property $result 'actions') | Where-Object { $_ })
    $omitted = [int](& $property $result 'recoveredNotificationsOmitted')
    if ($omitted) {
        $summary += "; $omitted older recovery notification(s) omitted at journal limit"
    }
    if ([string]::IsNullOrWhiteSpace($snapshot)) {
        $summary += '; no fresh report available'
        $persistence = @($warningsList | Where-Object { $_ -like 'The sync report could not be written:*' -or $_ -like 'The notification report could not be written:*' })
        $otherWarnings = @($warningsList | Where-Object { $_ -notin $persistence })
        $samples = @(
            @($currentActions | Select-Object -First 2)
            @($errorsList | Select-Object -First 2)
            @($otherWarnings | Select-Object -First 2)
            @($persistence | Select-Object -First 2)
        ) | ForEach-Object {
            $sample = (([string]$_) -replace '\s+', ' ').Trim()
            if ($sample.Length -gt 120) { $sample = $sample.Substring(0, 120) }
            $sample
        }
        $context = "$summary. $($samples -join '; '). Check sync-report storage permissions and retry session sync with --always (PowerShell -Always); do not use a stale report."
        if ($historicalActions.Count) {
            $sample = (([string]$historicalActions[-1]) -replace '\s+', ' ').Trim()
            if ($sample.Length -gt 120) { $sample = $sample.Substring(0, 120) }
            $context += " $($historicalActions.Count) historical action(s); sample: $sample."
        }
        if (@(($currentActions + $historicalActions) | Where-Object { $_ -like '*import them in ChatGPT*' }).Count -gt 0) {
            $context += ' Packaged skill archives: import them in ChatGPT.'
        }
        if ($taskSummary) {
            $context += ' An interactive session with the Claude desktop scheduled-tasks tools must retry to recover scheduledTasks, then register/update/pause and confirm pending tasks; scheduled-task sessions defer registration; sessions without these tools leave it pending and do not report it as open work.'
        }
        $lines.Add($context) | Out-Null
    }
    else {
        $notices = @("$(@($errorsList).Count) error(s)", "$(@($warningsList).Count) warning(s)")
        if ($claudeAiSummary) { $notices += $claudeAiSummary }
        if ($taskSummary) { $notices += $taskSummary }
        $context = "Agent Context skill sync: $($result.status) at $shortHead. Report: $snapshot. $($notices -join '; '). Read only relevant report fields before acting."
        if (@($recovered).Count -gt 0) {
            $context += ' Read recoveredNotifications for undelivered historical diagnostics.'
        }
        if ($omitted) {
            $context += " $omitted older recovery notification(s) omitted at journal limit; inspect the sync state before acting."
        }
        if ($taskSummary) {
            $context += ' An interactive session with the Claude desktop scheduled-tasks tools must read scheduledTasks and register/update/pause and confirm pending tasks; scheduled-task sessions defer registration; sessions without these tools leave it pending and do not report it as open work.'
        }
        $lines.Add($context) | Out-Null
    }
}
if (-not [string]::IsNullOrWhiteSpace($lesson)) {
    $lines.Add($lesson) | Out-Null
}
if ($resumeContext) {
    $lines.Insert(0, $resumeContext)
}
$payload = [ordered]@{}
if ($notify) {
    $payload.systemMessage = $summary
}
$payload.hookSpecificOutput = [ordered]@{
    hookEventName = 'SessionStart'
    additionalContext = ($lines -join "`n")
}
$json = $payload | ConvertTo-Json -Depth 4 -Compress
$bytes = (New-Object System.Text.UTF8Encoding($false)).GetBytes($json)
$stdout = [Console]::OpenStandardOutput()
$stdout.Write($bytes, 0, $bytes.Length)
$stdout.Flush()
exit 0
