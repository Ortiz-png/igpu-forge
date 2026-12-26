@echo off
setlocal EnableExtensions
set "IGPU_FORGE_ROOT=%~dp0"
set "PYTHONPATH=%IGPU_FORGE_ROOT%src;%PYTHONPATH%"
python -m igpu_forge %*
set "EXIT_CODE=%ERRORLEVEL%"
endlocal & exit /b %EXIT_CODE%
