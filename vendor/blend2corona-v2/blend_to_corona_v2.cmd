@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul

rem ============================================================================
rem  Blender -> 3ds Max Corona Legacy Bridge v2 (Passport + Auto)
rem ============================================================================

set "SCRIPT_DIR=%~dp0"
if "%SCRIPT_DIR:~-1%"=="\" set "SCRIPT_DIR=%SCRIPT_DIR:~0,-1%"
if not defined BCB_SCOPE      set "BCB_SCOPE=AUTO"
if not defined BCB_BAKE_SIZE  set "BCB_BAKE_SIZE=2048"
if not defined BCB_HDRI       set "BCB_HDRI=D:\HDRI\monochrome_studio_02_4k.exr"
if not defined BCB_HDRI_ROT   set "BCB_HDRI_ROT=0.0"
if not defined BCB_HDRI_MULT  set "BCB_HDRI_MULT=1.4"
if not defined BCB_EXPOSURE   set "BCB_EXPOSURE=0.35"
if not defined BCB_BG_MODE    set "BCB_BG_MODE=DARK"
if not defined BCB_PASSES     set "BCB_PASSES=16"
if not defined BCB_WIDTH      set "BCB_WIDTH=1200"
if not defined BCB_HEIGHT          set "BCB_HEIGHT=1200"
if not defined BCB_OVERWRITE       set "BCB_OVERWRITE=1"
if not defined BCB_COLLAPSE_SINGLE set "BCB_COLLAPSE_SINGLE=1"
if defined BCB_SCRIPTS_DIR set "SCRIPT_DIR=%BCB_SCRIPTS_DIR%"

if not defined BLENDER_EXE (
    for /f "delims=" %%D in ('dir /b /ad /o-n "C:\Program Files\Blender Foundation\Blender*" 2^>nul') do (
        if not defined BLENDER_EXE if exist "C:\Program Files\Blender Foundation\%%D\blender.exe" set "BLENDER_EXE=C:\Program Files\Blender Foundation\%%D\blender.exe"
    )
)
if not defined MAXBATCH_EXE (
    for /f "delims=" %%D in ('dir /b /ad /o-n "C:\Program Files\Autodesk\3ds Max*" 2^>nul') do (
        if not defined MAXBATCH_EXE if exist "C:\Program Files\Autodesk\%%D\3dsmaxbatch.exe" set "MAXBATCH_EXE=C:\Program Files\Autodesk\%%D\3dsmaxbatch.exe"
    )
)

set "BLEND_FILE=%~f1"
if "%BLEND_FILE%"=="" (
    for %%F in ("%CD%\*.blend") do if not defined BLEND_FILE set "BLEND_FILE=%%~fF"
)
if not exist "%BLEND_FILE%" (
    echo [ERROR] No .blend file found.
    exit /b 1
)

for %%F in ("%BLEND_FILE%") do (
    set "BLEND_DIR=%%~dpF"
    set "BLEND_NAME=%%~nF"
)
if "%BLEND_DIR:~-1%"=="\" set "BLEND_DIR=%BLEND_DIR:~0,-1%"
set "OUT_DIR=%BLEND_DIR%\%BLEND_NAME%_Corona"

echo [1/2] Blender export v2: "%BLEND_FILE%"
"%BLENDER_EXE%" -b "%BLEND_FILE%" --python "%SCRIPT_DIR%\blender_export.py" -- --out "%OUT_DIR%" --scope "%BCB_SCOPE%" --bake-size "%BCB_BAKE_SIZE%" --overwrite
if errorlevel 1 exit /b 1

echo [2/2] 3ds Max Corona Legacy v2 + render...
set "BCB_MANIFEST=%OUT_DIR%\materials.json"
set "BCB_SAVE_AS=%OUT_DIR%\%BLEND_NAME%_CoronaLegacy.max"
set "BCB_PREVIEW=%OUT_DIR%\%BLEND_NAME%_preview.png"
set "BCB_REPORT=%OUT_DIR%\import_report.json"
"%MAXBATCH_EXE%" "%SCRIPT_DIR%\max_import.py" -v 2 -listenerlog "%OUT_DIR%\max_listener.log"
exit /b %errorlevel%
