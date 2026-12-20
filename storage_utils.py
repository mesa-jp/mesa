"""
MeSA Storage Utils モジュール (v5.1 確定仕様準拠)
設定ファイル・重要構成データの不可分（アトミック）書き込みおよび一時ファイル安全後始末ユーティリティ。

【設計原則】
1. 完全アトミック性:
   同一ディレクトリ内に一意な一時ファイルを作成し、flush / os.fsync による物理同期および
   完全クローズ後に os.replace() で対象ファイルを不可分に置換。
2. 一時ファイル衝突防止・追跡管理:
   一時ファイル名は固定名 (.tmp) を使用せず、UUIDおよびPIDを付与した一意名を採用し、
   並行処理時の名前空間衝突を防止。
3. 確実な後始末 (Fail-Safe Cleanup):
   書き込み・同期・置換処理のいずれかで例外が発生した場合、try...finally により
   当該処理が作成した一時ファイルのみを確実に削除。
4. 元ファイル保護 (Fail-Closed Integrity):
   書き込み途中でのプロセス中断や例外発生時、既存の正式ファイルは一切変更されない。
5. プロセス内並行書き込み排他制御:
   同一ファイルパスに対する並行書き込み競合を防止するため、正規化パス単位の RLock を適用。
6. 属性・権限の保全:
   置換前に対象ファイルが存在する場合、パーミッション属性 (st_mode) の複製を試行。
"""

import os
import json
import stat
import time
import uuid
import shutil
import logging
import threading
from typing import Any, Callable, IO


def _get_logger() -> logging.Logger:
    try:
        from app_paths import get_keyring_service_name
        service_name = get_keyring_service_name()
    except Exception:
        service_name = "MedicalSOAPAssistant"
    return logging.getLogger(f"{service_name}.storage_utils")


def _sanitize_log_text(text: str) -> str:
    try:
        from app_logger import PrivacySanitizingFilter
        return PrivacySanitizingFilter.sanitize_text(text)
    except Exception:
        return text


logger = _get_logger()
_REPLACE_RETRY_DELAYS = (0.03, 0.05, 0.07, 0.10)

_LOCK_REGISTRY: dict[str, threading.RLock] = {}
_REGISTRY_LOCK = threading.Lock()


def get_file_lock(filepath: str) -> threading.RLock:
    """正規化された絶対パスごとに一意な RLock を取得（プロセス内並行排他制御）"""
    norm = os.path.normcase(os.path.abspath(filepath))
    with _REGISTRY_LOCK:
        if norm not in _LOCK_REGISTRY:
            _LOCK_REGISTRY[norm] = threading.RLock()
        return _LOCK_REGISTRY[norm]


def _atomic_write_file_internal(
    filepath: str,
    writer_func: Callable[[IO], None],
    mode: str,
    encoding: str | None = None,
    newline: str | None = None,
    make_dirs: bool = True,
) -> None:
    """
    内部共通アトミック書き込みコア処理。
    一時ファイル作成 -> データ書き込み -> flush -> fsync -> close -> copymode -> replace -> finallyクリーンアップ。
    """
    abs_path = os.path.abspath(filepath)
    dir_name = os.path.dirname(abs_path)

    if make_dirs and dir_name:
        os.makedirs(dir_name, exist_ok=True)

    base_name = os.path.basename(abs_path)
    unique_suffix = f".tmp_{uuid.uuid4().hex[:8]}_{os.getpid()}"
    tmp_path = os.path.join(dir_name, f"{base_name}{unique_suffix}")

    success = False
    with get_file_lock(abs_path):
        try:
            # 1. 一時ファイルへ書き込み
            open_kwargs = {"mode": mode}
            if "b" not in mode:
                open_kwargs["encoding"] = encoding or "utf-8"
                if newline is not None:
                    open_kwargs["newline"] = newline

            with open(tmp_path, **open_kwargs) as f:
                writer_func(f)
                # 2. flush
                f.flush()
                # 3. os.fsync
                os.fsync(f.fileno())

            # 4. 属性の継承（既存ファイルが存在する場合）
            if os.path.exists(abs_path):
                try:
                    shutil.copymode(abs_path, tmp_path)
                except Exception as ce:
                    _get_logger().debug(
                        f"copymode failed for {_sanitize_log_text(tmp_path)} -> {_sanitize_log_text(abs_path)}: {_sanitize_log_text(str(ce))}"
                    )

            # 5. アトミック置換（Windows Defender 等の一時ロックに対する短時間リトライ付き）
            for attempt in range(len(_REPLACE_RETRY_DELAYS) + 1):
                try:
                    os.replace(tmp_path, abs_path)
                    break
                except OSError as rep_err:
                    is_retryable = isinstance(rep_err, PermissionError) or getattr(rep_err, "winerror", None) in (5, 32)
                    if is_retryable and attempt < len(_REPLACE_RETRY_DELAYS):
                        time.sleep(_REPLACE_RETRY_DELAYS[attempt])
                        continue
                    raise
            success = True

        finally:
            if not success and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    try:
                        os.chmod(tmp_path, stat.S_IWRITE)
                        os.remove(tmp_path)
                    except Exception as rm_err:
                        _get_logger().warning(
                            f"一時ファイル({_sanitize_log_text(tmp_path)})の後始末に失敗しました: {_sanitize_log_text(str(rm_err))}"
                        )


def atomic_write_bytes(filepath: str, data: bytes, make_dirs: bool = True) -> None:
    """
    バイナリデータをアトミックに保存。
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(f"data must be bytes-like, got {type(data).__name__}")
    _atomic_write_file_internal(
        filepath=filepath,
        writer_func=lambda f: f.write(data),
        mode="wb",
        make_dirs=make_dirs,
    )


def atomic_write_text(
    filepath: str,
    text: str,
    encoding: str = "utf-8",
    newline: str | None = None,
    make_dirs: bool = True,
) -> None:
    """
    テキストデータをアトミックに保存。
    """
    if not isinstance(text, str):
        raise TypeError(f"text must be str, got {type(text).__name__}")
    _atomic_write_file_internal(
        filepath=filepath,
        writer_func=lambda f: f.write(text),
        mode="w",
        encoding=encoding,
        newline=newline,
        make_dirs=make_dirs,
    )


def atomic_write_json(
    filepath: str,
    data: Any,
    encoding: str = "utf-8",
    indent: int = 2,
    ensure_ascii: bool = False,
    make_dirs: bool = True,
) -> None:
    """
    JSON データをアトミックに保存。
    """
    def _json_writer(f: IO) -> None:
        json.dump(data, f, indent=indent, ensure_ascii=ensure_ascii, allow_nan=False)

    _atomic_write_file_internal(
        filepath=filepath,
        writer_func=_json_writer,
        mode="w",
        encoding=encoding,
        make_dirs=make_dirs,
    )
