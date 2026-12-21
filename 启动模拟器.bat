@echo off
pushd "%~dp0"
set "PY_EXE="
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not defined PY_EXE if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY_EXE if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not defined PY_EXE (
    where python >nul 2>nul && set "PY_EXE=python"
)
if not defined PY_EXE (
    where py >nul 2>nul && set "PY_EXE=py -3"
)
if not defined PY_EXE (
    echo [ERROR] Python 3.11+ not found. Please install Python 3.11 or newer.
    pause
    exit /b 1
)
%PY_EXE% "%~dp0server.py" --open %*
if errorlevel 1 (
    echo.
    echo [ERROR] Simulator exited with an error.
    pause
)
popd
