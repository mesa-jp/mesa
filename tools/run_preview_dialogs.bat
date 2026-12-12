@echo off
title MeSA Dialog Preview Gallery

pushd "%~dp0.."

echo ===================================================
echo   MeSA Dialog Preview Gallery (94 Dialogs)
echo   Python: .venv_py3148 (Python 3.14.8 / Windows x64)
echo ===================================================
echo Starting Dialog Gallery...
echo.

if exist ".venv_py3148\Scripts\python.exe" (
    ".venv_py3148\Scripts\python.exe" "tools\preview_dialogs_gallery.py"
) else (
    echo [ERROR] Virtual environment python.exe not found at:
    echo %CD%\.venv_py3148\Scripts\python.exe
)

if %ERRORLEVEL% neq 0 (
    echo.
    echo [ERROR] Application exited with code %ERRORLEVEL%.
    echo Press any key to close this window...
    pause > nul
)

popd
