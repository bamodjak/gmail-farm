@echo off
REM gmail-farm GUI launcher (Windows).
REM Double-click this file. Uses the repo .venv Python when present,
REM otherwise the system Python. Tkinter is part of the standard
REM library, so no extra install is needed.
setlocal
cd /d %~dp0
if exist .venv\Scripts\python.exe (
    .venv\Scripts\python.exe gmail_farm_gui.py
) else (
    python gmail_farm_gui.py
)
if errorlevel 1 pause
