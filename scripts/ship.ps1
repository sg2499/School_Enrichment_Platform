#requires -version 5.1
<#
.SYNOPSIS
    School Enrichment — one-command ship workflow: branch, local-verify, commit, push, PR, wait for CI.

.DESCRIPTION
    Runs the quick CI checks (.github/workflows/ci.yml) locally FIRST: the package security scan,
    then the frontend typecheck, unit tests and build. The backend tests run in CI only.
    Never merges on its own — merging is always a deliberate final step you run yourself
    (or pass -AutoMerge if you're confident enough to skip that pause).

    Requires: git, GitHub CLI (gh) authenticated (`gh auth login`), Python 3.11+ on PATH for the
    backend checks, Node 20+ on PATH for the frontend checks (CI runs Node 24, as Vercel
    does, so 24 is the one to have).

.PARAMETER Branch
    Name for the feature branch, e.g. "phase1-auth-scaffolding". Created if it doesn't exist yet,
    checked out if it does.

.PARAMETER Message
    Commit message / PR title. Keep it in "type: what changed" form, e.g.
    "feat: bootstrap FastAPI/Next.js scaffolding from MathPath fork".

.PARAMETER AutoMerge
    If set, merges automatically the moment ci-summary passes (squash + delete branch, no admin
    bypass — it still can't merge if CI is red). Default is off: the script stops after CI passes
    and prints the exact merge command for you to run when you're ready.

.EXAMPLE
    .\scripts\ship.ps1 -Branch "phase1-auth-scaffolding" -Message "feat: bootstrap auth from MathPath fork"
#>

param(
    [Parameter(Mandatory = $true)][string]$Branch,
    [Parameter(Mandatory = $true)][string]$Message,
    [switch]$AutoMerge
)

$ErrorActionPreference = "Continue"
# Deliberately NOT "Stop". This script's whole design (every native git/gh
# call followed by a manual `if ($LASTEXITCODE ...) { throw ... }` check)
# assumes a native command's failure is non-terminating so that check can
# run. Under "Stop", PowerShell converts ANY stderr output from a redirected
# native command (`*>$null`, `2>$null`, etc.) into a terminating error in
# its own right -- independent of exit code, and true on Windows PowerShell
# 5.1 as well as 7.x, not just the 7.3+ $PSNativeCommandUseErrorActionPreference
# feature (kept disabled below too, as defense in depth). That silently
# breaks the very first "is this allowed to fail" check in the script: `git
# rev-parse --verify <branch>` is SUPPOSED to fail when the branch is new --
# that failure is how the branch-create-vs-checkout logic below decides
# which path to take. Found the hard way (17 Aug 2026): a brand new branch
# name made the script die immediately with "fatal: Needed a single
# revision" instead of creating the branch, on two different PowerShell
# versions. Explicit `throw` statements elsewhere in this script (e.g. "not
# logged into GitHub CLI") still terminate correctly under "Continue" --
# `throw` is a PowerShell language construct, not subject to
# $ErrorActionPreference, so none of the script's actual failure handling
# is weakened by this change.
$PSNativeCommandUseErrorActionPreference = $false

function Step($text) { Write-Host "`n==> $text" -ForegroundColor Cyan }
function Ok($text)   { Write-Host "    $text" -ForegroundColor Green }
function Warn($text) { Write-Host "    $text" -ForegroundColor Yellow }

# --- Sanity checks -----------------------------------------------------
Step "Checking prerequisites"
foreach ($tool in @("git", "gh")) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "$tool is not on PATH. Install it before running this script."
    }
}
gh auth status *>$null
if ($LASTEXITCODE -ne 0) { throw "Not logged into GitHub CLI. Run 'gh auth login' first." }
Ok "git and gh present, gh authenticated."

# --- Branch --------------------------------------------------------------
Step "Branch: $Branch"
git rev-parse --verify $Branch *>$null
if ($LASTEXITCODE -eq 0) {
    git checkout $Branch
} else {
    git checkout -b $Branch
}
Ok "On branch $Branch."

# --- Local verification --------------------------------------------------
# If this fails, fix it BEFORE pushing -- don't let CI be the first place a
# broken build shows up.
#
# The backend tests no longer run here (22 Dec 2026, Shailesh's decision).
# They are run on Postgres before a change is handed over, and CI runs them
# on both databases and still blocks the merge if they fail.
#
# The package scan comes first: a vulnerability published overnight for a
# package already in use has nothing to do with the change being shipped, and
# PR #310 found one only after 29 minutes of CI. Keep the command, exception
# included, the same as the dependency-scan job in ci.yml.
if (Test-Path "backend/requirements.txt") {
    Step "Backend: package security scan (mirrors the dependency-scan CI job)"
    Push-Location backend
    try {
        python -m pip install -q --disable-pip-version-check pip-audit
        if ($LASTEXITCODE -ne 0) { throw "Could not install pip-audit, so the packages were not scanned. Not pushing." }
        # CVE-2026-137940 (Pillow): see the note in ci.yml. Remove it in both places.
        python -m pip_audit -r requirements.txt --no-deps --ignore-vuln CVE-2026-137940
        if ($LASTEXITCODE -ne 0) { throw "The package security scan did not pass (see above). CI would refuse this too. Not pushing." }
        Ok "Package scan passed."
    } finally { Pop-Location }
}

