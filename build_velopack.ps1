# Build the PyInstaller executable and package it as a modern one-click Velopack installer.
# Prerequisites:
#   - .NET 8 SDK (installed system-wide or under %LocalAppData%\Microsoft\dotnet)
#   - vpk CLI tool (dotnet tool install -g vpk)

Set-Location -Path $PSScriptRoot

# Ensure user-local dotnet and dotnet global tools are on PATH if present.
$UserDotnet = Join-Path $env:LOCALAPPDATA "Microsoft\dotnet"
$UserTools = Join-Path $env:USERPROFILE ".dotnet\tools"
if (Test-Path $UserDotnet) {
    $env:DOTNET_ROOT = $UserDotnet
    $env:PATH = "$UserDotnet;$UserTools;$env:PATH"
} elseif (Test-Path $UserTools) {
    $env:PATH = "$UserTools;$env:PATH"
}

Write-Host "Activating virtual environment..."
& .\venv\Scripts\Activate.ps1

$VpkCmd = Get-Command vpk -ErrorAction SilentlyContinue
$VpkExe = if ($VpkCmd) { $VpkCmd.Source } else { Join-Path $UserTools "vpk.exe" }

if (-not (Test-Path $VpkExe)) {
    Write-Error "Velopack CLI (vpk) not found at '$VpkExe'. Install .NET 8 SDK and run: dotnet tool install -g vpk"
    exit 1
}
Write-Host "Using vpk: $VpkExe"

$AppVersion = (& .\venv\Scripts\python.exe -c "from app_info import APP_VERSION; print(APP_VERSION)").Trim()
$PackId = (& .\venv\Scripts\python.exe -c "from app_info import VELOPACK_PACK_ID; print(VELOPACK_PACK_ID)").Trim()
$AppName = (& .\venv\Scripts\python.exe -c "from app_info import APP_NAME; print(APP_NAME)").Trim()

Write-Host "Generating versioned installer splash for v$AppVersion..."
$GeneratedSplash = ".\build\installer_splash.png"
& .\venv\Scripts\python.exe ".\scripts\generate_installer_splash.py" --splash-only --output-dir ".\build"
if ($LASTEXITCODE -ne 0) {
    Write-Warning "Splash generation failed; falling back to assets\installer_splash.png."
    $GeneratedSplash = ".\assets\installer_splash.png"
}

Write-Host "Building PyInstaller bundle for $AppName v$AppVersion..."
pyinstaller --clean --noconfirm Universal_SQL_Client.spec

if ($LASTEXITCODE -ne 0) {
    Write-Error "PyInstaller failed with exit code $LASTEXITCODE."
    exit $LASTEXITCODE
}

if (-not (Test-Path ".\dist\Universal SQL Client\Universal SQL Client.exe")) {
    Write-Error "Executable not found. Ensure PyInstaller succeeded before creating the Velopack package."
    exit 1
}

$VelopackPyd = ".\dist\Universal SQL Client\_internal\velopack\velopack.pyd"
if (-not (Test-Path $VelopackPyd)) {
    Write-Error "velopack.pyd is missing from '$VelopackPyd'. Check Universal_SQL_Client.spec."
    exit 1
}

# Mirror Inno Setup layout: keep assets/ beside the executable so relative QSS
# url(assets/...) icons (scrollbars, toolbar/tree chevrons, checkboxes, close) resolve.
$DistAssets = ".\dist\Universal SQL Client\assets"
New-Item -ItemType Directory -Path $DistAssets -Force | Out-Null
Copy-Item -Path ".\assets\*" -Destination $DistAssets -Recurse -Force

$OutputDir = ".\dist\velopack"
if (Test-Path $OutputDir) {
    Write-Host "Cleaning previous output in $OutputDir..."
    Remove-Item -Path "$OutputDir\*" -Recurse -Force
} else {
    New-Item -ItemType Directory -Path $OutputDir | Out-Null
}

Write-Host "Packaging Velopack installer ($PackId v$AppVersion)..."
$VpkArgs = @(
    "pack",
    "--runtime", "win-x64",
    "--packId", $PackId,
    "--packVersion", $AppVersion,
    "--packDir", ".\dist\Universal SQL Client",
    "--mainExe", "Universal SQL Client.exe",
    "--packTitle", $AppName,
    "--packAuthors", "Datafluent BD",
    "--icon", ".\assets\app_icon.ico",
    "--outputDir", $OutputDir
)

if (Test-Path $GeneratedSplash) {
    # Use Velopack's real determinate progress bar (fills once from 0% -> 100%).
    $VpkArgs += @("--splashImage", $GeneratedSplash, "--splashProgressColor", "#38BDF8")
}

& $VpkExe @VpkArgs

if ($LASTEXITCODE -ne 0) {
    Write-Error "vpk pack failed with exit code $LASTEXITCODE."
    exit $LASTEXITCODE
}

$DefaultSetup = Join-Path $OutputDir "$PackId-win-Setup.exe"
$SafeAppName = ($AppName -replace "\s+", "_")
$FinalSetupName = "${SafeAppName}_WINDOWS_${AppVersion}_setup.exe"
$FinalSetup = Join-Path $OutputDir $FinalSetupName
if (Test-Path $DefaultSetup) {
    Move-Item -Path $DefaultSetup -Destination $FinalSetup -Force
    Write-Host "Done. Installer created: $FinalSetup"
} else {
    Write-Host "Done. Velopack installer output is in $OutputDir"
}
