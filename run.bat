@echo off
rem MK-09WH configurator launcher (ASCII only: cmd.exe misreads UTF-8)
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 "%~dp0mk09wh_configurator.py" %*
) else (
  python "%~dp0mk09wh_configurator.py" %*
)
if %errorlevel% neq 0 pause
