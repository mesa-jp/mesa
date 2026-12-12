@echo off
setlocal
chcp 65001 > nul

set "WORKSPACE_DIR=%~dp0"
cd /d "%WORKSPACE_DIR%"

echo ======================================================================
echo   MeSA (Medical SOAP Assistant) ビルドスクリプト [Python 3.14.8 x64]
echo ======================================================================
echo.

:: ----------------------------------------------------------------------
:: 1. Python 3.14.8 (64-bit) の明示的検出
:: ----------------------------------------------------------------------
set "HOST_PYTHON="

:: 候補1: 標準ユーザーインストールパス (%LOCALAPPDATA%\Programs\Python\Python314\python.exe)
set "CANDIDATE_1=%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
if not exist "%CANDIDATE_1%" goto :check_candidate_2
"%CANDIDATE_1%" -c "import sys; sys.exit(0 if sys.version_info.major==3 and sys.version_info.minor==14 and sys.version_info.micro==8 and sys.maxsize > 2**32 else 1)" > nul 2>&1
if not errorlevel 1 (
    set "HOST_PYTHON=%CANDIDATE_1%"
    goto :python_detected
)

:check_candidate_2
:: 候補2: 標準システムインストールパス (%ProgramFiles%\Python314\python.exe)
set "CANDIDATE_2=%ProgramFiles%\Python314\python.exe"
if not exist "%CANDIDATE_2%" goto :check_candidate_3
"%CANDIDATE_2%" -c "import sys; sys.exit(0 if sys.version_info.major==3 and sys.version_info.minor==14 and sys.version_info.micro==8 and sys.maxsize > 2**32 else 1)" > nul 2>&1
if not errorlevel 1 (
    set "HOST_PYTHON=%CANDIDATE_2%"
    goto :python_detected
)

:check_candidate_3
:: 候補3: Windows Python Launcher (py -3.14-64)
py -3.14-64 -c "import sys; sys.exit(0 if sys.version_info.major==3 and sys.version_info.minor==14 and sys.version_info.micro==8 and sys.maxsize > 2**32 else 1)" > nul 2>&1
if errorlevel 1 goto :check_candidate_4
for /f "delims=" %%i in ('py -3.14-64 -c "import sys; print(sys.executable)" 2^>nul') do set "HOST_PYTHON=%%i"
if defined HOST_PYTHON goto :python_detected

:check_candidate_4
:: 候補4: PATH上の python (厳密な 3.14.8 64bit 検証に合格した場合のみ許可)
python -c "import sys; sys.exit(0 if sys.version_info.major==3 and sys.version_info.minor==14 and sys.version_info.micro==8 and sys.maxsize > 2**32 else 1)" > nul 2>&1
if errorlevel 1 goto :err_no_python
for /f "delims=" %%i in ('python -c "import sys; print(sys.executable)" 2^>nul') do set "HOST_PYTHON=%%i"
if defined HOST_PYTHON goto :python_detected

:err_no_python
echo ======================================================================
echo [ERROR] ビルドに必要な Python 3.14.8 [Windows 64-bit] が検出されませんでした。
echo.
echo 【原因と対処方法】
echo   1. MeSA 2.0 [CustomTkinter + Opus] は Python 3.14.8 [64-bit] で動作検証されています。
echo   2. 公式サイトから Python 3.14.8 [Windows installer 64-bit] を導入してください。
echo      URL: https://www.python.org/downloads/release/python-3148/
echo   3. 安全および環境隔離のため、システムPATH上の異なるバージョンへの自動フォールバック
echo      [例: Python 3.10等] は禁止されています。
echo ======================================================================
goto :err_exit

:python_detected
echo [INFO] ホスト Python 3.14.8 検出:
echo        %HOST_PYTHON%
echo.

:: ----------------------------------------------------------------------
:: 2. ビルド専用仮想環境 (.venv_build) の確認と作成
:: ----------------------------------------------------------------------
set "VENV_DIR=%WORKSPACE_DIR%.venv_build"
set "VENV_PYTHON=%VENV_DIR%\Scripts\python.exe"

if exist "%VENV_PYTHON%" goto :verify_existing_venv

