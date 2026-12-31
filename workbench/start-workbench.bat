@echo off
rem ============================================================
rem  Local LLM workbench launcher
rem  Finds a real Python 3 interpreter, starts server.py,
rem  waits until /api/health answers, then opens the page.
rem  (The Microsoft Store "python.exe" alias is NOT a real
rem   interpreter, so every candidate is executed and verified.)
rem ============================================================
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "WBPORT=8090"
set "LOGFILE=%~dp0..\logs\workbench\backend.log"

rem ---------- already listening? ----------
netstat -ano | findstr ":%WBPORT% " | findstr "LISTENING" >nul 2>&1
if %errorlevel%==0 (
  echo Backend already listening on %WBPORT%. Opening page...
  start "" http://127.0.0.1:%WBPORT%/
  exit /b 0
)

rem ---------- locate python ----------
set "PYEXE="
set "PYARG="
if exist "%~dp0..\python\python.exe" set "PYEXE=%~dp0..\python\python.exe"

rem 1) standalone per-user install (python.org) - PREFERRED, survives WorkBuddy updates
for /f "delims=" %%D in ('dir /b /ad /o-n "%LOCALAPPDATA%\Programs\Python" 2^>nul') do (
  if not defined PYEXE if exist "%LOCALAPPDATA%\Programs\Python\%%D\python.exe" set "PYEXE=%LOCALAPPDATA%\Programs\Python\%%D\python.exe"
)
rem 2) machine-wide install
for /f "delims=" %%D in ('dir /b /ad /o-n "%ProgramFiles%\Python3*" 2^>nul') do (
  if not defined PYEXE if exist "%ProgramFiles%\%%D\python.exe" set "PYEXE=%ProgramFiles%\%%D\python.exe"
)
rem 3) bundled with WorkBuddy (fallback only - may be removed on upgrade)
for /f "delims=" %%D in ('dir /b /ad /o-n "%USERPROFILE%\.workbuddy\binaries\python\versions" 2^>nul') do (
  if not defined PYEXE if exist "%USERPROFILE%\.workbuddy\binaries\python\versions\%%D\python.exe" set "PYEXE=%USERPROFILE%\.workbuddy\binaries\python\versions\%%D\python.exe"
)
rem 4) py launcher
if not defined PYEXE if exist "%SystemRoot%\py.exe" ( set "PYEXE=%SystemRoot%\py.exe" & set "PYARG=-3" )
rem 5) python on PATH - skip the Microsoft Store stub directory entirely
for /f "delims=" %%P in ('where python 2^>nul ^| findstr /i /v "WindowsApps"') do (
  if not defined PYEXE set "PYEXE=%%P"
)
if not defined PYEXE goto :nopython

"%PYEXE%" %PYARG% -c "import sys;sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>&1
if errorlevel 1 goto :nopython

echo Starting backend with: "%PYEXE%" %PYARG%
start "llama-workbench-backend" /min "%PYEXE%" %PYARG% server.py %WBPORT%

"%PYEXE%" %PYARG% server.py --health %WBPORT% 30
if errorlevel 1 goto :failed

start "" http://127.0.0.1:%WBPORT%/
echo.
echo   Console   : http://127.0.0.1:%WBPORT%/
echo   Select model, GPU and context (256K/512K/1M) in the page before starting.
echo   Backend   : minimized window "llama-workbench-backend" ^(close it to stop^)
echo   Log       : %LOGFILE%
echo.
timeout /t 3 >nul
exit /b 0

:failed
echo.
echo   [ERROR] Backend did not answer on 127.0.0.1:%WBPORT% within 30s.
echo   Log: %LOGFILE%
echo.
if exist "%LOGFILE%" start "" notepad "%LOGFILE%"
pause
exit /b 1

:nopython
echo.
echo   [ERROR] No usable Python 3.8+ interpreter found.
echo.
echo   Looked for:
  echo     %LOCALAPPDATA%\Programs\Python\*\python.exe
  echo     %ProgramFiles%\Python3*\python.exe
  echo     %USERPROFILE%\.workbuddy\binaries\python\versions\*\python.exe  ^(fallback^)
  echo     %SystemRoot%\py.exe -3
  echo     python.exe on PATH
echo.
echo   Note: the "python.exe" in WindowsApps is a Microsoft Store stub,
echo         not a real interpreter - it cannot run this server.
echo.
echo   Fix: install Python 3 from https://www.python.org/downloads/
echo        and tick "Add python.exe to PATH" during setup.
echo.
pause
exit /b 1
