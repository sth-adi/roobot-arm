@echo off
rem Training on the REAL arm: the controller's sticks move it through Sam's program (tools\sam\sam_arm.exe), and "Save here" on the user page stores where it is.
rem The arm must be at home when this starts. It holds the COM port, so close the Arduino IDE / serial monitor first. Keep clear of the arm.
cd /d "%~dp0"
set "PY=%USERPROFILE%\anaconda3\python.exe"
if not exist "%PY%" set "PY=python"
set "COMPORT=%~1"
if "%COMPORT%"=="" set /p COMPORT=Which COM port is the arm on (for example COM5)? 
start "Robot arm training (close this window to stop)" cmd /k ""%PY%" launch.py --exe "%~dp0tools\sam\sam_arm.exe" --exe-port %COMPORT% --exe-baud 115200 --train --controller"
timeout /t 6 /nobreak >nul
start "" "http://127.0.0.1:8000/"
