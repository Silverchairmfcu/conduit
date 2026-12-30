# Builds the harness shim that ships inside the app (Windows).
#
#   desktop\packaging\harness\build.ps1 [-Out DIR] [-Python python]
#
# Output: <DIR>\harness-shim.exe (default: desktop\packaging\harness\dist).
# A single executable that needs no Python on the user's machine (PyInstaller,
# one file). The sources are the vendored copy in .\src (synced from
# felix\harness).
param(
  [string]$Out = (Join-Path $PSScriptRoot 'dist'),
  [string]$Python = 'python'
)
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$build = Join-Path $here '.build'
if (Test-Path $build) { Remove-Item -Recurse -Force $build }
New-Item -ItemType Directory -Force -Path $build, $Out | Out-Null
$venv = Join-Path $build 'venv'
& $Python -m venv $venv
$vpy = Join-Path $venv 'Scripts\python.exe'
& $vpy -m pip install --quiet --disable-pip-version-check pyinstaller
& $vpy -m PyInstaller --onefile --noconfirm --clean `
  --name harness-shim --distpath $Out --workpath (Join-Path $build 'work') `
  --specpath $build --paths (Join-Path $here 'src') (Join-Path $here 'src\shim_main.py')
if ($LASTEXITCODE -ne 0) { throw "pyinstaller failed ($LASTEXITCODE)" }
Write-Host "built $(Join-Path $Out 'harness-shim.exe')"
