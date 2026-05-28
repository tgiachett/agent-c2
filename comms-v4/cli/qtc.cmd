@echo off
setlocal
where python >nul 2>nul
if %ERRORLEVEL%==0 (
  python "%~dp0qtc" %*
  exit /b %ERRORLEVEL%
)
py -3 "%~dp0qtc" %*
exit /b %ERRORLEVEL%
