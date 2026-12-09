@echo off
chcp 65001 >nul
call "%~dp0_python.bat"
if errorlevel 1 goto noPython
cd /d "%WB_ROOT%"
echo ==============================================
echo   WorkBuddy Daily Checkin (run once)
echo ==============================================
echo.
"%WB_PY%" checkin.py --no-start-jitter
set RC=%ERRORLEVEL%
echo.
echo ----------------------------------------------
echo Exit code %RC% (0 = all accounts OK)
echo.
pause
exit /b %RC%

:noPython
echo Python 3.9+ not found.
pause
exit /b 1
