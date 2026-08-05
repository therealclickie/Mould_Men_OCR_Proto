# run_loop.ps1 -- GLM 5.2 build -> Fable 5 review agentic loop (v2)
#
# Usage:
#   cd C:\dev\Mould_Men_OCR_Proto
#   $env:FIREWORKS_API_KEY = "fw_YWfwsxxdCtDKQmbFVB8HBy"          # session only, never commit
#   .\run_loop.ps1 -MaxIterations 4 -SkipFirstBuild *> loop.log
#
#   -SkipFirstBuild : use when the initial GLM build already ran outside the
#                     loop; iteration 1 goes straight to Fable 5 review.
#
# Handshake files (repo root):
#   REVIEW_FINDINGS.md  -- written by reviewer, read by builder (kept in git)
#   VERDICT.txt         -- written by reviewer: APPROVED | CHANGES_REQUESTED
# Logs: build.log / review.log (appended, per-iteration timestamped headers)

param(
    [int]$MaxIterations = 4,
    [switch]$SkipFirstBuild,
    [string]$RepoPath   = "C:\dev\Mould_Men_OCR_Proto",
    [string]$GlmModel   = "glm-fast-latest",
    [string]$CheapModel = "deepseek-v4-flash"
)

# NOTE: run WITHOUT an outer redirect --  .\run_loop.ps1 -SkipFirstBuild
# (do NOT append '*> loop.log'). Under PowerShell 5.1, piping native-command
# stderr into a redirected file while ErrorActionPreference is Stop terminates
# the script. This script logs internally instead; see Write-Log below.
$ErrorActionPreference = "Continue"                 # native stderr must never terminate us
$PSNativeCommandUseErrorActionPreference = $false
$ProgressPreference = "SilentlyContinue"
Set-Location $RepoPath

$LoopLog = Join-Path $RepoPath "loop.log"
function Write-Log([string]$msg) {
    $line = "$(Get-Date -Format 'HH:mm:ss')  $msg"
    Write-Host $line
    Add-Content -Path $LoopLog -Value $line
}

# Wrapper: run git with stderr diverted to a temp file on disk, so PowerShell
# never sees a stderr stream and cannot escalate git's informational messages
# ("Switched to branch...", "Already on...") into a terminating error.
function Git-Safe {
    param([Parameter(ValueFromRemainingArguments=$true)][string[]]$Args)
    $errFile = [System.IO.Path]::GetTempFileName()
    try {
        $out = & git @Args 2>$errFile
        return ($out | Out-String)
    } finally {
        Remove-Item $errFile -ErrorAction SilentlyContinue
    }
}

# ---- Pre-flight -------------------------------------------------------------
if (-not $env:FIREWORKS_API_KEY) { throw "Set `$env:FIREWORKS_API_KEY before running." }

# Optional: an Anthropic API key enables the pipeline's live eval (SC-3/5/6).
# Subscription login covers the reviewer CLI but NOT the SDK calls the eval makes.
# If .env is absent, the loop still runs build+offline-review; the live eval is skipped.
$HasApiKey = $false
if (Test-Path .\.env) {
    $envLine = Get-Content .\.env | Where-Object { $_ -match "^ANTHROPIC_API_KEY=sk-ant-" }
    if ($envLine) { $HasApiKey = $true }
}
if ($HasApiKey) {
    Write-Host "API key found in .env -- live eval (SC-6) will run." -ForegroundColor Green
} else {
    Write-Host "No API key in .env -- reviewer runs on subscription login; live eval SKIPPED." -ForegroundColor Yellow
    Write-Host "SC-3/SC-5/SC-6 will NOT be measured this run." -ForegroundColor Yellow
}

# Refuse to run over a dirty working tree -- uncommitted builder output would
# be dragged across the branch checkout.
$dirty = (Git-Safe status --porcelain).Trim()
if ($dirty) {
    Write-Host "Working tree is not clean. Commit or stash first:" -ForegroundColor Red
    Write-Host $dirty
    throw "Dirty working tree."
}

