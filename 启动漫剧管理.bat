@echo off
chcp 65001 >nul
set "DRAMA_CLIENT=%~dp0desktop-drama-manager\tmp\target-build\release\zly-drama-manager.exe"
if not exist "%DRAMA_CLIENT%" (
  echo 尚未构建桌面程序，请先运行 desktop-drama-manager\build.ps1，或安装发布包。
  pause
  exit /b 1
)
start "" "%DRAMA_CLIENT%"
