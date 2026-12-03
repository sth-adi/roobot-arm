@echo off
rem Training mode: the controller moves a VIRTUAL arm (the real arm never moves). Open the user page, switch on Training, drive to a spot and press "Save here".
cd /d "%~dp0"
set "PY=%USERPROFILE%\anaconda3\python.exe"
if not exist "%PY%" set "PY=python"
start "Robot arm training (close this window to stop)" cmd /k ""%PY%" launch.py --controller"
