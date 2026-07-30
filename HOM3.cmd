@echo off
REM HOM3 launcher (Windows) — double-click me.
REM First run: builds the environment. Every run after: just launches.
cd /d "%~dp0"
if not exist ".venv" (
  echo First launch - setting up HOM3 ^(one time, a few minutes^)...
  powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\install_windows.ps1" -FromLauncher
  if errorlevel 1 ( pause & exit /b 1 )
)
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\run.ps1"
pause
