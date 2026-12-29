param(
    [Parameter(Mandatory)][string]$TargetDirectory,
    [string]$Python = (Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe')
)

$ErrorActionPreference = 'Stop'
& $Python -X utf8 (Join-Path $PSScriptRoot 'build_native_media.py') --target-directory $TargetDirectory
if ($LASTEXITCODE -ne 0) { throw 'Native media build failed.' }
