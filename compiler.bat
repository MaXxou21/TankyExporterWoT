@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0compiler.ps1"
set code=%errorlevel%
if not defined WOT_SANS_PAUSE pause
exit /b %code%
