# Smoke-tests the packaged app: checks the files that must ship with it, starts
# it for a few seconds with no assets.json (procedural tiles only), and fails on
# a non-zero exit, a traceback or a critical error in its log, or a version that
# doesn't match src/Version.py. Leaves the build folder as it found it.
#
# CI runs it after the build. Locally, from the repo root, after building:
#     $env:QT_QPA_PLATFORM = "offscreen"; powershell -File packaging/smoke_test.ps1
param([string]$Dist = "dist/VaeSlide")
$ErrorActionPreference = "Stop"

foreach ($file in "VaeSlide.exe", "LICENSE", "THIRD-PARTY-NOTICES.md", "README.md", "assets.example.json",
                  "_internal/src/shaders/common") {
    if (-not (Test-Path (Join-Path $Dist $file))) { throw "$file is missing from the build" }
}

$version = (Select-String -Path src/Version.py -Pattern '^VERSION = "(.+)"').Matches[0].Groups[1].Value
$exe = Join-Path $Dist "VaeSlide.exe"
$productVersion = (Get-Item $exe).VersionInfo.ProductVersion
if ($productVersion -ne $version) { throw "VaeSlide.exe's file properties say version '$productVersion', not '$version'" }

# A windowed app: no console output, so the log file is what there is to check
$log = Join-Path $Dist "VaeSlide.log"
$generated = @("$log*", (Join-Path $Dist "crash.log"), (Join-Path $Dist ".media_cache.json"))
Remove-Item $generated -ErrorAction SilentlyContinue
$process = Start-Process $exe -ArgumentList "--quit-after", "5" -Wait -PassThru
$text = if (Test-Path $log) { Get-Content $log -Raw } else { "" }
Write-Output $text
Remove-Item $generated -ErrorAction SilentlyContinue

if ($process.ExitCode -ne 0) { throw "VaeSlide.exe exited with $($process.ExitCode)" }
if (-not $text) { throw "VaeSlide.exe wrote no VaeSlide.log" }
if ($text -notmatch "VaeSlide $([regex]::Escape($version))") { throw "The log doesn't start with VaeSlide $version" }
if ($text -match "Traceback|CRITICAL") { throw "VaeSlide.exe logged an error" }
Write-Output "Smoke test passed: VaeSlide $version"
