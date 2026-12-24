# Download the published dashboards (GitHub Pages) to this PC.
# latest\ is always the newest copy; archive\YYYY-MM-DD\ keeps one copy per day.
# Runs at 08:00 together with the cloud tasks, so it waits (every 10 min, up to
# -MaxWaitMin) until both the TW and US pages have changed, then saves anyway.
# Public site, no token needed. ASCII only (Windows PowerShell 5.1).
param([int]$MaxWaitMin = 120, [int]$StepMin = 10)
$ErrorActionPreference = 'Stop'
$root   = 'D:\Notebooks\cmoney\dashboard_archive'
$site   = 'https://liu-ching-shiang.github.io/us-dashboard'
$raw    = 'https://raw.githubusercontent.com/LIU-CHING-SHIANG/us-dashboard/main'
$latest = Join-Path $root 'latest'
$stage  = Join-Path $root ('_stage_' + (Get-Date -Format 'yyyyMMdd_HHmmss'))
$log    = Join-Path $root 'sync.log'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Write-Log($msg) { Add-Content -Path $log -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ' + $msg) }
function Get-Hash($p) { if (Test-Path $p) { (Get-FileHash $p -Algorithm SHA256).Hash } else { '' } }

function Get-Site {
  $bust = '?t=' + [DateTimeOffset]::Now.ToUnixTimeSeconds()
  $files = @(
    @{ url = "$site/index.html$bust";    out = 'index.html' },
    @{ url = "$site/tw/index.html$bust"; out = 'tw\index.html' },
    @{ url = "$site/us/index.html$bust"; out = 'us\index.html' },
    @{ url = "$raw/output/tw/production/ranking_history.csv$bust"; out = 'tw\ranking_history.csv' }
  )
  foreach ($d in @($stage, "$stage\tw", "$stage\us")) { New-Item -ItemType Directory -Force $d | Out-Null }
  foreach ($f in $files) {
    Invoke-WebRequest -Uri $f.url -OutFile (Join-Path $stage $f.out) -UseBasicParsing -TimeoutSec 120
  }
}

try {
  $oldTw = Get-Hash "$latest\tw\index.html"
  $oldUs = Get-Hash "$latest\us\index.html"
  $deadline = (Get-Date).AddMinutes($MaxWaitMin)
  while ($true) {
    Get-Site
    $twNew = (Get-Hash "$stage\tw\index.html") -ne $oldTw
    $usNew = (Get-Hash "$stage\us\index.html") -ne $oldUs
    if (($twNew -and $usNew) -or (Get-Date) -ge $deadline) { break }
    Start-Sleep -Seconds ($StepMin * 60)
  }

  # Opened from disk, iframe "tw/" does not resolve to index.html: point it at the file.
  $idx = Join-Path $stage 'index.html'
  $utf8 = New-Object System.Text.UTF8Encoding($false)
  $html = [IO.File]::ReadAllText($idx, $utf8)
  $html = $html.Replace('data-src="tw/"', 'data-src="tw/index.html"').Replace('data-src="us/"', 'data-src="us/index.html"').Replace('href="tw/"', 'href="tw/index.html"')
  $html = $html.Replace("'tw/'", "'tw/index.html'").Replace("'us/'", "'us/index.html'")
  [IO.File]::WriteAllText($idx, $html, $utf8)

  New-Item -ItemType Directory -Force $latest | Out-Null
  Copy-Item -Recurse -Force "$stage\*" $latest
  $day = Join-Path $root ('archive\' + (Get-Date -Format 'yyyy-MM-dd'))
  New-Item -ItemType Directory -Force $day | Out-Null
  Copy-Item -Recurse -Force "$stage\*" $day
  Get-ChildItem $root -Directory -Filter '_stage_*' | ForEach-Object { try { Remove-Item -Recurse -Force $_.FullName -ErrorAction Stop } catch {} }
  $old = Join-Path $root '_stage'
  if (Test-Path $old) { try { Remove-Item -Recurse -Force $old -ErrorAction Stop } catch {} }
  Write-Log ("OK tw_new=$twNew us_new=$usNew -> $day")
} catch {
  Write-Log ('FAIL ' + $_.Exception.Message)
  exit 1
}