echo [INFO] ビルド専用仮想環境 [.venv_build] を新規作成します...
"%HOST_PYTHON%" -m venv "%VENV_DIR%"
if errorlevel 1 goto :err_venv_create
goto :venv_ready

:verify_existing_venv
echo [INFO] 既存のビルド専用仮想環境を検証します...
"%VENV_PYTHON%" -c "import sys; sys.exit(0 if sys.version_info.major==3 and sys.version_info.minor==14 and sys.version_info.micro==8 and sys.maxsize > 2**32 else 1)" > nul 2>&1
if errorlevel 1 goto :err_venv_mismatch

:venv_ready
echo [INFO] ビルド用 Python 実行ファイル:
echo        %VENV_PYTHON%
echo.

:: ----------------------------------------------------------------------
:: 3. ビルド依存関係の確認と導入
:: ----------------------------------------------------------------------
echo [INFO] ビルド依存パッケージの整合確認中...
"%VENV_PYTHON%" -c "import PyInstaller, customtkinter, truststore, sounddevice, numpy, google.genai, pydantic, keyring" > nul 2>&1
if not errorlevel 1 goto :deps_ready

echo [INFO] 必要なパッケージが不足しているため、導入を開始します...
echo        定義ファイル: requirements-build.txt
if not exist "%WORKSPACE_DIR%requirements-build.txt" goto :err_no_reqs

"%VENV_PYTHON%" -m pip install -r "%WORKSPACE_DIR%requirements-build.txt"
if errorlevel 1 goto :err_deps_install

:deps_ready
echo [INFO] PyInstaller バージョン:
"%VENV_PYTHON%" -m PyInstaller --version
echo.

:: ----------------------------------------------------------------------
:: 4. クリーンビルド準備と PyInstaller 実ビルドの実行
:: ----------------------------------------------------------------------
if not defined WORKSPACE_DIR goto :err_clean
if not exist "%WORKSPACE_DIR%MedicalSOAPAssistant.spec" goto :err_clean

echo [INFO] Open Beta クリーンビルドのため中間作業ディレクトリのみ削除します...
echo        対象1: %WORKSPACE_DIR%build\MedicalSOAPAssistant
echo        対象2: %WORKSPACE_DIR%dist\MeSA
if exist "%WORKSPACE_DIR%build\MedicalSOAPAssistant" (
    rmdir /s /q "%WORKSPACE_DIR%build\MedicalSOAPAssistant"
    if errorlevel 1 goto :err_clean
)
if exist "%WORKSPACE_DIR%build\MedicalSOAPAssistant" goto :err_clean

if exist "%WORKSPACE_DIR%dist\MeSA" (
    rmdir /s /q "%WORKSPACE_DIR%dist\MeSA"
    if errorlevel 1 goto :err_clean
)
if exist "%WORKSPACE_DIR%dist\MeSA" goto :err_clean

echo ======================================================================
echo   MeSA.exe ビルド処理を開始します
echo   Specファイル: MedicalSOAPAssistant.spec
echo ======================================================================
echo.

"%VENV_PYTHON%" -m PyInstaller "%WORKSPACE_DIR%MedicalSOAPAssistant.spec" --noconfirm
if errorlevel 1 goto :err_pyi_build

:: ----------------------------------------------------------------------
:: 5. 配布物（dist\MeSA）の検証と必須文書・ライセンスの配置
:: ----------------------------------------------------------------------
if not exist "%WORKSPACE_DIR%dist\MeSA\MeSA.exe" goto :err_no_exe

echo [INFO] コピー元となる必須配布文書およびライセンスの存在確認中...
if not exist "%WORKSPACE_DIR%LICENSE.txt" goto :err_missing_src
if not exist "%WORKSPACE_DIR%THIRD_PARTY_NOTICES.md" goto :err_missing_src
if not exist "%WORKSPACE_DIR%README.md" goto :err_missing_src
if not exist "%WORKSPACE_DIR%SETUP_GUIDE.txt" goto :err_missing_src
if not exist "%WORKSPACE_DIR%docs\USER_MANUAL.md" goto :err_missing_src
if not exist "%WORKSPACE_DIR%docs\USER_TERMS_AND_DISCLAIMER.md" goto :err_missing_src
if not exist "%WORKSPACE_DIR%docs\DATA_PRIVACY_AND_SECURITY_POLICY.md" goto :err_missing_src
if not exist "%WORKSPACE_DIR%licenses\source\certifi-2026.7.22.tar.gz" goto :err_missing_src

