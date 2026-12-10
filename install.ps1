# R6 Montage Generator - dependency installer (Windows 11)
# Installs only what is missing: Python 3.12, FFmpeg (with AMD AMF), Node.js LTS,
# the Python packages in requirements.txt and the pinned HyperFrames CLI.
# Safe to run again; it never touches Medal, your clips or your music.

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

function Write-Step($text) { Write-Host "`n==> $text" -ForegroundColor Cyan }
function Test-RealPython($exe) {
    if (-not $exe -or -not (Test-Path $exe)) { return $false }
    if ($exe -like '*WindowsApps*') { return $false }   # Microsoft Store stub, not Python
    try { $v = & $exe -c "import sys;print(sys.version_info[:2] >= (3,11))" 2>$null } catch { return $false }
    return ($v -eq 'True')
}
function Find-Python {
    $candidates = @(
        "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
        "$env:ProgramFiles\Python312\python.exe",
        "$env:ProgramFiles\Python313\python.exe"
    )
    foreach ($c in (Get-Command python.exe -All -ErrorAction SilentlyContinue)) { $candidates += $c.Source }
    foreach ($c in $candidates) { if (Test-RealPython $c) { return $c } }
    return $null
}
function Find-FFmpeg {
    $cmd = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $link = "$env:LOCALAPPDATA\Microsoft\WinGet\Links\ffmpeg.exe"
    if (Test-Path $link) { return $link }
    $pkg = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Filter ffmpeg.exe -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($pkg) { return $pkg.FullName }
    return $null
}
function Install-Winget($id) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "winget is not available. Install '$id' manually and run install.bat again."
    }
    winget install --id $id --exact --silent --scope user --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne -1978335189) {   # -1978335189 = already installed
        winget install --id $id --exact --silent --accept-package-agreements --accept-source-agreements
    }
}

Write-Step "Python 3.11+"
$py = Find-Python
if (-not $py) { Install-Winget 'Python.Python.3.12'; $py = Find-Python }
if (-not $py) { throw "Python was installed but not found. Open a new terminal and run install.bat again." }
Write-Host "Using $py"

Write-Step "FFmpeg"
$ff = Find-FFmpeg
if (-not $ff) { Install-Winget 'Gyan.FFmpeg'; $ff = Find-FFmpeg }
if (-not $ff) { throw "FFmpeg was installed but not found. Open a new terminal and run install.bat again." }
Write-Host "Using $ff"

Write-Step "Node.js 22.19+ (for HyperFrames overlays)"
$node = Get-Command node.exe -ErrorAction SilentlyContinue
$nodeOk = $false
if ($node) { $nodeOk = [version]((& node --version).TrimStart('v')) -ge [version]'22.19.0' }
if (-not $nodeOk) {
    Install-Winget 'OpenJS.NodeJS.LTS'
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
}

Write-Step "Python virtual environment"
if (-not (Test-Path "$Root\.venv\Scripts\python.exe")) { & $py -m venv "$Root\.venv" }
& "$Root\.venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
& "$Root\.venv\Scripts\python.exe" -m pip install -r "$Root\requirements.txt"
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

Write-Step "HyperFrames (pinned in package.json)"
if (Get-Command npm.cmd -ErrorAction SilentlyContinue) {
    npm.cmd install --no-audit --no-fund
    if ($LASTEXITCODE -eq 0) {
        $env:HYPERFRAMES_FFMPEG_PATH = $ff
        $env:HYPERFRAMES_FFPROBE_PATH = Join-Path (Split-Path $ff) 'ffprobe.exe'
        node "$Root\node_modules\hyperframes\bin\hyperframes.mjs" browser ensure
    } else { Write-Warning "npm install failed: overlays will fall back to FFmpeg text." }
} else { Write-Warning "npm not found: overlays will fall back to FFmpeg text." }

Write-Step "Self-check"
& "$Root\.venv\Scripts\python.exe" -m r6montage.cli doctor
Write-Host "`nDone. Start the app with start.bat" -ForegroundColor Green
