@echo off
chcp 65001 >nul
call "%~dp0_python.bat"
if errorlevel 1 goto noPython
cd /d "%WB_ROOT%"
echo ==============================================
echo   Add WorkBuddy AI account (Google OAuth)
echo ==============================================
echo.
"%WB_PY%" workbuddy_intl_login.py --append accounts.json
echo.
pause
exit /b 0

:noPython
echo Python 3.9+ not found.
pause
exit /b 1
