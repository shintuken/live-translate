@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo Khong tim thay .venv. Hay chay lenh cai dat truoc.
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" main.py
exit /b 0
