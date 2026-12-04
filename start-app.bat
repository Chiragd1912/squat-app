@echo off
rem Double-click this file to start the Squat Form Checker.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo The Python setup folder .venv is missing. See README.md, "First-time setup".
  pause
  exit /b 1
)
rem Open the browser 3 seconds after the backend starts.
start "" cmd /c "timeout /t 3 >nul & start http://localhost:8000"
echo Starting the Squat Form Checker. Keep this window open while you use it.
.venv\Scripts\python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
pause
