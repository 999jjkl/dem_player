@echo off
rem Copy this project's README.md into a local clone of
rem   https://github.com/999jjkl/dem_player
rem and push it.
rem
rem   tools\update_github_readme.bat "C:\path\to\dem_player"
rem
rem If you do not have a clone yet:
rem   git clone https://github.com/999jjkl/dem_player.git C:\path\to\dem_player
setlocal EnableExtensions

if "%~1"=="" (
    echo usage: %~nx0 "C:\path\to\dem_player-clone"
    exit /b 2
)

set "CLONE=%~1"
if not exist "%CLONE%\.git" (
    echo [readme] %CLONE% is not a git clone
    echo          git clone https://github.com/999jjkl/dem_player.git "%CLONE%"
    exit /b 2
)

copy /Y "%~dp0..\README.md" "%CLONE%\README.md" >nul || goto :fail

pushd "%CLONE%"
git add README.md || goto :failpop
git commit -m "docs: update README" || goto :failpop
git push || goto :failpop
popd

echo [readme] pushed to origin
exit /b 0

:failpop
popd
:fail
echo [readme] failed
exit /b 1
