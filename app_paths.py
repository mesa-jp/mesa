"""
Application Paths and Identity Centralization Module for MeSA.
All local data storage locations, directory resolutions, keyring service namespaces,
and mutex identifiers MUST be resolved through this module.

Standardized official identifiers:
- Data Directory: %LOCALAPPDATA%\\MedicalSOAPAssistant\\
- Credential Service: MedicalSOAPAssistant
- Named Mutex: MedicalSOAPAssistant_SingleInstance_Mutex
"""

import os
import sys
from pathlib import Path
from typing import Optional

# Application data storage directory name
APP_DATA_DIR_NAME = "MedicalSOAPAssistant"

# Credential Manager (Keyring) service namespace
CREDENTIAL_SERVICE_NAME = "MedicalSOAPAssistant"

# Single Instance Named Mutex name
SINGLE_INSTANCE_MUTEX_NAME = "MedicalSOAPAssistant_SingleInstance_Mutex"

# Application display name
APP_DISPLAY_NAME = "MeSA (Medical SOAP Assistant)"

# Test hooks for path redirection (strictly for automated unit tests)
_OVERRIDE_APP_DATA_ROOT: Optional[Path] = None
_OVERRIDE_APP_DATA_DIR_NAME: Optional[str] = None
_OVERRIDE_KEYRING_SERVICE_NAME: Optional[str] = None
_OVERRIDE_MUTEX_NAME: Optional[str] = None


def get_app_data_dir_name() -> str:
    """アプリケーションデータ保存先フォルダ名を返却"""
    return _OVERRIDE_APP_DATA_DIR_NAME or APP_DATA_DIR_NAME


def get_keyring_service_name() -> str:
    """
    Windows Credential Manager / Keyring のサービス名前空間を返却。
    正式名称 'MedicalSOAPAssistant' を使用。
    """
    return _OVERRIDE_KEYRING_SERVICE_NAME or CREDENTIAL_SERVICE_NAME


def get_mutex_name() -> str:
    """
    多重起動防止用 Named Mutex 名を返却。
    正式名称 'MedicalSOAPAssistant_SingleInstance_Mutex' を使用。
    """
    return _OVERRIDE_MUTEX_NAME or SINGLE_INSTANCE_MUTEX_NAME


def get_app_display_name() -> str:
    """UIウィンドウやダイアログの表示用タイトルを返却"""
    return APP_DISPLAY_NAME


def get_app_instance_id() -> str:
    """非推奨・後方互換用: アプリケーション識別子（Keyring サービス名）を返却"""
    return get_keyring_service_name()


def get_app_data_root() -> Path:
    """
    アプリケーションのデータ保存先ルートディレクトリを解決・返却。
    既定: %LOCALAPPDATA%\\MedicalSOAPAssistant\\

    【安全性設計】
    - LOCALAPPDATA が未設定・空文字・相対パスの場合は即時 RuntimeError を発生させ、
      安全が確認できない状態での起動や意図しないフォールバックを防止。
    """
    if _OVERRIDE_APP_DATA_ROOT is not None:
        root = _OVERRIDE_APP_DATA_ROOT
    else:
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if not local_app or not os.path.isabs(local_app):
            raise RuntimeError(
                "LOCALAPPDATA 環境変数が取得できないか無効です。安全のため起動を中止します。"
            )
        root = Path(local_app) / get_app_data_dir_name()

    root.mkdir(parents=True, exist_ok=True)
    return root


def get_config_dir() -> Path:
    """設定ディレクトリ (<root>/config) を解決・自動作成"""
    d = get_app_data_root() / "config"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_profiles_path() -> Path:
    """DPAPI で保護された正規設定ファイル profiles.dat のファイルパスを返却"""
    return get_config_dir() / "profiles.dat"


def get_soap_instructions_path() -> Path:
    """医師が編集可能なSOAP生成指示ファイル (soap_instructions.txt) のファイルパスを返却"""
    return get_config_dir() / "soap_instructions.txt"


def get_legacy_prompt_path() -> Path:
    """移行用: 旧 system_prompt.txt のファイルパスを返却"""
    return get_config_dir() / "system_prompt.txt"


def get_prompt_path() -> Path:
    """後方互換用: soap_instructions.txt (存在しない場合は旧 system_prompt.txt) のパスを返却"""
    new_path = get_soap_instructions_path()
    if new_path.exists():
        return new_path
    legacy_path = get_legacy_prompt_path()
    if legacy_path.exists():
        return legacy_path
    return new_path


def get_dict_path() -> Path:
    """dictionary.json のファイルパスを返却"""
    return get_config_dir() / "dictionary.json"


