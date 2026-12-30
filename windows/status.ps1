param([string]$LmStudioHome, [string]$LmsExe)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
$cliArgs = @('run', 'python', 'lmstudio_backend.py', 'status')
if ($LmStudioHome) { $cliArgs += @('--lmstudio-home', $LmStudioHome) }
if ($LmsExe) { $cliArgs += @('--lms', $LmsExe) }
uv @cliArgs
exit $LASTEXITCODE