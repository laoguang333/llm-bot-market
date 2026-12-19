@echo off
setlocal
title Local Market Simulator - Behavioral Traders
pushd "%~dp0" || exit /b 1
python -B -X utf8 -m tools.trading_world play --execution curve --crowd --operator ambush --port 0 --open
set "result=%errorlevel%"
popd
if not "%result%"=="0" (
    echo Could not start the simulator. See docs/player.md.
    pause
    exit /b 1
)
endlocal & exit /b %result%
