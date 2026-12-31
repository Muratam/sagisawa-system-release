@echo off
setlocal
set "python=%~dp0..\..\..\..\env\venv\Scripts\python.exe"
if not exist "%python%" exit /b 9
"%python%" -E -s -X utf8 -B "%~dp0host.py"
exit /b %errorlevel%