if (Test-Path "frontend/package.json") {
    Step "Frontend: typecheck (mirrors the frontend-typecheck CI job)"
    Push-Location frontend
    try {
        npm run typecheck
        if ($LASTEXITCODE -ne 0) { throw "Frontend typecheck failed. Not pushing." }
        Ok "Typecheck passed."

        # Added 3 Oct 2026 with the error translator (frontend/lib/errors.ts).
        # Runs on Node's built-in test runner -- no extra packages; see
        # frontend/scripts/run-unit-tests.mjs.
        Step "Frontend: unit tests (mirrors the frontend-unit-tests CI job)"
        npm test
        if ($LASTEXITCODE -ne 0) { throw "Frontend unit tests failed. Not pushing." }
        Ok "Unit tests passed."

        Step "Frontend: production build (mirrors the frontend-build CI job)"
        npm run build
        if ($LASTEXITCODE -ne 0) { throw "Frontend build failed. Not pushing." }
        Ok "Build passed."
    } finally { Pop-Location }
}

# --- Stage, then secret scan (mirrors the repository-safety CI job) --------
# Order matters, and it used to be the other way round (3 Oct 2026). The
# scan ran first, on `git diff --name-only`, and `git add -A` ran after it.
# `git diff` never lists an untracked file, so a brand-new file was not
# examined at all -- and was then swept into the commit. That is how
# top_encryption_key.txt, a backup of a real encryption key saved into this
# folder, reached this public repo on 1 Oct (PR #79), and how a stray
# *.patch file did on 30 Sep. Staging first means the scan sees exactly what
# the commit is about to take, new files included.
#
# The scan itself is scripts/check_no_secrets.py -- the same script CI
# runs -- so the two can no longer drift. It checks file names AND file
# contents (the old check matched names only, against a list that
# "..._key.txt" was not on), and never prints a value it finds.
Step "Staging changes"
git add -A
if ($LASTEXITCODE -ne 0) { throw "git add failed (see output above)." }

# --- Whitespace check (mirrors the repository-safety CI job) ---------------
# Added 13 Oct 2026. CI runs `git diff --check` and fails on trailing spaces,
# a stray tab before a space, or a blank line at the end of a file. On 4 Oct
# one blank line at the end of a stylesheet failed CI after the push (PR
# #91). Checking what is staged catches it here, before anything leaves the
# machine. The output names each file and line. It sees this commit only;
# CI checks the whole branch, so a commit made on the branch outside this
# script is still checked there, not here.
Step "Checking the staged changes for whitespace errors"
git diff --cached --check
if ($LASTEXITCODE -ne 0) {
    git reset -q
    throw "Refusing to commit: whitespace errors in the lines listed above (trailing spaces, or a blank line at the end of a file). Fix them and re-run. Nothing was committed or pushed, and the changes have been unstaged."
}
Ok "No whitespace errors."

Step "Scanning what is about to be committed for secrets (names and contents)"
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    # Fail closed: without the scan there is nothing between `git add -A`
    # and a public repository.
    git reset -q
    throw "python is not on PATH, so the secret scan cannot run. Activate the virtualenv and re-run. Nothing was committed."
}
python scripts/check_no_secrets.py --staged
$scanExit = $LASTEXITCODE
if ($scanExit -ne 0) {
    # Unstage (the files themselves are untouched) so a later manual
    # `git commit` cannot pick the flagged file up either.
    git reset -q
    if ($scanExit -eq 1) {
        throw "Refusing to commit: the secret scan above found something. Nothing was committed or pushed, and the changes have been unstaged."
    }
    # Any other exit code means the scan itself did not run to the end --
    # treated exactly like a finding, because "could not check" is not "clean".
    throw "The secret scan could not run (exit code $scanExit). Is the virtualenv active? Nothing was committed or pushed, and the changes have been unstaged."
}
Ok "No secret-bearing names or contents in the commit."

