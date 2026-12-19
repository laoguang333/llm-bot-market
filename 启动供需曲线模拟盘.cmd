@echo off
setlocal
title Local Market Simulator - Supply and Demand
pushd "%~dp0" || exit /b 1
python -B -X utf8 -m tools.trading_world play --execution curve --port 0 --open
set "result=%errorlevel%"
popd
if not "%result%"=="0" (
    echo Could not start the simulator. See docs/player.md.
    pause
    exit /b 1
)
endlocal & exit /b %result%
