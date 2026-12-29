"""録音ファイル単位 DEK（Data Encryption Key）管理モジュール。

MeSA v2.5.0 のローカル音声完全暗号化（`.mesaenc`）において、
1 録音ごとに一意な 256-bit DEK を生成・保管・取得・破棄・孤児清掃するための
抽象インターフェース (`RecordingKeyStore`) および実装を提供する。

【設計原則】
1. 鍵の完全分離:
   - AI 接続プロファイルの API キー (`cred_*`) および旧 HMAC 署名鍵 (`mesa_audio_vault_*`)
     とはアカウント名前空間を厳格に分離し、接頭辞 `mesa_rec_dek:<32hex>` のみを取り扱う。
2. Fail-Closed:
   - Windows 本番利用時は `WinVaultKeyring` 以外のバックエンドを拒否する。
   - 書き込み後は必ず読み戻し検証を行い、不一致や障害時はロールバックして例外を送出する。
   - 孤児 DEK 清掃では `records_dir` またはいずれかの `.mesaenc` ファイルが読み取り不能な場合、
     あるいは資格情報列挙 API が障害を返した場合、誤削除防止のため 1 件も削除せず中断する。
3. 将来拡張性:
   - `RecordingKeyStore` (ABC) を介して利用することで、将来のオンメモリ限定鍵ストアや
     パスフレーズ派生鍵ストア等へ容易に差し替え可能にする。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import hmac
import json
import os
import re
import secrets
import sys
import time
from typing import Callable, Iterable, Optional, Sequence
import uuid

import keyring

from app_paths import get_keyring_service_name

DEK_SCHEMA_VERSION = 1
DEK_BYTE_LENGTH = 32  # AES-256
DEK_HEX_LENGTH = DEK_BYTE_LENGTH * 2
DEK_ACCOUNT_PREFIX = "mesa_rec_dek:"

ENV_PROD = "PROD"
ENV_TEST = "TEST"

_REC_ID_HEX_RE = re.compile(r"^[0-9a-f]{32}$")
_HEX_64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_MESAENC_MAGIC = b"MSEN"
_MESAENC_MIN_HEADER_FOR_REC_ID = 24  # magic(4) + ver(2) + env(1) + flags(1) + rec_id(16)

# Win32 Credential Manager constants
_CRED_TYPE_GENERIC = 1
_WINERROR_NOT_FOUND = 1168


class RecordingKeyStoreError(RuntimeError):
    """DEK ストアの一般的な読み書き・列挙・検証障害。"""


class RecordingKeyBackendError(RecordingKeyStoreError):
    """安全でない、または利用不能な keyring バックエンドが検出された。"""


class RecordingKeySchemaError(RecordingKeyStoreError):
    """未知のスキーマバージョンの DEK ペイロードが検出された（前方互換 Fail-Closed）。"""


class RecordingKeyCorruptError(RecordingKeyStoreError):
    """DEK ペイロードの形式破損または rec_id / env 整合性違反が検出された。"""


def generate_rec_id_hex() -> str:
    """新規録音 ID（UUIDv4・32 文字小文字 hex）を生成する。"""
    return uuid.uuid4().hex


def validate_rec_id_hex(rec_id: str) -> str:
    """録音 ID が厳密な 32 文字小文字 hex であることを検証して返す。"""
    if not isinstance(rec_id, str) or not _REC_ID_HEX_RE.match(rec_id):
        raise ValueError("rec_id は 32 文字の小文字 16 進数文字列である必要があります。")
    return rec_id


def normalize_recording_env(env: str) -> str:
    """環境指定文字列を 'PROD' または 'TEST' へ正規化する。"""
    if not isinstance(env, str):
        raise ValueError("env は文字列である必要があります。")
    upper = env.strip().upper()
    if upper in ("PROD", "PRODUCTION"):
        return ENV_PROD
    if upper == "TEST":
        return ENV_TEST
    raise ValueError(f"未対応の録音環境指定です: {env!r}")


def format_dek_account_name(rec_id: str) -> str:
    """rec_id から keyring アカウント名 (`mesa_rec_dek:<32hex>`) を生成する。"""
    return f"{DEK_ACCOUNT_PREFIX}{validate_rec_id_hex(rec_id)}"


def parse_dek_account_name(account_name: Optional[str]) -> Optional[str]:
    """keyring アカウント名が厳密に `mesa_rec_dek:<32hex>` に一致する場合のみ rec_id を返す。"""
    if not isinstance(account_name, str):
        return None
    if not account_name.startswith(DEK_ACCOUNT_PREFIX):
        return None
    candidate = account_name[len(DEK_ACCOUNT_PREFIX):]
    if _REC_ID_HEX_RE.match(candidate):
        return candidate
    return None


@dataclass(frozen=True)
class RecordingKeyRecord:
    """1 録音に対応する DEK レコード。"""

    version: int
    rec_id: str
    env: str
    dek: bytes
    created_utc_ms: int

    def __post_init__(self) -> None:
        if type(self.version) is not int or self.version != DEK_SCHEMA_VERSION:
            raise ValueError(f"未対応の DEK レコードバージョンです: {self.version!r}")
        validate_rec_id_hex(self.rec_id)
        if self.env not in (ENV_PROD, ENV_TEST):
            raise ValueError(f"不正な環境タグです: {self.env!r}")
        if not isinstance(self.dek, bytes) or len(self.dek) != DEK_BYTE_LENGTH:
            raise ValueError("DEK は 32 バイトの bytes である必要があります。")
        if type(self.created_utc_ms) is not int or self.created_utc_ms < 0:
            raise ValueError("created_utc_ms は 0 以上の整数である必要があります。")

    def __repr__(self) -> str:
        # 秘密鍵バイト列がログ・トレースバックへ露出しないようマスクする
        return (
            f"RecordingKeyRecord(version={self.version}, rec_id={self.rec_id!r}, "
            f"env={self.env!r}, dek='<redacted:{len(self.dek)}B>', "
            f"created_utc_ms={self.created_utc_ms})"
        )


@dataclass(frozen=True)
class OrphanCleanupResult:
    """孤児 DEK 清掃の結果サマリ。"""

    scanned_keys: int = 0
    referenced_rec_ids: int = 0
    protected_rec_ids: int = 0
    deleted_rec_ids: tuple[str, ...] = ()
    failed_delete_rec_ids: tuple[str, ...] = ()
    skipped_unparseable_files: tuple[str, ...] = ()
    aborted_reason: Optional[str] = None

    @property
    def aborted(self) -> bool:
        return self.aborted_reason is not None


def _serialize_record(record: RecordingKeyRecord) -> str:
    payload = {
        "v": record.version,
        "rec_id": record.rec_id,
        "env": record.env,
        "dek": record.dek.hex(),
        "created_utc_ms": record.created_utc_ms,
    }
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=True)


def _deserialize_record(raw_str: str, expected_rec_id: str) -> RecordingKeyRecord:
    if not isinstance(raw_str, str) or not raw_str.strip():
        raise RecordingKeyCorruptError("DEK ペイロードが空または文字列ではありません。")
    try:
        data = json.loads(raw_str)
    except Exception as exc:
        raise RecordingKeyCorruptError("DEK ペイロードの JSON 解析に失敗しました。") from exc

    if not isinstance(data, dict):
        raise RecordingKeyCorruptError("DEK ペイロードのルートがオブジェクトではありません。")

    if "v" not in data or type(data["v"]) is not int:
        raise RecordingKeyCorruptError("DEK ペイロードのバージョンフィールドが不正です。")
    ver = data["v"]
    if ver != DEK_SCHEMA_VERSION:
        raise RecordingKeySchemaError(f"未対応の DEK スキーマバージョンです: v={ver}")

    rec_id = data.get("rec_id")
    if not isinstance(rec_id, str) or not _REC_ID_HEX_RE.match(rec_id):
        raise RecordingKeyCorruptError("DEK ペイロードの rec_id が不正です。")
    if not hmac.compare_digest(rec_id, expected_rec_id):
        raise RecordingKeyCorruptError("DEK ペイロード内の rec_id が参照キーと一致しません。")

    env = data.get("env")
    if env not in (ENV_PROD, ENV_TEST):
        raise RecordingKeyCorruptError("DEK ペイロードの env が不正です。")

    dek_hex = data.get("dek")
    if not isinstance(dek_hex, str) or not _HEX_64_RE.match(dek_hex):
        raise RecordingKeyCorruptError("DEK ペイロードの dek が 64 文字 16 進数ではありません。")
    dek_bytes = bytes.fromhex(dek_hex)

    created_utc_ms = data.get("created_utc_ms")
    if type(created_utc_ms) is not int or created_utc_ms < 0:
        raise RecordingKeyCorruptError("DEK ペイロードの created_utc_ms が不正です。")

    return RecordingKeyRecord(
        version=ver,
        rec_id=rec_id,
        env=env,
        dek=dek_bytes,
        created_utc_ms=created_utc_ms,
    )


def _scan_mesaenc_rec_ids(records_dir: str) -> tuple[Optional[set[str]], list[str], Optional[str]]:
    """records_dir 内の全 `.mesaenc`（確定済み・仮名 `temp_recording_*.mesaenc` 含む）から rec_id を収集する。

    Returns:
        (referenced_rec_ids or None on Fail-Closed abort, skipped_unparseable_files, aborted_reason)
    """
    if not records_dir or not os.path.isdir(records_dir):
        return None, [], "records_dir_not_found"

    referenced: set[str] = set()
    skipped: list[str] = []

    try:
        entries = list(os.scandir(records_dir))
    except OSError:
        return None, [], "records_dir_unreadable"

    for entry in entries:
        try:
            is_file = entry.is_file(follow_symlinks=False)
        except OSError:
            return None, [], f"entry_stat_failed:{entry.name}"
        if not is_file:
            continue
        if not entry.name.lower().endswith(".mesaenc"):
            continue
        try:
            with open(entry.path, "rb") as fh:
                head = fh.read(_MESAENC_MIN_HEADER_FOR_REC_ID)
        except OSError:
            # 読み取り不能な .mesaenc の rec_id は特定できないため Fail-Closed で清掃中止
            return None, [], f"file_unreadable:{entry.name}"

        if len(head) < _MESAENC_MIN_HEADER_FOR_REC_ID or head[:4] != _MESAENC_MAGIC:
            skipped.append(entry.name)
            continue

        # フォーマットバージョンが未知であっても rec_id 位置 (8..24) が読める場合は安全側で保護する
        rec_id_hex = head[8:24].hex()
        referenced.add(rec_id_hex)

    return referenced, skipped, None


class RecordingKeyStore(ABC):
    """録音ファイル単位 DEK ストアの抽象基底クラス。"""

    @abstractmethod
    def create_key(
        self,
        rec_id: str,
        env: str,
        *,
        created_utc_ms: Optional[int] = None,
    ) -> RecordingKeyRecord:
        """新規 256-bit DEK を生成・永続化し、保存済みレコードを返す。"""

    @abstractmethod
    def get_key(self, rec_id: str) -> Optional[RecordingKeyRecord]:
        """指定 rec_id の DEK レコードを取得する。存在しない場合のみ None を返す。"""

    @abstractmethod
    def delete_key(self, rec_id: str) -> bool:
        """指定 rec_id の DEK を削除する。削除できたら True、元から不在なら False。"""

    @abstractmethod
    def list_key_ids(self) -> list[str]:
        """このストアに保存されている全 DEK の rec_id 一覧（32 文字小文字 hex）を返す。"""

    def cleanup_orphan_keys(
        self,
        records_dir: str,
        *,
        protected_rec_ids: Optional[Iterable[str]] = None,
    ) -> OrphanCleanupResult:
        """records_dir に実体が存在しない孤児 DEK のみを安全に削除する（Fail-Closed）。

        - `records_dir` の存在確認・一覧取得・各 `.mesaenc` ヘッダ読み取りのいずれかが失敗した場合は
          誤削除防止のため 1 件も削除せず中断する。
        - 確定済みファイルだけでなく `temp_recording_*.mesaenc` も含めた全 `.mesaenc` の rec_id を保護する。
        - 進行中の録音など、追加保護が必要な rec_id は `protected_rec_ids` で指定できる。
        """
        protected: set[str] = set()
        if protected_rec_ids is not None:
            for raw_id in protected_rec_ids:
                try:
                    protected.add(validate_rec_id_hex(raw_id))
                except ValueError:
                    return OrphanCleanupResult(aborted_reason="invalid_protected_rec_id")

        referenced, skipped, abort_reason = _scan_mesaenc_rec_ids(records_dir)
        if abort_reason is not None or referenced is None:
            return OrphanCleanupResult(
                protected_rec_ids=len(protected),
                aborted_reason=abort_reason or "records_scan_failed",
            )

        try:
            stored_ids = self.list_key_ids()
        except RecordingKeyStoreError as exc:
            return OrphanCleanupResult(
                referenced_rec_ids=len(referenced),
                protected_rec_ids=len(protected),
                skipped_unparseable_files=tuple(skipped),
                aborted_reason=f"list_keys_failed:{type(exc).__name__}",
            )

        keep_ids = referenced | protected
        deleted: list[str] = []
        failed: list[str] = []

        for rec_id in stored_ids:
            if rec_id in keep_ids:
                continue
            try:
                if self.delete_key(rec_id):
                    deleted.append(rec_id)
            except RecordingKeyStoreError:
                failed.append(rec_id)

        return OrphanCleanupResult(
            scanned_keys=len(stored_ids),
            referenced_rec_ids=len(referenced),
            protected_rec_ids=len(protected),
            deleted_rec_ids=tuple(deleted),
            failed_delete_rec_ids=tuple(failed),
            skipped_unparseable_files=tuple(skipped),
            aborted_reason=None,
        )


class InMemoryDekStore(RecordingKeyStore):
    """単体テスト・オフライン検証用のメモリ内 DEK ストア実装。"""

    def __init__(self) -> None:
        self._records: dict[str, str] = {}
        self.fail_on_create: bool = False
        self.fail_on_get: bool = False
        self.fail_on_delete: bool = False
        self.fail_on_list: bool = False

    def create_key(
        self,
        rec_id: str,
        env: str,
        *,
        created_utc_ms: Optional[int] = None,
    ) -> RecordingKeyRecord:
        valid_id = validate_rec_id_hex(rec_id)
        norm_env = normalize_recording_env(env)
        if self.fail_on_create:
            raise RecordingKeyStoreError("Simulated create_key failure")
        if valid_id in self._records:
            raise RecordingKeyStoreError(f"DEK が既に存在します: rec_id={valid_id}")

        ts_ms = int(time.time() * 1000) if created_utc_ms is None else created_utc_ms
        if type(ts_ms) is not int or ts_ms < 0:
            raise ValueError("created_utc_ms は 0 以上の整数である必要があります。")

        record = RecordingKeyRecord(
            version=DEK_SCHEMA_VERSION,
            rec_id=valid_id,
            env=norm_env,
            dek=secrets.token_bytes(DEK_BYTE_LENGTH),
            created_utc_ms=ts_ms,
        )
        self._records[valid_id] = _serialize_record(record)
        return record

    def put_raw_for_test(self, rec_id: str, raw_payload: str) -> None:
        """テスト専用: 破損ペイロードや未知スキーマを直接注入する。"""
        self._records[validate_rec_id_hex(rec_id)] = raw_payload

    def get_key(self, rec_id: str) -> Optional[RecordingKeyRecord]:
        valid_id = validate_rec_id_hex(rec_id)
        if self.fail_on_get:
            raise RecordingKeyStoreError("Simulated get_key failure")
        raw = self._records.get(valid_id)
        if raw is None:
            return None
        return _deserialize_record(raw, expected_rec_id=valid_id)

    def delete_key(self, rec_id: str) -> bool:
        valid_id = validate_rec_id_hex(rec_id)
        if self.fail_on_delete:
            raise RecordingKeyStoreError("Simulated delete_key failure")
        if valid_id not in self._records:
            return False
        del self._records[valid_id]
        return True

    def list_key_ids(self) -> list[str]:
        if self.fail_on_list:
            raise RecordingKeyStoreError("Simulated list_key_ids failure")
        return sorted(self._records.keys())


# ---------------------------------------------------------------------------
# Windows Credential Manager (advapi32.CredEnumerateW / WinVaultKeyring)
# ---------------------------------------------------------------------------

class _FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", wintypes.DWORD),
        ("dwHighDateTime", wintypes.DWORD),
    ]


class _CREDENTIAL_ATTRIBUTEW(ctypes.Structure):
    _fields_ = [
        ("Keyword", wintypes.LPWSTR),
        ("Flags", wintypes.DWORD),
        ("ValueSize", wintypes.DWORD),
        ("Value", ctypes.POINTER(ctypes.c_ubyte)),
    ]


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", _FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.POINTER(_CREDENTIAL_ATTRIBUTEW)),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


@dataclass(frozen=True)
class EnumeratedCredentialEntry:
    """CredEnumerateW から抽出したメタデータ（秘密値本体は保持しない）。"""

    cred_type: int
    target_name: str
    user_name: str


def _enumerate_windows_credentials_by_filter(
    filter_pattern: str,
) -> list[EnumeratedCredentialEntry]:
    """advapi32.CredEnumerateW でフィルタ一致する資格情報のメタデータのみを取得する。

    `ERROR_NOT_FOUND (1168)` のみ空リストを返し、その他の Win32 エラーは
    `RecordingKeyStoreError` として Fail-Closed 送出する。
    """
    if sys.platform != "win32":
        raise RecordingKeyBackendError("Windows 以外の環境では CredEnumerateW を使用できません。")

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.CredEnumerateW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(ctypes.POINTER(ctypes.POINTER(_CREDENTIALW))),
    ]
    advapi32.CredEnumerateW.restype = wintypes.BOOL
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    advapi32.CredFree.restype = None

    count = wintypes.DWORD(0)
    creds_ptr = ctypes.POINTER(ctypes.POINTER(_CREDENTIALW))()

    ok = advapi32.CredEnumerateW(
        filter_pattern,
        0,
        ctypes.byref(count),
        ctypes.byref(creds_ptr),
    )
    if not ok:
        win_err = ctypes.get_last_error()
        if win_err == _WINERROR_NOT_FOUND:
            return []
        raise RecordingKeyStoreError(
            f"Windows 資格情報の列挙に失敗しました (CredEnumerateW winerror={win_err})。"
        )

    results: list[EnumeratedCredentialEntry] = []
    try:
        for idx in range(count.value):
            entry_ptr = creds_ptr[idx]
            if not entry_ptr:
                continue
            cred = entry_ptr.contents
            results.append(
                EnumeratedCredentialEntry(
                    cred_type=int(cred.Type),
                    target_name=cred.TargetName or "",
                    user_name=cred.UserName or "",
                )
            )
    finally:
        if creds_ptr:
            advapi32.CredFree(creds_ptr)

    return results


def extract_dek_rec_ids_from_entries(
    entries: Sequence[EnumeratedCredentialEntry],
    service_name: str,
) -> list[str]:
    """列挙された Windows 資格情報一覧から、指定サービス配下の `mesa_rec_dek:<32hex>` のみを厳格抽出する。

    `keyring.backends.Windows.WinVaultKeyring` は以下の 2 形式でエントリを保存する:
    1. 複数エントリ時の退避形式: `TargetName == "{username}@{service_name}"`, `UserName == username`
    2. 最新書き込みスロット形式: `TargetName == service_name`, `UserName == username`

    本関数は `CRED_TYPE_GENERIC` かつ上記 2 形式のいずれかに完全一致し、かつ `UserName` が
    `mesa_rec_dek:<32hex>` に厳密一致するエントリのみを抽出する。
    `cred_*`（AI API キー）・`mesa_audio_vault_*`（HMAC 鍵）・他サービス資格情報は一切抽出しない。
    """
    found: set[str] = set()
    for entry in entries:
        if entry.cred_type != _CRED_TYPE_GENERIC:
            continue
        rec_id = parse_dek_account_name(entry.user_name)
        if rec_id is None:
            continue
        expected_account = f"{DEK_ACCOUNT_PREFIX}{rec_id}"
        expected_compound = f"{expected_account}@{service_name}"
        if entry.target_name == expected_compound or entry.target_name == service_name:
            found.add(rec_id)
    return sorted(found)


class WindowsKeyringDekStore(RecordingKeyStore):
    """Windows 資格情報マネージャー (`WinVaultKeyring`) ベースの DEK ストア実装。"""

    def __init__(
        self,
        service_name: Optional[str] = None,
        *,
        keyring_module=None,
        credential_enumerator: Optional[Callable[[str], Sequence[EnumeratedCredentialEntry]]] = None,
    ) -> None:
        self._service_name = service_name
        self._keyring = keyring_module if keyring_module is not None else keyring
        self._enumerator = (
            credential_enumerator
            if credential_enumerator is not None
            else _enumerate_windows_credentials_by_filter
        )

    @property
    def service_name(self) -> str:
        return self._service_name if self._service_name else get_keyring_service_name()

    def _ensure_secure_backend(self) -> None:
        """本番デフォルト keyring 利用時 (Windows) に WinVaultKeyring 以外を Fail-Closed 拒否する。"""
        if self._keyring is not keyring:
            return
        if sys.platform != "win32":
            raise RecordingKeyBackendError("Windows 以外の環境では WindowsKeyringDekStore を使用できません。")
        try:
            backend = self._keyring.get_keyring()
            from keyring.backends.Windows import WinVaultKeyring
            if not isinstance(backend, WinVaultKeyring):
                raise RecordingKeyBackendError(
                    f"安全でない keyring バックエンド ({type(backend).__name__}) のため DEK 操作を拒否しました。"
                )
        except RecordingKeyBackendError:
            raise
        except Exception as exc:
            raise RecordingKeyBackendError(
                f"Windows 資格情報マネージャーの検証に失敗しました: {exc}"
            ) from exc

    @staticmethod
    def _is_not_found_exception(exc: Exception) -> bool:
        if getattr(exc, "winerror", None) == _WINERROR_NOT_FOUND:
            return True
        try:
            from keyring.errors import PasswordDeleteError
            if isinstance(exc, PasswordDeleteError):
                return True
        except Exception:
            pass
        err_lower = str(exc).lower()
        return "element not found" in err_lower or "not found" in err_lower

    def create_key(
        self,
        rec_id: str,
        env: str,
        *,
        created_utc_ms: Optional[int] = None,
    ) -> RecordingKeyRecord:
        self._ensure_secure_backend()
        valid_id = validate_rec_id_hex(rec_id)
        norm_env = normalize_recording_env(env)
        ts_ms = int(time.time() * 1000) if created_utc_ms is None else created_utc_ms
        if type(ts_ms) is not int or ts_ms < 0:
            raise ValueError("created_utc_ms は 0 以上の整数である必要があります。")

        account = format_dek_account_name(valid_id)
        # 既存 DEK の誤上書きを防止する
        existing = self.get_key(valid_id)
        if existing is not None:
            raise RecordingKeyStoreError(f"DEK が既に登録されています: rec_id={valid_id}")

        record = RecordingKeyRecord(
            version=DEK_SCHEMA_VERSION,
            rec_id=valid_id,
            env=norm_env,
            dek=secrets.token_bytes(DEK_BYTE_LENGTH),
            created_utc_ms=ts_ms,
        )
        payload_str = _serialize_record(record)

        try:
            self._keyring.set_password(self.service_name, account, payload_str)
        except Exception as exc:
            raise RecordingKeyStoreError(
                f"Windows 資格情報マネージャーへの DEK 保存に失敗しました: {exc}"
            ) from exc

        # 書き込み直後の読み戻し検証（不一致時はロールバックして Fail-Closed）
        try:
            read_back = self.get_key(valid_id)
            if (
                read_back is None
                or read_back.rec_id != record.rec_id
                or read_back.env != record.env
                or not hmac.compare_digest(read_back.dek, record.dek)
            ):
                raise RecordingKeyStoreError("DEK 保存後の読み戻し検証に不一致が生じました。")
        except Exception as exc:
            try:
                self._keyring.delete_password(self.service_name, account)
            except Exception:
                pass
            if isinstance(exc, RecordingKeyStoreError):
                raise
            raise RecordingKeyStoreError(f"DEK 読み戻し検証に失敗しました: {exc}") from exc

        return record

    def get_key(self, rec_id: str) -> Optional[RecordingKeyRecord]:
        self._ensure_secure_backend()
        valid_id = validate_rec_id_hex(rec_id)
        account = format_dek_account_name(valid_id)

        try:
            raw = self._keyring.get_password(self.service_name, account)
        except Exception as exc:
            if self._is_not_found_exception(exc):
                return None
            raise RecordingKeyStoreError(
                f"Windows 資格情報マネージャーからの DEK 取得に失敗しました: {exc}"
            ) from exc

        if raw is None:
            return None
        return _deserialize_record(raw, expected_rec_id=valid_id)

    def delete_key(self, rec_id: str) -> bool:
        self._ensure_secure_backend()
        valid_id = validate_rec_id_hex(rec_id)
        account = format_dek_account_name(valid_id)

        try:
            self._keyring.delete_password(self.service_name, account)
            return True
        except Exception as exc:
            if self._is_not_found_exception(exc):
                return False
            raise RecordingKeyStoreError(
                f"Windows 資格情報マネージャーからの DEK 削除に失敗しました: {exc}"
            ) from exc

    def list_key_ids(self) -> list[str]:
        """`mesa_rec_dek:*` フィルタおよび `service_name` フィルタで対象 DEK のみを列挙する。"""
        self._ensure_secure_backend()
        svc = self.service_name

        # WinVaultKeyring の保存仕様に合わせ、退避形式 (mesa_rec_dek:*) と
        # 最新スロット形式 (TargetName == service_name) の 2 フィルタのみを列挙し、
        # 無関係な他アプリ資格情報の読み出し自体を最小化する。
        entries: list[EnumeratedCredentialEntry] = []
        entries.extend(self._enumerator(f"{DEK_ACCOUNT_PREFIX}*"))
        entries.extend(self._enumerator(svc))
        return extract_dek_rec_ids_from_entries(entries, svc)