# Loop working files stay out of git (REVIEW_FINDINGS.md deliberately kept in)
foreach ($entry in "build.log","review.log","loop.log","VERDICT.txt") {
    $gi = Get-Content .gitignore -ErrorAction SilentlyContinue
    if ($gi -notcontains $entry) { Add-Content .gitignore $entry }
}
if ((Git-Safe status --porcelain .gitignore).Trim()) {
    Git-Safe add .gitignore | Out-Null
    Git-Safe commit -m "chore: ignore loop working files" | Out-Null
}

# Work on a branch; human merges to main in the morning
Write-Host "Branching from:" -ForegroundColor Cyan
Write-Host (Git-Safe log --oneline -3)
$branchListing = (Git-Safe branch --list overnight-build).Trim()
if ($branchListing -eq "") { Git-Safe branch overnight-build | Out-Null }
Git-Safe checkout overnight-build | Out-Null
Write-Host "On branch: $((Git-Safe rev-parse --abbrev-ref HEAD).Trim())" -ForegroundColor Cyan

function Clear-ModelEnv {
    foreach ($v in "ANTHROPIC_API_KEY","ANTHROPIC_BASE_URL","ANTHROPIC_AUTH_TOKEN",
                   "ANTHROPIC_CUSTOM_HEADERS","ANTHROPIC_MODEL",
                   "ANTHROPIC_DEFAULT_FABLE_MODEL","ANTHROPIC_DEFAULT_OPUS_MODEL",
                   "ANTHROPIC_DEFAULT_SONNET_MODEL","ANTHROPIC_DEFAULT_HAIKU_MODEL",
                   "CLAUDE_CODE_SUBAGENT_MODEL") {
        Remove-Item "Env:$v" -ErrorAction SilentlyContinue
    }
}

function Invoke-Builder([string]$Prompt, [int]$Iter) {
    Clear-ModelEnv
    $env:ANTHROPIC_BASE_URL             = "https://api.fireworks.ai/inference"
    $env:ANTHROPIC_CUSTOM_HEADERS       = "x-fireworks-api-key: $($env:FIREWORKS_API_KEY)"
    $env:ANTHROPIC_MODEL                = $GlmModel
    $env:ANTHROPIC_DEFAULT_FABLE_MODEL  = $GlmModel
    $env:ANTHROPIC_DEFAULT_OPUS_MODEL   = $GlmModel
    $env:ANTHROPIC_DEFAULT_SONNET_MODEL = $GlmModel
    $env:ANTHROPIC_DEFAULT_HAIKU_MODEL  = $CheapModel
    $env:CLAUDE_CODE_SUBAGENT_MODEL     = $CheapModel

    "`n===== BUILDER iteration $Iter -- $(Get-Date -Format o) =====" | Add-Content build.log
    claude --dangerously-skip-permissions --verbose -p $Prompt *>> build.log
}

function Invoke-Reviewer([string]$Prompt, [int]$Iter) {
    Clear-ModelEnv
    # No ANTHROPIC_API_KEY set here: with all overrides cleared, Claude Code
    # falls back to the claude.ai subscription login. The API key in .env is
    # used only by the pipeline's live eval, which the reviewer invokes.

    "`n===== REVIEWER iteration $Iter -- $(Get-Date -Format o) =====" | Add-Content review.log
    claude --model claude-fable-5 --dangerously-skip-permissions --verbose -p $Prompt *>> review.log
}

# Live-eval instruction line, injected into the reviewer prompt below
if ($HasApiKey) {
    $EvalInstruction = "Run the live eval ('uv run quote-intake eval all --live', key is in .env) THREE consecutive times ONLY IF every offline checklist item passes; otherwise skip it and record why."
} else {
    $EvalInstruction = "Do NOT run the live eval -- there is no API key available this run. Base your verdict on the offline checklist and fake-extractor tests only. In REVIEW_FINDINGS.md, note that SC-3/SC-5/SC-6 are UNVERIFIED pending an API key."
}

