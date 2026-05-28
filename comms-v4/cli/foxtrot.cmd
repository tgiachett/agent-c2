@echo off
setlocal
where python >nul 2>nul
if %ERRORLEVEL%==0 (
  python "%~dp0foxtrot" %*
  exit /b %ERRORLEVEL%
)
py -3 "%~dp0foxtrot" %*
exit /b %ERRORLEVEL%
