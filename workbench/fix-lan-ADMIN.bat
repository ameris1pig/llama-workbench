@echo off
setlocal
net session >nul 2>&1
if errorlevel 1 (
  echo Requesting administrator rights ...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)

echo ============================================================
echo  LLM workbench - open ports to the whole LAN
echo  (RemoteIP changed from LocalSubnet to Any)
echo ============================================================
echo.
echo  This machine:
ipconfig | findstr /i "IPv4"
echo.
echo  Recreating inbound rules with RemoteIP=Any ...
netsh advfirewall firewall delete rule name="llama-workbench-8090" >nul 2>&1
netsh advfirewall firewall delete rule name="llama-api-8080-8083" >nul 2>&1
netsh advfirewall firewall add rule name="llama-workbench-8090" dir=in action=allow protocol=TCP localport=8090 profile=any remoteip=any >nul
netsh advfirewall firewall add rule name="llama-api-8080-8083" dir=in action=allow protocol=TCP localport=8080-8083 profile=any remoteip=any >nul
echo   done.
echo.
echo  Enabling dropped-packet log ...
netsh advfirewall set allprofiles logging droppedconnections enable >nul 2>&1
echo   %systemroot%\system32\LogFiles\Firewall\pfirewall.log
echo.
echo  Current 8090 rule:
netsh advfirewall firewall show rule name="llama-workbench-8090"
echo.
echo ------------------------------------------------------------
echo  LAN addresses of THIS computer (not a fixed example):
for /f "delims=" %%a in ('powershell -NoProfile -Command "(Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' }).IPAddress"') do (
  echo    http://%%a:8090/          workbench
  echo    http://%%a:8080/v1/models model API
)
echo ------------------------------------------------------------
pause
