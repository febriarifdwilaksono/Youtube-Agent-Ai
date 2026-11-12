@echo off
REM Run AutoVid without Docker on Windows (needs Python 3.11+ and FFmpeg in PATH).
cd /d "%~dp0"
if not exist .venv (
  echo First run: installing... this takes a few minutes.
  py -3 -m venv .venv || goto :nopython
  .venv\Scripts\python -m pip install -q -r requirements.txt
)
if not exist .env copy .env.example .env >nul
set PYTHONPATH=src
set PYTHONIOENCODING=utf-8
start "AutoVid Worker" .venv\Scripts\python -m autovid.worker
start "AutoVid Dashboard" .venv\Scripts\python -m streamlit run ui/app.py --server.address 127.0.0.1
timeout /t 5 >nul
start http://localhost:8501
echo AutoVid is running. Close the two black windows to stop it.
exit /b 0
:nopython
echo Python not found. Install it from https://www.python.org/downloads/ (tick "Add to PATH").
pause
