@echo off
cd /d "%~dp0"
python lab.py serve --open
if errorlevel 1 pause
