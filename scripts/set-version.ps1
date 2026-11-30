[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [string]$Version
)

$ErrorActionPreference = "Stop"
if ($Version -notmatch '^\d+\.\d+\.\d+([a-zA-Z0-9.-]+)?$') {
    throw "Invalid release version: $Version"
}

$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$pyprojectPath = Join-Path $repoRoot "pyproject.toml"
$initPath = Join-Path $repoRoot "cuaboss\__init__.py"
$utf8WithoutBom = New-Object System.Text.UTF8Encoding($false)

$pyproject = [IO.File]::ReadAllText($pyprojectPath)
$init = [IO.File]::ReadAllText($initPath)
$projectPattern = New-Object regex '(?m)^version\s*=\s*"[^"]+"'
$initPattern = New-Object regex '(?m)^__version__\s*=\s*"[^"]+"'

if (-not $projectPattern.IsMatch($pyproject) -or -not $initPattern.IsMatch($init)) {
    throw "Could not find both package version declarations."
}

$pyproject = $projectPattern.Replace($pyproject, "version = `"$Version`"", 1)
$init = $initPattern.Replace($init, "__version__ = `"$Version`"", 1)
[IO.File]::WriteAllText($pyprojectPath, $pyproject, $utf8WithoutBom)
[IO.File]::WriteAllText($initPath, $init, $utf8WithoutBom)

Write-Host "Updated package version to $Version in:" -ForegroundColor Green
Write-Host "  pyproject.toml"
Write-Host "  cuaboss/__init__.py"
Write-Host "Run .\scripts\build.ps1 before committing the release."
