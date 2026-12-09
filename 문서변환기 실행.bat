@echo off
chcp 65001 >nul
setlocal
pushd "%~dp0"
if errorlevel 1 goto install
set "PYW=PDF로 바꾸기\.venv\Scripts\pythonw.exe"
if not exist "%PYW%" set "PYW=한글로 바꾸기\.venv\Scripts\pythonw.exe"
if not exist "%PYW%" goto install
start "" "%PYW%" "app\main.pyw"
popd
exit /b 0
:install
echo 아직 설치되지 않았습니다. 같은 폴더의 설치.bat을 먼저 실행하세요.
popd
pause
exit /b 1
