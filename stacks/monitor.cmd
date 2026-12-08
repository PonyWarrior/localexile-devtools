@echo off
rem Starts the read-only stack monitor (if not already running) and opens it in the browser.
rem Optional argument: the port (default: [monitor] port in devtools.toml). Interpreter: %PYTHON% (no spaces in its path) or python.
setlocal
set PY=%PYTHON%
if "%PY%"=="" set PY=python
set PORT=%1
if "%PORT%"=="" for /f "usebackq delims=" %%p in (`%PY% -c "import sys; sys.path.insert(0, r'%~dp0..'); import devtools_config; print(devtools_config.load()['monitor']['port'])"`) do set PORT=%%p
if "%PORT%"=="" set PORT=8765
powershell -NoProfile -Command "if (-not (Test-NetConnection 127.0.0.1 -Port %PORT% -InformationLevel Quiet -WarningAction SilentlyContinue)) { Start-Process '%PY%' -ArgumentList '\"%~dp0monitor.py\" --port %PORT%' -WindowStyle Hidden }"
timeout /t 2 >nul
start "" http://127.0.0.1:%PORT%/