def get_app_settings_path() -> Path:
    """app_settings.json のファイルパスを返却"""
    return get_config_dir() / "app_settings.json"


def get_records_dir() -> Path:
    """
    録音データ保存ディレクトリ (<root>/records) を解決・自動作成。
    テスト分離用の環境変数 MESA_RECORDS_DIR が絶対パスで指定されている場合はそれを優先。
    """
    custom = "" if getattr(sys, "frozen", False) else os.environ.get("MESA_RECORDS_DIR", "").strip()
    if custom and os.path.isabs(custom):
        p = Path(custom)
    else:
        p = get_app_data_root() / "records"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_default_records_dir() -> str:
    """get_records_dir() の文字列表現を返却 (インターフェース互換用)"""
    return str(get_records_dir())


def get_temp_dir() -> Path:
    """一時ファイル作業ディレクトリ (<root>/Temp) を解決・自動作成"""
    d = get_app_data_root() / "Temp"
    d.mkdir(parents=True, exist_ok=True)
    return d


# 互換用エイリアス
get_app_temp_dir = get_temp_dir


def get_logs_dir() -> Path:
    """ログディレクトリ (<root>/logs) を解決・自動作成"""
    d = get_app_data_root() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_asset_path(filename: str) -> Path:
    """
    アプリケーション同梱アセット (アイコン、定義ファイル等) の絶対パスを解決。
    PyInstaller バンドル時 (sys._MEIPASS) およびリポジトリ開発環境の双方に対応。
    """
    if hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS")) / filename
    repo_root = Path(__file__).resolve().parent
    target = repo_root / filename
    if target.exists():
        return target
    return Path.cwd() / filename


def get_app_icon_path() -> Optional[str]:
    """アプリケーションアイコン (.ico) のファイルパス文字列を返却 (存在しない場合は None)"""
    p = get_asset_path("mesa_icon.ico")
    return str(p) if p.exists() else None


def get_distribution_doc_path(filename: str) -> Optional[Path]:
    """
    配布物ルートに配置された文書ファイル (THIRD_PARTY_NOTICES.md, LICENSE.txt 等) の
    絶対パスを解決・返却する。存在しない場合は None。

    - PyInstaller ビルド時: MeSA.exe と同じディレクトリを優先探索
    - 開発環境: リポジトリルートを探索
    """
    clean_name = str(filename or "").strip()
    if (
        not clean_name
        or os.path.isabs(clean_name)
        or Path(clean_name).drive
        or ".." in Path(clean_name).parts
    ):
        return None

    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / clean_name)
    if hasattr(sys, "_MEIPASS"):
        candidates.append(Path(getattr(sys, "_MEIPASS")) / clean_name)
    candidates.append(Path(__file__).resolve().parent / clean_name)

    for cand in candidates:
        if cand.is_file():
            return cand
    return None


# ----------------------------------------------------------------------
# テスト専用オーバーライドAPI (本番データ汚染防止用)
# ----------------------------------------------------------------------
def set_override_app_data_root(root: Optional[Path]) -> None:
    """テスト用にデータ保存ルートを一時ディレクトリ等へ差し替え"""
    global _OVERRIDE_APP_DATA_ROOT
    _OVERRIDE_APP_DATA_ROOT = root


def set_override_app_data_dir_name(dir_name: Optional[str]) -> None:
    """テスト用にデータフォルダ名を差し替え"""
    global _OVERRIDE_APP_DATA_DIR_NAME
    _OVERRIDE_APP_DATA_DIR_NAME = dir_name


def set_override_keyring_service_name(service_name: Optional[str]) -> None:
    """テスト用にKeyringサービス名を差し替え"""
    global _OVERRIDE_KEYRING_SERVICE_NAME
    _OVERRIDE_KEYRING_SERVICE_NAME = service_name


def set_override_mutex_name(mutex_name: Optional[str]) -> None:
    """テスト用にMutex名を差し替え"""
    global _OVERRIDE_MUTEX_NAME
    _OVERRIDE_MUTEX_NAME = mutex_name


def set_override_instance_id(instance_id: Optional[str]) -> None:
    """後方互換用テストフック: Keyring サービス名および Mutex 名の双方を一括差し替え"""
    global _OVERRIDE_KEYRING_SERVICE_NAME, _OVERRIDE_MUTEX_NAME
    _OVERRIDE_KEYRING_SERVICE_NAME = instance_id
    _OVERRIDE_MUTEX_NAME = f"{instance_id}_SingleInstance_Mutex" if instance_id else None
