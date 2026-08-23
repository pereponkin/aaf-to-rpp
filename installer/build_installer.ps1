[CmdletBinding()]
param(
    [string]$Version = '0.6.0'
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$scriptPath = Join-Path $PSScriptRoot 'AAFToRPP.iss'
$compilerCandidates = @(
    (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
    (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe'),
    (Join-Path $env:ProgramFiles 'Inno Setup 7\ISCC.exe'),
    (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 7\ISCC.exe')
)
$uninstallRoots = @(
    'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall',
    'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall',
    'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall'
)
foreach ($root in $uninstallRoots) {
    foreach ($key in @(Get-ChildItem -LiteralPath $root -ErrorAction SilentlyContinue)) {
        $item = Get-ItemProperty -LiteralPath $key.PSPath -ErrorAction SilentlyContinue
        if ($item.DisplayName -like 'Inno Setup*' -and $item.InstallLocation) {
            $compilerCandidates += Join-Path $item.InstallLocation 'ISCC.exe'
        }
    }
}
$compiler = $compilerCandidates |
    Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } |
    Select-Object -First 1

if (-not $compiler) {
    throw 'Inno Setup 6 or 7 was not found. Install it from https://jrsoftware.org/isdl.php.'
}

$requiredFiles = @(
    'aaf_reader.py',
    'aaf_to_rpp.py',
    'aaf_to_rpp_lib.py',
    'media_resolver.py',
    'rpp_writer.py',
    'timeline_normalizer.py',
    'LICENSE',
    'THIRD_PARTY_NOTICES.md',
    'reaper\AAF to RPP - Convert AAF to standalone project.lua'
)
foreach ($relativePath in $requiredFiles) {
    $path = Join-Path $projectRoot $relativePath
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Required installer payload is missing: $path"
    }
}

& $compiler "/DMyAppVersion=$Version" $scriptPath
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup failed with exit code $LASTEXITCODE."
}

$output = Join-Path $projectRoot 'dist\AAF-to-RPP-Setup-Windows-x64.exe'
if (-not (Test-Path -LiteralPath $output -PathType Leaf)) {
    throw "Installer output was not created: $output"
}
Get-Item -LiteralPath $output | Select-Object FullName, Length, LastWriteTime
