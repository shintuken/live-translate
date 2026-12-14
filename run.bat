@echo off
setlocal EnableExtensions
cd /d "%~dp0"

:: ============================================================================
:: Live Translate - All-in-One Installer & Launcher
:: Tu dong kiem tra & cai dat: Python 3.12, .venv, RapidOCR (ONNX), PySide6,
:: SQLite (co san trong Python), VC++ Runtime (neu thieu) -> roi tu chay app.
:: ============================================================================

if exist ".venv\Scripts\pythonw.exe" if exist ".venv\.installed_ok" goto :LAUNCH

title Live Translate - Dang tu dong cai dat moi truong...
echo ============================================================
echo   LIVE TRANSLATE - TU DONG CAI DAT MOI TRUONG (CHI 1 LAN)
echo ============================================================
echo.

:FIND_PYTHON
set "PY_CMD="

:: 1. Kiem tra python trong PATH (tranh Microsoft Store stub)
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=python"
    goto :PYTHON_READY
)

:: 2. Kiem tra Python Launcher (py -3)
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=py -3"
    goto :PYTHON_READY
)

:: 3. Kiem tra cac duong dan cai dat pho bien cua Python 3.10 - 3.13
for %%P in (
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
    "%ProgramFiles%\Python312\python.exe"
    "%ProgramFiles%\Python313\python.exe"
    "%ProgramFiles%\Python311\python.exe"
) do (
    if exist "%%~P" (
        "%%~P" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
        if not errorlevel 1 (
            set "PY_CMD=%%~P"
            goto :PYTHON_READY
        )
    )
)

:INSTALL_PYTHON
echo [1/4] Khong tim thay Python 3.10+. Dang tu dong tai va cai Python 3.12...
where winget >nul 2>&1
if not errorlevel 1 (
    winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements --silent
    if not errorlevel 1 goto :RECHECK_PYTHON
)

echo       Dang tai bo cai Python 3.12 truc tiep tu python.org...
set "PY_INSTALLER=%TEMP%\python-3.12.10-amd64.exe"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' -OutFile '%PY_INSTALLER%'"
if errorlevel 1 (
    echo [LOI] Khong tai duoc Python 3.12. Hay kiem tra mang hoac cai thu cong tu https://www.python.org/downloads/
    goto :FAIL
)

echo       Dang cai dat Python 3.12 (vui long doi 1-2 phut)...
"%PY_INSTALLER%" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0
del /f /q "%PY_INSTALLER%" >nul 2>&1

:RECHECK_PYTHON
for %%P in (
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%ProgramFiles%\Python312\python.exe"
) do (
    if exist "%%~P" (
        set "PY_CMD=%%~P"
        goto :PYTHON_READY
    )
)
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=python"
    goto :PYTHON_READY
)
echo [LOI] Da thu cai Python 3.12 nhung chua nhan dien duoc. Hay dong cua so nay va mo lai run.bat.
goto :FAIL

:PYTHON_READY
echo [1/4] Da san sang Python: %PY_CMD%

if not exist ".venv\Scripts\python.exe" (
    echo [2/4] Dang tao moi truong ao .venv...
    "%PY_CMD%" -m venv .venv >nul 2>&1
    if errorlevel 1 (
        %PY_CMD% -m venv .venv
    )
    if errorlevel 1 (
        echo [LOI] Khong tao duoc moi truong ao .venv.
        goto :FAIL
    )
) else (
    echo [2/4] Da co thu muc .venv.
)

echo [3/4] Dang cai dat thu vien (PySide6, RapidOCR, ONNX, OpenCV, mss, httpx)...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\pip.exe" install -r requirements.txt
if errorlevel 1 (
    echo [LOI] Cai dat thu vien that bai. Hay kiem tra ket noi mang roi chay lai run.bat.
    goto :FAIL
)

echo [4/4] Dang kiem tra OCR, SQLite va giao dien PySide6...
".venv\Scripts\python.exe" -c "import sqlite3, mss, httpx, PySide6; from rapidocr_onnxruntime import RapidOCR; RapidOCR(use_cls=False)" >nul 2>&1
if errorlevel 1 (
    echo       Phat hien thieu Visual C++ Runtime cho ONNX/OCR. Dang tu dong cai dat...
    where winget >nul 2>&1
    if not errorlevel 1 (
        winget install -e --id Microsoft.VCRedist.2015+.x64 --accept-package-agreements --accept-source-agreements --silent
    ) else (
        set "VC_INSTALLER=%TEMP%\vc_redist.x64.exe"
        powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri 'https://aka.ms/vs/17/release/vc_redist.x64.exe' -OutFile '%VC_INSTALLER%'"
        "%VC_INSTALLER%" /install /quiet /norestart
        del /f /q "%VC_INSTALLER%" >nul 2>&1
    )
    ".venv\Scripts\python.exe" -c "import sqlite3, mss, httpx, PySide6; from rapidocr_onnxruntime import RapidOCR; RapidOCR(use_cls=False)"
    if errorlevel 1 (
        echo [LOI] Kiem tra OCR/PySide6 van loi. Hay thu khoi dong lai may roi mo lai run.bat.
        goto :FAIL
    )
)

echo ok > ".venv\.installed_ok"
echo.
echo Hoan tat cai dat! Dang khoi dong Live Translate...
echo.

:LAUNCH
if not exist "config.json" (
    if exist "config.example.json" copy /Y "config.example.json" "config.json" >nul
)
start "" ".venv\Scripts\pythonw.exe" main.py
exit /b 0

:FAIL
echo.
pause
exit /b 1
