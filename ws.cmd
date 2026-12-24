@echo off
py -3 -I -B -c "import sys;sys.exit(sys.version_info < (3,11))" >nul 2>nul
if errorlevel 1 goto python
py -3 -X utf8 -B "%~dp0ws.py" %*
exit /b %errorlevel%
:python
python -X utf8 -B "%~dp0ws.py" %*
exit /b %errorlevel%