# --- Commit and push -------------------------------------------------------
# Explicit $LASTEXITCODE checks below on git commit/push and gh pr create/merge
# are new (17 Aug 2026) -- under the old $ErrorActionPreference = "Stop", a
# real failure here would (accidentally, via the same stderr-redirection quirk
# explained above) already halt the script, so nobody noticed these were
# missing their own checks. Now that "Continue" is deliberate, they need to be
# explicit like every other native call in this script.
Step "Committing"
# A re-run of the same command after the push (say CI never started, or the
# merge was refused) finds nothing new to commit. That is not an error when
# the branch already has a PR: the script carries on to the CI wait and the
# merge, which is what the re-run is for (NEW-P4B1-2, 8 Dec 2026).
git diff --cached --quiet
if ($LASTEXITCODE -eq 0) {
    gh pr view $Branch --json url *>$null
    if ($LASTEXITCODE -ne 0) { throw "Nothing to commit, and this branch has no pull request yet. Make the change first, then re-run." }
    Warn "Nothing new to commit; carrying on with the pull request already open for $Branch."
} else {
    git commit -m "$Message"
    if ($LASTEXITCODE -ne 0) { throw "git commit failed (see output above) -- nothing to push." }
    Ok "Committed."
}

Step "Pushing to origin/$Branch"
git push -u origin $Branch
if ($LASTEXITCODE -ne 0) { throw "git push failed (see output above)." }
Ok "Pushed."

# --- Open PR --------------------------------------------------------------
# --body answers for the template (22 Dec 2026). Without it, gh asked three
# questions here and waited for Enter: on PR #311 that was about 18 of the
# ship's 27 minutes, before CI had even started.
Step "Opening pull request"
$existing = gh pr view $Branch --json url 2>$null
if ($LASTEXITCODE -eq 0) {
    Warn "PR already exists for this branch."
} else {
    gh pr create --title "$Message" --body "Shipped with scripts/ship.ps1. The title says what changed." --base main --head $Branch
    if ($LASTEXITCODE -ne 0) { throw "gh pr create failed (see output above)." }
}

# --- Wait for CI ------------------------------------------------------------
# Rewritten 8 Dec 2026 (NEW-P4B1-2), twice the same day. Read this before
# changing it.
#
# What went wrong before:
#   * The old wait gave ci-summary 60 seconds to appear, then ran
#     `gh pr checks --watch` on whatever checks existed. But ci-summary
#     `needs` every other job, so GitHub only creates its check when those
#     jobs have all finished, 12-16 minutes in. On PR #276 the run was stuck
#     in GitHub's queue with no jobs at all, so --watch saw only the two
#     Vercel checks, called them green, and the merge was refused.
#   * The first rewrite (PR #277) treated "no ci-summary after 5 minutes" as
#     stuck and closed and reopened the PR. That was a healthy run. The
#     reopen started a second run, the `concurrency` group in ci.yml
#     cancelled the first, the cancelled run's ci-summary (if: always())
#     reported a failure, and the script read that stale failure.
#
# So the script now follows the CI *run* for this exact commit, from the
# Actions API, not the PR's list of checks:
#   1. Find the newest "School Enrichment CI" run for the commit just pushed.
#   2. It is stuck only if it is still queued with NO jobs after 15 minutes
#      (#536 sat like that for nine hours and could not be cancelled or
#      re-run). A healthy run lists its jobs within seconds, even while it
#      waits for a machine. Only then is the PR closed and reopened, once.
#   3. Wait until that run completes, then require both the run and its
#      ci-summary job to have succeeded. Runs for older commits, older runs
#      for this one, and cancelled runs are ignored.
#   4. Merge. Anything else stops with "Nothing was merged" and what to do;
#      re-running this same command resumes from the CI wait.
$headSha = (git rev-parse HEAD).Trim()
$ciWorkflowPath = ".github/workflows/ci.yml"

function Get-ApiJson($path) {
    $out = gh api $path 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $out) { return $null }
    try { return (($out -join "`n") | ConvertFrom-Json) } catch { return $null }
}

function Get-CiRun {
    # The newest CI run for this commit that was not cancelled, or $null if
    # GitHub has none yet. A cancelled run (superseded through the
    # concurrency group, or stopped by hand) never decides anything: its
    # ci-summary reports a failure that is not a real one.
    $data = Get-ApiJson "repos/{owner}/{repo}/actions/runs?head_sha=$headSha&per_page=50"
    if (-not $data) { return $null }
    return $data.workflow_runs |
        Where-Object { $_.path -eq $ciWorkflowPath -and $_.conclusion -ne "cancelled" } |
        Sort-Object { [int64]$_.run_number } |
        Select-Object -Last 1
}

function Get-RunJobs($runId) {
    $data = Get-ApiJson "repos/{owner}/{repo}/actions/runs/$runId/jobs?per_page=50"
    if (-not $data) { return @() }
    return @($data.jobs)
}

