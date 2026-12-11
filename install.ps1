# FLIR Research Interface — one-command operator install for Windows 10/11 (x64).
#   irm https://raw.githubusercontent.com/mattlmccoy/flir-research-interface/main/install.ps1 | iex
# Re-running updates the checkout and restarts the service. Never prints secrets.
$ErrorActionPreference = "Stop"
$Repo = "https://github.com/mattlmccoy/flir-research-interface.git"
$Dest = if ($env:FRI_HOME) { $env:FRI_HOME } else { Join-Path $HOME "flir-research-interface" }
# Teledyne's SDK can't be redistributed, so there is no public download. The installer copies it
# from FRI_SDK_DIR, else the lab's Dropbox (exact Teledyne file name, up to 8 folders deep), else
# FRI_SDK_BASE_URL if you host a private copy.
$SdkBase = $env:FRI_SDK_BASE_URL
$SdkExe = "SpinnakerSDK_FULL_4.4.0.246_x64.exe"
$PySpinZip = "spinnaker_python-4.4.0.246-cp312-cp312-win_amd64.zip"
function Say($m) { Write-Host "`n==> $m" -ForegroundColor Cyan }
function Get-SdkFile($name, $out) {
  $found = $null
  if ($env:FRI_SDK_DIR -and (Test-Path (Join-Path $env:FRI_SDK_DIR $name))) { $found = Join-Path $env:FRI_SDK_DIR $name }
  if (-not $found) {
    foreach ($root in Get-ChildItem $HOME -Directory -Filter "*Dropbox*" -ErrorAction SilentlyContinue) {
      $hit = Get-ChildItem $root.FullName -Recurse -Depth 8 -File -Filter $name -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -notmatch '\\(node_modules|\.git|\.venv|site-packages)\\' } | Select-Object -First 1
      if ($hit) { $found = $hit.FullName; break }
    }
  }
  if ($found) { Write-Host "using $found"; Copy-Item $found $out -Force }
  elseif ($SdkBase) { Invoke-WebRequest "$SdkBase/$name" -OutFile $out }
  else { throw "$name not found in FRI_SDK_DIR or the lab Dropbox" }
}

Say "Tools (git, Python 3.12, uv, ffmpeg) via winget"
foreach ($pkg in @("Git.Git", "Python.Python.3.12", "astral-sh.uv", "Gyan.FFmpeg")) {
  winget install --id $pkg --exact --silent --accept-package-agreements --accept-source-agreements 2>$null | Out-Null
}
$env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")

Say "Checkout at $Dest"
if (Test-Path (Join-Path $Dest ".git")) { git -C $Dest pull --ff-only } else { git clone $Repo $Dest }

Say "Python environment"
# A running operator holds .venv\Scripts\fri-serve.exe open, so uv can't replace it on update.
# Stop it first; the service step at the end starts it again.
Stop-ScheduledTask -TaskName "FLIR Research Interface operator" -ErrorAction SilentlyContinue
Get-Process fri-serve -ErrorAction SilentlyContinue | Stop-Process -Force
Push-Location (Join-Path $Dest "backend"); uv sync --inexact -q; Pop-Location

Say "GIF optimizer (gifsicle)"
# gifsicle isn't reliably on winget, so drop the standalone win64 binary into the operator venv's
# Scripts dir (on PATH when it runs). Without it, GIF export still works but falls back to
# downscaling for size instead of full-resolution lossy compression.
if (-not (Get-Command gifsicle -ErrorAction SilentlyContinue)) {
  try {
    $gz = Join-Path $env:TEMP "gifsicle-win64.zip"
    Invoke-WebRequest "https://eternallybored.org/misc/gifsicle/releases/gifsicle-1.95-win64.zip" -OutFile $gz
    $gdir = Join-Path $env:TEMP "gifsicle-extract"; Expand-Archive $gz -DestinationPath $gdir -Force
    $exe = Get-ChildItem $gdir -Recurse -Filter "gifsicle.exe" | Select-Object -First 1
    $scripts = Join-Path $Dest "backend\.venv\Scripts"
    if ($exe -and (Test-Path $scripts)) {
      Copy-Item $exe.FullName (Join-Path $scripts "gifsicle.exe") -Force
      Write-Host "installed gifsicle.exe into the operator environment"
    }
  } catch {
    Write-Warning "gifsicle not installed ($($_.Exception.Message)); GIF exports fall back to downscaling. Optional: 'scoop install gifsicle' or 'choco install gifsicle'."
  }
}

Say "Spinnaker SDK"
$pyspinOk = $false
# Windows PowerShell 5.1 turns redirected native stderr into an error record, which
# $ErrorActionPreference = "Stop" makes fatal — so a missing PySpin would kill the script here.
Push-Location (Join-Path $Dest "backend")
try { $ErrorActionPreference = "Continue"; uv run python -c "import PySpin" 2>$null | Out-Null; $pyspinOk = ($LASTEXITCODE -eq 0) }
finally { $ErrorActionPreference = "Stop"; Pop-Location }
# The PySpin wheel bundles the Spinnaker runtime, so it imports without the SDK — but only the full
# SDK registers GigE Vision support; without it Spinnaker lists USB3 interfaces only and never sees
# the A70 on the Ethernet adapter. Check for each separately.
$sdkOk = Test-Path (Join-Path $env:ProgramFiles "Teledyne\Spinnaker\bin64")
if (-not ($pyspinOk -and $sdkOk)) {
  $tmp = Join-Path $env:TEMP "fri-sdk"; New-Item -ItemType Directory -Force $tmp | Out-Null
  try {
    if (-not $sdkOk) {
      Write-Host "looking for $SdkExe (~270 MB) in FRI_SDK_DIR or the lab Dropbox…"
      Get-SdkFile $SdkExe (Join-Path $tmp $SdkExe)
      Write-Host "installing Spinnaker silently (a UAC prompt may appear)…"
      Start-Process (Join-Path $tmp $SdkExe) -ArgumentList '/S','/v"/qn"' -Wait
    }
    if (-not $pyspinOk) {
      Get-SdkFile $PySpinZip (Join-Path $tmp $PySpinZip)
      Expand-Archive (Join-Path $tmp $PySpinZip) -DestinationPath (Join-Path $tmp "pyspin") -Force
      $whl = Get-ChildItem (Join-Path $tmp "pyspin") -Recurse -Filter "*.whl" | Select-Object -First 1
      Push-Location (Join-Path $Dest "backend"); uv pip install $whl.FullName; Pop-Location
    }
  } catch {
    Write-Warning "Could not get the SDK ($($_.Exception.Message))."
    Write-Warning "Download 'Spinnaker 4.4 Full SDK (Windows x64)' and 'PySpin cp312 win_amd64' from"
    Write-Warning "https://www.teledynevisionsolutions.com/products/spinnaker-sdk/ then re-run this script."
  }
}

Say "Camera credentials"
Push-Location (Join-Path $Dest "backend"); uv run fri-install --no-service; Pop-Location

Say "Background service (Task Scheduler, at logon)"
$uv = (Get-Command uv).Source
$action = New-ScheduledTaskAction -Execute $uv -Argument "run --directory `"$Dest\backend`" fri-serve --host 127.0.0.1 --port 8000 --site-origin https://mattlmccoy.github.io" -WorkingDirectory (Join-Path $Dest "backend")
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName "FLIR Research Interface operator" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName "FLIR Research Interface operator"

Say "Done"
Write-Host "Open https://mattlmccoy.github.io/flir-research-interface/ on this PC; it finds the operator at http://127.0.0.1:8000 by itself."
