@echo off
setlocal
set "ORIGINAL_CP="
for /f "tokens=2 delims=:" %%A in ('chcp 2^>nul') do (
    for /f "tokens=1" %%B in ("%%A") do set "ORIGINAL_CP=%%B"
)
chcp 65001 >nul
title Medical SOAP Assistant (MeSA) Launcher

set "WORKSPACE_DIR=%~dp0"
cd /d "%WORKSPACE_DIR%"

set "PYTHON_EXE=%WORKSPACE_DIR%.venv_build\Scripts\python.exe"
set "ENTRY_POINT=%WORKSPACE_DIR%main.py"

echo ======================================================================
echo  Medical SOAP Assistant (MeSA) 標準ランチャー
echo ======================================================================
echo.
echo 【実機検証および運用前の安全注意事項】
echo 1. 本ランチャーは通常起動および第2期Windows実機検証の共通ランチャーです。
echo 2. テスト録音には必ず架空の模擬症例・テスト発話のみを使用してください。
echo 3. 実在の患者氏名・生年月日・カルテ等の診療情報は絶対に使用しないでください。
echo 4. PROD環境での送信は有償API呼び出しおよび音声自動削除を伴います。
echo    接続環境が「本番環境」であることを確認したうえで慎重に操作してください。
echo 5. 運用中のプロファイルやGoogle Cloud ADC認証情報を不用意に削除・解除
echo    しないでください（削除・解除テストはテスト用プロファイル等で行ってください）。
echo.
echo ----------------------------------------------------------------------
echo [起動構成]
echo   ワークスペース : %WORKSPACE_DIR%
echo   Python実行環境 : %PYTHON_EXE%
echo   エントリー点   : %ENTRY_POINT%
echo ----------------------------------------------------------------------
echo.

if not exist "%PYTHON_EXE%" goto :err_no_python
if not exist "%ENTRY_POINT%" goto :err_no_entry

set "PYTHONPATH=%WORKSPACE_DIR%"

echo [INFO] MeSA アプリケーションを起動しています...
echo.

"%PYTHON_EXE%" -u "%ENTRY_POINT%"
set "EXIT_CODE=%ERRORLEVEL%"

echo.
echo ======================================================================
if %EXIT_CODE% equ 0 (
    echo [INFO] アプリケーションが正常終了しました。(終了コード: 0)
) else (
    echo [WARNING] アプリケーションが終了しました。(終了コード: %EXIT_CODE%)
)
echo ======================================================================
echo.
echo ウィンドウを閉じるには何かキーを押してください...
pause >nul
goto :finalize

:err_no_python
echo [ERROR] ワークスペース内の仮想環境 Python が見つかりません:
echo         "%PYTHON_EXE%"
echo.
echo [ERROR] 安全および環境分離のため、外部仮想環境やシステム Python への
echo         自動フォールバックは禁止されています。
echo         .venv_build が正しくセットアップされているか確認してください。
echo.
pause
set "EXIT_CODE=1"
goto :finalize

:err_no_entry
echo [ERROR] アプリケーション起動エントリーポイントが見つかりません:
echo         "%ENTRY_POINT%"
echo.
echo [ERROR] ワークスペースに main.py が正しく配置されているか確認してください。
echo.
pause
set "EXIT_CODE=1"
goto :finalize

:finalize
if defined ORIGINAL_CP (
    chcp %ORIGINAL_CP% >nul
)
exit /b %EXIT_CODE%
