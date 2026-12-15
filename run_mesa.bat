@echo off
setlocal
title Medical SOAP Assistant (MeSA) Launcher

set "NO_PAUSE=0"
if /i "%~1"=="--no-pause" set "NO_PAUSE=1"

set "WORKSPACE_DIR=%~dp0"
cd /d "%WORKSPACE_DIR%"

set "ENTRY_POINT=%WORKSPACE_DIR%main.py"
set "PYTHON_EXE="
set "PYTHON_SOURCE="

if defined MESA_VENV (
    if exist "%MESA_VENV%\Scripts\python.exe" (
        set "PYTHON_EXE=%MESA_VENV%\Scripts\python.exe"
        set "PYTHON_SOURCE=MESA_VENV"
    )
)
if not defined PYTHON_EXE (
    if exist "%WORKSPACE_DIR%.venv\Scripts\python.exe" (
        set "PYTHON_EXE=%WORKSPACE_DIR%.venv\Scripts\python.exe"
        set "PYTHON_SOURCE=.venv"
    )
)
if not defined PYTHON_EXE (
    if exist "%WORKSPACE_DIR%.venv_build\Scripts\python.exe" (
        set "PYTHON_EXE=%WORKSPACE_DIR%.venv_build\Scripts\python.exe"
        set "PYTHON_SOURCE=.venv_build"
    )
)

echo ======================================================================
echo  Medical SOAP Assistant (MeSA) - Python Source Launcher
echo ======================================================================
echo.
echo [Safety Notice]
echo  1. TEST profiles are strictly for 100%% synthetic / dummy audio only.
echo     Never send real patient information or clinical recordings in TEST.
echo  2. PRODUCTION normal sends call paid Vertex AI APIs and attempt to
echo     delete the source WAV file after displaying the SOAP draft.
echo  3. Do not delete active profiles or Google Cloud ADC credentials.
echo.
echo ----------------------------------------------------------------------
echo [Launch Config]
echo   Workspace   : %WORKSPACE_DIR%
echo   Entry Point : %ENTRY_POINT%
if defined PYTHON_EXE (
    echo   Venv Source : %PYTHON_SOURCE%
    echo   Python Exe  : %PYTHON_EXE%
) else (
    echo   Python Exe  : (not found)
)
echo ----------------------------------------------------------------------
echo.

if not exist "%ENTRY_POINT%" goto :err_no_entry
if not defined PYTHON_EXE goto :err_no_venv

"%PYTHON_EXE%" -c "import sys; sys.exit(0 if sys.version_info[:2]==(3,14) and sys.maxsize > 2**32 else 1)" > nul 2>&1
if errorlevel 1 goto :err_bad_python

"%PYTHON_EXE%" -c "import customtkinter, truststore, keyring, sounddevice, numpy, google.genai, pydantic" > nul 2>&1
if errorlevel 1 goto :err_missing_deps

set "PYTHONPATH=%WORKSPACE_DIR%"

echo [INFO] Starting MeSA application...
echo.

"%PYTHON_EXE%" -u "%ENTRY_POINT%"
set "EXIT_CODE=%ERRORLEVEL%"

echo.
echo ======================================================================
if %EXIT_CODE% equ 0 (
    echo [INFO] MeSA exited normally. (exit code: 0)
) else (
    echo [WARNING] MeSA exited with code: %EXIT_CODE%
)
echo ======================================================================
goto :maybe_pause

:err_no_venv
echo [ERROR] No MeSA Python virtual environment was found.
echo.
echo Checked in order:
echo   1. %%MESA_VENV%%\Scripts\python.exe
echo   2. %WORKSPACE_DIR%.venv\Scripts\python.exe
echo   3. %WORKSPACE_DIR%.venv_build\Scripts\python.exe
echo.
echo [ERROR] Fallback to arbitrary system Python is disabled for safety.
echo         Create a virtual environment and install dependencies:
echo.
echo   py -3.14-64 -m venv .venv
echo   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
echo.
set "EXIT_CODE=1"
goto :maybe_pause

:err_bad_python
echo [ERROR] Selected Python is not Python 3.14 (64-bit):
echo         %PYTHON_EXE%
echo         Recreate the venv using Python 3.14.8 (64-bit).
set "EXIT_CODE=1"
goto :maybe_pause

:err_missing_deps
echo [ERROR] Required runtime packages are missing in the virtual environment.
echo         Install dependencies with:
echo.
echo   "%PYTHON_EXE%" -m pip install -r requirements.txt
echo.
set "EXIT_CODE=1"
goto :maybe_pause

:err_no_entry
echo [ERROR] Entry point main.py was not found:
echo         %ENTRY_POINT%
set "EXIT_CODE=1"
goto :maybe_pause

:maybe_pause
if "%NO_PAUSE%"=="1" goto :finalize
echo %cmdcmdline% | findstr /i /c:"cmd /c" > nul
if not errorlevel 1 (
    echo.
    pause
)

:finalize
exit /b %EXIT_CODE%
