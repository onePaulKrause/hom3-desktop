@echo off
REM HOM3 launcher (Windows): double-click me.
REM First run: builds the environment. Every run after: just launches.
cd /d "%~dp0"
REM Started from PowerShell 7, this would point Windows PowerShell at the wrong modules
set "PSModulePath="
if not exist "scripts\install_windows.ps1" (
  echo HOM3 is still inside its zip file. Close this window, right-click the zip,
  echo choose Extract All, open the HOM3 folder that appears, and run HOM3.cmd there.
  pause
  exit /b 1
)
set "HOM3_SETUP="
if not exist ".venv" set "HOM3_SETUP=1"
if exist "setup-not-finished.txt" set "HOM3_SETUP=1"
if defined HOM3_SETUP (
  echo First launch - setting up HOM3 ^(one time, a few minutes^)...
  powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\install_windows.ps1" -FromLauncher
  if errorlevel 1 ( pause & exit /b 1 )
)
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\run.ps1" -Open
pause
