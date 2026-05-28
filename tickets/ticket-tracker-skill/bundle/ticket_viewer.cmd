@echo off
setlocal
where python >nul 2>nul
if %ERRORLEVEL%==0 (
  python "%~dp0ticket_viewer.py" %*
  exit /b %ERRORLEVEL%
)
py -3 "%~dp0ticket_viewer.py" %*
exit /b %ERRORLEVEL%
