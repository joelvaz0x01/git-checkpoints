# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# PowerShell end-to-end test of the skill, written the way a PowerShell-driven agent would use it.
# Run with PowerShell 7+ (Linux, macOS or Windows) from the repository root:
#   pwsh -NoProfile -File tests/git_checkpoints/test_powershell.ps1
# Optional: $env:GITLEAKS_TEST_BIN = path to a gitleaks binary enables the secrets-scan check.
param([string]$SkillSrc = (Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) "skills/git-checkpoints"))
$ErrorActionPreference = 'Stop'
$results = @()
function Check($name, [bool]$ok, $detail = '') {
    $script:results += [pscustomobject]@{ Name = $name; Ok = $ok }
    if ($ok) { Write-Host "PASS $name" } else { Write-Host "FAIL $name :: $detail" }
}
function GitOut { & git @args 2>&1 | Out-String }

# a skill folder and a repository whose paths contain spaces and a non-ASCII character
$base = Join-Path ([IO.Path]::GetTempPath()) ("ps t" + [char]0xe9 + "st " + [guid]::NewGuid().ToString('N').Substring(0, 6))
$skill = Join-Path $base "my skills/git-checkpoints"
New-Item -ItemType Directory -Path (Split-Path $skill) -Force | Out-Null
Copy-Item -Recurse $SkillSrc $skill
Get-ChildItem $skill -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
$cp = Join-Path $skill "scripts/checkpoint.py"
$py = if (Get-Command python3 -ErrorAction SilentlyContinue) { 'python3' } else { 'python' }
$repo = Join-Path $base "repo dir"
New-Item -ItemType Directory $repo | Out-Null
Set-Location $repo
git init -q -b main; git config user.name T; git config user.email t@example.com
$env:GITLEAKS_BIN = Join-Path $base "no-such-gitleaks"

& $py $cp doctor | Out-Null
Check "doctor runs (exit 0)" ($LASTEXITCODE -eq 0) "exit=$LASTEXITCODE"
$gates = & $py $cp gates --json | ConvertFrom-Json
Check "gates --json pipes into ConvertFrom-Json" ($null -ne $gates.candidates -and $null -ne $gates.root)

# the draft path: absolute, and usable from .NET APIs even after Set-Location
$draft = (& $py $cp draft-path)
Check "draft-path is absolute" ([IO.Path]::IsPathRooted($draft)) $draft
New-Item -ItemType Directory (Join-Path $repo "sub") | Out-Null
Set-Location (Join-Path $repo "sub")
[IO.File]::WriteAllText($draft, "scratch")
Check ".NET WriteAllText to the absolute draft path works from a subdirectory" (Test-Path $draft)
Set-Location $repo
$rel = (git rev-parse --git-path CHECKPOINT_MSG)
Check "git's own --git-path draft is relative (why draft-path exists)" (-not [IO.Path]::IsPathRooted($rel)) $rel

# every way a PowerShell agent may write the message file
$n = 0
function Commit-With($label, [scriptblock]$writer) {
    $script:n++
    $file = "f$($script:n).txt"
    Set-Content -Path $file -Value $label
    git add $file
    $msg = @"
feat(app): add module $($script:n)

Why: powershell flow ($label).
Tested manually.
"@
    & $writer $msg
    $out = & $py $cp commit -F $draft 2>&1 | Out-String
    $code = $LASTEXITCODE
    $body = GitOut log -1 --format=%B
    $ok = ($code -eq 0) -and $body.StartsWith("feat(app): add module $($script:n)") -and ($body -notmatch "\ufeff") -and ($body -notmatch "\x00")
    Check "commit via $label" $ok "exit=$code`n$out"
}
Commit-With "Set-Content -Encoding utf8"      { param($m) Set-Content -Path $draft -Value $m -Encoding utf8 }
Commit-With "Set-Content -Encoding utf8BOM"   { param($m) Set-Content -Path $draft -Value $m -Encoding utf8BOM }
Commit-With "Out-File -Encoding unicode (UTF-16)" { param($m) $m | Out-File -FilePath $draft -Encoding unicode }
Commit-With "Out-File -Encoding utf8BOM"      { param($m) $m | Out-File -FilePath $draft -Encoding utf8BOM }
Commit-With "Out-File default"                { param($m) $m | Out-File -FilePath $draft }
Commit-With "redirect operator >"             { param($m) $m > $draft }
Commit-With "CRLF here-string"                { param($m) Set-Content -Path $draft -Value ($m -replace "`n", "`r`n") -Encoding utf8 -NoNewline }
Commit-With "Add-Content line by line"        { param($m) Remove-Item $draft -ErrorAction SilentlyContinue; $m -split "`n" | ForEach-Object { Add-Content -Path $draft -Value $_ } }
Commit-With ".NET WriteAllText (absolute path)" { param($m) [IO.File]::WriteAllText($draft, $m) }

