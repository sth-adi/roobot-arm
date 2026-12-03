@echo off
rem Starts the app but the arm is driven through a FAKE stand-in for Sam's exe (nothing real moves). Use when you do not have the real arm or his exe.
rem Starts everything, then opens the user page.
cd /d "%~dp0..\.."
set "PY=%USERPROFILE%\anaconda3\python.exe"
if not exist "%PY%" set "PY=python"
start "Robot arm (close this window to stop everything)" cmd /k ""%PY%" launch.py --no-open --fake-exe"
echo Starting... opening the user page in a few seconds.
timeout /t 6 /nobreak >nul
start "" "http://127.0.0.1:8000/"
