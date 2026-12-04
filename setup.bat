@echo off
REM gmail-farm one-command setup (Windows).
REM Creates .venv, installs dependencies, copies .env.example to .env
REM (only if you don't have one yet), and runs the setup check.
REM Usage: setup.bat
setlocal
cd /d %~dp0
where python >nul 2>nul || (echo Python not found - install Python 3.9+ from https://www.python.org/downloads/ and retry. & exit /b 1)
REM Only create the venv when it is missing — re-running setup must not
REM try to recreate it (that fails with a permission error when the
REM repo lives in a protected folder, e.g. C:\Windows\System32).
if not exist .venv\Scripts\python.exe python -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt
if not exist .env copy .env.example .env
echo --- setup check ---
.venv\Scripts\python.exe gmail_farm.py --check
echo.
echo Setup done. Run one attempt with:
echo   .venv\Scripts\python.exe gmail_farm.py --count 1 --browser
echo Or verify the test suite with:
echo   .venv\Scripts\python.exe -m pytest
