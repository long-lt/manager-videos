@echo off
rem Bam dup file nay tren Windows.
rem Lan dau: tu kiem tra/cai Python + FFmpeg + thu vien (.venv).
rem Cac lan sau: mo thang Bang dieu khien Web tai http://127.0.0.1:8765
setlocal enableextensions
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
if exist .setup_done goto run

echo == Lan dau chay: kiem tra va cai dat moi truong (Python + FFmpeg) ==
set NEED=0
where winget >nul 2>nul
if errorlevel 1 set HAVE_WINGET=0
if not errorlevel 1 set HAVE_WINGET=1

where ffmpeg >nul 2>nul
if errorlevel 1 call :install Gyan.FFmpeg ffmpeg

set PY=
py -3 -c "import sys" >nul 2>nul
if not errorlevel 1 set PY=py -3
if not defined PY (
  python -c "import sys" >nul 2>nul
  if not errorlevel 1 set PY=python
)
if not defined PY call :install Python.Python.3.12 Python

if "%NEED%"=="1" goto restart

%PY% -m venv .venv
if errorlevel 1 goto fail
.venv\Scripts\python -m pip install --quiet --upgrade pip
.venv\Scripts\python -m pip install --quiet -r requirements.txt
if errorlevel 1 goto fail
echo ok> .setup_done
echo == Cai dat xong ==

:run
echo == Dang khoi dong Bang dieu khien Web (Ctrl+C de dung) ==
.venv\Scripts\python render.py web
echo.
pause
exit /b 0

:install
if "%HAVE_WINGET%"=="0" (
  echo Thieu %2 va may khong co winget. Hay cai %2 thu cong roi chay lai file nay.
  pause
  exit 1
)
echo Dang cai %2 ...
winget install -e --id %1 --accept-package-agreements --accept-source-agreements
set NEED=1
exit /b 0

:restart
echo.
echo Da cai them cac thanh phan. HAY DONG CUA SO NAY va bam dup lai Chem_Windows.bat de tiep tuc.
pause
exit /b 0

:fail
echo.
echo LOI trong luc cai dat. Kiem tra ket noi internet roi chay lai file nay.
pause
exit /b 1
