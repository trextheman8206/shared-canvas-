# Removes AI Command Center Browser (the program, shortcuts and Settings > Apps entry).
# Your browsing data in %LOCALAPPDATA%\AI Command Center Browser is kept; delete that folder
# yourself if you want it gone too.
$ErrorActionPreference = 'Stop'
$name = 'AI Command Center Browser'
$dest = $PSScriptRoot
try {
  $running = Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | Where-Object { $_.ExecutablePath -like "$dest\chromium\*" }
  if ($running) { throw "$name is open. Close it, then uninstall again." }
  $programs = [Environment]::GetFolderPath('Programs')
  foreach ($lnk in @((Join-Path $programs "$name.lnk"), (Join-Path $programs "Update $name.lnk"), (Join-Path ([Environment]::GetFolderPath('Desktop')) "$name.lnk"))) {
    if (Test-Path $lnk) { Remove-Item $lnk -Force }
  }
  Remove-Item 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\AICommandCenterBrowser' -Recurse -Force -ErrorAction SilentlyContinue
  Set-Location $env:TEMP
  Remove-Item $dest -Recurse -Force
  Write-Host "$name was removed. Your browsing data is still in $env:LOCALAPPDATA\$name."
} catch {
  Write-Host $_.Exception.Message -ForegroundColor Red
}
Start-Sleep -Seconds 4
