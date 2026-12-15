@echo off
title FudoExtractor - Panel de Control & Precios
cd /d "%~dp0"
if exist FudoExtractor.exe (
    start "" FudoExtractor.exe --gui
) else if exist .venv\Scripts\python.exe (
    start "" .venv\Scripts\python.exe procesador.py --gui
) else (
    start "" python procesador.py --gui
)
