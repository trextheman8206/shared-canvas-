# Updates the Chromium inside AI Command Center Browser to Google's newest official build
# (https://commondatastorage.googleapis.com/chromium-browser-snapshots/Win_x64/). Chromium builds
# don't update themselves, so run this now and then (Start menu: "Update AI Command Center Browser").
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$name = 'AI Command Center Browser'
$dest = $PSScriptRoot
$base = 'https://commondatastorage.googleapis.com/chromium-browser-snapshots/Win_x64'
$versionFile = Join-Path $dest 'version.json'
try {
  $version = Get-Content $versionFile -Raw | ConvertFrom-Json
  Write-Host "Installed Chromium build: $($version.chromiumRevision)"
  $latest = [int](Invoke-WebRequest "$base/LAST_CHANGE" -UseBasicParsing -TimeoutSec 30).Content.Trim()
  Write-Host "Newest Chromium build:    $latest"
  if ($latest -le [int]$version.chromiumRevision) { Write-Host 'You already have the newest build.' -ForegroundColor Green; return }
  if ($CheckOnly) { return }
  $running = Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | Where-Object { $_.ExecutablePath -like "$dest\chromium\*" }
  if ($running) { throw "Close $name first, then run the update again." }

  $work = Join-Path $env:TEMP ("acc-browser-update-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
  New-Item -ItemType Directory $work | Out-Null
  $zip = Join-Path $work 'chrome-win.zip'
  Write-Host "Downloading Chromium $latest (about 500 MB)..."
  Invoke-WebRequest "$base/$latest/chrome-win.zip" -OutFile $zip -UseBasicParsing
  Expand-Archive $zip -DestinationPath $work -Force
  $new = Join-Path $work 'chrome-win'
  if (-not (Test-Path (Join-Path $new 'chrome.exe'))) { throw 'The download did not contain chrome.exe; nothing was changed.' }
  $sig = Get-AuthenticodeSignature (Join-Path $new 'chrome.exe')
  Write-Host "Signature: $($sig.Status) ($($sig.SignerCertificate.Subject))"

  $old = Join-Path $dest 'chromium.old'
  if (Test-Path $old) { Remove-Item $old -Recurse -Force }
  Rename-Item (Join-Path $dest 'chromium') 'chromium.old'
  Move-Item $new (Join-Path $dest 'chromium')
  Remove-Item $old -Recurse -Force
  # Put the app icon back into the new Chromium (window/taskbar icon in chrome.dll, file icon in chrome.exe).
  foreach ($file in 'chrome.dll', 'chrome.exe') {
    $patch = Start-Process -FilePath (Join-Path $dest "$name.exe") -ArgumentList '--apply-icon', "`"$dest\chromium\$file`"", "`"$dest\icon.ico`"" -Wait -PassThru -WindowStyle Hidden
    if ($patch.ExitCode -ne 0) { Write-Host "Couldn't put the app icon back into $file (exit $($patch.ExitCode))." -ForegroundColor Yellow }
  }
  Remove-Item $work -Recurse -Force
  $version.chromiumRevision = $latest
  $version | ConvertTo-Json | Set-Content $versionFile -Encoding UTF8
  Write-Host "Updated to Chromium build $latest." -ForegroundColor Green
} catch {
  Write-Host $_.Exception.Message -ForegroundColor Red
}
if (-not $CheckOnly) { Write-Host 'Press Enter to close.'; [void](Read-Host) }
