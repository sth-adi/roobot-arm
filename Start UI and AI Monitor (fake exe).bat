@echo off
rem Same, but the arm is driven through a FAKE stand-in for Sam's exe (nothing real moves; the dashboard shows the virtual twin). Use when you do not have the real arm or his exe.
rem Starts everything, then opens TWO browser tabs: the user page and the AI monitoring dashboard.
rem Output starts SAFE: nothing moves the real arm until you press ARM in the dashboard.
cd /d "%~dp0"
set "PY=%USERPROFILE%\anaconda3\python.exe"
if not exist "%PY%" set "PY=python"
start "Robot arm (close this window to stop everything)" cmd /k ""%PY%" launch.py --no-open --fake-exe"
echo Starting... opening the user page and the AI monitor in a few seconds.
timeout /t 6 /nobreak >nul
start "" "http://127.0.0.1:8000/"
start "" "http://127.0.0.1:8765/#/arm"
