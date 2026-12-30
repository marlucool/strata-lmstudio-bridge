param([string]$LmStudioHome, [string]$StrataExe, [string]$LmsExe, [switch]$NoSelect)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
if ($StrataExe) { $env:STRATA_EXE = $StrataExe }
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { throw "uv is required. Install it with: winget install --id astral-sh.uv -e" }
uv sync
if ($LASTEXITCODE -ne 0) { throw "uv sync failed with exit code $LASTEXITCODE" }
$cliArgs = @('run', 'python', 'lmstudio_backend.py', 'install', '--select')
if ($NoSelect) { $cliArgs = @('run', 'python', 'lmstudio_backend.py', 'install') }
if ($LmStudioHome) { $cliArgs += @('--lmstudio-home', $LmStudioHome) }
if ($LmsExe) { $cliArgs += @('--lms', $LmsExe) }
uv @cliArgs
if ($LASTEXITCODE -ne 0) { throw "Strata Bridge installation failed with exit code $LASTEXITCODE" }
Write-Host "Installed. Restart LM Studio and Bionic, then choose a Strata model under Local models."