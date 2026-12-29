param(
    [Parameter(Mandatory)][string]$TargetDirectory,
    [string]$Python = (Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe')
)

$ErrorActionPreference = 'Stop'
$Manifest = Join-Path $PSScriptRoot '..\Cargo.toml'
$PreviousPython = $env:PYO3_PYTHON
$PreviousExtension = $env:PYO3_BUILD_EXTENSION_MODULE
try {
    $env:PYO3_PYTHON = (Resolve-Path -LiteralPath $Python).Path
    $env:PYO3_BUILD_EXTENSION_MODULE = '1'
    & cargo build --manifest-path $Manifest --locked --release --target-dir $TargetDirectory -p peach-media -p peach-python
    if ($LASTEXITCODE -ne 0) { throw 'Native media build failed.' }
} finally {
    $env:PYO3_PYTHON = $PreviousPython
    $env:PYO3_BUILD_EXTENSION_MODULE = $PreviousExtension
}

$Release = Join-Path $TargetDirectory 'release'
foreach ($File in @('peach-media.exe', '_peach_native.dll')) {
    if (-not (Test-Path -LiteralPath (Join-Path $Release $File) -PathType Leaf)) {
        throw "Native media binary is missing: $File"
    }
}

# Only collect published licenses from the dependency tree Cargo resolved for this build.
$Platform = (& rustc -vV | Select-String '^host: (.+)$').Matches.Groups[1].Value
if (-not $Platform) { throw 'Rust host target unavailable.' }
$Metadata = & cargo metadata --manifest-path $Manifest --locked --offline --format-version 1 --filter-platform $Platform
if ($LASTEXITCODE -ne 0) { throw 'Cannot read locked crate metadata.' }
$Packages = ($Metadata | ConvertFrom-Json).packages | Where-Object source | Sort-Object name,version
if (-not $Packages) { throw 'Native dependency list is empty.' }
$Notices = foreach ($Package in $Packages) {
    $Directory = Split-Path -Parent $Package.manifest_path
    $Files = Get-ChildItem -LiteralPath $Directory -File | Where-Object Name -Match '^(LICENSE|NOTICE|COPYING|COPYRIGHT)' | Sort-Object Name
    # These packages omit their workspace notices from the crate. A version change requires review.
    if ($Package.name -in @('enough', 'libwebp-sys')) {
        $Notice = Join-Path $PSScriptRoot "../native/picture/notices/$($Package.name)-$($Package.version).txt"
        $Files = @(Get-Item -LiteralPath $Notice)
        if ($Package.name -eq 'libwebp-sys') {
            $Files += Get-Item -LiteralPath (Join-Path $Directory 'vendor/COPYING')
            $Files += Get-Item -LiteralPath (Join-Path $Directory 'vendor/PATENTS')
        }
    }
    if (-not $Files) { throw "License missing for $($Package.name)." }
    "$($Package.name) $($Package.version) ($($Package.license))"
    "https://crates.io/crates/$($Package.name)/$($Package.version)"
    foreach ($File in $Files) {
        $File.Name
        Get-Content -LiteralPath $File.FullName -Encoding utf8 -Raw
    }
}
Set-Content -LiteralPath (Join-Path $Release 'THIRD_PARTY_NATIVE.txt') -Encoding utf8 -Value $Notices
