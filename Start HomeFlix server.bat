@echo off
rem Server PC: double-click to start HomeFlix (if needed) and see its public link (details in deploy\home-server.ps1)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy\home-server.ps1"
pause
