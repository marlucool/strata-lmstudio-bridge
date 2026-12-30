param([Parameter(Mandatory=$true)][string]$SourcePath, [Parameter(Mandatory=$true)][string]$OutputPath)
$ErrorActionPreference = 'Stop'
$source = (Resolve-Path -LiteralPath $SourcePath).Path
$output = [System.IO.Path]::GetFullPath($OutputPath)
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $output) | Out-Null
if (Test-Path -LiteralPath $output) { Remove-Item -LiteralPath $output -Force }
Add-Type -Path $source -OutputAssembly $output -OutputType ConsoleApplication
if (-not (Test-Path -LiteralPath $output) -or (Get-Item -LiteralPath $output).Length -lt 4096) { throw "Launcher compilation failed." }
Write-Host "Built $output"