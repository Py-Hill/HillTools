@echo off
chcp 65001 >nul
cd /d %~dp0

echo ============================================
echo   HillTools 打包脚本 (PyInstaller)
echo ============================================
echo.

set "PY=venv\Scripts\python.exe"
if exist "%PY%" (
  echo [环境] 使用项目虚拟环境 %PY%
) else (
  set "PY=python"
  echo [环境] 未找到 venv\，改用系统 python
  echo        建议先运行: python scripts\setup_venv.py
)
echo.

"%PY%" -m PyInstaller ^
  --noconfirm ^
  --clean ^
  --onefile ^
  --windowed ^
  --name HillTools ^
  --hidden-import wmi ^
  --hidden-import win32com.client ^
  --hidden-import pythoncom ^
  --hidden-import win32gui ^
  --hidden-import win32con ^
  --hidden-import win32service ^
  --hidden-import win32serviceutil ^
  --hidden-import PyQt5.sip ^
  --hidden-import segno ^
  --hidden-import zxingcpp ^
  --hidden-import PIL.Image ^
  --hidden-import winsdk ^
  --hidden-import winsdk.windows.media.ocr ^
  --hidden-import winsdk.windows.graphics.imaging ^
  --hidden-import winsdk.windows.storage.streams ^
  --collect-submodules winsdk ^
  --paths . ^
  --collect-submodules tools ^
  --collect-submodules Crypto ^
  --collect-submodules gmssl ^
  --collect-submodules PIL ^
  --exclude-module tkinter ^
  --exclude-module matplotlib ^
  --exclude-module numpy ^
  --exclude-module pandas ^
  --exclude-module scipy ^
  --exclude-module cv2 ^
  --exclude-module pyzbar ^
  --exclude-module PyQt5.QtWebEngineWidgets ^
  main.py

echo.
if exist "dist\HillTools.exe" (
  echo [OK] 打包完成: dist\HillTools.exe
  echo      单文件，直接拷贝这一个 exe 即可分发。
  echo      首次启动会解压到临时目录，比之后慢几秒。
) else (
  echo [FAIL] 打包失败，请检查上面的输出。
)
pause
