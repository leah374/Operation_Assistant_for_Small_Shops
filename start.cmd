@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
if defined TEA_PYTHON goto run_selected
for /d %%D in ("%ProgramFiles%\WindowsApps\OpenAI.CodexPrimaryRuntime.*") do if exist "%%D\dependencies\python\python.exe" set "TEA_PYTHON=%%D\dependencies\python\python.exe"
if defined TEA_PYTHON goto run_selected
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 run.py --open
  goto done
)
python run.py --open
goto done
:run_selected
"%TEA_PYTHON%" run.py --open
:done
pause
