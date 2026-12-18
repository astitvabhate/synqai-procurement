# Load .env into the current PowerShell session.
#
#   . .\scripts\env.ps1            # note the leading dot and space
#
# Prints variable names only, never values.
param([string]$Path = ".env")

if (-not (Test-Path $Path)) { throw "$Path not found (copy .env.example to .env and fill it in)" }

$loaded = @()
foreach ($line in Get-Content $Path) {
    if ($line -match '^\s*#' -or $line -notmatch '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$') { continue }
    $name = $Matches[1]
    $value = $Matches[2].Trim().Trim('"').Trim("'")
    Set-Item -Path "env:$name" -Value $value
    $loaded += $name
}
Write-Host "loaded from ${Path}: $($loaded -join ', ')"
