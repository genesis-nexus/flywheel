@echo off
setlocal
where py.exe >nul 2>&1
if errorlevel 1 goto python
py -3 "%~dp0scripts\dev.py" %*
exit /b %errorlevel%

:python
where python.exe >nul 2>&1
if errorlevel 1 goto missing
python "%~dp0scripts\dev.py" %*
exit /b %errorlevel%

:missing
echo Install Python 3.12 or newer, then run this command again. 1>&2
exit /b 1
