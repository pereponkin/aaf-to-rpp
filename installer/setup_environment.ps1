[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('Detect', 'Configure', 'Register', 'Unregister')]
    [string]$Mode,

    [string]$AppDir = '',
    [string]$ReaperResource = '',
    [string]$PythonExe = '',
    [string]$ResultPath = '',
    [string]$LogPath = ''
)

$ErrorActionPreference = 'Stop'
$ActionId = 'RS5734cc74400a75906e1398bdb0a5295e7fa842ae'
$ActionFileName = 'AAF to RPP - Convert AAF to standalone project.lua'
$SupportedMinMinor = 8
$SupportedMaxMinor = 12
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Write-Log {
    param([string]$Message)

    if (-not $LogPath) {
        return
    }
    $parent = Split-Path -Parent $LogPath
    if ($parent) {
        [System.IO.Directory]::CreateDirectory($parent) | Out-Null
    }
    [System.IO.File]::AppendAllText(
        $LogPath,
        ('{0:u} {1}{2}' -f (Get-Date), $Message, [Environment]::NewLine),
        $Utf8NoBom
    )
}

function Write-Result {
    param([hashtable]$Values)

    if (-not $ResultPath) {
        return
    }
    $lines = foreach ($key in $Values.Keys) {
        $value = [string]$Values[$key]
        '{0}={1}' -f $key, ($value -replace '[\r\n]+', ' ')
    }
    [System.IO.File]::WriteAllLines($ResultPath, $lines, $Utf8NoBom)
}

function Invoke-LoggedCommand {
    param(
        [string]$Executable,
        [string[]]$Arguments
    )

    $output = @(& $Executable @Arguments 2>&1)
    $exitCode = $LASTEXITCODE
    foreach ($line in $output) {
        Write-Log ([string]$line)
    }
    return $exitCode
}

function Test-PythonExecutable {
    param(
        [string]$Executable,
        [string[]]$PrefixArguments = @()
    )

    try {
        Write-Log "Probing Python candidate: $Executable $($PrefixArguments -join ' ')"
        $arguments = @($PrefixArguments) + @(
            '-c',
            'import sys; print(sys.executable); print(chr(46).join(map(str,sys.version_info[:3])))'
        )
        $output = @(& $Executable @arguments 2>$null)
        if ($LASTEXITCODE -ne 0 -or $output.Count -lt 2) {
            Write-Log "Python probe returned exit=$LASTEXITCODE lines=$($output.Count)."
            return $null
        }
        $version = [Version](([string]$output[-1]).Trim())
        if ($version.Major -ne 3 -or
            $version.Minor -lt $SupportedMinMinor -or
            $version.Minor -gt $SupportedMaxMinor) {
            Write-Log "Python $version is outside the supported range."
            return $null
        }
        $resolved = ([string]$output[-2]).Trim()
        if (-not (Test-Path -LiteralPath $resolved -PathType Leaf)) {
            Write-Log "Python reported a missing executable: $resolved"
            return $null
        }
        [PSCustomObject]@{
            Path = [System.IO.Path]::GetFullPath($resolved)
            Version = $version
        }
    }
    catch {
        Write-Log ("Python probe failed: " + $_.Exception.Message)
        return $null
    }
}

function Find-CompatiblePython {
    $found = @{}

    $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($launcher) {
        foreach ($minor in $SupportedMaxMinor..$SupportedMinMinor) {
            $candidate = Test-PythonExecutable $launcher.Source @("-3.$minor")
            if ($candidate) {
                $found[$candidate.Path.ToLowerInvariant()] = $candidate
            }
        }
    }

    $registryRoots = @(
        'HKCU:\Software\Python\PythonCore',
        'HKLM:\Software\Python\PythonCore',
        'HKLM:\Software\WOW6432Node\Python\PythonCore'
    )
    foreach ($root in $registryRoots) {
        foreach ($versionKey in @(Get-ChildItem -LiteralPath $root -ErrorAction SilentlyContinue)) {
            $installKey = Join-Path $versionKey.PSPath 'InstallPath'
            if (-not (Test-Path -LiteralPath $installKey)) {
                continue
            }
            $key = Get-Item -LiteralPath $installKey
            $path = [string]$key.GetValue('ExecutablePath', '')
            if (-not $path) {
                $base = [string]$key.GetValue('', '')
                if ($base) {
                    $path = Join-Path $base 'python.exe'
                }
            }
            if ($path) {
                $candidate = Test-PythonExecutable $path
                if ($candidate) {
                    $found[$candidate.Path.ToLowerInvariant()] = $candidate
                }
            }
        }
    }

    $pythonCommand = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($pythonCommand) {
        $candidate = Test-PythonExecutable $pythonCommand.Source
        if ($candidate) {
            $found[$candidate.Path.ToLowerInvariant()] = $candidate
        }
    }

    $localPrograms = [Environment]::GetFolderPath('LocalApplicationData')
    $programFiles = [Environment]::GetFolderPath('ProgramFiles')
    foreach ($minor in $SupportedMaxMinor..$SupportedMinMinor) {
        $paths = @(
            (Join-Path $localPrograms "Programs\Python\Python3$minor\python.exe"),
            (Join-Path $programFiles "Python3$minor\python.exe")
        )
        foreach ($path in $paths) {
            if (Test-Path -LiteralPath $path -PathType Leaf) {
                $candidate = Test-PythonExecutable $path
                if ($candidate) {
                    $found[$candidate.Path.ToLowerInvariant()] = $candidate
                }
            }
        }
    }

    $found.Values |
        Sort-Object @{ Expression = { $_.Version.Minor }; Descending = $true }, Path |
        Select-Object -First 1
}

