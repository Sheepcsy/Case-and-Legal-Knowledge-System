@echo off
setlocal
pushd "%~dp0"
if errorlevel 1 exit /b 1

if /I "%~1"=="fusion" (
    set "CASE_SEARCH_PROVIDER=fusion"
    set "CASE_SEARCH_ALLOW_REMOTE=0"
)

powershell.exe -NoProfile -Command "$ErrorActionPreference='Stop'; $listeners=Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq 8000; foreach ($ownerId in ($listeners.OwningProcess | Sort-Object -Unique)) { $owner=Get-CimInstance Win32_Process -Filter ('ProcessId=' + $ownerId); if (!$owner -or $owner.CommandLine -notmatch '\buvicorn\s+backend\.main:app(?:\s|$)' -or $owner.Name -notmatch '^python(w|[0-9.]*)?\.exe$') { Write-Host ('Port 8000 is in use by another program (PID ' + $ownerId + ').'); exit 2 }; $process=Get-Process -Id $ownerId -ErrorAction Stop; if ($process.StartTime -gt $owner.CreationDate.AddSeconds(1)) { Write-Host 'Port ownership changed. Please retry.'; exit 2 }; Write-Host ('Stopping previous case library (PID ' + $ownerId + ')...'); Stop-Process -InputObject $process -ErrorAction Stop; if (!$process.WaitForExit(5000)) { Write-Host 'The previous process did not exit.'; exit 2 } }"
if errorlevel 1 goto failed

set "PYTHON_EXE=python"
if exist ".venv\Scripts\python.exe" set "PYTHON_EXE=.venv\Scripts\python.exe"
if exist "backend\.venv\Scripts\python.exe" if "%PYTHON_EXE%"=="python" set "PYTHON_EXE=backend\.venv\Scripts\python.exe"

"%PYTHON_EXE%" -c "from backend.main import app" >nul
if errorlevel 1 goto failed

echo Case library: http://127.0.0.1:8000
"%PYTHON_EXE%" -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
if errorlevel 1 goto failed
popd
exit /b 0

:failed
echo Startup failed. See the message above.
popd
pause
exit /b 1
