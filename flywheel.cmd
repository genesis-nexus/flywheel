@echo off
setlocal
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
set "PYTHONSAFEPATH=1"

rem Ask each interpreter its own version instead of trusting a name: `python3` can be an
rem alias for the Microsoft Store stub, while the real Python is only reachable as `py -3.13`.
if defined FLYWHEEL_PYTHON call :try "%FLYWHEEL_PYTHON%" ""
if not errorlevel 9009 exit /b %errorlevel%
call :try "py" "-3.15"
if not errorlevel 9009 exit /b %errorlevel%
call :try "py" "-3.14"
if not errorlevel 9009 exit /b %errorlevel%
call :try "py" "-3.13"
if not errorlevel 9009 exit /b %errorlevel%
call :try "py" "-3.12"
if not errorlevel 9009 exit /b %errorlevel%
call :try "py" "-3"
if not errorlevel 9009 exit /b %errorlevel%
call :try "python3" ""
if not errorlevel 9009 exit /b %errorlevel%
call :try "python" ""
if not errorlevel 9009 exit /b %errorlevel%

echo Flywheel needs Python 3.12 or newer, and no suitable Python was found. 1>&2
echo Install Python 3.12 or newer, then run this command again. 1>&2
exit /b 1

:try
"%~1" %~2 -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
if errorlevel 1 exit /b 9009
"%~1" %~2 -m cli %*
exit /b %errorlevel%