function Get-Pyaaf2Version {
    param([string]$Executable)

    try {
        $output = @(& $Executable -c 'import aaf2; print(aaf2.__version__)' 2>$null)
        if ($LASTEXITCODE -eq 0 -and $output.Count -gt 0) {
            return ([string]$output[-1]).Trim()
        }
    }
    catch {
    }
    return ''
}

function Get-ReaperState {
    $resourceExists = $false
    if ($ReaperResource) {
        $resourceExists = Test-Path -LiteralPath (Join-Path $ReaperResource 'reaper.ini')
    }
    [PSCustomObject]@{
        ResourceExists = $resourceExists
        Running = [bool](Get-Process reaper -ErrorAction SilentlyContinue)
    }
}

function Assert-SupportedPython {
    param([string]$Executable)

    if (-not $Executable) {
        throw 'Python executable was not provided.'
    }
    $candidate = Test-PythonExecutable $Executable
    if (-not $candidate) {
        throw 'Python must be version 3.8 through 3.12.'
    }
    return $candidate
}

function Configure-Runtime {
    if (-not $AppDir) {
        throw 'AppDir is required.'
    }
    $candidate = Assert-SupportedPython $PythonExe
    $appFullPath = [System.IO.Path]::GetFullPath($AppDir).TrimEnd('\')
    $venvDir = Join-Path $appFullPath '.venv'
    $venvFullPath = [System.IO.Path]::GetFullPath($venvDir)
    if (-not $venvFullPath.StartsWith($appFullPath + '\', [StringComparison]::OrdinalIgnoreCase) -or
        [System.IO.Path]::GetFileName($venvFullPath) -ne '.venv') {
        throw 'Refusing to create the virtual environment outside AppDir.'
    }

    Write-Log "Creating virtual environment with $($candidate.Path)."
    $exitCode = Invoke-LoggedCommand $candidate.Path @('-m', 'venv', '--clear', $venvFullPath)
    if ($exitCode -ne 0) {
        throw "venv creation failed with exit code $exitCode."
    }

    $venvPython = Join-Path $venvFullPath 'Scripts\python.exe'
    Write-Log 'Installing pyaaf2 1.7.1 from PyPI.'
    $exitCode = Invoke-LoggedCommand $venvPython @(
        '-m', 'pip', 'install', '--disable-pip-version-check', 'pyaaf2==1.7.1'
    )
    if ($exitCode -ne 0) {
        throw "pyaaf2 installation failed with exit code $exitCode."
    }

    $exitCode = Invoke-LoggedCommand $venvPython @(
        '-W', 'ignore::DeprecationWarning', '-c', 'import aaf2,aifc'
    )
    if ($exitCode -ne 0 -or (Get-Pyaaf2Version $venvPython) -ne '1.7.1') {
        throw 'Runtime import check failed.'
    }
    $sourceFiles = @(
        'aaf_reader.py',
        'aaf_to_rpp.py',
        'aaf_to_rpp_lib.py',
        'media_resolver.py',
        'rpp_writer.py',
        'timeline_normalizer.py'
    ) | ForEach-Object { Join-Path $AppDir $_ }
    $exitCode = Invoke-LoggedCommand $venvPython (@('-m', 'py_compile') + $sourceFiles)
    if ($exitCode -ne 0) {
        throw 'Converter syntax check failed.'
    }

    $runtimeIni = @(
        '[python]',
        "executable=$venvPython",
        "version=$($candidate.Version)",
        'pyaaf2=1.7.1'
    )
    [System.IO.File]::WriteAllLines(
        (Join-Path $AppDir 'runtime.ini'),
        $runtimeIni,
        $Utf8NoBom
    )
    Write-Log 'Runtime configured successfully.'
    Write-Result @{
        status = 'ok'
        python_exe = $candidate.Path
        python_version = [string]$candidate.Version
        runtime_python = $venvPython
        pyaaf2 = '1.7.1'
    }
}

function Get-ReaperKbText {
    param([string]$Path)

    if (-not (Test-Path -LiteralPath $Path)) {
        return [PSCustomObject]@{
            Text = ''
            Encoding = $Utf8NoBom
        }
    }
    $bytes = [System.IO.File]::ReadAllBytes($Path)
    $strictUtf8 = New-Object System.Text.UTF8Encoding($false, $true)
    try {
        $text = $strictUtf8.GetString($bytes)
        $encoding = $Utf8NoBom
    }
    catch {
        $encoding = [System.Text.Encoding]::Default
        $text = $encoding.GetString($bytes)
    }
    [PSCustomObject]@{
        Text = $text
        Encoding = $encoding
    }
}

function Update-ReaperAction {
    param([bool]$Install)

    if (-not $ReaperResource) {
        throw 'ReaperResource is required.'
    }
    $kbPath = Join-Path $ReaperResource 'reaper-kb.ini'
    if ($Install -and -not $AppDir) {
        throw 'AppDir is required when registering the action.'
    }
    if (-not $Install -and -not (Test-Path -LiteralPath $kbPath)) {
        Write-Result @{
            status = 'ok'
            action = 'already_absent'
            reaper_kb = $kbPath
        }
        return
    }
    [System.IO.Directory]::CreateDirectory($ReaperResource) | Out-Null
    if ($Install -and (Test-Path -LiteralPath $kbPath)) {
        $backup = $kbPath + '.aaf-to-rpp.backup'
        if (-not (Test-Path -LiteralPath $backup)) {
            Copy-Item -LiteralPath $kbPath -Destination $backup
        }
    }

    $document = Get-ReaperKbText $kbPath
    $newline = if ($document.Text.Contains("`r`n")) { "`r`n" } else { "`n" }
    $pattern = '(?m)^SCR\s+\d+\s+\d+\s+' + [regex]::Escape($ActionId) + ' .*?(?:\r?\n|$)'
    $text = [regex]::Replace($document.Text, $pattern, '')

    if ($Install) {
        $scriptPath = Join-Path (Join-Path $AppDir 'reaper') $ActionFileName
        if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
            throw "The REAPER action script was not found: $scriptPath"
        }
        if ($scriptPath.Contains('"')) {
            throw 'The REAPER script path contains an unsupported quote character.'
        }
        if ($text.Length -gt 0 -and -not $text.EndsWith("`n")) {
            $text += $newline
        }
        $text += 'SCR 4 0 ' + $ActionId + ' "Custom: ' + $ActionFileName + '" "' +
            $scriptPath + '"' + $newline
    }

    [System.IO.File]::WriteAllText($kbPath, $text, $document.Encoding)
    Write-Log $(if ($Install) { 'REAPER action registered.' } else { 'REAPER action removed.' })
    Write-Result @{
        status = 'ok'
        action = $(if ($Install) { 'registered' } else { 'removed' })
        reaper_kb = $kbPath
    }
}

try {
    Write-Log "Mode=$Mode"
    switch ($Mode) {
        'Detect' {
            $python = Find-CompatiblePython
            $reaper = Get-ReaperState
            $values = @{
                status = 'ok'
                reaper_resource_exists = [int]$reaper.ResourceExists
                reaper_running = [int]$reaper.Running
                python_found = [int][bool]$python
                python_exe = $(if ($python) { $python.Path } else { '' })
                python_version = $(if ($python) { [string]$python.Version } else { '' })
                pyaaf2 = $(if ($python) { Get-Pyaaf2Version $python.Path } else { '' })
            }
            Write-Result $values
        }
        'Configure' {
            Configure-Runtime
        }
        'Register' {
            Update-ReaperAction $true
        }
        'Unregister' {
            Update-ReaperAction $false
        }
    }
}
catch {
    Write-Log ("ERROR: " + $_.Exception.Message)
    Write-Result @{
        status = 'error'
        error = $_.Exception.Message
    }
    exit 1
}