echo [INFO] 配布フォルダへ必須ライセンスおよび Open Beta 配布文書を配置中...

:: A. ライセンス文書の配置 (MeSA.exe と同一階層)
copy /y "%WORKSPACE_DIR%LICENSE.txt" "%WORKSPACE_DIR%dist\MeSA\" > nul
if errorlevel 1 goto :err_copy
copy /y "%WORKSPACE_DIR%THIRD_PARTY_NOTICES.md" "%WORKSPACE_DIR%dist\MeSA\" > nul
if errorlevel 1 goto :err_copy
if not exist "%WORKSPACE_DIR%dist\MeSA\licenses" (
    mkdir "%WORKSPACE_DIR%dist\MeSA\licenses"
    if errorlevel 1 goto :err_copy
)
xcopy /e /i /y "%WORKSPACE_DIR%licenses" "%WORKSPACE_DIR%dist\MeSA\licenses" > nul
if errorlevel 2 goto :err_copy

:: B. ユーザー向け主要配布文書の配置
copy /y "%WORKSPACE_DIR%README.md" "%WORKSPACE_DIR%dist\MeSA\" > nul
if errorlevel 1 goto :err_copy
copy /y "%WORKSPACE_DIR%SETUP_GUIDE.txt" "%WORKSPACE_DIR%dist\MeSA\" > nul
if errorlevel 1 goto :err_copy

:: C. ユーザー向け詳細文書 (docs/) の配置 (Open Beta 正本文書のみ配置 / Closed Beta 文書・下書き・アーカイブ・内部管理文書は除外)
if not exist "%WORKSPACE_DIR%dist\MeSA\docs" (
    mkdir "%WORKSPACE_DIR%dist\MeSA\docs"
    if errorlevel 1 goto :err_copy
)
copy /y "%WORKSPACE_DIR%docs\USER_MANUAL.md" "%WORKSPACE_DIR%dist\MeSA\docs\" > nul
if errorlevel 1 goto :err_copy
copy /y "%WORKSPACE_DIR%docs\USER_TERMS_AND_DISCLAIMER.md" "%WORKSPACE_DIR%dist\MeSA\docs\" > nul
if errorlevel 1 goto :err_copy
copy /y "%WORKSPACE_DIR%docs\DATA_PRIVACY_AND_SECURITY_POLICY.md" "%WORKSPACE_DIR%dist\MeSA\docs\" > nul
if errorlevel 1 goto :err_copy

