@echo off
setlocal
cd /d "%~dp0"
if exist "python\python.exe" (
  "python\python.exe" workbench\make_client.py
) else (
  python workbench\make_client.py
)
pause
