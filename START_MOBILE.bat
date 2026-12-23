@echo off
setlocal EnableExtensions
title JARVIS AI - Standalone Mobile Edition
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" goto CREATE_VENV
goto CHECK_ENV

:CREATE_VENV
echo [1/2] Creating lightweight mobile .venv using Python 3.12...
py -3.12 -m venv .venv
if errorlevel 1 (
    echo [ERROR] Python 3.12 nahi mila!
    pause
    exit /b 1
)
echo [2/2] Installing lightweight mobile requirements...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Package install fail ho gaya!
    pause
    exit /b 1
)

:CHECK_ENV
if not exist ".env" (
    copy /Y ".env.example" ".env" >nul
    echo .env file ban gayi! Apni GROQ_API_KEY dalein.
)

".venv\Scripts\python.exe" server.py
pause
exit /b 0
