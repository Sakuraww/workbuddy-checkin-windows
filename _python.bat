@echo off
rem Shared helper: locate a usable Python interpreter.
rem Sets WB_ROOT, WB_PY (console) and WB_PYW (windowless) in the caller's scope.
set "WB_ROOT=%~dp0"
set "WB_PY="
set "WB_PYW="

rem 1) WorkBuddy bundled Python (present on this machine)
for /d %%D in ("%USERPROFILE%\.workbuddy\binaries\python\versions\*") do if exist "%%~fD\python.exe" set "WB_PY=%%~fD\python.exe"

rem 2) portable copy placed next to this file
if exist "%WB_ROOT%python\python.exe" set "WB_PY=%WB_ROOT%python\python.exe"

rem 3) per-user / system Python installs
if not defined WB_PY for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if exist "%%~fD\python.exe" set "WB_PY=%%~fD\python.exe"
if not defined WB_PY for /d %%D in ("C:\Python3*") do if exist "%%~fD\python.exe" set "WB_PY=%%~fD\python.exe"

rem 4) anything on PATH (last resort)
if not defined WB_PY for /f "delims=" %%P in ('where python.exe 2^>nul') do if not defined WB_PY set "WB_PY=%%P"

if not defined WB_PY exit /b 1
set "WB_PYW=%WB_PY:python.exe=pythonw.exe%"
if not exist "%WB_PYW%" set "WB_PYW=%WB_PY%"
exit /b 0