:: D. 必須成果物の検証、内蔵リソース一致確認、および禁止物非混入確認
if not exist "%WORKSPACE_DIR%dist\MeSA\LICENSE.txt" (
    echo [ERROR] 配布フォルダーに LICENSE.txt が配置されていません。
    goto :err_exit
)
if not exist "%WORKSPACE_DIR%dist\MeSA\THIRD_PARTY_NOTICES.md" (
    echo [ERROR] 配布フォルダーに THIRD_PARTY_NOTICES.md が配置されていません。
    goto :err_exit
)
if not exist "%WORKSPACE_DIR%dist\MeSA\README.md" (
    echo [ERROR] 配布フォルダーに README.md が配置されていません。
    goto :err_exit
)
if not exist "%WORKSPACE_DIR%dist\MeSA\SETUP_GUIDE.txt" (
    echo [ERROR] 配布フォルダーに SETUP_GUIDE.txt が配置されていません。
    goto :err_exit
)
if not exist "%WORKSPACE_DIR%dist\MeSA\docs\USER_MANUAL.md" (
    echo [ERROR] 配布フォルダーに docs\USER_MANUAL.md が配置されていません。
    goto :err_exit
)
if not exist "%WORKSPACE_DIR%dist\MeSA\docs\USER_TERMS_AND_DISCLAIMER.md" (
    echo [ERROR] 配布フォルダーに docs\USER_TERMS_AND_DISCLAIMER.md が配置されていません。
    goto :err_exit
)
if not exist "%WORKSPACE_DIR%dist\MeSA\docs\DATA_PRIVACY_AND_SECURITY_POLICY.md" (
    echo [ERROR] 配布フォルダーに docs\DATA_PRIVACY_AND_SECURITY_POLICY.md が配置されていません。
    goto :err_exit
)
if exist "%WORKSPACE_DIR%dist\MeSA\docs\CASE_C_PUBLIC_SUMMARY.md" (
    echo [ERROR] 配布対象外の docs\CASE_C_PUBLIC_SUMMARY.md が配布フォルダーに混入しています。
    goto :err_exit
)
if exist "%WORKSPACE_DIR%dist\MeSA\docs\CLOSED_BETA_GUIDE.md" (
    echo [ERROR] 配布対象外の docs\CLOSED_BETA_GUIDE.md が配布フォルダーに混入しています。
    goto :err_exit
)
if exist "%WORKSPACE_DIR%dist\MeSA\docs\CASE_C_PUBLIC_SUMMARY_DRAFT.md" (
    echo [ERROR] 配布対象外の docs\CASE_C_PUBLIC_SUMMARY_DRAFT.md が配布フォルダーに混入しています。
    goto :err_exit
)
if exist "%WORKSPACE_DIR%dist\MeSA\docs\archive" (
    echo [ERROR] 配布対象外の docs\archive が配布フォルダーに混入しています。
    goto :err_exit
)
if exist "%WORKSPACE_DIR%dist\MeSA\docs\RELEASE_CRITERIA.md" (
    echo [ERROR] 配布対象外の docs\RELEASE_CRITERIA.md が配布フォルダーに混入しています。
    goto :err_exit
)
if exist "%WORKSPACE_DIR%dist\MeSA\docs\PRE_RELEASE_PREPARATION_ROADMAP.md" (
    echo [ERROR] 配布対象外の docs\PRE_RELEASE_PREPARATION_ROADMAP.md が配布フォルダーに混入しています。
    goto :err_exit
)
if exist "%WORKSPACE_DIR%dist\MeSA\.git" (
    echo [ERROR] 配布対象外の .git が配布フォルダーに混入しています。
    goto :err_exit
)
if exist "%WORKSPACE_DIR%dist\MeSA\tests" (
    echo [ERROR] 配布対象外の tests が配布フォルダーに混入しています。
    goto :err_exit
)
if exist "%WORKSPACE_DIR%dist\MeSA\profiles.dat" (
    echo [ERROR] 配布対象外の profiles.dat が配布フォルダーに混入しています。
    goto :err_exit
)
if not exist "%WORKSPACE_DIR%dist\MeSA\licenses\source\certifi-2026.7.22.tar.gz" (
    echo [ERROR] 配布フォルダーに certifi ソースアーカイブが配置されていません。
    goto :err_exit
)

echo [INFO] Open Beta 配布文書・同梱リソース整合検証および禁止ファイル走査を実行中...
"%VENV_PYTHON%" -c "import hashlib, pathlib, sys; root=pathlib.Path('dist/MeSA'); src_terms=pathlib.Path('docs/USER_TERMS_AND_DISCLAIMER.md').read_bytes(); dst_terms=(root/'docs/USER_TERMS_AND_DISCLAIMER.md').read_bytes(); int_terms=(root/'_internal/docs/USER_TERMS_AND_DISCLAIMER.md').read_bytes(); int_cat=(root/'_internal/model_catalog.json').exists(); allowed_docs={'user_manual.md','user_terms_and_disclaimer.md','data_privacy_and_security_policy.md'}; docs_items=list((root/'docs').iterdir()); extra_docs=[p.name for p in docs_items if p.is_dir() or p.name.lower() not in allowed_docs]; bad_names={'case_c_public_summary.md','closed_beta_guide.md','case_c_public_summary_draft.md','release_criteria.md','pre_release_preparation_roadmap.md','profiles.dat'}; bad_dirs={'.git','tests','archive'}; bad=[str(p.relative_to(root)) for p in root.rglob('*') if any(pt.lower() in bad_dirs for pt in p.parts) or (p.is_file() and (p.suffix.lower()=='.py' or p.name.lower() in bad_names or p.name.lower().startswith('profiles.dat')))]; ok=(src_terms==dst_terms==int_terms and int_cat and not extra_docs and not bad); sys.stderr.write(f'OPEN_BETA_CHECK terms_match={src_terms==dst_terms==int_terms} catalog={int_cat} extra_docs={extra_docs} bad={bad}\n') if not ok else None; sys.exit(0 if ok else 1)"
if errorlevel 1 (
    echo [ERROR] Open Beta 配布文書・同梱リソース整合検証または禁止ファイル検査に失敗しました。
    goto :err_exit
)

