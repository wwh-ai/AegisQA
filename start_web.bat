@echo off
chcp 65001 >nul 2>&1
setlocal

cd /d "%~dp0"

if not exist "apps\web_app.py" (
    echo [ERROR] apps\web_app.py not found.
    echo Please put this file in the AegisQA project root.
    pause
    exit /b 1
)

set "PYTHON_EXE=python"
where python >nul 2>&1
if not errorlevel 1 goto run

set "PYTHON_EXE=py"
where py >nul 2>&1
if not errorlevel 1 goto run

echo [ERROR] Python not found in PATH.
echo Install Python or add it to PATH, then run this file again.
pause
exit /b 1

:run
set PYTHONIOENCODING=utf-8

echo ============================================================
echo  AegisQA - Web UI
echo  Identities : alice / bob / teacher  (default alice)
echo  URL        : http://127.0.0.1:8765/
echo  Stop       : Ctrl+C, or just close this window
echo ============================================================
echo.

start "" /b powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:8765/'"

"%PYTHON_EXE%" -m apps.web_app --user alice --user bob --user teacher
set "EXIT_CODE=%ERRORLEVEL%"

echo.
if not "%EXIT_CODE%"=="0" echo [ERROR] Service exited with code %EXIT_CODE%. See messages above.
echo Press any key to close this window.
pause >nul

endlocal
