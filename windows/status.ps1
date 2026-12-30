param([string]$LmStudioHome)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
$cliArgs = @('run', 'python', 'lmstudio_backend.py', 'status')
if ($LmStudioHome) { $cliArgs += @('--lmstudio-home', $LmStudioHome) }
uv @cliArgs
exit $LASTEXITCODE