# ---- Prompts ----------------------------------------------------------------
$BuildPromptFix = @"
Read SPEC.md, then FIX_TASKS.md, then REVIEW_FINDINGS.md if it exists.
Address every task in FIX_TASKS.md, and any CHANGES_REQUESTED findings from a
previous review round, highest severity first. Do not delete or weaken any
test, including adversarial fixtures a09-a12. Do not change router.py gate
logic - C1-C8 were reviewed and approved. Do not run 'quote-intake eval
--live'. Commit each fix separately on branch overnight-build referencing the
task or finding. When done, ensure the full offline suite is green.
"@

$BuildPromptFirst = $BuildPromptFix

$ReviewPrompt = @"
You are the reviewer, not the builder. Read SPEC.md, then execute the Fable 5
review checklist in section 14 item by item. Author at least two new adversarial
fixtures of your own design and add them to tests/fixtures/adversarial with
expected JSONs; these are the ONLY files you may create or modify besides
REVIEW_FINDINGS.md and VERDICT.txt -- never fix builder code yourself.
Verify SC-8 by running the offline suite with ANTHROPIC_API_KEY removed from the
environment. $EvalInstruction
Pay particular attention to the fixture rewrite: verify that no fixture's
email text was softened or its expected route changed to make the gate pass
more easily, that every expected-AUTO_PUSH golden genuinely pairs a
single-room claim with a photo of that room, that the embedded attachments are
the real photo files rather than placeholders, and that a09-a12 survive
build_fixtures.py intact.
Write your findings to REVIEW_FINDINGS.md: one section per finding with severity
(BLOCKER/MAJOR/MINOR), file and line references, and the spec clause violated.
Commit REVIEW_FINDINGS.md and any fixtures you added on branch overnight-build.
Finally write VERDICT.txt containing exactly one word on one line:
APPROVED  (all offline checklist items pass; and if the live eval ran, SC-6 held
over three runs)  or
CHANGES_REQUESTED  (anything else).
"@

# ---- Loop -------------------------------------------------------------------
Remove-Item VERDICT.txt -ErrorAction SilentlyContinue

for ($i = 1; $i -le $MaxIterations; $i++) {

    if ($i -eq 1 -and $SkipFirstBuild) {
        Write-Host "`n--- Iteration 1 : build already done externally, straight to review ---" -ForegroundColor Cyan
    }
    elseif ($i -eq 1) {
        Write-Host "`n--- Iteration $i of $MaxIterations : BUILD ---" -ForegroundColor Cyan
        Invoke-Builder $BuildPromptFirst $i
    }
    else {
        Write-Host "`n--- Iteration $i of $MaxIterations : BUILD (fixes) ---" -ForegroundColor Cyan
        Invoke-Builder $BuildPromptFix $i
    }

    Write-Host "--- Iteration $i : REVIEW ---" -ForegroundColor Yellow
    Remove-Item VERDICT.txt -ErrorAction SilentlyContinue
    Invoke-Reviewer $ReviewPrompt $i

    if (-not (Test-Path VERDICT.txt)) {
        Write-Host "Reviewer produced no VERDICT.txt -- stopping loop for human attention." -ForegroundColor Red
        break
    }
    $verdict = (Get-Content VERDICT.txt -Raw).Trim()
    Write-Host "Verdict: $verdict"

    if ($verdict -eq "APPROVED") {
        Write-Host "`nAPPROVED after $i iteration(s). Awaiting human review + supervised merge." -ForegroundColor Green
        break
    }
    if ($verdict -ne "CHANGES_REQUESTED") {
        Write-Host "Unexpected verdict '$verdict' -- stopping loop for human attention." -ForegroundColor Red
        break
    }
    if ($i -eq $MaxIterations) {
        Write-Host "`nMax iterations reached without APPROVED. Read REVIEW_FINDINGS.md." -ForegroundColor Red
    }
}

Clear-ModelEnv
Write-Host "`nDone. Morning protocol: read REVIEW_FINDINGS.md + eval_report.md, spot-read"
Write-Host "adversarial fixtures and router.py, diff overnight-build against the RED commit,"
Write-Host "then merge to main yourself. Claude never commits to main."
