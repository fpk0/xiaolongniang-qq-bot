@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
 start "" ".venv\Scripts\pythonw.exe" "server.py"
) else (
 echo Install the virtual environment as described in README.md first.
 pause
)
