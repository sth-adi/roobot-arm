@echo off
rem Same as the other launchers, but the real arm is driven through Sam's program (tools\sam\sam_arm.exe).
rem It holds the COM port, so close the Arduino IDE / serial monitor first. Output starts SAFE.
cd /d "%~dp0"
set "PY=%USERPROFILE%\anaconda3\python.exe"
if not exist "%PY%" set "PY=python"
set "COMPORT=%~1"
if "%COMPORT%"=="" set /p COMPORT=Which COM port is the arm on (for example COM5)? 
start "Robot arm (close this window to stop everything)" cmd /k ""%PY%" launch.py --no-open --exe "%~dp0tools\sam\sam_arm.exe" --exe-port %COMPORT% --exe-baud 115200"
echo Starting... opening the user page and the AI monitor in a few seconds.
timeout /t 6 /nobreak >nul
start "" "http://127.0.0.1:8000/"
start "" "http://127.0.0.1:8765/#/arm"
