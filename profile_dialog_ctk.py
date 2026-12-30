"""
MeSA (Medical SOAP Assistant) - CustomTkinter 接続プロファイル設定画面
旧版 (PySide6版) の「🌐 AI接続プロファイル設定」画面のレイアウト・配色・操作性を忠実に再現。
完全寛容型ライセンス (非LGPL / Python 3.14) に準拠。

【主要機能】
1. プロファイル一覧表示 (左側):
   - 状態アイコン: 🟢 接続成功 / 🔴 失敗 / 🟡 未検証 / ⚪ 未設定
   - アクティブ表示: ★[テスト] または ★[本番]
2. 設定フォーム (右側):
   - プロファイル名
   - 環境種別: TEST (実験・プロンプト検証) / PRODUCTION (Vertex AI 国内限定)
   - プロバイダー: Google AI Studio (TESTのみ) / Vertex AI
   - モデル名
   - リージョン: 国内 (asia-northeast1 東京 / asia-northeast2 大阪) または TEST自由入力
   - 認証方式: 自動切替表示 (APIキー認証 / ADC サービスアカウント認証)
   - GCPプロジェクトID: パスワードマスク + 表示/隠す切替
   - APIキー: パスワードマスク + 「[登録済] 変更時のみ入力」プレースホルダー
   - 認証ステータス表示
3. 資格情報の安全管理:
   - APIキーは profiles.json に平文保存せず Windows 資格情報マネージャー (keyring) に保存
   - 機密情報・APIキー・アクセストークンのログ・画面漏洩防止 (マスク処理)
4. 接続テスト機能:
   - 画面を開いただけでは通信せず、明示的な「接続テスト」押下時のみ実行
   - Google Gen AI SDK による最小 ping ("hello") 要求
   - エラー種別判定 (403, 429, 認証エラー, ネットワーク)
"""

import os
import re
import sys
import time
import json
import uuid
import copy
import queue
import shutil
import datetime
import subprocess
import webbrowser
import threading
import tkinter as tk
from tkinter import ttk
import ctk_messagebox as messagebox
import customtkinter as ctk
import keyring

import truststore
truststore.inject_into_ssl()

from ai_client import (
    AIClient,
    Profile,
    format_adc_reauth_guidance,
    is_adc_init_exception,
    is_adc_profile,
    is_two_stage_profile,
)
from app_paths import get_keyring_service_name, get_app_icon_path
from ime_helper import setup_ime_font
from text_edit_helper import setup_text_editing
import ui_theme
from app_logger import PrivacySanitizingFilter, setup_logger
from config_manager import (
    DEFAULT_TEST_MODEL,
    DEFAULT_PRODUCTION_MODEL,
    get_default_model_for_env,
)
from model_catalog import get_provider_model_candidates, get_verified_models_note
from providers.credentials import CredentialSlot, ProfileCredentialStore

DEFAULT_JP_FONT = "Yu Gothic UI"

ENV_LABEL_TEST = "テスト環境 (実験・プロンプト検証)"
ENV_LABEL_PROD = "本番環境 (国内限定)"

PROVIDER_LABEL_AI_STUDIO = "Google AI Studio"
PROVIDER_LABEL_VERTEX_TEST = "Vertex AI"
PROVIDER_LABEL_VERTEX_PROD = "Vertex AI（法人・代理店オプトアウト契約組織向け）"
PROVIDER_LABEL_AMIVOICE_BEDROCK = "AmiVoice (nolog) + Amazon Bedrock（国内ZDR推奨）"

REGION_LABEL_VERTEX_TOKYO = "asia-northeast1 (東京) [本番推奨・国内限定]"
REGION_LABEL_VERTEX_OSAKA = "asia-northeast2 (大阪) [国内・現在Gemini未提供]"
REGION_LABEL_VERTEX_GLOBAL = "global (グローバル) [TEST専用・自動負荷分散]"
REGION_LABEL_BEDROCK_TOKYO = "ap-northeast-1 (東京) [国内ZDR・JP推論固定]"

DEFAULT_BEDROCK_MODEL = "jp.anthropic.claude-sonnet-4-6"
DEFAULT_AMIVOICE_ENGINE = "-a-medical"


class EditableModelComboBox(ctk.CTkComboBox):
    """候補選択と手書き自由入力を両立しつつ、CTkEntry 互換の delete / insert / bind API を提供するコンボボックス。"""

    def delete(self, first_index, last_index=None):
        self._entry.delete(first_index, last_index)

    def insert(self, index, value):
        self._entry.insert(index, value)

    def bind(self, sequence=None, command=None, add=None):
        return self._entry.bind(sequence, command, add)

def mask_sensitive_text(text: str) -> str:
    """エラーメッセージや文字列中の API キー等の機密情報を安全にマスク"""
    if not text:
        return ""
    s = str(text)
    # Gemini API Key pattern: AIza...
    s = re.sub(r'AIza[0-9A-Za-z-_]{20,}', 'AIza***[MASKED]', s)
    # Generic base64 / token pattern
    s = re.sub(r'AQ\.[0-9A-Za-z-_]{15,}', 'AQ***[MASKED]', s)
    s = re.sub(r'ya29\.[0-9A-Za-z-_]{15,}', 'ya29***[MASKED]', s)
    # Bedrock / AWS / AmiVoice / 登録済みシークレットも含めて共通サニタイザでマスク
    s = PrivacySanitizingFilter.sanitize_text(s)
    return s


_RE_SAFE_MODEL = re.compile(r'^[a-zA-Z0-9._-]{1,64}$')
_RE_SAFE_REGION = re.compile(r'^[a-zA-Z0-9-]{1,32}$')
_ALLOWED_PROVIDERS = ("google_ai_studio", "vertex_ai", "amivoice_bedrock")
_ALLOWED_ENVS = ("TEST", "PRODUCTION")


def validate_safe_model(model_name: str | None) -> str:
    """半角英数字・ハイフン・ピリオド・アンダースコア (1〜64文字) の安全なモデル名形式を検証"""
    if not model_name or not isinstance(model_name, str):
        return "UNSET_MODEL"
    model_clean = model_name.strip()
    if _RE_SAFE_MODEL.match(model_clean):
        return model_clean
    return "INVALID_MODEL_FORMAT"


def validate_safe_region(region: str | None, provider: str) -> str:
    """リージョン文字列の安全な形式を検証"""
    if provider == "google_ai_studio" or not region:
        return "NONE"
    if isinstance(region, str) and _RE_SAFE_REGION.match(region.strip()):
        return region.strip()
    return "INVALID_REGION_FORMAT"


def validate_safe_provider(prov: str | None) -> str:
    """プロバイダー固定値の安全な検証"""
    if prov in _ALLOWED_PROVIDERS:
        return prov
    return "UNKNOWN_PROVIDER"


def validate_safe_env(env: str | None) -> str:
    """環境名固定値の安全な検証"""
    if env in _ALLOWED_ENVS:
        return env
    return "UNKNOWN_ENV"


def validate_gcloud_executable(path: str | None) -> bool:
    """gcloud.cmd の存在・ファイル名・軽量バージョン確認 (タイムアウト5s) を安全に検証"""
    if not path or not isinstance(path, str):
        return False
    try:
        if not os.path.isfile(path):
            return False
        # 原則として gcloud.cmd のみを対象とする (大文字小文字無視)
        if os.path.basename(path).lower() != "gcloud.cmd":
            return False
        # バージョン確認: 生出力・生エラー文字列はキャプチャして破棄 (ログ保存・表示禁止)
        run_kwargs = {
            "stdin": subprocess.DEVNULL,
            "capture_output": True,
            "timeout": 5,
            "check": False,
        }
        if os.name == "nt":
            run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run([path, "--version"], **run_kwargs)
        return proc.returncode == 0
    except Exception:
        return False


def find_gcloud_executable() -> tuple[str | None, str]:
    """
    Google Cloud CLI (gcloud.cmd) の検出階層:
    1. PATH 環境変数
    2. Windows 標準インストールパス
    戻り値: (検出されたパス | None, 検出区分: "PATH" | "STANDARD_PATH" | "NOT_FOUND")
    """
    # 1. PATH から検索
    path_which = shutil.which("gcloud.cmd") or shutil.which("gcloud")
    if path_which and validate_gcloud_executable(path_which):
        return path_which, "PATH"

    # 2. Windows 標準インストール場所から検索
    standard_candidates = []
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        standard_candidates.append(
            os.path.join(local_app_data, "Google", "Cloud SDK", "google-cloud-sdk", "bin", "gcloud.cmd")
        )
    program_files_x86 = os.environ.get("ProgramFiles(x86)")
    if program_files_x86:
        standard_candidates.append(
            os.path.join(program_files_x86, "Google", "Cloud SDK", "google-cloud-sdk", "bin", "gcloud.cmd")
        )
    program_files = os.environ.get("ProgramFiles")
    if program_files:
        standard_candidates.append(
            os.path.join(program_files, "Google", "Cloud SDK", "google-cloud-sdk", "bin", "gcloud.cmd")
        )

    for cand in standard_candidates:
        if validate_gcloud_executable(cand):
            return cand, "STANDARD_PATH"

    return None, "NOT_FOUND"


