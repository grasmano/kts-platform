<#
.SYNOPSIS
  Independent read-only Codex review of KTS Platform changes in a sanitized snapshot.

.DESCRIPTION
  1. Builds a snapshot OUTSIDE the project from files Git does not ignore
     (git ls-files -co --exclude-standard). Ignored files (.env, docs/source-private/, client data)
     never reach the snapshot.
  2. Refuses to run if any snapshot path matches the deny list or any text file contains
     secret-like content. Only paths are reported, never content.
  3. Snapshot Git history: baseline commit = -Base ref (default HEAD; empty when the repository has
     no commits); working tree = current files. Codex reviews the resulting uncommitted diff.
  4. Holds the project-wide lock .codex/review.lock for the whole run (one review at a time; a
     second run is refused while the first is open), then runs pre-review tests when application
     code exists (pyproject.toml); red tests stop the review. -DryRun runs no tests, takes no lock.
  5. Runs `codex exec review` with an explicit model and effort, read-only sandbox, without the
     user's Codex config (no plugins or MCP servers), ephemeral session.
  6. Saves the result to docs/reviews/<date>-<label>.md and prints VERDICT=... and RESULT_PATH=....

  Profiles (verified with codex-cli 0.172.0 + ChatGPT account, effort high, 24.11.2026;
  codex-cli 0.145.0 was rejected by the server):
    standard -> gpt-6.2-sol,   effort high  (regular work package review)
    deep     -> gpt-6.2-astra, effort high  (architecture, security, calculation core, hard bugs,
                                              production)
#>
[CmdletBinding()]
param(
    [ValidateSet("standard", "deep")]
    [string]$Kind = "standard",
    [string]$Model = "",
    [ValidateSet("low", "medium", "high", "xhigh")]
    [string]$ReasoningEffort = "high",
    [string]$PromptPath = ".claude/review-prompts/codex-gate-review.md",
    [string]$FocusPath = "",
    [string]$Base = "",
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[a-z0-9][a-z0-9-]{1,60}$')]
    [string]$Label,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$utf8 = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = $utf8
[Console]::OutputEncoding = $utf8

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$sep = [IO.Path]::DirectorySeparatorChar

function Resolve-InProject([string]$relative) {
    $full = [IO.Path]::GetFullPath((Join-Path $projectRoot $relative))
    if (-not $full.StartsWith($projectRoot + $sep)) { throw "Path must be inside the project: $relative" }
    if (-not (Test-Path -LiteralPath $full)) { throw "File not found: $relative" }
    return $full
}

function Invoke-Git([string]$repo, [string[]]$arguments) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $out = @(& git -C $repo @arguments 2>&1)
    $code = $LASTEXITCODE
    $ErrorActionPreference = $prev
    if ($code -ne 0) { throw "git $($arguments -join ' ') failed: $($out -join [Environment]::NewLine)" }
    return $out | ForEach-Object { "$_" }
}

if (-not (Test-Path (Join-Path $projectRoot ".git"))) { throw "Git repository is required (run git init)." }
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw "git is not available on PATH." }
if (-not $DryRun -and -not (Get-Command codex -ErrorAction SilentlyContinue)) { throw "Codex CLI is not available on PATH." }

$profiles = @{ standard = "gpt-6.2-sol"; deep = "gpt-6.2-astra" }
if ([string]::IsNullOrWhiteSpace($Model)) { $Model = $profiles[$Kind] }
if ($Model -notmatch '^[a-z0-9][a-z0-9.\-]{1,40}$') { throw "Invalid model name." }

$promptFull = Resolve-InProject $PromptPath
$focusFull = $null
if (-not [string]::IsNullOrWhiteSpace($FocusPath)) { $focusFull = Resolve-InProject $FocusPath }

# ---------------------------------------------------------------- file list and safety checks
$hasHead = $true
try { Invoke-Git $projectRoot @("rev-parse", "--verify", "--quiet", "HEAD") | Out-Null } catch { $hasHead = $false }
if ([string]::IsNullOrWhiteSpace($Base) -and $hasHead) { $Base = "HEAD" }

