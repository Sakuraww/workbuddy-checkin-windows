@echo off
chcp 65001 >nul
call "%~dp0_python.bat"
if errorlevel 1 goto noPython
cd /d "%WB_ROOT%"
echo ==============================================
echo   Import local Trae CN account (read-only)
echo ==============================================
echo.
"%WB_PY%" trae_auth.py
echo.
pause
exit /b 0

:noPython
echo Python 3.9+ not found.
pause
exit /b 1
