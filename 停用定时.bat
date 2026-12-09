@echo off
chcp 65001 >nul
call "%~dp0_python.bat"
if errorlevel 1 goto noPython
cd /d "%WB_ROOT%"
"%WB_PY%" windows_schedule.py disable
echo.
pause
exit /b 0

:noPython
echo Python 3.9+ not found.
pause
exit /b 1
