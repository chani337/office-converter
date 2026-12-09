@echo off
chcp 65001 >nul
setlocal
title 문서변환기 설치
pushd "%~dp0"
if errorlevel 1 goto folderfail
if not exist "app\install.ps1" goto folderfail
echo.
echo  문서변환기 설치
echo  - Python이 없으면 프로그램 폴더 안에 자동으로 설치합니다. (관리자 권한 불필요)
echo  - 처음 설치는 인터넷 연결이 필요하고 5~10분 정도 걸릴 수 있어요.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "app\install.ps1"
set "RESULT=%ERRORLEVEL%"
popd
echo.
pause
exit /b %RESULT%
:folderfail
echo 프로그램 폴더에 접근할 수 없습니다. ZIP을 [전체 압축 풀기] 한 뒤 다시 실행하세요.
pause
exit /b 1
