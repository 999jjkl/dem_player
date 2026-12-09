@echo off
rem Build dem_audio.pyd (Rust playback engine) and put it next to the player.
rem Needs the Rust toolchain plus binutils (dlltool/as for the windows crates):
rem   rustup default stable-x86_64-pc-windows-gnu
rem and a w64devkit / MSYS2 bin directory on PATH (this script looks for
rem %LOCALAPPDATA%\dem_binutils first).
setlocal EnableExtensions
cd /d "%~dp0"

if exist "%USERPROFILE%\.cargo\bin\cargo.exe" set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"
if exist "%LOCALAPPDATA%\dem_binutils" set "PATH=%LOCALAPPDATA%\dem_binutils;%PATH%"

where cargo >nul 2>nul || goto :nocargo
where dlltool >nul 2>nul || goto :nobinutils

cargo build --release || goto :fail
if not exist "target\release\dem_audio.dll" goto :fail

copy /Y "target\release\dem_audio.dll" "..\..\dem_audio.pyd" >nul
echo   + dem_audio.pyd
echo [dem_audio] done
exit /b 0

:nocargo
echo [dem_audio] cargo not found. Install Rust: https://rustup.rs
echo   rustup default stable-x86_64-pc-windows-gnu
exit /b 1

:nobinutils
echo [dem_audio] dlltool not found.
echo   The windows-* crates need binutils. Options:
echo     - install w64devkit and add its bin\ to PATH, or
echo     - install MSVC Build Tools and use the msvc toolchain
exit /b 1

:fail
echo [dem_audio] build failed
exit /b 1
