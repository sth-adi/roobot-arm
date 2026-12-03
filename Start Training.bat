@echo off
rem Practice mode: the controller moves a VIRTUAL arm (nothing real moves; use "Start Training (real arm).bat" to teach the real arm). Open the user page, switch on Training, drive to a spot and press "Save here".
cd /d "%~dp0"
set "PY=%USERPROFILE%\anaconda3\python.exe"
if not exist "%PY%" set "PY=python"
start "Robot arm training (close this window to stop)" cmd /k ""%PY%" launch.py --controller"
