[CmdletBinding()]
param(
    [switch]$Watch
)

$ErrorActionPreference = "Stop"
if (-not (Get-Command gh -ErrorAction SilentlyContinue)) {
    throw "GitHub CLI is required. Install it with: winget install GitHub.cli"
}

gh auth status
if ($LASTEXITCODE -ne 0) { throw "GitHub CLI is not authenticated. Run: gh auth login" }

$previousRun = gh run list --workflow testpypi.yml --repo "rajarshidattapy/cuaboss" --limit 1 --json databaseId --jq '.[0].databaseId'
if ($LASTEXITCODE -ne 0) { throw "Could not inspect existing TestPyPI workflow runs." }
$previousRun = if ($previousRun) { $previousRun.Trim() } else { "" }
gh workflow run testpypi.yml --repo "rajarshidattapy/cuaboss"
if ($LASTEXITCODE -ne 0) { throw "Could not start the TestPyPI workflow." }

Write-Host "TestPyPI publishing workflow started." -ForegroundColor Green
if ($Watch) {
    $runId = $null
    for ($attempt = 0; $attempt -lt 15; $attempt++) {
        Start-Sleep -Seconds 2
        $candidate = gh run list --workflow testpypi.yml --repo "rajarshidattapy/cuaboss" --limit 1 --json databaseId --jq '.[0].databaseId'
        $candidate = if ($candidate) { $candidate.Trim() } else { "" }
        if ($candidate -and $candidate -ne $previousRun) {
            $runId = $candidate
            break
        }
    }
    if (-not $runId) { throw "The new workflow run did not appear within 30 seconds." }
    gh run watch $runId --repo "rajarshidattapy/cuaboss" --exit-status
    if ($LASTEXITCODE -ne 0) { throw "The TestPyPI workflow failed." }
}
