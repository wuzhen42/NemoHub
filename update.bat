@echo off
set "SRC=%~1"
set "DST=%~2"

if "%SRC%"=="" exit /b 1
if "%DST%"=="" exit /b 1
if not exist "%DST%\NemoHub.exe" exit /b 1

xcopy /e /i /y /q "%SRC%\*" "%DST%\" || exit /b 1
start "" "%DST%\NemoHub.exe"
exit /b 0
