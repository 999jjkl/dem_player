@echo off
rem Build dem_player_setup.exe. Version comes from core.py so the installer
rem always matches the app.
setlocal EnableExtensions
cd /d "%~dp0"

if exist "%USERPROFILE%\.cargo\bin\cargo.exe" set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"
if exist "%LOCALAPPDATA%\dem_binutils" set "PATH=%LOCALAPPDATA%\dem_binutils;%PATH%"
where cargo >nul 2>nul || goto :nocargo

set "DEM_VERSION=0.0.0"
for /f "tokens=2 delims== " %%v in ('findstr /c:"APP_VERSION = " "..\..\core.py"') do set "DEM_VERSION=%%~v"
echo [setup] version %DEM_VERSION%

cargo build --release || goto :fail
if not exist "target\release\dem_player_setup.exe" goto :fail

copy /Y "target\release\dem_player_setup.exe" "..\..\dem_player_setup.exe" >nul
echo   + dem_player_setup.exe
echo [setup] done
exit /b 0

:nocargo
echo [setup] cargo not found. Install Rust: https://rustup.rs
exit /b 1

:fail
echo [setup] build failed
exit /b 1
