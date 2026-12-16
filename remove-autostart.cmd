@echo off
powershell -NoProfile -ExecutionPolicy Bypass -Command "$p = Join-Path ([Environment]::GetFolderPath('Startup')) 'Asya.lnk'; if (Test-Path $p) { Remove-Item $p -Force; Write-Output 'Autostart removed.' } else { Write-Output 'Autostart not found.' }"
pause
