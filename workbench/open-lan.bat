@echo off
rem ============================================================
rem  Let other computers on the same LAN reach:
rem    - the workbench page  (TCP 8090)
rem    - the model APIs      (TCP 8080-8085)
rem
rem  Rules are limited to the local subnet and cover all three
rem  Windows network profiles (domain / private / public), because
rem  a home adapter is often classified as "Public".
rem
rem  Needs administrator rights: this file re-launches itself
rem  elevated through a UAC prompt.
rem ============================================================
setlocal
chcp 65001 >nul
title llama-workbench LAN access

net session >nul 2>&1
if errorlevel 1 (
  echo Asking for administrator rights ^(UAC prompt^)...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b 0
)

echo.
echo   Active Windows network profile for this adapter:
for /f "delims=" %%c in ('powershell -NoProfile -Command "(Get-NetConnectionProfile).NetworkCategory"') do echo       %%c
echo   (Old rules with profile=private,domain do NOT apply when this says Public.)
echo.
echo   Adding inbound rules (local subnet only, all profiles)...
echo.

netsh advfirewall firewall delete rule name="llama-workbench-8090" >nul 2>&1
netsh advfirewall firewall add rule name="llama-workbench-8090" dir=in action=allow protocol=TCP localport=8090 remoteip=localsubnet profile=domain,private,public
echo.

netsh advfirewall firewall delete rule name="llama-api-8080-8083" >nul 2>&1
netsh advfirewall firewall add rule name="llama-api-8080-8083" dir=in action=allow protocol=TCP localport=8080-8083 remoteip=localsubnet profile=domain,private,public
echo.

rem  2026-12-24: 8084/8085 kept open for future catalog entries.
netsh advfirewall firewall delete rule name="llama-api-8084-8085" >nul 2>&1
netsh advfirewall firewall add rule name="llama-api-8084-8085" dir=in action=allow protocol=TCP localport=8084-8085 remoteip=localsubnet profile=domain,private,public
echo.

echo   ------------------------------------------------------------
echo   Verifying the resulting rules:
echo   (the profile line must include the active profile shown above)
netsh advfirewall firewall show rule name="llama-workbench-8090"
netsh advfirewall firewall show rule name="llama-api-8080-8083"
netsh advfirewall firewall show rule name="llama-api-8084-8085"
echo.
echo   Done. From another computer on the same subnet open:
echo.
for /f "delims=" %%a in ('powershell -NoProfile -Command "(Get-NetIPAddress -AddressFamily IPv4 ^| Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' }).IPAddress"') do (
  echo       http://%%a:8090/
)
echo.
echo   Model API base URL from that machine:
echo       http://^<same-ip^>:8080/v1    (8081-8085 for the other models)
echo.
echo   If it still does not open, check that both machines are on the
echo   same subnet as the address printed above, and that no third-party
echo   firewall or VPN is intercepting the traffic.
echo   ------------------------------------------------------------
echo.
pause
exit /b 0
