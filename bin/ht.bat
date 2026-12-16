@echo off
rem HillTools command line launcher.
rem scripts\setup_cli.py adds this folder to the user PATH so you can type ht anywhere.
rem
rem Why only bin\ and not the project root: with Python installed, PATHEXT
rem includes .PY, so cli.py / main.py / app_config.py would all become commands.
rem Comments here are ASCII on purpose -- cmd.exe reads this file byte by byte
rem after chcp 65001, and non-ASCII inside rem/parens gets mangled into commands.
chcp 65001 >nul
setlocal

rem %~dp0 ends with a backslash; for normalizes away the \.. part
for %%i in ("%~dp0..") do set "ROOT=%%~fi"
set "PY=%ROOT%\venv\Scripts\python.exe"
set "PYW=%ROOT%\venv\Scripts\pythonw.exe"
rem Tell the help text to print "ht" instead of "python main.py"
set "HILLTOOLS_CLI=ht"

if not exist "%PYW%" (
  echo [ERROR] venv not found: %ROOT%\venv
  echo         Run this first: python scripts\setup_venv.py
  exit /b 1
)

rem Text-only flags must stay in this console: pythonw has no console, so the
rem output would go to a popup that cannot be copied or piped.
if "%~1"=="--help" goto console
if "%~1"=="-h"     goto console
if "%~1"=="-?"     goto console
if "%~1"=="/?"     goto console
if "%~1"=="--list" goto console
if "%~1"=="-l"     goto console

rem GUI: hand off to _launch.py, which starts main.py with CREATE_NO_WINDOW.
rem
rem Why not just "start pythonw main.py": this venv was built by uv, and its
rem Scripts\pythonw.exe is a 45KB launcher stub that re-execs the base
rem interpreter as python.exe (a console-subsystem binary) -- so Windows pops
rem up an extra black console window. _launch.py works around that; see the
rem comment at the top of that file for the two approaches that did NOT work.
rem
rem Deliberately NOT cd-ing into the project: ht runs in any directory and
rem changing cwd would surprise the user. main.py is launched by absolute path,
rem so sys.path[0] is the project root and imports resolve fine.
start "" /b "%PY%" "%ROOT%\bin\_launch.py" "%ROOT%" %*
exit /b 0

:console
"%PY%" "%ROOT%\main.py" %*
exit /b %errorlevel%
