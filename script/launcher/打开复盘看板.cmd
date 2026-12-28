@echo off
setlocal
pushd "%~dp0..\.." || exit /b 1
if "%~1"=="" (
    python -B -m script board --latest --open
) else (
    python -B -m script board --open %*
)
set "rc=%errorlevel%"
popd
if not "%rc%"=="0" pause
exit /b %rc%
