[CmdletBinding()]
param(
    [string]$Version,
    [switch]$Publish
)

$ErrorActionPreference = "Stop"
$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$pyprojectPath = Join-Path $repoRoot "pyproject.toml"
$initPath = Join-Path $repoRoot "cuaboss\__init__.py"

$pyproject = Get-Content -Raw -LiteralPath $pyprojectPath
$init = Get-Content -Raw -LiteralPath $initPath
$projectMatch = [regex]::Match($pyproject, '(?m)^version\s*=\s*"([^"]+)"')
$initMatch = [regex]::Match($init, '(?m)^__version__\s*=\s*"([^"]+)"')

if (-not $projectMatch.Success -or -not $initMatch.Success) {
    throw "Could not read both package versions."
}

$projectVersion = $projectMatch.Groups[1].Value
$runtimeVersion = $initMatch.Groups[1].Value
if ($projectVersion -ne $runtimeVersion) {
    throw "Version mismatch: pyproject.toml=$projectVersion, cuaboss/__init__.py=$runtimeVersion"
}
if (-not $Version) {
    $Version = $projectVersion
}
if ($Version -notmatch '^\d+\.\d+\.\d+([a-zA-Z0-9.-]+)?$') {
    throw "Invalid release version: $Version"
}
if ($Version -ne $projectVersion) {
    throw "Requested version $Version does not match the package version $projectVersion."
}

Push-Location $repoRoot
try {
    $dirty = git status --porcelain
    if ($LASTEXITCODE -ne 0) { throw "Could not inspect the Git worktree." }
    if ($dirty) { throw "Commit or stash all changes before creating a release." }

    $tag = "v$Version"
    git rev-parse --verify --quiet "refs/tags/$tag" | Out-Null
    if ($LASTEXITCODE -eq 0) { throw "Tag $tag already exists locally." }

    & (Join-Path $PSScriptRoot "build.ps1")

    if (-not $Publish) {
        Write-Host ""
        Write-Host "Validation complete. No release was created." -ForegroundColor Green
        Write-Host "Publish with:"
        Write-Host "  .\scripts\release.ps1 -Version $Version -Publish" -ForegroundColor Cyan
        return
    }

    if (-not (Get-Command gh -ErrorAction SilentlyContinue)) {
        throw "GitHub CLI is required for -Publish. Install it with: winget install GitHub.cli"
    }
    gh auth status
    if ($LASTEXITCODE -ne 0) { throw "GitHub CLI is not authenticated. Run: gh auth login" }

    $commit = (git rev-parse HEAD).Trim()
    gh release create $tag --repo "rajarshidattapy/cuaboss" --target $commit --title "cuaboss $Version" --generate-notes
    if ($LASTEXITCODE -ne 0) { throw "GitHub release creation failed." }

    Write-Host ""
    Write-Host "GitHub release $tag created. The PyPI workflow is now running." -ForegroundColor Green
}
finally {
    Pop-Location
}