function Test-RunStarted($run) {
    if (-not $run) { return $false }
    if ($run.status -ne "queued") { return $true }
    return ((Get-RunJobs $run.id).Count -gt 0)
}

function Wait-RunStarted([int]$limitSeconds, [int64]$newerThan) {
    $elapsed = 0
    while ($true) {
        $run = Get-CiRun
        if ($run -and [int64]$run.run_number -gt $newerThan -and (Test-RunStarted $run)) { return $run }
        if ($elapsed -ge $limitSeconds) { return $null }
        if ($elapsed -gt 0 -and ($elapsed % 60) -eq 0) {
            Warn "GitHub has not started CI for this commit yet ($([int]($elapsed / 60)) min). Still waiting..."
        }
        Start-Sleep -Seconds 10
        $elapsed += 10
    }
}

Step "Waiting for GitHub to start CI on commit $($headSha.Substring(0, 7))"
$run = Wait-RunStarted 900 0
if (-not $run) {
    $stuck = Get-CiRun
    $stuckNumber = if ($stuck) { [int64]$stuck.run_number } else { 0 }
    Warn "After 15 minutes GitHub still has not started CI for this commit (a run queued with no jobs, as on PR #276)."
    Warn "Closing and reopening the PR once, which asks GitHub for a fresh run on the same commit."
    gh pr close $Branch *>$null
    if ($LASTEXITCODE -ne 0) { throw "Could not close the PR to restart CI (see output above). Nothing was merged. Close and reopen it on GitHub, then re-run this same command." }
    Start-Sleep -Seconds 5
    gh pr reopen $Branch *>$null
    if ($LASTEXITCODE -ne 0) { throw "The PR was closed but could not be reopened. Nothing was merged. Run: gh pr reopen $Branch   then re-run this same command." }
    $run = Wait-RunStarted 900 $stuckNumber
}
if (-not $run) {
    throw "GitHub has not started CI for this commit, even after a fresh run was requested. Nothing was merged. Check https://www.githubstatus.com; when CI is running on the PR, re-run this same command and it carries on from here."
}
Ok "CI run #$($run.run_number) has started."

Step "Waiting for CI run #$($run.run_number) to finish (ci-summary must pass before this can merge)"
$watchLimitSeconds = 60 * 60
$elapsed = 0
while ($run.status -ne "completed" -and $elapsed -lt $watchLimitSeconds) {
    Start-Sleep -Seconds 30
    $elapsed += 30
    $latest = Get-CiRun
    if (-not $latest) {
        throw "CI run #$($run.run_number) was cancelled on GitHub and no newer run replaced it. Nothing was merged. Re-run this same command; it starts again from the CI wait."
    }
    if ([int64]$latest.run_number -ne [int64]$run.run_number) {
        Warn "A newer CI run (#$($latest.run_number)) started for this commit; following that one."
    }
    $run = $latest
    if (($elapsed % 120) -eq 0 -and $run.status -ne "completed") {
        Write-Host "    CI run #$($run.run_number) still running ($([int]($elapsed / 60)) min)..."
    }
}
if ($run.status -ne "completed") {
    throw "CI run #$($run.run_number) has not finished after an hour. Nothing was merged. Check the PR's Checks tab; when it is green, re-run this same command to merge."
}
$summaryJob = Get-RunJobs $run.id | Where-Object { $_.name -eq "ci-summary" } | Select-Object -First 1
if ($run.conclusion -ne "success" -or -not $summaryJob -or $summaryJob.conclusion -ne "success") {
    gh run view $run.id
    throw "CI run #$($run.run_number) did not pass (run: $($run.conclusion); ci-summary: $(if ($summaryJob) { $summaryJob.conclusion } else { 'missing' })). Nothing was merged. Fix it and re-run this same command; it pushes the fix to the same PR."
}
Ok "CI run #$($run.run_number) passed, ci-summary included."

# --- Merge -------------------------------------------------------------------
if ($AutoMerge) {
    Step "Merging (squash, delete branch, no admin bypass)"
    gh pr merge $Branch --squash --delete-branch
    if ($LASTEXITCODE -ne 0) {
        throw "GitHub refused the merge (see output above). Nothing was merged. Check the PR's Checks tab; when every required check is green, re-run this same command."
    }
    Ok "Merged. Vercel/Render will auto-deploy from main."
} else {
    Write-Host ""
    Write-Host "CI is green. Review the PR, then merge with:" -ForegroundColor Green
    Write-Host "    gh pr merge $Branch --squash --delete-branch" -ForegroundColor Green
    Write-Host "(Pass -AutoMerge next time to skip this pause once you trust the flow.)" -ForegroundColor DarkGray
}
