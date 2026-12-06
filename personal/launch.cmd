@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || goto root_failed
if not exist "personal\app.py" if exist "app.py" cd ..
if not exist "personal\app.py" goto missing_app

if exist ".venv\Scripts\python.exe" (
    call :try_python ".venv\Scripts\python.exe"
    if errorlevel 2 goto launch_failed
    if not errorlevel 1 goto done
)
for /f "delims=" %%I in ('where python.exe 2^>nul') do (
    call :try_python "%%I"
    if errorlevel 2 goto launch_failed
    if not errorlevel 1 goto done
)
for /f "delims=" %%I in ('where py.exe 2^>nul') do (
    call :try_py "%%I"
    if errorlevel 2 goto launch_failed
    if not errorlevel 1 goto done
)
echo RoutePilot requires an installed Python 3.11 or newer with Tcl/Tk.
echo Use a compatible local .venv or add an existing Python to PATH.
goto fail

:try_python
rem Ignore Windows Store shortcuts; this launcher never opens an installer.
if /i "%~dp1"=="%LOCALAPPDATA%\Microsoft\WindowsApps\" exit /b 1
"%~1" -B -E -S -c "import sys, tkinter as tk; assert sys.version_info[:2] >= (3, 11); tk.Tcl()" >nul 2>&1
if errorlevel 1 exit /b 1
if exist "%~dp1pythonw.exe" (
    start "" "%~dp1pythonw.exe" -B -E -S -m personal.app
    if errorlevel 1 exit /b 2
    exit /b 0
)
"%~1" -B -E -S -m personal.app
if errorlevel 1 exit /b 2
exit /b 0

:try_py
if /i "%~dp1"=="%LOCALAPPDATA%\Microsoft\WindowsApps\" exit /b 1
rem Only run py -3 after the launcher reports an already installed runtime.
"%~1" -0p 2>nul | findstr /r /c:"-V:3\." /c:"-3\." >nul
if errorlevel 1 exit /b 1
"%~1" -3 -B -E -S -c "import sys, tkinter as tk; assert sys.version_info[:2] >= (3, 11); tk.Tcl()" >nul 2>&1
if errorlevel 1 exit /b 1
"%~1" -3 -B -E -S -m personal.app
if errorlevel 1 exit /b 2
exit /b 0

:done
popd
exit /b 0

:missing_app
echo Cannot find personal\app.py. Extract the full RoutePilot folder first.
goto fail

:launch_failed
echo RoutePilot could not start. See README.md for the terminal command.
:fail
popd
pause
exit /b 1

:root_failed
echo Cannot open the RoutePilot folder.
pause
exit /b 1
