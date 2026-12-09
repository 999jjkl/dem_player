@echo off
rem Build dem_tools.exe (Rust) and put it next to the player.
rem Needs the Rust toolchain. On Windows the GNU toolchain works without
rem Visual Studio:  rustup default stable-x86_64-pc-windows-gnu
setlocal EnableExtensions
cd /d "%~dp0"

rem rustup --no-modify-path does not touch PATH, so add the usual spot.
if exist "%USERPROFILE%\.cargo\bin\cargo.exe" set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"

where cargo >nul 2>nul || goto :nocargo

cargo build --release || goto :fail
if not exist "target\release\dem_tools.exe" goto :fail

copy /Y "target\release\dem_tools.exe" "..\..\dem_tools.exe" >nul
echo   + dem_tools.exe
echo [dem_tools] done
exit /b 0

:nocargo
echo [dem_tools] cargo not found.
echo   Install Rust: https://rustup.rs
echo   Then: rustup default stable-x86_64-pc-windows-gnu
exit /b 1

:fail
echo [dem_tools] build failed
exit /b 1
