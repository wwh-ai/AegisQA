@echo off
chcp 65001 >nul 2>&1
setlocal

cd /d "%~dp0"

if not exist "apps\desktop_app.py" (
    echo [ERROR] apps\desktop_app.py not found.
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

"%PYTHON_EXE%" -m apps.desktop_app
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] Desktop app exited with code %EXIT_CODE%. See messages above.
    pause
)

endlocal
