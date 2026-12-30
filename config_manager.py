import os
from datetime import datetime
from typing import Optional
from storage_utils import atomic_write_bytes, atomic_write_text, atomic_write_json
import sys
import json
import uuid
import hashlib
import logging
import ctypes
from ctypes import wintypes


class ProfileSecurityError(RuntimeError):
    """プロファイル設定ファイルの暗号化・復号・完全性検証失敗時に送出される例外 (Fail-Closed)"""
    pass


class ProfilesCorruptionError(ProfileSecurityError):
    """profiles.dat が破損または復号不能等の異常状態のときに通常保存を拒絶する例外 (Fail-Closed)"""
    pass


class ProfilesStatus:
    NOT_FOUND = "not_found"
    VALID = "ok"
    LEGACY_VALID = "legacy_valid"
    CORRUPT = "corrupt"
    UNSUPPORTED_VERSION = "unsupported_version"
    DECRYPT_ERROR = "decrypt_error"
    UNVERIFIABLE = "decrypt_error"
    IO_ERROR = "io_error"
    REGION_VIOLATION = "region_violation"


# ==============================================================================
# デフォルトモデル定義（TEST / PRODUCTION 独立一元管理）
# ==============================================================================
DEFAULT_TEST_MODEL = "gemini-3.8-flash"
DEFAULT_PRODUCTION_MODEL = "gemini-3.8-flash"

# ==============================================================================
# 利用規約バージョン定義（OB-DOC-01 / OB-UI-02）
# ==============================================================================
CURRENT_TERMS_VERSION = "open-beta-v18"
CURRENT_TERMS_DISPLAY_NAME = "第18版（Open Beta）"


def get_default_model_for_env(environment: str) -> str:
    """
    指定された接続環境（TEST / PRODUCTION）の新規デフォルトモデル名を返却する。
    UNCONFIGURED や不正・未知の環境名が渡された場合は暗黙のデフォルト補完を行わず、
    ValueError を送出する。
    """
    if environment == "TEST":
        return DEFAULT_TEST_MODEL
    elif environment == "PRODUCTION":
        return DEFAULT_PRODUCTION_MODEL
    raise ValueError(f"Unknown or unconfigured environment for default model: {environment}")


DPAPI_MAGIC = b"MESA_DAT"
DPAPI_MAGIC_LEN = 8
CURRENT_PROFILES_VERSION = 2
SUPPORTED_PROFILES_VERSIONS = (1, 2)
DPAPI_HEADER = b"MESA_DAT\x02"
DPAPI_HEADER_LEN = 9
MESA_OFFICIAL_HOMEPAGE_URL = "https://mesa-jp.github.io/"

if sys.platform == "win32":
    class DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_byte)),
        ]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    CRYPTPROTECT_UI_FORBIDDEN = 0x01

    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(DATA_BLOB),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL

    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(DATA_BLOB),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL

    _kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    _kernel32.LocalFree.restype = wintypes.HLOCAL

    def dpapi_encrypt(data: bytes) -> bytes:
        """Windows DPAPI (CryptProtectData) によるインメモリ暗号化"""
        if not isinstance(data, bytes):
            raise TypeError("data must be bytes")
        # 空バイト列でも NULL ポインタを渡すと WinError 87 になるため create_string_buffer(data, len(data)) をローカル束縛して生存保証する
        in_buf = ctypes.create_string_buffer(data, len(data))
        in_blob = DATA_BLOB(len(data), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_byte)))
        out_blob = DATA_BLOB()
        res = _crypt32.CryptProtectData(
            ctypes.byref(in_blob),
            "MeSA Profiles",
            None,
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out_blob),
        )
        if not res:
            raise ProfileSecurityError(f"DPAPI 暗号化 API の実行に失敗しました: {ctypes.WinError()}")
        try:
            if not out_blob.pbData or out_blob.cbData == 0:
                return b""
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            if out_blob.pbData:
                _kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))

    def dpapi_decrypt(cipher: bytes) -> bytes:
        """Windows DPAPI (CryptUnprotectData) によるインメモリ復号"""
        if not isinstance(cipher, bytes):
            raise TypeError("cipher must be bytes")
        # API 呼び出し完了まで GC 解放されないようローカル変数に束縛する
        in_buf = ctypes.create_string_buffer(cipher, len(cipher))
        in_blob = DATA_BLOB(len(cipher), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_byte)))
        out_blob = DATA_BLOB()
        res = _crypt32.CryptUnprotectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out_blob),
        )
        if not res:
            raise ProfileSecurityError(f"DPAPI 復号 API の実行に失敗しました: {ctypes.WinError()}")
        try:
            if not out_blob.pbData or out_blob.cbData == 0:
                return b""
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            if out_blob.pbData:
                _kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))
else:
    def dpapi_encrypt(data: bytes) -> bytes:
        raise NotImplementedError("DPAPI 暗号化は Windows プラットフォームでのみ動作します。")

    def dpapi_decrypt(cipher: bytes) -> bytes:
        raise NotImplementedError("DPAPI 復号は Windows プラットフォームでのみ動作します。")


class AppSettingsStatus:
    NOT_FOUND = "not_found"
    VALID = "valid"
    LEGACY_VALID = "legacy_valid"
    CORRUPT = "corrupt"
    IO_ERROR = "io_error"


class AppSettingsCorruptionError(RuntimeError):
    """app_settings.json が破損またはI/Oエラー状態のときに通常保存を拒絶する例外 (Fail-Closed)"""
    pass


PROD_ALLOWED_PROVIDERS = ("vertex_ai", "amivoice_bedrock")
PROD_ALLOWED_VERTEX_REGIONS = ("asia-northeast1", "asia-northeast2")


def _sanitize_error_text(text: str) -> str:
    try:
        from app_logger import PrivacySanitizingFilter
        return PrivacySanitizingFilter.sanitize_text(text)
    except Exception:
        return text


def _get_config_logger() -> logging.Logger:
    try:
        from app_paths import get_keyring_service_name
        service_name = get_keyring_service_name()
    except Exception:
        service_name = "MedicalSOAPAssistant"
    return logging.getLogger(service_name)


