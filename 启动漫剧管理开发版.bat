@echo off
chcp 65001 >nul
setlocal
if defined ZLY_NODE20_DIR set "PATH=%ZLY_NODE20_DIR%;%PATH%"
where node >nul 2>nul
if errorlevel 1 (
  echo Node.js 20+ is required. Install Node.js or set ZLY_NODE20_DIR.
  pause
  exit /b 1
)
node "%~dp0desktop-drama-manager\dev.mjs" %*
set "DRAMA_DEV_EXIT=%ERRORLEVEL%"
if not "%DRAMA_DEV_EXIT%"=="0" pause
exit /b %DRAMA_DEV_EXIT%
