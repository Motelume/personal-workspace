@echo off
where py >nul 2>nul
if errorlevel 1 goto python
py -3 -X utf8 -B "%~dp0ws.py" %*
exit /b %errorlevel%
:python
python -X utf8 -B "%~dp0ws.py" %*
exit /b %errorlevel%
