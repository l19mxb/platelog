@echo off
setlocal
set "PSModulePath="
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -STA -ExecutionPolicy RemoteSigned -File "%~dp0Start-AxisSender.ps1"
set "PLATELOG_EXIT_CODE=%ERRORLEVEL%"
if "%PLATELOG_EXIT_CODE%"=="0" exit /b 0
echo.
echo PlateLog Tester could not start. Review the PowerShell error above.
echo See TESTER-START-HERE.txt for download and Windows policy guidance.
pause
exit /b %PLATELOG_EXIT_CODE%
