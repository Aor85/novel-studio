@echo off
chcp 65001 >nul
title Novel Studio (Local 0-Token Novel Writer)
cd /d "%~dp0"
if exist "D:\local-audio\f5-tts-thai\.venv\Scripts\python.exe" (
    "D:\local-audio\f5-tts-thai\.venv\Scripts\python.exe" "%~dp0ui\server.py"
) else (
    python "%~dp0ui\server.py"
)
pause
