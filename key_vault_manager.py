"""
MeSA Key Vault Manager モジュール (v5.1 確定仕様準拠)
Windows 資格情報マネージャー（keyring / WinVaultKeyring）を利用した HMAC 署名鍵の安全な保管・二重化・ライフサイクル管理。

【設計原則】
1. 完全隔離・ローカル管理: 外部ネットワークや第三者キーストアに依存せず、OS 標準の Windows Credential Manager を活用。
2. 二重化と読み戻し検証: 主鍵 (mesa_audio_vault_primary) と副鍵 (mesa_audio_vault_backup) に個別書き込み後、直ちに読み戻し検証を実施。
3. フェイルクローズ (Fail-Closed): OS/API アクセス障害を鍵不在と誤認せず、上書き・再生成を完全禁止して送信を遮断。
4. 多重判定: 録音退避環境での誤初期化を防ぐため、app_settings.json の初期化記録と照合。
5. 前方互換性とスキーマ保護: 未対応バージョン(version != VAULT_SCHEMA_VERSION)の鍵を絶対に破損と誤認・上書きしない。
"""

import os
import hmac
import json
import math
import time
import secrets
import hashlib
from enum import Enum
from typing import Optional, Tuple, Dict, Any
from dataclasses import dataclass
import keyring
from storage_utils import atomic_write_json, get_file_lock
from version import VAULT_SCHEMA_VERSION


class VaultStatus(str, Enum):
    """資格情報マネージャーおよび保管鍵の状態"""
    HEALTHY = "HEALTHY"
    DEGRADED_BACKUP_FAILED = "DEGRADED_BACKUP_FAILED"
    RESTORED_FROM_BACKUP = "RESTORED_FROM_BACKUP"
    VAULT_INCONSISTENT = "VAULT_INCONSISTENT"
    KEY_LOST = "KEY_LOST"
    CREDENTIAL_ACCESS_ERROR = "CREDENTIAL_ACCESS_ERROR"
    KEYRING_BACKEND_FAULT = "KEYRING_BACKEND_FAULT"
    NOT_FOUND = "NOT_FOUND"
    VAULT_WRITE_FAILED = "VAULT_WRITE_FAILED"
    VAULT_CORRUPT = "VAULT_CORRUPT"
    UNSUPPORTED_SCHEMA = "UNSUPPORTED_SCHEMA"


class DetectionDecision(str, Enum):
    """初期化状態および鍵消失判定"""
    INITIAL_CLEAN_SETUP = "INITIAL_CLEAN_SETUP"
    FEATURE_UPGRADE_CONFIRMATION_REQUIRED = "FEATURE_UPGRADE_CONFIRMATION_REQUIRED"
    FEATURE_UPGRADE_CONFIRMED = "FEATURE_UPGRADE_CONFIRMED"
    KEY_LOST = "KEY_LOST"
    INDETERMINATE_INIT_STATE = "INDETERMINATE_INIT_STATE"


class KeyringPendingReason(str, Enum):
    """GUIおよび録音導線における保留理由"""
    NONE = "NONE"
    INITIAL_SETUP_REQUIRED = "INITIAL_SETUP_REQUIRED"
    FEATURE_UPGRADE_REQUIRED = "FEATURE_UPGRADE_REQUIRED"
    KEY_LOST_REISSUE_REQUIRED = "KEY_LOST_REISSUE_REQUIRED"
    CREDENTIAL_ACCESS_ERROR = "CREDENTIAL_ACCESS_ERROR"
    VAULT_INCONSISTENT = "VAULT_INCONSISTENT"
    VAULT_CORRUPT = "VAULT_CORRUPT"
    UNSUPPORTED_SCHEMA = "UNSUPPORTED_SCHEMA"
    MARKER_SAVE_PENDING = "MARKER_SAVE_PENDING"


class _PayloadStatus(str, Enum):
    """Keyring ペイロード個別検証ステータス"""
    NOT_FOUND = "NOT_FOUND"
    VALID = "VALID"
    CORRUPT = "CORRUPT"
    UNSUPPORTED_SCHEMA = "UNSUPPORTED_SCHEMA"
    ACCESS_ERROR = "ACCESS_ERROR"


@dataclass(frozen=True)
class _ParsedPayload:
    """単一の鍵資格情報の取得・解析結果"""
    status: _PayloadStatus
    key_info: Optional[Dict[str, Any]] = None
    raw_str: Optional[str] = None
    raw_error: Optional[Exception] = None


class SecurityBackendError(RuntimeError):
    """想定外または非暗号化の keyring バックエンドが検出された場合に発生"""
    pass


