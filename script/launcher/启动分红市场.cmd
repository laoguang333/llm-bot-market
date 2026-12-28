@echo off
setlocal
pushd "%~dp0..\.." || exit /b 1
python -B -m script demo %*
set "rc=%errorlevel%"
popd
if "%~1"=="" pause
exit /b %rc%
