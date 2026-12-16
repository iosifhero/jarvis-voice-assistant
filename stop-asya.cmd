@echo off
setlocal
set "PIDFILE=%~dp0asya.pid"
if not exist "%PIDFILE%" (
  echo Asya is not running.
  exit /b 0
)
set /p PID=<"%PIDFILE%"
taskkill /PID %PID% /F >nul 2>&1
del "%PIDFILE%" >nul 2>&1
echo Asya stopped.
