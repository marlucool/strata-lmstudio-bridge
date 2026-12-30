param([string]$LmStudioHome)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
$cliArgs = @('run', 'python', 'lmstudio_backend.py', 'uninstall')
if ($LmStudioHome) { $cliArgs += @('--lmstudio-home', $LmStudioHome) }
uv @cliArgs
if ($LASTEXITCODE -ne 0) { throw "Uninstall failed with exit code $LASTEXITCODE" }