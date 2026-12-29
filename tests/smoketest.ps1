# Runs the smoke test of the script or of the .exe, with a time limit:
#   tests\smoketest.ps1 python toolbox.py
#   tests\smoketest.ps1 dist\Toolbox.exe
param([string]$Program, [string]$Script)
$arguments = @($Script, "--smoketest") | Where-Object { $_ }
Remove-Item smoketest-errors.txt -ErrorAction SilentlyContinue
$p = Start-Process -FilePath $Program -ArgumentList $arguments -PassThru
$null = $p.Handle   # keeps the exit code readable
$ended = $p.WaitForExit(420000)
if (-not $ended) { $p.Kill() }
if (Test-Path smoketest-errors.txt) { Get-Content smoketest-errors.txt }
if (-not $ended) { Write-Error "smoke test hung (a dialog may be open)"; exit 1 }
if ($p.ExitCode -ne 0) { Write-Error "smoke test failed ($($p.ExitCode))"; exit 1 }
Write-Host "Smoke test passed"
