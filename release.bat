@echo off
rem Usage: release.bat [patch|minor|major]  - bumps the version, tags it and pushes.
rem The "Build" GitHub Action then builds ServerRolesManager.exe and publishes the release.
setlocal
set BUMP=%1
if "%BUMP%"=="" set BUMP=patch
uv version --bump %BUMP% || exit /b 1
for /f %%v in ('uv version --short') do set VER=%%v
git add pyproject.toml uv.lock || exit /b 1
git commit -m "Release v%VER%" || exit /b 1
git tag v%VER% || exit /b 1
git push origin HEAD v%VER%