def _check_production_profile_constraints(p: dict) -> Optional[str]:
    """PRODUCTION 環境プロファイルの許可プロバイダ・国内リージョン・国内推論モデルを検証する。

    違反時は日本語エラー理由を返し、適合時は None を返す。
    """
    if p.get("environment") != "PRODUCTION":
        return None
    prov = p.get("provider", "vertex_ai")
    reg = p.get("region")
    if prov not in PROD_ALLOWED_PROVIDERS:
        return f"PRODUCTION環境では許可されていないプロバイダーです (指定値: {prov})。"
    if prov == "amivoice_bedrock":
        if reg != "ap-northeast-1":
            return f"PRODUCTION環境の AmiVoice + Amazon Bedrock のRegionは東京(ap-northeast-1)のみ許可されています。指定値: {reg}"
        model = str(p.get("model") or "").strip()
        if model and not model.startswith("jp."):
            return f"PRODUCTION環境の Amazon Bedrock モデルは国内推論プロファイル (jp.*) のみ許可されています。指定値: {model}"
    elif prov == "vertex_ai":
        if reg not in PROD_ALLOWED_VERTEX_REGIONS:
            return f"PRODUCTION環境のRegionは国内(東京/大阪)のみ許可されています。指定値: {reg}"
    return None


def unpack_and_verify_profiles_payload(raw_bytes: bytes) -> tuple[list[dict], str, dict]:
    """
    raw_bytes (9バイトヘッダ + DPAPI暗号化列) を検証・復号・JSONパースする。
    ファイルI/Oやバックアップ生成などのファイルシステムへの副作用を持たない。

    戻り値: (profiles_data: list[dict], status: str, details: dict)
    """
    if len(raw_bytes) < DPAPI_HEADER_LEN:
        return [], ProfilesStatus.CORRUPT, {"error": "ファイルサイズ不足（ヘッダ不完全）"}

    if raw_bytes[:DPAPI_MAGIC_LEN] != DPAPI_MAGIC:
        return [], ProfilesStatus.CORRUPT, {"error": "DPAPI マジックヘッダ不正または破損"}

    version_byte = raw_bytes[DPAPI_MAGIC_LEN]
    if version_byte not in SUPPORTED_PROFILES_VERSIONS:
        return [], ProfilesStatus.UNSUPPORTED_VERSION, {
            "error": (
                f"未対応のプロファイル設定バージョンです "
                f"(検出値: {version_byte}, 対応バージョン: 1〜{CURRENT_PROFILES_VERSION})。"
                f"最新版のMeSAをご利用ください（公式HP: {MESA_OFFICIAL_HOMEPAGE_URL}）。"
            ),
            "version": version_byte,
            "backup_path": None,
        }

    ciphertext = raw_bytes[DPAPI_HEADER_LEN:]
    try:
        decrypted_bytes = dpapi_decrypt(ciphertext)
    except Exception as e:
        return [], ProfilesStatus.DECRYPT_ERROR, {
            "error": f"DPAPI 復号に失敗しました: {e}",
            "is_decrypt_error": True,
        }

    try:
        text = decrypted_bytes.decode("utf-8")
        data = json.loads(text)
    except Exception as e:
        return [], ProfilesStatus.CORRUPT, {"error": f"復号後のJSON解析エラー: {e}"}

    if not isinstance(data, list):
        return [], ProfilesStatus.CORRUPT, {"error": "JSONルートがリスト形式ではありません"}

    is_legacy = False
    for p in data:
        if not isinstance(p, dict):
            return [], ProfilesStatus.CORRUPT, {"error": "リスト内に不正なエントリが含まれています"}
        if "api_verification_status" not in p or "auth_type" not in p:
            is_legacy = True

    invalid_entries = []
    for p in data:
        violation_reason = _check_production_profile_constraints(p)
        if violation_reason:
            invalid_entries.append({
                "id": p.get("id"),
                "name": p.get("name", "名称未設定"),
                "provider": p.get("provider", "vertex_ai"),
                "region": p.get("region"),
                "reason": violation_reason,
            })

    if invalid_entries:
        if all("Region" in e["reason"] for e in invalid_entries):
            names_and_regions = ", ".join(f"「{e['name']}」(指定値={e['region']})" for e in invalid_entries)
            msg = f"PRODUCTION環境で国内(東京/大阪)以外のRegionが指定されています: {names_and_regions}"
        else:
            details_text = ", ".join(
                f"「{e['name']}」({e['reason']})" for e in invalid_entries
            )
            msg = f"PRODUCTION環境の設定制限違反を検出しました: {details_text}"
        return data, ProfilesStatus.REGION_VIOLATION, {
            "invalid_profiles": invalid_entries,
            "message": msg,
        }

    status = ProfilesStatus.LEGACY_VALID if is_legacy else ProfilesStatus.VALID
    return data, status, {}


