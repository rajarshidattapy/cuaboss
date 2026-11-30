[CmdletBinding()]
param(
    [switch]$SkipInstall
)

$ErrorActionPreference = "Stop"
$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))

function Remove-ReleaseDirectory {
    param([Parameter(Mandatory)][string]$Name)

    $target = [IO.Path]::GetFullPath((Join-Path $repoRoot $Name))
    $prefix = $repoRoot.TrimEnd([IO.Path]::DirectorySeparatorChar) + [IO.Path]::DirectorySeparatorChar
    if (-not $target.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to remove a path outside the repository: $target"
    }
    if (Test-Path -LiteralPath $target) {
        Remove-Item -Recurse -Force -LiteralPath $target
    }
}

Push-Location $repoRoot
try {
    if (-not $SkipInstall) {
        python -m pip install --upgrade -e ".[dev,release]"
        if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }
    }

    python -m pytest -q
    if ($LASTEXITCODE -ne 0) { throw "Tests failed." }

    Remove-ReleaseDirectory -Name "build"
    Remove-ReleaseDirectory -Name "dist"

    python -m build
    if ($LASTEXITCODE -ne 0) { throw "Package build failed." }

    $artifacts = @(Get-ChildItem -LiteralPath (Join-Path $repoRoot "dist") -File | ForEach-Object FullName)
    if ($artifacts.Count -ne 2) {
        throw "Expected one wheel and one source distribution; found $($artifacts.Count)."
    }

    python -m twine check @artifacts
    if ($LASTEXITCODE -ne 0) { throw "Distribution metadata check failed." }

    Write-Host ""
    Write-Host "Release artifacts are ready:" -ForegroundColor Green
    $artifacts | ForEach-Object { Write-Host "  $_" }
}
finally {
    Pop-Location
}
