@echo off
rem Short Drama Pipeline launcher: ComfyUI (8188) + InfiniteTalk (8189) + web UI (8765).
rem Pure ASCII + CRLF on purpose: cmd on Chinese Windows reads .bat as GBK.
setlocal
cd /d "%~dp0"

rem Defaults; install.ps1 writes paths.bat with the real locations.
set "COMFY_DIR=E:\ShortDramaAI\ComfyUI"
set "MEITU_DIR=E:\ShortDramaAI\InfiniteTalk"
set "COMFY_PYTHON=python"
set "EXTRA_PATHS=%~dp0extra_model_paths.yaml"
if exist "%~dp0paths.bat" call "%~dp0paths.bat"

where powershell >nul 2>nul
if errorlevel 1 (
    echo [ERROR] powershell.exe not found; it is needed for port checks.
    pause
    exit /b 1
)

rem --- ComfyUI on 8188 (FLUX Klein keyframes, H3 video, SeedVR2 upscale) ---
call :port_in_use 8188
if "%PORT_BUSY%"=="1" (
    echo ComfyUI already running on 8188, not starting another copy.
) else (
    if exist "%COMFY_DIR%\main.py" (
        echo Starting ComfyUI on 8188 ...
        call :extra_arg
        start "ComfyUI 8188" /min /d "%COMFY_DIR%" "%COMFY_PYTHON%" "%COMFY_DIR%\main.py" --base-directory "%COMFY_DIR%" --listen 127.0.0.1 --port 8188 %EXTRA_ARG%
    ) else (
        echo [WARN] ComfyUI not found at %COMFY_DIR%. Run install.bat first.
    )
)

rem --- InfiniteTalk (meitu) on 8189: same ComfyUI code, second instance ---
call :port_in_use 8189
if "%PORT_BUSY%"=="1" (
    echo InfiniteTalk already running on 8189, not starting another copy.
) else (
    if exist "%MEITU_DIR%\models" (
        if exist "%COMFY_DIR%\main.py" (
            echo Starting InfiniteTalk on 8189 ...
            call :extra_arg
            start "InfiniteTalk 8189" /min /d "%COMFY_DIR%" "%COMFY_PYTHON%" "%COMFY_DIR%\main.py" --base-directory "%MEITU_DIR%" --listen 127.0.0.1 --port 8189 %EXTRA_ARG%
        ) else (
            echo [WARN] ComfyUI code not found; cannot start InfiniteTalk instance.
        )
    ) else (
        echo [WARN] InfiniteTalk models not found at %MEITU_DIR%\models. Talking shots will fail until installed.
    )
)

rem --- Web UI on 8765 ---
call :port_in_use 8765
if "%PORT_BUSY%"=="1" (
    echo Web UI already running on 8765.
) else (
    echo Starting web UI on 8765 ...
    start "Short Drama Web UI" /min /d "%~dp0" python -m pipeline.webui
)

echo Waiting a few seconds for services to come up ...
timeout /t 5 /nobreak >nul
start "" "http://127.0.0.1:8765"
echo.
echo Done. Browser should open http://127.0.0.1:8765
echo ComfyUI and InfiniteTalk keep running in their minimized windows.
echo Close those windows to stop them. This window can be closed now.
pause
exit /b 0

:port_in_use
set "PORT_BUSY=0"
powershell -NoProfile -Command "try { $c = New-Object Net.Sockets.TcpClient; $c.Connect('127.0.0.1', %~1); $c.Close(); exit 0 } catch { exit 1 }"
if not errorlevel 1 set "PORT_BUSY=1"
exit /b 0

:extra_arg
set "EXTRA_ARG="
if exist "%EXTRA_PATHS%" set "EXTRA_ARG=--extra-model-paths-config "%EXTRA_PATHS%""
exit /b 0
