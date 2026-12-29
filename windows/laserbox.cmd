@echo off
setlocal
"%~dp0runtime\python.exe" -I -B -X utf8 -m laserbox %*
exit /b %errorlevel%