:: E. ネイティブ DLL 3個の配置確認
if not exist "%WORKSPACE_DIR%dist\MeSA\_internal\lib\libogg.dll" goto :err_missing_dll
if not exist "%WORKSPACE_DIR%dist\MeSA\_internal\lib\opus.dll" goto :err_missing_dll
if not exist "%WORKSPACE_DIR%dist\MeSA\_internal\lib\opusenc.dll" goto :err_missing_dll

echo.
echo ======================================================================
echo   ビルドおよび配布物配置が正常に完了しました！
echo   出力先: dist\MeSA\MeSA.exe
echo   ライセンス通知: dist\MeSA\THIRD_PARTY_NOTICES.md
echo   ライセンス原文: dist\MeSA\licenses\
echo   ネイティブDLL: dist\MeSA\_internal\lib\ [libogg, opus, opusenc]
echo   配布文書: dist\MeSA\docs\ [USER_MANUAL, USER_TERMS, DATA_PRIVACY]
echo ======================================================================
echo.

:: ----------------------------------------------------------------------
:: 6. 終了処理 (対話実行時のみ pause)
:: ----------------------------------------------------------------------
if "%1"=="--no-pause" exit /b 0

echo %cmdcmdline% | findstr /i /c:"cmd /c" > nul
if not errorlevel 1 (
    pause
)
exit /b 0

:err_clean
echo [ERROR] クリーンビルド対象ディレクトリ [build\MedicalSOAPAssistant または dist\MeSA] の事前削除または検証に失敗しました。
echo         別のプロセス（MeSA.exe 等）がファイルを使用していないか確認してください。
goto :err_exit

:err_venv_create
echo [ERROR] .venv_build の作成に失敗しました。
goto :err_exit

:err_venv_mismatch
echo [ERROR] 既存の .venv_build が Python 3.14.8 [64-bit] と整合しません。
echo         予期しないバージョンの破壊を防止するため、自動削除・再作成は行いません。
echo         手動で .venv_build を確認・削除してから再実行してください。
goto :err_exit

:err_no_reqs
echo [ERROR] requirements-build.txt が見つかりません。
goto :err_exit

:err_deps_install
echo [ERROR] 依存パッケージのインストールに失敗しました。
echo         ネットワーク接続および requirements-build.txt を確認してください。
goto :err_exit

:err_pyi_build
echo.
echo [ERROR] PyInstaller によるビルド中にエラーが発生しました。
goto :err_exit

:err_no_exe
echo [ERROR] ビルド成果物 [dist\MeSA\MeSA.exe] が生成されていません。
goto :err_exit

:err_missing_src
echo [ERROR] コピー元となる必須配布文書またはライセンスアーカイブが見つかりません。
goto :err_exit

:err_copy
echo [ERROR] 配布文書またはライセンスのコピー中にエラーが発生しました。
goto :err_exit

:err_missing_dll
echo [ERROR] 必須のネイティブDLL [libogg, opus, opusenc] が dist\MeSA\_internal\lib に配置されていません。
goto :err_exit

:err_exit
echo.
echo ======================================================================
echo   ビルドは異常終了しました。
echo ======================================================================
if "%1"=="--no-pause" exit /b 1

echo %cmdcmdline% | findstr /i /c:"cmd /c" > nul
if not errorlevel 1 (
    pause
)
exit /b 1
