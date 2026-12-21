@echo off
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0Uninstall-PlateLog.ps1"
set "PlateLogExit=%errorlevel%"
if not "%PlateLogExit%"=="0" pause
exit /b %PlateLogExit%
