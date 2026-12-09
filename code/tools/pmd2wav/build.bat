@echo off
rem Build pmd2wav.exe and put it next to PMDDotNETPlayer.exe.
rem Needs the .NET 8 SDK (dotnet). Running the tool only needs the .NET 8 runtime,
rem which PMDDotNETPlayer already requires.
setlocal EnableExtensions
cd /d "%~dp0"

dotnet build -c Release --nologo || goto :fail

set "BIN=bin\Release\net8.0\win-x64"
if not exist "%BIN%\pmd2wav.exe" set "BIN=bin\Release\net8.0"
if not exist "%BIN%\pmd2wav.exe" goto :fail

for %%F in (pmd2wav.exe pmd2wav.dll pmd2wav.deps.json pmd2wav.runtimeconfig.json) do (
    copy /Y "%BIN%\%%F" "..\..\mml\player\%%F" >nul
    echo   + %%F
)
echo [pmd2wav] done
exit /b 0

:fail
echo [pmd2wav] build failed
exit /b 1
