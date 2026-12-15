@echo off
setlocal
cd /d "%~dp0"
if exist "%~dp0TunnelDesk.exe" (
  start "" "%~dp0TunnelDesk.exe"
  exit /b 0
)
where pythonw >nul 2>nul
if %errorlevel% equ 0 (
  start "" pythonw "%~dp0TunnelDesk.py"
) else (
  start "" pyw "%~dp0TunnelDesk.py"
)
endlocal
