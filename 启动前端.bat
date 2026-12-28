@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONUNBUFFERED=1"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" goto setup
"%PY%" -c "import pymysql, dotenv, fastapi, uvicorn, langgraph" >nul 2>&1
if not errorlevel 1 goto launch
:setup
echo [GridAgent] Preparing the local Python environment...
uv sync --locked --extra mysql
if errorlevel 1 goto failed
:launch
"%PY%" -m gridagent.launch
if errorlevel 1 goto failed
popd
exit /b 0
:failed
echo [GridAgent] Startup failed. Check the message above.
popd
pause
exit /b 1
