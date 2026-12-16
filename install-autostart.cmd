@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $startup = [Environment]::GetFolderPath('Startup'); $lnk = $ws.CreateShortcut((Join-Path $startup 'Asya.lnk')); $lnk.TargetPath = Join-Path '%~dp0' 'start-asya-hidden.vbs'; $lnk.WorkingDirectory = '%~dp0'; $lnk.WindowStyle = 7; $lnk.Save()"
if errorlevel 1 (
  echo Failed to install autostart.
) else (
  echo Autostart installed: Asya.lnk
)
pause
