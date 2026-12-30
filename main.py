"""
MeSA (Medical SOAP Assistant) - CustomTkinter 忠実再現版 (Step 4 送信統合・自動削除・タグ表示・未コピー保護)
旧版 MeSA (v1.0.1-beta / PySide6版) の GUI デザイン・配色・レイアウトを忠実に再現し、
完全寛容型ライセンス (非LGPL / Python 3.14) による送信処理・音声保全・PROD削除ポリシーを統合。

【主要仕様】
1. 音声自動削除方針:
   - PROD環境: SOAP下書きを確実に受信（200 OK + 非空テキスト）した時点で、送信元内部録音WAVを自動削除。
   - TEST環境: 「選択した音声を送信」でSOAP下書きを受信した時点で、送信元内部録音WAVを自動削除。
   - TEST環境「⚡ 音声を残して送信 (SOAP検証用)」: 送信成功後も元WAVを保持。
   - TEST環境「📁 外部音声ファイルを選択して送信」: 外部元ファイルは絶対に改変・削除せず保護。
   - エラー・タイムアウト・429・キャンセル時: いかなる場合も元WAVは削除せず保持。
2. 録音一覧のタグ表示:
   - 表示形式: [{ENV}][{MM:SS}] {filename.wav}
   - 例: [TEST][00:15] 20261017_152019-20261017_152034_7fbfffab.wav
   - ディスク上のファイル名: YYYYMMDD_HHMMSS-YYYYMMDD_HHMMSS_UUID.wav (または _ENV_ 付き)
3. 未コピー保護:
   - 送信ボタン押下時、前回のSOAP下書きがクリップボードにコピーされていなければ警告メッセージを表示。
   - 医師が「破棄して送信」を選択した場合は続行、「戻る」を選択した場合は送信を中断してカルテ確認へ戻る。
4. 右ペインの簡素化:
   - 右ペインの音声削除ボタンを廃止し、SOAP受領後の自動削除に一本化。
5. 実接続プロファイルの自動適用:
   - ConfigManager からアクティブなプロファイルを自動解決し、truststore 経由で実通信。
"""

import sys
import os
import re
import queue
import time
import datetime
import uuid
import wave
import threading
import json
import struct
import hmac
import hashlib
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import tkinter.font as tkfont
from enum import Enum
from typing import Optional, Union
import numpy as np
import sounddevice as sd
import customtkinter as ctk

# 実行時のカレントディレクトリやスクリプト配置場所に依存せず
# リポジトリルートのモジュール (audio_recorder, safe_wave_writer 等) を読み込めるよう sys.path に追加
_REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import truststore
truststore.inject_into_ssl()

if sys.platform == "win32":
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MedicalSOAPAssistant.MeSA.1.0")
    except Exception:
        pass

from safe_wave_writer import SafeWaveWriter, RecordingStatus
from audio_recorder import AudioRecorder, DeviceUnavailableError
from audio_processor import AudioProcessor
from ai_client import (
    AIClient,
    Profile,
    format_adc_reauth_guidance,
    is_adc_init_exception,
    is_adc_profile,
    is_two_stage_profile,
)
from model_catalog import load_model_catalog_with_status
from config_manager import (
    ConfigManager,
    AppSettingsStatus,
    DEFAULT_TEST_MODEL,
    CURRENT_TERMS_VERSION,
    MESA_OFFICIAL_HOMEPAGE_URL,
)
from hotkey_manager import (
    ACTION_MINIGUI_TOGGLE,
    ACTION_RECORD_TOGGLE,
    HotkeyManager,
)
from terms_consent import TermsConsentDialog
from single_instance import SingleInstanceLocker
from app_logger import PrivacySanitizingFilter, setup_logger, get_safe_error_summary
from providers.credentials import CredentialSlot, ProfileCredentialStore
from providers.timestamp_mapper import (
    RE_DISPLAY_TS_LINE,
    strip_timestamps_for_clipboard,
)
from app_paths import (
    get_keyring_service_name,
    get_config_dir,
    get_records_dir,
    get_app_icon_path,
    get_default_records_dir,
    get_app_temp_dir,
    get_app_display_name,
)
from ime_helper import setup_ime_font
from text_edit_helper import setup_text_editing
from version import APP_VERSION
from key_vault_manager import (
    KeyringVaultManager,
    VaultStatus,
    DetectionDecision,
    KeyringPendingReason,
)
from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus
from audio_retention_policy import (
    AudioRetentionMode,
    AudioRetentionPolicy,
    DeletionOutcome,
    delete_recording_with_dek,
)
from session_soap_cache import (
    STATUS_COPIED,
    STATUS_SENT,
    SessionSoapCache,
    SessionSoapEntry,
    normalize_cache_key,
)
from encrypted_audio_container import (
    ContainerStatus,
    MESAENC_EXTENSION,
    decrypt_and_verify_mesaenc_file,
    inspect_mesaenc_file,
    parse_mesaenc_header_file,
    recover_crashed_mesaenc_file,
    secure_zero_bytearray,
)
from recording_key_store import (
    InMemoryDekStore,
    RecordingKeyStore,
    WindowsKeyringDekStore,
)
import keyring
import ctk_messagebox
import ui_theme

# モジュール import 時の既定外観（自動テスト互換のため Light 初期化、起動時に保存済み appearance_mode を反映）
ctk.set_appearance_mode("Light")
ctk.set_default_color_theme("blue")


def _is_test_automation_mode() -> bool:
    """単体テスト・自動検証モード判定（PyInstaller 本番バイナリでは常に False）"""
    if getattr(sys, "frozen", False):
        return False
    return ("unittest" in sys.modules) or bool(os.environ.get("MESA_TEST_MODE"))


def _remove_file_with_retry(path: str, max_attempts: int = 5, base_delay: float = 0.05) -> bool:
    """Windows Defender 等の一時ロック耐性を持たせたファイル削除ヘルパー"""
    if not path or not os.path.exists(path):
        return True
    for attempt in range(max_attempts):
        try:
            os.remove(path)
            return not os.path.exists(path)
        except FileNotFoundError:
            return True
        except Exception:
            if attempt + 1 < max_attempts:
                time.sleep(base_delay * (attempt + 1))
    return not os.path.exists(path)

DEFAULT_JP_FONT = "Yu Gothic UI"


def app_font(size: int = 12, weight: str = "normal") -> ctk.CTkFont:
    """Windows 標準の ClearType 日本語フォント (Meiryo UI) を明示適用"""
    return ctk.CTkFont(family=DEFAULT_JP_FONT, size=size, weight=weight)


# 現行 audio_recorder.py が生成する命名規則の完全一致ホワイトリスト（.mesaenc / レガシー .wav 両対応）
# 確定ファイル: YYYYMMDD_HHMMSS-YYYYMMDD_HHMMSS_ENV_xxxxxxxx.(mesaenc|wav)
PROD_FINAL_PATTERN = re.compile(r"^\d{8}_\d{6}-\d{8}_\d{6}_PROD_[0-9a-f]{8}\.(?:mesaenc|wav)$", re.IGNORECASE)
PROD_TEMP_PATTERN = re.compile(r"^temp_recording_PROD_[0-9a-f]{8}\.(?:mesaenc|wav)$", re.IGNORECASE)

TEST_FINAL_PATTERN = re.compile(r"^\d{8}_\d{6}-\d{8}_\d{6}_TEST_[0-9a-f]{8}\.(?:mesaenc|wav)$", re.IGNORECASE)
TEST_TEMP_PATTERN = re.compile(r"^temp_recording_TEST_[0-9a-f]{8}\.(?:mesaenc|wav)$", re.IGNORECASE)

# MeSA標準録音ファイル名パターン: YYYYMMDD_HHMMSS-YYYYMMDD_HHMMSS[_ENV]_xxxxxxxx.(mesaenc|wav)
STANDARD_WAV_PATTERN = re.compile(
    r"^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})-(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})(?:_([A-Za-z0-9]+))?_([a-zA-Z0-9]+)\.(?:mesaenc|wav)$",
    re.IGNORECASE,
)

# 初期プレースホルダー理念テキスト (Yu Gothic UI, 中央揃え, MeSAアクロスティック)
INITIAL_CREDO_TEXT = (
    "\n\n\n\n\n\n"
    "Make the facts the foundation;\n"
    "never bend them to fit a theory.\n\n"
    "Examine what was said,\n"
    "and preserve what remains uncertain.\n\n"
    "Separate observation from interpretation;\n"
    "plausibility is not proof.\n\n"
    "Assist the physician's work,\n"
    "but never replace the physician's judgment."
)

SILENCE_VOL_THRESHOLD = 0.003
SILENCE_WARNING_SECONDS = 5.0
CLIPPING_VOL_THRESHOLD = 0.95

UNCLEAR_PAREN_PATTERN = re.compile(
    r"[（(][^）()\n]*(?:不明瞭|要確認|聞き取り困難)[^）()\n]*[）)]"
)
UNCLEAR_KEYWORD_PATTERN = re.compile(r"(?:不明瞭|要確認|聞き取り困難)")


def find_unclear_highlight_spans(text: str) -> dict:
    """SOAP テキストから要確認箇所のハイライト対象スパン（2段階）を検出する。

    1. カッコ内に 不明瞭 / 要確認 / 聞き取り困難 を含む塊（強ハイライト）
    2. 上記と重ならない単独の 不明瞭 / 要確認 / 聞き取り困難（弱ハイライト）
    ※『詳細不明』は診療記録の標準記載として頻出するため対象外とする。
    """
    if not text:
        return {"paren": [], "fallback": [], "total_count": 0}

    paren_spans: list[tuple[int, int]] = [
        (m.start(), m.end()) for m in UNCLEAR_PAREN_PATTERN.finditer(text)
    ]
    fallback_spans: list[tuple[int, int]] = []
    for m in UNCLEAR_KEYWORD_PATTERN.finditer(text):
        ms, me = m.start(), m.end()
        if not any(ps <= ms and me <= pe for ps, pe in paren_spans):
            fallback_spans.append((ms, me))

    return {
        "paren": paren_spans,
        "fallback": fallback_spans,
        "total_count": len(paren_spans) + len(fallback_spans),
    }


def offsets_to_tk_ranges(
    text: str, spans: list[tuple[int, int]]
) -> list[tuple[str, str]]:
    """Python 文字列の文字オフセット組を Tk Text の 'line.col' インデックス組へ変換する。"""
    if not text or not spans:
        return []

    from bisect import bisect_right

    line_starts = [0]
    for idx, ch in enumerate(text):
        if ch == "\n":
            line_starts.append(idx + 1)

    def _to_idx(pos: int) -> str:
        line_idx = bisect_right(line_starts, pos)
        col = pos - line_starts[line_idx - 1]
        return f"{line_idx}.{col}"

    return [(_to_idx(start), _to_idx(end)) for start, end in spans]


from enum import Enum


class RecordingLifecycleStatus(str, Enum):
    """録音ライフサイクル判定状態 (D02仕様)"""
    NORMAL = "NORMAL"
    RECOVERED = "RECOVERED"
    UNKNOWN = "UNKNOWN"


def is_audio_deletion_permitted(env: str, mode: str, is_external: bool) -> bool:
    """音声ファイル自動削除の許可判定（明示的ホワイトリスト方式 / audio_retention_policy 委譲）"""
    return AudioRetentionPolicy.is_soap_receipt_deletion_allowed_by_whitelist(env, mode, is_external)


class MeSAPrototypeApp(ctk.CTk):
    is_audio_deletion_permitted = staticmethod(is_audio_deletion_permitted)
    """旧版 MeSA (v1.0.1-beta) のレイアウトを忠実に再現した CustomTkinter アプリケーション"""

    @classmethod
    def get_wav_origin_env_from_file(cls, filepath: str) -> Optional[str]:
        """
        暗号化コンテナ (`.mesaenc` 先頭 48B ヘッダ) またはレガシー WAV の末尾 120B MESA チャンクを
        高速に確認し、出自環境 ('PROD' または 'TEST') を返す。
        """
        if not filepath or not os.path.exists(filepath):
            return None
        try:
            # 1. .mesaenc 固定ヘッダ (先頭 48B) の高速判定
            hdr, err_st, _ = parse_mesaenc_header_file(filepath)
            if err_st is None and hdr is not None and hdr.env in ("PROD", "TEST"):
                return hdr.env
        except Exception:
            pass
        try:
            file_size = os.path.getsize(filepath)
            if file_size < 120:
                return None
            with open(filepath, "rb") as f:
                f.seek(-120, os.SEEK_END)
                tail = f.read(120)
            if len(tail) == 120 and tail[0:4] == b"mesa" and tail[8:12] == b"MESA":
                version = struct.unpack("<H", tail[12:14])[0]
                if version == 1:
                    origin_env = struct.unpack("<H", tail[14:16])[0]
                elif version == 2:
                    origin_env = tail[14]
                else:
                    origin_env = None
                if origin_env == 1:
                    return "PROD"
                elif origin_env == 2:
                    return "TEST"
        except Exception:
            pass
        return None

    @classmethod
    def is_prod_internal_file(cls, filename_or_path: str, records_dir: Optional[str] = None) -> bool:
        """
        現行の audio_recorder.py が実際に生成する PROD 内部録音ファイルであるかを厳密に判定。
        ホワイトリスト方式およびMESAチャンク暗号出自検証を採用。

        【認定対象】:
        1. ファイル名完全一致:
           - 現行確定PROD: ^\\d{8}_\\d{6}-\\d{8}_\\d{6}_PROD_[0-9a-f]{8}\\.wav$
           - 現行一時PROD: ^temp_recording_PROD_[0-9a-f]{8}\\.wav$
        2. MESA暗号出自一致 (L-08 リネーム偽装防御):
           - ファイル名がPROD形式でなくても、実ファイル内に MESA チャンクが存在し
             OriginEnv == 1 (PROD) である場合は、実態として本番音声と認定。

        【除外 (すべて False)】:
        - TESTファイル (MESA署名がTEST、または未署名TEST形式)
        - 旧仕様形式 (rec_..._PROD.wav 等、MESAチャンクなし)
        - 部分一致・不正形式ファイル (external_PROD.wav, notes_PROD.wav 等、MESAチャンクなし)
        - 前後に余計な文字が付与されたファイル (MESAチャンクなし)
        - 非WAVファイル
        - 内部保存先 (records_dir / temp_dir) 以外の外部ディレクトリに存在するファイル (パス指定時)
        """
        if not filename_or_path:
            return False

        basename = os.path.basename(filename_or_path)

        # 1. ディレクトリ検証 (絶対パス指定時かつ records_dir 指定時)
        if records_dir and os.path.isabs(filename_or_path):
            norm_target_dir = os.path.normcase(os.path.abspath(os.path.dirname(filename_or_path)))
            norm_records_dir = os.path.normcase(os.path.abspath(records_dir))
            norm_temp_dir = os.path.normcase(os.path.abspath(str(get_app_temp_dir())))
            if norm_target_dir != norm_records_dir and norm_target_dir != norm_temp_dir:
                return False

        # 2. ファイル名全体のホワイトリスト完全一致検証
        if PROD_FINAL_PATTERN.match(basename) or PROD_TEMP_PATTERN.match(basename):
            return True

        # 3. 実ファイルが存在する場合、MESAチャンクの暗号出自を確認 (L-08 リネーム偽装の検知)
        full_path = None
        if os.path.isabs(filename_or_path) and os.path.exists(filename_or_path):
            full_path = filename_or_path
        elif records_dir:
            cand = os.path.join(records_dir, basename)
            if os.path.exists(cand):
                full_path = cand

        if full_path:
            origin = cls.get_wav_origin_env_from_file(full_path)
            if origin == "PROD":
                return True

        return False

    @classmethod
    def detect_env_from_filename(cls, filename_or_path: str, records_dir: Optional[str] = None) -> str:
        """
        環境タグ (PROD, TEST, または UNKNOWN) を判定。
        実ファイルが存在する場合は MESA チャンクの暗号出自を最優先。
        ファイル不在時または未署名時は現行命名規則の完全一致により判定。
        """
        if not filename_or_path:
            return "UNKNOWN"

        full_path = None
        if os.path.isabs(filename_or_path) and os.path.exists(filename_or_path):
            full_path = filename_or_path
        elif records_dir:
            cand = os.path.join(records_dir, os.path.basename(filename_or_path))
            if os.path.exists(cand):
                full_path = cand

        # 実ファイルが存在する場合、MESAチャンクの暗号出自を最優先
        if full_path:
            origin = cls.get_wav_origin_env_from_file(full_path)
            if origin in ("PROD", "TEST"):
                return origin

        basename = os.path.basename(filename_or_path)
        if PROD_FINAL_PATTERN.match(basename) or PROD_TEMP_PATTERN.match(basename):
            return "PROD"
        if TEST_FINAL_PATTERN.match(basename) or TEST_TEMP_PATTERN.match(basename):
            return "TEST"
        return "UNKNOWN"

    def __init__(
        self,
        records_dir: str = None,
        single_instance_locker: SingleInstanceLocker = None,
        require_terms_consent: Optional[bool] = None,
        dek_store: Optional[RecordingKeyStore] = None,
        retention_mode: Optional[Union[str, AudioRetentionMode]] = None,
    ):
        super().__init__()

        self.terms_consent_granted = True
        self._should_check_terms_on_startup = (
            bool(require_terms_consent)
            if require_terms_consent is not None
            else (not _is_test_automation_mode())
        )
        if self._should_check_terms_on_startup:
            self.withdraw()

        self.title(f"{get_app_display_name()} v{APP_VERSION}")
        self.geometry("1200x820")
        self.minsize(1050, 720)
        self.configure(fg_color=ui_theme.BG_WINDOW)

        # アプリアイコン (.ico) の設定
        icon_path = get_app_icon_path()
        if icon_path:
            try:
                self.iconbitmap(icon_path)
            except Exception:
                pass

        # ロガー初期化および起動ログ
        self.logger = setup_logger()
        self.logger.info(f"アプリ起動 (v{APP_VERSION})")

        # 多重起動防止
        self.single_instance_locker = single_instance_locker
        self.records_dir = records_dir or get_default_records_dir()
        os.makedirs(self.records_dir, exist_ok=True)

        # 録音ファイル単位 DEK ストア＆保持ポリシー（本番は Windows 資格情報マネージャー、自動テストはメモリ）
        if dek_store is not None:
            self.dek_store: RecordingKeyStore = dek_store
        elif _is_test_automation_mode():
            self.dek_store = InMemoryDekStore()
        else:
            self.dek_store = WindowsKeyringDekStore(get_keyring_service_name())
        self.retention_policy = AudioRetentionPolicy(AudioRetentionMode.DELETE_ON_SOAP_RECEIPT)
        self.session_soap_cache = SessionSoapCache()
        self._displayed_soap_filepath: Optional[str] = None
        self._external_soap_filepath: Optional[str] = None
        self._external_soap_timestamp_map: dict[str, float] = {}
        self._last_selected_record_path: Optional[str] = None
        self._suppress_listbox_select: bool = False
        self._listbox_paths: list[str] = []

        # 録音マネージャー（必ず key_store を渡し、オンザフライ .mesaenc 暗号化録音へ固定）
        self.recorder = AudioRecorder(
            output_dir=self.records_dir,
            sample_rate=16000,
            channels=1,
            key_store=self.dek_store,
        )

        # 1. 鍵管理・出自検証マネージャーの初期化 (ConfigManager より前に実行し初回起動時の誤判定を防止)
        self.vault_manager = None
        self.vault_status = VaultStatus.NOT_FOUND
        self.active_key_info = None
        self.active_key = None
        self.active_key_id = None
        self.vault_pending_reason = KeyringPendingReason.NONE
        self._vault_startup_checked = False

        try:
            self.vault_manager = KeyringVaultManager(get_keyring_service_name())
            status, key_info = self.vault_manager.initialize_or_load()
            self.vault_status = status
            config_dir = str(get_config_dir())
            records_dir = str(get_records_dir())

            if status in (VaultStatus.HEALTHY, VaultStatus.RESTORED_FROM_BACKUP):
                # 正常鍵がロードされた。初期化マーカーの永続化状態を点検
                if not self.vault_manager.is_vault_marker_confirmed(config_dir):
                    try:
                        self.vault_manager.set_feature_upgrade_confirmed(config_dir)
                        self.logger.info("KeyringVaultManager: 既存鍵の初期化マーカーを自己治癒保存完了")
                    except Exception as me:
                        self.vault_pending_reason = KeyringPendingReason.MARKER_SAVE_PENDING
                        self.logger.warning(f"KeyringVaultManager: 初期化マーカー自己治癒保存失敗 (保留): {get_safe_error_summary(me)}")
            elif status == VaultStatus.NOT_FOUND:
                decision = self.vault_manager.evaluate_initial_setup_state(
                    config_dir=config_dir,
                    records_dir=records_dir,
                    keys_exist=False,
                )
                if decision == DetectionDecision.INITIAL_CLEAN_SETUP:
                    create_status, created_key = self.vault_manager.create_new_vault_keys()
                    if self.vault_manager.is_transmission_permitted(create_status) and created_key:
                        self.vault_status = create_status
                        key_info = created_key
                        try:
                            self.vault_manager.set_feature_upgrade_confirmed(config_dir)
                            self.logger.info("KeyringVaultManager: 初回クリーン環境で新規鍵を自動初期化完了")
                        except Exception as me:
                            self.vault_pending_reason = KeyringPendingReason.MARKER_SAVE_PENDING
                            self.logger.warning(f"KeyringVaultManager: 新規鍵マーカー保存失敗 (保留): {get_safe_error_summary(me)}")
                    else:
                        self.vault_status = create_status
                        self.vault_pending_reason = KeyringPendingReason.INITIAL_SETUP_REQUIRED
                elif decision == DetectionDecision.FEATURE_UPGRADE_CONFIRMATION_REQUIRED:
                    self.vault_pending_reason = KeyringPendingReason.FEATURE_UPGRADE_REQUIRED
                    self.logger.warning("KeyringVaultManager: 既存環境アップグレード確認保留")
                elif decision == DetectionDecision.KEY_LOST:
                    self.vault_pending_reason = KeyringPendingReason.KEY_LOST_REISSUE_REQUIRED
                    self.logger.warning("KeyringVaultManager: 鍵消失(KEY_LOST)確認保留")
                else:
                    self.vault_pending_reason = KeyringPendingReason.VAULT_CORRUPT
                    self.logger.warning(f"KeyringVaultManager: 初期セットアップ判定={decision.value} (安全停止)")
            elif status == VaultStatus.UNSUPPORTED_SCHEMA:
                self.vault_pending_reason = KeyringPendingReason.UNSUPPORTED_SCHEMA
                self.logger.error("KeyringVaultManager: 未対応Vaultスキーマ検出 (上書き防止・安全停止)")
            elif status == VaultStatus.VAULT_INCONSISTENT:
                self.vault_pending_reason = KeyringPendingReason.VAULT_INCONSISTENT
                self.logger.error("KeyringVaultManager: 主副鍵不一致検出 (安全停止)")
            elif status == VaultStatus.VAULT_CORRUPT:
                self.vault_pending_reason = KeyringPendingReason.VAULT_CORRUPT
                self.logger.critical("KeyringVaultManager: 保管庫破損検出 (安全停止)")
            elif status == VaultStatus.CREDENTIAL_ACCESS_ERROR:
                self.vault_pending_reason = KeyringPendingReason.CREDENTIAL_ACCESS_ERROR
                self.logger.error("KeyringVaultManager: 資格情報アクセス障害 (安全停止)")

            if self.vault_manager.is_transmission_permitted(self.vault_status) and key_info:
                self.active_key_info = key_info
                self.active_key = key_info.get("hmac_key")
                self.active_key_id = key_info.get("key_id")
                self.logger.info(f"KeyringVaultManager 正常ロード: KeyID={self.active_key_id}, Status={self.vault_status.value}")
            else:
                self.active_key = None
                self.active_key_id = None
                self.active_key_info = None
                self.logger.warning(f"KeyringVaultManager 利用不能ステータス: {self.vault_status.value}")
        except Exception as e:
            self.vault_status = VaultStatus.CREDENTIAL_ACCESS_ERROR
            self.vault_pending_reason = KeyringPendingReason.CREDENTIAL_ACCESS_ERROR
            self.logger.warning(f"KeyringVaultManager 初期化例外: {get_safe_error_summary(e)}")

        self.validator = AudioProvenanceValidator(
            self.active_key,
            self.active_key_id,
            key_store=self.dek_store,
        )

        # 2. 設定マネージャーの初期化 (鍵管理の初回判定完了後に実行)
        try:
            self.config_manager = ConfigManager()
        except Exception:
            self.config_manager = None

        # 2.2 外観テーマおよび送信後音声保持ポリシーの起動時適用
        self._current_appearance_mode = self._resolve_startup_appearance_mode()
        self._current_appearance_mode = ui_theme.apply_appearance_mode(self._current_appearance_mode)
        self.retention_policy = AudioRetentionPolicy(
            self._resolve_startup_audio_retention_mode(explicit_mode=retention_mode)
        )

        # 2.5 初回起動・規約改訂時の利用規約同意確認 (OB-UI-02 / Fail-Closed)
        if self._should_check_terms_on_startup:
            if not self.ensure_terms_consent_on_startup(force=True):
                self.terms_consent_granted = False
                if self.single_instance_locker:
                    try:
                        self.single_instance_locker.release()
                    except Exception:
                        pass
                try:
                    self.destroy()
                except Exception:
                    pass
                return

        # 状態管理
        self.current_env = "TEST"  # "TEST" または "PRODUCTION"
        self.is_recording = False
        self.is_sending = False
        self.is_cancelling = False
        self.active_send_worker = None
        self.timer_seconds = 0
        self.timer_after_id = None
        self.vu_after_id = None
        self._silence_started_at: Optional[float] = None
        self._highlight_after_id = None
        self.transmission_queue = queue.Queue()
        self.tx_after_id = None
        self.has_unsaved_soap = False
        self.selected_record = None
        self._is_closing = False
        self._app_settings_anomaly_warned = False

        # 再生・シーク状態管理 (sounddevice + CTkSlider / オンメモリ PCM ゼロ埋め対応)
        self.playback_after_id = None
        self.playback_audio_data = None
        self._playback_pcm_buffer: Optional[bytearray] = None
        self._playback_filepath: Optional[str] = None
        self._record_duration_map: dict[str, float] = {}
        self.playback_samplerate = 16000
        self.playback_channels = 1
        self.playback_duration = 0.0
        self.playback_start_timestamp = 0.0
        self.playback_offset_seconds = 0.0
        self.is_playing = False
        self._is_seeking = False

        # Phase 2B: miniGUI・グローバルショートカット状態
        self.mini_gui = None
        self.hotkey_manager = None
        self._hotkey_after_id = None
        self._last_prod_count = 0
        self._last_test_count = 0
        self._last_vol_warning_state = "normal"
        self._last_volume_level = 0.0
        self._last_status_level = "normal"
        self._last_status_custom_color = None
        self._theme_widgets_ready = False
        self._suppress_auto_theme_refresh = False

        # Tkinter 標準フォントを Meiryo UI に設定
        for font_name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            try:
                tkfont.nametofont(font_name).configure(family=DEFAULT_JP_FONT)
            except Exception:
                pass

        self._create_widgets()

        # 起動時一時中間ファイルクリーンアップ (使い捨て中間ファイルのみ)
        self.cleanup_disposable_temp_files_on_startup()

        # クラッシュ等で未確定のまま残された録音の自動復元 (F-06 / .mesaenc ＋ 旧 .wav 両対応)
        recovered_files = self.recover_interrupted_recordings_on_startup()
        if recovered_files:
            self.logger.info(f"起動時クラッシュ録音リカバリ完了: {len(recovered_files)}件復元")

        # 起動時孤児 DEK 清掃（確定済み・仮名・復旧待ち・進行中 .mesaenc を全保護したうえで孤児のみ削除）
        self.cleanup_orphan_deks_on_startup()

        # 起動時 PROD 残存音声の検知と警告 (自動削除は廃止・安全保持)
        remaining_prod = self.detect_remaining_prod_audio_on_startup()
        if remaining_prod:
            self.set_status(
                f"⚠️ 未処理の本番録音音声が {len(remaining_prod)} 件残っています (自動削除されません)",
                level="error"
            )
            self._show_startup_prod_warning_modal(remaining_prod)

        self._notified_model_mismatches = set()
        self._populate_sample_soap()
        self.refresh_records_list()
        self.update_header()
        self._update_main_mic_display()
        self._theme_widgets_ready = True

        # 起動時 app_settings.json 異常検知と利用者警告
        self._check_and_notify_app_settings_anomaly_on_startup()
        self._check_and_notify_vault_state_on_startup()

        self.protocol("WM_DELETE_WINDOW", self.on_close_requested)

        # Phase 2B: グローバルショートカット初期化（単体テスト実行時は OS 登録を抑止）
        if not _is_test_automation_mode():
            self._init_global_hotkeys()

        if self._should_check_terms_on_startup:
            try:
                # CustomTkinter は mainloop() 初回実行前に _withdraw_called_before_window_exists が True のままだと
                # _windows_set_titlebar_color 経由でウィンドウを再び非表示(withdrawn)にしてしまうため明示解除する
                self._withdraw_called_before_window_exists = False
                self.deiconify()
                self.lift()
                self.focus_force()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 音声クリーンアップおよび残存音声検知・リカバリ (起動時・終了時)
    # ------------------------------------------------------------------
    def _delete_recording_file(
        self,
        filepath: str,
        *,
        known_rec_id: Optional[str] = None,
    ) -> DeletionOutcome:
        """録音ファイル (`.mesaenc` / 旧 `.wav`) と付随 DEK / `.meta` を単一経路で安全に一体削除する。"""
        if filepath and getattr(self, "_playback_filepath", None):
            try:
                if os.path.abspath(filepath) == os.path.abspath(self._playback_filepath):
                    self._clear_playback_buffer()
            except Exception:
                pass
        elif getattr(self, "is_playing", False):
            self._clear_playback_buffer()

        outcome = delete_recording_with_dek(
            filepath,
            getattr(self, "dek_store", None),
            remove_file_fn=_remove_file_with_retry,
            known_rec_id=known_rec_id,
        )
        if outcome.file_deleted and not outcome.dek_deleted:
            self.logger.warning(
                f"録音ファイル削除後の DEK 破棄に失敗しました (次回起動時の孤児清掃で再試行): err={PrivacySanitizingFilter.sanitize_text(str(outcome.error or ''))}"
            )
        return outcome

    def cleanup_orphan_deks_on_startup(self):
        """起動時に records_dir に実体のない孤児 DEK のみを安全に清掃する（Fail-Closed）。"""
        dek_store = getattr(self, "dek_store", None)
        if dek_store is None:
            return None
        protected_ids: set[str] = set()
        active_rid = getattr(getattr(self, "recorder", None), "active_rec_id", None)
        if active_rid:
            protected_ids.add(active_rid)
        try:
            res = dek_store.cleanup_orphan_keys(
                self.records_dir,
                protected_rec_ids=protected_ids,
            )
            if res.aborted:
                self.logger.warning(
                    f"起動時孤児DEK清掃を安全中断 (Fail-Closed): reason={res.aborted_reason}"
                )
            else:
                self.logger.info(
                    f"起動時孤児DEK清掃完了: 対象鍵={res.scanned_keys}件, 保護={res.referenced_rec_ids + res.protected_rec_ids}件, 削除={len(res.deleted_rec_ids)}件"
                )
            return res
        except Exception as e:
            self.logger.warning(f"起動時孤児DEK清掃で例外: {get_safe_error_summary(e)}")
            return None

    def recover_interrupted_recordings_on_startup(self) -> list[str]:
        """
        起動時に、前回クラッシュ等で未確定のまま残された録音ファイルを走査・復旧する。
        1. 暗号化コンテナ (`.mesaenc`):
           - `temp_recording_*.mesaenc` に対し `recover_crashed_mesaenc_file()` で末尾半端バイトを安全に切り詰め、
             1 フレーム以上認証できた場合は正規ファイル名 (`YYYYMMDD_..._ENV_...mesaenc`) へリネームする
             （`is_final=0` は維持され、UI では `[復旧]` として表示される）。
           - 0 フレーム空クラッシュ (`INCOMPLETE_EMPTY`) はファイルと DEK を一体削除する。
           - 既にリネーム済みの `*.mesaenc` に未切り詰め末尾が残っている場合も安全に切り詰める。
        2. レガシー `.wav` + `.meta`:
           - 旧バージョン由来の未確定 `temp_recording_*.wav` の復旧互換を維持する。
        """
        recovered: list[str] = []
        if not os.path.exists(self.records_dir):
            return recovered

        # --- 1. .mesaenc クラッシュ復旧スキャン ---
        dek_store = getattr(self, "dek_store", None)
        if dek_store is not None:
            try:
                for fname in list(os.listdir(self.records_dir)):
                    if not fname.lower().endswith(MESAENC_EXTENSION):
                        continue
                    mesaenc_path = os.path.join(self.records_dir, fname)
                    if not os.path.isfile(mesaenc_path):
                        continue

                    if fname.startswith("temp_recording_"):
                        info = recover_crashed_mesaenc_file(mesaenc_path, dek_store)
                        if info.status == ContainerStatus.INCOMPLETE_EMPTY:
                            self._delete_recording_file(
                                mesaenc_path,
                                known_rec_id=info.header.rec_id if info.header else None,
                            )
                            self.logger.info("起動時クラッシュ録音スキャン: 0フレーム空 .mesaenc と DEK を破棄")
                            continue

                        if info.status in (
                            ContainerStatus.INCOMPLETE_CRASH,
                            ContainerStatus.VALID_COMPLETED,
                            ContainerStatus.VALID_INTERRUPTED,
                        ) and info.header is not None and info.frame_count >= 1:
                            env_tag = "PROD" if info.header.env == "PROD" else "TEST"
                            try:
                                st = datetime.datetime.fromtimestamp(info.header.created_utc_ms / 1000.0)
                            except Exception:
                                st = datetime.datetime.now()
                            try:
                                et = datetime.datetime.fromtimestamp(os.path.getmtime(mesaenc_path))
                            except Exception:
                                et = datetime.datetime.now()
                            unique_id = info.header.rec_id[:8]
                            final_name = (
                                f"{st.strftime('%Y%m%d_%H%M%S')}-{et.strftime('%Y%m%d_%H%M%S')}"
                                f"_{env_tag}_{unique_id}{MESAENC_EXTENSION}"
                            )
                            final_path = os.path.join(self.records_dir, final_name)
                            if os.path.exists(final_path):
                                final_name = (
                                    f"{st.strftime('%Y%m%d_%H%M%S')}-{et.strftime('%Y%m%d_%H%M%S')}"
                                    f"_{env_tag}_{uuid.uuid4().hex[:8]}{MESAENC_EXTENSION}"
                                )
                                final_path = os.path.join(self.records_dir, final_name)
                            try:
                                os.rename(mesaenc_path, final_path)
                                recovered.append(final_path)
                                self.logger.info(
                                    f"起動時クラッシュ録音リカバリ成功: (.mesaenc RECOVERED_{env_tag} 保持・要確認)"
                                )
                            except Exception as re_err:
                                self.logger.warning(f".mesaenc リカバリリネーム失敗: {get_safe_error_summary(re_err)}")
                    else:
                        # 確定済み名の .mesaenc に末尾半端バイトが残っている場合のみ安全切り詰め
                        info = inspect_mesaenc_file(mesaenc_path, dek_store)
                        if info.status == ContainerStatus.INCOMPLETE_CRASH and info.truncated_tail_bytes > 0:
                            recover_crashed_mesaenc_file(mesaenc_path, dek_store)
                            recovered.append(mesaenc_path)
                            self.logger.info("起動時クラッシュ録音リカバリ: .mesaenc 末尾半端バイトを安全切り詰め")
            except Exception as e:
                self.logger.warning(f"起動時 .mesaenc クラッシュスキャン中に例外: {get_safe_error_summary(e)}")

        # --- 2. レガシー .wav + .meta クラッシュ復旧互換 ---
        key_info = None
        if hasattr(self, "active_key") and self.active_key and hasattr(self, "active_key_id") and self.active_key_id:
            key_info = {"hmac_key": self.active_key, "key_id": self.active_key_id}

        if not key_info:
            return recovered

        try:
            for fname in os.listdir(self.records_dir):
                if not (fname.startswith("temp_recording_") and fname.endswith(".wav")):
                    continue

                wav_path = os.path.join(self.records_dir, fname)
                meta_path = os.path.splitext(wav_path)[0] + ".meta"
                if not os.path.exists(meta_path):
                    continue

                # .meta の読み込みと署名検証
                try:
                    with open(meta_path, "r", encoding="utf-8") as mf:
                        meta_data = json.load(mf)
                except Exception:
                    continue

                unique_id = meta_data.get("unique_id")
                env_str = meta_data.get("env", "TEST")
                start_iso = meta_data.get("start_time")
                meta_key_id = meta_data.get("key_id")
                sig_hex = meta_data.get("sig")

                if not (unique_id and start_iso and meta_key_id and sig_hex):
                    continue

                # KeyID 照合
                raw_active_key_id = key_info.get("key_id")
                active_key_id_str = raw_active_key_id.hex() if isinstance(raw_active_key_id, bytes) else str(raw_active_key_id)
                if meta_key_id != active_key_id_str:
                    self.logger.warning("セッションメタ KeyID 不一致: (破棄)")
                    continue

                # HMAC 検証
                sig_payload = f"MESA_REC_SESSION:{env_str}:{unique_id}:{start_iso}:{meta_key_id}".encode("utf-8")
                raw_key = key_info["hmac_key"]
                hmac_key_bytes = (
                    bytes.fromhex(raw_key) if (isinstance(raw_key, str) and len(raw_key) == 64) else (raw_key.encode("utf-8") if isinstance(raw_key, str) else raw_key)
                )
                expected_sig = hmac.new(hmac_key_bytes, sig_payload, hashlib.sha256).hexdigest()

                if not hmac.compare_digest(sig_hex, expected_sig):
                    self.logger.warning("セッションメタ署名不一致: (破棄)")
                    continue

                # 署名付与は行わず、WAVヘッダーの安全な修復のみ実行
                # （クラッシュ復旧音声を VERIFIED / COMPLETED に自動昇格させず、要確認状態で保持）
                SafeWaveWriter.repair_wav_header(wav_path)
                if not os.path.exists(wav_path) or os.path.getsize(wav_path) < 44:
                    continue

                try:
                    with wave.open(wav_path, "rb") as wf:
                        if wf.getnframes() <= 0:
                            continue
                except Exception:
                    continue

                # 正規ファイル名を作成（MESA署名は付与しない）
                try:
                    st = datetime.datetime.fromisoformat(start_iso)
                except Exception:
                    st = datetime.datetime.now()
                et = datetime.datetime.fromtimestamp(os.path.getmtime(wav_path))
                start_str = st.strftime("%Y%m%d_%H%M%S")
                end_str = et.strftime("%Y%m%d_%H%M%S")
                env_tag = "PROD" if env_str in ("PRODUCTION", "PROD") else "TEST"
                final_name = f"{start_str}-{end_str}_{env_tag}_{unique_id}.wav"
                final_path = os.path.join(self.records_dir, final_name)

                try:
                    os.rename(wav_path, final_path)
                    # クラッシュ復旧記録を .meta として最終WAVの同名ファイルで保持
                    final_meta_path = os.path.splitext(final_path)[0] + ".meta"
                    meta_data["recovered"] = True
                    try:
                        with open(final_meta_path, "w", encoding="utf-8") as out_mf:
                            json.dump(meta_data, out_mf, ensure_ascii=False, indent=2)
                        if os.path.abspath(meta_path) != os.path.abspath(final_meta_path) and os.path.exists(meta_path):
                            os.remove(meta_path)
                    except Exception as meta_w_err:
                        self.logger.warning(f"リカバリメタファイル作成に失敗: {get_safe_error_summary(meta_w_err)}")
                    recovered.append(final_path)
                    self.logger.info(f"起動時クラッシュ録音リカバリ成功: (RECOVERED_{env_tag} 保持・要確認)")
                except Exception as re_err:
                    self.logger.warning(f"リカバリファイルのリネームに失敗: {get_safe_error_summary(re_err)}")
        except Exception as e:
            self.logger.warning(f"起動時クラッシュ録音スキャン中に例外: {get_safe_error_summary(e)}")

        return recovered

    RecordingLifecycleStatus = RecordingLifecycleStatus

    def _get_active_key_info(self) -> Optional[dict]:
        """アクティブな HMAC 鍵および鍵IDの辞書を返却"""
        if hasattr(self, "active_key") and self.active_key and hasattr(self, "active_key_id") and self.active_key_id:
            return {"hmac_key": self.active_key, "key_id": self.active_key_id}
        return None

    @classmethod
    def get_recording_lifecycle_status(
        cls,
        filepath: str,
        key_info: Optional[dict] = None,
    ) -> RecordingLifecycleStatus:
        """
        指定された録音ファイルのライフサイクル状態（NORMAL / RECOVERED / UNKNOWN）を判定する。

        【判定規約】
        - NORMAL:
          .meta ファイルが存在しない（MeSA の stop_recording() による正常停止完了）。
        - RECOVERED:
          .meta が存在し、有効な recovered=True フラグおよび開始セッション証明を保持。
          かつ、ファイル名・WAV MESA チャンク・KeyID・HMAC 署名と完全一致する状態。
        - UNKNOWN (フェイルセーフ):
          .meta が存在するが、破損、空、recovered 欠落・False・不正型、読み込みエラー、
          または UID・環境・KeyID・HMAC 不整合等で正常終了・復旧のいずれとも確定できない状態。
        """
        if not filepath or not isinstance(filepath, str):
            return RecordingLifecycleStatus.NORMAL
        if not os.path.exists(filepath) or not filepath.lower().endswith(".wav"):
            return RecordingLifecycleStatus.NORMAL

        meta_path = os.path.splitext(filepath)[0] + ".meta"
        if not os.path.exists(meta_path):
            # 正常確定録音は stop_recording 時に .meta が削除される仕様に基づく
            return RecordingLifecycleStatus.NORMAL

        # .meta が存在する場合の検査 (フェイルセーフ: 不明確な場合はすべて UNKNOWN)
        try:
            if os.path.getsize(meta_path) == 0:
                return RecordingLifecycleStatus.UNKNOWN
            with open(meta_path, "r", encoding="utf-8") as mf:
                data = json.load(mf)
        except Exception:
            # 読み込み権限エラー、I/Oエラー、JSONパースエラー、空ファイル等
            return RecordingLifecycleStatus.UNKNOWN

        if not isinstance(data, dict):
            return RecordingLifecycleStatus.UNKNOWN

        # recovered キーの厳格な真偽値検査 (recovered=True のみが有効な復旧記録)
        recovered_val = data.get("recovered")
        if recovered_val is not True:
            # recovered が欠落、False、文字列 "True" 等の場合は UNKNOWN
            return RecordingLifecycleStatus.UNKNOWN

        # 必須セッションフィールドの検査
        unique_id = data.get("unique_id")
        meta_env = data.get("env")
        start_iso = data.get("start_time")
        meta_key_id = data.get("key_id")
        sig_hex = data.get("sig")

        if not (unique_id and meta_env and start_iso and meta_key_id and sig_hex):
            return RecordingLifecycleStatus.UNKNOWN

        # 1. ファイル名との整合性検査 (UID および 環境タグ)
        basename = os.path.basename(filepath)
        m = STANDARD_WAV_PATTERN.match(basename)
        if m:
            file_env = m.group(13)
            file_uid = m.group(14)
            if str(unique_id).lower() != str(file_uid).lower():
                return RecordingLifecycleStatus.UNKNOWN
            expected_env_tag = "PROD" if meta_env in ("PRODUCTION", "PROD") else "TEST"
            if file_env and file_env.upper() != expected_env_tag:
                return RecordingLifecycleStatus.UNKNOWN

        # 2. WAV MESA チャンクとの環境情報整合性検査
        origin_env = cls.get_wav_origin_env_from_file(filepath)
        if origin_env:
            expected_origin = "PROD" if meta_env in ("PRODUCTION", "PROD") else "TEST"
            if origin_env != expected_origin:
                return RecordingLifecycleStatus.UNKNOWN

        # 3. WAV MESA チャンクとの KeyID 整合性検査
        try:
            with open(filepath, "rb") as wf:
                wf.seek(-120, os.SEEK_END)
                tail = wf.read(120)
            if len(tail) == 120 and tail[0:4] == b"mesa" and tail[8:12] == b"MESA":
                mesa_kid = tail[16:24]
                raw_mkid = meta_key_id
                mkid_bytes = (
                    bytes.fromhex(raw_mkid)
                    if (isinstance(raw_mkid, str) and len(raw_mkid) == 16)
                    else (raw_mkid.encode("utf-8") if isinstance(raw_mkid, str) else raw_mkid)
                )
                mkid_8 = mkid_bytes[:8].ljust(8, b"\x00")
                if mesa_kid != mkid_8:
                    return RecordingLifecycleStatus.UNKNOWN
        except Exception:
            pass

        # 4. HMAC 署名検証 (鍵情報が与えられている場合)
        if key_info and isinstance(key_info, dict):
            raw_active_kid = key_info.get("key_id")
            if raw_active_kid:
                active_kid_str = (
                    raw_active_kid.hex() if isinstance(raw_active_kid, bytes) else str(raw_active_kid)
                )
                if meta_key_id != active_kid_str:
                    return RecordingLifecycleStatus.UNKNOWN

            raw_key = key_info.get("hmac_key")
            if raw_key:
                try:
                    sig_payload = f"MESA_REC_SESSION:{meta_env}:{unique_id}:{start_iso}:{meta_key_id}".encode("utf-8")
                    hmac_key_bytes = (
                        bytes.fromhex(raw_key)
                        if (isinstance(raw_key, str) and len(raw_key) == 64)
                        else (raw_key.encode("utf-8") if isinstance(raw_key, str) else raw_key)
                    )
                    expected_sig = hmac.new(hmac_key_bytes, sig_payload, hashlib.sha256).hexdigest()
                    if not hmac.compare_digest(str(sig_hex), expected_sig):
                        return RecordingLifecycleStatus.UNKNOWN
                except Exception:
                    return RecordingLifecycleStatus.UNKNOWN

        return RecordingLifecycleStatus.RECOVERED

    @classmethod
    def get_recovered_audio_info(cls, filepath: str, key_info: Optional[dict] = None) -> Optional[dict]:
        """
        復旧音声ファイル (.meta を伴う) のセッション情報を厳格に検証し、
        録音開始時の出自環境 ('PROD' または 'TEST') およびメタ情報を返却する。
        検証失敗、環境不明、またはHMAC不一致の場合は None を返す。
        """
        if not filepath or not os.path.exists(filepath):
            return None
        meta_path = os.path.splitext(filepath)[0] + ".meta"
        if not os.path.exists(meta_path) or os.path.getsize(meta_path) == 0:
            return None

        try:
            with open(meta_path, "r", encoding="utf-8") as mf:
                data = json.load(mf)
        except Exception:
            return None

        if not isinstance(data, dict):
            return None

        if data.get("recovered") is not True:
            return None

        unique_id = data.get("unique_id")
        meta_env = data.get("env")
        start_iso = data.get("start_time")
        meta_key_id = data.get("key_id")
        sig_hex = data.get("sig")

        if not (unique_id and meta_env and start_iso and meta_key_id and sig_hex):
            return None

        # UIDとファイル名の対応関係の検証
        basename = os.path.basename(filepath)
        if str(unique_id).lower() not in basename.lower():
            return None

        # HMAC署名検証 (key_info が与えられている場合)
        if key_info and isinstance(key_info, dict):
            raw_active_kid = key_info.get("key_id")
            if raw_active_kid:
                active_kid_str = (
                    raw_active_kid.hex() if isinstance(raw_active_kid, bytes) else str(raw_active_kid)
                )
                if meta_key_id != active_kid_str:
                    return None

            raw_key = key_info.get("hmac_key")
            if raw_key:
                try:
                    sig_payload = f"MESA_REC_SESSION:{meta_env}:{unique_id}:{start_iso}:{meta_key_id}".encode("utf-8")
                    hmac_key_bytes = (
                        bytes.fromhex(raw_key)
                        if (isinstance(raw_key, str) and len(raw_key) == 64)
                        else (raw_key.encode("utf-8") if isinstance(raw_key, str) else raw_key)
                    )
                    expected_sig = hmac.new(hmac_key_bytes, sig_payload, hashlib.sha256).hexdigest()
                    if not hmac.compare_digest(str(sig_hex), expected_sig):
                        return None
                except Exception:
                    return None

        norm_env = "PROD" if str(meta_env).upper() in ("PRODUCTION", "PROD") else ("TEST" if str(meta_env).upper() == "TEST" else "UNKNOWN")
        return {
            "status": f"RECOVERED_{norm_env}",
            "env": norm_env,
            "unique_id": unique_id,
            "start_time": start_iso,
            "key_id": meta_key_id,
            "meta_data": data,
        }

    @classmethod
    def get_verified_mesa_chunk_info(cls, filepath: str, key_info: Optional[dict] = None) -> Optional[dict]:
        """
        WAVファイルの末尾120バイトのMESAチャンクを高速に検証し、
        暗号署名が真正である場合にバージョン、録音状態(RecordingStatus)、環境('PROD'/'TEST')を返す。
        MESAチャンクなし、破損、未署名、KeyID不一致、またはHMAC不一致の場合は None を返す。
        """
        if not filepath or not os.path.exists(filepath):
            return None
        try:
            file_size = os.path.getsize(filepath)
            if file_size < 120:
                return None
            with open(filepath, "rb") as f:
                f.seek(-120, os.SEEK_END)
                tail = f.read(120)

            if len(tail) != 120 or tail[0:4] != b"mesa" or tail[8:12] != b"MESA":
                return None

            chunk_size = struct.unpack("<I", tail[4:8])[0]
            if chunk_size != 112:
                return None

            payload = tail[8:120]
            header_80 = payload[0:80]
            sig_32 = payload[80:112]

            version = struct.unpack("<H", header_80[4:6])[0]

            # HMAC署名検証 (鍵が提供されている場合)
            if key_info and isinstance(key_info, dict):
                raw_key = key_info.get("hmac_key")
                raw_kid = key_info.get("key_id")
                if raw_key and raw_kid:
                    hmac_key_bytes = (
                        bytes.fromhex(raw_key)
                        if (isinstance(raw_key, str) and len(raw_key) == 64)
                        else (raw_key.encode("utf-8") if isinstance(raw_key, str) else raw_key)
                    )
                    expected_kid_bytes = (
                        bytes.fromhex(raw_kid)
                        if (isinstance(raw_kid, str) and len(raw_kid) == 16)
                        else (raw_kid.encode("utf-8")[:8] if isinstance(raw_kid, str) else raw_kid[:8])
                    )
                    expected_kid_8 = expected_kid_bytes.ljust(8, b"\x00")[:8]

                    # MESAチャンク内の KeyID (offset 8-16 in header_80)
                    mesa_kid_8 = header_80[8:16]
                    if mesa_kid_8 != expected_kid_8:
                        return None

                    expected_sig = hmac.new(hmac_key_bytes, header_80, hashlib.sha256).digest()
                    if not hmac.compare_digest(sig_32, expected_sig):
                        return None

            if version == 2:
                env_val = header_80[6]
                origin_env = "PROD" if env_val == 1 else ("TEST" if env_val == 2 else "UNKNOWN")
                raw_status = header_80[7]
                try:
                    rec_status = RecordingStatus(raw_status)
                except ValueError:
                    rec_status = RecordingStatus.UNKNOWN
                return {
                    "version": 2,
                    "env": origin_env,
                    "recording_status": rec_status,
                    "verified": True,
                }
            elif version == 1:
                env_val = struct.unpack("<H", header_80[6:8])[0]
                origin_env = "PROD" if env_val == 1 else ("TEST" if env_val == 2 else "UNKNOWN")
                return {
                    "version": 1,
                    "env": origin_env,
                    "recording_status": RecordingStatus.UNKNOWN,
                    "verified": True,
                }
            else:
                return None
        except Exception:
            return None

    @classmethod
    def is_crash_recovered_file(cls, filepath: str, key_info: Optional[dict] = None) -> bool:
        """
        ライフサイクル要確認判定メソッド。
        RECOVERED（確定復旧音声）または UNKNOWN（破損・不整合等による状態未確定音声）
        の場合は True（要確認）を返す。
        NORMAL（正常終了録音・.metaなし）の場合のみ False を返す。
        """
        st = cls.get_recording_lifecycle_status(filepath, key_info=key_info)
        return st in (RecordingLifecycleStatus.RECOVERED, RecordingLifecycleStatus.UNKNOWN)

    def cleanup_disposable_temp_files_on_startup(self) -> int:
        """
        起動時に前回の送信処理やマイクテスト等で残った使い捨て中間ファイルのみをクリーンアップ。
        ※ 録音WAV（正常確定WAVおよび録音途中の一時WAV temp_recording_*.wav）は絶対に削除しない。
        """
        cleaned = 0
        temp_dir = str(get_app_temp_dir())
        if os.path.exists(temp_dir):
            try:
                for f in os.listdir(temp_dir):
                    p = os.path.join(temp_dir, f)
                    if (f.startswith("temp_opus_") and f.endswith(".ogg")) or \
                       (f.startswith("conv_audio_") and f.endswith(".wav")) or \
                       (f.startswith("test_temp_") and f.endswith(".wav")) or \
                       (f.startswith("test_mic_") and f.endswith(".wav")):
                        try:
                            os.remove(p)
                            if not os.path.exists(p):
                                cleaned += 1
                        except Exception:
                            pass
            except Exception:
                pass
        self.logger.info(f"起動時一時中間ファイルクリーンアップ: {cleaned}件")
        return cleaned

    def detect_remaining_prod_audio_on_startup(self) -> list[str]:
        """
        起動時に records ディレクトリに残っている未処理の PRODUCTION 録音音声（確定WAV・一時WAV）を検知。
        自動削除は一切行わず、リストを返却する。
        """
        try:
            remaining = self.get_remaining_prod_recordings()
            self.logger.info(f"起動時PROD音声確認: 残存録音={len(remaining)}件")
            if remaining:
                self.logger.warning(
                    f"[残存音声検知] 未処理の本番録音音声が {len(remaining)} 件残っています (自動削除は行われません)"
                )
            return remaining
        except Exception as e:
            self.logger.warning(f"起動時PROD音声確認失敗: {get_safe_error_summary(e)}")
            return []

    def purge_prod_audio_on_startup(self) -> int:
        """
        後方互換用メソッド。
        M-03仕様改定: 起動時の本番録音WAV自動削除は廃止されました。
        使い捨て中間ファイルのみをクリーンアップし、本番録音は一切削除しません。
        戻り値: 削除された録音件数（常に 0）
        """
        self.cleanup_disposable_temp_files_on_startup()
        return 0

    def _show_startup_prod_warning_modal(self, remaining_prod: list[str]):
        """起動時の未処理本番録音警告（共通ダイアログ）"""
        if _is_test_automation_mode():
            return
        ctk_messagebox.show_warning(
            "本番環境の残存音声検知",
            (
                f"本番環境での未処理の録音音声が {len(remaining_prod)} 件残っています。\n"
                "前回の終了時に処理されなかった可能性があります。\n\n"
                "個人情報保護のため、既存音声の一覧から確認し、必要な処理を行ってください。\n"
                "※ 音声は自動削除されません。"
            ),
            parent=self,
            header_text=f"本番環境の録音音声が {len(remaining_prod)} 件残っています",
            ok_text="確認（一覧へ戻る）",
        )

    def _activate_vault_keys(self, key_info: dict, status: VaultStatus):
        """新規・再発行・修復された鍵情報を内部状態および検証器に反映"""
        self.vault_status = status
        self.active_key_info = key_info
        self.active_key = key_info.get("hmac_key")
        self.active_key_id = key_info.get("key_id")
        self.validator = AudioProvenanceValidator(
            self.active_key,
            self.active_key_id,
            key_store=getattr(self, "dek_store", None),
        )
        self.logger.info(f"KeyringVaultManager 有効化完了: KeyID={self.active_key_id}, Status={self.vault_status.value}")

    def _check_and_notify_vault_state_on_startup(self):
        """起動時のVault状態に応じた確認・警告モーダルの表示（GUI構築完了後）"""
        if getattr(self, "_vault_startup_checked", False):
            return
        self._vault_startup_checked = True

        reason = getattr(self, "vault_pending_reason", KeyringPendingReason.NONE)
        if reason == KeyringPendingReason.NONE:
            return

        if _is_test_automation_mode():
            from unittest.mock import Mock
            if not isinstance(messagebox.askyesno, Mock) and not isinstance(messagebox.showerror, Mock):
                return

        config_dir = str(get_config_dir())
        if reason == KeyringPendingReason.FEATURE_UPGRADE_REQUIRED:
            confirmed = ctk_messagebox.ask_yes_no(
                title="音声保護機能の有効化",
                header_text="音声完全性保護（改ざん検知）機能の有効化",
                message=(
                    "MeSAの新機能である音声完全性保護（改ざん検知機能）を有効化します。\n"
                    "Windows資格情報マネージャーに安全な署名鍵を生成・保存します。\n\n"
                    "有効化して録音を可能にしますか？"
                ),
                yes_text="有効化する",
                no_text="後で",
                parent=self,
                icon_type="info",
            )
            if confirmed:
                create_status, created_key = self.vault_manager.create_new_vault_keys()
                if self.vault_manager.is_transmission_permitted(create_status) and created_key:
                    try:
                        self.vault_manager.set_feature_upgrade_confirmed(config_dir)
                        self.vault_pending_reason = KeyringPendingReason.NONE
                    except Exception as me:
                        self.vault_pending_reason = KeyringPendingReason.MARKER_SAVE_PENDING
                        self.logger.warning(f"KeyringVaultManager: マーカー保存失敗: {get_safe_error_summary(me)}")
                    self._activate_vault_keys(created_key, create_status)
                    self._update_record_button_state()
            else:
                self.logger.info("KeyringVaultManager: 起動時アップグレード確認をユーザーが保留")
        elif reason == KeyringPendingReason.KEY_LOST_REISSUE_REQUIRED:
            confirmed = ctk_messagebox.ask_yes_no(
                title="音声署名鍵の再発行確認",
                header_text="以前の音声署名鍵が見つかりません",
                message=(
                    "以前使用していた音声署名鍵が見つかりません。安全のため新規録音を停止しています。\n\n"
                    "新しい鍵を再発行して録音を再開できますが、過去の録音については旧鍵による真正性検証ができなくなります。\n\n"
                    "過去の録音データは削除せず、旧録音への再署名も行いません。\n\n"
                    "このリスクを理解したうえで、新しい音声署名鍵を再発行しますか？"
                ),
                yes_text="リスクを理解して再発行する",
                no_text="今回は再発行しない",
                parent=self,
                icon_type="warning",
                btn_primary_color=ui_theme.BTN_DANGER_BG,
                btn_primary_hover=ui_theme.BTN_DANGER_HOVER,
                btn_primary_border=ui_theme.BTN_DANGER_BORDER,
                btn_primary_text=ui_theme.BTN_DANGER_TEXT,
            )
            if confirmed:
                reissue_status, reissued_key = self.vault_manager.reissue_vault_keys(config_dir)
                if self.vault_manager.is_transmission_permitted(reissue_status) and reissued_key:
                    if not self.vault_manager.is_vault_marker_confirmed(config_dir):
                        self.vault_pending_reason = KeyringPendingReason.MARKER_SAVE_PENDING
                    else:
                        self.vault_pending_reason = KeyringPendingReason.NONE
                    self._activate_vault_keys(reissued_key, reissue_status)
                    self._update_record_button_state()
            else:
                self.logger.info("KeyringVaultManager: 起動時鍵再発行をユーザーが拒否")
        elif reason == KeyringPendingReason.MARKER_SAVE_PENDING:
            self._show_error_dialog(
                "初期化マーカー未保存",
                "音声署名鍵の初期化マーカーが app_settings.json に保存されていません。\n"
                "安全のため新規録音は一時停止されています。録音開始時に再保存を試行します。"
            )
        elif reason == KeyringPendingReason.UNSUPPORTED_SCHEMA:
            self._show_error_dialog(
                "未対応スキーマバージョン検知",
                "Windows資格情報マネージャー内に未対応バージョンの鍵が検知されました。\n"
                "新しいバージョンのMeSAで作成された鍵である可能性があります。\n"
                "誤上書きを防止するため安全停止しています。最新版MeSAをご利用ください。"
            )
        elif reason == KeyringPendingReason.VAULT_INCONSISTENT:
            self._show_error_dialog(
                "資格情報不整合検知",
                "音声署名鍵の主鍵と副鍵の内容が一致していません。\n"
                "改ざんまたは不整合の疑いがあるため、録音・送信を停止しています。"
            )
        elif reason == KeyringPendingReason.VAULT_CORRUPT:
            self._show_error_dialog(
                "資格情報破損検知",
                "資格情報マネージャー内の音声署名鍵が破損しています。\n"
                "安全のため録音・送信を停止しています（自動上書きは防止されています）。"
            )
        elif reason == KeyringPendingReason.CREDENTIAL_ACCESS_ERROR:
            self._show_error_dialog(
                "資格情報アクセス障害",
                "Windows資格情報マネージャーへのアクセス中にエラーが発生しました。\n"
                "OSのアクセス権限を確認するか、PCを再起動してください。"
            )

    def _handle_pending_vault_on_record_start(self) -> bool:
        """録音開始ボタン押下時の保留中Vault状態のオンデマンド解決"""
        reason = getattr(self, "vault_pending_reason", KeyringPendingReason.NONE)
        if reason == KeyringPendingReason.NONE:
            return True

        config_dir = str(get_config_dir())

        if reason == KeyringPendingReason.MARKER_SAVE_PENDING:
            try:
                self.vault_manager.set_feature_upgrade_confirmed(config_dir)
                self.vault_pending_reason = KeyringPendingReason.NONE
                self.logger.info("KeyringVaultManager: 録音開始時に初期化マーカー再保存成功")
                self._update_record_button_state()
                return True
            except Exception as me:
                self.logger.warning(f"KeyringVaultManager: マーカー保存再試行失敗: {get_safe_error_summary(me)}")
                self._show_error_dialog(
                    "初期化設定の保存エラー",
                    "音声署名鍵の初期化マーカーを app_settings.json に保存できませんでした。\n"
                    "ファイルのアクセス権限やディスク空き容量を確認してください。\n"
                    "安全のためマーカーが正常に保存されるまで新規録音は禁止されています。"
                )
                self.set_status("録音拒否: 初期化マーカー保存未完了", level="error")
                return False

        if reason == KeyringPendingReason.FEATURE_UPGRADE_REQUIRED:
            confirmed = ctk_messagebox.ask_yes_no(
                title="音声保護機能の有効化",
                header_text="音声完全性保護（改ざん検知）機能の有効化",
                message=(
                    "MeSAの新機能である音声完全性保護（改ざん検知機能）を有効化します。\n"
                    "Windows資格情報マネージャーに安全な署名鍵を生成・保存します。\n\n"
                    "有効化して録音を開始しますか？"
                ),
                yes_text="有効化する",
                no_text="キャンセル",
                parent=self,
                icon_type="info",
            )
            if confirmed:
                create_status, created_key = self.vault_manager.create_new_vault_keys()
                if self.vault_manager.is_transmission_permitted(create_status) and created_key:
                    try:
                        self.vault_manager.set_feature_upgrade_confirmed(config_dir)
                        self.vault_pending_reason = KeyringPendingReason.NONE
                    except Exception as me:
                        self.vault_pending_reason = KeyringPendingReason.MARKER_SAVE_PENDING
                        self.logger.warning(f"KeyringVaultManager: マーカー保存失敗: {get_safe_error_summary(me)}")
                    self._activate_vault_keys(created_key, create_status)
                    self._update_record_button_state()
                    if self.vault_pending_reason == KeyringPendingReason.MARKER_SAVE_PENDING:
                        self._show_error_dialog("初期化設定保存エラー", "鍵は生成されましたがマーカーの保存に失敗したため録音を開始できません。")
                        return False
                    return True
                else:
                    self._show_error_dialog("鍵生成エラー", "資格情報マネージャーへの鍵保存に失敗しました。")
                    return False
            else:
                self.set_status("録音中止: 音声保護機能の有効化がキャンセルされました", level="warning")
                return False

        if reason == KeyringPendingReason.KEY_LOST_REISSUE_REQUIRED:
            confirmed = ctk_messagebox.ask_yes_no(
                title="音声署名鍵の再発行確認",
                header_text="以前の音声署名鍵が見つかりません",
                message=(
                    "以前使用していた音声署名鍵が見つかりません。安全のため新規録音を停止しています。\n\n"
                    "新しい鍵を再発行して録音を再開できますが、過去の録音については旧鍵による真正性検証ができなくなります。\n\n"
                    "過去の録音データは削除せず、旧録音への再署名も行いません。\n\n"
                    "このリスクを理解したうえで、新しい音声署名鍵を再発行しますか？"
                ),
                yes_text="リスクを理解して再発行する",
                no_text="今回は再発行しない",
                parent=self,
                icon_type="warning",
                btn_primary_color=ui_theme.BTN_DANGER_BG,
                btn_primary_hover=ui_theme.BTN_DANGER_HOVER,
                btn_primary_border=ui_theme.BTN_DANGER_BORDER,
                btn_primary_text=ui_theme.BTN_DANGER_TEXT,
            )
            if confirmed:
                reissue_status, reissued_key = self.vault_manager.reissue_vault_keys(config_dir)
                if self.vault_manager.is_transmission_permitted(reissue_status) and reissued_key:
                    if not self.vault_manager.is_vault_marker_confirmed(config_dir):
                        self.vault_pending_reason = KeyringPendingReason.MARKER_SAVE_PENDING
                        self._show_error_dialog("初期化設定保存エラー", "鍵は再発行されましたがマーカーの保存に失敗したため録音を開始できません。")
                        return False
                    self.vault_pending_reason = KeyringPendingReason.NONE
                    self._activate_vault_keys(reissued_key, reissue_status)
                    self._update_record_button_state()
                    return True
                else:
                    self._show_error_dialog("鍵再発行エラー", "資格情報マネージャーへの鍵再発行に失敗しました。")
                    return False
            else:
                self.set_status("録音中止: 鍵再発行がキャンセルされました", level="warning")
                return False

        if reason == KeyringPendingReason.UNSUPPORTED_SCHEMA:
            self._show_error_dialog(
                "未対応スキーマバージョン検知",
                "Windows資格情報マネージャー内に未対応バージョンの鍵が検知されました。\n"
                "最新バージョンのMeSAをご利用ください。"
            )
            self.set_status("録音不可: 未対応スキーマバージョン", level="error")
            return False

        if reason == KeyringPendingReason.VAULT_INCONSISTENT:
            self._show_error_dialog(
                "資格情報不整合検知",
                "主鍵と副鍵の内容が一致していません。改ざんまたは不整合の疑いがあります。"
            )
            self.set_status("録音不可: 資格情報不整合", level="error")
            return False

        if reason == KeyringPendingReason.VAULT_CORRUPT:
            self._show_error_dialog(
                "資格情報破損検知",
                "資格情報マネージャー内の音声署名鍵が破損しています。自動上書きは防止されています。"
            )
            self.set_status("録音不可: 資格情報破損", level="error")
            return False

        if reason == KeyringPendingReason.CREDENTIAL_ACCESS_ERROR:
            self._show_error_dialog(
                "資格情報アクセス障害",
                "Windows資格情報マネージャーへのアクセス障害が発生しています。"
            )
            self.set_status("録音不可: 資格情報アクセス障害", level="error")
            return False

        return False

    def _check_and_notify_app_settings_anomaly_on_startup(self, force: bool = False):
        """起動時の app_settings.json 異常（CORRUPT / IO_ERROR）検知と利用者警告"""
        if getattr(self, "_app_settings_anomaly_warned", False) and not force:
            return
        if not self.config_manager:
            return

        status = self.config_manager.get_app_settings_status()
        if status not in (AppSettingsStatus.CORRUPT, AppSettingsStatus.IO_ERROR):
            return

        self._app_settings_anomaly_warned = True

        # HMACキーの状態を確認
        hmac_ok = (
            getattr(self, "vault_manager", None) is not None
            and self.vault_manager.is_transmission_permitted(getattr(self, "vault_status", None))
            and getattr(self, "active_key", None) is not None
        )

        details = self.config_manager.get_app_settings_details()
        if status == AppSettingsStatus.CORRUPT:
            bak_path = details.get("backup_path")
            bak_name = os.path.basename(bak_path) if bak_path else ""
            bak_info = f"\n退避ファイル: {bak_name}" if bak_name else ""
            hmac_note = (
                "\n\n※ HMACキーは正常に保持されているため、通常の録音およびAI送信は利用可能です（設定変更の保存のみ制限されます）。"
                if hmac_ok else
                "\n\n※ HMACキーが確認できないため、安全のため新規録音およびAI送信も停止しています。"
            )
            title = "設定ファイル破損検知"
            header = "設定ファイル (app_settings.json) の破損が検知されました"
            message = (
                "アプリケーション設定ファイル (app_settings.json) の破損が検知されました。\n"
                "元ファイルは削除・移動されずそのまま維持されています。"
                f"{bak_info}\n\n"
                "重要設定およびセキュリティ情報の保護のため、通常の設定保存を停止しています。"
                f"{hmac_note}"
            )
            status_text = "⚠️ 設定ファイル破損検知: app_settings.json を退避しました (設定保存制限中)"
        else:  # IO_ERROR
            hmac_note = (
                "\n\n※ HMACキーは正常に保持されているため、通常の録音およびAI送信は利用可能です（設定変更の保存のみ制限されます）。"
                if hmac_ok else
                "\n\n※ HMACキーが確認できないため、安全のため新規録音およびAI送信も停止しています。"
            )
            title = "設定ファイルアクセスエラー"
            header = "設定ファイル (app_settings.json) の読み込みに失敗しました"
            message = (
                "アプリケーション設定ファイル (app_settings.json) の読み込み時にアクセスエラーが発生しました。\n"
                "権限不足、ファイル使用中、またはI/O障害等の可能性があります。\n\n"
                "※ 破損と断定できないため、退避コピーは作成していません。\n"
                "安全のため、通常の設定保存を停止しています。"
                f"{hmac_note}"
            )
            status_text = "⚠️ 設定ファイルアクセスエラー: app_settings.json 読込失敗 (設定保存制限中)"

        self.set_status(status_text, level="error")

        if not force and _is_test_automation_mode():
            return

        ctk_messagebox.show_warning(
            title,
            message,
            parent=self,
            header_text=header,
            ok_text="確認",
        )

    def ensure_terms_consent_on_startup(self, force: bool = False) -> bool:
        """
        起動時の利用規約同意状態を確認し、未同意・旧版数の場合は同意ダイアログを表示する (OB-UI-02)。
        設定ファイル破損・保存失敗・同意拒否時は False を返し、通常利用を許可しない (Fail-Closed)。
        """
        if not force and _is_test_automation_mode():
            return True

        try:
            msg_parent = self if self.winfo_viewable() else None
        except Exception:
            msg_parent = None

        if not self.config_manager:
            self.logger.error(
                "[監査ログ] 設定管理の初期化失敗により利用規約の同意状態を確認できないため起動を中止しました"
            )
            ctk_messagebox.show_error(
                "設定初期化エラー",
                "設定ファイルの初期化に失敗したため、利用規約の同意状態を確認できません。\n"
                "安全のためアプリケーションを終了します。",
                parent=msg_parent,
            )
            return False

        consent_ok, reason, consent_record = self.config_manager.get_terms_consent_state(
            CURRENT_TERMS_VERSION
        )
        if consent_ok:
            rec = consent_record if isinstance(consent_record, dict) else {}
            self.logger.info(
                f"利用規約同意確認済み: 版数={rec.get('version')}, 同意日時={rec.get('accepted_at')}"
            )
            return True

        if reason in (f"settings_{AppSettingsStatus.CORRUPT}", f"settings_{AppSettingsStatus.IO_ERROR}"):
            self.logger.error(
                f"[監査ログ] 利用規約同意確認失敗 ({reason}): 設定ファイル異常のため通常利用を開始せず終了します"
            )
            details = self.config_manager.get_app_settings_details()
            bak_path = details.get("backup_path") if isinstance(details, dict) else None
            bak_note = f"\n退避ファイル: {os.path.basename(bak_path)}" if bak_path else ""
            if reason == f"settings_{AppSettingsStatus.CORRUPT}":
                msg = (
                    "アプリケーション設定ファイル (app_settings.json) が破損しているため、"
                    "利用規約の同意状態を確認・保存できません。\n"
                    f"安全のため、通常利用を開始せずに終了します。{bak_note}\n\n"
                    "破損した設定ファイルをご確認のうえ、修復または別場所へ移動してから再起動してください。"
                )
            else:
                msg = (
                    "アプリケーション設定ファイル (app_settings.json) を読み込めないため、"
                    "利用規約の同意状態を確認・保存できません。\n"
                    "アクセス権限や他アプリによるロックをご確認のうえ、再起動してください。\n"
                    "安全のため、通常利用を開始せずに終了します。"
                )
            ctk_messagebox.show_error(
                "利用規約同意の確認エラー",
                msg,
                parent=msg_parent,
            )
            return False

        dlg = TermsConsentDialog(
            parent=self,
            reason=reason,
            existing_consent=consent_record,
            view_only=False,
        )
        self.wait_window(dlg)

        if not getattr(dlg, "accepted", False):
            self.logger.info(
                f"[監査ログ] 利用規約未同意により起動を終了: 必須版数={CURRENT_TERMS_VERSION}, 状態={reason}"
            )
            return False

        try:
            saved = self.config_manager.save_terms_consent(version=CURRENT_TERMS_VERSION)
        except Exception as e:
            self.logger.error(
                f"[監査ログ] 利用規約同意記録の保存失敗により起動を中止: 必須版数={CURRENT_TERMS_VERSION}, "
                f"理由={get_safe_error_summary(e)}"
            )
            ctk_messagebox.show_error(
                "同意記録の保存エラー",
                "利用規約への同意記録を保存できなかったため、通常利用を開始できません。\n\n"
                f"詳細: {get_safe_error_summary(e)}\n"
                "設定フォルダのアクセス権限等をご確認のうえ、再度起動してください。",
                parent=msg_parent,
            )
            return False

        self.logger.info(
            f"[監査ログ] 利用規約への同意完了: 版数={saved.get('version')}, 同意日時={saved.get('accepted_at')}"
        )
        return True

    def _on_open_terms_dialog(self):
        """メイン画面から現在の利用規約・重要事項および同意状態をいつでも再確認する"""
        consent_record = None
        if self.config_manager:
            try:
                _, _, rec = self.config_manager.get_terms_consent_state(CURRENT_TERMS_VERSION)
                if isinstance(rec, dict):
                    consent_record = rec
            except Exception:
                pass
        dlg = TermsConsentDialog(
            parent=self,
            existing_consent=consent_record,
            view_only=True,
        )
        self.wait_window(dlg)

    def get_remaining_prod_recordings(self) -> list[str]:
        """現在 records ディレクトリに残っている現行PROD内部録音ファイルのリストを返す"""
        if not os.path.exists(self.records_dir):
            return []
        try:
            return [
                os.path.join(self.records_dir, f)
                for f in os.listdir(self.records_dir)
                if self.is_prod_internal_file(os.path.join(self.records_dir, f), records_dir=self.records_dir)
            ]
        except Exception as e:
            self.logger.warning(f"Failed to scan remaining prod recordings: {get_safe_error_summary(e)}")
            raise

    # ------------------------------------------------------------------
    # プロファイル解決ヘルパー (実設定 profiles.json の自動解決)
    # ------------------------------------------------------------------
    def get_active_profile(self) -> Optional[Profile]:
        """
        ConfigManager から現在アクティブな接続プロファイル (is_active == True) を1件解決。
        アプリケーション全体でアクティブなプロファイルは最大1件。
        未設定（アクティブ0件）の場合は None を返却。
        """
        if self.config_manager:
            try:
                profiles = self.config_manager.load_profiles()
                for p in profiles:
                    if p.get("is_active"):
                        return Profile(**p)
            except Exception as e:
                self.logger.warning(f"Active profile resolution error: {get_safe_error_summary(e)}")
        return None

    def _get_active_profile_for_env(self, env: str) -> Optional[Profile]:
        """
        後方互換用: アクティブプロファイルを返却。
        アクティブプロファイルの環境が指定環境と合致する場合はそれを優先。
        合致しない場合（テストでの環境差し替え等）は指定環境のプロファイルを探索。
        """
        active = self.get_active_profile()
        if active and active.environment == env:
            return active
        if self.config_manager:
            try:
                for p in self.config_manager.load_profiles():
                    if p.get("environment") == env:
                        return Profile(**p)
            except Exception:
                pass
        return active

    # ------------------------------------------------------------------
    # UI 作成
    # ------------------------------------------------------------------
    def _create_widgets(self):
        self.grid_rowconfigure(0, weight=0)
        self.grid_rowconfigure(1, weight=1)
        self.grid_rowconfigure(2, weight=0)
        self.grid_columnconfigure(0, weight=1)

        # 1. 上部アクティブプロファイルバナー (高さ70px)
        self.header_frame = ctk.CTkFrame(self, corner_radius=6, height=70)
        self.header_frame.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 6))
        self.header_frame.pack_propagate(False)

        # 内部コンテナ (垂直センタリング)
        self.header_content = ctk.CTkFrame(self.header_frame, fg_color="transparent")
        self.header_content.pack(expand=True, fill="both", padx=8, pady=4)

        # 1行目コンテナ (水平センタリング)
        self.header_line1_frame = ctk.CTkFrame(self.header_content, fg_color="transparent")
        self.header_line1_frame.pack(side="top", anchor="center", pady=(2, 2))

        # 1行目: 基本情報ラベル (+2pt: 12pt -> 14pt)
        self.lbl_header_info = ctk.CTkLabel(
            self.header_line1_frame,
            text="",
            font=app_font(size=14, weight="bold"),
        )
        self.lbl_header_info.pack(side="left", padx=(0, 0))

        # 1行目: 状態プレフィックス (+2pt: 12pt -> 14pt)
        self.lbl_status_prefix = ctk.CTkLabel(
            self.header_line1_frame,
            text=" ｜ 状態: ",
            font=app_font(size=14, weight="bold"),
        )
        self.lbl_status_prefix.pack(side="left", padx=(0, 0))

        # 1行目: 14px ベクター円ステータスインジケーター (余白2pxで枠線・欠け防止)
        # キャンバスは 18x18px、内側に (2, 2, 16, 16) の 14px 真円を描画
        self.status_canvas = tk.Canvas(
            self.header_line1_frame,
            width=18,
            height=18,
            highlightthickness=0,
            bd=0,
        )
        self.status_canvas.pack(side="left", padx=(2, 6))

        # 1行目: 状態文字列ラベル (+2pt: 12pt -> 14pt)
        self.lbl_status_text = ctk.CTkLabel(
            self.header_line1_frame,
            text="",
            font=app_font(size=14, weight="bold"),
            text_color=ui_theme.resolve_color(ui_theme.TEXT_PRIMARY),
        )
        self.lbl_status_text.pack(side="left", padx=(0, 0))

        # 2行目: 補足説明ラベル (+2pt: 11pt -> 13pt)
        self.header_sub_label = ctk.CTkLabel(
            self.header_content,
            text="",
            font=app_font(size=13),
            justify="center",
            anchor="center",
        )
        self.header_sub_label.pack(side="top", anchor="center", pady=(0, 2))

        # テスト後方互換用ラベル (cget("text") に対応)
        self.header_label = ctk.CTkLabel(self.header_frame, text="")

        # 2. 3ペインメインエリア
        self.content_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.content_frame.grid(row=1, column=0, sticky="nsew", padx=12, pady=4)
        self.content_frame.grid_rowconfigure(0, weight=1)

        self.content_frame.grid_columnconfigure(0, weight=1, minsize=240)
        self.content_frame.grid_columnconfigure(1, weight=2, minsize=380)
        self.content_frame.grid_columnconfigure(2, weight=3, minsize=460)

        self._create_left_pane()
        self._create_center_pane()
        self._create_right_pane()

        # 3. 下部ステータスバー
        self.footer_frame = ctk.CTkFrame(self, corner_radius=0, height=26, fg_color=ui_theme.BG_HOVER_NEUTRAL)
        self.footer_frame.grid(row=2, column=0, sticky="ew", padx=0, pady=0)
        self.footer_frame.grid_columnconfigure(0, weight=1)

        self.status_label = ctk.CTkLabel(
            self.footer_frame,
            text="準備完了 | プロファイル: TEST - AI Studio | エンコーダ: libopusenc (16kHz / 32kbps)",
            font=app_font(size=11),
            text_color=ui_theme.resolve_color(ui_theme.TEXT_STATUS_NORMAL),
            anchor="w",
        )
        self.status_label.grid(row=0, column=0, padx=12, pady=2, sticky="w")

        # 属性保持による色の固着（赤文字残留など）を防ぐための安全ラッパー
        orig_configure = self.status_label.configure
        def _safe_status_configure(**kwargs):
            if "text" in kwargs and "text_color" not in kwargs:
                kwargs["text_color"] = ui_theme.resolve_color(ui_theme.TEXT_STATUS_NORMAL)
            return orig_configure(**kwargs)
        self.status_label.configure = _safe_status_configure

    def set_status(
        self,
        text: str,
        level: str = "normal",
        text_color: Optional[str] = None
    ) -> None:
        """下部フッターのステータス表示を更新し、文字色を適切に制御する。

        level:
            'normal' / 'info'   : 通常色
            'error' / 'danger'  : エラー色
            'warning' / 'warn'  : 警告色
            'success'           : 成功色
        """
        color_token_map = {
            "normal": ui_theme.TEXT_STATUS_NORMAL,
            "info": ui_theme.TEXT_STATUS_NORMAL,
            "error": ui_theme.TEXT_STATUS_ERROR,
            "danger": ui_theme.TEXT_STATUS_ERROR,
            "warning": ui_theme.TEXT_STATUS_WARNING,
            "warn": ui_theme.TEXT_STATUS_WARNING,
            "success": ui_theme.TEXT_STATUS_SUCCESS,
        }
        self._last_status_level = level
        self._last_status_custom_color = text_color
        color = (
            ui_theme.resolve_color(text_color)
            if text_color
            else ui_theme.resolve_color(color_token_map.get(level, ui_theme.TEXT_STATUS_NORMAL))
        )
        try:
            self.status_label.configure(text=text, text_color=color)
        except Exception:
            pass

    def _create_left_pane(self):
        left = ctk.CTkFrame(self.content_frame, fg_color="transparent")
        left.grid(row=0, column=0, sticky="nsew", padx=6, pady=0)
        left.grid_columnconfigure(0, weight=1)

        rec_header_row = ctk.CTkFrame(left, fg_color="transparent")
        rec_header_row.grid(row=0, column=0, padx=2, pady=(0, 6), sticky="ew")
        rec_header_row.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            rec_header_row,
            text="【録音コントロール】",
            font=app_font(size=13, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self.btn_open_minigui = ctk.CTkButton(
            rec_header_row,
            text="ミニ表示",
            width=68,
            height=24,
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_SUBTITLE,
            border_color=ui_theme.BORDER_INPUT,
            border_width=1,
            corner_radius=4,
            font=app_font(size=11, weight="bold"),
            command=self._enter_mini_gui,
        )
        self.btn_open_minigui.grid(row=0, column=1, sticky="e")

        self.btn_start_record = ctk.CTkButton(
            left,
            text="● 録音開始",
            height=46,
            fg_color=ui_theme.resolve_color(ui_theme.REC_BTN_READY_BG),
            hover_color=ui_theme.resolve_color(ui_theme.REC_BTN_READY_HOVER),
            text_color=ui_theme.resolve_color(ui_theme.REC_BTN_READY_TEXT),
            border_color=ui_theme.resolve_color(ui_theme.REC_BTN_READY_BORDER),
            border_width=2,
            corner_radius=4,
            font=app_font(size=14, weight="bold"),
            command=self._on_record_start,
        )
        self.btn_start_record.grid(row=1, column=0, padx=0, pady=4, sticky="ew")

        self.btn_stop_record = ctk.CTkButton(
            left,
            text="■ 録音終了",
            height=46,
            fg_color=ui_theme.BTN_DISABLED_BG,
            hover_color=ui_theme.BTN_DISABLED_HOVER,
            text_color=ui_theme.BTN_DISABLED_TEXT,
            border_color=ui_theme.BTN_DISABLED_BORDER,
            border_width=ui_theme.BTN_DISABLED_BORDER_WIDTH,
            corner_radius=4,
            font=app_font(size=14, weight="bold"),
            command=self._on_record_stop,
            state="disabled",
        )
        self.btn_stop_record.grid(row=2, column=0, padx=0, pady=4, sticky="ew")

        self.lbl_timer = ctk.CTkLabel(
            left,
            text="00:00",
            font=app_font(size=24, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
        )
        self.lbl_timer.grid(row=3, column=0, padx=0, pady=(10, 4))

        self.volume_bar = ctk.CTkProgressBar(
            left,
            height=10,
            corner_radius=5,
            fg_color=ui_theme.BG_HEADER_INFO_CHIP,
            progress_color=ui_theme.VOL_IDLE,
            border_color=ui_theme.BORDER_SLATE,
            border_width=1,
        )
        self.volume_bar.grid(row=4, column=0, padx=2, pady=4, sticky="ew")
        self.volume_bar.set(0.0)

        self.lbl_volume_warning = ctk.CTkLabel(
            left,
            text="",
            height=36,
            wraplength=226,
            justify="center",
            font=app_font(size=12, weight="bold"),
            text_color=ui_theme.TEXT_ERROR,
        )
        self.lbl_volume_warning.grid(row=5, column=0, padx=0, pady=0)

        # マイク情報表示枠 (音量バーの下、【各種設定】の上: 2行表示)
        self.mic_indicator_frame = ctk.CTkFrame(left, fg_color="transparent")
        self.mic_indicator_frame.grid(row=6, column=0, padx=2, pady=(2, 4), sticky="ew")

        # 1行目: 14pxベクター円 ● ＋ マイク名
        line1_frame = ctk.CTkFrame(self.mic_indicator_frame, fg_color="transparent")
        line1_frame.pack(fill="x", anchor="w")

        self.main_mic_canvas = tk.Canvas(
            line1_frame,
            width=18,
            height=18,
            highlightthickness=0,
            bd=0,
            bg=ui_theme.resolve_color(ui_theme.BG_WINDOW),
        )
        self.main_mic_canvas.pack(side="left", padx=(0, 4))

        self.lbl_main_mic_name = ctk.CTkLabel(
            line1_frame,
            text="",
            font=app_font(size=12, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
            justify="left",
        )
        self.lbl_main_mic_name.pack(side="left", fill="x", expand=True)

        # 2行目: Host API (インデント表示)
        self.lbl_main_mic_api = ctk.CTkLabel(
            self.mic_indicator_frame,
            text="",
            font=app_font(size=11),
            text_color=ui_theme.TEXT_SECONDARY,
            anchor="w",
            justify="left",
        )
        self.lbl_main_mic_api.pack(fill="x", padx=(22, 0), anchor="w")

        ctk.CTkLabel(
            left,
            text="【各種設定】",
            font=app_font(size=13, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=7, column=0, padx=2, pady=(6, 4), sticky="w")

        settings = [
            ("🎤 マイク設定", self._on_open_mic_dialog),
            ("🌐 AI接続設定", self._on_open_profile_dialog),
            ("📝 プロンプト設定", self._on_open_prompt_dialog),
            ("📖 補助辞書設定", self._on_open_dict_dialog),
            ("⚙ その他設定", self._on_open_other_settings_dialog),
        ]
        self.settings_buttons = []
        for idx, (title, cmd) in enumerate(settings, start=8):
            btn = ctk.CTkButton(
                left,
                text=title,
                height=38,
                anchor="center",
                fg_color=ui_theme.BG_SURFACE_SUBTLE,
                hover_color=ui_theme.BG_HOVER_LIGHT,
                text_color=ui_theme.TEXT_PRIMARY,
                border_color=ui_theme.BORDER_STRONG,
                border_width=2,
                corner_radius=4,
                font=app_font(size=13, weight="bold"),
                command=cmd,
            )
            btn.grid(row=idx, column=0, padx=0, pady=3, sticky="ew")
            self.settings_buttons.append(btn)

        # 左列最下部に余白を設け、控えめなリンク行（利用規約・免責事項｜公式サイト／版数）を配置
        left.grid_rowconfigure(13, weight=1)
        footer_wrap = ctk.CTkFrame(left, fg_color="transparent")
        footer_wrap.grid(row=14, column=0, padx=2, pady=(4, 2), sticky="sw")

        terms_row = ctk.CTkFrame(footer_wrap, fg_color="transparent")
        terms_row.pack(anchor="w")

        self.btn_terms_info = ctk.CTkLabel(
            terms_row,
            text="利用規約・免責事項",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11, underline=True),
            text_color=ui_theme.TEXT_LINK,
            cursor="hand2",
        )
        self.btn_terms_info.pack(side="left")
        self.btn_terms_info.bind("<Button-1>", lambda _e: self._on_open_terms_dialog())
        self.btn_terms_info.bind(
            "<Enter>",
            lambda _e: self.btn_terms_info.configure(text_color=ui_theme.TINT_BLUE_LIGHT_TEXT),
        )
        self.btn_terms_info.bind(
            "<Leave>",
            lambda _e: self.btn_terms_info.configure(text_color=ui_theme.TEXT_LINK),
        )

        ctk.CTkLabel(
            terms_row,
            text=" ｜ ",
            font=app_font(size=11),
            text_color=ui_theme.BORDER_INPUT,
        ).pack(side="left")

        self.btn_official_site = ctk.CTkLabel(
            terms_row,
            text="公式サイト",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11, underline=True),
            text_color=ui_theme.TEXT_LINK,
            cursor="hand2",
        )
        self.btn_official_site.pack(side="left")
        self.btn_official_site.bind("<Button-1>", lambda _e: self._on_open_official_site())
        self.btn_official_site.bind(
            "<Enter>",
            lambda _e: self.btn_official_site.configure(text_color=ui_theme.TINT_BLUE_LIGHT_TEXT),
        )
        self.btn_official_site.bind(
            "<Leave>",
            lambda _e: self.btn_official_site.configure(text_color=ui_theme.TEXT_LINK),
        )

        self.lbl_app_version_footer = ctk.CTkLabel(
            footer_wrap,
            text=f"MeSA v{APP_VERSION}",
            font=app_font(size=10),
            text_color=ui_theme.TEXT_MUTED,
        )
        self.lbl_app_version_footer.pack(anchor="w")

    def _create_center_pane(self):
        center = ctk.CTkFrame(self.content_frame, fg_color="transparent")
        center.grid(row=0, column=1, sticky="nsew", padx=6, pady=0)
        center.grid_rowconfigure(7, weight=1)
        center.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            center,
            text="【録音された音声データ】",
            font=app_font(size=13, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, padx=2, pady=(0, 6), sticky="w")

        self.list_container = ctk.CTkFrame(
            center,
            fg_color=ui_theme.BG_INPUT,
            border_color=ui_theme.BORDER_SLATE,
            border_width=2,
            corner_radius=4,
            height=228,
        )
        self.list_container.grid(row=1, column=0, sticky="ew", padx=0, pady=(0, 6))
        self.list_container.pack_propagate(False)

        self.listbox_scrollbar = ttk.Scrollbar(self.list_container, orient="vertical")
        self.listbox = tk.Listbox(
            self.list_container,
            font=(DEFAULT_JP_FONT, 10),
            selectbackground=ui_theme.resolve_color(ui_theme.LISTBOX_SELECT_BG),
            selectforeground=ui_theme.resolve_color(ui_theme.LISTBOX_SELECT_FG),
            background=ui_theme.resolve_color(ui_theme.BG_INPUT),
            foreground=ui_theme.resolve_color(ui_theme.TEXT_PRIMARY),
            activestyle="none",
            relief="flat",
            bd=0,
            highlightthickness=0,
            height=10,
            yscrollcommand=self.listbox_scrollbar.set,
        )
        self.listbox_scrollbar.config(command=self.listbox.yview)
        self.listbox_scrollbar.pack(side="right", fill="y", padx=(0, 2), pady=2)
        self.listbox.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        self.listbox.bind("<<ListboxSelect>>", self._on_listbox_select)
        self.listbox.bind("<Double-Button-1>", lambda e: self._on_play_selected())

        # 再生シークバーおよび再生時間表示枠 (録音一覧の直下、再生/停止ボタンの真上)
        self.playback_bar_frame = ctk.CTkFrame(center, fg_color="transparent")
        self.playback_bar_frame.grid(row=2, column=0, sticky="ew", padx=0, pady=(0, 4))
        self.playback_bar_frame.grid_columnconfigure(0, weight=1)

        self.seek_slider = ctk.CTkSlider(
            self.playback_bar_frame,
            from_=0.0,
            to=1.0,
            number_of_steps=1000,
            height=16,
            progress_color=ui_theme.ACCENT_PRIMARY,
            button_color=ui_theme.ACCENT_BLUE_DARK_HOVER,
            button_hover_color=ui_theme.ACCENT_PRIMARY_HOVER,
            fg_color=ui_theme.BORDER_SOFT,
            command=self._on_seek_slider_change,
        )
        self.seek_slider.grid(row=0, column=0, sticky="ew", padx=(0, 8), pady=0)
        self.seek_slider.set(0.0)
        self.seek_slider.bind("<ButtonPress-1>", self._on_seek_press)
        self.seek_slider.bind("<ButtonRelease-1>", self._on_seek_release)

        self.lbl_playback_time = ctk.CTkLabel(
            self.playback_bar_frame,
            text="00:00 / 00:00",
            font=app_font(size=11),
            text_color=ui_theme.TEXT_HINT,
            width=80,
            anchor="e",
        )
        self.lbl_playback_time.grid(row=0, column=1, sticky="e", padx=0, pady=0)

        ctrl_frame = ctk.CTkFrame(center, fg_color="transparent")
        ctrl_frame.grid(row=3, column=0, sticky="ew", padx=0, pady=(2, 6))
        ctrl_frame.grid_columnconfigure((0, 1, 2), weight=1)

        self.btn_play_selected = ctk.CTkButton(
            ctrl_frame,
            text="▶ 再生",
            height=34,
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_SLATE,
            border_width=1,
            corner_radius=4,
            font=app_font(size=12, weight="bold"),
            command=self._on_play_selected,
        )
        self.btn_play_selected.grid(row=0, column=0, padx=(0, 3), sticky="ew")

        self.btn_stop_playback = ctk.CTkButton(
            ctrl_frame,
            text="■ 停止",
            height=34,
            fg_color=ui_theme.BTN_DISABLED_BG,
            hover_color=ui_theme.BTN_DISABLED_HOVER,
            text_color=ui_theme.BTN_DISABLED_TEXT,
            border_color=ui_theme.BTN_DISABLED_BORDER,
            border_width=ui_theme.BTN_DISABLED_BORDER_WIDTH,
            corner_radius=4,
            font=app_font(size=12, weight="bold"),
            command=self._on_stop_playback,
            state="disabled",
        )
        self.btn_stop_playback.grid(row=0, column=1, padx=3, sticky="ew")

        self.btn_delete_selected = ctk.CTkButton(
            ctrl_frame,
            text="🗑️ 削除",
            height=34,
            fg_color=ui_theme.REC_BTN_READY_BG,
            hover_color=ui_theme.REC_BTN_READY_HOVER,
            text_color=ui_theme.BTN_DELETE_TEXT,
            border_color=ui_theme.REC_BTN_READY_BORDER,
            border_width=1,
            corner_radius=4,
            font=app_font(size=12, weight="bold"),
            command=self._on_delete_selected,
        )
        self.btn_delete_selected.grid(row=0, column=2, padx=(3, 0), sticky="ew")

        # 主アクションボタン: 選択した音声を送信 (SOAP受領で自動削除)
        # 常に row=4 に固定配置され、PROD / TEST 間でY座標が動かない
        self.btn_send_selected = ctk.CTkButton(
            center,
            text="選択した音声を送信",
            height=48,
            fg_color=ui_theme.BTN_PRIMARY_BG,
            hover_color=ui_theme.BTN_PRIMARY_HOVER,
            text_color=ui_theme.BTN_PRIMARY_TEXT,
            border_color=ui_theme.BTN_PRIMARY_BORDER,
            border_width=2,
            corner_radius=4,
            font=app_font(size=14, weight="bold"),
            command=lambda: self._on_send_selected(send_mode="normal"),
        )
        self.btn_send_selected.grid(row=4, column=0, sticky="ew", padx=0, pady=3)

        # 送信中止ボタン (送信中のみ表示、btn_send_selected と同じ row=4)
        self.btn_cancel_send = ctk.CTkButton(
            center,
            text="⏹️ 送信を中止する",
            height=48,
            fg_color=ui_theme.BTN_DANGER_BG,
            hover_color=ui_theme.BTN_DANGER_HOVER,
            text_color=ui_theme.BTN_DANGER_TEXT,
            border_color=ui_theme.BTN_DANGER_BORDER,
            border_width=2,
            corner_radius=4,
            font=app_font(size=14, weight="bold"),
            command=self._on_cancel_send_clicked,
        )

        # TEST環境限定ボタン1: ⚡ 音声を残して送信 (SOAP検証用)
        self.btn_test_send_keep = ctk.CTkButton(
            center,
            text="⚡ 音声を残して送信 (SOAP検証用)",
            height=36,
            fg_color=ui_theme.TINT_ORANGE_BG,
            hover_color=ui_theme.TINT_ORANGE_HOVER,
            text_color=ui_theme.TINT_ORANGE_TEXT,
            border_color=ui_theme.TINT_ORANGE_BORDER,
            border_width=2,
            corner_radius=4,
            font=app_font(size=12, weight="bold"),
            command=lambda: self._on_send_selected(send_mode="keep_audio"),
        )
        self.btn_test_send_keep.grid(row=5, column=0, sticky="ew", padx=0, pady=3)

        # TEST環境限定ボタン2: 📁 外部音声ファイルを選択して送信 (TEST限定)
        self.btn_send_external = ctk.CTkButton(
            center,
            text="📁 外部音声ファイルを選択して送信 (TEST限定)",
            height=36,
            fg_color=ui_theme.TINT_TEAL_BG,
            hover_color=ui_theme.TINT_TEAL_HOVER,
            text_color=ui_theme.TINT_TEAL_TEXT,
            border_color=ui_theme.TINT_TEAL_BORDER,
            border_width=2,
            corner_radius=4,
            font=app_font(size=12, weight="bold"),
            command=self._on_send_external,
        )
        self.btn_send_external.grid(row=6, column=0, sticky="ew", padx=0, pady=(3, 0))

        # 下部スペーサー（視線誘導のための自然な余白領域）
        self.center_bottom_spacer = ctk.CTkFrame(center, fg_color="transparent")
        self.center_bottom_spacer.grid(row=7, column=0, sticky="nsew")


    def _create_right_pane(self):
        right = ctk.CTkFrame(self.content_frame, fg_color="transparent")
        right.grid(row=0, column=2, sticky="nsew", padx=6, pady=0)
        right.grid_rowconfigure(1, weight=1)
        right.grid_columnconfigure(0, weight=1)

        right_hdr = ctk.CTkFrame(right, fg_color="transparent")
        right_hdr.grid(row=0, column=0, padx=2, pady=(0, 6), sticky="ew")
        right_hdr.grid_columnconfigure(0, weight=0)
        right_hdr.grid_columnconfigure(1, weight=1)
        right_hdr.grid_columnconfigure(2, weight=0)

        ctk.CTkLabel(
            right_hdr,
            text="【SOAP プレビュー・編集】",
            font=app_font(size=13, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self.lbl_soap_target = ctk.CTkLabel(
            right_hdr,
            text="",
            font=app_font(size=11),
            text_color=ui_theme.TEXT_SECONDARY,
            anchor="w",
            wraplength=0,
        )
        self.lbl_soap_target.grid(row=0, column=1, sticky="ew", padx=(6, 6))

        self.lbl_unclear_badge = ctk.CTkLabel(
            right_hdr,
            text="",
            font=app_font(size=12, weight="bold"),
            text_color=ui_theme.TEXT_ERROR_DEEP,
            anchor="e",
        )
        self.lbl_unclear_badge.grid(row=0, column=2, sticky="e", padx=(4, 0))

        self.text_result = ctk.CTkTextbox(
            right,
            wrap="char",
            font=app_font(size=13, weight="normal"),
            fg_color=ui_theme.BG_INPUT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_SLATE,
            border_width=2,
            corner_radius=4,
            undo=True,
            autoseparators=True,
            maxundo=100,
        )
        self.text_result.grid(row=1, column=0, sticky="nsew", padx=0, pady=(0, 6))
        setup_ime_font(self.text_result)
        self._soap_text_edit_ctrl = setup_text_editing(
            self.text_result,
            enable_undo=True,
            copy_transform=strip_timestamps_for_clipboard,
            transform_on_cut=False,
            before_cut=self._prepare_soap_before_cut,
            before_paste=self._prepare_soap_before_paste,
            on_text_modified=self._on_soap_text_modified,
        )
        self._ts_press_info: Optional[tuple[int, int, str]] = None
        tb = self.text_result._textbox
        # タイムスタンプ欄と本文欄の境界へ表示する 1px ノート風縦罫線オーバーレイ（タイムスタンプなし時は非表示）
        self._ts_margin_rule = tk.Frame(
            tb,
            width=1,
            bd=0,
            highlightthickness=0,
            bg=ui_theme.resolve_color(ui_theme.SOAP_TIMESTAMP_SEP),
        )
        tb.bind("<KeyPress>", self._on_soap_key_press, add="+")
        tb.bind("<KeyRelease>", self._on_soap_text_key_release, add="+")
        tb.bind("<ButtonPress-1>", self._on_soap_mouse_press, add="+")
        tb.bind("<ButtonRelease-1>", self._on_soap_mouse_release, add="+")
        tb.tag_bind("ts_link", "<Enter>", self._on_ts_link_enter)
        tb.tag_bind("ts_link", "<Leave>", self._on_ts_link_leave)

        # 免責事項表示エリア (アイコンと2行テキストを分離して縦横アライメントを確保)
        self.disclaimer_frame = ctk.CTkFrame(right, fg_color="transparent")
        self.disclaimer_frame.grid(row=2, column=0, sticky="ew", padx=2, pady=(0, 6))
        self.disclaimer_frame.grid_columnconfigure(1, weight=1)

        self.lbl_disclaimer_icon = ctk.CTkLabel(
            self.disclaimer_frame,
            text="⚠️",
            font=app_font(size=14, weight="bold"),
            text_color=ui_theme.TEXT_ERROR_DEEP,
            anchor="nw",
        )
        self.lbl_disclaimer_icon.grid(row=0, column=0, sticky="nw", padx=(0, 4), pady=(1, 0))

        self.lbl_disclaimer = ctk.CTkLabel(
            self.disclaimer_frame,
            text=(
                "AI生成下書きです。事実誤認や欠落（ハルシネーション）の可能性があります。\n"
                "必ず医師が確認・推敲の上でカルテに反映してください。"
            ),
            font=app_font(size=12, weight="bold"),
            text_color=ui_theme.TEXT_ERROR_DEEP,
            justify="left",
            anchor="w",
        )
        self.lbl_disclaimer.grid(row=0, column=1, sticky="w", padx=0, pady=0)

        # 下部操作エリア: クリップボードへコピー
        action_row = ctk.CTkFrame(right, fg_color="transparent")
        action_row.grid(row=3, column=0, sticky="ew", padx=0, pady=0)
        action_row.grid_columnconfigure(0, weight=1)

        self.btn_copy = ctk.CTkButton(
            action_row,
            text="📋 クリップボードへコピー",
            height=44,
            fg_color=ui_theme.BTN_SUCCESS_BG,
            hover_color=ui_theme.BTN_SUCCESS_HOVER,
            text_color=ui_theme.BTN_SUCCESS_TEXT,
            border_color=ui_theme.BTN_SUCCESS_BORDER,
            border_width=2,
            corner_radius=4,
            font=app_font(size=13, weight="bold"),
            command=self._on_copy_soap,
        )
        self.btn_copy.grid(row=0, column=0, sticky="ew", padx=0, pady=0)

    # ------------------------------------------------------------------
    # 録音一覧の同期とモックデータ投入 ([ENV][MM:SS] タグ付け表示)
    # ------------------------------------------------------------------
    def _format_record_item(
        self,
        fname: str,
        env_tag: str,
        dur_sec: float,
        is_recovered: bool = False,
        status_prefix: Optional[str] = None,
        prov_status: Optional[ProvenanceStatus] = None,
        is_legacy_wav: bool = False,
    ) -> tuple[str, str]:
        """
        録音一覧用の表示文字列と文字色を生成する（MESA v2 録音状態・復旧状態・出自検証対応）。
        - 出自検証ステータス (prov_status):
          - VERIFIED_PROD: [本番] (深緑 / ダーク時エメラルド)
          - VERIFIED_TEST: [テスト] (琥珀 / ダーク時アンバー)
          - UNSIGNED_LEGACY / UNSIGNED_UNKNOWN: [未署名] (スレート)
          - UNSIGNED_FAULT_RECORDING: [未署名・録音時エラー] (警告赤)
          - UNVERIFIABLE_KEY_ID: [署名検証不可] (警告赤)
          - TAMPERED: [検証不一致] (危険赤)
          - INVALID_WAV: [音声形式異常] (危険赤)
        - フォールバック (prov_status が None の場合):
          - env_tag に基づき [本番], [テスト], [環境不明], [出自不明] を判定
        - プレフィックス (status_prefix / is_recovered):
          - [復旧] または [要確認] が指定されていれば先頭に付与
        """
        if prov_status is not None:
            if prov_status == ProvenanceStatus.VERIFIED_PROD:
                env_label = "[本番]"
                fg_color = ui_theme.resolve_color(ui_theme.LIST_PROD_VERIFIED)
            elif prov_status == ProvenanceStatus.VERIFIED_TEST:
                env_label = "[テスト]"
                fg_color = ui_theme.resolve_color(ui_theme.LIST_TEST_AMBER)
            elif prov_status in (ProvenanceStatus.UNSIGNED_LEGACY, ProvenanceStatus.UNSIGNED_UNKNOWN):
                env_label = "[未署名]"
                fg_color = ui_theme.resolve_color(ui_theme.LIST_UNSIGNED)
            elif prov_status == ProvenanceStatus.UNSIGNED_FAULT_RECORDING:
                env_label = "[未署名・録音時エラー]"
                fg_color = ui_theme.resolve_color(ui_theme.LIST_UNVERIFIABLE)
            elif prov_status == ProvenanceStatus.UNVERIFIABLE_KEY_ID:
                env_label = "[署名検証不可]"
                fg_color = ui_theme.resolve_color(ui_theme.LIST_UNVERIFIABLE)
            elif prov_status == ProvenanceStatus.TAMPERED:
                env_label = "[検証不一致]"
                fg_color = ui_theme.resolve_color(ui_theme.LIST_TAMPERED)
            elif prov_status == ProvenanceStatus.INVALID_WAV:
                env_label = "[音声形式異常]"
                fg_color = ui_theme.resolve_color(ui_theme.LIST_TAMPERED)
            else:
                env_label = "[出自不明]"
                fg_color = ui_theme.resolve_color(ui_theme.LIST_UNVERIFIABLE)
        else:
            env_upper = (env_tag or "UNKNOWN").upper()
            if env_upper == "PROD":
                env_label = "[本番]"
                fg_color = ui_theme.resolve_color(ui_theme.LIST_PROD_VERIFIED)
            elif env_upper == "TEST":
                env_label = "[テスト]"
                fg_color = ui_theme.resolve_color(ui_theme.LIST_TEST_AMBER)
            elif env_upper in ("ENV_UNKNOWN", "UNKNOWN_ENV", "RECOVERED_UNKNOWN"):
                env_label = "[環境不明]"
                fg_color = ui_theme.resolve_color(ui_theme.LIST_UNVERIFIABLE)
            else:
                env_label = "[不明]"
                fg_color = ui_theme.resolve_color(ui_theme.LIST_UNVERIFIABLE)

        if status_prefix is not None:
            prefix = status_prefix
        elif is_recovered:
            prefix = "[要確認]"
        else:
            prefix = ""

        legacy_suffix = "[旧形式・未暗号化]" if is_legacy_wav else ""

        m = STANDARD_WAV_PATTERN.match(fname)
        if m:
            y1, mo1, d1, h1, mi1, s1, y2, mo2, d2, h2, mi2, s2, env_part, hex_id = m.groups()
            dur_m, dur_s = divmod(max(0, int(round(dur_sec))), 60)
            dur_jp = f"{dur_m}分{dur_s}秒"
            if (y1, mo1, d1) == (y2, mo2, d2):
                date_part = f"{int(mo1)}月{int(d1)}日"
                time_part = f"{int(h1):02d}時{int(mi1):02d}分～{int(h2):02d}時{int(mi2):02d}分"
            else:
                date_part = f"{int(mo1)}月{int(d1)}日"
                time_part = f"{int(h1):02d}時{int(mi1):02d}分～{int(mo2)}月{int(d2)}日 {int(h2):02d}時{int(mi2):02d}分"
            display_str = f"{prefix}{env_label}{legacy_suffix} {date_part} {time_part}　{dur_jp} ({hex_id})"
            return display_str, fg_color
        else:
            dur_m, dur_s = divmod(max(0, int(round(dur_sec))), 60)
            dur_str = f"{dur_m:02d}:{dur_s:02d}"
            display_str = f"{prefix}{env_label}{legacy_suffix}[{dur_str}] {fname}"
            return display_str, fg_color

    def _format_short_target_label(self, filepath: Optional[str], *, is_external: bool = False) -> str:
        """右ペイン上部の対象録音ラベル用の短い表示文字列を生成する（同一行収容・狭い幅対応）。"""
        if not filepath:
            return ""
        fname = os.path.basename(filepath)
        if is_external:
            return f"外部: {fname}"
        m = STANDARD_WAV_PATTERN.match(fname)
        if m:
            _y1, mo1, d1, h1, mi1, _s1, _y2, _mo2, _d2, _h2, _mi2, _s2, _env_part, hex_id = m.groups()
            return f"{int(mo1)}/{int(d1)} {int(h1):02d}:{int(mi1):02d} ({hex_id})"
        return fname

    def _update_soap_target_label(self, label: str = "", *, max_chars: int = 26) -> None:
        """右ペイン上部の対象録音表示ラベルを 1 行短縮表記（超過時は末尾 `…`）で更新する。"""
        lbl = vars(self).get("lbl_soap_target")
        if lbl is None:
            return
        try:
            cleaned = (label or "").strip()
            if not cleaned:
                lbl.configure(text="")
                return
            if max_chars >= 4 and len(cleaned) > max_chars:
                cleaned = f"{cleaned[:max_chars - 1]}…"
            lbl.configure(text=f"対象: {cleaned}")
        except Exception:
            pass

    def _resync_listbox_paths_from_entries(self) -> list[str]:
        """listbox 表示テキストと _record_map から _listbox_paths を安全に再同期する。"""
        if not hasattr(self, "listbox"):
            return []
        size = self.listbox.size()
        rebuilt: list[str] = []
        for idx in range(size):
            text = self.listbox.get(idx)
            rebuilt.append(self._extract_filepath_from_entry(text))
        self._listbox_paths = rebuilt
        return rebuilt

    def _find_listbox_index_by_filepath(self, filepath: Optional[str]) -> Optional[int]:
        """ファイルパスに一致する listbox 実インデックスを二重照合（_listbox_paths＋表示行テキスト）で特定する。"""
        if not filepath or not hasattr(self, "listbox"):
            return None
        target_key = normalize_cache_key(filepath)
        if not target_key:
            return None
        size = self.listbox.size()
        paths = getattr(self, "_listbox_paths", [])
        if len(paths) == size:
            for idx, p in enumerate(paths):
                if normalize_cache_key(p) == target_key:
                    row_path = self._extract_filepath_from_entry(self.listbox.get(idx))
                    if normalize_cache_key(row_path) == target_key:
                        return idx
                    break
        # 配列長不一致または実テキスト不一致時: 全行の実テキストから安全に再照合・自己修復
        rebuilt = self._resync_listbox_paths_from_entries()
        for idx, p in enumerate(rebuilt):
            if normalize_cache_key(p) == target_key:
                return idx
        return None

    def _prepend_listbox_record(
        self,
        entry: str,
        fg_color: str,
        target_file: str,
        fname: str,
    ) -> None:
        """新規録音を listbox 先頭へ追加し、_listbox_paths・_record_map・選択状態を右ペイン非切替で一括同期する。"""
        prev_suppress = getattr(self, "_suppress_listbox_select", False)
        self._suppress_listbox_select = True
        try:
            if not hasattr(self, "_record_map"):
                self._record_map = {}
            self._record_map[entry] = target_file
            self._record_map[fname] = target_file
            self.listbox.insert(0, entry)
            self.listbox.itemconfig(0, fg=fg_color)
            if not hasattr(self, "_listbox_paths"):
                self._listbox_paths = []
            if len(self._listbox_paths) == self.listbox.size() - 1:
                self._listbox_paths.insert(0, target_file)
            else:
                self._resync_listbox_paths_from_entries()
            self.listbox.selection_clear(0, "end")
            self.listbox.selection_set(0)
            self.listbox.activate(0)
            self.selected_record = entry
            self._last_selected_record_path = target_file
        finally:
            self._suppress_listbox_select = prev_suppress

    def _select_listbox_entry_by_filepath(
        self,
        filepath: Optional[str],
        *,
        trigger_select: bool = False,
        allow_soap_switch: bool = True,
    ) -> bool:
        """指定パスの項目を録音一覧で選択状態にする（実テキスト二重照合付き）。"""
        if not filepath or not hasattr(self, "listbox"):
            return False
        idx = self._find_listbox_index_by_filepath(filepath)
        if idx is None or idx >= self.listbox.size():
            return False
        paths = getattr(self, "_listbox_paths", [])
        resolved_path = paths[idx] if idx < len(paths) else filepath
        prev_suppress = getattr(self, "_suppress_listbox_select", False)
        if not trigger_select:
            self._suppress_listbox_select = True
        try:
            self.listbox.selection_clear(0, "end")
            self.listbox.selection_set(idx)
            self.listbox.activate(idx)
            self.listbox.see(idx)
            self.selected_record = self.listbox.get(idx)
            self._last_selected_record_path = resolved_path
        finally:
            self._suppress_listbox_select = prev_suppress
        if trigger_select:
            self._on_listbox_select(allow_soap_switch=allow_soap_switch)
        return True

    def _sync_displayed_soap_to_cache(self, *, mark_unsaved_if_changed: bool = False) -> bool:
        """右ペインの現在テキストを紐づくセッションキャッシュへ反映する。"""
        cache = getattr(self, "session_soap_cache", None)
        disp_path = getattr(self, "_displayed_soap_filepath", None)
        if cache is None or not disp_path or not hasattr(self, "text_result"):
            return False
        try:
            content = self.text_result.get("1.0", "end-1c")
        except Exception:
            return False
        return cache.update_text(disp_path, content, mark_unsaved_if_changed=mark_unsaved_if_changed)

    def _display_session_soap_entry(self, entry: SessionSoapEntry) -> None:
        """セッションキャッシュ内の SOAP 下書きを右ペインへ表示し、Undo 履歴を初期化する。"""
        self.text_result.delete("1.0", "end")
        self.text_result.insert("1.0", entry.soap_text)
        self._reset_soap_undo_stack()
        self._displayed_soap_filepath = entry.filepath
        self._external_soap_filepath = None
        self._external_soap_timestamp_map = {}
        self.has_unsaved_soap = (entry.status != STATUS_COPIED)
        self._update_soap_target_label(entry.display_label)
        self._apply_soap_highlights()

    @staticmethod
    def _format_session_cache_badge(entry: Optional[SessionSoapEntry]) -> str:
        """セッションキャッシュの状態と保持種別に応じた一覧先頭バッジを返す。"""
        if entry is None:
            return ""
        if entry.is_test_keep_mode:
            return "[コピー済・保持]" if entry.status == STATUS_COPIED else "[送信済・保持]"
        return "[コピー済]" if entry.status == STATUS_COPIED else "[送信済]"

    def _update_listbox_badge_in_place(self, filepath: Optional[str]) -> bool:
        """ディスク再走査なしで対象録音の [送信済] / [コピー済]（保持含む）バッジのみを一覧上で即時更新する。"""
        if not filepath or not hasattr(self, "listbox"):
            return False
        target_key = normalize_cache_key(filepath)
        if not target_key:
            return False
        target_idx = self._find_listbox_index_by_filepath(filepath)
        if target_idx is None or target_idx >= self.listbox.size():
            return False

        old_text = self.listbox.get(target_idx)
        # 最終安全確認: 書き換え対象行の実ファイルパスが要求と完全一致しない場合は一切変更しない（Fail-Closed）
        resolved_row_path = self._extract_filepath_from_entry(old_text)
        if normalize_cache_key(resolved_row_path) != target_key:
            return False
        paths = getattr(self, "_listbox_paths", [])
        canonical_path = paths[target_idx] if target_idx < len(paths) else resolved_row_path
        try:
            fg_col = self.listbox.itemcget(target_idx, "fg")
        except Exception:
            fg_col = None

        base_text = old_text
        for tag in ("[コピー済・保持]", "[送信済・保持]", "[コピー済]", "[送信済]"):
            if base_text.startswith(tag):
                base_text = base_text[len(tag):]
                break

        cache = getattr(self, "session_soap_cache", None)
        cache_entry = cache.get(filepath) if cache is not None else None
        new_prefix = self._format_session_cache_badge(cache_entry)
        new_text = f"{new_prefix}{base_text}"
        if new_text == old_text:
            return True

        cur_sel = self.listbox.curselection()
        was_selected = target_idx in cur_sel
        prev_suppress = getattr(self, "_suppress_listbox_select", False)
        self._suppress_listbox_select = True
        try:
            self.listbox.delete(target_idx)
            self.listbox.insert(target_idx, new_text)
            if fg_col:
                try:
                    self.listbox.itemconfig(target_idx, fg=fg_col)
                except Exception:
                    pass
            if was_selected:
                self.listbox.selection_set(target_idx)
                self.listbox.activate(target_idx)
                self.selected_record = new_text
        finally:
            self._suppress_listbox_select = prev_suppress

        if hasattr(self, "_record_map"):
            self._record_map.pop(old_text, None)
            self._record_map[new_text] = canonical_path
        return True

    def _sync_displayed_soap_edit_state(self, *, mark_non_cached_unsaved: bool = False) -> None:
        """右ペイン編集時にキャッシュ内容とコピー済/未コピー状態を同期する。"""
        if not hasattr(self, "text_result"):
            return
        try:
            content = self.text_result.get("1.0", "end-1c")
        except Exception:
            return
        cache = getattr(self, "session_soap_cache", None)
        disp_path = getattr(self, "_displayed_soap_filepath", None)
        if cache is not None and disp_path:
            entry = cache.get(disp_path)
            if entry is not None:
                if entry.soap_text != content:
                    was_copied = (entry.status == STATUS_COPIED)
                    cache.update_text(disp_path, content, mark_unsaved_if_changed=True)
                    self.has_unsaved_soap = True
                    if was_copied:
                        self._update_listbox_badge_in_place(disp_path)
                return
        if mark_non_cached_unsaved and content.strip() and content.strip() != INITIAL_CREDO_TEXT.strip():
            self.has_unsaved_soap = True

    def refresh_records_list(
        self,
        *,
        preserve_selection_path: Optional[str] = None,
        trigger_select: bool = True,
    ):
        """records ディレクトリの実ファイル (`.mesaenc` および旧 `.wav`) を走査して一覧を同期"""
        self.listbox.delete(0, "end")
        self._record_map = {}
        self._record_duration_map = {}
        self._listbox_paths = []
        found_files = []
        if os.path.exists(self.records_dir):
            try:
                for f in os.listdir(self.records_dir):
                    lower_f = f.lower()
                    if lower_f.endswith(MESAENC_EXTENSION) or lower_f.endswith(".wav"):
                        full_path = os.path.join(self.records_dir, f)
                        mtime = os.path.getmtime(full_path)
                        found_files.append((mtime, f, full_path))
            except Exception:
                pass

        # 更新日時降順
        found_files.sort(key=lambda x: x[0], reverse=True)
        prod_count = 0
        test_count = 0

        for idx, (_, fname, full_path) in enumerate(found_files):
            dur_sec = 0.0
            status_prefix = ""
            prov_status = None
            env_tag = "UNKNOWN"
            is_legacy_wav = False

            if fname.lower().endswith(MESAENC_EXTENSION):
                dek_store = getattr(self, "dek_store", None)
                if dek_store is not None:
                    info = inspect_mesaenc_file(full_path, dek_store)
                    dur_sec = info.duration_sec
                    if info.status == ContainerStatus.VALID_COMPLETED and info.header is not None:
                        env_tag = info.header.env
                        status_prefix = ""
                        prov_status = (
                            ProvenanceStatus.VERIFIED_PROD
                            if env_tag == "PROD"
                            else ProvenanceStatus.VERIFIED_TEST
                        )
                    elif info.status == ContainerStatus.VALID_INTERRUPTED and info.header is not None:
                        # アプリ生存中のマイク切断・入力オーバーフロー等 -> [録音中断]
                        env_tag = info.header.env
                        status_prefix = "[録音中断]"
                        prov_status = (
                            ProvenanceStatus.VERIFIED_PROD
                            if env_tag == "PROD"
                            else ProvenanceStatus.VERIFIED_TEST
                        )
                    elif info.status == ContainerStatus.INCOMPLETE_CRASH and info.header is not None:
                        # 強制終了・電源断からの復旧 (is_final 欠落) -> [復旧]
                        env_tag = info.header.env
                        status_prefix = "[復旧]"
                        prov_status = (
                            ProvenanceStatus.VERIFIED_PROD
                            if env_tag == "PROD"
                            else ProvenanceStatus.VERIFIED_TEST
                        )
                    elif info.status == ContainerStatus.TAMPERED:
                        status_prefix = ""
                        prov_status = ProvenanceStatus.TAMPERED
                        env_tag = info.header.env if info.header else self.detect_env_from_filename(full_path, records_dir=self.records_dir)
                    elif info.status in (ContainerStatus.KEY_MISSING, ContainerStatus.KEY_STORE_ERROR):
                        status_prefix = ""
                        prov_status = ProvenanceStatus.UNVERIFIABLE_KEY_ID
                        env_tag = info.header.env if info.header else self.detect_env_from_filename(full_path, records_dir=self.records_dir)
                    else:
                        status_prefix = ""
                        prov_status = ProvenanceStatus.INVALID_WAV
                        env_tag = info.header.env if info.header else self.detect_env_from_filename(full_path, records_dir=self.records_dir)
                else:
                    prov_status = ProvenanceStatus.UNVERIFIABLE_KEY_ID
                    env_tag = self.detect_env_from_filename(full_path, records_dir=self.records_dir)
            else:
                # 旧バージョン (v2.4.0-beta.1 以前) の未暗号化 .wav 互換読取
                is_legacy_wav = True
                try:
                    with wave.open(full_path, "rb") as wf:
                        frames = wf.getnframes()
                        rate = wf.getframerate()
                        if rate > 0:
                            dur_sec = frames / float(rate)
                except Exception:
                    pass
                key_info = self._get_active_key_info() if hasattr(self, "_get_active_key_info") else None
                lifecycle_st = self.get_recording_lifecycle_status(full_path, key_info=key_info)

                if lifecycle_st == RecordingLifecycleStatus.RECOVERED:
                    rec_info = self.get_recovered_audio_info(full_path, key_info=key_info)
                    if rec_info and rec_info.get("env") in ("PROD", "TEST"):
                        env_tag = rec_info["env"]
                        status_prefix = "[復旧]"
                        prov_status = ProvenanceStatus.VERIFIED_PROD if env_tag == "PROD" else ProvenanceStatus.VERIFIED_TEST
                    else:
                        env_tag = "ENV_UNKNOWN"
                        status_prefix = "[復旧]"
                        prov_status = None
                elif lifecycle_st == RecordingLifecycleStatus.UNKNOWN:
                    env_tag = "UNKNOWN"
                    status_prefix = "[要確認]"
                    prov_status = None
                else:
                    prov_details = {}
                    raw_bytes = None
                    try:
                        with open(full_path, "rb") as rf:
                            raw_bytes = rf.read()
                    except Exception:
                        pass

                    if raw_bytes is not None:
                        validator = getattr(self, "validator", None)
                        if not validator and (getattr(self, "active_key", None) or getattr(self, "active_key_id", None)):
                            validator = AudioProvenanceValidator(
                                getattr(self, "active_key", None),
                                getattr(self, "active_key_id", None),
                                key_store=getattr(self, "dek_store", None),
                            )

                        if validator:
                            try:
                                prov_status, prov_details = validator.validate_in_memory(raw_bytes, filename=fname, is_external=False)
                            except Exception:
                                prov_status = ProvenanceStatus.INVALID_WAV
                        else:
                            prov_status = None
                    else:
                        prov_status = ProvenanceStatus.INVALID_WAV

                    if prov_status in (ProvenanceStatus.VERIFIED_PROD, ProvenanceStatus.VERIFIED_TEST):
                        rec_status = prov_details.get("recording_status")
                        mesa_version = prov_details.get("mesa_version", 1)
                        if mesa_version == 2 and rec_status == RecordingStatus.COMPLETED:
                            status_prefix = ""
                        else:
                            status_prefix = "[要確認]"
                        env_tag = "PROD" if prov_status == ProvenanceStatus.VERIFIED_PROD else "TEST"
                    else:
                        status_prefix = ""
                        env_tag = self.detect_env_from_filename(full_path, records_dir=self.records_dir)

            self._record_duration_map[full_path] = dur_sec
            cache_entry = (
                self.session_soap_cache.get(full_path)
                if hasattr(self, "session_soap_cache") and self.session_soap_cache is not None
                else None
            )
            session_prefix = self._format_session_cache_badge(cache_entry)
            combined_prefix = f"{session_prefix}{status_prefix}"
            display_str, col = self._format_record_item(
                fname,
                env_tag,
                dur_sec,
                is_recovered=(status_prefix != ""),
                status_prefix=combined_prefix,
                prov_status=prov_status,
                is_legacy_wav=is_legacy_wav,
            )
            self.listbox.insert("end", display_str)
            self.listbox.itemconfig(idx, fg=col)
            self._listbox_paths.append(full_path)
            self._record_map[display_str] = full_path
            self._record_map[fname] = full_path
            if env_tag == "PROD":
                prod_count += 1
            elif env_tag == "TEST":
                test_count += 1

        self._last_prod_count = prod_count
        self._last_test_count = test_count
        self._sync_mini_gui()

        if self.listbox.size() > 0:
            if preserve_selection_path and self._select_listbox_entry_by_filepath(
                preserve_selection_path,
                trigger_select=trigger_select,
                allow_soap_switch=False,
            ):
                pass
            elif trigger_select:
                self.listbox.selection_set(0)
                self._on_listbox_select(allow_soap_switch=False)
            else:
                prev_suppress = getattr(self, "_suppress_listbox_select", False)
                self._suppress_listbox_select = True
                try:
                    self.listbox.selection_set(0)
                    self.selected_record = self.listbox.get(0)
                    self._last_selected_record_path = self._listbox_paths[0] if self._listbox_paths else None
                finally:
                    self._suppress_listbox_select = prev_suppress
        else:
            self.selected_record = None
            self._last_selected_record_path = None
            if hasattr(self, "seek_slider"):
                self.seek_slider.set(0.0)

    def _populate_sample_soap(self):
        """プレビューエリア用初期理念テキスト（Yu Gothic UI、中央揃え、頭文字MeSA強調）投入"""
        if not self.text_result.get("1.0", "end-1c").strip():
            self.text_result.insert("1.0", INITIAL_CREDO_TEXT)
            try:
                self.text_result._textbox.tag_remove("unclear_paren", "1.0", "end")
                self.text_result._textbox.tag_remove("unclear_keyword", "1.0", "end")
                self.text_result._textbox.tag_remove("ts_line", "1.0", "end")
                self.text_result._textbox.tag_remove("ts_body_indent", "1.0", "end")
                self.text_result._textbox.tag_remove("ts_link", "1.0", "end")
                self.text_result._textbox.configure(cursor="xterm")
                self._update_ts_margin_rule(visible=False)
                if hasattr(self, "lbl_unclear_badge"):
                    self.lbl_unclear_badge.configure(text="")

                # 全体: Yu Gothic UI 13pt, 中央揃え
                self.text_result._textbox.tag_configure(
                    "initial_credo",
                    justify="center",
                    font=(DEFAULT_JP_FONT, 13),
                    foreground=ui_theme.resolve_color(ui_theme.CREDO_TEXT),
                )
                self.text_result._textbox.tag_add("initial_credo", "1.0", "end")

                # 頭文字 (M, E, S, A): Yu Gothic UI 16pt Bold
                self.text_result._textbox.tag_configure(
                    "credo_acrostic",
                    font=(DEFAULT_JP_FONT, 16, "bold"),
                    foreground=ui_theme.resolve_color(ui_theme.CREDO_ACROSTIC),
                )
                for word in ["Make", "Examine", "Separate", "Assist"]:
                    pos = self.text_result._textbox.search(word, "1.0", "end")
                    if pos:
                        self.text_result._textbox.tag_add("credo_acrostic", pos, f"{pos}+1c")
            except Exception:
                pass
            self._reset_soap_undo_stack()
            self.has_unsaved_soap = False

    def _reset_soap_undo_stack(self) -> None:
        """プログラムによる SOAP テキスト差し替え後に Undo 履歴を初期化（別患者の旧 SOAP 復元を防止）。"""
        tr = vars(self).get("text_result")
        if tr is None:
            return
        try:
            tr._textbox.edit_reset()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # タイムスタンプ接頭辞 ([MM:SS]\t) の編集保護ガード（1ウィジェット＋Undo 維持）
    # ------------------------------------------------------------------
    _NON_EDIT_KEYSYMS = frozenset(
        {
            "Shift_L",
            "Shift_R",
            "Control_L",
            "Control_R",
            "Alt_L",
            "Alt_R",
            "Meta_L",
            "Meta_R",
            "Super_L",
            "Super_R",
            "Win_L",
            "Win_R",
            "Caps_Lock",
            "Num_Lock",
            "Scroll_Lock",
            "Left",
            "Right",
            "Up",
            "Down",
            "Home",
            "End",
            "Prior",
            "Next",
            "Insert",
            "Escape",
            "Pause",
            "Print",
            "Menu",
            "Kanji",
            "Henkan",
            "Muhenkan",
            "Hiragana",
            "Katakana",
            "Hiragana_Katakana",
            "Zenkaku_Hankaku",
            "Eisu_toggle",
            "Romaji",
            "F1",
            "F2",
            "F3",
            "F4",
            "F5",
            "F6",
            "F7",
            "F8",
            "F9",
            "F10",
            "F11",
            "F12",
        }
    )

    @staticmethod
    def _parse_tk_index(idx_str: str) -> tuple[int, int]:
        parts = str(idx_str).split(".")
        return int(parts[0]), int(parts[1])

    @staticmethod
    def _get_ts_prefix_len_at_line(tb: tk.Text, line_no: int) -> int:
        """指定行が `[MM:SS]\\t` タイムスタンプ行なら接頭辞の文字数（`\\t` 含む）を返す。"""
        if line_no < 1:
            return 0
        try:
            line_text = tb.get(f"{line_no}.0", f"{line_no}.end")
        except Exception:
            return 0
        m = RE_DISPLAY_TS_LINE.match(line_text)
        return m.end() if m else 0

    def _normalize_soap_selection_for_edit(self, tb: tk.Text) -> bool:
        """削除・切り取り・上書き貼り付け前に、選択範囲が `[MM:SS]\\t` の途中に掛からないよう自動補正する。"""
        if not tb.tag_ranges("sel"):
            return False
        s_line, s_col = self._parse_tk_index(tb.index("sel.first"))
        e_line, e_col = self._parse_tk_index(tb.index("sel.last"))
        s_prefix = self._get_ts_prefix_len_at_line(tb, s_line)
        e_prefix = self._get_ts_prefix_len_at_line(tb, e_line)

        new_s_line, new_s_col = s_line, s_col
        new_e_line, new_e_col = e_line, e_col

        if s_line == e_line:
            if s_prefix > 0:
                if e_col <= s_prefix:
                    # 接頭辞内部だけの部分選択 -> 断片を残さず接頭辞全体を一括対象へ補正
                    new_s_col = 0
                    new_e_col = s_prefix
                elif 0 < s_col < s_prefix:
                    # 本文先頭付近から左へ少しはみ出した単一行選択 -> タイムスタンプ接頭辞を保護して本文側のみ選択
                    new_s_col = s_prefix
        else:
            # 複数行選択: 開始端が接頭辞途中なら行頭(0)まで広げて断片を残さない
            if s_prefix > 0 and 0 < s_col < s_prefix:
                new_s_col = 0
            # 終了端が次行の接頭辞途中（または直前改行直後で開始行に本文が残る場合）
            if e_prefix > 0:
                if new_s_col == 0 and 0 < e_col < e_prefix:
                    # 先頭行から全行選択して次行の接頭辞に少し掛かった -> 次行の手前(e_line.0)で止めて次行を保護
                    new_e_col = 0
                elif new_s_col > 0 and e_col == 0:
                    # 途中列から次行先頭(改行含む)まで選択 -> 改行直前で止めて次行の [MM:SS]\t が文中へ巻き込まれるのを防止
                    prev_line = max(new_s_line, e_line - 1)
                    prev_end_col = len(tb.get(f"{prev_line}.0", f"{prev_line}.end"))
                    new_e_line, new_e_col = prev_line, prev_end_col
                elif new_s_col > 0 and 0 < e_col < e_prefix:
                    # 途中列から次行の接頭辞途中まで選択 -> 次行の接頭辞終端まで広げて綺麗に結合
                    new_e_col = e_prefix

        new_first = f"{new_s_line}.{new_s_col}"
        new_last = f"{new_e_line}.{new_e_col}"
        if (new_s_line, new_s_col) != (s_line, s_col) or (new_e_line, new_e_col) != (e_line, e_col):
            tb.tag_remove("sel", "1.0", "end")
            if tb.compare(new_first, "<", new_last):
                tb.tag_add("sel", new_first, new_last)
                tb.mark_set("insert", new_first)
            else:
                tb.mark_set("insert", new_first)
                return False
        return bool(tb.tag_ranges("sel"))

    def _delete_soap_range_atomic(self, tb: tk.Text, start_idx: str, end_idx: str) -> None:
        """Undo 1 回で元に戻せるよう区切り付きでテキスト範囲を削除する。"""
        undo_on = False
        old_auto = False
        try:
            undo_on = bool(int(tb.cget("undo")))
        except Exception:
            undo_on = False
        if undo_on:
            try:
                old_auto = bool(int(tb.cget("autoseparators")))
            except Exception:
                old_auto = True
            if old_auto:
                tb.configure(autoseparators=False)
            tb.edit_separator()
        try:
            tb.delete(start_idx, end_idx)
        finally:
            if undo_on:
                tb.edit_separator()
                if old_auto:
                    tb.configure(autoseparators=True)
        self._on_soap_text_modified()

    def _prepare_soap_before_cut(self) -> None:
        """Ctrl+X / 右クリック切り取り前にタイムスタンプ接頭辞の途中分断を補正する。"""
        if not hasattr(self, "text_result") or self.text_result is None:
            return
        try:
            self._normalize_soap_selection_for_edit(self.text_result._textbox)
        except Exception:
            pass

    def _prepare_soap_before_paste(self) -> None:
        """Ctrl+V / 右クリック貼り付け前に接頭辞内カーソルを本文先頭へ退避し、選択端も補正する。"""
        if not hasattr(self, "text_result") or self.text_result is None:
            return
        tb = self.text_result._textbox
        try:
            if tb.tag_ranges("sel"):
                self._normalize_soap_selection_for_edit(tb)
                return
            line_no, col = self._parse_tk_index(tb.index("insert"))
            prefix_len = self._get_ts_prefix_len_at_line(tb, line_no)
            if prefix_len > 0 and col < prefix_len:
                tb.mark_set("insert", f"{line_no}.{prefix_len}")
        except Exception:
            pass

    def _on_soap_key_press(self, event):
        """SOAP 編集欄のタイムスタンプ接頭辞 (`[MM:SS]\\t`) を破損から守るキーボード編集ガード。"""
        if getattr(self, "_is_closing", False) or not hasattr(self, "text_result"):
            return None
        state = int(getattr(event, "state", 0) or 0)
        # Control / Alt 修飾ショートカットは TextEditingController 等へそのまま委ねる
        # ※Windows の Tcl/Tk では 0x0008 (Mod1Mask) は NumLock であり Alt (0x20000) ではないため除外しない
        alt_mask = 0x20000 if sys.platform == "win32" else (0x0008 | 0x20000)
        if (state & 0x0004) != 0 or (state & alt_mask) != 0:
            return None

        tb = self.text_result._textbox
        keysym = str(getattr(event, "keysym", "") or "")
        char = str(getattr(event, "char", "") or "")

        # 1. BackSpace ガード
        if keysym == "BackSpace":
            if tb.tag_ranges("sel"):
                if self._normalize_soap_selection_for_edit(tb):
                    self._delete_soap_range_atomic(tb, "sel.first", "sel.last")
                return "break"
            line_no, col = self._parse_tk_index(tb.index("insert"))
            prefix_len = self._get_ts_prefix_len_at_line(tb, line_no)
            if prefix_len > 0 and col <= prefix_len:
                if col < prefix_len:
                    # 接頭辞内部 ([02:37] の途中) は破損防止のため壁として抑止
                    return "break"
                line_text = tb.get(f"{line_no}.0", f"{line_no}.end")
                body = line_text[prefix_len:]
                if line_no > 1:
                    prev_text = tb.get(f"{line_no - 1}.0", f"{line_no - 1}.end")
                    if prev_text == "" and body != "":
                        # 直前が空行で現在行に本文あり -> 空行のみ削除してタイムスタンプごと 1 行上へ詰める
                        self._delete_soap_range_atomic(tb, f"{line_no - 1}.0", f"{line_no}.0")
                    else:
                        # 直前行に文字がある（または現在行が空） -> 直前改行＋[MM:SS]\t を 1 塊で削除して結合（Ctrl+Z 1 回で復元可）
                        self._delete_soap_range_atomic(tb, f"{line_no - 1}.end", f"{line_no}.{prefix_len}")
                    return "break"
                # 1 行目の本文先頭: 本文が空なら接頭辞ごと削除、本文ありなら通常エディタ同様に先頭停止
                if body == "":
                    if tb.compare("1.end", "<", "end-1c"):
                        self._delete_soap_range_atomic(tb, "1.0", "2.0")
                    else:
                        self._delete_soap_range_atomic(tb, "1.0", "1.end")
                return "break"
            return None

        # 2. Delete ガード（BackSpace と対称な結合挙動）
        if keysym == "Delete":
            if tb.tag_ranges("sel"):
                if self._normalize_soap_selection_for_edit(tb):
                    self._delete_soap_range_atomic(tb, "sel.first", "sel.last")
                return "break"
            line_no, col = self._parse_tk_index(tb.index("insert"))
            line_text = tb.get(f"{line_no}.0", f"{line_no}.end")
            prefix_len = self._get_ts_prefix_len_at_line(tb, line_no)
            if prefix_len > 0 and col < prefix_len:
                return "break"
            # 行末で Delete -> 次行がタイムスタンプ行なら空行詰めまたは \n[MM:SS]\t 一括削除で安全に結合
            if col >= len(line_text) and tb.compare(f"{line_no}.end", "<", "end-1c"):
                next_prefix = self._get_ts_prefix_len_at_line(tb, line_no + 1)
                if next_prefix > 0:
                    if line_text == "":
                        # 現在行が空行 -> 空行のみ消して次行をタイムスタンプごと引き上げる
                        self._delete_soap_range_atomic(tb, f"{line_no}.0", f"{line_no + 1}.0")
                    else:
                        # 現在行に文字あり -> \n[MM:SS]\t を 1 塊で削除して次行本文を結合（Ctrl+Z 1 回で復元可）
                        self._delete_soap_range_atomic(tb, f"{line_no}.end", f"{line_no + 1}.{next_prefix}")
                    return "break"
            return None

        # 3. ナビゲーション・修飾キー等はそのまま通す
        if keysym in self._NON_EDIT_KEYSYMS:
            return None

        # 4. 通常文字入力・Enter・Tab・日本語 IME 入力開始時
        is_edit_key = (
            keysym in ("Return", "KP_Enter", "Tab", "space", "??")
            or (len(char) > 0 and ord(char[0]) >= 32)
        )
        if not is_edit_key:
            return None

        if tb.tag_ranges("sel"):
            self._normalize_soap_selection_for_edit(tb)
            return None

        line_no, col = self._parse_tk_index(tb.index("insert"))
        prefix_len = self._get_ts_prefix_len_at_line(tb, line_no)
        if prefix_len > 0 and col < prefix_len:
            tb.mark_set("insert", f"{line_no}.{prefix_len}")
        return None

    def _on_soap_text_modified(self) -> None:
        """右クリック貼り付け・切り取り・Undo/Redo・原子削除後に未コピー状態とタイムスタンプ装飾を即時更新する。"""
        if getattr(self, "_is_closing", False):
            return
        self._sync_displayed_soap_edit_state(mark_non_cached_unsaved=True)
        try:
            if hasattr(self, "text_result") and self.text_result is not None:
                tb = self.text_result._textbox
                content = self.text_result.get("1.0", "end-1c")
                if content.strip() and content.strip() != INITIAL_CREDO_TEXT.strip():
                    self._apply_soap_timestamp_tags(tb, content)
                else:
                    tb.tag_remove("ts_line", "1.0", "end")
                    tb.tag_remove("ts_body_indent", "1.0", "end")
                    tb.tag_remove("ts_link", "1.0", "end")
                    self._update_ts_margin_rule(visible=False)
        except Exception:
            pass
        self._on_soap_text_key_release()

    def _on_soap_text_key_release(self, _event=None):
        """医師による SOAP テキスト編集後にデバウンス付きで要確認ハイライトを再適用する"""
        if getattr(self, "_is_closing", False):
            return
        self._sync_displayed_soap_edit_state(mark_non_cached_unsaved=False)
        if self._highlight_after_id:
            try:
                self.after_cancel(self._highlight_after_id)
            except Exception:
                pass
            self._highlight_after_id = None
        self._highlight_after_id = self.after(200, self._run_debounced_soap_highlights)

    def _run_debounced_soap_highlights(self):
        self._highlight_after_id = None
        if not getattr(self, "_is_closing", False):
            self._apply_soap_highlights()

    def _get_active_timestamp_context(self) -> tuple[Optional[str], dict[str, float], bool]:
        """現在右ペインに表示中の SOAP に紐づく `(元音声パス, timestamp_map, is_external)` を返す。"""
        cache = getattr(self, "session_soap_cache", None)
        disp_path = getattr(self, "_displayed_soap_filepath", None)
        if cache is not None and disp_path:
            entry = cache.get(disp_path)
            if entry is not None and entry.timestamp_map:
                return entry.filepath, dict(entry.timestamp_map), bool(entry.is_external)
        ext_path = getattr(self, "_external_soap_filepath", None)
        ext_map = getattr(self, "_external_soap_timestamp_map", None)
        if ext_path and isinstance(ext_map, dict) and ext_map:
            return ext_path, dict(ext_map), True
        return None, {}, False

    def _get_active_timestamp_map(self) -> dict[str, float]:
        """現在右ペインに表示中の SOAP に紐づくタイムスタンプ対応表を返す。"""
        _, ts_map, _ = self._get_active_timestamp_context()
        return ts_map

    @staticmethod
    def _compute_timestamp_layout(tb: tk.Text, max_ts_chars: int = 7) -> tuple[int, int]:
        """現在フォント・DPI スケーリングに応じた `(indent_px, rule_x)` を動的計測する。

        - `rule_x`: `[MM:SS]` 右端と本文開始位置の中間に配置する 1px 縦罫線の X 座標
        - `indent_px`: タブストップ (`tabs`) および折り返し・見出し揃え (`lmargin1`/`lmargin2`) の幅
        """
        sample = "[000:00]" if max_ts_chars >= 8 else "[00:00]"
        try:
            pad_x = int(tb.cget("padx") or 0) + int(tb.cget("borderwidth") or 0)
        except Exception:
            pad_x = 0
        try:
            f = tkfont.Font(font=tb.cget("font"))
            ts_w = int(f.measure(sample))
            if ts_w > 0:
                gap_left = max(6, round(ts_w * 0.16))
                gap_right = max(8, round(ts_w * 0.20))
                rule_x = pad_x + ts_w + gap_left
                indent_px = ts_w + gap_left + 1 + gap_right
                return max(56, indent_px), max(40, rule_x)
        except Exception:
            pass
        if max_ts_chars >= 8:
            return 78, pad_x + 67
        return 68, pad_x + 57

    def _update_ts_margin_rule(self, *, visible: bool, rule_x: Optional[int] = None) -> None:
        """タイムスタンプ境界の 1px 縦罫線オーバーレイの表示状態・位置・テーマ色を更新する。"""
        rule = getattr(self, "_ts_margin_rule", None)
        if rule is None:
            return
        try:
            rule.configure(bg=ui_theme.resolve_color(ui_theme.SOAP_TIMESTAMP_SEP))
            if visible:
                x_pos = rule_x if rule_x is not None else getattr(self, "_last_ts_rule_x", 57)
                rule.place(x=x_pos, rely=0.0, width=1, relheight=1.0)
                rule.lift()
            else:
                rule.place_forget()
        except Exception:
            pass

    def _configure_soap_timestamp_tags(self, tb: tk.Text, *, indent_px: int = 68) -> None:
        """タイムスタンプ行（接頭辞のみ上書き）・全体右揃えベース・リンクのタグ配色と優先度を設定する。"""
        tb.tag_configure("ts_body_indent", lmargin1=indent_px, lmargin2=indent_px)
        tb.tag_configure("ts_line", tabs=(indent_px,), lmargin1=0, lmargin2=indent_px)
        tb.tag_configure(
            "ts_link",
            foreground=ui_theme.resolve_color(ui_theme.SOAP_TIMESTAMP_LINK),
            underline=True,
        )
        tb.tag_raise("ts_line", "ts_body_indent")
        tb.tag_raise("ts_link", "ts_line")

    def _apply_soap_timestamp_tags(self, tb: tk.Text, content: str) -> int:
        """SOAP テキストの行頭 `[MM:SS]\\t` へ左揃えハンギングインデント・クリックリンク・1px 縦罫線を適用する。

        タイムスタンプ付き SOAP を表示している間は、全体（`1.0 .. end`・改行文字含む）へ
        `ts_body_indent`（`lmargin1=lmargin2=indent_px`）を敷き、タイムスタンプ行の接頭辞
        `[MM:SS]\\t` のみへ上位タグ `ts_line` を重ねる。これにより改行直後の空行・途中改行・
        日本語 IME 入力開始時も 0ms で縦線の右側に揃い、ちらつきが発生しない。
        タイムスタンプを含まない SOAP（Gemini 経路やモード B 即時削除時）では縦罫線・左余白とも非表示にする。
        """
        tb.tag_remove("ts_line", "1.0", "end")
        tb.tag_remove("ts_body_indent", "1.0", "end")
        tb.tag_remove("ts_link", "1.0", "end")

        lines = content.split("\n")
        matched_rows: list[tuple[int, str, int, int, int]] = []
        max_ts_chars = 7
        for line_no, line in enumerate(lines, start=1):
            m = RE_DISPLAY_TS_LINE.match(line)
            if not m:
                continue
            ts_label = m.group(1)
            if len(ts_label) > max_ts_chars:
                max_ts_chars = len(ts_label)
            matched_rows.append((line_no, ts_label, m.start(1), m.end(1), m.end()))

        indent_px, rule_x = self._compute_timestamp_layout(tb, max_ts_chars=max_ts_chars)
        self._last_ts_indent_px = indent_px
        self._last_ts_rule_x = rule_x
        self._configure_soap_timestamp_tags(tb, indent_px=indent_px)

        if not matched_rows:
            self._update_ts_margin_rule(visible=False)
            try:
                tb.configure(cursor="xterm")
            except Exception:
                pass
            return 0

        # 全文（改行文字含む）へベース右揃えを敷き、改行・IME 入力時も 0ms で右側へ揃える
        tb.tag_add("ts_body_indent", "1.0", "end")

        active_ts_map = self._get_active_timestamp_map()
        link_count = 0
        for line_no, ts_label, ts_start, ts_end, prefix_end in matched_rows:
            # 接頭辞 `[MM:SS]\t` のみに上位タグ ts_line を付与（本文途中での Enter が ts_line を引き継がない）
            tb.tag_add("ts_line", f"{line_no}.0", f"{line_no}.{prefix_end}")
            if ts_label in active_ts_map:
                tb.tag_add("ts_link", f"{line_no}.{ts_start}", f"{line_no}.{ts_end}")
                link_count += 1

        self._update_ts_margin_rule(visible=True, rule_x=rule_x)
        try:
            tb.tag_raise("sel")
        except Exception:
            pass
        return link_count

    def _on_ts_link_enter(self, _event=None):
        try:
            self.text_result._textbox.configure(cursor="hand2")
        except Exception:
            pass

    def _on_ts_link_leave(self, _event=None):
        try:
            self.text_result._textbox.configure(cursor="xterm")
        except Exception:
            pass

    def _extract_ts_label_at_xy(self, x: int, y: int) -> Optional[str]:
        """マウス座標 `(x, y)` の直下に `ts_link` タグがある場合、その `[MM:SS]` 文字列を返す。"""
        if not hasattr(self, "text_result") or self.text_result is None:
            return None
        tb = self.text_result._textbox
        try:
            idx = tb.index(f"@{x},{y}")
            if "ts_link" not in tb.tag_names(idx):
                return None
            rng = tb.tag_prevrange("ts_link", f"{idx}+1c")
            if not rng or len(rng) != 2:
                return None
            start_idx, end_idx = rng
            if tb.compare(idx, "<", start_idx) or tb.compare(idx, ">=", end_idx):
                return None
            return str(tb.get(start_idx, end_idx))
        except Exception:
            return None

    def _on_soap_mouse_press(self, event):
        """タイムスタンプ上の左押下位置を記録（ドラッグ範囲選択と単クリック再生を切り分け）。"""
        ts_label = self._extract_ts_label_at_xy(event.x, event.y)
        if ts_label:
            self._ts_press_info = (int(event.x), int(event.y), ts_label)
        else:
            self._ts_press_info = None

    def _on_soap_mouse_release(self, event):
        """移動量 4px 以内かつ選択範囲が空の単クリック時のみタイムスタンプ再生を発火する。"""
        press = getattr(self, "_ts_press_info", None)
        self._ts_press_info = None
        if not press:
            return
        px, py, ts_label = press
        if abs(int(event.x) - px) > 4 or abs(int(event.y) - py) > 4:
            return
        try:
            tb = self.text_result._textbox
            if tb.tag_ranges("sel"):
                return
        except Exception:
            return
        release_label = self._extract_ts_label_at_xy(event.x, event.y)
        if release_label != ts_label:
            return
        self._on_timestamp_clicked(ts_label)

    def _on_timestamp_clicked(self, ts_label: str) -> bool:
        """タイムスタンプクリック時に、現在表示中の SOAP に紐づく元録音の該当付近（1.5 秒手前）を再生する。"""
        if getattr(self, "is_recording", False) or getattr(self, "is_sending", False):
            self.set_status("録音中・送信中はタイムスタンプ再生できません", level="warning")
            return False

        target_path, active_ts_map, is_ext = self._get_active_timestamp_context()
        if not target_path or ts_label not in active_ts_map:
            self.set_status("このタイムスタンプに紐づく再生情報が見つかりません", level="warning")
            return False

        if not os.path.exists(target_path):
            self.set_status(
                "このカルテ下書きに紐づく元の音声ファイルはすでに削除されているため再生できません",
                level="warning",
            )
            ctk_messagebox.show_warning(
                "音声ファイル不在",
                "このカルテ下書きに紐づく元の録音ファイルはすでに削除または移動されているため再生できません。",
                parent=self,
            )
            return False

        # 患者取り違え防止: 内部録音の場合は必ず表示中 SOAP の元録音へ一覧選択を戻してから再生する
        if not is_ext:
            self._select_listbox_entry_by_filepath(target_path, trigger_select=False)

        raw_sec = float(active_ts_map[ts_label])
        start_sec = max(0.0, raw_sec - 1.5)
        started = self.play_from_seconds(start_sec, filepath=target_path)
        if started:
            self.set_status(
                f"▶ {ts_label} 付近（{self._format_seconds(start_sec)}～）から再生中: {os.path.basename(target_path)}",
                level="normal",
            )
        return bool(started)

    def _apply_soap_highlights(self) -> int:
        """SOAP テキスト内の要確認箇所を2段階ハイライトし、件数バッジとタイムスタンプ装飾を更新する"""
        if vars(self).get("text_result") is None:
            return 0
        try:
            tb = self.text_result._textbox
            tb.tag_configure(
                "unclear_paren",
                background=ui_theme.resolve_color(ui_theme.SOAP_UNCLEAR_PAREN_BG),
                foreground=ui_theme.resolve_color(ui_theme.SOAP_UNCLEAR_PAREN_FG),
            )
            tb.tag_configure(
                "unclear_keyword",
                background=ui_theme.resolve_color(ui_theme.SOAP_UNCLEAR_KW_BG),
                foreground=ui_theme.resolve_color(ui_theme.SOAP_UNCLEAR_KW_FG),
            )
            tb.tag_remove("unclear_paren", "1.0", "end")
            tb.tag_remove("unclear_keyword", "1.0", "end")

            content = self.text_result.get("1.0", "end-1c")
            if not content.strip() or content.strip() == INITIAL_CREDO_TEXT.strip():
                tb.tag_remove("ts_line", "1.0", "end")
                tb.tag_remove("ts_body_indent", "1.0", "end")
                tb.tag_remove("ts_link", "1.0", "end")
                tb.configure(cursor="xterm")
                self._update_ts_margin_rule(visible=False)
                if hasattr(self, "lbl_unclear_badge"):
                    self.lbl_unclear_badge.configure(text="")
                return 0

            tb.tag_remove("initial_credo", "1.0", "end")
            tb.tag_remove("credo_acrostic", "1.0", "end")

            detected = find_unclear_highlight_spans(content)
            for s_idx, e_idx in offsets_to_tk_ranges(content, detected["paren"]):
                tb.tag_add("unclear_paren", s_idx, e_idx)
            for s_idx, e_idx in offsets_to_tk_ranges(content, detected["fallback"]):
                tb.tag_add("unclear_keyword", s_idx, e_idx)

            self._apply_soap_timestamp_tags(tb, content)

            total = detected["total_count"]
            if hasattr(self, "lbl_unclear_badge"):
                self.lbl_unclear_badge.configure(
                    text=f"⚠️ 要確認箇所: {total} 件" if total > 0 else ""
                )
            return total
        except Exception:
            return 0

    def _populate_mock_data(self, start_idx: int = 0):
        """旧版テスト互換用モックエントリ投入 ([ENV][MM:SS] タグ付き)"""
        mock_records = [
            "[TEST][00:05] 20261009_231256-20261009_231301_129666fa.wav",
            "[TEST][00:06] 20261009_231533-20261009_231539_c3c68c7c.wav",
            "[TEST][00:08] 20261009_231649-20261009_231657_38e7805d.wav",
            "[TEST][00:04] 20261009_233939-20261009_233943_fefab843.wav",
            "[TEST][00:05] 20261009_234053-20261009_234058_9b4e6a0d.wav",
            "[TEST][00:07] 20261010_001206-20261010_001213_cb8446c6.wav",
            "[TEST][00:05] 20261010_001323-20261010_001328_e49226cb.wav",
            "[TEST][00:06] 20261010_002016-20261010_002022_52ecde99.wav",
            "[TEST][00:08] 20261010_002030-20261010_002038_60da1ea7.wav",
            "[TEST][00:05] 20261010_002130-20261010_002135_60da1ea8.wav",
            "[TEST][00:09] 20261010_002200-20261010_002209_60da1ea9.wav",
            "[TEST][00:04] 20261010_002300-20261010_002304_60da1eaa.wav",
        ]
        if not hasattr(self, "_listbox_paths"):
            self._listbox_paths = []
        for item in mock_records[start_idx:]:
            self.listbox.insert("end", item)
            self._listbox_paths.append(self._extract_filepath_from_entry(item))
        self._populate_sample_soap()

    def _draw_status_indicator(self, fill_color: str, bg_color: str):
        """14px ベクター円ステータスインジケーターの描画 (18x18キャンバス内、上下左右2px余白で欠け防止)"""
        self.status_canvas.configure(bg=bg_color)
        self.status_canvas.delete("all")
        self.status_canvas.create_oval(
            2, 2, 16, 16,
            fill=fill_color,
            outline="",
            width=0,
        )

    def update_header(self, active_profile: Optional[Union[Profile, dict]] = None):
        """アクティブプロファイルに基づいてヘッダー表示・現在環境を更新"""
        if active_profile is not None:
            if isinstance(active_profile, dict):
                full_dict = {
                    "id": "active_preview",
                    "name": "プロファイル",
                    "environment": "TEST",
                    "provider": "google_ai_studio",
                    "model": DEFAULT_TEST_MODEL,
                    "region": "asia-northeast1",
                    "auth_type": "api_key",
                    "credential_ref": "",
                    "project_id": "",
                    "is_active": True,
                    "api_verification_status": "unset",
                }
                full_dict.update(active_profile)
                active_p = Profile(**full_dict)
            else:
                active_p = active_profile
        else:
            active_p = self.get_active_profile()

        # 状態別の表示設定 (14pxベクター円 + 状態テキスト)
        status_configs = {
            "verified": {
                "text": "テスト済",
                "icon": "●",
                "label_color": ui_theme.resolve_color(ui_theme.DOT_GREEN),
            },
            "mismatch": {
                "text": "別モデル動作中",
                "icon": "●",
                "label_color": ui_theme.resolve_color(ui_theme.DOT_PURPLE),
            },
            "unverified": {
                "text": "未検証",
                "icon": "●",
                "label_color": ui_theme.resolve_color(ui_theme.DOT_YELLOW),
            },
            "failed": {
                "text": "接続失敗",
                "icon": "●",
                "label_color": ui_theme.resolve_color(ui_theme.DOT_RED),
            },
            "unset": {
                "text": "未設定",
                "icon": "○",
                "label_color": ui_theme.resolve_color(ui_theme.DOT_GRAY),
            },
        }

        if not active_p:
            has_cfg_error = False
            if self.config_manager and hasattr(self.config_manager, "load_profiles_with_status"):
                _, st, _ = self.config_manager.load_profiles_with_status()
                if st in ("region_violation", "corrupt", "unsupported_version", "decrypt_error", "io_error"):
                    has_cfg_error = True

            self.current_env = "UNCONFIGURED"
            if has_cfg_error:
                info_text = "【接続設定エラー】 プロファイル設定に不正または破損が検知されました"
                sub_text = "※「AI接続設定」画面を開き、設定を修正・復旧してください"
                cfg = status_configs["failed"]
                bg_color = ui_theme.resolve_color(ui_theme.REC_BTN_READY_BG)
                border_col = ui_theme.resolve_color(ui_theme.TINT_RED_BORDER)
            else:
                info_text = "【接続先未設定】 プロファイルが未選択です"
                sub_text = "※「AI接続設定」画面を開き、接続先プロファイルを選択・設定してください"
                cfg = status_configs["unset"]
                bg_color = ui_theme.resolve_color(ui_theme.BG_DISABLED_SUBTLE)
                border_col = ui_theme.resolve_color(ui_theme.BORDER_MUTED)
            self.header_frame.configure(
                fg_color=bg_color,
                border_color=border_col,
                border_width=1,
            )
            self._draw_status_indicator(cfg["label_color"], bg_color)
            hint_col = ui_theme.resolve_color(ui_theme.TEXT_HINT)
            self.lbl_header_info.configure(text=info_text, text_color=hint_col)
            self.lbl_status_prefix.configure(text_color=hint_col)
            self.lbl_status_text.configure(text=cfg["text"], text_color=ui_theme.resolve_color(ui_theme.TEXT_PRIMARY))
            self.header_sub_label.configure(text=sub_text, text_color=hint_col)
            self.header_label.configure(text=f"{info_text} ｜ 状態: {cfg['icon']} {cfg['text']}\n{sub_text}")
            self.btn_test_send_keep.grid_remove()
            self.btn_send_external.grid_remove()
            self._update_record_button_state()
            return

        self.current_env = active_p.environment
        p_name = active_p.name
        if active_p.provider == "amivoice_bedrock":
            provider_name = "AmiVoice + Bedrock (国内ZDR)"
        elif active_p.provider == "vertex_ai":
            provider_name = "Vertex AI"
        else:
            provider_name = "Google AI Studio"
        model_name = active_p.model

        # 接続状態表示の判定 (旧版 gui.py L676-698 準拠)
        status_key = "unset"
        if active_p.provider == "google_ai_studio":
            key = None
            if active_p.credential_ref:
                try:
                    key = keyring.get_password(get_keyring_service_name(), active_p.credential_ref)
                except Exception:
                    key = None
            if not key:
                status_key = "unset"
            elif getattr(active_p, "api_verification_status", "unverified") == "verified":
                status_key = "verified"
            elif getattr(active_p, "api_verification_status", "unverified") == "failed":
                status_key = "failed"
            else:
                status_key = "unverified"
        elif active_p.provider == "amivoice_bedrock":
            stt_key = None
            llm_key = None
            if active_p.credential_ref:
                try:
                    store = ProfileCredentialStore(keyring_module=keyring)
                    stt_key = store.get_secret(active_p.credential_ref, CredentialSlot.STT)
                    llm_key = store.get_secret(active_p.credential_ref, CredentialSlot.LLM)
                except Exception:
                    stt_key = None
                    llm_key = None
            if stt_key:
                PrivacySanitizingFilter.register_secret(stt_key)
            if llm_key:
                PrivacySanitizingFilter.register_secret(llm_key)
            if not (stt_key and llm_key):
                status_key = "unset"
            elif getattr(active_p, "api_verification_status", "unverified") == "verified":
                status_key = "verified"
            elif getattr(active_p, "api_verification_status", "unverified") == "failed":
                status_key = "failed"
            else:
                status_key = "unverified"
        elif active_p.provider == "vertex_ai":
            if getattr(active_p, "api_verification_status", "unverified") == "verified":
                status_key = "verified"
            elif getattr(active_p, "api_verification_status", "unverified") == "failed":
                status_key = "failed"
            else:
                status_key = "unverified"

        cfg = status_configs.get(status_key, status_configs["unset"])
        match_status = getattr(active_p, "model_match_status", "") or ""
        last_actual = getattr(active_p, "last_actual_model", "") or ""
        if status_key == "verified" and match_status == "mismatch":
            cfg = status_configs["mismatch"]

        model_disp = model_name
        if status_key == "verified" and match_status == "mismatch" and last_actual:
            model_disp = f"{model_name} (実処理: {last_actual})"
        elif status_key == "verified" and match_status == "unconfirmed":
            model_disp = f"{model_name} (実処理: 未確認)"

        if self.current_env == "TEST":
            bg_color = ui_theme.resolve_color(ui_theme.ENV_TEST_BANNER_BG)
            main_color = ui_theme.resolve_color(ui_theme.TEXT_WARNING_DARK)
            border_col = ui_theme.resolve_color(ui_theme.ENV_TEST_BANNER_BORDER)
            region_str = f" ｜ リージョン: {active_p.region}" if (active_p.provider in ("vertex_ai", "amivoice_bedrock") and active_p.region) else ""
            info_text = f"【テスト環境】 プロファイル: {p_name} ｜ プロバイダー: {provider_name}{region_str} ｜ モデル: {model_disp}"
            sub_text = "※実患者データの送信は禁止されています（模擬音声のみ使用可）"
            self.header_frame.configure(
                fg_color=bg_color,
                border_color=border_col,
                border_width=1,
            )
            self._draw_status_indicator(cfg["label_color"], bg_color)
            self.lbl_header_info.configure(text=info_text, text_color=main_color)
            self.lbl_status_prefix.configure(text_color=main_color)
            self.lbl_status_text.configure(text=cfg["text"], text_color=ui_theme.resolve_color(ui_theme.TEXT_PRIMARY))
            self.header_sub_label.configure(text=sub_text, text_color=main_color)
            self.header_label.configure(text=f"{info_text} ｜ 状態: {cfg['icon']} {cfg['text']}\n{sub_text}")
            self.btn_test_send_keep.grid()
            self.btn_send_external.grid()
            if (
                not getattr(self, "is_sending", False)
                and not getattr(self, "is_recording", False)
                and not getattr(self, "is_playing", False)
            ):
                self._set_button_enabled(self.btn_test_send_keep, True, "test_send_keep")
                self._set_button_enabled(self.btn_send_external, True, "send_external")
        else:
            bg_color = ui_theme.resolve_color(ui_theme.ENV_PROD_BANNER_BG)
            main_color = ui_theme.resolve_color(ui_theme.ENV_PROD_BANNER_TEXT)
            border_col = ui_theme.resolve_color(ui_theme.ENV_PROD_BANNER_BORDER)
            region_str = f" ｜ リージョン: {active_p.region}" if active_p.region else ""
            info_text = f"【本番環境】 プロファイル: {p_name} ｜ プロバイダー: {provider_name}{region_str} ｜ モデル: {model_disp}"
            policy_obj = getattr(self, "retention_policy", None)
            if (
                policy_obj is not None
                and policy_obj.mode == AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT
            ):
                sub_text = "音声削除ポリシー: 送信後は一時保持（聞き直し可） ｜ 通常終了時に自動削除"
            else:
                sub_text = "音声削除ポリシー: SOAP受領時に音声自動削除 ｜ 終了時に残存本番音声の削除"
            self.header_frame.configure(
                fg_color=bg_color,
                border_color=border_col,
                border_width=1,
            )
            self._draw_status_indicator(cfg["label_color"], bg_color)
            self.lbl_header_info.configure(text=info_text, text_color=main_color)
            self.lbl_status_prefix.configure(text_color=main_color)
            self.lbl_status_text.configure(text=cfg["text"], text_color=ui_theme.resolve_color(ui_theme.TEXT_PRIMARY))
            self.header_sub_label.configure(text=sub_text, text_color=main_color)
            self.header_label.configure(text=f"{info_text} ｜ 状態: {cfg['icon']} {cfg['text']}\n{sub_text}")
            self.btn_test_send_keep.grid_remove()
            self.btn_send_external.grid_remove()
        self._update_record_button_state()
        self._sync_mini_gui()

    def _update_main_mic_display(self, settings_dict=None):
        """メイン画面左ペインのマイク情報インジケーター（14pxベクター円＋マイク名）を更新"""
        if not hasattr(self, "main_mic_canvas"):
            return
        if settings_dict is None and self.config_manager:
            try:
                settings_dict = self.config_manager.load_app_settings()
            except Exception:
                settings_dict = {}

        mic_name = settings_dict.get("input_device") if settings_dict else None
        host_api = settings_dict.get("input_hostapi") if settings_dict else None
        history = settings_dict.get("test_history", []) if settings_dict else []

        c_green = ui_theme.resolve_color(ui_theme.DOT_GREEN)
        c_yellow = ui_theme.resolve_color(ui_theme.DOT_YELLOW)
        c_red = ui_theme.resolve_color(ui_theme.DOT_RED)
        c_gray = ui_theme.resolve_color(ui_theme.DOT_GRAY)

        bg_col = ui_theme.resolve_color(ui_theme.BG_WINDOW)

        if not mic_name:
            disp_name = "(既定のマイク)"
            disp_api = "[システム規定]"
            dot_color = c_gray
        else:
            disp_name = mic_name
            disp_api = f"[{host_api}]" if host_api else ""

            dot_color = c_yellow
            for h in history:
                if h.get("name") == mic_name and (not host_api or h.get("hostapi") == host_api):
                    if h.get("status") == "verified":
                        dot_color = c_green
                    elif h.get("status") == "failed":
                        dot_color = c_red
                    break

        self.main_mic_canvas.configure(bg=bg_col)
        self.main_mic_canvas.delete("all")
        self.main_mic_canvas.create_oval(
            2, 2, 16, 16,
            fill=dot_color,
            outline="",
            width=0,
        )
        self.lbl_main_mic_name.configure(text=disp_name)
        if hasattr(self, "lbl_main_mic_api"):
            self.lbl_main_mic_api.configure(text=disp_api)

    # ------------------------------------------------------------------
    # 録音イベント
    # ------------------------------------------------------------------
    def _get_audio_duration_seconds(self, full_path: str) -> float:
        """音声ファイル (`.mesaenc` / 旧 `.wav`) の再生長（秒）を安全に取得する。"""
        if not full_path or not os.path.exists(full_path):
            return 0.0
        cached = getattr(self, "_record_duration_map", {}).get(full_path)
        if cached is not None and cached >= 0.0:
            return float(cached)
        if full_path.lower().endswith(MESAENC_EXTENSION):
            dek_store = getattr(self, "dek_store", None)
            if dek_store is not None:
                try:
                    info = inspect_mesaenc_file(full_path, dek_store)
                    if info.duration_sec >= 0.0:
                        if hasattr(self, "_record_duration_map"):
                            self._record_duration_map[full_path] = info.duration_sec
                        return info.duration_sec
                except Exception:
                    pass
            return 0.0
        try:
            with wave.open(full_path, "rb") as wf:
                sr = wf.getframerate()
                frames = wf.getnframes()
                return frames / float(sr) if sr > 0 else 0.0
        except Exception:
            return 0.0

    def _on_listbox_select(self, event=None, *, allow_soap_switch: bool = True):
        if getattr(self, "_suppress_listbox_select", False):
            return
        selection = self.listbox.curselection()
        if not selection:
            return
        entry_text = self.listbox.get(selection[0])
        full_path = self._extract_filepath_from_entry(entry_text)

        cache = getattr(self, "session_soap_cache", None)
        target_entry = cache.get(full_path) if (cache is not None and full_path) else None
        cur_disp_key = normalize_cache_key(getattr(self, "_displayed_soap_filepath", None) or "")
        target_key = normalize_cache_key(full_path)

        # ユーザー操作で別の「送信済 / コピー済」録音を選択した場合のみ右ペインを切り替える
        # （一覧の自動再同期では allow_soap_switch=False とし、表示中の SOAP 下書きを保護）
        if allow_soap_switch and target_entry is not None and target_key and target_key != cur_disp_key:
            self._sync_displayed_soap_to_cache(mark_unsaved_if_changed=False)
            if getattr(self, "has_unsaved_soap", False):
                cur_cached = bool(
                    cache is not None
                    and getattr(self, "_displayed_soap_filepath", None)
                    and cache.contains(self._displayed_soap_filepath)
                )
                if cur_cached:
                    switch_msg = (
                        "現在表示中のカルテ下書きがまだクリップボードにコピーされていません。\n\n"
                        "切り替えても、元のカルテ下書き（編集内容を含む）はアプリ終了までメモリ上に保持されており、"
                        "録音一覧から再選択して戻ることができます。\n\n"
                        "選択した録音のカルテ下書きへ切り替えますか？"
                    )
                else:
                    switch_msg = (
                        "現在表示中のカルテ下書きがまだクリップボードにコピーされていません。\n\n"
                        "このまま別の録音のカルテ下書きへ切り替えると、現在表示中の内容は失われます。\n\n"
                        "切り替えてもよろしいですか？"
                    )
                confirmed = ctk_messagebox.ask_yes_no(
                    "未コピーカルテの切り替え確認",
                    switch_msg,
                    parent=self,
                    yes_text="切り替える",
                    no_text="戻る",
                )
                if not confirmed:
                    prev_path = getattr(self, "_last_selected_record_path", None) or getattr(self, "_displayed_soap_filepath", None)
                    if prev_path:
                        self._select_listbox_entry_by_filepath(prev_path, trigger_select=False)
                    self.set_status("カルテ下書きの切り替えをキャンセルしました", level="normal")
                    return
            self._display_session_soap_entry(target_entry)

        self.selected_record = entry_text
        self._last_selected_record_path = full_path
        self.set_status(f"選択中: {self.selected_record}", level="normal")
        if not self.is_playing:
            if full_path and os.path.exists(full_path):
                dur = self._get_audio_duration_seconds(full_path)
                self.playback_duration = dur
                if hasattr(self, "lbl_playback_time"):
                    self.lbl_playback_time.configure(
                        text=f"00:00 / {self._format_seconds(dur)}"
                    )
                if hasattr(self, "seek_slider"):
                    self.seek_slider.set(0.0)
                self.playback_offset_seconds = 0.0

    def _show_connection_unverified_warning_modal(self, status: str, callback_on_proceed: callable, active_profile=None):
        """接続テスト未実施・失敗時の警告モーダル (3つの選択肢)"""
        if _is_test_automation_mode():
            callback_on_proceed()
            return

        top = ctk.CTkToplevel(self)
        top.title("AI接続テスト未実施の警告")
        top.geometry("580x320")
        top.resizable(False, False)
        top.configure(fg_color=ui_theme.BG_WINDOW)
        top.transient(self)
        if getattr(sys, "frozen", False) or not os.environ.get("MESA_TEST_MODE"):
            try:
                top.grab_set()
            except Exception:
                pass

        st_text = "未検証" if status in ("unset", "unverified") else "前回失敗"

        # 接続先・環境の名称を安全に解決 (TEST/PRODをテスト環境/本番環境として表示)
        prof_display = "Google AI Studio（テスト環境）"
        if active_profile:
            prov = getattr(active_profile, "provider", "google_ai_studio")
            if prov == "amivoice_bedrock":
                prov_name = "AmiVoice + Amazon Bedrock"
            elif prov == "vertex_ai":
                prov_name = "Vertex AI"
            else:
                prov_name = "Google AI Studio"
            env = getattr(active_profile, "environment", "TEST")
            env_name = "本番環境" if env == "PRODUCTION" else "テスト環境"
            prof_display = f"{prov_name}（{env_name}）"

        ctk.CTkLabel(
            top,
            text=f"⚠️ AI接続状態が未確認です (状態: {st_text})",
            font=app_font(size=14, weight="bold"),
            text_color=ui_theme.TEXT_WARNING,
        ).pack(padx=16, pady=(18, 8))

        ctk.CTkLabel(
            top,
            text=(
                f"選択されている接続先「{prof_display}」は、接続テストによる疎通確認が行われていません。\n"
                f"（現在の状態: {st_text}）\n\n"
                "接続設定に誤りがある場合、録音後にSOAP生成が失敗する可能性があります。\n"
                "※ 訪問先等でオフラインの場合でも「注意して録音を続ける」を選択すれば\n"
                "ローカル録音を行うことができます。"
            ),
            font=app_font(size=13),
            justify="center",
        ).pack(padx=16, pady=4)

        btn_f = ctk.CTkFrame(top, fg_color="transparent")
        btn_f.pack(pady=(20, 12))

        def on_check_settings():
            top.grab_release()
            top.destroy()
            self._on_open_profile_dialog()

        def on_cancel():
            top.grab_release()
            top.destroy()
            self.set_status("録音中止: 接続設定確認のため録音を中止しました", level="warning")

        top.protocol("WM_DELETE_WINDOW", on_cancel)

        def on_proceed_anyway():
            top.grab_release()
            top.destroy()
            callback_on_proceed()

        ctk.CTkButton(
            btn_f,
            text="接続設定を確認する",
            width=140,
            height=36,
            fg_color=ui_theme.BTN_PRIMARY_DARK_BG,
            hover_color=ui_theme.BTN_PRIMARY_DARK_HOVER,
            text_color=ui_theme.BTN_PRIMARY_TEXT,
            border_color=ui_theme.BTN_PRIMARY_BORDER,
            border_width=1,
            font=app_font(size=11, weight="bold"),
            command=on_check_settings,
        ).pack(side="left", padx=6)

        ctk.CTkButton(
            btn_f,
            text="録音を中止する",
            width=120,
            height=36,
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_STRONG,
            border_width=1,
            font=app_font(size=11, weight="bold"),
            command=on_cancel,
        ).pack(side="left", padx=6)

        ctk.CTkButton(
            btn_f,
            text="注意して録音を続ける",
            width=160,
            height=36,
            fg_color=ui_theme.BTN_ORANGE_BG,
            hover_color=ui_theme.BTN_ORANGE_HOVER,
            text_color=ui_theme.BTN_ORANGE_TEXT,
            border_color=ui_theme.BTN_ORANGE_BORDER,
            border_width=1,
            font=app_font(size=11, weight="bold"),
            command=on_proceed_anyway,
        ).pack(side="left", padx=6)

    def _show_error_dialog(self, title: str, message: str):
        if _is_test_automation_mode():
            from unittest.mock import Mock
            if isinstance(messagebox.showerror, Mock):
                messagebox.showerror(title, message)
                return
        ctk_messagebox.show_error(title, message, parent=self)

    def _check_recording_readiness(self) -> tuple[bool, str, str, str]:
        """
        録音開始前の前提条件（設定・環境・鍵・必須項目）を検査。
        戻り値: (is_ready, error_title, error_message, error_status)
        """
        # 1. profiles.dat の整合性・読み込み確認
        profiles_status = "ok"
        profiles_err_detail = ""
        if self.config_manager and hasattr(self.config_manager, "load_profiles_with_status"):
            _, st, details = self.config_manager.load_profiles_with_status()
            profiles_status = st
            profiles_err_detail = PrivacySanitizingFilter.sanitize_text(str(details.get("error", "")))

        if profiles_status not in ("ok", "legacy_valid"):
            msg_map = {
                "not_found": "接続設定ファイル (profiles.dat) が見つかりません。",
                "corrupt": f"プロファイル設定ファイル (profiles.dat) の破損が検知されました。\n詳細: {profiles_err_detail}",
                "unsupported_version": f"プロファイル設定ファイル (profiles.dat) のバージョンが未対応です。\n詳細: {profiles_err_detail}",
                "decrypt_error": f"プロファイル設定ファイル (profiles.dat) の DPAPI 復号に失敗しました（Windowsユーザーまたは資格情報環境を確認してください）。\n詳細: {profiles_err_detail}",
                "io_error": f"プロファイル設定ファイル (profiles.dat) の読み込みで I/O エラーが発生しました。\n詳細: {profiles_err_detail}",
                "region_violation": "プロファイル設定内に本番環境の国内リージョン違反が含まれています。",
                "empty": "接続プロファイルが1件も設定されていません。",
            }
            err_msg = msg_map.get(profiles_status, f"プロファイル設定ファイルの状態が不正です ({profiles_status})。")
            if profiles_status == "unsupported_version":
                from config_manager import MESA_OFFICIAL_HOMEPAGE_URL
                guidance_tail = (
                    "この設定ファイルはより新しいバージョンのMeSAで作成された可能性があります。\n"
                    f"最新版のMeSAをご利用ください。\n公式ホームページ: {MESA_OFFICIAL_HOMEPAGE_URL}"
                )
            else:
                guidance_tail = "「AI接続設定」画面を開き、設定を修復または作成してください。"
            return (
                False,
                "録音開始エラー (設定ファイル異常)",
                f"{err_msg}\n\n{guidance_tail}",
                f"録音拒否: プロファイル設定異常 ({profiles_status})",
            )

        # 2. 現在の環境判定およびアクティブプロファイルの整合性確認
        if self.current_env not in ("TEST", "PRODUCTION"):
            return (
                False,
                "録音開始エラー (接続環境未設定)",
                "現在の接続環境（テストまたは本番）が特定できません。\n"
                "プロファイルが選択されていないか、設定に問題があります。\n\n"
                "「AI接続設定」画面で接続先プロファイルを選択してください。",
                "録音拒否: 接続環境特定不能 (UNCONFIGURED)",
            )

        active_p = self.get_active_profile()
        if not active_p:
            return (
                False,
                "録音開始エラー (アクティブプロファイル未選択)",
                "アクティブな AI 接続プロファイルが選択されていません。\n\n"
                "「AI接続設定」画面を開き、使用するプロファイルを有効化してください。",
                "録音拒否: プロファイル未選択",
            )

        if active_p.environment != self.current_env:
            env_map = {"PRODUCTION": "本番", "TEST": "テスト"}
            p_env_jp = env_map.get(active_p.environment, active_p.environment)
            sys_env_jp = env_map.get(self.current_env, self.current_env)
            return (
                False,
                "録音開始エラー (環境不整合)",
                f"選択されたプロファイルの環境（{p_env_jp}）と、"
                f"現在のシステム環境（{sys_env_jp}）が一致しません。\n\n"
                "「AI接続設定」画面で設定を確認してください。",
                "録音拒否: 環境不整合",
            )

        # 3. 鍵管理ステータスの確認 (HEALTHY または RESTORED_FROM_BACKUP のみ録音許可)
        v_manager = self.__dict__.get("vault_manager")
        v_status = self.__dict__.get("vault_status")
        v_key = self.__dict__.get("active_key")
        v_info = self.__dict__.get("active_key_info")
        v_pending = self.__dict__.get("vault_pending_reason", KeyringPendingReason.NONE)

        # 既に健全な鍵がセットされている場合は保留なしと整合
        if v_manager and v_manager.is_transmission_permitted(v_status) and v_key and v_info:
            if v_pending != KeyringPendingReason.MARKER_SAVE_PENDING:
                v_pending = KeyringPendingReason.NONE

        vault_ok = (
            v_manager is not None
            and v_manager.is_transmission_permitted(v_status)
            and v_key is not None
            and v_info is not None
            and v_pending == KeyringPendingReason.NONE
        )
        if not vault_ok:
            st_val = getattr(self.vault_status, "value", str(getattr(self, "vault_status", "UNKNOWN")))
            return (
                False,
                "録音開始エラー (鍵管理障害)",
                f"音声署名鍵が利用できないため、録音を開始できません。\n"
                f"ステータス: {st_val}\n\n"
                "鍵が未初期化、消失、または資格情報マネージャーにアクセス障害が発生しています。\n"
                "安全のため新規録音はテスト・本番の両環境ともにブロックされています。",
                f"録音拒否: 鍵管理ステータス異常 ({st_val})",
            )

        # 4. 全環境共通: AI モデル名設定の事前検証
        if not active_p.model:
            return (
                False,
                "録音開始エラー (モデル未設定)",
                "AI モデル名が設定されていません。\n\n"
                "「AI接続設定」画面でモデルを選択または入力してください。",
                "録音拒否: モデル未設定",
            )

        # 5. 環境・プロバイダーに応じた必須項目およびローカル資格情報の事前検証 (オフライン検査)
        if self.current_env == "PRODUCTION":
            if active_p.provider == "vertex_ai":
                if active_p.auth_type != "adc":
                    return (
                        False,
                        "録音開始エラー (本番環境認証設定不正)",
                        f"Vertex AI の本番環境では ADC 認証のみが許可されています。\n現在の認証方式: {active_p.auth_type}",
                        "録音拒否: 本番認証設定不正",
                    )

                if active_p.region not in ("asia-northeast1", "asia-northeast2"):
                    return (
                        False,
                        "録音開始エラー (リージョン制限違反)",
                        "本番環境のリージョンは国内のみ許可されています。\n\n"
                        "国内リージョン：asia-northeast1：東京、asia-northeast2：大阪\n"
                        f"現在の設定値: {active_p.region}",
                        "録音拒否: リージョン制限違反",
                    )
            elif active_p.provider == "amivoice_bedrock":
                if active_p.auth_type != "dual_api_key":
                    return (
                        False,
                        "録音開始エラー (本番環境認証設定不正)",
                        f"AmiVoice + Amazon Bedrock では2鍵APIキー認証のみが許可されています。\n現在の認証方式: {active_p.auth_type}",
                        "録音拒否: 本番認証設定不正",
                    )
                if active_p.region != "ap-northeast-1":
                    return (
                        False,
                        "録音開始エラー (リージョン制限違反)",
                        "本番環境の AmiVoice + Amazon Bedrock は東京リージョン (ap-northeast-1) のみ許可されています。\n"
                        f"現在の設定値: {active_p.region}",
                        "録音拒否: リージョン制限違反",
                    )
                if not str(active_p.model or "").strip().startswith("jp."):
                    return (
                        False,
                        "録音開始エラー (モデル制限違反)",
                        "本番環境の Amazon Bedrock モデルは国内推論プロファイル (jp.*) のみ許可されています。\n"
                        f"現在の設定値: {active_p.model}",
                        "録音拒否: モデル制限違反",
                    )
            else:
                return (
                    False,
                    "録音開始エラー (本番環境設定不正)",
                    "本番環境では AmiVoice + Amazon Bedrock または Vertex AI のみが許可されています。\n"
                    f"現在のプロバイダー: {active_p.provider}\n\n"
                    "「AI接続設定」画面で本番対応プロバイダーに変更してください。",
                    "録音拒否: 本番プロバイダー不正",
                )

        # プロバイダー別の検証
        if active_p.provider == "vertex_ai":
            if not active_p.project_id:
                return (
                    False,
                    "録音開始エラー (プロジェクトID未設定)",
                    "Vertex AI では Google Cloud プロジェクトID の設定が必須です。\n\n"
                    "「AI接続設定」画面でプロジェクトIDを入力してください。",
                    "録音拒否: プロジェクトID未設定",
                )
        elif active_p.provider == "amivoice_bedrock":
            if active_p.region != "ap-northeast-1":
                return (
                    False,
                    "録音開始エラー (リージョン制限違反)",
                    "AmiVoice + Amazon Bedrock のリージョンは東京 (ap-northeast-1) 固定です。\n"
                    f"現在の設定値: {active_p.region}",
                    "録音拒否: リージョン制限違反",
                )
            if not str(active_p.model or "").strip().startswith("jp."):
                return (
                    False,
                    "録音開始エラー (モデル制限違反)",
                    "Amazon Bedrock のモデルは国内推論プロファイル (jp.*) のみ許可されています。\n"
                    f"現在の設定値: {active_p.model}",
                    "録音拒否: モデル制限違反",
                )
            ref = active_p.credential_ref
            has_stt = False
            has_llm = False
            if ref:
                try:
                    import keyring
                    store = ProfileCredentialStore(keyring_module=keyring)
                    has_stt = store.has_secret(ref, CredentialSlot.STT)
                    has_llm = store.has_secret(ref, CredentialSlot.LLM)
                except Exception:
                    has_stt = False
                    has_llm = False
            if not (has_stt and has_llm):
                return (
                    False,
                    "録音開始エラー (APIキー未設定)",
                    "AmiVoice + Amazon Bedrock に必要な2種類の API キー（AmiVoice / Amazon Bedrock）が設定されていません。\n\n"
                    "「AI接続設定」画面を開き、両方の API キーを入力・保存してください。",
                    "録音拒否: APIキー未設定",
                )
        elif active_p.provider == "google_ai_studio":
            ref = active_p.credential_ref
            if not ref:
                return (
                    False,
                    "録音開始エラー (APIキー未設定)",
                    "テスト環境(Google AI Studio)に必要な API キーが設定されていません。\n\n"
                    "「AI接続設定」画面を開き、API キーを入力・保存してください。",
                    "録音拒否: APIキー未設定",
                )

        return (True, "", "", "")

    _BUTTON_ENABLED_STYLES = {
        "open_minigui": {
            "fg_color": ui_theme.BG_SURFACE_SUBTLE,
            "hover_color": ui_theme.BG_HOVER_LIGHT,
            "text_color": ui_theme.TEXT_SUBTITLE,
            "border_color": ui_theme.BORDER_INPUT,
            "border_width": 1,
        },
        "stop_record": {
            "fg_color": ui_theme.BG_TRACK_MUTED,
            "hover_color": ui_theme.BG_HOVER_SOFT,
            "text_color": ui_theme.TEXT_PRIMARY,
            "border_color": ui_theme.BORDER_DARK_BTN,
            "border_width": 2,
        },
        "play_selected": {
            "fg_color": ui_theme.BG_SURFACE_SUBTLE,
            "hover_color": ui_theme.BG_HOVER_LIGHT,
            "text_color": ui_theme.TEXT_PRIMARY,
            "border_color": ui_theme.BORDER_SLATE,
            "border_width": 1,
        },
        "stop_playback": {
            "fg_color": ui_theme.BG_SURFACE_SUBTLE,
            "hover_color": ui_theme.BG_HOVER_LIGHT,
            "text_color": ui_theme.TEXT_PRIMARY,
            "border_color": ui_theme.BORDER_SLATE,
            "border_width": 1,
        },
        "delete_selected": {
            "fg_color": ui_theme.REC_BTN_READY_BG,
            "hover_color": ui_theme.REC_BTN_READY_HOVER,
            "text_color": ui_theme.BTN_DELETE_TEXT,
            "border_color": ui_theme.REC_BTN_READY_BORDER,
            "border_width": 1,
        },
        "send_selected": {
            "fg_color": ui_theme.BTN_PRIMARY_BG,
            "hover_color": ui_theme.BTN_PRIMARY_HOVER,
            "text_color": ui_theme.BTN_PRIMARY_TEXT,
            "border_color": ui_theme.BTN_PRIMARY_BORDER,
            "border_width": 2,
        },
        "cancel_send": {
            "fg_color": ui_theme.BTN_DANGER_BG,
            "hover_color": ui_theme.BTN_DANGER_HOVER,
            "text_color": ui_theme.BTN_DANGER_TEXT,
            "border_color": ui_theme.BTN_DANGER_BORDER,
            "border_width": 2,
        },
        "test_send_keep": {
            "fg_color": ui_theme.TINT_ORANGE_BG,
            "hover_color": ui_theme.TINT_ORANGE_HOVER,
            "text_color": ui_theme.TINT_ORANGE_TEXT,
            "border_color": ui_theme.TINT_ORANGE_BORDER,
            "border_width": 2,
        },
        "send_external": {
            "fg_color": ui_theme.TINT_TEAL_BG,
            "hover_color": ui_theme.TINT_TEAL_HOVER,
            "text_color": ui_theme.TINT_TEAL_TEXT,
            "border_color": ui_theme.TINT_TEAL_BORDER,
            "border_width": 2,
        },
        "copy": {
            "fg_color": ui_theme.BTN_SUCCESS_BG,
            "hover_color": ui_theme.BTN_SUCCESS_HOVER,
            "text_color": ui_theme.BTN_SUCCESS_TEXT,
            "border_color": ui_theme.BTN_SUCCESS_BORDER,
            "border_width": 2,
        },
        "settings": {
            "fg_color": ui_theme.BG_SURFACE_SUBTLE,
            "hover_color": ui_theme.BG_HOVER_LIGHT,
            "text_color": ui_theme.TEXT_PRIMARY,
            "border_color": ui_theme.BORDER_STRONG,
            "border_width": 2,
        },
    }

    def _set_button_enabled(self, button, enabled: bool, style_key: str, *, text: Optional[str] = None) -> None:
        """ボタンの有効／統一無効グレーアウトスタイルを切り替える"""
        if button is None:
            return
        style = self._BUTTON_ENABLED_STYLES.get(style_key, {})
        ui_theme.apply_button_state(button, enabled, text=text, **style)

    def _update_record_button_state(self):
        """録音準備状況に応じて録音ボタンの見た目（通常／録音不可）を更新"""
        if not hasattr(self, "btn_start_record"):
            return
        if (
            self.__dict__.get("is_recording", False)
            or self.__dict__.get("is_sending", False)
            or self.__dict__.get("is_playing", False)
        ):
            return

        is_ready, _, _, _ = self._check_recording_readiness()
        if is_ready:
            self.btn_start_record.configure(
                text="● 録音開始",
                fg_color=ui_theme.resolve_color(ui_theme.REC_BTN_READY_BG),
                hover_color=ui_theme.resolve_color(ui_theme.REC_BTN_READY_HOVER),
                text_color=ui_theme.resolve_color(ui_theme.REC_BTN_READY_TEXT),
                border_color=ui_theme.resolve_color(ui_theme.REC_BTN_READY_BORDER),
                border_width=2,
            )
        else:
            self.btn_start_record.configure(
                text="⚠️ 録音不可（クリックで確認）",
                fg_color=ui_theme.resolve_color(ui_theme.REC_BTN_UNAVAILABLE_BG),
                hover_color=ui_theme.resolve_color(ui_theme.REC_BTN_UNAVAILABLE_HOVER),
                text_color=ui_theme.resolve_color(ui_theme.REC_BTN_UNAVAILABLE_TEXT),
                border_color=ui_theme.resolve_color(ui_theme.REC_BTN_UNAVAILABLE_BORDER),
                border_width=2,
            )

    def _on_record_start(self):
        # 新規録音開始時は一覧へ録音を追加するだけで右ペインの SOAP を上書きしないため、
        # 未コピー SOAP が表示中でも警告や削除を行わずそのまま維持する
        # （上書きが生じる「送信時」「別録音切替時」「終了時」に確認を挟む設計）

        # 鍵保留状態のオンデマンド解決 (アップグレード・再発行・マーカー再保存)
        v_pending = self.__dict__.get("vault_pending_reason", KeyringPendingReason.NONE)
        v_manager = self.__dict__.get("vault_manager")
        v_status = self.__dict__.get("vault_status")
        v_key = self.__dict__.get("active_key")
        if v_manager and v_manager.is_transmission_permitted(v_status) and v_key:
            if v_pending != KeyringPendingReason.MARKER_SAVE_PENDING:
                v_pending = KeyringPendingReason.NONE
                self.vault_pending_reason = KeyringPendingReason.NONE

        resolvable_pending = (
            KeyringPendingReason.INITIAL_SETUP_REQUIRED,
            KeyringPendingReason.FEATURE_UPGRADE_REQUIRED,
            KeyringPendingReason.KEY_LOST_REISSUE_REQUIRED,
            KeyringPendingReason.MARKER_SAVE_PENDING,
        )
        if v_pending in resolvable_pending:
            resolved = self._handle_pending_vault_on_record_start()
            if not resolved:
                return

        is_ready, err_title, err_message, err_status = self._check_recording_readiness()
        if not is_ready:
            self._show_error_dialog(err_title, err_message)
            if err_status:
                self.set_status(err_status, level="error")
            return

        # 5. 接続テストステータスの確認 (未実施・失敗時は警告を表示して確認)
        active_p = self.get_active_profile()
        verif_status = getattr(active_p, "api_verification_status", "unset")
        if verif_status != "verified":
            self._show_connection_unverified_warning_modal(
                verif_status,
                callback_on_proceed=self._proceed_with_recording_start,
                active_profile=active_p,
            )
            return

        self._proceed_with_recording_start()

    def _proceed_with_recording_start(self):
        """事前チェック完了後の録音開始実処理"""
        # 保存されているマイク設定を取得
        mic_name = None
        host_api = None
        if self.config_manager:
            try:
                app_settings = self.config_manager.load_app_settings()
                mic_name = app_settings.get("input_device")
                host_api = app_settings.get("input_hostapi")
            except Exception as e:
                self.logger.warning(f"Error loading mic settings: {get_safe_error_summary(e)}")

        # 安全ガード: 本番アプリの録音経路では暗号化コンテナ (key_store) を必須とし、未暗号化 .wav へのフォールバックを禁止
        if isinstance(self.recorder, AudioRecorder) and not self.recorder.uses_encrypted_container:
            self.set_status("録音開始エラー: 暗号化鍵ストアが未設定のため録音を中止しました", level="error")
            self._show_error_dialog(
                "録音開始エラー",
                "ローカル音声暗号化ストアが初期化されていないため、安全のため録音を開始できません。",
            )
            return

        try:
            rec_kwargs = {
                "device_name": mic_name,
                "hostapi_name": host_api,
                "env": self.current_env,
                "key_info": self.active_key_info,
            }
            started = self.recorder.start_recording(**rec_kwargs)
            if not started:
                self.set_status("録音開始に失敗しました (既に録音中)", level="error")
                return
        except DeviceUnavailableError as e:
            safe_e = PrivacySanitizingFilter.sanitize_text(str(e))
            self.set_status(f"マイク接続エラー: {safe_e}", level="error")
            self._show_error_dialog(
                "マイク接続エラー",
                f"設定されている録音マイクが見つかりません:\n{safe_e}\n\n"
                "USB接続を確認するか、「🎤 マイク設定」画面でマイクを選択してください。",
            )
            return
        except Exception as e:
            safe_e = PrivacySanitizingFilter.sanitize_text(str(e))
            self.set_status(f"マイクエラー: {safe_e}", level="error")
            self._show_error_dialog(
                "録音開始エラー",
                f"録音マイクの初期化・開始に失敗しました:\n{safe_e}",
            )
            return

        self.is_recording = True
        self.logger.info("録音開始")
        ui_theme.apply_button_state(self.btn_start_record, False)
        self._set_button_enabled(self.btn_stop_record, True, "stop_record")
        self._set_button_enabled(self.btn_play_selected, False, "play_selected")
        self._set_button_enabled(self.btn_send_selected, False, "send_selected")
        if hasattr(self, "btn_delete_selected"):
            self._set_button_enabled(self.btn_delete_selected, False, "delete_selected")
        if hasattr(self, "btn_test_send_keep"):
            self._set_button_enabled(self.btn_test_send_keep, False, "test_send_keep")
        if hasattr(self, "btn_send_external"):
            self._set_button_enabled(self.btn_send_external, False, "send_external")
        for btn in getattr(self, "settings_buttons", []):
            self._set_button_enabled(btn, False, "settings")

        self.timer_seconds = 0
        self._silence_started_at = None
        self._last_vol_warning_state = "normal"
        self._last_volume_level = 0.0
        self._update_timer()
        self._poll_vu_queue()
        self._sync_mini_gui()
        self.set_status("● 録音中... (マイク入力受付中・オンザフライ暗号化記録中)", level="normal")

    def _on_record_stop(self):
        if not self.is_recording:
            return

        try:
            result = self.recorder.stop_recording(status=RecordingStatus.COMPLETED)
        except Exception as e:
            safe_e = PrivacySanitizingFilter.sanitize_text(str(e))
            self.set_status(f"録音停止エラー: {safe_e}", level="error")
            result = None

        self.is_recording = False
        dur = result.get("duration", 0.0) if result else 0.0
        self.logger.info(f"録音停止 (録音時間: {dur:.1f}秒)")
        self.btn_start_record.configure(state="normal")
        self._update_record_button_state()
        self._set_button_enabled(self.btn_stop_record, False, "stop_record")
        self._set_button_enabled(self.btn_play_selected, True, "play_selected")
        self._set_button_enabled(self.btn_send_selected, True, "send_selected")
        if hasattr(self, "btn_delete_selected"):
            self._set_button_enabled(self.btn_delete_selected, True, "delete_selected")
        if hasattr(self, "btn_test_send_keep"):
            self._set_button_enabled(self.btn_test_send_keep, self.current_env == "TEST", "test_send_keep")
        if hasattr(self, "btn_send_external"):
            self._set_button_enabled(self.btn_send_external, self.current_env == "TEST", "send_external")
        for btn in getattr(self, "settings_buttons", []):
            self._set_button_enabled(btn, True, "settings")

        if self.timer_after_id:
            self.after_cancel(self.timer_after_id)
            self.timer_after_id = None
        self.timer_seconds = 0
        self.lbl_timer.configure(text="00:00")
        if self.vu_after_id:
            self.after_cancel(self.vu_after_id)
            self.vu_after_id = None

        self.volume_bar.set(0.0)
        self._silence_started_at = None
        self._last_vol_warning_state = "normal"
        self._last_volume_level = 0.0
        self.lbl_volume_warning.configure(text="")

        if result:
            dur = result.get("duration", 0.0)
            fname = result["filename"]
            target_file = result.get("filepath") or os.path.join(self.records_dir, fname)
            env_tag = self.detect_env_from_filename(target_file, records_dir=self.records_dir)
            st_val = result.get("status") if isinstance(result, dict) else None
            is_mesaenc_file = fname.lower().endswith(MESAENC_EXTENSION)
            prov_status = None

            if is_mesaenc_file:
                dek_store = getattr(self, "dek_store", None)
                if dek_store is not None and os.path.exists(target_file):
                    info = inspect_mesaenc_file(target_file, dek_store)
                    if info.duration_sec > 0:
                        dur = info.duration_sec
                    if info.header is not None:
                        env_tag = info.header.env
                    if info.status == ContainerStatus.VALID_COMPLETED:
                        st_prefix = ""
                        prov_status = ProvenanceStatus.VERIFIED_PROD if env_tag == "PROD" else ProvenanceStatus.VERIFIED_TEST
                    elif info.status == ContainerStatus.VALID_INTERRUPTED:
                        st_prefix = "[録音中断]"
                        prov_status = ProvenanceStatus.VERIFIED_PROD if env_tag == "PROD" else ProvenanceStatus.VERIFIED_TEST
                    elif info.status == ContainerStatus.INCOMPLETE_CRASH:
                        st_prefix = "[復旧]"
                        prov_status = ProvenanceStatus.VERIFIED_PROD if env_tag == "PROD" else ProvenanceStatus.VERIFIED_TEST
                    elif info.status == ContainerStatus.TAMPERED:
                        st_prefix = ""
                        prov_status = ProvenanceStatus.TAMPERED
                    elif info.status in (ContainerStatus.KEY_MISSING, ContainerStatus.KEY_STORE_ERROR):
                        st_prefix = ""
                        prov_status = ProvenanceStatus.UNVERIFIABLE_KEY_ID
                    else:
                        st_prefix = ""
                        prov_status = ProvenanceStatus.INVALID_WAV
                else:
                    st_prefix = "[録音中断]" if st_val == RecordingStatus.INTERRUPTED else ""
            else:
                st_prefix = "[要確認]" if st_val and st_val != RecordingStatus.COMPLETED else ""
                if hasattr(self, "validator") and self.validator and os.path.exists(target_file):
                    try:
                        with open(target_file, "rb") as rf:
                            raw_bytes = rf.read()
                        prov_status, _ = self.validator.validate_in_memory(raw_bytes, filename=fname, is_external=False)
                    except Exception:
                        prov_status = None

            if not hasattr(self, "_record_duration_map"):
                self._record_duration_map = {}
            self._record_duration_map[target_file] = dur

            entry, col = self._format_record_item(
                fname,
                env_tag,
                dur,
                is_recovered=(st_prefix != ""),
                status_prefix=st_prefix,
                prov_status=prov_status,
                is_legacy_wav=(not is_mesaenc_file),
            )
            self._prepend_listbox_record(entry, col, target_file, fname)
            if env_tag == "PROD":
                self._last_prod_count = getattr(self, "_last_prod_count", 0) + 1
            elif env_tag == "TEST":
                self._last_test_count = getattr(self, "_last_test_count", 0) + 1
            self.playback_duration = dur
            if hasattr(self, "lbl_playback_time"):
                self.lbl_playback_time.configure(text=f"00:00 / {self._format_seconds(dur)}")
            if hasattr(self, "seek_slider"):
                self.seek_slider.set(0.0)
            self.playback_offset_seconds = 0.0
            save_kind = "暗号化保存 (.mesaenc)" if is_mesaenc_file else "WAV確定保存"
            self.set_status(f"録音完了: {fname} ({dur:.1f}秒 / {save_kind})", level="normal")
        else:
            self.set_status("録音完了 (ファイル保存処理終了)", level="normal")
        self._sync_mini_gui()

    def _update_timer(self):
        if not self.is_recording or self._is_closing:
            return
        self.timer_seconds += 1
        m = self.timer_seconds // 60
        s = self.timer_seconds % 60
        self.lbl_timer.configure(text=f"{m:02d}:{s:02d}")
        self._sync_mini_gui()
        self.timer_after_id = self.after(1000, self._update_timer)

    def _update_volume_warning(self, latest_vol: float, now: Optional[float] = None) -> None:
        """音量レベルに応じたクリッピング警告・連続無音警告を更新する。"""
        current_time = time.monotonic() if now is None else now
        if latest_vol > CLIPPING_VOL_THRESHOLD:
            self._silence_started_at = None
            self._last_vol_warning_state = "clipping"
            self.lbl_volume_warning.configure(
                text="⚠️ 音量が大きすぎます（クリッピング警告）",
                text_color=ui_theme.TEXT_ERROR,
            )
            return

        if latest_vol < SILENCE_VOL_THRESHOLD:
            if self._silence_started_at is None:
                self._silence_started_at = current_time
            if (current_time - self._silence_started_at) >= SILENCE_WARNING_SECONDS:
                self._last_vol_warning_state = "silent"
                self.lbl_volume_warning.configure(
                    text="⚠️ 音声が入力されていません\n（ミュート・マイク選択を確認）",
                    text_color=ui_theme.TEXT_WARNING_DARK,
                )
            else:
                self._last_vol_warning_state = "normal"
                self.lbl_volume_warning.configure(text="")
            return

        self._silence_started_at = None
        self._last_vol_warning_state = "normal"
        self.lbl_volume_warning.configure(text="")

    def _poll_vu_queue(self):
        if not self.is_recording or self._is_closing:
            return

        # ストリームの健全性監視 (マイク抜去・ハードウェア切断等の検知)
        if hasattr(self, "recorder") and not self.recorder.check_stream_health():
            self._handle_recording_stream_loss()
            return

        latest_vol = None
        while True:
            try:
                latest_vol = self.recorder.vu_queue.get_nowait()
            except queue.Empty:
                break

        if latest_vol is not None:
            self._last_volume_level = float(latest_vol)
            self.volume_bar.set(latest_vol)
            self._update_volume_warning(latest_vol)
            self._sync_mini_gui()

        self.vu_after_id = self.after(30, self._poll_vu_queue)

    def _handle_recording_stream_loss(self):
        """録音中にマイク切断（USB抜去やストリーム停止）を検知した際の緊急確定保存とユーザー通知"""
        self.logger.error("録音中にマイクの切断または音声入力の停止を検知しました。直前までの音声データを確定保存して緊急停止します。")
        self.is_recording = False

        if self.vu_after_id:
            try:
                self.after_cancel(self.vu_after_id)
            except Exception:
                pass
            self.vu_after_id = None

        if self.timer_after_id:
            try:
                self.after_cancel(self.timer_after_id)
            except Exception:
                pass
            self.timer_after_id = None

        self.lbl_timer.configure(text="00:00")
        self.volume_bar.set(0.0)
        self._silence_started_at = None
        self._last_vol_warning_state = "normal"
        self._last_volume_level = 0.0
        self.lbl_volume_warning.configure(text="")

        result = None
        try:
            result = self.recorder.stop_recording(status=RecordingStatus.INTERRUPTED)
        except Exception as e:
            self.logger.warning(f"Error during emergency recording stop: {get_safe_error_summary(e)}")

        dur = result.get("duration", 0.0) if result else 0.0
        self.logger.info(f"緊急停止完了: 切断直前までの音声データ確定保存 (録音時間: {dur:.1f}秒)")

        # GUIボタンの復帰
        self.btn_start_record.configure(state="normal")
        self._update_record_button_state()
        self._set_button_enabled(self.btn_stop_record, False, "stop_record")
        for btn in getattr(self, "settings_buttons", []):
            self._set_button_enabled(btn, True, "settings")
        if hasattr(self, "btn_delete_selected"):
            self._set_button_enabled(self.btn_delete_selected, True, "delete_selected")
        if hasattr(self, "btn_test_send_keep"):
            self._set_button_enabled(self.btn_test_send_keep, self.current_env == "TEST", "test_send_keep")
        if hasattr(self, "btn_send_external"):
            self._set_button_enabled(self.btn_send_external, self.current_env == "TEST", "send_external")
        self._set_button_enabled(self.btn_play_selected, True, "play_selected")
        self._set_button_enabled(self.btn_send_selected, True, "send_selected")

        # 録音一覧の即時更新（保存されたファイルを表示）
        if result and result.get("filename"):
            fname = result["filename"]
            target_file = result.get("filepath") or os.path.join(self.records_dir, fname)
            env_tag = self.detect_env_from_filename(target_file, records_dir=self.records_dir)
            is_mesaenc_file = fname.lower().endswith(MESAENC_EXTENSION)
            prov_status = None
            st_prefix = "[録音中断]" if is_mesaenc_file else "[要確認]"
            if is_mesaenc_file:
                dek_store = getattr(self, "dek_store", None)
                if dek_store is not None and os.path.exists(target_file):
                    info = inspect_mesaenc_file(target_file, dek_store)
                    if info.duration_sec > 0:
                        dur = info.duration_sec
                    if info.header is not None:
                        env_tag = info.header.env
                    if info.status in (ContainerStatus.VALID_INTERRUPTED, ContainerStatus.VALID_COMPLETED):
                        prov_status = ProvenanceStatus.VERIFIED_PROD if env_tag == "PROD" else ProvenanceStatus.VERIFIED_TEST
                    elif info.status == ContainerStatus.INCOMPLETE_CRASH:
                        st_prefix = "[復旧]"
                        prov_status = ProvenanceStatus.VERIFIED_PROD if env_tag == "PROD" else ProvenanceStatus.VERIFIED_TEST
            elif hasattr(self, "validator") and self.validator and os.path.exists(target_file):
                try:
                    with open(target_file, "rb") as rf:
                        raw_bytes = rf.read()
                    prov_status, _ = self.validator.validate_in_memory(raw_bytes, filename=fname, is_external=False)
                except Exception:
                    prov_status = None
            if not hasattr(self, "_record_duration_map"):
                self._record_duration_map = {}
            self._record_duration_map[target_file] = dur
            entry, col = self._format_record_item(
                fname,
                env_tag,
                dur,
                is_recovered=True,
                status_prefix=st_prefix,
                prov_status=prov_status,
                is_legacy_wav=(not is_mesaenc_file),
            )
            self._prepend_listbox_record(entry, col, target_file, fname)
            if env_tag == "PROD":
                self._last_prod_count = getattr(self, "_last_prod_count", 0) + 1
            elif env_tag == "TEST":
                self._last_test_count = getattr(self, "_last_test_count", 0) + 1
        elif hasattr(self, "refresh_records_list"):
            self.refresh_records_list()
        self._sync_mini_gui()

        self.set_status(
            "⚠️ 録音中断: マイクの切断を検知しました。切断までの録音は確定保存されました。",
            level="error"
        )

        self._show_error_dialog(
            "録音中断（マイク切断検知）",
            f"録音中にマイクの切断または音声入力の停止を検知しました。\n\n"
            f"【重要】切断直前までの音声データ（{dur:.1f}秒）は安全に確定保存されました。\n"
            f"「録音された音声データ」一覧から確認・再生可能です。\n\n"
            f"マイクのUSB接続を確認の上、再度録音を行ってください。",
        )

    # ------------------------------------------------------------------
    # 再生・停止・手動削除
    # ------------------------------------------------------------------
    def _extract_filepath_from_entry(self, entry_text: str) -> str:
        """一覧エントリから実ファイルパスを抽出（内部マッピング優先・フォールバック対応）"""
        if not entry_text:
            return ""
        if hasattr(self, "_record_map") and entry_text in self._record_map:
            return self._record_map[entry_text]
        # 従来の形式 ([ENV][MM:SS] filename.wav) または直接ファイル名からのフォールバック
        if "] " in entry_text:
            parts = entry_text.split("] ")
            fname = parts[-1].strip()
        elif " " in entry_text:
            parts = entry_text.split(" ")
            fname = parts[-1].strip()
        else:
            fname = entry_text.strip()
        if hasattr(self, "_record_map") and fname in self._record_map:
            return self._record_map[fname]
        return os.path.join(self.records_dir, fname)

    def _format_seconds(self, seconds: float) -> str:
        s = max(0, int(round(seconds)))
        m, s = divmod(s, 60)
        h, m = divmod(m, 60)
        if h > 0:
            return f"{h:02d}:{m:02d}:{s:02d}"
        return f"{m:02d}:{s:02d}"

    def _on_seek_press(self, event=None):
        self._is_seeking = True

    def _on_seek_slider_change(self, value: float):
        if self.playback_duration > 0:
            target_sec = value * self.playback_duration
            if hasattr(self, "lbl_playback_time"):
                self.lbl_playback_time.configure(
                    text=f"{self._format_seconds(target_sec)} / {self._format_seconds(self.playback_duration)}"
                )

    def _on_seek_release(self, event=None):
        self._is_seeking = False
        if self.playback_duration <= 0 or self.playback_audio_data is None:
            return

        target_ratio = min(1.0, max(0.0, self.seek_slider.get()))
        target_sec = target_ratio * self.playback_duration
        self.playback_offset_seconds = target_sec

        num_samples = len(self.playback_audio_data)
        start_frame = int(target_ratio * num_samples)

        if self.is_playing:
            try:
                sd.stop()
            except Exception:
                pass
            if start_frame < num_samples:
                to_play = self.playback_audio_data[start_frame:]
                sd.play(to_play, samplerate=self.playback_samplerate)
                self.playback_start_timestamp = time.time()
                self._schedule_playback_poll()
            else:
                self._on_stop_playback(auto_finished=True)
        else:
            if hasattr(self, "lbl_playback_time"):
                self.lbl_playback_time.configure(
                    text=f"{self._format_seconds(target_sec)} / {self._format_seconds(self.playback_duration)}"
                )

    def _schedule_playback_poll(self):
        if self.playback_after_id:
            try:
                self.after_cancel(self.playback_after_id)
            except Exception:
                pass
            self.playback_after_id = None
        if self.is_playing and not self._is_closing:
            self.playback_after_id = self.after(100, self._poll_playback)

    def _poll_playback(self):
        if not self.is_playing or self._is_closing:
            return

        now = time.time()
        elapsed_since_start = now - self.playback_start_timestamp
        current_seconds = self.playback_offset_seconds + elapsed_since_start

        # 再生ストリームの終了検知または総再生時間に達したか判定
        stream_finished = False
        if current_seconds >= self.playback_duration:
            stream_finished = True
        else:
            try:
                stream = sd.get_stream()
                if stream and not stream.active:
                    stream_finished = True
            except Exception:
                pass

        if stream_finished:
            self._on_stop_playback(auto_finished=True)
            return

        if not self._is_seeking and self.playback_duration > 0:
            ratio = min(1.0, max(0.0, current_seconds / self.playback_duration))
            if hasattr(self, "seek_slider"):
                self.seek_slider.set(ratio)
            if hasattr(self, "lbl_playback_time"):
                self.lbl_playback_time.configure(
                    text=f"{self._format_seconds(current_seconds)} / {self._format_seconds(self.playback_duration)}"
                )

        self._schedule_playback_poll()

    def _clear_playback_buffer(self) -> None:
        """再生を確実に停止したうえで、オンメモリ平文 PCM バッファをベストエフォートで 0 埋め解放する。"""
        if getattr(self, "playback_after_id", None):
            try:
                self.after_cancel(self.playback_after_id)
            except Exception:
                pass
            self.playback_after_id = None

        if getattr(self, "is_playing", False):
            self.is_playing = False
            try:
                sd.stop()
            except Exception:
                pass

        # NumPy 配列をインプレースで 0 埋めしてから参照を切り離す（必ず sd.stop() の後に実行）
        arr = getattr(self, "playback_audio_data", None)
        if isinstance(arr, np.ndarray) and arr.flags.writeable:
            try:
                arr.fill(0)
            except Exception:
                pass
        self.playback_audio_data = None
        buf = getattr(self, "_playback_pcm_buffer", None)
        if isinstance(buf, bytearray):
            secure_zero_bytearray(buf)
        self._playback_pcm_buffer = None
        self._playback_filepath = None

    def _load_audio_into_playback_buffer(self, full_path: str) -> bool:
        """音声ファイル (`.mesaenc` オンメモリ復号 または旧 `.wav`) を再生用メモリバッファへ読み込む。"""
        self._clear_playback_buffer()

        if full_path.lower().endswith(MESAENC_EXTENSION):
            dek_store = getattr(self, "dek_store", None)
            if dek_store is None:
                raise RuntimeError("復号鍵ストア (dek_store) が未初期化のため再生できません。")
            dec = decrypt_and_verify_mesaenc_file(
                full_path,
                dek_store,
                allow_incomplete_crash=True,
            )
            if dec.status not in (
                ContainerStatus.VALID_COMPLETED,
                ContainerStatus.VALID_INTERRUPTED,
                ContainerStatus.INCOMPLETE_CRASH,
            ) or dec.header is None or dec.pcm_data is None or len(dec.pcm_data) == 0:
                dec.clear_pcm()
                raise RuntimeError(dec.reason or f"暗号化音声の復号に失敗しました ({dec.status.value})")

            pcm_buf = dec.pcm_data
            sr = dec.header.sample_rate
            ch = dec.header.channels
        else:
            with wave.open(full_path, "rb") as wf:
                sr = wf.getframerate()
                ch = wf.getnchannels()
                total_frames = wf.getnframes()
                pcm_buf = bytearray(wf.readframes(total_frames))

        if sr <= 0 or len(pcm_buf) == 0:
            secure_zero_bytearray(pcm_buf)
            raise ValueError("音声データが空または不正です。")

        # 独立した書込可能 NumPy 配列へコピーし、中間 bytearray は直ちにゼロ埋め解放する
        # （BufferError 回避 ＋ 再生停止時の arr.fill(0) で全サンプルを安全にゼロ埋め可能）
        audio_data = np.frombuffer(pcm_buf, dtype=np.int16).copy()
        secure_zero_bytearray(pcm_buf)
        if ch > 1:
            audio_data = audio_data.reshape(-1, ch)

        self._playback_pcm_buffer = None
        self._playback_filepath = full_path
        self.playback_audio_data = audio_data
        self.playback_samplerate = sr
        self.playback_channels = ch
        self.playback_duration = len(audio_data) / float(sr)
        return True

    def play_from_seconds(
        self,
        start_seconds: float,
        filepath: Optional[str] = None,
    ) -> bool:
        """指定秒数からオンメモリ音声を再生する（ステップ 2 タイムスタンプジャンプ再生共通 I/F）。"""
        target_path = filepath
        if not target_path:
            if not self.selected_record:
                return False
            target_path = self._extract_filepath_from_entry(self.selected_record)

        fname = os.path.basename(target_path) if target_path else ""
        if not target_path or not os.path.exists(target_path):
            self.set_status(f"ファイル未検出: {fname}", level="error")
            self._show_error_dialog(
                "音声ファイル未検出",
                f"選択された音声ファイル '{fname}' が見つかりません。\n"
                "外部エクスプローラー等で移動・リネーム・または削除された可能性があります。\n\n"
                "録音一覧を最新の状態に更新します。",
            )
            self.refresh_records_list()
            return False

        try:
            same_loaded = (
                self.playback_audio_data is not None
                and self._playback_filepath is not None
                and os.path.abspath(self._playback_filepath) == os.path.abspath(target_path)
            )
            if same_loaded:
                if self.is_playing:
                    if self.playback_after_id:
                        try:
                            self.after_cancel(self.playback_after_id)
                        except Exception:
                            pass
                        self.playback_after_id = None
                    try:
                        sd.stop()
                    except Exception:
                        pass
            else:
                self._load_audio_into_playback_buffer(target_path)

            assert self.playback_audio_data is not None
            num_samples = len(self.playback_audio_data)
            dur = self.playback_duration
            clamped_sec = min(max(0.0, float(start_seconds)), dur)
            ratio = (clamped_sec / dur) if dur > 0 else 0.0
            start_frame = min(num_samples, max(0, int(clamped_sec * self.playback_samplerate)))
            if start_frame >= num_samples and num_samples > 0:
                start_frame = 0
                clamped_sec = 0.0
                ratio = 0.0

            to_play = self.playback_audio_data[start_frame:]
            sd.play(to_play, samplerate=self.playback_samplerate)
            self.playback_start_timestamp = time.time()
            self.playback_offset_seconds = clamped_sec
            self.is_playing = True

            if hasattr(self, "seek_slider"):
                self.seek_slider.set(ratio)
            if hasattr(self, "lbl_playback_time"):
                self.lbl_playback_time.configure(
                    text=f"{self._format_seconds(clamped_sec)} / {self._format_seconds(dur)}"
                )

            self._set_button_enabled(self.btn_play_selected, False, "play_selected")
            self._set_button_enabled(self.btn_stop_playback, True, "stop_playback")
            if hasattr(self, "btn_delete_selected"):
                self._set_button_enabled(self.btn_delete_selected, False, "delete_selected")
            if hasattr(self, "btn_send_selected"):
                self._set_button_enabled(self.btn_send_selected, False, "send_selected")
            if hasattr(self, "btn_test_send_keep"):
                self._set_button_enabled(self.btn_test_send_keep, False, "test_send_keep")
            if hasattr(self, "btn_send_external"):
                self._set_button_enabled(self.btn_send_external, False, "send_external")
            ui_theme.apply_button_state(self.btn_start_record, False)
            self.set_status(f"▶ 再生中: {fname} (スピーカー出力)", level="normal")

            self._schedule_playback_poll()
            return True
        except Exception as e:
            self._clear_playback_buffer()
            safe_e = PrivacySanitizingFilter.sanitize_text(str(e))
            self.set_status(f"再生エラー: {safe_e}", level="error")
            return False

    def _on_play_selected(self):
        if not self.selected_record:
            return

        full_path = self._extract_filepath_from_entry(self.selected_record)
        curr_ratio = self.seek_slider.get() if hasattr(self, "seek_slider") else 0.0
        if curr_ratio >= 0.99:
            curr_ratio = 0.0
            if hasattr(self, "seek_slider"):
                self.seek_slider.set(0.0)

        dur = self.playback_duration if self.playback_duration > 0 else self._get_audio_duration_seconds(full_path)
        offset_sec = curr_ratio * dur if dur > 0 else 0.0
        self.play_from_seconds(offset_sec, filepath=full_path)

    def _on_stop_playback(self, auto_finished: bool = False):
        # 必ず sd.stop() で再生を完全に止めてからオンメモリ PCM バッファを 0 埋め解放する
        self.is_playing = False
        if self.playback_after_id:
            try:
                self.after_cancel(self.playback_after_id)
            except Exception:
                pass
            self.playback_after_id = None

        try:
            sd.stop()
        except Exception:
            pass

        self._clear_playback_buffer()

        self.playback_offset_seconds = 0.0
        if hasattr(self, "seek_slider"):
            self.seek_slider.set(0.0)
        dur_str = self._format_seconds(self.playback_duration)
        if hasattr(self, "lbl_playback_time"):
            self.lbl_playback_time.configure(text=f"00:00 / {dur_str}")

        if auto_finished:
            self.set_status("再生が完了しました", level="normal")
        else:
            self.set_status("再生を停止しました", level="normal")

        self._set_button_enabled(self.btn_play_selected, True, "play_selected")
        self._set_button_enabled(self.btn_stop_playback, False, "stop_playback")
        if hasattr(self, "btn_delete_selected"):
            self._set_button_enabled(self.btn_delete_selected, True, "delete_selected")
        if hasattr(self, "btn_send_selected"):
            self._set_button_enabled(self.btn_send_selected, True, "send_selected")
        if hasattr(self, "btn_test_send_keep"):
            self._set_button_enabled(self.btn_test_send_keep, self.current_env == "TEST", "test_send_keep")
        if hasattr(self, "btn_send_external"):
            self._set_button_enabled(self.btn_send_external, self.current_env == "TEST", "send_external")
        self.btn_start_record.configure(state="normal")
        self._update_record_button_state()

    def _on_delete_selected(self):
        if self.is_playing:
            self._on_stop_playback()

        selection = self.listbox.curselection()
        if not selection:
            return

        target_idx = selection[0]
        target_item = self.listbox.get(target_idx)
        target_path = self._extract_filepath_from_entry(target_item)

        if not target_path:
            self.set_status("削除エラー: 選択された録音のファイルパスを特定できませんでした", level="error")
            return

        confirm_msg = (
            "以下の録音を削除します。\n\n"
            f"■ 録音情報:\n"
            f"{target_item}\n\n"
            "⚠️ 削除すると音声ファイルおよび関連データは完全に消去され、元に戻すことはできません。\n\n"
            "本当に削除しますか？"
        )
        confirmed = ctk_messagebox.ask_yes_no(
            title="録音ファイルの削除確認",
            message=confirm_msg,
            parent=self,
            yes_text="削除する",
            no_text="キャンセル",
            icon_type="warning",
        )
        if not confirmed:
            self.set_status("削除をキャンセルしました", level="normal")
            return

        # 環境タグはファイル削除前に確定しておく（削除後はヘッダ読取不可のため）
        env_tag = self.detect_env_from_filename(target_path, records_dir=self.records_dir)
        outcome = self._delete_recording_file(target_path)
        del_success = outcome.file_deleted
        if not del_success and outcome.error:
            self.logger.warning(f"録音ファイル手動削除失敗: {PrivacySanitizingFilter.sanitize_text(outcome.error)} ｜ 音声種別=MESA_RECORDING")

        if del_success:
            self.listbox.delete(target_idx)
            if (
                hasattr(self, "_listbox_paths")
                and 0 <= target_idx < len(self._listbox_paths)
                and normalize_cache_key(self._listbox_paths[target_idx]) == normalize_cache_key(target_path)
            ):
                self._listbox_paths.pop(target_idx)
            else:
                self._resync_listbox_paths_from_entries()
            self.selected_record = None
            if normalize_cache_key(getattr(self, "_last_selected_record_path", None) or "") == normalize_cache_key(target_path):
                self._last_selected_record_path = None

            if hasattr(self, "session_soap_cache") and self.session_soap_cache is not None:
                self.session_soap_cache.remove(target_path)

            if normalize_cache_key(getattr(self, "_displayed_soap_filepath", None) or "") == normalize_cache_key(target_path):
                if hasattr(self, "text_result") and self.text_result is not None:
                    self.text_result.delete("1.0", "end")
                    self._reset_soap_undo_stack()
                self._displayed_soap_filepath = None
                self.has_unsaved_soap = False
                self._update_soap_target_label("")
                self._apply_soap_highlights()

            if hasattr(self, "_record_map"):
                self._record_map.pop(target_item, None)
                self._record_map.pop(os.path.basename(target_path), None)
            if hasattr(self, "_record_duration_map"):
                self._record_duration_map.pop(target_path, None)

            if hasattr(self, "seek_slider"):
                self.seek_slider.set(0.0)
            if hasattr(self, "lbl_playback_time"):
                self.lbl_playback_time.configure(text="00:00 / 00:00")
            self.playback_duration = 0.0
            self._clear_playback_buffer()
            if env_tag == "PROD":
                self._last_prod_count = max(0, getattr(self, "_last_prod_count", 0) - 1)
            elif env_tag == "TEST":
                self._last_test_count = max(0, getattr(self, "_last_test_count", 0) - 1)
            self._sync_mini_gui()
            self.set_status(f"削除完了: {target_item}", level="normal")
        else:
            self.set_status(f"⚠️ 削除失敗: 音声ファイルが使用中のため削除できませんでした", level="error")
            ctk_messagebox.show_error(
                "削除失敗 (ファイルアクセス拒否)",
                f"音声ファイルを削除できませんでした:\n\n"
                f"ファイル: {os.path.basename(target_path)}\n\n"
                "ファイルが別プロセス（メディアプレイヤーやセキュリティスキャン等）で使用されている可能性があります。\n\n"
                "※元音声ファイルは保護されており、リストに残存します。",
                parent=self,
            )

    # ------------------------------------------------------------------
    # Step 4 送信処理統合 (Ogg Opus / サイズ検査 / API 送信 / Worker分離)
    # ------------------------------------------------------------------
    def _set_sending_ui_state(self, sending: bool):
        """送信中の UI ボタンの排他ロック・表示制御"""
        self.is_sending = sending
        if sending:
            self.btn_send_selected.grid_remove()
            self.btn_cancel_send.grid(row=4, column=0, sticky="ew", padx=0, pady=3)
            self._set_button_enabled(self.btn_cancel_send, True, "cancel_send", text="⏹️ 送信を中止する")
            self._set_button_enabled(self.btn_test_send_keep, False, "test_send_keep")
            self._set_button_enabled(self.btn_send_external, False, "send_external")
            ui_theme.apply_button_state(self.btn_start_record, False)
            self._set_button_enabled(self.btn_play_selected, False, "play_selected")
            self._set_button_enabled(self.btn_delete_selected, False, "delete_selected")
            if hasattr(self, "seek_slider"):
                self.seek_slider.configure(state="disabled")
            self._set_button_enabled(self.btn_copy, False, "copy")
            for btn in getattr(self, "settings_buttons", []):
                self._set_button_enabled(btn, False, "settings")
            if hasattr(self, "btn_open_minigui"):
                self._set_button_enabled(self.btn_open_minigui, False, "open_minigui")
        else:
            self.btn_cancel_send.grid_remove()
            self.btn_send_selected.grid(row=4, column=0, sticky="ew", padx=0, pady=3)
            self._set_button_enabled(self.btn_send_selected, True, "send_selected")
            is_test_env = self.current_env == "TEST"
            self._set_button_enabled(self.btn_test_send_keep, is_test_env, "test_send_keep")
            self._set_button_enabled(self.btn_send_external, is_test_env, "send_external")
            self.btn_start_record.configure(state="normal")
            self._update_record_button_state()
            self._set_button_enabled(self.btn_play_selected, True, "play_selected")
            self._set_button_enabled(self.btn_delete_selected, True, "delete_selected")
            if hasattr(self, "seek_slider"):
                self.seek_slider.configure(state="normal")
            self._set_button_enabled(self.btn_copy, True, "copy")
            for btn in getattr(self, "settings_buttons", []):
                self._set_button_enabled(btn, True, "settings")
            if hasattr(self, "btn_open_minigui"):
                self._set_button_enabled(self.btn_open_minigui, True, "open_minigui")

    def _on_cancel_send_clicked(self):
        """送信中止ボタン押下"""
        self.is_cancelling = True
        self.logger.info("ユーザーにより送信が中止されました")
        self._set_button_enabled(self.btn_cancel_send, False, "cancel_send", text="中止待機中...")
        self.set_status("送信中止要求を発行しました（Worker 終了を待機中）", level="warning")

    def _check_unsaved_soap_before_send(self, *, sending_target_path: Optional[str] = None) -> bool:
        """
        送信ボタン押下時の未コピー保護。
        未コピーSOAPが存在する場合、警告ダイアログを表示して確認。
        戻り値: 続行する場合は True、中断する場合は False
        """
        self._sync_displayed_soap_to_cache(mark_unsaved_if_changed=False)
        if self.has_unsaved_soap:
            cache = getattr(self, "session_soap_cache", None)
            disp_path = getattr(self, "_displayed_soap_filepath", None)
            is_cached_other = bool(
                cache is not None
                and disp_path
                and cache.contains(disp_path)
                and normalize_cache_key(disp_path) != normalize_cache_key(sending_target_path or "")
            )
            if is_cached_other:
                msg = (
                    "生成されたカルテ下書きがクリップボードにコピーされていません。\n\n"
                    "このまま新しい音声を送信しても、現在のカルテ下書きはアプリ終了までメモリ上に保持されており、"
                    "録音一覧から再選択して確認できます。\n\n"
                    "送信を続行しますか？"
                )
            else:
                msg = (
                    "生成されたカルテ下書きがクリップボードにコピーされていません。\n\n"
                    "このまま新しい音声を送信すると、現在のカルテ内容は破棄されます。\n\n"
                    "送信を続行しますか？"
                )
            reply = ctk_messagebox.ask_yes_no(
                "未コピーカルテの警告",
                msg,
                parent=self,
            )
            if not reply:
                self.set_status("送信を中断しました（カルテ下書きを確認・コピーしてください）", level="warning")
                return False
            self.has_unsaved_soap = False
        return True

    def _on_send_selected(self, send_mode: str = "normal"):
        """内部録音の送信開始処理"""
        if self.is_sending:
            return

        if not self.selected_record:
            self.set_status("エラー: 送信する録音ファイルを選択してください", level="error")
            return

        target_path = self._extract_filepath_from_entry(self.selected_record)

        # すでに送信済みの録音を再送信する場合は、既存SOAPの上書き確認を表示
        cache = getattr(self, "session_soap_cache", None)
        already_sent_target = bool(cache is not None and target_path and cache.contains(target_path))
        if already_sent_target:
            self._sync_displayed_soap_to_cache(mark_unsaved_if_changed=False)
            confirmed_resend = ctk_messagebox.ask_yes_no(
                "再送信の確認（既存SOAPの上書き）",
                "この録音はすでに送信済みです。\n\n"
                "再送信すると、この録音に紐づく前回のカルテ下書き（編集内容を含む）が"
                "新しい結果で上書きされます。\n\n"
                "再送信を続行しますか？",
                parent=self,
                yes_text="再送信する",
                no_text="キャンセル",
            )
            if not confirmed_resend:
                self.set_status("送信を中断しました（再送信のキャンセル）", level="normal")
                return

        # 送信ボタン押下時の未コピー保護チェック（同一録音の再送信時は上で上書き確認済みのため二重確認を抑止）
        same_as_displayed = bool(
            already_sent_target
            and normalize_cache_key(getattr(self, "_displayed_soap_filepath", None) or "")
            == normalize_cache_key(target_path)
        )
        if not same_as_displayed:
            if not self._check_unsaved_soap_before_send(sending_target_path=target_path):
                return

        if not os.path.exists(target_path):
            self.set_status(f"ファイル未検出: {os.path.basename(target_path)}", level="error")
            self._show_error_dialog(
                "音声ファイル未検出",
                f"選択された音声ファイル '{os.path.basename(target_path)}' が見つかりません。\n"
                "外部エクスプローラー等で移動・リネーム・または削除された可能性があります。\n\n"
                "録音一覧を最新の状態に更新します。"
            )
            self.refresh_records_list()
            return

        # 環境不一致チェック: PROD録音音声をTEST環境へ送信することは完全に禁止（実患者情報保護）
        audio_env = self.detect_env_from_filename(target_path, records_dir=self.records_dir)
        if audio_env == "PROD" and self.current_env == "TEST":
            self.logger.warning(
                "[監査ログ] 送信拒否 (環境不一致): PROD録音音声をTEST環境へ送信することは禁止されています ｜ 音声種別=MESA_RECORDING ｜ APIリクエスト未実施"
            )
            ctk_messagebox.show_error(
                "送信不可 (環境不一致)",
                "この音声は【本番環境】で録音された実患者データとして識別されています。\n\n"
                "医療情報安全管理および誤送信防止のため、テスト環境への送信は固く禁止されています。\n\n"
                "本番環境プロファイルに切り替えてから送信するか、不要な場合はリストから削除してください。\n\n"
                "※元音声ファイルは保護されています。",
                parent=self,
            )
            return

        # 録音状態・復旧状態の判定と確認モーダル（.mesaenc とレガシー .wav を厳密分岐）
        if target_path.lower().endswith(MESAENC_EXTENSION):
            dek_store = getattr(self, "dek_store", None)
            if dek_store is not None:
                info = inspect_mesaenc_file(target_path, dek_store)
                if info.status == ContainerStatus.INCOMPLETE_CRASH and info.header is not None:
                    # 末尾に未完了書きかけバイトが残っていれば送信前に安全切り詰め
                    if info.truncated_tail_bytes > 0:
                        info = recover_crashed_mesaenc_file(target_path, dek_store)
                    rec_env = info.header.env
                    if rec_env == "PROD" and self.current_env != "PRODUCTION":
                        self.logger.warning("[監査ログ] 送信拒否 (環境不一致): RECOVERED_PROD(.mesaenc)音声をTEST環境へ送信することは禁止されています")
                        ctk_messagebox.show_error(
                            "送信不可 (環境不一致)",
                            "この音声は【本番環境】で録音された復旧音声です。\n\n"
                            "テスト環境への送信は固く禁止されています。本番環境プロファイルに切り替えてから送信してください。\n\n"
                            "※元音声ファイルは保護されています。",
                            parent=self,
                        )
                        return
                    if rec_env == "TEST" and self.current_env == "PRODUCTION":
                        self.logger.warning("[監査ログ] 送信拒否 (環境不一致): RECOVERED_TEST(.mesaenc)音声を本番環境へ送信することは禁止されています")
                        ctk_messagebox.show_error(
                            "送信不可 (環境不一致)",
                            "この音声は【テスト環境】で録音された復旧音声です。\n\n"
                            "本番環境へのテスト音声の送信は禁止されています。テスト環境プロファイルに切り替えてから送信してください。\n\n"
                            "※元音声ファイルは保護されています。",
                            parent=self,
                        )
                        return

                    env_jp = "本番環境" if rec_env == "PROD" else "テスト環境"
                    confirmed = ctk_messagebox.ask_yes_no(
                        title="復旧音声の送信確認",
                        message=(
                            f"この音声は、アプリの異常終了後に復旧された暗号化音声です（録音時環境: {env_jp}）。\n\n"
                            "【注意事項】\n"
                            "・録音が途中で終了しており、末尾の最大約3秒が欠損している可能性があります。\n"
                            f"・録音時の環境と現在の送信先環境（{env_jp}）は一致しています。\n\n"
                            "音声内容を確認し、問題ないと判断した場合のみ送信してください。\n\n"
                            "送信を続行しますか？"
                        ),
                        parent=self,
                        yes_text="送信を続行",
                        no_text="キャンセル",
                    )
                    if not confirmed:
                        self.set_status("送信を中断しました（復旧音声送信のキャンセル）", level="normal")
                        return
                elif info.status == ContainerStatus.VALID_INTERRUPTED:
                    confirmed = ctk_messagebox.ask_yes_no(
                        title="録音中断音声の送信確認",
                        message=(
                            "この音声は、録音中にマイク切断・入力異常等で中断された音声です。\n\n"
                            "録音内容や音声の状態を確認したうえで、AIへ送信するか判断してください。\n\n"
                            "送信を続行しますか？"
                        ),
                        parent=self,
                        yes_text="送信を続行",
                        no_text="キャンセル",
                    )
                    if not confirmed:
                        self.set_status("送信を中断しました（録音中断音声確認のキャンセル）", level="normal")
                        return
            self._start_transmission_thread(target_path=target_path, send_mode=send_mode, is_external=False)
            return

        key_info = self._get_active_key_info() if hasattr(self, "_get_active_key_info") else None
        lifecycle_st = self.get_recording_lifecycle_status(target_path, key_info=key_info)
        mesa_info = self.get_verified_mesa_chunk_info(target_path, key_info=key_info)
        rec_info = self.get_recovered_audio_info(target_path, key_info=key_info) if lifecycle_st == RecordingLifecycleStatus.RECOVERED else None

        # 1. 復旧音声 (RECOVERED) の環境一致チェックと送信確認
        if lifecycle_st == RecordingLifecycleStatus.RECOVERED:
            rec_env = rec_info.get("env") if rec_info else "UNKNOWN"
            if rec_env == "PROD":
                if self.current_env != "PRODUCTION":
                    self.logger.warning("[監査ログ] 送信拒否 (環境不一致): RECOVERED_PROD音声をTEST環境へ送信することは禁止されています ｜ 音声種別=RECOVERED_PROD ｜ APIリクエスト未実施")
                    ctk_messagebox.show_error(
                        "送信不可 (環境不一致)",
                        "この音声は【本番環境】で録音された復旧音声（RECOVERED_PROD）です。\n\n"
                        "医療情報安全管理および誤送信防止のため、テスト環境への送信は固く禁止されています。\n\n"
                        "本番環境プロファイルに切り替えてから送信してください。\n\n"
                        "※元音声ファイルは保護されています。",
                        parent=self,
                    )
                    return
            elif rec_env == "TEST":
                if self.current_env == "PRODUCTION":
                    self.logger.warning("[監査ログ] 送信拒否 (環境不一致): RECOVERED_TEST音声を本番環境へ送信することは禁止されています ｜ 音声種別=RECOVERED_TEST ｜ APIリクエスト未実施")
                    ctk_messagebox.show_error(
                        "送信不可 (環境不一致)",
                        "この音声は【テスト環境】で録音された復旧音声（RECOVERED_TEST）です。\n\n"
                        "本番環境へのテスト音声の送信は禁止されています。\n\n"
                        "テスト環境プロファイルに切り替えてから送信してください。\n\n"
                        "※元音声ファイルは保護されています。",
                        parent=self,
                    )
                    return
            else:
                self.logger.warning("[監査ログ] 送信拒否 (環境不明): 録音環境が特定できない復旧音声は送信できません ｜ 音声種別=RECOVERED_UNKNOWN ｜ APIリクエスト未実施")
                ctk_messagebox.show_error(
                    "送信不可 (環境不明の復旧音声)",
                    "この復旧音声は、録音開始時の環境情報を正しく検証できないため送信できません。\n\n"
                    "※元音声ファイルは保護されています。",
                    parent=self,
                )
                return

            env_jp = "本番環境" if rec_env == "PROD" else "テスト環境"
            confirmed = ctk_messagebox.ask_yes_no(
                title="復旧音声の送信確認",
                message=(
                    f"この音声は、通常の録音終了処理が完了せず復旧された音声です（録音時環境: {env_jp}）。\n\n"
                    "【注意事項】\n"
                    "・録音が途中で終了している可能性があります。\n"
                    "・一部の音声データが欠落している可能性があります。\n"
                    "・WAVヘッダーの修復に成功していても、音声データの完全性は保証されません。\n"
                    f"・録音開始時に記録された環境と現在の送信先環境（{env_jp}）は一致しています。\n\n"
                    "音声内容を確認し、AI下書き生成に使用して問題がないと判断した場合のみ送信してください。\n\n"
                    "送信を続行しますか？"
                ),
                parent=self,
                yes_text="送信を続行",
                no_text="キャンセル",
            )
            if not confirmed:
                self.set_status("送信を中断しました（復旧音声送信のキャンセル）", level="normal")
                return

        elif lifecycle_st == RecordingLifecycleStatus.UNKNOWN:
            confirmed = ctk_messagebox.ask_yes_no(
                title="録音状態の確認",
                message=(
                    "この音声は、クラッシュ復旧音声、または録音が正常に完了したことを確認できない音声です。\n\n"
                    "録音内容や音声の状態を確認したうえで、AIへ送信するか判断してください。\n\n"
                    "送信を続行しますか？"
                ),
                parent=self,
                yes_text="送信を続行",
                no_text="キャンセル",
            )
            if not confirmed:
                self.set_status("送信を中断しました（録音状態確認のキャンセル）", level="normal")
                return

        else:
            # 正常録音 (lifecycle_st == NORMAL) における MESA v2 / v1 状態確認
            if mesa_info and mesa_info.get("verified"):
                rec_status = mesa_info.get("recording_status")
                version = mesa_info.get("version")
                if version == 1 or rec_status in (RecordingStatus.INTERRUPTED, RecordingStatus.UNKNOWN):
                    reason_str = "録音中に中断された音声" if rec_status == RecordingStatus.INTERRUPTED else "終了状態が未確定の音声"
                    confirmed = ctk_messagebox.ask_yes_no(
                        title="録音状態の確認",
                        message=(
                            f"この音声は、{reason_str}です。\n\n"
                            "録音内容や音声の状態を確認したうえで、AIへ送信するか判断してください。\n\n"
                            "送信を続行しますか？"
                        ),
                        parent=self,
                        yes_text="送信を続行",
                        no_text="キャンセル",
                    )
                    if not confirmed:
                        self.set_status("送信を中断しました（録音状態確認のキャンセル）", level="normal")
                        return

        self._start_transmission_thread(target_path=target_path, send_mode=send_mode, is_external=False)

    def _on_send_external(self):
        """外部音声の送信開始処理 (TEST限定)"""
        if self.is_sending or self.current_env == "PRODUCTION":
            return

        # 送信ボタン押下時の未コピー保護チェック
        if not self._check_unsaved_soap_before_send():
            return

        file_types = [
            ("音声ファイル", "*.wav *.m4a *.mp3 *.ogg *.flac *.aac"),
            ("すべてのファイル", "*.*"),
        ]
        selected_file = filedialog.askopenfilename(
            title="外部音声ファイルを選択 (TEST環境限定)",
            filetypes=file_types,
        )
        if not selected_file:
            return

        if not os.path.exists(selected_file):
            self.set_status("エラー: 選択されたファイルが存在しません", level="error")
            return

        self._start_transmission_thread(target_path=selected_file, send_mode="external", is_external=True)

    def _create_test_dummy_wav(self, target_path: str) -> str:
        """モックエントリ用: 短い正弦波 WAV を生成"""
        os.makedirs(os.path.dirname(target_path), exist_ok=True)
        with wave.open(target_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            t = np.linspace(0, 1.0, 16000, endpoint=False)
            sine = (np.sin(2 * np.pi * 440 * t) * 8000).astype(np.int16)
            wf.writeframes(sine.tobytes())
        return target_path

    def _prompt_unsigned_consent(self, prov_status, snapshot_profile, fname) -> bool:
        """未署名音声の送信確認モーダルを表示（TEST環境）"""
        if getattr(self, "auto_consent_unsigned", False) or (
            not getattr(sys, "frozen", False) and os.environ.get("MESA_AUTO_CONSENT_UNSIGNED") == "1"
        ):
            return True
        if not getattr(sys, "frozen", False) and os.environ.get("MESA_RECORDS_DIR"):
            if hasattr(messagebox.askyesno, "assert_called") or hasattr(messagebox.askyesno, "return_value"):
                pass
            else:
                return True
        import ctk_messagebox
        return ctk_messagebox.ask_yes_no(
            title="外部音声の送信確認",
            message=(
                "この音声は MeSA で録音された音声ではありません。\n\n"
                "テスト環境（検証用）への送信となりますので、\n"
                "実際の診療音声（患者個人情報）ではないことをご確認の上、送信してください。\n\n"
                "送信を続行しますか？"
            ),
            parent=self,
            yes_text="送信する",
            no_text="キャンセル",
            header_text="⚠️ 外部音声の送信確認 (テスト環境)",
        )

    def _on_open_mic_dialog(self):
        """マイク設定・動作テスト画面 (CustomTkinter版) をモーダル表示"""
        if self.is_recording:
            ctk_messagebox.show_warning("録音中の操作制限", "現在録音（診察）中です。設定を変更するには録音を停止してください。", parent=self)
            return
        if getattr(self, "is_sending", False):
            ctk_messagebox.show_warning("送信中の操作制限", "現在AI送信中です。設定を変更するには送信の完了をお待ちください。", parent=self)
            return
        try:
            from mic_dialog_ctk import MicrophoneSettingsDialog
            MicrophoneSettingsDialog(
                parent=self,
                config_manager=self.config_manager,
                on_settings_changed=self._on_mic_settings_changed,
            )
        except Exception as e:
            ctk_messagebox.show_error(
                "マイク設定画面起動エラー",
                f"マイク設定画面の起動に失敗しました:\n{get_safe_error_summary(e)}\n\n"
                "再度ボタンを押して起動するか、アプリの再起動をお試しください。\n"
                "上記にて改善しない場合は、アプリの再インストールをする必要があります。\n"
                "（※録音済みの音声データは保持されます）",
                parent=self,
            )

    def _on_mic_settings_changed(self, new_settings: dict):
        """マイク設定保存時のコールバック"""
        mic_name = new_settings.get("input_device")
        host_api = new_settings.get("input_hostapi")
        disp_name = f"{mic_name} [{host_api}]" if mic_name else "既定のマイク"
        self._update_main_mic_display(new_settings)
        self.set_status(
            f"録音マイク設定を更新しました: {disp_name}",
            level="normal"
        )

    def _on_open_prompt_dialog(self):
        """プロンプト設定画面 (CustomTkinter版) をモーダル表示"""
        if self.is_recording:
            ctk_messagebox.show_warning("録音中の操作制限", "現在録音（診察）中です。設定を変更するには録音を停止してください。", parent=self)
            return
        if getattr(self, "is_sending", False):
            ctk_messagebox.show_warning("送信中の操作制限", "現在AI送信中です。設定を変更するには送信の完了をお待ちください。", parent=self)
            return
        try:
            from prompt_dialog_ctk import PromptSettingsDialog
            PromptSettingsDialog(
                parent=self,
                config_manager=self.config_manager,
                on_settings_saved=self._on_prompt_settings_saved,
            )
        except Exception as e:
            ctk_messagebox.show_error(
                "プロンプト設定画面起動エラー",
                f"プロンプト設定画面の起動に失敗しました:\n{get_safe_error_summary(e)}\n\n"
                "再度ボタンを押して起動するか、アプリの再起動をお試しください。\n"
                "上記にて改善しない場合は、アプリの再インストールをする必要があります。\n"
                "（※録音済みの音声データは保持されます）",
                parent=self,
            )

    def _on_prompt_settings_saved(self, updated_data: dict):
        self.set_status("プロンプト設定を更新・保存しました", level="normal")

    def _on_open_official_site(self):
        """製品公式サイトを既定ブラウザで開く（外部通信はクリック時のみ）"""
        try:
            import webbrowser
            webbrowser.open(MESA_OFFICIAL_HOMEPAGE_URL)
        except Exception as e:
            ctk_messagebox.show_error(
                "ブラウザ起動エラー",
                f"公式サイトを開けませんでした:\n{get_safe_error_summary(e)}",
                parent=self,
            )

    def _on_open_other_settings_dialog(self):
        """その他設定・情報画面 (Phase 2B) をモーダル表示"""
        if self.is_recording:
            ctk_messagebox.show_warning("録音中の操作制限", "現在録音（診察）中です。設定を変更するには録音を停止してください。", parent=self)
            return
        if getattr(self, "is_sending", False):
            ctk_messagebox.show_warning("送信中の操作制限", "現在AI送信中です。設定を変更するには送信の完了をお待ちください。", parent=self)
            return
        try:
            from other_settings_dialog_ctk import OtherSettingsDialog
            hotkey_results = self.hotkey_manager.last_results if self.hotkey_manager else {}
            OtherSettingsDialog(
                parent=self,
                config_manager=self.config_manager,
                hotkey_results=hotkey_results,
                on_settings_saved=self._on_other_settings_saved,
                on_backup_imported=self._on_settings_backup_imported,
            )
        except Exception as e:
            ctk_messagebox.show_error(
                "その他設定画面起動エラー",
                f"その他設定画面の起動に失敗しました:\n{get_safe_error_summary(e)}",
                parent=self,
            )

    def _resolve_startup_appearance_mode(self) -> str:
        """起動時の外観モードを決定する（通常起動は保存値/既定 system、自動テスト未指定時は light）。"""
        is_test = _is_test_automation_mode()
        default_mode = "light" if is_test else ui_theme.DEFAULT_APPEARANCE_MODE
        cm = getattr(self, "config_manager", None)
        if cm is None:
            return default_mode
        try:
            if is_test:
                settings_path = getattr(cm, "app_settings_path", None)
                if settings_path and os.path.isfile(settings_path):
                    with open(settings_path, "r", encoding="utf-8") as f:
                        raw_disk = json.load(f)
                    if isinstance(raw_disk, dict) and "appearance_mode" in raw_disk:
                        return ui_theme.normalize_appearance_mode(
                            raw_disk.get("appearance_mode"), default="light"
                        )
                return "light"
            if hasattr(cm, "get_ui_preferences"):
                prefs = cm.get_ui_preferences()
                if isinstance(prefs, dict):
                    return ui_theme.normalize_appearance_mode(prefs.get("appearance_mode"), default=default_mode)
        except Exception:
            pass
        return default_mode

    def _reapply_soap_text_tags(self) -> None:
        """SOAP テキストエリア内の tk.Text タグ色を現在の外観モードへ再適用する。"""
        if not hasattr(self, "text_result") or self.text_result is None:
            return
        try:
            tb = self.text_result._textbox
            tb.tag_configure("initial_credo", foreground=ui_theme.resolve_color(ui_theme.CREDO_TEXT))
            tb.tag_configure("credo_acrostic", foreground=ui_theme.resolve_color(ui_theme.CREDO_ACROSTIC))
            tb.tag_configure(
                "unclear_paren",
                background=ui_theme.resolve_color(ui_theme.SOAP_UNCLEAR_PAREN_BG),
                foreground=ui_theme.resolve_color(ui_theme.SOAP_UNCLEAR_PAREN_FG),
            )
            tb.tag_configure(
                "unclear_keyword",
                background=ui_theme.resolve_color(ui_theme.SOAP_UNCLEAR_KW_BG),
                foreground=ui_theme.resolve_color(ui_theme.SOAP_UNCLEAR_KW_FG),
            )
            indent_px = getattr(self, "_last_ts_indent_px", None)
            if not indent_px:
                indent_px, _ = self._compute_timestamp_layout(tb)
            self._configure_soap_timestamp_tags(tb, indent_px=indent_px)
            rule = getattr(self, "_ts_margin_rule", None)
            if rule is not None:
                rule.configure(bg=ui_theme.resolve_color(ui_theme.SOAP_TIMESTAMP_SEP))
        except Exception:
            pass

    def _reapply_status_bar_theme(self) -> None:
        """下部ステータスバーの現在メッセージ文字色を現在テーマへ再適用する。"""
        if not hasattr(self, "status_label") or self.status_label is None:
            return
        try:
            cur_text = str(self.status_label.cget("text"))
            self.set_status(
                cur_text,
                level=getattr(self, "_last_status_level", "normal"),
                text_color=getattr(self, "_last_status_custom_color", None),
            )
        except Exception:
            pass

    def _refresh_theme_widgets(self) -> None:
        """外観モード切替時に tk / ttk および動的色ウィジェット全体を即時再描画する。"""
        ui_theme.apply_ttk_theme()
        if hasattr(self, "listbox") and self.listbox is not None:
            ui_theme.apply_tk_listbox_theme(self.listbox)
            try:
                prev_sel_path = getattr(self, "_last_selected_record_path", None)
                self.refresh_records_list(preserve_selection_path=prev_sel_path, trigger_select=False)
            except Exception:
                pass
        if hasattr(self, "header_frame") and self.header_frame is not None:
            try:
                self.update_header()
            except Exception:
                pass
        if hasattr(self, "main_mic_canvas") and self.main_mic_canvas is not None:
            try:
                self._update_main_mic_display()
            except Exception:
                pass
        self._reapply_soap_text_tags()
        self._reapply_status_bar_theme()
        if getattr(self, "mini_gui", None) is not None:
            try:
                self.mini_gui.refresh_theme()
            except Exception:
                pass

    def _set_appearance_mode(self, mode_string: str):
        """CustomTkinter の外観変更コールバック（OS テーマ動的変更時にも tk/ttk 要素を追従させる）。"""
        super()._set_appearance_mode(mode_string)
        if (
            getattr(self, "_theme_widgets_ready", False)
            and not getattr(self, "_is_closing", False)
            and not getattr(self, "_suppress_auto_theme_refresh", False)
        ):
            try:
                if self.winfo_exists():
                    self._refresh_theme_widgets()
            except Exception:
                pass

    def apply_ui_appearance_mode(self, mode: Optional[str]) -> str:
        """外観モードを即時適用し、メイン画面・miniGUI・tk/ttk 要素を同期更新する。"""
        self._suppress_auto_theme_refresh = True
        try:
            normalized = ui_theme.apply_appearance_mode(mode)
        finally:
            self._suppress_auto_theme_refresh = False
        self._current_appearance_mode = normalized
        self._refresh_theme_widgets()
        return normalized

    @staticmethod
    def _parse_audio_retention_mode(
        raw_mode: Optional[Union[str, AudioRetentionMode]],
        *,
        default: AudioRetentionMode,
    ) -> AudioRetentionMode:
        if isinstance(raw_mode, AudioRetentionMode):
            return raw_mode
        if isinstance(raw_mode, str) and raw_mode.strip().lower() in ConfigManager.VALID_AUDIO_RETENTION_MODES:
            try:
                return AudioRetentionMode(raw_mode.strip().lower())
            except ValueError:
                return default
        return default

    def _resolve_startup_audio_retention_mode(
        self,
        *,
        explicit_mode: Optional[Union[str, AudioRetentionMode]] = None,
    ) -> AudioRetentionMode:
        """起動時の送信後音声保持モードを決定する。

        - 明示引数 `explicit_mode` があれば最優先。
        - 通常起動では保存値または既定（モード A: `keep_until_confirm_or_exit`）。
        - 自動テストモードでは `app_settings.json` に明示指定がある場合のみそれを採用し、
          未指定時は既存テスト互換のためモード B (`delete_on_soap_receipt`) を採用。
        """
        if explicit_mode is not None:
            return self._parse_audio_retention_mode(
                explicit_mode,
                default=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT,
            )
        is_test = _is_test_automation_mode()
        default_mode = (
            AudioRetentionMode.DELETE_ON_SOAP_RECEIPT
            if is_test
            else self._parse_audio_retention_mode(
                ConfigManager.DEFAULT_AUDIO_RETENTION_MODE,
                default=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT,
            )
        )
        cm = getattr(self, "config_manager", None)
        if cm is None:
            return default_mode
        try:
            if is_test:
                settings_path = getattr(cm, "app_settings_path", None)
                if settings_path and os.path.isfile(settings_path):
                    with open(settings_path, "r", encoding="utf-8") as f:
                        raw_disk = json.load(f)
                    if isinstance(raw_disk, dict) and "audio_retention_mode" in raw_disk:
                        return self._parse_audio_retention_mode(
                            raw_disk.get("audio_retention_mode"),
                            default=AudioRetentionMode.DELETE_ON_SOAP_RECEIPT,
                        )
                return AudioRetentionMode.DELETE_ON_SOAP_RECEIPT
            if hasattr(cm, "get_ui_preferences"):
                prefs = cm.get_ui_preferences()
                if isinstance(prefs, dict):
                    return self._parse_audio_retention_mode(
                        prefs.get("audio_retention_mode"),
                        default=default_mode,
                    )
        except Exception:
            pass
        return default_mode

    def apply_audio_retention_mode(
        self,
        mode: Optional[Union[str, AudioRetentionMode]],
    ) -> AudioRetentionMode:
        """送信後音声保持モードを即時反映する（既に一時保持済みのセッション内音声は即削除しない）。"""
        resolved = self._parse_audio_retention_mode(
            mode,
            default=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT,
        )
        self.retention_policy = AudioRetentionPolicy(resolved)
        if hasattr(self, "header_frame") and self.header_frame is not None:
            try:
                self.update_header()
            except Exception:
                pass
        return resolved

    def _on_other_settings_saved(self, prefs: dict):
        if isinstance(prefs, dict) and "appearance_mode" in prefs:
            self.apply_ui_appearance_mode(prefs.get("appearance_mode"))
        if isinstance(prefs, dict) and "audio_retention_mode" in prefs:
            self.apply_audio_retention_mode(prefs.get("audio_retention_mode"))
        self._apply_hotkey_preferences(prefs)
        if self.mini_gui is not None:
            self.mini_gui.set_topmost(bool(prefs.get("minigui_topmost", True)))
            self.mini_gui.set_layout(str(prefs.get("minigui_layout", "vertical")))
            self._sync_mini_gui()
        self.set_status("その他設定を保存・反映しました", level="normal")

    def _on_settings_backup_imported(self, applied_sections: list[str]):
        hotkey_results = None
        if "general_settings" in applied_sections:
            prefs = self.config_manager.get_ui_preferences()
            self.apply_ui_appearance_mode(prefs.get("appearance_mode"))
            self.apply_audio_retention_mode(prefs.get("audio_retention_mode"))
            self._apply_hotkey_preferences(prefs)
            if self.hotkey_manager is not None:
                hotkey_results = self.hotkey_manager.last_results
            if self.mini_gui is not None:
                self.mini_gui.set_topmost(bool(prefs.get("minigui_topmost", True)))
                self.mini_gui.set_layout(str(prefs.get("minigui_layout", "vertical")))
                self.mini_gui.refresh_theme()
        self.set_status("設定バックアップをインポートしました", level="normal")
        return hotkey_results

    # ------------------------------------------------------------------
    # Phase 2B: グローバルショートカット & miniGUI 連携
    # ------------------------------------------------------------------
    def _init_global_hotkeys(self):
        try:
            if self.hotkey_manager is None:
                self.hotkey_manager = HotkeyManager()
            prefs = self.config_manager.get_ui_preferences() if self.config_manager else {}
            self._apply_hotkey_preferences(prefs)
            if self._hotkey_after_id is None and not self._is_closing:
                self._hotkey_after_id = self.after(100, self._poll_hotkeys)
        except Exception as e:
            self.logger.warning(f"グローバルショートカット初期化失敗（継続）: {get_safe_error_summary(e)}")

    def _apply_hotkey_preferences(self, prefs: dict):
        if self.hotkey_manager is None:
            if _is_test_automation_mode():
                return
            self.hotkey_manager = HotkeyManager()
        results = self.hotkey_manager.apply_enabled(
            {
                ACTION_RECORD_TOGGLE: bool(prefs.get("hotkey_record_enabled", True)),
                ACTION_MINIGUI_TOGGLE: bool(prefs.get("hotkey_minigui_enabled", True)),
            }
        )
        failed = [r.message for r in results.values() if r.enabled and not r.registered]
        if failed:
            self.logger.warning(f"グローバルショートカット一部未登録: {' / '.join(failed)}")
            self.set_status(f"ショートカット注意: {failed[0]}", level="warning")

    def _poll_hotkeys(self):
        self._hotkey_after_id = None
        if self._is_closing or self.hotkey_manager is None:
            return
        try:
            for action in self.hotkey_manager.poll():
                if action == ACTION_RECORD_TOGGLE:
                    self._toggle_record_from_hotkey()
                elif action == ACTION_MINIGUI_TOGGLE:
                    self._toggle_mini_gui()
        except Exception:
            pass
        if not self._is_closing:
            self._hotkey_after_id = self.after(100, self._poll_hotkeys)

    def _unregister_hotkeys(self):
        if self._hotkey_after_id:
            try:
                self.after_cancel(self._hotkey_after_id)
            except Exception:
                pass
            self._hotkey_after_id = None
        if self.hotkey_manager is not None:
            try:
                self.hotkey_manager.unregister_all()
            except Exception:
                pass

    def _is_modal_grab_active(self) -> bool:
        try:
            grabbed = self.grab_current()
            return grabbed is not None and grabbed is not self
        except Exception:
            return False

    def _toggle_record_from_hotkey(self):
        if (
            self._is_closing
            or getattr(self, "is_sending", False)
            or getattr(self, "is_playing", False)
            or self._is_modal_grab_active()
        ):
            return
        if self.is_recording:
            self._on_record_stop()
        else:
            self._on_record_start()

    def _toggle_mini_gui(self):
        if self._is_closing or getattr(self, "is_sending", False) or self._is_modal_grab_active():
            return
        if self.mini_gui is not None:
            self._restore_from_mini_gui()
        else:
            self._enter_mini_gui()

    def _on_minigui_pos_changed(self, x: int, y: int):
        if self.config_manager is None:
            return
        try:
            self.config_manager.save_minigui_position(int(x), int(y))
        except Exception:
            pass

    def _enter_mini_gui(self):
        if self._is_closing:
            return
        if self.mini_gui is not None:
            try:
                self.mini_gui.lift()
                self.mini_gui.focus_force()
            except Exception:
                pass
            return
        try:
            from mini_gui_window_ctk import MiniGuiWindow
            prefs = (
                self.config_manager.get_ui_preferences()
                if self.config_manager
                else {"minigui_layout": "vertical", "minigui_topmost": True, "minigui_pos": None}
            )
            self.mini_gui = MiniGuiWindow(
                self,
                on_start_record=self._on_record_start,
                on_stop_record=self._on_record_stop,
                on_restore=self._restore_from_mini_gui,
                on_position_change=self._on_minigui_pos_changed,
                layout=str(prefs.get("minigui_layout", "vertical")),
                topmost=bool(prefs.get("minigui_topmost", True)),
                initial_pos=prefs.get("minigui_pos"),
            )
            self._sync_mini_gui()
            self.withdraw()
            self.mini_gui.lift()
        except Exception as e:
            self.mini_gui = None
            ctk_messagebox.show_error(
                "miniGUI 起動エラー",
                f"miniGUI 表示への切り替えに失敗しました:\n{get_safe_error_summary(e)}",
                parent=self,
            )

    def _restore_from_mini_gui(self):
        if self.mini_gui is not None:
            mg = self.mini_gui
            self.mini_gui = None
            mg.close()
        try:
            self.deiconify()
            self.lift()
            self.focus_force()
        except Exception:
            pass

    def _sync_mini_gui(self):
        if self.mini_gui is None:
            return
        try:
            m, s = divmod(int(getattr(self, "timer_seconds", 0)), 60)
            can_start = (
                (not self.is_recording)
                and (not getattr(self, "is_sending", False))
                and str(getattr(self, "btn_start_record", None).cget("state") if hasattr(self, "btn_start_record") else "normal") == "normal"
            )
            self.mini_gui.update_state(
                environment=getattr(self, "current_env", "UNCONFIGURED"),
                prod_count=getattr(self, "_last_prod_count", 0),
                test_count=getattr(self, "_last_test_count", 0),
                is_recording=bool(self.is_recording),
                elapsed_text=f"{m:02d}:{s:02d}",
                volume_level=float(getattr(self, "_last_volume_level", 0.0)),
                warning_state=str(getattr(self, "_last_vol_warning_state", "normal")),
                can_start=can_start,
            )
        except Exception:
            pass

    def _on_open_dict_dialog(self):
        """音声認識補助辞書設定画面 (CustomTkinter版) をモーダル表示"""
        if self.is_recording:
            ctk_messagebox.show_warning("録音中の操作制限", "現在録音（診察）中です。設定を変更するには録音を停止してください。", parent=self)
            return
        if getattr(self, "is_sending", False):
            ctk_messagebox.show_warning("送信中の操作制限", "現在AI送信中です。設定を変更するには送信の完了をお待ちください。", parent=self)
            return
        try:
            from dict_dialog_ctk import DictionarySettingsDialog
            DictionarySettingsDialog(
                parent=self,
                config_manager=self.config_manager,
                on_settings_saved=self._on_dict_settings_saved,
            )
        except Exception as e:
            ctk_messagebox.show_error(
                "補助辞書設定画面起動エラー",
                f"補助辞書設定画面の起動に失敗しました:\n{get_safe_error_summary(e)}\n\n"
                "再度ボタンを押して起動するか、アプリの再起動をお試しください。\n"
                "上記にて改善しない場合は、アプリの再インストールをする必要があります。\n"
                "（※録音済みの音声データは保持されます）",
                parent=self,
            )

    def _on_dict_settings_saved(self, updated_data: dict):
        self.set_status("音声認識補助辞書の設定を更新・保存しました", level="normal")

    def _format_consultation_header(self, wav_filepath: str) -> str:
        """
        WAVファイル名または更新日時と音声長さから診察（録音）開始・終了・所要時間を計算。
        soundfile(LGPL)を使わず標準ライブラリ wave を使用。
        計算不能な場合は推測値を捏造せず空文字を返却。
        """
        try:
            if not os.path.exists(wav_filepath):
                return ""

            # .mesaenc / WAV の再生秒数を算出
            duration_secs = int(round(self._get_audio_duration_seconds(wav_filepath)))

            fname = os.path.basename(wav_filepath)
            start_dt = None
            # ファイル名から開始時刻を抽出: YYYYMMDD_HHMMSS-YYYYMMDD_HHMMSS_*.wav または YYYYMMDD_HHMMSS*.wav
            if len(fname) >= 15 and fname[:8].isdigit() and fname[8] == "_" and fname[9:15].isdigit():
                try:
                    start_dt = datetime.datetime.strptime(fname[:15], "%Y%m%d_%H%M%S")
                except Exception:
                    pass

            if not start_dt:
                mtime = os.path.getmtime(wav_filepath)
                start_dt = datetime.datetime.fromtimestamp(mtime - duration_secs)

            end_dt = start_dt + datetime.timedelta(seconds=duration_secs)

            # 秒数を切り捨てて計算の整合性を保持
            start_truncated = start_dt.replace(second=0, microsecond=0)
            end_truncated = end_dt.replace(second=0, microsecond=0)

            diff_mins = int((end_truncated - start_truncated).total_seconds() // 60)
            if diff_mins < 1:
                diff_mins = 1  # 最低1分

            start_str = start_truncated.strftime("%H:%M")
            end_str = end_truncated.strftime("%H:%M")

            return f"【診察時間】 {start_str}〜{end_str}（診察時間: 約{diff_mins}分）\n--------------------------------------------------\n\n"
        except Exception:
            return ""

    def _on_open_profile_dialog(self):
        """AI接続設定画面 (CustomTkinter版) をモーダル表示"""
        if self.is_recording:
            ctk_messagebox.show_warning("録音中の操作制限", "現在録音（診察）中です。設定を変更するには録音を停止してください。", parent=self)
            return
        if getattr(self, "is_sending", False):
            ctk_messagebox.show_warning("送信中の操作制限", "現在AI送信中です。設定を変更するには送信の完了をお待ちください。", parent=self)
            return
        try:
            from profile_dialog_ctk import ProfileSettingsDialog
            dlg = ProfileSettingsDialog(
                parent=self,
                config_manager=self.config_manager,
                on_profile_activated=self._on_profile_activated,
            )
            self.wait_window(dlg)
            self.update_header()
        except Exception as e:
            ctk_messagebox.show_error(
                "AI接続設定画面起動エラー",
                f"AI接続設定画面の起動に失敗しました:\n{get_safe_error_summary(e)}\n\n"
                "再度ボタンを押して起動するか、アプリの再起動をお試しください。\n"
                "上記にて改善しない場合は、アプリの再インストールをする必要があります。\n"
                "（※録音済みの音声データは保持されます）",
                parent=self,
            )

    def _on_profile_activated(self, active_p: Optional[dict]):
        """プロファイルがアクティブ化された時（または未選択状態になった時）の反映処理"""
        # AI接続設定の保存・切り替え後は「別モデル動作」の1回通知キャッシュをリセットする
        notified_set = vars(self).get("_notified_model_mismatches")
        if isinstance(notified_set, set):
            notified_set.clear()

        if not active_p:
            self.current_env = "UNCONFIGURED"
            self.update_header(None)
            self.refresh_records_list()
            self.logger.info("プロファイル未選択状態 (UNCONFIGURED)")
            self.set_status(
                "接続先プロファイルが未選択です (UNCONFIGURED)。AI接続設定から選択してください。",
                level="normal"
            )
            return

        env = active_p.get("environment", "TEST")
        self.current_env = env
        self.update_header(active_p)
        self.refresh_records_list()
        prov = active_p.get("provider", "")
        name = active_p.get("name", "")
        self.logger.info(f"プロファイル切り替え: {name} (環境: {env})")
        self.set_status(
            f"アクティブプロファイルを変更しました: {name} [{env}] ({prov})",
            level="normal"
        )

    def _start_transmission_thread(self, target_path: str, send_mode: str, is_external: bool):
        """
        非同期 Worker スレッドによる送信パイプラインの起動
        【重要設計】
        1. 送信開始時に (target_path, send_mode, is_external, current_env, active_profile) の
           完全なイミュータブル・スナップショットを採取。
           送信中にユーザーが一覧の選択を変えたり、プロファイルを切り替えても、
           進行中の送信処理・API設定・元音声削除対象が絶対にすり替わらない。
        2. 送信前バリデーション (事前検証):
           認証情報欠落・設定不備がある場合は送信スレッドやUI切替を行わず即時中断。
           元WAVファイルを1バイトたりとも破損・削除させない。
        3. 資格情報分離:
           APIキーは keyring から厳格取得。os.environ["GEMINI_API_KEY"] による汚染を完全排除。
        """
        if not os.path.exists(target_path):
            fname = os.path.basename(target_path)
            ctk_messagebox.show_error("送信対象ファイル未検出", f"送信対象の音声ファイルが見つかりません。\n\nファイル: {fname}", parent=self)
            return

        # 1. スナップショットの採取
        snapshot_target_path = target_path
        snapshot_send_mode = send_mode
        snapshot_is_external = is_external

        # 接続プロファイルの検証（ファイル破損や海外リージョン等の設定不正の事前検知）
        if self.config_manager and hasattr(self.config_manager, "load_profiles_with_status"):
            _, status, details = self.config_manager.load_profiles_with_status()
            if status in ("region_violation", "corrupt", "unsupported_version", "decrypt_error", "io_error"):
                err_msg = details.get("message") or details.get("error") or "設定ファイルに不正な値が含まれています。"
                self.logger.warning(
                    f"[監査ログ] 設定検証で拒否: 接続プロファイル設定エラー ({err_msg}) ｜ APIリクエスト未実施"
                )
                ctk_messagebox.show_error(
                    "接続プロファイル設定エラー",
                    "接続プロファイルの設定にエラーがあります。\n\n"
                    "設定ファイルが不正に書き換えられたか、破損している可能性があります。\n"
                    "「AI接続設定」画面を開き、設定内容をご確認・修正してください。\n\n"
                    "※元音声ファイルは保護されています。",
                    parent=self,
                )
                return

        snapshot_profile = self._get_active_profile_for_env(self.current_env)
        if not snapshot_profile:
            ctk_messagebox.show_error(
                "接続先エラー",
                "アクティブな接続プロファイルが設定されていません。\n「AI接続設定」画面からプロファイルを選択・保存してください。\n※元音声ファイルは保護されています。",
                parent=self,
            )
            return
        snapshot_env = snapshot_profile.environment
        fname = os.path.basename(snapshot_target_path)

        # プロンプト設定および時間情報設定のスナップショット採取（送信処理中の設定変更から完全分離）
        snapshot_soap_instructions = (
            self.config_manager.load_soap_instructions()
            if self.config_manager
            else ConfigManager.DEFAULT_SOAP_INSTRUCTIONS
        )
        snapshot_include_time = True
        if self.config_manager:
            try:
                app_settings = self.config_manager.load_app_settings()
                snapshot_include_time = bool(app_settings.get("include_consultation_time", True))
            except Exception:
                snapshot_include_time = True

        snapshot_time_header = (
            self._format_consultation_header(snapshot_target_path)
            if snapshot_include_time
            else ""
        )

        # 音声認識補助辞書のスナップショット採取（送信処理中の設定変更から完全分離）
        snapshot_dict_prompt = ""
        snapshot_dict_data = None
        if self.config_manager:
            try:
                snapshot_dict_prompt = (
                    self.config_manager.get_formatted_dictionary_prompt().strip()
                )
            except Exception:
                snapshot_dict_prompt = ""
            if hasattr(self.config_manager, "load_dictionary"):
                try:
                    snapshot_dict_data = self.config_manager.load_dictionary()
                except Exception:
                    snapshot_dict_data = None

        # プロンプト本文と辞書補助情報の結合 (辞書が有効かつ用語が存在する場合のみ末尾に結合)
        if snapshot_dict_prompt:
            snapshot_combined_prompt = f"{snapshot_soap_instructions}\n\n{snapshot_dict_prompt}"
        else:
            snapshot_combined_prompt = snapshot_soap_instructions

        # 2. 事前検証 (Pre-flight Validation)
        # 音声種別（PROD / TEST / UNKNOWN / 外部）の環境突き合わせ判定
        user_consented = False
        fname = os.path.basename(snapshot_target_path)
        audio_env = "EXTERNAL" if snapshot_is_external else self.detect_env_from_filename(snapshot_target_path, records_dir=self.records_dir)
        prov_status = None
        prov_details = {}

        # 2-1. 鍵管理機構の健全性検証 (HEALTHY または RESTORED_FROM_BACKUP のみ送信許可)
        vault_permitted = (
            getattr(self, "vault_manager", None) is not None
            and self.vault_manager.is_transmission_permitted(getattr(self, "vault_status", None))
            and getattr(self, "active_key", None) is not None
            and getattr(self, "validator", None) is not None
        )
        source_type = "EXTERNAL" if snapshot_is_external else "MESA_RECORDING"
        if not vault_permitted:
            st_val = getattr(self.vault_status, "value", str(getattr(self, "vault_status", "UNKNOWN")))
            self.logger.warning(
                f"[監査ログ] 送信拒否 (鍵管理異常): status={st_val} ｜ 音声種別={source_type} ｜ APIリクエスト未実施"
            )
            ctk_messagebox.show_error(
                "送信不可 (鍵管理ステータス異常)",
                f"音声出自検証鍵が利用できないため、送信を中止しました。\n\n"
                f"ステータス: {st_val}\n\n"
                "鍵が未初期化、消失、または資格情報マネージャーにアクセス障害が発生しています。\n"
                "安全のためテスト環境・本番環境ともにすべての音声送信がブロックされています。\n\n"
                "※元音声ファイルは保護されています。",
                parent=self,
            )
            return

        # 2-2. 音声ファイルの読み込み可能性チェック
        try:
            with open(snapshot_target_path, "rb") as f:
                raw_bytes = f.read()
        except (PermissionError, OSError) as e:
            self.logger.warning(f"音声ファイル読み込みエラー (ファイルロック中またはアクセス拒否): {get_safe_error_summary(e)}")
            ctk_messagebox.show_error(
                "送信エラー (ファイルアクセス拒否)",
                f"音声ファイルを開くことができませんでした:\n\n{get_safe_error_summary(e)}\n\n"
                "ファイルが別プロセス（メディアプレイヤーやセキュリティスキャン等）で使用されている可能性があります。\n\n"
                "※元音声ファイルは保護されています。",
                parent=self,
            )
            return

        # 2-3. 音声ファイルのインメモリ出自検証
        pending_recovered_promotion = None
        try:
            prov_status, prov_details = self.validator.validate_in_memory(
                raw_bytes, filename=fname, is_external=snapshot_is_external
            )
        except Exception as pe:
            self.logger.warning(f"出自検証中にエラーが発生したため送信を拒否: {get_safe_error_summary(pe)}")
            safe_pe = PrivacySanitizingFilter.sanitize_text(str(pe))
            ctk_messagebox.show_error(
                "送信不可 (出自検証例外)",
                f"音声データの検証中にエラーが発生しました:\n{safe_pe}\n\n※元音声ファイルは保護されています。",
                parent=self,
            )
            return

        # 2-3. 環境別ポリシー判定
        if snapshot_env == "PRODUCTION":
            if prov_status == ProvenanceStatus.VERIFIED_PROD:
                # 正常または要確認の本番署名付き音声
                pass
            elif prov_status in (
                ProvenanceStatus.UNSIGNED_UNKNOWN,
                ProvenanceStatus.UNSIGNED_FAULT_RECORDING,
            ):
                # RECOVERED_PROD の厳格な再検証（確定署名は全事前検証通過後に実施）
                key_info = self._get_active_key_info() if hasattr(self, "_get_active_key_info") else None
                rec_info = self.get_recovered_audio_info(snapshot_target_path, key_info=key_info)
                lifecycle_st = self.get_recording_lifecycle_status(snapshot_target_path, key_info=key_info)

                is_valid_recovered_prod = (
                    lifecycle_st == RecordingLifecycleStatus.RECOVERED
                    and rec_info is not None
                    and rec_info.get("env") == "PROD"
                )
                if is_valid_recovered_prod:
                    user_consented = True
                    pending_recovered_promotion = ("PROD", key_info)
                    self.logger.info(
                        f"[監査ログ] RECOVERED_PROD 送信前検証通過 (確定署名保留): ファイル={fname} ｜ 音声種別=RECOVERED_PROD"
                    )
                else:
                    self.logger.warning(
                        f"[監査ログ] 送信拒否 (出自不一致/未署名): PROD環境ではVERIFIED_PRODまたは正当なRECOVERED_PROD以外の音声送信は禁止されています (status={getattr(prov_status, 'value', str(prov_status))}) ｜ 音声種別={source_type} ｜ APIリクエスト未実施"
                    )
                    ctk_messagebox.show_error(
                        "送信不可 (出自検証エラー)",
                        f"本番環境への送信が拒否されました。\n\n"
                        f"ステータス: {getattr(prov_status, 'value', str(prov_status))}\n"
                        f"詳細: {prov_details.get('reason', '本番環境で録音された正規の署名音声または復旧音声ではありません。')}\n\n"
                        "本番環境では未署名音声や他環境の音声、改ざんされた音声の送信は固く禁止されています。\n\n"
                        "※元音声ファイルは保護されています。",
                        parent=self,
                    )
                    return
            else:
                self.logger.warning(
                    f"[監査ログ] 送信拒否 (出自不一致/未署名): PROD環境ではVERIFIED_PROD以外の音声送信は禁止されています (status={getattr(prov_status, 'value', str(prov_status))}) ｜ 音声種別={source_type} ｜ APIリクエスト未実施"
                )
                ctk_messagebox.show_error(
                    "送信不可 (出自検証エラー)",
                    f"本番環境への送信が拒否されました。\n\n"
                    f"ステータス: {getattr(prov_status, 'value', str(prov_status))}\n"
                    f"詳細: {prov_details.get('reason', '本番環境で録音された正規の署名音声ではありません。')}\n\n"
                    "本番環境では未署名音声や他環境の音声、改ざんされた音声の送信は固く禁止されています。\n\n"
                    "※元音声ファイルは保護されています。",
                    parent=self,
                )
                return

        elif snapshot_env == "TEST":
            # RECOVERED_PROD の TEST 送信拒否
            key_info = self._get_active_key_info() if hasattr(self, "_get_active_key_info") else None
            rec_info = self.get_recovered_audio_info(snapshot_target_path, key_info=key_info)
            if rec_info and rec_info.get("env") == "PROD":
                self.logger.warning(
                    f"[監査ログ] 送信拒否 (環境不一致): RECOVERED_PROD録音音声をTEST環境へ送信することは禁止されています ｜ 音声種別=RECOVERED_PROD ｜ APIリクエスト未実施"
                )
                ctk_messagebox.show_error(
                    "送信不可 (環境不一致)",
                    "この音声は【本番環境】で録音された復旧音声（RECOVERED_PROD）です。\n\n"
                    "医療情報安全管理および誤送信防止のため、テスト環境への送信は固く禁止されています。\n\n"
                    "※元音声ファイルは保護されています。",
                    parent=self,
                )
                return

            is_prod_audio = (audio_env == "PROD" or prov_status == ProvenanceStatus.VERIFIED_PROD)
            if is_prod_audio:
                self.logger.warning(
                    f"[監査ログ] 送信拒否 (環境不一致): PROD録音音声をTEST環境へ送信することは禁止されています ｜ 音声種別={source_type} ｜ APIリクエスト未実施"
                )
                ctk_messagebox.show_error(
                    "送信不可 (環境不一致)",
                    "この音声は【本番環境】で録音された実患者データとして識別されています。\n\n"
                    "医療情報安全管理および誤送信防止のため、テスト環境への送信は固く禁止されています。\n\n"
                    "本番環境プロファイルに切り替えてから送信するか、不要な場合はリストから削除してください。\n\n"
                    "※元音声ファイルは保護されています。",
                    parent=self,
                )
                return

            if prov_status in (
                ProvenanceStatus.UNSIGNED_UNKNOWN,
                ProvenanceStatus.UNSIGNED_FAULT_RECORDING,
                ProvenanceStatus.UNSIGNED_LEGACY,
            ):
                lifecycle_st = self.get_recording_lifecycle_status(snapshot_target_path, key_info=key_info)
                is_valid_recovered_test = (
                    lifecycle_st == RecordingLifecycleStatus.RECOVERED
                    and rec_info is not None
                    and rec_info.get("env") == "TEST"
                )
                if is_valid_recovered_test:
                    user_consented = True
                    pending_recovered_promotion = ("TEST", key_info)
                    self.logger.info(
                        f"[監査ログ] RECOVERED_TEST 送信前検証通過 (確定署名保留): ファイル={fname} ｜ 音声種別=RECOVERED_TEST"
                    )
                else:
                    confirm = self._prompt_unsigned_consent(prov_status, snapshot_profile, fname)
                    if not confirm:
                        self.logger.info(f"[監査ログ] ユーザー同意が得られなかったため未署名音声の送信を中断 ｜ 音声種別={source_type}")
                        return
                    user_consented = True
            elif prov_status == ProvenanceStatus.VERIFIED_TEST:
                # 正常な TEST 署名付き音声
                pass
            else:
                self.logger.warning(
                    f"[監査ログ] 送信拒否 (完全性異常): {getattr(prov_status, 'value', str(prov_status))} ｜ 理由={prov_details.get('reason')} ｜ 音声種別={source_type} ｜ APIリクエスト未実施"
                )
                ctk_messagebox.show_error(
                    "送信不可 (音声破損または改ざん検知)",
                    f"音声ファイルの検証に失敗しました。\n\n"
                    f"ステータス: {getattr(prov_status, 'value', str(prov_status))}\n"
                    f"詳細: {prov_details.get('reason')}\n\n"
                    "音声データが破損しているか、改変された可能性があるため送信できません。\n\n"
                    "※元音声ファイルは保護されています。",
                    parent=self,
                )
                return

        if snapshot_env == "PRODUCTION":
            if snapshot_profile.provider == "vertex_ai":
                if snapshot_profile.auth_type != "adc":
                    ctk_messagebox.show_error(
                        "本番接続エラー",
                        "本番環境 (Vertex AI) は ADC 認証のみ許可されています。\n「AI接続設定」からプロファイル設定を修正してください。\n※元音声ファイルは保護されています。",
                        parent=self,
                    )
                    return
                if snapshot_profile.region not in ("asia-northeast1", "asia-northeast2"):
                    self.logger.warning(
                        f"[監査ログ] 設定検証で拒否: 本番リージョン不正 (指定値={snapshot_profile.region}) ｜ APIリクエスト未実施"
                    )
                    ctk_messagebox.show_error(
                        "本番リージョン不正",
                        f"本番環境のリージョンは国内（東京/大阪）のみ許可されています。\n指定値: {snapshot_profile.region}\n「AI接続設定」から国内リージョンを選択してください。\n※元音声ファイルは保護されています。",
                        parent=self,
                    )
                    return
            elif snapshot_profile.provider == "amivoice_bedrock":
                if snapshot_profile.auth_type != "dual_api_key":
                    ctk_messagebox.show_error(
                        "本番接続エラー",
                        "本番環境 (AmiVoice + Amazon Bedrock) は2鍵APIキー認証のみ許可されています。\n「AI接続設定」からプロファイル設定を修正してください。\n※元音声ファイルは保護されています。",
                        parent=self,
                    )
                    return
                if snapshot_profile.region != "ap-northeast-1":
                    self.logger.warning(
                        f"[監査ログ] 設定検証で拒否: 本番リージョン不正 (指定値={snapshot_profile.region}) ｜ APIリクエスト未実施"
                    )
                    ctk_messagebox.show_error(
                        "本番リージョン不正",
                        f"本番環境の AmiVoice + Amazon Bedrock は東京 (ap-northeast-1) のみ許可されています。\n指定値: {snapshot_profile.region}\n※元音声ファイルは保護されています。",
                        parent=self,
                    )
                    return
                if not str(snapshot_profile.model or "").strip().startswith("jp."):
                    ctk_messagebox.show_error(
                        "本番モデル設定不正",
                        f"Amazon Bedrock のモデルは国内推論プロファイル (jp.*) のみ許可されています。\n指定値: {snapshot_profile.model}\n※元音声ファイルは保護されています。",
                        parent=self,
                    )
                    return
            else:
                ctk_messagebox.show_error(
                    "本番接続エラー",
                    "本番環境は AmiVoice + Amazon Bedrock または Vertex AI (ADC) のみ許可されています。\n「AI接続設定」からプロファイル設定を修正してください。\n※元音声ファイルは保護されています。",
                    parent=self,
                )
                return
        else:  # TEST 環境
            if snapshot_profile.provider == "google_ai_studio":
                has_key = False
                ref = snapshot_profile.credential_ref
                if ref:
                    try:
                        import keyring
                        store = ProfileCredentialStore(keyring_module=keyring)
                        ai_studio_key = store.get_account_secret(ref)
                        if ai_studio_key:
                            PrivacySanitizingFilter.register_secret(ai_studio_key)
                        has_key = bool(ai_studio_key)
                    except Exception:
                        has_key = False
                if not has_key:
                    ctk_messagebox.show_error(
                        "テスト認証エラー",
                        "Google AI Studio 用の API キーが登録されていません。\n「AI接続設定」画面を開き、APIキーを設定・保存してください。\n※元音声ファイルは保護されています。",
                        parent=self,
                    )
                    return

        if snapshot_profile.provider == "amivoice_bedrock":
            if snapshot_profile.region != "ap-northeast-1" or not str(snapshot_profile.model or "").strip().startswith("jp."):
                ctk_messagebox.show_error(
                    "接続設定エラー",
                    "AmiVoice + Amazon Bedrock は東京リージョン (ap-northeast-1) および国内推論プロファイル (jp.*) のみ許可されています。\n「AI接続設定」をご確認ください。\n※元音声ファイルは保護されています。",
                    parent=self,
                )
                return
            has_stt = False
            has_llm = False
            ref = snapshot_profile.credential_ref
            if ref:
                try:
                    import keyring
                    store = ProfileCredentialStore(keyring_module=keyring)
                    stt_val = store.get_secret(ref, CredentialSlot.STT)
                    llm_val = store.get_secret(ref, CredentialSlot.LLM)
                    if stt_val:
                        PrivacySanitizingFilter.register_secret(stt_val)
                    if llm_val:
                        PrivacySanitizingFilter.register_secret(llm_val)
                    has_stt = bool(stt_val)
                    has_llm = bool(llm_val)
                except Exception:
                    has_stt = False
                    has_llm = False
            if not (has_stt and has_llm):
                ctk_messagebox.show_error(
                    "認証キー未設定エラー",
                    "AmiVoice + Amazon Bedrock 用の2種類の API キー（AmiVoice / Amazon Bedrock）が登録されていません。\n「AI接続設定」画面を開き、両方のAPIキーを設定・保存してください。\n※元音声ファイルは保護されています。",
                    parent=self,
                )
                return

        if snapshot_profile.provider == "vertex_ai" and not snapshot_profile.project_id:
            ctk_messagebox.show_error(
                "プロジェクトID設定エラー",
                "Vertex AIを利用するプロファイルではGoogle CloudプロジェクトIDの設定が必須です。\n「AI接続設定」からプロジェクトIDを設定してください。\n※元音声ファイルは保護されています。",
                parent=self,
            )
            return

        # 2.5 モデル一覧ファイル (model_catalog.json) の状態確認
        snapshot_catalog_data, snapshot_catalog_status, _ = load_model_catalog_with_status()
        if snapshot_catalog_status in ("missing", "corrupt"):
            proceed_without_temp = ctk_messagebox.ask_yes_no(
                "モデル一覧ファイル確認",
                "モデル一覧ファイル（model_catalog.json）が見つからないか破損しているため、"
                "temperature パラメータを指定せずに送信します。\n\n"
                "このまま送信してもよろしいですか？\n"
                "（※「いいえ」を選ぶと送信を中止し、元の音声は保持されます）",
                parent=self,
            )
            if not proceed_without_temp:
                self.logger.info(
                    "[監査ログ] モデル一覧ファイル異常に伴いユーザー選択で送信を中止 ｜ APIリクエスト未実施"
                )
                self.set_status("送信が中止されました（元音声ファイルは保持されています）", level="normal")
                return

        # 2.6 正当な復旧音声 (RECOVERED_PROD / RECOVERED_TEST) の確定署名昇格
        # 全事前検証通過後にのみ署名し、再読込・再検証が成功してからペア .meta を削除する (Fail-Closed)
        if pending_recovered_promotion is not None:
            rec_env_tag, rec_key_info = pending_recovered_promotion
            expected_status = (
                ProvenanceStatus.VERIFIED_PROD
                if rec_env_tag == "PROD"
                else ProvenanceStatus.VERIFIED_TEST
            )
            signed_ok = False
            try:
                signed_ok = bool(
                    rec_key_info
                    and SafeWaveWriter.sign_existing_wav_file(
                        snapshot_target_path,
                        env=snapshot_env,
                        key_info=rec_key_info,
                        rec_status=RecordingStatus.INTERRUPTED,
                    )
                )
            except Exception as sign_err:
                self.logger.warning(f"復旧音声の確定署名中に例外: {get_safe_error_summary(sign_err)}")
                signed_ok = False

            if not signed_ok:
                self.logger.error(
                    f"[監査ログ] 送信拒否 (復旧音声確定署名失敗): 環境={snapshot_env} ｜ 音声種別=RECOVERED_{rec_env_tag} ｜ APIリクエスト未実施"
                )
                ctk_messagebox.show_error(
                    "送信不可 (復旧音声の確定署名エラー)",
                    "復旧音声への署名確定に失敗したため、安全保護のため送信を中止しました。\n"
                    "元の音声ファイルおよび復旧メタデータはそのまま保持されています。",
                    parent=self,
                )
                return

            try:
                with open(snapshot_target_path, "rb") as rf:
                    reloaded_bytes = rf.read()
                recheck_status, recheck_details = self.validator.validate_in_memory(
                    reloaded_bytes, filename=fname, is_external=snapshot_is_external
                )
            except Exception as recheck_err:
                self.logger.error(f"復旧音声の再検証中に例外: {get_safe_error_summary(recheck_err)}")
                ctk_messagebox.show_error(
                    "送信不可 (復旧音声再検証エラー)",
                    "署名確定後の音声データ再検証に失敗したため、送信を中止しました。\n"
                    "元の音声ファイルは保持されています。",
                    parent=self,
                )
                return

            if recheck_status != expected_status:
                self.logger.error(
                    f"[監査ログ] 送信拒否 (復旧音声再検証不一致): expected={expected_status.value}, actual={getattr(recheck_status, 'value', str(recheck_status))} ｜ APIリクエスト未実施"
                )
                ctk_messagebox.show_error(
                    "送信不可 (復旧音声再検証エラー)",
                    f"署名確定後の音声データ検証に失敗しました（詳細: {recheck_details.get('reason', 'ステータス不一致')}）。\n"
                    "安全保護のため送信を中止しました。",
                    parent=self,
                )
                return

            meta_path = os.path.splitext(snapshot_target_path)[0] + ".meta"
            if os.path.exists(meta_path):
                if not _remove_file_with_retry(meta_path):
                    self.logger.warning("復旧音声の確定署名後にペア .meta の削除に失敗しました (音声本体は署名済み)")
            self.logger.info(
                f"[監査ログ] 復旧音声を確定署名して送信許可: ファイル={fname}, 昇格先={recheck_status.value}"
            )
            try:
                if hasattr(self, "refresh_records_list"):
                    self.refresh_records_list()
            except Exception as ref_err:
                self.logger.warning(f"復旧音声昇格後の一覧再描画に失敗: {get_safe_error_summary(ref_err)}")

        # 3. UI 送信中状態への移行
        is_two_stage = is_two_stage_profile(snapshot_profile)
        self._set_sending_ui_state(True)
        self.is_cancelling = False
        first_step_label = "[1/3]" if is_two_stage else "[1/2]"
        self.set_status(
            f"送信開始 [{snapshot_env} - {snapshot_profile.provider}]: {fname} -> {first_step_label} Ogg Opus 圧縮・サイズ検証中...",
            level="normal"
        )

        # 送信先情報の解決と監査ログ出力
        if snapshot_profile.provider == "amivoice_bedrock":
            endpoint = f"acp-api.amivoice.com -> bedrock-runtime.{snapshot_profile.region or 'ap-northeast-1'}.amazonaws.com"
        elif snapshot_profile.provider == "vertex_ai":
            endpoint = f"{snapshot_profile.region}-aiplatform.googleapis.com"
        else:
            endpoint = "generativelanguage.googleapis.com"
        region_str = (
            f", リージョン={snapshot_profile.region}"
            if snapshot_profile.provider in ("vertex_ai", "amivoice_bedrock") and snapshot_profile.region
            else ""
        )
        self._current_endpoint = endpoint
        self._current_model = snapshot_profile.model
        self._send_start_time = time.time()
        self.logger.info(
            f"[監査ログ] 送信開始: 環境={snapshot_env}, プロバイダー={snapshot_profile.provider}, "
            f"接続先={endpoint}{region_str}, モデル={snapshot_profile.model}"
        )

        def worker_job():
            result = None

            def _notify_ui(stage: str, stage_msg: str):
                if not self._is_closing:
                    self.transmission_queue.put(("PROGRESS", stage, stage_msg))

            try:
                # 資格情報取得 & クライアント初期化
                client = None
                try:
                    client = AIClient(snapshot_profile, api_key=None)
                except Exception as init_err:
                    if snapshot_profile.provider == "vertex_ai" and is_adc_init_exception(init_err):
                        self.logger.warning(
                            "[監査ログ] AIClient初期化失敗: ADC認証情報未検出または無効 ｜ APIリクエスト未実施"
                        )
                        err_msg = "ADC認証エラー（認証情報なし／再認証が必要）"
                        err_detail = format_adc_reauth_guidance("send")
                        err_code = "ADC_AUTH_ERROR"
                        err_type = "AuthError"
                    else:
                        self.logger.warning(
                            "[監査ログ] AIClient初期化失敗: 設定検証で拒否 ｜ APIリクエスト未実施"
                        )
                        err_msg = "AI接続クライアント初期化エラー"
                        err_detail = "AIクライアントの初期化に失敗しました。設定画面でプロファイル設定をご確認ください。"
                        err_code = "CLIENT_INIT_ERROR"
                        err_type = "UnexpectedException"
                    result = {
                        "success": False,
                        "message": err_msg,
                        "detail": err_detail,
                        "error_code": err_code,
                        "error_type": err_type,
                        "source_retained": True,
                        "endpoint": "未接続",
                        "is_mock": False,
                        "profile_id": snapshot_profile.id,
                        "provider": snapshot_profile.provider,
                        "profile_name": snapshot_profile.name,
                        "time_header": snapshot_time_header,
                    }
                    if not self._is_closing:
                        self.transmission_queue.put(
                            (
                                "FINISHED",
                                result,
                                snapshot_target_path,
                                snapshot_send_mode,
                                snapshot_is_external,
                                snapshot_env,
                            )
                        )
                    return

                actual_endpoint = client.get_actual_endpoint()
                self._current_endpoint = actual_endpoint

                # SOAP生成指示 (辞書補助情報を含むスナップショット値を使用し送信中の編集影響を排除)
                prompt = snapshot_combined_prompt

                processor = AudioProcessor(client)

                def _on_proc_progress(stg: str, msg: str):
                    prefix = f"送信中 [{snapshot_env} - {snapshot_profile.provider}]: {fname} -> "
                    if is_two_stage:
                        if stg == "compressing":
                            ui_text = f"{prefix}[1/3] Ogg Opus 圧縮・サイズ検証中..."
                        elif stg == "stt_waiting":
                            ui_text = f"{prefix}[2/3] AmiVoice (nolog) で音声を文字起こし中..."
                        elif stg == "llm_waiting":
                            ui_text = f"{prefix}[3/3] Amazon Bedrock (東京/JP) で SOAP 下書きを生成中..."
                        elif stg == "completed":
                            ui_text = f"{prefix}AI応答受領・完了処理中..."
                        else:
                            ui_text = f"{prefix}{msg}"
                    else:
                        if stg == "compressing":
                            ui_text = f"{prefix}[1/2] Ogg Opus 圧縮・サイズ検証中..."
                        elif stg == "cloud_waiting":
                            ui_text = f"{prefix}[2/2] クラウドAIへ送信・推論待機中..."
                        elif stg == "completed":
                            ui_text = f"{prefix}AI応答受領・完了処理中..."
                        else:
                            ui_text = f"{prefix}{msg}"
                    _notify_ui(stg, ui_text)

                # 送信後に音声を保持する設定（モード A / TEST 保持送信 / 外部音声）のときのみタイムスタンプ生成を有効化
                policy_snapshot = getattr(self, "retention_policy", None)
                snapshot_enable_timestamps = bool(
                    snapshot_is_external
                    or snapshot_send_mode == "keep_audio"
                    or (
                        policy_snapshot is not None
                        and policy_snapshot.mode == AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT
                    )
                )

                res = processor.process_audio(
                    snapshot_target_path,
                    prompt_text=prompt,
                    is_external=snapshot_is_external,
                    progress_callback=_on_proc_progress,
                    validator=getattr(self, "validator", None),
                    user_consented=user_consented,
                    current_env=snapshot_env,
                    catalog_data=snapshot_catalog_data,
                    catalog_status=snapshot_catalog_status,
                    dictionary_data=snapshot_dict_data,
                    enable_timestamps=snapshot_enable_timestamps,
                )
                result = {
                    "success": res.get("success", False),
                    "text": res.get("text", ""),
                    "finish_reason": res.get("finish_reason", None),
                    "message": res.get("message", "実API送信完了"),
                    "detail": res.get("detail", ""),
                    "error_code": res.get("error_code", "UNKNOWN"),
                    "error_type": res.get("error_type", "UnknownException"),
                    "status_code": res.get("status_code", None),
                    "bytes_sent": res.get("bytes_sent", 0),
                    "mime_type": res.get("mime_type", "audio/ogg"),
                    "source_retained": res.get("source_retained", os.path.exists(snapshot_target_path)),
                    "actual_model": res.get("actual_model", None),
                    "model_match_status": res.get("model_match_status", "unconfirmed"),
                    "temperature_sent": res.get("temperature_sent", None),
                    "temperature_reason": res.get("temperature_reason", None),
                    "configured_model": snapshot_profile.model,
                    "endpoint": actual_endpoint,
                    "is_mock": False,
                    "profile_id": snapshot_profile.id,
                    "provider": snapshot_profile.provider,
                    "profile_name": snapshot_profile.name,
                    "time_header": snapshot_time_header,
                    "timestamp_map": dict(res.get("timestamp_map") or {}),
                    "has_timestamps": bool(res.get("has_timestamps", False)),
                }

            except Exception:
                result = {
                    "success": False,
                    "text": "",
                    "finish_reason": "SYSTEM_ERROR",
                    "message": "送信処理エラー",
                    "detail": "音声の送信処理中に予期せぬエラーが発生しました。システム管理者へお問い合わせください。",
                    "error_code": "SYSTEM_ERROR",
                    "error_type": "UnexpectedException",
                    "source_retained": os.path.exists(snapshot_target_path),
                    "endpoint": "未接続",
                    "is_mock": False,
                    "profile_id": snapshot_profile.id,
                    "provider": snapshot_profile.provider,
                    "profile_name": snapshot_profile.name,
                    "time_header": snapshot_time_header,
                }

            if not self._is_closing:
                self.transmission_queue.put(
                    (
                        "FINISHED",
                        result,
                        snapshot_target_path,
                        snapshot_send_mode,
                        snapshot_is_external,
                        snapshot_env,
                    )
                )

        self.active_send_worker = threading.Thread(target=worker_job, daemon=True)
        self.active_send_worker.start()
        self._poll_transmission_queue()

    def _poll_transmission_queue(self):
        """メインスレッドで非同期Workerの結果キューをポーリング（Tkinterスレッド安全性を維持）"""
        if self._is_closing:
            return
        try:
            while True:
                item = self.transmission_queue.get_nowait()
                if isinstance(item, tuple) and item[0] == "PROGRESS":
                    _, stage, message = item
                    if self.is_sending and not self.is_cancelling:
                        self.set_status(message, level="normal")
                else:
                    if isinstance(item, tuple) and item[0] == "FINISHED":
                        (_, res, p, m, ext, env) = item
                    else:
                        (res, p, m, ext, env) = item
                    self._on_transmission_finished(
                        result=res,
                        snapshot_target_path=p,
                        snapshot_send_mode=m,
                        snapshot_is_external=ext,
                        snapshot_env=env,
                    )
        except queue.Empty:
            pass

        if self.is_sending and not self._is_closing:
            self.tx_after_id = self.after(50, self._poll_transmission_queue)

    def _update_profile_verification_fields_on_disk(
        self,
        profile_id: Optional[str],
        updates: dict,
        remove_keys: tuple[str, ...] = (),
        only_adc: bool = False,
        audit_log_msg: Optional[str] = None,
    ) -> bool:
        """Fail-Closed (is_profiles_save_permitted) を厳守しつつ、対象プロファイルの
        状態フィールドのみをディスク上で更新し、ヘッダー表示を再同期する共通ヘルパー。
        """
        cfg = getattr(self, "config_manager", None)
        if not cfg or not hasattr(cfg, "save_profiles"):
            return False

        if hasattr(cfg, "is_profiles_save_permitted") and not cfg.is_profiles_save_permitted():
            if hasattr(self, "logger") and self.logger:
                self.logger.warning(
                    "[B01 Fail-Closed] profiles.dat 異常のため、プロファイル状態の更新をスキップしました"
                )
            return False

        try:
            saved_profiles = None
            if hasattr(cfg, "load_profiles_with_status"):
                res = cfg.load_profiles_with_status()
                if isinstance(res, tuple) and len(res) >= 1 and isinstance(res[0], list):
                    saved_profiles = [dict(p) if isinstance(p, dict) else p for p in res[0]]
            elif hasattr(cfg, "load_profiles"):
                res = cfg.load_profiles()
                if isinstance(res, list):
                    saved_profiles = [dict(p) if isinstance(p, dict) else p for p in res]

            if not isinstance(saved_profiles, list):
                return False

            updated = False
            for p in saved_profiles:
                if not isinstance(p, dict):
                    continue
                matched = (p.get("id") == profile_id) if profile_id else bool(p.get("is_active"))
                if matched and (not only_adc or is_adc_profile(p)):
                    changed = any(p.get(k) != v for k, v in updates.items()) or any(rk in p for rk in remove_keys)
                    if changed:
                        for k, v in updates.items():
                            p[k] = v
                        for rk in remove_keys:
                            p.pop(rk, None)
                        p["updated_at"] = datetime.datetime.now().isoformat()
                        updated = True
                    break

            if updated:
                cfg.save_profiles(saved_profiles)
                if audit_log_msg and hasattr(self, "logger") and self.logger:
                    self.logger.info(audit_log_msg)
                if hasattr(self, "update_header"):
                    self.update_header()
            return updated
        except Exception as e:
            if hasattr(self, "logger") and self.logger:
                self.logger.warning(f"プロファイル状態の更新に失敗しました: {get_safe_error_summary(e)}")
            return False

    def _reset_profile_verification_on_auth_error(self, profile_id: Optional[str] = None) -> bool:
        """送信時に API キー失効・認証エラー（401）が検知された場合、対象プロファイルの
        確認状態をディスク上で unverified に戻し、メイン画面ヘッダー表示を更新する。
        Fail-Closed (is_profiles_save_permitted) を厳守する。
        """
        return self._update_profile_verification_fields_on_disk(
            profile_id=profile_id,
            updates={
                "api_verification_status": "unverified",
                "last_actual_model": "",
                "model_match_status": "",
            },
            remove_keys=("last_latency",),
            only_adc=False,
            audit_log_msg="[監査ログ] 送信時認証エラー(401)に伴い、対象プロファイルの接続確認状態を未確認へ更新しました",
        )

    def _reset_active_adc_verification_on_auth_error(self, profile_id: Optional[str] = None) -> bool:
        """送信時に ADC 認証切れ・資格情報不在が検知された場合、対象 ADC プロファイルの
        確認状態をディスク上で unverified に戻し、メイン画面ヘッダー表示を更新する。
        Fail-Closed (is_profiles_save_permitted) を厳守する。
        """
        return self._update_profile_verification_fields_on_disk(
            profile_id=profile_id,
            updates={
                "api_verification_status": "unverified",
                "last_actual_model": "",
                "model_match_status": "",
            },
            remove_keys=("last_latency",),
            only_adc=True,
            audit_log_msg="[監査ログ] 送信時ADC認証エラーに伴い、対象プロファイルの接続確認状態を未確認へ更新しました",
        )

    def _on_transmission_finished(
        self,
        result: dict,
        target_path: str = None,
        send_mode: str = "normal",
        is_external: bool = False,
        snapshot_target_path: str = None,
        snapshot_send_mode: str = None,
        snapshot_is_external: bool = None,
        snapshot_env: str = None,
    ):
        """Worker 完了時のコールバック (スナップショット引数と通常引数の両方に対応)"""
        try:

            if snapshot_target_path is not None:
                path = snapshot_target_path
                mode = snapshot_send_mode
                ext = snapshot_is_external
                env = snapshot_env
            else:
                path = target_path
                mode = send_mode
                ext = is_external
                env = snapshot_env if snapshot_env is not None else self.current_env

            # ユーザーキャンセル時
            if self.is_cancelling:
                self.logger.info("中止された送信の結果は破棄されました")
                self.set_status(
                    "送信が中止されました（元音声ファイルは安全に保持されています）",
                    level="normal"
                )
                self.is_cancelling = False
                return

            elapsed = time.time() - getattr(self, "_send_start_time", time.time())
            endpoint = result.get("endpoint") or getattr(self, "_current_endpoint", "unknown")
            model = getattr(self, "_current_model", "unknown")

            # Step 1: AI応答の技術的正常完了判定
            # (1) success is True
            # (2) finish_reason == "STOP" (厳格一致)
            # (3) 返却テキストが存在し、strip後に空文字列でないこと
            if not result or result.get("success") is not True:
                err_msg = result.get("message", "送信失敗") if isinstance(result, dict) else "不明なエラー"
                err_det = result.get("detail", "") if isinstance(result, dict) else ""
                raw_code = result.get("error_code") if isinstance(result, dict) else None
                raw_type = result.get("error_type") if isinstance(result, dict) else None
                raw_status = result.get("status_code") if isinstance(result, dict) else None

                # 固定許可リストによる検証
                ALLOWED_CODES = {
                    "TIMEOUT", "HTTP_429", "HTTP_401", "HTTP_403", "HTTP_404", "HTTP_5XX",
                    "API_ERROR", "NETWORK_ERROR", "SYSTEM_ERROR", "FILE_NOT_FOUND",
                    "FILE_LOCKED", "AUDIO_CORRUPTED", "SIZE_EXCEEDED", "CONVERSION_ERROR",
                    "CLIENT_INIT_ERROR", "ADC_AUTH_ERROR", "TEMPERATURE_UNSUPPORTED",
                    "ANTHROPIC_USE_CASE_REQUIRED", "AWS_ACCOUNT_VERIFYING",
                    "MODEL_NOT_AVAILABLE_FOR_ACCOUNT", "ZDR_RETENTION_CONFLICT",
                    "HTTP_400", "CONTEXT_LENGTH_EXCEEDED",
                    "AMIVOICE_ERROR", "AMIVOICE_CONFIG_ERROR", "EMPTY_TRANSCRIPT", "BEDROCK_ERROR",
                    "INVALID_ENVIRONMENT", "VALIDATOR_MISSING", "INVALID_VALIDATOR",
                    "VALIDATION_EXCEPTION", "INVALID_VALIDATION_RESULT", "UNKNOWN_STATUS",
                    "INVALID_DETAILS", "PERMISSION_CHECK_EXCEPTION", "PROVENANCE_REJECTED",
                    "INVALID_PCM_PAYLOAD", "PCM_PAYLOAD_MISSING", "COMPRESSION_DENIED",
                }
                ALLOWED_TYPES = {"TimeoutException", "APIError", "RequestError", "UnexpectedException", "AuthError", "ProviderApiError"}

                safe_code = raw_code if raw_code in ALLOWED_CODES else "SYSTEM_ERROR"
                safe_type = raw_type if raw_type in ALLOWED_TYPES else "UnexpectedException"
                status_code = raw_status if (isinstance(raw_status, int) and not isinstance(raw_status, bool) and 100 <= raw_status <= 599) else None

                # 監査ログ出力: endpoint は完全廃止、固定コードと固定例外種別、および検証済み整数ステータスのみ記録
                if status_code is not None:
                    self.logger.error(
                        f"[監査ログ] 音声送信失敗: 分類={safe_code}, HTTPステータス={status_code}, 例外種別={safe_type}"
                    )
                else:
                    self.logger.error(
                        f"[監査ログ] 音声送信失敗: 分類={safe_code}, 例外種別={safe_type}"
                    )

                # 認証切れ・資格情報無効時は接続確認済み状態を未確認へ戻す
                if safe_code == "ADC_AUTH_ERROR" or (
                    safe_code == "HTTP_401" and isinstance(result, dict) and result.get("provider") == "vertex_ai"
                ):
                    target_pid = result.get("profile_id") if isinstance(result, dict) else None
                    self._reset_active_adc_verification_on_auth_error(target_pid)
                elif safe_code == "HTTP_401" and isinstance(result, dict) and result.get("provider") == "amivoice_bedrock":
                    target_pid = result.get("profile_id") if isinstance(result, dict) else None
                    self._reset_profile_verification_on_auth_error(target_pid)

                # ステータスバー表示
                self.set_status(f"送信失敗: {err_msg}", level="error")

                # 元録音ファイルの存在確認表示（断定・完全性保証表現の排除）
                source_retained = result.get("source_retained", False) if isinstance(result, dict) else False
                if source_retained is True:
                    retained_notice = "\n\n※元の録音ファイルが残っていることを確認しました。録音一覧から状態をご確認ください。"
                else:
                    retained_notice = "\n\n※元の録音ファイルの状態を確認できませんでした。録音一覧をご確認ください。"

                dialog_body = f"{err_msg}\n\n{err_det}{retained_notice}" if err_det else f"{err_msg}{retained_notice}"
                ctk_messagebox.show_error(
                    "AI通信・生成エラー",
                    dialog_body,
                    parent=self,
                )
                return

            raw_text = result.get("text", "")
            if isinstance(raw_text, str):
                raw_text = raw_text.strip()
            else:
                raw_text = ""

            if not raw_text:
                self.logger.error(f"[監査ログ] 音声送信失敗: 送信先={endpoint}, エラー=AIから空の応答が返されました")
                self.set_status("送信エラー: AI から空の応答が返されました (元音声は保持)", level="error")
                ctk_messagebox.show_error(
                    "AI通信・生成エラー",
                    "AIモデルから空の応答が返されました。\n\n※元の録音データは安全に保持されています。",
                    parent=self,
                )
                return

            raw_finish_reason = result.get("finish_reason")
            finish_reason = raw_finish_reason.value if isinstance(raw_finish_reason, Enum) else raw_finish_reason
            if finish_reason not in ("STOP", "end_turn"):
                fail_reason = f"AI生成未完了 (finish_reason: {raw_finish_reason})"
                self.logger.error(f"[監査ログ] 音声送信中断: 送信先={endpoint}, 理由={fail_reason}")
                self.set_status(f"送信失敗: {fail_reason} (元音声は保持されています)", level="error")
                ctk_messagebox.show_error(
                    "AI通信・生成エラー",
                    f"AIモデルの応答が完了しませんでした（finish_reason: {raw_finish_reason}）。\n\n※元の録音データは安全に保持されています。",
                    parent=self,
                )
                return

            time_header = result.get("time_header", "")
            if time_header and not raw_text.startswith("【診察時間】"):
                display_text = f"{time_header}{raw_text}"
            else:
                display_text = raw_text

            # Step 2 & 3: GUI への SOAP テキスト挿入 (例外発生時は安全に元音声を保持)
            gui_insert_success = False
            try:
                self.text_result.delete("1.0", "end")
                self.text_result.insert("1.0", display_text)
                self._reset_soap_undo_stack()
                self.has_unsaved_soap = True
                gui_insert_success = True
            except Exception as e:
                gui_insert_success = False
                safe_e = get_safe_error_summary(e)
                self.logger.error(f"GUIへのSOAP挿入に失敗しました: {safe_e}")
                self.set_status("SOAP表示エラー: 画面への反映に失敗しました (元音声は保持)", level="error")
                ctk_messagebox.show_error(
                    "SOAP表示エラー",
                    f"カルテ下書きの画面表示に失敗しました。\n\n詳細: {safe_e}\n\n※元の録音データは安全に保持されています。",
                    parent=self,
                )
                return

            self._apply_soap_highlights()
            target_fname = os.path.basename(path) if path else "unknown"
            is_mock = result.get("is_mock", False)
            mode_tag = "[オフライン]" if is_mock else "[実API]"

            # Step 4: 保持ポリシー＆ホワイトリスト検証 (明示的許可判定)
            deletion_permitted = False
            decision = None
            try:
                policy = vars(self).get("retention_policy")
                if policy is not None:
                    decision = policy.should_delete_after_soap(
                        env=env,
                        send_mode=mode,
                        is_external=ext,
                    )
                    deletion_permitted = bool(decision.should_delete)
                else:
                    deletion_permitted = is_audio_deletion_permitted(env, mode, ext)
            except Exception:
                deletion_permitted = False

            target_label = self._format_short_target_label(path, is_external=bool(ext))
            cache = vars(self).get("session_soap_cache")

            if not deletion_permitted:
                is_deferred_mode_a = bool(
                    (not ext)
                    and mode == "normal"
                    and decision is not None
                    and decision.reason == "deferred_until_confirm_or_exit"
                )
                if not ext and path and os.path.exists(path) and cache is not None:
                    entry = SessionSoapEntry(
                        filepath=path,
                        display_label=target_label,
                        soap_text=display_text,
                        status=STATUS_SENT,
                        timestamp_map=dict(result.get("timestamp_map") or {}),
                        has_timestamps=bool(result.get("has_timestamps", False)),
                        env=env or "TEST",
                        is_test_keep_mode=(mode == "keep_audio"),
                        is_external=False,
                        auto_delete_on_exit=is_deferred_mode_a,
                    )
                    cache.put(entry)
                    self._displayed_soap_filepath = entry.filepath
                    self._external_soap_filepath = None
                    self._external_soap_timestamp_map = {}
                    self._update_soap_target_label(target_label)
                    self._update_listbox_badge_in_place(path)
                else:
                    self._displayed_soap_filepath = None
                    ext_ts_map = dict(result.get("timestamp_map") or {})
                    if ext and path and path.lower().endswith(".wav") and os.path.exists(path) and ext_ts_map:
                        self._external_soap_filepath = os.path.abspath(path)
                        self._external_soap_timestamp_map = ext_ts_map
                    else:
                        self._external_soap_filepath = None
                        self._external_soap_timestamp_map = {}
                    self._update_soap_target_label(target_label)
                # キャッシュ・対象録音確定後にタイムスタンプタグと要確認ハイライトを反映
                self._apply_soap_highlights()

                # ホワイトリスト非該当またはモード A 一時保持: 元音声を確実に保持
                if ext is True:
                    del_status = "削除不要(保持)"
                    self.set_status(
                        f"{mode_tag} 外部音声からSOAP下書きを受信しました ｜ 外部元ファイル ({target_fname}) は保護されています",
                        level="success"
                    )
                elif mode == "keep_audio":
                    del_status = "保持設定(削除せず)"
                    self.set_status(
                        f"{mode_tag} SOAP下書きを受信しました ｜ 元音声 ({target_fname}) は保持されています (検証用)",
                        level="success"
                    )
                elif is_deferred_mode_a:
                    del_status = "一時保持(聞き直し対応・終了時自動削除)"
                    self.set_status(
                        f"{mode_tag} SOAP下書きを受信しました ｜ 元音声 ({target_fname}) は一時保持中（聞き直し可・通常終了時に自動削除）",
                        level="success"
                    )
                else:
                    del_status = "保持(未許可モード・環境)"
                    self.set_status(
                        f"{mode_tag} SOAP下書きを受信しました ｜ 元音声 ({target_fname}) は保持されています",
                        level="success"
                    )
            else:
                # Step 5: ホワイトリスト許可時のみ元音声ファイル＋DEK（または旧 .meta）を一体削除
                outcome = self._delete_recording_file(path) if path else DeletionOutcome(file_deleted=True, dek_deleted=True)
                del_success = outcome.file_deleted
                if not del_success and outcome.error:
                    self.logger.warning(f"音声ファイルの自動削除に失敗: {PrivacySanitizingFilter.sanitize_text(outcome.error)}")

                if del_success:
                    del_status = "削除成功"
                    if cache is not None and path:
                        cache.remove(path)
                    self._displayed_soap_filepath = None
                    self._external_soap_filepath = None
                    self._external_soap_timestamp_map = {}
                    self._update_soap_target_label(f"{target_label} 削除済" if target_label else "")
                    self._apply_soap_highlights()
                    rescan_failed = False
                    try:
                        if hasattr(self, "refresh_records_list"):
                            self.refresh_records_list(trigger_select=False)
                    except Exception as e:
                        rescan_failed = True
                        safe_e = get_safe_error_summary(e)
                        self.logger.warning(f"録音一覧の再同期に失敗: {safe_e}")

                    env_tag = "PROD保護" if env == "PRODUCTION" else "TEST"
                    if rescan_failed:
                        self.set_status(
                            f"⚠️ 送信元音声 ({target_fname}) を自動削除しましたが、一覧の再同期に失敗しました ({env_tag})",
                            level="warning"
                        )
                    else:
                        self.set_status(
                            f"{mode_tag} SOAP下書きを受信しました ｜ 送信元音声 ({target_fname}) を自動削除しました ({env_tag})",
                            level="success"
                        )
                else:
                    # Step 6: 削除失敗時 (SOAP表示は維持、元音声は保持、ユーザーへ警告)
                    del_status = "削除失敗"
                    self._displayed_soap_filepath = None
                    self._external_soap_filepath = None
                    self._external_soap_timestamp_map = {}
                    self._update_soap_target_label(f"{target_label} 残存" if target_label else "")
                    self._apply_soap_highlights()
                    env_tag = "PROD" if env == "PRODUCTION" else "TEST"
                    self.set_status(
                        f"⚠️ {mode_tag} SOAP下書きを受信しましたが、音声ファイルの自動削除に失敗しました ({env_tag}) ｜ ファイルが残存しています",
                        level="error"
                    )
                    ctk_messagebox.show_warning(
                        "音声ファイル自動削除の失敗",
                        "SOAPカルテ下書きは正常に受信されましたが、送信元音声ファイルの自動削除に失敗しました。\n\n"
                        "ファイルが別プロセス等によってロックされている可能性があります。\n"
                        "音声ファイルはディスク上に残存していますので、手動で削除するか、終了時削除プロトコルをご利用ください。",
                        parent=self,
                    )

            actual_model = result.get("actual_model") if isinstance(result, dict) else None
            match_status = result.get("model_match_status") if isinstance(result, dict) else None
            configured_model = result.get("configured_model") if isinstance(result, dict) else model
            target_pid = result.get("profile_id") if isinstance(result, dict) else None

            if not is_mock and match_status in ("match", "mismatch", "unconfirmed"):
                stored_actual = actual_model if actual_model else "実処理モデル未確認"
                self._update_profile_verification_fields_on_disk(
                    profile_id=target_pid,
                    updates={
                        "last_actual_model": stored_actual,
                        "model_match_status": match_status,
                    },
                    only_adc=False,
                )

            actual_log_str = actual_model if actual_model else "実処理モデル未確認"
            if is_mock:
                temp_log_str = "モック"
            elif isinstance(result, dict) and "temperature_sent" in result:
                temp_sent = result.get("temperature_sent")
                temp_reason = result.get("temperature_reason")
                if temp_sent is not None:
                    temp_log_str = f"指定({temp_sent})"
                elif temp_reason == "catalog_unavailable":
                    temp_log_str = "非指定(カタログ異常)"
                elif temp_reason == "unlisted_omit":
                    temp_log_str = "非指定(未記載)"
                else:
                    temp_log_str = "非指定"
            else:
                temp_log_str = "未確認"
            self.logger.info(
                f"[監査ログ] 音声送信成功: 送信先={endpoint}, モデル={model}, "
                f"処理時間={elapsed:.1f}秒, 音声ファイル削除={del_status}, "
                f"実処理モデル={actual_log_str}, temperature={temp_log_str}"
            )

            notified_set = vars(self).get("_notified_model_mismatches")
            if not is_mock and match_status == "match" and target_pid and isinstance(notified_set, set):
                for item in list(notified_set):
                    if isinstance(item, tuple) and len(item) >= 1 and item[0] == target_pid:
                        notified_set.discard(item)

            if not is_mock and match_status == "mismatch" and actual_model:
                mismatch_key = (target_pid or "", configured_model or "", actual_model)
                if isinstance(notified_set, set) and mismatch_key not in notified_set:
                    notified_set.add(mismatch_key)
                    ctk_messagebox.show_warning(
                        "実処理モデルの自動切替通知",
                        f"設定モデル（{configured_model}）とは別のモデル（{actual_model}）で処理されました。\n\n"
                        "SOAP下書きは作成されています。このまま利用を続けることもできますが、"
                        "意図しないモデルの場合は「AI接続設定」からモデル設定を見直してください。\n"
                        "（※上部の状態表示が紫色「別モデル動作中」に切り替わります）",
                        parent=self,
                    )
        finally:
            self._set_sending_ui_state(False)

    def _on_copy_soap(self):
        raw_content = self.text_result.get("1.0", "end-1c")
        clipboard_content = strip_timestamps_for_clipboard(raw_content)
        self.clipboard_clear()
        self.clipboard_append(clipboard_content)
        self.has_unsaved_soap = False

        cache = getattr(self, "session_soap_cache", None)
        disp_path = getattr(self, "_displayed_soap_filepath", None)
        if cache is not None and disp_path and cache.contains(disp_path):
            cache.update_text(disp_path, raw_content, mark_unsaved_if_changed=False)
            cache.mark_copied(disp_path)
            self._update_listbox_badge_in_place(disp_path)

        self.btn_copy.configure(text="✓ クリップボードにコピーしました！", fg_color=ui_theme.BTN_SUCCESS_ACTIVE)
        self.set_status("クリップボードにカルテ下書きをコピーしました", level="success")
        old_after_id = getattr(self, "_copy_reset_after_id", None)
        if old_after_id:
            try:
                self.after_cancel(old_after_id)
            except Exception:
                pass
            self._copy_reset_after_id = None

        def _reset_copy_button():
            self._copy_reset_after_id = None
            if getattr(self, "_is_closing", False):
                return
            try:
                if self.winfo_exists() and hasattr(self, "btn_copy") and self.btn_copy.winfo_exists():
                    if getattr(self, "is_sending", False):
                        self.btn_copy.configure(text="📋 クリップボードへコピー")
                    else:
                        self.btn_copy.configure(text="📋 クリップボードへコピー", fg_color=ui_theme.BTN_SUCCESS_BG)
            except Exception:
                pass

        self._copy_reset_after_id = self.after(2000, _reset_copy_button)

    # ------------------------------------------------------------------
    # 正常終了時処理 (PROD 残存音声確認モーダル & 未保存カルテ保護 & 録音中終了抑止)
    # ------------------------------------------------------------------
    def on_close_requested(self):
        # 0. 送信処理中の終了要求抑止 (ISSUE-B06: 送信中は一切の終了シーケンスを拒否)
        if getattr(self, "is_sending", False):
            ctk_messagebox.show_warning(
                "送信処理中",
                "現在、AIへの送信処理中です。\n\n"
                "送信が完了するまでお待ちください。\n"
                "送信を中止する場合は、画面上の『送信を中止する』ボタンを使用してください。\n\n"
                "送信処理が終了した後、改めてアプリを終了してください。",
                parent=self,
            )
            return

        # 1. 録音中の場合は、録音を止めずにバックグラウンドで継続したまま確認モーダルを表示 (H-03)
        is_rec = getattr(self, "is_recording", False) or (
            hasattr(self, "recorder") and self.recorder and getattr(self.recorder, "is_recording", False)
        )
        if is_rec and not getattr(self, "_recording_discard_confirmed", False):
            if _is_test_automation_mode():
                if hasattr(self, "recorder") and self.recorder and self.recorder.is_recording:
                    try:
                        self.recorder.stop_recording(status=RecordingStatus.UNKNOWN)
                    except Exception:
                        pass
            else:
                self._show_recording_exit_modal()
                return

        self._is_closing = True
        self._sync_displayed_soap_to_cache(mark_unsaved_if_changed=False)

        # 2. 未コピーSOAPの確認（表示中＋メモリ保持中の未コピー件数を合算）
        cache = getattr(self, "session_soap_cache", None)
        uncopied_entries = cache.get_uncopied_entries() if cache is not None else []
        disp_path = getattr(self, "_displayed_soap_filepath", None)
        extra_unsaved = (
            1
            if (
                self.has_unsaved_soap
                and not (cache is not None and disp_path and cache.contains(disp_path))
            )
            else 0
        )
        total_uncopied = len(uncopied_entries) + extra_unsaved
        if total_uncopied > 0:
            if total_uncopied > 1:
                uncopied_msg = (
                    f"未コピーのカルテ下書きが {total_uncopied} 件あります。\n"
                    "終了すると画面・メモリ上の下書きおよび一時保持中の音声は消去されます。\n\n"
                    "終了してもよろしいですか？"
                )
            else:
                uncopied_msg = (
                    "生成されたカルテ下書きがクリップボードにコピーされていません。\n"
                    "終了してもよろしいですか？"
                )
            if not ctk_messagebox.ask_yes_no(
                "未コピーカルテの警告",
                uncopied_msg,
                parent=self,
            ):
                self._is_closing = False
                self._recording_discard_confirmed = False
                return

        # 3. 削除対象の事前集計（すべての終了確認が完了するまで 1 ファイルも削除しない）
        #    - existing_auto_delete_paths: モード A で通常送信された一時保持音声（本番・テスト共通）
        #      （※TEST「⚡ 音声を残して送信」および外部音声は対象外）
        #    - unsent_prod_paths: 上記以外の未送信 PROD 録音
        raw_auto_delete_paths = cache.get_auto_delete_on_exit_paths() if cache is not None else []
        existing_auto_delete_paths = [p for p in raw_auto_delete_paths if os.path.exists(p)]
        auto_delete_keys = {normalize_cache_key(p) for p in existing_auto_delete_paths}

        try:
            unsent_prod_paths = [
                p
                for p in self.get_remaining_prod_recordings()
                if normalize_cache_key(p) not in auto_delete_keys
            ]
        except Exception as e:
            self.logger.warning(f"残存PROD録音の取得に失敗しました: {get_safe_error_summary(e)}")
            unsent_prod_paths = []

        # 4. 残存音声に応じた終了確認（どの確認でも「戻る」なら 1 ファイルも削除せず作業画面へ戻る）
        if len(unsent_prod_paths) > 0:
            if _is_test_automation_mode():
                # 既存自動テスト互換（未送信 PROD モーダルは自動テスト既定では抑止）
                if existing_auto_delete_paths:
                    self._execute_exit_audio_deletions(existing_auto_delete_paths, has_prod_unsent=False)
                    return
            else:
                self._show_prod_exit_cleanup_modal(
                    unsent_prod_paths,
                    mode_a_sent_paths=existing_auto_delete_paths,
                )
                return
        elif len(existing_auto_delete_paths) > 0:
            confirm_msg = (
                f"カルテ作成済みの音声（{len(existing_auto_delete_paths)} 件）を削除して終了します。\n"
                "よろしいですか？\n\n"
                "・「戻る」を選ぶと削除せず作業画面へ戻ります。\n"
                "（※テスト環境の「音声を残して送信」や外部ファイルは削除されません）"
            )
            confirmed = ctk_messagebox.ask_yes_no(
                "終了確認（送信済み音声の削除）",
                confirm_msg,
                parent=self,
                yes_text="削除して終了",
                no_text="戻る",
                icon_type="question",
                btn_primary_color=ui_theme.BTN_DANGER_BG,
                btn_primary_hover=ui_theme.BTN_DANGER_HOVER,
                btn_primary_border=ui_theme.BTN_DANGER_BORDER,
                btn_primary_text=ui_theme.BTN_DANGER_TEXT,
            )
            if not confirmed:
                self._is_closing = False
                self._recording_discard_confirmed = False
                return
            self._execute_exit_audio_deletions(existing_auto_delete_paths, has_prod_unsent=False)
            return

        self._finalize_and_destroy()

    def _execute_exit_audio_deletions(
        self,
        paths_to_delete: list[str],
        *,
        has_prod_unsent: bool = False,
    ) -> None:
        """終了確認承諾後に、対象音声ファイル＋DEK を一体削除して終了する（失敗時は Fail-Safe 警告）。"""
        cache = getattr(self, "session_soap_cache", None)
        try:
            self._clear_playback_buffer()
        except Exception:
            pass

        purged = 0
        failed = 0
        failed_names: list[str] = []
        seen_keys: set[str] = set()

        for p in paths_to_delete:
            key = normalize_cache_key(p)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            try:
                if os.path.exists(p):
                    outcome = self._delete_recording_file(p)
                    if outcome.file_deleted:
                        purged += 1
                        if cache is not None:
                            cache.remove(p)
                    else:
                        failed += 1
                        failed_names.append(os.path.basename(p))
                else:
                    if cache is not None:
                        cache.remove(p)
            except Exception:
                failed += 1
                failed_names.append(os.path.basename(p))

        if failed > 0:
            self._is_closing = False
            self._recording_discard_confirmed = False
            try:
                if hasattr(self, "refresh_records_list"):
                    self.refresh_records_list(trigger_select=False)
            except Exception:
                pass

            files_list_str = "\n".join(f"・{fn}" for fn in failed_names)
            if has_prod_unsent:
                dialog_title = "本番録音削除失敗（個人情報残存リスク）"
                warn_msg = (
                    f"音声ファイル（{failed}件）の削除に失敗しました。\n"
                    "ファイルが別プロセス（メディアプレイヤーやセキュリティスキャン等）で使用されている可能性があります。\n\n"
                    "【重大な個人情報の残存リスク】\n"
                    "端末内に音声が残存しています。必ず音声ファイルを使用しているプロセスを確認・終了した上で、"
                    "手動で削除するか、終了時削除プロトコルで確実に削除してください。\n\n"
                    f"［残存ファイル］\n{files_list_str}\n\n"
                    "このまま終了しますか？（「戻る」を選ぶと他ソフトを閉じて削除を再試行できます）"
                )
            else:
                dialog_title = "終了時音声削除の失敗（ファイル残存リスク）"
                warn_msg = (
                    f"一時保持中だった送信済み音声ファイル（{failed}件）の終了時自動削除に失敗しました。\n"
                    "ファイルが別プロセス（セキュリティスキャン等）で使用されている可能性があります。\n\n"
                    "【個人情報残存リスク】\n"
                    "端末内に暗号化音声ファイルが残存しています。他プロセスを閉じて再試行するか、"
                    "手動で削除してください。\n\n"
                    f"［残存ファイル］\n{files_list_str}\n\n"
                    "このまま終了しますか？（「戻る」を選ぶと他ソフトを閉じて削除を再試行できます）"
                )

            cancel_and_return = ctk_messagebox.ask_yes_no(
                dialog_title,
                warn_msg,
                parent=self,
                yes_text="戻る（他ソフトを閉じて再試行）",
                no_text="リスクを承諾して終了",
                icon_type="warning",
                btn_primary_color=ui_theme.BTN_PRIMARY_DARK_BG,
                btn_primary_hover=ui_theme.BTN_PRIMARY_DARK_HOVER,
                btn_primary_border=ui_theme.BTN_PRIMARY_BORDER,
                btn_primary_text=ui_theme.BTN_PRIMARY_TEXT,
            )
            if cancel_and_return:
                self.set_status(
                    f"⚠️ 終了時の音声削除に失敗しました ({failed}件残存) ｜ ロック中のプロセスを終了して再度アプリを終了してください",
                    level="error",
                )
                return
            self._is_closing = True
            self.logger.warning(
                f"[監査ログ] 終了時音声削除失敗のまま終了承諾: 失敗={failed}件 (手動削除要)"
            )

        self._finalize_and_destroy(exit_purged=purged, exit_failed=failed)

    def _show_recording_exit_modal(self):
        """録音中に「×」が押された際の確認モーダル（録音はバックグラウンドで継続）"""
        top = ctk.CTkToplevel(self)
        top.title("録音中の終了確認")
        top.geometry("460x200")
        top.resizable(False, False)
        top.configure(fg_color=ui_theme.BG_WINDOW)
        top.transient(self)
        top.grab_set()

        ctk.CTkLabel(
            top,
            text="録音中の終了確認",
            font=app_font(size=14, weight="bold"),
            text_color=ui_theme.TEXT_ERROR,
        ).pack(padx=16, pady=(16, 6))

        ctk.CTkLabel(
            top,
            text=(
                "現在録音中です。アプリを終了しますか？\n\n"
                "※終了すると、現在録音中の音声は破棄されます。\n"
                "（誤って「×」を押した場合は「戻る」を押してください）"
            ),
            font=app_font(size=13),
            justify="center",
        ).pack(padx=16, pady=2)

        btn_f = ctk.CTkFrame(top, fg_color="transparent")
        btn_f.pack(pady=(14, 10))

        def on_cancel():
            top.grab_release()
            top.destroy()
            self._is_closing = False

        top.protocol("WM_DELETE_WINDOW", on_cancel)

        def on_discard_and_exit():
            top.grab_release()
            top.destroy()
            # 録音を安全に中止・破棄
            if hasattr(self, "recorder") and self.recorder:
                try:
                    self.recorder.cancel_recording()
                except Exception as e:
                    self.logger.warning(f"録音破棄エラー: {get_safe_error_summary(e)}")
            self.is_recording = False
            self._cleanup_recording_ui_on_cancel()
            self._recording_discard_confirmed = True

            # 続けて通常の終了フローへ進む（未コピーSOAP確認やPROD残存確認）
            self.on_close_requested()

        btn_cancel = ctk.CTkButton(
            btn_f,
            text="戻る（録音を継続）",
            width=160,
            command=on_cancel,
            font=app_font(size=13),
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_STRONG,
            border_width=2,
            corner_radius=4,
        )
        btn_cancel.pack(side="left", padx=10)

        btn_discard = ctk.CTkButton(
            btn_f,
            text="破棄して終了",
            width=140,
            command=on_discard_and_exit,
            font=app_font(size=13, weight="bold"),
            fg_color=ui_theme.BTN_DANGER_BG,
            hover_color=ui_theme.BTN_DANGER_HOVER,
            text_color=ui_theme.BTN_DANGER_TEXT,
            border_color=ui_theme.BTN_DANGER_BORDER,
            border_width=1,
            corner_radius=4,
        )
        btn_discard.pack(side="left", padx=10)

    def _cleanup_recording_ui_on_cancel(self):
        """録音破棄時のUIタイマー・音量バー等のリソース解放"""
        if hasattr(self, "timer_after_id") and self.timer_after_id:
            try:
                self.after_cancel(self.timer_after_id)
            except Exception:
                pass
            self.timer_after_id = None
        if hasattr(self, "vu_after_id") and self.vu_after_id:
            try:
                self.after_cancel(self.vu_after_id)
            except Exception:
                pass
            self.vu_after_id = None
        self.timer_seconds = 0
        if hasattr(self, "lbl_timer"):
            self.lbl_timer.configure(text="00:00")
        if hasattr(self, "volume_bar"):
            self.volume_bar.set(0.0)
        self._silence_started_at = None
        if hasattr(self, "lbl_volume_warning"):
            self.lbl_volume_warning.configure(text="")

    def _show_prod_exit_cleanup_modal(
        self,
        prod_recordings: list[str],
        mode_a_sent_paths: Optional[list[str]] = None,
    ):
        """PROD 未送信録音（およびモード A 送信済み一時保持音声）の終了時一括確認モーダル"""
        sent_paths = list(mode_a_sent_paths or [])
        top = ctk.CTkToplevel(self)
        has_sent = len(sent_paths) > 0
        top.title("終了確認（本番録音・送信済み音声の削除）" if has_sent else "本番環境の録音クリーンアップ確認")
        top.geometry("560x290" if has_sent else "520x260")
        top.resizable(False, False)
        top.configure(fg_color=ui_theme.BG_WINDOW)
        top.transient(self)
        try:
            top.grab_set()
        except Exception:
            pass

        if has_sent:
            headline = (
                f"未送信の本番録音（{len(prod_recordings)} 件）と"
                f"送信済み音声（{len(sent_paths)} 件）が残っています"
            )
            body_text = (
                "医療情報保護方針に基づき、本番録音および一時保持中の送信済み音声は\n"
                "端末内に残さない設計となっています。これらをすべて削除して終了しますか？\n\n"
                "・「戻る」を選ぶと、未送信・送信済みともに削除せず作業画面へ戻ります。\n"
                "（※テスト環境の「音声を残して送信」や外部ファイルは削除されません）"
            )
        else:
            headline = f"未送信の本番環境録音が {len(prod_recordings)} 件残っています"
            body_text = (
                "医療情報保護方針に基づき、本番録音データは端末内に残さない設計となっています。\n"
                "残存データを削除して終了しますか？\n"
                "（※テスト環境の音声や外部ファイルは削除されません）"
            )

        ctk.CTkLabel(
            top,
            text=headline,
            font=app_font(size=14, weight="bold"),
            text_color=ui_theme.TEXT_SUCCESS,
        ).pack(padx=16, pady=(20, 8))

        ctk.CTkLabel(
            top,
            text=body_text,
            font=app_font(size=13),
            justify="center",
        ).pack(padx=16, pady=4)

        btn_f = ctk.CTkFrame(top, fg_color="transparent")
        btn_f.pack(pady=(20, 12))

        def on_cancel():
            try:
                top.grab_release()
            except Exception:
                pass
            try:
                top.destroy()
            except Exception:
                pass
            self._active_exit_cleanup_modal = None
            self._is_closing = False
            self._recording_discard_confirmed = False

        top.protocol("WM_DELETE_WINDOW", on_cancel)

        def on_delete_and_exit():
            try:
                top.grab_release()
            except Exception:
                pass
            try:
                top.destroy()
            except Exception:
                pass
            self._active_exit_cleanup_modal = None
            self._execute_exit_audio_deletions(
                sent_paths + list(prod_recordings),
                has_prod_unsent=True,
            )

        top._headline_text = headline
        top._body_text = body_text
        top._on_cancel = on_cancel
        top._on_delete_and_exit = on_delete_and_exit
        self._active_exit_cleanup_modal = top

        ctk.CTkButton(
            btn_f,
            text="戻る",
            width=120,
            height=36,
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_STRONG,
            border_width=2,
            corner_radius=4,
            font=app_font(size=12, weight="bold"),
            command=on_cancel,
        ).pack(side="left", padx=8)

        ctk.CTkButton(
            btn_f,
            text="削除して終了",
            width=150,
            height=36,
            fg_color=ui_theme.BTN_DANGER_BG,
            hover_color=ui_theme.BTN_DANGER_HOVER,
            text_color=ui_theme.BTN_DANGER_TEXT,
            border_color=ui_theme.BTN_DANGER_BORDER,
            border_width=1,
            corner_radius=4,
            font=app_font(size=12, weight="bold"),
            command=on_delete_and_exit,
        ).pack(side="left", padx=8)

    def _finalize_and_destroy(self, exit_purged: int = 0, exit_failed: int = 0):
        """タイマー停止およびウィンドウ破棄"""
        if getattr(self, "is_sending", False):
            self.logger.warning("送信処理中のため _finalize_and_destroy を抑止")
            return

        if hasattr(self, "tx_after_id") and self.tx_after_id:
            try:
                self.after_cancel(self.tx_after_id)
            except Exception:
                pass
            self.tx_after_id = None
        if hasattr(self, "_highlight_after_id") and self._highlight_after_id:
            try:
                self.after_cancel(self._highlight_after_id)
            except Exception:
                pass
            self._highlight_after_id = None

        if self.timer_after_id:
            try:
                self.after_cancel(self.timer_after_id)
            except Exception:
                pass
            self.timer_after_id = None
        if self.vu_after_id:
            try:
                self.after_cancel(self.vu_after_id)
            except Exception:
                pass
            self.vu_after_id = None

        copy_after_id = getattr(self, "_copy_reset_after_id", None)
        if copy_after_id:
            try:
                self.after_cancel(copy_after_id)
            except Exception:
                pass
            self._copy_reset_after_id = None

        self._unregister_hotkeys()
        if self.mini_gui is not None:
            try:
                self.mini_gui.close()
            except Exception:
                pass
            self.mini_gui = None

        if hasattr(self, "single_instance_locker") and self.single_instance_locker:
            self.single_instance_locker.release()

        # Temp ディレクトリ内のテスト用一時音声をクリーンアップ
        temp_dir = str(get_app_temp_dir())
        if os.path.exists(temp_dir):
            try:
                for f in os.listdir(temp_dir):
                    if f.endswith(".wav") and (f.startswith("test_temp_") or f.startswith("test_mic_") or f.startswith("temp_recording_")):
                        try:
                            os.remove(os.path.join(temp_dir, f))
                        except Exception:
                            pass
            except Exception:
                pass

        self.logger.info("アプリ終了")
        try:
            rem = self.get_remaining_prod_recordings()
        except Exception as e:
            self.logger.warning(f"終了時残存PROD録音確認に失敗しました: {get_safe_error_summary(e)}")
            rem = []
        failed_count = exit_failed + len(rem)
        self.logger.info(f"終了時PROD音声パージ: 成功={exit_purged}件, 失敗={failed_count}件")

        if hasattr(self, "session_soap_cache") and self.session_soap_cache is not None:
            try:
                self.session_soap_cache.clear()
            except Exception:
                pass
        self._displayed_soap_filepath = None
        self._external_soap_filepath = None
        self._external_soap_timestamp_map = {}
        self._clear_playback_buffer()
        self.destroy()


def run_prototype():
    locker = SingleInstanceLocker()
    acquired, reason = locker.acquire()
    if not acquired:
        logger = setup_logger()
        logger.warning(f"多重起動を検知したためプロセスを終了します (理由: {reason})")
        temp_root = None
        try:
            temp_root = ctk.CTk()
            temp_root.withdraw()
        except Exception:
            temp_root = None
        try:
            ctk_messagebox.show_warning("多重起動エラー", "MeSA は既に起動しています。", parent=temp_root)
        finally:
            if temp_root is not None:
                try:
                    temp_root.destroy()
                except Exception:
                    pass
        return
    try:
        app = MeSAPrototypeApp(single_instance_locker=locker)
        if getattr(app, "terms_consent_granted", True):
            app.mainloop()
    finally:
        if locker.is_locked:
            locker.release()


if __name__ == "__main__":
    run_prototype()
