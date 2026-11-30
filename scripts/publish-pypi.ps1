[CmdletBinding()]
param(
    [switch]$Publish
)

$ErrorActionPreference = "Stop"
$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))

if (-not $Publish) {
    Write-Host "This command validates and uploads to production PyPI only with -Publish." -ForegroundColor Yellow
    Write-Host "Run: .\scripts\publish-pypi.ps1 -Publish"
    exit 0
}

$token = $env:PYPI_TOKEN
if (-not $token) {
    $secureToken = Read-Host "Paste PyPI API token" -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureToken)
    try {
        $token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    }
    finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
}
if (-not $token.StartsWith("pypi-")) {
    throw "PYPI_TOKEN does not look like a PyPI API token. It should start with 'pypi-'."
}

Push-Location $repoRoot
try {
    & (Join-Path $PSScriptRoot "build.ps1")
    if ($LASTEXITCODE -ne 0) { throw "Release build failed." }

    $oldTwineUsername = $env:TWINE_USERNAME
    $oldTwinePassword = $env:TWINE_PASSWORD
    try {
        # Twine reads these process-only variables. The token is never written to disk
        # or passed as a command-line argument.
        $env:TWINE_USERNAME = "__token__"
        $env:TWINE_PASSWORD = $token
        python -m twine upload dist/*
        if ($LASTEXITCODE -ne 0) { throw "PyPI upload failed." }
    }
    finally {
        $env:TWINE_USERNAME = $oldTwineUsername
        $env:TWINE_PASSWORD = $oldTwinePassword
        $token = $null
    }

    Write-Host ""
    Write-Host "Published successfully: https://pypi.org/project/cuaboss/" -ForegroundColor Green
}
finally {
    Pop-Location
}
