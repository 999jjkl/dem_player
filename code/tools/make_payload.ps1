# Build the files you attach to a GitHub Release:
#   release\dem_player_setup.exe   the installer
#   release\payload.zip            the app itself (no data\, no logs)
#   release\VERSION.txt / SHA256SUMS.txt
#
# Everything is relative to this script's own folder, so the project can live
# anywhere (no "G:\dem_player-remake" baked in).
#
#   .\make_payload.ps1                 package .\dist\dem_player
#   .\make_payload.ps1 -Dist <folder>  package another build folder
param([string]$Dist = "")

$ErrorActionPreference = 'Stop'

$root = Split-Path $PSScriptRoot -Parent          # tools\ -> project root
$dist = if ($Dist) { $Dist } else { Join-Path $root 'dist\dem_player' }
$out  = Join-Path $root 'release'
$setup = Join-Path $root 'dem_player_setup.exe'

if (-not (Test-Path $dist)) {
    throw "build the app first: $dist not found (run build.bat)"
}
if (-not (Test-Path $setup)) {
    throw "build the installer first: $setup not found (run rust\setup\build.bat)"
}

New-Item -ItemType Directory -Force -Path $out | Out-Null

# Stage a copy without the author's own data and logs. Users must start with an
# empty data\ folder; their playlists are created on first run.
$stage = Join-Path ([System.IO.Path]::GetTempPath()) ("dem_payload_" + [guid]::NewGuid().ToString('N'))
Write-Host "[payload] staging $dist"
$rc = robocopy $dist $stage /E /XD data data\logs /NFL /NDL /NJH /NJS /NP
if ($LASTEXITCODE -ge 8) { throw "robocopy failed ($LASTEXITCODE)" }

$zip = Join-Path $out 'payload.zip'
Remove-Item $zip -Force -ErrorAction SilentlyContinue
Write-Host "[payload] compressing ..."
Compress-Archive -Path (Join-Path $stage '*') -DestinationPath $zip -CompressionLevel Optimal
Remove-Item $stage -Recurse -Force

Copy-Item $setup $out -Force

$ver = (Select-String -Path (Join-Path $root 'core.py') -Pattern 'APP_VERSION = "(.+)"').Matches[0].Groups[1].Value
Set-Content -Path (Join-Path $out 'VERSION.txt') -Value "dem_player $ver" -Encoding utf8
Get-FileHash $zip -Algorithm SHA256 |
    ForEach-Object { "$($_.Hash)  payload.zip" } |
    Set-Content -Path (Join-Path $out 'SHA256SUMS.txt') -Encoding ascii

$mb = [math]::Round((Get-Item $zip).Length / 1MB, 1)
Write-Host "[payload] done: release\payload.zip ($mb MB), release\dem_player_setup.exe"
Get-ChildItem $out | Select-Object Name, Length | Format-Table -AutoSize
