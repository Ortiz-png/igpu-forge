@echo off
setlocal
set "ROOT=%~dp0"
set "PYTHONPATH=%ROOT%src"
where pythonw >nul 2>&1
if %ERRORLEVEL%==0 (
  start "" pythonw -m igpu_forge gui
) else (
  python -m igpu_forge gui
)
endlocal
