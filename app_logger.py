import os
import re
import sys
import logging
import threading
import urllib.parse
from logging.handlers import RotatingFileHandler
from pathlib import Path


class PrivacySanitizingFilter(logging.Filter):
    """
    医療情報システムの安全管理に関するガイドラインに準拠し、
    ログに混入してはならない機密情報（APIキー、トークン、タイムスタンプ付き音声ファイル名等）
    を最終防衛線として自動マスキングするフィルター。
    """
    # 実行時に登録された秘密値（固有プレフィックスを持たない AmiVoice APIキー等の完全一致マスク用）
    _SECRETS_LOCK = threading.Lock()
    _REGISTERED_SECRETS: set[str] = set()
    _SORTED_SECRETS: tuple[str, ...] = ()
    _MIN_REGISTERED_SECRET_LEN: int = 8

    # 1. Bearer認証トークン (Google ya29/AQ、Amazon Bedrock ABSK...=、URLエンコード混在、AmiVoice Bearer 等)
    _RE_BEARER = re.compile(r'(?i)\bbearer\s+(?:%[0-9A-Fa-f]{2}|[A-Za-z0-9._~+/=-])+')
    _RE_TOKEN = _RE_BEARER  # 後方互換性エイリアス

    # 2. 従来型Google APIキー: AIza...
    _RE_API_KEY = re.compile(r'\bAIza[0-9A-Za-z-_]+')

    # 3. Google AI Studio Authorization Key: AQ.... (可変長・英数字ハイフンアンダースコア・ドット区切り対応)
    _RE_AQ_KEY = re.compile(r'\bAQ\.[0-9A-Za-z-_]+(?:\.[0-9A-Za-z-_]+)*')

    # 4. OAuthアクセストークン: ya29.... (Bearer表記なしで単独出現する場合も捕捉)
    _RE_YA29_TOKEN = re.compile(r'\bya29\.[0-9A-Za-z-_]+(?:\.[0-9A-Za-z-_]+)*')

    # 5. Amazon Bedrock APIキー (ABSK... / URLエンコード混在対応) および AWS IAM アクセスキー ID
    _RE_BEDROCK_KEY = re.compile(r'\bABSK(?:%[0-9A-Fa-f]{2}|[A-Za-z0-9._~+/=-])+')
    _RE_AWS_ACCESS_KEY = re.compile(r'\b(?:AKIA|ASIA)[0-9A-Z]{16}\b')

    # 6. AmiVoice フォーム/クエリ形式の認証パラメータ (u=<token>)
    _RE_AMIVOICE_U_PARAM = re.compile(r'(?i)(\bu=)[^\s&"\'}\]]+')

    # 7. タイムスタンプ付き音声ファイル名パターン (rec_YYYYMMDD_HHMMSS... / YYYYMMDD_HHMMSS-YYYYMMDD_HHMMSS...)
    _RE_REC_FNAME = re.compile(r'[^\s\\/:*?"<>|]+\.(?:wav|ogg|mp3|m4a|flac|wma|aac)', re.IGNORECASE)

    # 8. Windows User profile directory path (単一・二重バックスラッシュ/スラッシュ、引用符区切り、スペース入り名対応)
    _RE_USER_PATH = re.compile(
        r'(?i)[a-z]:(?:[/\\]{1,2})users(?:[/\\]{1,2})[^/\\"\'\r\n<>|*?]+(?:[/\\]{1,2}|(?=["\'\r\n<>|*?]|$))'
    )

    @classmethod
    def _rebuild_sorted_secrets_locked(cls) -> None:
        cls._SORTED_SECRETS = tuple(sorted(cls._REGISTERED_SECRETS, key=len, reverse=True))

    @classmethod
    def register_secret(cls, secret: str) -> None:
        """実行時シークレット（および URL エンコード形）を完全一致マスク対象へ登録する。"""
        if not isinstance(secret, str):
            return
        cleaned = secret.strip()
        if len(cleaned) < cls._MIN_REGISTERED_SECRET_LEN:
            return
        encoded = urllib.parse.quote(cleaned, safe="")
        with cls._SECRETS_LOCK:
            cls._REGISTERED_SECRETS.add(cleaned)
            if encoded and encoded != cleaned:
                cls._REGISTERED_SECRETS.add(encoded)
            cls._rebuild_sorted_secrets_locked()

    @classmethod
    def unregister_secret(cls, secret: str) -> None:
        if not isinstance(secret, str):
            return
        cleaned = secret.strip()
        encoded = urllib.parse.quote(cleaned, safe="")
        with cls._SECRETS_LOCK:
            cls._REGISTERED_SECRETS.discard(cleaned)
            if encoded and encoded != cleaned:
                cls._REGISTERED_SECRETS.discard(encoded)
            cls._rebuild_sorted_secrets_locked()

    @classmethod
    def clear_registered_secrets(cls) -> None:
        with cls._SECRETS_LOCK:
            cls._REGISTERED_SECRETS.clear()
            cls._SORTED_SECRETS = ()

    @classmethod
    def sanitize_text(cls, text: str) -> str:
        if not isinstance(text, str):
            return text
        # 0. 登録済みシークレットの完全一致置換（キャッシュ済み長順タプルで軽量置換）
        with cls._SECRETS_LOCK:
            secrets_snapshot = cls._SORTED_SECRETS
        for sec in secrets_snapshot:
            if sec in text:
                text = text.replace(sec, '***[MASKED]')
        # 1. Bearer トークンを先行置換（トークン本体と一体としてマスク）
        text = cls._RE_BEARER.sub('Bearer ***[MASKED]', text)
        # 2. 単独出現の API キーおよび各種トークンを置換
        text = cls._RE_API_KEY.sub('AIza***[MASKED]', text)
        text = cls._RE_AQ_KEY.sub('AQ***[MASKED]', text)
        text = cls._RE_YA29_TOKEN.sub('ya29***[MASKED]', text)
        text = cls._RE_BEDROCK_KEY.sub('ABSK***[MASKED]', text)
        text = cls._RE_AWS_ACCESS_KEY.sub('AWS***[MASKED]', text)
        text = cls._RE_AMIVOICE_U_PARAM.sub(r'\1***[MASKED]', text)
        # 3. 音声ファイル名
        text = cls._RE_REC_FNAME.sub('[AUDIO_FILE]', text)
        # 4. ユーザープロファイルディレクトリパス
        text = cls._RE_USER_PATH.sub(r'C:\\Users\\[USER]\\', text)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self.sanitize_text(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(self.sanitize_text(a) if isinstance(a, str) else a for a in record.args)
            elif isinstance(record.args, dict):
                record.args = {k: (self.sanitize_text(v) if isinstance(v, str) else v) for k, v in record.args.items()}
        if record.exc_text and isinstance(record.exc_text, str):
            record.exc_text = self.sanitize_text(record.exc_text)
        return True


class PrivacySanitizingFormatter(logging.Formatter):
    """
    ログフォーマッター。
    フォーマット後の最終文字列（例外トレースバック・スタック情報含む）
    に対して機密情報・個人情報等のサニタイズを確実に適用する。
    """
    def format(self, record: logging.LogRecord) -> str:
        s = super().format(record)
        return PrivacySanitizingFilter.sanitize_text(s)

    def formatException(self, ei) -> str:
        text = super().formatException(ei)
        return PrivacySanitizingFilter.sanitize_text(text)

    def formatStack(self, stack_info: str) -> str:
        s = super().formatStack(stack_info)
        return PrivacySanitizingFilter.sanitize_text(s)


def get_safe_error_summary(err: Exception) -> str:
    """
    例外オブジェクトから個人情報・ファイル名・APIキーを排除した安全なエラー要約を抽出。
    """
    if err is None:
        return "不明なエラー"
    err_str = str(err)

    # 典型的なHTTPステータスやAPIエラーコードの抽出（bytes/lines/ms 等の単位数値は除外）
    status_match = re.search(
        r'(?i)(?<!line\s)(?<!row\s)\b(400|401|403|404|408|429|500|502|503|504)\b(?!\s*(?:bytes?|kb|mb|gb|lines?|ms|sec|s|px)\b)',
        err_str,
    )
    if status_match:
        code = status_match.group(1)
        code_names = {
            "400": "Bad Request",
            "401": "Unauthorized",
            "403": "Forbidden",
            "404": "Not Found",
            "408": "Request Timeout",
            "429": "Too Many Requests",
            "500": "Internal Server Error",
            "502": "Bad Gateway",
            "503": "Service Unavailable",
            "504": "Gateway Timeout",
        }
        name = code_names.get(code, "")
        return f"API Error ({code} {name})".strip()

    err_type = type(err).__name__
    if "Connection" in err_type or "Timeout" in err_type:
        return f"Network Error ({err_type})"
    if "Size" in err_type or "Payload" in err_str:
        return "Payload size limit exceeded"
    if "Permission" in err_type:
        return "File permission error"

    clean = err_str.replace("\r", " ").replace("\n", " ").strip()
    clean = PrivacySanitizingFilter.sanitize_text(clean)

    if len(clean) > 80:
        clean = clean[:77] + "..."
    return f"{err_type}: {clean}"


def setup_logger():
    """
    Sets up the application logger in compliance with MeSA security guidelines.
    """
    from app_paths import get_logs_dir, get_keyring_service_name

    log_dir = Path(get_logs_dir())
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "app.log"

    logger = logging.getLogger(get_keyring_service_name())
    logger.setLevel(logging.INFO)
    logger.propagate = False

    # Check if existing file handler points to current log_path (Windows case-insensitive safe)
    target_log_norm = os.path.normcase(str(log_path.resolve()))
    has_current_file_handler = any(
        isinstance(h, (RotatingFileHandler, logging.FileHandler))
        and getattr(h, "baseFilename", None)
        and os.path.normcase(os.path.abspath(str(getattr(h, "baseFilename")))) == target_log_norm
        for h in logger.handlers
    )
    if has_current_file_handler:
        return logger

    # Clean up old handlers
    for h in list(logger.handlers):
        try:
            h.close()
            logger.removeHandler(h)
        except Exception:
            pass

    sanitizer = PrivacySanitizingFilter()
    formatter = PrivacySanitizingFormatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")

    # Rotating file handler: max 1MB per file, keep 3 backups
    handler = RotatingFileHandler(log_path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(formatter)
    handler.addFilter(sanitizer)
    logger.addHandler(handler)

    # Console stream handler (skip safely in windowed PyInstaller builds where sys.stderr is None)
    if sys.stderr is not None:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        console_handler.addFilter(sanitizer)
        logger.addHandler(console_handler)

    return logger