$files = @(Invoke-Git $projectRoot @("ls-files", "-co", "--exclude-standard") |
    Where-Object { $_ -and (Test-Path -LiteralPath (Join-Path $projectRoot $_) -PathType Leaf) } |
    Sort-Object -Unique)
$baseFiles = @()
if ($Base) { $baseFiles = @(Invoke-Git $projectRoot @("ls-tree", "-r", "--name-only", $Base)) }

$denyPath = @(
    '(^|/)\.env($|\.(?!example$))',
    '(^|/)docs/source-private/',
    '(^|/)(data|uploads|exports|backups)/',
    '(^|/)tests/realdata/',
    '(^|/)\.(codex|vscode)/',
    '(^|/)\.claude/settings\.local\.json$',
    '(^|/)id_(rsa|ed25519|ecdsa)',
    '\.(pem|key|p12|pfx|kdbx|age|db|sqlite|sqlite3|dump|bak)$',
    '\.(pdf|xlsx|xlsm|xls|csv)$'
)
$allowPath = '^tests/fixtures/synthetic/'
$blocked = @()
foreach ($f in ($files + $baseFiles | Sort-Object -Unique)) {
    $p = $f -replace '\\', '/'
    if ($p -match $allowPath -and $p -notmatch '\.(pem|key|p12|pfx|kdbx|age|env)$') { continue }
    foreach ($rx in $denyPath) { if ($p -match $rx) { $blocked += $p; break } }
}
if ($blocked.Count -gt 0) {
    throw "Snapshot refused: forbidden paths would be sent to Codex:`n  " + ($blocked -join "`n  ")
}

# Strong patterns: checked in every text file.
$secretRx = @(
    '-----BEGIN [A-Z ]*PRIVATE KEY-----',
    'AKIA[0-9A-Z]{16}',
    '\bsk-[A-Za-z0-9_\-]{20,}',
    '\bgh[pousr]_[A-Za-z0-9]{30,}',
    '\bxox[abprs]-[A-Za-z0-9\-]{10,}',
    'AGE-SECRET-KEY-1[0-9A-Z]{20,}'
)
# Env-style assignment with a non-empty value: checked in config-like files, not in source code.
$assignRx = '(?m)^[ \t]*(export[ \t]+)?[A-Z0-9_]*(PASSWORD|SECRET|TOKEN|API_KEY|PRIVATE_KEY|CLIENT_CODE|USERNAME)[A-Z0-9_]*[ \t]*[:=][ \t]*[''"]?[^\s''"$<{#][^\s''"]{3,}'
$codeExt = '\.(py|ps1|psm1|js|mjs|ts|css|html|jinja|j2|md)$'
$suspicious = @()
foreach ($f in $files) {
    $full = Join-Path $projectRoot $f
    if ((Get-Item -LiteralPath $full).Length -gt 2MB) { $suspicious += "$f (larger than 2 MB)"; continue }
    $bytes = [IO.File]::ReadAllBytes($full)
    if ($bytes -contains 0) { continue }   # binary: covered by the extension deny list
    $text = $utf8.GetString($bytes)
    $hit = $false
    foreach ($rx in $secretRx) { if ($text -match $rx) { $hit = $true; break } }
    if (-not $hit -and $f -notmatch $codeExt -and $text -cmatch $assignRx) { $hit = $true }
    if ($hit) { $suspicious += $f }
}
if ($suspicious.Count -gt 0) {
    throw "Snapshot refused: secret-like content (content not shown):`n  " + ($suspicious -join "`n  ")
}