PRIMARY_KEY_USERNAME = "mesa_audio_vault_primary"
BACKUP_KEY_USERNAME = "mesa_audio_vault_backup"


class KeyringVaultManager:
    """Windows 資格情報マネージャーを用いた HMAC 鍵の管理クラス"""

    KEY_ACCOUNT_PRIMARY = PRIMARY_KEY_USERNAME
    KEY_ACCOUNT_BACKUP = BACKUP_KEY_USERNAME

    def __init__(self, service_name: str = "MedicalSOAPAssistant"):
        self.service_name = service_name
        self.active_key_info: Optional[Dict[str, Any]] = None

    def _is_valid_backend(self) -> bool:
        """keyring バックエンドが Windows の WinVaultKeyring であるか検証"""
        try:
            backend = keyring.get_keyring()
            from keyring.backends.Windows import WinVaultKeyring
            return isinstance(backend, WinVaultKeyring)
        except Exception:
            return False

    @staticmethod
    def _inspect_payload_string(raw_str: Optional[str]) -> _ParsedPayload:
        """
        JSON ペイロード文字列を厳密に解析・検証。
        
        【判定順序】
        1. raw_str が None -> NOT_FOUND
        2. json.loads 失敗 -> CORRUPT
        3. ルートが dict でない -> CORRUPT
        4. "version" が存在しない、または type(version) is not int (bool を厳格に排除) -> CORRUPT
        5. version != VAULT_SCHEMA_VERSION -> UNSUPPORTED_SCHEMA
        6. 現行スキーマ(v1)必須フィールド検証:
           - key_id: 16文字の16進数文字列
           - hmac_key: 64文字の16進数文字列
           - created_at: 任意（省略 / None 可）。指定時は int または有限の float
           いずれか不一致 -> CORRUPT
        7. 全て正常 -> VALID
        """
        if raw_str is None:
            return _ParsedPayload(_PayloadStatus.NOT_FOUND)
        if not isinstance(raw_str, str):
            return _ParsedPayload(_PayloadStatus.CORRUPT, raw_str=str(raw_str))

        try:
            data = json.loads(raw_str)
        except Exception:
            return _ParsedPayload(_PayloadStatus.CORRUPT, raw_str=raw_str)

        if not isinstance(data, dict):
            return _ParsedPayload(_PayloadStatus.CORRUPT, raw_str=raw_str)

        if "version" not in data:
            return _ParsedPayload(_PayloadStatus.CORRUPT, raw_str=raw_str)

        ver = data["version"]
        # Python の bool は int のサブクラスであるため type() による厳密比較が必要
        if type(ver) is not int:
            return _ParsedPayload(_PayloadStatus.CORRUPT, raw_str=raw_str)

        if ver != VAULT_SCHEMA_VERSION:
            return _ParsedPayload(_PayloadStatus.UNSUPPORTED_SCHEMA, raw_str=raw_str)

        # 現行スキーマ (v1) のフィールド検証
        key_id = data.get("key_id")
        hmac_key = data.get("hmac_key")

        if not isinstance(key_id, str) or len(key_id) != 16:
            return _ParsedPayload(_PayloadStatus.CORRUPT, raw_str=raw_str)
        if not all(c in "0123456789abcdefABCDEF" for c in key_id):
            return _ParsedPayload(_PayloadStatus.CORRUPT, raw_str=raw_str)

        if not isinstance(hmac_key, str) or len(hmac_key) != 64:
            return _ParsedPayload(_PayloadStatus.CORRUPT, raw_str=raw_str)
        if not all(c in "0123456789abcdefABCDEF" for c in hmac_key):
            return _ParsedPayload(_PayloadStatus.CORRUPT, raw_str=raw_str)

        created_at = data.get("created_at")
        if created_at is not None:
            if type(created_at) is float and not math.isfinite(created_at):
                return _ParsedPayload(_PayloadStatus.CORRUPT, raw_str=raw_str)
            if type(created_at) not in (int, float):
                return _ParsedPayload(_PayloadStatus.CORRUPT, raw_str=raw_str)

        return _ParsedPayload(_PayloadStatus.VALID, key_info=data, raw_str=raw_str)

    @staticmethod
    def _parse_payload(raw_str: Optional[str]) -> Optional[Dict[str, Any]]:
        """
        後方互換用: 単一ペイロードの辞書返却ヘルパー。
        VALID の場合のみ辞書を返し、それ以外は None を返す。
        """
        parsed = KeyringVaultManager._inspect_payload_string(raw_str)
        if parsed.status == _PayloadStatus.VALID:
            return parsed.key_info
        return None

    def _fetch_key_payload(self, username: str) -> _ParsedPayload:
        """指定ユーザー名の資格情報を取得し、ステータスを確定"""
        try:
            raw = keyring.get_password(self.service_name, username)
            return self._inspect_payload_string(raw)
        except Exception as e:
            if getattr(e, "winerror", None) == 1168:
                return _ParsedPayload(_PayloadStatus.NOT_FOUND)
            try:
                from keyring.errors import PasswordDeleteError
                if isinstance(e, PasswordDeleteError):
                    return _ParsedPayload(_PayloadStatus.NOT_FOUND)
            except Exception:
                pass
            err_str = str(e).lower()
            if "element not found" in err_str or "not found" in err_str:
                return _ParsedPayload(_PayloadStatus.NOT_FOUND)
            return _ParsedPayload(_PayloadStatus.ACCESS_ERROR, raw_error=e)

    def initialize_or_load(self) -> Tuple[VaultStatus, Optional[Dict[str, Any]]]:
        """
        資格情報マネージャーから主鍵・副鍵を独立して読み出し、状態遷移表に基づいて評価・修復。
        
        【優先順位】
        1. ACCESS_ERROR が片系でもあれば CREDENTIAL_ACCESS_ERROR で停止 (修復・上書き・再生成禁止)。
        2. UNSUPPORTED_SCHEMA が片系でもあれば UNSUPPORTED_SCHEMA で停止 (誤上書き防止・フェイルクローズ)。
        3. 両系の組み合わせに基づく修復または停止:
           - VALID + VALID (一致): HEALTHY
           - VALID + VALID (不一致): VAULT_INCONSISTENT (安全停止)
           - VALID + (NOT_FOUND / CORRUPT): 主鍵から副鍵を健全修復 -> HEALTHY
           - (NOT_FOUND / CORRUPT) + VALID: 副鍵から主鍵を健全修復 -> RESTORED_FROM_BACKUP
           - NOT_FOUND + NOT_FOUND: NOT_FOUND (初期セットアップ評価へ)
           - 破損/不在の組み合わせ: VAULT_CORRUPT (安全停止)
        """
        if not self._is_valid_backend():
            self.active_key_info = None
            return VaultStatus.KEYRING_BACKEND_FAULT, None

        prim = self._fetch_key_payload(PRIMARY_KEY_USERNAME)
        bak = self._fetch_key_payload(BACKUP_KEY_USERNAME)

        # 優先順位 1: OS/API アクセス障害
        if prim.status == _PayloadStatus.ACCESS_ERROR or bak.status == _PayloadStatus.ACCESS_ERROR:
            self.active_key_info = None
            return VaultStatus.CREDENTIAL_ACCESS_ERROR, None

        # 優先順位 2: 未対応スキーマ
        if prim.status == _PayloadStatus.UNSUPPORTED_SCHEMA or bak.status == _PayloadStatus.UNSUPPORTED_SCHEMA:
            self.active_key_info = None
            return VaultStatus.UNSUPPORTED_SCHEMA, None

        # 優先順位 3: 両方不在 (新規環境または鍵消失)
        if prim.status == _PayloadStatus.NOT_FOUND and bak.status == _PayloadStatus.NOT_FOUND:
            self.active_key_info = None
            return VaultStatus.NOT_FOUND, None

        # 優先順位 4: 正常な修復元が存在しない破損/不在の組み合わせ
        if (prim.status in (_PayloadStatus.NOT_FOUND, _PayloadStatus.CORRUPT) and
            bak.status in (_PayloadStatus.NOT_FOUND, _PayloadStatus.CORRUPT)):
            self.active_key_info = None
            return VaultStatus.VAULT_CORRUPT, None

        # 優先順位 5: 両方正常
        if prim.status == _PayloadStatus.VALID and bak.status == _PayloadStatus.VALID:
            if (prim.key_info.get("key_id") == bak.key_info.get("key_id") and
                hmac.compare_digest(str(prim.key_info.get("hmac_key") or ""), str(bak.key_info.get("hmac_key") or ""))):
                self.active_key_info = prim.key_info
                return VaultStatus.HEALTHY, prim.key_info
            else:
                self.active_key_info = None
                return VaultStatus.VAULT_INCONSISTENT, None

        # 優先順位 6: 主鍵正常・副鍵不在/破損 -> 主鍵から副鍵を修復
        if prim.status == _PayloadStatus.VALID and bak.status in (_PayloadStatus.NOT_FOUND, _PayloadStatus.CORRUPT):
            try:
                keyring.set_password(self.service_name, BACKUP_KEY_USERNAME, prim.raw_str)
                read_bak = self._fetch_key_payload(BACKUP_KEY_USERNAME)
                if (read_bak.status == _PayloadStatus.VALID and
                    read_bak.key_info.get("key_id") == prim.key_info.get("key_id") and
                    hmac.compare_digest(str(read_bak.key_info.get("hmac_key") or ""), str(prim.key_info.get("hmac_key") or ""))):
                    self.active_key_info = prim.key_info
                    return VaultStatus.HEALTHY, prim.key_info
            except Exception:
                pass
            self.active_key_info = None
            return VaultStatus.VAULT_WRITE_FAILED, None

        # 優先順位 7: 主鍵不在/破損・副鍵正常 -> 副鍵から主鍵を修復
        if prim.status in (_PayloadStatus.NOT_FOUND, _PayloadStatus.CORRUPT) and bak.status == _PayloadStatus.VALID:
            try:
                keyring.set_password(self.service_name, PRIMARY_KEY_USERNAME, bak.raw_str)
                read_prim = self._fetch_key_payload(PRIMARY_KEY_USERNAME)
                if (read_prim.status == _PayloadStatus.VALID and
                    read_prim.key_info.get("key_id") == bak.key_info.get("key_id") and
                    hmac.compare_digest(str(read_prim.key_info.get("hmac_key") or ""), str(bak.key_info.get("hmac_key") or ""))):
                    self.active_key_info = bak.key_info
                    return VaultStatus.RESTORED_FROM_BACKUP, bak.key_info
            except Exception:
                pass
            self.active_key_info = None
            return VaultStatus.VAULT_WRITE_FAILED, None

        self.active_key_info = None
        return VaultStatus.NOT_FOUND, None

    def create_new_vault_keys(self) -> Tuple[VaultStatus, Optional[Dict[str, Any]]]:
        """
        新規 256-bit HMAC 鍵を生成し、主鍵・副鍵へ二重書き込みおよび読み戻し検証を実施。
        """
        if not self._is_valid_backend():
            self.active_key_info = None
            return VaultStatus.KEYRING_BACKEND_FAULT, None

        key_bytes = secrets.token_bytes(32)
        key_hex = key_bytes.hex()
        key_id = hashlib.sha256(key_bytes).hexdigest()[:16]
        ts_utc = int(time.time() * 1000)

        payload_dict = {
            "version": VAULT_SCHEMA_VERSION,
            "key_id": key_id,
            "hmac_key": key_hex,
            "created_at": ts_utc,
        }
        payload_str = json.dumps(payload_dict)

        # 1. 主鍵の書き込みと読み戻し検証
        prim_ok = False
        try:
            keyring.set_password(self.service_name, PRIMARY_KEY_USERNAME, payload_str)
            read_prim = self._fetch_key_payload(PRIMARY_KEY_USERNAME)
            if (read_prim.status == _PayloadStatus.VALID and
                read_prim.key_info.get("key_id") == key_id and
                hmac.compare_digest(str(read_prim.key_info.get("hmac_key") or ""), key_hex)):
                prim_ok = True
        except Exception:
            prim_ok = False

        if not prim_ok:
            self.active_key_info = None
            return VaultStatus.VAULT_WRITE_FAILED, None

        # 2. 副鍵の書き込みと読み戻し検証
        bak_ok = False
        try:
            keyring.set_password(self.service_name, BACKUP_KEY_USERNAME, payload_str)
            read_bak = self._fetch_key_payload(BACKUP_KEY_USERNAME)
            if (read_bak.status == _PayloadStatus.VALID and
                read_bak.key_info.get("key_id") == key_id and
                hmac.compare_digest(str(read_bak.key_info.get("hmac_key") or ""), key_hex)):
                bak_ok = True
        except Exception:
            bak_ok = False

        if prim_ok and bak_ok:
            self.active_key_info = payload_dict
            return VaultStatus.HEALTHY, payload_dict
        # DEGRADED_BACKUP_FAILED は is_transmission_permitted() == False のため
        # インスタンス状態 active_key_info は安全側 (None) とする。
        # （戻り値 payload_dict は既存契約・単体テスト互換のため維持）
        self.active_key_info = None
        return VaultStatus.DEGRADED_BACKUP_FAILED, payload_dict

    def reissue_vault_keys(self, config_dir: str) -> Tuple[VaultStatus, Optional[Dict[str, Any]]]:
        """
        ユーザーの明示的承認に基づく KEY_LOST 再発行。
        新規鍵を二重保存・検証後、初期化マーカーを永続化。
        """
        status, key_info = self.create_new_vault_keys()
        if self.is_transmission_permitted(status) and key_info:
            self.set_feature_upgrade_confirmed(config_dir)
        return status, key_info

    def is_transmission_permitted(self, status: VaultStatus) -> bool:
        """指定された保管庫ステータスで録音および AI 送信が許可されるか判定 (HEALTHY, RESTORED_FROM_BACKUP のみ)"""
        return status in (
            VaultStatus.HEALTHY,
            VaultStatus.RESTORED_FROM_BACKUP,
        )

    def is_vault_marker_confirmed(self, config_dir: str) -> bool:
        """app_settings.json 内の初期化マーカー (hmac_vault_initialized) が True か検査"""
        settings_path = os.path.join(config_dir, "app_settings.json")
        if not os.path.exists(settings_path):
            return False
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return False
            sec = data.get("security")
            if not isinstance(sec, dict):
                return False
            val = sec.get("hmac_vault_initialized")
            return type(val) is bool and val is True
        except Exception:
            return False

    def evaluate_initial_setup_state(
        self,
        config_dir: str,
        records_dir: str,
        keys_exist: bool = False,
    ) -> DetectionDecision:
        """
        設定ファイル、初期化記録、既存録音ファイルを走査し、
        初回導入・確認要求・鍵消失・判定不能を厳格に分類。
        """
        if keys_exist:
            return DetectionDecision.INITIAL_CLEAN_SETUP

        settings_path = os.path.join(config_dir, "app_settings.json")
        has_flag = False

        if os.path.exists(settings_path):
            try:
                with open(settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if not isinstance(data, dict):
                        return DetectionDecision.INDETERMINATE_INIT_STATE
                    if "security" in data:
                        sec = data.get("security")
                        if not isinstance(sec, dict):
                            return DetectionDecision.INDETERMINATE_INIT_STATE
                        if "hmac_vault_initialized" in sec and type(sec["hmac_vault_initialized"]) is not bool:
                            return DetectionDecision.INDETERMINATE_INIT_STATE
                        if sec.get("hmac_vault_initialized") is True:
                            has_flag = True
            except Exception:
                # 設定ファイルの破損は判定不能として送信停止
                return DetectionDecision.INDETERMINATE_INIT_STATE

        # フラグが True で鍵が存在しない場合 -> 鍵消失事故 (KEY_LOST)
        if has_flag:
            return DetectionDecision.KEY_LOST

        # フラグがない場合: records/ 内の WAV ファイルと設定を検査
        wav_files = []
        if os.path.exists(records_dir):
            try:
                wav_files = [f for f in os.listdir(records_dir) if f.lower().endswith(".wav")]
            except Exception:
                # 録音フォルダの読み取り失敗を「録音なし」と誤認させない (Fail-Closed)
                return DetectionDecision.INDETERMINATE_INIT_STATE

        profiles_dat = os.path.join(config_dir, "profiles.dat")
        has_config = os.path.exists(profiles_dat)

        # 録音も設定も一切ない完全新規環境 -> 自動生成可
        if not wav_files and not has_config:
            return DetectionDecision.INITIAL_CLEAN_SETUP

        # 既存データがあるがフラグと鍵がない -> 初回導入の確認を要求
        return DetectionDecision.FEATURE_UPGRADE_CONFIRMATION_REQUIRED

    def set_feature_upgrade_confirmed(self, config_dir: str) -> None:
        """ユーザーによる初回機能導入承認を記録"""
        from config_manager import AppSettingsCorruptionError
        settings_path = os.path.join(config_dir, "app_settings.json")
        with get_file_lock(settings_path):
            data = {}
            if os.path.exists(settings_path):
                try:
                    with open(settings_path, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if not isinstance(loaded, dict):
                        raise AppSettingsCorruptionError("app_settings.json root is not a dictionary")
                    if "security" in loaded:
                        sec = loaded.get("security")
                        if not isinstance(sec, dict):
                            raise AppSettingsCorruptionError("security block is not a dictionary")
                        if "hmac_vault_initialized" in sec and type(sec["hmac_vault_initialized"]) is not bool:
                            raise AppSettingsCorruptionError("hmac_vault_initialized is not boolean")
                    data = loaded
                except Exception as e:
                    if isinstance(e, AppSettingsCorruptionError):
                        raise
                    raise AppSettingsCorruptionError(f"Cannot record upgrade on corrupt app_settings.json: {e}") from e

            if "security" not in data or not isinstance(data["security"], dict):
                data["security"] = {}

            data["security"]["hmac_vault_initialized"] = True
            data["security"]["vault_initialized_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

            atomic_write_json(settings_path, data, indent=2, ensure_ascii=False)
