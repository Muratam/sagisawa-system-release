@echo off
setlocal
set "NoDefaultCurrentDirectoryInExePath=1"
for %%i in ("%~dp0..\..\env\venv\Scripts\python.exe") do set "python=%%~fi"
if "%~1"=="install" goto own
if not exist "%python%" goto own
"%python%" -E -X utf8 -B "%~dp0main.py" %*
exit /b %errorlevel%
:own
py -V:3.14 -E -X utf8 -B "%~dp0main.py" %*