class GCloudNotFoundDialog(ctk.CTkToplevel):
    """Google Cloud CLI 未検出時の案内・選択ダイアログ"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.result = "CANCEL"
        self.title("Google Cloud CLI 未検出")
        self.geometry("500x200")
        self.resizable(False, False)
        self.configure(fg_color=ui_theme.BG_WINDOW)

        if parent:
            try:
                self.transient(parent)
            except Exception:
                pass

        # メッセージ表示
        msg_frame = ctk.CTkFrame(self, fg_color="transparent")
        msg_frame.pack(fill="both", expand=True, padx=20, pady=(16, 8))

        ctk.CTkLabel(
            msg_frame,
            text="Google Cloud CLI (gcloud.cmd) が検出されませんでした。\n"
                 "未インストール、またはPATHが設定されていない可能性があります。\n"
                 "インストール後にMeSAを再起動してください。",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            text_color=ui_theme.TEXT_PRIMARY,
            justify="left",
            wraplength=460,
        ).pack(anchor="w", pady=(0, 10))

        # ボタングループ
        btn_frame = ctk.CTkFrame(self, fg_color="transparent")
        btn_frame.pack(fill="x", padx=16, pady=(0, 16))

        ctk.CTkButton(
            btn_frame,
            text="インストール手順を開く",
            width=160,
            height=32,
            fg_color=ui_theme.BG_SURFACE,
            hover_color=ui_theme.TINT_BLUE_BG,
            text_color=ui_theme.TINT_BLUE_TEXT,
            border_color=ui_theme.ACCENT_PRIMARY,
            border_width=1,
            corner_radius=4,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11, weight="bold"),
            command=self._on_browser,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            btn_frame,
            text="キャンセル",
            width=90,
            height=32,
            fg_color=ui_theme.BG_DISABLED,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_LABEL_DIM,
            border_color=ui_theme.BORDER_MUTED,
            border_width=1,
            corner_radius=4,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11),
            command=self._on_cancel,
        ).pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self._on_cancel)

        # モーダル制御 (テスト実行時は待機をスキップ、本番バイナリでは常に強制)
        self._prev_grab = None
        if getattr(sys, "frozen", False) or (not os.environ.get("MESA_TEST_MODE") and "unittest" not in sys.modules):
            try:
                prev = self.grab_current()
                if prev is not None and prev is not self:
                    self._prev_grab = prev
            except Exception:
                self._prev_grab = None
            try:
                self.grab_set()
                self.wait_window(self)
            except Exception:
                pass

    def _on_browser(self):
        self.result = "BROWSER"
        self._close()

    def _on_cancel(self):
        self.result = "CANCEL"
        self._close()

    def _close(self):
        prev_grab = getattr(self, "_prev_grab", None)
        self._prev_grab = None
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()
        if prev_grab is not None:
            try:
                if prev_grab.winfo_exists():
                    prev_grab.grab_set()
            except Exception:
                pass


class ProfileRecoveryPromptDialog(ctk.CTkToplevel):
    """
    ISSUE-B01-R: プロファイル設定異常検知時の復旧案内・選択ダイアログ (CustomTkinter版)
    CORRUPT時: ファイル破損・退避保全の状況を説明し新規作成選択肢を提示
    DECRYPT_ERROR時: DPAPI環境不一致の可能性を強く警告し、操作中止（推奨）と新規作成選択肢を提示
    """

    def __init__(self, parent=None, status="corrupt", error_detail="", backup_path=None):
        valid_parent = parent if (parent and hasattr(parent, "tk")) else None
        super().__init__(valid_parent)
        self.result = "CANCEL"
        self.status = status
        safe_detail = PrivacySanitizingFilter.sanitize_text(str(error_detail or ""))
        self.error_detail = safe_detail
        self.backup_path = backup_path

        if valid_parent:
            try:
                self.transient(valid_parent)
            except Exception:
                pass

        if status == "corrupt":
            self.title("プロファイル設定の異常")
            self.geometry("540x330")
        else:
            self.title("DPAPI復号エラー（環境不一致の警告）")
            self.geometry("570x370")

        self.resizable(False, False)
        self.configure(fg_color=ui_theme.BG_WINDOW)

        # コンテンツフレーム
        content_frame = ctk.CTkFrame(self, fg_color=ui_theme.BG_SURFACE, corner_radius=6, border_color=ui_theme.BORDER_SUBTLE, border_width=1)
        content_frame.pack(fill="both", expand=True, padx=16, pady=(16, 12))

        # アイコン・タイトルヘッダ
        header_text = "【プロファイル設定ファイル破損検知】" if status == "corrupt" else "【DPAPI復号エラー — 実行環境をご確認ください】"
        header_color = ui_theme.TEXT_ERROR if status == "corrupt" else ui_theme.REC_BTN_UNAVAILABLE_TEXT

        ctk.CTkLabel(
            content_frame,
            text=header_text,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=13, weight="bold"),
            text_color=header_color,
            anchor="w",
        ).pack(fill="x", padx=16, pady=(12, 6))

        # 説明文
        if status == "corrupt":
            bname = os.path.basename(backup_path) if backup_path else "（退避ファイル未作成）"
            msg = (
                "接続設定ファイル (profiles.dat) が破損しているため、正常に読み込めませんでした。\n"
                f"詳細: {safe_detail or 'ファイル構文不正'}\n\n"
                "原本データを保全するため、以下のバックアップファイルを作成・維持しています:\n"
                f"  {bname}\n\n"
                "新しいプロファイル設定を作成することで、MeSAの設定を再構築できます。\n"
                "※以前の設定（プロファイル名、設定項目等）は自動的には復元されません。"
            )
        else:
            bname = os.path.basename(backup_path) if backup_path else "（退避ファイル未作成）"
            msg = (
                "接続設定ファイル (profiles.dat) の復号に失敗しました。\n"
                f"詳細: {safe_detail or 'DPAPI復号処理失敗'}\n\n"
                "【重要 — ファイル自体の破損とは限りません】\n"
                "本エラーは、異なるWindowsユーザーアカウントでの実行や、Windows資格情報環境の\n"
                "変更によって発生することがあります。元のWindowsユーザー環境に戻すことで、\n"
                "以前の設定をそのまま復元できる可能性があります。\n\n"
                "このまま新規作成を実行すると、新しいプロファイル設定が作成されます。\n"
                "既存ファイルはバックアップとして保全されますが、以前の設定が自動復元されるわけではありません。\n"
                "元の環境での復旧を試みる場合は、ここで操作を中止してください。"
            )

        ctk.CTkLabel(
            content_frame,
            text=msg,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11),
            text_color=ui_theme.TEXT_PRIMARY,
            justify="left",
            wraplength=510,
            anchor="w",
        ).pack(fill="both", expand=True, padx=16, pady=(0, 10))

        # ボタングループ
        btn_frame = ctk.CTkFrame(self, fg_color="transparent")
        btn_frame.pack(fill="x", padx=16, pady=(0, 14))

        if status == "corrupt":
            ctk.CTkButton(
                btn_frame,
                text="閉じる",
                width=100,
                height=32,
                fg_color=ui_theme.BG_DISABLED,
                hover_color=ui_theme.BG_HOVER_LIGHT,
                text_color=ui_theme.TEXT_LABEL_DIM,
                border_color=ui_theme.BORDER_MUTED,
                border_width=1,
                corner_radius=4,
                font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11),
                command=self._on_cancel,
            ).pack(side="left")

            ctk.CTkButton(
                btn_frame,
                text="プロファイル設定を新規作成する",
                width=220,
                height=32,
                fg_color=ui_theme.BTN_PRIMARY_BG,
                hover_color=ui_theme.BTN_PRIMARY_HOVER,
                text_color=ui_theme.BTN_PRIMARY_TEXT,
                border_color=ui_theme.BTN_PRIMARY_BORDER,
                border_width=1,
                corner_radius=4,
                font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11, weight="bold"),
                command=self._on_recreate,
            ).pack(side="right")
        else:
            # DECRYPT_ERROR: 中止推奨
            ctk.CTkButton(
                btn_frame,
                text="操作を中止する (推奨)",
                width=180,
                height=32,
                fg_color=ui_theme.BTN_PRIMARY_BG,
                hover_color=ui_theme.BTN_PRIMARY_HOVER,
                text_color=ui_theme.BTN_PRIMARY_TEXT,
                border_color=ui_theme.BTN_PRIMARY_BORDER,
                border_width=1,
                corner_radius=4,
                font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11, weight="bold"),
                command=self._on_cancel,
            ).pack(side="left")

            ctk.CTkButton(
                btn_frame,
                text="理解した上で新規作成へ進む",
                width=200,
                height=32,
                fg_color=ui_theme.BG_DISABLED,
                hover_color=ui_theme.TINT_RED_HOVER,
                text_color=ui_theme.TINT_RED_TEXT,
                border_color=ui_theme.TINT_RED_BORDER,
                border_width=1,
                corner_radius=4,
                font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11),
                command=self._on_recreate,
            ).pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self._on_cancel)

        self._prev_grab = None
        if getattr(sys, "frozen", False) or (not os.environ.get("MESA_TEST_MODE") and "unittest" not in sys.modules):
            try:
                prev = self.grab_current()
                if prev is not None and prev is not self:
                    self._prev_grab = prev
            except Exception:
                self._prev_grab = None
            try:
                self.grab_set()
                self.wait_window(self)
            except Exception:
                pass

    def _on_recreate(self):
        self.result = "RECREATE"
        self._close()

    def _on_cancel(self):
        self.result = "CANCEL"
        self._close()

    def _close(self):
        prev_grab = getattr(self, "_prev_grab", None)
        self._prev_grab = None
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()
        if prev_grab is not None:
            try:
                if prev_grab.winfo_exists():
                    prev_grab.grab_set()
            except Exception:
                pass


class ProfileRecreateConfirmDialog(ctk.CTkToplevel):
    """
    ISSUE-B01-R: 新規プロファイル設定作成前の最終確認モーダル (CustomTkinter版)
    """

    def __init__(self, parent=None, status="corrupt"):
        valid_parent = parent if (parent and hasattr(parent, "tk")) else None
        super().__init__(valid_parent)
        self.result = "CANCEL"
        self.status = status

        if valid_parent:
            try:
                self.transient(valid_parent)
            except Exception:
                pass

        self.title("プロファイル設定の新規作成（最終確認）")
        self.geometry("520x340")
        self.resizable(False, False)
        self.configure(fg_color=ui_theme.BG_WINDOW)

        content_frame = ctk.CTkFrame(self, fg_color=ui_theme.BG_SURFACE, corner_radius=6, border_color=ui_theme.BORDER_SUBTLE, border_width=1)
        content_frame.pack(fill="both", expand=True, padx=16, pady=(16, 12))

        ctk.CTkLabel(
            content_frame,
            text="⚠️ プロファイル設定の新規作成の確認",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=13, weight="bold"),
            text_color=ui_theme.TEXT_ERROR,
            anchor="w",
        ).pack(fill="x", padx=16, pady=(12, 6))

        confirm_msg = (
            "プロファイル設定を初期化し、新しい設定ファイルを作成します。\n"
            "実行前に以下の内容を必ずご確認ください。\n\n"
            "・元の設定ファイルは日時の付いたバックアップとして保全されます。\n"
            "・新しいプロファイル設定ファイル (profiles.dat) が新規作成されます。\n"
            "・以前の接続先設定（モデル名やリージョン等）は自動復元されません。\n"
            "・APIキーやADC認証情報は、設定画面で改めて選択・設定が必要です。\n"
            "・新しい設定を保存しアクティブ化するまで、録音・AI送信はできません。\n\n"
            "本当に新規作成を実行しますか？"
        )

        ctk.CTkLabel(
            content_frame,
            text=confirm_msg,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11),
            text_color=ui_theme.TEXT_PRIMARY,
            justify="left",
            wraplength=460,
            anchor="w",
        ).pack(fill="both", expand=True, padx=16, pady=(0, 10))

        btn_frame = ctk.CTkFrame(self, fg_color="transparent")
        btn_frame.pack(fill="x", padx=16, pady=(0, 14))

        ctk.CTkButton(
            btn_frame,
            text="キャンセル",
            width=100,
            height=32,
            fg_color=ui_theme.BG_DISABLED,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_LABEL_DIM,
            border_color=ui_theme.BORDER_MUTED,
            border_width=1,
            corner_radius=4,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11),
            command=self._on_cancel,
        ).pack(side="left")

        ctk.CTkButton(
            btn_frame,
            text="新規作成を実行する",
            width=160,
            height=32,
            fg_color=ui_theme.BTN_DANGER_BG,
            hover_color=ui_theme.BTN_DANGER_HOVER,
            text_color=ui_theme.BTN_DANGER_TEXT,
            border_color=ui_theme.BTN_DANGER_BORDER,
            border_width=1,
            corner_radius=4,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11, weight="bold"),
            command=self._on_confirm,
        ).pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self._on_cancel)

        self._prev_grab = None
        if getattr(sys, "frozen", False) or (not os.environ.get("MESA_TEST_MODE") and "unittest" not in sys.modules):
            try:
                prev = self.grab_current()
                if prev is not None and prev is not self:
                    self._prev_grab = prev
            except Exception:
                self._prev_grab = None
            try:
                self.grab_set()
                self.wait_window(self)
            except Exception:
                pass

    def _on_confirm(self):
        self.result = "CONFIRMED"
        self._close()

    def _on_cancel(self):
        self.result = "CANCEL"
        self._close()

    def _close(self):
        prev_grab = getattr(self, "_prev_grab", None)
        self._prev_grab = None
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()
        if prev_grab is not None:
            try:
                if prev_grab.winfo_exists():
                    prev_grab.grab_set()
            except Exception:
                pass


class ProfileSettingsDialog(ctk.CTkToplevel):
    """CustomTkinter 版 AI接続プロファイル設定ダイアログ"""

    def __init__(self, parent, config_manager=None, on_profile_activated=None):
        super().__init__(parent)
        self.parent = parent
        self.config_manager = config_manager
        self.on_profile_activated = on_profile_activated

        self.title("🌐 AI接続プロファイル設定")
        self.geometry("820x580")
        self.minsize(760, 520)
        self.configure(fg_color=ui_theme.BG_WINDOW)

        # アプリアイコン (.ico) の設定
        icon_path = get_app_icon_path()
        if icon_path:
            try:
                self.iconbitmap(icon_path)
            except Exception:
                pass

        # モーダル設定 (復旧ダイアログ表示時の背後白ウィンドウ防止のためロード完了まで非表示)
        self.transient(parent)
        try:
            self.withdraw()
        except Exception:
            pass

        # プロファイルデータの読み込みと復旧チェック
        if not self._load_profiles_with_recovery():
            try:
                self.grab_release()
            except Exception:
                pass
            self.destroy()
            if hasattr(self.parent, "status_label"):
                try:
                    self.parent.status_label.configure(
                        text="接続プロファイルの設定確認がキャンセルされました（必要に応じて手動で設定ファイルを修正してください）"
                    )
                except Exception:
                    pass
            return

        try:
            self.deiconify()
        except Exception:
            pass
        self.grab_set()

        if not self.profiles:
            self._create_default_profile_list()

        # 変更追跡
        self.initial_profiles_json = json.dumps(self.profiles, sort_keys=True)
        self.pending_api_keys = {}  # credential_ref -> new_plain_key
        self.pending_delete_credentials = set()  # credential_refs to delete on commit
        self._is_closing = False
        self._is_testing = False
        self._active_test_id = None
        self._active_test_profile_id = None
        self._is_adc_running = False
        self.test_queue = queue.Queue()
        self.test_after_id = None
        self.logger = setup_logger()

        self.current_profile_index = 0
        self._create_ui()

        # 初期選択: is_active なプロファイル、なければ先頭
        init_row = 0
        for i, p in enumerate(self.profiles):
            if p.get("is_active"):
                init_row = i
                break
        self._refresh_profile_list(selected_row=init_row)

        self.protocol("WM_DELETE_WINDOW", self.on_cancel_and_close)

        if getattr(self, "_newly_recreated", False):
            def _show_recreated_notice():
                try:
                    messagebox.showinfo(
                        "プロファイル設定の新規作成完了",
                        "新しいプロファイル設定を作成しました。\n\n"
                        "現在はテスト・本番ともに【未選択】の状態です。\n"
                        "利用する接続先を選択し、「★ この接続を使用する」ボタンを押して有効化した上で、"
                        "必要な認証情報（APIキー等）を入力・確認し「保存して閉じる」を押してください。\n\n"
                        "※プロファイルが有効化・保存されるまで、録音およびAI送信は行えません。",
                        parent=self,
                    )
                except Exception:
                    pass
            if getattr(sys, "frozen", False) or (not os.environ.get("MESA_TEST_MODE") and "unittest" not in sys.modules):
                self.after(100, _show_recreated_notice)

    def _load_profiles_with_recovery(self) -> bool:
        """
        profiles.dat を安全にロード。異常検知時は復旧ダイアログを起動。
        戻り値: True (UI構築継続), False (開かずに終了)
        """
        if not self.config_manager:
            self.profiles = []
            self._create_default_profile_list()
            return True

        if hasattr(self.config_manager, "load_profiles_with_status"):
            raw_data, status, details = self.config_manager.load_profiles_with_status()
        else:
            try:
                raw_data = self.config_manager.load_profiles()
                status = "ok"
                details = {}
            except Exception as e:
                raw_data = []
                status = "corrupt"
                details = {"error": str(e)}

        if status in ("ok", "legacy_valid"):
            self.profiles = copy.deepcopy(raw_data)
            return True

        if status == "not_found":
            self._create_default_profile_list()
            return True

        if status == "unsupported_version":
            # UNSUPPORTED_VERSION: 未対応バージョン (新規作成禁止)
            from config_manager import MESA_OFFICIAL_HOMEPAGE_URL
            err = details.get(
                "error",
                f"未対応のプロファイル設定バージョンです。最新版のMeSAをご利用ください（公式HP: {MESA_OFFICIAL_HOMEPAGE_URL}）。",
            )
            msg = (
                "【未対応バージョン検知】\n\n"
                f"{err}\n\n"
                "※この設定ファイルはより新しいバージョンのMeSAで作成された可能性があります。\n"
                "原本保全のため、旧版からの新規作成・初期化・通常保存は禁止されています (Fail-Closed)。\n"
                "最新版のMeSAをご利用ください。\n"
                f"公式ホームページ: {MESA_OFFICIAL_HOMEPAGE_URL}"
            )
            messagebox.showerror("未対応バージョン検知", msg, parent=self.parent or self)
            try:
                from app_logger import setup_logger
                logger = setup_logger()
                logger.warning(f"[監査ログ] 未対応プロファイルバージョン検知: profiles.dat のため設定画面オープンを中断 ({err})")
            except Exception:
                pass
            return False

        if status in ("corrupt", "decrypt_error"):
            # ISSUE-B01-R: CORRUPT または DECRYPT_ERROR 時の復旧案内・選択ダイアログ
            backup_path = details.get("backup_path")
            err = details.get("error", "ファイルの整合性不正" if status == "corrupt" else "DPAPI復号エラー")

            prompt_dlg = ProfileRecoveryPromptDialog(
                parent=self.parent or self,
                status=status,
                error_detail=err,
                backup_path=backup_path,
            )
            if prompt_dlg.result != "RECREATE":
                try:
                    from app_logger import setup_logger
                    logger = setup_logger()
                    logger.info(f"[監査ログ] プロファイル復旧中断: 利用者により新規作成が中止されました (status={status})")
                except Exception:
                    pass
                return False

            # 最終確認ダイアログ
            confirm_dlg = ProfileRecreateConfirmDialog(
                parent=self.parent or self,
                status=status,
            )
            if confirm_dlg.result != "CONFIRMED":
                try:
                    from app_logger import setup_logger
                    logger = setup_logger()
                    logger.info(f"[監査ログ] プロファイル復旧中断: 最終確認でキャンセルされました (status={status})")
                except Exception:
                    pass
                return False

            # 新規作成処理実行 (ConfigManager.recreate_profiles_with_verified_backup)
            try:
                new_profiles, bpath = self.config_manager.recreate_profiles_with_verified_backup()
                self.profiles = copy.deepcopy(new_profiles)
                self._newly_recreated = True
                try:
                    from app_logger import setup_logger
                    logger = setup_logger()
                    logger.info(f"[監査ログ] プロファイル復旧実行: 新規プロファイル設定を作成しました (backup={bpath})")
                except Exception:
                    pass
                return True
            except Exception as exc:
                safe_exc = PrivacySanitizingFilter.sanitize_text(str(exc))
                messagebox.showerror(
                    "新規作成エラー",
                    f"プロファイル設定の新規作成に失敗しました:\n{safe_exc}\n\n※原本ファイルおよび退避ファイルは保全されています。",
                    parent=self.parent or self,
                )
                return False

        if status == "io_error":
            # IO_ERROR: ファイルアクセス・権限障害 (新規作成禁止)
            err = PrivacySanitizingFilter.sanitize_text(str(details.get("error", "I/Oエラー")))
            msg = (
                "【ファイルアクセスエラー】\n\n"
                "接続設定ファイル (profiles.dat) へのアクセスに失敗しました。\n\n"
                f"詳細: {err}\n\n"
                "※安全保護規則により、ファイルアクセスが回復するまで新規作成や保存は禁止されています (Fail-Closed)。\n"
                "ファイル権限や排他ロックをご確認ください。"
            )
            messagebox.showerror("ファイルアクセスエラー", msg, parent=self.parent or self)
            try:
                from app_logger import setup_logger
                logger = setup_logger()
                logger.warning(f"[監査ログ] プロファイルI/Oエラー: profiles.dat アクセス不能のため設定画面オープンを中断 (err={err})")
            except Exception:
                pass
            return False

        if status == "region_violation":
            err = PrivacySanitizingFilter.sanitize_text(
                str(details.get("message") or details.get("error") or "本番環境で国内（東京/大阪）以外のリージョンが指定されています。")
            )
            ans = messagebox.askyesno(
                "設定ファイル異常",
                f"接続設定ファイル (profiles.dat) に異常または破損が検知されたため読み込めません。\n\n"
                f"詳細: {err}\n\n"
                f"【はい】接続設定を初期化して開く\n"
                f"【いいえ】開かずに戻る",
                parent=self.parent or self,
            )
            if ans:
                self._create_default_profile_list()
                try:
                    from app_logger import setup_logger
                    logger = setup_logger()
                    logger.info("[監査ログ] 不正設定復旧: ユーザー選択により接続設定を初期状態にリセットしました")
                except Exception:
                    pass
                return True
            else:
                try:
                    from app_logger import setup_logger
                    logger = setup_logger()
                    logger.info("[監査ログ] 不正設定復旧: ユーザー選択により設定画面を開かず中断しました")
                except Exception:
                    pass
                return False

        return False

    def _create_default_profile_list(self):
        """初期プロファイルのフォールバック生成"""
        self.profiles = [
            {
                "id": str(uuid.uuid4())[:8],
                "name": "TEST - AI Studio",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": get_default_model_for_env("TEST"),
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
                "model": get_default_model_for_env("PRODUCTION"),
                "region": "asia-northeast1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "",
                "is_active": False,
                "api_verification_status": "unset",
            },
        ]

    def _create_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        main_frame = ctk.CTkFrame(self, fg_color="transparent")
        main_frame.grid(row=0, column=0, sticky="nsew", padx=12, pady=(8, 4))
        main_frame.grid_columnconfigure(0, weight=0, minsize=260)  # 左ペイン固定幅260pxで境界移動を防止
        main_frame.grid_columnconfigure(1, weight=1)  # 右ペイン可変幅
        main_frame.grid_rowconfigure(0, weight=1)

        # ------------------------------------------------------------------
        # 1. 左側: プロファイル一覧ペイン
        # ------------------------------------------------------------------
        left_container = ctk.CTkFrame(
            main_frame,
            fg_color=ui_theme.BG_SURFACE,
            border_color=ui_theme.BORDER_STRONG,
            border_width=2,
            corner_radius=4,
        )
        left_container.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=0)
        left_container.grid_columnconfigure(0, weight=1)
        left_container.grid_rowconfigure(1, weight=1)

        lbl_list_title = ctk.CTkLabel(
            left_container,
            text="接続プロファイル一覧",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_LABEL_DIM,
            anchor="w",
        )
        lbl_list_title.grid(row=0, column=0, padx=8, pady=(6, 4), sticky="w")

        list_scroll_frame = tk.Frame(left_container, bg=ui_theme.resolve_color(ui_theme.BG_INPUT))
        list_scroll_frame.grid(row=1, column=0, sticky="nsew", padx=4, pady=(0, 4))

        self.list_scrollbar = ttk.Scrollbar(list_scroll_frame, orient="vertical")
        self.profile_listbox = tk.Listbox(
            list_scroll_frame,
            font=(DEFAULT_JP_FONT, 10),
            selectbackground=ui_theme.resolve_color(ui_theme.LISTBOX_SELECT_BG),
            selectforeground=ui_theme.resolve_color(ui_theme.LISTBOX_SELECT_FG),
            background=ui_theme.resolve_color(ui_theme.BG_INPUT),
            foreground=ui_theme.resolve_color(ui_theme.TEXT_PRIMARY),
            activestyle="none",
            relief="flat",
            bd=0,
            highlightthickness=0,
            exportselection=False,  # 他ウィジェット選択時もリストボックス選択を保持
            yscrollcommand=self.list_scrollbar.set,
        )
        self.list_scrollbar.config(command=self.profile_listbox.yview)
        self.list_scrollbar.pack(side="right", fill="y")
        self.profile_listbox.pack(side="left", fill="both", expand=True)
        self.profile_listbox.bind("<<ListboxSelect>>", self._on_listbox_select)

        # 左ペイン下部: 疎通確認済みモデルの簡潔な参照メモ (model_catalog.json から読込)
        verified_note_frame = ctk.CTkFrame(
            left_container,
            fg_color=ui_theme.BG_SURFACE_ALT,
            border_color=ui_theme.BORDER_DEFAULT,
            border_width=1,
            corner_radius=4,
        )
        verified_note_frame.grid(row=2, column=0, padx=6, pady=(2, 6), sticky="ew")
        verified_note_frame.grid_columnconfigure(0, weight=1)

        self.lbl_verified_models_note = ctk.CTkLabel(
            verified_note_frame,
            text=get_verified_models_note(),
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            text_color=ui_theme.TEXT_BODY,
            justify="left",
            anchor="w",
            wraplength=248,
        )
        self.lbl_verified_models_note.grid(row=0, column=0, padx=6, pady=6, sticky="w")

        # ------------------------------------------------------------------
        # 2. 右側: 設定入力フォームペイン (1枚フレーム構造で外枠を綺麗に維持)
        # ------------------------------------------------------------------
        self.form_container = ctk.CTkFrame(
            main_frame,
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            border_color=ui_theme.BORDER_STRONG,
            border_width=2,
            corner_radius=4,
        )
        self.form_container.grid(row=0, column=1, sticky="nsew", padx=0, pady=0)
        self.form_container.grid_columnconfigure(0, weight=0, minsize=140)
        self.form_container.grid_columnconfigure(1, weight=1)

        # 各行フォームコントロールの構築
        r = 0

        # プロファイル名
        ctk.CTkLabel(
            self.form_container,
            text="プロファイル名:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=r, column=0, padx=(12, 6), pady=6, sticky="w")
        self.edit_name = ctk.CTkEntry(
            self.form_container,
            height=30,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color=ui_theme.BG_INPUT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_MID_GRAY,
            border_width=1,
        )
        self.edit_name.grid(row=r, column=1, padx=(0, 12), pady=4, sticky="ew")
        self.edit_name.bind("<KeyRelease>", self._on_name_text_changed)
        setup_ime_font(self.edit_name)
        setup_text_editing(self.edit_name, on_text_modified=lambda: self._on_name_text_changed(None))
        r += 1

        # 環境種別
        ctk.CTkLabel(
            self.form_container,
            text="環境種別:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=r, column=0, padx=(12, 6), pady=6, sticky="w")
        self.combo_env = ctk.CTkOptionMenu(
            self.form_container,
            height=30,
            values=[ENV_LABEL_TEST, ENV_LABEL_PROD],
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            dropdown_font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color=ui_theme.BG_INPUT,
            text_color=ui_theme.TEXT_PRIMARY,
            button_color=ui_theme.BG_HOVER_LIGHT,
            button_hover_color=ui_theme.BORDER_MUTED,
            dropdown_fg_color=ui_theme.BG_SURFACE,
            dropdown_text_color=ui_theme.TEXT_PRIMARY,
            command=self._on_env_changed,
        )
        self.combo_env.grid(row=r, column=1, padx=(0, 12), pady=6, sticky="ew")
        r += 1

        # プロバイダー (TEST / PROD ともにプルダウン選択可; PROD は国内ZDR推奨 + Vertex AI)
        self.lbl_provider_title = ctk.CTkLabel(
            self.form_container,
            text="プロバイダー:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_provider_title.grid(row=r, column=0, padx=(12, 6), pady=6, sticky="w")

        self.provider_frame = ctk.CTkFrame(self.form_container, fg_color="transparent")
        self.provider_frame.grid(row=r, column=1, padx=(0, 12), pady=6, sticky="ew")
        self.provider_frame.grid_columnconfigure(0, weight=1)

        self.combo_provider = ctk.CTkOptionMenu(
            self.provider_frame,
            height=30,
            values=[
                PROVIDER_LABEL_AI_STUDIO,
                PROVIDER_LABEL_VERTEX_TEST,
                PROVIDER_LABEL_AMIVOICE_BEDROCK,
            ],
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            dropdown_font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color=ui_theme.BG_INPUT,
            text_color=ui_theme.TEXT_PRIMARY,
            button_color=ui_theme.BG_HOVER_LIGHT,
            button_hover_color=ui_theme.BORDER_MUTED,
            dropdown_fg_color=ui_theme.BG_SURFACE,
            dropdown_text_color=ui_theme.TEXT_PRIMARY,
            command=self._on_provider_changed,
        )
        self.combo_provider.grid(row=0, column=0, sticky="ew")

        self.lbl_provider_fixed = ctk.CTkLabel(
            self.provider_frame,
            text="Vertex AI (本番固定)",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_INFO,
            anchor="w",
        )
        self.lbl_provider_fixed.grid_remove()
        r += 1

        # モデル名 (候補選択＋手書き自由入力の両対応)
        ctk.CTkLabel(
            self.form_container,
            text="モデル:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=r, column=0, padx=(12, 6), pady=6, sticky="w")
        self.edit_model = EditableModelComboBox(
            self.form_container,
            height=30,
            values=get_provider_model_candidates("google_ai_studio"),
            command=self._on_model_combo_selected,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            dropdown_font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color=ui_theme.BG_INPUT,
            text_color=ui_theme.TEXT_PRIMARY,
            button_color=ui_theme.BG_HOVER_LIGHT,
            button_hover_color=ui_theme.BORDER_MUTED,
            dropdown_fg_color=ui_theme.BG_SURFACE,
            dropdown_text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_MID_GRAY,
            border_width=1,
            state="normal",
        )
        self.edit_model.grid(row=r, column=1, padx=(0, 12), pady=6, sticky="ew")
        self.edit_model.bind("<KeyRelease>", self._on_model_text_changed)
        setup_ime_font(self.edit_model)
        setup_text_editing(self.edit_model, on_text_modified=lambda: self._on_model_text_changed(None))
        r += 1

        # リージョン (Vertex AI のみ)
        self.lbl_region_title = ctk.CTkLabel(
            self.form_container,
            text="リージョン:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_region_title.grid(row=r, column=0, padx=(12, 6), pady=6, sticky="w")

        self.combo_region = ctk.CTkComboBox(
            self.form_container,
            height=30,
            values=[
                "asia-northeast1 (東京) [本番推奨・国内限定]",
                "asia-northeast2 (大阪) [国内・現在Gemini未提供]",
            ],
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            dropdown_font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color=ui_theme.BG_INPUT,
            text_color=ui_theme.TEXT_PRIMARY,
            button_color=ui_theme.BG_HOVER_LIGHT,
            button_hover_color=ui_theme.BORDER_MUTED,
            dropdown_fg_color=ui_theme.BG_SURFACE,
            dropdown_text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_MID_GRAY,
            border_width=1,
        )
        self.combo_region.grid(row=r, column=1, padx=(0, 12), pady=4, sticky="ew")
        setup_ime_font(self.combo_region)
        setup_text_editing(self.combo_region)
        r += 1

        # 認証方式 (自動表示)
        ctk.CTkLabel(
            self.form_container,
            text="認証方式 (自動):",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        ).grid(row=r, column=0, padx=(12, 6), pady=6, sticky="w")
        self.lbl_auth_type = ctk.CTkLabel(
            self.form_container,
            text="APIキー認証",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_INFO,
            anchor="w",
        )
        self.lbl_auth_type.grid(row=r, column=1, padx=(0, 12), pady=6, sticky="w")
        r += 1

        # ADC認証操作ボタン行 (Vertex AI のみ表示)
        self.lbl_adc_action_title = ctk.CTkLabel(
            self.form_container,
            text="ADC認証操作:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_adc_action_title.grid(row=r, column=0, padx=(12, 6), pady=4, sticky="w")

        self.adc_action_frame = ctk.CTkFrame(self.form_container, fg_color="transparent")
        self.adc_action_frame.grid(row=r, column=1, padx=(0, 12), pady=4, sticky="w")

        self.btn_launch_adc = ctk.CTkButton(
            self.adc_action_frame,
            text="ADC認証を開始",
            width=120,
            height=28,
            fg_color=ui_theme.BG_SURFACE,
            hover_color=ui_theme.TINT_BLUE_BG,
            text_color=ui_theme.TINT_BLUE_TEXT,
            border_color=ui_theme.ACCENT_PRIMARY,
            border_width=1,
            corner_radius=4,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11, weight="bold"),
            command=self._on_launch_adc_clicked,
        )
        self.btn_launch_adc.pack(side="left", padx=(0, 8))

        self.btn_revoke_adc = ctk.CTkButton(
            self.adc_action_frame,
            text="ADC認証を解除",
            width=120,
            height=28,
            fg_color=ui_theme.TINT_RED_BG,
            hover_color=ui_theme.TINT_RED_HOVER,
            text_color=ui_theme.TINT_RED_TEXT,
            border_color=ui_theme.TINT_RED_BORDER,
            border_width=1,
            corner_radius=4,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11),
            command=self._on_revoke_adc_clicked,
        )
        self.btn_revoke_adc.pack(side="left")
        # 初期状態は非表示 (プロファイルロード時に判定)
        self.lbl_adc_action_title.grid_remove()
        self.adc_action_frame.grid_remove()
        r += 1

        # GCPプロジェクトID (Vertex AI のみ)
        self.lbl_project_title = ctk.CTkLabel(
            self.form_container,
            text="プロジェクトID:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_project_title.grid(row=r, column=0, padx=(12, 6), pady=6, sticky="w")

        self.project_frame = ctk.CTkFrame(self.form_container, fg_color="transparent")
        self.project_frame.grid(row=r, column=1, padx=(0, 12), pady=6, sticky="ew")
        self.project_frame.grid_columnconfigure(0, weight=1)

        self.edit_project = ctk.CTkEntry(
            self.project_frame,
            height=30,
            show="*",
            placeholder_text="GCPプロジェクトID (例: my-gcp-project-123)",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color=ui_theme.BG_INPUT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_MID_GRAY,
            border_width=1,
        )
        self.edit_project.grid(row=0, column=0, padx=(0, 6), sticky="ew")
        self.edit_project.bind("<KeyRelease>", self._on_project_text_changed)
        setup_ime_font(self.edit_project)
        setup_text_editing(self.edit_project, on_text_modified=lambda: self._on_project_text_changed(None))

        self.btn_toggle_project = ctk.CTkButton(
            self.project_frame,
            text="表示",
            width=50,
            height=28,
            fg_color=ui_theme.BG_DISABLED,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_LABEL_DIM,
            border_color=ui_theme.BORDER_MUTED,
            border_width=1,
            corner_radius=2,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11),
            command=self._toggle_project_visibility,
        )
        self.btn_toggle_project.grid(row=0, column=1, sticky="e")
        r += 1

        # APIキー (Google AI Studio のみ)
        self.lbl_apikey_title = ctk.CTkLabel(
            self.form_container,
            text="APIキー:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_apikey_title.grid(row=r, column=0, padx=(12, 6), pady=6, sticky="w")

        self.edit_apikey = ctk.CTkEntry(
            self.form_container,
            height=30,
            show="*",
            placeholder_text="APIキーを入力してください",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color=ui_theme.BG_INPUT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_MID_GRAY,
            border_width=1,
        )
        self.edit_apikey.grid(row=r, column=1, padx=(0, 12), pady=6, sticky="ew")
        self.edit_apikey.bind("<KeyRelease>", self._on_apikey_text_changed)
        setup_ime_font(self.edit_apikey)
        setup_text_editing(
            self.edit_apikey,
            allow_copy=False,
            on_text_modified=lambda: self._on_apikey_text_changed(None),
        )
        r += 1

        # AmiVoice APIキー (AmiVoice + Amazon Bedrock のみ)
        self.lbl_stt_apikey_title = ctk.CTkLabel(
            self.form_container,
            text="AmiVoice APIキー:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_stt_apikey_title.grid(row=r, column=0, padx=(12, 6), pady=6, sticky="w")

        self.edit_stt_apikey = ctk.CTkEntry(
            self.form_container,
            height=30,
            show="*",
            placeholder_text="AmiVoice APIキー (APPKEY) を入力してください",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color=ui_theme.BG_INPUT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_MID_GRAY,
            border_width=1,
        )
        self.edit_stt_apikey.grid(row=r, column=1, padx=(0, 12), pady=6, sticky="ew")
        self.edit_stt_apikey.bind("<KeyRelease>", self._on_stt_apikey_text_changed)
        setup_ime_font(self.edit_stt_apikey)
        setup_text_editing(
            self.edit_stt_apikey,
            allow_copy=False,
            on_text_modified=lambda: self._on_stt_apikey_text_changed(None),
        )
        self.lbl_stt_apikey_title.grid_remove()
        self.edit_stt_apikey.grid_remove()
        r += 1

        # Amazon Bedrock APIキー (AmiVoice + Amazon Bedrock のみ; 短期12時間/長期共通)
        self.lbl_llm_apikey_title = ctk.CTkLabel(
            self.form_container,
            text="Bedrock APIキー:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_llm_apikey_title.grid(row=r, column=0, padx=(12, 6), pady=6, sticky="w")

        self.edit_llm_apikey = ctk.CTkEntry(
            self.form_container,
            height=30,
            show="*",
            placeholder_text="Amazon Bedrock APIキー（短期12時間 / 長期 共通）",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color=ui_theme.BG_INPUT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_MID_GRAY,
            border_width=1,
        )
        self.edit_llm_apikey.grid(row=r, column=1, padx=(0, 12), pady=6, sticky="ew")
        self.edit_llm_apikey.bind("<KeyRelease>", self._on_llm_apikey_text_changed)
        setup_ime_font(self.edit_llm_apikey)
        setup_text_editing(
            self.edit_llm_apikey,
            allow_copy=False,
            on_text_modified=lambda: self._on_llm_apikey_text_changed(None),
        )
        self.lbl_llm_apikey_title.grid_remove()
        self.edit_llm_apikey.grid_remove()
        r += 1

        # 話者分離オプション (AmiVoice + Amazon Bedrock のみ)
        self.lbl_diarize_title = ctk.CTkLabel(
            self.form_container,
            text="話者分離 (無料):",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_diarize_title.grid(row=r, column=0, padx=(12, 6), pady=4, sticky="w")

        self.diarize_var = tk.BooleanVar(value=True)
        self.chk_diarize = ctk.CTkCheckBox(
            self.form_container,
            text="話者分離を有効にする（医師・患者の発話区別を補助・推奨）",
            variable=self.diarize_var,
            onvalue=True,
            offvalue=False,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            text_color=ui_theme.TEXT_PRIMARY,
            command=self._on_diarize_changed,
        )
        self.chk_diarize.grid(row=r, column=1, padx=(0, 12), pady=4, sticky="w")
        self.lbl_diarize_title.grid_remove()
        self.chk_diarize.grid_remove()
        r += 1

        # 縦方向の伸縮余白（環境切り替え等で項目数が変化しても下部ボックスを最下部に完全固定）
        self.form_container.grid_rowconfigure(r, weight=1)
        r += 1

        # 右ペイン下部: 認証ステータス ＆ 接続テスト (位置固定・外枠との余白調和)
        self.right_bottom_frame = ctk.CTkFrame(
            self.form_container,
            fg_color=ui_theme.BG_DISABLED,
            border_color=ui_theme.BORDER_SOFT,
            border_width=1,
            corner_radius=4,
        )
        self.right_bottom_frame.grid(row=r, column=0, columnspan=2, sticky="sew", padx=10, pady=(4, 10))
        self.right_bottom_frame.grid_columnconfigure(0, weight=1)

        # 認証ステータス行 (接続テストボタンの上)
        self.status_container = ctk.CTkFrame(self.right_bottom_frame, fg_color="transparent")
        self.status_container.grid(row=0, column=0, sticky="w", padx=8, pady=(6, 2))

        ctk.CTkLabel(
            self.status_container,
            text="認証ステータス:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
        ).pack(side="left", padx=(0, 6))

        self.api_status_canvas = tk.Canvas(
            self.status_container,
            width=18,
            height=18,
            bg=ui_theme.resolve_color(ui_theme.BG_DISABLED),
            highlightthickness=0,
            bd=0,
        )
        self.api_status_canvas.pack(side="left", padx=(0, 6))

        self.lbl_api_status = ctk.CTkLabel(
            self.status_container,
            text="未設定",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11, weight="bold"),
            text_color=ui_theme.TEXT_MUTED,
            anchor="w",
        )
        self.lbl_api_status.pack(side="left")

        # 接続テストボタン (右下)
        btn_test_box = ctk.CTkFrame(self.right_bottom_frame, fg_color="transparent")
        btn_test_box.grid(row=1, column=0, sticky="e", padx=8, pady=(0, 6))

        self.btn_conn_test = ctk.CTkButton(
            btn_test_box,
            text="接続テスト",
            width=130,
            height=32,
            fg_color=ui_theme.BG_SURFACE,
            hover_color=ui_theme.TINT_BLUE_BG,
            text_color=ui_theme.TINT_BLUE_TEXT,
            border_color=ui_theme.ACCENT_PRIMARY,
            border_width=1,
            corner_radius=4,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            command=self.run_connection_test,
        )
        self.btn_conn_test.pack(side="right")

        # ------------------------------------------------------------------
        # 3. 中段: 操作ボタングループ (+新規, 複製, 削除, ★この接続先を使用する/中)
        # ------------------------------------------------------------------
        action_bar = ctk.CTkFrame(self, fg_color="transparent")
        action_bar.grid(row=1, column=0, sticky="ew", padx=12, pady=(4, 6))
        action_bar.grid_columnconfigure((0, 1, 2), weight=1)
        action_bar.grid_columnconfigure(3, weight=2)  # ★この接続先を使用する (大きめ)

        self.btn_add = ctk.CTkButton(
            action_bar,
            text="＋ 新規追加",
            height=36,
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_STRONG,
            border_width=1,
            corner_radius=4,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            command=self.add_profile,
        )
        self.btn_add.grid(row=0, column=0, padx=(0, 3), sticky="ew")

        self.btn_clone = ctk.CTkButton(
            action_bar,
            text="📋 複製",
            height=36,
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_STRONG,
            border_width=1,
            corner_radius=4,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            command=self.clone_profile,
        )
        self.btn_clone.grid(row=0, column=1, padx=3, sticky="ew")

        self.btn_delete = ctk.CTkButton(
            action_bar,
            text="🗑️ 削除",
            height=36,
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            hover_color=ui_theme.TINT_RED_HOVER,
            text_color=ui_theme.TINT_RED_TEXT,
            border_color=ui_theme.BORDER_STRONG,
            border_width=1,
            corner_radius=4,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            command=self.delete_profile,
        )
        self.btn_delete.grid(row=0, column=2, padx=3, sticky="ew")

        self.btn_activate = ctk.CTkButton(
            action_bar,
            text="★ この接続先を使用する",
            height=36,
            fg_color=ui_theme.TINT_BLUE_BG,
            hover_color=ui_theme.TINT_BLUE_HOVER,
            text_color=ui_theme.TINT_BLUE_TEXT,
            border_color=ui_theme.ACCENT_PRIMARY,
            border_width=2,
            corner_radius=4,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            command=self.activate_profile,
        )
        self.btn_activate.grid(row=0, column=3, padx=(3, 0), sticky="ew")

        # ------------------------------------------------------------------
        # 4. 下段: 保存・閉じるボタングループ
        # ------------------------------------------------------------------
        bottom_bar = ctk.CTkFrame(self, fg_color="transparent")
        bottom_bar.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 8))
        bottom_bar.grid_columnconfigure(0, weight=0)
        bottom_bar.grid_columnconfigure(1, weight=1)
        bottom_bar.grid_columnconfigure((2, 3), weight=0)

        self.btn_save_keep = ctk.CTkButton(
            bottom_bar,
            text="💾 設定を保存",
            height=36,
            fg_color=ui_theme.BTN_SAVE_GREEN_BG,
            hover_color=ui_theme.BTN_SAVE_GREEN_HOVER,
            text_color=ui_theme.BTN_SUCCESS_TEXT,
            border_color=ui_theme.BTN_SUCCESS_BORDER,
            border_width=1,
            corner_radius=4,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            command=self.save_settings_in_place,
        )
        self.btn_save_keep.grid(row=0, column=0, sticky="w")

        self.btn_cancel = ctk.CTkButton(
            bottom_bar,
            text="保存せずに閉じる",
            height=36,
            fg_color=ui_theme.BG_DISABLED,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_LABEL_DIM,
            border_color=ui_theme.BORDER_MUTED,
            border_width=1,
            corner_radius=4,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            command=self.on_cancel_and_close,
        )
        self.btn_cancel.grid(row=0, column=2, padx=(0, 8), sticky="e")

        self.btn_save_close = ctk.CTkButton(
            bottom_bar,
            text="保存して閉じる",
            height=36,
            fg_color=ui_theme.BTN_PRIMARY_BG,
            hover_color=ui_theme.BTN_PRIMARY_HOVER,
            text_color=ui_theme.BTN_PRIMARY_TEXT,
            border_color=ui_theme.BTN_PRIMARY_BORDER,
            border_width=1,
            corner_radius=4,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            command=self.save_and_close,
        )
        self.btn_save_close.grid(row=0, column=3, sticky="e")

    # ------------------------------------------------------------------
    # 表示切替・同期ロジック
    # ------------------------------------------------------------------

    def _get_selected_index(self) -> int | None:
        """現在選択中のプロファイル行インデックスを返す（フォーカス外れ時も安全にフォールバック）"""
        sel = self.profile_listbox.curselection()
        if sel and len(sel) > 0:
            return sel[0]
        if hasattr(self, "current_profile_index") and self.current_profile_index is not None:
            if 0 <= self.current_profile_index < len(self.profiles):
                return self.current_profile_index
        return None

    def _draw_api_status_dot(self, color: ui_theme.ColorToken):
        """14px ベクター円ステータスインジケーターの描画 (18x18 Canvas)"""
        resolved = ui_theme.resolve_color(color)
        self.api_status_canvas.configure(bg=ui_theme.resolve_color(ui_theme.BG_DISABLED))
        self.api_status_canvas.delete("all")
        self.api_status_canvas.create_oval(
            2, 2, 16, 16,
            fill=resolved,
            outline="",
            width=0,
        )

    def _update_activate_button_state(self):
        """選択中プロファイルの使用状態に応じて★ボタンの文言・配色を動的更新"""
        idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            return
        p = self.profiles[idx]
        if p.get("is_active"):
            self.btn_activate.configure(
                text="★ この接続先を使用中",
                fg_color=ui_theme.TINT_GREEN_BG,
                hover_color=ui_theme.TINT_GREEN_HOVER,
                text_color=ui_theme.TINT_GREEN_TEXT,
                border_color=ui_theme.TINT_GREEN_BORDER,
            )
        else:
            self.btn_activate.configure(
                text="★ この接続先を使用する",
                fg_color=ui_theme.TINT_BLUE_BG,
                hover_color=ui_theme.TINT_BLUE_HOVER,
                text_color=ui_theme.TINT_BLUE_TEXT,
                border_color=ui_theme.ACCENT_PRIMARY,
            )

    def _resolve_provider_from_choice(self, choice: str, env: str, fallback_provider: str = "") -> str:
        """プルダウン表示文字列・環境・既存値から正規プロバイダーIDを解決する"""
        c = str(choice or "").strip()
        if "AmiVoice" in c or "Bedrock" in c or c == "amivoice_bedrock":
            return "amivoice_bedrock"
        if "Vertex AI" in c or c == "vertex_ai":
            return "vertex_ai"
        if "Google AI Studio" in c or c == "google_ai_studio":
            if env == "PRODUCTION":
                return "amivoice_bedrock" if fallback_provider == "amivoice_bedrock" else "vertex_ai"
            return "google_ai_studio"
        if env == "PRODUCTION":
            return "amivoice_bedrock" if fallback_provider == "amivoice_bedrock" else "vertex_ai"
        return "google_ai_studio"

    def _provider_to_display_label(self, prov: str, env: str) -> str:
        """正規プロバイダーIDからプルダウン表示文字列を返す"""
        if prov == "amivoice_bedrock":
            return PROVIDER_LABEL_AMIVOICE_BEDROCK
        if prov == "vertex_ai":
            return PROVIDER_LABEL_VERTEX_PROD if env == "PRODUCTION" else PROVIDER_LABEL_VERTEX_TEST
        return PROVIDER_LABEL_AI_STUDIO

    def _has_dual_keys(self, ref: str | None) -> tuple[bool, bool]:
        """2段階型プロファイルの STT / LLM 双方のキー有無を返す (pending 優先, keyring 参照)"""
        if not ref:
            return (False, False)
        store = ProfileCredentialStore(keyring_module=keyring)
        stt_acct = ProfileCredentialStore.account_name(ref, CredentialSlot.STT)
        llm_acct = ProfileCredentialStore.account_name(ref, CredentialSlot.LLM)

        if stt_acct in self.pending_api_keys:
            has_stt = bool(self.pending_api_keys[stt_acct])
        else:
            try:
                has_stt = bool(store.get_account_secret(stt_acct))
            except Exception:
                has_stt = False

        if llm_acct in self.pending_api_keys:
            has_llm = bool(self.pending_api_keys[llm_acct])
        else:
            try:
                has_llm = bool(store.get_account_secret(llm_acct))
            except Exception:
                has_llm = False

        return (has_stt, has_llm)

    def _set_two_stage_widgets_visible(self, visible: bool):
        """AmiVoice + Bedrock 専用入力欄の表示・非表示を一括切替 (モック互換ガード付き)"""
        for attr in (
            "lbl_stt_apikey_title",
            "edit_stt_apikey",
            "lbl_llm_apikey_title",
            "edit_llm_apikey",
            "lbl_diarize_title",
            "chk_diarize",
        ):
            w = getattr(self, attr, None)
            if w is None:
                continue
            try:
                if visible:
                    w.grid()
                else:
                    w.grid_remove()
            except Exception:
                pass

    def _get_status_color(self, p: dict) -> str:
        """プロファイルの認証ステータス色を取得"""
        prov = p.get("provider", "google_ai_studio")
        ref = p.get("credential_ref")
        status = p.get("api_verification_status", "unset")

        has_key = False
        if prov == "google_ai_studio" and ref:
            if ref in self.pending_api_keys:
                has_key = bool(self.pending_api_keys[ref])
            else:
                try:
                    has_key = bool(keyring.get_password(get_keyring_service_name(), ref))
                except Exception:
                    has_key = False

        if prov == "google_ai_studio":
            if not has_key:
                return ui_theme.resolve_color(ui_theme.MIC_MENU_DEFAULT)  # 未設定: 灰色
        elif prov == "vertex_ai":
            proj = p.get("project_id", "").strip()
            if not proj:
                return ui_theme.resolve_color(ui_theme.MIC_MENU_DEFAULT)  # 未設定: 灰色
        elif prov == "amivoice_bedrock":
            has_stt, has_llm = self._has_dual_keys(ref)
            if not (has_stt and has_llm):
                return ui_theme.resolve_color(ui_theme.MIC_MENU_DEFAULT)  # 未設定: 灰色

        if status == "verified":
            if p.get("model_match_status") == "mismatch":
                return ui_theme.resolve_color(ui_theme.STATUS_MISMATCH)  # 別モデル動作中: 紫色
            return ui_theme.resolve_color(ui_theme.LIST_PROD_VERIFIED)  # 成功済み: 深緑
        elif status == "failed":
            return ui_theme.resolve_color(ui_theme.LIST_UNVERIFIABLE)  # 失敗: 赤色
        else:
            return ui_theme.resolve_color(ui_theme.LIST_TEST_AMBER)  # 未検証: 濃い琥珀/黄

    def _on_name_text_changed(self, event=None):
        """プロファイル名編集時に左ペイン一覧の表示をリアルタイム同期"""
        idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            return
        new_name = self.edit_name.get().strip() or "名称未設定プロファイル"
        self.profiles[idx]["name"] = new_name
        env_name = "テスト" if self.profiles[idx].get("environment") == "TEST" else "本番"
        star = "★" if self.profiles[idx].get("is_active") else ""
        self.profile_listbox.delete(idx)
        self.profile_listbox.insert(idx, f"{star}[{env_name}] {new_name}")
        col = self._get_status_color(self.profiles[idx])
        self.profile_listbox.itemconfig(idx, fg=col)
        self.profile_listbox.selection_set(idx)

    def _toggle_project_visibility(self):
        """プロジェクトIDのマスク表示 / 平文表示のトグル"""
        if self.edit_project.cget("show") == "*":
            self.edit_project.configure(show="")
            self.btn_toggle_project.configure(text="隠す")
        else:
            self.edit_project.configure(show="*")
            self.btn_toggle_project.configure(text="表示")

    def _get_current_region_code(self) -> str:
        """リージョン選択文字列から地域コード ('ap-northeast-1', 'asia-northeast1', 'global' など) を抽出（自由入力対応）"""
        raw = self.combo_region.get().strip()
        if "ap-northeast-1" in raw:
            return "ap-northeast-1"
        if "asia-northeast2" in raw:
            return "asia-northeast2"
        if "asia-northeast1" in raw:
            return "asia-northeast1"
        if "global" in raw.lower():
            return "global"
        if "(" in raw:
            return raw.split("(")[0].strip()
        return raw or "asia-northeast1"

    def _apply_provider_widgets(self, prov: str, env: str, reset_region: bool = False):
        """指定プロバイダー・環境に応じてフォーム各欄の表示・候補を同期する"""
        if prov == "amivoice_bedrock":
            self.lbl_region_title.grid()
            self.combo_region.grid()
            self.combo_region.configure(
                values=[REGION_LABEL_BEDROCK_TOKYO],
                state="readonly",
            )
            self.combo_region.set(REGION_LABEL_BEDROCK_TOKYO)
            self.lbl_auth_type.configure(
                text="2鍵 APIキー認証（AmiVoice nolog + Bedrock Bearer）",
                text_color=ui_theme.TEXT_SUCCESS,
            )
            if hasattr(self, "lbl_adc_action_title") and hasattr(self, "adc_action_frame"):
                self.lbl_adc_action_title.grid_remove()
                self.adc_action_frame.grid_remove()
            self.lbl_project_title.grid_remove()
            self.project_frame.grid_remove()
            self.lbl_apikey_title.grid_remove()
            self.edit_apikey.grid_remove()
            self._set_two_stage_widgets_visible(True)
            if hasattr(self, "edit_model") and isinstance(self.edit_model, ctk.CTkComboBox):
                self.edit_model.configure(values=get_provider_model_candidates("amivoice_bedrock"))
        elif prov == "google_ai_studio":
            self.lbl_region_title.grid_remove()
            self.combo_region.grid_remove()
            self.lbl_auth_type.configure(text="APIキー認証", text_color=ui_theme.TEXT_INFO)
            if hasattr(self, "lbl_adc_action_title") and hasattr(self, "adc_action_frame"):
                self.lbl_adc_action_title.grid_remove()
                self.adc_action_frame.grid_remove()
            self.lbl_project_title.grid_remove()
            self.project_frame.grid_remove()
            self.lbl_apikey_title.grid()
            self.edit_apikey.grid()
            self._set_two_stage_widgets_visible(False)
            if hasattr(self, "edit_model") and isinstance(self.edit_model, ctk.CTkComboBox):
                self.edit_model.configure(values=get_provider_model_candidates("google_ai_studio"))
        else:  # vertex_ai
            self.lbl_region_title.grid()
            self.combo_region.grid()
            if env == "PRODUCTION":
                self.combo_region.configure(
                    values=[REGION_LABEL_VERTEX_TOKYO, REGION_LABEL_VERTEX_OSAKA],
                    state="readonly",
                )
                if reset_region or "ap-northeast-1" in str(self.combo_region.get()):
                    self.combo_region.set(REGION_LABEL_VERTEX_TOKYO)
            else:
                self.combo_region.configure(
                    values=[
                        REGION_LABEL_VERTEX_TOKYO,
                        REGION_LABEL_VERTEX_OSAKA,
                        REGION_LABEL_VERTEX_GLOBAL,
                    ],
                    state="normal",
                )
                if reset_region or "ap-northeast-1" in str(self.combo_region.get()):
                    self.combo_region.set(REGION_LABEL_VERTEX_TOKYO)
            self.lbl_auth_type.configure(text="Google Cloud認証 (ADC)", text_color=ui_theme.TEXT_SUCCESS_MID)
            if hasattr(self, "lbl_adc_action_title") and hasattr(self, "adc_action_frame"):
                self.lbl_adc_action_title.grid()
                self.adc_action_frame.grid()
            self.lbl_project_title.grid()
            self.project_frame.grid()
            self.lbl_apikey_title.grid_remove()
            self.edit_apikey.grid_remove()
            self._set_two_stage_widgets_visible(False)
            if hasattr(self, "edit_model") and isinstance(self.edit_model, ctk.CTkComboBox):
                self.edit_model.configure(values=get_provider_model_candidates("vertex_ai"))

    def _on_env_changed(self, choice, reset_region=True):
        if "本番環境" in choice or choice == "PRODUCTION":
            is_prod = True
            new_env = "PRODUCTION"
        elif "テスト環境" in choice or choice == "TEST":
            is_prod = False
            new_env = "TEST"
        else:
            is_prod = False
            new_env = choice.strip() if choice else "UNCONFIGURED"

        # メモリ上の選択中プロファイルへ即時反映 (未保存状態のまま維持)
        idx = getattr(self, "current_profile_index", None)
        if idx is None:
            idx = self._get_selected_index()
        old_env = None
        current_prov = "vertex_ai" if is_prod else "google_ai_studio"
        if idx is not None and 0 <= idx < len(self.profiles):
            p = self.profiles[idx]
            old_env = p.get("environment")
            old_prov = p.get("provider", "google_ai_studio")
            p["environment"] = new_env
            if is_prod:
                if old_prov == "amivoice_bedrock":
                    current_prov = "amivoice_bedrock"
                    p["provider"] = "amivoice_bedrock"
                    p["auth_type"] = "dual_api_key"
                    p["region"] = "ap-northeast-1"
                    if not p.get("credential_ref"):
                        p["credential_ref"] = f"cred_{p.get('id', uuid.uuid4().hex[:8])}_{uuid.uuid4().hex[:4]}"
                    p.setdefault("stt_engine", DEFAULT_AMIVOICE_ENGINE)
                    p.setdefault("diarization_enabled", True)
                else:
                    current_prov = "vertex_ai"
                    p["provider"] = "vertex_ai"
                    p["auth_type"] = "adc"
                    if not p.get("region") or p.get("region") == "ap-northeast-1":
                        p["region"] = "asia-northeast1"
            else:
                if old_prov in ("google_ai_studio", "vertex_ai", "amivoice_bedrock"):
                    current_prov = old_prov
                else:
                    current_prov = self._resolve_provider_from_choice(
                        self.combo_provider.get() if hasattr(self, "combo_provider") and self.combo_provider else "",
                        new_env,
                    )
        else:
            current_prov = self._resolve_provider_from_choice(
                self.combo_provider.get() if hasattr(self, "combo_provider") and self.combo_provider else "",
                new_env,
            )

        if is_prod:
            self.lbl_provider_fixed.grid_remove()
            self.combo_provider.grid(row=0, column=0, sticky="ew")
            try:
                self.combo_provider.configure(
                    values=[PROVIDER_LABEL_AMIVOICE_BEDROCK, PROVIDER_LABEL_VERTEX_PROD]
                )
            except Exception:
                pass
            self.combo_provider.set(self._provider_to_display_label(current_prov, "PRODUCTION"))
            self._apply_provider_widgets(current_prov, env="PRODUCTION", reset_region=reset_region)
        else:
            self.lbl_provider_fixed.grid_remove()
            self.combo_provider.grid(row=0, column=0, sticky="ew")
            try:
                self.combo_provider.configure(
                    values=[
                        PROVIDER_LABEL_AI_STUDIO,
                        PROVIDER_LABEL_VERTEX_TEST,
                        PROVIDER_LABEL_AMIVOICE_BEDROCK,
                    ]
                )
            except Exception:
                pass
            # モックテスト互換: combo_provider.get() が有効なTESTプロバイダーを示していれば尊重
            raw_prov_choice = self.combo_provider.get() if hasattr(self, "combo_provider") and self.combo_provider else ""
            if reset_region:
                self.combo_provider.set(self._provider_to_display_label(current_prov, new_env))
            else:
                current_prov = self._resolve_provider_from_choice(raw_prov_choice, new_env, fallback_provider=current_prov)
            self._apply_provider_widgets(current_prov, env=new_env, reset_region=reset_region)

        # ユーザーによるGUI環境切り替え時のみモデルを適切に更新（フォームロード時 reset_region=False は除外）
        if reset_region and hasattr(self, "edit_model") and self.edit_model:
            cur_model = self.edit_model.get().strip()
            if current_prov == "amivoice_bedrock":
                if not cur_model:
                    self.edit_model.delete(0, "end")
                    self.edit_model.insert(0, DEFAULT_BEDROCK_MODEL)
                    if idx is not None and 0 <= idx < len(self.profiles):
                        self.profiles[idx]["model"] = DEFAULT_BEDROCK_MODEL
            else:
                old_default = None
                if old_env in ("TEST", "PRODUCTION"):
                    try:
                        old_default = get_default_model_for_env(old_env)
                    except ValueError:
                        pass

                # モデル欄が空、または「変更前環境のデフォルト値」のままだった場合のみ新環境デフォルトへ更新
                # UNCONFIGURED や未知の環境ではデフォルトモデルを暗黙に割り当てない
                if new_env in ("TEST", "PRODUCTION") and (not cur_model or (old_default and cur_model == old_default)):
                    try:
                        new_default = get_default_model_for_env(new_env)
                        self.edit_model.delete(0, "end")
                        self.edit_model.insert(0, new_default)
                        if idx is not None and 0 <= idx < len(self.profiles):
                            self.profiles[idx]["model"] = new_default
                    except ValueError:
                        pass

        self._update_status_display_for_current()
        self._update_activate_button_state()

    def _on_provider_changed(self, choice):
        env_choice = self.combo_env.get() if hasattr(self, "combo_env") and self.combo_env else ""
        if "本番環境" in env_choice or env_choice == "PRODUCTION":
            env = "PRODUCTION"
        elif "テスト環境" in env_choice or env_choice == "TEST":
            env = "TEST"
        else:
            env = env_choice.strip() if env_choice else "UNCONFIGURED"

        idx = getattr(self, "current_profile_index", None)
        if idx is None:
            idx = self._get_selected_index()
        old_prov = ""
        if idx is not None and 0 <= idx < len(self.profiles):
            old_prov = self.profiles[idx].get("provider", "")

        new_prov = self._resolve_provider_from_choice(choice, env, fallback_provider=old_prov)

        try:
            default_model = get_default_model_for_env(env)
        except ValueError:
            default_model = ""

        # メモリ上の選択中プロファイルへ即時反映
        if idx is not None and 0 <= idx < len(self.profiles):
            p = self.profiles[idx]
            p["provider"] = new_prov
            if new_prov == "amivoice_bedrock":
                p["auth_type"] = "dual_api_key"
                p["region"] = "ap-northeast-1"
                if not p.get("credential_ref"):
                    p["credential_ref"] = f"cred_{p.get('id', uuid.uuid4().hex[:8])}_{uuid.uuid4().hex[:4]}"
                p.setdefault("stt_engine", DEFAULT_AMIVOICE_ENGINE)
                p.setdefault("diarization_enabled", True)
            elif new_prov == "vertex_ai":
                p["auth_type"] = "adc"
                if not p.get("region") or p.get("region") == "ap-northeast-1":
                    p["region"] = "asia-northeast1"
            else:
                p["auth_type"] = "api_key"
                p["region"] = ""
                if not p.get("credential_ref"):
                    p["credential_ref"] = f"cred_{p.get('id', uuid.uuid4().hex[:8])}_{uuid.uuid4().hex[:4]}"

            if old_prov and old_prov != new_prov and p.get("api_verification_status") in ("verified", "failed"):
                p["api_verification_status"] = "unverified"
                p["last_actual_model"] = ""
                p["model_match_status"] = ""
                p.pop("last_latency", None)

        self._apply_provider_widgets(new_prov, env=env, reset_region=(old_prov != new_prov))

        cur_model = self.edit_model.get().strip() if hasattr(self, "edit_model") and self.edit_model else ""
        if new_prov == "amivoice_bedrock":
            if (not cur_model or not cur_model.startswith("jp.")) and hasattr(self, "edit_model") and self.edit_model:
                self.edit_model.delete(0, "end")
                self.edit_model.insert(0, DEFAULT_BEDROCK_MODEL)
                if idx is not None and 0 <= idx < len(self.profiles):
                    self.profiles[idx]["model"] = DEFAULT_BEDROCK_MODEL
        else:
            if (not cur_model or cur_model.startswith("jp.")) and default_model and hasattr(self, "edit_model") and self.edit_model:
                self.edit_model.delete(0, "end")
                self.edit_model.insert(0, default_model)
                if idx is not None and 0 <= idx < len(self.profiles):
                    self.profiles[idx]["model"] = default_model

        self._update_status_display_for_current()

    def _on_model_combo_selected(self, choice=None):
        """ドロップダウンからモデルが選択された際に即座にプロファイルへ反映"""
        self._on_model_text_changed()

    def _on_model_text_changed(self, event=None):
        idx = getattr(self, "current_profile_index", None)
        if idx is None:
            idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            return
        p = self.profiles[idx]
        text = self.edit_model.get().strip()
        if p.get("model") != text:
            p["model"] = text
            if p.get("api_verification_status") in ("verified", "failed"):
                p["api_verification_status"] = "unverified"
                p["last_actual_model"] = ""
                p["model_match_status"] = ""
                p.pop("last_latency", None)
                if hasattr(self, "_update_status_display_for_current"):
                    self._update_status_display_for_current()
                if hasattr(self, "profile_listbox") and hasattr(self, "_get_status_color"):
                    try:
                        col = self._get_status_color(p)
                        self.profile_listbox.itemconfig(idx, fg=col)
                    except Exception:
                        pass

    def _on_project_text_changed(self, event=None):
        idx = getattr(self, "current_profile_index", None)
        if idx is None:
            idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            return
        p = self.profiles[idx]
        text = self.edit_project.get().strip()
        p["project_id"] = text

        if text:
            p["api_verification_status"] = "unverified"
            if "last_latency" in p:
                del p["last_latency"]
        else:
            p["api_verification_status"] = "unset"
            if "last_latency" in p:
                del p["last_latency"]

        self._update_status_display_for_current()
        col = self._get_status_color(p)
        self.profile_listbox.itemconfig(idx, fg=col)

    def _on_apikey_text_changed(self, event=None):
        idx = getattr(self, "current_profile_index", None)
        if idx is None:
            idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            return
        p = self.profiles[idx]
        ref = p.get("credential_ref")
        text = self.edit_apikey.get().strip()

        if text:
            PrivacySanitizingFilter.register_secret(text)
            self.pending_api_keys[ref] = text
            p["api_verification_status"] = "unverified"
            if "last_latency" in p:
                del p["last_latency"]
        else:
            if ref in self.pending_api_keys:
                del self.pending_api_keys[ref]
            saved_key = None
            if ref:
                try:
                    saved_key = ProfileCredentialStore(keyring_module=keyring).get_account_secret(ref)
                except Exception:
                    pass
            if not saved_key:
                p["api_verification_status"] = "unset"
                if "last_latency" in p:
                    del p["last_latency"]

        self._update_status_display_for_current()
        # リストボックスの色も更新
        col = self._get_status_color(p)
        self.profile_listbox.itemconfig(idx, fg=col)

    def _on_dual_apikey_changed(self, slot: CredentialSlot, entry_widget):
        """AmiVoice / Bedrock 2鍵スロット入力変更ハンドラ"""
        idx = getattr(self, "current_profile_index", None)
        if idx is None:
            idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            return
        p = self.profiles[idx]
        ref = p.get("credential_ref")
        if not ref:
            ref = f"cred_{p.get('id', uuid.uuid4().hex[:8])}_{uuid.uuid4().hex[:4]}"
            p["credential_ref"] = ref
        acct = ProfileCredentialStore.account_name(ref, slot)
        text = entry_widget.get().strip() if entry_widget is not None else ""

        if text:
            self.pending_api_keys[acct] = text
            PrivacySanitizingFilter.register_secret(text)
            p["api_verification_status"] = "unverified"
            p.pop("last_latency", None)
        else:
            self.pending_api_keys.pop(acct, None)
            has_stt, has_llm = self._has_dual_keys(ref)
            if not (has_stt and has_llm):
                p["api_verification_status"] = "unset"
                p.pop("last_latency", None)

        self._update_status_display_for_current()
        if hasattr(self, "profile_listbox") and self.profile_listbox:
            try:
                col = self._get_status_color(p)
                self.profile_listbox.itemconfig(idx, fg=col)
            except Exception:
                pass

    def _on_stt_apikey_text_changed(self, event=None):
        self._on_dual_apikey_changed(CredentialSlot.STT, getattr(self, "edit_stt_apikey", None))

    def _on_llm_apikey_text_changed(self, event=None):
        self._on_dual_apikey_changed(CredentialSlot.LLM, getattr(self, "edit_llm_apikey", None))

    def _on_diarize_changed(self):
        idx = getattr(self, "current_profile_index", None)
        if idx is None:
            idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            return
        var = getattr(self, "diarize_var", None)
        if var is not None:
            self.profiles[idx]["diarization_enabled"] = bool(var.get())

    def _update_status_display_for_current(self):
        idx = getattr(self, "current_profile_index", None)
        if idx is None:
            idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            return
        p = self.profiles[idx]
        status = p.get("api_verification_status", "unset")
        env = "PRODUCTION" if "本番環境" in self.combo_env.get() else "TEST"
        prov = self._resolve_provider_from_choice(
            self.combo_provider.get() if hasattr(self, "combo_provider") and self.combo_provider else "",
            env,
            fallback_provider=p.get("provider", ""),
        )

        latency_str = f" / 応答{p['last_latency']}" if p.get("last_latency") else ""
        match_status = p.get("model_match_status", "")
        actual_model = p.get("last_actual_model", "")

        if prov == "amivoice_bedrock":
            ref = p.get("credential_ref")
            has_stt, has_llm = self._has_dual_keys(ref)
            edit_stt = getattr(self, "edit_stt_apikey", None)
            edit_llm = getattr(self, "edit_llm_apikey", None)
            if edit_stt is not None:
                try:
                    edit_stt.configure(
                        placeholder_text="[登録済] 変更時のみ入力" if has_stt else "AmiVoice APIキー (APPKEY) を入力してください"
                    )
                except Exception:
                    pass
            if edit_llm is not None:
                try:
                    edit_llm.configure(
                        placeholder_text="[登録済] 変更時のみ入力" if has_llm else "Amazon Bedrock APIキー（短期12時間 / 長期 共通）"
                    )
                except Exception:
                    pass

            if not (has_stt and has_llm):
                missing_parts = []
                if not has_stt:
                    missing_parts.append("AmiVoice")
                if not has_llm:
                    missing_parts.append("Bedrock")
                missing_str = "・".join(missing_parts)
                self._draw_api_status_dot(ui_theme.TEXT_DISABLED)
                self.lbl_api_status.configure(
                    text=f"未設定 ({missing_str} のAPIキーを入力してください)",
                    text_color=ui_theme.TEXT_MUTED,
                )
            elif status == "verified":
                self._draw_api_status_dot(ui_theme.TEXT_SUCCESS_MID)
                self.lbl_api_status.configure(
                    text=f"接続テスト成功 (AmiVoice + Bedrock 国内ZDR{latency_str})",
                    text_color=ui_theme.TEXT_SUCCESS_MID,
                )
            elif status == "failed":
                self._draw_api_status_dot(ui_theme.TEXT_ERROR)
                self.lbl_api_status.configure(
                    text="接続テスト失敗 (APIキー期限切れ・権限または設定エラー)",
                    text_color=ui_theme.TEXT_ERROR,
                )
            else:
                self._draw_api_status_dot(ui_theme.TEXT_STATUS_UNVERIFIED)
                self.lbl_api_status.configure(
                    text="未検証 (「接続テスト」を行ってください)",
                    text_color=ui_theme.TEXT_STATUS_UNVERIFIED,
                )
            return
        if prov == "vertex_ai":
            proj = self.edit_project.get().strip() or p.get("project_id", "").strip()
            if not proj:
                self._draw_api_status_dot(ui_theme.TEXT_DISABLED)
                self.lbl_api_status.configure(
                    text="未設定 (プロジェクトIDを入力してください)", text_color=ui_theme.TEXT_MUTED
                )
            elif status == "verified":
                if match_status == "mismatch" and actual_model:
                    self._draw_api_status_dot(ui_theme.STATUS_MISMATCH)
                    self.lbl_api_status.configure(
                        text=f"接続成功 (別モデルで自動処理: {actual_model}{latency_str})",
                        text_color=ui_theme.STATUS_MISMATCH,
                    )
                elif match_status == "unconfirmed":
                    self._draw_api_status_dot(ui_theme.TEXT_SUCCESS_MID)
                    self.lbl_api_status.configure(
                        text=f"接続テスト成功 (ADC認証 / 実処理モデル未確認{latency_str})",
                        text_color=ui_theme.TEXT_SUCCESS_MID,
                    )
                else:
                    self._draw_api_status_dot(ui_theme.TEXT_SUCCESS_MID)
                    self.lbl_api_status.configure(
                        text=f"接続テスト成功 (ADC認証{latency_str})", text_color=ui_theme.TEXT_SUCCESS_MID
                    )
            elif status == "failed":
                self._draw_api_status_dot(ui_theme.TEXT_ERROR)
                self.lbl_api_status.configure(
                    text="接続テスト失敗 (認証または設定エラー)", text_color=ui_theme.TEXT_ERROR
                )
            else:
                self._draw_api_status_dot(ui_theme.TEXT_STATUS_UNVERIFIED)
                self.lbl_api_status.configure(
                    text="未検証 (「接続テスト」を行ってください)", text_color=ui_theme.TEXT_STATUS_UNVERIFIED
                )
            return

        # Google AI Studio
        ref = p.get("credential_ref")
        has_key = False
        if ref:
            if ref in self.pending_api_keys:
                has_key = bool(self.pending_api_keys[ref])
            else:
                try:
                    has_key = bool(keyring.get_password(get_keyring_service_name(), ref))
                except Exception:
                    has_key = False

        if not has_key:
            self._draw_api_status_dot(ui_theme.TEXT_DISABLED)
            self.lbl_api_status.configure(
                text="未設定 (APIキーを入力してください)", text_color=ui_theme.TEXT_MUTED
            )
            self.edit_apikey.configure(placeholder_text="APIキーを入力してください")
        else:
            self.edit_apikey.configure(placeholder_text="[登録済] 変更時のみ入力")
            if status == "verified":
                if match_status == "mismatch" and actual_model:
                    self._draw_api_status_dot(ui_theme.STATUS_MISMATCH)
                    self.lbl_api_status.configure(
                        text=f"接続成功 (別モデルで自動処理: {actual_model}{latency_str})",
                        text_color=ui_theme.STATUS_MISMATCH,
                    )
                elif match_status == "unconfirmed":
                    self._draw_api_status_dot(ui_theme.TEXT_SUCCESS_MID)
                    self.lbl_api_status.configure(
                        text=f"接続テスト成功 (APIキー認証 / 実処理モデル未確認{latency_str})",
                        text_color=ui_theme.TEXT_SUCCESS_MID,
                    )
                else:
                    self._draw_api_status_dot(ui_theme.TEXT_SUCCESS_MID)
                    self.lbl_api_status.configure(
                        text=f"接続テスト成功 (APIキー認証{latency_str})", text_color=ui_theme.TEXT_SUCCESS_MID
                    )
            elif status == "failed":
                self._draw_api_status_dot(ui_theme.TEXT_ERROR)
                self.lbl_api_status.configure(
                    text="接続テスト失敗 (キーが無効または通信エラー)", text_color=ui_theme.TEXT_ERROR
                )
            else:
                self._draw_api_status_dot(ui_theme.TEXT_STATUS_UNVERIFIED)
                self.lbl_api_status.configure(
                    text="未検証 (「接続テスト」を行ってください)", text_color=ui_theme.TEXT_STATUS_UNVERIFIED
                )

    def _refresh_profile_list(self, selected_row=None, reload_form: bool = True):
        self.profile_listbox.delete(0, "end")
        for idx, p in enumerate(self.profiles):
            env_name = "テスト" if p.get("environment") == "TEST" else "本番"
            star = "★" if p.get("is_active") else ""
            name = p.get("name", "名称未設定")
            self.profile_listbox.insert("end", f"{star}[{env_name}] {name}")
            col = self._get_status_color(p)
            self.profile_listbox.itemconfig(idx, fg=col)

        if self.profiles:
            for btn_attr in ("btn_delete", "btn_clone", "btn_conn_test"):
                btn = getattr(self, btn_attr, None)
                if btn:
                    btn.configure(state="normal")
            if hasattr(self, "btn_activate") and self.btn_activate:
                self.btn_activate.configure(state="normal")

            target = 0
            if selected_row is not None and 0 <= selected_row < len(self.profiles):
                target = selected_row
            elif hasattr(self, "current_profile_index") and self.current_profile_index is not None and 0 <= self.current_profile_index < len(self.profiles):
                target = self.current_profile_index
            self.current_profile_index = target
            self.profile_listbox.selection_clear(0, "end")
            self.profile_listbox.selection_set(target)
            self.profile_listbox.activate(target)
            if reload_form:
                self._load_profile_into_form(target)
            self._update_activate_button_state()
        else:
            self.current_profile_index = None
            if hasattr(self, "edit_name") and self.edit_name:
                self.edit_name.delete(0, "end")
            if hasattr(self, "edit_model") and self.edit_model:
                self.edit_model.delete(0, "end")
            if hasattr(self, "edit_project") and self.edit_project:
                self.edit_project.delete(0, "end")
            if hasattr(self, "edit_apikey") and self.edit_apikey:
                self.edit_apikey.delete(0, "end")
            if getattr(self, "edit_stt_apikey", None):
                self.edit_stt_apikey.delete(0, "end")
            if getattr(self, "edit_llm_apikey", None):
                self.edit_llm_apikey.delete(0, "end")
            if hasattr(self, "lbl_api_status") and self.lbl_api_status:
                self.lbl_api_status.configure(text="プロファイルなし", text_color=ui_theme.TEXT_MUTED)

            for btn_attr in ("btn_activate", "btn_delete", "btn_clone", "btn_conn_test"):
                btn = getattr(self, btn_attr, None)
                if btn:
                    btn.configure(state="disabled")

    def _on_listbox_select(self, event=None):
        sel = self.profile_listbox.curselection()
        if not sel:
            return
        new_idx = sel[0]
        if hasattr(self, "current_profile_index") and self.current_profile_index != new_idx:
            self._sync_form_into_current_profile()
        self.current_profile_index = new_idx
        self._load_profile_into_form(new_idx)

    def _load_profile_into_form(self, index: int):
        if not (0 <= index < len(self.profiles)):
            return
        p = self.profiles[index]

        self.edit_name.delete(0, "end")
        self.edit_name.insert(0, p.get("name", ""))

        self.current_profile_index = index
        env = p.get("environment", "TEST")
        prov = p.get("provider", "google_ai_studio" if env == "TEST" else "vertex_ai")

        if env == "PRODUCTION":
            self.combo_env.set(ENV_LABEL_PROD)
            try:
                self.combo_provider.configure(
                    values=[PROVIDER_LABEL_AMIVOICE_BEDROCK, PROVIDER_LABEL_VERTEX_PROD]
                )
            except Exception:
                pass
            self.combo_provider.set(self._provider_to_display_label(prov, "PRODUCTION"))
            if prov == "amivoice_bedrock":
                self.combo_region.configure(
                    values=[REGION_LABEL_BEDROCK_TOKYO],
                    state="readonly",
                )
                self.combo_region.set(REGION_LABEL_BEDROCK_TOKYO)
            else:
                self.combo_region.configure(
                    values=[REGION_LABEL_VERTEX_TOKYO, REGION_LABEL_VERTEX_OSAKA],
                    state="readonly",
                )
                reg = p.get("region", "asia-northeast1")
                if "asia-northeast2" in reg:
                    self.combo_region.set(REGION_LABEL_VERTEX_OSAKA)
                else:
                    self.combo_region.set(REGION_LABEL_VERTEX_TOKYO)
        else:
            self.combo_env.set(ENV_LABEL_TEST)
            try:
                self.combo_provider.configure(
                    values=[
                        PROVIDER_LABEL_AI_STUDIO,
                        PROVIDER_LABEL_VERTEX_TEST,
                        PROVIDER_LABEL_AMIVOICE_BEDROCK,
                    ]
                )
            except Exception:
                pass
            self.combo_provider.set(self._provider_to_display_label(prov, "TEST"))
            if prov == "amivoice_bedrock":
                self.combo_region.configure(
                    values=[REGION_LABEL_BEDROCK_TOKYO],
                    state="readonly",
                )
                self.combo_region.set(REGION_LABEL_BEDROCK_TOKYO)
            else:
                self.combo_region.configure(
                    values=[
                        REGION_LABEL_VERTEX_TOKYO,
                        REGION_LABEL_VERTEX_OSAKA,
                        REGION_LABEL_VERTEX_GLOBAL,
                    ],
                    state="normal",
                )
                reg = p.get("region", "")
                if "asia-northeast2" in reg:
                    self.combo_region.set(REGION_LABEL_VERTEX_OSAKA)
                elif "asia-northeast1" in reg:
                    self.combo_region.set(REGION_LABEL_VERTEX_TOKYO)
                elif "global" in reg.lower():
                    self.combo_region.set(REGION_LABEL_VERTEX_GLOBAL)
                elif reg:
                    self.combo_region.set(reg)
                else:
                    self.combo_region.set(REGION_LABEL_VERTEX_TOKYO)

        self._on_env_changed(self.combo_env.get(), reset_region=False)

        self.edit_model.delete(0, "end")
        self.edit_model.insert(0, p.get("model", ""))

        self.edit_project.delete(0, "end")
        self.edit_project.insert(0, p.get("project_id", ""))

        def _set_secret_entry(entry_w, val: str | None):
            if entry_w is None:
                return
            entry_w.delete(0, "end")
            if val:
                if hasattr(entry_w, "_deactivate_placeholder"):
                    try:
                        entry_w._deactivate_placeholder()
                    except Exception:
                        pass
                try:
                    entry_w.configure(show="*")
                except Exception:
                    pass
                entry_w.insert(0, val)
                inner = getattr(entry_w, "_entry", None)
                if inner is not None:
                    try:
                        inner.configure(show="*")
                    except Exception:
                        pass

        ref = p.get("credential_ref")
        _set_secret_entry(self.edit_apikey, self.pending_api_keys.get(ref) if ref else None)

        edit_stt = getattr(self, "edit_stt_apikey", None)
        edit_llm = getattr(self, "edit_llm_apikey", None)
        stt_acct = ProfileCredentialStore.account_name(ref, CredentialSlot.STT) if ref else ""
        llm_acct = ProfileCredentialStore.account_name(ref, CredentialSlot.LLM) if ref else ""
        _set_secret_entry(edit_stt, self.pending_api_keys.get(stt_acct) if stt_acct else None)
        _set_secret_entry(edit_llm, self.pending_api_keys.get(llm_acct) if llm_acct else None)
        diarize_var = getattr(self, "diarize_var", None)
        if diarize_var is not None:
            diarize_var.set(bool(p.get("diarization_enabled", True)))

        # フォーム各欄（project, apikey等）のロード後にステータス表示およびプレースホルダーを最新プロファイル内容に同期
        self._update_status_display_for_current()

        # CustomTkinter (v5.x) CTkEntryプレースホルダーの確実な再活性化 (課題B)
        for entry_w, pending_k in (
            (self.edit_apikey, ref),
            (edit_stt, stt_acct),
            (edit_llm, llm_acct),
        ):
            if entry_w is None:
                continue
            if not (pending_k and pending_k in self.pending_api_keys):
                if hasattr(entry_w, "_placeholder_text_active") and not entry_w._placeholder_text_active:
                    if hasattr(entry_w, "_entry_focus_out"):
                        try:
                            entry_w._entry_focus_out()
                        except Exception:
                            pass

    def _sync_form_into_current_profile(self):
        idx = getattr(self, "current_profile_index", None)
        if idx is None:
            idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            return
        old = self.profiles[idx]

        # ウィジェットが初期化されていないモック環境等の場合は同期をスキップ
        if not hasattr(self, "combo_env") or not self.combo_env:
            return

        raw_env = self.combo_env.get()
        if "本番環境" in raw_env or raw_env == "PRODUCTION":
            env = "PRODUCTION"
        elif "テスト環境" in raw_env or raw_env == "TEST":
            env = "TEST"
        else:
            env = raw_env.strip() if raw_env else "UNCONFIGURED"

        raw_prov_choice = self.combo_provider.get() if hasattr(self, "combo_provider") and self.combo_provider else ""
        if env in ("PRODUCTION", "TEST"):
            prov = self._resolve_provider_from_choice(
                raw_prov_choice,
                env,
                fallback_provider=old.get("provider", ""),
            )
            if prov == "amivoice_bedrock":
                auth = "dual_api_key"
                reg = "ap-northeast-1"
                cred_ref = old.get("credential_ref") or f"cred_{old.get('id', uuid.uuid4().hex[:8])}_{uuid.uuid4().hex[:4]}"
                project_id = ""
            elif prov == "vertex_ai":
                auth = "adc"
                reg = self._get_current_region_code()
                cred_ref = "" if env == "PRODUCTION" else (old.get("credential_ref") or f"cred_{old.get('id', uuid.uuid4().hex[:8])}_{uuid.uuid4().hex[:4]}")
                project_id = self.edit_project.get().strip()
            else:
                auth = "api_key"
                reg = ""
                cred_ref = old.get("credential_ref") or f"cred_{old.get('id', uuid.uuid4().hex[:8])}_{uuid.uuid4().hex[:4]}"
                project_id = ""
        else:
            prov = old.get("provider", "")
            auth = old.get("auth_type", "")
            reg = old.get("region", "")
            cred_ref = old.get("credential_ref", "")
            project_id = old.get("project_id", "")

        model = self.edit_model.get().strip()
        if not model:
            if prov == "amivoice_bedrock":
                model = DEFAULT_BEDROCK_MODEL
                self.edit_model.delete(0, "end")
                self.edit_model.insert(0, model)
            elif env in ("TEST", "PRODUCTION"):
                try:
                    model = get_default_model_for_env(env)
                    self.edit_model.delete(0, "end")
                    self.edit_model.insert(0, model)
                except ValueError:
                    model = ""
            else:
                model = ""

        # 接続に影響する設定が変更された場合、古い verified を失効させて unverified に戻す
        conn_changed = (
            old.get("environment") != env or
            old.get("provider") != prov or
            old.get("model") != model or
            old.get("region") != reg or
            old.get("project_id") != project_id or
            old.get("auth_type") != auth
        )
        if conn_changed and old.get("api_verification_status") == "verified":
            old["api_verification_status"] = "unverified"
            old["last_actual_model"] = ""
            old["model_match_status"] = ""

        old["name"] = self.edit_name.get().strip() or "名称未設定プロファイル"
        old["environment"] = env
        old["provider"] = prov
        old["model"] = model
        old["region"] = reg
        old["auth_type"] = auth
        old["credential_ref"] = cred_ref
        old["project_id"] = project_id

        if prov == "amivoice_bedrock":
            old["stt_engine"] = old.get("stt_engine") or DEFAULT_AMIVOICE_ENGINE
            diarize_var = getattr(self, "diarize_var", None)
            if diarize_var is not None:
                old["diarization_enabled"] = bool(diarize_var.get())
            else:
                old.setdefault("diarization_enabled", True)

            edit_stt = getattr(self, "edit_stt_apikey", None)
            edit_llm = getattr(self, "edit_llm_apikey", None)
            if edit_stt is not None:
                stt_text = edit_stt.get().strip()
                if stt_text:
                    self.pending_api_keys[ProfileCredentialStore.account_name(cred_ref, CredentialSlot.STT)] = stt_text
            if edit_llm is not None:
                llm_text = edit_llm.get().strip()
                if llm_text:
                    self.pending_api_keys[ProfileCredentialStore.account_name(cred_ref, CredentialSlot.LLM)] = llm_text
        else:
            # 入力中のAPIキーがあればバッファ
            key_text = self.edit_apikey.get().strip()
            if key_text and prov == "google_ai_studio":
                self.pending_api_keys[cred_ref] = key_text

    # ------------------------------------------------------------------
    # ボタンアクション
    # ------------------------------------------------------------------
    def add_profile(self):
        self._sync_form_into_current_profile()
        new_id = uuid.uuid4().hex[:8]
        new_profile = {
            "id": new_id,
            "name": "新規プロファイル",
            "environment": "TEST",
            "provider": "google_ai_studio",
            "model": get_default_model_for_env("TEST"),
            "region": "",
            "auth_type": "api_key",
            "credential_ref": f"cred_{new_id}_{uuid.uuid4().hex[:4]}",
            "project_id": "",
            "is_active": False,
            "api_verification_status": "unset",
        }
        self.profiles.append(new_profile)
        self._refresh_profile_list(selected_row=len(self.profiles) - 1)

    def clone_profile(self):
        """選択中のプロファイルを複製して末尾に追加（資格情報は独立したrefで複製）"""
        self._sync_form_into_current_profile()
        idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            messagebox.showwarning("プロファイル未選択", "複製するプロファイルを選択してください。", parent=self)
            return
        source = self.profiles[idx]
        new_id = uuid.uuid4().hex[:8]
        new_name = f"{source.get('name', 'プロファイル')} のコピー"
        new_cred_ref = f"cred_{new_id}_{uuid.uuid4().hex[:4]}"

        cloned = dict(source)
        cloned["id"] = new_id
        cloned["name"] = new_name
        cloned["is_active"] = False
        cloned["credential_ref"] = new_cred_ref
        cloned["api_verification_status"] = "unverified"
        if "last_latency" in cloned:
            del cloned["last_latency"]

        # 元プロファイルのキーがあれば複製側へバッファ
        src_ref = source.get("credential_ref")
        if src_ref:
            store = ProfileCredentialStore(keyring_module=keyring)
            if source.get("provider") == "amivoice_bedrock":
                for slot in (CredentialSlot.STT, CredentialSlot.LLM):
                    src_acct = ProfileCredentialStore.account_name(src_ref, slot)
                    dst_acct = ProfileCredentialStore.account_name(new_cred_ref, slot)
                    if src_acct in self.pending_api_keys:
                        self.pending_api_keys[dst_acct] = self.pending_api_keys[src_acct]
                    else:
                        try:
                            existing_key = store.get_account_secret(src_acct)
                            if existing_key:
                                self.pending_api_keys[dst_acct] = existing_key
                        except Exception:
                            pass
            else:
                if src_ref in self.pending_api_keys:
                    self.pending_api_keys[new_cred_ref] = self.pending_api_keys[src_ref]
                else:
                    try:
                        existing_key = store.get_account_secret(src_ref)
                        if existing_key:
                            self.pending_api_keys[new_cred_ref] = existing_key
                    except Exception:
                        pass

        self.profiles.append(cloned)
        self._refresh_profile_list(selected_row=len(self.profiles) - 1)

    def delete_profile(self):
        idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            messagebox.showwarning("削除対象未選択", "削除するプロファイルを選択してください。", parent=self)
            return
        p = self.profiles[idx]
        name = p.get("name", "")

        if not messagebox.askyesno(
            "削除確認",
            f"プロファイル「{name}」を削除しますか？\n（設定保存時に資格情報も破棄されます）",
            parent=self,
        ):
            return

        was_active = bool(p.get("is_active"))
        ref = p.get("credential_ref")
        self.profiles.pop(idx)

        # アクティブプロファイル削除時の挙動: 残存プロファイルを自動アクティブ化せず、全プロファイルを非アクティブにする
        if was_active:
            for rem_p in self.profiles:
                rem_p["is_active"] = False

        # 資格情報安全保護: 他のプロファイルが同じ credential_ref を参照していないか確認
        # プロバイダー切替直後の削除でも残留しないよう PRIMARY / STT / LLM 全スロットを削除キューへ投入
        remaining_refs = {other_p.get("credential_ref") for other_p in self.profiles if other_p.get("credential_ref")}
        if ref and ref not in remaining_refs:
            self.pending_delete_credentials.add(ref)
            self.pending_api_keys.pop(ref, None)
            for slot in (CredentialSlot.STT, CredentialSlot.LLM):
                acct = ProfileCredentialStore.account_name(ref, slot)
                self.pending_delete_credentials.add(acct)
                self.pending_api_keys.pop(acct, None)

        new_idx = min(idx, len(self.profiles) - 1) if self.profiles else None
        self._refresh_profile_list(selected_row=new_idx)

    def activate_profile(self):
        self._sync_form_into_current_profile()
        idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            messagebox.showwarning("接続先未選択", "使用する接続先プロファイルを選択してください。", parent=self)
            return
        for i, p in enumerate(self.profiles):
            p["is_active"] = (i == idx)
        self._refresh_profile_list(selected_row=idx)
        self._update_activate_button_state()

    def _log_diagnostic_event(self, event_type: str, p: dict, result: dict = None, elapsed: float = None):
        """AI接続テストの安全な診断イベントを記録 (機密情報・生例外の完全排除)"""
        try:
            logger = getattr(self, "logger", None)
            if logger is None:
                logger = setup_logger()

            prov = validate_safe_provider(p.get("provider") if p else None)
            model = validate_safe_model(p.get("model") if p else None)
            env = validate_safe_env(p.get("environment") if p else None)
            region = validate_safe_region(p.get("region") if p else None, prov)
            has_project = "SET" if (p and p.get("project_id")) else "UNSET"

            if event_type == "CONN_TEST_START":
                logger.info(
                    f"[{event_type}] env={env} provider={prov} model={model} region={region} project_id={has_project}"
                )
            elif event_type == "CONN_TEST_SUCCESS":
                el = 0.0
                if result and "elapsed" in result and isinstance(result["elapsed"], (int, float)):
                    el = float(result["elapsed"])
                elif elapsed is not None:
                    el = float(elapsed)
                status_part = ""
                if result and isinstance(result.get("status_code"), int):
                    status_part = f" status={result['status_code']}"
                logger.info(
                    f"[{event_type}] provider={prov} model={model} elapsed={el:.2f}s{status_part}"
                )
            elif event_type == "CONN_TEST_FAIL":
                el = 0.0
                if result and "elapsed" in result and isinstance(result["elapsed"], (int, float)):
                    el = float(result["elapsed"])
                elif elapsed is not None:
                    el = float(elapsed)

                category = "UNSPECIFIED"
                if result:
                    err_type = str(result.get("error_type", ""))
                    err_code = str(result.get("error_code", ""))
                    err_cat = str(result.get("error_category", ""))
                    msg = str(result.get("message", ""))
                    if err_cat == "AUTH_ERROR" or "ADC認証" in msg:
                        category = "AUTH_ERROR"
                    elif err_cat == "CONFIG_ERROR" or "ValueError" in err_type or "初期化" in msg:
                        category = "CONFIG_ERROR"
                    elif err_type in ("APIError", "ClientError", "ServerError") or "API Error" in msg or err_code in (
                        "HTTP_429", "HTTP_401", "HTTP_403", "HTTP_404", "HTTP_5XX", "API_ERROR"
                    ):
                        category = "API_ERROR"
                    elif any(k in err_type for k in ("Timeout", "Connect", "Network", "RequestError")) or "Connection Error" in msg or err_code in ("TIMEOUT", "NETWORK_ERROR"):
                        category = "NETWORK_ERROR"

                status_part = ""
                if result and isinstance(result.get("status_code"), int):
                    status_part = f" status={result['status_code']}"
                logger.warning(
                    f"[{event_type}] provider={prov} model={model} error_category={category} elapsed={el:.2f}s{status_part}"
                )
            elif event_type == "CONN_TEST_UI_TIMEOUT":
                logger.warning(
                    f"[{event_type}] provider={prov} model={model} timeout=20.0s"
                )
            elif event_type == "CONN_TEST_LATE_RESPONSE_DROPPED":
                el = 0.0
                if result and "elapsed" in result and isinstance(result["elapsed"], (int, float)):
                    el = float(result["elapsed"])
                elif elapsed is not None:
                    el = float(elapsed)
                logger.info(
                    f"[{event_type}] provider={prov} model={model} elapsed={el:.2f}s"
                )
        except Exception:
            # ログ出力失敗が接続テストやUIを不適切に中断させないためのフェイルセーフ
            pass

    def _log_adc_diagnostic_event(
        self,
        event_type: str,
        action: str = "",
        source: str = "",
        exit_code: int | None = None,
    ):
        """ADC認証・解除の安全な診断イベントを記録 (フルパス・機密情報・生例外等の完全排除)"""
        try:
            logger = getattr(self, "logger", None)
            if logger is None:
                logger = setup_logger()

            parts = [f"[{event_type}]"]
            if action:
                parts.append(f"action={action}")
            if source:
                parts.append(f"source={source}")
            if exit_code is not None:
                parts.append(f"exit_code={exit_code}")

            # GOOGLE_APPLICATION_CREDENTIALS 設定有無のみ記録 (パスや内容は一切記録しない)
            gac_env = "SET" if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") else "UNSET"
            parts.append(f"gac_env={gac_env}")

            logger.info(" ".join(parts))
        except Exception:
            pass

    def _set_adc_ui_state(self, running: bool):
        """ADC認証処理中のUI活性・非活性制御"""
        state = "disabled" if running else "normal"
        for btn_name in ("btn_launch_adc", "btn_revoke_adc", "btn_conn_test"):
            btn = getattr(self, btn_name, None)
            if btn is not None:
                try:
                    btn.configure(state=state)
                except Exception:
                    pass

    def _invalidate_connection_status_to_unverified(self, target_profile_id: str | None = None):
        """ADC認証状態の変更に伴い、指定プロファイルの verified 状態を安全に unverified に失効させる。
        【ISSUE-A04】未保存のフォーム編集内容を永続化させないため、全プロファイル保存 (save_profiles(self.profiles)) は絶対に行わない。
        """
        # 1. 対象プロファイルIDの確定 (指定がなければ現在の選択プロファイルからフォールバック解決)
        if not target_profile_id:
            idx = getattr(self, "current_profile_index", None)
            if idx is None:
                idx = self._get_selected_index()
            if idx is not None and 0 <= idx < len(self.profiles):
                target_profile_id = self.profiles[idx].get("id")

        if not target_profile_id:
            return

        # 2. メモリ上の対象プロファイルの特定と更新
        target_p = next((p for p in self.profiles if p.get("id") == target_profile_id), None)
        if not target_p:
            return

        target_p["api_verification_status"] = "unverified"
        target_p["last_actual_model"] = ""
        target_p["model_match_status"] = ""
        if "last_latency" in target_p:
            del target_p["last_latency"]

        # 3. UI表示の更新
        cur_idx = getattr(self, "current_profile_index", None)
        if cur_idx is None:
            cur_idx = self._get_selected_index()

        target_idx = None
        for i, p in enumerate(self.profiles):
            if p.get("id") == target_profile_id:
                target_idx = i
                break

        # 画面に表示中のプロファイルが対象プロファイルと一致する場合のみ詳細表示を更新
        if cur_idx is not None and cur_idx == target_idx:
            if hasattr(self, "_update_status_display_for_current"):
                try:
                    self._update_status_display_for_current()
                except Exception:
                    pass

        # プロファイル一覧リストを再描画（現在の選択行を維持し、フォーム再ロードはスキップ）
        if hasattr(self, "_refresh_profile_list"):
            try:
                self._refresh_profile_list(selected_row=cur_idx, reload_form=False)
            except TypeError:
                try:
                    self._refresh_profile_list(selected_row=cur_idx)
                except Exception:
                    pass
            except Exception:
                pass

        # 4. ディスク上の認証状態の限定的更新 (第二選択: フォーム編集内容は一切保存しない)
        self._persist_profile_verification_status_only(target_profile_id, status="unverified")

    def _persist_profile_verification_status_only(self, target_profile_id: str, status: str = "unverified"):
        """
        ADC認証状態の変更時専用：ディスク上の保存済みプロファイルを再読み込みし、
        対象IDの api_verification_status のみ（および last_latency 削除）を限定的に更新・保存する。

        【安全制約 (ISSUE-A04)】
        - 現在のフォーム内容 (self.profiles) は一切保存しない。
        - 新規追加等でディスク上に未登録のプロファイルはディスク保存せずスキップする。
        - モデル名、プロジェクトID、リージョン、プロファイル名等は一切変更しない。
        - 別プロファイルの状態は一切変更しない。
        - B01 Fail-Closed (is_profiles_save_permitted) を迂回しない。
        """
        cfg = getattr(self, "config_manager", None)
        if not cfg or not hasattr(cfg, "save_profiles"):
            return

        # B01 Fail-Closed 検査
        if hasattr(cfg, "is_profiles_save_permitted") and not cfg.is_profiles_save_permitted():
            logger = getattr(self, "logger", None)
            if logger:
                logger.warning(
                    f"[B01 Fail-Closed] profiles.dat 異常のため、ADC認証状態のディスク限定保存を拒絶しました (id={target_profile_id})"
                )
            return

        try:
            saved_profiles = None
            if hasattr(cfg, "load_profiles_with_status"):
                try:
                    res = cfg.load_profiles_with_status()
                    if isinstance(res, tuple) and len(res) >= 2 and isinstance(res[0], list):
                        p_status = res[1]
                        if p_status == "normal" or (hasattr(cfg, "is_profiles_save_permitted") and cfg.is_profiles_save_permitted()):
                            saved_profiles = copy.deepcopy(res[0])
                except Exception:
                    saved_profiles = None

            if saved_profiles is None and hasattr(cfg, "load_profiles"):
                try:
                    res = cfg.load_profiles()
                    if isinstance(res, list):
                        saved_profiles = copy.deepcopy(res)
                except Exception:
                    saved_profiles = None

            # モック環境等で load_profiles が未定義・空の場合のフォールバック
            if saved_profiles is None:
                # 既存の self.profiles のコピーを使用するが、対象IDがなければ保存しない
                saved_profiles = copy.deepcopy(self.profiles)

            if not isinstance(saved_profiles, list):
                return

            # ディスク保存用データ内に対象プロファイルが存在するか確認 (新規追加・未保存プロファイルの場合はディスク保存をスキップ)
            target_disk_p = next(
                (p for p in saved_profiles if isinstance(p, dict) and p.get("id") == target_profile_id),
                None,
            )
            if not target_disk_p:
                logger = getattr(self, "logger", None)
                if logger:
                    logger.info(
                        f"未保存プロファイルのため、ADC完了時のディスク更新をスキップしました (メモリ上のみ更新): id={target_profile_id}"
                    )
                return

            # 対象プロファイルの認証ステータスのみを限定更新
            target_disk_p["api_verification_status"] = status
            if "last_latency" in target_disk_p:
                del target_disk_p["last_latency"]
            target_disk_p["updated_at"] = datetime.datetime.now().isoformat()

            cfg.save_profiles(saved_profiles)
            logger = getattr(self, "logger", None)
            if logger:
                logger.info(
                    f"ADC操作に伴い、ディスク上の認証状態を限定的に更新しました: id={target_profile_id}, status={status}"
                )

            # 初期状態比較用JSONもディスク側の該当ステータスに合わせて同期（未保存フォーム編集はそのまま保持）
            try:
                if hasattr(self, "initial_profiles_json") and self.initial_profiles_json:
                    init_list = json.loads(self.initial_profiles_json)
                    for init_p in init_list:
                        if isinstance(init_p, dict) and init_p.get("id") == target_profile_id:
                            init_p["api_verification_status"] = status
                            if "last_latency" in init_p:
                                del init_p["last_latency"]
                    self.initial_profiles_json = json.dumps(init_list, sort_keys=True)
            except Exception:
                pass
        except Exception as e:
            logger = getattr(self, "logger", None)
            if logger:
                logger.warning(f"ADC認証状態のディスク限定更新に失敗しました: {e}")

    @staticmethod
    def _is_adc_affected_profile(p: dict) -> bool:
        """ADC認証解除で失効対象となるプロファイルかを判定する（AmiVoice+Bedrock 等の非ADC型は除外）"""
        if not isinstance(p, dict) or is_two_stage_profile(p):
            return False
        return (p.get("environment") == "PRODUCTION") or is_adc_profile(p)

    def _invalidate_all_prod_profiles_to_unverified(self) -> bool:
        """ADC認証解除の成功に伴い、全ADC対象PRODプロファイルの verified 状態を安全に unverified に失効させる。
        TESTプロファイルおよび非ADC型プロファイル（AmiVoice+Bedrock等）には影響を与えない。
        【ISSUE-A04】未保存のフォーム編集内容を永続化させないため、全プロファイル保存 (save_profiles(self.profiles)) は絶対に行わない。
        """
        # 1. メモリ上の全ADC対象PRODプロファイルを unverified に更新
        for p in self.profiles:
            if not isinstance(p, dict):
                continue
            if self._is_adc_affected_profile(p):
                p["api_verification_status"] = "unverified"
                if "last_latency" in p:
                    del p["last_latency"]

        # 2. UI表示の更新
        cur_idx = getattr(self, "current_profile_index", None)
        if cur_idx is None:
            cur_idx = self._get_selected_index()

        # 画面に表示中のプロファイルがADC対象の場合、右ペイン詳細表示を更新
        if cur_idx is not None and 0 <= cur_idx < len(self.profiles):
            cur_p = self.profiles[cur_idx]
            if self._is_adc_affected_profile(cur_p):
                if hasattr(self, "_update_status_display_for_current"):
                    try:
                        self._update_status_display_for_current()
                    except Exception:
                        pass

        # プロファイル一覧リストを再描画（現在の選択行を維持し、フォーム再ロードはスキップ）
        if hasattr(self, "_refresh_profile_list"):
            try:
                self._refresh_profile_list(selected_row=cur_idx, reload_form=False)
            except TypeError:
                try:
                    self._refresh_profile_list(selected_row=cur_idx)
                except Exception:
                    pass
            except Exception:
                pass

        # 3. ディスク上の全PRODプロファイルの認証状態の限定的更新 (ISSUE-A04準拠)
        return self._persist_all_prod_profiles_verification_status_only(status="unverified")

    def _persist_all_prod_profiles_verification_status_only(self, status: str = "unverified") -> bool:
        """
        ADC認証解除時専用：ディスク上の保存済みプロファイルを再読み込みし、
        全PRODプロファイルの api_verification_status のみ（および last_latency 削除）を限定的に更新・保存する。
        TESTプロファイルには一切変更を加えない。

        【安全制約 (ISSUE-A04)】
        - 現在のフォーム内容 (self.profiles) は一切保存しない。
        - 新規追加等でディスク上に未登録のプロファイルはディスク保存せずスキップする。
        - モデル名、プロジェクトID、リージョン、プロファイル名等は一切変更しない。
        - TESTプロファイルの状態は一切変更しない。
        - B01 Fail-Closed (is_profiles_save_permitted) を迂回しない。
        """
        cfg = getattr(self, "config_manager", None)
        if not cfg or not hasattr(cfg, "save_profiles"):
            return True

        # B01 Fail-Closed 検査
        if hasattr(cfg, "is_profiles_save_permitted") and not cfg.is_profiles_save_permitted():
            logger = getattr(self, "logger", None)
            if logger:
                logger.warning(
                    "[B01 Fail-Closed] profiles.dat 異常のため、ADC認証状態のディスク限定保存を拒絶しました (全PROD対象)"
                )
            return False

        try:
            saved_profiles = None
            loader_failed = False
            if hasattr(cfg, "load_profiles_with_status"):
                try:
                    res = cfg.load_profiles_with_status()
                    if isinstance(res, tuple) and len(res) >= 2:
                        p_data, p_status = res[0], res[1]
                        if isinstance(p_data, list) and (
                            p_status in ("ok", "legacy_valid", "normal")
                            or (
                                hasattr(cfg, "is_profiles_save_permitted")
                                and cfg.is_profiles_save_permitted()
                            )
                        ):
                            saved_profiles = copy.deepcopy(p_data)
                        else:
                            loader_failed = True
                except Exception:
                    loader_failed = True
                    saved_profiles = None

            if not loader_failed and saved_profiles is None and hasattr(cfg, "load_profiles"):
                try:
                    res = cfg.load_profiles()
                    if isinstance(res, list):
                        saved_profiles = copy.deepcopy(res)
                except Exception:
                    loader_failed = True
                    saved_profiles = None

            # 読込メソッドが存在して失敗／不正ステータスを返した場合は Fail-Closed で保存中止 (ISSUE-A04 保護)
            if loader_failed:
                logger = getattr(self, "logger", None)
                if logger:
                    logger.warning(
                        "[ISSUE-A04 Fail-Closed] ディスク上の profiles.dat 再読込に失敗したため、ADC認証状態の限定保存を中止しました"
                    )
                return False

            # 未構成モック環境（読込メソッド未定義または未設定のモック戻り値）のみフォールバック
            if saved_profiles is None:
                saved_profiles = copy.deepcopy(self.profiles)

            if not isinstance(saved_profiles, list):
                return False

            updated_count = 0
            for disk_p in saved_profiles:
                if not isinstance(disk_p, dict):
                    continue
                if self._is_adc_affected_profile(disk_p):
                    disk_p["api_verification_status"] = status
                    if "last_latency" in disk_p:
                        del disk_p["last_latency"]
                    disk_p["updated_at"] = datetime.datetime.now().isoformat()
                    updated_count += 1

            if updated_count > 0:
                cfg.save_profiles(saved_profiles)
                logger = getattr(self, "logger", None)
                if logger:
                    logger.info(
                        f"ADC解除に伴い、ディスク上のPROD認証状態を一括更新しました: count={updated_count}, status={status}"
                    )

            # 初期状態比較用JSONもディスク側の該当ADC/PRODステータスに合わせて同期（未保存フォーム編集はそのまま保持）
            try:
                if hasattr(self, "initial_profiles_json") and self.initial_profiles_json:
                    init_list = json.loads(self.initial_profiles_json)
                    for init_p in init_list:
                        if self._is_adc_affected_profile(init_p):
                            init_p["api_verification_status"] = status
                            if "last_latency" in init_p:
                                del init_p["last_latency"]
                    self.initial_profiles_json = json.dumps(init_list, sort_keys=True)
            except Exception:
                pass
            return True
        except Exception as e:
            logger = getattr(self, "logger", None)
            if logger:
                logger.warning(f"ADC認証状態の全PRODディスク限定更新に失敗しました: {e}")
            return False

    def _prompt_gcloud_not_found_action(self) -> str:
        """CLI未検出時のユーザー選択ダイアログを表示 (戻り値: BROWSER | CANCEL)"""
        dlg = GCloudNotFoundDialog(parent=self)
        return getattr(dlg, "result", "CANCEL")

    def _resolve_gcloud_cli(self) -> tuple[str | None, str]:
        """
        gcloud.cmd を探索し、未検出時は案内フローを実行。
        戻り値: (実行可能パス | None, 検出区分: "PATH" | "STANDARD_PATH" | "BROWSER" | "CANCEL" | "NOT_FOUND")
        """
        cli_path, source = find_gcloud_executable()
        if cli_path:
            self._log_adc_diagnostic_event("ADC_CLI_DETECTED", source=source)
            return cli_path, source

        # 未検出の診断イベント記録
        self._log_adc_diagnostic_event("ADC_CLI_NOT_FOUND", source="NOT_FOUND")

        # ユーザーへの選択肢提示 (公式手順を開く / キャンセル)
        choice = self._prompt_gcloud_not_found_action()
        if choice == "BROWSER":
            try:
                webbrowser.open("https://cloud.google.com/sdk/docs/install")
            except Exception:
                pass
            return None, "BROWSER"

        return None, "CANCEL"

    def _is_widget_alive(self) -> bool:
        if getattr(self, "_is_closing", False):
            return False
        if not hasattr(self, "tk"):
            return True
        try:
            return bool(self.winfo_exists())
        except Exception:
            return False

    def _run_adc_command_async(
        self,
        cmd_args: list[str],
        action: str,
        source: str,
        target_profile_id: str | None = None,
        creationflags: int = 0,
    ):
        """ADCコマンドを非同期スレッドで安全に実行 (生出力非保存・例外マスク・GUI非ブロッキング)"""
        self._is_adc_running = True
        self._set_adc_ui_state(running=True)
        self._log_adc_diagnostic_event(f"ADC_{action}_START", action=action, source=source)

        def worker():
            exit_code = -1
            try:
                proc = subprocess.Popen(
                    cmd_args,
                    creationflags=creationflags,
                )
                exit_code = proc.wait()
            except Exception:
                exit_code = -1

            if not self._is_widget_alive():
                return
            try:
                self.after(0, self._on_adc_command_completed, action, exit_code, target_profile_id)
            except Exception as sched_err:
                logger = getattr(self, "logger", None)
                if logger:
                    logger.warning(
                        f"ADCコマンド完了コールバックのスケジュールをスキップしました (dialog closed/unavailable): {type(sched_err).__name__}"
                    )

        th = threading.Thread(target=worker, daemon=True)
        th.start()

    def _show_adc_info_dialog(self, title: str, message: str):
        """ADC情報ダイアログ表示"""
        try:
            messagebox.showinfo(title, message, parent=self)
        except Exception:
            pass

    def _show_adc_warning_dialog(self, title: str, message: str):
        """ADC警告ダイアログ表示"""
        try:
            messagebox.showwarning(title, message, parent=self)
        except Exception:
            pass

    def _on_adc_command_completed(self, action: str, exit_code: int, target_profile_id: str | None = None):
        """ADCコマンド完了コールバック (UIスレッド)"""
        self._is_adc_running = False
        if getattr(self, "_is_closing", False):
            return
        self._set_adc_ui_state(running=False)

        # 対象プロファイルIDのフォールバック解決 (未指定時は現在インデックスから特定)
        if not target_profile_id:
            idx = getattr(self, "current_profile_index", None)
            if idx is None:
                idx = self._get_selected_index()
            if idx is not None and 0 <= idx < len(self.profiles):
                target_profile_id = self.profiles[idx].get("id")

        # 対象プロファイルが現在存在するか検証 (削除されていた場合は他プロファイルに流用せず安全に中断)
        target_profile = next((p for p in self.profiles if p.get("id") == target_profile_id), None) if target_profile_id else None
        if not target_profile:
            self._log_adc_diagnostic_event(
                f"ADC_{action}_TARGET_NOT_FOUND", action=action, exit_code=exit_code
            )
            logger = getattr(self, "logger", None)
            if logger:
                logger.warning(
                    f"ADC操作完了時に対象プロファイルが見つかりません (id={target_profile_id})"
                )
            return

        if action == "LOGIN":
            # 認証状態の変更に伴い、既存の verified 状態を安全に unverified に失効させる（全保存 save_profiles(self.profiles) は廃止）
            self._invalidate_connection_status_to_unverified(target_profile_id=target_profile_id)
            if exit_code == 0:
                self._log_adc_diagnostic_event("ADC_AUTH_COMPLETED", action="LOGIN", exit_code=0)
                self._show_adc_info_dialog(
                    "ADC認証コマンド完了",
                    "ADC認証コマンドが正常終了しました。\n\n"
                    "Vertex AIを利用できることを確認するには、続けて［接続テスト］を実行してください。",
                )
            else:
                self._log_adc_diagnostic_event("ADC_AUTH_FAILED", action="LOGIN", exit_code=exit_code)
                self._show_adc_warning_dialog(
                    "ADC認証未完了",
                    f"ADC認証が完了しなかったか、中断されました。（終了コード: {exit_code}）",
                )
        elif action == "REVOKE":
            if exit_code == 0:
                self._log_adc_diagnostic_event("ADC_REVOKE_COMPLETED", action="REVOKE", exit_code=0)
                # ADC解除成功時は全PRODプロファイルの接続状態を一括して未確認 (unverified) にリセット
                save_ok = self._invalidate_all_prod_profiles_to_unverified()
                if save_ok:
                    self._show_adc_info_dialog(
                        "ADC認証解除コマンド完了",
                        "ADC認証解除コマンドが正常終了しました。\n\n"
                        "Google Cloud CLIが管理するローカルADC認証情報の解除処理が完了しました。\n\n"
                        "※ GOOGLE_APPLICATION_CREDENTIALS などで別途指定された認証情報は、この操作では解除されません。\n\n"
                        "接続状態を未検証に戻しました。",
                    )
                else:
                    self._show_adc_warning_dialog(
                        "ADC認証解除完了（設定保存の警告）",
                        "ADC認証解除コマンドは正常終了しましたが、\n"
                        "プロファイル設定ファイルへの接続状態の反映に失敗しました。\n\n"
                        "画面上の本番プロファイル状態は未検証に更新されましたが、\n"
                        "次回起動時に設定が完全に反映されない可能性があります。\n"
                        "設定画面の「保存」ボタンから保存を行ってください。",
                    )
            else:
                self._log_adc_diagnostic_event("ADC_REVOKE_FAILED", action="REVOKE", exit_code=exit_code)
                self._show_adc_warning_dialog(
                    "ADC認証解除失敗",
                    f"ADC認証情報の解除に失敗したか、中断されました。（終了コード: {exit_code}）",
                )

    def _on_launch_adc_clicked(self):
        """ADC認証開始ボタン押下時の処理"""
        if getattr(self, "_is_adc_running", False) or getattr(self, "_is_testing", False):
            return

        # ADC開始直前のフォーム編集内容 (環境種別・リージョン・名前等) をメモリ上のプロファイルへ確実に同期
        self._sync_form_into_current_profile()

        # 1. Google Cloud CLI の検出
        cli_path, source = self._resolve_gcloud_cli()
        if not cli_path:
            return

        # 2. 事前確認ダイアログの表示 (GOOGLE_APPLICATION_CREDENTIALS 設定時の注意含む)
        gac_warning = ""
        if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
            gac_warning = (
                "\n\n【ご注意】\n"
                "GOOGLE_APPLICATION_CREDENTIALS環境変数が設定されているため、"
                "MeSAが今回のADC認証情報を使用しない可能性があります。"
            )

        confirm_msg = (
            "Googleのブラウザ画面を開き、ADC認証を開始します。\n\n"
            "【確認事項】\n"
            "・ブラウザ画面で、利用者自身がGoogleアカウントを使って認証を行います。\n"
            "・既存のADC認証情報がある場合、今回の認証で上書きされます。\n"
            "・同じADC認証情報を使用しているほかのアプリにも影響する場合があります。\n"
            "・認証情報そのものは、MeSAが独自に管理・保存するものではありません。"
            f"{gac_warning}\n\n"
            "認証を開始しますか？"
        )

        ok = messagebox.askyesno(
            "ADC認証の開始確認",
            confirm_msg,
            parent=self,
            icon_type="question",
        )
        if not ok:
            return

        # 3. コマンドの非同期実行 (別のコンソールウィンドウで実行し視認可能に)
        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)

        # 対象プロファイルIDの確定 (非同期完了時まで固定)
        idx = getattr(self, "current_profile_index", None)
        if idx is None:
            idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            return
        target_profile_id = self.profiles[idx].get("id")
        if not target_profile_id:
            return

        cmd = [cli_path, "auth", "application-default", "login"]
        self._run_adc_command_async(
            cmd,
            action="LOGIN",
            source=source,
            target_profile_id=target_profile_id,
            creationflags=creationflags,
        )

    def _on_revoke_adc_clicked(self):
        """ADC認証解除ボタン押下時の処理"""
        if getattr(self, "_is_adc_running", False) or getattr(self, "_is_testing", False):
            return

        # ADC開始直前のフォーム編集内容 (環境種別・リージョン・名前等) をメモリ上のプロファイルへ確実に同期
        self._sync_form_into_current_profile()

        # 1. Google Cloud CLI の検出
        cli_path, source = self._resolve_gcloud_cli()
        if not cli_path:
            return

        # 2. 事前確認ダイアログの表示 (GOOGLE_APPLICATION_CREDENTIALS 設定時の注意含む)
        gac_warning = ""
        if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
            gac_warning = (
                "\n\n【ご注意】\n"
                "GOOGLE_APPLICATION_CREDENTIALS環境変数が設定されているため、"
                "MeSAが今回のADC認証情報を使用しない可能性があります。"
            )

        confirm_msg = (
            "Google Cloud CLIで作成されたADC認証情報の解除を行います。\n\n"
            "【確認事項】\n"
            "・対象となるADC認証情報を解除し、ローカルの認証情報ファイルを削除する処理を実行します。\n"
            "・対象の認証情報が元から存在しない場合は、状態に変化がないことがあります。\n"
            "・同じ認証情報を使用しているほかのアプリにも影響する場合があります。\n"
            "・Google Cloud CLI自体のログイン状態を解除する操作ではありません。\n"
            "・環境変数などで別の認証情報が指定されている場合、その認証情報はこの操作では解除されません。"
            f"{gac_warning}\n\n"
            "ADC認証情報の解除処理を実行しますか？"
        )

        ok = messagebox.askyesno(
            "ADC認証の解除確認",
            confirm_msg,
            parent=self,
            icon_type="warning",
        )
        if not ok:
            return

        # 3. コマンドの非同期実行 (--quiet により追加確認をスキップ)
        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        # 対象プロファイルIDの確定 (非同期完了時まで固定)
        idx = getattr(self, "current_profile_index", None)
        if idx is None:
            idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            return
        target_profile_id = self.profiles[idx].get("id")
        if not target_profile_id:
            return

        cmd = [cli_path, "auth", "application-default", "revoke", "--quiet"]
        self._run_adc_command_async(
            cmd,
            action="REVOKE",
            source=source,
            target_profile_id=target_profile_id,
            creationflags=creationflags,
        )

    def run_connection_test(self):
        """明示的な接続確認テストの実行 (画面を開いただけでは呼び出さない)"""
        if self._is_testing:
            return
        self._sync_form_into_current_profile()
        idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            messagebox.showwarning("テスト対象未選択", "テストするプロファイルを選択してください。", parent=self)
            return
        p = self.profiles[idx]
        target_profile_id = p.get("id")
        worker_profile = copy.deepcopy(p)

        prov = p.get("provider", "google_ai_studio")
        env = p.get("environment", "TEST")
        ref = p.get("credential_ref")

        # 入力事前検証
        entered_key = self.pending_api_keys.get(ref)
        entered_stt_key = None
        entered_llm_key = None
        if prov == "google_ai_studio":
            saved_key = None
            if not entered_key and ref:
                try:
                    saved_key = ProfileCredentialStore(keyring_module=keyring).get_account_secret(ref)
                except Exception:
                    pass
            test_key = entered_key or saved_key
            if not test_key:
                messagebox.showerror(
                    "接続テストエラー",
                    "APIキーが設定されていません。APIキーを入力してからテストしてください。",
                    parent=self,
                )
                p["api_verification_status"] = "unset"
                self._update_status_display_for_current()
                return
            PrivacySanitizingFilter.register_secret(test_key)

        elif prov == "vertex_ai":
            if not p.get("project_id"):
                messagebox.showerror(
                    "接続テストエラー",
                    "Vertex AI では GCPプロジェクトID の入力が必須です。",
                    parent=self,
                )
                p["api_verification_status"] = "failed"
                self._update_status_display_for_current()
                return

        elif prov == "amivoice_bedrock":
            store = ProfileCredentialStore(keyring_module=keyring)
            stt_acct = ProfileCredentialStore.account_name(ref, CredentialSlot.STT) if ref else ""
            llm_acct = ProfileCredentialStore.account_name(ref, CredentialSlot.LLM) if ref else ""
            entered_stt_key = self.pending_api_keys.get(stt_acct) if stt_acct else None
            entered_llm_key = self.pending_api_keys.get(llm_acct) if llm_acct else None

            saved_stt = None
            saved_llm = None
            if not entered_stt_key and stt_acct:
                try:
                    saved_stt = store.get_account_secret(stt_acct)
                except Exception:
                    pass
            if not entered_llm_key and llm_acct:
                try:
                    saved_llm = store.get_account_secret(llm_acct)
                except Exception:
                    pass

            test_stt_key = entered_stt_key or saved_stt
            test_llm_key = entered_llm_key or saved_llm
            if not test_stt_key or not test_llm_key:
                missing_labels = []
                if not test_stt_key:
                    missing_labels.append("AmiVoice APIキー")
                if not test_llm_key:
                    missing_labels.append("Amazon Bedrock APIキー")
                messagebox.showerror(
                    "接続テストエラー",
                    f"{' および '.join(missing_labels)} が設定されていません。\n"
                    "両方のAPIキーを入力してから接続テストを実行してください。",
                    parent=self,
                )
                p["api_verification_status"] = "unset"
                self._update_status_display_for_current()
                return

            if p.get("region") != "ap-northeast-1":
                messagebox.showerror(
                    "接続テストエラー",
                    f"AmiVoice + Amazon Bedrock のリージョンは東京 (ap-northeast-1) 固定です。指定値: {p.get('region')}",
                    parent=self,
                )
                p["api_verification_status"] = "failed"
                self._update_status_display_for_current()
                return

            if not str(p.get("model") or "").strip().startswith("jp."):
                messagebox.showerror(
                    "接続テストエラー",
                    "Amazon Bedrock のモデルは国内推論プロファイル（jp. で始まるモデルID）のみ許可されています。\n"
                    f"指定値: {p.get('model')}",
                    parent=self,
                )
                p["api_verification_status"] = "failed"
                self._update_status_display_for_current()
                return

            PrivacySanitizingFilter.register_secret(test_stt_key)
            PrivacySanitizingFilter.register_secret(test_llm_key)

        # UIのテスト中状態表示 (20秒タイムアウト管理)
        self._is_testing = True
        self._test_start_time = time.perf_counter()
        self._active_test_id = uuid.uuid4().hex
        self._active_test_profile_id = target_profile_id
        current_test_id = self._active_test_id
        self.btn_conn_test.configure(state="disabled", text="テスト中...")
        self.lbl_api_status.configure(text="⏳ 接続テスト実行中...", text_color=ui_theme.TEXT_INFO)
        self._log_diagnostic_event("CONN_TEST_START", worker_profile)

        def test_worker():
            result = None
            start_t = None
            try:
                start_t = time.perf_counter()
                test_profile = Profile(**worker_profile)
                # 20秒 (20000ms) の HTTP タイムアウトを指定
                if prov == "google_ai_studio" and entered_key:
                    client = AIClient(test_profile, api_key=entered_key, timeout_ms=20000)
                elif prov == "amivoice_bedrock":
                    client = AIClient(
                        test_profile,
                        stt_api_key=entered_stt_key,
                        llm_api_key=entered_llm_key,
                        timeout_ms=20000,
                    )
                else:
                    client = AIClient(test_profile, timeout_ms=20000)

                result = client.test_connection()
                if start_t is not None:
                    elapsed = time.perf_counter() - start_t
                    if result:
                        result["elapsed"] = elapsed
            except Exception as e:
                if prov == "vertex_ai" and is_adc_init_exception(e):
                    result = {
                        "success": False,
                        "message": "ADC認証エラー（再認証が必要）",
                        "detail": format_adc_reauth_guidance("test"),
                        "error_type": type(e).__name__,
                        "error_category": "AUTH_ERROR",
                    }
                else:
                    result = {
                        "success": False,
                        "message": "初期化 / 接続エラー",
                        "detail": mask_sensitive_text(str(e)),
                        "error_type": type(e).__name__,
                    }
                if hasattr(e, "code") and isinstance(e.code, int):
                    result["status_code"] = e.code
                elif hasattr(e, "status_code") and isinstance(e.status_code, int):
                    result["status_code"] = e.status_code
                if start_t is not None:
                    try:
                        result["elapsed"] = time.perf_counter() - start_t
                    except Exception:
                        pass
            finally:
                self.test_queue.put((result, worker_profile, target_profile_id, current_test_id))

        threading.Thread(target=test_worker, daemon=True).start()
        self._poll_test_queue()

    def _poll_test_queue(self):
        if not self._is_widget_alive():
            return
        try:
            while True:
                item = self.test_queue.get_nowait()
                if len(item) == 4:
                    (result, p, ref_id_or_idx, test_id) = item
                    if test_id != getattr(self, "_active_test_id", None):
                        self._log_diagnostic_event("CONN_TEST_LATE_RESPONSE_DROPPED", p, result=result)
                        continue
                else:
                    (result, p, ref_id_or_idx) = item
                self._on_test_finished(result, p, ref_id_or_idx)
        except queue.Empty:
            pass

        if self._is_testing and not getattr(self, "_is_closing", False):
            # 20秒セーフティ・タイムアウト判定 (UI層)
            if hasattr(self, "_test_start_time") and (time.perf_counter() - self._test_start_time > 20.0):
                self._handle_test_timeout()
                return
            self.test_after_id = self.after(50, self._poll_test_queue)

    def _handle_test_timeout(self):
        target_pid = getattr(self, "_active_test_profile_id", None)
        self._is_testing = False
        self._active_test_id = None
        self._active_test_profile_id = None
        if getattr(self, "_is_closing", False):
            return
        self.btn_conn_test.configure(state="normal", text="接続テスト")

        idx = None
        if target_pid:
            idx = next((i for i, item in enumerate(self.profiles) if item.get("id") == target_pid), None)
        else:
            idx = self._get_selected_index()
        if idx is not None and 0 <= idx < len(self.profiles):
            p = self.profiles[idx]
            p["api_verification_status"] = "failed"
            if "last_latency" in p:
                del p["last_latency"]
            self._refresh_profile_list(selected_row=self._get_selected_index())
            self._log_diagnostic_event("CONN_TEST_UI_TIMEOUT", p)

        self._show_connection_result_dialog(
            "接続テスト失敗",
            "接続テストがタイムアウト（20秒）しました。\nMeSAの接続設定のほか、Wi-Fi接続環境やPC設定を含めて確認してください。",
            is_success=False,
        )

    def _show_connection_result_dialog(self, title: str, message: str, is_success: bool = True):
        """接続テスト結果通知ダイアログ（共通ダイアログ）"""
        if is_success:
            messagebox.showinfo(title, message, parent=self, ok_text="閉じる")
        else:
            messagebox.showerror(title, message, parent=self, ok_text="閉じる")

    def _on_test_finished(self, result: dict, profile_dict: dict, profile_idx):
        self._is_testing = False
        self._active_test_id = None
        self._active_test_profile_id = None
        if getattr(self, "_is_closing", False):
            return
        self.btn_conn_test.configure(state="normal", text="接続テスト")

        # 対象プロファイルを ID ベースで解決（テスト中に切替・削除された場合の誤更新防止）
        profiles_list = getattr(self, "profiles", None)
        if isinstance(profiles_list, list):
            target_id = profile_idx if isinstance(profile_idx, str) else profile_dict.get("id")
            target_idx = None
            if target_id:
                target_idx = next((i for i, item in enumerate(profiles_list) if item.get("id") == target_id), None)
            elif isinstance(profile_idx, int) and 0 <= profile_idx < len(profiles_list):
                target_idx = profile_idx

            if target_idx is None:
                # テスト中に対象プロファイルが削除された場合は他プロファイルを汚さず安全中断
                self._log_diagnostic_event("CONN_TEST_TARGET_REMOVED", profile_dict, result=result)
                return

            target_profile = profiles_list[target_idx]
            try:
                selected_now = self._get_selected_index()
            except Exception:
                selected_now = None
            refresh_row = selected_now if selected_now is not None and 0 <= selected_now < len(profiles_list) else target_idx
        else:
            target_profile = profile_dict
            refresh_row = profile_idx if isinstance(profile_idx, int) else 0

        if result and result.get("success"):
            target_profile["api_verification_status"] = "verified"
            elapsed_sec = result.get("elapsed", 0.0)
            elapsed_str = f"{elapsed_sec:.2f}秒"
            target_profile["last_latency"] = elapsed_str

            has_match_info = "model_match_status" in result or "actual_model" in result
            actual_model = result.get("actual_model")
            match_status = result.get("model_match_status")
            if has_match_info:
                if not match_status:
                    match_status = "match" if actual_model else "unconfirmed"
                target_profile["last_actual_model"] = actual_model or "実処理モデル未確認"
                target_profile["model_match_status"] = match_status
            else:
                target_profile["last_actual_model"] = ""
                target_profile["model_match_status"] = ""

            self._refresh_profile_list(selected_row=refresh_row)

            env_disp = "本番環境" if target_profile.get("environment") == "PRODUCTION" else "テスト環境"
            prov_id = target_profile.get("provider")
            if prov_id == "amivoice_bedrock":
                prov_disp = "AmiVoice (nolog) + Amazon Bedrock"
            elif prov_id == "vertex_ai":
                prov_disp = "Vertex AI"
            else:
                prov_disp = "Google AI Studio"
            model_disp = target_profile.get("model", "")
            elapsed_ms = int(elapsed_sec * 1000)
            elapsed_disp = f"{elapsed_ms}ms"

            self._log_diagnostic_event("CONN_TEST_SUCCESS", target_profile, result=result)

            if has_match_info:
                actual_disp = actual_model if actual_model else "実処理モデル未確認"
                success_msg = (
                    f"{env_disp}にて接続テスト成功（HTTP 200 OK）\n"
                    f"・プロバイダー：{prov_disp}\n"
                    f"・設定モデル：{model_disp}　実処理モデル：{actual_disp}\n"
                    f"・応答時間：{elapsed_disp}"
                )
                if match_status == "mismatch":
                    success_msg += (
                        "\n\n※設定モデルとは別のモデルで処理されました。"
                        "意図したモデルではない場合はモデル設定を見直してください（設定値は自動変更されません）。"
                    )
                    dialog_title = "接続テスト成功（別モデルで自動処理）"
                else:
                    if result.get("stt_verified") and result.get("llm_verified"):
                        success_msg += "\n・疎通確認済み：AmiVoice (nolog) OK ／ Amazon Bedrock (東京/JP) OK"
                    dialog_title = "接続テスト成功"
            else:
                success_msg = (
                    f"{env_disp}にて接続テスト成功（HTTP 200 OK）\n"
                    f"・プロバイダー：{prov_disp}　モデル：{model_disp}\n"
                    f"・応答時間：{elapsed_disp}"
                )
                dialog_title = "接続テスト成功"

            self._show_connection_result_dialog(
                dialog_title,
                success_msg,
                is_success=True,
            )
        else:
            target_profile["api_verification_status"] = "failed"
            target_profile["last_actual_model"] = ""
            target_profile["model_match_status"] = ""
            if "last_latency" in target_profile:
                del target_profile["last_latency"]
            self._refresh_profile_list(selected_row=refresh_row)
            self._log_diagnostic_event("CONN_TEST_FAIL", target_profile, result=result)
            err_msg = result.get("message", "接続エラー") if result else "不明なエラー"
            err_det = mask_sensitive_text(result.get("detail", "") if result else "")
            if (
                target_profile.get("provider") == "vertex_ai"
                and result
                and result.get("status_code") == 401
                and "再認証" not in err_det
            ):
                err_det = (
                    f"{err_det}\n\n{format_adc_reauth_guidance('test')}"
                    if err_det
                    else format_adc_reauth_guidance('test')
                )
            status_code = result.get("status_code") if isinstance(result, dict) else None
            err_code = result.get("error_code") if isinstance(result, dict) else None
            err_type = str(result.get("error_type", "")) if isinstance(result, dict) else ""
            is_transient = (
                status_code in (429, 500, 502, 503, 504)
                or err_code in ("HTTP_429", "HTTP_5XX", "TIMEOUT")
                or "Timeout" in err_type
            )
            if status_code == 503:
                if target_profile.get("provider") == "amivoice_bedrock":
                    lead_line = "接続テストに失敗しました（クラウドAI側の混雑により一時的に接続できません）。\n"
                else:
                    lead_line = "接続テストに失敗しました（Google 側の混雑により一時的に接続できません）。\n"
            elif is_transient:
                lead_line = "接続テストに失敗しました（一時的な利用制限またはサーバー障害の可能性があります）。\n"
            else:
                lead_line = "接続テストに失敗しました。設定を見直してください。\n"

            fail_msg = (
                f"{lead_line}"
                f"原因：{err_msg}\n"
                f"詳細：{err_det}"
            )
            self._show_connection_result_dialog(
                "接続テスト失敗",
                fail_msg,
                is_success=False,
            )

    # ------------------------------------------------------------------
    # 保存・コミット処理
    # ------------------------------------------------------------------
    def _commit_storage(self):
        self._sync_form_into_current_profile()

        # -1. Fail-Closed 検査: profiles.dat が破損・復号不能・I/Oエラー状態の場合は保存拒絶
        if self.config_manager and hasattr(self.config_manager, "is_profiles_save_permitted"):
            if not self.config_manager.is_profiles_save_permitted():
                st = getattr(self.config_manager, "get_profiles_status", lambda: "abnormal")()
                from config_manager import ProfilesCorruptionError
                raise ProfilesCorruptionError(
                    f"profiles.dat が異常状態 ({st}) のため、原本保護のため保存できません (Fail-Closed)。"
                )

        # 0. バリデーション
        # (1) アクティブプロファイル件数検査: 0件(未選択)または1件のみ許可。複数アクティブは拒絶 (Fail-Closed)
        active_count = sum(1 for p in self.profiles if p.get("is_active"))
        if active_count > 1:
            raise ValueError(
                f"アクティブなプロファイルが複数存在します ({active_count}件)。有効にできるプロファイルは最大1件です。"
            )

        # (2) PRODリージョン国内制限等の厳格検証 (config_manager.py と一貫した許可ホワイトリスト)
        for p in self.profiles:
            if p.get("environment") == "PRODUCTION":
                prov = p.get("provider", "vertex_ai")
                reg = p.get("region")
                if prov == "amivoice_bedrock":
                    if reg != "ap-northeast-1":
                        raise ValueError(
                            f"本番環境(PRODUCTION)の AmiVoice + Amazon Bedrock のRegionは東京(ap-northeast-1)のみ許可されています。\n指定値: {reg}"
                        )
                    model_val = str(p.get("model") or "").strip()
                    if not model_val or not model_val.startswith("jp."):
                        raise ValueError(
                            f"本番環境(PRODUCTION)の Amazon Bedrock モデルは国内推論プロファイル (jp.*) のみ許可されています。\n指定値: {model_val}"
                        )
                elif prov == "vertex_ai":
                    if reg not in ("asia-northeast1", "asia-northeast2"):
                        raise ValueError(
                            f"本番環境(PRODUCTION)のRegionは国内(東京/大阪)のみ許可されています。\n指定値: {reg}"
                        )
                else:
                    raise ValueError(
                        f"本番環境(PRODUCTION)で許可されていないプロバイダーが指定されています。\n指定値: {prov}"
                    )

        # 1. APIキー変更時のKeyring credential_ref 再割り当て & ロールバック準備
        # 既存プロファイルのcredential_refに紐づくKeyringパスワードを上書きすると、
        # 後続のprofiles.dat保存が失敗した場合に旧認証情報が喪失するリスクがある。
        # そのため、APIキーが変更された既存プロファイルには新しい credential_ref を採番し、
        # 保存成功後にのみ旧 credential_ref（単一または :stt/:llm）を削除キューへ投入する。
        initial_refs = set()
        if hasattr(self, "initial_profiles_json") and self.initial_profiles_json:
            try:
                init_profiles = json.loads(self.initial_profiles_json)
                initial_refs = {ip.get("credential_ref") for ip in init_profiles if ip.get("credential_ref")}
            except Exception:
                pass

        cred_store = ProfileCredentialStore(keyring_module=keyring)
        ref_reassignments = []  # List of tuples: (profile_dict, old_ref, new_ref, is_two_stage)
        registered_new_refs = []  # List of newly registered keyring account names (including chunks) for rollback

        # pending_api_keys に入っているキーの登録準備
        keys_to_register = []  # List of tuples: (target_account, key_val)
        for p in self.profiles:
            old_ref = p.get("credential_ref")
            if not old_ref:
                continue

            if is_two_stage_profile(p):
                old_stt_acct = ProfileCredentialStore.account_name(old_ref, CredentialSlot.STT)
                old_llm_acct = ProfileCredentialStore.account_name(old_ref, CredentialSlot.LLM)
                new_stt = self.pending_api_keys.get(old_stt_acct)
                new_llm = self.pending_api_keys.get(old_llm_acct)
                if new_stt or new_llm:
                    if old_ref in initial_refs:
                        # 既存2段階プロファイル: 新refを採番し、未変更側スロットの既存キーも引き継ぐ
                        new_ref = f"cred_{p.get('id', uuid.uuid4().hex[:8])}_{uuid.uuid4().hex[:4]}"
                        ref_reassignments.append((p, old_ref, new_ref, True))

                        final_stt = new_stt
                        if not final_stt:
                            try:
                                final_stt = cred_store.get_account_secret(old_stt_acct)
                            except Exception:
                                final_stt = None
                        final_llm = new_llm
                        if not final_llm:
                            try:
                                final_llm = cred_store.get_account_secret(old_llm_acct)
                            except Exception:
                                final_llm = None

                        if final_stt:
                            keys_to_register.append((ProfileCredentialStore.account_name(new_ref, CredentialSlot.STT), final_stt))
                        if final_llm:
                            keys_to_register.append((ProfileCredentialStore.account_name(new_ref, CredentialSlot.LLM), final_llm))
                    else:
                        if new_stt:
                            keys_to_register.append((old_stt_acct, new_stt))
                        if new_llm:
                            keys_to_register.append((old_llm_acct, new_llm))
            else:
                if old_ref in self.pending_api_keys:
                    key_val = self.pending_api_keys[old_ref]
                    if key_val:
                        if old_ref in initial_refs:
                            # 既存プロファイルのKeyring上書きを回避するため新refを採番
                            new_ref = f"cred_{p.get('id', uuid.uuid4().hex[:8])}_{uuid.uuid4().hex[:4]}"
                            ref_reassignments.append((p, old_ref, new_ref, False))
                            keys_to_register.append((new_ref, key_val))
                        else:
                            keys_to_register.append((old_ref, key_val))

        # 新規作成等で直接 pending_api_keys に登録されているが上記ループで拾われなかったもの
        assigned_targets = {target_ref for target_ref, _ in keys_to_register}
        assigned_old_refs = {item[1] for item in ref_reassignments}
        for p in self.profiles:
            if is_two_stage_profile(p):
                continue
            c_ref = p.get("credential_ref")
            if c_ref and c_ref in self.pending_api_keys and c_ref not in assigned_targets and c_ref not in assigned_old_refs:
                k_val = self.pending_api_keys[c_ref]
                if k_val:
                    keys_to_register.append((c_ref, k_val))

        # 2. Keyring への登録と profiles.dat 保存（長尺キー自動分割対応・失敗時はロールバック）
        try:
            # プロファイル dict の ref を新しい ref に更新
            for p, old_ref, new_ref, _ in ref_reassignments:
                p["credential_ref"] = new_ref

            # Keyring へ登録（Bedrock短期キー等の長尺キーは CredWrite 2,560B 制限回避のため自動チャンク保存）
            for acct, key in keys_to_register:
                written_accts = cred_store.set_account_secret(acct, key)
                registered_new_refs.extend(written_accts)

            # profiles.dat の安全な永続化
            if self.config_manager:
                self.config_manager.save_profiles(self.profiles)

        except Exception as e:
            # ロールバック: 新規登録したKeyring（全チャンク含む）を削除し、プロファイルのrefを復元
            logger = getattr(self, "logger", None) or setup_logger()
            for r_acct in reversed(registered_new_refs):
                try:
                    keyring.delete_password(get_keyring_service_name(), r_acct)
                except Exception as rb_err:
                    logger.warning(f"ロールバック中のKeyring削除失敗 (ref={r_acct}): {rb_err}")

            for p, old_ref, new_ref, _ in ref_reassignments:
                p["credential_ref"] = old_ref

            raise e

        # 3. profiles.dat 保存成功後のクリーンアップ:
        # (1) 再割り当てされた旧 credential_ref を削除キューに追加
        remaining_refs = {p.get("credential_ref") for p in self.profiles if p.get("credential_ref")}
        remaining_accounts = set(remaining_refs)
        for r in remaining_refs:
            remaining_accounts.add(ProfileCredentialStore.account_name(r, CredentialSlot.STT))
            remaining_accounts.add(ProfileCredentialStore.account_name(r, CredentialSlot.LLM))

        for _, old_ref, _, _ in ref_reassignments:
            if old_ref and old_ref not in remaining_refs:
                self.pending_delete_credentials.add(old_ref)
                self.pending_delete_credentials.add(ProfileCredentialStore.account_name(old_ref, CredentialSlot.STT))
                self.pending_delete_credentials.add(ProfileCredentialStore.account_name(old_ref, CredentialSlot.LLM))

        # (2) keyring 削除キューの適用 (残存プロファイルで参照中の ref / account は保護; 分割チャンクも一括削除)
        logger = getattr(self, "logger", None) or setup_logger()
        for acct in list(self.pending_delete_credentials):
            if acct not in remaining_accounts:
                try:
                    cred_store.delete_account_secret(acct, raise_on_error=True)
                except Exception as del_err:
                    logger.warning(f"Keyring credential deletion warning for ref {acct}: {del_err}")
        self.pending_delete_credentials.clear()
        self.pending_api_keys.clear()

        self.initial_profiles_json = json.dumps(self.profiles, sort_keys=True)

        # 4. アクティブプロファイル変更通知 (0件または非アクティブ時は None を通知)
        if self.on_profile_activated:
            active_p = next((p for p in self.profiles if p.get("is_active")), None)
            self.on_profile_activated(active_p)

    def _close(self):
        """接続テストタイマー停止・フラグ無効化・グラブ解放・破棄の共通終了処理"""
        self._is_closing = True
        self._is_testing = False
        self._active_test_id = None
        self._active_test_profile_id = None
        timer_id = getattr(self, "test_after_id", None)
        if timer_id:
            try:
                self.after_cancel(timer_id)
            except Exception:
                pass
            self.test_after_id = None
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()

    def save_settings_in_place(self):
        """ダイアログを閉じずに現在の設定を保存"""
        try:
            row = self._get_selected_index()
            self._commit_storage()
            self._refresh_profile_list(selected_row=row)
            messagebox.showinfo(
                "保存完了",
                "接続プロファイルの設定を保存しました。そのままテストや編集を継続できます。",
                parent=self,
            )
        except Exception as e:
            safe_err = PrivacySanitizingFilter.sanitize_text(str(e))
            messagebox.showerror("保存エラー", f"設定の保存中にエラーが発生しました:\n{safe_err}", parent=self)

    def save_and_close(self):
        """設定を保存してダイアログを閉じる"""
        try:
            self._commit_storage()
            self._close()
        except Exception as e:
            safe_err = PrivacySanitizingFilter.sanitize_text(str(e))
            messagebox.showerror("保存エラー", f"設定の保存中にエラーが発生しました:\n{safe_err}", parent=self)

    def on_cancel_and_close(self):
        """保存せずに閉じる（変更がある場合は破棄確認）"""
        self._sync_form_into_current_profile()
        current_json = json.dumps(self.profiles, sort_keys=True)
        has_changes = (
            (current_json != self.initial_profiles_json)
            or bool(self.pending_api_keys)
            or bool(self.pending_delete_credentials)
        )
        if has_changes:
            if not messagebox.askyesno(
                "変更の破棄確認",
                "編集中のプロファイル設定やAPIキーの変更が保存されていません。\n変更を破棄して画面を閉じますか？",
                parent=self,
            ):
                return

        self._close()
