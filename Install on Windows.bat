@echo off
setlocal
pushd "%~dp0" || exit /b 1
py -3 -c "import sys;sys.exit(sys.version_info < (3,11))" >nul 2>&1
if not errorlevel 1 (
    py -3 -B -m laserbox install %*
    goto done
)
python -c "import sys;sys.exit(sys.version_info < (3,11))" >nul 2>&1
if errorlevel 1 (
    echo Install Python 3.11 or later from https://www.python.org/downloads/ and try again.
    popd
    pause
    exit /b 1
)
python -B -m laserbox install %*
:done
set "result=%ERRORLEVEL%"
popd
pause
exit /b %result%
