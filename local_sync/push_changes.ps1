# Push changed dashboard files to GitHub (LIU-CHING-SHIANG/us-dashboard) via the Git Data API.
# Only files whose content differs from the remote tree are uploaded. ASCII only (PS 5.1).
param(
  [string]$Src = 'D:\Notebooks\cmoney\cloud_dashboards',
  [string[]]$Paths = @('data\tw', 'data\us', 'tw\index.html', 'us\index.html', 'output\tw\production\ranking_history.csv'),
  [string]$Msg = ('local: update ' + (Get-Date -Format 'yyyy-MM-dd'))
)
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$api = 'https://api.github.com/repos/LIU-CHING-SHIANG/us-dashboard'
$tok = (Get-Content 'D:\Notebooks\cmoney\us_sector_rotation\.github_token' -Raw).Trim()
$h = @{ Authorization = "Bearer $tok"; Accept = 'application/vnd.github+json'; 'User-Agent' = 'dashboard-publisher'; 'X-GitHub-Api-Version' = '2022-11-28' }

$files = foreach ($p in $Paths) {
  $full = Join-Path $Src $p
  if (Test-Path $full -PathType Leaf) { Get-Item $full } elseif (Test-Path $full) { Get-ChildItem $full -Recurse -File }
}
$sha1 = [Security.Cryptography.SHA1]::Create()
$local = @{}
foreach ($f in $files) {
  $bytes = [IO.File]::ReadAllBytes($f.FullName)
  $hdr = [Text.Encoding]::ASCII.GetBytes("blob $($bytes.Length)`0")
  $all = New-Object byte[] ($hdr.Length + $bytes.Length)
  [Array]::Copy($hdr, $all, $hdr.Length); [Array]::Copy($bytes, 0, $all, $hdr.Length, $bytes.Length)
  $sha = -join ($sha1.ComputeHash($all) | ForEach-Object { $_.ToString('x2') })
  $local[$f.FullName.Substring($Src.Length + 1).Replace('\', '/')] = @{ sha = $sha; full = $f.FullName }
}

$ref = Invoke-RestMethod "$api/git/ref/heads/main" -Headers $h
$baseTree = (Invoke-RestMethod "$api/git/commits/$($ref.object.sha)" -Headers $h).tree.sha
$remote = @{}
(Invoke-RestMethod "$api/git/trees/${baseTree}?recursive=1" -Headers $h -TimeoutSec 300).tree | Where-Object { $_.type -eq 'blob' } | ForEach-Object { $remote[$_.path] = $_.sha }

$changed = @($local.Keys | Where-Object { $remote[$_] -ne $local[$_].sha } | Sort-Object)
if ($changed.Count -eq 0) { 'no changes'; exit 0 }
"changed files: $($changed.Count)"

$tree = $baseTree
for ($i = 0; $i -lt $changed.Count; $i += 100) {
  $chunk = $changed[$i..([Math]::Min($i + 99, $changed.Count - 1))]
  $entries = foreach ($path in $chunk) {
    $b64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($local[$path].full))
    $blob = Invoke-RestMethod -Method Post "$api/git/blobs" -Headers $h -Body (@{ content = $b64; encoding = 'base64' } | ConvertTo-Json) -ContentType 'application/json' -TimeoutSec 300
    @{ path = $path; mode = '100644'; type = 'blob'; sha = $blob.sha }
  }
  $tree = (Invoke-RestMethod -Method Post "$api/git/trees" -Headers $h -Body (@{ base_tree = $tree; tree = @($entries) } | ConvertTo-Json -Depth 5) -ContentType 'application/json' -TimeoutSec 300).sha
}
$commit = Invoke-RestMethod -Method Post "$api/git/commits" -Headers $h -Body (@{ message = $Msg; tree = $tree; parents = @($ref.object.sha) } | ConvertTo-Json) -ContentType 'application/json'
Invoke-RestMethod -Method Patch "$api/git/refs/heads/main" -Headers $h -Body (@{ sha = $commit.sha } | ConvertTo-Json) -ContentType 'application/json' | Out-Null
"pushed commit $($commit.sha.Substring(0,7))"
