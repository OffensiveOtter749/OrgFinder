@echo off
rem Starts the optional SearXNG search engine for OrgScrapper, on http://127.0.0.1:8080 only.
rem Needs Docker Desktop. Double-click this file; the first start downloads SearXNG (about 200 MB).
setlocal
cd /d "%~dp0"
title SearXNG for OrgScrapper

set "DOCKER=docker"
where docker >nul 2>nul || (
  if exist "%LOCALAPPDATA%\Programs\DockerDesktop\resources\bin\docker.exe" (
    set "DOCKER=%LOCALAPPDATA%\Programs\DockerDesktop\resources\bin\docker.exe"
  ) else if exist "%ProgramFiles%\Docker\Docker\resources\bin\docker.exe" (
    set "DOCKER=%ProgramFiles%\Docker\Docker\resources\bin\docker.exe"
  ) else (
    echo Docker is not installed. Install Docker Desktop from https://www.docker.com/products/docker-desktop/
    echo OrgScrapper works without SearXNG: it then uses its built-in web search.
    pause
    exit /b 1
  )
)

"%DOCKER%" info >nul 2>nul
if errorlevel 1 (
  echo Docker Desktop is not running. Start it, wait until it shows "Engine running", then try again.
  pause
  exit /b 1
)

rem A random secret for a new container (computed here: variables set inside ( ) blocks are not visible there).
set "SECRET="
for /f %%i in ('powershell -NoProfile -Command "[guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')"') do set "SECRET=%%i"
if not defined SECRET set "SECRET=%RANDOM%%RANDOM%%RANDOM%%RANDOM%%RANDOM%%RANDOM%%RANDOM%%RANDOM%"

"%DOCKER%" container inspect searxng >nul 2>nul
if errorlevel 1 (
  echo Creating the SearXNG container. The first download can take a few minutes ...
  "%DOCKER%" run -d --name searxng --restart unless-stopped -p 127.0.0.1:8080:8080 -v "%CD%:/etc/searxng" -e SEARXNG_BASE_URL=http://127.0.0.1:8080/ -e SEARXNG_SECRET=%SECRET% searxng/searxng:latest >nul || goto :fail
) else (
  "%DOCKER%" start searxng >nul || goto :fail
)

echo Waiting for SearXNG to answer ...
for /l %%n in (1,1,60) do (
  "%SystemRoot%\System32\curl.exe" -sf "http://127.0.0.1:8080/search?q=test&format=json" >nul 2>nul && goto :ready
  "%SystemRoot%\System32\timeout.exe" /t 2 /nobreak >nul
)
echo SearXNG started but does not answer yet. Check it with: docker logs searxng
pause
exit /b 1

:ready
echo.
echo SearXNG is running at http://127.0.0.1:8080
echo In OrgScrapper, open the Search menu and choose Auto or SearXNG only.
echo It starts again with Docker Desktop. To stop it: docker stop searxng
pause
exit /b 0

:fail
echo Could not start SearXNG. If port 8080 is used by another program, see README.md.
pause
exit /b 1
