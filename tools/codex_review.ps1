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
  5. Runs `codex exec` with the review prompt, an explicit model and effort, read-only sandbox,
     without the user's Codex config (no plugins or MCP servers). The session is kept so that it
     can be continued (`codex exec resume`).
  6. Saves the result to docs/reviews/<date>-<label>.md and prints VERDICT=... and RESULT_PATH=....

  Continuing an unfinished run (as in the owner's other projects): every stage is recorded in
  .codex/review-runs/<label>/state.json against a fingerprint of the run (base, model, effort,
  prompt, focus and the content of every snapshot file). Run the same command again and it goes
  on from the stage that did not finish: passed tests are not run again, the snapshot is reused,
  the Codex session is resumed. When the plan's usage limit stops Codex ("try again at ..."), the
  script waits until then, keeping the machine awake, and resumes the same session; with
  -NoWait, or when the wait would be longer than -MaxWaitHours, it stops with the state kept.
  A different fingerprint (anything changed) or -Fresh starts from the beginning.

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
    [switch]$DryRun,
    [switch]$Fresh,        # ignore a saved unfinished run of this label
    [switch]$NoWait,       # at the usage limit: keep the state and stop instead of waiting
    [ValidateRange(0, 24)]
    [int]$MaxWaitHours = 6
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
    '(^|/)var/',
    '(^|/)tests/realdata/',
    '(^|/)\.(codex|vscode)/',
    '(^|/)\.claude/settings\.local\.json$',
    '(^|/)id_(rsa|ed25519|ecdsa)',
    '\.(pem|key|p12|pfx|kdbx|age|env|db|sqlite|sqlite3|dump|bak)$'
)
# Spreadsheets and documents may hold customer data; synthetic ones under $allowPath are
# allowed. The exception is for these formats only: every rule above holds in any folder,
# that one included (review of Gate 5).
$dataPath = '\.(pdf|xlsx|xlsm|xls|csv)$'
$allowPath = '^tests/fixtures/synthetic/'
$blocked = @()
foreach ($f in ($files + $baseFiles | Sort-Object -Unique)) {
    $p = $f -replace '\\', '/'
    $refused = $false
    foreach ($rx in $denyPath) { if ($p -match $rx) { $refused = $true; break } }
    if ($p -match $dataPath -and $p -notmatch $allowPath) { $refused = $true }
    if ($refused) { $blocked += $p }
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
$sha = [Security.Cryptography.SHA256]::Create()
$fileHashes = New-Object Collections.Generic.List[string]
foreach ($f in $files) {
    $full = Join-Path $projectRoot $f
    if ((Get-Item -LiteralPath $full).Length -gt 2MB) { $suspicious += "$f (larger than 2 MB)"; continue }
    $bytes = [IO.File]::ReadAllBytes($full)
    $fileHashes.Add("$f`t" + [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace("-", ""))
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

# ---------------------------------------------------------------- the run's state (continuing)
# The fingerprint names exactly what is reviewed; a saved run of the label continues only when
# nothing changed. State, answer and logs stay in the git-ignored .codex/ folder.
$baseSha = if ($Base) { (Invoke-Git $projectRoot @("rev-parse", $Base)) | Select-Object -First 1 } else { "" }
$promptText = Get-Content -LiteralPath $promptFull -Raw -Encoding UTF8
$focusText = if ($focusFull) { Get-Content -LiteralPath $focusFull -Raw -Encoding UTF8 } else { "" }
$fingerprintSource = @("base=$baseSha", "model=$Model", "effort=$ReasoningEffort", "prompt=$promptText", "focus=$focusText") + $fileHashes
$fingerprint = [BitConverter]::ToString($sha.ComputeHash($utf8.GetBytes($fingerprintSource -join "`n"))).Replace("-", "").Substring(0, 16)
$runDir = Join-Path $projectRoot ".codex\review-runs\$Label"
$statePath = Join-Path $runDir "state.json"
$answerPath = Join-Path $runDir "answer.md"
$snapRoot = Join-Path ([IO.Path]::GetTempPath()) "kts-codex-review"
$logDir = Join-Path $projectRoot ".codex\review-logs"

function Save-State($state) {
    [IO.File]::WriteAllText($statePath, ($state | ConvertTo-Json -Depth 5), $utf8)
}

function Write-RunNote([string]$text) {
    $line = "{0:yyyy-MM-dd HH:mm:ss} {1}" -f (Get-Date), $text
    [IO.File]::AppendAllText((Join-Path $runDir "run.log"), $line + [Environment]::NewLine, $utf8)
    Write-Output "RUN_NOTE $text"
}

$state = $null
if (-not $DryRun) {
    if (-not (Test-Path -LiteralPath $runDir)) { New-Item -ItemType Directory -Path $runDir -Force | Out-Null }
    if ((Test-Path -LiteralPath $statePath) -and -not $Fresh) {
        $saved = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($saved.fingerprint -eq $fingerprint) { $state = $saved }
    }
    if ($null -eq $state) {
        # A new run of the label: the earlier unfinished one (if any) is dropped with its snapshot.
        if (Test-Path -LiteralPath $statePath) {
            $old = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($old.snapshot -and (Test-Path -LiteralPath $old.snapshot)) { Remove-Item -LiteralPath $old.snapshot -Recurse -Force -ErrorAction SilentlyContinue }
        }
        foreach ($f in @($answerPath, (Join-Path $runDir "run.log"))) { if (Test-Path -LiteralPath $f) { Remove-Item -LiteralPath $f -Force } }
        $state = [pscustomobject]@{
            fingerprint = $fingerprint; label = $Label; model = $Model; effort = $ReasoningEffort
            created = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss"); tests = $null; snapshot = $null
            changes = 0; base_label = $null; session = $null; rounds = 0; logs = @()
        }
        Save-State $state
        Write-RunNote "new run, fingerprint $fingerprint, model $Model, effort $ReasoningEffort"
    } else {
        Write-RunNote "continuing the saved run (fingerprint $fingerprint): tests $(if ($state.tests) { 'done' } else { 'to run' }), snapshot $(if ($state.snapshot) { 'kept' } else { 'to build' }), session $(if ($state.session) { $state.session } else { 'none' })"
    }
}

# ---------------------------------------------------------------- pre-review tests (stage 1)
$testSummary = "PRE_REVIEW_TESTS=NOT_APPLICABLE (no application code yet: pyproject.toml is absent)."
if ($DryRun) {
    $testSummary = "PRE_REVIEW_TESTS=SKIPPED (dry run: snapshot check only)."
} elseif ($state.tests) {
    $testSummary = $state.tests
    Write-RunNote "tests: passed already for this fingerprint, not run again"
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
    $state.tests = $testSummary
    Save-State $state
    Write-RunNote "tests: passed"
}

# ---------------------------------------------------------------- snapshot (stage 2)
$fileList = ($files | ForEach-Object { "- ``$_``" }) -join "`n"
$snap = $null
$finished = $false
try {
    if ($state -and $state.snapshot -and (Test-Path -LiteralPath (Join-Path $state.snapshot ".git"))) {
        $snap = $state.snapshot
        $changesCount = [int]$state.changes
        $baseLabel = $state.base_label
        Write-RunNote "snapshot: reused"
    } else {
        $snap = Join-Path $snapRoot ("$Label-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
        New-Item -ItemType Directory -Path $snap -Force | Out-Null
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
        # The working tree as Git would commit it: a temporary index of every file Git does not
        # ignore (the same set as $files), written as a tree and extracted. Line endings are
        # normalised as on commit, so a file that differs from the base only by CRLF is no change.
        $tmpIndex = Join-Path $snapRoot ("index-" + [guid]::NewGuid().ToString("N"))
        $treeTar = Join-Path $snapRoot ("tree-" + [guid]::NewGuid().ToString("N") + ".tar")
        $env:GIT_INDEX_FILE = $tmpIndex
        try {
            Invoke-Git $projectRoot @("-c", "core.autocrlf=false", "add", "-A") | Out-Null
            $tree = (Invoke-Git $projectRoot @("write-tree")) | Select-Object -First 1
        } finally {
            Remove-Item Env:GIT_INDEX_FILE -ErrorAction SilentlyContinue
            if (Test-Path -LiteralPath $tmpIndex) { Remove-Item -LiteralPath $tmpIndex -Force }
        }
        Invoke-Git $projectRoot @("-c", "core.autocrlf=false", "archive", "--format=tar", "-o", $treeTar, $tree) | Out-Null
        & (Join-Path $env:SystemRoot "System32\tar.exe") -xf $treeTar -C $snap
        if ($LASTEXITCODE -ne 0) { throw "Cannot extract the working tree snapshot." }
        Remove-Item -LiteralPath $treeTar -Force
        $treeFiles = @(Invoke-Git $projectRoot @("ls-tree", "-r", "--name-only", $tree))
        if ($treeFiles.Count -ne $files.Count) { throw "Snapshot file set differs from the checked list ($($treeFiles.Count) vs $($files.Count))." }
        $changes = @(Invoke-Git $snap @("status", "--porcelain", "--untracked-files=all"))
        if ($changes.Count -eq 0) { throw "No changes relative to baseline '$Base'." }
        $changesCount = $changes.Count
        $baseLabel = if ($Base) { "$Base ($((Invoke-Git $projectRoot @('rev-parse', '--short', $Base)) | Select-Object -First 1))" } else { "empty (no commits yet)" }
        if ($state) {
            $state.snapshot = $snap; $state.changes = $changesCount; $state.base_label = $baseLabel
            Save-State $state
            Write-RunNote "snapshot: built ($changesCount changes)"
        }
    }

    Write-Output "SNAPSHOT_FILES=$($files.Count) CHANGED=$changesCount BASE=$baseLabel MODEL=$Model EFFORT=$ReasoningEffort"
    if ($DryRun) {
        Write-Output $fileList
        Write-Output "DRY_RUN=OK (Codex not started)"
        $finished = $true
        return
    }

    # ------------------------------------------------------------ Codex (stage 3, continued)
    $reviewInput = $promptText
    if ($focusText) { $reviewInput += "`n`n---`n`n" + $focusText }
    $reviewInput += "`n`n---`n`nРабочая копия — очищенный снимок проекта. База сравнения: $baseLabel (коммит снимка). " +
        "Изменения для ревью — незакоммиченный дифф: ``git status`` и ``git diff`` плюс новые файлы. " +
        "Изменений относительно базы: $changesCount.`n$testSummary`n" +
        "Ответ — по формату промпта, последняя строка — ``VERDICT: …``.`n"
    $continueInput = "Продолжай то же ревью с места остановки: не начинай заново и не повторяй уже проверенное. " +
        "Формат ответа — прежний, по промпту ревью; последняя строка — ``VERDICT: …``.`n"

    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $cliVersion = ((& codex --version 2>&1 | Select-Object -First 1) -replace '^codex-cli\s*', '').Trim()
    $ErrorActionPreference = $prev
    # Announced at the start of the run (codex-review skill): model, effort, CLI version.
    Write-Output "REVIEW_START label=$Label model=$Model effort=$ReasoningEffort cli=$cliVersion"
    if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }

    Add-Type -Namespace KtsReview -Name Power -MemberDefinition '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint esFlags);' -ErrorAction SilentlyContinue

    function Get-LimitTime([string]$text) {
        # "try again at 10:00 PM." or "try again at Dec 3rd, 2026 2:19 AM."
        $pattern = 'try again at (?:([A-Z][a-z]{2})[a-z]* (\d{1,2})[a-z]{0,2}, (\d{4}) )?(\d{1,2}):(\d{2})\s*(AM|PM)?'
        $found = [regex]::Matches($text, $pattern) | Select-Object -Last 1
        if (-not $found) { return $null }
        $hour = [int]$found.Groups[4].Value; $minute = [int]$found.Groups[5].Value
        if ($found.Groups[6].Value -eq 'PM' -and $hour -lt 12) { $hour += 12 }
        if ($found.Groups[6].Value -eq 'AM' -and $hour -eq 12) { $hour = 0 }
        if ($found.Groups[1].Success) {
            $day = [datetime]::ParseExact("$($found.Groups[1].Value) $($found.Groups[2].Value) $($found.Groups[3].Value)", 'MMM d yyyy', [Globalization.CultureInfo]::InvariantCulture)
        } else { $day = (Get-Date).Date }
        $when = $day.AddHours($hour).AddMinutes($minute + 2)
        if (-not $found.Groups[1].Success -and $when -lt (Get-Date)) { $when = $when.AddDays(1) }
        return $when
    }

    function Invoke-Codex([string[]]$arguments, [string]$inputText, [string]$round) {
        $prevPref = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        Push-Location -LiteralPath $snap
        try {
            $out = @($inputText | & codex @arguments 2>&1 | ForEach-Object { "$_" })
            $exit = $LASTEXITCODE
        } finally {
            Pop-Location
            $ErrorActionPreference = $prevPref
        }
        $text = $out -join "`n"
        $logText = $text
        foreach ($p in @($snap, ($snap -replace '\\', '/'))) { $logText = $logText.Replace($p, "<snapshot>") }
        $logName = "{0}-{1}-{2}.log" -f (Get-Date).ToString("yyyyMMdd-HHmmss"), $Label, $round
        [IO.File]::WriteAllText((Join-Path $logDir $logName), $logText, $utf8)
        return [pscustomobject]@{ exit = $exit; text = $text; log = $logName }
    }

    $common = @("--ignore-user-config", "-m", $Model, "-c", "model_reasoning_effort=`"$ReasoningEffort`"",
        "-c", 'sandbox_mode="read-only"', "-c", 'approval_policy="never"', "-c", 'windows.sandbox="unelevated"',
        "-o", $answerPath)
    $runs = @()
    $done = (Test-Path -LiteralPath $answerPath) -and ((Get-Item -LiteralPath $answerPath).Length -gt 0)
    if ($done) { Write-RunNote "codex: the answer is saved already" }
    while (-not $done) {
        if (-not $state.session) {
            Write-RunNote "codex: new session (model $Model, effort $ReasoningEffort, CLI $cliVersion)"
            $result = Invoke-Codex (@("exec") + $common + @("-")) $reviewInput "start"
            $session = [regex]::Match($result.text, 'session id:\s*([0-9a-f-]{36})').Groups[1].Value
            if ($session) { $state.session = $session }
        } else {
            $state.rounds = [int]$state.rounds + 1
            Write-RunNote "codex: continuing session $($state.session) (round $($state.rounds))"
            $result = Invoke-Codex (@("exec", "resume") + $common + @($state.session, "-")) $continueInput "resume$($state.rounds)"
        }
        $runs += $result
        $state.logs = @($state.logs) + $result.log
        Save-State $state
        # Every run, the first and each continuation, must be the model and effort requested.
        $usedModel = [regex]::Match($result.text, '(?m)^model:\s*(\S+)\s*$').Groups[1].Value
        $usedEffort = [regex]::Match($result.text, '(?m)^reasoning effort:\s*(\S+)\s*$').Groups[1].Value
        if ($usedModel -and $usedModel -ne $Model) { throw "Codex model not confirmed (log: '$usedModel', requested: '$Model'); the review is not recorded." }
        if ($usedEffort -and $usedEffort -ne $ReasoningEffort) { throw "Codex effort not confirmed (log: '$usedEffort', requested: '$ReasoningEffort'); the review is not recorded." }
        if ($usedModel -and $usedEffort) {
            $state | Add-Member -NotePropertyName used_model -NotePropertyValue $usedModel -Force
            $state | Add-Member -NotePropertyName used_effort -NotePropertyValue $usedEffort -Force
            Save-State $state
        }
        $done = ($result.exit -eq 0) -and (Test-Path -LiteralPath $answerPath) -and ((Get-Item -LiteralPath $answerPath).Length -gt 0)
        if ($done) { break }
        if (-not $state.session) {
            $tailRaw = (($result.text -split "`n") | Select-Object -Last 30) -join [Environment]::NewLine
            throw "Codex review failed before a session started (exit $($result.exit)); run the same command again:`n$tailRaw"
        }
        if ([int]$state.rounds -ge 12) { throw "Codex review not finished after 12 continuations; state kept in $runDir." }
        $when = Get-LimitTime $result.text
        if ($when) {
            $hours = ($when - (Get-Date)).TotalHours
            if ($NoWait -or $hours -gt $MaxWaitHours) {
                Write-RunNote "usage limit until $($when.ToString('dd.MM HH:mm')): stopped, state kept"
                throw "Codex usage limit until $($when.ToString('dd.MM.yyyy HH:mm')). Run the same command then: it continues session $($state.session) without new tests or snapshot."
            }
            Write-RunNote "usage limit: waiting until $($when.ToString('dd.MM HH:mm')), then continuing the session"
            [KtsReview.Power]::SetThreadExecutionState([Convert]::ToUInt32('80000001', 16)) | Out-Null  # keep awake
            try { while ((Get-Date) -lt $when) { Start-Sleep -Seconds 60 } }
            finally { [KtsReview.Power]::SetThreadExecutionState([Convert]::ToUInt32('80000000', 16)) | Out-Null }
        } else {
            Write-RunNote "codex stopped without an answer (exit $($result.exit)) and without a limit: continuing the session"
        }
    }

    # Every log of the run, earlier invocations included: tokens and the model of the whole review.
    $allText = (@($state.logs) | Where-Object { $_ } | ForEach-Object {
            $path = Join-Path $logDir $_
            if (Test-Path -LiteralPath $path) { Get-Content -LiteralPath $path -Raw -Encoding UTF8 }
        }) -join "`n"
    if (-not $allText) { $allText = ($runs | ForEach-Object { $_.text }) -join "`n" }
    $usedModel = [regex]::Match($allText, '(?m)^model:\s*(\S+)\s*$').Groups[1].Value
    $usedEffort = [regex]::Match($allText, '(?m)^reasoning effort:\s*(\S+)\s*$').Groups[1].Value
    if (-not $usedModel -and $state.used_model) { $usedModel = $state.used_model; $usedEffort = $state.used_effort }
    # A run counts only when the CLI log confirms both the model and the effort.
    if ($usedModel -ne $Model) { throw "Codex model not confirmed (log: '$usedModel', requested: '$Model'); the review is not recorded." }
    if ($usedEffort -ne $ReasoningEffort) { throw "Codex effort not confirmed (log: '$usedEffort', requested: '$ReasoningEffort'); the review is not recorded." }
    $state | Add-Member -NotePropertyName used_model -NotePropertyValue $usedModel -Force
    $state | Add-Member -NotePropertyName used_effort -NotePropertyValue $usedEffort -Force
    Save-State $state
    $tokenCounts = @([regex]::Matches($allText, '(?m)^tokens used\s*:?\s*\n?\s*([\d][\d,]*)') | ForEach-Object { [int64]($_.Groups[1].Value -replace ',', '') })
    $tokens = if ($tokenCounts.Count) { "{0:N0} ({1} запуск(а))" -f ($tokenCounts | Measure-Object -Sum).Sum, $tokenCounts.Count } else { "CLI не вывел" }
    $sessionNote = "сессия $($state.session); продолжений: $([int]$state.rounds)"
    Write-Output "REVIEW_DONE model_in_log=$usedModel tokens_used=$tokens"

    $message = Get-Content -LiteralPath $answerPath -Raw -Encoding UTF8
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
| Режим | ``codex exec`` с промптом ревью, read-only, без пользовательского конфига, очищенный снимок; $sessionNote |
| Промпт | ``$PromptPath`` |
| Фокус | $focusLine |
| База | $baseLabel |
| Файлов в снимке | $($files.Count); изменений относительно базы: $changesCount |
| Тесты | $($testSummary -replace "`r?`n", ' ') |
| **Вердикт** | **$verdict** ($verdictSource) |

## Результат

$($message.Trim())

<details><summary>Состав снимка</summary>

$fileList

</details>
"@
    [IO.File]::WriteAllText($resultPath, $doc, $utf8)
    Write-RunNote "done: $verdict, $resultPath"
    $finished = $true
    Write-Output "VERDICT=$verdict"
    Write-Output "RESULT_PATH=$resultPath"
    Write-Output ""
    Write-Output $message
} finally {
    # A finished run leaves nothing behind but its logs; an unfinished one keeps its snapshot and
    # state for the next run of the same command.
    if ($finished -or -not $state) {
        if ($snap -and (Test-Path -LiteralPath $snap)) { Remove-Item -LiteralPath $snap -Recurse -Force -ErrorAction SilentlyContinue }
        if ($state -and (Test-Path -LiteralPath $runDir)) {
            $keep = Join-Path $logDir ("{0}-{1}-run.log" -f (Get-Date).ToString("yyyyMMdd-HHmmss"), $Label)
            if (Test-Path -LiteralPath (Join-Path $runDir "run.log")) { Copy-Item -LiteralPath (Join-Path $runDir "run.log") -Destination $keep -Force }
            Remove-Item -LiteralPath $runDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

} finally {
    if ($lockStream) { $lockStream.Dispose() }  # review lock
}
