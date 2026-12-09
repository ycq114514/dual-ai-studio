param(
    [string]$Python = "python",
    [switch]$Smoke
)
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $Root
try {
    & $Python -m PyInstaller --noconfirm --onedir --windowed --name "Dual AI Studio" --add-data "config:config" --add-data "prompts:prompts" --hidden-import PySide6.QtWidgets main.py
    if ($LASTEXITCODE -ne 0) { throw "Windows packaging failed" }

    $App = Join-Path $Root "dist\Dual AI Studio\Dual AI Studio.exe"
    if (-not (Test-Path $App)) { throw "Windows executable was not produced" }
    if ($Smoke) {
        $env:QT_QPA_PLATFORM = "offscreen"
        $env:DUAL_AI_STUDIO_DATA_DIR = Join-Path ([System.IO.Path]::GetTempPath()) ("dual-ai-smoke-" + [guid]::NewGuid())
        $Process = Start-Process -FilePath $App -ArgumentList "gui", "--smoke" -PassThru
        if (-not $Process.WaitForExit(30000)) {
            Stop-Process -Id $Process.Id -ErrorAction SilentlyContinue
            throw "Windows GUI startup timed out"
        }
        if ($Process.ExitCode -ne 0) { throw "Windows GUI startup failed: $($Process.ExitCode)" }
    }
    Compress-Archive -Path "dist\Dual AI Studio" -DestinationPath "dist\Dual-AI-Studio-Windows-x64.zip" -Force
} finally {
    Pop-Location
}
