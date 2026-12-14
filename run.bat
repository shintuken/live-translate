@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo [1/3] Chua co moi truong .venv. Dang kiem tra Python...
    set "PY_CMD="
    python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
    if not errorlevel 1 (
        set "PY_CMD=python"
    ) else (
        py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
        if not errorlevel 1 set "PY_CMD=py -3"
    )

    if "%PY_CMD%"=="" (
        echo [LOI] May nay chua cai Python 3.10+ hoac chua them vao PATH!
        echo Hay tai Python tai: https://www.python.org/downloads/
        echo Nho tick chon "Add Python to PATH" khi cai dat.
        pause
        exit /b 1
    )

    echo [2/3] Dang tao moi truong ao .venv...
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo [LOI] Khong tao duoc .venv.
        pause
        exit /b 1
    )

    echo [3/3] Dang cai dat thu vien tu requirements.txt ^(chi lam 1 lan dau^)...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\pip.exe" install -r requirements.txt
    if errorlevel 1 (
        echo [LOI] Cai dat thu vien that bai. Hay kiem tra mang roi chay lai run.bat.
        pause
        exit /b 1
    )
)

if not exist "config.json" (
    if exist "config.example.json" copy /Y "config.example.json" "config.json" >nul
)

start "" ".venv\Scripts\pythonw.exe" main.py
exit /b 0
