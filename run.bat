@echo off
chcp 65001 >nul
cd /d %~dp0

if exist "venv\Scripts\pythonw.exe" (
  start "" "venv\Scripts\pythonw.exe" main.py
) else (
  echo 未找到 venv\，请先运行: python scripts\setup_venv.py
  pause
)