class ConfigManager:
    unpack_and_verify_profiles_payload = staticmethod(unpack_and_verify_profiles_payload)

    def __init__(self):
        from app_paths import (
            get_app_data_root,
            get_config_dir,
            get_profiles_path,
            get_soap_instructions_path,
            get_legacy_prompt_path,
            get_dict_path,
            get_app_settings_path,
        )

        self.app_dir = str(get_app_data_root())
        self.config_dir = str(get_config_dir())
        self.profiles_path = str(get_profiles_path())
        self.soap_instructions_path = str(get_soap_instructions_path())
        self.legacy_prompt_path = str(get_legacy_prompt_path())
        self.prompt_path = self.soap_instructions_path  # 後方互換用
        self.dict_path = str(get_dict_path())
        self.app_settings_path = str(get_app_settings_path())

        # For strict personal data protection: wipe any existing soap_history folder completely
        legacy_hist = os.path.join(self.app_dir, "soap_history")
        if os.path.exists(legacy_hist):
            try:
                import shutil
                shutil.rmtree(legacy_hist, ignore_errors=True)
            except Exception:
                pass
            
        self._app_settings_status = None
        self._app_settings_details = {}
        self._profiles_status = None
        self._profiles_details = {}
        self._initialize_defaults()

    def _initialize_defaults(self):
        if not os.path.exists(self.profiles_path):
            default_profiles = [
                {
                    "id": str(uuid.uuid4())[:8],
                    "name": "TEST - AI Studio",
                    "environment": "TEST",
                    "provider": "google_ai_studio",
                    "model": DEFAULT_TEST_MODEL,
                    "region": "",
                    "auth_type": "api_key",
                    "credential_ref": f"cred_test_{str(uuid.uuid4())[:8]}",
                    "project_id": "",
                    "is_active": False,
                    "api_verification_status": "unset",
                },
                {
                    "id": str(uuid.uuid4())[:8],
                    "name": "PRODUCTION - Vertex AI (Tokyo)",
                    "environment": "PRODUCTION",
                    "provider": "vertex_ai",
                    "model": DEFAULT_PRODUCTION_MODEL,
                    "region": "asia-northeast1",
                    "auth_type": "adc",
                    "credential_ref": "",
                    "project_id": "",
                    "is_active": False,
                    "api_verification_status": "unset",
                }
            ]
            self.save_profiles(default_profiles)

        if not os.path.exists(self.soap_instructions_path):
            if os.path.exists(self.legacy_prompt_path):
                # 旧 system_prompt.txt からの内容移行（旧ファイルはバックアップとして削除せず保持）
                try:
                    with open(self.legacy_prompt_path, "r", encoding="utf-8") as f:
                        legacy_text = f.read()
                    self.save_soap_instructions(legacy_text)
                except Exception:
                    self.save_soap_instructions(self.DEFAULT_SOAP_INSTRUCTIONS)
            else:
                self.save_soap_instructions(self.DEFAULT_SOAP_INSTRUCTIONS)

        if not os.path.exists(self.dict_path):
            default_dict = {
                "enabled": True,
                "instruction": self.DEFAULT_DICT_INSTRUCTION,
                "terms": [
                    {
                        "canonical": "第一病院",
                        "readings": ["だいいちびょういん"],
                        "category": "病院名"
                    }
                ]
            }
            self.save_dictionary(default_dict)

    VALID_MINIGUI_LAYOUTS = ("vertical", "horizontal")
    VALID_APPEARANCE_MODES = ("system", "light", "dark")
    VALID_AUDIO_RETENTION_MODES = ("keep_until_confirm_or_exit", "delete_on_soap_receipt")
    DEFAULT_AUDIO_RETENTION_MODE = "keep_until_confirm_or_exit"

    def _get_default_app_settings(self) -> dict:
        return {
            "input_device": None,
            "input_hostapi": None,
            "test_history": [],
            "include_consultation_time": True,
            "hotkey_record_enabled": True,
            "hotkey_minigui_enabled": True,
            "minigui_topmost": True,
            "minigui_layout": "vertical",
            "minigui_pos": None,
            "appearance_mode": "system",
            "audio_retention_mode": self.DEFAULT_AUDIO_RETENTION_MODE,
        }

    @classmethod
    def _normalize_minigui_pos(cls, value) -> Optional[dict]:
        """miniGUI 前回座標 {"x": int, "y": int} を安全に正規化する。"""
        if not isinstance(value, dict):
            return None
        x = value.get("x")
        y = value.get("y")
        if isinstance(x, bool) or isinstance(y, bool):
            return None
        if isinstance(x, int) and isinstance(y, int):
            return {"x": x, "y": y}
        return None

    @classmethod
    def _normalize_ui_settings_fields(cls, data: dict) -> None:
        """app_settings dict 内の Phase 2B UI/ショートカット項目を既定値で安全補完する。"""
        for key in ("hotkey_record_enabled", "hotkey_minigui_enabled", "minigui_topmost"):
            if key not in data or not isinstance(data.get(key), bool):
                data[key] = True
        layout = data.get("minigui_layout")
        if layout not in cls.VALID_MINIGUI_LAYOUTS:
            data["minigui_layout"] = "vertical"
        if "minigui_pos" in data:
            data["minigui_pos"] = cls._normalize_minigui_pos(data.get("minigui_pos"))
        else:
            data["minigui_pos"] = None
        appearance = data.get("appearance_mode")
        if isinstance(appearance, str) and appearance.strip().lower() in cls.VALID_APPEARANCE_MODES:
            data["appearance_mode"] = appearance.strip().lower()
        else:
            data["appearance_mode"] = "system"
        retention = data.get("audio_retention_mode")
        if isinstance(retention, str) and retention.strip().lower() in cls.VALID_AUDIO_RETENTION_MODES:
            data["audio_retention_mode"] = retention.strip().lower()
        else:
            data["audio_retention_mode"] = cls.DEFAULT_AUDIO_RETENTION_MODE

    def _quarantine_corrupt_app_settings(self, raw_bytes: bytes) -> str | None:
        """
        破損した app_settings.json の生バイト列を安全にコピー退避。
        同一ハッシュの既存退避がある場合は多重生成を抑止。
        """
        try:
            import hashlib
            import time
            raw_hash = hashlib.sha256(raw_bytes).hexdigest()
            config_dir = os.path.dirname(self.app_settings_path)
            if not os.path.exists(config_dir):
                os.makedirs(config_dir, exist_ok=True)

            # 既存の .bak ファイルを走査し、同一ハッシュがあれば再利用（増殖抑止）
            try:
                for fname in os.listdir(config_dir):
                    if fname.startswith("app_settings.json.corrupt_") and fname.endswith(".bak"):
                        fpath = os.path.join(config_dir, fname)
                        if os.path.isfile(fpath):
                            try:
                                with open(fpath, "rb") as ef:
                                    if hashlib.sha256(ef.read()).hexdigest() == raw_hash:
                                        return fpath
                            except Exception:
                                pass
            except Exception:
                pass

            # 同一ハッシュがなければ新規退避ファイルを作成
            timestamp = time.strftime("%Y%m%d_%H%M%S")
            backup_name = f"app_settings.json.corrupt_{timestamp}.bak"
            backup_path = os.path.join(config_dir, backup_name)

            counter = 1
            while os.path.exists(backup_path):
                backup_path = os.path.join(config_dir, f"app_settings.json.corrupt_{timestamp}_{counter}.bak")
                counter += 1

            with open(backup_path, "wb") as bf:
                bf.write(raw_bytes)
                bf.flush()
                os.fsync(bf.fileno())

            # 退避確認
            if not os.path.exists(backup_path) or os.path.getsize(backup_path) != len(raw_bytes):
                raise IOError("Backup verification failed: file size mismatch")

            return backup_path
        except Exception:
            return None

    def load_app_settings_with_status(self) -> tuple[dict, str, dict]:
        """
        app_settings.json の状態を厳格に分類して読み込み。
        戻り値: (data, status, details)
        status:
          - NOT_FOUND: ファイル非存在（初回起動）
          - VALID: 正常な現行設定JSON
          - LEGACY_VALID: 正常な旧形式JSON（securityキーなし）
          - CORRUPT: JSON構文破損、文字コード不正、非辞書形式、不正なsecurity形式
          - IO_ERROR: PermissionError、OS I/Oエラー
        """
        path = self.app_settings_path
        if not os.path.exists(path):
            self._app_settings_status = AppSettingsStatus.NOT_FOUND
            self._app_settings_details = {}
            return self._get_default_app_settings(), AppSettingsStatus.NOT_FOUND, {}

        try:
            with open(path, "rb") as f:
                raw_bytes = f.read()
        except PermissionError as e:
            self._app_settings_status = AppSettingsStatus.IO_ERROR
            self._app_settings_details = {"error": str(e), "type": "PermissionError", "backup_path": None}
            return self._get_default_app_settings(), AppSettingsStatus.IO_ERROR, self._app_settings_details
        except OSError as e:
            self._app_settings_status = AppSettingsStatus.IO_ERROR
            self._app_settings_details = {"error": str(e), "type": "OSError", "backup_path": None}
            return self._get_default_app_settings(), AppSettingsStatus.IO_ERROR, self._app_settings_details

        # JSONパース
        try:
            text = raw_bytes.decode("utf-8")
            data = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            backup_path = self._quarantine_corrupt_app_settings(raw_bytes)
            self._app_settings_status = AppSettingsStatus.CORRUPT
            self._app_settings_details = {"error": str(e), "backup_path": backup_path}
            return self._get_default_app_settings(), AppSettingsStatus.CORRUPT, self._app_settings_details
        except Exception as e:
            backup_path = self._quarantine_corrupt_app_settings(raw_bytes)
            self._app_settings_status = AppSettingsStatus.CORRUPT
            self._app_settings_details = {"error": str(e), "backup_path": backup_path}
            return self._get_default_app_settings(), AppSettingsStatus.CORRUPT, self._app_settings_details

        if not isinstance(data, dict):
            backup_path = self._quarantine_corrupt_app_settings(raw_bytes)
            self._app_settings_status = AppSettingsStatus.CORRUPT
            self._app_settings_details = {"error": "Root JSON is not a dictionary", "backup_path": backup_path}
            return self._get_default_app_settings(), AppSettingsStatus.CORRUPT, self._app_settings_details

        # security ブロック構造検査
        is_legacy = "security" not in data
        if not is_legacy:
            sec = data.get("security")
            if not isinstance(sec, dict):
                backup_path = self._quarantine_corrupt_app_settings(raw_bytes)
                self._app_settings_status = AppSettingsStatus.CORRUPT
                self._app_settings_details = {"error": "security block is not a dictionary", "backup_path": backup_path}
                return self._get_default_app_settings(), AppSettingsStatus.CORRUPT, self._app_settings_details
            if "hmac_vault_initialized" in sec and not isinstance(sec["hmac_vault_initialized"], bool):
                backup_path = self._quarantine_corrupt_app_settings(raw_bytes)
                self._app_settings_status = AppSettingsStatus.CORRUPT
                self._app_settings_details = {"error": "hmac_vault_initialized is not boolean", "backup_path": backup_path}
                return self._get_default_app_settings(), AppSettingsStatus.CORRUPT, self._app_settings_details

        status = AppSettingsStatus.LEGACY_VALID if is_legacy else AppSettingsStatus.VALID
        prev_status = getattr(self, "_app_settings_status", None)
        raw_details = getattr(self, "_app_settings_details", {})
        # 異常状態（CORRUPT / IO_ERROR）からの回復時は旧エラー詳細を完全クリアし、
        # 正常状態からの再読込時は既存のカスタムメタデータを保持しつつ古いエラー/移行キーのみ除去する
        if prev_status in (AppSettingsStatus.CORRUPT, AppSettingsStatus.IO_ERROR):
            details = {}
        else:
            details = dict(raw_details) if isinstance(raw_details, dict) else {}
            for stale_key in ("error", "type", "backup_path", "has_audio_retention_days"):
                details.pop(stale_key, None)
        if isinstance(data, dict) and "audio_retention_days" in data:
            details["has_audio_retention_days"] = True
        self._app_settings_status = status
        self._app_settings_details = details

        data.pop("audio_retention_days", None)
        if "test_history" not in data or not isinstance(data["test_history"], list):
            data["test_history"] = []
        if "include_consultation_time" not in data or not isinstance(data["include_consultation_time"], bool):
            data["include_consultation_time"] = True
        self._normalize_ui_settings_fields(data)

        return data, status, details

    def load_app_settings(self):
        data, _, _ = self.load_app_settings_with_status()
        return data

    def get_app_settings_status(self) -> str:
        if getattr(self, "_app_settings_status", None) is None:
            self.load_app_settings_with_status()
        return getattr(self, "_app_settings_status", AppSettingsStatus.VALID)

    def get_app_settings_details(self) -> dict:
        if getattr(self, "_app_settings_details", None) is None:
            self.load_app_settings_with_status()
        return getattr(self, "_app_settings_details", {})

    def is_app_settings_save_permitted(self) -> bool:
        return self.get_app_settings_status() not in (
            AppSettingsStatus.CORRUPT,
            AppSettingsStatus.IO_ERROR,
        )

    def clean_audio_retention_days_from_file(self) -> bool:
        """
        app_settings.json から不要となった audio_retention_days を安全に除去する。
        他の設定値は完全に保持する。破損・I/Oエラー時は保存を中止する (Fail-Closed)。
        """
        path = self.app_settings_path
        if not os.path.exists(path):
            return False
        data, status, details = self.load_app_settings_with_status()
        if status in (AppSettingsStatus.CORRUPT, AppSettingsStatus.IO_ERROR):
            return False
        if not isinstance(details, dict) or not details.get("has_audio_retention_days", False):
            return False
        try:
            self.save_app_settings(data)
            return True
        except Exception:
            return False

    def save_app_settings(self, data):
        """
        app_settings.json を原子的に保存。
        設定ファイルが破損またはI/Oエラー状態の場合は通常保存を拒絶する (Fail-Closed)。
        """
        if not self.is_app_settings_save_permitted():
            st = self.get_app_settings_status()
            raise AppSettingsCorruptionError(
                f"app_settings.json が破損または読み込み不能な状態 ({st}) です。"
                "重要設定・セキュリティマーカー保護のため通常保存を中止しました (Fail-Closed)。"
            )
        atomic_write_json(self.app_settings_path, data, indent=2, ensure_ascii=False)
        self._app_settings_status = AppSettingsStatus.VALID
        self._app_settings_details = {}

    def save_mic_settings(self, input_device, input_hostapi, test_history):
        current = self.load_app_settings()
        current["input_device"] = input_device
        current["input_hostapi"] = input_hostapi
        current["test_history"] = test_history
        self.save_app_settings(current)

    def get_ui_preferences(self) -> dict:
        """Phase 2B / Step 3 のショートカット・miniGUI・外観設定を正規化済み dict で返却する。"""
        current = self.load_app_settings()
        raw_appearance = current.get("appearance_mode")
        appearance_mode = (
            raw_appearance.strip().lower()
            if isinstance(raw_appearance, str) and raw_appearance.strip().lower() in self.VALID_APPEARANCE_MODES
            else "system"
        )
        raw_retention = current.get("audio_retention_mode")
        audio_retention_mode = (
            raw_retention.strip().lower()
            if isinstance(raw_retention, str) and raw_retention.strip().lower() in self.VALID_AUDIO_RETENTION_MODES
            else self.DEFAULT_AUDIO_RETENTION_MODE
        )
        return {
            "hotkey_record_enabled": bool(current.get("hotkey_record_enabled", True)),
            "hotkey_minigui_enabled": bool(current.get("hotkey_minigui_enabled", True)),
            "minigui_topmost": bool(current.get("minigui_topmost", True)),
            "minigui_layout": (
                current.get("minigui_layout")
                if current.get("minigui_layout") in self.VALID_MINIGUI_LAYOUTS
                else "vertical"
            ),
            "minigui_pos": self._normalize_minigui_pos(current.get("minigui_pos")),
            "appearance_mode": appearance_mode,
            "audio_retention_mode": audio_retention_mode,
        }

    def save_ui_preferences(
        self,
        *,
        hotkey_record_enabled: Optional[bool] = None,
        hotkey_minigui_enabled: Optional[bool] = None,
        minigui_topmost: Optional[bool] = None,
        minigui_layout: Optional[str] = None,
        minigui_pos: Optional[dict] = None,
        update_minigui_pos: bool = False,
        appearance_mode: Optional[str] = None,
        audio_retention_mode: Optional[str] = None,
    ) -> dict:
        """指定された UI/外観/音声保持設定項目のみを既存 app_settings へ安全にマージ保存する。"""
        current = self.load_app_settings()
        if hotkey_record_enabled is not None:
            current["hotkey_record_enabled"] = bool(hotkey_record_enabled)
        if hotkey_minigui_enabled is not None:
            current["hotkey_minigui_enabled"] = bool(hotkey_minigui_enabled)
        if minigui_topmost is not None:
            current["minigui_topmost"] = bool(minigui_topmost)
        if minigui_layout is not None:
            if minigui_layout not in self.VALID_MINIGUI_LAYOUTS:
                raise ValueError(f"Unsupported minigui_layout: {minigui_layout}")
            current["minigui_layout"] = minigui_layout
        if update_minigui_pos:
            current["minigui_pos"] = self._normalize_minigui_pos(minigui_pos)
        if appearance_mode is not None:
            norm_mode = appearance_mode.strip().lower() if isinstance(appearance_mode, str) else ""
            if norm_mode not in self.VALID_APPEARANCE_MODES:
                raise ValueError(f"Unsupported appearance_mode: {appearance_mode}")
            current["appearance_mode"] = norm_mode
        if audio_retention_mode is not None:
            norm_ret = audio_retention_mode.strip().lower() if isinstance(audio_retention_mode, str) else ""
            if norm_ret not in self.VALID_AUDIO_RETENTION_MODES:
                raise ValueError(f"Unsupported audio_retention_mode: {audio_retention_mode}")
            current["audio_retention_mode"] = norm_ret
        self.save_app_settings(current)
        return self.get_ui_preferences()

    def save_minigui_position(self, x: int, y: int) -> None:
        """miniGUI の前回表示座標を安全に保存する。"""
        if isinstance(x, bool) or isinstance(y, bool):
            return
        if not isinstance(x, int) or not isinstance(y, int):
            return
        self.save_ui_preferences(minigui_pos={"x": x, "y": y}, update_minigui_pos=True)

    def get_terms_consent_state(
        self, expected_version: str = CURRENT_TERMS_VERSION
    ) -> tuple[bool, str, Optional[dict]]:
        """
        app_settings.json 内の利用規約同意状態（OB-UI-02）を検証して返す。
        戻り値: (is_valid_consent, reason_code, consent_record_or_details)
        reason_code:
          - "valid": 有効かつ最新版に同意済み
          - "missing": 同意記録が存在しない（初回または旧版からの移行）
          - "not_accepted": accepted フラグが True ではない
          - "invalid": 構造破損・必須項目欠落
          - "version_mismatch": 古い規約版数への同意のため再同意が必要
          - "settings_corrupt": app_settings.json 自体が破損状態（Fail-Closed）
          - "settings_io_error": app_settings.json 読込 I/O エラー（Fail-Closed）
        """
        data, status, details = self.load_app_settings_with_status()
        if status in (AppSettingsStatus.CORRUPT, AppSettingsStatus.IO_ERROR):
            return False, f"settings_{status}", details

        consent = data.get("terms_consent")
        if consent is None:
            return False, "missing", None
        if not isinstance(consent, dict):
            return False, "invalid", None
        if consent.get("accepted") is not True:
            return False, "not_accepted", consent

        ver = consent.get("version")
        accepted_at = consent.get("accepted_at")
        if (
            not isinstance(ver, str)
            or not ver.strip()
            or not isinstance(accepted_at, str)
            or not accepted_at.strip()
        ):
            return False, "invalid", consent

        if ver != expected_version:
            return False, "version_mismatch", consent

        return True, "valid", consent

    def save_terms_consent(
        self,
        version: str = CURRENT_TERMS_VERSION,
        accepted_at: Optional[str] = None,
    ) -> dict:
        """
        利用規約への同意記録を app_settings.json に安全に保存する。
        個人情報（氏名・メール等）は一切保存せず、同意フラグ・版数・日時のみを記録する。
        設定ファイル破損・I/Oエラー時は Fail-Closed により保存を拒否して例外を送出する。
        """
        data, status, _ = self.load_app_settings_with_status()
        if status in (AppSettingsStatus.CORRUPT, AppSettingsStatus.IO_ERROR) or not self.is_app_settings_save_permitted():
            raise AppSettingsCorruptionError(
                f"app_settings.json が破損または読み込み不能な状態 ({status}) のため、同意記録を保存できません (Fail-Closed)。"
            )

        ts = accepted_at or datetime.now().astimezone().isoformat(timespec="seconds")
        record = {
            "accepted": True,
            "version": version,
            "accepted_at": ts,
        }
        data["terms_consent"] = record
        self.save_app_settings(data)
        return record

    def validate_profile_entry(self, p: dict) -> None:
        """プロファイル設定値の整合性検証（PROD国内リージョン・許可プロバイダ・国内推論モデル等の厳格検証）"""
        if not isinstance(p, dict):
            raise ValueError("プロファイルは辞書形式である必要があります。")
        violation_reason = _check_production_profile_constraints(p)
        if violation_reason:
            raise ValueError(violation_reason)

    def _quarantine_profiles(self, raw_bytes: bytes, status: str) -> str | None:
        """
        破損または復号不能な profiles.dat の生バイト列を安全にコピー退避。
        CORRUPT: profiles.dat.corrupt_YYYYMMDD_HHMMSS.bak
        DECRYPT_ERROR: profiles.dat.unverifiable_YYYYMMDD_HHMMSS.bak
        同一ハッシュの既存退避がある場合は多重生成を抑止。
        """
        try:
            import hashlib
            import time
            raw_hash = hashlib.sha256(raw_bytes).hexdigest()
            config_dir = os.path.dirname(self.profiles_path)
            if not os.path.exists(config_dir):
                os.makedirs(config_dir, exist_ok=True)

            prefix = "profiles.dat.corrupt_" if status == ProfilesStatus.CORRUPT else "profiles.dat.unverifiable_"

            # 既存の .bak ファイルを走査し、同一ハッシュがあれば再利用（増殖抑止）
            try:
                for fname in os.listdir(config_dir):
                    if fname.startswith(prefix) and fname.endswith(".bak"):
                        fpath = os.path.join(config_dir, fname)
                        if os.path.isfile(fpath):
                            try:
                                with open(fpath, "rb") as ef:
                                    if hashlib.sha256(ef.read()).hexdigest() == raw_hash:
                                        return fpath
                            except Exception:
                                pass
            except Exception:
                pass

            # 同一ハッシュがなければ新規退避ファイルを作成
            timestamp = time.strftime("%Y%m%d_%H%M%S")
            backup_name = f"{prefix}{timestamp}.bak"
            backup_path = os.path.join(config_dir, backup_name)

            counter = 1
            while os.path.exists(backup_path):
                backup_path = os.path.join(config_dir, f"{prefix}{timestamp}_{counter}.bak")
                counter += 1

            with open(backup_path, "wb") as bf:
                bf.write(raw_bytes)
                bf.flush()
                os.fsync(bf.fileno())

            # 退避確認
            if not os.path.exists(backup_path) or os.path.getsize(backup_path) != len(raw_bytes):
                raise IOError("Backup verification failed: file size mismatch")

            return backup_path
        except Exception:
            return None

    def load_profiles_with_status(self) -> tuple[list[dict], str, dict]:
        """
        profiles.dat の状態を厳格に分類して読み込み・検証。
        戻り値: (profiles_data, status, details)
        status:
          - NOT_FOUND: ファイル不在（初回起動）
          - VALID / 'ok': 正常（国内PRODまたは有効なTEST）
          - LEGACY_VALID: 正常な旧形式データ
          - CORRUPT: DPAPIヘッダ不正、復号後JSON構文不正、非リスト、非辞書
          - DECRYPT_ERROR: ヘッダ正常だがDPAPI復号API失敗（環境・ユーザー不一致等）
          - IO_ERROR: PermissionError、OS I/Oエラー
          - REGION_VIOLATION: 復号正常だがPRODリージョンが国内以外
        """
        if not os.path.exists(self.profiles_path):
            self._profiles_status = ProfilesStatus.NOT_FOUND
            self._profiles_details = {}
            return [], ProfilesStatus.NOT_FOUND, {}

        try:
            with open(self.profiles_path, "rb") as f:
                raw_bytes = f.read()
        except PermissionError as e:
            self._profiles_status = ProfilesStatus.IO_ERROR
            self._profiles_details = {"error": str(e), "type": "PermissionError", "backup_path": None}
            return [], ProfilesStatus.IO_ERROR, self._profiles_details
        except OSError as e:
            self._profiles_status = ProfilesStatus.IO_ERROR
            self._profiles_details = {"error": str(e), "type": "OSError", "backup_path": None}
            return [], ProfilesStatus.IO_ERROR, self._profiles_details

        data, status, details = unpack_and_verify_profiles_payload(raw_bytes)

        if status in (ProfilesStatus.CORRUPT, ProfilesStatus.DECRYPT_ERROR):
            backup_path = self._quarantine_profiles(raw_bytes, status)
            details["backup_path"] = backup_path

        self._profiles_status = status
        self._profiles_details = details
        return data, status, details

    def get_profiles_status(self) -> str:
        if getattr(self, "_profiles_status", None) is None:
            self.load_profiles_with_status()
        return getattr(self, "_profiles_status", ProfilesStatus.VALID)

    def get_profiles_details(self) -> dict:
        if getattr(self, "_profiles_details", None) is None:
            self.load_profiles_with_status()
        return getattr(self, "_profiles_details", {})

    def is_profiles_save_permitted(self) -> bool:
        st = self.get_profiles_status()
        return st not in (
            ProfilesStatus.CORRUPT,
            ProfilesStatus.UNSUPPORTED_VERSION,
            ProfilesStatus.DECRYPT_ERROR,
            ProfilesStatus.IO_ERROR,
        )

    def load_profiles(self):
        """
        DPAPI で保護された profiles.dat を読み込み・復号。
        ファイルが存在しない場合のみ _initialize_defaults() で新規作成。
        破損・復号失敗・スキーマ不正時は、既定値での上書きを行わず安全に例外を送出 (Fail-Closed)。
        """
        if not os.path.exists(self.profiles_path):
            self._initialize_defaults()
            if not os.path.exists(self.profiles_path):
                raise ProfileSecurityError("プロファイル設定ファイル(profiles.dat)が見つかりません。")

        data, status, details = self.load_profiles_with_status()
        if status in (
            ProfilesStatus.CORRUPT,
            ProfilesStatus.UNSUPPORTED_VERSION,
            ProfilesStatus.DECRYPT_ERROR,
            ProfilesStatus.IO_ERROR,
        ):
            err = _sanitize_error_text(str(details.get("error", "設定ファイル異常")))
            raise ProfileSecurityError(
                f"プロファイル設定ファイル(profiles.dat)の読み込みに失敗しました ({status}): {err}。"
                "安全のため上書きや自動初期化は行いません。"
            )
        if status == ProfilesStatus.REGION_VIOLATION:
            msg = _sanitize_error_text(str(details.get("message", "リージョン違反")))
            if "Region" in msg:
                reason_text = f"PRODUCTION環境のRegionは国内(東京/大阪)のみ許可されています ({msg})"
            else:
                reason_text = f"PRODUCTION環境の設定制限違反 ({msg})"
            raise ProfileSecurityError(
                f"プロファイル設定データ(profiles.dat)の検証に失敗しました: {reason_text}。"
                "安全のため上書きや自動初期化は行いません。"
            )
        return data

    def save_profiles(self, profiles_list):
        """
        プロファイル設定リストを検証し、DPAPI で暗号化後、
        9バイトヘッダ b'MESA_DAT\\x02' を付与してアトミックに profiles.dat へ保存。
        設定ファイルが破損・復号不能・I/Oエラー状態の場合は通常保存を拒絶 (Fail-Closed)。
        """
        if not self.is_profiles_save_permitted():
            st = self.get_profiles_status()
            raise ProfilesCorruptionError(
                f"profiles.dat が破損または復号不能な異常状態 ({st}) です。"
                "既存データ保護のため通常保存を中止しました (Fail-Closed)。"
            )

        if not isinstance(profiles_list, list):
            raise ValueError("profiles_list must be a list")
        for p in profiles_list:
            self.validate_profile_entry(p)

        json_bytes = json.dumps(profiles_list, indent=2, ensure_ascii=False).encode("utf-8")
        try:
            encrypted_bytes = dpapi_encrypt(json_bytes)
        except Exception as e:
            raise ProfileSecurityError(f"DPAPI 暗号化に失敗したため保存を中止しました: {_sanitize_error_text(str(e))}")

        payload = DPAPI_HEADER + encrypted_bytes

        try:
            atomic_write_bytes(self.profiles_path, payload)
            self._profiles_status = ProfilesStatus.VALID
            self._profiles_details = {}
        except Exception as e:
            raise ProfileSecurityError(
                f"設定ファイル(profiles.dat)のアトミック保存に失敗しました: {_sanitize_error_text(str(e))}"
            )

    def recreate_profiles_with_verified_backup(self) -> tuple[list[dict], str]:
        """
        ISSUE-B01-R: 破損 (CORRUPT) または DPAPI復号不能 (DECRYPT_ERROR) な profiles.dat を
        安全に退避・内容検証した上で、明示的に新規プロファイル設定 (TEST/PROD両方非アクティブ)
        を作成・アトミック保存する。

        戻り値: (new_profiles_list, backup_path)
        例外:
          - ProfileSecurityError: 状態不正 (IO_ERROR, UNSUPPORTED_VERSION 等)、原本不在、退避検証失敗、直後再読込失敗時
        """
        status = self.get_profiles_status()
        if status not in (ProfilesStatus.CORRUPT, ProfilesStatus.DECRYPT_ERROR):
            if status in (ProfilesStatus.IO_ERROR, ProfilesStatus.UNSUPPORTED_VERSION):
                raise ProfileSecurityError(
                    f"プロファイル設定ファイルの状態が「{status}」のため、安全保護規則により新規作成は禁止されています。"
                )
            if status == ProfilesStatus.NOT_FOUND:
                raise ProfileSecurityError(
                    "プロファイル設定ファイルが存在しません。通常の初期設定を使用してください。"
                )
            raise ProfileSecurityError(
                f"プロファイル設定ファイルは異常状態ではないため (status={status})、復旧用新規作成は実行できません。"
            )

        if not os.path.exists(self.profiles_path):
            raise ProfileSecurityError(f"原本ファイルが存在しません: {self.profiles_path}")

        try:
            with open(self.profiles_path, "rb") as f:
                raw_bytes = f.read()
        except Exception as e:
            raise ProfileSecurityError(f"原本ファイルの読み込みに失敗しました: {e}")

        # 既存退避パスの確認、なければ作成
        backup_path = self._profiles_details.get("backup_path")
        if not backup_path or not os.path.exists(backup_path):
            backup_path = self._quarantine_profiles(raw_bytes, status)

        if not backup_path or not os.path.exists(backup_path):
            raise ProfileSecurityError("原本ファイルの退避コピーの作成に失敗しました。安全のため新規作成を中止します。")

        # 退避ファイルの内容検証（サイズおよびSHA-256ハッシュの完全一致）
        try:
            backup_size = os.path.getsize(backup_path)
            if backup_size != len(raw_bytes):
                raise ProfileSecurityError(
                    f"退避ファイルと原本ファイルのサイズが一致しません (原本={len(raw_bytes)}, 退避={backup_size})。"
                    "安全のため新規作成を中止します。"
                )
            with open(backup_path, "rb") as bf:
                backup_bytes = bf.read()
            raw_hash = hashlib.sha256(raw_bytes).hexdigest()
            backup_hash = hashlib.sha256(backup_bytes).hexdigest()
            if raw_hash != backup_hash:
                raise ProfileSecurityError(
                    "退避ファイルと原本ファイルのSHA-256ハッシュが一致しません。安全のため新規作成を中止します。"
                )
        except ProfileSecurityError:
            raise
        except Exception as e:
            raise ProfileSecurityError(f"退避ファイルの検証中にエラーが発生しました: {e}")

        # 新規プロファイル設定の構築 (TEST / PRODUCTION ともに is_active=False)
        new_profiles = [
            {
                "id": str(uuid.uuid4())[:8],
                "name": "TEST - AI Studio",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": DEFAULT_TEST_MODEL,
                "region": "",
                "auth_type": "api_key",
                "credential_ref": f"cred_test_{str(uuid.uuid4())[:8]}",
                "project_id": "",
                "is_active": False,
                "api_verification_status": "unset",
            },
            {
                "id": str(uuid.uuid4())[:8],
                "name": "本番環境 - Vertex AI (東京)",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": DEFAULT_PRODUCTION_MODEL,
                "region": "asia-northeast1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "",
                "is_active": False,
                "api_verification_status": "unset",
            },
        ]

        json_bytes = json.dumps(new_profiles, indent=2, ensure_ascii=False).encode("utf-8")
        try:
            encrypted_bytes = dpapi_encrypt(json_bytes)
        except Exception as e:
            raise ProfileSecurityError(f"新規プロファイルデータのDPAPI暗号化に失敗しました: {e}")

        payload = DPAPI_HEADER + encrypted_bytes
        try:
            atomic_write_bytes(self.profiles_path, payload)
        except Exception as e:
            raise ProfileSecurityError(f"新規プロファイル設定ファイルのアトミック書き込みに失敗しました: {e}")

        # 直後再読み込み検証 (Read-back Verification)
        reloaded, new_status, new_details = self.load_profiles_with_status()
        if new_status != ProfilesStatus.VALID or not isinstance(reloaded, list) or len(reloaded) != 2:
            raise ProfileSecurityError(
                f"新規プロファイル設定ファイルの直後再読み込み検証に失敗しました (status={new_status}, err={new_details.get('error')})。"
            )

        self._profiles_status = ProfilesStatus.VALID
        self._profiles_details = {}
        try:
            logger = _get_config_logger()
            logger.info(
                f"[監査ログ] プロファイル設定再作成成功: 既存設定を退避・検証し、新規プロファイル設定(両方非アクティブ)を作成しました "
                f"(backup={os.path.basename(backup_path)}, profiles_count={len(new_profiles)})"
            )
        except Exception:
            pass

        return new_profiles, backup_path

    DEFAULT_SOAP_INSTRUCTIONS = (
        "あなたは優秀な医療アシスタントです。\n"
        "添付した【診察時の音声データ】を解析し、SOAPフォーマットで要約してください。\n"
        "基本的に医師と患者の会話ですが、時に看護師や患者家族などが会話に加わることがあります。\n"
        "適切に話者分離して、人名ではなく役職名で記載してください。役職名がはっきりしない場合には男性1、女性1、などで表現してください。\n"
        "診察時に体温、血圧、脈拍数、SpO2（サチュレーション）を測ることがあります。これらの情報はSOAPの前にバイタルサイン情報として記載してください。ただし聞き取ることができた数値がない場合には記載せず省略でよいです。\n"
        "Sは主観的な情報であり、患者の訴え・主訴になります。\n"
        "家族など患者以外の人物の訴えなどもある場合はここに含めて、患者の訴えとは分けて記載してください。\n"
        "Oは客観的情報です。医師の診察の結果になります。\n"
        "看護師やその他医療従事者の診察結果や検査結果もここに含めてください。\n"
        "体温、血圧、脈拍数、SpO2値（サチューレーション値）はここには含めないでください。\n"
        "会話文ではなく情報として記載してください（胸の音はきれいですね→呼吸音：清　のように変換してください）。\n"
        "Aは評価・アセスメントです。病名・症状に合わせたプロブレムリストをつくり、それぞれについて医師の判断をもとにどのように評価しているか記載してください。\n"
        "プロブレムリストの頭には＃をつけてください。\n"
        "「例：A)\n"
        "＃高血圧：血圧高値が継続している。\n"
        "＃糖尿病：血糖値は落ち着いている。\n"
        "＃腰痛：最近は以前より痛みが強い。」\n"
        "Pは計画・プランです。評価に対してどのように対応したかをプロブレムリスト別に＃をつけて記載してください。\n"
        "「例：P)\n"
        "＃高血圧：降圧薬アムロジピンを2.5mgから5mgへ増量。\n"
        "＃脱水：予防のために飲水を励行。」\n"
        "それぞれ\n"
        "S)\n"
        "O)\n"
        "A)\n"
        "P)\n"
        "と書いてから書き始めるようにしてください。\n"
        "【出力時の書式ルール】\n"
        "・**太字** や ### 見出し などのマークダウン装飾記号は一切使用しないでください。\n"
        "・プレーンテキスト（装飾なしの通常の文章）のみで出力してください。\n"
        "・適切な改行を行って読みやすくしてください。"
    )

    def load_soap_instructions(self) -> str:
        if os.path.exists(self.soap_instructions_path):
            try:
                with open(self.soap_instructions_path, "r", encoding="utf-8") as f:
                    return f.read()
            except Exception as e:
                raise RuntimeError(
                    f"SOAP生成指示ファイル(soap_instructions.txt)の読み込みに失敗しました: {_sanitize_error_text(str(e))}"
                )

        if os.path.exists(self.legacy_prompt_path):
            try:
                with open(self.legacy_prompt_path, "r", encoding="utf-8") as f:
                    text = f.read()
                self.save_soap_instructions(text)
                return text
            except Exception as e:
                raise RuntimeError(
                    f"旧プロンプト設定ファイル(system_prompt.txt)の読み込みに失敗しました: {_sanitize_error_text(str(e))}"
                )

        return self.DEFAULT_SOAP_INSTRUCTIONS

    def save_soap_instructions(self, text: str):
        atomic_write_text(self.soap_instructions_path, text, encoding="utf-8")

    def load_prompt(self) -> str:
        return self.load_soap_instructions()

    def save_prompt(self, text: str):
        self.save_soap_instructions(text)

    DEFAULT_DICT_INSTRUCTION = (
        "【音声認識補助辞書】\n"
        "以下の用語リストは、当院で頻出する専門用語（薬品名、施設名、検査名等）や、音声認識において誤認識・聞き取り不備が起こりやすい語句です。\n"
        "・発話内容と類似した聞き取りにくい音声がある場合、この辞書を参考にして正しい表記に補正してください。\n"
        "・ただし、音声中に言及されていない用語を無理に補完したり、勝手に追加したりしないでください。"
    )

    def load_dictionary(self) -> dict:
        default_data = {
            "enabled": True,
            "instruction": self.DEFAULT_DICT_INSTRUCTION,
            "terms": []
        }
        if not os.path.exists(self.dict_path):
            return default_data

        try:
            with open(self.dict_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    if "terms" not in data or not isinstance(data["terms"], list):
                        data["terms"] = []
                    if "enabled" not in data:
                        data["enabled"] = True
                    elif not isinstance(data["enabled"], bool):
                        # 文字列 "false" 等が truthy 扱いで有効化される事故を防ぐため非 bool は安全側に無効化
                        data["enabled"] = False
                    if "instruction" not in data or not isinstance(data["instruction"], str):
                        data["instruction"] = self.DEFAULT_DICT_INSTRUCTION
                    return data
                elif isinstance(data, list):
                    return {
                        "enabled": True,
                        "instruction": self.DEFAULT_DICT_INSTRUCTION,
                        "terms": data
                    }
                raise ValueError("辞書データの形式が不正です (オブジェクトまたはリストである必要があります)")
        except Exception as e:
            raise RuntimeError(
                f"辞書設定ファイル(dictionary.json)の読み込みに失敗しました: {_sanitize_error_text(str(e))}"
            )

    def save_dictionary(self, dict_data: dict):
        try:
            atomic_write_json(self.dict_path, dict_data, indent=2, ensure_ascii=False)
        except Exception as e:
            raise RuntimeError(
                f"辞書設定ファイル(dictionary.json)の保存に失敗しました: {_sanitize_error_text(str(e))}"
            )

    def get_formatted_dictionary_prompt(self, dict_data: dict = None) -> str:
        if dict_data is None:
            try:
                dict_data = self.load_dictionary()
            except Exception:
                return ""

        if not dict_data or not dict_data.get("enabled", True):
            return ""

        terms = dict_data.get("terms", [])
        if not terms:
            return ""

        instruction = (dict_data.get("instruction", "") or "").strip() or self.DEFAULT_DICT_INSTRUCTION

        term_lines = []
        for t in terms:
            if not isinstance(t, dict):
                continue
            canon = str(t.get("canonical", "")).replace("\r", " ").replace("\n", " ").strip()
            if not canon:
                continue
            raw_readings = t.get("readings", [])
            if isinstance(raw_readings, list):
                readings = [
                    str(r).replace("\r", " ").replace("\n", " ").strip()
                    for r in raw_readings
                    if str(r).replace("\r", " ").replace("\n", " ").strip()
                ]
                reading_str = ", ".join(readings)
            else:
                reading_str = str(raw_readings).replace("\r", " ").replace("\n", " ").strip()

            category = str(t.get("category", "")).replace("\r", " ").replace("\n", " ").strip()

            parts = [f"・{canon}"]
            extra = []
            if reading_str:
                extra.append(f"よみ: {reading_str}")
            if category:
                extra.append(f"分類: {category}")
            if extra:
                parts.append(f" ({' / '.join(extra)})")
            term_lines.append("".join(parts))

        if not term_lines:
            return ""

        return f"{instruction}\n" + "\n".join(term_lines)
