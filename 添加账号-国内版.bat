@echo off
chcp 65001 >nul
call "%~dp0_python.bat"
if errorlevel 1 goto noPython
cd /d "%WB_ROOT%"
echo ==============================================
echo   Add WorkBuddy account (SMS verification)
echo ==============================================
echo.
"%WB_PY%" workbuddy_login.py --append tokens.txt
if errorlevel 1 goto done
if not exist tokens.txt goto done
echo.
echo Syncing accounts.json ...
"%WB_PY%" add_account.py --file tokens.txt
:done
echo.
pause
exit /b 0

:noPython
echo Python 3.9+ not found.
pause
exit /b 1
