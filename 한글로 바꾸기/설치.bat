@echo off
chcp 65001 >nul
setlocal
pushd "%~dp0"
if errorlevel 1 goto folderfail
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PY="
rem 상위 폴더 설치.bat이 자동 설치한 Python을 먼저 사용한다.
if exist "..\.python\python.exe" set "PY=..\.python\python.exe"
if defined PY goto run
py -3 -c "import sys; assert sys.version_info >= (3,10)" >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if defined PY goto run
python -c "import sys; assert sys.version_info >= (3,10)" >nul 2>nul
if not errorlevel 1 set "PY=python"
if defined PY goto run
echo Python을 찾지 못했습니다.
echo 상위 폴더의 설치.bat을 실행하면 Python까지 자동으로 설치됩니다.
popd
pause
exit /b 1
:run
%PY% -u bootstrap.py --install-only
set "RESULT=%ERRORLEVEL%"
popd
pause
exit /b %RESULT%
:folderfail
echo 폴더에 접근할 수 없습니다. ZIP을 전체 압축 해제 후 실행하세요.
pause
exit /b 1
