#Requires -Version 7.2
<#
.SYNOPSIS
从实际编译的 Rust 目标收集 Windows 试用包和第三方许可。
#>
[CmdletBinding()]
param(
    [string]$OutputDirectory = (Join-Path $PSScriptRoot '../build/native-portable'),
    [string]$TargetDirectory = (Join-Path $PSScriptRoot '../target')
)
$ErrorActionPreference = 'Stop'
if (-not $IsWindows) { throw '本入口只打包 Windows 目标。' }
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$output = [IO.Path]::GetFullPath($OutputDirectory)
$target = [IO.Path]::GetFullPath($TargetDirectory)
$utf8 = [Text.UTF8Encoding]::new($false)
$files = [ordered]@{}
$licenses = [Collections.Generic.SortedDictionary[string,string]]::new([StringComparer]::Ordinal)
$programs = @('peach','peach-tray')
$temp = $null

function Add-PortableText([string]$Name, [string]$Text) {
    $entry = $archive.CreateEntry($Name)
    $entry.LastWriteTime = $stamp
    $writer = [IO.StreamWriter]::new($entry.Open(), $utf8)
    try { $writer.Write($Text) } finally { $writer.Dispose() }
}

Push-Location -LiteralPath $root
try {
    $platform = (& rustc -vV | Select-String '^host: (.+)$').Matches.Groups[1].Value
    if ($LASTEXITCODE -or $platform -notmatch '-windows-') { throw '未识别 Windows Rust 主机。' }
    $revision = git rev-parse HEAD
    if ($LASTEXITCODE) { throw '未取得提交号。' }
    $modified = git status --porcelain --untracked-files=normal
    if ($modified) { $revision = "$revision-local" }
    $stamp = [DateTimeOffset]::FromUnixTimeSeconds([long](git show -s --format=%ct HEAD))
    $packages = cargo tree --locked --target $platform --edges normal,build -p peach-retire -p peach-tray --prefix none --format '{p}|{l}'
    if ($LASTEXITCODE) { throw '未取得运行和构建依赖。' }
    $declarations = @{}
    foreach ($package in $packages) {
        if ($package -match '^(?:pyo3\S*|peach-python|python\S*) v') { throw '独立入口依赖了 Python。' }
        if ($package -match '^([A-Za-z0-9_-]+) v(\S+)(?: \(proc-macro\))?\|(.+?)(?: \(\*\))?$') {
            $declarations["$($Matches[1]) $($Matches[2])"] = $Matches[3]
        }
    }
    $messages = cargo build --release --locked --target-dir $target -p peach-retire -p peach-tray --message-format json-render-diagnostics
    if ($LASTEXITCODE) { throw '独立应用构建失败。' }
    foreach ($line in $messages) {
        $artifact = $line | ConvertFrom-Json -AsHashtable
        if ($artifact.reason -ne 'compiler-artifact') { continue }
        if ($artifact.executable -and $programs -contains $artifact.target.name) {
            $files["$($artifact.target.name).exe"] = $artifact.executable
        }
        if ($artifact.package_id -notmatch '^registry\+.+#([^@]+)@(.+)$') { continue }
        $name = $Matches[1]
        $version = $Matches[2]
        $key = "$name $version"
        if ($licenses.ContainsKey($key)) { continue }
        $source = Split-Path -Parent $artifact.manifest_path
        $notice = @(Get-ChildItem -LiteralPath $source -File | Where-Object Name -Match '^(LICENSE|NOTICE|COPYING|COPYRIGHT)' | Sort-Object Name)
        if (-not $notice -or -not $declarations.ContainsKey($key)) { throw "请核对 $key 的许可。" }
        $lines = @("$key ($($declarations[$key]))","https://crates.io/crates/$name/$version")
        foreach ($file in $notice) { $lines += @($file.Name,[IO.File]::ReadAllText($file.FullName)) }
        $licenses[$key] = $lines -join [Environment]::NewLine
    }
    foreach ($program in $programs) {
        if (-not $files["$program.exe"]) { throw "缺少应用程序 $program。" }
    }
    if (-not $licenses.Count) { throw '依赖许可清单为空。' }
    foreach ($name in @('LICENSE','THIRD_PARTY_NOTICES.md','THIRD_PARTY_NOTICES.zh-CN.md')) {
        $files[$name] = Join-Path $root $name
    }
    [IO.Directory]::CreateDirectory($output) | Out-Null
    $temp = Join-Path $output ([IO.Path]::GetRandomFileName())
    $archive = [IO.Compression.ZipFile]::Open($temp, [IO.Compression.ZipArchiveMode]::Create)
    try {
        foreach ($file in $files.GetEnumerator()) {
            $entry = $archive.CreateEntry($file.Key)
            $entry.LastWriteTime = $stamp
            $sourceStream = [IO.File]::OpenRead($file.Value)
            try {
                $compressed = $entry.Open()
                try { $sourceStream.CopyTo($compressed) } finally { $compressed.Dispose() }
            } finally { $sourceStream.Dispose() }
        }
        Add-PortableText 'THIRD_PARTY_NATIVE.txt' ($licenses.Values -join [Environment]::NewLine)
        Add-PortableText 'README.txt' @"
Peach · Windows Rust 试用版
$platform
$revision

将所有文件解压到同一个目录，双击 peach-tray.exe。右键单击托盘图标可打开馆藏、任务中心或退出。
试用数据保存在 %LOCALAPPDATA%\Peach Native\peach-data。关闭后重新打开会继续使用该目录。
本包未签名。请用测试副本体验本机导入、搜索和浏览器直放。请勿替换已安装的 Peach 或连接正式账本。

Peach for Windows · Rust preview
Extract all files together and launch peach-tray.exe. Right-click the tray icon to open the library, view tasks or quit.
The preview keeps its own library in %LOCALAPPDATA%\Peach Native\peach-data.
This unsigned preview supports local imports, search and direct playback. Use sample files and keep your installed app and production data separate.
"@
    } finally { $archive.Dispose() }
    $hash = (Get-FileHash -LiteralPath $temp -Algorithm SHA256).Hash.ToLowerInvariant()
    $filename = "Peach-Rust-$platform-$($hash.Substring(0,12)).zip"
    $destination = Join-Path $output $filename
    if (Test-Path -LiteralPath $destination) {
        if ((Get-FileHash -LiteralPath $destination).Hash -ne $hash) { throw '输出目录已有同名的不同文件。' }
    } else { [IO.File]::Move($temp,$destination) }
    [IO.File]::WriteAllText("$destination.sha256","$hash  $filename" + [Environment]::NewLine,$utf8)
    Write-Output $destination
} finally {
    if ($temp -and [IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
    Pop-Location
}
