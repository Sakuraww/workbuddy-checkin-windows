@echo off
chcp 65001 >nul
call "%~dp0_python.bat"
if errorlevel 1 goto noPython
cd /d "%WB_ROOT%"
echo ==============================================
echo   WorkBuddy Checkin - CLI diagnostics
echo ==============================================
echo.
"%WB_PY%" checkin.py --list-platforms
echo.
"%WB_PY%" checkin.py --dry-run
echo.
"%WB_PY%" windows_schedule.py status
echo.
echo Log file: checkin.log
echo.
pause
exit /b 0

:noPython
echo Python 3.9+ not found.
pause
exit /b 1
