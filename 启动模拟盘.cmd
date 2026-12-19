@echo off
setlocal
title Local Market Simulator
python -B -X utf8 "%~dp0tools\neural\player.py" --open
if errorlevel 1 (
    echo Could not start the simulator. See docs/player.md.
    pause
    exit /b 1
)
endlocal