# ---------------------------------------------------------------- one review at a time
# Two sessions once ran the same verification cycle in parallel and got different verdicts; the
# pre-review tests also share one test database. The lock is an open handle on .codex/review.lock
# held for the whole run: Windows refuses a second write handle while it is open and closes it
# when the process ends, so there is no stale lock to take over and nothing is ever deleted. A dry
# run (snapshot check only) runs no tests and takes no lock.
$lockPath = Join-Path $projectRoot ".codex\review.lock"
$lockStream = $null
if (-not $DryRun) {
    New-Item -ItemType Directory -Path (Split-Path $lockPath) -Force | Out-Null
    try {
        $lockStream = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::Read)
    } catch [IO.IOException] {
        $held = ""
        try {
            $reader = New-Object IO.StreamReader([IO.File]::Open($lockPath, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite), $utf8)
            try { $held = $reader.ReadToEnd() } finally { $reader.Dispose() }
        } catch { }
        throw "Another Codex review is running ($held). Wait for its result; do not start a second one."
    }
}
# Everything after the lock is taken runs under this try, the note about its holder included: the
# handle is closed on any exit, also when that note cannot be written (review lock).
try {
if ($lockStream) {
    $bytes = $utf8.GetBytes("pid=$PID label=$Label started=$((Get-Date).ToString('yyyy-MM-dd HH:mm:ss'))")
    $lockStream.SetLength(0)
    $lockStream.Write($bytes, 0, $bytes.Length)
    $lockStream.Flush()
}

# ---------------------------------------------------------------- pre-review tests
$testSummary = "PRE_REVIEW_TESTS=NOT_APPLICABLE (no application code yet: pyproject.toml is absent)."
if ($DryRun) {
    $testSummary = "PRE_REVIEW_TESTS=SKIPPED (dry run: snapshot check only)."
} elseif (Test-Path (Join-Path $projectRoot "pyproject.toml")) {
    $venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
    $python = if (Test-Path -LiteralPath $venvPython) { $venvPython } else { "python" }
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    Push-Location -LiteralPath $projectRoot
    try { $testOutput = @(& $python -m pytest -q 2>&1 | ForEach-Object { "$_" }) } finally { Pop-Location }
    $ErrorActionPreference = $prev
    if ($LASTEXITCODE -ne 0) { throw "Pre-review pytest failed:`n$($testOutput -join [Environment]::NewLine)" }
    $tail = ($testOutput | Select-Object -Last 5) -join [Environment]::NewLine
    $testSummary = "PRE_REVIEW_TESTS=PASS`n$tail"
}

# ---------------------------------------------------------------- snapshot
$snapRoot = Join-Path ([IO.Path]::GetTempPath()) "kts-codex-review"
$snap = Join-Path $snapRoot ([guid]::NewGuid().ToString("N").Substring(0, 12))
New-Item -ItemType Directory -Path $snap -Force | Out-Null
$messageFile = Join-Path $snapRoot ("msg-" + [guid]::NewGuid().ToString("N") + ".txt")
try {
    Invoke-Git $snap @("init", "-q", "-b", "main") | Out-Null
    Invoke-Git $snap @("config", "user.name", "kts-review-snapshot") | Out-Null
    Invoke-Git $snap @("config", "user.email", "review-snapshot@invalid") | Out-Null
    Invoke-Git $snap @("config", "core.autocrlf", "false") | Out-Null
    if ($Base) {
        $tarFile = Join-Path $snapRoot ("base-" + [guid]::NewGuid().ToString("N") + ".tar")
        Invoke-Git $projectRoot @("-c", "core.autocrlf=false", "archive", "--format=tar", "-o", $tarFile, $Base) | Out-Null
        & (Join-Path $env:SystemRoot "System32\tar.exe") -xf $tarFile -C $snap
        if ($LASTEXITCODE -ne 0) { throw "Cannot extract base snapshot." }
        Remove-Item -LiteralPath $tarFile -Force
        Invoke-Git $snap @("add", "-A") | Out-Null
        Invoke-Git $snap @("commit", "-q", "--allow-empty", "-m", "baseline $Base") | Out-Null
        Get-ChildItem -LiteralPath $snap -Force | Where-Object { $_.Name -ne ".git" } |
            Remove-Item -Recurse -Force
    } else {
        Invoke-Git $snap @("commit", "-q", "--allow-empty", "-m", "empty baseline") | Out-Null
    }
    foreach ($f in $files) {
        $dest = Join-Path $snap $f
        $dir = Split-Path -Parent $dest
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
        Copy-Item -LiteralPath (Join-Path $projectRoot $f) -Destination $dest -Force
    }
    $changes = @(Invoke-Git $snap @("status", "--porcelain", "--untracked-files=all"))
    if ($changes.Count -eq 0) { throw "No changes relative to baseline '$Base'." }

    $baseLabel = if ($Base) { "$Base ($((Invoke-Git $projectRoot @('rev-parse', '--short', $Base)) | Select-Object -First 1))" } else { "empty (no commits yet)" }
    $fileList = ($files | ForEach-Object { "- ``$_``" }) -join "`n"
    Write-Output "SNAPSHOT_FILES=$($files.Count) CHANGED=$($changes.Count) BASE=$baseLabel MODEL=$Model EFFORT=$ReasoningEffort"
    if ($DryRun) {
        Write-Output $fileList
        Write-Output "DRY_RUN=OK (Codex not started)"
        return
    }

    $reviewInput = (Get-Content -LiteralPath $promptFull -Raw -Encoding UTF8)
    if ($focusFull) { $reviewInput += "`n`n---`n`n" + (Get-Content -LiteralPath $focusFull -Raw -Encoding UTF8) }
    $reviewInput += "`n`n---`n`nБаза сравнения: $baseLabel. Изменений относительно базы: $($changes.Count).`n$testSummary`n"

    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $cliVersion = ((& codex --version 2>&1 | Select-Object -First 1) -replace '^codex-cli\s*', '').Trim()
    $ErrorActionPreference = $prev
    # Announced at the start of the run (codex-review skill): model, effort, CLI version.
    Write-Output "REVIEW_START label=$Label model=$Model effort=$ReasoningEffort cli=$cliVersion"

    $ErrorActionPreference = "Continue"
    Push-Location -LiteralPath $snap
    try {
        $raw = @($reviewInput | & codex exec review --ignore-user-config -m $Model `
                -c "model_reasoning_effort=`"$ReasoningEffort`"" `
                -c 'sandbox_mode="read-only"' -c 'approval_policy="never"' `
                -c 'windows.sandbox="unelevated"' `
                --ephemeral -o $messageFile - 2>&1 | ForEach-Object { "$_" })
        $codexExit = $LASTEXITCODE
    } finally {
        Pop-Location
        $ErrorActionPreference = $prev
    }
    if ($codexExit -ne 0 -or -not (Test-Path -LiteralPath $messageFile)) {
        $tailRaw = ($raw | Select-Object -Last 30) -join [Environment]::NewLine
        throw "Codex review failed (exit $codexExit):`n$tailRaw"
    }
    # The CLI header (between the first two "--------" lines) names the model and effort it
    # actually used. Only the header counts: the same words may appear in the review text.
    $rawText = $raw -join "`n"
    $header = [regex]::Match($rawText, '(?s)^.*?\n--------\n(.*?)\n--------').Groups[1].Value
    $usedModel = [regex]::Match($header, '(?m)^model:\s*(\S+)\s*$').Groups[1].Value
    $usedEffort = [regex]::Match($header, '(?m)^reasoning effort:\s*(\S+)\s*$').Groups[1].Value
    # `codex exec review` (CLI 0.172.0) prints no "tokens used" line; recorded when it does.
    $tokens = [regex]::Match($rawText, '(?m)^tokens used\s*:?\s*\n?\s*([\d][\d,]*)').Groups[1].Value
    # Local raw log (git-ignored .codex/), for checking the CLI header and token lines.
    $logDir = Join-Path $projectRoot ".codex\review-logs"
    if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
    $logText = $rawText
    foreach ($p in @($snap, ($snap -replace '\\', '/'))) { $logText = $logText.Replace($p, "<snapshot>") }
    [IO.File]::WriteAllText((Join-Path $logDir ("{0}-{1}.log" -f (Get-Date).ToString("yyyyMMdd-HHmmss"), $Label)), $logText, $utf8)
    # A run counts only when the CLI log confirms both the model and the effort.
    if ($usedModel -ne $Model) {
        throw "Codex model not confirmed (log: '$usedModel', requested: '$Model'); the review is not recorded."
    }
    if ($usedEffort -ne $ReasoningEffort) {
        throw "Codex effort not confirmed (log: '$usedEffort', requested: '$ReasoningEffort'); the review is not recorded."
    }
    if (-not $tokens) { $tokens = "CLI в режиме exec review не выводит" }
    Write-Output "REVIEW_DONE model_in_log=$usedModel tokens_used=$tokens"

    $message = Get-Content -LiteralPath $messageFile -Raw -Encoding UTF8
    # Hide local snapshot paths (they contain the local user profile path).
    foreach ($p in @($snap, ($snap -replace '\\', '/'))) { $message = $message.Replace($p, "<snapshot>") }

    $match = [regex]::Match($message, '(?im)^\s*VERDICT:\s*(APPROVED WITH NOTES|APPROVED|CHANGES REQUESTED|NEEDS OWNER DECISION)\s*$')
    if ($match.Success) { $verdict = $match.Groups[1].Value; $verdictSource = "explicit" }
    else {
        # Never upgrade silently: [P1] or missing verdict line blocks.
        $verdictSource = "derived"
        if ($message -match '\[P1\]') { $verdict = "CHANGES REQUESTED" }
        elseif ($message -match '\[P[23]\]') { $verdict = "APPROVED WITH NOTES" }
        else { $verdict = "NEEDS OWNER DECISION" }
    }

    $reviewsDir = Join-Path $projectRoot "docs\reviews"
    if (-not (Test-Path -LiteralPath $reviewsDir)) { New-Item -ItemType Directory -Path $reviewsDir | Out-Null }
    $date = (Get-Date).ToString("yyyy-MM-dd")
    $resultPath = Join-Path $reviewsDir "$date-$Label.md"
    $n = 2
    while (Test-Path -LiteralPath $resultPath) { $resultPath = Join-Path $reviewsDir "$date-$Label-$n.md"; $n++ }
    $focusLine = if ($FocusPath) { "``$FocusPath``" } else { "—" }
    $doc = @"
# Ревью Codex: $Label

| Поле | Значение |
|---|---|
| Дата | $((Get-Date).ToString("yyyy-MM-dd HH:mm zzz")) |
| Модель | ``$Model``, effort ``$ReasoningEffort`` (профиль ``$Kind``); Codex CLI $cliVersion; подтверждено логом CLI: ``$usedModel`` и ``$usedEffort`` |
| Токены | $tokens |
| Режим | ``codex exec review``, read-only, без пользовательского конфига, очищенный снимок |
| Промпт | ``$PromptPath`` |
| Фокус | $focusLine |
| База | $baseLabel |
| Файлов в снимке | $($files.Count); изменений относительно базы: $($changes.Count) |
| Тесты | $($testSummary -replace "`r?`n", ' ') |
| **Вердикт** | **$verdict** ($verdictSource) |

## Результат

$($message.Trim())

<details><summary>Состав снимка</summary>

$fileList

</details>
"@
    [IO.File]::WriteAllText($resultPath, $doc, $utf8)
    Write-Output "VERDICT=$verdict"
    Write-Output "RESULT_PATH=$resultPath"
    Write-Output ""
    Write-Output $message
} finally {
    if (Test-Path -LiteralPath $messageFile) { Remove-Item -LiteralPath $messageFile -Force }
    if (Test-Path -LiteralPath $snap) { Remove-Item -LiteralPath $snap -Recurse -Force -ErrorAction SilentlyContinue }
}

} finally {
    if ($lockStream) { $lockStream.Dispose() }  # review lock
}
