@echo off
cd /d "%~dp0apps\desktop"
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'pythonw.exe' -or $_.Name -eq 'python.exe') -and $_.CommandLine -match 'main\.py' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>nul
timeout /t 1 /nobreak >nul
where pythonw >nul 2>nul
if %errorlevel%==0 (
  start "" pythonw main.py
) else (
  start "" python main.py
)
