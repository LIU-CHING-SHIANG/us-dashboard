# Daily local run (stand-in until the cloud scheduled tasks can reach the data sources):
# fetch TW + US data, build both pages, push changes to GitHub Pages, then save a local copy.
# Each market runs independently: one failing does not stop the other. ASCII only (PS 5.1).
# Logs: output\logs\YYYY-MM-DD\<step>.log (one file per step) + summary.log.
$ErrorActionPreference = 'Continue'
$dir = 'D:\Notebooks\cmoney\cloud_dashboards'
$py  = 'C:\Users\sean.liu\AppData\Local\anaconda3\python.exe'
$logDir = Join-Path $dir ('output\logs\' + (Get-Date -Format 'yyyy-MM-dd'))
New-Item -ItemType Directory -Force $logDir | Out-Null
$summary = Join-Path $logDir 'summary.log'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
# Alpaca keys are read by fetch_us.py from this file at run time; never copied anywhere.
$envFile = Get-ChildItem 'D:\Notebooks\*\smb_backtest\.env.txt' -ErrorAction SilentlyContinue | Select-Object -First 1
if ($envFile) { $env:ALPACA_ENV_FILE = $envFile.FullName }

function Write-Log($m) {
  $line = (Get-Date -Format 'HH:mm:ss') + ' ' + $m + "`r`n"
  for ($i = 0; $i -lt 5; $i++) {
    try {
      $fs = New-Object IO.FileStream($summary, 'Append', 'Write', 'ReadWrite')
      $b = [Text.Encoding]::UTF8.GetBytes($line); $fs.Write($b, 0, $b.Length); $fs.Close(); return
    } catch { Start-Sleep -Milliseconds 500 }
  }
}
function Invoke-Step([string]$name, [string]$script, [string]$argList) {
  $stepLog = Join-Path $logDir ($name + '.log')
  Write-Log "start $name"
  cmd /c "`"$py`" $script $argList > `"$stepLog`" 2>&1"
  $code = $LASTEXITCODE
  Write-Log "end $name exit=$code"
  return ($code -eq 0)
}

Set-Location $dir
$tw = Invoke-Step 'fetch_tw' 'tw\fetch_tw.py' '--days 14'
if (-not $tw) { Start-Sleep -Seconds 300; $tw = Invoke-Step 'fetch_tw_retry' 'tw\fetch_tw.py' '--days 14' }
if ($tw) { $tw = Invoke-Step 'build_tw' 'tw\build_tw.py' '' }

$us = Invoke-Step 'fetch_us' 'us\fetch_us.py' ''
if ($us) { $us = Invoke-Step 'build_us' 'us\build_us.py' '' }

$paths = @()
if ($tw) { $paths += 'data\tw', 'tw\index.html', 'output\tw\production\ranking_history.csv' }
if ($us) { $paths += 'data\us', 'us\index.html' }
if ($paths.Count -gt 0) {
  try {
    $out = & (Join-Path $dir 'local_sync\push_changes.ps1') -Paths $paths
    Write-Log ('push: ' + ($out -join ' | '))
  } catch { Write-Log ('push FAIL ' + $_.Exception.Message) }
  Start-Sleep -Seconds 120   # let GitHub Pages deploy
}
Write-Log "summary tw_ok=$tw us_ok=$us"
& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $dir 'local_sync\sync_dashboard.ps1') -MaxWaitMin 10 -StepMin 2
