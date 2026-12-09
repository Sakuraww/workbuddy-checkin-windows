@echo off
rem WorkBuddy Checkin Center - main launcher (no console window).
call "%~dp0_python.bat"
if errorlevel 1 goto noPython
start "" "%WB_PYW%" "%WB_ROOT%server.py"
exit /b 0

:noPython
echo.
echo Python 3.9+ not found.
echo Please install Python, or place a portable copy in the "python" folder.
echo.
pause
exit /b 1
