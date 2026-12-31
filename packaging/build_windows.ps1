<#
.SYNOPSIS
    Build subtranslate Windows desktop deliverables:
      1. Standalone single-file portable EXE (dist/release/subtranslate-<ver>-portable-x64.exe)
      2. Fast-boot portable ZIP with portable.marker (dist/release/subtranslate-<ver>-portable-x64.zip)
      3. Windows Installer EXE via Inno Setup 6 (dist/release/subtranslate-Setup-<ver>-x64.exe)
#>
param(
    [string]$Version = "0.1.0",
    [string]$PythonExe = "python",
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot

try {
    $ReleaseDir = Join-Path $RepoRoot "dist\release"
    New-Item -ItemType Directory -Force -Path $ReleaseDir | Out-Null

    Write-Host "==> Generating app icon..."
    & $PythonExe (Join-Path $RepoRoot "packaging\generate_icon.py")
    if ($LASTEXITCODE -ne 0) { throw "Icon generation failed" }

    Write-Host "==> Building onedir desktop + CLI bundle..."
    & $PythonExe -m PyInstaller --noconfirm --clean (Join-Path $RepoRoot "packaging\subtranslate_app.spec")
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller onedir build failed" }

    Write-Host "==> Packaging fast-boot portable ZIP..."
    $PortableStage = Join-Path $RepoRoot "build\portable_stage"
    if (Test-Path $PortableStage) { Remove-Item -Recurse -Force $PortableStage }
    Copy-Item -Recurse -Force (Join-Path $RepoRoot "dist\subtranslate") $PortableStage
    Set-Content -Path (Join-Path $PortableStage "portable.marker") -Value "Portable mode enabled. Keep this file beside subtranslate.exe."
    $PortableZip = Join-Path $ReleaseDir "subtranslate-$Version-portable-x64.zip"
    if (Test-Path $PortableZip) { Remove-Item -Force $PortableZip }
    Compress-Archive -Path (Join-Path $PortableStage "*") -DestinationPath $PortableZip -CompressionLevel Optimal

    Write-Host "==> Building standalone single-file portable EXE..."
    & $PythonExe -m PyInstaller --noconfirm --clean (Join-Path $RepoRoot "packaging\subtranslate_portable.spec")
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller onefile build failed" }
    $BuiltOnefile = Join-Path $RepoRoot "dist\subtranslate-portable.exe"
    $FinalOnefile = Join-Path $ReleaseDir "subtranslate-$Version-portable-x64.exe"
    Copy-Item -Force $BuiltOnefile $FinalOnefile

    if (-not $SkipInstaller) {
        $Iscc = (Get-Command iscc -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1)
        if (-not $Iscc) {
            foreach ($candidate in @(
                "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
                "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
                "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
            )) {
                if (Test-Path $candidate) { $Iscc = $candidate; break }
            }
        }
        if ($Iscc) {
            Write-Host "==> Compiling Windows Installer via Inno Setup 6..."
            & $Iscc "/DMyAppVersion=$Version" (Join-Path $RepoRoot "packaging\subtranslate.iss")
            if ($LASTEXITCODE -ne 0) { throw "Inno Setup compilation failed" }
        } else {
            Write-Warning "Inno Setup 6 (ISCC.exe) not found. Skipped Setup.exe (install via 'winget install JRSoftware.InnoSetup' or use GitHub Actions release workflow)."
        }
    }

    Write-Host ""
    Write-Host "==> Built Windows release artifacts:"
    Get-ChildItem $ReleaseDir | Select-Object Name, @{Name="SizeMB";Expression={[math]::Round($_.Length / 1MB, 2)}} | Format-Table -AutoSize
}
finally {
    Pop-Location
}
