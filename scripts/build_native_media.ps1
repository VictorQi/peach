param([Parameter(Mandatory)][string]$TargetDirectory)

$ErrorActionPreference = 'Stop'
$Manifest = Join-Path $PSScriptRoot '..\Cargo.toml'
& cargo build --manifest-path $Manifest --locked --release --target-dir $TargetDirectory -p peach-media
if ($LASTEXITCODE -ne 0) { throw 'Native media worker build failed.' }

$Release = Join-Path $TargetDirectory 'release'
if (-not (Test-Path -LiteralPath (Join-Path $Release 'peach-media.exe') -PathType Leaf)) {
    throw 'Native media worker is missing.'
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
    if (-not $Files) { throw "License missing for $($Package.name)." }
    "$($Package.name) $($Package.version) ($($Package.license))"
    "https://crates.io/crates/$($Package.name)/$($Package.version)"
    foreach ($File in $Files) {
        $File.Name
        Get-Content -LiteralPath $File.FullName -Encoding utf8 -Raw
    }
}
Set-Content -LiteralPath (Join-Path $Release 'THIRD_PARTY_NATIVE.txt') -Encoding utf8 -Value $Notices
