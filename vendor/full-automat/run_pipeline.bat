@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul

set "SCRIPT_DIR=%~dp0"
if "%SCRIPT_DIR:~-1%"=="\" set "SCRIPT_DIR=%SCRIPT_DIR:~0,-1%"

if "%~1"=="" (
    echo Использование:
    echo   run_pipeline.bat "D:\3DDD\WORK\ИмяМодели" [--steps all^|blend2corona^|pack,card,cameras,render]
    echo   Или перетащите папку модели мышкой на этот .bat файл.
    pause
    exit /b 1
)

python "%SCRIPT_DIR%\pipeline.py" %*
set "RC=%errorlevel%"
if not "%RC%"=="0" (
    echo.
    echo [ОШИБКА] Конвейер завершился с кодом %RC%. Подробности в work\pipeline.log
) else (
    echo.
    echo [ГОТОВО] Все файлы собраны в папке READY_3DDD
)
exit /b %RC%
