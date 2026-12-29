# Installs Toolbox the way an update does, checks the result, uninstalls it:
#   tests\installer.ps1 1.0.0
param([string]$Version)
$ErrorActionPreference = "Stop"
$setup = "dist\Toolbox-Setup-$Version.exe"
$p = Start-Process $setup "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /RELAUNCH=1" -PassThru
$null = $p.Handle   # keeps the exit code readable
# not -Wait: it would also wait for the Toolbox that the installer starts
if (-not $p.WaitForExit(120000)) { throw "the installer hangs" }
if ($p.ExitCode -ne 0) { throw "the installer ended with code $($p.ExitCode)" }
$uninstall = "Software\Microsoft\Windows\CurrentVersion\Uninstall"
$entry = Get-ItemProperty "HKCU:\$uninstall\*", "HKLM:\$uninstall\*" -ErrorAction SilentlyContinue |
    Where-Object { $_.PSObject.Properties["DisplayName"] -and $_.DisplayName -eq "Toolbox" }
if ($entry.DisplayVersion -ne $Version) { throw "wrong version installed: $($entry.DisplayVersion)" }
$run = (Get-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run").Toolbox
if ($run -notlike '"*\Toolbox.exe" --tray') { throw "wrong startup entry: $run" }
Start-Sleep 15
$log = Get-Content "$env:APPDATA\Toolbox\toolbox.log" -Raw
Write-Host $log
if (-not (Get-Process Toolbox -ErrorAction SilentlyContinue)) { throw "Toolbox is not running" }
if ($log -notmatch "checked: ") { throw "no check after the start" }
if ($log -match "Traceback") { throw "errors in the log" }
Start-Process (Join-Path $entry.InstallLocation "unins000.exe") "/VERYSILENT /SUPPRESSMSGBOXES" -Wait
Start-Sleep 5
if (Get-Process Toolbox -ErrorAction SilentlyContinue) { throw "still running after uninstalling" }
Write-Host "Installer test passed"
