# Installs AI Command Center Browser for the current user (no admin needed):
#   %LOCALAPPDATA%\Programs\AI Command Center Browser   the launcher, Chromium, the extension
#   Start menu + desktop shortcuts, an "Update" shortcut, and an entry in Settings > Apps.
# Your browsing data lives in %LOCALAPPDATA%\AI Command Center Browser\User Data and is kept on
# reinstall or uninstall.
param(
  [string]$App = (Join-Path $PSScriptRoot '..\release\app'),   # from scripts/package.mjs
  [string]$Chromium = ''                                        # an unpacked chrome-win folder
)
$ErrorActionPreference = 'Stop'
if (-not $Chromium) { $Chromium = (Get-Content (Join-Path $PSScriptRoot '..\release\chromium-path.txt') -Raw).Trim() }
if (-not (Test-Path (Join-Path $Chromium 'chrome.exe'))) { throw "No chrome.exe in $Chromium" }
if (-not (Test-Path (Join-Path $App 'AI Command Center Browser.exe'))) { throw "Build the app first (npm run browser)." }
$App = (Resolve-Path $App).Path; $Chromium = (Resolve-Path $Chromium).Path
$name = 'AI Command Center Browser'
$dest = Join-Path $env:LOCALAPPDATA "Programs\$name"

$running = Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | Where-Object { $_.ExecutablePath -like "$dest\chromium\*" }
if ($running) { throw "$name is open. Close it, then run the installer again." }

New-Item -ItemType Directory -Force $dest | Out-Null
# AI tools (Claude Desktop, Gemini CLI) may be running the launcher as their tool server ("--mcp"), which
# keeps the file in use. Windows lets a running program be renamed, so move it aside and copy the new one
# in; the old copy is removed on the next install, once nothing uses it.
Get-ChildItem $dest -Filter "$name.exe.old-*" -ErrorAction SilentlyContinue | ForEach-Object { Remove-Item $_.FullName -Force -ErrorAction SilentlyContinue }
$launcher = Join-Path $dest "$name.exe"
if (Test-Path $launcher) {
  try { [IO.File]::Open($launcher, 'Open', 'ReadWrite', 'None').Close() }
  catch { Rename-Item $launcher "$name.exe.old-$(Get-Date -Format yyyyMMddHHmmss)" }
}
Get-ChildItem $App | ForEach-Object { Copy-Item $_.FullName -Destination $dest -Recurse -Force }
# Mirror Chromium (removes files from an older version).
robocopy $Chromium (Join-Path $dest 'chromium') /MIR /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "Copying Chromium failed (robocopy $LASTEXITCODE)." }

$exe = Join-Path $dest "$name.exe"
# Put the app icon into Chromium: chrome.dll holds the window/taskbar icon, chrome.exe the file icon.
foreach ($file in 'chrome.dll', 'chrome.exe') {
  $patch = Start-Process -FilePath $exe -ArgumentList '--apply-icon', "`"$dest\chromium\$file`"", "`"$dest\icon.ico`"" -Wait -PassThru -WindowStyle Hidden
  if ($patch.ExitCode -ne 0) { Write-Warning "Couldn't put the app icon into $file (exit $($patch.ExitCode)); Chromium's icon will show there." }
}
$shell = New-Object -ComObject WScript.Shell
function New-Shortcut([string]$Path, [string]$Target, [string]$Arguments = '', [string]$Icon = $exe) {
  $s = $shell.CreateShortcut($Path)
  $s.TargetPath = $Target
  $s.Arguments = $Arguments
  $s.WorkingDirectory = $dest
  $s.IconLocation = "$Icon,0"
  $s.Save()
}
$programs = [Environment]::GetFolderPath('Programs')
New-Shortcut (Join-Path $programs "$name.lnk") $exe
New-Shortcut (Join-Path ([Environment]::GetFolderPath('Desktop')) "$name.lnk") $exe
$ps = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
New-Shortcut (Join-Path $programs "Update $name.lnk") $ps "-NoProfile -ExecutionPolicy Bypass -File `"$dest\update-chromium.ps1`""

$version = (Get-Content (Join-Path $dest 'version.json') -Raw | ConvertFrom-Json)
$key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\AICommandCenterBrowser'
New-Item -Path $key -Force | Out-Null
$sizeKB = [int]((Get-ChildItem $dest -Recurse -File | Measure-Object Length -Sum).Sum / 1KB)
$values = @{
  DisplayName = $name; DisplayVersion = "$($version.app) (Chromium $($version.chromiumRevision))"; Publisher = 'AI Command Center contributors'
  InstallLocation = $dest; DisplayIcon = $exe
  UninstallString = "`"$ps`" -NoProfile -ExecutionPolicy Bypass -File `"$dest\uninstall.ps1`""
}
foreach ($k in $values.Keys) { Set-ItemProperty -Path $key -Name $k -Value $values[$k] }
Set-ItemProperty -Path $key -Name NoModify -Value 1 -Type DWord
Set-ItemProperty -Path $key -Name NoRepair -Value 1 -Type DWord
Set-ItemProperty -Path $key -Name EstimatedSize -Value $sizeKB -Type DWord
"Installed $name to $dest"