# inline -m with embedded newlines, double quotes and a non-ASCII character
Set-Content -Path "inline.txt" -Value "x"; git add inline.txt
& $py $cp commit -m ("fix(io): handle `"quoted`" input and " + [char]0xfc + "ber files`n`nWhy: quoting.`nTested.`nintroducing commit unknown") | Out-Null
$subject = (git log -1 --format=%s)
Check "inline -m keeps double quotes and non-ASCII intact" ($LASTEXITCODE -eq 0 -and $subject -eq ('fix(io): handle "quoted" input and ' + [char]0xfc + 'ber files')) $subject

# failure paths: exit codes are visible to PowerShell and stderr text is captured without throwing
Set-Content -Path "bad.txt" -Value "x"; git add bad.txt
$before = git rev-list --count HEAD
$out = & $py $cp commit -m "Added things." 2>&1 | Out-String
Check "lint rejection: LASTEXITCODE=1, nothing committed" ($LASTEXITCODE -eq 1 -and (git rev-list --count HEAD) -eq $before) $out
$out = & $py $cp commit -m "docs: ok" -- --no-verify 2>&1 | Out-String
Check "refused git option: LASTEXITCODE=2, message captured" ($LASTEXITCODE -eq 2 -and $out -match "refusing") $out
git reset -q

# automatic-checkpoint behaviour: nothing staged, hygiene guard
$out = & $py $cp commit -m "docs: nothing at all to record" 2>&1 | Out-String
Check "nothing staged: exit 1 with a clear message" ($LASTEXITCODE -eq 1 -and $out -match "nothing is staged") $out
$out = & $py $cp commit -m "docs: nothing at all to record" --if-changes 2>&1 | Out-String
Check "nothing staged + --if-changes: exit 0" ($LASTEXITCODE -eq 0 -and $out -match "no checkpoint needed") $out
New-Item -ItemType Directory node_modules/pkg -Force | Out-Null; Set-Content node_modules/pkg/index.js "x"; Set-Content .env "DB=postgres://u:pw@h/db"
git add -f node_modules .env
$before = git rev-list --count HEAD
$out = & $py $cp commit -m "chore(app): add dependencies and env" 2>&1 | Out-String
Check "hygiene guard refuses node_modules and .env (exit 1, nothing committed)" ($LASTEXITCODE -eq 1 -and $out -match "hygiene" -and (git rev-list --count HEAD) -eq $before) $out
git reset -q; Remove-Item -Recurse -Force node_modules, .env

# secrets scan with a real gitleaks, when one is supplied
if ($env:GITLEAKS_TEST_BIN -and (Test-Path $env:GITLEAKS_TEST_BIN)) {
    $env:GITLEAKS_BIN = $env:GITLEAKS_TEST_BIN
    $rnd = [Random]::new(7); $chars = [char[]](48..57 + 65..90 + 97..122)
    $token = "ghp_" + (-join (1..36 | ForEach-Object { $chars[$rnd.Next($chars.Length)] }))
    Set-Content -Path "cfg.py" -Value "token = `"$token`""; git add cfg.py
    $out = & $py $cp secrets 2>&1 | Out-String
    Check "secrets: leak found (exit 1), value never echoed" ($LASTEXITCODE -eq 1 -and $out -match "github-pat" -and $out -notmatch [regex]::Escape($token)) $out
    git reset -q cfg.py; Remove-Item cfg.py
    $env:GITLEAKS_BIN = Join-Path $base "no-such-gitleaks"
}

# release-check and agent-rules from PowerShell
Set-Content -Path CMakeLists.txt -Value "project(demo VERSION 1.0.0)"; git add CMakeLists.txt
& $py $cp commit -m "chore(build): add the cmake project`n`nWhy: version source.`nTested." | Out-Null
$rc = & $py $cp release-check 1.1.0 --json | ConvertFrom-Json
Check "release-check --json -> objects" ($rc.ok -eq $true -and $rc.checks.Count -gt 3)
$rules = & $py $cp agent-rules | Out-String
Check "agent-rules block quotes the path containing spaces" ($rules.Contains('"' + $skill.Replace('\', '/') + '/scripts/checkpoint.py"') -and $rules -match '(python3|python|py -3) "')

$failed = @($results | Where-Object { -not $_.Ok })
Write-Host ("`n{0} checks, {1} passed, {2} failed" -f $results.Count, ($results.Count - $failed.Count), $failed.Count)
Set-Location ([IO.Path]::GetTempPath()); Remove-Item -Recurse -Force $base -ErrorAction SilentlyContinue
exit $failed.Count
