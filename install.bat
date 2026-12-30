@echo off
rem Short Drama Pipeline installer launcher.
rem Pure ASCII + CRLF on purpose: cmd on Chinese Windows reads .bat as GBK.
setlocal
cd /d "%~dp0"

where powershell >nul 2>nul
if errorlevel 1 (
    echo [ERROR] powershell.exe not found. Windows 10/11 ship it by default.
    echo         Check that C:\Windows\System32\WindowsPowerShell\v1.0 is on PATH.
    pause
    exit /b 1
)

if not exist "%~dp0install.ps1" (
    echo [ERROR] install.ps1 not found next to install.bat.
    echo         Unzip the whole package first, then run install.bat.
    pause
    exit /b 1
)

echo Starting installer. First run downloads about 88 GB of models;
echo you can close this window and re-run install.bat later - downloads resume.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" (
    echo Installer finished OK. Next: fill llm.api_key in config.json, then run start.bat.
) else (
    echo Installer finished with errors ^(exit code %RC%^). Read the messages above,
    echo fix the problem, then run install.bat again - finished parts are skipped.
)
pause
exit /b %RC%
