@echo off
setlocal enabledelayedexpansion

set SCRIPT_DIR=%~dp0
for %%I in ("%SCRIPT_DIR%.") do set SCRIPT_DIR=%%~fI
set BUILD_DIR=%SCRIPT_DIR%build
set DIST_DIR=%SCRIPT_DIR%dist

if not exist "%BUILD_DIR%" mkdir "%BUILD_DIR%"

cmake -S "%SCRIPT_DIR%" -B "%BUILD_DIR%" -DCMAKE_BUILD_TYPE=Release
if errorlevel 1 goto :error
cmake --build "%BUILD_DIR%" --config Release
if errorlevel 1 goto :error

set EXE_PATH=
if exist "%BUILD_DIR%\breathalyzer.exe" set EXE_PATH=%BUILD_DIR%\breathalyzer.exe
if exist "%BUILD_DIR%\Release\breathalyzer.exe" set EXE_PATH=%BUILD_DIR%\Release\breathalyzer.exe

if "%EXE_PATH%"=="" (
    echo Failed to locate breathalyzer.exe after build.
    goto :error
)

echo Using executable at %EXE_PATH%

if exist "%DIST_DIR%" rmdir /s /q "%DIST_DIR%"
mkdir "%DIST_DIR%"
if errorlevel 1 goto :error

copy "%EXE_PATH%" "%DIST_DIR%" >nul
if errorlevel 1 goto :error

set QT_BIN_DIR=
if not "%QT_BIN_DIR%"=="" goto :found_qt

for %%Q in (Qt6_DIR QTDIR QTHOME) do (
    if defined %%Q (
        set CANDIDATE=!%%Q!\bin
        if exist "!CANDIDATE!\windeployqt.exe" (
            set QT_BIN_DIR=!CANDIDATE!
            goto :found_qt
        )
    )
)

for %%P in (%PATH:;= % ) do (
    if exist "%%P\windeployqt.exe" (
        set QT_BIN_DIR=%%P
        goto :found_qt
    )
)

echo Could not find windeployqt.exe. Ensure Qt 6 bin directory is on PATH or set QT_BIN_DIR.
goto :error

:found_qt
echo Using windeployqt at %QT_BIN_DIR%
"%QT_BIN_DIR%\windeployqt.exe" --no-compiler-runtime --no-translations "%DIST_DIR%\breathalyzer.exe"
if errorlevel 1 goto :error

echo.
echo Windows package staged under %DIST_DIR%
echo Copy the folder to your target machine and run breathalyzer.exe
exit /b 0

:error
echo.
echo Packaging failed.
exit /b 1
